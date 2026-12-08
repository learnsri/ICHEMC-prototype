"""HMAC ticket tokens, single-use reset tokens and TOTP helpers."""
import hashlib
import hmac
import secrets

import pyotp
from flask import current_app

ISSUER = "IChemC Demo"


def sha256_hex(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def ticket_token(registration_id, user_id):
    """Deterministic opaque token derived from the server secret; never stored raw."""
    key = current_app.config["SECRET_KEY"].encode("utf-8")
    msg = f"ticket:{registration_id}:{user_id}".encode("utf-8")
    return hmac.new(key, msg, hashlib.sha256).hexdigest()


def ticket_hash(raw):
    return sha256_hex(raw)


def new_reset_token():
    raw = secrets.token_urlsafe(32)
    return raw, sha256_hex(raw)


def new_code(prefix, n=4):
    return f"{prefix}-{secrets.token_hex(n).upper()}"


def new_totp_secret():
    return pyotp.random_base32()


def totp_uri(secret, email):
    return pyotp.TOTP(secret).provisioning_uri(name=email, issuer_name=ISSUER)


def totp_ok(secret, code):
    code = (code or "").strip().replace(" ", "")
    return bool(secret) and code.isdigit() and len(code) == 6 and pyotp.TOTP(secret).verify(code, valid_window=1)
