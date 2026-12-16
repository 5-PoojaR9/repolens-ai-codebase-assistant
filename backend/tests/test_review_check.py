"""A Find-bugs answer is checked against the code before the user sees it."""
import pytest

from app.services import repo_store as rs
from app.services.agent import extract_ai_findings, run_chat
from app.services.analysis import AnalysisManager
from app.services.llm import LLMProvider, Message
from app.services.review_check import code_for_claim, facts_for_claim, mark_review, proof_in_code
from tests.test_analysis import ExtractingProvider

# 200+ lines, so only parts of it are shown to the checker. `time` is used far below the import.
LONG = "\n".join(["import time", "import uuid", ""]
                 + [f"def helper_{n}(x):\n    return x + {n}\n" for n in range(60)]
                 + ["def create_session(user_id):", "    with lock:", "        return uuid.uuid4().hex, time.time()", "",
                    "def login(user, password):", "    return password == user.password", ""])

REVIEW = """Intro.

## High

### 1. Unused imports
`app/auth.py` - `time` and `uuid` are never used.

```python
leftover = made_up_function(time)
```

**Fix**: remove them, or use `other_tool`.

### 2. Plain-text password comparison in login
`app/auth.py` - compares the password directly.

## Medium

### 3. Session creation is slow
`app/auth.py` - maybe.

### 4. Something the extraction step forgot
Text.

## Summary of recommended actions
1. Remove the unused imports.
"""
ITEMS = [{"severity": "high", "category": "quality", "title": t, "path": "app/auth.py", "description": d}
         for t, d in [("Unused imports", "time and uuid are never used"),
                      ("Plain-text password comparison in login", "login compares password directly"),
                      ("Session creation is slow", "create_session may be slow")]]


def judge(claim):
    return "false" if "Unused" in claim else "unclear" if "slow" in claim else "confirmed"


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setattr(rs.settings, "data_dir", tmp_path)
    store = rs.RepoStore(tmp_path)
    meta = store.create("r", "zip", "r.zip")
    (store.source_dir(meta["id"]) / "app").mkdir(parents=True)
    (store.source_dir(meta["id"]) / "app" / "auth.py").write_text(LONG)
    return store, AnalysisManager(store), store.update(meta["id"], status="ready")


def test_checker_sees_the_code_the_claim_is_about():
    code, whole = code_for_claim("app/auth.py", LONG, 1, 1, "`login` compares the password directly")
    assert not whole and "return password == user.password" in code   # not just the first 40 lines
    code, _ = code_for_claim("app/auth.py", LONG, 1, 1, "Race condition on session creation")
    assert "def create_session" in code


def test_facts_are_counted_over_the_whole_file():
    facts = "\n".join(facts_for_claim(LONG, "time and uuid are never used, see `made_up()`\n"
                                            "```python\nleftover = made_up_function(time)\n```"))
    assert "`time` appears on 2 line(s)" in facts and "`uuid` appears on 2 line(s)" in facts
    assert "`made_up` does not appear anywhere" in facts
    assert "does NOT exist in this file" in facts


def test_proof_must_be_a_real_line():
    code = "  12 |     return a == b\n  13 | }"
    assert proof_in_code("return a == b", code) and proof_in_code("12 |     return a == b", code)
    assert not proof_in_code("return a.equals(b)", code)
    assert not proof_in_code("", code) and not proof_in_code(None, code) and not proof_in_code("}", code)


def test_wrong_claims_are_removed_before_the_answer_is_shown(project):
    store, analysis, meta = project
    fake = ExtractingProvider(ITEMS, judge)

    class Reviewer(LLMProvider):
        def embed(self, texts, task):
            return [[0.0] for _ in texts]

        def run_agent(self, *args):
            yield {"type": "token", "text": "Unused imports"}
            yield {"type": "answer", "content": REVIEW}

        complete_best = LLMProvider.complete_best

        def complete(self, system, user):
            return fake.complete(system, user)

    events = list(run_chat(meta, [Message("user", "is this a real bug?")], "bugs", store, None, Reviewer(), analysis))
    assert "token" not in [e["type"] for e in events]          # nothing unchecked while it is written
    answer = next(e["content"] for e in events if e["type"] == "answer")
    assert "1 found in the code · 2 not proven · 1 wrong" in answer
    assert "Unused imports" not in answer and "unused imports" not in answer   # nor in the summary
    assert "## High" in answer and "Found in the code" in answer.split("### 2.")[1].split("###")[0]
    assert "Not proven" in answer.split("### 3.")[1].split("###")[0]
    assert "Not checked" in answer.split("### 4.")[1]
    note = events[-1]
    assert note["type"] == "findings_added" and note["rejected"][0]["title"] == "Unused imports"
    assert {f["title"]: f["confidence"] for f in analysis.ai_findings(meta["id"])} == {
        "Plain-text password comparison in login": "verified", "Session creation is slow": "unconfirmed"}


def test_confirmed_without_real_proof_is_not_verified(project):
    _, analysis, meta = project

    class NoProof(ExtractingProvider):
        complete_best = LLMProvider.complete_best

        def complete(self, system, user):
            import re
            return re.sub(r'"proof": "[^"]*"', '"proof": "an invented line"', super().complete(system, user))

    out = extract_ai_findings(REVIEW, NoProof(ITEMS[1:2]), analysis, meta["id"])
    assert out["added"][0]["confidence"] == "unconfirmed"


def test_saved_findings_are_checked_again(project):
    _, analysis, meta = project
    extract_ai_findings(REVIEW, ExtractingProvider(ITEMS[:1]), analysis, meta["id"])
    assert analysis.ai_findings(meta["id"])[0]["confidence"] == "verified"
    out = extract_ai_findings(REVIEW, ExtractingProvider(ITEMS[:1], judge), analysis, meta["id"])
    assert out["duplicates"] == ["Unused imports"] and out["checked"][0]["state"] == "wrong"
    saved = analysis.ai_findings(meta["id"])                   # kept, but no longer called verified
    assert saved[0]["confidence"] == "unconfirmed" and "Looks wrong" in saved[0]["verification"]


def test_failed_check_is_said_out_loud(project):
    _, analysis, meta = project

    class Down:
        complete_best = LLMProvider.complete_best

        def complete(self, system, user):
            raise RuntimeError("busy")

    out = extract_ai_findings(REVIEW, Down(), analysis, meta["id"])
    assert out["failed"] and mark_review(REVIEW, out["checked"], out["failed"]).startswith("> ⚠️ **Not checked.**")


def test_claim_that_cannot_be_located_is_named_at_the_top():
    out = mark_review("Plain text without headings.", [{"title": "Odd claim", "state": "wrong", "reason": "No."}])
    assert "**Odd claim**: wrong, ignore it. No." in out


def test_sample_key_in_a_test_file_is_never_proven(project):
    store, analysis, meta = project
    tests = store.source_dir(meta["id"]) / "tests"
    tests.mkdir()
    (tests / "test_scan.py").write_text('SAMPLE = "AKIAIOSFODNN7ABCDEFG"\n')
    item = {"severity": "high", "category": "security", "title": "Hard-coded AWS credentials in test files",
            "path": "tests/test_scan.py", "start_line": 1, "description": "real-looking keys"}
    out = extract_ai_findings("Code review", ExtractingProvider([item]), analysis, meta["id"])
    assert out["added"][0]["confidence"] == "unconfirmed" and "test file" in out["added"][0]["verification"]


def test_issues_the_ai_forgot_to_list_are_asked_for_again(project):
    _, analysis, meta = project

    class Forgetful(ExtractingProvider):
        """Lists only two issues the first time."""
        asked = []

        complete_best = LLMProvider.complete_best

        def complete(self, system, user):
            if "Code review" in user:
                self.asked.append(user)
                self.items = ITEMS[:2] if len(self.asked) == 1 else ITEMS[2:]
            return super().complete(system, user)

    provider = Forgetful(ITEMS, judge)
    out = extract_ai_findings(REVIEW, provider, analysis, meta["id"])
    assert {c["title"] for c in out["checked"]} == {i["title"] for i in ITEMS}
    again = provider.asked[1].split("<<<")[1]
    assert "### 3. Session creation" in again and "### 1." not in again and "Summary" not in again
