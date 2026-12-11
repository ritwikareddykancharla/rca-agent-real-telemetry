"""The investigation agent: a plain tool-calling loop with a structured verdict.

No agent framework: the loop is about 100 lines, and owning it is what makes every model turn
and every tool result recordable for exact replay. Each run produces a trace dict (see
`run_agent`) that holds everything needed to replay it: the system prompt, the first user
message, each model turn as returned, and each tool call with its result.
"""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass
from typing import Any

from .data import FAULT_TYPES, CaseData
from .evidence import check_verdict
from .llm import LLMClient, LLMError, ModelTurn, Usage
from .prompts import AGENT_SYSTEM, AGENT_TASK, FINAL_NUDGE, NO_TOOL_NUDGE, PROMPT_VERSION
from .tools import Toolkit

MAX_TOOL_CALLS = 12
MAX_MODEL_TURNS = 16


@dataclass
class Verdict:
    abstain: bool
    root_cause_service: str | None
    fault_type: str | None
    ranked_services: list[str]
    evidence: list[str]
    confidence: float
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


def parse_verdict(args: dict[str, Any], services: list[str]) -> tuple[Verdict | None, str | None]:
    """Validate submit_verdict arguments. Returns (verdict, None) or (None, error message)."""
    try:
        abstain = bool(args.get("abstain", False))
        conf = float(args.get("confidence", 0.0))
    except (TypeError, ValueError):
        return None, "confidence must be a number"
    conf = min(1.0, max(0.0, conf))
    reason = str(args.get("reason", ""))[:600]
    evidence = [str(e) for e in (args.get("evidence") or []) if isinstance(e, str | int)][:8]
    svc = args.get("root_cause_service")
    svc = str(svc).strip().lower() if svc else None
    fault = args.get("fault_type")
    fault = str(fault).strip().lower() if fault else None
    ranked = [str(s).strip().lower() for s in (args.get("ranked_services") or []) if s]
    if abstain:
        ranked = [s for s in dict.fromkeys(ranked) if s in services][:3]
        return Verdict(True, None, None, ranked, evidence, conf, reason), None
    if svc not in services:
        return None, f"root_cause_service must be one of {services}"
    if fault not in FAULT_TYPES:
        return None, f"fault_type must be one of {list(FAULT_TYPES)}"
    ranked = [s for s in dict.fromkeys([svc, *ranked]) if s in services][:3]
    return Verdict(False, svc, fault, ranked, evidence, conf, reason), None


def _tool_result_block(tool_use_id: str, result: dict[str, Any]) -> dict[str, Any]:
    block: dict[str, Any] = {"toolUseId": tool_use_id,
                             "content": [{"text": json.dumps(result, sort_keys=True, separators=(",", ":"))}]}
    if "error" in result:
        block["status"] = "error"
    return {"toolResult": block}


def run_agent(
    case: CaseData,
    client: LLMClient,
    *,
    arm: str,
    repeat: int = 0,
    disabled_tools: tuple[str, ...] = (),
    fork_from: dict[str, Any] | None = None,
    fork_step: int | None = None,
) -> dict[str, Any]:
    """Run one investigation. With `fork_from` (a recorded trace) and `fork_step`, the first
    `fork_step` model turns and their tool results are taken from the recording (checkpoint)
    and the run continues live from there."""
    tk = Toolkit(case, disabled=disabled_tools)
    services = case.services
    messages: list[dict[str, Any]] = [{"role": "user", "content": [{"text": AGENT_TASK}]}]
    steps: list[dict[str, Any]] = []
    usage = Usage()
    model_ms = 0.0
    n_tool_calls = 0
    verdict: Verdict | None = None
    status = "no_verdict"
    error: str | None = None
    t0 = time.perf_counter()
    recorded = (fork_from or {}).get("steps", [])[: fork_step or 0]

    for turn_i in range(MAX_MODEL_TURNS):
        # The tool list never changes within a run: Claude's thinking blocks are bound to the
        # request's tool list, and changing it mid-run invalidates them. The budget is enforced
        # by refusing further calls instead (see below).
        tools = tk.specs
        from_checkpoint = turn_i < len(recorded)
        try:
            if from_checkpoint:
                turn = ModelTurn.from_dict(recorded[turn_i]["model_turn"])
            else:
                turn = client.converse(AGENT_SYSTEM, messages, tools)
        except LLMError as exc:
            status, error = "error", str(exc)
            break
        if not from_checkpoint:
            usage.add(turn.usage)
            model_ms += turn.latency_ms
        messages.append(turn.message)
        step: dict[str, Any] = {"i": turn_i, "model_turn": turn.to_dict(), "tool_calls": [],
                                "from_checkpoint": from_checkpoint}
        uses = [b["toolUse"] for b in turn.message.get("content", []) if "toolUse" in b]
        if not uses:
            nudge = FINAL_NUDGE if n_tool_calls >= MAX_TOOL_CALLS else NO_TOOL_NUDGE
            messages.append({"role": "user", "content": [{"text": nudge}]})
            step["nudge"] = nudge
            steps.append(step)
            continue
        results = []
        for u in uses:
            name, args = u["name"], u.get("input") or {}
            if name == "submit_verdict":
                v, err = parse_verdict(args, services)
                if v is not None and verdict is None:
                    verdict, status = v, "submitted"
                    res: dict[str, Any] = {"accepted": True}
                else:
                    res = {"error": err or "verdict already submitted"}
                step["tool_calls"].append({"name": name, "args": args, "result": res, "ms": 0.0, "ids": [],
                                           "tool_use_id": u["toolUseId"]})
            elif n_tool_calls >= MAX_TOOL_CALLS:
                res = {"error": "tool budget used up; call submit_verdict"}
                step["tool_calls"].append({"name": name, "args": args, "result": res, "ms": 0.0, "ids": [],
                                           "tool_use_id": u["toolUseId"]})
            else:
                res = tk.call(name, args)
                n_tool_calls += 1
                c = tk.calls[-1]
                step["tool_calls"].append({"name": name, "args": args, "result": res, "ms": c.ms,
                                           "ids": c.ids, "tool_use_id": u["toolUseId"]})
            results.append(_tool_result_block(u["toolUseId"], res))
        steps.append(step)
        if verdict is not None:
            break
        if n_tool_calls >= MAX_TOOL_CALLS:
            results.append({"text": FINAL_NUDGE})
        messages.append({"role": "user", "content": results})

    wall_ms = round((time.perf_counter() - t0) * 1000, 1)
    vd = verdict.to_dict() if verdict else None
    check = None
    if verdict is not None and not verdict.abstain:
        check = check_verdict(case, verdict.evidence, verdict.root_cause_service, tk.returned_ids).to_dict()
    return {
        "run_id": uuid.uuid4().hex[:12],
        "arm": arm,
        "model": client.model,
        "simulated": client.simulated,
        "prompt_version": PROMPT_VERSION,
        "case": case.ref.run_key,
        "variant": case.ref.variant,
        "repeat": repeat,
        "label": {"service": case.ref.service, "fault": case.ref.fault},
        "disabled_tools": list(disabled_tools),
        "first_user_message": AGENT_TASK,
        "steps": steps,
        "verdict": vd,
        "status": status,
        "error": error,
        "evidence_check": check,
        "returned_ids": sorted(tk.returned_ids),
        "n_tool_calls": n_tool_calls,
        "usage": usage.__dict__,
        "cost_usd": round(usage.cost(client.model), 6),
        "model_ms": round(model_ms, 1),
        "wall_ms": wall_ms,
        "forked_at": fork_step,
    }
