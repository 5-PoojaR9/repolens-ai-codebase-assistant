r"""The agent, built as LangGraph state graphs.

Two graphs:

1. The **tool loop** (used by every OpenAI-compatible provider: Groq, Cerebras, OpenRouter,
   OpenAI, Ollama). The model either calls tools or answers:

       START -> agent --(tool calls)--> tools --(steps left)--> agent
                  |                       \--(budget used up)--> final_answer -> END
                  |--(no tool calls: answer)--> END
                  \--(model keeps producing broken tool calls)--> final_answer

2. The **chat workflow** around it (run_chat in agent.py), which post-processes the answer
   depending on the task mode:

       START -> investigate -> polish -> [sql mode]  check_sql -> deliver -> END
                                     \-> [bugs mode] check_review -> deliver -> END
                                     \-> [other]     deliver -> END

Events for the UI (tokens, tool calls, answer, ...) are emitted with LangGraph's stream writer
and streamed live with ``stream_mode="custom"``, so the chat still fills in word by word.
"""
from __future__ import annotations

import json
import logging
from typing import Any, Callable, Iterator, TypedDict

from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph

log = logging.getLogger(__name__)


# ======================================================================== 1. tool loop
class LoopState(TypedDict, total=False):
    messages: list[dict]       # OpenAI-format conversation, grows with tool calls/results
    step: int                  # tool rounds done so far
    calls: list[dict]          # tool calls requested by the latest model turn
    content: str               # text of the latest model turn
    give_up_tools: bool        # the model keeps producing invalid tool calls
    read_code: bool            # read_file was used at least once
    regrounded: bool           # the "read the code first" check already sent the model back once
    reground: bool             # this turn: draft answer rejected, ask the model again


def build_tool_loop(chat, tool_defs: list[dict], execute: Callable[[str, dict], str], max_steps: int):
    """Compile the tool-calling loop for an OpenAICompatibleChat instance."""
    from app.services.llm import FINAL_NUDGE, READ_CODE_NUDGE, STEPS_LEFT_NUDGE

    can_read = any(t.get("function", {}).get("name") == "read_file" for t in tool_defs)

    def stream_turn(messages, tools, tool_choice) -> tuple[str, list[dict]]:
        """One streamed model turn; forwards tokens to the UI as they arrive."""
        write = get_stream_writer()
        result = ("", [])
        for item in chat._stream_step(messages, tools, tool_choice):
            if item[0] == "token":
                write({"type": "token", "text": item[1]})
            elif item[0] == "reset":
                write({"type": "reset"})
            else:
                result = (item[1], item[2])
        return result

    def agent(state: LoopState) -> LoopState:
        messages = state["messages"]
        chat._compact(messages)
        try:
            content, calls = stream_turn(messages, tool_defs, "auto")
        except Exception as e:
            # The model keeps producing broken tool calls (after retries and fallbacks).
            # Don't lose the work: answer from what was gathered, without tools.
            first_turn = state["step"] == 0 and len(messages) <= 2
            if not chat._is_bad_tool_call(e) or first_turn:
                raise
            log.warning("Giving up on tool calls after repeated invalid output: %s", str(e)[:160])
            get_stream_writer()({"type": "reset"})
            return {"give_up_tools": True, "calls": []}
        if not calls and can_read and state["step"] > 0 and not state.get("read_code")                 and not state.get("regrounded") and state["step"] < max_steps - 1:
            # Grounding check: it searched but never opened a file, so the answer rests on
            # search snippets (which is how confident wrong answers happen). Send it back once.
            get_stream_writer()({"type": "reset"})
            messages.append({"role": "assistant", "content": content})
            messages.append({"role": "user", "content": READ_CODE_NUDGE})
            return {"messages": messages, "calls": [], "content": "", "reground": True,
                    "regrounded": True}
        if not calls:
            get_stream_writer()({"type": "answer", "content": content})
        elif content:
            get_stream_writer()({"type": "reset"})  # text before a tool call was thinking aloud
        return {"messages": messages, "calls": calls, "content": content, "reground": False}

    def tools(state: LoopState) -> LoopState:
        write = get_stream_writer()
        messages = state["messages"]
        calls = state["calls"]
        messages.append({
            "role": "assistant", "content": state.get("content", ""),
            "tool_calls": [{"id": c["id"], "type": "function",
                            "function": {"name": c["name"], "arguments": c["arguments"] or "{}"}}
                           for c in calls],
        })
        for c in calls:
            try:
                args = json.loads(c["arguments"] or "{}")
                if not isinstance(args, dict):
                    raise ValueError("arguments must be a JSON object")
            except ValueError as e:
                args, result = {}, f"Error: invalid JSON arguments ({e})"
            else:
                result = None
            write({"type": "tool_call", "name": c["name"], "args": args})
            if result is None:
                result = execute(c["name"], args)
            write({"type": "tool_result", "name": c["name"], "preview": result[:400]})
            messages.append({"role": "tool", "tool_call_id": c["id"], "content": result})
        read_code = state.get("read_code") or any(c["name"] == "read_file" for c in calls)
        step = state["step"] + 1
        if max_steps - step == 2:  # warn before the budget runs out, so the model wraps up
            messages.append({"role": "user", "content": STEPS_LEFT_NUDGE})
        return {"messages": messages, "step": step, "calls": [], "read_code": read_code}

    def final_answer(state: LoopState) -> LoopState:
        # Some models ignore tool_choice="none" and call a tool anyway, which the API rejects.
        # So the last request carries no tool definitions: the investigation is replayed as text.
        final = chat._flatten_tool_history(state["messages"]) + [{"role": "user", "content": FINAL_NUDGE}]
        content, _ = stream_turn(final, None, None)
        get_stream_writer()({"type": "answer", "content": content})
        return {"content": content}

    def after_agent(state: LoopState) -> str:
        if state.get("give_up_tools"):
            return "final_answer"
        if state.get("reground"):
            return "agent"
        return "tools" if state.get("calls") else END

    def after_tools(state: LoopState) -> str:
        return "agent" if state["step"] < max_steps else "final_answer"

    graph = StateGraph(LoopState)
    graph.add_node("agent", agent)
    graph.add_node("tools", tools)
    graph.add_node("final_answer", final_answer)
    graph.add_edge(START, "agent")
    graph.add_conditional_edges("agent", after_agent, ["agent", "tools", "final_answer", END])
    graph.add_conditional_edges("tools", after_tools, ["agent", "final_answer"])
    graph.add_edge("final_answer", END)
    return graph.compile()


def run_tool_loop(chat, messages: list[dict], tool_defs: list[dict],
                  execute: Callable[[str, dict], str], max_steps: int) -> Iterator[dict]:
    graph = build_tool_loop(chat, tool_defs, execute, max_steps)
    state: LoopState = {"messages": messages, "step": 0, "calls": [], "content": ""}
    yield from graph.stream(state, stream_mode="custom",
                            config={"recursion_limit": 2 * max_steps + 10})


# ======================================================================== 2. chat workflow
class ChatState(TypedDict, total=False):
    answer: str
    answered: bool
    findings: dict | None      # bugs mode: what was saved to Findings, sent after the answer


def build_chat_workflow(mode: str, investigate: Callable[[], Iterator[dict]],
                        polish: Callable[[str], str], check_sql: Callable[[dict], Iterator[dict]],
                        check_review: Callable[[str], tuple[str, dict | None]]):
    """Compile the per-request workflow. The callables hold the mode-specific logic (agent.py);
    this graph decides which of them run and in what order."""

    def investigate_node(state: ChatState) -> ChatState:
        write = get_stream_writer()
        answer = None
        for event in investigate():
            if event["type"] == "answer":
                answer = event["content"]   # held back until it has been checked
            elif mode == "bugs" and event["type"] in ("token", "reset"):
                continue   # unchecked claims are not shown, not even while they are being written
            else:
                write(event)
        return {"answer": answer or "", "answered": answer is not None}

    def polish_node(state: ChatState) -> ChatState:
        return {"answer": polish(state["answer"])}

    def check_sql_node(state: ChatState) -> ChatState:
        event = {"type": "answer", "content": state["answer"]}
        write = get_stream_writer()
        for ev in check_sql(event):
            write(ev)
        return {"answer": event["content"]}

    def deliver_node(state: ChatState) -> ChatState:
        write = get_stream_writer()
        write({"type": "answer", "content": state["answer"]})
        if state.get("findings"):
            write(state["findings"])
        return {}

    def check_review_node(state: ChatState) -> ChatState:
        if not state["answer"].strip():
            return {}
        write = get_stream_writer()
        write({"type": "tool_call", "name": "check_review", "args": {}})
        answer, findings = check_review(state["answer"])
        write({"type": "tool_result", "name": "check_review", "preview": answer.split("\n\n", 1)[0][:400]})
        return {"answer": answer, "findings": findings}

    def route_answer(state: ChatState) -> str:
        if not state.get("answered"):
            return END
        return "polish"

    def route_mode(state: ChatState) -> str:
        return {"sql": "check_sql", "bugs": "check_review"}.get(mode, "deliver")

    graph = StateGraph(ChatState)
    graph.add_node("investigate", investigate_node)
    graph.add_node("polish", polish_node)
    graph.add_node("check_sql", check_sql_node)
    graph.add_node("deliver", deliver_node)
    graph.add_node("check_review", check_review_node)
    graph.add_edge(START, "investigate")
    graph.add_conditional_edges("investigate", route_answer, ["polish", END])
    graph.add_conditional_edges("polish", route_mode, ["check_sql", "check_review", "deliver"])
    graph.add_edge("check_sql", "deliver")
    graph.add_edge("check_review", "deliver")
    graph.add_edge("deliver", END)
    return graph.compile()


def stream_workflow(graph) -> Iterator[dict[str, Any]]:
    yield from graph.stream({"answer": "", "answered": False}, stream_mode="custom")
