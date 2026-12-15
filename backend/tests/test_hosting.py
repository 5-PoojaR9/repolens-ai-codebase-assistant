"""Running as one server (website + API) and the public-demo safety switch."""
import socket

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.main as main
from app.services import repo_store as rs
from app.services import livedb
from app.services.analysis import _secret_candidate_files
from app.services.auth import UserStore
from app.services.livedb import DbConfig, DbError, LiveDbManager
from app.services.sqlschema import SchemaManager
from app.services.testrunner import ExecutionDisabled, TestRunner
from helpers import signup_verified


def test_the_built_website_is_served_with_page_fallback(tmp_path):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html>RepoLens</html>")
    (dist / "assets" / "app.js").write_text("console.log(1)")
    (dist / "favicon.svg").write_text("<svg/>")
    (tmp_path / "secret.txt").write_text("nope")

    site = FastAPI()

    @site.get("/api/health")
    def health():
        return {"status": "ok"}

    main.serve_website(site, dist)
    c = TestClient(site)
    assert c.get("/").text == "<html>RepoLens</html>"
    assert c.get("/repos/abc123/chat").text == "<html>RepoLens</html>"   # React page: index.html
    assert c.get("/assets/app.js").text == "console.log(1)"
    assert c.get("/favicon.svg").text == "<svg/>"
    assert c.get("/api/health").json() == {"status": "ok"}               # the API still wins
    assert c.get("/api/does-not-exist").status_code == 404               # not the page
    assert "nope" not in c.get("/../secret.txt").text                     # no escaping the folder


def test_code_execution_can_be_turned_off_for_a_public_demo(tmp_path, monkeypatch):
    monkeypatch.setattr(rs.settings, "data_dir", tmp_path)
    store = rs.RepoStore(tmp_path)
    monkeypatch.setattr(main, "store", store)
    monkeypatch.setattr(main, "users", UserStore(tmp_path / "app.db"))
    monkeypatch.setattr(main.settings, "code_execution_enabled", False)
    c = TestClient(main.app)
    user = signup_verified(c)
    repo = store.create("r", "zip", "r.zip", owner_id=user["id"])
    store.update(repo["id"], status="ready", allow_execution=True)

    assert c.get("/api/health").json()["code_execution"] is False
    r = c.post(f"/api/repos/{repo['id']}/tests/execution", json={"enabled": True})
    assert r.status_code == 403 and "turned off" in r.json()["detail"]
    try:
        TestRunner(store).run(repo["id"], "tests/test_x.py", "def test_x(): pass")
        raise AssertionError("should have refused")
    except ExecutionDisabled as e:
        assert "turned off" in str(e)


def test_public_server_cannot_open_its_own_user_database(tmp_path, monkeypatch):
    store = rs.RepoStore(tmp_path)
    live = LiveDbManager(store, tmp_path)
    monkeypatch.setattr(main, "store", store)
    monkeypatch.setattr(main, "users", UserStore(tmp_path / "app.db"))
    monkeypatch.setattr(main, "live_db", live)
    monkeypatch.setattr(main, "schemas", SchemaManager(store, live))
    c = TestClient(main.app)
    user = signup_verified(c)
    repo = store.create("r", "zip", "r.zip", owner_id=user["id"])["id"]
    store.source_dir(repo).mkdir(parents=True)
    body = {"dialect": "sqlite", "database": str(tmp_path / "app.db"), "password": ""}
    url = f"/api/repos/{repo}"

    assert c.put(f"{url}/database", json=body).status_code == 200       # your own computer: allowed
    assert c.post(f"{url}/sql/run", json={"sql": "SELECT email FROM users"}).status_code == 200

    monkeypatch.setattr(main.settings, "local_databases_enabled", False)
    assert c.get("/api/health").json()["local_databases"] is False
    r = c.put(f"{url}/database", json=body)
    assert r.status_code == 400 and "public server" in r.json()["detail"]
    # a connection saved earlier stops working as well
    assert c.post(f"{url}/sql/run", json={"sql": "SELECT email FROM users"}).status_code == 400


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "0x7f.1", "10.0.0.5", "192.168.1.9", "172.16.0.1",
                                  "169.254.169.254", "100.64.0.1", "0.0.0.0", "::1", "8.8.8.8,127.0.0.1",
                                  "/var/run/postgresql"])
@pytest.mark.parametrize("dialect", ["mysql", "postgres"])
def test_public_server_refuses_private_hosts(tmp_path, monkeypatch, host, dialect):
    monkeypatch.setattr(livedb.settings, "local_databases_enabled", False)
    with pytest.raises(DbError):
        LiveDbManager(rs.RepoStore(tmp_path), tmp_path)._engine(DbConfig(dialect, host=host, database="d"))


def test_public_server_connects_to_the_address_it_checked(tmp_path, monkeypatch):
    monkeypatch.setattr(livedb.settings, "local_databases_enabled", False)
    answers = {"db.example.com": ["8.8.8.8"], "mixed.example.com": ["8.8.8.8", "127.0.0.1"]}
    monkeypatch.setattr(livedb.socket, "getaddrinfo", lambda h, *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 0)) for ip in answers[h]])
    live = LiveDbManager(rs.RepoStore(tmp_path), tmp_path)
    seen = {}
    monkeypatch.setattr("sqlalchemy.create_engine", lambda url, **kw: seen.update(url=url, **kw))
    live._engine(DbConfig("mysql", host="db.example.com", database="d"))
    assert seen["url"].host == "8.8.8.8"
    live._engine(DbConfig("postgres", host="db.example.com", database="d"))
    assert seen["url"].host == "db.example.com" and seen["connect_args"]["hostaddr"] == "8.8.8.8"
    with pytest.raises(DbError):
        live._engine(DbConfig("mysql", host="mixed.example.com", database="d"))


def test_symlinks_out_of_a_repository_are_not_read(tmp_path):
    store = rs.RepoStore(tmp_path / "data")
    repo = store.create("r", "github", "x")["id"]
    src = store.source_dir(repo)
    src.mkdir(parents=True)
    (src / "real.py").write_text("x = 1")
    (tmp_path / "secret.txt").write_text("server secret")
    try:
        (src / "leak.txt").symlink_to(tmp_path / "secret.txt")
        (src / ".env").symlink_to(tmp_path / "secret.txt")
        (src / "inside.py").symlink_to(src / "real.py")
    except OSError:
        pytest.skip("creating symlinks needs extra rights on Windows; GitHub's Linux run covers this")
    assert set(store.file_tree(repo)) == {"real.py", "inside.py"}
    assert {rel for rel, _ in _secret_candidate_files(store, repo)} == {"real.py", "inside.py"}
