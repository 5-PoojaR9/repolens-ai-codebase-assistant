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
