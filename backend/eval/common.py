"""Shared helpers for the evaluation scripts: load the dataset and the indexed repositories."""
from __future__ import annotations

import json
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

from app.config import settings  # noqa: E402
from app.services.chunker import Chunk  # noqa: E402
from app.services.indexer import IndexManager  # noqa: E402
from app.services.llm import LLMProvider, _make_embedder  # noqa: E402
from app.services.repo_store import RepoStore  # noqa: E402

EVAL_DIR = Path(__file__).resolve().parent
RESULTS_DIR = EVAL_DIR / "results"


class EmbedOnlyProvider(LLMProvider):
    """Retrieval evaluation needs embeddings only, so no chat API key is required."""

    def __init__(self):
        self.embedder = _make_embedder()
        self.embed_id = self.embedder.embed_id

    def embed(self, texts, task):
        return self.embedder.embed(texts, task)

    def run_agent(self, *a, **k):
        raise NotImplementedError


def load_dataset(name: str) -> dict:
    return json.loads((EVAL_DIR / "datasets" / name).read_text(encoding="utf-8"))


def find_repos(store: RepoStore, names: list[str]) -> dict[str, dict]:
    """Map repo name -> meta for repos that are imported and ready (latest import wins)."""
    found: dict[str, dict] = {}
    for meta in sorted(store.list(), key=lambda m: m.get("created_at", "")):
        if meta["name"] in names and meta.get("status") == "ready":
            found[meta["name"]] = meta
    return found


def open_index() -> tuple[RepoStore, IndexManager]:
    store = RepoStore(settings.data_dir)
    return store, IndexManager(store)


def base_symbol(chunk: Chunk) -> str:
    return (chunk.symbol or "").split(" (part")[0]


def matches(chunk: Chunk, gold: list[dict], prefix: str) -> bool:
    """True when the chunk is one of the labelled answers."""
    sym = base_symbol(chunk)
    for g in gold:
        path = g["path"][1:] if g["path"].startswith("/") else prefix + g["path"]
        if chunk.path != path:
            continue
        wanted = g.get("symbols")
        if not wanted or any(sym == s or sym.endswith("." + s) for s in wanted):
            return True
    return False


def check_labels(chunks: list[Chunk], questions: list[dict], prefix: str) -> list[str]:
    """Every labelled answer must exist in the index, or the dataset has a typo."""
    problems = []
    for q in questions:
        for g in q["gold"]:
            for s in g.get("symbols") or [None]:
                one = [{"path": g["path"], "symbols": [s] if s else None}]
                if not any(matches(c, one, prefix) for c in chunks):
                    problems.append(f"{q['q']!r}: no chunk for {g['path']} {s or ''}")
    return problems
