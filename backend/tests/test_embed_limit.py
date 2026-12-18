"""Google's free embedding limit per day: the import must finish (keyword search) and fail fast."""
import io
import zipfile

import pytest
from google.genai import errors

import app.services.llm as llm
import app.services.repo_store as rs
from app.services.indexer import IndexManager
from test_core import JS_SRC, PY_SRC, FakeProvider

DAILY = {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message":
         "Quota exceeded for metric: embed_content_free_tier_requests, limit: 1000. Embed content "
         "requests per day limit exceeded on Free Tier. Please retry in 18h45m7.157926499s."}}


class LimitAfterOneBatch(FakeProvider):
    """Embeds the warm-up and the first batch, then the limit per day is used up."""
    def __init__(self):
        self.calls = 0

    def embed(self, texts, task):
        self.calls += 1
        if self.calls > 2:
            raise errors.ClientError(429, DAILY)
        return super().embed(texts, task)


def make_repo(tmp_path, monkeypatch, files=40):
    store = rs.RepoStore(tmp_path)
    monkeypatch.setattr(rs.settings, "data_dir", tmp_path)
    meta = store.create("demo", "zip", "demo.zip")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("demo-main/svc.py", PY_SRC)
        zf.writestr("demo-main/web/app.js", JS_SRC)
        for i in range(files):
            zf.writestr(f"demo-main/mod{i}.py", f"def helper_{i}(x):\n    return x + {i}\n")
    (tmp_path / "demo.zip").write_bytes(buf.getvalue())
    store.extract_zip(meta["id"], tmp_path / "demo.zip")
    return store, meta["id"]


def test_import_finishes_with_keyword_search_when_the_daily_limit_is_used_up(tmp_path, monkeypatch):
    store, repo_id = make_repo(tmp_path, monkeypatch)
    indexes = IndexManager(store)
    provider = LimitAfterOneBatch()
    stats = indexes.build(repo_id, provider, lambda p, m: None)
    assert stats["keyword_only"] is True
    assert stats["chunk_count"] > 32
    # Every chunk is still found by keywords, also the ones that got no vector.
    found = indexes.search(repo_id, "helper_39", provider, k=3)
    assert found and found[0].symbol == "helper_39"


def test_a_normal_import_is_not_keyword_only(tmp_path, monkeypatch):
    store, repo_id = make_repo(tmp_path, monkeypatch, files=2)
    stats = IndexManager(store).build(repo_id, FakeProvider(), lambda p, m: None)
    assert stats["keyword_only"] is False


def test_other_embedding_errors_still_fail_the_import(tmp_path, monkeypatch):
    store, repo_id = make_repo(tmp_path, monkeypatch, files=2)

    class Broken(FakeProvider):
        def embed(self, texts, task):
            raise errors.ClientError(400, {"error": {"code": 400, "message": "API key not valid"}})

    with pytest.raises(errors.ClientError):
        IndexManager(store).build(repo_id, Broken(), lambda p, m: None)


def test_retry_time_with_hours_and_minutes_is_read():
    assert llm._retry_in(Exception("Please retry in 18h45m7.5s.")) == pytest.approx(18 * 3600 + 45 * 60 + 7.5)
    assert llm._retry_in(Exception("Please retry in 8.01s.")) == pytest.approx(8.01)
    assert llm._retry_in(Exception("no hint")) is None


def test_a_daily_limit_is_not_waited_for(monkeypatch):
    monkeypatch.setattr(llm.time, "sleep", lambda s: pytest.fail(f"waited {s}s for a daily limit"))
    calls = []

    def fn():
        calls.append(1)
        raise errors.ClientError(429, DAILY)

    with pytest.raises(errors.ClientError):
        llm._gemini_retry(fn, attempts=10)
    assert len(calls) == 1


def test_a_short_minute_limit_is_still_retried(monkeypatch):
    slept = []
    monkeypatch.setattr(llm.time, "sleep", slept.append)
    calls = []

    def fn():
        calls.append(1)
        if len(calls) == 1:
            raise errors.ClientError(429, {"error": {"code": 429, "message": "Please retry in 8.01s."}})
        return "ok"

    assert llm._gemini_retry(fn) == "ok"
    assert slept and slept[0] >= 9
