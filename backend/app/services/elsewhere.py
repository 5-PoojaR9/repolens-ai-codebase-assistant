"""Facts about a reported bug from the OTHER files of the project.

A review looks at one part of the code at a time, so it happily reports "there is no page for
/admin/completed" when that page is in the next file. Everything here is found by searching.
"""
from __future__ import annotations

import re

from app.services.repo_store import RepoStore
from app.services.routes import Route, find_routes

MAX_FACTS = 10
_URL_PATH = re.compile(r"(?<![\w/.}])(/[a-z][\w{}-]*(?:/[\w{}-]+)*)", re.I)
_NAME = re.compile(r"\b[A-Za-z_]\w{3,}\b")
_NO_PAGE = re.compile(r"\bno\b.{0,40}\b(?:mapping|handler|route|endpoint|page)\b|\b(?:mapping|handler|route|endpoint|page)\b.{0,60}"
                      r"\b(?:missing|(?:does|do|is|are)(?: not|n't) (?:exist|defined|mapped|found|present))|\b404\b", re.I | re.S)
_PLAIN_PASSWORD = re.compile(r"passwords?\b.{0,80}\b(?:plain.?text|clear.?text|unhashed|unencrypted|(?:not|without|no)\b.{0,20}(?:hash|encrypt))"
                             r"|\b(?:plain.?text|clear.?text|unhashed|unencrypted)\b.{0,40}\bpasswords?", re.I | re.S)
_HASHES = re.compile(r"(?:encoder|bcrypt)\w*\.(?:encode|hash\w*)\(.*passw|\bhashpw\(|\bhash_password\(|generate_password_hash\("
                     r"|make_password\(|password_hash\(|(?:argon2|pwd_context|ph)\.hash\(", re.I)


def _same_path(a: str, b: str) -> bool:
    """/users/5 and /users/{id}"""
    x, y = a.strip("/").split("/"), b.split("?")[0].strip("/").split("/")
    return len(x) == len(y) and all(p == q or "{" in p or "{" in q or p.startswith((":", "<")) for p, q in zip(x, y))


class Elsewhere:
    """Reads the project once, for all claims of a review."""

    def __init__(self, store: RepoStore, repo_id: str):
        self.store, self.repo_id = store, repo_id
        self._files: dict[str, list[str]] | None = None
        self._routes: list[Route] | None = None

    @property
    def files(self) -> dict[str, list[str]]:
        if self._files is None:
            self._files = {}
            for rel, full in self.store.iter_source_files(self.repo_id):
                try:
                    self._files[rel] = full.read_text(encoding="utf-8", errors="replace").splitlines()
                except OSError:
                    continue
        return self._files

    @property
    def routes(self) -> list[Route]:
        if self._routes is None:
            self._routes = find_routes(self.store, self.repo_id)
        return self._routes

    def pages(self, text: str) -> list[Route]:
        """Routes of the project that the text mentions by path."""
        paths = set(_URL_PATH.findall(text))
        return [r for r in self.routes if any(_same_path(r.path, p) for p in paths)]

    def page_exists(self, claim: str, line: str) -> str | None:
        """For "there is no page for /x": the reason it is wrong, or None."""
        if not _NO_PAGE.search(claim):
            return None
        wanted = set(_URL_PATH.findall(line)) or set(_URL_PATH.findall(claim))
        found = [next((r for r in self.routes if _same_path(r.path, p)), None) for p in wanted]
        if not found or None in found:
            return None
        r = found[0]
        return f"The page {r.path} does exist: `{r.handler}` in {r.file.rsplit('/', 1)[-1]}, line {r.line}."

    def password_is_hashed(self, claim: str, line: str) -> str | None:
        """For "passwords are stored as plain text" about a mere field: where they are hashed."""
        if not _PLAIN_PASSWORD.search(claim) or "(" in line or "==" in line:
            return None     # only for a declaration like `private String password;`
        for rel, lines in self.files.items():
            for i, ln in enumerate(lines, 1):
                if _HASHES.search(ln) and not re.match(r"\s*(?:def |//|#|\*)", ln) and "/test" not in f"/{rel}".lower():
                    return f"This line only declares the field. The password is hashed in {rel.rsplit('/', 1)[-1]}, line {i}."
        return None

    def facts(self, path: str, claim: str, line: str) -> list[str]:
        out = [f"The route {r.method} {r.path} exists: {r.handler} in {r.file}:{r.line}" for r in self.pages(f"{claim} {line}")[:3]]
        if path.endswith(".java") and "return null" in line and any("HttpServletResponse" in x for x in self.files.get(path, [])):
            out.append("In Spring MVC a controller method that has an HttpServletResponse parameter and returns null "
                       "is finished: no view is looked up and no error happens")
        names = [n for n in dict.fromkeys(_NAME.findall(line) + re.findall(r"`(\w+)", claim))
                 if "_" in n.strip("_") or re.search(r"[a-z][A-Z]", n) or re.search(rf"\b{n}\s*\(", line)]
        for n in list(names):      # getItems() returns the field `items`: show how that one is set
            if m := re.match(r"(?:get|is)([A-Z]\w+)$", n):
                names.append(m[1][0].lower() + m[1][1:])
        for n in names[:8]:
            word, hits = re.compile(rf"\b{re.escape(n)}\b"), []
            defines = re.compile(rf"\b(?:def|class|interface|function|func|fn|enum|struct)\s+{re.escape(n)}\b"
                                 rf"|\b(?:public|private|protected|static|final)\b[^=;(]*\b{re.escape(n)}\b\s*[=;({{]"
                                 rf"|^\s*(?:export\s+)?(?:const|let|var)\s+{re.escape(n)}\b|^{re.escape(n)}\s*(?::[^=]+)?=")
            for rel, lines in self.files.items():
                if rel != path:
                    hits += [(f"{rel}:{i}", ln.strip()[:160]) for i, ln in enumerate(lines, 1) if word.search(ln) and defines.search(ln)]
            out += [f"`{n}` is defined in another file, {where}: {code}" for where, code in hits[:2]]
        return out[:MAX_FACTS]
