"""Code-search evaluation and learning-to-rank training.

    python -m eval.retrieval            # compare rrf / rerank / ltr, write eval/results/retrieval.md
    python -m eval.retrieval --train    # also (re)train app/ml/ranker.json on all questions

For every labelled question the hybrid search returns ~30 candidates; each ranking method orders
them and we measure where the first correct chunk lands:

* Hit@k - share of questions with a correct chunk in the top k (the agent usually reads 6)
* MRR   - mean of 1/rank of the first correct chunk (0 if none in the top 10)
* pool  - share of questions whose correct chunk is among the candidates at all (the ceiling
          for any reranker)

The learned ranker is scored with leave-one-repository-out cross-validation: it is trained on
two repositories and tested on the third, so its numbers are for code it has never seen.
"""
from __future__ import annotations

import argparse
import json
import statistics
import time
from datetime import date

from eval.common import (
    BACKEND, RESULTS_DIR, EmbedOnlyProvider, check_labels, find_repos, load_dataset, matches,
    open_index,
)
from app.services.ranking import FAST_FEATURES, FEATURES, MODEL_FILE, features, get_cross_encoder
from app.config import settings

KS = (1, 3, 5)


def CE_CHARS() -> int:
    import app.services.ranking as ranking_module

    return ranking_module.CE_TEXT_CHARS
MRR_DEPTH = 10


def collect(dataset: dict) -> list[dict]:
    """Candidates, cross-encoder scores, features and labels for every question."""
    store, indexes = open_index()
    provider = EmbedOnlyProvider()
    repos = find_repos(store, list(dataset["repos"]))
    ce = get_cross_encoder()
    items = []
    for name, spec in dataset["repos"].items():
        meta = repos.get(name)
        if meta is None:
            print(f"! skipping {name}: not imported (import it in RepoLens first)")
            continue
        index = indexes.get(meta["id"])
        for problem in check_labels(index.chunks, spec["questions"], spec["prefix"]):
            print(f"! label problem in {name}: {problem}")
        for q in spec["questions"]:
            t0 = time.perf_counter()
            cands = indexes.candidates(meta["id"], q["q"], provider)
            t1 = time.perf_counter()
            cands.sort(key=lambda c: -c.rrf)
            pool = cands[: settings.rerank_candidates]
            for c, s in zip(pool, ce.score(q["q"], [c.chunk for c in pool])):
                c.ce = s
            t2 = time.perf_counter()
            items.append({
                "repo": name, "q": q["q"], "style": q.get("style", "natural"),
                "pool": pool,
                "labels": [int(matches(c.chunk, q["gold"], spec["prefix"])) for c in pool],
                "X": features(q["q"], pool),
                "ms_search": (t1 - t0) * 1000, "ms_rerank": (t2 - t1) * 1000,
            })
    return items


def first_hit(order: list[int], labels: list[int]) -> int | None:
    for rank, i in enumerate(order):
        if labels[i]:
            return rank
    return None


def summarise(ranks: list[int | None]) -> dict:
    n = len(ranks) or 1
    out = {f"hit@{k}": sum(r is not None and r < k for r in ranks) / n for k in KS}
    out["mrr"] = sum(1 / (r + 1) for r in ranks if r is not None and r < MRR_DEPTH) / n
    out["n"] = len(ranks)
    return out


# The trained models: name -> features they use (SEARCH_RANKER picks one at runtime).
VARIANTS = {"ltr": FAST_FEATURES, "ltr_ce": FEATURES}


def cols(X: list[list[float]], names: list[str]) -> list[list[float]]:
    keep = [FEATURES.index(f) for f in names]
    return [[row[i] for i in keep] for row in X]


def fit(X: list[list[float]], y: list[int], names: list[str]) -> dict:
    """Standardise features, then fit a class-balanced logistic regression."""
    from sklearn.linear_model import LogisticRegression
    from sklearn.preprocessing import StandardScaler

    scaler = StandardScaler().fit(X)
    scale = [s if s > 1e-9 else 1.0 for s in scaler.scale_]
    Xs = [[(x - m) / s for x, m, s in zip(row, scaler.mean_, scale)] for row in X]
    model = LogisticRegression(C=0.5, class_weight="balanced", max_iter=2000).fit(Xs, y)
    return {"features": names, "mean": [float(m) for m in scaler.mean_], "scale": [float(s) for s in scale],
            "coef": [float(c) for c in model.coef_[0]], "intercept": float(model.intercept_[0])}


def score_with(weights: dict, X: list[list[float]]) -> list[float]:
    return [weights["intercept"] + sum(w * (x - m) / s for x, w, m, s in
                                       zip(row, weights["coef"], weights["mean"], weights["scale"]))
            for row in X]


def evaluate(items: list[dict]) -> dict:
    """Rank of the first correct chunk per question, for each method."""
    ranks: dict[str, list] = {"rrf": [], "rerank": [], **{v: [] for v in VARIANTS}}
    repos = sorted({it["repo"] for it in items})
    learned: dict[str, dict[int, int | None]] = {v: {} for v in VARIANTS}
    for variant, keep in VARIANTS.items():
        for held_out in repos:  # leave-one-repository-out cross-validation
            train = [it for it in items if it["repo"] != held_out]
            X = [row for it in train for row in cols(it["X"], keep)]
            y = [lab for it in train for lab in it["labels"]]
            if len(set(y)) < 2:
                continue
            weights = fit(X, y, keep)
            for idx, it in enumerate(items):
                if it["repo"] == held_out:
                    s = score_with(weights, cols(it["X"], keep))
                    learned[variant][idx] = first_hit(sorted(range(len(s)), key=lambda i: -s[i]), it["labels"])
    for idx, it in enumerate(items):
        n = len(it["pool"])
        ranks["rrf"].append(first_hit(list(range(n)), it["labels"]))  # pool is already in RRF order
        ce = [c.ce for c in it["pool"]]
        ranks["rerank"].append(first_hit(sorted(range(n), key=lambda i: -ce[i]), it["labels"]))
        for variant in learned:
            ranks[variant].append(learned[variant].get(idx))
    return ranks


def report(items: list[dict], ranks: dict) -> tuple[str, dict]:
    groups = {"all": list(range(len(items)))}
    for repo in sorted({it["repo"] for it in items}):
        groups[repo] = [i for i, it in enumerate(items) if it["repo"] == repo]
    for style in ("natural", "identifier"):
        groups[f"style: {style}"] = [i for i, it in enumerate(items) if it["style"] == style]
    results: dict = {}
    for g, idxs in groups.items():
        results[g] = {m: summarise([ranks[m][i] for i in idxs]) for m in ranks}
        results[g]["pool"] = sum(any(items[i]["labels"]) for i in idxs) / (len(idxs) or 1)
    ms_search = statistics.median(it["ms_search"] for it in items)
    ms_rerank = statistics.median(it["ms_rerank"] for it in items)

    names = {"rrf": "Hybrid (BM25 + vectors, RRF)", "rerank": "+ HuggingFace cross-encoder",
             "ltr": "Learned ranker (ML, cross-validated) - default",
             "ltr_ce": "Learned ranker + cross-encoder features (ML, cross-validated)"}
    lines = [f"# Code search evaluation ({date.today()})", "",
             f"{len(items)} hand-labelled questions over {len(groups) - 3} repositories "
             f"(`eval/datasets/retrieval.json`). Embeddings: `{settings.embed_model or 'all-MiniLM-L6-v2'}`, "
             f"reranker: `{settings.rerank_model}` reading {CE_CHARS()} characters per chunk, "
             f"candidates reranked: {settings.rerank_candidates}.", "",
             "The learned ranker is tested with leave-one-repository-out cross-validation: each "
             "repository is scored by a model trained only on the other repositories.", "",
             "Method names match `SEARCH_RANKER`: `rrf` = hybrid only, `rerank` = HuggingFace "
             "cross-encoder, `ltr` = learned ranker, `ltr_ce` = learned ranker with cross-encoder features.", ""]
    for g, res in results.items():
        lines += [f"## {g} ({res['rrf']['n']} questions)", "",
                  "| Method | Hit@1 | Hit@3 | Hit@5 | MRR@10 |", "|---|---|---|---|---|"]
        for m in ranks:
            r = res[m]
            lines.append(f"| {names[m]} | {r['hit@1']:.0%} | {r['hit@3']:.0%} | {r['hit@5']:.0%} | {r['mrr']:.3f} |")
        lines += ["", f"Correct chunk among the candidates at all: {res['pool']:.0%}", ""]
    lines += ["## Speed (median per question, CPU)", "",
              f"- hybrid search: {ms_search:.0f} ms", f"- cross-encoder on {settings.rerank_candidates} candidates: {ms_rerank:.0f} ms", ""]
    misses = [(items[i], ranks["ltr"][i]) for i in range(len(items)) if ranks["ltr"][i] is None or ranks["ltr"][i] >= 5]
    if misses:
        lines += ["## Questions the learned ranker still misses in the top 5", ""]
        lines += [f"- {it['repo']}: \"{it['q']}\" (first correct at "
                  f"{'not in candidates' if r is None else f'rank {r + 1}'})" for it, r in misses]
        lines.append("")
    return "\n".join(lines), {"results": results, "median_ms": {"search": ms_search, "rerank": ms_rerank}}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dataset", default="retrieval.json")
    ap.add_argument("--train", action="store_true", help="save a ranker trained on all questions")
    ap.add_argument("--candidates", type=int, help="override RERANK_CANDIDATES")
    ap.add_argument("--ce-chars", type=int, help="override how much of each chunk the reranker reads")
    ap.add_argument("--out", default="retrieval", help="results file name (without extension)")
    args = ap.parse_args()
    if args.candidates:
        settings.rerank_candidates = args.candidates
    if args.ce_chars:
        import app.services.ranking as ranking_module

        ranking_module.CE_TEXT_CHARS = args.ce_chars

    dataset = load_dataset(args.dataset)
    print("Collecting candidates and cross-encoder scores...")
    items = collect(dataset)
    if not items:
        raise SystemExit("No repositories from the dataset are imported.")
    ranks = evaluate(items)
    text, data = report(items, ranks)
    RESULTS_DIR.mkdir(exist_ok=True)
    (RESULTS_DIR / f"{args.out}.md").write_text(text, encoding="utf-8")
    (RESULTS_DIR / f"{args.out}.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
    print(text)

    if args.train:
        y = [lab for it in items for lab in it["labels"]]
        models = {v: fit([row for it in items for row in cols(it["X"], names)], y, names)
                  for v, names in VARIANTS.items()}
        info = {"trained_on_questions": len(items), "positives": sum(y), "rows": len(y),
                "date": str(date.today()), "reranker": settings.rerank_model,
                "cross_validated": {m: data["results"]["all"][m] for m in ranks}}
        MODEL_FILE.parent.mkdir(exist_ok=True)
        MODEL_FILE.write_text(json.dumps({"models": models, "info": info}, indent=2), encoding="utf-8")
        print(f"\nSaved {MODEL_FILE.relative_to(BACKEND)}. Weights of the default model (ltr):")
        m = models["ltr"]
        for name, w in sorted(zip(m["features"], m["coef"]), key=lambda t: -abs(t[1])):
            print(f"  {name:15s} {w:+.3f}")


if __name__ == "__main__":
    main()
