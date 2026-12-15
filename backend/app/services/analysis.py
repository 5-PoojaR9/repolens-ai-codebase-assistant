"""Findings: bugs the AI reports in "Find bugs" chats, checked against the code, plus a
secrets scanner the AI can call during those chats.

Every finding comes from a chat review, the same way for every language (Python, Java, ...).
Each one is validated (real file, sensible lines), de-duplicated and verified against the
actual code before it is saved, and stays until the user dismisses it.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import logging
import os
import re
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path

from app.services.repo_store import IGNORED_DIRS, RepoStore, now_iso, links_outside

log = logging.getLogger(__name__)

SEVERITY_RANK = {"critical": 0, "high": 1, "medium": 2, "low": 3}


@dataclass
class Finding:
    tool: str            # ai | secrets
    rule: str            # short slug, e.g. sql-injection-in-find-user, aws-access-key
    title: str
    message: str
    severity: str        # high | medium | low
    category: str        # bug | security | quality | secret
    path: str            # repo-relative posix path
    line: int
    end_line: int
    confidence: str = "high"
    url: str | None = None
    in_tests: bool = False
    id: str = field(default="")

    def __post_init__(self):
        if not self.id:
            raw = f"{self.tool}|{self.rule}|{self.path}|{self.line}|{self.message[:60]}"
            self.id = hashlib.sha1(raw.encode()).hexdigest()[:12]


# ------------------------------------------------------------------ helpers
def _is_test_path(path: str) -> bool:
    parts = path.lower().split("/")
    name = parts[-1]
    return (any(p in ("test", "tests", "testing", "__tests__", "spec") for p in parts[:-1])
            or name.startswith("test_") or name.endswith(("_test.py", ".test.js", ".test.ts", ".spec.ts", ".spec.js"))
            or name == "conftest.py")



# ------------------------------------------------------------------ secrets
SECRET_PATTERNS = [
    ("aws-access-key", "AWS access key", re.compile(r"\b(AKIA|ASIA)[0-9A-Z]{16}\b"), "high"),
    ("private-key", "Private key", re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----"), "high"),
    ("github-token", "GitHub token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b"), "high"),
    ("slack-token", "Slack token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b"), "high"),
    ("google-api-key", "Google API key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b"), "high"),
    ("openai-key", "OpenAI API key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_\-]{32,}\b"), "high"),
    ("groq-key", "Groq API key", re.compile(r"\bgsk_[A-Za-z0-9]{40,}\b"), "high"),
    ("stripe-key", "Stripe secret key", re.compile(r"\b[sr]k_live_[A-Za-z0-9]{20,}\b"), "high"),
    ("hardcoded-credential", "Hard-coded credential", re.compile(
        # matches names that *contain* the keyword: DB_PASSWORD, stripeApiKey, "client_secret"
        r"""(?i)\b\w*(password|passwd|pwd|secret|api_?key|access_?token|auth_?token)\w*["']?\s*[:=]\s*["']([^"'\s]{8,})["']"""
    ), "medium"),
]
PLACEHOLDER = re.compile(
    r"(?i)(example|changeme|change_me|your[_-]|xxx|dummy|placeholder|sample|test|fake|redacted|\*\*\*|<|\$\{|\{\{|%\(|os\.environ|getenv)"
)


def _mask(value: str) -> str:
    return value[:4] + "…" + f" ({len(value)} chars)"


SECRET_FILE_RE = re.compile(r"(?i)^(\.env(\..+)?|.*\.(pem|key|crt|cer|p8)|credentials(\..+)?|.*\.npmrc|.*\.pypirc)$")


def _secret_candidate_files(store: RepoStore, repo_id: str):
    """Indexed source files plus config/key files the indexer skips (.env, *.pem, ...)."""
    seen = set()
    for rel, full in store.iter_source_files(repo_id):
        seen.add(rel)
        yield rel, full
    root = store.source_dir(repo_id)
    real_root = root.resolve()
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in IGNORED_DIRS - {".env"}]
        for name in filenames:
            if SECRET_FILE_RE.match(name):
                full = Path(dirpath) / name
                rel = full.relative_to(root).as_posix()
                try:
                    readable = not links_outside(full, real_root) and full.stat().st_size < 200_000
                except (OSError, RuntimeError):  # broken symlink or a symlink loop
                    continue
                if rel not in seen and readable:
                    yield rel, full


def scan_secrets(store: RepoStore, repo_id: str) -> list[Finding]:
    findings = []
    for rel, full in _secret_candidate_files(store, repo_id):
        try:
            text = full.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for n, line in enumerate(text.splitlines(), 1):
            if len(line) > 1000:
                continue
            for rule, title, pattern, sev in SECRET_PATTERNS:
                m = pattern.search(line)
                if not m:
                    continue
                value = m.group(m.lastindex) if rule == "hardcoded-credential" else m.group(0)
                if rule == "hardcoded-credential" and PLACEHOLDER.search(value):
                    continue
                findings.append(Finding(
                    tool="secrets", rule=rule, title=title,
                    message=f"{title} committed to the repository: {_mask(value)}. "
                            "Revoke it and load it from an environment variable or secret manager.",
                    severity=sev, category="secret", path=rel, line=n, end_line=n,
                ))
                break  # one finding per line
    return findings


# ------------------------------------------------------------------ saved findings
class AnalysisManager:
    """Stores the findings of a repository (data/repos/<id>/ai_findings.json)."""

    def __init__(self, store: RepoStore):
        self.store = store
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()

    def _lock(self, repo_id: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(repo_id, threading.Lock())

    def _ai_file(self, repo_id: str) -> Path:
        return self.store.repo_dir(repo_id) / "ai_findings.json"

    def ai_findings(self, repo_id: str) -> list[dict]:
        path = self._ai_file(repo_id)
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []

    def prepare_ai_findings(self, repo_id: str, candidates: list[dict]) -> tuple[
            list[dict], list[str], list[dict], list[tuple[str, dict]]]:
        """Turn extracted issues into findings (not saved yet). Returns (new findings, titles already
        saved, issues that point at no real file, those saved findings as (title now, finding))."""
        files = set(self.store.file_tree(repo_id))
        known = self.ai_findings(repo_id)
        prepared: list[dict] = []
        duplicates: list[str] = []
        unplaced: list[dict] = []
        saved: list[tuple[str, dict]] = []
        updates: dict[str, str] = {}
        for c in candidates:
            f = _ai_candidate_to_finding(c, files, self.store, repo_id)
            if f is None:
                if isinstance(c, dict) and c.get("title"):
                    unplaced.append({"title": str(c["title"])[:100],
                                     "reason": "no matching file in the repository"})
                continue
            same = next((k for k in known if _same_issue(f, k)), None)
            if same is not None:
                duplicates.append(f["title"])
                saved.append((f["title"], same))
                if same["severity"] != f["severity"]:
                    updates[same["id"]] = f["severity"]  # follow the latest review
            elif not any(_same_issue(f, k) for k in prepared):
                prepared.append(f)
        if updates:
            self.update_severities(repo_id, updates)
        return prepared, duplicates, unplaced, saved

    def update_confidence(self, repo_id: str, updates: dict[str, tuple[str, str]]) -> None:
        """Saved findings that were checked again: id -> (confidence, reason)."""
        if not updates:
            return
        with self._lock(repo_id):
            items = self.ai_findings(repo_id)
            for f in items:
                if f["id"] in updates:
                    f["confidence"], f["verification"] = updates[f["id"]]
            self._ai_file(repo_id).write_text(json.dumps(items), encoding="utf-8")

    def update_severities(self, repo_id: str, updates: dict[str, str]) -> None:
        """Keep saved findings in line with the latest review the user is reading."""
        with self._lock(repo_id):
            items = self.ai_findings(repo_id)
            for f in items:
                if f["id"] in updates:
                    f["severity"] = updates[f["id"]]
            self._ai_file(repo_id).write_text(json.dumps(items), encoding="utf-8")

    def save_ai_findings(self, repo_id: str, findings: list[dict]) -> list[dict]:
        with self._lock(repo_id):
            existing = self.ai_findings(repo_id)
            new = [f for f in findings if not any(_same_issue(f, k) for k in existing)]
            if new:
                self._ai_file(repo_id).write_text(json.dumps(existing + new), encoding="utf-8")
            return new

    def add_ai_findings(self, repo_id: str, candidates: list[dict]) -> list[dict]:
        """Prepare and save without the verification step."""
        return self.save_ai_findings(repo_id, self.prepare_ai_findings(repo_id, candidates)[0])

    def dismiss_ai_finding(self, repo_id: str, finding_id: str) -> bool:
        with self._lock(repo_id):
            existing = self.ai_findings(repo_id)
            kept = [f for f in existing if f["id"] != finding_id]
            if len(kept) == len(existing):
                return False
            self._ai_file(repo_id).write_text(json.dumps(kept), encoding="utf-8")
            return True

    def clear(self, repo_id: str) -> int:
        with self._lock(repo_id):
            count = len(self.ai_findings(repo_id))
            self._ai_file(repo_id).unlink(missing_ok=True)
            return count

    def combined(self, repo_id: str) -> dict:
        """Everything the Findings tab shows, sorted by severity."""
        findings = sorted(self.ai_findings(repo_id),
                          key=lambda f: (SEVERITY_RANK[f["severity"]], f["in_tests"], f["path"], f["line"]))
        summary = {s: sum(f["severity"] == s for f in findings) for s in SEVERITY_RANK}
        by_category: dict[str, int] = {}
        for f in findings:
            by_category[f["category"]] = by_category.get(f["category"], 0) + 1
        return {"findings": findings,
                "summary": {**summary, "total": len(findings), "by_category": by_category}}


_HYPHENS = str.maketrans({"‐": "-", "‑": "-", "‒": "-", "–": "-", "—": "-"})

AI_SEVERITY = {"critical": "critical", "high": "high", "medium": "medium", "low": "low", "info": "low"}
AI_CATEGORY = {"security": "security", "bug": "bug", "correctness": "bug", "quality": "quality",
               "performance": "quality", "secret": "secret"}


def _ai_candidate_to_finding(c: dict, files: set[str], store: RepoStore, repo_id: str) -> dict | None:
    """Turn one extracted issue into a Finding dict; None if it does not point at a real file."""
    if not isinstance(c, dict):
        return None
    path = str(c.get("path") or "").strip().strip("`").replace("\\", "/").lstrip("./")
    path = re.sub(r":\d+(-\d+)?$", "", path)
    if path not in files:  # the model often shortens paths: accept a unique suffix match
        matches = [f for f in files if f.endswith("/" + path)] if path else []
        if len(matches) != 1:
            return None
        path = matches[0]
    try:
        n_lines = len(store.read_text(repo_id, path).splitlines()) or 1
    except Exception:
        return None

    def as_line(v, default):
        try:
            return min(max(1, int(v)), n_lines)
        except (TypeError, ValueError):
            return default

    title = " ".join(str(c.get("title") or "").translate(_HYPHENS).split())[:100]
    if not title:
        return None
    c = {**c, "description": str(c.get("description") or "").translate(_HYPHENS)}
    start = as_line(c.get("start_line"), 0)
    if start == 0:  # no line given: point at the first line mentioning the issue's identifiers
        start = _locate(store.read_text(repo_id, path).splitlines(), f"{title} {c.get('description', '')}")
    end = max(start, as_line(c.get("end_line"), start))
    description = " ".join(str(c.get("description") or title).split())[:600]
    rule = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:40] or "ai-review"
    finding = Finding(
        tool="ai", rule=rule, title=title, message=f"{title}. {description}" if description != title else title,
        severity=AI_SEVERITY.get(str(c.get("severity", "")).lower(), "medium"),
        category=AI_CATEGORY.get(str(c.get("category", "")).lower(), "bug"),
        path=path, line=start, end_line=end, confidence="ai", in_tests=_is_test_path(path),
    )
    return {**asdict(finding), "created_at": now_iso()}


_STOPWORDS = {"this", "that", "with", "from", "into", "when", "which", "there", "their", "should",
              "could", "would", "about", "issue", "identified", "possible", "potential", "using",
              "value", "line", "code", "file", "function", "method", "class", "call", "used"}


def _keywords(f: dict) -> set[str]:
    text = f"{f.get('title', '')} {f.get('message', '')} {f.get('rule', '')}".lower()
    return {w for w in re.findall(r"[a-z_]{4,}", text) if w not in _STOPWORDS}


def _locate(lines: list[str], text: str) -> int:
    """Best line for an issue without a line number: first line containing one of the code
    identifiers the issue mentions (e.g. GeneratedValue, getCustomer, csrf). Defaults to 1."""
    words = [w for w in re.findall(r"@?[A-Za-z_][A-Za-z0-9_]{3,}", text)
             if (any(ch.isupper() for ch in w[1:]) or "_" in w or w.startswith("@"))]
    for word in words:
        needle = word.lstrip("@").lower()
        for n, line in enumerate(lines, 1):
            if needle in line.lower():
                return n
    return 1


def _title_words(f: dict) -> set[str]:
    return {w for w in re.findall(r"[a-z_]{4,}", f.get("title", "").lower()) if w not in _STOPWORDS}


def _same_issue(a: dict, b: dict) -> bool:
    """Same file AND the titles describe the same problem. One shared word is not enough:
    "Hard-coded redirect after registration" and "Duplicate-user registration" are different
    bugs even on neighbouring lines."""
    if a["path"] != b["path"]:
        return False
    ratio = difflib.SequenceMatcher(None, a.get("title", "").lower(), b.get("title", "").lower()).ratio()
    wa, wb = _title_words(a), _title_words(b)
    overlap = len(wa & wb) / max(1, len(wa | wb))
    near = a["line"] <= b["end_line"] + 5 and b["line"] <= a["end_line"] + 5
    return ratio >= 0.8 or (near and (ratio >= 0.6 or overlap >= 0.5))


def secrets_for_agent(findings: list[Finding], limit: int = 30) -> str:
    """Compact text of the secrets scan for the LLM."""
    if not findings:
        return "Secrets scan: no hard-coded keys, tokens or passwords found."
    lines = [f"Secrets scan: {len(findings)} possible hard-coded secrets (values masked):"]
    for f in findings[:limit]:
        tag = " [test code]" if _is_test_path(f.path) else ""
        lines.append(f"- [{f.severity.upper()}] {f.title}: {f.path}:{f.line}{tag}")
    if len(findings) > limit:
        lines.append(f"... {len(findings) - limit} more")
    lines.append("Report each real one as a security issue (with its file:line) in your answer.")
    return "\n".join(lines)
