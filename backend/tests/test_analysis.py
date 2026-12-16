"""Findings: bugs saved from Find-bugs chats (extracted, verified, stored) and the secrets scanner."""
import pytest

from app.services import repo_store as rs
from app.services.agent import RepoTools
from app.services.analysis import AnalysisManager, scan_secrets, secrets_for_agent
from app.services.llm import LLMProvider

BUGGY = '''import subprocess
import os


def run(cmd):
    return subprocess.call(cmd, shell=True)


def total(items):
    return sum(item.price for item in itemz)


def load(path):
    unused = 1
    return open(path).read()
'''

CONFIG = '''AWS_KEY = "AKIAIOSFODNN7ABCDEFG"
DB_PASSWORD = "s3cr3tP@ssw0rd!"
PLACEHOLDER_PASSWORD = "changeme-please"
'''


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setattr(rs.settings, "data_dir", tmp_path)
    store = rs.RepoStore(tmp_path)
    meta = store.create("buggy", "zip", "buggy.zip")
    src = store.source_dir(meta["id"])
    (src / "app").mkdir(parents=True)
    (src / "app" / "core.py").write_text(BUGGY)
    (src / "app" / "settings.py").write_text(CONFIG)
    (src / "app" / "Config.java").write_text('class Config { String key = "AKIAIOSFODNN7ZZZZZZZ"; }\n')
    (src / ".env").write_text("GROQ_API_KEY=gsk_" + "a1B2" * 12 + "\n")
    (src / "node_modules").mkdir()
    (src / "node_modules" / "leak.js").write_text('const k = "AKIAIOSFODNN7YYYYYYY";\n')
    store.update(meta["id"], status="ready", commit="abc123")
    return store, AnalysisManager(store), meta["id"]


def test_secrets_found_masked_and_placeholders_ignored(repo):
    store, _, rid = repo
    found = scan_secrets(store, rid)
    rules = {(f.path, f.rule) for f in found}
    assert ("app/settings.py", "aws-access-key") in rules
    assert ("app/settings.py", "hardcoded-credential") in rules
    assert ("app/Config.java", "aws-access-key") in rules  # any language
    assert (".env", "groq-key") in rules                   # non-source files too
    assert not any(f.path.startswith("node_modules") for f in found)
    assert not any(f.line == 3 and f.path == "app/settings.py" for f in found)  # placeholder
    assert all("AKIAIOSFODNN7ABCDEFG" not in f.message for f in found)


def test_scan_secrets_tool_for_the_agent(repo):
    store, manager, rid = repo
    out = RepoTools(rid, store, None, None, manager).execute("scan_secrets", {})
    assert out.startswith("Secrets scan:") and "app/Config.java:1" in out
    assert secrets_for_agent([]).startswith("Secrets scan: no hard-coded")


def test_empty_findings(repo):
    _, manager, rid = repo
    combined = manager.combined(rid)
    assert combined["findings"] == [] and combined["summary"]["total"] == 0


REVIEW = """## High - SQL injection in find_user
`app/core.py:6`

## Medium - Reads a file that does not exist
`app/nowhere.py:3`
"""


class ExtractingProvider:
    """Fake LLM: answers the extraction request, then the verification request. `judge`
    maps a claim's text to "confirmed" | "false" | "unclear" (default: confirmed)."""

    def __init__(self, items, judge=lambda claim: "confirmed"):
        self.items = items
        self.judge = judge
        self.verify_requests = []

    complete_best = LLMProvider.complete_best

    def complete(self, system, user):
        import json as _json
        import re as _re
        if "Code review" in user:
            return "Here you go:\n" + _json.dumps(self.items)
        self.verify_requests.append(user)
        claims = _re.split(r"### Claim id=", user)[1:]
        proof = lambda c: next(m[1] for m in _re.finditer(r"^ *\d+ \| *(.{4,})$", c, _re.M))  # a real line
        return _json.dumps([{"id": c.split(" ", 1)[0], "verdict": self.judge(c), "reason": "checked",
                             "proof": proof(c)} for c in claims])


def test_ai_findings_are_saved_validated_and_deduplicated(repo):
    from app.services.agent import extract_ai_findings

    store, manager, rid = repo
    items = [
        {"severity": "critical", "category": "security", "title": "Password compared in plain text",
         "path": "core.py", "start_line": 13, "end_line": 15, "description": "Login always fails."},
        {"severity": "high", "category": "bug", "title": "Made-up file", "path": "app/nowhere.py",
         "start_line": 3, "description": "x"},                                   # not a real file
        {"severity": "high", "category": "bug", "title": "Password compared in plain text again",
         "path": "app/core.py", "start_line": 14, "description": "password compare duplicate"},  # duplicate
    ]
    out = extract_ai_findings(REVIEW, ExtractingProvider(items), manager, rid)
    added = out["added"]
    assert [f["title"] for f in added] == ["Password compared in plain text"]
    assert out["rejected"] == [{"title": "Made-up file", "reason": "no matching file in the repository"}]
    f = added[0]
    assert f["tool"] == "ai" and f["severity"] == "critical" and f["path"] == "app/core.py"  # path resolved, severity kept
    assert f["confidence"] == "verified"
    # asking again does not duplicate it, and says so
    again = extract_ai_findings(REVIEW, ExtractingProvider(items), manager, rid)
    assert again["added"] == []
    assert again["duplicates"] == ["Password compared in plain text", "Password compared in plain text again"]

    combined = manager.combined(rid)
    assert [x["tool"] for x in combined["findings"]] == ["ai"]
    # the duplicate in the second review says "high", and saved findings follow the latest review
    assert combined["summary"] == {"critical": 0, "high": 1, "medium": 0, "low": 0, "total": 1, "by_category": {"security": 1}}
    assert manager.dismiss_ai_finding(rid, f["id"]) and manager.combined(rid)["summary"]["total"] == 0
    extract_ai_findings(REVIEW, ExtractingProvider(items[:1]), manager, rid)
    assert manager.clear(rid) == 1 and manager.combined(rid)["findings"] == []


USER_JAVA = """package com.example.model;

import jakarta.persistence.*;

@Entity
public class User {
    @Id
    @GeneratedValue(strategy = GenerationType.IDENTITY)
    private int id;

    private String username;
    private String password;
}
"""


def test_false_claim_is_rejected_by_checking_the_code(tmp_path, monkeypatch):
    """The reported case: AI said @GeneratedValue is missing, but it is right there."""
    from app.services.agent import extract_ai_findings

    monkeypatch.setattr(rs.settings, "data_dir", tmp_path)
    store = rs.RepoStore(tmp_path)
    meta = store.create("vsm", "zip", "x.zip")
    src = store.source_dir(meta["id"])
    (src / "api" / "model").mkdir(parents=True)
    (src / "api" / "model" / "User.java").write_text(USER_JAVA)
    store.update(meta["id"], status="ready")
    manager = AnalysisManager(store)
    items = [
        {"severity": "medium", "category": "bug", "title": "Missing @GeneratedValue strategy in User entity",
         "path": "model/User.java", "start_line": None,
         "description": "No @GeneratedValue strategy for the primary key."},
        {"severity": "high", "category": "security", "title": "Password stored in plain text",
         "path": "api/model/User.java", "start_line": 12, "description": "password field has no hashing."},
    ]

    def judge(claim):  # a reviewer that reads the code it is shown
        contradicted = "GeneratedValue strategy" in claim and "@GeneratedValue(strategy" in claim
        return "false" if contradicted else "confirmed"

    provider = ExtractingProvider(items, judge=judge)
    out = extract_ai_findings("review text", provider, manager, meta["id"])
    assert [f["title"] for f in out["added"]] == ["Password stored in plain text"]
    assert [r["title"] for r in out["rejected"]] == ["Missing @GeneratedValue strategy in User entity"]
    # the check really showed the model the code around the claim (the line was located
    # from the identifiers in the title, since the AI gave no line number)
    request = provider.verify_requests[0]
    assert "@GeneratedValue(strategy = GenerationType.IDENTITY)" in request
    assert "   8 | " in request


AUTH_JAVA = "\n".join(
    ["package com.example.controller;", ""]
    + [f"// line {n}" for n in range(3, 30)]
    + ["    @PostMapping(\"/register\")",                                 # 30
       "    public String register(User user) {",                       # 31
       "        userRepo.save(user);   // no check for an existing name",  # 32
       "        model.addAttribute(\"ok\", true);",                        # 33
       "        log.info(\"registered\");",                                # 34
       "        return \"redirect:http://localhost:8080/login\";",         # 35
       "    }"]) + "\n"


def test_reported_case_different_bugs_on_nearby_lines_are_kept(tmp_path, monkeypatch):
    """VSM 1: 'Hard-coded redirect' (line 35) was wrongly merged into 'Duplicate-user
    registration' (lines 30-34) because both titles contain "registration"."""
    from app.services.agent import extract_ai_findings

    monkeypatch.setattr(rs.settings, "data_dir", tmp_path)
    store = rs.RepoStore(tmp_path)
    meta = store.create("vsm", "zip", "x.zip")
    src = store.source_dir(meta["id"])
    (src / "ctrl").mkdir(parents=True)
    (src / "ctrl" / "AuthController.java").write_text(AUTH_JAVA)
    store.update(meta["id"], status="ready")
    manager = AnalysisManager(store)
    first = [{"severity": "high", "category": "bug", "title": "Duplicate-user registration without uniqueness check",
              "path": "ctrl/AuthController.java", "start_line": 30, "end_line": 34, "description": "no check"}]
    extract_ai_findings("r1", ExtractingProvider(first), manager, meta["id"])
    second = [
        {"severity": "high", "category": "bug", "title": "Duplicate-user registration (no uniqueness check)",
         "path": "ctrl/AuthController.java", "start_line": 30, "end_line": 34, "description": "same bug"},
        {"severity": "low", "category": "quality", "title": "Hard-coded redirect URL after registration",
         "path": "ctrl/AuthController.java", "start_line": 35, "end_line": 35, "description": "hard-coded URL"},
        {"severity": "medium", "category": "bug", "title": "Potential null beans due to field injection",
         "path": "ctrl/AuthController.java", "start_line": 16, "end_line": 20, "description": "risk"},
    ]
    judge = lambda claim: "unclear" if "null beans" in claim else "confirmed"
    out = extract_ai_findings("r2", ExtractingProvider(second, judge=judge), manager, meta["id"])
    assert out["duplicates"] == ["Duplicate-user registration (no uniqueness check)"]
    assert {f["title"]: f["confidence"] for f in out["added"]} == {
        "Hard-coded redirect URL after registration": "verified",
        "Potential null beans due to field injection": "unconfirmed",   # kept, marked, not dropped
    }
    assert manager.combined(meta["id"])["summary"]["total"] == 3
    # a later review rates an already-saved bug differently: Findings follows the latest review
    third = [{"severity": "medium", "category": "quality", "title": "Hard-coded redirect URL after registration",
              "path": "ctrl/AuthController.java", "start_line": 35, "description": "hard-coded URL"}]
    out = extract_ai_findings("r3", ExtractingProvider(third), manager, meta["id"])
    assert out["duplicates"] == ["Hard-coded redirect URL after registration"] and out["added"] == []
    saved = {f["title"]: f["severity"] for f in manager.combined(meta["id"])["findings"]}
    assert saved["Hard-coded redirect URL after registration"] == "medium" and len(saved) == 3


def test_answer_lists_what_was_really_read(tmp_path, monkeypatch):
    """click case: the model claimed to review five modules but read 100 lines of one."""
    from app.services.agent import run_chat
    from app.services.llm import LLMProvider, Message

    monkeypatch.setattr(rs.settings, "data_dir", tmp_path)
    store = rs.RepoStore(tmp_path)
    meta = store.create("lib", "zip", "x.zip")
    src = store.source_dir(meta["id"])
    (src / "pkg").mkdir(parents=True)
    (src / "pkg" / "core.py").write_text("\n".join(f"x{i} = {i}" for i in range(300)) + "\n")
    meta = store.update(meta["id"], status="ready")

    class Overclaims(LLMProvider):
        def embed(self, texts, task):
            return [[0.0] for _ in texts]

        def run_agent(self, system, history, tools, execute, max_steps):
            execute("read_file", {"path": "pkg/core.py", "start_line": 150, "end_line": 200})
            execute("read_file", {"path": "pkg/core.py", "start_line": 190, "end_line": 250})
            yield {"type": "answer", "content": "After a systematic review of core.py, parser.py and "
                                                "utils.py I found no bugs."}

        complete_best = LLMProvider.complete_best

        def complete(self, system, user):
            return "[]"

    events = list(run_chat(meta, [Message("user", "is this a real bug?")], "bugs", store, None,
                           Overclaims(), AnalysisManager(store)))
    answer = events[-1]["content"]
    assert "Reviewed in this answer: `pkg/core.py` (lines 150-250 of 300)" in answer  # merged ranges


def test_find_bugs_chat_saves_findings(tmp_path, monkeypatch):
    from app.services.agent import run_chat
    from app.services.llm import LLMProvider, Message

    monkeypatch.setattr(rs.settings, "data_dir", tmp_path)
    store = rs.RepoStore(tmp_path)
    meta = store.create("java", "zip", "x.zip")
    src = store.source_dir(meta["id"])
    (src / "src").mkdir(parents=True)
    (src / "src" / "Login.java").write_text("class Login {\n  boolean ok(String a, String b) {\n"
                                             "    return a == b;\n  }\n}\n")
    meta = store.update(meta["id"], status="ready")

    class Reviewer(LLMProvider):
        def embed(self, texts, task):
            return [[0.0] for _ in texts]

        def run_agent(self, system, history, tools, execute, max_steps):
            yield {"type": "answer", "content": "## High - Strings compared with ==\n`src/Login.java:3`"}

        complete_best = LLMProvider.complete_best

        def complete(self, system, user):
            if "Claim id=" in user:  # verification step
                fid = user.split("Claim id=")[1].split(" ", 1)[0]
                return f'[{{"id": "{fid}", "verdict": "confirmed", "reason": "a == b on Strings", "proof": "return a == b;"}}]'
            return ('[{"severity": "high", "category": "bug", "title": "Strings compared with ==", '
                    '"path": "src/Login.java", "start_line": 3, "end_line": 3, '
                    '"description": "Use equals(); == compares references."}]')

    manager = AnalysisManager(store)
    events = list(run_chat(meta, [Message("user", "is this a real bug?")], "bugs", store, None, Reviewer(), manager))
    assert [e["type"] for e in events] == ["tool_call", "tool_result", "answer", "findings_added"]
    assert events[3]["count"] == 1
    # the answer says what the check found, and that no file was read (this fake reviewer read nothing)
    assert "1 found in the code" in events[2]["content"]
    assert "No files were read in full" in events[2]["content"]
    combined = manager.combined(meta["id"])
    assert combined["findings"][0]["path"] == "src/Login.java"
    # other modes never save findings
    events = list(run_chat(meta, [Message("user", "explain")], "ask", store, None, Reviewer(), manager))
    assert [e["type"] for e in events] == ["answer"]
