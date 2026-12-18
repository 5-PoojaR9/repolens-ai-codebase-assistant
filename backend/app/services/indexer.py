"""Hybrid code index: ChromaDB vectors + BM25 keywords, fused with Reciprocal Rank Fusion."""
from __future__ import annotations

import json
import logging
import re
import threading
from collections import Counter
from typing import Callable

import chromadb
from chromadb.errors import NotFoundError
from rank_bm25 import BM25Okapi

from app.config import settings
from app.services.chunker import Chunk, chunk_file
from app.services.llm import LLMProvider, is_daily_limit
from app.services.ranking import Candidate, order
from app.services.repo_store import RepoStore, detect_language

log = logging.getLogger(__name__)

RRF_K = 60
CANDIDATES = 30


def tokenize(text: str) -> list[str]:
    """Identifier-aware tokens: getUserName -> getusername, get, user, name."""
    tokens: list[str] = []
    for word in re.findall(r"[A-Za-z_][A-Za-z0-9_]*|\d+", text):
        tokens.append(word.lower())
        parts = [p for p in re.split(r"_+|(?<=[a-z0-9])(?=[A-Z])", word) if p]
        if len(parts) > 1:
            tokens.extend(p.lower() for p in parts)
    return tokens


class RepoIndex:
    """In-memory lexical index + chunk lookup for one repository."""

    def __init__(self, chunks: list[Chunk]):
        self.chunks = chunks
        self.by_id = {c.id: c for c in chunks}
        docs = [tokenize(f"{c.path} {c.symbol or ''} {c.text}") for c in chunks]
        self.bm25 = BM25Okapi(docs) if docs else None
        self.symbols: dict[str, list[Chunk]] = {}
        for c in chunks:
            if c.symbol and c.kind in ("function", "method", "class"):
                base = c.symbol.split(" (part")[0]
                for key in {base.lower(), base.split(".")[-1].lower()}:
                    self.symbols.setdefault(key, []).append(c)

    def bm25_top(self, query: str, n: int) -> list[str]:
        if not self.bm25:
            return []
        scores = self.bm25.get_scores(tokenize(query))
        ranked = sorted(range(len(scores)), key=lambda i: scores[i], reverse=True)[:n]
        return [self.chunks[i].id for i in ranked if scores[i] > 0]


class IndexManager:
    def __init__(self, store: RepoStore):
        self.store = store
        self.chroma = chromadb.PersistentClient(path=str(settings.data_dir / "chroma"))
        self._cache: dict[str, RepoIndex] = {}
        self._lock = threading.Lock()

    @staticmethod
    def _collection_name(repo_id: str) -> str:
        return f"repo_{repo_id}"

    def _chunks_file(self, repo_id: str):
        return self.store.repo_dir(repo_id) / "chunks.json"

    # ------------------------------------------------------------ build
    def build(
        self, repo_id: str, provider: LLMProvider, progress: Callable[[int, str], None]
    ) -> dict:
        chunks: list[Chunk] = []
        languages: Counter[str] = Counter()
        files = list(self.store.iter_source_files(repo_id))
        for n, (rel, full) in enumerate(files):
            lang = detect_language(rel) or "text"
            try:
                source = full.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            languages[lang] += 1
            chunks.extend(chunk_file(rel, source, lang))
            if n % 50 == 0:
                progress(5 + int(15 * n / max(1, len(files))), f"Parsing files ({n}/{len(files)})")

        if not chunks:
            raise ValueError("No indexable source files found in this repository")

        try:
            self.chroma.delete_collection(self._collection_name(repo_id))
        except Exception:
            pass
        collection = self.chroma.create_collection(
            self._collection_name(repo_id), metadata={"embed_id": provider.embed_id}
        )

        progress(20, "Loading embedding model (first run downloads it)")
        keyword_only = False
        try:
            provider.embed(["warm-up"], task="document")  # load it now, so the next message is accurate
        except Exception as e:
            if not is_daily_limit(e):
                raise
            keyword_only = True
        progress(21, f"Embedding chunks (0/{len(chunks)})")
        batch = 32  # small batches: the counter keeps moving even when the CPU is busy
        for i in range(0, len(chunks), batch):
            if keyword_only:
                break
            part = chunks[i : i + batch]
            try:
                vectors = provider.embed([c.embedding_text() for c in part], task="document")
            except Exception as e:
                # The embedding service's free limit for today is used up. Keyword search (BM25)
                # covers every chunk without it, so the project is still usable now.
                if not is_daily_limit(e):
                    raise
                log.warning("Embedding limit per day reached: %s is searched by keywords only", repo_id)
                keyword_only = True
                break
            collection.add(
                ids=[c.id for c in part],
                embeddings=vectors,
                metadatas=[
                    {"path": c.path, "start_line": c.start_line, "end_line": c.end_line,
                     "kind": c.kind, "symbol": c.symbol or ""}
                    for c in part
                ],
            )
            done = min(i + batch, len(chunks))
            progress(20 + int(78 * done / len(chunks)), f"Embedding chunks ({done}/{len(chunks)})")

        self._chunks_file(repo_id).write_text(
            json.dumps([c.to_dict() for c in chunks]), encoding="utf-8"
        )
        with self._lock:
            self._cache[repo_id] = RepoIndex(chunks)
        return {
            "embed_id": provider.embed_id,
            "file_count": len(files),
            "chunk_count": len(chunks),
            "languages": dict(languages.most_common()),
            "keyword_only": keyword_only,
        }

    def update(
        self, repo_id: str, provider: LLMProvider, changed: set[str], removed: set[str],
        progress: Callable[[int, str], None],
    ) -> dict:
        """Incremental re-index: drop chunks of changed/removed files, embed only changed ones.

        Falls back to a full build if the existing index was made with another embedding
        model (vectors from different models cannot be mixed)."""
        try:
            collection = self.chroma.get_collection(self._collection_name(repo_id))
        except Exception:
            collection = None
        if collection is None or (collection.metadata or {}).get("embed_id") != provider.embed_id:
            progress(10, "Embedding model changed: rebuilding the full index")
            stats = self.build(repo_id, provider, progress)
            return {**stats, "chunks_embedded": stats["chunk_count"], "full_rebuild": True}

        old = self.get(repo_id).chunks
        stale = changed | removed
        stale_ids = [c.id for c in old if c.path in stale]
        kept = [c for c in old if c.path not in stale]
        for i in range(0, len(stale_ids), 500):
            collection.delete(ids=stale_ids[i : i + 500])

        new_chunks: list[Chunk] = []
        root = self.store.source_dir(repo_id)
        for rel in sorted(changed):
            path = root / rel
            if not path.is_file():
                continue
            source = path.read_text(encoding="utf-8", errors="replace")
            new_chunks.extend(chunk_file(rel, source, detect_language(rel) or "text"))

        batch = 64
        for i in range(0, len(new_chunks), batch):
            part = new_chunks[i : i + batch]
            collection.add(
                ids=[c.id for c in part],
                embeddings=provider.embed([c.embedding_text() for c in part], task="document"),
                metadatas=[{"path": c.path, "start_line": c.start_line, "end_line": c.end_line,
                            "kind": c.kind, "symbol": c.symbol or ""} for c in part],
            )
            done = min(i + batch, len(new_chunks))
            progress(20 + int(78 * done / len(new_chunks)), f"Embedding changed code ({done}/{len(new_chunks)})")

        chunks = kept + new_chunks
        self._chunks_file(repo_id).write_text(json.dumps([c.to_dict() for c in chunks]), encoding="utf-8")
        with self._lock:
            self._cache[repo_id] = RepoIndex(chunks)
        languages: Counter[str] = Counter(detect_language(rel) or "text"
                                          for rel, _ in self.store.iter_source_files(repo_id))
        return {
            "embed_id": provider.embed_id,
            "file_count": sum(languages.values()),
            "chunk_count": len(chunks),
            "languages": dict(languages.most_common()),
            "chunks_removed": len(stale_ids),
            "chunks_embedded": len(new_chunks),
            "full_rebuild": False,
        }

    # ------------------------------------------------------------ query
    def get(self, repo_id: str) -> RepoIndex:
        with self._lock:
            if repo_id not in self._cache:
                raw = json.loads(self._chunks_file(repo_id).read_text(encoding="utf-8"))
                self._cache[repo_id] = RepoIndex([Chunk(**c) for c in raw])
            return self._cache[repo_id]

    def candidates(self, repo_id: str, query: str, provider: LLMProvider) -> list[Candidate]:
        """First stage: BM25 top-N and vector top-N, merged with RRF. Every candidate carries
        both its BM25 score and its vector similarity (used as ranking features)."""
        index = self.get(repo_id)
        if not index.chunks:
            return []
        bm25_scores = index.bm25.get_scores(tokenize(query)) if index.bm25 else []
        pos = {c.id: i for i, c in enumerate(index.chunks)}
        bm25_ids = index.bm25_top(query, CANDIDATES)
        vec_ids: list[str] = []
        sims: dict[str, float] = {}
        qvec = None
        collection = None
        try:
            collection = self.chroma.get_collection(self._collection_name(repo_id))
            built_with = (collection.metadata or {}).get("embed_id")
            if built_with != provider.embed_id:
                raise ValueError(
                    f"index built with {built_with}, current embedder is {provider.embed_id}; "
                    "re-add the repository to re-index"
                )
            qvec = provider.embed([query], task="query")[0]
            res = collection.query(
                query_embeddings=[qvec], n_results=min(CANDIDATES, len(index.chunks))
            )
            vec_ids = res["ids"][0]
            # Vectors are unit length, so squared L2 distance d gives cosine = 1 - d/2.
            sims = {cid: 1.0 - d / 2 for cid, d in zip(vec_ids, res["distances"][0])}
        except Exception as e:  # degrade to keyword-only search
            log.warning("Vector search failed, using BM25 only: %s", e)

        cands: dict[str, Candidate] = {}
        for rank, cid in enumerate(bm25_ids):
            if cid in index.by_id:
                cands.setdefault(cid, Candidate(index.by_id[cid])).bm25_rank = rank
        for rank, cid in enumerate(vec_ids):
            if cid in index.by_id:
                cands.setdefault(cid, Candidate(index.by_id[cid])).vec_rank = rank
        missing = [cid for cid in cands if cid not in sims]
        if qvec is not None and collection is not None and missing:
            try:  # similarity of keyword-only hits, so every candidate has both scores
                got = collection.get(ids=missing, include=["embeddings"])
                for cid, emb in zip(got["ids"], got["embeddings"]):
                    sims[cid] = float(sum(a * b for a, b in zip(qvec, emb)))
            except Exception as e:
                log.debug("Could not fetch candidate embeddings: %s", e)
        for cid, c in cands.items():
            c.bm25 = float(bm25_scores[pos[cid]]) if len(bm25_scores) else 0.0
            c.vec = sims.get(cid, 0.0)
            c.rrf = sum(1.0 / (RRF_K + r + 1) for r in (c.bm25_rank, c.vec_rank) if r is not None)
        return list(cands.values())

    def search(self, repo_id: str, query: str, provider: LLMProvider, k: int = 8,
               ranker: str | None = None) -> list[Chunk]:
        """Hybrid retrieval, then second-stage ranking (SEARCH_RANKER: rrf | rerank | ltr)."""
        ranked = order(query, self.candidates(repo_id, query, provider), ranker or settings.search_ranker)
        return [c.chunk for c in ranked[:k]]

    def delete(self, repo_id: str) -> None:
        """Remove the repository's search index. A real failure is raised, not hidden: the index
        holds pieces of the user's code, so it must not stay behind unnoticed."""
        with self._lock:
            self._cache.pop(repo_id, None)
        try:
            self.chroma.delete_collection(self._collection_name(repo_id))
        except NotFoundError:  # never indexed (for example, the import failed)
            pass
