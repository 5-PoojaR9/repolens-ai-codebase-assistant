"""Find the web routes (URL -> handler) of a repository, for the agent's list_routes tool.

A question like "what can an admin do?" is answered by matching access rules (e.g. Spring
Security's `/customer/**` -> ADMIN) to the handlers behind those URLs, which often live in
files not named after the role. Listing every route with its file and line in one call lets
the model make that match instead of guessing from file names.

Regex-based and framework-aware enough for the common cases: Spring (Java/Kotlin), Flask,
FastAPI, Django (Python), Express-style routers (JS/TS).
"""
from __future__ import annotations

import io
import re
import tokenize
from dataclasses import dataclass

from app.services.repo_store import RepoStore

MAX_ROUTES = 300


@dataclass
class Route:
    method: str
    path: str
    file: str
    line: int
    handler: str


_SPRING_CLASS_MAP = re.compile(r"@RequestMapping\s*\(\s*(?:(?:value|path)\s*=\s*)?\{?\s*\"([^\"]*)\"")
_SPRING_METHOD = re.compile(
    r"@(Get|Post|Put|Delete|Patch|Request)Mapping\b(?:\s*\((?P<args>[^)]*)\))?")
_SPRING_METHOD_ATTR = re.compile(r"RequestMethod\.(\w+)")
_JAVA_HANDLER = re.compile(r"\b(\w+)\s*\([^;{]*\)\s*(?:throws\s[\w.,\s]+)?\{?\s*$")
_JAVA_CLASS = re.compile(r"\b(class|interface)\s+\w+")

_PY_DECORATOR = re.compile(
    r"^\s*@\w+(?:\.\w+)*\.(route|get|post|put|delete|patch|api_route)\s*\(\s*[rf]?[\"']([^\"']*)[\"']"
    r"(?P<rest>.*)")
_PY_METHODS = re.compile(r"methods\s*=\s*\[([^\]]*)\]")
_PY_DEF = re.compile(r"^\s*(?:async\s+)?def\s+(\w+)")
_DJANGO_PATH = re.compile(r"\b(?:re_)?path\s*\(\s*r?[\"']([^\"']*)[\"']\s*,\s*([\w.]+(?:\.as_view\(\))?)")

_JS_ROUTE = re.compile(
    r"\b(?:app|router|server|api|\w+Router)\.(get|post|put|delete|patch|all|use)\s*\(\s*[`\"']([^`\"']*)[`\"']"
    r"(?:\s*,\s*([\w.]+))?")


def _join(prefix: str, path: str) -> str:
    if not prefix:
        return path or "/"
    return "/" + "/".join(p.strip("/") for p in (prefix, path) if p.strip("/"))


def _java_routes(rel: str, lines: list[str]) -> list[Route]:
    routes: list[Route] = []
    prefix = ""
    seen_class = False
    for i, line in enumerate(lines):
        stripped = line.strip()
        if not seen_class and _JAVA_CLASS.search(stripped) and not stripped.startswith(("//", "*")):
            seen_class = True
            continue
        m = _SPRING_METHOD.search(stripped)
        if not m or stripped.startswith(("//", "*")):
            continue
        args = m["args"] or ""
        paths = re.findall(r"\"([^\"]*)\"", args) or [""]
        if not seen_class:  # @RequestMapping on the class: a prefix for every method
            cm = _SPRING_CLASS_MAP.search(stripped)
            if m.group(1) == "Request":
                prefix = cm.group(1) if cm else (paths[0] if paths else "")
            continue
        kind = m.group(1)
        if kind == "Request":
            verbs = _SPRING_METHOD_ATTR.findall(args) or ["ANY"]
        else:
            verbs = [kind.upper()]
        handler = ""
        for nxt in lines[i + 1 : i + 8]:
            if nxt.strip().startswith("@"):
                continue
            hm = _JAVA_HANDLER.search(nxt.strip()) or re.search(r"\b(\w+)\s*\(", nxt)
            if hm:
                handler = hm.group(1)
                break
        for p in paths:
            for verb in verbs:
                routes.append(Route(verb.upper(), _join(prefix, p), rel, i + 1, handler))
    return routes


def _python_routes(rel: str, lines: list[str]) -> list[Route]:
    routes: list[Route] = []
    for i, line in enumerate(lines):
        m = _PY_DECORATOR.match(line)
        if m:
            kind, path = m.group(1), m.group(2)
            if kind in ("route", "api_route"):
                mm = _PY_METHODS.search(m["rest"])
                verbs = re.findall(r"\w+", mm.group(1)) if mm else ["GET"]
            else:
                verbs = [kind]
            handler = ""
            for nxt in lines[i + 1 : i + 6]:
                dm = _PY_DEF.match(nxt)
                if dm:
                    handler = dm.group(1)
                    break
            for verb in verbs:
                routes.append(Route(verb.upper(), path or "/", rel, i + 1, handler))
            continue
        if rel.endswith("urls.py"):
            dm = _DJANGO_PATH.search(line)
            if dm:
                routes.append(Route("ANY", "/" + dm.group(1).lstrip("^"), rel, i + 1, dm.group(2)))
    return routes


def _js_routes(rel: str, lines: list[str]) -> list[Route]:
    routes: list[Route] = []
    for i, line in enumerate(lines):
        for m in _JS_ROUTE.finditer(line):
            verb = "MOUNT" if m.group(1) == "use" else m.group(1).upper()
            if verb == "MOUNT" and not m.group(2).startswith("/"):
                continue
            routes.append(Route(verb, m.group(2) or "/", rel, i + 1, m.group(3) or ""))
    return routes


_BY_EXT = {
    ".java": _java_routes, ".kt": _java_routes,
    ".py": _python_routes,
    ".js": _js_routes, ".mjs": _js_routes, ".cjs": _js_routes, ".ts": _js_routes,
}


def find_routes(store: RepoStore, repo_id: str) -> list[Route]:
    routes: list[Route] = []
    for rel, full in store.iter_source_files(repo_id):
        parse = _BY_EXT.get(full.suffix.lower())
        if parse is None or "/test" in f"/{rel}".lower():
            continue
        try:
            lines = full.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        routes.extend(parse(rel, lines))
    return routes


def routes_for_agent(routes: list[Route], path_filter: str = "") -> str:
    """One line per route, grouped by file: `GET /admin/items -> AdminController.java:135 items()`."""
    needle = path_filter.strip().lower().rstrip("*").rstrip("/")
    picked = [r for r in routes if not needle or needle in r.path.lower() or needle in r.file.lower()]
    if not picked:
        return ("No routes found" + (f" matching '{path_filter}'" if path_filter else "") +
                ". Routes may be declared in a way this tool does not recognise; use grep.")
    out, current = [], None
    for r in picked[:MAX_ROUTES]:
        if r.file != current:
            current = r.file
            out.append(f"\n{r.file}")
        handler = f"  {r.handler}()" if r.handler else ""
        out.append(f"  {r.method:<6} {r.path}  (line {r.line}){handler}")
    more = f"\n... {len(picked) - MAX_ROUTES} more; pass a path_filter" if len(picked) > MAX_ROUTES else ""
    return f"{len(picked)} routes:" + "\n".join(out) + more


# ----------------------------------------------------------------- access overview
# For "who can do what" questions the answer depends on three things spread over many files:
# the access rules, where roles are defined/checked, and the routes the rules cover. Free-tier
# models often skip tools or stop after one file, so this is gathered up front, deterministically.
ACCESS_QUESTION = re.compile(
    r"\b(roles?|permissions?|access|authori[sz]\w*|authenticat\w*|log ?in|logins?|sign ?up|"
    r"sign ?in|regist\w*|accounts?|who can|admins?|privileges?)\b", re.I)

_ACCESS_RULE = re.compile(
    r"hasRole|hasAnyRole|hasAuthority|hasAnyAuthority|requestMatchers|antMatchers|mvcMatchers|"
    r"permitAll|authenticated\(\)|@PreAuthorize|@Secured|@RolesAllowed|login_required|"
    r"permission_required|permission_classes|IsAdminUser|IsAuthenticated|user_passes_test|"
    r"requireRole|requireAuth|isAuthenticated|checkRole|authorize\(", re.I)
_ROLE_LINE = re.compile(r"\brole\b|\broles\b|ROLE_|is_staff|is_superuser|is_admin|isAdmin", re.I)
_CODE_EXT = {".java", ".kt", ".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".go", ".rb",
             ".php", ".cs", ".scala"}


_SPRING_RULE = re.compile(
    r"\.(?:requestMatchers|antMatchers|mvcMatchers)\s*\((?P<pats>[^)]*)\)\s*"
    r"\.(?P<kind>hasRole|hasAnyRole|hasAuthority|hasAnyAuthority|permitAll|authenticated|denyAll)"
    r"\s*\((?P<who>[^)]*)\)")
_SPRING_ANY = re.compile(r"\.anyRequest\(\)\s*\.(?P<kind>\w+)\s*\((?P<who>[^)]*)\)")


def _ant_regex(pattern: str) -> re.Pattern:
    """Spring/Ant URL pattern -> regex: '**' any depth, '*' one segment, '{x}' a variable."""
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("/**", i):
            out += "(?:/.*)?"
            i += 3
        elif pattern.startswith("**", i):
            out += ".*"
            i += 2
        elif pattern[i] == "*":
            out += "[^/]*"
            i += 1
        elif pattern[i] == "{":
            j = pattern.find("}", i)
            out += "[^/]+"
            i = j + 1 if j > 0 else len(pattern)
        else:
            out += re.escape(pattern[i])
            i += 1
    return re.compile(out + "/?$")


def spring_access_rules(store: RepoStore, repo_id: str) -> list[tuple[re.Pattern, str]]:
    """Spring Security URL rules in declaration order (first match wins), as (regex, who)."""
    rules: list[tuple[re.Pattern, str]] = []
    for rel, full in store.iter_source_files(repo_id):
        if full.suffix.lower() not in (".java", ".kt"):
            continue
        try:
            text = full.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if "Matchers" not in text:
            continue
        flat = re.sub(r"\s+", " ", text)
        found = []
        for m in _SPRING_RULE.finditer(flat):
            who = ", ".join(re.findall(r"\"([^\"]+)\"", m["who"])).upper()
            label = {"permitAll": "PUBLIC", "authenticated": "ANY LOGGED-IN USER",
                     "denyAll": "NOBODY"}.get(m["kind"], who or m["kind"])
            for pat in re.findall(r"\"([^\"]+)\"", m["pats"]):
                found.append((m.start(), _ant_regex(pat), label))
        any_m = _SPRING_ANY.search(flat)
        if any_m:
            label = {"permitAll": "PUBLIC", "authenticated": "ANY LOGGED-IN USER"}.get(
                any_m["kind"], any_m["kind"])
            found.append((any_m.start(), re.compile(".*"), label))
        rules.extend((rx, label) for _, rx, label in sorted(found, key=lambda f: f[0]))
    return rules


def who_can_open(path: str, rules: list[tuple[re.Pattern, str]]) -> str:
    for rx, label in rules:
        if rx.match(path):
            return label
    return ""


_ROLE_ARGS = re.compile(r"(?:hasRole|hasAnyRole|hasAuthority|hasAnyAuthority|RolesAllowed|Secured)"
                        r"\s*\(([^)]*)\)", re.I)
_ROLE_NAME = re.compile(r"[\"']([A-Z][A-Z0-9_]{2,})[\"']")


def _role_names(lines: list[str]) -> list[str]:
    """Role names used in access rules and role checks, e.g. hasRole("ADMIN"), role.equals("ADVISOR")."""
    names: dict[str, None] = {}
    for line in lines:
        found = [n for m in _ROLE_ARGS.finditer(line) for n in _ROLE_NAME.findall(m.group(1))]
        if not found and re.search(r"role", line, re.I) and re.search(r"equals|==|===|\bin\b", line):
            found = _ROLE_NAME.findall(line)
        for n in found:
            n = n.removeprefix("ROLE_")
            if n and n not in ("ROLE",):
                names.setdefault(n)
    return list(names)


def _common_dir(paths: list[str]) -> str:
    """Longest shared folder prefix (with trailing '/'), e.g. 'src/main/java/com/acme/'."""
    if not paths:
        return ""
    parts = [p.split("/")[:-1] for p in paths]
    common = []
    for level in zip(*parts):
        if len(set(level)) != 1:
            break
        common.append(level[0])
    return "/".join(common) + "/" if common else ""


def role_note(store: RepoStore, repo_id: str) -> str:
    """One short fact added to EVERY chat: which login roles exist. Without it, overview
    questions ("what does this project do?") get answers like "customers can log in" just
    because the code has a Customer class."""
    rules, roles = _scan_access(store, repo_id)
    names = _role_names([t for _, _, t in rules + roles])
    if not names:
        return ""
    return (f"Fact from the code: the login roles are {', '.join(names)}; only accounts with "
            "these roles can log in. When you describe who uses the app, do not say other kinds "
            "of people (e.g. customers) register or log in unless the code shows it: names like "
            "Customer may just be records managed by staff.")


# The "role" of a chat message (user, assistant, ...) has nothing to do with logins.
_CHAT_ROLE = re.compile(r"[\"'](?:assistant|system|tool)[\"']|\brole\b\W{1,8}[\"']user[\"']")


def _without_strings(lines: list[str]) -> list[tuple[str, str]]:
    """Per Python line: (the code without any strings, the code with only short ones like "ADMIN")."""
    code, short = list(lines), list(lines)
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO("\n".join(lines) + "\n").readline))
    except (tokenize.TokenError, SyntaxError, IndentationError):
        return list(zip(code, short))

    def blank(target: list[str], a: tuple[int, int], b: tuple[int, int]) -> None:
        for row in range(a[0], b[0] + 1):
            ln = target[row - 1]
            lo, hi = a[1] if row == a[0] else 0, b[1] if row == b[0] else len(ln)
            target[row - 1] = ln[:lo] + " " * (hi - lo) + ln[hi:]

    for t in tokens:
        if t.type == tokenize.COMMENT or t.type == tokenize.STRING or tokenize.tok_name[t.type] == "FSTRING_MIDDLE":
            blank(code, t.start, t.end)
            if t.type == tokenize.COMMENT or t.start[0] != t.end[0] or len(t.string) > 40 or t.string[:1] in "rR":
                blank(short, t.start, t.end)
    return list(zip(code, short))


def _scan_access(store: RepoStore, repo_id: str) -> tuple[list, list]:
    rules: list[tuple[str, int, str]] = []
    roles: list[tuple[str, int, str]] = []
    for rel, full in store.iter_source_files(repo_id):
        if full.suffix.lower() not in _CODE_EXT or "/test" in f"/{rel}".lower():
            continue
        try:
            lines = full.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        no_texts = _without_strings(lines) if full.suffix.lower() == ".py" else None
        for n, line in enumerate(lines, 1):
            text = line.strip()
            if not text or text.startswith(("//", "#", "*", "/*", "import ", "from ")):
                continue
            if no_texts is not None:   # what a Python string or docstring TALKS about is no rule
                code, short = no_texts[n - 1]
                if _ACCESS_RULE.search(code):
                    rules.append((rel, n, short.strip()[:160]))
                elif _ROLE_LINE.search(short) and not _CHAT_ROLE.search(short):
                    roles.append((rel, n, short.strip()[:160]))
                continue
            if _CHAT_ROLE.search(text):
                continue
            if _ACCESS_RULE.search(text):
                rules.append((rel, n, text[:160]))
            elif _ROLE_LINE.search(text):
                roles.append((rel, n, text[:160]))
    return rules[:40], roles[:30]


def access_overview(store: RepoStore, repo_id: str, max_chars: int = 6000) -> str:
    rules, roles = _scan_access(store, repo_id)
    routes = find_routes(store, repo_id)[:MAX_ROUTES]
    if not (rules or roles or routes):
        return ""
    # Long shared folders (Java packages) would eat the token budget: state them once.
    base = _common_dir([r[0] for r in rules + roles] + [r.file for r in routes])
    short = (lambda p: p[len(base):]) if base else (lambda p: p)
    parts = ["ACCESS OVERVIEW (collected automatically from the code for this question; verify "
             "details with read_file before relying on them)."
             + (f" File paths below are relative to `{base}`; cite and read them with that "
                "prefix." if base else "")]
    names = _role_names([t for _, _, t in rules + roles])
    if names:
        parts.append(
            f"Role names found in the code: {', '.join(names)}. Only people with an account in "
            "one of these roles can log in. A word like 'customer', 'patient' or 'student' in the "
            "code may be a data record that staff manage, not a person with a login: say so "
            "when the question assumes they log in.")
    if rules:
        parts.append("Access rules:\n" + "\n".join(f"{short(f)}:{n}: {t}" for f, n, t in rules))
    if roles:
        parts.append("Lines that define or check roles:\n"
                     + "\n".join(f"{short(f)}:{n}: {t}" for f, n, t in roles))
    if routes:
        url_rules = spring_access_rules(store, repo_id)
        lines, current = [], None
        for r in routes:
            if r.file != current:
                current = r.file
                lines.append(short(r.file) + ":")
            who = who_can_open(r.path, url_rules) if url_rules else ""
            lines.append(f"  {r.method} {r.path} {r.handler or '?'}():{r.line}" + (f" [{who}]" if who else ""))
        header = "Routes (method url handler():line, grouped by file)"
        if url_rules:
            header += ("; [..] = who may open it, worked out from the access rules above "
                       "(first matching rule wins), so trust it over guesses")
        parts.append(header + ":\n" + "\n".join(lines))
    text = "\n\n".join(parts)
    return text if len(text) <= max_chars else text[:max_chars] + "\n... [overview truncated]"
