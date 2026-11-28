"""Re-sync: pull a new upstream commit and re-index only the changed files."""
import subprocess

import pytest

from app.services import repo_store as rs
from app.services.indexer import IndexManager
from app.services.sync import diff_hashes, sync_repo
from tests.test_core import FakeProvider


def git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True)


class CountingProvider(FakeProvider):
    def __init__(self):
        self.embedded = 0

    def embed(self, texts, task):
        if task == "document":
            self.embedded += len(texts)
        return super().embed(texts, task)


@pytest.fixture
def synced_repo(tmp_path, monkeypatch):
    monkeypatch.setattr(rs.settings, "data_dir", tmp_path / "data")
    upstream = tmp_path / "upstream"
    upstream.mkdir()
    git(upstream, "init", "-q", "-b", "main")
    git(upstream, "config", "user.email", "t@example.com")
    git(upstream, "config", "user.name", "t")
    for i in range(5):
        (upstream / f"mod{i}.py").write_text(f"def f{i}(x):\n    return x + {i}\n")
    (upstream / "old.py").write_text("def legacy():\n    return 'old'\n")
    git(upstream, "add", ".")
    git(upstream, "commit", "-q", "-m", "init")

    store = rs.RepoStore(tmp_path / "data")
    meta = store.create("up", "github", "https://github.com/x/up")
    subprocess.run(["git", "clone", "-q", "--depth", "1", f"file://{upstream.as_posix()}",
                    str(store.source_dir(meta["id"]))], check=True)
    indexes = IndexManager(store)
    provider = CountingProvider()
    stats = indexes.build(meta["id"], provider, lambda p, m: None)
    store.update(meta["id"], status="ready", commit="init", **stats)
    return store, indexes, provider, meta["id"], upstream


def test_diff_hashes():
    added, modified, removed = diff_hashes({"a": "1", "b": "2", "c": "3"}, {"a": "1", "b": "9", "d": "4"})
    assert (added, modified, removed) == ({"d"}, {"b"}, {"c"})


def test_up_to_date(synced_repo):
    store, indexes, provider, rid, _ = synced_repo
    provider.embedded = 0
    result = sync_repo(store, indexes, provider, rid, lambda p, m: None)
    assert result["last_sync"]["up_to_date"] and provider.embedded == 0


def test_only_changed_files_are_reembedded(synced_repo):
    store, indexes, provider, rid, upstream = synced_repo
    before_total = len(indexes.get(rid).chunks)
    (upstream / "mod1.py").write_text("def f1(x):\n    return x * 100\n\n\ndef brand_new_helper():\n    return 1\n")
    (upstream / "added.py").write_text("def added_feature():\n    return 'new'\n")
    (upstream / "old.py").unlink()
    git(upstream, "add", "-A")
    git(upstream, "commit", "-q", "-m", "change")

    provider.embedded = 0
    result = sync_repo(store, indexes, provider, rid, lambda p, m: None)
    s = result["last_sync"]
    assert s["counts"] == {"added": 1, "modified": 1, "removed": 1}
    assert s["new_commit"] and not s["up_to_date"] and not s["full_rebuild"]
    # only mod1.py (2 functions) and added.py (1 function) were embedded, not the whole repo
    assert provider.embedded == 3 < before_total

    index = indexes.get(rid)
    paths = {c.path for c in index.chunks}
    assert "old.py" not in paths and "added.py" in paths
    assert {c.symbol for c in index.chunks if c.path == "mod1.py"} == {"f1", "brand_new_helper"}
    # vector store and chunk list agree (no stale vectors left behind)
    collection = indexes.chroma.get_collection(f"repo_{rid}")
    assert sorted(collection.get()["ids"]) == sorted(c.id for c in index.chunks)
    # search finds the new code
    assert indexes.search(rid, "brand_new_helper", provider, k=1)[0].path == "mod1.py"
