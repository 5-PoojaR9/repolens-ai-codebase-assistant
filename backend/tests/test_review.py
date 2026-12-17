""""Find the bugs": the program decides what is read, remembers it, and says how much it was."""
import json
import re

import pytest

from app.services import repo_store as rs
from app.services.agent import run_chat
from app.services.analysis import AnalysisManager
from app.services.elsewhere import Elsewhere
from app.services.llm import LLMProvider, Message
from app.services import review as rv
from app.services.review import plan, rank_files, requested_files, review_request, split_file

ASK = "Find the bugs in this project."
ALL = "Find the bugs in every file of this project."
MORE = rv.CONTINUE_HINT
AUTH = "def login(db, name):\n    return db.execute(f\"SELECT * FROM users WHERE name = '{name}'\")\n"
BIG = "\n\n".join(f"def helper_{n}(value):\n    total = value + {n}\n    return total * {n}  # a line of code" for n in range(400))


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setattr(rs.settings, "data_dir", tmp_path)
    store = rs.RepoStore(tmp_path)
    meta = store.create("r", "zip", "r.zip")
    root = store.source_dir(meta["id"])
    for path, text in {"app/auth.py": AUTH, "app/helpers.py": BIG, "app/colors.py": "RED = 1\n",
                       "tests/test_auth.py": "def test_x():\n    assert 1\n", "README.md": "# Hi\n"}.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text)
    return store, store.update(meta["id"], status="ready")


class Reviewer(LLMProvider):
    """Reports one real bug and one with an invented line whenever it is shown auth.py."""

    def __init__(self, fail_at=0, error="rate limit, tokens per minute", times=99):
        self.shown, self.fail_at, self.error, self.times = [], fail_at, error, times

    def embed(self, texts, task):
        return [[0.0] for _ in texts]

    def run_agent(self, *args):
        raise AssertionError("the agent must not choose what is read")

    def complete(self, system, user):
        if "Claim id=" in user:
            return json.dumps([{"id": i, "verdict": "confirmed", "reason": "Yes.", "proof": "return db.execute"}
                               for i in re.findall(r"Claim id=(\w+)", user)])
        if len(self.shown) + 1 == self.fail_at and self.times:
            self.times -= 1
            raise RuntimeError(self.error)
        self.shown.append(user)
        if "### app/auth.py" not in user:
            return "[]"
        bug = {"path": "app/auth.py", "title": "SQL injection in login", "severity": "high", "category": "security",
               "quote": "   2 |     return db.execute(f\"SELECT * FROM users WHERE name = '{name}'\")",
               "what": "The name goes into the query.", "scenario": "A name with a quote.", "fix": "Use ?.", "fix_code": ""}
        return json.dumps([bug, {**bug, "title": "Invented", "quote": "password == user.password"}])


def ask(project, provider, question=ASK):
    store, meta = project
    events = list(run_chat(meta, [Message("user", question)], "bugs", store, None, provider, AnalysisManager(store)))
    return [e["content"] for e in events if e["type"] == "answer"][-1], events


@pytest.fixture(autouse=True)
def waits(monkeypatch):
    slept = []
    monkeypatch.setattr(rv.time, "sleep", slept.append)
    return slept


def names_in(provider):
    return re.findall(r"^ *\d+ \| def (helper_\d+)", "\n".join(provider.shown), re.M)


def all_read(answer):
    """The line on top says that every line was read, and no Continue is offered."""
    read, total = re.search(r"\*\*Read ([\d,]+) of ([\d,]+) lines", answer).groups()
    return read == total and MORE not in answer


def test_check_everything_reads_every_line_in_one_go(project):
    provider = Reviewer()
    answer, events = ask(project, provider, ALL)
    assert names_in(provider) == [f"helper_{n}" for n in range(400)] and "RED = 1" in "\n".join(provider.shown)
    assert "tests/test_auth.py" not in "\n".join(provider.shown)
    assert all_read(answer) and "Found 1 bug." in answer and rv.CHECK_YOURSELF not in answer
    assert "### SQL injection in login" in answer and "✅" in answer and "Invented" not in answer    # its line is not in the file
    assert "`app/auth.py:2`" in answer
    steps = [e["args"] for e in events if e.get("name") == "review_code" and e["type"] == "tool_call"]
    assert [a["part"] for a in steps] == list(range(1, steps[0]["of"] + 1)) and steps[0]["of"] > rv.PARTS_PER_CHECK
    assert steps[0]["found"] == 0 and steps[-1]["found"] == 1
    first = next(e["content"] for e in events if e["type"] == "answer")          # shown while it still runs
    assert "SQL injection in login" in first and MORE in first


def test_what_matters_first_then_the_rest(project, monkeypatch):
    monkeypatch.setattr(rs.settings, "review_important_parts", 2)
    first = Reviewer()
    answer, _ = ask(project, first)
    assert "### app/auth.py" in first.shown[0] and not names_in(first)
    assert re.search(r"Read 2 of 1,60\d lines. Found 1 bug\.", answer) and MORE in answer
    rest = Reviewer()
    store, meta = project
    chat = [Message("user", ASK), Message("assistant", answer), Message("user", "Continue")]
    answer = [e["content"] for e in run_chat(meta, chat, "bugs", store, None, rest, AnalysisManager(store))
              if e["type"] == "answer"][-1]
    assert "Found no more bugs." in answer
    assert "### app/auth.py" not in "\n".join(rest.shown)                        # read already
    assert len(names_in(rest)) == 400 and all_read(answer)


def test_same_code_gives_the_same_report(project):
    """An AI answers differently each time, so unchanged code is not read again."""
    first, _ = ask(project, Reviewer(), ALL)

    class Moody(Reviewer):              # would report something else this time
        def complete(self, system, user):
            return super().complete(system, user).replace("SQL injection in login", "Something else")

    again = Moody()
    answer, events = ask(project, again)
    assert not again.shown and "saved result" in answer and "Found 1 bug." in answer and all_read(answer)
    assert "### SQL injection in login" in answer and "✅" in answer
    assert not any(e["type"] == "findings_added" for e in events)

    colors = project[0].source_dir(project[1]["id"]) / "app" / "colors.py"
    colors.write_text("RED = 2\n")                                    # only this file is read again
    only = Moody()
    answer, _ = ask(project, only)
    assert len(only.shown) == 1 and "RED = 2" in only.shown[0] and not names_in(only)
    assert "saved result" not in answer and "Found 1 bug." in answer and "SQL injection in login" in answer

    (colors.parent / "auth.py").write_text("def login(db, name):\n    return None\n")   # fixed: the bug is gone
    answer, _ = ask(project, Reviewer())
    assert "Found no bugs." in answer and "SQL injection" not in answer

    asked = Reviewer()
    answer, _ = ask(project, asked, "check again")
    assert asked.shown and "saved result" not in answer


def test_results_of_older_checks_are_not_used(project, monkeypatch):
    ask(project, Reviewer(), ALL)
    monkeypatch.setattr(rv, "CHECKS_VERSION", rv.CHECKS_VERSION + 1)
    again = Reviewer()
    ask(project, again, ALL)
    assert len(names_in(again)) == 400


def test_stop_and_continue(project):
    store, meta = project
    provider, seen = Reviewer(), []
    stream = run_chat(meta, [Message("user", ALL)], "bugs", store, None, provider, AnalysisManager(store))
    for e in stream:                       # the Stop button: the server closes the stream
        seen.append(e)
        if e["type"] == "answer":
            break
    stream.close()
    rest = Reviewer()
    chat = [Message("user", ALL), Message("assistant", seen[-1]["content"]), Message("user", "Continue")]
    answer = [e["content"] for e in run_chat(meta, chat, "bugs", store, None, rest, AnalysisManager(store))
              if e["type"] == "answer"][-1]
    assert names_in(provider) + names_in(rest) == [f"helper_{n}" for n in range(400)]   # all, none twice
    assert all_read(answer) and "Earlier bugs are in the Findings tab" in answer


def test_waits_for_the_limit_per_minute(project, waits):
    provider = Reviewer(fail_at=3, times=2)
    answer, events = ask(project, provider, ALL)
    assert waits == [rv.WAIT_SECONDS] * 2 and all_read(answer) and len(names_in(provider)) == 400
    assert any(e.get("name") == "review_wait" for e in events)


@pytest.mark.parametrize("error, text, waited", [
    ("rate limit, tokens per minute", "limit per minute is used up", rv.MAX_WAITS), ("connection lost", "could not be reached", 0)])
def test_stopping_early_keeps_what_was_done(project, waits, error, text, waited):
    answer, _ = ask(project, Reviewer(fail_at=3, error=error), ALL)
    assert text in answer and MORE in answer and "SQL injection in login" in answer and len(waits) == waited
    again = Reviewer()
    ask(project, again, ALL)
    assert "### app/auth.py" not in "\n".join(again.shown)


def test_nothing_read_gives_the_normal_error(project):
    with pytest.raises(RuntimeError):
        ask(project, Reviewer(fail_at=1), ALL)


def test_unchecked_bugs_are_read_again(project):
    """A part counts as read only when its bugs are checked and saved."""
    store, meta = project
    broken = lambda answer, items: {"added": [], "duplicates": [], "rejected": [], "checked": [], "failed": True}
    files = store.file_tree(meta["id"])
    events = list(rv.run_review(store, meta["id"], files, "all", Reviewer(), broken))
    answer = [e["content"] for e in events if e["type"] == "answer"][-1]
    assert "check against the code could not run" in answer and MORE in answer and "Read 0 of" in answer
    assert "Found no bugs.** 1 to check yourself" in answer and "SQL injection in login" in answer.split(rv.CHECK_YOURSELF)[1]
    assert plan(store, meta["id"], files)[1][0][0].path == "app/auth.py"


def test_says_so_when_every_claim_was_wrong(project):
    class Strict(Reviewer):
        def complete(self, system, user):
            return super().complete(system, user).replace('"confirmed"', '"false"')

    answer, events = ask(project, Strict())
    assert "Found no bugs." in answer and "SQL injection" not in answer and rv.NOTHING_FOUND in answer
    assert all_read(answer)
    assert not any(e["type"] == "findings_added" for e in events)        # wrong claims are not shown


def test_unproven_claims_and_keys_are_set_apart(project):
    class Unsure(Reviewer):
        def complete(self, system, user):
            return super().complete(system, user).replace('"confirmed"', '"unclear"')

    (project[0].source_dir(project[1]["id"]) / "app" / "keys.py").write_text('API_KEY = "sk_live_9aF3kLmQ27xZpR81tBv0"\n')
    answer, _ = ask(project, Unsure())
    top, yourself = answer.split(rv.CHECK_YOURSELF + " (2)")
    assert "Found no bugs.** 2 to check yourself." in top and "SQL" not in top
    assert "### SQL injection in login" in yourself and "app/keys.py:1" in yourself and "## High" not in yourself


def test_risky_files_come_first_and_parts_miss_nothing(project):
    store, meta = project
    assert rank_files(store, meta["id"], store.file_tree(meta["id"]))[0][0] == "app/auth.py"
    parts = split_file("app/helpers.py", BIG)
    assert parts[0].start == 1 and parts[-1].end == len(BIG.splitlines())
    assert all(a.end + 1 == b.start for a, b in zip(parts, parts[1:]))
    assert all(BIG.splitlines()[p.start - 1].startswith(("def ", "")) for p in parts)


FILES = ["app/main.py", "app/auth.py", "web/src/LoginForm.tsx", "web/src/api.ts", "tests/test_main.py"]


@pytest.mark.parametrize("question, files", [
    (ASK, FILES), ("find bugs", FILES), ("review my code", FILES), ("any security issues?", FILES),
    ("Find bugs in the app", FILES), ("Find the bugs in app/auth.py", ["app/auth.py"]),
    ("bugs in main.py", ["app/main.py"]), ("check the app folder for errors", ["app/main.py", "app/auth.py"]),
    ("find bugs in login", ["web/src/LoginForm.tsx"]), ("find the bugs in web", FILES[2:4]),
    ("explain bug 2", None), ("is this a real bug?", None), ("how do I fix the error?", None),
    ("check find_user for errors", None), ("find bugs in nothere.py", None), ("continue", None), ("", None),
    ("An earlier code review reported a security issue", None)])
def test_what_a_request_is_about(question, files):
    assert requested_files(question, FILES) == files


def test_scope_and_continue():
    q = lambda *texts: [Message("assistant" if n % 2 else "user", t) for n, t in enumerate(texts)]
    assert review_request(q(ASK), FILES) == (FILES, "important", False)
    assert review_request(q(ALL), FILES) == review_request(q("check everything"), FILES) == (FILES, "all", False)
    assert review_request(q("find bugs in all the files"), FILES)[1] == "all"
    assert review_request(q("bugs in main.py"), FILES) == (["app/main.py"], "named", False)
    part = f"... {MORE}"
    assert review_request(q(ALL, part, "Continue"), FILES) == (FILES, "rest", False)
    assert review_request(q(ALL, part, "Continue", part, "continue"), FILES) == (FILES, "rest", False)
    assert review_request(q("bugs in main.py", part, "go on"), FILES) == (["app/main.py"], "named", False)
    assert review_request(q(ASK, "All done.", "Continue"), FILES) is None
    for text in ("check again", "Find the bugs again", "find bugs from scratch", "recheck the project"):
        assert review_request(q(text), FILES) == (FILES, "important", True), text


JAVA = {
    "src/AdminController.java": '@RequestMapping("/admin")\npublic class AdminController {\n    @GetMapping("/done")\n'
                                '    public String done() {\n        return "done";\n    }\n}\n',
    "src/ItemController.java": 'public class ItemController {\n    public String x() {\n        return "redirect:/admin/done";\n    }\n}\n',
    "src/Order.java": "public class Order {\n    private List<Item> items = new ArrayList<>();\n"
                      "    public List<Item> getItems() { return items; }\n}\n",
    "src/UserService.java": "class UserService {\n    void save(User user) {\n"
                            "        user.setPassword(passwordEncoder.encode(user.getPassword()));\n    }\n}\n",
}


def test_facts_from_other_files(project):
    """Reported by the AI for a real project, all wrong because it saw only one file."""
    store, meta = project
    for path, text in JAVA.items():
        (store.source_dir(meta["id"]) / path).parent.mkdir(exist_ok=True)
        (store.source_dir(meta["id"]) / path).write_text(text)
    e = Elsewhere(store, meta["id"])
    line = 'return "redirect:/admin/done";'
    assert "AdminController.java" in e.page_exists("No handler for /admin/done exists, causing a 404", line)
    assert e.page_exists("No handler for /admin/gone exists", 'return "redirect:/admin/gone";') is None
    assert e.page_exists("The redirect loses the message", line) is None
    facts = "\n".join(e.facts("src/ItemController.java", "items may be null", "order.getItems().add(item);"))
    assert "new ArrayList<>()" in facts
    claim = "The password is stored as plain text without hashing"
    assert "UserService.java, line 3" in e.password_is_hashed(claim, "private String password;")
    assert e.password_is_hashed(claim, "repo.save(user.getPassword());") is None
