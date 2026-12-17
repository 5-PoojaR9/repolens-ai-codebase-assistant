"""Spots functions and files an ordinary answer names that are not in the repository.

This is a plain search of the code, not another AI, so it cannot make things up itself. It only
speaks up when it is sure: names from libraries, from the answer's own example code, and things
the answer suggests adding are left alone.
"""
from __future__ import annotations

import difflib
import re

from app.services.chunker import chunk_file
from app.services.repo_store import EXT_LANGUAGE, IGNORED_DIRS, RepoStore, detect_language

MAX_SHOWN = 6
_FENCE = re.compile(r"(```.*?```)", re.S)
_CODE = re.compile(r"`([^`\n]+)`")
_MEMBER = re.compile(r"^([A-Za-z_]\w*)\.([A-Za-z_]\w*)(?:\(.*\))?$")     # UserStore.delete_user(...)
_CALL = re.compile(r"^([A-Za-z_]\w*)\(.*\)$")                            # delete_user(...)
_PLACED = re.compile(r"^((?:[\w.@-]+/)+[\w.-]+\.\w+)::?([A-Za-z_][\w.]*(?:\(.*\))?)$")
_FILE = re.compile(r"^((?:[\w.@-]+/)+[\w.-]+\.\w+)(?::\d+(?:[-\u2010-\u2013]\d+)?)?$")  # app/auth.py:10-20
_FOLDER = re.compile(r"^((?:[\w.@-]+/)+)(?:\*[\w.*]*)?$")     # app/routes/ or app/routes/*.py
_IDEA = re.compile(r"\b(?:add|adding|create|creating|introduce|implement|write|define|rename|should|could|would|"
                   r"recommend\w*|suggest\w*|consider|instead|propose\w*|new|for example|such as|like|"
                   r"missing|no|not|never|doesn't|don't|isn't|without)\b", re.I)
# Members every class or object has without the code spelling them out.
_BUILT_IN = {"class", "name", "length", "prototype", "constructor", "values", "valueOf", "ordinal", "builder",
             "toString", "equals", "hashCode", "getClass", "bind", "call", "apply", "new", "this", "super"}


def _declares(name: str) -> re.Pattern:
    return re.compile(rf"\b(?:class|interface|enum|record|struct|trait|object)\s+{re.escape(name)}\b([^\n]*)")


def _parts(name: str) -> list[str]:
    """deleteUser / delete_user -> ["delete", "user"]"""
    return [w.lower() for w in re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z0-9]+", name)]


def _closest(wrong: str, real: list[str], owner: str = "") -> str | None:
    """A real name to offer. It must start with the same word: offering `create_session` for
    `revoke_session` would be worse than offering nothing."""
    words = _parts(wrong)
    same = [r for r in real if words and _parts(r)[:1] == words[:1]]
    for r in same:   # UserStore.delete_user -> UserStore.delete
        if set(words) - set(_parts(r)) <= set(_parts(owner)):
            return r
    near = difflib.get_close_matches(wrong, same, n=1, cutoff=0.75)
    return near[0] if near else None


class _Code:
    """The repository's source, read once per answer."""

    def __init__(self, store: RepoStore, repo_id: str):
        self.root = store.source_dir(repo_id)
        self.files: dict[str, str] = {}
        for rel, full in store.iter_source_files(repo_id):
            try:
                self.files[rel] = full.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
        self.words = {w for text in self.files.values() for w in re.findall(r"\w+", text)}

    def wrong_member(self, owner: str, member: str) -> tuple[bool, str | None]:
        """(is `owner.member` certainly wrong?, the closest real one)"""
        if owner not in self.words:
            return False, None
        homes = [(rel, m) for rel, text in self.files.items() if (m := _declares(owner).search(text))]
        if not homes or member in _BUILT_IN or member.startswith("__"):
            return False, None
        real: set[str] = set()
        for rel, m in homes:
            text = self.files[rel]
            # An inherited or generated member may exist without being written here.
            base = re.sub(r"\(\s*(?:object)?\s*\)|<[^>]*>", "", m[1])
            if re.search(r"\(|\bextends\b|\bimplements\b|:\s*\w|<", base) or re.search(
                    r"\blombok\b|__getattr__", text) or (
                    detect_language(rel) in ("ruby", "php") and re.search(r"\b(?:extend|include|use)\b", text)):
                return False, None
            mine = [c for c in chunk_file(rel, text, detect_language(rel) or "text")
                    if c.symbol and (c.symbol == owner or c.symbol.startswith(owner + "."))]
            real |= {c.symbol.split(".")[-1] for c in mine if c.symbol != owner}
            # Fields count too: look at all the lines of this class, but not at its neighbours.
            lines = text.splitlines()
            body = "\n".join(lines[min(c.start_line for c in mine) - 1 : max(c.end_line for c in mine)]) if mine else text
            if re.search(rf"\b{re.escape(member)}\b", body):
                return False, None
        if any(re.search(rf"\b{re.escape(owner)}\.{re.escape(member)}\s*=[^=]", t) for t in self.files.values()):
            return False, None   # added to the class from outside
        if not real:   # the class was not parsed, so its members are not known for sure
            return False, None
        best = _closest(member, sorted(real), owner)
        return True, f"{owner}.{best}" if best else None

    def wrong_call(self, name: str) -> tuple[bool, str | None]:
        # Only names that look like somebody's own function (two words or more): not `print()`.
        if name in self.words or not re.search(r"[a-z0-9]_[a-z]|[a-z][A-Z]", name):
            return False, None
        return True, _closest(name, sorted(w for w in self.words if "_" in w or re.search(r"[a-z][A-Z]", w)))

    def wrong_place(self, path: str, name: str) -> tuple[bool, str | None]:
        """`app/auth.py:UserStore.delete_user`: is the file real, and is the name in it?"""
        wrong, near = self.wrong_file(path)
        if wrong:
            return True, near
        owner, _, member = name.split("(")[0].rpartition(".")
        if owner and "." not in owner and (result := self.wrong_member(owner, member))[0]:
            return result
        homes = [t for f, t in self.files.items() if f == path or f.endswith("/" + path)]
        if not homes or any(re.search(rf"\b{re.escape(member)}\b", t) for t in homes):
            return False, None
        return True, None

    def wrong_folder(self, path: str) -> tuple[bool, str | None]:
        parts = path.strip("/").split("/")
        folder = "/".join(parts)
        if len(parts) < 2 or set(parts) & IGNORED_DIRS or any(
                f.startswith(folder + "/") or f"/{folder}/" in f for f in self.files):
            return False, None
        target = (self.root / folder).resolve()
        if not target.is_relative_to(self.root.resolve()) or target.exists():
            return False, None
        # Only when it is said to be inside a folder that is really ours.
        return any(f.startswith(parts[0] + "/") for f in self.files), None

    def wrong_file(self, path: str) -> tuple[bool, str | None]:
        parts = path.split("/")
        ext = "." + parts[-1].rsplit(".", 1)[-1].lower()
        if ext not in EXT_LANGUAGE or set(parts) & IGNORED_DIRS or path.startswith(("http", "www.")) or "..." in parts:
            return False, None
        if any(f == path or f.endswith("/" + path) for f in self.files):
            return False, None
        target = (self.root / path).resolve()
        if target.is_relative_to(self.root.resolve()) and target.exists():   # real, but not indexed
            return False, None
        if not any(f.startswith(parts[0] + "/") or f"/{parts[0]}/" in f for f in self.files):
            return False, None   # not even the folder is ours: a library or a general example
        # Suggest a file with nearly the same name, the same folder first.
        stem = parts[-1].rsplit(".", 1)[0].lower()
        def alike(f: str) -> float:
            return difflib.SequenceMatcher(None, f.rsplit("/", 1)[-1].rsplit(".", 1)[0].lower(), stem).ratio()
        near = [f for f in self.files if f.endswith(ext) and alike(f) >= 0.75]
        return True, max(near, key=lambda f: (alike(f), f.rsplit("/", 1)[0] == path.rsplit("/", 1)[0])) if near else None


def unknown_names(answer: str, store: RepoStore, repo_id: str) -> list[tuple[str, str | None]]:
    """[(name as written in the answer, closest real name or None)]"""
    parts = _FENCE.split(answer)
    examples = "\n".join(parts[1::2])
    found: dict[str, str | None] = {}
    code: _Code | None = None
    for line in "\n".join(parts[::2]).split("\n"):
        for span in _CODE.finditer(line):
            text = span[1].strip()
            if text in found:
                continue
            placed = _PLACED.match(text)   # app/auth.py:UserStore.delete_user
            name = placed[2] if placed else text
            member, call, file = _MEMBER.match(name), _CALL.match(name), _FILE.match(name)
            if member and "." + member[2].lower() in EXT_LANGUAGE:   # SecurityConfig.java is a file
                continue
            folder = _FOLDER.match(text)
            if not (member or call or file or placed or folder):
                continue
            own = member[2] if member else call[1] if call else name
            if re.search(rf"\b(?:def|function|func|fn|class|const|let|var|void|static|public)\s+(?:\w+\s+)?{re.escape(own)}\b", examples):
                continue   # the answer itself shows this code as something to write
            # "You could add `x()`" is an idea, not a claim. Judged by the words just before the name.
            before = re.sub(r"\be\.g\.", "such as", _CODE.sub(" ", line[: span.start()]))
            before = re.split(r"[.;:!?]\s|\|", before)[-1]
            if _IDEA.search(before[-70:]):
                continue
            code = code or _Code(store, repo_id)
            if placed:
                wrong, near = code.wrong_place(placed[1], name)
            elif file:
                wrong, near = code.wrong_file(file[1])
            elif folder:
                wrong, near = code.wrong_folder(folder[1])
            elif member:
                wrong, near = code.wrong_member(member[1], member[2])
            else:
                wrong, near = code.wrong_call(call[1])
            if wrong:
                found[text] = near
    return list(found.items())


def mark_unknown_names(answer: str, names: list[tuple[str, str | None]]) -> str:
    """Put a warning sign next to each unknown name, and say at the end what it means."""
    if not names:
        return answer
    parts = _FENCE.split(answer)
    for i in range(0, len(parts), 2):
        for name, _ in names:
            parts[i] = parts[i].replace(f"`{name}`", f"`{name}` ⚠️")
    lines = [f"> - `{n}`" + (f" (the closest real name is `{near}`)" if near else "") for n, near in names[:MAX_SHOWN]]
    if len(names) > MAX_SHOWN:
        lines.append(f"> - and {len(names) - MAX_SHOWN} more")
    return ("".join(parts).rstrip() + "\n\n> ⚠️ **Not found in this repository.** The AI may have got "
            + ("this name" if len(names) == 1 else "these names") + " wrong:\n>\n" + "\n".join(lines))
