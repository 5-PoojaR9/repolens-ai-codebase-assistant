"""Running as one server (website + API) and the public-demo safety switch."""
from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.main as main
from app.services import repo_store as rs
from app.services.auth import UserStore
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
