"""Claims about code that a program can prove wrong, so no AI has to judge them.

An AI that sees one part of a file often reports "TOOLS is undefined" (it is defined further up),
"latest may be None" for `if not latest or latest["x"]`, or "this generator is never iterated" when
every caller does. Each function returns the reason why the claim is wrong, or None for "can't tell".
"""
from __future__ import annotations

import builtins
import re
import symtable

_UNDEFINED = re.compile(r"\bundefined (?:variable|name|function|class|constant|symbol)|\bNameError\b"
                        r"|\b(?:not|never|n't)\s+(?:been\s+)?(?:defined|imported|declared)\b|\bmissing imports?\b", re.I)
_GENERATOR = re.compile(r"\bgenerator\b", re.I)
_WORD = re.compile(r"[A-Za-z_]\w*")


def why_wrong(path: str, source: str, line: int, end: int, title: str, claim: str,
              files: dict[str, list[str]]) -> str | None:
    flagged = "\n".join(source.splitlines()[line - 1 : end][:5])
    return (path.endswith(".py") and _is_defined(source, flagged, title, claim)) or _is_guarded(flagged, claim) or (
        path.endswith(".py") and _is_iterated(claim, files)) or None


# ------------------------------------------------------------------ "X is not defined"
def python_names(source: str) -> tuple[set[str], set[str], set[str]] | None:
    """(defined at the top of the file, only local to functions, used but defined nowhere)"""
    if re.search(r"^\s*from\s+\S+\s+import\s+\*", source, re.M) or "TYPE_CHECKING" in source:
        return None      # can't know
    try:
        top = symtable.symtable(source, "x.py", "exec")
    except (SyntaxError, ValueError):
        return None
    tables, todo = [], [top]
    while todo:
        t = todo.pop()
        tables.append(t)
        todo += t.get_children()
    binds = lambda s: s.is_assigned() or s.is_imported() or s.is_namespace()
    defined = {s.get_name() for s in top.get_symbols() if binds(s)}
    defined |= {s.get_name() for t in tables for s in t.get_symbols() if s.is_declared_global() and s.is_assigned()}
    local = {s.get_name() for t in tables if t is not top for s in t.get_symbols() if s.is_parameter() or (binds(s) and s.is_local())}
    known = defined | set(dir(builtins)) | {"__file__", "__name__", "__path__", "__class__", "__annotations__"}
    missing = {s.get_name() for t in tables for s in t.get_symbols()
               if s.is_referenced() and (t is top or s.is_global()) and s.get_name() not in known}
    return defined, local, missing


def _is_defined(source: str, flagged: str, title: str, claim: str) -> str | None:
    if not _UNDEFINED.search(f"{title} {claim}") or not flagged[:1].isspace() and not re.match(r"(?:class|def|async def) ", flagged):
        return None      # at the top of a file the order matters
    names = python_names(source)
    if names is None:
        return None
    defined, local, missing = names
    in_line = set(_WORD.findall(flagged))
    for text in (title, claim):
        said = {w for w in _WORD.findall(text) if w in defined | local | missing and not hasattr(builtins, w)
                and (w in in_line or "_" in w.strip("_") or re.search(r"[A-Z]", w))}
        if said:
            break
    if not said or said & missing or said & local:
        return None
    name = sorted(said, key=lambda w: (w not in title, w not in in_line, w))[0]
    where = re.compile(rf"^\s*(?:from|import)\b.*\b{name}\b|^{name}\s*[:=]|^\s*(?:async\s+)?(?:def|class)\s+{name}\b")
    at = next((i for i, ln in enumerate(source.splitlines(), 1) if where.search(ln)), None)
    return f"`{name}` is defined in this file" + (f", line {at}." if at else ".")


# ------------------------------------------------------------------ "X may be None"
def _is_guarded(flagged: str, claim: str) -> str | None:
    """`if not x or x.y`, `x and x.y`, `x != null && x.y`, `x?.y`: checked on the same line."""
    none = r"(?:None|null|undefined|nil)"
    for name in dict.fromkeys(re.findall(rf"(?<![\w.])([A-Za-z_]\w*)['\"`]*\s+(?:variable\s+|object\s+)?(?:is|are|may be|might be"
                                         rf"|could be|can be|being)\s+{none}\b", claim)):
        use = rf".*?(?<![\w.]){name}\s*[.\[]"
        guards = (rf"\bnot\s+{name}\s+or\b{use}", rf"!\s*{name}\s*\|\|{use}", rf"(?<![\w.]){name}\s+and\b{use}",
                  rf"(?<![\w.!]){name}\s*&&{use}", rf"(?<![\w.]){name}\s*(?:={{2,3}}|is)\s*{none}\s*(?:\|\||or\b){use}",
                  rf"(?<![\w.]){name}\s*(?:!={{1,2}}|is\s+not)\s*{none}\s*(?:&&|and\b){use}")
        first = re.search(rf"(?<![\w.]){name}\s*(?:\[|\.|\?\.)", flagged)
        if not first:
            continue
        guard = next((m for g in guards if (m := re.search(g, flagged))), None)
        if flagged[first.start() : first.end()].endswith("?.") or guard and guard.start() < first.start():
            return f"The same line checks `{name}` first, so this can't happen."
    return None


# ------------------------------------------------------------------ "this generator is never iterated"
def _is_iterated(claim: str, files: dict[str, list[str]]) -> str | None:
    if not _GENERATOR.search(claim):
        return None
    for name in dict.fromkeys(w for w in _WORD.findall(claim) if "_" in w.strip("_")):
        call = re.compile(rf"(?<!def )(?<!\w){name}\s*\(")
        uses = re.compile(rf"(?:\byield from|\bin|\b(?:list|tuple|set|next|sorted|dict|sum|any|all|join)\s*\()\s+?(?:[\w.]+\.)?{name}\s*\("
                          rf"|\b(?:list|tuple|set|next|sorted|dict|sum|any|all|join)\((?:[\w.]+\.)?{name}\s*\(")
        calls = [(rel, i, ln) for rel, lines in files.items() if rel.endswith(".py")
                 for i, ln in enumerate(lines, 1) if call.search(ln)]
        if calls and all(uses.search(ln) for _, _, ln in calls):
            rel, i, _ = calls[0]
            return f"`{name}` is used correctly as a generator in {rel.rsplit('/', 1)[-1]}, line {i}."
    return None
