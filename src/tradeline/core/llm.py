"""One narrow interface to Claude, shared by every system.

Each system asks for *typed* output (a Pydantic model) and gets back a
``LLMResult``: the parsed value, or a refusal, plus token usage and cost.
Production code uses ``ClaudeLLM``; tests use ``FakeLLM`` so CI never needs an
API key or spends money.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Generic, Protocol, TypeVar

import anthropic
from pydantic import BaseModel

from tradeline.core.settings import get_settings

T = TypeVar("T", bound=BaseModel)

# USD per million tokens: (input, output, cache read, cache write 5m).
PRICES: dict[str, tuple[float, float, float, float]] = {
    "claude-opus-5-5": (4.00, 20.00, 0.20, 5.00),
    "claude-sonnet-5-5": (2.00, 10.00, 0.10, 2.50),
    "claude-haiku-5-5": (0.10, 0.50, 0.01, 0.125),
}

FALLBACK_BETA = "server-side-fallback-2026-07-01"


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float = 0.0
    calls: int = 0
    seconds: float = 0.0

    def add(self, other: Usage) -> None:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.cache_read_tokens += other.cache_read_tokens
        self.cache_write_tokens += other.cache_write_tokens
        self.cost_usd += other.cost_usd
        self.calls += other.calls
        self.seconds += other.seconds

    def as_dict(self) -> dict[str, Any]:
        return {
            "calls": self.calls,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cache_read_tokens": self.cache_read_tokens,
            "cache_write_tokens": self.cache_write_tokens,
            "cost_usd": round(self.cost_usd, 4),
            "seconds": round(self.seconds, 2),
        }


def usage_from_response(model: str, usage: Any, seconds: float) -> Usage:
    price = PRICES.get(model, PRICES["claude-opus-5-5"])
    u = Usage(
        input_tokens=getattr(usage, "input_tokens", 0) or 0,
        output_tokens=getattr(usage, "output_tokens", 0) or 0,
        cache_read_tokens=getattr(usage, "cache_read_input_tokens", 0) or 0,
        cache_write_tokens=getattr(usage, "cache_creation_input_tokens", 0) or 0,
        calls=1,
        seconds=seconds,
    )
    u.cost_usd = (
        u.input_tokens * price[0]
        + u.output_tokens * price[1]
        + u.cache_read_tokens * price[2]
        + u.cache_write_tokens * price[3]
    ) / 1_000_000
    return u


class CostMeter:
    """Thread-safe running total of every model call, keyed by a label."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.total = Usage()
        self.by_label: dict[str, Usage] = {}

    def record(self, label: str, usage: Usage) -> None:
        with self._lock:
            self.total.add(usage)
            self.by_label.setdefault(label, Usage()).add(usage)


@dataclass
class LLMResult(Generic[T]):
    value: T | None
    usage: Usage
    model: str
    refused: bool = False
    refusal_category: str | None = None
    request_id: str | None = None

    @property
    def ok(self) -> bool:
        return self.value is not None and not self.refused


Content = str | Sequence[dict[str, Any]]


@dataclass
class Tool:
    """A function the model may call during ``LLM.agent``.

    ``input_schema`` is a JSON schema object with ``additionalProperties: false``
    and every property listed in ``required`` (strict tool use). ``fn`` gets the
    parsed arguments and returns a JSON-serializable result; raise ``ToolError``
    to send the model an error it can recover from.
    """

    name: str
    description: str
    input_schema: dict[str, Any]
    fn: Callable[..., Any]

    def as_param(self) -> dict[str, Any]:
        return {"name": self.name, "description": self.description,
                "input_schema": self.input_schema, "strict": True}


class ToolError(Exception):
    """An error returned to the model as a tool result instead of raised."""


def call_tool(tools: Sequence[Tool], name: str, args: dict[str, Any]) -> tuple[str, bool]:
    """Run one tool call; returns (result text, is_error)."""
    tool = next((t for t in tools if t.name == name), None)
    if tool is None:
        return f"unknown tool {name}", True
    try:
        result = tool.fn(**args)
    except ToolError as exc:
        return str(exc), True
    except TypeError as exc:
        return f"bad arguments: {exc}", True
    return (result if isinstance(result, str) else json.dumps(result, default=str)), False


class LLM(Protocol):
    meter: CostMeter

    def agent(
        self,
        *,
        label: str,
        system: str,
        content: Content,
        tools: Sequence[Tool],
        schema: type[T],
        max_turns: int = 10,
        effort: str = "medium",
    ) -> LLMResult[T]: ...

    def structured(
        self,
        *,
        label: str,
        system: str,
        content: Content,
        schema: type[T],
        effort: str = "medium",
        max_tokens: int = 16000,
    ) -> LLMResult[T]: ...


class ClaudeLLM:
    """Claude through the Anthropic SDK.

    * Structured outputs: ``beta.messages.parse`` validates the reply against
      the Pydantic schema, so callers never parse JSON by hand.
    * The system prompt is cached (it is the stable prefix of every call in a
      batch), which cuts input cost on bulk jobs.
    * Server-side fallbacks: if a request is declined by a safety classifier,
      the API retries it on a fallback model inside the same call. A refusal
      that survives the fallback comes back as ``refused=True`` and the caller
      routes the item to a human instead of crashing.
    """

    def __init__(self, model: str | None = None, client: anthropic.Anthropic | None = None) -> None:
        self.model = model or get_settings().model
        self.client = client or anthropic.Anthropic(max_retries=4)
        self.meter = CostMeter()

    def structured(
        self,
        *,
        label: str,
        system: str,
        content: Content,
        schema: type[T],
        effort: str = "medium",
        max_tokens: int = 16000,
    ) -> LLMResult[T]:
        started = time.perf_counter()
        response = self.client.beta.messages.parse(
            model=self.model,
            max_tokens=max_tokens,
            system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": content}],
            output_format=schema,
            output_config={"effort": effort},
            betas=[FALLBACK_BETA],
            fallbacks="default",
        )
        usage = usage_from_response(response.model, response.usage, time.perf_counter() - started)
        self.meter.record(label, usage)
        if response.stop_reason == "refusal":
            category = getattr(response.stop_details, "category", None) if response.stop_details else None
            return LLMResult(None, usage, response.model, refused=True, refusal_category=category,
                             request_id=response._request_id)
        if response.stop_reason == "max_tokens":
            return LLMResult(None, usage, response.model, request_id=response._request_id)
        return LLMResult(response.parsed_output, usage, response.model, request_id=response._request_id)

    def agent(
        self,
        *,
        label: str,
        system: str,
        content: Content,
        tools: Sequence[Tool],
        schema: type[T],
        max_turns: int = 10,
        effort: str = "medium",
    ) -> LLMResult[T]:
        """Tool-use loop: Claude calls ``tools`` until it can give the typed answer.

        Every turn's full content (thinking included) is appended unchanged, and
        all tool results of a turn go back in one user message.
        """
        messages: list[dict[str, Any]] = [{"role": "user", "content": content}]
        total = Usage()
        model = self.model
        for _ in range(max_turns):
            started = time.perf_counter()
            response = self.client.beta.messages.parse(
                model=self.model,
                max_tokens=16000,
                system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
                messages=messages,
                tools=[t.as_param() for t in tools],
                output_format=schema,
                output_config={"effort": effort},
                betas=[FALLBACK_BETA],
                fallbacks="default",
            )
            usage = usage_from_response(response.model, response.usage, time.perf_counter() - started)
            self.meter.record(label, usage)
            total.add(usage)
            model = response.model
            if response.stop_reason == "refusal":
                category = getattr(response.stop_details, "category", None) if response.stop_details else None
                return LLMResult(None, total, model, refused=True, refusal_category=category)
            messages.append({"role": "assistant", "content": response.content})
            if response.stop_reason == "pause_turn":
                continue
            calls = [b for b in response.content if b.type == "tool_use"]
            if not calls:
                return LLMResult(response.parsed_output, total, model, request_id=response._request_id)
            results = []
            for block in calls:
                text, is_error = call_tool(tools, block.name, dict(block.input))
                results.append({"type": "tool_result", "tool_use_id": block.id, "content": text,
                                "is_error": is_error})
            messages.append({"role": "user", "content": results})
        return LLMResult(None, total, model)


Responder = Callable[[str, Content, type[BaseModel]], BaseModel | None]


@dataclass
class FakeLLM:
    """Deterministic stand-in for tests.

    ``responders`` maps a call label to a function that builds the reply from
    the prompt content, so tests exercise the real validation and routing code
    around the model call.
    """

    responders: dict[str, Responder] = field(default_factory=dict)
    agent_responders: dict[str, Callable[..., BaseModel | None]] = field(default_factory=dict)
    meter: CostMeter = field(default_factory=CostMeter)
    calls: list[tuple[str, Content]] = field(default_factory=list)

    def structured(self, *, label, system, content, schema, effort="medium", max_tokens=16000):  # noqa: ARG002
        self.calls.append((label, content))
        usage = Usage(input_tokens=100, output_tokens=50, calls=1)
        self.meter.record(label, usage)
        value = self.responders[label](system, content, schema)
        if value is None:
            return LLMResult(None, usage, "fake", refused=True, refusal_category="test")
        return LLMResult(schema.model_validate(value.model_dump()), usage, "fake")

    def agent(self, *, label, system, content, tools, schema, max_turns=10, effort="medium"):  # noqa: ARG002
        """The responder gets ``(system, content, schema, tools)`` and may call
        ``call_tool(tools, name, args)`` itself to simulate a tool-using run."""
        self.calls.append((label, content))
        usage = Usage(input_tokens=300, output_tokens=80, calls=1)
        self.meter.record(label, usage)
        value = self.agent_responders[label](system, content, schema, tools)
        if value is None:
            return LLMResult(None, usage, "fake", refused=True, refusal_category="test")
        return LLMResult(schema.model_validate(value.model_dump()), usage, "fake")


def text_of(content: Content) -> str:
    """Flatten prompt content to text (used by fakes and logging)."""
    if isinstance(content, str):
        return content
    return "\n".join(b.get("text", "") for b in content if isinstance(b, dict))
