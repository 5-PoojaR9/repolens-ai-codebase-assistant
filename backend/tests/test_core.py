"""Offline tests: chunking, hybrid index and agent tools (fake LLM, no API key needed)."""
import hashlib
import io
import zipfile

import pytest

from app.services import repo_store as rs
from app.services.agent import RepoTools
from app.services.chunker import chunk_file
from app.services.indexer import IndexManager, tokenize
from app.services.llm import LLMProvider, normalize

PY_SRC = '''import os

CONSTANT = 3


def add(a, b):
    """Add numbers."""
    return a + b


class UserService:
    """Manages users."""

    table = "users"

    def create_user(self, name):
        return {"name": name}

    @staticmethod
    def delete_user(user_id):
        os.remove(user_id)
'''

JS_SRC = '''import x from "y";

export function fetchUser(id) {
  return fetch(`/api/users/${id}`);
}

const formatName = (u) => `${u.first} ${u.last}`;

class Cart {
  addItem(item) {
    this.items.push(item);
  }
}
'''


class FakeProvider(LLMProvider):
    """Deterministic bag-of-words embedding so tests run offline."""

    def embed(self, texts, task):
        out = []
        for t in texts:
            vec = [0.0] * 64
            for tok in tokenize(t):
                vec[int(hashlib.md5(tok.encode()).hexdigest(), 16) % 64] += 1
            out.append(normalize(vec))
        return out

    def run_agent(self, *a, **k):
        raise NotImplementedError


def test_python_chunking_uses_ast():
    chunks = chunk_file("svc.py", PY_SRC, "python")
    by_symbol = {c.symbol: c for c in chunks}
    assert by_symbol["add"].kind == "function"
    assert (by_symbol["add"].start_line, by_symbol["add"].end_line) == (6, 8)
    assert by_symbol["UserService"].kind == "class"
    assert by_symbol["UserService.create_user"].kind == "method"
    # decorator is included in the method chunk
    assert by_symbol["UserService.delete_user"].text.lstrip().startswith("@staticmethod")
    assert any(c.kind == "module" and "import os" in c.text for c in chunks)


def test_javascript_chunking_uses_treesitter():
    chunks = chunk_file("app.js", JS_SRC, "javascript")
    symbols = {c.symbol for c in chunks}
    if not {"fetchUser", "formatName"} <= symbols:
        pytest.skip("tree-sitter grammar not available; window fallback used")
    assert "Cart.addItem" in symbols


def test_large_function_is_windowed():
    body = "\n".join(f"    x{i} = {i}" for i in range(300))
    chunks = chunk_file("big.py", f"def big():\n{body}\n", "python")
    parts = [c for c in chunks if c.symbol and c.symbol.startswith("big")]
    assert len(parts) >= 3 and all(c.end_line - c.start_line < 120 for c in parts)


def test_tokenize_splits_identifiers():
    toks = tokenize("getUserName create_user")
    assert {"getusername", "get", "user", "name", "create_user", "create"} <= set(toks)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    store = rs.RepoStore(tmp_path)
    monkeypatch.setattr(rs.settings, "data_dir", tmp_path)
    meta = store.create("demo", "zip", "demo.zip")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("demo-main/svc.py", PY_SRC)
        zf.writestr("demo-main/web/app.js", JS_SRC)
        zf.writestr("demo-main/node_modules/junk.js", "ignored()")
        zf.writestr("demo-main/README.md", "# Demo\n\nA demo project.\n")
    zpath = tmp_path / "demo.zip"
    zpath.write_bytes(buf.getvalue())
    store.extract_zip(meta["id"], zpath)

    indexes = IndexManager(store)
    stats = indexes.build(meta["id"], FakeProvider(), lambda p, m: None)
    return store, indexes, meta["id"], stats


def test_zip_extraction_flattens_and_ignores(repo):
    store, _, repo_id, stats = repo
    files = store.file_tree(repo_id)
    assert sorted(files) == ["README.md", "svc.py", "web/app.js"]
    assert stats["file_count"] == 3


def test_zip_slip_rejected(tmp_path):
    store = rs.RepoStore(tmp_path)
    meta = store.create("evil", "zip", "evil.zip")
    zpath = tmp_path / "evil.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("../../escape.txt", "x")
    with pytest.raises(rs.RepoError):
        store.extract_zip(meta["id"], zpath)


def test_path_traversal_rejected(repo):
    store, _, repo_id, _ = repo
    with pytest.raises(rs.RepoError):
        store.read_text(repo_id, "../../meta.json")


def test_hybrid_search_finds_symbol(repo):
    _, indexes, repo_id, _ = repo
    results = indexes.search(repo_id, "create_user", FakeProvider(), k=3)
    assert results[0].symbol == "UserService.create_user"


def test_agent_tools(repo):
    store, indexes, repo_id, _ = repo
    tools = RepoTools(repo_id, store, indexes, FakeProvider())
    assert "svc.py:16-17" in tools.execute("find_symbol", {"name": "create_user"})
    assert "svc.py:21" in tools.execute("grep", {"pattern": r"os\.remove"})
    read = tools.execute("read_file", {"path": "svc.py", "start_line": 6, "end_line": 8})
    assert "def add(a, b)" in read and "    6 |" in read
    assert "web/app.js" in tools.execute("list_files", {"directory": "web"})
    assert tools.execute("read_file", {"path": "../secret"}).startswith("Error")
    assert tools.execute("nope", {}).startswith("Error")
    # models often use slightly different argument names; unknown extras are ignored
    aliased = tools.execute("read_file", {"file_path": "svc.py", "line_start": 6, "line_end": 8, "x": 1})
    assert "def add(a, b)" in aliased


def test_gemini_embed_batches_respect_token_budget(monkeypatch):
    from app.services import llm

    monkeypatch.setattr(llm.settings, "embed_tokens_per_minute", 25_000)
    p = llm.GeminiEmbedder.__new__(llm.GeminiEmbedder)  # no API client needed
    texts = ["x" * 6000] * 50  # ~2000 tokens each
    batches = p._batches(texts)
    assert sum(len(b) for b in batches) == 50
    assert all(sum(p._estimate_tokens(t) for t in b) <= 25_000 // 3 for b in batches)


def _chunks(content=None, tool_calls=()):
    """Yield OpenAI-style streaming chunks: text split into pieces, tool-call args split too."""
    from types import SimpleNamespace as NS

    def chunk(**delta):
        return NS(choices=[NS(delta=NS(content=delta.get("content"), tool_calls=delta.get("tool_calls")))])

    if content:
        for i in range(0, len(content), 7):
            yield chunk(content=content[i:i + 7])
    for idx, (cid, name, args) in enumerate(tool_calls):
        yield chunk(tool_calls=[NS(index=idx, id=cid, function=NS(name=name, arguments=args[:5]))])
        yield chunk(tool_calls=[NS(index=idx, id=None, function=NS(name=None, arguments=args[5:]))])


class _FakeCompletions:
    """Scripted streaming responses: thinking text + a tool call, then a final answer."""

    def __init__(self):
        self.calls = []

    def create(self, **kwargs):
        assert kwargs.get("stream") is True
        self.calls.append(kwargs)
        if len(self.calls) == 1:
            return _chunks("Let me look.", [("c1", "find_symbol", '{"name": "add"}')])
        return _chunks("`svc.py:6-8` adds two numbers.")


def test_openai_compatible_agent_loop(monkeypatch):
    from types import SimpleNamespace as NS

    from app.services import llm

    monkeypatch.setattr(llm.settings, "groq_api_key", "test-key")
    chat = llm.OpenAICompatibleChat("groq", llm.CHAT_PRESETS["groq"])
    fake = _FakeCompletions()
    chat.client = NS(chat=NS(completions=fake))

    executed = []
    events = list(chat.run_agent(
        "sys", [llm.Message("user", "what does add do?")], [],
        lambda name, args: executed.append((name, args)) or "function add -> svc.py:6-8", 5,
    ))
    assert executed == [("find_symbol", {"name": "add"})]  # args reassembled from stream pieces
    kinds = [e["type"] for e in events if e["type"] != "token"]
    # text streamed before the tool call is discarded with a reset; the answer is streamed
    assert kinds == ["reset", "tool_call", "tool_result", "answer"]
    streamed = "".join(e["text"] for e in events[events.index(next(e for e in events if e["type"] == "tool_result")):]
                       if e["type"] == "token")
    assert streamed == events[-1]["content"] == "`svc.py:6-8` adds two numbers."
    # second request must carry the assistant tool call and the tool result
    roles = [m["role"] for m in fake.calls[1]["messages"]]
    assert roles == ["system", "user", "assistant", "tool"]


class _AlwaysCallsTools:
    """A stubborn model: calls a tool every turn, even when told to stop (like gpt-oss did)."""

    def __init__(self):
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if "tools" in kwargs:
            return _chunks(None, [(f"c{len(self.calls)}", "list_files", '{"directory": ""}')])
        return _chunks("Final answer from what I found.")  # no tools offered: it can only answer


def test_final_answer_request_has_no_tools(monkeypatch):
    from types import SimpleNamespace as NS

    from app.services import llm

    monkeypatch.setattr(llm.settings, "groq_api_key", "test-key")
    chat = llm.OpenAICompatibleChat("groq", llm.CHAT_PRESETS["groq"])
    fake = _AlwaysCallsTools()
    chat.client = NS(chat=NS(completions=fake))
    tool = llm.ToolSpec("list_files", "List files", {"type": "object", "properties": {}})
    events = list(chat.run_agent("sys", [llm.Message("user", "find bugs")], [tool],
                                 lambda n, a: "a.java\nb.java", max_steps=4))
    assert events[-1] == {"type": "answer", "content": "Final answer from what I found."}
    final = fake.calls[-1]
    assert "tools" not in final and "tool_choice" not in final
    # the final request replays the investigation as plain text (no tool roles left)
    assert all(m["role"] in ("system", "user", "assistant") and "tool_calls" not in m
               for m in final["messages"])
    assert any("[Result of list_files]" in m["content"] for m in final["messages"])
    # the model was warned two steps before the budget ran out
    assert any("only 2 tool calls remain" in m.get("content", "") for m in fake.calls[2]["messages"])


class _BreaksAfterFirstStep:
    """Reproduces the VSM 1 / click failures: after one good step, every request that offers
    tools fails with Groq's "Failed to parse tool call arguments as JSON"."""

    def __init__(self):
        self.calls = []

    def create(self, **kwargs):
        import httpx
        from openai import APIError

        self.calls.append(kwargs)
        if "tools" not in kwargs:
            return _chunks("Answer based on the files I read.")
        if len(self.calls) == 1:
            return _chunks(None, [("c1", "list_files", '{"directory": ""}')])
        raise APIError("Failed to parse tool call arguments as JSON", httpx.Request("POST", "http://x"), body=None)


def test_broken_tool_calls_still_give_an_answer(monkeypatch):
    import time as _time
    from types import SimpleNamespace as NS

    from app.services import llm

    monkeypatch.setattr(llm.settings, "groq_api_key", "test-key")
    chat = llm.OpenAICompatibleChat("groq", llm.CHAT_PRESETS["groq"])
    fake = _BreaksAfterFirstStep()
    chat.client = NS(chat=NS(completions=fake))
    tool = llm.ToolSpec("list_files", "List files", {"type": "object", "properties": {}})
    started = _time.time()
    events = list(chat.run_agent("sys", [llm.Message("user", "find bugs")], [tool],
                                 lambda n, a: "Main.java", max_steps=12))
    assert events[-1] == {"type": "answer", "content": "Answer based on the files I read."}
    assert "tools" not in fake.calls[-1]
    assert _time.time() - started < 10  # gives up quickly instead of waiting minutes


DAILY_429 = ("Error code: 429 - Rate limit reached for model `qwen/qwen3.8-27b` in organization `org_01abc` "
             "service tier `on_demand` on tokens per day (TPD): Limit 200000, Used 198720, Requested 1781. "
             "Please try again in 3m36.432s.")


def test_daily_limit_is_recognised_and_explained():
    from app.services.llm import describe_error, is_daily_limit, retry_after_seconds

    class E(Exception):
        status_code = 429

    e = E(DAILY_429)
    assert is_daily_limit(e)
    assert abs(retry_after_seconds(e) - 216.432) < 0.01
    msg = describe_error(e)
    assert "free Groq limit is used up" in msg and "about 4 minutes" in msg and "org_" not in msg
    assert retry_after_seconds(Exception("try again in 1h2m3s")) == 3723


def test_daily_limit_on_every_model_fails_fast(monkeypatch):
    """The reported log: all models out of their daily quota -> stop and explain, don't wait."""
    import time as _time

    from app.services import llm

    monkeypatch.setattr(llm.settings, "groq_api_key", "test-key")
    chat = llm.OpenAICompatibleChat("groq", llm.CHAT_PRESETS["groq"])

    class Daily(Exception):
        pass

    monkeypatch.setattr(chat, "_demote_seconds", lambda e: 216)  # what a TPD error yields
    calls = []

    def call(model):
        calls.append(model)
        raise Daily(DAILY_429)

    started = _time.time()
    try:
        chat._with_fallback(call, lambda e: True)
    except Daily:
        pass
    assert _time.time() - started < 5 and calls == chat.models  # each model tried once, no long wait


def test_friendly_message_for_broken_model_output():
    from app.services.llm import describe_error

    msg = describe_error(Exception("Error code: 400 - Failed to parse tool call arguments as JSON"))
    assert "please ask again" in msg


def test_compaction_shortens_old_tool_results(monkeypatch):
    from app.services import llm

    monkeypatch.setattr(llm.settings, "groq_api_key", "test-key")
    chat = llm.OpenAICompatibleChat("groq", llm.CHAT_PRESETS["groq"])
    msgs = [{"role": "tool", "content": "x" * 5000} for _ in range(5)]
    chat._compact(msgs)
    assert [len(m["content"]) < 2000 for m in msgs] == [True, True, True, False, False]


def test_rate_limited_model_falls_back_to_next(monkeypatch):
    from app.services import llm

    monkeypatch.setattr(llm.settings, "groq_api_key", "test-key")
    chat = llm.OpenAICompatibleChat("groq", llm.CHAT_PRESETS["groq"])
    tried = []

    class Busy(Exception):
        pass

    def call(model):
        tried.append(model)
        if model == chat.models[0]:
            raise Busy()
        return "ok"

    monkeypatch.setattr(chat, "_demote_seconds", lambda e: 60)
    assert chat._with_fallback(call, lambda e: isinstance(e, Busy)) == "ok"
    assert tried == chat.models[:2]
    # the busy model is now skipped without being retried
    tried.clear()
    chat._with_fallback(call, lambda e: isinstance(e, Busy))
    assert tried == [chat.models[1]]


def test_linkify_citations():
    from app.services.agent import linkify_citations as L

    assert L("Defined in src/click/utils.py (lines 236-330).") == "Defined in `src/click/utils.py:236-330`."
    assert L("see app/main.py, line 12") == "see `app/main.py:12`"
    assert L("see app/main.py:12‑30 now") == "see `app/main.py:12-30` now"
    assert L("already `a/b.py:1-2` fine") == "already `a/b.py:1-2` fine"
    code = "```python\n# src/x.py:1-5\nx = 1\n```"
    assert L(code) == code  # code blocks untouched
    assert L("version 1.2 and e.g. 3.5") == "version 1.2 and e.g. 3.5"


def test_fit_budget_keeps_requests_under_limit(monkeypatch):
    import json as _json

    from app.services import llm

    monkeypatch.setattr(llm.settings, "groq_api_key", "test-key")
    chat = llm.OpenAICompatibleChat("groq", llm.CHAT_PRESETS["groq"])
    big_test = "def test_x():\n    assert True\n" * 300  # ~9k chars per test-file version
    msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "write tests"}]
    for n in range(3):  # three run_tests attempts, each resending a full test file
        msgs.append({"role": "assistant", "content": "", "tool_calls": [{
            "id": f"c{n}", "type": "function",
            "function": {"name": "run_tests", "arguments": _json.dumps({"test_path": "t.py", "test_code": big_test})}}]})
        msgs.append({"role": "tool", "tool_call_id": f"c{n}", "content": "FAILED " + "x" * 4000})
    assert chat._estimate_tokens(msgs, []) > 6000
    chat._fit_budget(msgs, [], 6000)
    assert chat._estimate_tokens(msgs, []) <= 6000
    # the most recent test file version survives intact; older ones are summarised
    latest = _json.loads(msgs[-2]["tool_calls"][0]["function"]["arguments"])["test_code"]
    first = _json.loads(msgs[2]["tool_calls"][0]["function"]["arguments"])["test_code"]
    assert latest == big_test and "earlier version omitted" in first
    assert all(_json.loads(m["tool_calls"][0]["function"]["arguments"]) for m in msgs if m.get("tool_calls"))


def test_shortened_citation_paths_are_resolved():
    from app.services.agent import resolve_citation_paths as R

    files = ["vm/api/src/main/java/App.java", "vm/api/src/main/java/Cfg.java",
             "a/util/Helper.java", "b/util/Helper.java"]
    assert R("see `src/main/java/App.java:10-12`", files) == "see `vm/api/src/main/java/App.java:10-12`"
    assert R("`vm/api/src/main/java/Cfg.java:3`", files) == "`vm/api/src/main/java/Cfg.java:3`"
    assert R("`util/Helper.java:5`", files) == "`util/Helper.java:5`"  # ambiguous: left alone
    assert R("```\n`src/main/java/App.java:1`\n```", files).count("vm/") == 0  # code untouched


def test_describe_error_hides_org_ids():
    from app.services.llm import describe_error

    class E(Exception):
        status_code = 413

    assert "narrower question" in describe_error(E("Request too large ... org_01abc"))
    assert "org_***" in describe_error(Exception("boom org_01m7w2gn"))


def test_missing_key_gives_helpful_error(monkeypatch):
    from app.services import llm

    monkeypatch.setattr(llm.settings, "groq_api_key", "")
    with pytest.raises(llm.LLMConfigError, match="console.groq.com"):
        llm.OpenAICompatibleChat("groq", llm.CHAT_PRESETS["groq"])


def test_progress_updates_survive_concurrent_reads(tmp_path):
    """Windows: saving meta.json while the UI reads it used to fail with 'Access is denied'."""
    import threading

    store = rs.RepoStore(tmp_path)
    repo_id = store.create("x", "zip", "x.zip")["id"]
    errors, done = [], threading.Event()

    def poll():
        while not done.is_set():
            try:
                store.get(repo_id)
                store.list()
            except Exception as e:  # noqa: BLE001
                errors.append(e)

    t = threading.Thread(target=poll)
    t.start()
    try:
        for i in range(500):
            store.update(repo_id, progress=i % 100)
    finally:
        done.set()
        t.join()
    assert errors == []
    assert store.get(repo_id)["progress"] == 99
    assert [p.name for p in store.repo_dir(repo_id).iterdir()] == ["meta.json"]
