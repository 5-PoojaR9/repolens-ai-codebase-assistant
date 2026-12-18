"""LLM provider layer.

Chat (the agent that answers) and embeddings (used to index code) are configured
independently in backend/.env:

    LLM_PROVIDER   = groq | gemini | cerebras | openrouter | openai | ollama
    EMBED_PROVIDER = local | gemini

Groq, Cerebras, OpenRouter, OpenAI and Ollama all speak the OpenAI chat-completions
protocol, so one class (`OpenAICompatibleChat`) serves all of them.
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
import threading
import time
import uuid
from abc import ABC, abstractmethod
from collections import deque
from dataclasses import dataclass
from functools import lru_cache
from typing import Callable, Iterator, Literal

from app.config import settings

log = logging.getLogger(__name__)


class LLMConfigError(Exception):
    pass


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: dict  # JSON schema


@dataclass
class Message:
    role: Literal["user", "assistant"]
    content: str


ToolExecutor = Callable[[str, dict], str]
EmbedTask = Literal["document", "query"]

# ----------------------------------------------------------------- presets
CHAT_PRESETS: dict[str, dict] = {
    "groq": {
        "base_url": "https://api.groq.com/openai/v1", "key": "groq_api_key",
        "model": "openai/gpt-oss-120b",
        "fallbacks": ["openai/gpt-oss-20b", "qwen/qwen3.8-27b"],
        "signup": "https://console.groq.com/keys",
    },
    "gemini": {
        "key": "gemini_api_key", "model": "gemini-3.5-flash",
        "fallbacks": ["gemini-3.8-flash", "gemini-3.1-flash-lite"],
        "signup": "https://aistudio.google.com/apikey",
    },
    "cerebras": {
        "base_url": "https://api.cerebras.ai/v1", "key": "cerebras_api_key",
        "model": "gpt-oss-120b", "fallbacks": [], "signup": "https://cloud.cerebras.ai",
    },
    "openrouter": {
        "base_url": "https://openrouter.ai/api/v1", "key": "openrouter_api_key",
        "model": "openai/gpt-oss-120b:free", "fallbacks": [],
        "signup": "https://openrouter.ai/keys",
    },
    "openai": {
        "base_url": None, "key": "openai_api_key", "model": "gpt-4.1-mini",
        "fallbacks": [], "signup": "https://platform.openai.com/api-keys",
    },
    "ollama": {
        "base_url": None, "key": None, "model": "qwen3:8b", "fallbacks": [],
        "signup": "https://ollama.com/download",
    },
}


def normalize(vec: list[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


# ----------------------------------------------------------------- interfaces
class LLMProvider(ABC):
    """What the rest of the app uses: embeddings + an agent loop."""

    embed_id: str = "default"  # identifies the embedding space; changes require re-indexing

    @abstractmethod
    def embed(self, texts: list[str], task: EmbedTask) -> list[list[float]]: ...

    @abstractmethod
    def run_agent(
        self, system: str, history: list[Message], tools: list[ToolSpec],
        execute: ToolExecutor, max_steps: int,
    ) -> Iterator[dict]:
        """Yield events: tool_call, tool_result, answer, error."""

    def complete(self, system: str, user: str) -> str:
        """One plain request without tools (used for small follow-up jobs)."""
        raise NotImplementedError

    def complete_best(self, system: str, user: str) -> tuple[str, bool]:
        """Like complete, but waits for the main model when it is only busy for a moment.
        (answer, whether the main model gave it)"""
        return self.complete(system, user), True


class ChatModel(ABC):
    def __init__(self, preset: dict):
        self.models = list(dict.fromkeys(
            [settings.llm_model or preset["model"], *(settings.llm_fallback_models or preset["fallbacks"])]
        ))
        self._demoted: dict[str, float] = {}
        self._last_error: Exception | None = None
        # .best: this thread wants only the main model, .steady: as little randomness as possible
        self._here = threading.local()

    DEMOTE_SECONDS = 600     # default: skip a failing model for 10 minutes
    MAX_WAIT_SECONDS = 180   # give up if no model recovers within this time
    MAX_SINGLE_WAIT_SECONDS = 90  # if the soonest model is back later than this, give up now

    def _demote_seconds(self, e: Exception) -> float:
        return self.DEMOTE_SECONDS

    def _worth_waiting(self, e: Exception) -> bool:
        """Whether to wait for a busy model to recover (rate limits) rather than give up."""
        return True

    def _with_fallback(self, call: Callable[[str], object], should_fall_back: Callable[[Exception], bool]):
        """Run call(model) on the first healthy model, falling back down the list.

        Failing models are skipped for a while (rate limits: until their quota resets). If
        every model is temporarily unavailable, wait for the first one to recover.
        """
        deadline = time.time() + self.MAX_WAIT_SECONDS
        models = self.models[:1] if getattr(self._here, "best", False) else self.models
        last_error: Exception | None = None
        while time.time() < deadline:
            now = time.time()
            healthy = [m for m in models if self._demoted.get(m, 0) <= now]
            if not healthy and last_error is not None and not self._worth_waiting(last_error):
                raise last_error  # e.g. every model keeps producing broken output: waiting won't help
            if not healthy:
                wait = min(self._demoted[m] for m in models) - now
                last_error = last_error or self._last_error   # from an earlier request
                if wait > self.MAX_SINGLE_WAIT_SECONDS and last_error is not None:
                    # e.g. the free DAILY limit is used up on every model: tell the user now
                    # instead of leaving them on "Working..." for minutes.
                    raise last_error
                log.warning("All models busy or rate-limited; waiting %.0fs", wait)
                time.sleep(min(max(wait, 1.0), 60.0))
                continue
            for model in healthy:
                try:
                    return call(model)
                except Exception as e:
                    if not should_fall_back(e):
                        raise
                    last_error = self._last_error = e
                    pause = self._demote_seconds(e)
                    self._demoted[model] = time.time() + pause
                    log.warning("Model %s unavailable for %.0fs (%s)", model, pause, str(e)[:160])
        raise last_error or RuntimeError("No model available")

    @abstractmethod
    def run_agent(self, system, history, tools, execute, max_steps) -> Iterator[dict]: ...

    def complete_best(self, system: str, user: str) -> tuple[str, bool]:
        self._here.best = True
        try:
            return self.complete(system, user), True
        except Exception as e:
            if len(self.models) < 2:
                raise
            log.warning("The main model can't answer now, using a smaller one (%s)", str(e)[:120])
        finally:
            self._here.best = False
        return self.complete(system, user), False


class Embedder(ABC):
    embed_id: str

    @abstractmethod
    def embed(self, texts: list[str], task: EmbedTask) -> list[list[float]]: ...


FINAL_NUDGE = ("Tool budget reached; no more tools are available. Write your final answer now "
               "using the information gathered so far, and say briefly what you could not check.")
READ_CODE_NUDGE = ("Before answering: you have only seen search snippets and have not opened any "
                   "file. Use read_file on the code that actually decides the answer (e.g. the "
                   "validation, security rule or handler), then write your answer from what it "
                   "says. If a snippet already showed everything, read that part to confirm.")
STEPS_LEFT_NUDGE = ("(Note: only 2 tool calls remain. Use them on what matters most, then write "
                    "your final answer.)")


# ----------------------------------------------------------------- OpenAI-compatible chat
class OpenAICompatibleChat(ChatModel):
    KEEP_FULL_TOOL_RESULTS = 2     # older tool outputs are shortened to save tokens
    OLD_TOOL_RESULT_CHARS = 700

    def __init__(self, provider: str, preset: dict):
        super().__init__(preset)
        from openai import OpenAI

        key = getattr(settings, preset["key"]) if preset["key"] else "ollama"
        if not key:
            env = preset["key"].upper()
            raise LLMConfigError(
                f"{env} is not set. Add it to backend/.env (get one at {preset['signup']})."
            )
        base_url = settings.ollama_base_url if provider == "ollama" else preset["base_url"]
        # No SDK-level retries: on a rate limit we switch to another model (each model
        # has its own quota on Groq) instead of sleeping on the exhausted one.
        self.client = OpenAI(
            api_key=key, base_url=base_url, timeout=settings.llm_timeout_s, max_retries=0
        )

    @staticmethod
    def _is_bad_tool_call(e: Exception) -> bool:
        """Server rejected unparseable output or a hallucinated tool (e.g. gpt-oss calling 'code')."""
        text = str(e).lower()
        return any(s in text for s in (
            "tool_use_failed", "tool call validation failed", "failed_generation", "parsing failed",
            "tool choice is none", "failed to parse tool call", "invalid tool call",
        ))

    def _worth_waiting(self, e: Exception) -> bool:
        return not self._is_bad_tool_call(e)

    def _demote_seconds(self, e: Exception) -> float:
        from openai import APIConnectionError, APIStatusError, RateLimitError

        if isinstance(e, RateLimitError):
            wait = retry_after_seconds(e)
            if is_daily_limit(e):  # per-day quota: skip this model until it really frees up
                return max(wait or 600, 60)
            return min((wait or 20) + 1, 65)  # per-minute quota: back within a minute
        if isinstance(e, APIConnectionError) or self._is_bad_tool_call(e):
            return 30
        if isinstance(e, APIStatusError) and e.status_code == 404:
            return 3600  # model decommissioned / not available to this key
        return 120

    @staticmethod
    def _model_options(model: str) -> dict:
        """Per-model knobs that cut tokens (free tiers limit tokens per minute)."""
        if "gpt-oss" in model:
            return {"reasoning_effort": "low"}
        if "qwen3" in model:
            return {"reasoning_format": "hidden"}  # keep <think> text out of answers
        return {}

    def _options_now(self, model: str) -> dict:
        options = self._model_options(model)
        if getattr(self._here, "best", False) and "reasoning_effort" in options:
            options = {**options, "reasoning_effort": "medium"}   # a judgement: worth more thinking
        return options

    @classmethod
    def _fall_back(cls, e: Exception) -> bool:
        from openai import APIConnectionError, APIStatusError

        if isinstance(e, APIConnectionError):
            return True
        if isinstance(e, APIStatusError):
            return e.status_code in (404, 429, 500, 502, 503, 504) or cls._is_bad_tool_call(e)
        return False

    def _compact(self, messages: list[dict]) -> None:
        """Shrink old tool results: free tiers limit tokens/minute and every step resends history."""
        tool_idx = [i for i, m in enumerate(messages) if m["role"] == "tool"]
        for i in tool_idx[: -self.KEEP_FULL_TOOL_RESULTS]:
            content = messages[i]["content"]
            if len(content) > self.OLD_TOOL_RESULT_CHARS:
                messages[i]["content"] = (
                    content[: self.OLD_TOOL_RESULT_CHARS] + "\n... [older output shortened]"
                )

    # ---- request-size budget -------------------------------------------------
    # Free tiers cap tokens per *minute* (Groq: 8,000), so a single request larger than that is
    # rejected outright (HTTP 413) no matter which model we fall back to. Keep every request
    # under a budget by dropping stale context, oldest and least useful first.
    CHARS_PER_TOKEN = 3.2  # conservative for code + JSON

    @classmethod
    def _estimate_tokens(cls, messages: list[dict], tools) -> int:
        chars = len(json.dumps(messages)) + len(json.dumps(tools or []))
        return int(chars / cls.CHARS_PER_TOKEN)

    @staticmethod
    def _shrink_tool_call_args(msg: dict, keep: int = 300) -> bool:
        """Replace long string arguments (e.g. old test file versions) in a past tool call."""
        changed = False
        for call in msg.get("tool_calls") or []:
            try:
                args = json.loads(call["function"]["arguments"] or "{}")
            except ValueError:
                continue
            for k, v in list(args.items()) if isinstance(args, dict) else []:
                if isinstance(v, str) and len(v) > keep:
                    args[k] = v[:keep] + f"\n... [earlier version omitted, {len(v)} chars]"
                    changed = True
            if changed:
                call["function"]["arguments"] = json.dumps(args)
        return changed

    def _fit_budget(self, messages: list[dict], tools, budget: int) -> None:
        def over() -> bool:
            return self._estimate_tokens(messages, tools) > budget

        if not over():
            return
        assistant_idx = [i for i, m in enumerate(messages) if m["role"] == "assistant" and m.get("tool_calls")]
        tool_idx = [i for i, m in enumerate(messages) if m["role"] == "tool"]
        # 1. older versions of big tool arguments (test files written in earlier attempts)
        for i in assistant_idx[:-1]:
            self._shrink_tool_call_args(messages[i])
            if not over():
                return
        # 2. every tool result except the latest, down to a short summary
        for i in tool_idx[:-1]:
            if len(messages[i]["content"]) > 300:
                messages[i]["content"] = messages[i]["content"][:300] + "\n... [shortened to fit token limit]"
            if not over():
                return
        # 3. earlier chat turns (keep system prompt and the latest user message)
        last_user = max(i for i, m in enumerate(messages) if m["role"] == "user")
        for i in range(1, last_user):
            if messages[i]["role"] in ("user", "assistant") and not messages[i].get("tool_calls"):
                content = messages[i].get("content") or ""
                if len(content) > 400:
                    messages[i]["content"] = content[:400] + " ... [earlier message shortened]"
            if not over():
                return
        # 4. the latest tool call's arguments and result
        if assistant_idx:
            self._shrink_tool_call_args(messages[assistant_idx[-1]], keep=1500)
        if tool_idx and over():
            excess_chars = int((self._estimate_tokens(messages, tools) - budget) * self.CHARS_PER_TOKEN)
            content = messages[tool_idx[-1]]["content"]
            keep = max(800, len(content) - excess_chars)
            messages[tool_idx[-1]]["content"] = content[:keep] + "\n... [truncated to fit token limit]"

    def _open_stream(self, messages, tools, tool_choice, sample: int = 0):
        """Start a streaming completion on the first healthy model.

        Errors that happen when the request is made (rate limits, 413, unknown model) are
        handled here: budget shrinking, retries and model fallback.
        """
        from openai import APIStatusError, BadRequestError

        def call(model):
            attempts = 3
            budget = settings.llm_max_request_tokens
            for attempt in range(attempts):
                self._fit_budget(messages, tools, budget)
                try:
                    kwargs = dict(
                        model=model, messages=messages,
                        temperature=(0.0 if getattr(self._here, "steady", False) else 0.2)
                        + 0.3 * (attempt + sample),  # vary sampling on retries
                        extra_body=self._options_now(model) or None,
                        stream=True,
                    )
                    if tools:  # a request without tools must not mention tools at all
                        kwargs.update(tools=tools, tool_choice=tool_choice)
                    return self.client.chat.completions.create(**kwargs)
                except APIStatusError as e:
                    if e.status_code == 413 and attempt < attempts - 1:
                        budget = int(budget * 0.7)  # our estimate was too optimistic; shrink harder
                        log.warning("Request too large for %s; shrinking context to ~%d tokens", model, budget)
                        continue
                    if not isinstance(e, BadRequestError):
                        raise
                    if not self._is_bad_tool_call(e) or attempt == attempts - 1:
                        raise
                    log.warning("Model %s produced an invalid tool call; retrying", model)

        return self._with_fallback(call, self._fall_back)

    def _stream_step(self, messages, tools, tool_choice):
        """One model turn, streamed. Yields ("token", text), ("reset",) and finally
        ("done", content, tool_calls). Some providers report an invalid tool call only
        mid-stream; then the partial text is discarded and the step is resampled."""
        from openai import APIError

        attempts = 3
        for attempt in range(attempts):
            stream = self._open_stream(messages, tools, tool_choice, sample=attempt)
            content, calls = "", {}
            try:
                for chunk in stream:
                    if not chunk.choices:
                        continue
                    delta = chunk.choices[0].delta
                    if delta.content:
                        content += delta.content
                        yield ("token", delta.content)
                    for tc in delta.tool_calls or []:
                        slot = calls.setdefault(tc.index, {"id": None, "name": "", "arguments": ""})
                        if tc.id:
                            slot["id"] = tc.id
                        if tc.function and tc.function.name:
                            slot["name"] += tc.function.name
                        if tc.function and tc.function.arguments:
                            slot["arguments"] += tc.function.arguments
            except APIError as e:
                if content:
                    yield ("reset",)
                if self._is_bad_tool_call(e) and attempt < attempts - 1:
                    log.warning("Invalid tool call reported mid-stream; resampling")
                    continue
                raise
            tool_calls = []
            for i in sorted(calls):
                c = calls[i]
                c["id"] = c["id"] or f"call_{uuid.uuid4().hex[:12]}"
                tool_calls.append(c)
            yield ("done", content, tool_calls)
            return

    def run_agent(self, system, history, tools, execute, max_steps):
        tool_defs = [
            {"type": "function", "function": {
                "name": t.name, "description": t.description, "parameters": t.parameters}}
            for t in tools
        ]
        messages: list[dict] = [{"role": "system", "content": system}]
        messages += [{"role": m.role, "content": m.content} for m in history]
        # The loop itself (model turn -> tools -> model turn ... -> answer) is a LangGraph
        # state graph: see agent_graph.build_tool_loop.
        from app.services.agent_graph import run_tool_loop

        yield from run_tool_loop(self, messages, tool_defs, execute, max_steps)

    def complete(self, system: str, user: str) -> str:
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        content = ""
        self._here.steady = True   # these replies are data: the same question should get the same answer
        try:
            for item in self._stream_step(messages, None, None):
                if item[0] == "done":
                    content = item[1]
        finally:
            self._here.steady = False
        return content

    @staticmethod
    def _flatten_tool_history(messages: list[dict], max_result_chars: int = 2500) -> list[dict]:
        """Rewrite tool calls/results as ordinary messages, for a request without tools."""
        names = {c["id"]: c["function"]["name"]
                 for m in messages if m.get("tool_calls") for c in m["tool_calls"]}
        flat: list[dict] = []
        for m in messages:
            if m["role"] == "tool":
                result = m["content"]
                if len(result) > max_result_chars:
                    result = result[:max_result_chars] + "\n... [shortened]"
                flat.append({"role": "user",
                             "content": f"[Result of {names.get(m['tool_call_id'], 'tool')}]\n{result}"})
            elif m.get("tool_calls"):
                used = ", ".join(f"{c['function']['name']}({c['function']['arguments'][:200]})"
                                 for c in m["tool_calls"])
                flat.append({"role": "assistant", "content": (m.get("content") or "") + f"[I called: {used}]"})
            else:
                flat.append({"role": m["role"], "content": m.get("content") or ""})
        return flat


# ----------------------------------------------------------------- Gemini
def _gemini_client():
    if not settings.gemini_api_key:
        raise LLMConfigError(
            "GEMINI_API_KEY is not set. Add it to backend/.env "
            "(free key: https://aistudio.google.com/apikey)."
        )
    from google import genai
    from google.genai import types

    return genai.Client(
        api_key=settings.gemini_api_key,
        http_options=types.HttpOptions(timeout=settings.llm_timeout_s * 1000),
    )


def _retry_in(e: Exception) -> float | None:
    """Seconds from Gemini's "Please retry in 18h45m7.1s." / "retry in 8.01s"."""
    m = re.search(r"retry in ((?:\d+(?:\.\d+)?[hms])+)", str(e))
    if not m:
        return None
    units = {"h": 3600, "m": 60, "s": 1}
    return sum(float(n) * units[u] for n, u in re.findall(r"(\d+(?:\.\d+)?)([hms])", m.group(1)))


def _gemini_retry(fn, attempts: int = 6):
    from google.genai import errors

    delay = 2.0
    for i in range(attempts):
        try:
            return fn()
        except errors.APIError as e:
            if e.code not in (429, 500, 502, 503, 504) or i == attempts - 1:
                raise
            hint = _retry_in(e)  # "Please retry in 8.01s." or "... in 18h45m7.1s."
            if is_daily_limit(e) or (hint or 0) > 120:
                raise   # a daily limit won't lift by waiting a few seconds: tell the user now
            wait = max(delay, (hint or 0) + 1)
            log.warning("Gemini API error %s, retrying in %.0fs", e.code, wait)
            time.sleep(wait)
            delay = min(delay * 2, 60)


class GeminiChat(ChatModel):
    def __init__(self, preset: dict):
        super().__init__(preset)
        self.client = _gemini_client()

    @staticmethod
    def _fall_back(e: Exception) -> bool:
        from google.genai import errors

        return isinstance(e, errors.APIError) and e.code in (404, 429, 500, 503, 504)

    def complete(self, system, user):
        from google.genai import types

        config = types.GenerateContentConfig(system_instruction=system, temperature=0.0)
        resp = self._with_fallback(
            lambda model: _gemini_retry(
                lambda: self.client.models.generate_content(model=model, contents=user, config=config),
                attempts=2,
            ),
            self._fall_back,
        )
        return resp.text or ""

    def run_agent(self, system, history, tools, execute, max_steps):
        from google.genai import types

        declarations = [
            types.FunctionDeclaration(
                name=t.name, description=t.description, parameters_json_schema=t.parameters
            )
            for t in tools
        ]
        base = dict(
            system_instruction=system,
            tools=[types.Tool(function_declarations=declarations)],
            temperature=0.2,
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        )
        config = types.GenerateContentConfig(**base)
        contents = [
            types.Content(
                role="user" if m.role == "user" else "model",
                parts=[types.Part.from_text(text=m.content)],
            )
            for m in history
        ]

        def generate(cfg):
            return self._with_fallback(
                lambda model: _gemini_retry(
                    lambda: self.client.models.generate_content(
                        model=model, contents=contents, config=cfg
                    ),
                    attempts=2,
                ),
                self._fall_back,
            )

        for _ in range(max_steps):
            resp = generate(config)
            if not resp.candidates or resp.candidates[0].content is None:
                reason = resp.candidates[0].finish_reason if resp.candidates else "no candidates"
                yield {"type": "error", "message": f"Model returned no content ({reason})"}
                return
            contents.append(resp.candidates[0].content)
            calls = resp.function_calls or []
            if not calls:
                yield {"type": "answer", "content": resp.text or ""}
                return
            parts = []
            for call in calls:
                args = dict(call.args or {})
                yield {"type": "tool_call", "name": call.name, "args": args}
                result = execute(call.name, args)
                yield {"type": "tool_result", "name": call.name, "preview": result[:400]}
                parts.append(types.Part.from_function_response(name=call.name, response={"result": result}))
            contents.append(types.Content(role="user", parts=parts))

        contents.append(types.Content(role="user", parts=[types.Part.from_text(text=FINAL_NUDGE)]))
        final_cfg = types.GenerateContentConfig(
            **base,
            tool_config=types.ToolConfig(
                function_calling_config=types.FunctionCallingConfig(mode="NONE")
            ),
        )
        yield {"type": "answer", "content": generate(final_cfg).text or ""}


class GeminiEmbedder(Embedder):
    BATCH = 100
    blocked_until = 0.0   # after a daily-limit error: no more calls until the limit resets

    def __init__(self):
        self.client = _gemini_client()
        self.model = settings.embed_model or "gemini-embedding-001"
        self.embed_id = f"gemini:{self.model}:{settings.embed_dim}"
        self._sent: deque[tuple[float, int]] = deque()  # (timestamp, tokens) of recent requests
        self._lock = threading.Lock()

    @staticmethod
    def _estimate_tokens(text: str) -> int:
        return len(text) // 3 + 1  # code tokenises densely; over-estimate to stay safe

    def _pace(self, tokens: int) -> None:
        """Block until sending `tokens` keeps us under the free tier's per-minute budget."""
        budget = settings.embed_tokens_per_minute
        if budget <= 0:
            return
        while True:
            with self._lock:
                now = time.time()
                while self._sent and now - self._sent[0][0] > 60:
                    self._sent.popleft()
                if sum(t for _, t in self._sent) + tokens <= budget or not self._sent:
                    self._sent.append((now, tokens))
                    return
                wait = 60 - (now - self._sent[0][0]) + 0.5
            time.sleep(max(wait, 0.5))

    def _batches(self, texts: list[str]) -> list[list[str]]:
        """Group texts so no single request exceeds a slice of the per-minute budget."""
        tpm = settings.embed_tokens_per_minute
        limit = max(2000, tpm // 3) if tpm > 0 else 10**9
        batches, cur, cur_tokens = [], [], 0
        for t in texts:
            n = self._estimate_tokens(t)
            if cur and (len(cur) >= self.BATCH or cur_tokens + n > limit):
                batches.append(cur)
                cur, cur_tokens = [], 0
            cur.append(t)
            cur_tokens += n
        if cur:
            batches.append(cur)
        return batches

    def embed(self, texts, task):
        from google.genai import types

        config = types.EmbedContentConfig(
            task_type="RETRIEVAL_DOCUMENT" if task == "document" else "RETRIEVAL_QUERY",
            output_dimensionality=settings.embed_dim,
        )
        vectors: list[list[float]] = []
        for batch in self._batches(texts):
            if time.time() < GeminiEmbedder.blocked_until:
                raise RuntimeError("Google's free limit per day for embeddings is used up")
            self._pace(sum(self._estimate_tokens(t) for t in batch))
            try:
                res = _gemini_retry(
                    lambda: self.client.models.embed_content(
                        model=self.model, contents=batch, config=config
                    ),
                    attempts=10,
                )
            except Exception as e:
                if is_daily_limit(e):
                    GeminiEmbedder.blocked_until = time.time() + min(_retry_in(e) or 3600, 86400)
                raise
            # Truncated-dimension Gemini vectors are not unit length; normalise so L2
            # distance in the vector store ranks identically to cosine similarity.
            vectors.extend(normalize(list(e.values)) for e in res.embeddings)
        return vectors


# ----------------------------------------------------------------- local embeddings
class LocalEmbedder(Embedder):
    """Runs an ONNX embedding model on the CPU via fastembed: free, private, no quotas.

    Default is all-MiniLM-L6-v2: on a 2-core laptop CPU it embedded ~17 chunks/s versus
    ~6/s for bge-small and far less for larger code models, with equal retrieval quality
    on our benchmark (BM25 hybrid search covers exact identifiers anyway).
    """

    MAX_CHARS = 1200  # signature + docstring + opening lines carry most of the meaning

    def __init__(self):
        os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
        self.model_name = settings.embed_model or "sentence-transformers/all-MiniLM-L6-v2"
        self.embed_id = f"local:{self.model_name}"
        self._model = None
        self._lock = threading.Lock()

    def _load(self):
        with self._lock:
            if self._model is None:
                from fastembed import TextEmbedding

                log.info("Loading local embedding model %s (downloads once)", self.model_name)
                self._model = TextEmbedding(
                    model_name=self.model_name, cache_dir=str(settings.data_dir / "models")
                )
        return self._model

    def embed(self, texts, task):
        model = self._load()
        if task == "query":
            return [normalize(v.tolist()) for v in model.query_embed(texts)]
        texts = [t[: self.MAX_CHARS] for t in texts]
        # Sort by length so each batch pads to similar sizes (big speedup on CPU).
        order = sorted(range(len(texts)), key=lambda i: len(texts[i]))
        vectors: list[list[float]] = [[] for _ in texts]
        for pos, vec in enumerate(model.passage_embed([texts[i] for i in order], batch_size=16)):
            vectors[order[pos]] = normalize(vec.tolist())
        return vectors


# ----------------------------------------------------------------- composition
class CompositeProvider(LLMProvider):
    def __init__(self, chat: ChatModel, embedder: Embedder):
        self.chat = chat
        self.embedder = embedder
        self.embed_id = embedder.embed_id

    def embed(self, texts, task):
        return self.embedder.embed(texts, task)

    def run_agent(self, system, history, tools, execute, max_steps):
        return self.chat.run_agent(system, history, tools, execute, max_steps)

    def complete(self, system, user):
        return self.chat.complete(system, user)

    def complete_best(self, system, user):
        return self.chat.complete_best(system, user)


def is_daily_limit(e: Exception) -> bool:
    text = str(e).lower()
    return "per day" in text or "perday" in text or "(tpd)" in text or "(rpd)" in text


def retry_after_seconds(e: Exception) -> float | None:
    """Seconds until a rate limit resets: the Retry-After header, or "try again in 3m36.4s"."""
    try:
        header = getattr(e, "response", None) and e.response.headers.get("retry-after")
        if header:
            return float(header)
    except (TypeError, ValueError, AttributeError):
        pass
    m = re.search(r"try again in ((?:\d+(?:\.\d+)?[hms])+)", str(e))
    if not m:
        return None
    units = {"h": 3600, "m": 60, "s": 1}
    return sum(float(n) * units[u] for n, u in re.findall(r"(\d+(?:\.\d+)?)([hms])", m.group(1)))


def _minutes(seconds: float | None) -> str:
    if not seconds:
        return "a while"
    minutes = max(1, round(seconds / 60))
    return f"about {minutes} minute{'s' if minutes > 1 else ''}"


def describe_error(e: Exception) -> str:
    """User-facing message for provider errors (no raw payloads or organisation ids)."""
    text = str(e)
    status = getattr(e, "status_code", None) or getattr(e, "code", None)
    if status == 413 or "Request too large" in text:
        return ("This request is larger than the free tier allows in one call, even after trimming "
                "older context. Try a narrower question (one file or function), or Clear chat.")
    if (status == 429 or "rate limit" in text.lower()) and is_daily_limit(e):
        return ("Today's free Groq limit is used up on every model (each model allows 200,000 "
                f"tokens per day). It frees up again in {_minutes(retry_after_seconds(e))}. "
                "To keep working now, set LLM_PROVIDER=gemini in backend/.env and restart the backend.")
    if status == 429 or "rate limit" in text.lower():
        return "All models are rate-limited right now (free-tier tokens per minute). Wait a minute and retry."
    if status in (401, 403):
        return "The API key was rejected. Check the key in backend/.env and restart the backend."
    lowered = text.lower()
    if any(s in lowered for s in ("failed to parse tool call", "parsing failed", "failed_generation",
                                  "tool_use_failed", "tool call validation failed")):
        return ("The AI model produced invalid output several times in a row. This happens "
                "occasionally with free models; please ask again.")
    return re.sub(r"org_[A-Za-z0-9]+", "org_***", text)[:500] or type(e).__name__


def _make_chat() -> ChatModel:
    name = settings.llm_provider.lower()
    if name not in CHAT_PRESETS:
        raise LLMConfigError(f"Unknown LLM_PROVIDER '{name}'. Choose one of: {', '.join(CHAT_PRESETS)}")
    if name == "gemini":
        return GeminiChat(CHAT_PRESETS[name])
    return OpenAICompatibleChat(name, CHAT_PRESETS[name])


def _make_embedder() -> Embedder:
    name = settings.embed_provider.lower()
    if name == "local":
        return LocalEmbedder()
    if name == "gemini":
        return GeminiEmbedder()
    raise LLMConfigError(f"Unknown EMBED_PROVIDER '{name}'. Choose 'local' or 'gemini'.")


@lru_cache(maxsize=1)
def get_provider() -> LLMProvider:
    return CompositeProvider(_make_chat(), _make_embedder())


def active_models() -> dict:
    preset = CHAT_PRESETS.get(settings.llm_provider.lower(), {})
    return {
        "provider": settings.llm_provider,
        "model": settings.llm_model or preset.get("model", ""),
        "embeddings": settings.embed_provider,
        "search_ranker": settings.search_ranker,
    }


def chat_configured() -> bool:
    preset = CHAT_PRESETS.get(settings.llm_provider.lower())
    if not preset:
        return False
    return preset["key"] is None or bool(getattr(settings, preset["key"], ""))
