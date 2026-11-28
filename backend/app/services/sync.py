"""Re-sync a GitHub repository: pull the latest commit and re-index only what changed."""
from __future__ import annotations

from typing import Callable

from app.services.indexer import IndexManager
from app.services.llm import LLMProvider
from app.services.repo_store import RepoStore, now_iso


def diff_hashes(before: dict[str, str], after: dict[str, str]) -> tuple[set[str], set[str], set[str]]:
    added = set(after) - set(before)
    removed = set(before) - set(after)
    modified = {p for p in set(before) & set(after) if before[p] != after[p]}
    return added, modified, removed


def sync_repo(store: RepoStore, indexes: IndexManager, provider: LLMProvider, repo_id: str,
              progress: Callable[[int, str], None]) -> dict:
    """Pull and incrementally re-index. Returns the stats to store on the repo metadata."""
    meta = store.get(repo_id) or {}
    progress(2, "Fetching latest commits")
    before = store.file_hashes(repo_id)  # fingerprint first: no need to persist hashes
    old_commit = meta.get("commit")
    new_commit = store.pull_github(repo_id, meta.get("branch"))
    after = store.file_hashes(repo_id)
    added, modified, removed = diff_hashes(before, after)

    summary = {
        "at": now_iso(), "old_commit": old_commit, "new_commit": new_commit,
        "added": sorted(added)[:50], "modified": sorted(modified)[:50], "removed": sorted(removed)[:50],
        "counts": {"added": len(added), "modified": len(modified), "removed": len(removed)},
    }
    if not (added or modified or removed):
        summary.update(up_to_date=True, chunks_embedded=0)
        return {"commit": new_commit, "last_sync": summary}

    progress(8, f"Re-indexing {len(added) + len(modified)} changed files, removing {len(removed)}")
    stats = indexes.update(repo_id, provider, added | modified, removed, progress)
    summary.update(up_to_date=False, chunks_embedded=stats.pop("chunks_embedded"),
                   chunks_removed=stats.pop("chunks_removed", 0), full_rebuild=stats.pop("full_rebuild"))
    return {**stats, "commit": new_commit, "last_sync": summary}
