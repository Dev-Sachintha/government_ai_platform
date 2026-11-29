"""Account two-factor authentication and security email notifications.

Required secrets:
  AUTH_ENCRYPTION_KEY: Fernet key (generate with cryptography.fernet.Fernet.generate_key()).
  SECURITY_ALERT_EMAIL: recipient address.
  SMTP_HOST, SMTP_PORT, SMTP_USERNAME, SMTP_PASSWORD, SMTP_FROM_EMAIL.
"""
import hashlib
import io
import json
import logging
import os
import re
import secrets
import smtplib
import sqlite3
import ssl
import time
import threading
from email.message import EmailMessage

_drive_recovery_lock = threading.Lock()

import pyotp
import qrcode
import streamlit as st
from cryptography.fernet import Fernet, InvalidToken


def _setting(name, default=""):
    try:
        if name in st.secrets:
            return str(st.secrets[name])
    except Exception:
        pass
    return str(os.environ.get(name, default))


def _fernet():
    key = _setting("AUTH_ENCRYPTION_KEY").strip()
    if not key:
        raise RuntimeError("AUTH_ENCRYPTION_KEY is not configured.")
    try:
        return Fernet(key.encode("ascii"))
    except Exception as exc:
        raise RuntimeError("AUTH_ENCRYPTION_KEY must be a valid Fernet key.") from exc


def ensure_security_table(db_path):
    with sqlite3.connect(db_path) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS staff_security (
                username TEXT PRIMARY KEY COLLATE NOCASE,
                totp_secret_enc TEXT NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 1,
                last_ip_hash TEXT NOT NULL DEFAULT '',
                last_totp_step INTEGER NOT NULL DEFAULT -1,
                recovery_email TEXT NOT NULL DEFAULT '',
                recovery_email_verified INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)
        columns = {row[1] for row in conn.execute("PRAGMA table_info(staff_security)")}
        if "last_totp_step" not in columns:
            conn.execute("ALTER TABLE staff_security ADD COLUMN last_totp_step INTEGER NOT NULL DEFAULT -1")
        if "recovery_email" not in columns:
            conn.execute("ALTER TABLE staff_security ADD COLUMN recovery_email TEXT NOT NULL DEFAULT ''")
        if "recovery_email_verified" not in columns:
            conn.execute("ALTER TABLE staff_security ADD COLUMN recovery_email_verified INTEGER NOT NULL DEFAULT 0")
        # Remove legacy phone-factor data after SMS/voice authentication was retired.
        if "phone_number" in columns:
            conn.execute("UPDATE staff_security SET phone_number=''")
        if "phone_verified" in columns:
            conn.execute("UPDATE staff_security SET phone_verified=0")

        # Enforce one verified recovery email per account (case-insensitive).
        seen_emails = set()
        rows = conn.execute(
            """SELECT username, lower(trim(recovery_email))
               FROM staff_security
               WHERE recovery_email_verified=1 AND trim(recovery_email)<>''
               ORDER BY rowid"""
        ).fetchall()
        for email_owner, normalized_email in rows:
            if normalized_email in seen_emails:
                conn.execute(
                    """UPDATE staff_security
                       SET recovery_email='', recovery_email_verified=0,
                           updated_at=CURRENT_TIMESTAMP
                       WHERE username=? COLLATE NOCASE""",
                    (email_owner,),
                )
            else:
                seen_emails.add(normalized_email)
        conn.execute(
            """CREATE UNIQUE INDEX IF NOT EXISTS
               uq_staff_security_verified_recovery_email
               ON staff_security(lower(trim(recovery_email)))
               WHERE recovery_email_verified=1 AND trim(recovery_email)<>''"""
        )


def totp_is_enabled(db_path, username):
    ensure_security_table(db_path)
    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT enabled FROM staff_security WHERE username=? COLLATE NOCASE",
            (username,),
        ).fetchone()
    return bool(row and row[0])


def new_totp_secret():
    return pyotp.random_base32()


def provisioning_uri(username, secret):
    return pyotp.TOTP(secret).provisioning_uri(
        name=username, issuer_name="Government AI Platform"
    )

def provisioning_qr_code(username, secret):
    """Return a PNG QR code for scanning the TOTP provisioning URI."""
    uri = provisioning_uri(username, secret)
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=8,
        border=4,
    )
    qr.add_data(uri)
    qr.make(fit=True)
    image = qr.make_image(fill_color="black", back_color="white")
    output = io.BytesIO()
    image.save(output, format="PNG")
    output.seek(0)
    return output



def _matching_totp_step(secret, code, now=None):
    """Return the matching RFC 6238 time-step, allowing one-step clock drift."""
    value = str(code).strip()
    if len(value) != 6 or not value.isdigit():
        return None
    now = time.time() if now is None else float(now)
    totp = pyotp.TOTP(secret)
    for offset in (0, -1, 1):
        candidate_time = now + offset * totp.interval
        if totp.verify(value, for_time=candidate_time, valid_window=0):
            return int(candidate_time // totp.interval)
    return None


def enable_totp(db_path, username, secret, code):
    step = _matching_totp_step(secret, code)
    if step is None:
        return False
    encrypted = _fernet().encrypt(secret.encode("utf-8")).decode("ascii")
    ensure_security_table(db_path)
    with sqlite3.connect(db_path) as conn:
        conn.execute("""
            INSERT INTO staff_security(username, totp_secret_enc, enabled, last_totp_step)
            VALUES (?, ?, 1, ?)
            ON CONFLICT(username) DO UPDATE SET
                totp_secret_enc=excluded.totp_secret_enc,
                enabled=1, last_totp_step=excluded.last_totp_step,
                updated_at=CURRENT_TIMESTAMP
        """, (username, encrypted, step))
    return True


def verify_totp_detailed(db_path, username, code):
    """Verify a TOTP once and explain whether it was invalid or already consumed.

    A code is intentionally accepted only once per 30-second time step. This
    prevents replay attacks while giving the login UI an actionable message.
    """
    ensure_security_table(db_path)
    with sqlite3.connect(db_path, timeout=10) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT totp_secret_enc, last_totp_step FROM staff_security WHERE username=? COLLATE NOCASE AND enabled=1",
            (username,),
        ).fetchone()
        if not row:
            conn.rollback()
            return "invalid"
        try:
            secret = _fernet().decrypt(row[0].encode("ascii")).decode("utf-8")
        except (InvalidToken, ValueError, RuntimeError):
            conn.rollback()
            return "invalid"
        step = _matching_totp_step(secret, code)
        if step is None:
            conn.rollback()
            return "invalid"
        last_step = int(row[1] if row[1] is not None else -1)
        if step <= last_step:
            conn.rollback()
            return "already_used"
        cursor = conn.execute(
            "UPDATE staff_security SET last_totp_step=?, updated_at=CURRENT_TIMESTAMP "
            "WHERE username=? COLLATE NOCASE AND enabled=1 AND last_totp_step < ?",
            (step, username, step),
        )
        if cursor.rowcount != 1:
            conn.rollback()
            return "already_used"
        conn.commit()
        return "valid"


def verify_totp(db_path, username, code):
    """Backward-compatible boolean TOTP verification helper."""
    return verify_totp_detailed(db_path, username, code) == "valid"


def client_ip_hash():
    try:
        address = getattr(st.context, "ip_address", None)
        if not address:
            return "unknown"
        return hashlib.sha256(("staff-login-ip:" + str(address)).encode()).hexdigest()
    except Exception:
        return "unknown"


def record_staff_ip(db_path, username, ip_hash):
    ensure_security_table(db_path)
    if not ip_hash or ip_hash == "unknown":
        return False
    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT last_ip_hash FROM staff_security WHERE username=? COLLATE NOCASE",
            (username,),
        ).fetchone()
        previous = row[0] if row else ""
        conn.execute(
            "UPDATE staff_security SET last_ip_hash=?, updated_at=CURRENT_TIMESTAMP WHERE username=? COLLATE NOCASE",
            (ip_hash, username),
        )
    return bool(previous and previous != ip_hash)


def send_security_alert(event, username, details):
    host = _setting("SMTP_HOST").strip()
    try:
        port = int(_setting("SMTP_PORT", "465") or "465")
    except (TypeError, ValueError):
        return False
    smtp_user = _setting("SMTP_USERNAME").strip()
    smtp_password = _setting("SMTP_PASSWORD")
    sender = _setting("SMTP_FROM_EMAIL", smtp_user).strip()
    recipient = _setting("SECURITY_ALERT_EMAIL").strip()
    if not all((host, smtp_user, smtp_password, sender, recipient)):
        return False
    message = EmailMessage()
    message["Subject"] = f"[Government AI Platform] Security alert: {event}"
    message["From"] = sender
    message["To"] = recipient
    message.set_content(
        f"Security event: {event}\nAccount: {username or 'unknown'}\n"
        f"Details: {details}\n\nThis is an automated security notification."
    )
    try:
        context = ssl.create_default_context()
        with smtplib.SMTP_SSL(host, port, context=context, timeout=12) as server:
            server.login(smtp_user, smtp_password)
            server.send_message(message)
        return True
    except Exception:
        return False


def _recovery_code_hash(code):
    return hashlib.sha256(("govai-staff-recovery:" + str(code).strip().upper()).encode("utf-8")).hexdigest()


def ensure_recovery_table(db_path):
    with sqlite3.connect(db_path) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS staff_recovery_codes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL COLLATE NOCASE,
                code_hash TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                used_at TEXT
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_staff_recovery_username ON staff_recovery_codes(username)")


def ensure_encrypted_recovery_backup_table(db_path):
    with sqlite3.connect(db_path) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS staff_recovery_code_backups (
                username TEXT PRIMARY KEY COLLATE NOCASE,
                encrypted_codes BLOB NOT NULL,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)


def generate_recovery_codes(db_path, username, count=10):
    """Generate one-time codes and keep an encrypted copy for secure Drive backup."""
    ensure_recovery_table(db_path)
    ensure_encrypted_recovery_backup_table(db_path)
    codes = set()
    while len(codes) < count:
        codes.add(f"{secrets.randbelow(100000000):08d}")
    codes = sorted(codes)
    encrypted_codes = _fernet().encrypt(json.dumps(codes).encode("utf-8"))
    with sqlite3.connect(db_path) as conn:
        conn.execute("DELETE FROM staff_recovery_codes WHERE username=? COLLATE NOCASE", (username,))
        conn.executemany(
            "INSERT INTO staff_recovery_codes(username, code_hash) VALUES (?, ?)",
            [(username, _recovery_code_hash(code)) for code in codes],
        )
        conn.execute(
            """INSERT INTO staff_recovery_code_backups(username, encrypted_codes)
               VALUES (?, ?)
               ON CONFLICT(username) DO UPDATE SET
                 encrypted_codes=excluded.encrypted_codes,
                 updated_at=CURRENT_TIMESTAMP""",
            (username, encrypted_codes),
        )
    return codes




GOOGLE_DRIVE_SCOPES = [
    "https://www.googleapis.com/auth/drive.file",
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",
]
_DRIVE_BACKUP_FOLDER_NAME = "Government AI Platform - 2FA Backups"


def _google_drive_oauth_config():
    """Load the platform owner's OAuth Web Client configuration."""
    raw = _setting("GOOGLE_DRIVE_OAUTH_CLIENT_JSON").strip()
    redirect_uri = _setting("GOOGLE_DRIVE_OAUTH_REDIRECT_URI").strip()
    if not raw:
        raise RuntimeError("Add GOOGLE_DRIVE_OAUTH_CLIENT_JSON to Streamlit Secrets.")
    if not redirect_uri:
        raise RuntimeError("Add GOOGLE_DRIVE_OAUTH_REDIRECT_URI to Streamlit Secrets.")
    try:
        config = json.loads(raw)
        client = config.get("web") or config.get("installed")
        if not isinstance(client, dict) or not client.get("client_id") or not client.get("client_secret"):
            raise ValueError("OAuth client_id/client_secret missing.")
        if redirect_uri not in (client.get("redirect_uris") or []):
            raise ValueError("Redirect URI is not registered in the OAuth client.")
        return config, redirect_uri
    except Exception as exc:
        raise RuntimeError("GOOGLE_DRIVE_OAUTH_CLIENT_JSON is invalid or its redirect URI does not match.") from exc


def google_drive_oauth_configured():
    try:
        _google_drive_oauth_config()
        return True
    except RuntimeError:
        return False


def _ensure_drive_oauth_table(db_path):
    with sqlite3.connect(db_path) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS platform_drive_oauth (
                id INTEGER PRIMARY KEY CHECK(id=1),
                refresh_token_enc BLOB NOT NULL,
                owner_email TEXT NOT NULL DEFAULT '',
                folder_id TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)


def google_drive_oauth_connected(db_path, username=None):
    """Whether the platform-owned Google account has a stored encrypted refresh token."""
    _ensure_drive_oauth_table(db_path)
    with sqlite3.connect(db_path) as conn:
        row = conn.execute("SELECT refresh_token_enc FROM platform_drive_oauth WHERE id=1").fetchone()
    if not row:
        return False
    try:
        _fernet().decrypt(bytes(row[0]))
        return True
    except (InvalidToken, RuntimeError, ValueError):
        return False


def _ensure_drive_oauth_state_table(db_path):
    """Persist short-lived OAuth CSRF state and encrypted PKCE verifier across callbacks."""
    with sqlite3.connect(db_path) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS platform_drive_oauth_state (
                id INTEGER PRIMARY KEY CHECK(id=1),
                state_hash TEXT NOT NULL,
                created_at REAL NOT NULL,
                used INTEGER NOT NULL DEFAULT 0,
                code_verifier_enc BLOB
            )
        """)
        columns = {row[1] for row in conn.execute("PRAGMA table_info(platform_drive_oauth_state)")}
        if "code_verifier_enc" not in columns:
            conn.execute("ALTER TABLE platform_drive_oauth_state ADD COLUMN code_verifier_enc BLOB")


def google_drive_oauth_authorization_url(db_path=None):
    """Create an OAuth URL and persist hashed CSRF state plus encrypted PKCE verifier."""
    from google_auth_oauthlib.flow import Flow
    config, redirect_uri = _google_drive_oauth_config()
    flow = Flow.from_client_config(
        config, scopes=GOOGLE_DRIVE_SCOPES, redirect_uri=redirect_uri,
        autogenerate_code_verifier=True,
    )
    url, state = flow.authorization_url(
        access_type="offline",
        include_granted_scopes="true",
        prompt="consent select_account",
    )
    if db_path:
        _ensure_drive_oauth_state_table(db_path)
        state_hash = hashlib.sha256(state.encode("utf-8")).hexdigest()
        verifier = getattr(flow, "code_verifier", None)
        if not verifier:
            raise RuntimeError("Google OAuth PKCE verifier could not be generated.")
        verifier_enc = _fernet().encrypt(verifier.encode("utf-8"))
        with sqlite3.connect(db_path) as conn:
            conn.execute("""
                INSERT INTO platform_drive_oauth_state
                    (id, state_hash, created_at, used, code_verifier_enc)
                VALUES (1, ?, ?, 0, ?)
                ON CONFLICT(id) DO UPDATE SET state_hash=excluded.state_hash,
                    created_at=excluded.created_at, used=0,
                    code_verifier_enc=excluded.code_verifier_enc
            """, (state_hash, time.time(), verifier_enc))
    return url, state


def google_drive_oauth_complete(db_path, code, returned_state, expected_state=None):
    """Validate one-time CSRF state, restore PKCE verifier, exchange code, and encrypt refresh token."""
    from google_auth_oauthlib.flow import Flow
    if not code or not returned_state:
        raise RuntimeError("Google OAuth state verification failed. Start the connection process again.")
    _ensure_drive_oauth_state_table(db_path)
    supplied_hash = hashlib.sha256(str(returned_state).encode("utf-8")).hexdigest()
    with sqlite3.connect(db_path, timeout=10) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            """SELECT state_hash, created_at, used, code_verifier_enc
               FROM platform_drive_oauth_state WHERE id=1"""
        ).fetchone()
        if (
            not row
            or row[2]
            or time.time() - float(row[1]) > 600
            or time.time() < float(row[1])
            or not secrets.compare_digest(str(row[0]), supplied_hash)
            or not row[3]
        ):
            conn.rollback()
            raise RuntimeError("Google OAuth state or PKCE verifier is missing, invalid, or expired. Start the connection process again.")
        try:
            code_verifier = _fernet().decrypt(bytes(row[3])).decode("utf-8")
        except (InvalidToken, UnicodeDecodeError, RuntimeError, ValueError) as exc:
            conn.rollback()
            raise RuntimeError("Saved Google OAuth PKCE verifier could not be decrypted. Start the connection process again.") from exc
        conn.execute("UPDATE platform_drive_oauth_state SET used=1 WHERE id=1")
        conn.commit()
    config, redirect_uri = _google_drive_oauth_config()
    flow = Flow.from_client_config(
        config, scopes=GOOGLE_DRIVE_SCOPES, state=str(returned_state),
        redirect_uri=redirect_uri, autogenerate_code_verifier=True,
    )
    flow.code_verifier = code_verifier
    flow.fetch_token(code=code)
    credentials = flow.credentials
    if not credentials.refresh_token:
        raise RuntimeError("Google did not return a refresh token. Revoke the previous app grant and reconnect.")
    owner_email = ""
    try:
        from googleapiclient.discovery import build
        info = build("oauth2", "v2", credentials=credentials, cache_discovery=False).userinfo().get().execute()
        owner_email = str(info.get("email", ""))[:254]
    except Exception:
        pass
    encrypted = _fernet().encrypt(credentials.refresh_token.encode("utf-8"))
    _ensure_drive_oauth_table(db_path)
    with sqlite3.connect(db_path) as conn:
        conn.execute("""
            INSERT INTO platform_drive_oauth(id, refresh_token_enc, owner_email, folder_id)
            VALUES (1, ?, ?, '')
            ON CONFLICT(id) DO UPDATE SET refresh_token_enc=excluded.refresh_token_enc,
                owner_email=excluded.owner_email, folder_id='', updated_at=CURRENT_TIMESTAMP
        """, (encrypted, owner_email))
    return owner_email


def google_drive_oauth_owner_email(db_path):
    _ensure_drive_oauth_table(db_path)
    with sqlite3.connect(db_path) as conn:
        row = conn.execute("SELECT owner_email FROM platform_drive_oauth WHERE id=1").fetchone()
    return str(row[0]) if row and row[0] else ""


def google_drive_oauth_disconnect(db_path):
    _ensure_drive_oauth_table(db_path)
    with sqlite3.connect(db_path) as conn:
        conn.execute("DELETE FROM platform_drive_oauth WHERE id=1")


def _google_drive_service(db_path):
    """Build Drive API client using the platform owner's encrypted refresh token."""
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request
    from googleapiclient.discovery import build
    config, _ = _google_drive_oauth_config()
    client = config.get("web") or config.get("installed")
    _ensure_drive_oauth_table(db_path)
    with sqlite3.connect(db_path) as conn:
        row = conn.execute("SELECT refresh_token_enc FROM platform_drive_oauth WHERE id=1").fetchone()
    if not row:
        raise RuntimeError("Platform owner has not connected Google Drive yet.")
    try:
        refresh_token = _fernet().decrypt(bytes(row[0])).decode("utf-8")
    except (InvalidToken, UnicodeDecodeError) as exc:
        raise RuntimeError("Stored Google Drive token cannot be decrypted. Check AUTH_ENCRYPTION_KEY.") from exc
    credentials = Credentials(
        token=None, refresh_token=refresh_token,
        token_uri=client.get("token_uri", "https://oauth2.googleapis.com/token"),
        client_id=client["client_id"], client_secret=client["client_secret"],
        scopes=GOOGLE_DRIVE_SCOPES,
    )
    credentials.refresh(Request())
    return build("drive", "v3", credentials=credentials, cache_discovery=False)


def _drive_backup_folder_id(db_path, drive):
    _ensure_drive_oauth_table(db_path)
    with sqlite3.connect(db_path) as conn:
        row = conn.execute("SELECT folder_id FROM platform_drive_oauth WHERE id=1").fetchone()
    if not row:
        raise RuntimeError("Platform Google Drive is not connected.")
    if row[0]:
        return row[0]
    escaped = _DRIVE_BACKUP_FOLDER_NAME.replace("\\", "\\\\").replace("'", "\\'")
    found = drive.files().list(
        q=f"name='{escaped}' and mimeType='application/vnd.google-apps.folder' and trashed=false",
        pageSize=10, fields="files(id,name)",
    ).execute().get("files", [])
    if len(found) > 1:
        raise RuntimeError("Multiple platform backup folders were found. Remove duplicates in Google Drive.")
    if found:
        folder_id = found[0]["id"]
    else:
        folder_id = drive.files().create(
            body={"name": _DRIVE_BACKUP_FOLDER_NAME, "mimeType": "application/vnd.google-apps.folder"},
            fields="id",
        ).execute()["id"]
    with sqlite3.connect(db_path) as conn:
        conn.execute("UPDATE platform_drive_oauth SET folder_id=?, updated_at=CURRENT_TIMESTAMP WHERE id=1", (folder_id,))
    return folder_id


def _drive_backup_filename(username):
    """Opaque per-account filename; usernames are never exposed in Drive."""
    return hashlib.sha256(
        ("govai-recovery-backup:" + str(username).casefold()).encode("utf-8")
    ).hexdigest() + ".enc"


def _find_drive_backup(drive, folder_id, username):
    name = _drive_backup_filename(username)
    escaped_name = name.replace("\\", "\\\\").replace("'", "\\'")
    escaped_folder = str(folder_id).replace("\\", "\\\\").replace("'", "\\'")
    response = drive.files().list(
        q=f"name='{escaped_name}' and '{escaped_folder}' in parents and trashed=false",
        fields="files(id,name)", pageSize=3,
    ).execute()
    return response.get("files", [])


def _download_drive_backup(drive, file_id):
    from googleapiclient.http import MediaIoBaseDownload
    output = io.BytesIO()
    downloader = MediaIoBaseDownload(output, drive.files().get_media(fileId=file_id))
    done = False
    while not done:
        _, done = downloader.next_chunk()
    return output.getvalue()


def _upload_drive_backup(drive, folder_id, username, encrypted_blob):
    from googleapiclient.http import MediaIoBaseUpload
    found = _find_drive_backup(drive, folder_id, username)
    if len(found) > 1:
        raise RuntimeError("Multiple encrypted backups exist for this account in the platform backup folder.")
    media = MediaIoBaseUpload(io.BytesIO(bytes(encrypted_blob)), mimetype="application/octet-stream", resumable=False)
    if found:
        file_id = found[0]["id"]
        drive.files().update(fileId=file_id, media_body=media).execute()
    else:
        file_id = drive.files().create(
            body={"name": _drive_backup_filename(username), "parents": [folder_id]},
            media_body=media, fields="id",
        ).execute()["id"]
    return file_id


def google_drive_service_account_ready():
    """Compatibility shim for older UI references; now checks personal-Gmail OAuth configuration."""
    return google_drive_oauth_configured()


def _decrypt_and_validate_recovery_backup(encrypted_blob, expected_count=10):
    """Decrypt and validate an encrypted recovery list (10 initially, then 0-9 remaining)."""
    try:
        decoded = _fernet().decrypt(bytes(encrypted_blob)).decode("utf-8")
        codes = json.loads(decoded)
    except (InvalidToken, UnicodeDecodeError, json.JSONDecodeError, TypeError, ValueError) as exc:
        raise ValueError("Encrypted recovery backup could not be decrypted or parsed.") from exc
    valid_items = (
        isinstance(codes, list)
        and 0 <= len(codes) <= 10
        and all(isinstance(code, str) and re.fullmatch(r"\d{8}", code) for code in codes)
        and len(set(codes)) == len(codes)
    )
    if not valid_items or (expected_count is not None and len(codes) != expected_count):
        expected = "between 0 and 10" if expected_count is None else f"exactly {expected_count}"
        raise ValueError(f"Recovery backup must contain {expected} unique 8-digit codes.")
    return codes


def verify_local_recovery_backup(db_path, username):
    """Return the number of valid codes in this account's encrypted local backup."""
    ensure_encrypted_recovery_backup_table(db_path)
    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT encrypted_codes FROM staff_recovery_code_backups WHERE username=? COLLATE NOCASE",
            (str(username),),
        ).fetchone()
    if not row:
        raise RuntimeError("No encrypted recovery-code backup exists for this account.")
    return len(_decrypt_and_validate_recovery_backup(row[0], expected_count=None))


def sync_recovery_codes_to_drive(db_path, username):
    """Upload this user's encrypted backup to the platform owner's personal Google Drive and verify read-back."""
    ensure_encrypted_recovery_backup_table(db_path)
    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT encrypted_codes FROM staff_recovery_code_backups WHERE username=? COLLATE NOCASE",
            (str(username),),
        ).fetchone()
    if not row:
        return False
    local_codes = _decrypt_and_validate_recovery_backup(row[0], expected_count=None)
    try:
        drive = _google_drive_service(db_path)
        folder_id = _drive_backup_folder_id(db_path, drive)
        file_id = _upload_drive_backup(drive, folder_id, username, row[0])
        remote_blob = _download_drive_backup(drive, file_id)
        remote_codes = _decrypt_and_validate_recovery_backup(remote_blob, expected_count=None)
        if set(remote_codes) != set(local_codes):
            raise ValueError("The uploaded Drive backup does not match the local recovery-code set.")
        return True
    except Exception as exc:
        logging.warning("Encrypted platform-owner Google Drive backup failed: %s", type(exc).__name__)
        raise RuntimeError(
            f"Google Drive backup upload or verification failed ({type(exc).__name__}). "
            "Check the OAuth owner connection, token permissions and Google Drive quota."
        ) from exc


def read_drive_encrypted_recovery_backup(db_path, username):
    """Return the original encrypted .enc bytes for this account after validating them."""
    try:
        drive = _google_drive_service(db_path)
        folder_id = _drive_backup_folder_id(db_path, drive)
        found = _find_drive_backup(drive, folder_id, username)
        if not found:
            raise RuntimeError("No encrypted recovery backup was found for this account.")
        if len(found) != 1:
            raise RuntimeError("Multiple matching encrypted backups were found. Contact the platform administrator.")
        encrypted_blob = _download_drive_backup(drive, found[0]["id"])
        _decrypt_and_validate_recovery_backup(encrypted_blob, expected_count=None)
        return bytes(encrypted_blob)
    except RuntimeError:
        raise
    except Exception as exc:
        logging.warning(
            "Encrypted .enc download failed for account %s: %s",
            str(username)[:80], type(exc).__name__,
        )
        raise RuntimeError(
            f"Google Drive backup could not be downloaded or validated ({type(exc).__name__})."
        ) from exc


def read_drive_recovery_backup(db_path, username):
    """Download and decrypt the account's encrypted backup from the platform Shared Drive.

    Returns validated recovery codes to the trusted server-side caller only.
    The caller must enforce fresh administrator re-authentication before revealing them.
    """
    try:
        drive = _google_drive_service(db_path)
        folder_id = _drive_backup_folder_id(db_path, drive)
        found = _find_drive_backup(drive, folder_id, username)
        if not found:
            raise RuntimeError("No encrypted recovery backup was found for this account.")
        if len(found) != 1:
            raise RuntimeError("Multiple matching encrypted backups were found. Contact the platform administrator.")
        encrypted_blob = _download_drive_backup(drive, found[0]["id"])
        return _decrypt_and_validate_recovery_backup(encrypted_blob, expected_count=None)
    except RuntimeError:
        raise
    except Exception as exc:
        logging.warning(
            "Encrypted personal Google Drive backup download/decryption failed for account %s: %s",
            str(username)[:80], type(exc).__name__,
        )
        raise RuntimeError(
            f"Google Drive backup could not be downloaded or decrypted ({type(exc).__name__})."
        ) from exc


def _consume_drive_backup_code_locked(db_path, username, code):
    """Consume a Drive recovery code and synchronously update the encrypted remote backup."""
    value = str(code).strip()
    if re.fullmatch(r"\d{8}", value) is None:
        return False
    try:
        drive = _google_drive_service(db_path)
        folder_id = _drive_backup_folder_id(db_path, drive)
        found = _find_drive_backup(drive, folder_id, username)
        if not found:
            return False
        if len(found) > 1:
            raise RuntimeError("Multiple encrypted backups exist for this account in the platform Drive folder.")
        file_id = found[0]["id"]
        encrypted_blob = _download_drive_backup(drive, file_id)
        codes = _decrypt_and_validate_recovery_backup(encrypted_blob, expected_count=None)
        if not any(secrets.compare_digest(item, value) for item in codes):
            return False
        remaining = [item for item in codes if not secrets.compare_digest(item, value)]
        encrypted_remaining = _fernet().encrypt(json.dumps(remaining).encode("utf-8"))
        from googleapiclient.http import MediaIoBaseUpload
        media = MediaIoBaseUpload(
            io.BytesIO(encrypted_remaining), mimetype="application/octet-stream", resumable=False
        )
        drive.files().update(fileId=file_id, media_body=media, ).execute()
        check = _download_drive_backup(drive, file_id)
        if _decrypt_and_validate_recovery_backup(check, expected_count=None) != remaining:
            raise RuntimeError("Google Drive recovery backup read-back verification failed.")
    except RuntimeError:
        raise
    except Exception as exc:
        logging.warning("Encrypted personal Google Drive recovery-code update failed: %s", type(exc).__name__)
        raise RuntimeError(
            f"Google Drive recovery backup could not be updated and verified ({type(exc).__name__})."
        ) from exc

    ensure_recovery_table(db_path)
    ensure_encrypted_recovery_backup_table(db_path)
    with sqlite3.connect(db_path, timeout=10) as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.executemany(
            "INSERT OR IGNORE INTO staff_recovery_codes(username, code_hash) VALUES (?, ?)",
            [(username, _recovery_code_hash(item)) for item in codes],
        )
        cursor = conn.execute(
            """UPDATE staff_recovery_codes SET used_at=CURRENT_TIMESTAMP
               WHERE username=? COLLATE NOCASE AND code_hash=? AND used_at IS NULL""",
            (username, _recovery_code_hash(value)),
        )
        if cursor.rowcount != 1:
            conn.rollback()
            return False
        conn.execute(
            """INSERT INTO staff_recovery_code_backups(username, encrypted_codes)
               VALUES (?, ?)
               ON CONFLICT(username) DO UPDATE SET encrypted_codes=excluded.encrypted_codes,
                 updated_at=CURRENT_TIMESTAMP""",
            (username, encrypted_remaining),
        )
        conn.commit()
    return True



# Recovery-email and recovery-code helpers used by the login and account-security UI.
def is_recovery_email_available(db_path, email, username=None):
    """Return True when no other account has verified this recovery email."""
    ensure_security_table(db_path)
    normalized = str(email or "").strip().lower()
    if not normalized:
        return False
    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            """SELECT 1 FROM staff_security
               WHERE lower(trim(recovery_email))=?
                 AND recovery_email_verified=1
                 AND lower(username)<>lower(?)
               LIMIT 1""",
            (normalized, str(username or "")),
        ).fetchone()
    return row is None


def set_recovery_email(db_path, username, email):
    """Save a verified recovery email, enforcing uniqueness across accounts."""
    ensure_security_table(db_path)
    normalized = str(email or "").strip().lower()
    if not normalized or re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", normalized) is None:
        return False
    try:
        with sqlite3.connect(db_path, timeout=10) as conn:
            conn.execute(
                """INSERT INTO staff_security
                   (username, totp_secret_enc, enabled, recovery_email, recovery_email_verified)
                   VALUES (?, '', 0, ?, 1)
                   ON CONFLICT(username) DO UPDATE SET
                     recovery_email=excluded.recovery_email,
                     recovery_email_verified=1,
                     updated_at=CURRENT_TIMESTAMP""",
                (username, normalized),
            )
        return True
    except sqlite3.IntegrityError:
        return False


def get_staff_by_recovery_email(db_path, email):
    """Return (username, role) only for one active account with a verified email."""
    ensure_security_table(db_path)
    normalized = str(email or "").strip().lower()
    if not normalized:
        return None, None
    with sqlite3.connect(db_path) as conn:
        rows = conn.execute(
            """SELECT u.username, u.role
               FROM staff_security s
               JOIN app_users u ON u.username=s.username COLLATE NOCASE
               WHERE lower(trim(s.recovery_email))=?
                 AND s.recovery_email_verified=1 AND u.active=1
               LIMIT 2""",
            (normalized,),
        ).fetchall()
    if len(rows) != 1:
        return None, None
    return str(rows[0][0]), str(rows[0][1])


def _send_mail_message(subject, recipient, body):
    host = _setting("SMTP_HOST").strip()
    try:
        port = int(_setting("SMTP_PORT", "465") or "465")
    except (TypeError, ValueError):
        logging.warning("SMTP configuration has an invalid port.")
        return False
    smtp_user = _setting("SMTP_USERNAME").strip()
    smtp_password = _setting("SMTP_PASSWORD")
    sender = _setting("SMTP_FROM_EMAIL", smtp_user).strip()
    if not all((host, smtp_user, smtp_password, sender, recipient)):
        logging.warning("SMTP email delivery is not configured completely.")
        return False
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = sender
    message["To"] = recipient
    message.set_content(body)
    try:
        context = ssl.create_default_context()
        if port == 465:
            with smtplib.SMTP_SSL(host, port, context=context, timeout=15) as server:
                server.login(smtp_user, smtp_password)
                server.send_message(message)
        else:
            with smtplib.SMTP(host, port, timeout=15) as server:
                server.ehlo()
                server.starttls(context=context)
                server.ehlo()
                server.login(smtp_user, smtp_password)
                server.send_message(message)
        return True
    except Exception as exc:
        logging.warning("SMTP delivery failed: %s", type(exc).__name__)
        return False


def send_recovery_email_code(email, code):
    """Send a short-lived verification/login code to a recovery email."""
    return _send_mail_message(
        "[Government AI Platform] Recovery email verification code",
        str(email).strip(),
        f"Your Government AI Platform verification code is: {code}\\n\\n"
        "This code expires in 10 minutes. If you did not request it, ignore this email.",
    )


def send_smtp_test_email(recipient):
    """Send an administrator-requested SMTP configuration test."""
    return _send_mail_message(
        "[Government AI Platform] SMTP test",
        str(recipient).strip(),
        "This is a test email from Government AI Platform. SMTP delivery is working.",
    )


def consume_backup_code(db_path, username, code):
    """Atomically consume one unused local 8-digit recovery code."""
    value = str(code or "").strip()
    if re.fullmatch(r"\d{8}", value) is None:
        return False
    ensure_recovery_table(db_path)
    code_hash = _recovery_code_hash(value)
    with sqlite3.connect(db_path, timeout=10) as conn:
        conn.execute("BEGIN IMMEDIATE")
        cursor = conn.execute(
            """UPDATE staff_recovery_codes SET used_at=CURRENT_TIMESTAMP
               WHERE username=? COLLATE NOCASE AND code_hash=? AND used_at IS NULL""",
            (username, code_hash),
        )
        if cursor.rowcount != 1:
            conn.rollback()
            return False
        conn.commit()
    return True


def consume_drive_backup_code(db_path, username, code):
    """Serialize remote recovery-code consumption to prevent simultaneous reuse."""
    with _drive_recovery_lock:
        return _consume_drive_backup_code_locked(db_path, username, code)


# Passkey / WebAuthn support (Face ID, Android biometrics, Windows Hello).
def _passkey_config():
    rp_id = _setting("PASSKEY_RP_ID").strip().lower()
    origin = _setting("PASSKEY_ORIGIN").strip().rstrip("/")
    rp_name = _setting("PASSKEY_RP_NAME", "Government AI Platform").strip()
    if not rp_id or not origin:
        raise RuntimeError("Configure PASSKEY_RP_ID and PASSKEY_ORIGIN in Streamlit Secrets.")
    from urllib.parse import urlparse
    parsed = urlparse(origin)
    if parsed.scheme != "https" or not parsed.hostname or parsed.hostname.lower() != rp_id:
        raise RuntimeError("PASSKEY_ORIGIN must be the HTTPS origin for PASSKEY_RP_ID.")
    return rp_id, origin, rp_name


def ensure_passkey_tables(db_path):
    with sqlite3.connect(db_path) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS staff_passkeys (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL COLLATE NOCASE,
                credential_id BLOB NOT NULL UNIQUE,
                public_key BLOB NOT NULL,
                sign_count INTEGER NOT NULL DEFAULT 0,
                transports TEXT NOT NULL DEFAULT '[]',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                last_used_at TEXT
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_staff_passkeys_user ON staff_passkeys(username)")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS staff_passkey_challenges (
                username TEXT PRIMARY KEY COLLATE NOCASE,
                challenge TEXT NOT NULL,
                purpose TEXT NOT NULL,
                created_at REAL NOT NULL
            )
        """)


def passkey_enabled(db_path, username):
    ensure_passkey_tables(db_path)
    with sqlite3.connect(db_path) as conn:
        return conn.execute(
            "SELECT 1 FROM staff_passkeys WHERE username=? COLLATE NOCASE LIMIT 1",
            (username,),
        ).fetchone() is not None


def passkey_count(db_path, username):
    ensure_passkey_tables(db_path)
    with sqlite3.connect(db_path) as conn:
        return int(conn.execute(
            "SELECT COUNT(*) FROM staff_passkeys WHERE username=? COLLATE NOCASE",
            (username,),
        ).fetchone()[0])


def _passkey_save_challenge(db_path, username, challenge, purpose):
    ensure_passkey_tables(db_path)
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """INSERT INTO staff_passkey_challenges(username,challenge,purpose,created_at)
               VALUES(?,?,?,?) ON CONFLICT(username) DO UPDATE SET
               challenge=excluded.challenge,purpose=excluded.purpose,created_at=excluded.created_at""",
            (username, challenge, purpose, time.time()),
        )


def _passkey_take_challenge(db_path, username, purpose):
    ensure_passkey_tables(db_path)
    with sqlite3.connect(db_path, timeout=10) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT challenge,created_at,purpose FROM staff_passkey_challenges WHERE username=? COLLATE NOCASE",
            (username,),
        ).fetchone()
        if not row or row[2] != purpose or time.time() - float(row[1]) > 300 or time.time() < float(row[1]):
            conn.execute("DELETE FROM staff_passkey_challenges WHERE username=? COLLATE NOCASE", (username,))
            conn.commit()
            return None
        conn.execute("DELETE FROM staff_passkey_challenges WHERE username=? COLLATE NOCASE", (username,))
        conn.commit()
        return row[0]


def passkey_registration_options(db_path, username):
    import json
    from webauthn import generate_registration_options
    from webauthn.helpers import options_to_json
    from webauthn.helpers.structs import (
        AuthenticatorSelectionCriteria, PublicKeyCredentialDescriptor,
        ResidentKeyRequirement, UserVerificationRequirement,
    )
    rp_id, _origin, rp_name = _passkey_config()
    # Cross-device QR sign-in requires a discoverable (resident) credential.
    # PREFERRED can silently create a non-discoverable credential on some
    # authenticators, which then appears as "No passkeys available" on a phone.
    ensure_passkey_tables(db_path)
    with sqlite3.connect(db_path) as conn:
        existing = conn.execute(
            "SELECT credential_id FROM staff_passkeys WHERE username=? COLLATE NOCASE",
            (username,),
        ).fetchall()
    options = generate_registration_options(
        rp_id=rp_id,
        rp_name=rp_name,
        user_id=hashlib.sha256(str(username).casefold().encode("utf-8")).digest(),
        user_name=str(username),
        user_display_name=str(username),
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.REQUIRED,
            user_verification=UserVerificationRequirement.REQUIRED,
        ),
        exclude_credentials=[
            PublicKeyCredentialDescriptor(id=bytes(row[0])) for row in existing
        ],
    )
    _passkey_save_challenge(db_path, username, __import__("base64").urlsafe_b64encode(options.challenge).decode("ascii").rstrip("="), "register")
    return options_to_json(options)


def passkey_finish_registration(db_path, username, credential_json):
    import json, base64
    from webauthn import verify_registration_response
    _rp_id, origin, _rp_name = _passkey_config()
    challenge_text = _passkey_take_challenge(db_path, username, "register")
    if not challenge_text:
        raise RuntimeError("Passkey registration challenge expired. Start again.")
    expected_challenge = base64.urlsafe_b64decode(challenge_text + "=" * (-len(challenge_text) % 4))
    try:
        credential = json.loads(credential_json) if isinstance(credential_json, str) else credential_json
        verification = verify_registration_response(
            credential=credential,
            expected_challenge=expected_challenge,
            expected_rp_id=_rp_id,
            expected_origin=origin,
            require_user_verification=True,
        )
        transports = credential.get("response", {}).get("transports", [])
        with sqlite3.connect(db_path) as conn:
            conn.execute(
                """INSERT INTO staff_passkeys(username,credential_id,public_key,sign_count,transports)
                   VALUES(?,?,?,?,?)""",
                (username, verification.credential_id, verification.credential_public_key,
                 verification.sign_count, json.dumps(transports[:8])),
            )
        return True
    except Exception as exc:
        logging.warning("Passkey registration failed: %s", type(exc).__name__)
        raise RuntimeError("Passkey registration could not be verified. Try again on this device.") from exc


def passkey_authentication_options(db_path, username):
    from webauthn import generate_authentication_options
    from webauthn.helpers import options_to_json
    from webauthn.helpers.structs import PublicKeyCredentialDescriptor, UserVerificationRequirement
    rp_id, _origin, _rp_name = _passkey_config()
    ensure_passkey_tables(db_path)
    with sqlite3.connect(db_path) as conn:
        rows = conn.execute(
            "SELECT credential_id FROM staff_passkeys WHERE username=? COLLATE NOCASE",
            (username,),
        ).fetchall()
    if not rows:
        raise RuntimeError("No passkey is registered for this account.")
    options = generate_authentication_options(
        rp_id=rp_id,
        allow_credentials=[PublicKeyCredentialDescriptor(id=bytes(row[0])) for row in rows],
        user_verification=UserVerificationRequirement.REQUIRED,
    )
    challenge = __import__("base64").urlsafe_b64encode(options.challenge).decode("ascii").rstrip("=")
    _passkey_save_challenge(db_path, username, challenge, "authenticate")
    return options_to_json(options)


def passkey_finish_authentication(db_path, username, credential_json):
    import json
    from webauthn import verify_authentication_response
    _rp_id, origin, _rp_name = _passkey_config()
    challenge_text = _passkey_take_challenge(db_path, username, "authenticate")
    if not challenge_text:
        raise RuntimeError("Passkey sign-in challenge expired. Start again.")
    import base64
    expected_challenge = base64.urlsafe_b64decode(challenge_text + "=" * (-len(challenge_text) % 4))
    try:
        credential = json.loads(credential_json) if isinstance(credential_json, str) else credential_json
        raw_id = __import__("base64").urlsafe_b64decode(credential.get("rawId", "") + "=" * (-len(credential.get("rawId", "")) % 4))
        ensure_passkey_tables(db_path)
        with sqlite3.connect(db_path) as conn:
            row = conn.execute(
                """SELECT id,public_key,sign_count FROM staff_passkeys
                   WHERE username=? COLLATE NOCASE AND credential_id=?""",
                (username, raw_id),
            ).fetchone()
        if not row:
            raise ValueError("Credential is not registered to this account.")
        verification = verify_authentication_response(
            credential=credential,
            expected_challenge=expected_challenge,
            expected_rp_id=_rp_id,
            expected_origin=origin,
            credential_public_key=bytes(row[1]),
            credential_current_sign_count=int(row[2]),
            require_user_verification=True,
        )
        with sqlite3.connect(db_path) as conn:
            conn.execute(
                "UPDATE staff_passkeys SET sign_count=?,last_used_at=CURRENT_TIMESTAMP WHERE id=?",
                (verification.new_sign_count, row[0]),
            )
        return True
    except Exception as exc:
        logging.warning("Passkey authentication failed: %s", type(exc).__name__)
        raise RuntimeError("Passkey verification failed. Use your Authenticator app instead.") from exc


def remove_passkeys(db_path, username):
    ensure_passkey_tables(db_path)
    with sqlite3.connect(db_path) as conn:
        conn.execute("DELETE FROM staff_passkeys WHERE username=? COLLATE NOCASE", (username,))
        conn.execute("DELETE FROM staff_passkey_challenges WHERE username=? COLLATE NOCASE", (username,))
