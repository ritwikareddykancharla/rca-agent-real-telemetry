"""Checkpoint replay.

`replay_trace` re-runs a recorded investigation with the recorded model turns (no model call)
and the live tools, then compares byte for byte: every tool result, the verdict and the
evidence check must come out identical. This is what makes a failing run debuggable after the
fact, and it tests that the tools are deterministic.

`fork_trace` resumes a recorded run from a checkpoint (after model turn n) with a live model:
the first n model turns come from the recording, the tools re-run, and the model takes over
from there. Forking just before the verdict re-samples only the final decision, which separates
"gathered the wrong evidence" from "drew the wrong conclusion from the right evidence".
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import Any

from .agent import run_agent
from .data import CaseData, CaseRef, load_case, load_manifest
from .llm import LLMClient, ReplayClient
from .single_shot import build_summary


def _canon(x: Any) -> str:
    return json.dumps(x, sort_keys=True, separators=(",", ":"))


def ref_for(trace: dict[str, Any]) -> CaseRef:
    base, _, variant = trace["case"].partition("~")
    for r in load_manifest():
        if r.case == base:
            return CaseRef(r.case, r.service, r.fault, r.repetition, r.inject_time, r.split, variant or "original")
    raise KeyError(base)


def replay_trace(trace: dict[str, Any], case_loader: Callable[[CaseRef], CaseData] | None = None) -> dict[str, Any]:
    t0 = time.perf_counter()
    case = case_loader(ref_for(trace)) if case_loader else load_case(ref_for(trace))
    if not trace["steps"] or trace["steps"][0].get("model_turn") is None:
        return {"run_id": trace["run_id"], "identical": False, "reason": "no recorded model turn"}
    if trace["arm"].startswith("single-shot"):
        summary, returned = build_summary(case)
        prompt = "Telemetry summary:\n" + json.dumps(summary, sort_keys=True, separators=(",", ":"))
        same = prompt == trace["first_user_message"] and sorted(returned) == trace["returned_ids"]
        return {"run_id": trace["run_id"], "identical": same, "tool_results": None,
                "reason": "summary identical" if same else "summary differs", "ms": _ms(t0)}
    turns = [s["model_turn"] for s in trace["steps"]]
    out = run_agent(case, ReplayClient(turns, trace["model"]), arm=trace["arm"], repeat=trace["repeat"],
                    disabled_tools=tuple(trace.get("disabled_tools") or ()))
    rec_calls = [(c["name"], _canon(c["args"]), _canon(c["result"])) for s in trace["steps"] for c in s["tool_calls"]]
    new_calls = [(c["name"], _canon(c["args"]), _canon(c["result"])) for s in out["steps"] for c in s["tool_calls"]]
    matches = sum(a == b for a, b in zip(rec_calls, new_calls, strict=False))
    same_verdict = _canon(out["verdict"]) == _canon(trace["verdict"])
    same_check = _canon(out["evidence_check"]) == _canon(trace["evidence_check"])
    identical = matches == len(rec_calls) == len(new_calls) and same_verdict and same_check
    return {
        "run_id": trace["run_id"],
        "identical": identical,
        "tool_results": {"matched": matches, "recorded": len(rec_calls), "replayed": len(new_calls)},
        "verdict_identical": same_verdict,
        "evidence_check_identical": same_check,
        "reason": "identical" if identical else "differs",
        "ms": _ms(t0),
    }


def fork_trace(trace: dict[str, Any], client: LLMClient, at_step: int | None = None, repeat: int = 0) -> dict[str, Any]:
    """Resume from the checkpoint after `at_step` model turns (default: the turn before the
    one that submitted the verdict)."""
    n = len(trace["steps"])
    step = (n - 1) if at_step is None else at_step
    case = load_case(ref_for(trace))
    out = run_agent(case, client, arm=trace["arm"] + "+fork", repeat=repeat,
                    disabled_tools=tuple(trace.get("disabled_tools") or ()), fork_from=trace, fork_step=step)
    out["forked_from_run"] = trace["run_id"]
    return out


def _ms(t0: float) -> float:
    return round((time.perf_counter() - t0) * 1000, 1)
