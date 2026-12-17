"""Accounts (create/read/update/delete, login/logout) and per-user repository privacy."""
import pytest
from fastapi.testclient import TestClient

import app.main as main
from app.services import repo_store as rs
from app.services.auth import AuthError, UserStore, hash_password, verify_password
from helpers import SENT_CODES, signup_verified


@pytest.fixture
def env(tmp_path, monkeypatch):
    """The real app, but with its own empty data folder and user database."""
    monkeypatch.setattr(rs.settings, "data_dir", tmp_path)
    store = rs.RepoStore(tmp_path)
    monkeypatch.setattr(main, "store", store)
    monkeypatch.setattr(main, "users", UserStore(tmp_path / "app.db"))
    return store


def client():
    return TestClient(main.app)


def signup(c, name="Abc", email="abc@example.com", password="secret-pass-1"):
    return signup_verified(c, name, email, password)


def test_passwords_are_hashed():
    stored = hash_password("hunter2hunter2")
    assert "hunter2" not in stored and stored.startswith("scrypt$")
    assert verify_password("hunter2hunter2", stored) and not verify_password("wrong-pass", stored)


def test_everything_requires_login(env):
    c = client()
    assert c.get("/api/repos").status_code == 401
    assert c.get("/api/account").status_code == 401
    assert c.post("/api/repos/github", json={"url": "https://github.com/a/b"}).status_code == 401
    assert c.get("/api/health").status_code == 200  # the only public endpoint


def test_create_read_update_delete_account(env):
    c = client()
    user = signup(c)
    assert c.get("/api/account").json()["email"] == "abc@example.com"           # read
    # update needs the current password
    assert c.patch("/api/account", json={"current_password": "nope", "name": "X"}).status_code == 403
    r = c.patch("/api/account", json={"current_password": "secret-pass-1", "name": "Abc Ltd",
                                      "new_password": "new-secret-2"})
    assert r.status_code == 200 and r.json()["name"] == "Abc Ltd"
    c.post("/api/auth/logout")
    assert c.get("/api/account").status_code == 401                              # logged out
    assert c.post("/api/auth/login", json={"email": "abc@example.com",
                                           "password": "secret-pass-1"}).status_code == 401
    assert c.post("/api/auth/login", json={"email": "ABC@example.com",
                                           "password": "new-secret-2"}).status_code == 200
    # delete needs the password, then the account is gone
    assert c.request("DELETE", "/api/account", json={"password": "bad"}).status_code == 403
    assert c.request("DELETE", "/api/account", json={"password": "new-secret-2"}).status_code == 204
    assert c.get("/api/account").status_code == 401
    assert c.post("/api/auth/login", json={"email": "abc@example.com",
                                           "password": "new-secret-2"}).status_code == 401
    assert user["id"]


def test_signup_validation(env):
    c = client()
    assert c.post("/api/auth/register", json={"name": "A", "email": "not-an-email",
                                              "password": "longenough"}).status_code == 400
    assert c.post("/api/auth/register", json={"name": "A", "email": "a@b.co",
                                              "password": "short"}).status_code == 400
    signup(c, email="a@b.co")
    r = client().post("/api/auth/register", json={"name": "B", "email": "A@B.CO", "password": "longenough"})
    assert r.status_code == 409  # same email, different case


def test_users_only_see_their_own_repositories(env):
    store = env
    abc, xyz = client(), client()
    abc_user = signup(abc, "Abc", "abc@example.com")
    xyz_user = signup(xyz, "Xyz", "xyz@example.com")
    mine = store.create("abc-repo", "zip", "a.zip", owner_id=abc_user["id"])
    store.update(mine["id"], status="ready")
    theirs = store.create("xyz-repo", "zip", "x.zip", owner_id=xyz_user["id"])

    assert [r["name"] for r in abc.get("/api/repos").json()] == ["abc-repo"]
    assert [r["name"] for r in xyz.get("/api/repos").json()] == ["xyz-repo"]
    rid = mine["id"]
    # every way of reaching abc's repo is closed to xyz, with the same 404 as a missing repo
    for method, url, body in [
        ("GET", f"/api/repos/{rid}", None), ("GET", f"/api/repos/{rid}/tree", None),
        ("GET", f"/api/repos/{rid}/file?path=x", None), ("GET", f"/api/repos/{rid}/findings", None),
        ("GET", f"/api/repos/{rid}/schema", None), ("DELETE", f"/api/repos/{rid}/findings", None),
        ("POST", f"/api/repos/{rid}/chat", {"messages": [{"role": "user", "content": "hi"}]}),
        ("POST", f"/api/repos/{rid}/sync", None), ("POST", f"/api/repos/{rid}/retry", None),
        ("POST", f"/api/repos/{rid}/sql/validate", {"sql": "select 1"}),
        ("POST", f"/api/repos/{rid}/tests/execution", {"enabled": True}),
        ("DELETE", f"/api/repos/{rid}", None),
    ]:
        r = xyz.request(method, url, json=body)
        assert r.status_code == 404, (method, url, r.status_code)
    assert store.get(rid) is not None  # still there after xyz's delete attempt
    assert abc.get(f"/api/repos/{rid}").status_code == 200
    assert abc.get(f"/api/repos/{theirs['id']}").status_code == 404


def test_existing_repositories_go_to_the_first_account(env):
    store = env
    old = store.create("click", "github", "https://github.com/pallets/click")  # no owner yet
    first = client()
    signup(first, "Abc", "abc@example.com")
    second = client()
    signup(second, "Xyz", "xyz@example.com")
    assert [r["id"] for r in first.get("/api/repos").json()] == [old["id"]]
    assert second.get("/api/repos").json() == []


def test_deleting_an_account_deletes_its_repositories(env):
    store = env
    abc, xyz = client(), client()
    abc_user = signup(abc, "Abc", "abc@example.com")
    xyz_user = signup(xyz, "Xyz", "xyz@example.com")
    a = store.create("a", "zip", "a.zip", owner_id=abc_user["id"])
    x = store.create("x", "zip", "x.zip", owner_id=xyz_user["id"])
    assert abc.request("DELETE", "/api/account", json={"password": "secret-pass-1"}).status_code == 204
    assert store.get(a["id"]) is None          # abc's repo removed
    assert store.get(x["id"]) is not None      # xyz untouched


# ------------------------------------------------------------------ forgot password
@pytest.fixture
def outbox(monkeypatch):
    """Capture reset emails instead of sending them (and run the sender synchronously)."""
    sent = []

    class NowThread:
        def __init__(self, target, args, daemon=None):
            self.target, self.args = target, args

        def start(self):
            self.target(*self.args)

    monkeypatch.setattr(main.threading, "Thread", NowThread)
    monkeypatch.setattr(main, "send_password_reset", lambda email, name, token: sent.append((email, token)))
    return sent


def test_forgot_password_resets_and_logs_out_everywhere(env, outbox):
    old = client()
    signup(old)
    assert old.get("/api/account").status_code == 200
    c = client()
    r = c.post("/api/auth/forgot-password", json={"email": " ABC@example.com "})
    assert r.status_code == 200 and "If an account exists" in r.json()["message"]
    (email, token), = outbox
    assert email == "abc@example.com"
    assert c.get("/api/auth/reset-password", params={"token": token}).json() == {"valid": True}
    # too short: refused, and the link still works afterwards
    assert c.post("/api/auth/reset-password", json={"token": token, "password": "short"}).status_code == 400
    r = c.post("/api/auth/reset-password", json={"token": token, "password": "brand-new-pass-2"})
    assert r.status_code == 200 and r.json()["email"] == "abc@example.com"
    assert c.get("/api/account").status_code == 200            # logged in by the reset
    assert old.get("/api/account").status_code == 401          # old sessions are logged out
    assert c.post("/api/auth/login", json={"email": "abc@example.com", "password": "secret-pass-1"}).status_code == 401
    assert c.post("/api/auth/login", json={"email": "abc@example.com", "password": "brand-new-pass-2"}).status_code == 200
    # the link works only once
    assert c.get("/api/auth/reset-password", params={"token": token}).json() == {"valid": False}
    again = c.post("/api/auth/reset-password", json={"token": token, "password": "another-pass-3"})
    assert again.status_code == 400 and "expired" in again.json()["detail"]


def test_forgot_password_does_not_reveal_accounts(env, outbox):
    c = client()
    signup(c)
    known = c.post("/api/auth/forgot-password", json={"email": "abc@example.com"})
    unknown = c.post("/api/auth/forgot-password", json={"email": "nobody@example.com"})
    invalid = c.post("/api/auth/forgot-password", json={"email": "not-an-email"})
    assert known.status_code == unknown.status_code == invalid.status_code == 200
    assert known.json() == unknown.json() == invalid.json()
    assert [e for e, _ in outbox] == ["abc@example.com"]      # only the real account got an email


def test_reset_links_expire_and_are_rate_limited(env, outbox, monkeypatch):
    from app.services import auth

    c = client()
    signup(c)
    for _ in range(5):
        c.post("/api/auth/forgot-password", json={"email": "abc@example.com"})
    assert len(outbox) == auth.RESET_LIMIT                    # no inbox flooding
    token = outbox[0][1]
    now = auth.time.time()
    monkeypatch.setattr(auth.time, "time", lambda: now + auth.RESET_SECONDS + 1)
    assert c.get("/api/auth/reset-password", params={"token": token}).json() == {"valid": False}
    r = c.post("/api/auth/reset-password", json={"token": token, "password": "brand-new-pass-2"})
    assert r.status_code == 400
    assert c.get("/api/auth/reset-password", params={"token": "made-up"}).json() == {"valid": False}


def test_reset_email_falls_back_to_the_terminal(monkeypatch, caplog):
    from app.services import mailer

    monkeypatch.setattr(mailer.settings, "smtp_host", "")
    monkeypatch.setattr(mailer.settings, "app_url", "http://localhost:5173/")
    with caplog.at_level("WARNING", logger="repolens.mail"):
        mailer.send_password_reset("abc@example.com", "Abc", "tok123")
    assert "http://localhost:5173/reset-password?token=tok123" in caplog.text
    assert "abc@example.com" not in caplog.text and "ab***@example.com" in caplog.text


def test_keep_me_signed_in_controls_how_long_the_login_lasts(env):
    c = client()
    signup(c, email="keep@example.com")
    c.post("/api/auth/logout")

    short = c.post("/api/auth/login", json={"email": "keep@example.com", "password": "secret-pass-1"})
    cookie = short.headers["set-cookie"].lower()
    assert short.status_code == 200 and "max-age" not in cookie and "expires" not in cookie  # ends with the browser

    long = c.post("/api/auth/login", json={"email": "keep@example.com", "password": "secret-pass-1", "remember": True})
    assert f"max-age={14 * 24 * 3600}" in long.headers["set-cookie"].lower()
    assert c.get("/api/account").status_code == 200


def test_email_provider_typos_are_caught():
    from app.services.auth import email_typo_suggestion as fix

    assert fix("pooja@gmoul.com") == "pooja@gmail.com"
    assert fix("pooja@gmial.com") == "pooja@gmail.com"
    assert fix("pooja@gmail.con") == "pooja@gmail.com"
    assert fix("a@hotmial.com") == "a@hotmail.com"
    assert fix("a@outlok.com") == "a@outlook.com"
    assert fix("a@yaho.com") == "a@yahoo.com"
    for fine in ["pooja@gmail.com", "a@yahoo.co.in", "a@yahoo.de", "a@company.com", "a@example.com",
                 "a@university.edu", "a@me.com", "a@mail.example.org"]:
        assert fix(fine) is None, fine


def test_signup_with_a_mistyped_provider_is_refused(env):
    c = client()
    r = c.post("/api/auth/register", json={"name": "P", "email": "pooja@gmoul.com", "password": "secret-pass-1"})
    assert r.status_code == 400 and "Did you mean pooja@gmail.com?" in r.json()["detail"]
    signup(c, email="pooja@gmail.com")
    r = c.patch("/api/account", json={"current_password": "secret-pass-1", "email": "pooja@hotmial.com"})
    assert r.status_code == 400 and "hotmail.com" in r.json()["detail"]


def test_only_allowed_email_providers_can_sign_up(env, monkeypatch):
    monkeypatch.setattr(rs.settings, "allowed_email_domains", ["gmail.com", "yahoo.com", "outlook.com"])
    c = client()
    for bad in ["pooja@yollo.com", "pooja@company.com", "pooja@example.com"]:
        r = c.post("/api/auth/register", json={"name": "P", "email": bad, "password": "secret-pass-1"})
        assert r.status_code == 400 and "supported provider: gmail.com, yahoo.com, outlook.com" in r.json()["detail"], bad
    r = c.post("/api/auth/register", json={"name": "P", "email": "pooja@gmoul.com", "password": "secret-pass-1"})
    assert "Did you mean pooja@gmail.com?" in r.json()["detail"]          # typos still get the suggestion
    signup(c, email="Pooja@Gmail.com")                                    # allowed (case does not matter)
    r = c.patch("/api/account", json={"current_password": "secret-pass-1", "email": "pooja@yollo.com"})
    assert r.status_code == 400                                           # changing email is checked too
    assert c.get("/api/health").json()["email_domains"] == ["gmail.com", "yahoo.com", "outlook.com"]


# ------------------------------------------------------------------ email verification
@pytest.fixture
def clock(monkeypatch):
    """A fake clock for the accounts service: clock[0] is "now", move it to make codes expire."""
    import time
    from types import SimpleNamespace
    from app.services import auth

    now = [time.time()]
    monkeypatch.setattr(auth, "time", SimpleNamespace(time=lambda: now[0]))
    return now


def register(c, email="new@example.com", password="secret-pass-1"):
    return c.post("/api/auth/register", json={"name": "New", "email": email, "password": password})


def test_signup_needs_the_emailed_code_before_signing_in(env):
    c = client()
    r = register(c)
    assert r.status_code == 201
    assert r.json() == {"verification_required": True, "email": "new@example.com", "expires_in": 90}
    assert c.get("/api/account").status_code == 401                     # not signed in yet
    login = c.post("/api/auth/login", json={"email": "new@example.com", "password": "secret-pass-1"})
    assert login.status_code == 200 and login.json()["verification_required"] is True
    assert c.get("/api/account").status_code == 401
    r = c.post("/api/auth/verify-email", json={"email": "new@example.com", "code": SENT_CODES["new@example.com"]})
    assert r.status_code == 200 and r.json()["verified"] is True
    assert c.get("/api/account").json()["email"] == "new@example.com"   # signed in now
    login = client().post("/api/auth/login", json={"email": "new@example.com", "password": "secret-pass-1"})
    assert login.json()["verified"] is True                             # later sign-ins: no code


def test_wrong_codes_are_limited(env):
    c = client()
    register(c)
    right = SENT_CODES["new@example.com"]
    wrong = "000000" if right != "000000" else "111111"
    r = c.post("/api/auth/verify-email", json={"email": "new@example.com", "code": wrong})
    assert r.status_code == 400 and "4 tries left" in r.json()["detail"]
    for _ in range(4):
        c.post("/api/auth/verify-email", json={"email": "new@example.com", "code": wrong})
    r = c.post("/api/auth/verify-email", json={"email": "new@example.com", "code": right})
    assert r.status_code == 429                                         # even the right code: ask for a new one
    assert c.get("/api/account").status_code == 401


def test_a_code_still_works_after_89_seconds(env, clock):
    c = client()
    register(c)
    clock[0] += 89
    r = c.post("/api/auth/verify-email", json={"email": "new@example.com", "code": SENT_CODES["new@example.com"]})
    assert r.status_code == 200 and r.json()["verified"] is True


def test_codes_expire_after_90_seconds_and_can_be_resent(env, clock):
    c = client()
    register(c)
    first = SENT_CODES["new@example.com"]
    # While the code is still valid, "send a new code" sends nothing.
    assert c.post("/api/auth/resend-code", json={"email": "new@example.com"}).status_code == 200
    clock[0] += 89                         # one second before the end it is still the same code
    c.post("/api/auth/resend-code", json={"email": "new@example.com"})
    assert SENT_CODES["new@example.com"] == first
    clock[0] += 2
    r = c.post("/api/auth/verify-email", json={"email": "new@example.com", "code": first})
    assert r.status_code == 400 and "expired" in r.json()["detail"]
    c.post("/api/auth/resend-code", json={"email": "new@example.com"})
    second = SENT_CODES["new@example.com"]
    r = c.post("/api/auth/verify-email", json={"email": "new@example.com", "code": second})
    assert r.status_code == 200 and r.json()["verified"] is True


def test_codes_per_account_are_rate_limited(env, clock):
    c = client()
    register(c)
    for _ in range(4):                     # 1 code at sign-up + 4 resends = 5 in 15 minutes
        clock[0] += 91
        before = SENT_CODES["new@example.com"]
        c.post("/api/auth/resend-code", json={"email": "new@example.com"})
    clock[0] += 91
    SENT_CODES.pop("new@example.com")
    c.post("/api/auth/resend-code", json={"email": "new@example.com"})
    assert "new@example.com" not in SENT_CODES                          # 6th code: refused
    clock[0] += 15 * 60
    c.post("/api/auth/resend-code", json={"email": "new@example.com"})
    assert "new@example.com" in SENT_CODES                              # allowed again later
    assert before


def test_resend_does_not_reveal_accounts(env):
    c = client()
    signup(c)
    SENT_CODES.clear()
    replies = {c.post("/api/auth/resend-code", json={"email": e}).text
               for e in ("abc@example.com", "nobody@example.com", "not-an-email")}
    assert len(replies) == 1 and SENT_CODES == {}


def test_unverified_signup_does_not_block_the_real_owner(env):
    # Someone signs up with your email but can't verify it: you can still sign up.
    register(client(), password="someone-else-1")
    c = client()
    assert register(c, password="the-owner-pass-1").status_code == 201
    c.post("/api/auth/verify-email", json={"email": "new@example.com", "code": SENT_CODES["new@example.com"]})
    assert client().post("/api/auth/login", json={"email": "new@example.com",
                                                  "password": "someone-else-1"}).status_code == 401
    assert register(client()).status_code == 409                       # verified now: taken


def test_codes_are_stored_hashed(env, tmp_path):
    register(client())
    code = SENT_CODES["new@example.com"]
    import sqlite3
    rows = sqlite3.connect(tmp_path / "app.db").execute("SELECT code_hash FROM email_codes").fetchall()
    assert rows and all(code not in r[0] for r in rows)


def test_changing_the_email_needs_verifying_again(env):
    c = client()
    signup(c)
    r = c.patch("/api/account", json={"current_password": "secret-pass-1", "email": "moved@example.com"})
    assert r.status_code == 200 and r.json()["verified"] is False
    login = client().post("/api/auth/login", json={"email": "moved@example.com", "password": "secret-pass-1"})
    assert login.json()["verification_required"] is True
    assert "moved@example.com" in SENT_CODES


def test_a_reset_link_also_verifies_the_email(env, outbox):
    c = client()
    register(c)
    c.post("/api/auth/forgot-password", json={"email": "new@example.com"})
    token = outbox[-1][1]
    r = c.post("/api/auth/reset-password", json={"token": token, "password": "brand-new-pass-2"})
    assert r.status_code == 200 and r.json()["verified"] is True


def test_accounts_made_before_verification_are_kept_and_asked_for_a_code(tmp_path):
    import sqlite3
    db = sqlite3.connect(tmp_path / "app.db")
    db.execute("CREATE TABLE users (id TEXT PRIMARY KEY, email TEXT NOT NULL UNIQUE, name TEXT NOT NULL, "
               "password_hash TEXT NOT NULL, created_at REAL NOT NULL)")
    db.execute("INSERT INTO users VALUES ('u1', 'old@example.com', 'Old', ?, 0)", (hash_password("old-pass-123"),))
    db.commit()
    db.close()
    store = UserStore(tmp_path / "app.db")
    assert store.authenticate("old@example.com", "old-pass-123")["verified"] is False
    assert store.delete_unverified(0) == 0


# ------------------------------------------------------------------ cleanup + bounce detection
def test_never_verified_signups_are_deleted_after_24_hours(env, clock):
    c = client()
    signup(c, email="real@example.com")                                 # verified
    signup(client(), email="other@example.com")                        # verified
    register(client(), email="fake@example.com")                       # never verified
    # A verified account that changed its email is unverified again, but must never be deleted.
    users = main.users
    real = users.user_by_email("real@example.com")
    users.update(real["id"], "secret-pass-1", email="renamed@example.com")
    assert users.delete_unverified(24 * 3600) == 0                      # too new: kept
    clock[0] += 24 * 3600 + 60
    register(client(), email="fresh@example.com")                      # new: kept
    assert users.delete_unverified(24 * 3600) == 1
    assert users.user_by_email("fake@example.com") is None
    assert users.user_by_email("renamed@example.com") is not None       # changed email: kept
    assert users.user_by_email("other@example.com") is not None
    assert users.user_by_email("fresh@example.com") is not None


def test_repositories_go_to_the_first_verified_account_not_a_fake_signup(env):
    repo = env.create("old", "zip", "old.zip")                          # from before accounts
    register(client(), email="fake@example.com")                       # never verified
    assert env.get(repo["id"]).get("owner_id") is None
    owner = signup(client(), email="owner@example.com")
    assert env.get(repo["id"])["owner_id"] == owner["id"]


def test_brevo_events_are_classified():
    from app.services.bounces import classify

    sent = 1_800_000_000.0
    def ev(name, dt=5, subject="123456 is your RepoLens verification code"):
        from datetime import datetime, timezone
        return {"event": name, "subject": subject,
                "date": datetime.fromtimestamp(sent + dt, timezone.utc).isoformat()}
    assert classify([ev("requests")], sent) == "pending"
    assert classify([ev("delivered"), ev("requests")], sent) == "delivered"
    assert classify([ev("hardBounces"), ev("requests")], sent) == "bounced"
    assert classify([ev("blocked")], sent) == "bounced"
    assert classify([ev("hardBounces", dt=-3600)], sent) == "pending"   # an older email's bounce
    assert classify([ev("hardBounces", subject="Reset your RepoLens password")], sent) == "pending"


def test_delivery_status_endpoint(env, monkeypatch):
    from app.services import bounces

    c = client()
    assert c.get("/api/auth/delivery-status", params={"email": "x@example.com"}).json() == {"status": "unknown"}
    register(c, email="ghost@example.com")
    monkeypatch.setattr(bounces.settings, "brevo_api_key", "")
    r = c.get("/api/auth/delivery-status", params={"email": "ghost@example.com"})
    assert r.json() == {"status": "unknown"}                            # no API key: says nothing

    calls = []
    class Reply:
        status_code = 200
        def json(self):
            from datetime import datetime, timezone
            return {"events": [{"event": "hardBounces", "subject": "1 is your RepoLens verification code",
                                "date": datetime.now(timezone.utc).isoformat()}]}
    monkeypatch.setattr(bounces.settings, "brevo_api_key", "xkeysib-test")
    monkeypatch.setattr(bounces.httpx, "get", lambda url, **kw: calls.append(kw) or Reply())
    bounces._cache.clear()
    r = c.get("/api/auth/delivery-status", params={"email": "Ghost@Example.com"})
    assert r.json() == {"status": "bounced"}
    assert calls[0]["params"]["email"] == "ghost@example.com" and calls[0]["headers"]["api-key"] == "xkeysib-test"
    signup(c, email="real@example.com")                                 # verified: never reported
    assert c.get("/api/auth/delivery-status", params={"email": "real@example.com"}).json() == {"status": "unknown"}


def test_password_guessing_is_blocked(env, monkeypatch):
    from app.services import auth
    c = client()
    signup(c)
    signup(client(), email="other@example.com")

    def login(email="abc@example.com", password="wrong-pass-1"):
        return client().post("/api/auth/login", json={"email": email, "password": password}).status_code

    assert [login() for _ in range(9)] == [401] * 9
    assert login(password="secret-pass-1") == 200              # a right password clears the count
    assert [login() for _ in range(11)] == [401] * 10 + [429]
    assert login(email=" ABC@example.com ", password="secret-pass-1") == 429  # blocked even when right
    assert login(email="other@example.com", password="secret-pass-1") == 200  # others not affected
    assert c.get("/api/account").status_code == 200            # nor the owner's open session
    assert [login(email="nobody@example.com") for _ in range(11)] == [401] * 10 + [429]

    _, token = main.users.create_reset("abc@example.com")      # the owner can get in by reset link
    main.users.reset_password(token, "new-secret-pass-2")
    assert login(password="new-secret-pass-2") == 200

    for _ in range(10):
        login()
    assert login(password="new-secret-pass-2") == 429
    now = auth.time.time()
    monkeypatch.setattr(auth.time, "time", lambda: now + 15 * 60 + 1)
    assert login(password="new-secret-pass-2") == 200          # the block ends by itself


@pytest.mark.parametrize("password", ["aaaaaaaa", "12121212", "password123", "Password123", "12345678", "Qwerty123"])
def test_easy_passwords_are_refused(env, password):
    r = client().post("/api/auth/register", json={"name": "A", "email": "a@example.com", "password": password})
    assert r.status_code == 400 and "too easy to guess" in r.json()["detail"]
    c = client()
    signup(c)  # an ordinary password still works, and can't be changed to an easy one
    r = c.patch("/api/account", json={"current_password": "secret-pass-1", "new_password": password})
    assert r.status_code == 400 and "too easy to guess" in r.json()["detail"]
    _, token = main.users.create_reset("abc@example.com")
    r = client().post("/api/auth/reset-password", json={"token": token, "password": password})
    assert r.status_code == 400 and "too easy to guess" in r.json()["detail"]


def test_failed_repository_delete_is_reported(env, monkeypatch):
    c = client()
    user = signup(c)
    first, second = (env.create(n, "zip", "x.zip", owner_id=user["id"])["id"] for n in "ab")
    real, broken = main.indexes.chroma.delete_collection, {f"repo_{first}"}

    def delete_collection(name):
        if name in broken:
            raise RuntimeError("disk problem")
        return real(name)
    monkeypatch.setattr(main.indexes.chroma, "delete_collection", delete_collection)

    r = c.delete(f"/api/repos/{first}")
    assert r.status_code == 500 and "try again" in r.json()["detail"]
    assert c.get(f"/api/repos/{first}").status_code == 200        # still listed, so it can be retried
    assert c.delete(f"/api/repos/{second}").status_code == 204    # never indexed: not an error
    broken.clear()
    assert c.delete(f"/api/repos/{first}").status_code == 204
    assert c.get("/api/repos").json() == []


def test_accounts_from_before_verification_are_asked_for_a_code_once(tmp_path):
    import sqlite3
    import time

    db = tmp_path / "app.db"
    users = UserStore(db)
    old, new = (users.register(n, f"{n}@example.com", "secret-pass-1") for n in ("old", "new"))
    users.verify_email("new@example.com", users.create_code(new["id"]))
    with sqlite3.connect(db) as raw:          # as an account from before the feature looks
        raw.execute("UPDATE users SET verified = 1, verified_at = created_at WHERE id = ?", (old["id"],))
        raw.execute("UPDATE users SET verified_at = created_at + 20 WHERE id = ?", (new["id"],))
        raw.execute("UPDATE users SET created_at = ?, verified_at = ? WHERE id = ?", (time.time() - 9e6, time.time() - 9e6, old["id"]))
        raw.execute("UPDATE users SET verified_at = created_at WHERE id = ?", (old["id"],))
        raw.execute("PRAGMA user_version = 0")

    users = UserStore(db)
    assert not users.authenticate("old@example.com", "secret-pass-1")["verified"]
    assert users.authenticate("new@example.com", "secret-pass-1")["verified"]    # has typed a code already
    assert users.delete_unverified(3600) == 0                                    # asked, never deleted
    with pytest.raises(AuthError, match="already exists"):                       # nor taken over by a new sign-up
        users.register("Thief", "old@example.com", "other-pass-1")
    users.verify_email("old@example.com", users.create_code(old["id"]))
    assert UserStore(db).authenticate("old@example.com", "secret-pass-1")["verified"]   # only once
