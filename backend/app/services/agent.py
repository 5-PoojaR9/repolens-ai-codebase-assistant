"""Agentic code assistant: the LLM explores the repository through tools before answering."""
from __future__ import annotations

import fnmatch
import inspect
import json
import logging
import re
from typing import Iterator

from app.config import settings
from app.services.agent_graph import build_chat_workflow, stream_workflow
from app.services.analysis import AnalysisManager, scan_secrets, secrets_for_agent
from app.services.indexer import IndexManager
from app.services.llm import LLMProvider, Message, ToolSpec, is_daily_limit
from app.services.name_check import mark_unknown_names, unknown_names
from app.services.disproof import why_wrong
from app.services.elsewhere import Elsewhere
from app.services.overview import is_overview_question, project_facts
from app.services.review import plan, review_request, run_review
from app.services.review_check import (
    claim_text, code_for_claim, facts_for_claim, is_style_only, mark_review, missed_issues, only_if_changed,
    proof_in_code, without_fixes,
)
from app.services.sql_check import injection_impossible, is_injection_claim
from app.services.repo_store import RepoError, RepoStore
from app.services.routes import (
    ACCESS_QUESTION, access_overview, find_routes, role_note, routes_for_agent,
)
from app.services.sqlschema import SchemaManager, schema_for_agent, validate_sql, validation_for_agent
from app.services.testrunner import ExecutionDisabled, TestRunner, can_run_tests
from app.services.testrunner import format_for_agent as format_tests_for_agent

log = logging.getLogger(__name__)

MAX_READ_LINES = 150

TOOLS = [
    ToolSpec(
        "search_code",
        "Semantic + keyword search over the repository. Returns the most relevant "
        "functions/classes/sections with file paths and line numbers. Use natural "
        "language or identifiers.",
        {"type": "object", "properties": {
            "query": {"type": "string", "description": "What to look for"},
            "top_k": {"type": "integer", "description": "Number of results (1-15, default 6)"},
        }, "required": ["query"]},
    ),
    ToolSpec(
        "read_file",
        "Read a file (or a line range of it) with line numbers. Max 150 lines per call; "
        "prefer reading only the range you need.",
        {"type": "object", "properties": {
            "path": {"type": "string", "description": "Repository-relative file path"},
            "start_line": {"type": "integer"},
            "end_line": {"type": "integer"},
        }, "required": ["path"]},
    ),
    ToolSpec(
        "grep",
        "Regex search across repository files (case-insensitive). Good for finding usages "
        "and call sites of a symbol.",
        {"type": "object", "properties": {
            "pattern": {"type": "string", "description": "Python regular expression"},
            "file_glob": {"type": "string", "description": "Optional glob, e.g. '*.py' or 'src/**'"},
        }, "required": ["pattern"]},
    ),
    ToolSpec(
        "find_symbol",
        "Find where a function, method or class is defined, by name "
        "(e.g. 'create_user' or 'UserService.create_user').",
        {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]},
    ),
    ToolSpec(
        "list_files",
        "List repository files, optionally under a directory prefix.",
        {"type": "object", "properties": {
            "directory": {"type": "string", "description": "Directory prefix, '' for root"},
        }},
    ),
    ToolSpec(
        "list_routes",
        "List the web routes / URL endpoints of the app (HTTP method, URL, file, line, handler "
        "function), found in Spring, Flask, FastAPI, Django and Express code. Use it to see "
        "which handlers an access rule such as '/admin/**' covers, or what pages/APIs exist.",
        {"type": "object", "properties": {
            "path_filter": {"type": "string",
                            "description": "Only routes whose URL or file contains this, e.g. '/customer'"},
        }},
    ),
    ToolSpec(
        "scan_secrets",
        "Scan every file of the repository (any language, plus .env and key files) for "
        "hard-coded secrets: API keys, tokens, private keys and passwords. Values are masked.",
        {"type": "object", "properties": {}},
    ),
    ToolSpec(
        "run_tests",
        "Write a pytest test file into a sandbox copy of the repository and run it with "
        "coverage. Returns pass/fail per test, failure tracebacks and coverage of the target "
        "file. Call again with the corrected FULL file content to re-run after fixing.",
        {"type": "object", "properties": {
            "test_path": {"type": "string",
                          "description": "Where the test file goes, e.g. tests/test_db.py"},
            "test_code": {"type": "string", "description": "Complete content of the test file"},
            "target": {"type": "string",
                       "description": "Repo-relative path of the source file under test (for coverage)"},
        }, "required": ["test_path", "test_code"]},
    ),
    ToolSpec(
        "get_schema",
        "Get the repository's database schema (tables, columns, types, primary/foreign keys) "
        "extracted from CREATE TABLE statements, ORM models (SQLAlchemy, Django), Alembic "
        "migrations and SQL queries in the code, plus the detected SQL dialect.",
        {"type": "object", "properties": {
            "table_filter": {"type": "string", "description": "Only tables whose name contains this"},
        }},
    ),
    ToolSpec(
        "validate_sql",
        "Validate a SQL query against the repository schema: syntax in the detected dialect, "
        "every table/column must exist (with suggestions), and a dry run on an empty copy of "
        "the schema. Call after writing a query and again after each fix.",
        {"type": "object", "properties": {"sql": {"type": "string"}}, "required": ["sql"]},
    ),
]
TOOL_NAMES = ", ".join(t.name for t in TOOLS)

BASE_PROMPT = """You are RepoLens, an expert senior engineer helping a developer \
understand and improve the repository "{name}".

Repository overview:
- {file_count} indexed files; languages: {languages}
- Top-level layout:
{layout}

How to work:
0. The ONLY tools that exist are: {tool_names}. \
Never call any other tool (there is no code execution, browser or python tool).
1. ALWAYS ground your answer in the actual code. Use search_code / find_symbol / grep to locate \
code and read_file to read it before you make claims. Never invent files, functions or behaviour.
2. Be efficient: prefer a few targeted tool calls; read only the line ranges you need.
3. Cite code you rely on as inline code in the form `path/to/file.ext:START-END` \
(e.g. `app/auth.py:12-40`) in your prose, including right before each code block you quote. \
The UI turns these into clickable links. Use a plain ASCII hyphen in line ranges.
4. Answer in GitHub-flavoured Markdown. Use fenced code blocks with a language tag for code. \
Never put code blocks or multi-line code inside table cells. Always use the FULL file path exactly \
as the tools show it, never a shortened one.
5. If the repository does not contain the answer, say so plainly.
6. For questions about users, roles or permissions (who can do what): find where access is \
decided (security config, middleware, decorators, route guards), read it, then call \
list_routes and match EVERY rule to all the routes it covers. One rule often covers routes in \
several files (e.g. a role allowed on `/customer/**` owns the handlers of a \
CustomerViewController too), so never judge by file names alone. Also read where accounts are \
created (registration/sign-up code) to see which roles can exist. Describe what each role can do from the \
handlers you read; never add capabilities you did not see in the code. Also say who does NOT \
have an account or role if the code shows it (e.g. records managed by staff, not self-registered).
"""

# Tests mode for a project without Python code: only pytest can be run.
TESTS_NOT_RUN = """
Task mode: UNIT TESTS. They can NOT be run here, so never call run_tests and never say that they passed.
1. Read the target code (read_file). Check existing tests and the build file (pom.xml, build.gradle, \
package.json, go.mod, ...) for the test framework.
2. Write ONE complete test file in the project's MAIN programming language, never in Python. Use the framework \
you found, else the usual one (Java: JUnit 5 with Mockito, JavaScript/TypeScript: Jest, C#: xUnit, Go: testing, \
C++: GoogleTest). Cover normal cases, edge cases and error paths. Only test functions and classes you have SEEN \
in the code; never invent APIs. Mock databases and network.
3. Final answer: the path where the file belongs, the complete file in ONE code block, the command that runs it, \
and dependencies the build file does not have yet. Say that the tests have not been run."""

MODE_PROMPTS = {
    "ask": "",
    "explain": """
Task mode: EXPLAIN CODE. Locate the requested function/class/module and explain it:
- Purpose in one or two sentences, then a step-by-step walkthrough of the logic.
- Inputs, outputs, side effects, exceptions raised.
- Who calls it (use grep) and what it depends on.
- Time/space complexity where relevant, and non-obvious edge cases.""",
    "bugs": """
Task mode: BUG, SECURITY & OPTIMIZATION REVIEW (works the same for every language).
1. If the user named a file or folder, review that. Otherwise use list_files and pick the 3-5 most \
important files (entry points, controllers/handlers, services, database and authentication code).
2. Call scan_secrets once to check for hard-coded keys and passwords.
3. READ the code (read_file) before claiming anything. Look for: logic errors, crashes (null/None, \
index, type errors), unhandled errors, injection (SQL, command), missing validation or \
authorization, path traversal, unsafe deserialization, resource leaks, race conditions, and \
performance problems in hot paths. Never claim something is missing without having read the code \
where it would be.
Quote the line(s) with the problem, copied EXACTLY from the file. If you did not open the file or \
cannot quote the line, do not report the issue: a short list of real problems is better than a long \
one with guesses. Judge the code as it is today: "this could become a problem if someone changes it" \
is not an issue (for example, an f-string in SQL that only inserts names fixed in the code). Sample keys in test files and normal, intended behaviour are not issues.
Report confirmed issues ordered by severity (Critical/High/Medium/Low), each under its own \
### heading (not in a table). For each: location citation, what is wrong, a concrete failure \
scenario, and a suggested fix as a code block. Only cite line numbers you actually read. Do not \
pad the list. Every issue you report is saved to the Findings tab, so only report real problems.
Only say you reviewed files you actually read with read_file in this conversation; never claim a \
"thorough" or "systematic" review of files you did not open. If you found nothing, say which files \
you checked. Do not write or run tests in this mode.""",
    "docs": """
Task mode: DOCUMENTATION. Read the requested code and produce documentation: docstrings / \
JSDoc in the repository's existing style for each public function and class, plus a Markdown \
overview (purpose, usage example, parameters, return values). For a whole-repo request, write a \
README with overview, architecture, setup, and usage, based only on what is in the code.""",
    "tests": """
Task mode: UNIT TESTS THAT ACTUALLY RUN (Python/pytest).
1. Read the target code (read_file) and check for existing tests/conftest.py to match conventions \
and import style. Imports must work from the repository root (src/ is also on the path).
2. Write ONE complete pytest file covering normal cases, edge cases and error paths. Only test \
functions and classes you have SEEN in the code; never invent APIs. Mock external \
I/O (network, real databases, subprocess, time) with unittest.mock or pytest fixtures (tmp_path, \
monkeypatch). If a third-party module is missing, mock it rather than skipping the test.
3. Call run_tests with the full file, a test_path like tests/test_<module>.py and target = the \
source file under test.
4. If tests fail, decide for each failure whether the TEST is wrong (fix it) or the CODE has a \
bug. Never weaken an assertion just to make a correct test pass. Re-run with the full corrected \
file. At most 3 runs.
5. Final answer: the result (X passed / Y failed, coverage %), any REAL bugs found in the code \
(with citation, failing test name and suggested fix), and which lines are still untested. The UI \
already shows the final test file, so do NOT paste it again.
If run_tests reports that execution is disabled, write the test file in a code block instead and \
tell the user to enable test execution in the Tests banner to verify it.""",
    "sql": """
Task mode: SQL GENERATION VALIDATED AGAINST THE REAL SCHEMA.
1. Call get_schema first. Use ONLY tables and columns it lists, in the detected dialect.
2. Write the query. Prefer explicit JOINs, qualify columns with table aliases, avoid SELECT *.
3. Call validate_sql with the query. If it is INVALID, fix every listed problem (use the \
suggestions) and validate again. At most 3 validations.
4. Final answer: the final query in a ```sql block, a short explanation of how it works, the \
tables/columns used, and any assumptions (e.g. about inferred tables or business rules). \
If get_schema finds no schema, say so, ask the user for their table structure or state the \
assumed schema clearly, and still validate the syntax.
For UPDATE/DELETE, always include a WHERE clause unless the user explicitly wants every row.""",
}


class RepoTools:
    def __init__(self, repo_id: str, store: RepoStore, indexes: IndexManager,
                 provider: LLMProvider, analysis: AnalysisManager | None = None,
                 runner: TestRunner | None = None, schemas: SchemaManager | None = None):
        self.repo_id = repo_id
        self.store = store
        self.indexes = indexes
        self.provider = provider
        self.analysis = analysis
        self.runner = runner
        self.schemas = schemas
        self.events: list[dict] = []  # structured results for the UI (e.g. test runs)
        self.read_ranges: dict[str, list[tuple[int, int]]] = {}  # what was really read
        self._routes = None  # list_routes result, computed on first use

    def reviewed_summary(self) -> str:
        """Which files/lines were actually read, from the tool calls (not the model's claims)."""
        if not self.read_ranges:
            return ""
        parts = []
        for path, ranges in self.read_ranges.items():
            merged: list[list[int]] = []
            for s, e in sorted(ranges):
                if merged and s <= merged[-1][1] + 1:
                    merged[-1][1] = max(merged[-1][1], e)
                else:
                    merged.append([s, e])
            spans = ", ".join(f"{s}-{e}" for s, e in merged)
            try:
                total = f" of {len(self.store.read_text(self.repo_id, path).splitlines())}"
            except Exception:
                total = ""
            parts.append(f"`{path}` (lines {spans}{total})")
        return "; ".join(parts)

    def tool_get_schema(self, table_filter: str = "") -> str:
        if self.schemas is None:
            return "Error: schema extraction is not available."
        return schema_for_agent(self.schemas.get(self.repo_id), table_filter)

    def tool_validate_sql(self, sql: str) -> str:
        if self.schemas is None:
            return "Error: SQL validation is not available."
        try:
            result = validate_sql(sql, self.schemas.get(self.repo_id))
        except Exception as e:  # parser edge cases must not crash the conversation
            return f"Error: could not validate this SQL ({type(e).__name__}: {str(e)[:200]})."
        self.events.append({"type": "sql_check", "check": result})
        return validation_for_agent(result)

    def tool_run_tests(self, test_path: str, test_code: str, target: str | None = None) -> str:
        if self.runner is None:
            return "Error: test runner is not available."
        try:
            result = self.runner.run(self.repo_id, test_path, test_code, target)
        except ExecutionDisabled as e:
            return f"Execution disabled: {e}"
        except RuntimeError as e:  # environment setup (venv / pip) failed
            return f"Error: the test environment could not be prepared: {e}"
        self.events.append({"type": "test_run", "run": result})
        return format_tests_for_agent(result)

    def tool_list_routes(self, path_filter: str = "") -> str:
        if self._routes is None:
            self._routes = find_routes(self.store, self.repo_id)
        return routes_for_agent(self._routes, path_filter)

    def tool_scan_secrets(self) -> str:
        return secrets_for_agent(scan_secrets(self.store, self.repo_id))

    # Argument names models commonly use instead of ours.
    ARG_ALIASES = {
        "line_start": "start_line", "line_end": "end_line", "start": "start_line",
        "end": "end_line", "from_line": "start_line", "to_line": "end_line",
        "file": "path", "file_path": "path", "filename": "path", "k": "top_k",
        "limit": "top_k", "glob": "file_glob", "include": "file_glob", "regex": "pattern",
        "symbol": "name", "dir": "directory", "path_prefix": "directory",
        "filter": "path_filter", "prefix": "path_filter", "url": "path_filter",
    }

    def execute(self, name: str, args: dict) -> str:
        handler = getattr(self, f"tool_{name}", None)
        if handler is None:
            return f"Error: unknown tool '{name}'. Available: {', '.join(t.name for t in TOOLS)}"
        params = inspect.signature(handler).parameters
        clean = {}
        for key, value in args.items():
            key = key if key in params else self.ARG_ALIASES.get(key, key)
            if key in params and value is not None:
                clean[key] = value
        args = clean
        try:
            out = handler(**args)
        except TypeError as e:
            return f"Error: bad arguments for {name}: {e}"
        except (RepoError, re.error, ValueError) as e:
            return f"Error: {e}"
        limit = settings.max_tool_output_chars
        if len(out) > limit:
            out = out[:limit] + "\n... [output truncated]"
        return out

    def tool_search_code(self, query: str, top_k: int = 6) -> str:
        top_k = max(1, min(int(top_k), 15))
        results = self.indexes.search(self.repo_id, query, self.provider, k=top_k)
        if not results:
            return "No results."
        blocks = []
        for c in results:
            label = f" [{c.kind}: {c.symbol}]" if c.symbol else f" [{c.kind}]"
            snippet = "\n".join(c.text.splitlines()[:25])
            blocks.append(f"### {c.path}:{c.start_line}-{c.end_line}{label}\n{snippet}")
        return "\n\n".join(blocks)

    def tool_read_file(self, path: str, start_line: int = 1, end_line: int | None = None) -> str:
        lines = self.store.read_text(self.repo_id, path).splitlines()
        start = max(1, int(start_line))
        end = min(len(lines), int(end_line) if end_line else start + MAX_READ_LINES - 1)
        end = min(end, start + MAX_READ_LINES - 1)
        body = "\n".join(f"{i:>5} | {lines[i - 1]}" for i in range(start, end + 1))
        more = f"\n... ({len(lines)} lines total)" if end < len(lines) else ""
        if end >= start:
            key = path.replace("\\", "/").lstrip("/")
            self.read_ranges.setdefault(key, []).append((start, end))
        return f"{path} (lines {start}-{end} of {len(lines)})\n{body}{more}"

    def tool_grep(self, pattern: str, file_glob: str | None = None) -> str:
        regex = re.compile(pattern, re.IGNORECASE)
        hits: list[str] = []
        for rel, full in self.store.iter_source_files(self.repo_id):
            if file_glob and not (fnmatch.fnmatch(rel, file_glob)
                                  or fnmatch.fnmatch(rel.rsplit("/", 1)[-1], file_glob)):
                continue
            try:
                text = full.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for n, line in enumerate(text.splitlines(), 1):
                if regex.search(line):
                    hits.append(f"{rel}:{n}: {line.strip()[:200]}")
                    if len(hits) >= 80:
                        return "\n".join(hits) + "\n... (more matches, narrow the pattern)"
        return "\n".join(hits) or "No matches."

    def tool_find_symbol(self, name: str) -> str:
        index = self.indexes.get(self.repo_id)
        key = name.strip().lower()
        found = index.symbols.get(key) or index.symbols.get(key.split(".")[-1], [])
        if not found:  # fuzzy fallback
            found = [c for k, cs in index.symbols.items() if key in k for c in cs][:10]
        if not found:
            return f"No definition found for '{name}'. Try grep or search_code."
        return "\n".join(
            f"{c.kind} {c.symbol} -> {c.path}:{c.start_line}-{c.end_line}" for c in found[:15]
        )

    def tool_list_files(self, directory: str = "") -> str:
        prefix = directory.strip("/\\").replace("\\", "/")
        files = [f for f in self.store.file_tree(self.repo_id)
                 if not prefix or f == prefix or f.startswith(prefix + "/")]
        if len(files) > 300:
            return "\n".join(files[:300]) + f"\n... ({len(files)} files total, narrow the directory)"
        return "\n".join(files) or "No files."


def _layout(files: list[str]) -> str:
    top: dict[str, int] = {}
    for f in files:
        head = f.split("/", 1)[0] + ("/" if "/" in f else "")
        top[head] = top.get(head, 0) + 1
    items = sorted(top.items(), key=lambda kv: (not kv[0].endswith("/"), kv[0]))[:30]
    return "\n".join(f"  {k} ({v} files)" if k.endswith("/") else f"  {k}" for k, v in items)


def build_system_prompt(meta: dict, files: list[str], mode: str) -> str:
    langs = ", ".join(f"{k} ({v})" for k, v in list(meta.get("languages", {}).items())[:8])
    prompt = BASE_PROMPT.format(
        name=meta["name"], file_count=meta.get("file_count", len(files)),
        languages=langs or "unknown", layout=_layout(files), tool_names=TOOL_NAMES,
    )
    if mode == "tests" and not can_run_tests(meta):
        return prompt + TESTS_NOT_RUN
    return prompt + MODE_PROMPTS.get(mode, "")


def run_chat(
    meta: dict, history: list[Message], mode: str,
    store: RepoStore, indexes: IndexManager, provider: LLMProvider,
    analysis: AnalysisManager | None = None,
    runner: TestRunner | None = None,
    schemas: SchemaManager | None = None,
) -> Iterator[dict]:
    """Answer one chat message. The steps run as a LangGraph workflow (agent_graph.py):
    investigate (the tool-using agent) -> polish the answer -> mode-specific checks."""
    tools = RepoTools(meta["id"], store, indexes, provider, analysis, runner, schemas)
    system = build_system_prompt(meta, store.file_tree(meta["id"]), mode)
    question = next((m.content for m in reversed(history) if m.role == "user"), "")
    if mode in ("ask", "explain") and ACCESS_QUESTION.search(question or ""):
        overview = access_overview(store, meta["id"])
        if overview:
            system += "\n\n" + overview
    else:
        note = role_note(store, meta["id"])  # one line: which login roles really exist
        if note:
            system += "\n\n" + note
    if mode in ("ask", "explain") and is_overview_question(history, meta["name"]):
        system += "\n\n" + project_facts(store, meta["id"])
    validated: dict[str, dict] = {}  # normalised SQL -> result, for queries the agent validated

    if mode == "bugs" and analysis is not None:
        # A general "find the bugs": RepoLens goes through the code itself, part by part (review.py).
        # Questions about one bug are for the agent below.
        request = review_request(history, store.file_tree(meta["id"]))
        if request and plan(store, meta["id"], *request)[0].files:
            files, scope, fresh = request
            yield from run_review(store, meta["id"], files, scope, provider, lambda answer, items: extract_ai_findings(
                answer, provider, analysis, meta["id"], items), fresh)
            return

    def investigate() -> Iterator[dict]:
        for event in provider.run_agent(system, history, TOOLS, tools.execute, settings.max_agent_steps):
            yield event
            for ev in tools.events:
                if ev["type"] == "sql_check":
                    validated[_norm_sql(ev["check"]["sql"])] = ev["check"]
            # Tools run inside the provider loop; forward their structured results right after.
            while tools.events:
                yield tools.events.pop(0)

    def polish(answer: str) -> str:
        answer = hoist_fence_citations(strip_leaked_tool_calls(unbracket_citations(answer)))
        answer = resolve_citation_paths(linkify_citations(answer), store.file_tree(meta["id"]))
        if mode in ("ask", "explain", "sql", "bugs"):  # Docs and Tests write new files
            try:
                claims = without_fixes(answer) if mode == "bugs" else answer
                answer = mark_unknown_names(answer, unknown_names(claims, store, meta["id"]))
            except Exception:  # an extra check must never cost the user the answer
                log.exception("Could not check the names in the answer")
        return answer

    def review_footer() -> str:
        # State what was really read, so a "thorough review" claim can't mislead.
        reviewed = tools.reviewed_summary()
        return (
            f"\n\n---\n*Reviewed in this answer: {reviewed}. Ask \"Find bugs in <file or folder>\" "
            "to review more of the code.*" if reviewed else
            "\n\n---\n*No files were read in full for this answer, so this is not a code review. "
            "Ask \"Find bugs in <file or folder>\" to review specific code.*")

    def check_sql(event: dict) -> Iterator[dict]:
        # Models sometimes skip validate_sql; never show unchecked SQL.
        if schemas is not None:
            yield from _ensure_sql_validated(event, validated, schemas, meta["id"])

    def check_review(answer: str) -> tuple[str, dict | None]:
        """Find bugs: check every claim before the user sees the answer."""
        if analysis is None:
            return answer + review_footer(), None
        outcome = extract_ai_findings(answer, provider, analysis, meta["id"])
        added = outcome["added"]
        if outcome["checked"] or outcome["failed"]:
            answer = mark_review(answer, outcome["checked"], outcome["failed"])
        answer += review_footer()
        if not (added or outcome["duplicates"] or outcome["rejected"]):
            return answer, None
        return answer, {"type": "findings_added", "count": len(added),
                "titles": [f["title"] for f in added][:10],
                "unconfirmed": sum(f["confidence"] == "unconfirmed" for f in added),
                "duplicates": outcome["duplicates"][:10],
                "rejected": outcome["rejected"][:10]}

    workflow = build_chat_workflow(mode, investigate, polish, check_sql, check_review)
    yield from stream_workflow(workflow)


EXTRACT_SYSTEM = "You convert a code review into structured JSON. Output only JSON, no prose."
EXTRACT_PROMPT = """List every distinct bug or security issue that the code review below reports \
as a real problem. Skip issues it dismissed as false positives, and skip suggestions that are \
only style or "could not check".

Return ONLY a JSON array (no markdown fence). Each item:
{{"severity": "critical|high|medium|low", "category": "security|bug|quality", \
"title": "the issue's title EXACTLY as the review writes it (copy it; drop only the severity \
label and any file path)", "path": "file path exactly as written in the review", \
"start_line": number or null, "end_line": number or null, \
"description": "1-2 sentences: what is wrong and why it matters"}}
Use the severity EXACTLY as the review states it for each issue (do not re-judge it). Include \
every issue the review reports, including low-severity ones.
If the review reports no problems, return [].

Code review:
<<<
{review}
>>>"""


VERIFY_SYSTEM = ("You are a careful senior engineer double-checking another reviewer's claims "
                 "against the actual source code. Output only JSON.")
VERIFY_PROMPT = """For each claimed issue below you get what the review says, facts counted by a \
program (always true), and the real code it is about. Try to DISPROVE each claim: first write in "trace" what the code really does, step by step, with the example from the review. Conditions are evaluated from left to right (in `not x or x["a"]` the second part never runs when x is None), an exception may be caught by a function that calls this one, and empty lists are often harmless. Then give one verdict:
- "confirmed": the problem is clearly visible in the code shown.
- "false": the code or the facts CONTRADICT the claim (for example, the thing said to be missing is \
present, the described behaviour cannot happen, the code it describes does not exist, something \
called unused is used, a list said to be null is created where it is declared, or a "leaked key" is an obvious sample value in a test), or it describes \
normal, intended behaviour that harms nobody. A problem that would only exist if somebody changed \
the code later is also "false": judge the code as it is today.
- "unclear": the claim may be true but what is shown is not enough to prove it (for example, a \
risk that depends on code elsewhere).
"... " between lines means code was left out: never conclude that something is missing or unused \
only because you can't see it. Be sceptical: the reviewer often guesses.
"proof": for "confirmed", copy ONE line exactly from the code shown that has the problem (for \
something missing: the line where it should have been). Otherwise "".
"reason": one short, simple sentence about this code.
Return ONLY a JSON array: [{{"id": "<id>", "trace": "at most 50 words", "verdict": "confirmed|false|unclear", "proof": "exact line", \
"reason": "short reason"}}]

{claims}"""
_SECRET_CLAIM = re.compile(r"\b(?:credentials?|secrets?|(?:api|access|private|aws|stripe)\W*keys?|keys?|tokens?|passwords?)\b", re.I)
VERIFY_BATCH_CHARS = 9000   # keeps each verification request well under the free-tier size limit


def _parse_json_array(raw: str) -> list:
    start, end = raw.find("["), raw.rfind("]")
    items = json.loads(raw[start : end + 1]) if start != -1 and end > start else []
    return items if isinstance(items, list) else []


def _claim_block(f: dict, store: RepoStore, repo_id: str, review: str, project: Elsewhere) -> tuple[str, str]:
    """(the request text for one claim, the code shown in it)"""
    source = store.read_text(repo_id, f["path"])
    said = claim_text(f["title"], review)[:1200]
    about = f"{f['message']}\n{said}"
    code, whole = code_for_claim(f["path"], source, f["line"], f["end_line"], about)
    flagged = "\n".join(source.splitlines()[f["line"] - 1 : f["end_line"]][:5])
    facts = "".join(f"- {x}\n" for x in facts_for_claim(source, about) + project.facts(f["path"], about, flagged))
    if f.get("in_tests"):
        facts += "- This is a test file: keys and passwords in it are normally made-up samples\n"
    return (f"### Claim id={f['id']} [{f['severity']}] {f['message']}\n"
            + (f"The review says:\n<<<\n{said}\n>>>\n" if said else "")
            + (f"Facts:\n{facts}" if facts else "")
            + f"File {f['path']} ({'the whole file' if whole else 'only the relevant parts'}):\n```\n{code}\n```"), code


def verify_ai_findings(findings: list[dict], provider: LLMProvider, store: RepoStore,
                       repo_id: str, review: str = "", strict: bool = False) -> tuple[list[dict], list[dict]]:
    """Check each finding against the actual code. Returns (kept, rejected):
    confirmed ones are kept as "verified", but only if the checker names a line that really is in
    the code; claims the code contradicts (like "X is missing" when X is right there) are
    rejected; the rest are kept as "unconfirmed" with the reason. What a program can disprove is
    not sent to the AI at all. `strict`: raise when the AI can't be reached."""
    project = Elsewhere(store, repo_id)
    kept: list[dict] = []
    rejected: list[dict] = []

    def reject(f: dict, reason: str) -> None:
        rejected.append({"id": f["id"], "title": f["title"], "reason": reason})
        log.info("Rejected AI finding %s (%s): %s", f["path"], f["title"], reason)

    blocks = []
    for f in findings:
        if known := _disproved(f, store, repo_id, review, project):
            reject(f, known)
        else:
            blocks.append((f, *_claim_block(f, store, repo_id, review, project)))
    batches, cur, size = [], [], 0
    for f, block, code in blocks:
        if cur and size + len(block) > VERIFY_BATCH_CHARS:
            batches.append(cur)
            cur, size = [], 0
        cur.append((f, block, code))
        size += len(block)
    if cur:
        batches.append(cur)

    for batch in batches:
        best = True
        try:
            raw, best = provider.complete_best(VERIFY_SYSTEM, VERIFY_PROMPT.format(claims="\n\n".join(b for _, b, _ in batch)))
            verdicts = {str(v.get("id")): v for v in _parse_json_array(raw) if isinstance(v, dict)}
        except Exception:
            if strict:
                raise
            log.exception("Verification request failed; keeping %d findings as unconfirmed", len(batch))
            verdicts = {}
        for f, _, code in batch:
            v = verdicts.get(f["id"]) or {}
            verdict = str(v.get("verdict") or "unclear").lower()
            reason = " ".join(str(v.get("reason") or "could not be checked automatically").split())[:300]
            if verdict == "confirmed" and not proof_in_code(v.get("proof"), code):
                verdict, reason = "unclear", "The check could not point to a line of code that proves it."
            if verdict == "confirmed" and f.get("in_tests") and _SECRET_CLAIM.search(f["title"]):
                verdict, reason = "unclear", "It is in a test file, where keys are normally made-up samples."
            if verdict == "unclear" and only_if_changed(reason):
                verdict = "false"   # the checker itself says that the code is safe as it is
            if verdict == "confirmed" and not best:
                verdict, reason = "unclear", f"Only a smaller AI model could check this, because the main one is at its limit. It said: {reason}"
            if verdict == "false":
                reject(f, reason)
            else:
                kept.append({**f, "confidence": "verified" if verdict == "confirmed" else "unconfirmed",
                             "verification": reason})
    # The same claim can't be wrong in one place and proven in another.
    wrong = {_claim_name(r["title"]): r["reason"] for r in rejected}
    for f in kept:
        if f["confidence"] == "verified" and _claim_name(f["title"]) in wrong:
            f.update(confidence="unconfirmed",
                     verification=f"The check was not sure. For the same claim elsewhere it said: {wrong[_claim_name(f['title'])]}"[:300])
    return kept, rejected


def _disproved(f: dict, store: RepoStore, repo_id: str, review: str, project: Elsewhere) -> str | None:
    """Why a claim is certainly wrong, worked out by a program."""
    if is_style_only(f["title"]):
        return "This is a matter of style, nothing goes wrong because of it."
    source = store.read_text(repo_id, f["path"])
    if f["path"].endswith(".py") and is_injection_claim(f"{f['title']} {f['message']}"):
        if safe := injection_impossible(source, f["line"], f["end_line"]):
            return safe
    flagged = "\n".join(source.splitlines()[f["line"] - 1 : f["end_line"]][:5])
    return (project.page_exists(f["message"], flagged) or project.password_is_hashed(f["message"], flagged)
            or why_wrong(f["path"], source, f["line"], f["end_line"], f["title"],
                         f"{f['message']} {claim_text(f['title'], review)}", project.files))


def _claim_name(title: str) -> str:
    return re.sub(r"\s*\([^()]*, line \d+\)$", "", title).strip().lower()


def extract_ai_findings(answer: str, provider: LLMProvider, analysis: AnalysisManager,
                        repo_id: str, items: list[dict] | None = None) -> dict:
    """Turn a Find-bugs answer into Findings-tab entries: extract -> check every issue against the
    real code (also ones saved earlier: the code or the check may have changed) -> save the new
    ones. "checked" holds the outcome per issue, for mark_review. `items`: the issues, when they are
    known already. Never raises."""
    result = {"added": [], "duplicates": [], "rejected": [], "checked": [], "failed": False}
    try:
        missed, provided = "", items is not None
        if items is None:
            raw = provider.complete(EXTRACT_SYSTEM, EXTRACT_PROMPT.format(review=answer[:12000]))
            items = [i for i in _parse_json_array(raw) if isinstance(i, dict)]
            missed = missed_issues(answer, [str(i.get("title") or "") for i in items])
        if missed:  # the list came back incomplete: ask again for just the missing ones
            raw = provider.complete(EXTRACT_SYSTEM, EXTRACT_PROMPT.format(review=missed[:12000]))
            listed = {i.get("title") for i in items}
            items += [i for i in _parse_json_array(raw) if isinstance(i, dict) and i.get("title") not in listed]
        prepared, duplicates, unplaced, saved = analysis.prepare_ai_findings(repo_id, items)
        result["duplicates"], result["rejected"] = duplicates, unplaced
        result["checked"] = [{**u, "state": "unproven"} for u in unplaced]
        again = {f["id"]: {**f, "title": title} for title, f in saved}  # titled as in this review
        kept, rejected = verify_ai_findings(prepared + list(again.values()), provider, analysis.store,
                                            repo_id, answer, strict=provided)
        result["checked"] += [{"title": f["title"], "reason": f["verification"],
                               "state": "proven" if f["confidence"] == "verified" else "unproven"} for f in kept]
        result["checked"] += [{"title": r["title"], "reason": r["reason"], "state": "wrong"} for r in rejected]
        result["added"] = analysis.save_ai_findings(repo_id, [f for f in kept if f["id"] not in again])
        result["rejected"] += [{"title": r["title"], "reason": r["reason"]} for r in rejected]
        # An AI check is not a reason to delete something saved: a saved claim that now looks wrong
        # stays in Findings, marked unconfirmed with the reason.
        analysis.update_confidence(repo_id, {
            **{f["id"]: (f["confidence"], f["verification"]) for f in kept if f["id"] in again},
            **{r["id"]: ("unconfirmed", f"Looks wrong: {r['reason']}") for r in rejected if r["id"] in again}})
    except Exception as e:
        log.exception("Could not check the review against the code")
        result["failed"], result["daily_limit"] = True, is_daily_limit(e)
    return result


_SQL_BLOCK = re.compile(r"```sql[^\n]*\n(.*?)```", re.S | re.I)


def _norm_sql(sql: str) -> str:
    """Formatting-insensitive form, so a re-indented copy of a validated query matches."""
    try:
        import sqlglot

        return ";".join(e.sql() for e in sqlglot.parse(sql) if e).lower()
    except Exception:
        return re.sub(r"\s+", " ", sql).strip().rstrip(";").strip().lower()


def _ensure_sql_validated(event: dict, validated: dict[str, dict], schemas: SchemaManager, repo_id: str):
    """Make sure the answer's final SQL block was validated; flag it in the text if it failed."""
    blocks = _SQL_BLOCK.findall(event["content"])
    if not blocks:
        return
    result = validated.get(_norm_sql(blocks[-1]))
    if result is None:  # the agent skipped validate_sql for this query: check it now
        try:
            result = validate_sql(blocks[-1], schemas.get(repo_id))
        except Exception:
            return
        yield {"type": "sql_check", "check": result}
    if not result["valid"]:
        problems = "\n".join(f"> - {e['message']}" for e in result["errors"])
        event["content"] += ("\n\n> ⚠️ **This query does not pass validation against the "
                             f"repository schema:**\n{problems}")


_HYPHENS = str.maketrans({"‐": "-", "‑": "-", "‒": "-", "–": "-"})
_PATH = r"(?:[\w.-]+/)*[\w-][\w.-]*\.[A-Za-z]\w{0,5}"
# "src/app.py (lines 10-20)", "src/app.py, line 10", "src/app.py lines 10 to 20"
_PROSE_CITE = re.compile(
    rf"(?<![`\w/])({_PATH}),?\s*\(?\s*lines?\s+(\d+)(?:\s*(?:-|to)\s*(\d+))?\s*\)?"
)
# bare "src/app.py:10-20" that is not already inline code
_BARE_CITE = re.compile(rf"(?<![`\w/.])({_PATH}):(\d+)(?:-(\d+))?(?![`\w])")


_INLINE_CITE = re.compile(rf"`({_PATH}):(\d+(?:-\d+)?)`")

# gpt-oss "harmony" control tokens: when one shows up in the text, the model tried to call a
# tool but the call leaked into its answer (e.g. "grep to=assistant<|channel|>commentary ...").
_HARMONY = re.compile(r"<\|(?:channel|message|call|constrain|start|end|return)\|>")
# A code fence whose first line is only a citation, optionally as a comment:
#   ```python\nshop/api.py:12-16\n...   or   ```java\n// src/App.java:10-20\n...
_FENCE_CITE = re.compile(
    rf"^(?P<fence>[ \t]*```[^\n]*\n)[ \t]*(?:(?://|#|--|/\*|<!--)[ \t]*)?(?:File:[ \t]*)?"
    rf"(?P<path>{_PATH}):(?P<start>\d+)(?:[-–](?P<end>\d+))?[ \t]*(?:\*/|-->)?[ \t]*\n",
    re.M,
)


def strip_leaked_tool_calls(text: str) -> str:
    """Cut a leaked tool call (and everything after it) off the end of an answer."""
    m = _HARMONY.search(text)
    if not m:
        return text
    log.warning("Removed a leaked tool call from the answer: %r", text[m.start() - 60 : m.start() + 60])
    cut = text.rfind("\n", 0, m.start()) + 1  # start of the line holding the token
    text = text[:cut].rstrip()
    if text.count("```") % 2:  # the leak happened inside a code block
        last = text.rfind("```")
        if re.fullmatch(r"\w*\s*", text[last + 3 :]):
            text = text[:last].rstrip()   # the block was opened only for the leaked call: drop it
        else:
            text += "\n```"               # real code before the leak: close the block
    return text


_LENTICULAR = re.compile(r"\s?【\s*`?([^】`\n]+?)`?\s*】")


def unbracket_citations(text: str) -> str:
    """Some models (gpt-oss) wrap citations in 【...】: make them ordinary inline code
    (` (path:12-20)`), which the UI turns into links."""
    return _LENTICULAR.sub(lambda m: f" (`{m.group(1).strip()}`)", text)


def hoist_fence_citations(text: str) -> str:
    """Move a citation written as the first line *inside* a code block to just before it,
    where the UI can make it clickable (and it is not mistaken for code)."""

    def move(m: re.Match) -> str:
        cite = f"`{m['path']}:{m['start']}" + (f"-{m['end']}`" if m["end"] else "`")
        before = text[max(0, m.start() - 300) : m.start()]
        if cite in before or f"{m['path']}:{m['start']}" in before[-120:]:
            return _MOVED + m["fence"]  # already cited right above: just drop the duplicate line
        return f"{cite}\n\n{_MOVED}{m['fence']}"

    text = _FENCE_CITE.sub(move, text)
    # A block that only held the citation is now empty: drop it rather than show a blank box.
    text = _EMPTIED_FENCE.sub("", text)
    return text.replace(_MOVED, "")


_MOVED = "\x00"  # marks fences whose citation line was moved out
_EMPTIED_FENCE = re.compile(_MOVED + r"[^\n]*\n(?:[ \t]*\n)*[ \t]*```[ \t]*(?:\n|$)")


def resolve_citation_paths(text: str, files: list[str]) -> str:
    """Fix citations whose path the model shortened (e.g. `src/main/App.java:10` when the file
    is `backend/app/src/main/App.java`): if exactly one repo file ends with it, use that path."""
    known = set(files)

    def fix(m: re.Match) -> str:
        path = m.group(1)
        if path in known:
            return m.group(0)
        matches = [f for f in files if f.endswith("/" + path.lstrip("./"))]
        return f"`{matches[0]}:{m.group(2)}`" if len(matches) == 1 else m.group(0)

    parts = re.split(r"(```.*?```)", text, flags=re.S)
    for i in range(0, len(parts), 2):  # outside fenced code blocks
        parts[i] = _INLINE_CITE.sub(fix, parts[i])
    return "".join(parts)


def linkify_citations(text: str) -> str:
    """Rewrite file/line references into `path:start-end` inline code (clickable in the UI).

    Models do not always follow the citation format, so normalise common variants.
    Fenced code blocks and existing inline code are left untouched.
    """
    def fmt(m: re.Match) -> str:
        path, start, end = m.group(1), m.group(2), m.group(3)
        return f"`{path}:{start}-{end}`" if end else f"`{path}:{start}`"

    text = text.translate(_HYPHENS)
    parts = re.split(r"(```.*?```|`[^`\n]*`)", text, flags=re.S)
    for i in range(0, len(parts), 2):  # even indexes are outside code
        parts[i] = _BARE_CITE.sub(fmt, _PROSE_CITE.sub(fmt, parts[i]))
    return "".join(parts)
