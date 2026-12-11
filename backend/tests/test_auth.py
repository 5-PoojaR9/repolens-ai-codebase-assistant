"""Accounts (create/read/update/delete, login/logout) and per-user repository privacy."""
import pytest
from fastapi.testclient import TestClient

import app.main as main
from app.services import repo_store as rs
from app.services.auth import UserStore, hash_password, verify_password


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
    r = c.post("/api/auth/register", json={"name": name, "email": email, "password": password})
    assert r.status_code == 201, r.text
    return r.json()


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
