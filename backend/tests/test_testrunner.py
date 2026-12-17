"""Test runner: sandboxed pytest runs with coverage (uses the backend interpreter, no venv)."""
import sys

import pytest

from app.services import repo_store as rs
from app.services.agent import RepoTools
from app.services.testrunner import ExecutionDisabled, TestRunner, format_for_agent, safe_test_path

SRC = '''def add(a, b):
    return a + b


def divide(a, b):
    if b == 0:
        raise ValueError("division by zero")
    return a / b


def total(prices):
    result = 0
    for p in prices:
        result += p
    return reslt
'''

GOOD_TESTS = '''import pytest
from calc import add, divide

def test_add():
    assert add(2, 3) == 5

def test_divide():
    assert divide(6, 3) == 2

def test_divide_by_zero():
    with pytest.raises(ValueError):
        divide(1, 0)
'''

BUGGY_CODE_TESTS = GOOD_TESTS + '''
from calc import total

def test_total():
    assert total([1, 2]) == 3
'''


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setattr(rs.settings, "data_dir", tmp_path)
    store = rs.RepoStore(tmp_path)
    meta = store.create("calc", "zip", "calc.zip")
    src = store.source_dir(meta["id"])
    src.mkdir(parents=True)
    (src / "calc.py").write_text(SRC)
    store.update(meta["id"], status="ready", allow_execution=True)
    runner = TestRunner(store)
    runner.python_override = sys.executable
    return store, runner, meta["id"]


def test_passing_run_with_coverage(repo):
    store, runner, rid = repo
    r = runner.run(rid, "tests/test_calc.py", GOOD_TESTS, target="calc.py")
    assert r["status"] == "passed"
    assert r["counts"] == {"passed": 3, "failed": 0, "errors": 0, "skipped": 0, "total": 3}
    assert r["coverage"]["path"] == "calc.py"
    assert 0 < r["coverage"]["percent"] < 100
    assert 12 in r["coverage"]["missing_lines"]  # total() never called
    # the indexed source was not modified; tests ran in a sandbox copy
    assert not (store.source_dir(rid) / "tests").exists()


def test_failure_reports_real_bug(repo):
    _, runner, rid = repo
    r = runner.run(rid, "tests/test_calc.py", BUGGY_CODE_TESTS, target="calc.py")
    assert r["status"] == "failed"
    assert r["counts"]["failed"] == 1 and r["counts"]["passed"] == 3
    failed = next(t for t in r["tests"] if t["outcome"] == "failed")
    assert failed["name"] == "test_total" and "reslt" in failed["message"] + failed["details"]
    text = format_for_agent(r)
    assert "SOME TESTS FAILED" in text and "test_total" in text and "Coverage of calc.py" in text


def test_failures_tell_the_model_the_real_api(repo):
    _, runner, rid = repo
    bad = "from calc import add\nimport calc\n\ndef test_v():\n    assert calc.verify(1)\n"
    r = runner.run(rid, "tests/test_calc.py", bad, target="calc.py")
    text = format_for_agent(r)
    assert "has no attribute 'verify'" in text
    assert "calc.py actually defines ONLY: add(a, b), divide(a, b), total(prices)" in text


def test_import_error_is_reported(repo):
    _, runner, rid = repo
    r = runner.run(rid, "tests/test_x.py", "from nowhere import thing\n\ndef test_a():\n    pass\n")
    assert r["status"] == "error"
    assert "nowhere" in format_for_agent(r)


def test_hanging_test_is_killed(repo, monkeypatch):
    from app.services import testrunner

    monkeypatch.setattr(testrunner, "PER_TEST_TIMEOUT_S", 2)
    _, runner, rid = repo
    r = runner.run(rid, "tests/test_hang.py", "import time\n\ndef test_hang():\n    time.sleep(60)\n")
    assert r["status"] in ("failed", "error", "timeout")
    assert r["duration_s"] < 40


def test_secrets_not_visible_to_tests(repo, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_should_not_leak")
    _, runner, rid = repo
    code = "import os\n\ndef test_env():\n    assert 'GROQ_API_KEY' not in os.environ\n"
    assert runner.run(rid, "tests/test_env.py", code)["status"] == "passed"


def test_execution_requires_opt_in(repo):
    store, runner, rid = repo
    store.update(rid, allow_execution=False)
    with pytest.raises(ExecutionDisabled):
        runner.run(rid, "tests/test_calc.py", GOOD_TESTS)


@pytest.mark.parametrize("bad", ["../evil_test.py", "/etc/test_x.py", "tests/helper.py", "tests/test_x.txt"])
def test_unsafe_test_paths_rejected(bad):
    if bad.startswith("/"):
        assert safe_test_path(bad) == "etc/test_x.py"  # made relative, stays inside the sandbox
        return
    with pytest.raises(ValueError):
        safe_test_path(bad)


def test_agent_tool_emits_ui_event(repo):
    store, runner, rid = repo
    tools = RepoTools(rid, store, None, None, None, runner)
    out = tools.execute("run_tests", {"test_path": "tests/test_calc.py", "test_code": GOOD_TESTS,
                                      "target": "calc.py"})
    assert out.startswith("ALL TESTS PASSED")
    assert tools.events and tools.events[0]["type"] == "test_run"
    assert tools.events[0]["run"]["counts"]["passed"] == 3


def test_only_python_projects_can_run_tests(tmp_path, monkeypatch):
    """A Java project must not offer to run tests, and gets instructions to write Java ones."""
    from app.services import repo_store as rs
    from app.services.agent import build_system_prompt
    from app.services.testrunner import ExecutionDisabled, TestRunner, can_run_tests

    java = {"java": 34, "html": 18}
    assert not can_run_tests({"languages": java})
    assert can_run_tests({"languages": {"java": 3, "python": 1}}) and can_run_tests({})
    monkeypatch.setattr(rs.settings, "data_dir", tmp_path)
    store = rs.RepoStore(tmp_path)
    meta = store.create("shop", "zip", "shop.zip")
    meta = store.update(meta["id"], status="ready", allow_execution=True, languages=java)   # enabled earlier
    with pytest.raises(ExecutionDisabled, match="Only Python"):
        TestRunner(store).run(meta["id"], "tests/test_x.py", "def test_x(): pass")
    prompt = build_system_prompt(meta, ["src/App.java"], "tests")
    assert "JUnit" in prompt and "Python/pytest" not in prompt
    assert "Python/pytest" in build_system_prompt({**meta, "languages": {"python": 2}}, ["app.py"], "tests")
