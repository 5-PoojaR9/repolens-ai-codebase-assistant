""""Find the bugs": a review in which the program, not the AI, decides what gets read.

Left to itself the AI opens a few files it likes, forgets them when the request gets too long, and
then says the project is fine. So for a general request RepoLens goes through the code itself:

* rank_files: code files, the risky ones first (login, API, database); tests are left out
* plan: cuts them into parts that fit in one request, at function boundaries
* choose: only the files that matter most, or everything
* run_review: the AI reviews one part at a time and must quote a real line for every bug. After every
  few parts the bugs are checked and saved, and the report so far is shown, so Stop loses at most
  the last few parts
* progress is saved per repository with the bugs found, so asking again reads only files that are new
  or changed. The same code gives the same report, although an AI never answers twice the same
* coverage_note: how much was read, counted here and not claimed by the AI
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Callable, Iterator

from app.config import settings
from app.services.analysis import (
    SEVERITY_RANK, _ai_candidate_to_finding, _is_test_path, _same_issue, scan_secrets,
)
from app.services.chunker import TS_LANGUAGES, chunk_file
from app.services.llm import LLMProvider, is_daily_limit
from app.services.repo_store import RepoStore, detect_language
from app.services.review_check import mark_review
from app.services.routes import find_routes, role_note

log = logging.getLogger(__name__)

PART_CHARS = 10_000      # code per request; with the instructions this fits the free request limit
MAX_LINE = 300           # longer lines (data, minified code) are cut
MAX_ISSUES_PER_PART = 6
MAX_ISSUES_SHOWN = 40    # the rest is in the Findings tab; keeps the chat message a sendable size
CHECKS_VERSION = 2       # raise this when the checks get better: saved results are then not used any more
PARTS_PER_CHECK = 4      # after this many parts: check and save the bugs, show the report so far
DAILY_LIMIT = "the AI's free limit for today is used up. You can continue later, at the latest tomorrow"
WAIT_SECONDS = 45        # when the AI's free limit per minute is used up ...
MAX_WAITS = 3            # ... this many times in a row, then stop
# The chat looks for these texts (ChatPanel.tsx): the first one becomes the Continue button, the other
# two are the parts of the report that are folded up.
CONTINUE_HINT = "▶️ **Continue** reads the rest."
CHECK_YOURSELF = "## To check yourself"
WHAT_WAS_READ = "## What was read"
CODE = {"python", "vue", "svelte", "shell", "powershell", "dart", "lua", "groovy", "r", *TS_LANGUAGES}

# ------------------------------------------------------------------ what is being asked
_ASKS = re.compile(r"\b(?:bugs?|issues?|problems?|vulnerabilit\w+|errors?|mistakes?|flaws?|security|wrong|review|audit|scan|everything)\b", re.I)
_CONTINUE = re.compile(r"^\W*(?:please |yes |ok |okay )*(?:continue|keep going|go on|next(?: files?| part)?|(?:do |read |review )?the rest)\W*$", re.I)
_EVERYTHING = re.compile(r"\b(?:everything|whole|entire|complete(?:ly)?|full|every (?:single )?(?:file|line)"
                         r"|all (?:of )?(?:the |my |our )?(?:files|code|lines))\b", re.I)
_AGAIN = re.compile(r"\b(?:again|afresh|fresh|from scratch|re-?(?:check|scan|read|do))\b", re.I)
_CHECK_AGAIN = re.compile(r"^\W*(?:please )?(?:(?:check|scan|review|read|do)(?: it| this| that| everything| the (?:code|project))?"
                          r" (?:again|from scratch)|re-?(?:check|scan)(?: it| this| the (?:code|project))?)\W*$", re.I)
_FOLLOW_UP = re.compile(
    r"\b(?:earlier|previous\w*|reported|scanner|flagged|false.?positive|explain|why|how (?:do|can|to)|what (?:does|is)|is (?:this|it|that)|"
    r"(?:this|that|these|those) (?:bugs?|issues?|problems?|errors?|findings?|one)|fix (?:it|this|that|them)|"
    r"you (?:said|found|reported)|a real|#\d+|(?:bug|issue|number) \d+)\b", re.I)
_FILE_NAME = re.compile(r"[\w@.-]+(?:/[\w@.-]+)*\.[A-Za-z]\w{0,5}\b")
_FOLDER = re.compile(r"`([\w@.-]+(?:/[\w@.-]+)*)/?`|((?:[\w@.-]+/)+[\w@.-]*)|\b([\w@-]+)\s+(?:folder|directory)\b", re.I)
# Words that say nothing about WHERE to look. Anything else in the request does.
_GENERAL = set("""find check look search review scan audit detect show list tell give get me any all are is there in the this
 my our for of on at with and or to a an please can could you would now again also more other remaining rest files file
 part parts bugs bug issues issue problems problem vulnerabilities vulnerability errors error mistakes mistake flaws flaw
 security secure performance critical high serious major severe important real possible potential whole entire full
 complete project projects repo repository code codebase app application program website site system source every
 everything it through thoroughly carefully deeply line by some have has does do i want need what which wrong report
 hidden logic crash crashes fix fixes them if hey hi just out from here inside scratch fresh afresh""".split())


def review_request(messages: list, files: list[str]) -> tuple[list[str], str, bool] | None:
    """(files, scope, forget the saved results) when the chat asks for a review, else None. Scope: "important" (the normal
    choice), "all", or "named" for one file or folder. After an unfinished report, "Continue" reads all
    that is left ("rest"), or the rest of the named files."""
    users = [m.content for m in messages if m.role == "user"]
    last_answer = next((m.content for m in reversed(messages) if m.role == "assistant"), "")
    question = users[-1] if users else ""
    more = bool(_CONTINUE.match(question.strip()))
    if more:
        question = next((q for q in reversed(users) if not _CONTINUE.match(q.strip())), "") if CONTINUE_HINT in last_answer else ""
    wanted = requested_files(question, files)
    if not wanted:
        return None
    return wanted, "named" if len(wanted) < len(files) else "rest" if more else "all" if _EVERYTHING.search(question) else "important", (
        not more and bool(_AGAIN.search(question)))


def requested_files(question: str, files: list[str]) -> list[str] | None:
    """The files a "find the bugs" request is about: all of them, or the named file, folder or
    subject. None when it is something else, like a question about one issue: the agent takes those."""
    q = (question or "").strip()
    if _CHECK_AGAIN.match(q):
        return files
    if not q or len(q) > 250 or "```" in q or _FOLLOW_UP.search(q):
        return None
    named = _FILE_NAME.findall(q)
    if named:
        return [f for f in files if any(f == n or f.endswith("/" + n.lstrip("./")) for n in named)] or None
    if not _ASKS.search(q):
        return None

    def under(folder: str) -> list[str]:
        return [f for f in files if f.startswith(folder + "/") or f"/{folder}/" in f]

    for m in _FOLDER.finditer(q):
        if hits := under(next(g for g in m.groups() if g).strip("/")):
            return hits
    special = [w for w in re.findall(r"[\w-]+", q.lower()) if w not in _GENERAL]
    if not special:
        return files
    for w in special:   # "bugs in the frontend", "bugs in login"
        hits = under(w) or [f for f in files if w in [p.lower() for p in re.findall(
            r"[A-Z]?[a-z0-9]+|[A-Z]+", f.rsplit("/", 1)[-1].rsplit(".", 1)[0])]]
        if hits:
            return hits
    return None


# ------------------------------------------------------------------ which files first
_RISKY_NAME = [(re.compile(p, re.I), n) for p, n in [
    (r"auth|login|secur|session|passw|account|permission|payment|checkout|admin", 7),
    (r"(?:^|/)(?:main|app|server|index|api)\.\w+$|controller|route|handler|endpoint|views?\.", 6),
    (r"service|store|repositor|dao|database|(?:^|[/_])db|query|sql", 4),
    (r"upload|file|import|mail|exec|run|client", 2),
    (r"types?\.|constant|config|/ui/|styles?|theme|icon|\.d\.ts$", -4),
    (r"(?:^|/)(?:eval|scripts?|examples|docs?|migrations?|benchmarks?)/", -6)]]
_RISKY_CODE = [(re.compile(p, re.I), n) for p, n in [
    (r"\bexecute\w*\(|createQuery|\.query\(|\bSELECT\b.+\bFROM\b", 3),
    (r"subprocess|os\.system|\beval\(|\bexec\(|pickle|Runtime\.getRuntime|child_process|shell=True", 4),
    (r"password|token|cookie|secret", 2), (r"\bopen\(|readFile|FileInputStream|extractall", 1),
    (r"requests?\.|fetch\(|HttpClient|urlopen", 1)]]


def rank_files(store: RepoStore, repo_id: str, wanted: list[str]) -> list[tuple[str, str]]:
    """[(path, source)], the files where a bug hurts most first. A single named file may be a test."""
    routes = {r.file for r in find_routes(store, repo_id)}
    chosen, scored = set(wanted), []
    for rel, full in store.iter_source_files(repo_id):
        if rel not in chosen or (detect_language(rel) or "") not in CODE or (_is_test_path(rel) and len(wanted) > 1):
            continue
        try:
            source = full.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if not source.strip():
            continue
        score = sum(n for p, n in _RISKY_NAME if p.search(rel)) + sum(n for p, n in _RISKY_CODE if p.search(source))
        score += 5 if rel in routes else 0
        score -= 3 if detect_language(rel) in ("tsx", "vue", "svelte") else 0   # screens: the server matters more
        scored.append((score, len(source), rel, source))
    return [(rel, source) for _, _, rel, source in sorted(scored, key=lambda s: (-s[0], -s[1], s[2]))]


def choose(ranked: list[tuple[str, str]], scope: str) -> list[tuple[str, str]]:
    """For "important": the files at the top of the ranking, as many as fit in a few minutes. A
    small project is always read completely."""
    parts = lambda files: len(_pack([s for rel, src in files for s in split_file(rel, src)]))
    if scope != "important" or parts(ranked) <= settings.review_important_parts:
        return ranked
    n = 1
    while n < len(ranked) and parts(ranked[: n + 1]) <= settings.review_important_parts:
        n += 1
    return ranked[:n]


# ------------------------------------------------------------------ parts
@dataclass
class Segment:
    path: str
    start: int
    end: int
    text: str


@dataclass
class Review:
    """What one run read and found."""
    scope: str = "all"
    files: dict[str, int] = field(default_factory=dict)            # every file in scope -> its lines
    all_lines: int = 0                                             # the whole project
    all_before: int = 0                                            # its lines read in earlier runs
    before: dict[str, int] = field(default_factory=dict)           # lines read in earlier runs
    read: list[Segment] = field(default_factory=list)
    items: list[dict] = field(default_factory=list)
    checked: list[dict] = field(default_factory=list)              # what the check said about each item
    total: int = 0                                                 # parts to read in this run
    done: int = 0
    stopped: str = ""                                              # why it ended early
    saved: list[dict] = field(default_factory=list)                # bugs of unchanged files, from earlier runs


def split_file(path: str, source: str, first: int = 1) -> list[Segment]:
    """The file from line `first` on, cut between functions where possible."""
    lines = source.splitlines()
    starts = {c.start_line for c in chunk_file(path, source, detect_language(path) or "text")}
    out, at = [], first
    while at <= len(lines):
        size, end = 0, at - 1
        while end < len(lines):
            size += min(len(lines[end]), MAX_LINE) + 8
            if size > PART_CHARS and end >= at:
                break
            end += 1
        if end < len(lines):   # stop before the function that does not fit, unless it is very long
            cut = max((s for s in starts if at + (end - at) // 2 < s <= end + 1), default=end + 1)
            end = cut - 1
        text = "\n".join(f"{n:>4} | {lines[n - 1][:MAX_LINE]}" for n in range(at, end + 1))
        out.append(Segment(path, at, end, text))
        at = end + 1
    return out


def _pack(segments: list[Segment]) -> list[list[Segment]]:
    """Small files travel together in one request."""
    parts: list[list[Segment]] = []
    size = 0
    for s in segments:
        if parts and size + len(s.text) <= PART_CHARS:
            parts[-1].append(s)
            size += len(s.text)
        else:
            parts.append([s])
            size = len(s.text)
    return parts


def _progress_file(store: RepoStore, repo_id: str):
    return store.repo_dir(repo_id) / "review_progress.json"


def _load_progress(store: RepoStore, repo_id: str) -> dict:
    """{path: {"digest", "read_to", "bugs": [issue with "state" and "reason"]}}"""
    try:
        saved = json.loads(_progress_file(store, repo_id).read_text(encoding="utf-8"))
        return saved["files"] if saved.get("version") == CHECKS_VERSION else {}
    except (OSError, ValueError, KeyError, AttributeError):
        return {}


def _save_progress(store: RepoStore, repo_id: str, progress: dict) -> None:
    _progress_file(store, repo_id).write_text(json.dumps({"version": CHECKS_VERSION, "files": progress}), encoding="utf-8")


def _digest(source: str) -> str:
    return hashlib.sha1(source.encode("utf-8", "replace")).hexdigest()


def plan(store: RepoStore, repo_id: str, wanted: list[str], scope: str = "all", fresh: bool = False
         ) -> tuple[Review, list[list[Segment]], dict, dict]:
    """(review with the saved bugs, the parts still to read, saved progress, file -> digest)"""
    everything = rank_files(store, repo_id, wanted)
    ranked = choose(everything, scope)
    progress = _load_progress(store, repo_id)
    digests = {rel: _digest(src) for rel, src in everything}
    done = {rel: p["read_to"] for rel, p in progress.items() if digests.get(rel) == p.get("digest")}
    review = Review(scope=scope, files={rel: len(src.splitlines()) for rel, src in ranked})
    if fresh:
        for rel in digests:
            progress.pop(rel, None)
            done.pop(rel, None)
    titles: set[str] = set()
    for i in (i for rel in digests if rel in done for i in progress[rel].get("bugs", [])):
        if i["title"].lower() in titles:
            i = {**i, "title": f"{i['title']} ({i['path'].rsplit('/', 1)[-1]}, line {i['start_line']})"}
        titles.add(i["title"].lower())
        review.saved.append(i)
    if scope != "rest":              # "Continue" shows only what is new
        review.items = list(review.saved)
        review.checked = [{k: i[k] for k in ("title", "state", "reason")} for i in review.saved]
    review.before = {rel: min(done.get(rel, 0), n) for rel, n in review.files.items()}
    sizes = {rel: len(src.splitlines()) for rel, src in everything}
    review.all_lines = sum(sizes.values())
    review.all_before = sum(min(done.get(rel, 0), n) for rel, n in sizes.items())
    parts = _pack([s for rel, src in ranked for s in split_file(rel, src, done.get(rel, 0) + 1)])
    review.total = len(parts)
    return review, parts, progress, digests


# ------------------------------------------------------------------ the review itself
REVIEW_SYSTEM = "You are a careful senior engineer looking for real bugs in code. Output only JSON."
REVIEW_PROMPT = """Review the code below for real bugs. Read every line. Look for: wrong logic, crashes \
(null/None, index, type errors), unhandled errors, injection (SQL, command), missing permission checks, \
path traversal, unsafe deserialization, weak password hashing (MD5, SHA-1), switched-off security checks \
(like verify=False), resources not closed, race conditions, data loss, very slow code. Go through the \
code function by function and report every one that has a real bug, not only the worst.

Rules:
- Only report what is clearly wrong in the code AS IT IS TODAY and what would really happen.
- You see only part of the project. Never report that something is undefined, unused, missing or not \
checked when it may be in another file or in lines you do not see.
- Do not report: style, naming, missing comments/types/tests/logging, "could be a problem if someone \
changes it", sample values, or behaviour that a comment explains as intended.
- No guesses. An empty list [] is a good answer for good code.

Return ONLY a JSON array (no markdown). Each item:
{{"path": "file", "quote": "ONE line with the problem, copied exactly", "title": "short title", \
"severity": "critical|high|medium|low", "category": "security|bug|quality", \
"what": "1-2 simple sentences: what is wrong", "scenario": "a concrete example of what goes wrong", \
"fix": "one sentence", "fix_code": "the corrected lines, or empty"}}

{context}{code}"""


def _context(part: list[Segment], sources: dict[str, str], note: str) -> str:
    """Names the AI can't see in this part, so that it does not call them undefined."""
    out = [note] if note else []
    for s in part:
        lines = sources[s.path].splitlines()
        if s.start == 1 and s.end >= len(lines):
            continue
        names = [c.symbol for c in chunk_file(s.path, sources[s.path], detect_language(s.path) or "text")
                 if c.symbol and "(part" not in c.symbol and not s.start <= c.start_line <= s.end]
        imports = [ln.strip() for ln in lines[: s.start - 1] if re.match(r"\s*(?:import|from|using|#include)\b", ln)]
        if imports:
            out.append(f"{s.path} also has these imports: " + "; ".join(imports)[:700])
        if names:
            out.append(f"{s.path} also defines: " + ", ".join(dict.fromkeys(names))[:700])
    return "\n".join(out) + "\n\n" if out else ""


def _norm(text: str) -> str:
    return " ".join(str(text or "").split())


def _line_of(quote: str, segment: Segment, lines: list[str]) -> int | None:
    """The line number of a quoted line, or None when that line is not in the code shown."""
    for q in str(quote or "").splitlines():
        want = _norm(re.sub(r"^\s*\d+\s*\|", "", q)).strip("`")
        if len(want) < 6:
            continue
        for n in range(segment.start, segment.end + 1):
            if want in _norm(lines[n - 1]):
                return n
    return None


def _read_issues(raw: str) -> list[dict] | None:
    start, end = raw.find("["), raw.rfind("]")
    if start == -1 or end < start:
        return None
    try:
        items = json.loads(raw[start : end + 1])
    except ValueError:
        return None
    return [i for i in items if isinstance(i, dict)] if isinstance(items, list) else None


def _is_rate_limit(e: Exception) -> bool:
    return getattr(e, "status_code", None) == 429 or "rate limit" in str(e).lower()


def run_review(store: RepoStore, repo_id: str, wanted: list[str], scope: str, provider: LLMProvider,
               check: Callable[[str, list[dict]], dict], fresh: bool = False) -> Iterator[dict]:
    """Reads all parts one after another and yields events for the UI. `check` compares new bugs with
    the code and saves them. Every few parts the report so far goes out as an "answer" event."""
    review, parts, progress, digests = plan(store, repo_id, wanted, scope, fresh)
    sources = {rel: store.read_text(repo_id, rel)
               for rel in {s.path for p in parts for s in p} | {i["path"] for i in review.saved}}
    note = role_note(store, repo_id) or ""
    secrets = possible_secrets(store, repo_id) if scope != "rest" else []   # they were in the first report
    totals = {"added": [], "duplicates": [], "rejected": []}
    known = {i["path"] for i in review.saved}
    seen = [f for i in review.saved if (f := _ai_candidate_to_finding(i, known, store, repo_id))]   # reported already
    new: list[dict] = []           # bugs of the parts since the last check
    unsaved: list[list[Segment]] = []

    def finish_batch() -> Iterator[dict]:
        found = _without_repeats(new, seen, review, store, repo_id)
        failed, verdicts = False, {}
        if found:
            yield {"type": "tool_call", "name": "check_review", "args": {}}
            outcome = check(write_answer(found, sources), found)
            failed = outcome["failed"]
            yield {"type": "tool_result", "name": "check_review", "preview": "could not be checked" if failed else "checked"}
            review.items += found
            checked = outcome["checked"] or [
                {"title": i["title"], "state": "unproven", "reason": "the check could not run"} for i in found]
            review.checked += checked
            verdicts = {c["title"]: c for c in checked if c["state"] != "wrong"}
            for k in totals:
                totals[k] += outcome[k]
        if failed:
            # Not marked as read, so these parts come back next time.
            review.stopped = (DAILY_LIMIT if outcome.get("daily_limit") else "the check against the code could not run")
            review.done -= len(unsaved)
            review.read = review.read[: len(review.read) - sum(map(len, unsaved))]
        else:                      # only now: a part counts as read when its bugs are saved
            for s in (s for p in unsaved for s in p):
                entry = progress.get(s.path) or {}
                if entry.get("digest") != digests[s.path]:
                    entry = progress[s.path] = {"digest": digests[s.path], "bugs": []}
                entry["read_to"] = s.end
            for i in found:
                if c := verdicts.get(i["title"]):
                    progress[i["path"]]["bugs"].append({**i, "state": c["state"], "reason": c["reason"]})
            _save_progress(store, repo_id, progress)
        new.clear()
        unsaved.clear()
        yield {"type": "answer", "content": report(review, sources, secrets)}
        if totals["added"] or totals["duplicates"]:      # claims that were wrong are only in the log
            yield {"type": "findings_added", "count": len(totals["added"]),
                   "titles": [f["title"] for f in totals["added"]][:10],
                   "unconfirmed": sum(f["confidence"] == "unconfirmed" for f in totals["added"]),
                   "duplicates": totals["duplicates"][:50], "rejected": []}

    for n, part in enumerate(parts, 1):
        shown = ", ".join(f"{s.path.rsplit('/', 1)[-1]}:{s.start}-{s.end}" for s in part[:3]) + (
            f" and {len(part) - 3} more" if len(part) > 3 else "")
        real = sum(c["state"] == "proven" for c in review.checked)
        yield {"type": "tool_call", "name": "review_code",
               "args": {"part": n, "of": len(parts), "code": shown, "found": real}}
        code = "\n\n".join(f"### {s.path} (lines {s.start}-{s.end} of {len(sources[s.path].splitlines())})\n{s.text}" for s in part)
        prompt = REVIEW_PROMPT.format(context=_context(part, sources, note), code=code)
        issues, waits, replies = None, 0, 0
        while issues is None and replies < 2 and not review.stopped:
            try:
                issues = _read_issues(provider.complete(
                    REVIEW_SYSTEM, prompt + ("\n\nReturn ONLY the JSON array." if replies else "")))
                replies += 1           # an unreadable reply is asked for once more
            except Exception as e:
                if is_daily_limit(e) or not _is_rate_limit(e) or waits == MAX_WAITS:
                    if not review.read:
                        raise          # nothing to show yet: let the usual error message explain it
                    log.exception("The review stopped early")
                    review.stopped = (DAILY_LIMIT if is_daily_limit(e)
                                      else "the AI's free limit per minute is used up. Wait a few minutes, then continue"
                                      if _is_rate_limit(e) else "the AI could not be reached")
                    break
                waits += 1
                yield {"type": "tool_call", "name": "review_wait", "args": {"seconds": WAIT_SECONDS}}
                time.sleep(WAIT_SECONDS)
        if issues is None:
            review.stopped = review.stopped or "the AI's reply for the next part could not be read"
            yield {"type": "tool_result", "name": "review_code", "preview": "stopped"}
            break                      # parts are read in order, so don't jump over one
        for i in issues[:MAX_ISSUES_PER_PART]:
            place = next(((s, at) for s in part if len(part) == 1 or str(i.get("path", "")).endswith(s.path.rsplit("/", 1)[-1])
                          if (at := _line_of(i.get("quote"), s, sources[s.path].splitlines()))), None)
            if place is None or not _norm(i.get("title")):
                log.info("Dropped a claim whose quoted line is not in the code: %s", _norm(i.get("title"))[:100])
                continue
            severity = str(i.get("severity", "")).lower()
            new.append({
                "title": _norm(i["title"]).strip("`*# .")[:100], "path": place[0].path, "start_line": place[1],
                "end_line": place[1], "severity": severity if severity in SEVERITY_RANK else "medium",
                "category": i.get("category"), "description": _norm(i.get("what")),
                "scenario": _norm(i.get("scenario")), "fix": _norm(i.get("fix")),
                "fix_code": str(i.get("fix_code") or "").replace("```", "").strip("\n")[:1200]})
        review.read += part
        review.done = n
        unsaved.append(part)
        yield {"type": "tool_result", "name": "review_code", "preview": "read"}
        if n % PARTS_PER_CHECK == 0 and n < len(parts):
            yield from finish_batch()
            if review.stopped:
                return
    yield from finish_batch()


def _without_repeats(new: list[dict], seen: list[dict], review: Review, store: RepoStore, repo_id: str) -> list[dict]:
    files, kept = set(review.files), []
    titles = {i["title"].lower() for i in review.items}
    for i in sorted(new, key=lambda i: SEVERITY_RANK[i["severity"]]):
        f = _ai_candidate_to_finding(i, files, store, repo_id)
        if f is None or any(_same_issue(f, k) for k in seen):
            continue
        if i["title"].lower() in titles:       # the check finds an issue by its title
            i["title"] += f" ({i['path'].rsplit('/', 1)[-1]}, line {i['start_line']})"
        titles.add(i["title"].lower())
        seen.append(f)
        kept.append(i)
    return kept


def write_answer(items: list[dict], sources: dict[str, str]) -> str:
    out: list[str] = []
    last = ""
    for i in sorted(items, key=lambda i: SEVERITY_RANK[i["severity"]]):
        if i["severity"] != last:
            last = i["severity"]
            out.append(f"## {last.capitalize()}")
        lang = detect_language(i["path"]) or ""
        line = sources[i["path"]].splitlines()[i["start_line"] - 1].strip()[:MAX_LINE]
        out.append(f"### {i['title']}\n\n`{i['path']}:{i['start_line']}`\n\n```{lang}\n{line}\n```\n\n"
                   f"**What is wrong:** {i['description']}"
                   + (f"\n\n**What can happen:** {i['scenario']}" if i["scenario"] else "")
                   + (f"\n\n**Suggested fix:** {i['fix']}" if i["fix"] or i["fix_code"] else "")
                   + (f"\n\n```{lang}\n{i['fix_code']}\n```" if i["fix_code"] else ""))
    return "\n\n".join(out)


def report(review: Review, sources: dict[str, str], secrets: list[str] = []) -> str:
    """The whole answer, for what was read so far: one line, the bugs found in the code, and two
    sections that the chat folds up. Claims that turned out wrong are left out."""
    state = {c["title"]: c["state"] for c in review.checked}
    ranked = sorted(review.items, key=lambda i: SEVERITY_RANK[i["severity"]])
    bugs = [i for i in ranked if state.get(i["title"]) == "proven"]
    unsure = [i for i in ranked if state.get(i["title"]) == "unproven"]

    def section(items: list[dict]) -> str:
        shown = items[: MAX_ISSUES_SHOWN // 2]
        names = {i["title"] for i in shown}
        text = mark_review(write_answer(shown, sources), [c for c in review.checked if c["title"] in names])
        text = re.sub(r"^> \*\*Checked against the code:\*\*[^\n]*", "", text).strip()
        if len(items) > len(shown):
            text += f"\n\n*And {len(items) - len(shown)} less serious ones: see the Findings tab.*"
        return text

    top = summary(review, len(bugs), len(unsure) + len(secrets))
    out = [top]
    if bugs:
        out.append(section(bugs))
    elif not unsure and not secrets and CONTINUE_HINT not in top:   # no praise for a part of the code
        out.append(NOTHING_FOUND)
    if unsure or secrets:
        out.append(f"{CHECK_YOURSELF} ({len(unsure) + len(secrets)})")
        if unsure:
            out.append(re.sub(r"^## \w+\n+", "", section(unsure), flags=re.M))
        if secrets:
            out.append("### Possible passwords or keys in the code\n\nFound by a text search:\n\n" + "\n".join(secrets[:10])
                       + (f"\n- and {len(secrets) - 10} more" if len(secrets) > 10 else ""))
    if review.read:
        out.append(f"{WHAT_WAS_READ}\n\n{reviewed_list(review)}")
    return "\n\n".join(out)


# ------------------------------------------------------------------ what the user is told
def summary(review: Review, bugs: int, unsure: int) -> str:
    """The line on top. How much was read is counted, not claimed."""
    so_far = review.all_before + sum(s.end - s.start + 1 for s in review.read)
    more = " more" if review.scope == "rest" and review.all_before else ""
    text = (f"> **Read {so_far:,} of {review.all_lines:,} lines. Found {bugs or 'no'}{more} bug{'s' * (bugs != 1)}.**"
            + (f" {unsure} to check yourself." if unsure else "")
            + (" Earlier bugs are in the Findings tab." if more else ""))
    if not review.total:
        text += "\n>\n> The code has not changed, so this is the saved result. Write *check again* for a new check."
    if review.stopped:
        text += f"\n>\n> ⚠️ It stopped early because {review.stopped}."
    return text + (f"\n\n{CONTINUE_HINT}" if so_far < review.all_lines else "")


def reviewed_list(review: Review) -> str:
    spans: dict[str, list[int]] = {}
    for s in review.read:
        spans.setdefault(s.path, [s.start, s.end])[1] = s.end
    whole = [p for p, (a, b) in spans.items() if a == 1 and b == review.files[p]]
    parts = [f"`{p}` (lines {a}-{b} of {review.files[p]})" for p, (a, b) in spans.items() if p not in whole]
    names = [f"`{p.rsplit('/', 1)[-1]}`" if len(whole) > 5 else f"`{p}`" for p in whole]
    return "; ".join(([", ".join(names) + " (completely)"] if names else []) + parts) + ". Tests are not read."


NOTHING_FOUND = "That is a good sign, not a guarantee: an AI can miss bugs."


def possible_secrets(store: RepoStore, repo_id: str) -> list[str]:
    """Keys and passwords found by a program in every file, tests left out."""
    return [f"- `{f.path}:{f.line}`: {f.title}" for f in scan_secrets(store, repo_id)
            if not f.in_tests and not _is_test_path(f.path)]
