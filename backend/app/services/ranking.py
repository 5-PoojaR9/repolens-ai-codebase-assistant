"""Second-stage ranking for code search.

Hybrid search (BM25 + vectors) produces ~30 candidate chunks. They can be ordered in three ways
(SEARCH_RANKER in .env):

* ``rrf``    - Reciprocal Rank Fusion of the two rank lists (no model).
* ``rerank`` - a HuggingFace cross-encoder (ms-marco MiniLM by default, run on the CPU through
               ONNX) reads the question and each chunk together and scores how well they match.
* ``ltr``    - learning to rank (default): a logistic-regression model trained on our labelled
               evaluation questions (eval/retrieval.py --train) combines BM25, vector similarity,
               rank positions and name/path matches into one score. Adds about 1 ms.
* ``ltr_ce`` - the same model with the cross-encoder score as extra features (several seconds
               per search on a laptop CPU, and on our evaluation no better than ``ltr``).

The trained model is stored as plain JSON weights (app/ml/ranker.json), so serving it needs only
numpy, not scikit-learn, and no pickle file is ever loaded.
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path

from app.config import settings
from app.services.chunker import Chunk

log = logging.getLogger(__name__)

MODEL_FILE = Path(__file__).resolve().parent.parent / "ml" / "ranker.json"
CE_TEXT_CHARS = 1000  # path, symbol and the opening lines carry most of the meaning

_STOP = {
    "a", "an", "the", "and", "or", "of", "to", "in", "on", "for", "from", "with", "by", "is", "are",
    "it", "its", "be", "how", "what", "where", "which", "who", "does", "do", "did", "can", "when",
    "this", "that", "these", "those", "as", "at", "so", "if", "into", "they", "their", "them", "user",
    "users", "use", "used", "using", "get", "work", "works", "code", "function", "method", "class",
}


@dataclass
class Candidate:
    chunk: Chunk
    bm25: float = 0.0           # raw BM25 score
    bm25_rank: int | None = None
    vec: float = 0.0            # cosine similarity of question and chunk embeddings
    vec_rank: int | None = None
    rrf: float = 0.0
    ce: float | None = None     # cross-encoder logit
    extra: dict = field(default_factory=dict)


def _words(text: str) -> list[str]:
    """Identifier-aware lowercase words: getUserName -> get, user, name."""
    out = []
    for word in re.findall(r"[A-Za-z][A-Za-z0-9]*", text.replace("_", " ")):
        out += [p.lower() for p in re.split(r"(?<=[a-z0-9])(?=[A-Z])", word) if p]
    return out


def _stem(w: str) -> str:
    for suffix in ("ing", "ies", "es", "ed", "s"):
        if len(w) > len(suffix) + 2 and w.endswith(suffix):
            return w[: -len(suffix)]
    return w


def _overlap(query_terms: set[str], text: str) -> float:
    if not query_terms:
        return 0.0
    terms = {_stem(w) for w in _words(text)}
    return len(query_terms & terms) / len(query_terms)


_ASKS_DOCS = re.compile(r"\b(docs?|documentation|readme|guide|tutorial|manual)\b")
_ASKS_TESTS = re.compile(r"\b(tests?|testing|unit ?tests?|pytest|junit|spec)\b")
_TEST_PATH = re.compile(r"(^|/)(tests?|spec|__tests__)/|(^|/)test_|_test\.|tests?\.java$")

FEATURES = [
    "rrf", "bm25_rel", "bm25_rr", "vec", "vec_rel", "vec_rr", "ce", "ce_rel", "ce_rr",
    "symbol_overlap", "path_overlap", "exact_name", "is_definition",
    "docs_unasked", "docs_asked", "test_unasked", "test_asked", "log_lines",
]


def features(query: str, cands: list[Candidate]) -> list[list[float]]:
    """One feature row per candidate. Scores are also expressed relative to the best candidate,
    because absolute BM25/vector values vary a lot between repositories."""
    q_terms = {_stem(w) for w in _words(query) if w not in _STOP}
    raw_words = {w.lower() for w in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", query)}
    max_bm25 = max((c.bm25 for c in cands), default=0.0) or 1.0
    max_vec = max((c.vec for c in cands), default=0.0)
    ce_vals = [c.ce for c in cands if c.ce is not None]
    max_ce = max(ce_vals, default=0.0)
    ce_order = sorted(range(len(cands)), key=lambda i: -(cands[i].ce or -1e9))
    ce_rank = {i: r for r, i in enumerate(ce_order)}
    lowered = query.lower()
    asks_docs = bool(_ASKS_DOCS.search(lowered))
    asks_tests = bool(_ASKS_TESTS.search(lowered))
    rows = []
    for i, c in enumerate(cands):
        ch = c.chunk
        symbol = (ch.symbol or "").split(" (part")[0]
        last = symbol.split(".")[-1].lower()
        path = ch.path.lower()
        is_docs = ch.language in ("markdown", "text") or path.endswith((".md", ".rst", ".txt"))
        is_test = bool(_TEST_PATH.search(path))
        rows.append([
            c.rrf * 60,
            c.bm25 / max_bm25,
            1.0 / (1 + c.bm25_rank) if c.bm25_rank is not None else 0.0,
            c.vec,
            c.vec - max_vec,
            1.0 / (1 + c.vec_rank) if c.vec_rank is not None else 0.0,
            c.ce if c.ce is not None else 0.0,
            (c.ce - max_ce) if c.ce is not None else 0.0,
            1.0 / (1 + ce_rank[i]) if c.ce is not None else 0.0,
            _overlap(q_terms, symbol),
            _overlap(q_terms, path.rsplit("/", 1)[-1]),
            1.0 if last and (last in raw_words or symbol.lower() in raw_words) else 0.0,
            1.0 if ch.kind in ("function", "method", "class") else 0.0,
            # Docs and tests are usually noise, unless the question asks for them.
            1.0 if is_docs and not asks_docs else 0.0,
            1.0 if is_docs and asks_docs else 0.0,
            1.0 if is_test and not asks_tests else 0.0,
            1.0 if is_test and asks_tests else 0.0,
            math.log1p(ch.end_line - ch.start_line + 1),
        ])
    return rows


# ----------------------------------------------------------------- cross-encoder (HuggingFace)
class CrossEncoder:
    """HuggingFace cross-encoder run through ONNX (fastembed): no PyTorch, ~80 MB, CPU only."""

    def __init__(self, model_name: str):
        self.model_name = model_name
        self._model = None
        self._lock = threading.Lock()

    def _load(self):
        with self._lock:
            if self._model is None:
                os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
                from fastembed.rerank.cross_encoder import TextCrossEncoder

                log.info("Loading reranker %s (downloads once)", self.model_name)
                self._model = TextCrossEncoder(
                    model_name=self.model_name, cache_dir=str(settings.data_dir / "models")
                )
        return self._model

    @staticmethod
    def text_for(chunk: Chunk) -> str:
        head = f"{chunk.path}"
        if chunk.symbol:
            head += f" {chunk.kind} {chunk.symbol.split(' (part')[0]}"
        return f"{head}\n{chunk.text[:CE_TEXT_CHARS]}"

    def score(self, query: str, chunks: list[Chunk]) -> list[float]:
        if not chunks:
            return []
        model = self._load()
        return [float(s) for s in model.rerank(query, [self.text_for(c) for c in chunks], batch_size=16)]


_cross_encoder: CrossEncoder | None = None
_ce_lock = threading.Lock()


def get_cross_encoder() -> CrossEncoder:
    global _cross_encoder
    with _ce_lock:
        if _cross_encoder is None or _cross_encoder.model_name != settings.rerank_model:
            _cross_encoder = CrossEncoder(settings.rerank_model)
        return _cross_encoder


# ----------------------------------------------------------------- learned ranker (ML)
CE_FEATURES = [f for f in FEATURES if f.startswith("ce")]
FAST_FEATURES = [f for f in FEATURES if f not in CE_FEATURES]


class LearnedRanker:
    """Logistic regression over a subset of FEATURES, loaded from JSON weights."""

    def __init__(self, data: dict):
        names = data.get("features") or []
        if not names or any(f not in FEATURES for f in names):
            raise ValueError("ranker.json was trained with different features; retrain it")
        self.features = names
        self.cols = [FEATURES.index(f) for f in names]
        self.uses_ce = any(f in CE_FEATURES for f in names)
        self.mean = data["mean"]
        self.scale = data["scale"]
        self.coef = data["coef"]
        self.intercept = data["intercept"]

    def score(self, rows: list[list[float]]) -> list[float]:
        """rows hold every feature in FEATURES order; only the trained ones are used."""
        return [self.intercept + sum(w * ((row[c] - m) / s) for c, w, m, s in
                                     zip(self.cols, self.coef, self.mean, self.scale))
                for row in rows]


def load_models(path: Path = MODEL_FILE) -> dict[str, LearnedRanker]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return {name: LearnedRanker(m) for name, m in data["models"].items()}


_models: dict[str, LearnedRanker] = {}
_models_mtime: float | None = None
_models_lock = threading.Lock()


def get_learned_ranker(name: str = "ltr") -> LearnedRanker | None:
    """The trained model called `name` (reloaded when ranker.json changes), or None."""
    global _models, _models_mtime
    try:
        mtime = MODEL_FILE.stat().st_mtime
    except OSError:
        return None
    with _models_lock:
        if mtime != _models_mtime:
            _models, _models_mtime = load_models(), mtime
        return _models.get(name)


# ----------------------------------------------------------------- ordering
def order(query: str, cands: list[Candidate], method: str) -> list[Candidate]:
    """Sort candidates with the chosen method, falling back to RRF if a model is unavailable."""
    by_rrf = sorted(cands, key=lambda c: -c.rrf)
    if method == "rrf" or not cands:
        return by_rrf
    pool = by_rrf[: settings.rerank_candidates]
    rest = by_rrf[settings.rerank_candidates:]
    try:
        ranker = None
        if method in ("ltr", "ltr_ce"):
            ranker = get_learned_ranker(method)
            if ranker is None:
                log.warning("No trained ranker %r in app/ml/ranker.json; using RRF order", method)
                return by_rrf
        elif method != "rerank":
            log.warning("Unknown SEARCH_RANKER %r; using RRF order", method)
            return by_rrf
        if (ranker is None or ranker.uses_ce) and any(c.ce is None for c in pool):
            for c, s in zip(pool, get_cross_encoder().score(query, [c.chunk for c in pool])):
                c.ce = s
        if ranker is None:  # rerank
            return sorted(pool, key=lambda c: -c.ce) + rest
        scores = ranker.score(features(query, pool))
        return [c for _, c in sorted(zip(scores, pool), key=lambda t: -t[0])] + rest
    except Exception as e:  # e.g. offline and the model is not downloaded yet
        log.warning("Reranking failed, using RRF order: %s", e)
        return by_rrf
