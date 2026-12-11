"""Single-shot baseline: one model call over a pre-computed telemetry summary.

The summary is built from the same tool code the agent uses (so the numbers and ids match): the
service list, the call graph, the top anomalies of each modality, and the per-metric scores of
the five services with the largest metric anomaly. The model answers once, with no tool calls.
"""

from __future__ import annotations

import json
import re
import time
import uuid
from typing import Any

from .agent import parse_verdict
from .data import CaseData
from .evidence import check_verdict
from .llm import LLMClient, LLMError
from .prompts import PROMPT_VERSION, SINGLE_SHOT_SYSTEM
from .tools import Toolkit


def build_summary(case: CaseData) -> tuple[dict[str, Any], set[str]]:
    tk = Toolkit(case)
    services = tk.call("list_services", {})
    graph = tk.call("get_service_graph", {})
    scans = {m: tk.call("scan_anomalies", {"modality": m, "top_k": k})
             for m, k in (("metrics", 12), ("logs", 8), ("traces", 10))}
    best: dict[str, float] = {}
    for row in tk._scan("metrics"):
        svc = row["id"].split(":", 1)[1].split("@")[0].rsplit("_", 1)[0]
        best[svc] = max(best.get(svc, 0.0), row["score"] or 0.0)
    suspects = sorted(best, key=lambda s: (-best[s], s))[:5]
    per_service = {}
    for s in suspects:
        q = tk.call("query_metric", {"service": s, "start": -600, "end": 600})
        per_service[s] = [{"id": x["id"], "baseline_median": x["baseline_median"],
                           "max_post_alarm_z": x["max_post_alarm_z"]} for x in q["series"]]
    summary = {
        "alarm": services["alarm"],
        "services": [{"service": s["service"], "metrics": s["metrics"]} for s in services["services"]],
        "call_graph": graph["edges"],
        "top_metric_anomalies": scans["metrics"]["top"],
        "top_log_template_anomalies": scans["logs"]["top"],
        "top_trace_anomalies": scans["traces"]["top"],
        "suspect_service_metrics": per_service,
        "note": "score / max_post_alarm_z = largest |robust z| of a 15 s bucket after t=0 vs t<0",
    }
    return summary, set(tk.returned_ids)


def _extract_json(text: str) -> dict[str, Any] | None:
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if not m:
        return None
    try:
        out = json.loads(m.group(0))
    except json.JSONDecodeError:
        return None
    return out if isinstance(out, dict) else None


def run_single_shot(case: CaseData, client: LLMClient, *, arm: str, repeat: int = 0) -> dict[str, Any]:
    t0 = time.perf_counter()
    summary, returned = build_summary(case)
    prompt = "Telemetry summary:\n" + json.dumps(summary, sort_keys=True, separators=(",", ":"))
    messages = [{"role": "user", "content": [{"text": prompt}]}]
    verdict = None
    status, error, turn = "no_verdict", None, None
    try:
        turn = client.converse(SINGLE_SHOT_SYSTEM, messages, None, max_tokens=3000)
        text = "".join(b.get("text", "") for b in turn.message.get("content", []))
        obj = _extract_json(text)
        if obj is None:
            status, error = "parse_error", "reply was not a JSON object"
        else:
            v, err = parse_verdict(obj, case.services)
            if v is None:
                status, error = "invalid_verdict", err
            else:
                verdict, status = v, "submitted"
    except LLMError as exc:
        status, error = "error", str(exc)
    check = None
    if verdict is not None and not verdict.abstain:
        check = check_verdict(case, verdict.evidence, verdict.root_cause_service, returned).to_dict()
    usage = turn.usage if turn else None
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
        "first_user_message": prompt,
        "steps": [{"i": 0, "model_turn": turn.to_dict() if turn else None, "tool_calls": []}],
        "verdict": verdict.to_dict() if verdict else None,
        "status": status,
        "error": error,
        "evidence_check": check,
        "returned_ids": sorted(returned),
        "n_tool_calls": 0,
        "usage": usage.__dict__ if usage else {},
        "cost_usd": round(usage.cost(client.model), 6) if usage else 0.0,
        "model_ms": turn.latency_ms if turn else 0.0,
        "wall_ms": round((time.perf_counter() - t0) * 1000, 1),
    }
