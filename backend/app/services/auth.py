"""User accounts and login sessions, stored in SQLite (data/app.db).

* Passwords are never stored: only a salted scrypt hash (Python's hashlib, no extra library).
* "Forgot password" creates a random one-time reset token, valid for 30 minutes. Only its
  SHA-256 hash is stored; using it sets the new password and logs out every session.
* Email verification: a new account starts unverified and cannot log in until its owner types
  the 6-digit code emailed to them. That proves the inbox exists and belongs to them. A code
  works for 90 seconds and allows 5 wrong tries; only its hash is stored. Changing the email
  makes the account unverified again, and a reset link (which also proves the inbox) verifies it.
  Sign-ups that are never verified (fake or mistyped addresses) are deleted after 24 hours.
* Ten wrong passwords for one email block sign-in to it for up to 15 minutes. A password-reset
  link still works and lifts the block, so a stranger guessing can't keep the owner out.
* Two-factor authentication (optional, per account): after the password, a 6-digit code from an
  authenticator app (TOTP, see twofactor.py) or a one-time backup code. Its secret is stored
  encrypted (Fernet, key in data/app_secret.key). A used code can't be used again, a sign-in
  allows 5 wrong codes, and 10 wrong codes in 15 minutes block 2FA sign-in for that account.
  A password reset does not switch it off: the code is still needed afterwards.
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

from app.services import twofactor

SESSION_SECONDS = 14 * 24 * 3600        # "Keep me signed in": 14 days
SHORT_SESSION_SECONDS = 12 * 3600       # otherwise: until the browser closes, at most 12 hours
RESET_SECONDS = 30 * 60          # a password-reset link works for 30 minutes
RESET_LIMIT = 3                  # at most 3 reset links per account ...
RESET_WINDOW_SECONDS = 15 * 60   # ... every 15 minutes (stops someone flooding an inbox)
CODE_SECONDS = 90               # a verification code works for 90 seconds
CODE_ATTEMPTS = 5               # wrong tries allowed per code
CODE_LIMIT = 5                  # at most 5 codes per account ...
CODE_WINDOW_SECONDS = 15 * 60   # ... every 15 minutes
LOGIN_ATTEMPTS = 10             # wrong passwords allowed per email ...
LOGIN_WINDOW_SECONDS = 15 * 60  # ... every 15 minutes (stops password guessing)
CHALLENGE_SECONDS = 5 * 60      # after the password: 5 minutes to type the authenticator code
CHALLENGE_ATTEMPTS = 5          # wrong codes allowed per sign-in ...
TWO_FACTOR_ATTEMPTS = 10        # ... and per account every 15 minutes
MIN_PASSWORD = 8
MIN_DIFFERENT_CHARS = 4         # refuses "aaaaaaaa" and "12121212"
# Long enough, but among the first ones anybody would guess.
COMMON_PASSWORDS = frozenset("""
    password password1 password12 password123 password@123 passw0rd p@ssw0rd p@ssword pass1234 pass@123
    12345678 123456789 1234567890 87654321 987654321 0123456789 11223344 12344321 123123123 1q2w3e4r 1qaz2wsx
    qwertyui qwertyuiop qwerty12 qwerty123 asdfghjk asdfghjkl abcdefgh abcd1234 abc12345 abc@1234 a1b2c3d4
    iloveyou sunshine princess football baseball superman welcome1 welcome123 welcome@123 admin123 admin1234
    admin@123 test1234 letmein1 letmein123 changeme changeme123 india123 india@123 repolens repolens1 repolens123
""".split())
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


def _code_hash(user_id: str, code: str) -> str:
    # The account id is mixed in, so the same code for two accounts gives different hashes.
    return hashlib.sha256(f"{user_id}:{code}".encode()).hexdigest()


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
    if len(set(password.lower())) < MIN_DIFFERENT_CHARS or password.lower() in COMMON_PASSWORDS:
        raise AuthError("That password is too easy to guess. Try a few random words together.")


class UserStore:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        self._login_tries: dict[str, list[float]] = {}  # email -> times of recent wrong passwords
        self._code_tries: dict[str, list[float]] = {}   # user id -> times of recent wrong 2FA codes
        self._key_file = path.parent / "app_secret.key"
        self._fernet = None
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
                CREATE TABLE IF NOT EXISTS backup_codes (
                    code_hash TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS login_challenges (
                    token_hash TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    expires_at REAL NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    remember INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS email_codes (
                    code_hash TEXT NOT NULL,
                    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    created_at REAL NOT NULL,
                    expires_at REAL NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0
                );
            """)
            columns = {r["name"] for r in self._db.execute("PRAGMA table_info(users)")}
            if "verified" not in columns:
                # Accounts made before verification existed (DEFAULT 1) are asked for a code below;
                # new accounts are inserted with verified = 0.
                self._db.execute("ALTER TABLE users ADD COLUMN verified INTEGER NOT NULL DEFAULT 1")
            if "verified_at" not in columns:
                # When the email was FIRST verified. NULL = never: such a sign-up is deleted after
                # 24 hours. (An email change makes `verified` 0 again but keeps this, so a real
                # account that is re-confirming a new address is never deleted.)
                self._db.execute("ALTER TABLE users ADD COLUMN verified_at REAL")
                self._db.execute("UPDATE users SET verified_at = created_at WHERE verified = 1")
            for column, kind in (("totp_secret", "TEXT"), ("totp_pending", "TEXT"),
                                 ("totp_last_step", "INTEGER NOT NULL DEFAULT 0")):
                if column not in columns:  # two-factor authentication (all empty = off)
                    self._db.execute(f"ALTER TABLE users ADD COLUMN {column} {kind}")
            if self._db.execute("PRAGMA user_version").fetchone()[0] < 1:
                # Once: accounts from before verification never proved their email (verified_at is
                # simply created_at). They type a code at their next sign-in. verified_at stays, so
                # the cleanup of fake sign-ups never deletes them.
                self._db.execute("UPDATE users SET verified = 0 WHERE verified = 1 AND verified_at = created_at")
                self._db.execute("PRAGMA user_version = 1")

    @staticmethod
    def _public(row) -> dict:
        return {"id": row["id"], "email": row["email"], "name": row["name"],
                "created_at": row["created_at"], "verified": bool(row["verified"]),
                "two_factor": bool(row["totp_secret"])}

    # ---------------------------------------------------------------- create / read
    def count(self) -> int:
        with self._lock:
            return self._db.execute("SELECT COUNT(*) FROM users").fetchone()[0]

    def register(self, name: str, email: str, password: str) -> dict:
        """A new, unverified account. Signing up again with the email of an account that was
        never verified replaces it: nobody proved they own that inbox, so it must not block
        the real owner from signing up. An account that only has to confirm its email once more
        (changed email, older than verification) is never replaced."""
        name, email = _clean_name(name), _check_new_email(email)
        _check_password(password)
        user_id = uuid.uuid4().hex[:16]
        with self._lock, self._db:
            old = self._db.execute("SELECT id, verified_at FROM users WHERE email = ?", (email,)).fetchone()
            if old and old["verified_at"] is not None:
                raise AuthError("An account with this email already exists. Log in instead.", 409)
            if old:
                user_id = old["id"]
                self._db.execute("UPDATE users SET name = ?, password_hash = ?, created_at = ? WHERE id = ?",
                                 (name, hash_password(password), time.time(), user_id))
                self._db.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
            else:
                self._db.execute(
                    "INSERT INTO users (id, email, name, password_hash, created_at, verified) "
                    "VALUES (?, ?, ?, ?, ?, 0)",
                    (user_id, email, name, hash_password(password), time.time()))
        return self.get(user_id)

    def get(self, user_id: str) -> dict | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return self._public(row) if row else None

    def authenticate(self, email: str, password: str) -> dict:
        email = (email or "").strip().lower()
        with self._lock:
            # Counted before the password is checked, so many guesses at once can't slip through,
            # and for unknown emails too, so the block doesn't reveal who has an account.
            now = time.time()
            self._login_tries = {e: t for e, t in self._login_tries.items()
                                 if t[-1] > now - LOGIN_WINDOW_SECONDS}
            tries = [t for t in self._login_tries.get(email, []) if t > now - LOGIN_WINDOW_SECONDS]
            if len(tries) >= LOGIN_ATTEMPTS:
                raise AuthError("Too many wrong passwords. Wait 15 minutes, or use "
                                "\"Forgot password\" to sign in now.", 429)
            self._login_tries[email] = [*tries, now]
            row = self._db.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        if not row or not verify_password(password or "", row["password_hash"]):
            raise AuthError("Wrong email or password.", 401)  # same message: don't reveal which
        with self._lock:
            self._login_tries.pop(email, None)
        return self._public(row)

    # ---------------------------------------------------------------- email verification
    def create_code(self, user_id: str) -> str | None:
        """A new 6-digit code for this account, or None when it may not get one right now:
        already verified, the last code is still valid (wait for it to expire), or too many
        codes were sent recently (stops someone flooding an inbox)."""
        now = time.time()
        code = f"{secrets.randbelow(10**6):06d}"
        with self._lock, self._db:
            row = self._db.execute("SELECT verified FROM users WHERE id = ?", (user_id,)).fetchone()
            if not row or row["verified"]:
                return None
            self._db.execute("DELETE FROM email_codes WHERE created_at < ?", (now - CODE_WINDOW_SECONDS,))
            recent = self._db.execute(
                "SELECT COUNT(*), MAX(expires_at) FROM email_codes WHERE user_id = ?", (user_id,)).fetchone()
            if recent[0] >= CODE_LIMIT or (recent[1] or 0) > now:
                return None
            self._db.execute(
                "INSERT INTO email_codes (code_hash, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
                (_code_hash(user_id, code), user_id, now, now + CODE_SECONDS))
        return code

    def user_by_email(self, email: str) -> dict | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM users WHERE email = ?",
                                   ((email or "").strip().lower(),)).fetchone()
        return self._public(row) if row else None

    def verify_email(self, email: str, code: str) -> dict:
        """Check the code typed for this email. Right: the account is verified. Wrong: one of
        the code's 5 tries is used up."""
        code = "".join(ch for ch in (code or "") if ch.isdigit())
        now = time.time()
        with self._lock, self._db:
            user = self._db.execute("SELECT * FROM users WHERE email = ?",
                                    ((email or "").strip().lower(),)).fetchone()
            if user and user["verified"]:
                return self._public(user)
            latest = user and self._db.execute(
                "SELECT rowid, * FROM email_codes WHERE user_id = ? ORDER BY created_at DESC LIMIT 1",
                (user["id"],)).fetchone()
            if not latest or latest["expires_at"] <= now:
                raise AuthError("This code has expired. Click \"Send a new code\".", 400)
            if latest["attempts"] >= CODE_ATTEMPTS:
                raise AuthError("Too many wrong tries. Click \"Send a new code\".", 429)
            wrong = not hmac.compare_digest(_code_hash(user["id"], code), latest["code_hash"])
            if wrong:
                # Saved before the error is raised: raising inside this block would roll it back.
                self._db.execute("UPDATE email_codes SET attempts = attempts + 1 WHERE rowid = ?",
                                 (latest["rowid"],))
            else:
                self._db.execute("UPDATE users SET verified = 1, verified_at = COALESCE(verified_at, ?) "
                                 "WHERE id = ?", (now, user["id"]))
                self._db.execute("DELETE FROM email_codes WHERE user_id = ?", (user["id"],))
        if wrong:
            left = CODE_ATTEMPTS - latest["attempts"] - 1
            raise AuthError(f"That code is not correct. {left} {'try' if left == 1 else 'tries'} left."
                            if left else "Too many wrong tries. Click \"Send a new code\".", 400)
        return self.get(user["id"])

    def last_code_sent_at(self, email: str, within_seconds: float) -> float | None:
        """When the latest code was sent to this still-unverified account, if that was within
        the last `within_seconds`; otherwise None."""
        with self._lock:
            row = self._db.execute(
                "SELECT MAX(email_codes.created_at) FROM email_codes JOIN users ON users.id = email_codes.user_id "
                "WHERE users.email = ? AND users.verified = 0",
                ((email or "").strip().lower(),)).fetchone()
        sent = row[0] if row else None
        return sent if sent and sent > time.time() - within_seconds else None

    def count_verified(self) -> int:
        with self._lock:
            return self._db.execute("SELECT COUNT(*) FROM users WHERE verified_at IS NOT NULL").fetchone()[0]

    def delete_unverified(self, older_than_seconds: float) -> int:
        """Delete sign-ups whose email was never verified and that are older than this (fake or
        mistyped addresses). Accounts that were verified once are never touched."""
        cutoff = time.time() - older_than_seconds
        with self._lock, self._db:
            ids = [r[0] for r in self._db.execute(
                "SELECT id FROM users WHERE verified = 0 AND verified_at IS NULL AND created_at < ?", (cutoff,))]
            for table in ("sessions", "password_resets", "email_codes", "backup_codes", "login_challenges"):
                self._db.executemany(f"DELETE FROM {table} WHERE user_id = ?", [(i,) for i in ids])
            self._db.executemany("DELETE FROM users WHERE id = ?", [(i,) for i in ids])
        return len(ids)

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
            # The link arrived in the inbox, which proves the address too: verified.
            self._db.execute("UPDATE users SET password_hash = ?, verified = 1, "
                             "verified_at = COALESCE(verified_at, ?) WHERE id = ?",
                             (hash_password(new_password), time.time(), user_id))
            self._db.execute("DELETE FROM password_resets WHERE user_id = ?", (user_id,))
            self._db.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
            email = self._db.execute("SELECT email FROM users WHERE id = ?", (user_id,)).fetchone()["email"]
            self._login_tries.pop(email, None)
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
        fields: dict[str, object] = {}
        if name is not None and _clean_name(name) != row["name"]:
            fields["name"] = _clean_name(name)
        if email is not None and _clean_email(email) != row["email"]:
            fields["email"] = _check_new_email(email)
            fields["verified"] = 0  # the new address must be confirmed at the next sign-in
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
            self._db.execute("DELETE FROM email_codes WHERE user_id = ?", (user_id,))
            self._db.execute("DELETE FROM backup_codes WHERE user_id = ?", (user_id,))
            self._db.execute("DELETE FROM login_challenges WHERE user_id = ?", (user_id,))
            self._db.execute("DELETE FROM users WHERE id = ?", (user_id,))

    # ---------------------------------------------------------------- two-factor authentication
    def _box(self):
        """Fernet encryption for 2FA secrets; the key is created once next to app.db."""
        if self._fernet is None:
            from cryptography.fernet import Fernet

            if not self._key_file.exists():
                self._key_file.write_bytes(Fernet.generate_key())
            self._fernet = Fernet(self._key_file.read_bytes().strip())
        return self._fernet

    def _seal(self, secret: str) -> str:
        return self._box().encrypt(secret.encode()).decode()

    def _open(self, sealed: str) -> str:
        return self._box().decrypt(sealed.encode()).decode()

    def _user_row(self, user_id: str, password: str | None = None):
        with self._lock:
            row = self._db.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if not row:
            raise AuthError("Account not found.", 404)
        if password is not None and not verify_password(password or "", row["password_hash"]):
            raise AuthError("Your password is not correct.", 403)
        return row

    def two_factor_enabled(self, user_id: str) -> bool:
        with self._lock:
            row = self._db.execute("SELECT totp_secret FROM users WHERE id = ?", (user_id,)).fetchone()
        return bool(row and row["totp_secret"])

    def start_two_factor(self, user_id: str, password: str) -> dict:
        """Step 1 of turning 2FA on: a new secret for the app to scan. Nothing changes for
        signing in until a code from the app proves it was set up (enable_two_factor)."""
        row = self._user_row(user_id, password)
        if row["totp_secret"]:
            raise AuthError("Two-factor authentication is already on.", 409)
        secret = twofactor.new_secret()
        with self._lock, self._db:
            self._db.execute("UPDATE users SET totp_pending = ? WHERE id = ?", (self._seal(secret), user_id))
        uri = twofactor.setup_uri(secret, row["email"])
        return {"secret": secret, "uri": uri, "qr_svg": twofactor.qr_svg(uri)}

    def enable_two_factor(self, user_id: str, code: str, keep_token: str | None = None) -> list[str]:
        """Step 2: the first code from the app. Right: 2FA is on, other devices are signed out,
        and the 10 backup codes are returned (the only time they are shown)."""
        row = self._user_row(user_id)
        if row["totp_secret"]:
            raise AuthError("Two-factor authentication is already on.", 409)
        if not row["totp_pending"]:
            raise AuthError("Start again: scan a new QR code.", 400)
        secret = self._open(row["totp_pending"])
        step = twofactor.matching_step(secret, code)
        if step is None:
            raise AuthError("That code is not correct. Check the time on your phone and type the newest code.", 400)
        codes = twofactor.new_backup_codes()
        with self._lock, self._db:
            self._db.execute("UPDATE users SET totp_secret = totp_pending, totp_pending = NULL, totp_last_step = ? "
                             "WHERE id = ?", (step, user_id))
            self._db.execute("DELETE FROM backup_codes WHERE user_id = ?", (user_id,))
            self._db.executemany("INSERT INTO backup_codes (code_hash, user_id) VALUES (?, ?)",
                                 [(twofactor.backup_hash(user_id, c), user_id) for c in codes])
            self._db.execute("DELETE FROM sessions WHERE user_id = ? AND token_hash != ?",
                             (user_id, _token_hash(keep_token or "")))
        return codes

    def disable_two_factor(self, user_id: str, password: str, code: str) -> dict:
        """Turn 2FA off: needs the password AND a code (app or backup), so someone at an
        unlocked computer can't switch it off with the password alone."""
        self._user_row(user_id, password)
        self._check_second_factor(user_id, code)
        with self._lock, self._db:
            self._db.execute("UPDATE users SET totp_secret = NULL, totp_pending = NULL, totp_last_step = 0 "
                             "WHERE id = ?", (user_id,))
            self._db.execute("DELETE FROM backup_codes WHERE user_id = ?", (user_id,))
            self._db.execute("DELETE FROM login_challenges WHERE user_id = ?", (user_id,))
        return self.get(user_id)

    def backup_codes_left(self, user_id: str) -> int:
        with self._lock:
            return self._db.execute("SELECT COUNT(*) FROM backup_codes WHERE user_id = ?", (user_id,)).fetchone()[0]

    def _check_second_factor(self, user_id: str, code: str) -> str:
        """Accept an app code (not one already used) or an unused backup code. Wrong codes count
        against the account: 10 in 15 minutes and it must wait. Returns "app" or "backup"."""
        now = time.time()
        with self._lock:
            tries = [t for t in self._code_tries.get(user_id, []) if t > now - LOGIN_WINDOW_SECONDS]
            if len(tries) >= TWO_FACTOR_ATTEMPTS:
                raise AuthError("Too many wrong codes. Wait 15 minutes and try again.", 429)
        row = self._user_row(user_id)
        if not row["totp_secret"]:
            raise AuthError("Two-factor authentication is not on for this account.", 400)
        used, reused = None, False
        with self._lock, self._db:
            if twofactor.looks_like_totp(code):
                step = twofactor.matching_step(self._open(row["totp_secret"]), code, now)
                if step is not None and step > row["totp_last_step"]:   # each code works once
                    self._db.execute("UPDATE users SET totp_last_step = ? WHERE id = ?", (step, user_id))
                    used = "app"
                reused = step is not None and not used
            else:
                gone = self._db.execute("DELETE FROM backup_codes WHERE code_hash = ? AND user_id = ?",
                                        (twofactor.backup_hash(user_id, code), user_id)).rowcount
                used = "backup" if gone else None
            if used:
                self._code_tries.pop(user_id, None)
            else:
                self._code_tries[user_id] = [*tries, now]
        if reused:
            raise AuthError("That code was already used. Wait for the next code in your app.", 400)
        if not used:
            raise AuthError("That code is not correct.", 400)
        return used

    def create_challenge(self, user_id: str, remember: bool = False) -> str:
        """The password was right and 2FA is on: a short-lived token for the code step. It is
        not a session: it opens nothing except /api/auth/two-factor."""
        token = secrets.token_urlsafe(32)
        now = time.time()
        with self._lock, self._db:
            self._db.execute("DELETE FROM login_challenges WHERE expires_at < ?", (now,))
            self._db.execute("INSERT INTO login_challenges (token_hash, user_id, expires_at, remember) "
                             "VALUES (?, ?, ?, ?)", (_token_hash(token), user_id, now + CHALLENGE_SECONDS, int(remember)))
        return token

    def finish_challenge(self, token: str, code: str) -> tuple[dict, bool, str]:
        """Check the code typed after the password. Returns (user, remember, "app"|"backup")."""
        with self._lock:
            row = self._db.execute("SELECT * FROM login_challenges WHERE token_hash = ? AND expires_at > ?",
                                   (_token_hash(token or ""), time.time())).fetchone()
        if not row or row["attempts"] >= CHALLENGE_ATTEMPTS:
            raise AuthError("This sign-in has expired. Enter your email and password again.", 401)
        try:
            used = self._check_second_factor(row["user_id"], code)
        except AuthError:
            with self._lock, self._db:
                self._db.execute("UPDATE login_challenges SET attempts = attempts + 1 WHERE token_hash = ?",
                                 (row["token_hash"],))
            raise
        with self._lock, self._db:
            self._db.execute("DELETE FROM login_challenges WHERE token_hash = ?", (row["token_hash"],))
        return self.get(row["user_id"]), bool(row["remember"]), used
