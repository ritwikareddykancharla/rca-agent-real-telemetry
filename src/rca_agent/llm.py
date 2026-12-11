"""Model access behind one interface, in Bedrock Converse message format.

- `BedrockClient` calls Amazon Bedrock Converse (Claude with prompt caching, Qwen without).
- `ScriptedClient` is a deterministic stand-in used only by tests and offline CI. It follows
  a fixed investigation recipe over the tool outputs. Its results are never reported.
- `ReplayClient` returns the model responses recorded in a trace, in order. Together with the
  recorded tool results it lets any run be replayed exactly (see `replay.py`).
"""

from __future__ import annotations

import copy
import json
import os
import random
import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

# USD per 1M tokens. Claude: Anthropic list prices (Bedrock lists Anthropic models at the same
# on-demand rates; the Bedrock pricing page did not render the Anthropic table when checked on
# 2026-12-11, so these are assumed). Cache writes 1.25x input, cache reads 0.1x input.
# Qwen3-235B: Bedrock pricing page, Standard tier (the page listed the Sydney region row).
PRICES: dict[str, dict[str, float]] = {
    "us.anthropic.claude-haiku-5-5": {"input": 0.10, "output": 0.50, "cache_write": 0.125, "cache_read": 0.01},
    "us.anthropic.claude-sonnet-5-5": {"input": 2.00, "output": 10.00, "cache_write": 2.50, "cache_read": 0.10},
    "us.anthropic.claude-haiku-4-5-20251001-v1:0": {"input": 1.00, "output": 5.00, "cache_write": 1.25,
                                                    "cache_read": 0.10},
    "qwen.qwen3-235b-a22b-2507-v1:0": {"input": 0.2266, "output": 0.9064, "cache_write": 0.2266,
                                       "cache_read": 0.2266},
}
PRICE_SOURCES = {
    "claude": "Anthropic list price per 1M tokens (assumed equal on Bedrock); cache write 1.25x, read 0.1x input",
    "qwen": "aws.amazon.com/bedrock/pricing, Qwen3 235B A22B 2507, Standard tier row (Asia Pacific Sydney), "
    "checked 2026-12-11",
}


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    def add(self, o: Usage) -> None:
        self.input_tokens += o.input_tokens
        self.output_tokens += o.output_tokens
        self.cache_read_tokens += o.cache_read_tokens
        self.cache_write_tokens += o.cache_write_tokens

    def cost(self, model: str) -> float:
        p = PRICES.get(model)
        if p is None:
            return 0.0
        return (
            self.input_tokens * p["input"]
            + self.output_tokens * p["output"]
            + self.cache_read_tokens * p["cache_read"]
            + self.cache_write_tokens * p["cache_write"]
        ) / 1e6


@dataclass
class ModelTurn:
    """One model response: the assistant message (Converse format) and its usage."""

    message: dict[str, Any]
    stop_reason: str
    usage: Usage
    latency_ms: float
    model: str
    simulated: bool = False
    meta: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "message": self.message,
            "stop_reason": self.stop_reason,
            "usage": self.usage.__dict__,
            "latency_ms": self.latency_ms,
            "model": self.model,
            "simulated": self.simulated,
        }

    @staticmethod
    def from_dict(d: dict[str, Any]) -> ModelTurn:
        return ModelTurn(d["message"], d["stop_reason"], Usage(**d["usage"]), d["latency_ms"], d["model"],
                         d.get("simulated", False))


class LLMError(Exception):
    pass


class LLMClient(ABC):
    model: str
    simulated: bool = False

    @abstractmethod
    def converse(self, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None,
                 *, max_tokens: int = 4000) -> ModelTurn:
        """Return the next assistant turn."""


def to_converse_tools(specs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"toolSpec": {"name": s["name"], "description": s["description"],
                          "inputSchema": {"json": s["input_schema"]}}} for s in specs]


# --------------------------------------------------------------------------- Bedrock
_sem = threading.BoundedSemaphore(int(os.getenv("RCA_MAX_CONCURRENCY", "8")))


class BedrockClient(LLMClient):
    RETRYABLE = {"ThrottlingException", "TooManyRequestsException", "ServiceUnavailableException",
                 "ModelTimeoutException", "InternalServerException", "ModelNotReadyException"}

    def __init__(self, model_id: str, region: str | None = None) -> None:
        import boto3
        from botocore.config import Config

        self.model = model_id
        self.caching = "anthropic" in model_id
        self._client = boto3.client(
            "bedrock-runtime",
            region_name=region or os.getenv("AWS_REGION", "us-west-2"),
            config=Config(retries={"max_attempts": 1}, read_timeout=120, connect_timeout=15),
        )

    def _request(self, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None,
                 max_tokens: int) -> dict[str, Any]:
        msgs = copy.deepcopy(messages)
        sys_blocks: list[dict[str, Any]] = [{"text": system}]
        req: dict[str, Any] = {"modelId": self.model, "messages": msgs,
                               "inferenceConfig": {"maxTokens": max_tokens}}
        # No temperature is sent: Claude 5.5 models reject non-default sampling values, and
        # every arm runs at its provider default so that repeats measure real run-to-run variation.
        if tools:
            ts = to_converse_tools(tools)
            if self.caching:
                ts.append({"cachePoint": {"type": "default"}})
            req["toolConfig"] = {"tools": ts}
        if self.caching:
            sys_blocks.append({"cachePoint": {"type": "default"}})
            # In a tool loop, cache the conversation so far: each turn re-reads the previous
            # prefix. A single call (no tools) caches only the system prompt.
            if tools and msgs and msgs[-1]["role"] == "user":
                msgs[-1]["content"].append({"cachePoint": {"type": "default"}})
        req["system"] = sys_blocks
        return req

    def converse(self, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None,
                 *, max_tokens: int = 4000) -> ModelTurn:
        from botocore.exceptions import BotoCoreError, ClientError

        req = self._request(system, messages, tools, max_tokens)
        delay = 1.0
        for attempt in range(10):
            with _sem:
                t0 = time.perf_counter()
                try:
                    resp = self._client.converse(**req)
                except ClientError as exc:
                    code = exc.response.get("Error", {}).get("Code", "")
                    if code in self.RETRYABLE and attempt < 9:
                        err = exc
                    else:
                        raise LLMError(f"{code}: {exc}") from exc
                except BotoCoreError as exc:
                    err = exc  # type: ignore[assignment]
                else:
                    lat = round((time.perf_counter() - t0) * 1000, 1)
                    u = resp.get("usage", {})
                    usage = Usage(int(u.get("inputTokens", 0)), int(u.get("outputTokens", 0)),
                                  int(u.get("cacheReadInputTokens", 0)), int(u.get("cacheWriteInputTokens", 0)))
                    msg = resp["output"]["message"]
                    msg["content"] = [b for b in msg.get("content", []) if "cachePoint" not in b]
                    return ModelTurn(msg, resp.get("stopReason", ""), usage, lat, self.model)
            time.sleep(delay * (0.5 + random.random()))
            delay = min(delay * 2, 30.0)
        raise LLMError(f"retries exhausted: {err}")


# --------------------------------------------------------------------------- replay
class ReplayClient(LLMClient):
    """Serves recorded assistant turns in order. Raises if asked for more turns than recorded."""

    simulated = False

    def __init__(self, turns: list[dict[str, Any]], model: str) -> None:
        self.turns = [ModelTurn.from_dict(t) for t in turns]
        self.model = model
        self.i = 0

    def converse(self, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None,
                 *, max_tokens: int = 4000) -> ModelTurn:
        if self.i >= len(self.turns):
            raise LLMError("replay: no more recorded turns")
        t = self.turns[self.i]
        self.i += 1
        return ModelTurn(copy.deepcopy(t.message), t.stop_reason, t.usage, 0.0, t.model, t.simulated)


# --------------------------------------------------------------------------- scripted
class ScriptedClient(LLMClient):
    """Deterministic stand-in for tests: scans metrics, looks at the top service's metrics,
    then names the service of the highest-scoring metric (or abstains if nothing passes)."""

    simulated = True
    model = "scripted (deterministic test double)"

    def __init__(self, abstain_below: float = 3.0) -> None:
        self.abstain_below = abstain_below
        self._n = 0

    def converse(self, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None,
                 *, max_tokens: int = 4000) -> ModelTurn:
        self._n += 1
        results = [b["toolResult"] for m in messages if m["role"] == "user" for b in m["content"]
                   if "toolResult" in b]
        step = len(results)

        def tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
            return {"role": "assistant", "content": [
                {"text": f"step {step}: call {name}"},
                {"toolUse": {"toolUseId": f"s{step}", "name": name, "input": args}}]}

        if tools and not any(t.get("name") == "scan_anomalies" for t in tools) and step == 0:
            msg = tool("query_metric", {"service": "frontend"})
        elif step == 0:
            msg = tool("scan_anomalies", {"modality": "metrics", "top_k": 5})
        elif step == 1:
            top = _json_of(results[0]).get("top") or []
            svc = top[0]["id"].split(":")[1].split("@")[0].rsplit("_", 1)[0] if top else "frontend"
            msg = tool("query_metric", {"service": svc, "start": -600, "end": 600})
        else:
            q = _json_of(results[-1])
            series = sorted(q.get("series", []), key=lambda s: -(s.get("max_post_alarm_z") or 0))
            best = series[0] if series else None
            if best is None or (best.get("max_post_alarm_z") or 0) < self.abstain_below:
                verdict = {"abstain": True, "confidence": 0.2, "reason": "no metric moved beyond |z|=3"}
            else:
                ind = best["metric"].rsplit("_", 1)[1]
                fault = {"cpu": "cpu", "mem": "mem", "diskio": "disk", "socket": "socket"}.get(ind, "delay")
                verdict = {"abstain": False, "root_cause_service": q["service"], "fault_type": fault,
                           "ranked_services": [q["service"]], "evidence": [best["id"]],
                           "confidence": 0.7, "reason": f"{best['metric']} moved most"}
            msg = tool("submit_verdict", verdict)
        text = json.dumps(msg)
        return ModelTurn(msg, "tool_use", Usage(len(system) // 4 + 50, len(text) // 4), 0.0, self.model, True)


def _json_of(tool_result: dict[str, Any]) -> dict[str, Any]:
    for c in tool_result.get("content", []):
        if "json" in c:
            return c["json"]
        if "text" in c:
            try:
                return json.loads(c["text"])
            except json.JSONDecodeError:
                return {}
    return {}


def make_client(model: str) -> LLMClient:
    if model == "scripted":
        return ScriptedClient()
    return BedrockClient(model)
