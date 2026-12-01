"""End-to-end answer evaluation: runs the real agent (LangGraph workflow + tools + LLM) on
eval/datasets/answers.json and grades every answer.

    python -m eval.answers                  # all questions
    python -m eval.answers --limit 2        # first two (saves free-tier tokens)

Metrics per answer:
* facts     - share of the expected facts the answer states, judged by the LLM (LLM-as-a-judge,
              one strict yes/no per fact). In Find-bugs mode this is bug-detection recall.
* cites     - the answer cites at least one of the files a correct answer needs
* valid     - share of `path:lines` citations that point at a real file and real line numbers
              (hallucinated citations count against it)
* tools / s - tool calls made and seconds taken

Find-bugs answers are graded from the chat text only: nothing is saved to the Findings tab.
Uses the chat provider from backend/.env (Groq's free tier by default), so it costs tokens.
"""
from __future__ import annotations

import argparse
import json
import re
import time
from datetime import date

from eval.common import RESULTS_DIR, find_repos, load_dataset, open_index
from app.config import settings
from app.services.agent import run_chat
from app.services.llm import Message, describe_error, get_provider

CITE = re.compile(r"`([^`\s]+\.[A-Za-z]\w{0,5}):(\d+)(?:-(\d+))?`")

JUDGE_SYSTEM = "You are a strict grader of answers about source code. Output only JSON."
JUDGE_PROMPT = """Below is an answer to the question "{q}", followed by a numbered list of facts.
For each fact decide whether the answer clearly states it (same meaning; wording may differ).
A fact that is only hinted at, or stated wrongly, does not count.
Return ONLY a JSON array like [{{"fact": 1, "stated": true}}, ...].

Answer:
<<<
{answer}
>>>

Facts:
{facts}"""


def check_citations(answer: str, files: list[str], line_counts: dict[str, int]) -> tuple[int, int, set[str]]:
    """(valid, total, cited paths) for the `path:start-end` citations in an answer."""
    known = set(files)
    valid = total = 0
    cited: set[str] = set()
    for path, start, end in CITE.findall(answer):
        total += 1
        cited.add(path)
        lines = line_counts.get(path)
        if path in known and lines is not None and 1 <= int(start) <= int(end or start) <= lines:
            valid += 1
    return valid, total, cited


def judge(provider, q: str, answer: str, facts: list[str]) -> list[bool]:
    listing = "\n".join(f"{i + 1}. {f}" for i, f in enumerate(facts))
    raw = provider.complete(JUDGE_SYSTEM, JUDGE_PROMPT.format(q=q, answer=answer[:9000], facts=listing))
    start, end = raw.find("["), raw.rfind("]")
    verdicts = json.loads(raw[start:end + 1]) if start != -1 else []
    stated = {int(v.get("fact", 0)): bool(v.get("stated")) for v in verdicts if isinstance(v, dict)}
    return [stated.get(i + 1, False) for i in range(len(facts))]


def run_one(item: dict, meta: dict, store, indexes, provider) -> dict:
    started = time.perf_counter()
    answer, tool_calls, error = "", 0, None
    try:
        for ev in run_chat(meta, [Message("user", item["q"])], item["mode"], store, indexes, provider):
            if ev["type"] == "tool_call":
                tool_calls += 1
            elif ev["type"] == "answer":
                answer = ev["content"]
    except Exception as e:  # rate limits etc.: record and continue with the next question
        error = describe_error(e)
    seconds = time.perf_counter() - started

    files = store.file_tree(meta["id"])
    counts = {}
    for path in {p for p, _, _ in CITE.findall(answer)}:
        try:
            counts[path] = len(store.read_text(meta["id"], path).splitlines())
        except Exception:
            pass
    valid, total, cited = check_citations(answer, files, counts)
    stated: list[bool] = []
    if answer and not error:
        try:
            stated = judge(provider, item["q"], answer, item["facts"])
        except Exception as e:
            error = f"judge failed: {describe_error(e)}"
    return {
        "repo": item["repo"], "mode": item["mode"], "q": item["q"], "error": error,
        "facts": sum(stated) / len(item["facts"]) if stated else None,
        "missed": [f for f, ok in zip(item["facts"], stated) if not ok],
        "cites": (bool(cited & set(item["must_cite"])) if item["must_cite"] else None),
        "valid": (valid / total) if total else None, "citations": total,
        "tools": tool_calls, "seconds": round(seconds, 1), "answer": answer,
    }


def report(rows: list[dict]) -> str:
    def pct(v):
        return "-" if v is None else f"{v:.0%}"

    ok = [r for r in rows if not r["error"]]
    mean = lambda key: (sum(r[key] for r in ok if r[key] is not None) /  # noqa: E731
                        max(1, sum(r[key] is not None for r in ok)))
    lines = [f"# Answer evaluation ({date.today()})", "",
             f"Chat model: `{settings.llm_provider}`, search ranker: `{settings.search_ranker}`. "
             f"{len(ok)}/{len(rows)} questions answered.", "",
             "| Repo | Mode | Question | Facts | Cites right file | Valid citations | Tools | Seconds |",
             "|---|---|---|---|---|---|---|---|"]
    for r in rows:
        if r["error"]:
            lines.append(f"| {r['repo']} | {r['mode']} | {r['q']} | error: {r['error'][:80]} | | | | |")
            continue
        cites = "-" if r["cites"] is None else ("yes" if r["cites"] else "no")
        lines.append(f"| {r['repo']} | {r['mode']} | {r['q']} | {pct(r['facts'])} | {cites} | "
                     f"{pct(r['valid'])} ({r['citations']}) | {r['tools']} | {r['seconds']} |")
    if ok:
        cite_rows = [r for r in ok if r["cites"] is not None]
        lines += ["", "**Averages:** "
                  f"facts {mean('facts'):.0%}, right file cited {sum(r['cites'] for r in cite_rows)}/{len(cite_rows)}, "
                  f"valid citations {mean('valid'):.0%}, "
                  f"{sum(r['seconds'] for r in ok) / len(ok):.0f} s per answer."]
    missed = [(r, f) for r in ok for f in r["missed"]]
    if missed:
        lines += ["", "## Facts the answers missed", ""]
        lines += [f"- {r['repo']} / {r['q']}: {f}" for r, f in missed]
    return "\n".join(lines) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dataset", default="answers.json")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--out", default="answers")
    args = ap.parse_args()

    items = load_dataset(args.dataset)["questions"]
    if args.limit:
        items = items[: args.limit]
    store, indexes = open_index()
    repos = find_repos(store, sorted({i["repo"] for i in items}))
    provider = get_provider()
    rows = []
    for item in items:
        meta = repos.get(item["repo"])
        if meta is None:
            print(f"! skipping {item['repo']}: not imported")
            continue
        print(f"> {item['repo']} [{item['mode']}] {item['q']}", flush=True)
        row = run_one(item, meta, store, indexes, provider)
        print(f"  facts={row['facts']} cites={row['cites']} valid={row['valid']} "
              f"tools={row['tools']} {row['seconds']}s {row['error'] or ''}", flush=True)
        rows.append(row)
    RESULTS_DIR.mkdir(exist_ok=True)
    text = report(rows)
    (RESULTS_DIR / f"{args.out}.md").write_text(text, encoding="utf-8")
    (RESULTS_DIR / f"{args.out}.json").write_text(json.dumps(rows, indent=2), encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
