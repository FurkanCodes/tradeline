from __future__ import annotations

from types import SimpleNamespace

from tradeline.core.llm import usage_from_response
from tradeline.core.queue import Queue


def test_queue_is_idempotent_and_dead_letters_after_retries(fake_redis):
    q = Queue(fake_redis, "t:jobs", max_attempts=3)
    assert q.enqueue({"n": 1}, idempotency_key="a") is not None
    assert q.enqueue({"n": 1}, idempotency_key="a") is None  # duplicate webhook

    seen = []

    def failing(payload):
        seen.append(payload["n"])
        raise RuntimeError("upstream down")

    for _ in range(3):
        q.work_once("w1", failing, block_ms=10)
    assert seen == [1, 1, 1]
    dead = q.dead_letters()
    assert len(dead) == 1 and dead[0]["attempt"] == 3 and "upstream down" in dead[0]["error"]
    assert q.work_once("w1", failing, block_ms=10) == 0


def test_queue_success_acks(fake_redis):
    q = Queue(fake_redis, "t:ok")
    q.enqueue({"n": 2})
    done = []
    assert q.work_once("w1", lambda p: done.append(p["n"]), block_ms=10) == 1
    assert done == [2] and q.work_once("w1", done.append, block_ms=10) == 0


def test_cost_from_usage():
    usage = SimpleNamespace(input_tokens=1_000_000, output_tokens=100_000,
                            cache_read_input_tokens=1_000_000, cache_creation_input_tokens=0)
    u = usage_from_response("claude-opus-5-5", usage, 1.0)
    assert round(u.cost_usd, 2) == 4.00 + 2.00 + 0.20


def _stub_client(responses):
    calls = []

    def parse(**kwargs):
        calls.append({**kwargs, "messages": list(kwargs["messages"])})  # snapshot: the loop mutates the list
        return responses.pop(0)

    client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(parse=parse)))
    return client, calls


def _resp(stop_reason, content, parsed=None):
    usage = SimpleNamespace(input_tokens=10, output_tokens=5, cache_read_input_tokens=0, cache_creation_input_tokens=0)
    return SimpleNamespace(stop_reason=stop_reason, content=content, parsed_output=parsed, usage=usage,
                           model="claude-opus-5-5", stop_details=None, _request_id="req_1")


def test_claude_agent_loop_runs_tools_and_returns_typed_answer():
    from pydantic import BaseModel

    from tradeline.core.llm import ClaudeLLM, Tool, ToolError

    class Answer(BaseModel):
        sku: str

    def lookup(query: str):
        if query == "bad":
            raise ToolError("no such part")
        return {"sku": "HX-1"}

    tools = [Tool("lookup", "find a part", {"type": "object", "properties": {"query": {"type": "string"}},
                                            "required": ["query"], "additionalProperties": False}, lookup)]
    turn1 = [SimpleNamespace(type="tool_use", id="t1", name="lookup", input={"query": "hx"}),
             SimpleNamespace(type="tool_use", id="t2", name="lookup", input={"query": "bad"})]
    client, calls = _stub_client([_resp("tool_use", turn1), _resp("end_turn", [], Answer(sku="HX-1"))])
    result = ClaudeLLM(model="claude-opus-5-5", client=client).agent(
        label="t", system="s", content="find hx", tools=tools, schema=Answer)

    assert result.ok and result.value.sku == "HX-1" and result.usage.calls == 2
    second = calls[1]
    assert second["fallbacks"] == "default" and second["tools"][0]["strict"] is True
    tool_results = second["messages"][-1]["content"]  # both results in ONE user message
    assert [r["tool_use_id"] for r in tool_results] == ["t1", "t2"]
    assert tool_results[0]["is_error"] is False and tool_results[1]["is_error"] is True
    assert second["messages"][1]["content"] is turn1  # assistant turn passed back unchanged


def test_claude_structured_reports_refusal():
    from pydantic import BaseModel

    from tradeline.core.llm import ClaudeLLM

    class Out(BaseModel):
        x: int

    resp = _resp("refusal", [])
    resp.stop_details = SimpleNamespace(category="cyber")
    client, _ = _stub_client([resp])
    result = ClaudeLLM(model="claude-opus-5-5", client=client).structured(
        label="t", system="s", content="c", schema=Out)
    assert result.refused and result.refusal_category == "cyber" and not result.ok
