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




def _google_drive_service_account_config():
    """Load the platform-owned Google service account and backup folder settings."""
    raw = _setting("GOOGLE_DRIVE_SERVICE_ACCOUNT_JSON").strip()
    folder_id = _setting("GOOGLE_DRIVE_BACKUP_FOLDER_ID").strip()
    if not raw:
        raise RuntimeError(
            "Google Drive Service Account is not configured. Add "
            "GOOGLE_DRIVE_SERVICE_ACCOUNT_JSON to Streamlit Secrets."
        )
    if not folder_id:
        raise RuntimeError(
            "Set GOOGLE_DRIVE_BACKUP_FOLDER_ID to the folder ID in the platform Shared Drive."
        )
    try:
        info = json.loads(raw)
        required = ("client_email", "private_key", "token_uri")
        if info.get("type") != "service_account" or not all(info.get(k) for k in required):
            raise ValueError("Not a complete service-account key.")
        return info, folder_id
    except Exception as exc:
        raise RuntimeError(
            "GOOGLE_DRIVE_SERVICE_ACCOUNT_JSON is not a valid Google service-account key."
        ) from exc


def google_drive_service_account_ready():
    """Return whether the server-side Service Account configuration is present and valid."""
    try:
        _google_drive_service_account_config()
        return True
    except RuntimeError:
        return False


def _google_drive_service():
    """Build a server-side Drive client; end users never authorize Google."""
    from google.oauth2 import service_account
    from googleapiclient.discovery import build

    info, folder_id = _google_drive_service_account_config()
    credentials = service_account.Credentials.from_service_account_info(
        info,
        scopes=["https://www.googleapis.com/auth/drive"],
    )
    drive = build("drive", "v3", credentials=credentials, cache_discovery=False)
    return drive, folder_id


def _drive_backup_filename(username):
    """Opaque per-account name; usernames are never exposed in Drive filenames."""
    return hashlib.sha256(
        ("govai-recovery-backup:" + str(username).casefold()).encode("utf-8")
    ).hexdigest() + ".enc"


def _find_drive_backup(drive, folder_id, username):
    name = _drive_backup_filename(username)
    escaped_name = name.replace("\\\\", "\\\\\\\\").replace("'", "\\\\'")
    escaped_folder = str(folder_id).replace("\\\\", "\\\\\\\\").replace("'", "\\\\'")
    response = drive.files().list(
        q=f"name='{escaped_name}' and '{escaped_folder}' in parents and trashed=false",
        fields="files(id,name)",
        pageSize=3,
        corpora="allDrives",
        supportsAllDrives=True,
        includeItemsFromAllDrives=True,
    ).execute()
    return response.get("files", [])


def _download_drive_backup(drive, file_id):
    from googleapiclient.http import MediaIoBaseDownload

    output = io.BytesIO()
    downloader = MediaIoBaseDownload(
        output, drive.files().get_media(fileId=file_id, supportsAllDrives=True)
    )
    done = False
    while not done:
        _, done = downloader.next_chunk()
    return output.getvalue()


def _upload_drive_backup(drive, folder_id, username, encrypted_blob):
    from googleapiclient.http import MediaIoBaseUpload

    found = _find_drive_backup(drive, folder_id, username)
    if len(found) > 1:
        raise RuntimeError("Multiple encrypted backups exist for this account in the backup folder.")
    media = MediaIoBaseUpload(
        io.BytesIO(bytes(encrypted_blob)),
        mimetype="application/octet-stream",
        resumable=False,
    )
    if found:
        file_id = found[0]["id"]
        drive.files().update(
            fileId=file_id,
            media_body=media,
            supportsAllDrives=True,
        ).execute()
    else:
        created = drive.files().create(
            body={"name": _drive_backup_filename(username), "parents": [folder_id]},
            media_body=media,
            fields="id",
            supportsAllDrives=True,
        ).execute()
        file_id = created["id"]
    return file_id


def google_drive_oauth_connected(db_path, username):
    """Backward-compatible name: connection is now platform-wide, not per-user OAuth."""
    return google_drive_service_account_ready()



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
    """Upload this user's encrypted backup to the platform Shared Drive and verify read-back."""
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
        drive, folder_id = _google_drive_service()
        file_id = _upload_drive_backup(drive, folder_id, username, row[0])
        remote_blob = _download_drive_backup(drive, file_id)
        remote_codes = _decrypt_and_validate_recovery_backup(remote_blob, expected_count=None)
        if set(remote_codes) != set(local_codes):
            raise ValueError("The uploaded Drive backup does not match the local recovery-code set.")
        return True
    except Exception as exc:
        logging.warning("Encrypted Service Account Drive backup failed: %s", type(exc).__name__)
        raise RuntimeError(
            f"Google Drive backup upload or verification failed ({type(exc).__name__}). "
            "Check the Shared Drive membership and folder permissions."
        ) from exc


def read_drive_recovery_backup(db_path, username):
    """Download and decrypt the account's encrypted backup from the platform Shared Drive.

    Returns validated recovery codes to the trusted server-side caller only.
    The caller must enforce fresh administrator re-authentication before revealing them.
    """
    try:
        drive, folder_id = _google_drive_service()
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
            "Encrypted Shared Drive backup download/decryption failed for account %s: %s",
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
        drive, folder_id = _google_drive_service()
        found = _find_drive_backup(drive, folder_id, username)
        if not found:
            return False
        if len(found) > 1:
            raise RuntimeError("Multiple encrypted backups exist for this account in the Shared Drive.")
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
        drive.files().update(fileId=file_id, media_body=media, supportsAllDrives=True).execute()
        check = _download_drive_backup(drive, file_id)
        if _decrypt_and_validate_recovery_backup(check, expected_count=None) != remaining:
            raise RuntimeError("Google Drive recovery backup read-back verification failed.")
    except RuntimeError:
        raise
    except Exception as exc:
        logging.warning("Encrypted Shared Drive recovery-code update failed: %s", type(exc).__name__)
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
