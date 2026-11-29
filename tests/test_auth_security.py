import json
import sqlite3

import pyotp
import pytest
from cryptography.fernet import Fernet

import auth_security


@pytest.fixture
def security_env(monkeypatch, tmp_path):
    key = Fernet.generate_key().decode('ascii')
    monkeypatch.setenv('AUTH_ENCRYPTION_KEY', key)
    return str(tmp_path / 'security-tests.sqlite3'), key


def test_generate_recovery_codes_creates_ten_unique_eight_digit_codes(security_env):
    db_path, _ = security_env
    codes = auth_security.generate_recovery_codes(db_path, 'alice')
    assert len(codes) == 10
    assert len(set(codes)) == 10
    assert all(len(code) == 8 and code.isdigit() for code in codes)
    assert auth_security.verify_local_recovery_backup(db_path, 'alice') == 10


def test_uploaded_encrypted_backup_decrypts_and_validates(security_env):
    db_path, _ = security_env
    expected = auth_security.generate_recovery_codes(db_path, 'alice')
    with sqlite3.connect(db_path) as conn:
        encrypted = conn.execute(
            'SELECT encrypted_codes FROM staff_recovery_code_backups WHERE username=?',
            ('alice',),
        ).fetchone()[0]
    assert auth_security._decrypt_and_validate_recovery_backup(encrypted, 10) == expected


def test_recovery_backups_are_account_scoped(security_env):
    db_path, _ = security_env
    alice_codes = auth_security.generate_recovery_codes(db_path, 'alice')
    bob_codes = auth_security.generate_recovery_codes(db_path, 'bob')
    assert set(alice_codes).isdisjoint(set(bob_codes))
    assert auth_security.verify_local_recovery_backup(db_path, 'alice') == 10
    assert auth_security.verify_local_recovery_backup(db_path, 'bob') == 10


@pytest.mark.parametrize('payload', [
    ['1234567'], ['123456789'], ['abcdefgh'],
    ['12345678', '12345678'], 'not-a-list',
    {'recovery_codes': ['12345678']}, ['12345678'] * 11,
])
def test_rejects_invalid_recovery_payloads(security_env, payload):
    _, key = security_env
    encrypted = Fernet(key.encode('ascii')).encrypt(json.dumps(payload).encode('utf-8'))
    with pytest.raises(ValueError):
        auth_security._decrypt_and_validate_recovery_backup(encrypted, expected_count=None)


def test_rejects_tampered_and_wrong_key_backup(security_env):
    _, key = security_env
    encrypted = Fernet(key.encode('ascii')).encrypt(b'["12345678"]')
    with pytest.raises(ValueError):
        auth_security._decrypt_and_validate_recovery_backup(encrypted[:-2] + b'xx', None)
    other_key_blob = Fernet(Fernet.generate_key()).encrypt(b'["12345678"]')
    with pytest.raises(ValueError):
        auth_security._decrypt_and_validate_recovery_backup(other_key_blob, None)


def test_authenticator_code_cannot_be_replayed(security_env):
    db_path, _ = security_env
    secret = auth_security.new_totp_secret()
    code = pyotp.TOTP(secret).now()
    assert auth_security.enable_totp(db_path, 'alice', secret, code)
    assert auth_security.verify_totp_detailed(db_path, 'alice', code) == 'already_used'


def test_authenticator_rejects_invalid_code(security_env):
    db_path, _ = security_env
    secret = auth_security.new_totp_secret()
    valid_code = pyotp.TOTP(secret).now()
    assert auth_security.enable_totp(db_path, 'alice', secret, valid_code)
    invalid_code = '000000' if valid_code != '000000' else '999999'
    assert auth_security.verify_totp_detailed(db_path, 'alice', invalid_code) == 'invalid'


def test_missing_encryption_key_fails_closed(monkeypatch):
    monkeypatch.delenv('AUTH_ENCRYPTION_KEY', raising=False)
    with pytest.raises(RuntimeError, match='AUTH_ENCRYPTION_KEY'):
        auth_security._fernet()

def test_authenticator_accepts_the_next_time_step_after_setup(monkeypatch, security_env):
    db_path, _ = security_env
    secret = auth_security.new_totp_secret()
    first_time = 1_700_000_000
    monkeypatch.setattr(auth_security.time, "time", lambda: first_time)
    first_code = pyotp.TOTP(secret).at(first_time)
    assert auth_security.enable_totp(db_path, "alice", secret, first_code)

    # The setup code is consumed. A fresh code in the following 30-second
    # window must be accepted for a sensitive action such as code generation.
    next_time = first_time + 30
    monkeypatch.setattr(auth_security.time, "time", lambda: next_time)
    next_code = pyotp.TOTP(secret).at(next_time)
    assert auth_security.verify_totp_detailed(db_path, "alice", next_code) == "valid"
    assert auth_security.verify_totp_detailed(db_path, "alice", next_code) == "already_used"


def test_google_drive_oauth_config_requires_exact_registered_redirect(monkeypatch):
    client = {
        "web": {
            "client_id": "example.apps.googleusercontent.com",
            "client_secret": "not-a-real-secret",
            "redirect_uris": ["https://example.streamlit.app"],
        }
    }
    monkeypatch.setenv("GOOGLE_DRIVE_OAUTH_CLIENT_JSON", json.dumps(client))
    monkeypatch.setenv("GOOGLE_DRIVE_OAUTH_REDIRECT_URI", "https://example.streamlit.app")
    assert auth_security.google_drive_oauth_configured()
    monkeypatch.setenv("GOOGLE_DRIVE_OAUTH_REDIRECT_URI", "https://wrong.streamlit.app")
    assert not auth_security.google_drive_oauth_configured()


def test_platform_drive_refresh_token_is_encrypted_at_rest(security_env):
    db_path, key = security_env
    auth_security._ensure_drive_oauth_table(db_path)
    refresh_token = "sample-refresh-token-do-not-store-plaintext"
    encrypted = Fernet(key.encode("ascii")).encrypt(refresh_token.encode("utf-8"))
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO platform_drive_oauth(id,refresh_token_enc,owner_email) VALUES(1,?,?)",
            (encrypted, "backup-owner@example.com"),
        )
        stored = conn.execute(
            "SELECT refresh_token_enc FROM platform_drive_oauth WHERE id=1"
        ).fetchone()[0]
    assert refresh_token.encode("utf-8") not in bytes(stored)
    assert Fernet(key.encode("ascii")).decrypt(bytes(stored)).decode("utf-8") == refresh_token
    assert auth_security.google_drive_oauth_connected(db_path)
