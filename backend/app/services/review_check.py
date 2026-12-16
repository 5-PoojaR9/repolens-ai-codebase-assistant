"""Helpers that keep a "Find bugs" answer honest. The AI's claims are compared with the real code
before the answer is shown:

* code_for_claim: the parts of the file a claim is really about, not just its first lines
* facts_for_claim: things a program can count, e.g. "`uuid` appears on lines 12, 216"
* proof_in_code: "confirmed" only counts when the line given as proof exists in the code shown
* mark_review: removes wrong claims from the answer and labels the ones that are not proven
"""
from __future__ import annotations

import difflib
import re

from app.services.chunker import chunk_file
from app.services.repo_store import detect_language

WHOLE_FILE_LINES = 150      # files up to this size are shown in full
CLAIM_CODE_CHARS = 5000     # code shown per claim in longer files
MAX_FACTS = 8

_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_PLAIN = {"this", "that", "with", "from", "into", "when", "which", "there", "their", "should", "could", "would",
          "about", "issue", "potential", "possible", "using", "value", "values", "line", "lines", "code", "file",
          "function", "method", "class", "call", "used", "user", "users", "data", "error", "missing", "the",
          "and", "for", "not", "are", "any", "can", "may", "def", "return", "self", "import", "app", "py"}


def _norm(text: str) -> str:
    return " ".join(text.replace(" ", " ").replace(" ", " ").split())


# ------------------------------------------------------------------ sections of the answer
_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_FIX = re.compile(r"^\W*(?:suggested |possible |recommended )?(?:fix|solution|remediation)\b", re.I)


def _sections(text: str) -> list[dict]:
    """The answer's headings (outside code blocks): title, level, and line range [start, end)."""
    lines, found, fence = text.split("\n"), [], False
    for i, line in enumerate(lines):
        if line.lstrip().startswith(("```", "~~~")):
            fence = not fence
        elif not fence and (m := _HEADING.match(line)):
            found.append({"level": len(m[1]), "title": m[2], "start": i})
    for n, s in enumerate(found):
        s["end"] = next((t["start"] for t in found[n + 1:] if t["level"] <= s["level"]), len(lines))
        s["own_end"] = found[n + 1]["start"] if n + 1 < len(found) else len(lines)
    return found


def _plain_title(title: str) -> str:
    title = re.sub(r"[`*_]", "", _norm(title)).lower()
    # "3. app/main.py:1 - Missing x" -> "missing x"
    title = re.sub(r"^(?:\d+[.)]\s*|[\w./-]+\.[a-z]\w{0,5}(?::\d+(?:\s*[-\u2010-\u2015]\s*\d+)?)?\s*[-:\u2013\u2014]\s+|(?:critical|high|medium|low)\b\s*[-:–—]\s*)+", "", title)
    return re.sub(r"[‐-―]", "-", title).strip(" .:-")


def _section_for(title: str, sections: list[dict]) -> dict | None:
    want = _plain_title(title)
    best, score = None, 0.0
    for s in sections:
        have = _plain_title(s["title"])
        r = 1.0 if have == want else difflib.SequenceMatcher(None, have, want).ratio()
        if min(len(have), len(want)) >= 12 and (want in have or have in want):
            r = max(r, 0.95)
        if r > score:
            best, score = s, r
    return best if score >= 0.75 else None


def without_fixes(answer: str) -> str:
    """The answer without its suggested fixes, which may name things that don't exist yet."""
    out, fixing = [], False
    for line in answer.split("\n"):
        if _FIX.match(line):
            fixing = True
        elif _HEADING.match(line):
            fixing = bool(_FIX.match(re.sub(r"^#+\s*", "", line)))
        if not fixing:
            out.append(line)
    return "\n".join(out)


def claim_text(title: str, answer: str) -> str:
    """What the review says about one issue, without its suggested fix."""
    s = _section_for(title, _sections(answer))
    if s is None:
        return ""
    out = []
    for line in answer.split("\n")[s["start"] + 1 : s["end"]]:
        if _FIX.match(line):
            break
        out.append(line)
    return "\n".join(out).strip()


# ------------------------------------------------------------------ evidence
def _names(text: str, source_words: set[str]) -> list[str]:
    """Code names a claim mentions: `quoted` ones, snake_case/camelCase ones, and imported modules."""
    quoted = {w for q in re.findall(r"`([^`\n]+)`", text) if "/" not in q for w in _WORD.findall(q)}
    names = []
    for w in _WORD.findall(text):
        if len(w) < 3 or w in names:
            continue
        code_like = "_" in w.strip("_") or any(c.isupper() for c in w[1:]) and not w.isupper() or w in quoted
        if code_like and w.lower() not in _PLAIN or w in source_words:
            names.append(w)
    return names


def _imported(lines: list[str]) -> set[str]:
    return {w for ln in lines if re.match(r"\s*(?:import|from)\b", ln) for w in _WORD.findall(ln)} - {"import", "from", "as"}


def facts_for_claim(source: str, claim: str) -> list[str]:
    """Facts counted by a program, so the checker does not have to guess about unseen parts."""
    lines = source.splitlines()
    facts = []
    for name in _names(claim, _imported(lines))[:MAX_FACTS]:
        at = [n for n, ln in enumerate(lines, 1) if re.search(rf"\b{re.escape(name)}\b", ln)]
        if at:
            shown = ", ".join(map(str, at[:10])) + (f" and {len(at) - 10} more" if len(at) > 10 else "")
            facts.append(f"`{name}` appears on {len(at)} line(s) of the whole file: {shown}")
        else:
            facts.append(f"`{name}` does not appear anywhere in this file")
    whole = _norm(source)
    for block in re.findall(r"```[^\n]*\n(.*?)```", claim, re.S):
        real = [ln for ln in map(_norm, block.splitlines()) if len(ln) >= 12 and not ln.startswith(("#", "//", "..."))]
        if real and not any(ln in whole for ln in real):
            facts.append("The code the review quotes for this claim does NOT exist in this file")
    return facts


def code_for_claim(path: str, source: str, start: int, end: int, claim: str) -> tuple[str, bool]:
    """The numbered code to check a claim against, and whether it is the whole file. Long files:
    the functions that mention the claim's words most, plus the lines the review pointed at."""
    lines = source.splitlines()
    if len(lines) <= WHOLE_FILE_LINES:
        wanted = set(range(1, len(lines) + 1))
    else:
        words = {w.lower() for w in _WORD.findall(claim) if len(w) > 2} - _PLAIN
        parts = {w for word in words for w in word.split("_") if len(w) > 2} - _PLAIN
        names = {n.lower() for n in _names(claim, _imported(lines))}
        chunks = chunk_file(path, source, detect_language(path) or "text")
        texts = [c.text.lower() for c in chunks]
        rarity = {w: 1 / (1 + sum(w in t for t in texts)) for w in words | parts}

        def score(i: int) -> float:
            symbol = (chunks[i].symbol or "").lower()
            total = sum(r for w, r in rarity.items() if w in texts[i])
            total += sum(2 for w in names if w in re.split(r"\W", symbol))      # it IS that function
            total += sum(0.5 for w in parts if w[:5] in symbol)   # "session creation" -> create_session
            return total

        wanted, size = set(), 0

        def add(lo: int, hi: int) -> None:
            nonlocal size
            for n in range(max(1, lo), min(len(lines), hi) + 1):
                if n not in wanted and size < CLAIM_CODE_CHARS:
                    wanted.add(n)
                    size += len(lines[n - 1]) + 8
        if start > 1:
            add(start - 5, min(end, start + 30) + 5)
        for i in sorted(range(len(chunks)), key=score, reverse=True)[:5]:
            if score(i) > 0:
                add(chunks[i].start_line, chunks[i].end_line)
        if not wanted:
            add(1, 60)
    out, last = [], 0
    for n in sorted(wanted):
        if n != last + 1:
            out.append("     ...")
        out.append(f"{n:>4} | {lines[n - 1]}")
        last = n
    return "\n".join(out), len(wanted) == len(lines)


def proof_in_code(proof: str, code: str) -> bool:
    """Is the line the checker gave as proof really in the code it was shown?"""
    shown = _norm("\n".join(re.sub(r"^\s*\d+ \| ?", "", ln) for ln in code.splitlines()))
    parts = [_norm(re.sub(r"^\s*\d+\s*\|\s?", "", ln)).strip("`") for ln in str(proof or "").splitlines()]
    parts = [p for p in parts if len(p) >= 4]
    return bool(parts) and all(p in shown for p in parts)


# ------------------------------------------------------------------ the answer the user sees
_NOT_AN_ISSUE = re.compile(r"^(?:critical|high|medium|low|info)?\W*(?:severity|issues?|findings?|summary|overview|"
                           r"conclusion|notes?|recommendations?|next steps?|files? reviewed|review)?\W*$"
                           r"|^(?:what|areas?|parts?|files?|things?)\b.*\bnot\b.*\b(?:check|review|verif|cover|inspect|read)\w*$", re.I)
# Matters of taste. Find bugs is about things that go wrong.
_STYLE = re.compile(r"\b(?:missing|no|lacks?|lacking|without|absent)\b.{0,25}(?:__all__|\b(?:docstrings?|type (?:hints?|annotations?))\b)", re.I)


def is_style_only(title: str) -> bool:
    return bool(_STYLE.search(title))



# "Safe now, but could become a problem if someone changes it" is not a bug.
_ONLY_IF_CHANGED = re.compile(
    r"\b(?:safe|fine|harmless|not (?:currently )?(?:vulnerable|exploitable|a (?:bug|problem|vulnerability)))\b"
    r"(?=.*\b(?:if|when|future|later)\b.*\b(?:chang|modif|alter|edit|extend|refactor|future|later)\w*)", re.I | re.S)


def only_if_changed(reason: str) -> bool:
    return bool(_ONLY_IF_CHANGED.search(reason))


_RECAP = re.compile(r"\b(?:summary|conclusion|recommend\w*|next steps|action (?:plan|items)|priorit\w+)\b", re.I)


def missed_issues(answer: str, titles: list[str]) -> str:
    """The text of issues in the answer that are not in `titles` ("" if none). The AI that lists
    the issues sometimes skips a few; the headings show which."""
    sections = _sections(answer)
    matched = [s for t in titles if (s := _section_for(t, sections))]
    levels = {s["level"] for s in matched}
    lines = answer.split("\n")
    return "\n\n".join(
        "\n".join(lines[s["start"]:s["end"]]) for s in sections
        if s["level"] in levels and s not in matched
        and not _NOT_AN_ISSUE.match(_plain_title(s["title"])) and not _RECAP.search(s["title"]))


def mark_review(answer: str, results: list[dict], failed: bool = False) -> str:
    """Put the outcome of the check into the answer. `results`: {"title", "state", "reason"},
    state being "proven", "unproven" or "wrong"."""
    if failed:
        return ("> ⚠️ **Not checked.** The automatic check against the code could not run, so treat every "
                "issue below as a possibility, not a fact.\n\n" + answer)
    sections = _sections(answer)
    lines = answer.split("\n")
    drop: set[int] = set()
    notes: dict[int, str] = {}
    unplaced, matched = [], []
    for r in results:
        s = _section_for(r["title"], [x for x in sections if x["start"] not in notes and x["start"] not in drop])
        if s is None:
            unplaced.append(r)
            continue
        matched.append(s)
        if r["state"] == "wrong":
            drop.update(range(s["start"], s["end"]))
        elif r["state"] == "unproven":
            notes[s["start"]] = f"> ⚠️ **Not proven:** {r['reason']}"
        else:
            notes[s["start"]] = "> ✅ **Found in the code**" + (f": {r['reason']}" if r["reason"] else "")
    if any(r["state"] == "wrong" for r in results):   # a recap would repeat the claims just removed
        for s in sections:
            if _RECAP.search(s["title"]) and s not in matched and not any(
                    s["start"] < m["start"] < s["end"] for m in matched):
                drop.update(range(s["start"], s["end"]))
    levels = {s["level"] for s in matched} if len(matched) > 1 else set()  # one match: a follow-up, not a list
    for s in sections:   # an issue the check did not return must not look as if it had passed
        if (s["level"] in levels and s["start"] not in drop and s["start"] not in notes
                and not _NOT_AN_ISSUE.match(_plain_title(s["title"])) and not _RECAP.search(s["title"])):
            notes[s["start"]] = "> ⚠️ **Not checked** against the code"
            results = [*results, {"title": s["title"], "state": "unproven", "reason": ""}]
    for s in sections:   # "## High" with nothing left under it
        body = [i for i in range(s["start"] + 1, s["end"]) if i not in drop and lines[i].strip(" -*_")]
        if not body and any(i in drop for i in range(s["start"], s["end"])):
            drop.add(s["start"])
    out = []
    for i, line in enumerate(lines):
        if i not in drop:
            out.append(line)
            if i in notes:
                out += ["", notes[i], ""]
    count = {k: sum(r["state"] == k for r in results) for k in ("proven", "unproven", "wrong")}
    top = (f"> **Checked against the code:** {count['proven']} found in the code · "
           f"{count['unproven']} not proven · {count['wrong']} wrong"
           + (" (removed, listed below the answer)" if count["wrong"] else ""))
    for r in unplaced:   # its text could not be located above: say it plainly instead
        if r["state"] != "proven":
            label = "wrong, ignore it" if r["state"] == "wrong" else "not proven"
            top += f"\n> - **{r['title']}**: {label}. {r['reason']}"
    return top + "\n\n" + re.sub(r"\n{4,}", "\n\n\n", "\n".join(out)).strip()
