"""HTTP level: chat streaming survives a client disconnect, chat history and live-database endpoints."""
import sqlite3
import threading
import time

import pytest
from fastapi.testclient import TestClient

import app.main as main
from app.services import repo_store as rs
from app.services.auth import UserStore
from app.services.chats import ChatStore
from app.services.livedb import LiveDbManager
from app.services.sqlschema import SchemaManager


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(rs.settings, "data_dir", tmp_path)
    store = rs.RepoStore(tmp_path)
    live = LiveDbManager(store, tmp_path)
    monkeypatch.setattr(main, "store", store)
    monkeypatch.setattr(main, "users", UserStore(tmp_path / "app.db"))
    monkeypatch.setattr(main, "chats", ChatStore(tmp_path / "app.db"))
    monkeypatch.setattr(main, "live_db", live)
    monkeypatch.setattr(main, "schemas", SchemaManager(store, live))
    c = TestClient(main.app)
    r = c.post("/api/auth/register", json={"name": "A", "email": "a@example.com", "password": "secret-pass-1"})
    user = r.json()
    repo = store.create("r", "zip", "r.zip", owner_id=user["id"])
    store.update(repo["id"], status="ready")
    (store.source_dir(repo["id"])).mkdir(parents=True)
    return c, store, repo["id"], tmp_path


def test_closing_the_chat_stream_stops_the_agent_without_blocking(env, monkeypatch):
    c, _, repo_id, _ = env
    state = {"sent": 0, "closed": False}

    def fake_run_chat(*args, **kwargs):
        try:
            for i in range(1000):
                state["sent"] = i
                yield {"type": "token", "text": f"t{i} "}
                time.sleep(0.01)
            yield {"type": "answer", "content": "done"}
        finally:
            state["closed"] = True

    monkeypatch.setattr(main, "run_chat", fake_run_chat)
    monkeypatch.setattr(main, "_provider", lambda: object())
    with c.stream("POST", f"/api/repos/{repo_id}/chat", json={"messages": [{"role": "user", "content": "hi"}]}) as r:
        assert r.status_code == 200
        first = next(r.iter_lines())
        assert first.startswith('data: {"type": "token"')
    # the client is gone: the agent thread must notice and shut its own stream down
    deadline = time.time() + 5
    while not state["closed"] and time.time() < deadline:
        time.sleep(0.05)
    assert state["closed"] and state["sent"] < 900
    assert not [t for t in threading.enumerate() if t.name == f"chat-{repo_id}" and t.is_alive()]


def test_full_chat_stream_ends_with_done(env, monkeypatch):
    c, _, repo_id, _ = env
    monkeypatch.setattr(main, "run_chat", lambda *a, **k: iter([{"type": "answer", "content": "hello"}]))
    monkeypatch.setattr(main, "_provider", lambda: object())
    r = c.post(f"/api/repos/{repo_id}/chat", json={"messages": [{"role": "user", "content": "hi"}]})
    assert [line for line in r.text.split("\n\n") if line] == [
        'data: {"type": "answer", "content": "hello"}', 'data: {"type": "done"}']


def test_chat_history_endpoints(env):
    c, _, repo_id, _ = env
    turns = [{"role": "user", "content": "Who manages customers?"}, {"role": "assistant", "content": "Admins."}]
    r = c.put(f"/api/repos/{repo_id}/chats/0123456789abcdef", json={"turns": turns})
    assert r.status_code == 200 and r.json()["title"] == "Who manages customers?" and "turns" not in r.json()
    assert [x["id"] for x in c.get(f"/api/repos/{repo_id}/chats").json()] == ["0123456789abcdef"]
    assert c.get(f"/api/repos/{repo_id}/chats/0123456789abcdef").json()["turns"] == turns
    assert c.get(f"/api/repos/{repo_id}/chats/ffffffffffffffff").status_code == 404
    assert c.delete(f"/api/repos/{repo_id}/chats/0123456789abcdef").status_code == 204
    assert c.get(f"/api/repos/{repo_id}/chats").json() == []
    other = TestClient(main.app)  # another account cannot see the repository's chats
    other.post("/api/auth/register", json={"name": "B", "email": "b@example.com", "password": "secret-pass-2"})
    assert other.get(f"/api/repos/{repo_id}/chats").status_code == 404


def test_database_endpoints(env):
    c, _, repo_id, tmp = env
    db = tmp / "live.db"
    conn = sqlite3.connect(db)
    conn.executescript("CREATE TABLE customer (id INTEGER PRIMARY KEY, name TEXT); INSERT INTO customer VALUES (1, 'Asha');")
    conn.commit()
    conn.close()

    assert c.get(f"/api/repos/{repo_id}/database").json() == {"connected": False, "config": None, "suggestion": None}
    assert c.post(f"/api/repos/{repo_id}/sql/run", json={"sql": "SELECT 1"}).status_code == 400
    bad = c.put(f"/api/repos/{repo_id}/database", json={"dialect": "sqlite", "database": str(tmp / "nope.db")})
    assert bad.status_code == 400 and "not found" in bad.json()["detail"]

    schema = c.put(f"/api/repos/{repo_id}/database", json={"dialect": "sqlite", "database": str(db), "password": "x"}).json()
    assert [t["name"] for t in schema["tables"]] == ["customer"] and schema["database"]["connected"]
    info = c.get(f"/api/repos/{repo_id}/database").json()
    assert info["connected"] and info["config"]["has_password"] and "password" not in info["config"]

    rows = c.post(f"/api/repos/{repo_id}/sql/run", json={"sql": "SELECT name FROM customer"}).json()
    assert rows["columns"] == ["name"] and rows["rows"] == [["Asha"]]
    refused = c.post(f"/api/repos/{repo_id}/sql/run", json={"sql": "DROP TABLE customer"})
    assert refused.status_code == 400 and "read-only" in refused.json()["detail"]

    assert c.delete(f"/api/repos/{repo_id}/database").status_code == 204
    assert c.get(f"/api/repos/{repo_id}/database").json()["connected"] is False
