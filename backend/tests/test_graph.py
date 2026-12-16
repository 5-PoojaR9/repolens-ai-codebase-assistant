"""LangGraph workflow, search ranking (ML) and evaluation helpers. Offline: fake LLM, no models."""
from types import SimpleNamespace as NS

import pytest

from app.services import llm, ranking
from app.services.agent import run_chat
from app.services.chunker import Chunk
from tests.test_core import FakeProvider, _chunks, repo  # noqa: F401  (repo is a fixture)


class _ScriptedModel:
    """Turn 1: find_symbol + read_file. Turn 2: answer with a bare citation (gets linkified)."""

    def __init__(self, answer="svc.py:6-8 adds two numbers."):
        self.calls = []
        self.answer = answer

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if len(self.calls) == 1:
            return _chunks("thinking", [("c1", "find_symbol", '{"name": "add"}'),
                                        ("c2", "read_file", '{"path": "svc.py"}')])
        return _chunks(self.answer)


def _provider(monkeypatch, model):
    monkeypatch.setattr(llm.settings, "groq_api_key", "test-key")
    chat = llm.OpenAICompatibleChat("groq", llm.CHAT_PRESETS["groq"])
    chat.client = NS(chat=NS(completions=model))
    embedder = NS(embed=FakeProvider().embed, embed_id="default")
    return llm.CompositeProvider(chat, embedder)


def _meta(store, repo_id):
    return {**store.get(repo_id), "languages": {"python": 1}}


def test_chat_workflow_streams_each_event_once(repo, monkeypatch):
    store, indexes, repo_id, _ = repo
    provider = _provider(monkeypatch, _ScriptedModel())
    events = list(run_chat(_meta(store, repo_id), [llm.Message("user", "what does add do?")],
                           "ask", store, indexes, provider))
    kinds = [e["type"] for e in events if e["type"] != "token"]
    # the inner tool-loop graph runs inside the outer workflow graph: nothing may be doubled
    assert kinds == ["reset", "tool_call", "tool_result", "tool_call", "tool_result", "answer"]
    answer = events[-1]["content"]
    assert answer == "`svc.py:6-8` adds two numbers."   # polished by the workflow
    tokens = "".join(e["text"] for e in events if e["type"] == "token")
    assert tokens == "thinking" + "svc.py:6-8 adds two numbers."
    assert "svc.py:6-8" in next(e for e in events if e["type"] == "tool_result")["preview"]


def test_bugs_mode_adds_review_footer_and_saves_findings(repo, monkeypatch):
    store, indexes, repo_id, _ = repo
    model = _ScriptedModel("### High: crash\n`svc.py:6-8` can crash.")
    provider = _provider(monkeypatch, model)
    saved = []

    class Analysis:
        store = None

        def prepare_ai_findings(self, rid, items):
            saved.append(items)
            return [], [{"title": "old"}], [], []

        def save_ai_findings(self, rid, found):
            return found

        def update_confidence(self, rid, updates):
            assert not updates

    events = list(run_chat(_meta(store, repo_id), [llm.Message("user", "is this a real bug?")],
                           "bugs", store, indexes, provider, analysis=Analysis()))
    kinds = [e["type"] for e in events if e["type"] != "token"]
    assert kinds[-2:] == ["answer", "findings_added"]   # findings are saved after the answer
    assert "Reviewed in this answer: `svc.py`" in events[kinds.index("answer") - len(kinds)]["content"]
    assert events[-1]["duplicates"] == [{"title": "old"}]
    assert saved, "the extraction step ran"


def test_sql_mode_checks_unvalidated_query(repo, monkeypatch):
    store, indexes, repo_id, _ = repo
    provider = _provider(monkeypatch, _ScriptedModel("```sql\nSELECT nope FROM missing\n```"))

    class Schemas:
        def get(self, rid):
            return {"dialect": "sqlite", "tables": [], "source": "none"}

    events = list(run_chat(_meta(store, repo_id), [llm.Message("user", "write sql")],
                           "sql", store, indexes, provider, schemas=Schemas()))
    kinds = [e["type"] for e in events if e["type"] != "token"]
    assert kinds[-2:] == ["sql_check", "answer"]  # the check runs before the answer is shown
    assert "does not pass validation" in events[-1]["content"]


def test_graph_errors_reach_the_caller(repo, monkeypatch):
    store, indexes, repo_id, _ = repo

    class Down:
        def create(self, **kwargs):
            raise RuntimeError("provider down")

    provider = _provider(monkeypatch, Down())
    with pytest.raises(RuntimeError, match="provider down"):
        list(run_chat(_meta(store, repo_id), [llm.Message("user", "hi")], "ask", store, indexes, provider))


# ------------------------------------------------------------------ ranking
def _chunk(cid, path, symbol, kind="function", text="pass"):
    return Chunk(cid, path, "python", kind, symbol, 1, 3, text)


def test_features_reward_name_and_path_matches():
    cands = [
        ranking.Candidate(_chunk("a", "src/termui.py", "confirm"), bm25=2.0, bm25_rank=1, vec=0.5, vec_rank=0),
        ranking.Candidate(_chunk("b", "docs/api.md", None, kind="section"), bm25=4.0, bm25_rank=0, vec=0.6),
    ]
    rows = ranking.features("ask the user to confirm", cands)
    f = {name: i for i, name in enumerate(ranking.FEATURES)}
    assert len(rows[0]) == len(ranking.FEATURES)
    assert rows[0][f["symbol_overlap"]] == 0.5 and rows[1][f["symbol_overlap"]] == 0.0  # confirm of {ask, confirm}
    assert rows[0][f["exact_name"]] == 1.0
    assert rows[1][f["docs_unasked"]] == 1.0 and rows[1][f["bm25_rel"]] == 1.0
    asked = ranking.features("where is the documentation for confirm", cands)
    assert asked[1][f["docs_asked"]] == 1.0 and asked[1][f["docs_unasked"]] == 0.0
    assert rows[0][f["vec_rr"]] == 1.0 and rows[1][f["vec_rr"]] == 0.0


def test_learned_ranker_orders_by_weights(monkeypatch):
    n = len(ranking.FEATURES)
    coef = [0.0] * n
    coef[ranking.FEATURES.index("exact_name")] = 5.0
    model = ranking.LearnedRanker({"features": list(ranking.FEATURES), "mean": [0.0] * n, "scale": [1.0] * n,
                                   "coef": coef, "intercept": 0.0})
    monkeypatch.setattr(ranking, "get_learned_ranker", lambda name: model)

    class CE:
        def score(self, q, chunks):
            return [1.0 if c.symbol == "other" else 0.0 for c in chunks]

    monkeypatch.setattr(ranking, "get_cross_encoder", lambda: CE())
    cands = [ranking.Candidate(_chunk("a", "x.py", "other"), rrf=0.03),
             ranking.Candidate(_chunk("b", "y.py", "confirm"), rrf=0.01)]
    assert [c.chunk.id for c in ranking.order("confirm it", cands, "rrf")] == ["a", "b"]
    assert [c.chunk.id for c in ranking.order("confirm it", list(cands), "rerank")] == ["a", "b"]
    assert [c.chunk.id for c in ranking.order("confirm it", list(cands), "ltr")] == ["b", "a"]


def test_ranker_falls_back_to_rrf_when_model_fails(monkeypatch):
    def broken():
        raise OSError("offline, model not downloaded")

    monkeypatch.setattr(ranking, "get_cross_encoder", broken)
    cands = [ranking.Candidate(_chunk("a", "x.py", "f"), rrf=0.01),
             ranking.Candidate(_chunk("b", "y.py", "g"), rrf=0.03)]
    for method in ("rerank", "ltr_ce"):  # the methods that need the cross-encoder
        assert [c.chunk.id for c in ranking.order("q", list(cands), method)] == ["b", "a"]


def test_learned_ranker_rejects_other_features():
    with pytest.raises(ValueError):
        ranking.LearnedRanker({"features": ["x"], "mean": [0], "scale": [1], "coef": [1], "intercept": 0})


def test_shipped_ranker_matches_feature_list():
    """app/ml/ranker.json must load with the current feature list (retrain if this fails)."""
    if not ranking.MODEL_FILE.exists():
        pytest.skip("no trained ranker")
    models = ranking.load_models()
    assert {"ltr", "ltr_ce"} <= set(models)
    assert not models["ltr"].uses_ce and models["ltr_ce"].uses_ce  # the default needs no reranker


def test_hybrid_candidates_have_both_scores(repo):
    _, indexes, repo_id, _ = repo
    cands = indexes.candidates(repo_id, "create_user", FakeProvider())
    top = max(cands, key=lambda c: c.rrf)
    assert top.chunk.symbol == "UserService.create_user"
    assert top.bm25 > 0 and top.vec > 0 and top.bm25_rank == 0


# ------------------------------------------------------------------ evaluation helpers
def test_eval_gold_matching_and_metrics():
    from eval.common import check_labels, matches
    from eval.retrieval import first_hit, summarise

    method = _chunk("m", "src/click/core.py", "Context.lookup_default (part 1/2)", kind="method")
    gold = [{"path": "core.py", "symbols": ["lookup_default"]}]
    assert matches(method, gold, "src/click/")
    assert not matches(method, [{"path": "core.py", "symbols": ["default"]}], "src/click/")
    assert matches(_chunk("p", "pom.xml", None, kind="module"), [{"path": "pom.xml"}], "")
    assert check_labels([method], [{"q": "x", "gold": [{"path": "core.py", "symbols": ["missing"]}]}],
                        "src/click/")
    assert first_hit([0, 1, 2], [0, 0, 1]) == 2 and first_hit([2, 0, 1], [0, 0, 1]) == 0
    s = summarise([0, 2, None, 6])
    assert s["hit@1"] == 0.25 and s["hit@3"] == 0.5 and s["hit@5"] == 0.5
    assert abs(s["mrr"] - (1 + 1 / 3 + 1 / 7) / 4) < 1e-9


def test_answer_eval_checks_citations():
    from eval.answers import check_citations

    answer = "See `a.py:1-3`, `a.py:9-12` (past the end) and `ghost.py:1` (made up)."
    valid, total, cited = check_citations(answer, ["a.py"], {"a.py": 10})
    assert (valid, total) == (1, 3) and cited == {"a.py", "ghost.py"}


# ------------------------------------------------------------------ answer clean-up (found by eval)
def test_citation_inside_code_block_is_moved_out():
    from app.services.agent import hoist_fence_citations

    text = "Login:\n\n```python\nshop/api.py:12-16\ndef login(u, p):\n    pass\n```"
    assert hoist_fence_citations(text) == "Login:\n\n`shop/api.py:12-16`\n\n```python\ndef login(u, p):\n    pass\n```"
    java = "```java\n   // src/App.java:5-9\nclass App {}\n```"
    assert hoist_fence_citations(java) == "`src/App.java:5-9`\n\n```java\nclass App {}\n```"
    already = "See `a.py:1-2`:\n```python\na.py:1-2\nx = 1\n```"
    assert hoist_fence_citations(already) == "See `a.py:1-2`:\n```python\nx = 1\n```"
    code = "```python\nx = {'a': 1}\n```"  # ordinary code is untouched
    assert hoist_fence_citations(code) == code


def test_leaked_tool_call_is_removed_from_answer():
    from app.services.agent import strip_leaked_tool_calls

    leaked = ('Answer text.\n\n```python\ngrep to=assistant<|channel|>commentary code<|message|>'
              '{"pattern":"x"}')
    assert strip_leaked_tool_calls(leaked) == "Answer text."
    inside = "Code:\n```python\nx = 1\nfoo<|call|>bar"
    assert strip_leaked_tool_calls(inside) == "Code:\n```python\nx = 1\n```"
    assert strip_leaked_tool_calls("clean `a.py:1`") == "clean `a.py:1`"


def test_answer_from_search_snippets_only_is_sent_back_to_read_the_code(repo, monkeypatch):
    """Grounding check: searched but never opened a file -> one nudge to read_file first."""
    store, indexes, repo_id, _ = repo

    class Model:
        def __init__(self):
            self.calls = []

        def create(self, **kwargs):
            self.calls.append(kwargs)
            n = len(self.calls)
            if n == 1:
                return _chunks("", [("c1", "search_code", '{"query": "add"}')])
            if n == 2:
                return _chunks("Guess: add multiplies.")        # ungrounded draft
            if n == 3:
                return _chunks("", [("c2", "read_file", '{"path": "svc.py"}')])
            return _chunks("add adds two numbers.")

    model = Model()
    events = list(run_chat(_meta(store, repo_id), [llm.Message("user", "what does add do?")],
                           "ask", store, indexes, _provider(monkeypatch, model)))
    answers = [e["content"] for e in events if e["type"] == "answer"]
    assert answers == ["add adds two numbers."]                 # the guess was never delivered
    assert [e["name"] for e in events if e["type"] == "tool_call"] == ["search_code", "read_file"]
    assert llm.READ_CODE_NUDGE in str(model.calls[2]["messages"])
    assert len(model.calls) == 4                                # nudged once, not in a loop


def test_lenticular_bracket_citations_become_links():
    from app.services.agent import unbracket_citations

    text = "It rejects other roles【`src/UserService.java:23-35`】. Admin only【config/Sec.java】."
    assert unbracket_citations(text) == (
        "It rejects other roles (`src/UserService.java:23-35`). Admin only (`config/Sec.java`).")
    assert unbracket_citations("plain `a.py:1`") == "plain `a.py:1`"


def test_code_block_left_empty_by_citation_move_is_dropped():
    from app.services.agent import hoist_fence_citations

    text = ("Register:\n\n  ```java\n  src/Auth.java:36-56\n  ```\n  It saves the user.\n"
            "```\nx\n```\n```\ny\n```")
    assert hoist_fence_citations(text) == (
        "Register:\n\n`src/Auth.java:36-56`\n\n  It saves the user.\n```\nx\n```\n```\ny\n```")
