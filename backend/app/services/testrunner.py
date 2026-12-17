"""Run generated tests against a repository in an isolated, opt-in sandbox.

Safety model (running tests executes the repository's code):
* Opt-in per repository (`allow_execution` in its metadata), confirmed by the user in the UI.
* Each repo gets its own virtualenv (data/repos/<id>/venv) with pytest, coverage and the
  project's declared dependencies; the backend's own environment is never used.
* Every run works on a fresh copy of the source (data/repos/<id>/sandbox), so tests cannot
  modify the indexed code.
* The child process gets a minimal environment (no API keys or other secrets), a temp/home
  directory inside the sandbox, a per-test timeout and a hard wall-clock limit; the whole
  process tree is killed on timeout.
This is process-level isolation, not a VM: only enable it for code you trust.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import tomllib
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path, PurePosixPath

from app.services.repo_store import IGNORED_DIRS, RepoError, RepoStore, now_iso

log = logging.getLogger(__name__)

RUN_TIMEOUT_S = 180         # whole pytest run
PER_TEST_TIMEOUT_S = 30     # pytest-timeout, per test
SETUP_TIMEOUT_S = 600       # venv creation + dependency install
MAX_RUNS_KEPT = 30
BASE_PACKAGES = ["pytest", "coverage", "pytest-timeout"]
SECRET_ENV = re.compile(r"(?i)(key|token|secret|password|passwd|credential|auth)")


class ExecutionDisabled(Exception):
    pass


def can_run_tests(meta: dict) -> bool:
    """Only pytest is supported, so the project needs Python code (unknown languages: try)."""
    languages = meta.get("languages")
    return not languages or "python" in languages


def _make_writable_and_retry(func, path, _exc):
    os.chmod(path, 0o700)
    func(path)


def _venv_python(venv: Path) -> Path:
    return venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def _kill_tree(proc: subprocess.Popen) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
    else:
        proc.kill()


def _run(cmd: list[str], cwd: Path, env: dict, timeout: float) -> tuple[int | None, str]:
    """Run a command, return (exit code or None on timeout, combined output)."""
    proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
    try:
        out, _ = proc.communicate(timeout=timeout)
        return proc.returncode, out
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        out, _ = proc.communicate()
        return None, (out or "") + f"\n[killed after {timeout:.0f}s timeout]"


def python_api(path: Path, limit: int = 40) -> str:
    """Compact list of the functions/classes a module really defines, e.g.
    'find_user(username), hash_password(password), class Cart: add(item), total()'.
    Fed back on failures so the model cannot keep testing functions that do not exist."""
    import ast

    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    except (SyntaxError, ValueError, OSError):
        return ""

    def sig(fn) -> str:
        args = [a.arg for a in fn.args.posonlyargs + fn.args.args if a.arg not in ("self", "cls")]
        if fn.args.vararg:
            args.append("*" + fn.args.vararg.arg)
        args += [a.arg for a in fn.args.kwonlyargs]
        if fn.args.kwarg:
            args.append("**" + fn.args.kwarg.arg)
        return f"{fn.name}({', '.join(args)})"

    items = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            items.append(sig(node))
        elif isinstance(node, ast.ClassDef):
            methods = [sig(m) for m in node.body
                       if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))
                       and (not m.name.startswith("_") or m.name == "__init__")]
            items.append(f"class {node.name}" + (f" [{', '.join(methods)}]" if methods else ""))
        elif isinstance(node, ast.Assign) and all(isinstance(t, ast.Name) for t in node.targets):
            items += [t.id for t in node.targets if t.id.isupper()]  # module constants
    return ", ".join(items[:limit])


def safe_test_path(path: str) -> str:
    """Validate the path the model wants to write its test file to."""
    p = PurePosixPath(path.replace("\\", "/").lstrip("/"))
    if ".." in p.parts or not p.parts:
        raise ValueError("test_path must be a relative path inside the repository")
    name = p.name
    if not (name.endswith(".py") and (name.startswith("test_") or name.endswith("_test.py"))):
        raise ValueError("test_path must be a Python test file named test_*.py or *_test.py")
    return p.as_posix()


def _declared_dependencies(src: Path) -> tuple[list[str], list[str]]:
    """(pip args, description) for the project's own dependencies, without running setup.py."""
    req = src / "requirements.txt"
    if req.is_file():
        return ["-r", str(req)], ["requirements.txt"]
    pyproject = src / "pyproject.toml"
    if pyproject.is_file():
        try:
            data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        except (tomllib.TOMLDecodeError, UnicodeDecodeError):
            return [], []
        deps = list(data.get("project", {}).get("dependencies", []))
        poetry = data.get("tool", {}).get("poetry", {}).get("dependencies", {})
        deps += [name for name in poetry if name.lower() != "python"]
        return deps, ["pyproject.toml"] if deps else []
    return [], []


class TestRunner:
    __test__ = False  # not a pytest test class, despite the name

    def __init__(self, store: RepoStore):
        self.store = store
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()
        # Tests can point this at an existing interpreter to skip venv creation.
        self.python_override: str | None = None

    def _lock(self, repo_id: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(repo_id, threading.Lock())

    def _paths(self, repo_id: str) -> dict[str, Path]:
        base = self.store.repo_dir(repo_id)
        return {"venv": base / "venv", "sandbox": base / "sandbox", "runs": base / "test_runs"}

    # ------------------------------------------------------------ environment
    def _set_env_status(self, repo_id: str, status: str, message: str, log_tail: str = "") -> None:
        self.store.update(repo_id, test_env={
            "status": status, "message": message, "log": log_tail[-3000:], "updated_at": now_iso()})

    def ensure_env(self, repo_id: str) -> Path:
        """Create the repo's virtualenv (once) and return its python executable."""
        if self.python_override:
            return Path(self.python_override)
        venv = self._paths(repo_id)["venv"]
        py = _venv_python(venv)
        meta = self.store.get(repo_id) or {}
        if py.exists() and (meta.get("test_env") or {}).get("status") == "ready":
            return py

        pip_env = {k: v for k, v in os.environ.items() if not SECRET_ENV.search(k)}
        pip_env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
        log_out = ""
        self._set_env_status(repo_id, "creating", "Creating Python environment")
        if venv.exists():
            shutil.rmtree(venv, onexc=_make_writable_and_retry)
        code, out = _run([sys.executable, "-m", "venv", str(venv)], venv.parent, pip_env, 180)
        log_out += out
        if code != 0:
            self._set_env_status(repo_id, "failed", "Could not create virtualenv", log_out)
            raise RuntimeError(f"venv creation failed: {out[-400:]}")

        self._set_env_status(repo_id, "creating", "Installing pytest and coverage")
        code, out = _run([str(py), "-m", "pip", "install", "-q", *BASE_PACKAGES],
                         venv.parent, pip_env, SETUP_TIMEOUT_S)
        log_out += out
        if code != 0:
            self._set_env_status(repo_id, "failed", "Could not install pytest", log_out)
            raise RuntimeError(f"pip install pytest failed: {out[-400:]}")

        deps, source = _declared_dependencies(self.store.source_dir(repo_id))
        message = "Ready"
        if deps:
            self._set_env_status(repo_id, "creating", f"Installing project dependencies from {source[0]}")
            code, out = _run([str(py), "-m", "pip", "install", "-q", *deps],
                             self.store.source_dir(repo_id), pip_env, SETUP_TIMEOUT_S)
            log_out += out
            # Not fatal: many tests still run, and failures will name the missing module.
            message = "Ready" if code == 0 else f"Ready, but some dependencies from {source[0]} failed to install"
        self._set_env_status(repo_id, "ready", message, log_out)
        return py

    # ------------------------------------------------------------ running
    def setup(self, repo_id: str) -> None:
        """Prepare the environment ahead of the first run (called when execution is enabled)."""
        with self._lock(repo_id):
            try:
                self.ensure_env(repo_id)
            except Exception:
                log.exception("Test environment setup failed for %s", repo_id)

    def _fresh_sandbox(self, repo_id: str) -> Path:
        sandbox = self._paths(repo_id)["sandbox"]
        if sandbox.exists():
            shutil.rmtree(sandbox, onexc=_make_writable_and_retry)
        shutil.copytree(self.store.source_dir(repo_id), sandbox,
                        ignore=shutil.ignore_patterns(*IGNORED_DIRS, "*.pyc"))
        return sandbox

    @staticmethod
    def _child_env(sandbox: Path, py: Path) -> dict:
        tmp = sandbox / ".tmp"
        home = sandbox / ".home"
        tmp.mkdir(exist_ok=True)
        home.mkdir(exist_ok=True)
        system_root = os.environ.get("SYSTEMROOT", r"C:\Windows")
        path_parts = [str(py.parent)]
        if os.name == "nt":
            path_parts += [os.path.join(system_root, "System32"), system_root]
        else:
            path_parts += ["/usr/bin", "/bin"]
        python_path = [str(sandbox)] + ([str(sandbox / "src")] if (sandbox / "src").is_dir() else [])
        env = {
            "PATH": os.pathsep.join(path_parts),
            "PYTHONPATH": os.pathsep.join(python_path),
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONIOENCODING": "utf-8",
            "PYTHONHASHSEED": "0",
            "TEMP": str(tmp), "TMP": str(tmp), "TMPDIR": str(tmp),
            "HOME": str(home), "USERPROFILE": str(home),
            "COVERAGE_FILE": str(sandbox / ".coverage"),
        }
        if os.name == "nt":
            env["SYSTEMROOT"] = system_root  # required by Python's socket/random on Windows
        return env

    def run(self, repo_id: str, test_path: str, test_code: str, target: str | None = None) -> dict:
        from app.config import settings

        if not settings.code_execution_enabled:
            raise ExecutionDisabled(
                "Running tests is turned off on this server (CODE_EXECUTION_ENABLED=false). "
                "Generate the tests and run them yourself.")
        meta = self.store.get(repo_id) or {}
        if not can_run_tests(meta):
            raise ExecutionDisabled("Only Python tests can be run, and this project has no Python code.")
        if not meta.get("allow_execution"):
            raise ExecutionDisabled(
                "Test execution is disabled for this repository. The user must enable it "
                "in the Tests mode banner (it runs the repository's code)."
            )
        test_path = safe_test_path(test_path)
        target = (target or "").strip().replace("\\", "/").lstrip("/") or None
        with self._lock(repo_id):
            py = self.ensure_env(repo_id)
            sandbox = self._fresh_sandbox(repo_id)
            test_file = sandbox / test_path
            test_file.parent.mkdir(parents=True, exist_ok=True)
            test_file.write_text(test_code, encoding="utf-8")
            junit = sandbox / ".junit.xml"
            env = self._child_env(sandbox, py)

            cov_args = ["--include", str(sandbox / target)] if target and (sandbox / target).is_file() \
                else ["--source", str(sandbox), "--omit", f"{test_path},*/tests/*,*/test_*"]
            cmd = [str(py), "-m", "coverage", "run", *cov_args, "-m", "pytest", test_path,
                   "-q", "-p", "no:cacheprovider", "-o", "addopts=", "--rootdir", str(sandbox),
                   f"--junitxml={junit}", f"--timeout={PER_TEST_TIMEOUT_S}", "--color=no"]
            started = time.time()
            code, output = _run(cmd, sandbox, env, RUN_TIMEOUT_S)
            duration = round(time.time() - started, 2)

            tests, counts = self._parse_junit(junit)
            coverage = self._coverage(py, sandbox, env, target) if code is not None else None
            target_file = sandbox / target if target else None
            target_api = python_api(target_file) if target_file and target_file.suffix == ".py" \
                and target_file.is_file() else ""

        if code is None:
            status = "timeout"
        elif counts["total"] == 0 or code not in (0, 1):
            status = "error"  # collection error, usage error, no tests...
        else:
            status = "passed" if code == 0 and counts["failed"] == counts["errors"] == 0 else "failed"
        result = {
            "id": uuid.uuid4().hex[:12], "created_at": now_iso(), "repo_id": repo_id,
            "test_path": test_path, "target": target, "test_code": test_code,
            "status": status, "exit_code": code, "duration_s": duration,
            "counts": counts, "tests": tests, "coverage": coverage,
            "target_api": target_api, "output_tail": output[-4000:],
        }
        self._save(repo_id, result)
        return result

    @staticmethod
    def _parse_junit(path: Path) -> tuple[list[dict], dict]:
        counts = {"passed": 0, "failed": 0, "errors": 0, "skipped": 0, "total": 0}
        tests: list[dict] = []
        if not path.exists():
            return tests, counts
        try:
            root = ET.parse(path).getroot()
        except ET.ParseError:
            return tests, counts
        for case in root.iter("testcase"):
            outcome, message, details = "passed", "", ""
            for tag, name in (("failure", "failed"), ("error", "errors"), ("skipped", "skipped")):
                el = case.find(tag)
                if el is not None:
                    outcome = name
                    message = (el.get("message") or "")[:300]
                    details = (el.text or "")[-1500:]
                    break
            counts[outcome] += 1
            counts["total"] += 1
            cls = case.get("classname", "")
            tests.append({
                "name": case.get("name", ""), "classname": cls,
                "outcome": {"errors": "error", "failed": "failed"}.get(outcome, outcome),
                "time": float(case.get("time") or 0), "message": message, "details": details,
            })
        return tests, counts

    @staticmethod
    def _coverage(py: Path, sandbox: Path, env: dict, target: str | None) -> dict | None:
        out_file = sandbox / ".coverage.json"
        code, _ = _run([str(py), "-m", "coverage", "json", "-q", "-o", str(out_file)], sandbox, env, 60)
        if code != 0 or not out_file.exists():
            return None
        data = json.loads(out_file.read_text(encoding="utf-8"))
        files = []
        for name, info in data.get("files", {}).items():
            rel = Path(name)
            rel = (rel if rel.is_absolute() else sandbox / rel).resolve()
            try:
                rel_path = rel.relative_to(sandbox.resolve()).as_posix()
            except ValueError:
                continue
            s = info["summary"]
            files.append({
                "path": rel_path,
                "percent": round(s.get("percent_covered", 0.0), 1),
                "statements": s.get("num_statements", 0),
                "missing_lines": info.get("missing_lines", []),
            })
        if not files:
            return None
        if target:
            focus = next((f for f in files if f["path"] == target), None)
            if focus:
                return {**focus, "files": files}
        total = sum(f["statements"] for f in files) or 1
        covered = sum(f["statements"] * f["percent"] / 100 for f in files)
        return {"path": None, "percent": round(100 * covered / total, 1), "statements": total,
                "missing_lines": [], "files": files}

    # ------------------------------------------------------------ history
    def _save(self, repo_id: str, result: dict) -> None:
        runs = self._paths(repo_id)["runs"]
        runs.mkdir(exist_ok=True)
        (runs / f"{int(time.time() * 1000)}_{result['id']}.json").write_text(
            json.dumps(result), encoding="utf-8")
        for old in sorted(runs.glob("*.json"))[:-MAX_RUNS_KEPT]:
            old.unlink(missing_ok=True)

    def get_run(self, repo_id: str, run_id: str) -> dict:
        if not re.fullmatch(r"[a-f0-9]{12}", run_id):
            raise RepoError("Invalid run id")
        for f in self._paths(repo_id)["runs"].glob(f"*_{run_id}.json"):
            return json.loads(f.read_text(encoding="utf-8"))
        raise RepoError("Test run not found")


def format_for_agent(result: dict) -> str:
    """Compact pytest summary for the LLM: counts, failures with short tracebacks, coverage."""
    c = result["counts"]
    head = {
        "passed": "ALL TESTS PASSED",
        "failed": "SOME TESTS FAILED",
        "error": "TEST RUN ERROR (collection/import problem or no tests found)",
        "timeout": "TIMED OUT",
    }[result["status"]]
    lines = [f"{head}: {c['passed']} passed, {c['failed']} failed, {c['errors']} errors, "
             f"{c['skipped']} skipped in {result['duration_s']}s (exit code {result['exit_code']})."]
    bad = [t for t in result["tests"] if t["outcome"] in ("failed", "error")]
    for t in bad[:8]:
        lines.append(f"\n--- {t['outcome'].upper()}: {t['classname']}::{t['name']}\n"
                     f"{t['message']}\n{t['details'][-700:]}")
    if len(bad) > 8:
        lines.append(f"... and {len(bad) - 8} more failures")
    if result["status"] in ("error", "timeout") and not bad:
        lines.append("\nOutput tail:\n" + result["output_tail"][-1500:])
    if result["status"] != "passed" and result.get("target_api"):
        lines.append(f"\n{result['target']} actually defines ONLY: {result['target_api']}. "
                     "Test only these; never call functions that are not in this list.")
    cov = result.get("coverage")
    if cov and cov.get("path"):
        missing = _ranges(cov["missing_lines"])
        lines.append(f"\nCoverage of {cov['path']}: {cov['percent']}%"
                     + (f" (lines not executed: {missing})" if missing else ""))
    elif cov:
        lines.append(f"\nCoverage: {cov['percent']}% overall")
    return "\n".join(lines)


def _ranges(nums: list[int]) -> str:
    out, start, prev = [], None, None
    for n in sorted(nums):
        if start is None:
            start = prev = n
        elif n == prev + 1:
            prev = n
        else:
            out.append(f"{start}-{prev}" if start != prev else str(start))
            start = prev = n
    if start is not None:
        out.append(f"{start}-{prev}" if start != prev else str(start))
    return ", ".join(out[:20]) + (" ..." if len(out) > 20 else "")
