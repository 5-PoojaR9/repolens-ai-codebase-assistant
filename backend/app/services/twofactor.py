"""Two-factor authentication with an authenticator app (TOTP, RFC 6238).

The account and the app share a random secret once (by scanning a QR code). From then on both
compute the same 6-digit code from the secret and the current time: the code changes every 30
seconds, so a stolen password alone is no longer enough to sign in. Google Authenticator,
Microsoft Authenticator, Authy and 1Password all use this standard. Only Python's standard
library is needed (hmac + sha1); the QR code is drawn by `segno`.

Backup codes are for a lost phone: 10 one-time codes shown once when 2FA is turned on. Only
their SHA-256 hashes are stored.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import io
import re
import secrets
import struct
import time
from urllib.parse import quote

ISSUER = "RepoLens"
STEP_SECONDS = 30      # a new code every 30 seconds
DIGITS = 6
WINDOW = 1             # also accept the code just before / after: phone clocks drift a little
BACKUP_CODES = 10
_BACKUP_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"   # no 0/o, 1/l/i: easy to type from paper


def new_secret() -> str:
    """160 random bits, base32 (what authenticator apps expect)."""
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def code_at(secret: str, step: int) -> str:
    """The code for one 30-second time step (HOTP of the step counter, RFC 4226)."""
    key = base64.b32decode(secret.upper() + "=" * (-len(secret) % 8))
    digest = hmac.new(key, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = int.from_bytes(digest[offset:offset + 4], "big") & 0x7FFFFFFF
    return str(number % 10**DIGITS).zfill(DIGITS)


def current_step(now: float | None = None) -> int:
    return int((time.time() if now is None else now) // STEP_SECONDS)


def matching_step(secret: str, code: str, now: float | None = None) -> int | None:
    """The time step whose code was typed (now, or one step either side), else None."""
    code = re.sub(r"\D", "", code or "")
    if len(code) != DIGITS:
        return None
    step = current_step(now)
    found = None
    for s in range(step - WINDOW, step + WINDOW + 1):   # check all, so the time taken reveals nothing
        if hmac.compare_digest(code_at(secret, s), code):
            found = s
    return found


def setup_uri(secret: str, email: str) -> str:
    """The otpauth:// link inside the QR code: the app reads the secret, issuer and account."""
    label = quote(f"{ISSUER}:{email}", safe=":")
    return f"otpauth://totp/{label}?secret={secret}&issuer={quote(ISSUER)}&digits={DIGITS}&period={STEP_SECONDS}"


def qr_svg(text: str) -> str:
    """The QR code as an SVG image (shown with <img>, so it can't run anything)."""
    import segno

    buf = io.BytesIO()
    segno.make(text, error="m").save(buf, kind="svg", scale=5, border=2, dark="#111111", light="#ffffff")
    return buf.getvalue().decode()


def new_backup_codes() -> list[str]:
    """10 one-time codes like 'k7rm-x2pd'."""
    def one() -> str:
        raw = "".join(secrets.choice(_BACKUP_ALPHABET) for _ in range(8))
        return f"{raw[:4]}-{raw[4:]}"
    return [one() for _ in range(BACKUP_CODES)]


def normalise_backup(code: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (code or "").lower())


def backup_hash(user_id: str, code: str) -> str:
    return hashlib.sha256(f"{user_id}:{normalise_backup(code)}".encode()).hexdigest()


def looks_like_totp(code: str) -> bool:
    return bool(re.fullmatch(r"\s*\d{3}\s*-?\s*\d{3}\s*", code or ""))
