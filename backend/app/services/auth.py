"""User accounts and login sessions, stored in SQLite (data/app.db).

* Passwords are never stored: only a salted scrypt hash (Python's hashlib, no extra library).
* "Forgot password" creates a random one-time reset token, valid for 30 minutes. Only its
  SHA-256 hash is stored; using it sets the new password and logs out every session.
* A login creates a random session token. The browser keeps it in an httpOnly cookie (page
  scripts cannot read it); the database keeps only its SHA-256 hash, so a leaked database file
  does not give anyone a working session.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import threading
import time
import uuid
from pathlib import Path

SESSION_SECONDS = 14 * 24 * 3600        # "Keep me signed in": 14 days
SHORT_SESSION_SECONDS = 12 * 3600       # otherwise: until the browser closes, at most 12 hours
RESET_SECONDS = 30 * 60          # a password-reset link works for 30 minutes
RESET_LIMIT = 3                  # at most 3 reset links per account ...
RESET_WINDOW_SECONDS = 15 * 60   # ... every 15 minutes (stops someone flooding an inbox)
MIN_PASSWORD = 8
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class AuthError(Exception):
    """A problem the user can fix (wrong password, email taken...). `status` is the HTTP code."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, salt_hex, digest_hex = stored.split("$")
        digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt_hex), n=2**14, r=8, p=1, dklen=32)
        return hmac.compare_digest(digest.hex(), digest_hex)
    except (ValueError, TypeError):
        return False


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _clean_email(email: str) -> str:
    email = (email or "").strip().lower()
    if not EMAIL_RE.match(email) or len(email) > 200:
        raise AuthError("Please enter a valid email address.")
    return email


# Typos of the big email providers ("gmoul.com", "hotmial.com", "gmail.con"). The address format
# alone cannot catch them, and an account on a mistyped address can never receive its
# password-reset email. Mirrored in the frontend (src/lib/emailTypos.ts) to suggest a fix.
EMAIL_PROVIDERS = (
    "gmail.com", "googlemail.com", "yahoo.com", "yahoo.co.in", "yahoo.co.uk", "ymail.com",
    "outlook.com", "hotmail.com", "live.com", "msn.com", "icloud.com", "me.com", "aol.com",
    "protonmail.com", "proton.me", "zoho.com", "yandex.com", "gmx.com", "rediffmail.com",
)
TLD_TYPOS = {"con": "com", "cmo": "com", "cm": "com", "co": "com", "om": "com", "comm": "com",
             "coom": "com", "c0m": "com", "vom": "com", "xom": "com", "ocm": "com", "cpm": "com"}


def _edit_distance(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def email_typo_suggestion(email: str) -> str | None:
    """'pooja@gmoul.com' -> 'pooja@gmail.com'; None when the domain looks intended."""
    local, _, domain = (email or "").strip().lower().rpartition("@")
    if not local or domain in EMAIL_PROVIDERS:
        return None
    name, _, rest = domain.partition(".")
    fixed_rest = TLD_TYPOS.get(rest, rest)
    best: tuple[int, str] | None = None
    for known in EMAIL_PROVIDERS:
        kname, _, krest = known.partition(".")
        if fixed_rest != krest:
            continue  # e.g. yahoo.de is a real provider domain, not a typo of yahoo.com
        d = _edit_distance(name, kname)
        if d == 0 and rest != krest:   # gmail.con
            return f"{local}@{known}"
        if 0 < d <= (1 if len(kname) <= 4 else 2) and (best is None or d < best[0]):
            best = (d, known)          # gmoul.com, hotmial.com
    return f"{local}@{best[1]}" if best else None


def _check_new_email(email: str) -> str:
    """For a NEW address (sign up, change of email): valid format, no provider typo, and a
    provider from settings.allowed_email_domains (empty list = any domain)."""
    from app.config import settings

    email = _clean_email(email)
    fix = email_typo_suggestion(email)
    if fix:
        raise AuthError(f"Did you mean {fix}? '{email.split('@')[1]}' looks like a typo.")
    allowed = [d.strip().lower() for d in settings.allowed_email_domains if d.strip()]
    if allowed and email.split("@")[1] not in allowed:
        raise AuthError("Please use an email from a supported provider: " + ", ".join(allowed) + ".")
    return email


def _clean_name(name: str) -> str:
    name = " ".join((name or "").split())
    if not 1 <= len(name) <= 80:
        raise AuthError("Please enter your name (up to 80 characters).")
    return name


def _check_password(password: str) -> None:
    if len(password or "") < MIN_PASSWORD:
        raise AuthError(f"The password must be at least {MIN_PASSWORD} characters.")


class UserStore:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock, self._db:
            self._db.executescript("""
                CREATE TABLE IF NOT EXISTS users (
                    id TEXT PRIMARY KEY,
                    email TEXT NOT NULL UNIQUE,
                    name TEXT NOT NULL,
                    password_hash TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sessions (
                    token_hash TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    expires_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS password_resets (
                    token_hash TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    created_at REAL NOT NULL,
                    expires_at REAL NOT NULL
                );
            """)

    @staticmethod
    def _public(row) -> dict:
        return {"id": row["id"], "email": row["email"], "name": row["name"],
                "created_at": row["created_at"]}

    # ---------------------------------------------------------------- create / read
    def count(self) -> int:
        with self._lock:
            return self._db.execute("SELECT COUNT(*) FROM users").fetchone()[0]

    def register(self, name: str, email: str, password: str) -> dict:
        name, email = _clean_name(name), _check_new_email(email)
        _check_password(password)
        user_id = uuid.uuid4().hex[:16]
        with self._lock, self._db:
            if self._db.execute("SELECT 1 FROM users WHERE email = ?", (email,)).fetchone():
                raise AuthError("An account with this email already exists. Log in instead.", 409)
            self._db.execute(
                "INSERT INTO users (id, email, name, password_hash, created_at) VALUES (?, ?, ?, ?, ?)",
                (user_id, email, name, hash_password(password), time.time()))
        return self.get(user_id)

    def get(self, user_id: str) -> dict | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return self._public(row) if row else None

    def authenticate(self, email: str, password: str) -> dict:
        with self._lock:
            row = self._db.execute("SELECT * FROM users WHERE email = ?",
                                   ((email or "").strip().lower(),)).fetchone()
        if not row or not verify_password(password or "", row["password_hash"]):
            raise AuthError("Wrong email or password.", 401)  # same message: don't reveal which
        return self._public(row)

    # ---------------------------------------------------------------- sessions
    def create_session(self, user_id: str, seconds: int = SESSION_SECONDS) -> str:
        token = secrets.token_urlsafe(32)
        with self._lock, self._db:
            self._db.execute("DELETE FROM sessions WHERE expires_at < ?", (time.time(),))
            self._db.execute("INSERT INTO sessions (token_hash, user_id, expires_at) VALUES (?, ?, ?)",
                             (_token_hash(token), user_id, time.time() + seconds))
        return token

    def user_for_token(self, token: str | None) -> dict | None:
        if not token:
            return None
        with self._lock:
            row = self._db.execute(
                "SELECT users.* FROM sessions JOIN users ON users.id = sessions.user_id "
                "WHERE sessions.token_hash = ? AND sessions.expires_at > ?",
                (_token_hash(token), time.time())).fetchone()
        return self._public(row) if row else None

    def end_session(self, token: str | None) -> None:
        if token:
            with self._lock, self._db:
                self._db.execute("DELETE FROM sessions WHERE token_hash = ?", (_token_hash(token),))

    # ---------------------------------------------------------------- forgot password
    def create_reset(self, email: str) -> tuple[dict, str] | None:
        """A one-time reset token for the account with this email, or None when there is no
        such account or too many links were requested recently. The caller must answer the
        same way in every case, so nobody can find out which emails have accounts."""
        try:
            email = _clean_email(email)
        except AuthError:
            return None
        now = time.time()
        token = secrets.token_urlsafe(32)
        with self._lock, self._db:
            self._db.execute("DELETE FROM password_resets WHERE expires_at < ?", (now,))
            row = self._db.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
            if not row:
                return None
            recent = self._db.execute(
                "SELECT COUNT(*) FROM password_resets WHERE user_id = ? AND created_at > ?",
                (row["id"], now - RESET_WINDOW_SECONDS)).fetchone()[0]
            if recent >= RESET_LIMIT:
                return None
            self._db.execute(
                "INSERT INTO password_resets (token_hash, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
                (_token_hash(token), row["id"], now, now + RESET_SECONDS))
        return self._public(row), token

    def _reset_row(self, token: str | None):
        if not token:
            return None
        return self._db.execute(
            "SELECT * FROM password_resets WHERE token_hash = ? AND expires_at > ?",
            (_token_hash(token), time.time())).fetchone()

    def reset_is_valid(self, token: str | None) -> bool:
        with self._lock:
            return self._reset_row(token) is not None

    def reset_password(self, token: str, new_password: str) -> dict:
        """Set a new password with a reset token. The token (and any other reset tokens of the
        account) stop working, and every session is logged out."""
        _check_password(new_password)
        with self._lock, self._db:
            row = self._reset_row(token)
            if not row:
                raise AuthError("This reset link is invalid or has expired. Request a new one.", 400)
            user_id = row["user_id"]
            self._db.execute("UPDATE users SET password_hash = ? WHERE id = ?",
                             (hash_password(new_password), user_id))
            self._db.execute("DELETE FROM password_resets WHERE user_id = ?", (user_id,))
            self._db.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        return self.get(user_id)

    # ---------------------------------------------------------------- update / delete
    def update(self, user_id: str, current_password: str, name: str | None = None,
               email: str | None = None, new_password: str | None = None,
               keep_token: str | None = None) -> dict:
        """Change name/email/password. Requires the current password. A password change logs
        out every other session (other browsers/devices)."""
        with self._lock:
            row = self._db.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if not row:
            raise AuthError("Account not found.", 404)
        if not verify_password(current_password or "", row["password_hash"]):
            raise AuthError("Your current password is not correct.", 403)
        fields: dict[str, str] = {}
        if name is not None and _clean_name(name) != row["name"]:
            fields["name"] = _clean_name(name)
        if email is not None and _clean_email(email) != row["email"]:
            fields["email"] = _check_new_email(email)
        if new_password:
            _check_password(new_password)
            fields["password_hash"] = hash_password(new_password)
        if fields:
            with self._lock, self._db:
                if "email" in fields and self._db.execute(
                        "SELECT 1 FROM users WHERE email = ? AND id != ?", (fields["email"], user_id)).fetchone():
                    raise AuthError("Another account already uses this email.", 409)
                sets = ", ".join(f"{k} = ?" for k in fields)
                self._db.execute(f"UPDATE users SET {sets} WHERE id = ?", (*fields.values(), user_id))
                if "password_hash" in fields:
                    self._db.execute("DELETE FROM sessions WHERE user_id = ? AND token_hash != ?",
                                     (user_id, _token_hash(keep_token or "")))
        return self.get(user_id)

    def delete(self, user_id: str, current_password: str) -> None:
        with self._lock:
            row = self._db.execute("SELECT password_hash FROM users WHERE id = ?", (user_id,)).fetchone()
        if not row:
            raise AuthError("Account not found.", 404)
        if not verify_password(current_password or "", row["password_hash"]):
            raise AuthError("Your password is not correct.", 403)
        with self._lock, self._db:
            self._db.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
            self._db.execute("DELETE FROM password_resets WHERE user_id = ?", (user_id,))
            self._db.execute("DELETE FROM users WHERE id = ?", (user_id,))
