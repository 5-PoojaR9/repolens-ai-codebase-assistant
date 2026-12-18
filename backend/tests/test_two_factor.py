"""Two-factor authentication with an authenticator app (TOTP) and backup codes."""
import sqlite3

import pytest
from fastapi.testclient import TestClient

import app.main as main
from app.services import repo_store as rs
from app.services import twofactor
from app.services.auth import UserStore
from helpers import signup_verified

EMAIL, PASSWORD = "abc@example.com", "secret-pass-1"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(rs.settings, "data_dir", tmp_path)
    monkeypatch.setattr(main, "store", rs.RepoStore(tmp_path))
    monkeypatch.setattr(main, "users", UserStore(tmp_path / "app.db"))
    return tmp_path


def code_now(secret, ahead=0):
    return twofactor.code_at(secret, twofactor.current_step() + ahead)


@pytest.fixture
def wait(monkeypatch):
    """Move the clock on, like a user waiting for the app's next code (every 30 seconds)."""
    real, shift = twofactor.time.time, [0.0]
    monkeypatch.setattr(twofactor.time, "time", lambda: real() + shift[0])

    def later(seconds=30):
        shift[0] += seconds
    return later


def turn_on(c):
    """Sign up, turn 2FA on, sign out. Returns (secret, backup codes)."""
    signup_verified(c, email=EMAIL, password=PASSWORD)
    setup = c.post("/api/account/two-factor/setup", json={"password": PASSWORD}).json()
    r = c.post("/api/account/two-factor/enable", json={"code": code_now(setup["secret"])})
    assert r.status_code == 200, r.text
    c.post("/api/auth/logout")
    return setup["secret"], r.json()["backup_codes"]


def start_login(c):
    r = c.post("/api/auth/login", json={"email": EMAIL, "password": PASSWORD})
    assert r.status_code == 200 and r.json()["two_factor_required"] is True, r.text
    return r.json()["token"]


def test_codes_match_the_rfc_6238_examples():
    secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"   # base32 of "12345678901234567890"
    assert twofactor.code_at(secret, 59 // 30) == "287082"            # RFC: 94287082
    assert twofactor.code_at(secret, 1111111109 // 30) == "081804"    # RFC: 07081804
    assert twofactor.matching_step(secret, "287082", now=59) == 1
    assert twofactor.matching_step(secret, "287082", now=59 + 90) is None   # too old


def test_turning_it_on_needs_the_password_and_a_code_from_the_app(env):
    c = TestClient(main.app)
    signup_verified(c, email=EMAIL, password=PASSWORD)
    assert c.post("/api/account/two-factor/setup", json={"password": "wrong"}).status_code == 403
    setup = c.post("/api/account/two-factor/setup", json={"password": PASSWORD}).json()
    assert setup["qr_svg"].lstrip().startswith("<?xml") and "<svg" in setup["qr_svg"]
    assert setup["uri"].startswith("otpauth://totp/RepoLens:abc%40example.com?secret=" + setup["secret"])
    assert c.get("/api/account").json()["two_factor"] is False          # not on before a code works
    assert c.post("/api/account/two-factor/enable", json={"code": "000000"}).status_code == 400
    r = c.post("/api/account/two-factor/enable", json={"code": code_now(setup["secret"])})
    codes = r.json()["backup_codes"]
    assert len(codes) == 10 and len(set(codes)) == 10
    assert c.get("/api/account").json()["two_factor"] is True


def test_the_secret_is_stored_encrypted(env):
    c = TestClient(main.app)
    secret, codes = turn_on(c)
    row = sqlite3.connect(env / "app.db").execute("SELECT totp_secret FROM users").fetchone()
    assert secret not in row[0]
    stored = [r[0] for r in sqlite3.connect(env / "app.db").execute("SELECT code_hash FROM backup_codes")]
    assert not any(code in s or code.replace("-", "") in s for code in codes for s in stored)


def test_sign_in_needs_the_password_and_then_the_code(env, wait):
    c = TestClient(main.app)
    secret, _ = turn_on(c)
    wait()
    token = start_login(c)
    assert c.get("/api/account").status_code == 401                    # the password alone: no session
    assert c.post("/api/auth/two-factor", json={"token": token, "code": "123456"}).status_code == 400
    r = c.post("/api/auth/two-factor", json={"token": token, "code": code_now(secret)})
    assert r.status_code == 200 and r.json()["email"] == EMAIL
    assert c.get("/api/account").status_code == 200


def test_a_code_works_only_once(env, wait):
    c = TestClient(main.app)
    secret, _ = turn_on(c)
    # The code used to turn 2FA on can't sign in either.
    r = c.post("/api/auth/two-factor", json={"token": start_login(c), "code": code_now(secret)})
    assert r.status_code == 400 and "already used" in r.json()["detail"]
    wait()
    used = code_now(secret)
    assert c.post("/api/auth/two-factor", json={"token": start_login(c), "code": used}).status_code == 200
    c.post("/api/auth/logout")
    r = c.post("/api/auth/two-factor", json={"token": start_login(c), "code": used})
    assert r.status_code == 400   # someone who watched it being typed can't use it again


def test_backup_codes_work_once_each(env):
    c = TestClient(main.app)
    _, codes = turn_on(c)
    r = c.post("/api/auth/two-factor", json={"token": start_login(c), "code": codes[0].upper()})
    assert r.status_code == 200 and r.json()["backup_codes_left"] == 9
    c.post("/api/auth/logout")
    assert c.post("/api/auth/two-factor", json={"token": start_login(c), "code": codes[0]}).status_code == 400


def test_a_sign_in_allows_five_wrong_codes(env):
    c = TestClient(main.app)
    secret, _ = turn_on(c)
    token = start_login(c)
    for _ in range(5):
        assert c.post("/api/auth/two-factor", json={"token": token, "code": "000000"}).status_code == 400
    r = c.post("/api/auth/two-factor", json={"token": token, "code": code_now(secret)})
    assert r.status_code == 401 and "expired" in r.json()["detail"]


def test_ten_wrong_codes_block_the_account_for_a_while(env, wait):
    c = TestClient(main.app)
    secret, _ = turn_on(c)
    wait()
    for _ in range(2):   # a new sign-in doesn't reset the account's count
        token = start_login(c)
        for _ in range(5):
            c.post("/api/auth/two-factor", json={"token": token, "code": "000000"})
    r = c.post("/api/auth/two-factor", json={"token": start_login(c), "code": code_now(secret)})
    assert r.status_code == 429


def test_the_sign_in_token_is_not_a_session(env):
    c = TestClient(main.app)
    turn_on(c)
    token = start_login(c)
    c.cookies.set(main.SESSION_COOKIE, token)
    assert c.get("/api/account").status_code == 401


def test_a_password_reset_still_needs_the_code(env, monkeypatch, wait):
    sent = {}
    monkeypatch.setattr(main, "send_password_reset", lambda email, name, token: sent.update(token=token))
    c = TestClient(main.app)
    secret, _ = turn_on(c)
    c.post("/api/auth/forgot-password", json={"email": EMAIL})
    r = c.post("/api/auth/reset-password", json={"token": sent["token"], "password": "brand-new-pass-7"})
    assert r.status_code == 200 and r.json()["two_factor_required"] is True
    assert c.get("/api/account").status_code == 401
    wait()
    r = c.post("/api/auth/two-factor", json={"token": r.json()["token"], "code": code_now(secret)})
    assert r.status_code == 200


def test_turning_it_off_needs_the_password_and_a_code(env, wait):
    c = TestClient(main.app)
    secret, _ = turn_on(c)
    wait()
    c.post("/api/auth/two-factor", json={"token": start_login(c), "code": code_now(secret)})
    wait()
    off = "/api/account/two-factor/disable"
    assert c.post(off, json={"password": "wrong", "code": code_now(secret)}).status_code == 403
    assert c.post(off, json={"password": PASSWORD, "code": "000000"}).status_code == 400
    r = c.post(off, json={"password": PASSWORD, "code": code_now(secret)})
    assert r.status_code == 200 and r.json()["two_factor"] is False
    c.post("/api/auth/logout")
    r = c.post("/api/auth/login", json={"email": EMAIL, "password": PASSWORD})
    assert r.json()["email"] == EMAIL   # signed in with the password only again


def test_turning_it_on_signs_out_other_devices(env):
    laptop, phone = TestClient(main.app), TestClient(main.app)
    signup_verified(laptop, email=EMAIL, password=PASSWORD)
    phone.post("/api/auth/login", json={"email": EMAIL, "password": PASSWORD})
    assert phone.get("/api/account").status_code == 200
    setup = laptop.post("/api/account/two-factor/setup", json={"password": PASSWORD}).json()
    laptop.post("/api/account/two-factor/enable", json={"code": code_now(setup["secret"])})
    assert laptop.get("/api/account").status_code == 200
    assert phone.get("/api/account").status_code == 401


def test_deleting_the_account_removes_its_2fa_data(env, wait):
    c = TestClient(main.app)
    secret, _ = turn_on(c)
    wait()
    c.post("/api/auth/two-factor", json={"token": start_login(c), "code": code_now(secret)})
    start_login(TestClient(main.app))   # an open sign-in
    assert c.request("DELETE", "/api/account", json={"password": PASSWORD}).status_code == 204
    db = sqlite3.connect(env / "app.db")
    assert db.execute("SELECT COUNT(*) FROM backup_codes").fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM login_challenges").fetchone()[0] == 0
