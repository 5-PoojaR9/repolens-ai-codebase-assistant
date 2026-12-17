"""Facts for "what does this project do?", collected by a program.

The AI used to see only the top-level folders for such a question. When it did not open any files it
made up a typical web app, with files and libraries that don't exist. Now it gets what the README
says, the real files, the libraries and the URLs up front, and describes those.
"""
from __future__ import annotations

import json
import re

from app.services.llm import Message
from app.services.repo_store import RepoStore, detect_language
from app.services.routes import find_routes

MAX_README = 3600
MAX_FILES = 90
MAX_LIBRARIES = 40
MAX_URLS = 40
_THING = r"(?:project|repo(?:sitory)?|app(?:lication)?|code ?base|website|program|software|system|tool|product)"
_OVERVIEW = re.compile(
    rf"\bwhat (?:does|do|is|are|can)\b.{{0,40}}\b{_THING}\b|\b(?:explain|describe|summari[sz]e|understand|introduce|tell me about|about|walk me through)\b"
    rf".{{0,30}}\b(?:this|the|my|whole|entire|your)\b.{{0,20}}\b{_THING}\b(?! *(?:/|\.\w))|\bhow (?:does|is)\b.{{0,20}}\b{_THING}\b.{{0,20}}\b(?:work|structured|organi[sz]ed|built)"
    rf"|\b(?:overview|architecture|tech(?:nology)? stack|main features)\b|\b(?:main features|purpose) of\b.{{0,20}}\b{_THING}\b", re.I | re.S)
# The README a website or tool creates by itself says nothing about the project.
_SAMPLE = re.compile(r"clone from Bitbucket in under 2 minutes|Getting Started with Create React App"
                     r"|This template (?:provides|should help)|bootstrapped with \[?`?create-next-app", re.I)
_CODE_NAME = re.compile(r"[\w/]+\.[A-Za-z]{1,5}\b|\w+_\w+|\w+\(|[a-z][A-Z]|`")


def is_overview_question(history: list[Message], name: str = "") -> bool:
    """Also for a short follow-up such as "for a 5 year old", which repeats the question before it."""
    asked = [m.content or "" for m in history if m.role == "user"]
    if not asked:
        return False

    def about_all(q: str) -> bool:
        if len(q) > 400:
            return False
        short = re.split(r"[-_ ]", name)[0]
        named = len(short) > 3 and re.search(rf"\b(?:what|how|explain|describe)\b.{{0,30}}\b{re.escape(short)}\b(?![./(_])", q, re.I)
        return bool(_OVERVIEW.search(q) or named)

    last = asked[-1]
    if about_all(last):
        return True
    return len(asked) > 1 and len(last) <= 80 and not _CODE_NAME.search(last) and about_all(asked[-2])


def project_facts(store: RepoStore, repo_id: str) -> str:
    files = store.file_tree(repo_id)
    read = lambda rel: _read(store, repo_id, rel)
    parts = ["PROJECT FACTS, collected from this repository by a program. Describe the project from these facts and from "
             "files you read. Never add a feature, library, file, folder, URL or user role that is neither here nor in a "
             "file you read: if something is not known, leave it out. Where the README and the code differ, trust the code."]
    readme = min((f for f in files if re.search(r"(?:^|/)readme(?:\.\w+)?$", f, re.I)), key=lambda f: (f.count("/"), f), default=None)
    if readme and not _SAMPLE.search(read(readme)) and (text := _plain(read(readme))):
        rest = text[MAX_README:]
        headings = [m.strip(" .:") for m in re.findall(r"^#{1,3} +(.+)$|^\s*[*-] +\*\*(.+?)\*\*", rest, re.M) for m in m if m][:40]
        parts.append(f"What {readme} says:\n<<<\n{text[:MAX_README]}\n>>>" + (
            f"\nIt goes on with: {'; '.join(headings)}" if headings else ""))
    if libraries := _libraries(files, read):
        parts.append("Libraries it declares: " + ", ".join(libraries))
    urls = [f"{r.method} {r.path}" for r in find_routes(store, repo_id) if "test" not in r.file.lower()]
    if urls:
        parts.append("URLs of the server: " + ", ".join(urls[:MAX_URLS]) + (f" and {len(urls) - MAX_URLS} more" if len(urls) > MAX_URLS else ""))
    code = [f for f in files if detect_language(f) not in (None, "markdown", "text", "json", "yaml", "css", "ini", "xml")
            and not re.search(r"(?:^|/)(?:tests?|__tests__)/|(?:^|/)__init__\.py$|\.(?:test|spec)\.", f)]
    if code:
        folders: dict[str, list[str]] = {}
        for f in sorted(code, key=lambda f: (f.count("/"), f))[:MAX_FILES]:
            folder, _, name = f.rpartition("/")
            about = _first_words(read(f))
            folders.setdefault(folder, []).append(name + (f" ({about})" if about else ""))
        parts.append("Code files" + (f" ({MAX_FILES} of {len(code)})" if len(code) > MAX_FILES else " (all, without tests)")
                     + ", per folder:\n" + "\n".join(f"- {k + '/' if k else 'top folder'}: {', '.join(v)}" for k, v in folders.items()))
    return "\n\n".join(parts)


def _read(store: RepoStore, repo_id: str, rel: str) -> str:
    try:
        return store.read_text(repo_id, rel)
    except Exception:
        return ""


def _plain(markdown: str) -> str:
    text = re.sub(r"```.*?```|<!--.*?-->|!\[[^\]]*\]\([^)]*\)|</?[a-zA-Z][^>\n]*>", "", markdown, flags=re.S)
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


def _first_words(source: str) -> str:
    """The first sentence of the comment at the top of a file."""
    m = re.match(r"\s*(?:#![^\n]*\n)?\s*(?:[rR]?\"\"\"(.*?)\"\"\"|/\*\*?(.*?)\*/|((?:(?://|#) ?[^\n]*\n)+))", source, re.S)
    if not m:
        return ""
    text = " ".join(re.sub(r"^\s*(?:\*|//|#)\s?", "", ln).strip() for ln in next(g for g in m.groups() if g is not None).splitlines())
    text = re.split(r"(?<=\.)\s", text.strip())[0].rstrip(".")
    return text if len(text) <= 100 else text[:100].rsplit(" ", 1)[0] + " ..."


def _libraries(files: list[str], read) -> list[str]:
    found: dict[str, None] = {}
    for f in sorted(files, key=lambda f: f.count("/")):
        name, names = f.rsplit("/", 1)[-1].lower(), []
        if re.fullmatch(r"requirements(?:[-_]\w+)?\.txt", name):
            names = re.findall(r"^([A-Za-z][\w.-]*)", read(f), re.M)
        elif name == "package.json":
            try:
                data = json.loads(read(f))
                names = [*data.get("dependencies", {}), *data.get("devDependencies", {})]
            except (ValueError, AttributeError, TypeError):
                pass
        elif name == "pom.xml":
            names = re.findall(r"<dependency>.*?<artifactId>([^<]+)</artifactId>", read(f), re.S)
        elif name.startswith("build.gradle"):
            names = re.findall(r"[\"'][\w.-]+:([\w.-]+)(?::[^\"']*)?[\"']", read(f))
        elif name == "pyproject.toml":
            names = re.findall(r"^\s*[\"']([A-Za-z][\w.-]*)(?:\[[^\]]*\])?\s*(?:[<>=~!][^\"']*)?[\"'],?\s*$", read(f), re.M)
        elif name == "go.mod":
            names = re.findall(r"^\s+([\w.-]+/[\w./-]+) v", read(f), re.M)
        found.update(dict.fromkeys(n for n in names if not n.startswith("@types/")))
    return list(found)[:MAX_LIBRARIES]
