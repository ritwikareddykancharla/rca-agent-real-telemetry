"""Read-only investigation tools over one case's telemetry.

Every tool returns JSON-serialisable data. Anything the agent may cite carries an `id` (see
`series.py`), and every id returned is recorded in `returned_ids`, which the evidence check
uses to reject identifiers the model invented. Outputs are rounded and sorted so that the same
call on the same case always returns the same bytes (needed for replay).
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from .data import FAULT_TYPES, CaseData
from .series import (
    TRACE_STATS,
    log_buckets,
    log_id,
    metric_buckets,
    metric_id,
    op_alias,
    operation_target,
    trace_buckets,
    trace_id,
)
from .stats import BUCKET_S, judge_window, relative_change, series_score, zscores

MAX_TOP_K = 15
LOG_EXAMPLE_CHARS = 160


def _r(x: float, nd: int = 3) -> float | None:
    if x is None or (isinstance(x, float) and (np.isnan(x) or np.isinf(x))):
        return None
    return float(round(float(x), nd))


def _snap(start: Any, end: Any) -> tuple[int, int]:
    a = int(float(start)) if start is not None else -600
    b = int(float(end)) if end is not None else 600
    a = max(-600, min(585, a))
    b = max(a + BUCKET_S, min(600, b))
    a = (a // BUCKET_S) * BUCKET_S
    b = -((-b) // BUCKET_S) * BUCKET_S
    return a, b


TOOL_SPECS: list[dict[str, Any]] = [
    {
        "name": "list_services",
        "description": "List the services in the system with the telemetry available for each "
        "(metric indicators, log line count, trace span count). Call this first.",
        "input_schema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "get_service_graph",
        "description": "Caller -> callee edges observed in the traces, with call counts. "
        "Ids look like graph:frontend->checkoutservice.",
        "input_schema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "scan_anomalies",
        "description": "Rank series of one modality by how far they move after the alarm "
        "(largest robust z-score of a 15 s bucket against the pre-alarm baseline). "
        "modality is metrics, logs or traces. Returns ids for the window [0, 600).",
        "input_schema": {
            "type": "object",
            "properties": {
                "modality": {"type": "string", "enum": ["metrics", "logs", "traces"]},
                "top_k": {"type": "integer", "minimum": 1, "maximum": MAX_TOP_K},
            },
            "required": ["modality"],
        },
    },
    {
        "name": "query_metric",
        "description": "Metric series of one service over a time window, in 12 averaged points, "
        "with the baseline median and the largest post-alarm robust z. Indicators are cpu, mem, "
        "diskio, socket, workload, error, latency (p90). Omit indicator for all of the service's "
        "metrics. Times are seconds relative to the alarm, from -600 to 600.",
        "input_schema": {
            "type": "object",
            "properties": {
                "service": {"type": "string"},
                "indicator": {"type": "string"},
                "start": {"type": "integer"},
                "end": {"type": "integer"},
            },
            "required": ["service"],
        },
    },
    {
        "name": "search_logs",
        "description": "Log lines grouped by template (numbers and ids masked), with lines per "
        "minute before and after the alarm inside the window, an id per template and up to two "
        "example line ids from after the alarm. Optional service and regex pattern filters.",
        "input_schema": {
            "type": "object",
            "properties": {
                "service": {"type": "string"},
                "pattern": {"type": "string"},
                "start": {"type": "integer"},
                "end": {"type": "integer"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 12},
            },
            "required": [],
        },
    },
    {
        "name": "trace_stats",
        "description": "Per-operation span statistics for one service before and after the "
        "alarm inside the window: requests per minute, error share, p50 and p90 duration (ms). "
        "Ids are given for p90, err and rate. Client spans of a caller name the callee's gRPC "
        "method, so a slow dependency shows up on its callers too.",
        "input_schema": {
            "type": "object",
            "properties": {
                "service": {"type": "string"},
                "start": {"type": "integer"},
                "end": {"type": "integer"},
            },
            "required": ["service"],
        },
    },
    {
        "name": "submit_verdict",
        "description": "Finish the investigation. Either name the root-cause service and fault "
        "type and cite evidence ids returned by the other tools, or abstain.",
        "input_schema": {
            "type": "object",
            "properties": {
                "abstain": {"type": "boolean"},
                "root_cause_service": {"type": "string"},
                "fault_type": {"type": "string", "enum": list(FAULT_TYPES)},
                "ranked_services": {"type": "array", "items": {"type": "string"}, "maxItems": 3},
                "evidence": {"type": "array", "items": {"type": "string"}, "maxItems": 8},
                "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                "reason": {"type": "string"},
            },
            "required": ["abstain", "confidence", "reason"],
        },
    },
]

INVESTIGATION_TOOLS = [t["name"] for t in TOOL_SPECS if t["name"] != "submit_verdict"]


@dataclass
class ToolCall:
    name: str
    args: dict[str, Any]
    result: dict[str, Any]
    ms: float
    ids: list[str] = field(default_factory=list)


class Toolkit:
    def __init__(self, case: CaseData, disabled: tuple[str, ...] = ()) -> None:
        self.case = case
        self.disabled = set(disabled)
        self.returned_ids: set[str] = set()
        self.calls: list[ToolCall] = []
        self._scan_cache: dict[str, list[dict[str, Any]]] = {}

    @property
    def specs(self) -> list[dict[str, Any]]:
        return [s for s in TOOL_SPECS if s["name"] not in self.disabled]

    # ------------------------------------------------------------------ dispatch
    def call(self, name: str, args: dict[str, Any] | None) -> dict[str, Any]:
        args = dict(args or {})
        t0 = time.perf_counter()
        fn = getattr(self, f"_t_{name}", None)
        if fn is None or name in self.disabled or name == "submit_verdict":
            result: dict[str, Any] = {"error": f"unknown tool {name!r}"}
        else:
            try:
                result = fn(**args)
            except TypeError as exc:
                result = {"error": f"bad arguments: {exc}"}
            except (KeyError, ValueError, re.error) as exc:
                result = {"error": str(exc)}
        ids = sorted(_collect_ids(result))
        self.returned_ids.update(ids)
        self.calls.append(ToolCall(name, args, result, round((time.perf_counter() - t0) * 1000, 2), ids))
        return result

    # ------------------------------------------------------------------ tools
    def _t_list_services(self) -> dict[str, Any]:
        c = self.case
        out = []
        lines = c.logs.groupby("service").size().to_dict()
        spans = c.spans.groupby("service").size().to_dict()
        for s in c.services:
            out.append({
                "service": s,
                "metrics": [m.rsplit("_", 1)[1] for m in c.metric_names(s)],
                "log_lines": int(lines.get(s, 0)),
                "spans": int(spans.get(s, 0)),
            })
        return {
            "system": "Online Boutique (microservice demo shop)",
            "alarm": "An alert fired at t=0. Telemetry covers t=-600..600 s; -600..0 is the baseline.",
            "services": out,
        }

    def _t_get_service_graph(self) -> dict[str, Any]:
        edges = [
            {"id": f"graph:{e['caller']}->{e['callee']}", "caller": e["caller"], "callee": e["callee"],
             "calls": e["calls"]}
            for e in self.case.graph
        ]
        return {"edges": edges}

    def _scan(self, modality: str) -> list[dict[str, Any]]:
        if modality in self._scan_cache:
            return self._scan_cache[modality]
        c = self.case
        rows: list[dict[str, Any]] = []
        if modality == "metrics":
            for col in c.metric_names():
                b = metric_buckets(c, col)
                wv = judge_window(b, 0, 600)
                rows.append({"id": metric_id(col, 0, 600), "score": series_score(b),
                             "direction": wv.direction, "median_change_pct": relative_change(b)})
        elif modality == "logs":
            for (svc, tid), _ in c.logs.groupby(["service", "tid"]):
                b = log_buckets(c, svc, tid)
                wv = judge_window(b, 0, 600, new_if_absent=True)
                rows.append({"id": log_id(svc, tid, 0, 600), "score": series_score(b),
                             "direction": wv.direction, "median_change_pct": relative_change(b),
                             "template": c.templates.get(tid, {}).get("template", "")[:100]})
        elif modality == "traces":
            for (svc, op), _ in c.spans.groupby(["service", "operation"]):
                for stat in TRACE_STATS:
                    b = trace_buckets(c, svc, op, stat)
                    wv = judge_window(b, 0, 600)
                    rows.append({"id": trace_id(svc, op_alias(c, svc, op), stat, 0, 600),
                                 "score": series_score(b), "direction": wv.direction,
                                 "median_change_pct": relative_change(b), "operation": op})
        else:
            raise ValueError("modality must be metrics, logs or traces")
        for r in rows:
            r["score"] = _r(min(r["score"], 1e6), 2)
        rows.sort(key=lambda r: (-(r["score"] or 0), r["id"]))
        self._scan_cache[modality] = rows
        return rows

    def _t_scan_anomalies(self, modality: str, top_k: int = 10) -> dict[str, Any]:
        k = max(1, min(MAX_TOP_K, int(top_k)))
        rows = self._scan(modality)
        return {"modality": modality, "window": [0, 600], "n_series": len(rows), "top": rows[:k],
                "note": "score = largest |robust z| of a 15 s bucket after the alarm; median_change_pct = "
                        "change of the post-alarm median bucket vs the baseline median (null if baseline is 0)"}

    def _t_query_metric(self, service: str, indicator: str | None = None, start: int = -600,
                        end: int = 600) -> dict[str, Any]:
        c = self.case
        a, b = _snap(start, end)
        cols = c.metric_names(service)
        if indicator:
            cols = [x for x in cols if x.rsplit("_", 1)[1] == indicator.strip().lower()]
        if not cols:
            raise KeyError(f"no metric for service={service!r} indicator={indicator!r}; "
                           f"available: {sorted(c.metric_names(service)) or 'none for this service'}")
        out = []
        for col in cols:
            bk = metric_buckets(c, col)
            z = zscores(bk)
            win = bk[(bk.index >= a) & (bk.index < b)]
            n = 12
            step = max(BUCKET_S, ((b - a) // n // BUCKET_S) * BUCKET_S)
            pts = []
            for s0 in range(a, b, step):
                seg = win[(win.index >= s0) & (win.index < s0 + step)]
                pts.append([s0, _r(seg.mean(), 4)])
            post = z[(z.index >= max(a, 0)) & (z.index < b)].dropna()
            base = bk[bk.index < 0]
            out.append({
                "id": metric_id(col, a, b),
                "metric": col,
                "baseline_median": _r(base.median(), 4),
                "points": pts,
                "max_post_alarm_z": _r(post.abs().max(), 2) if not post.empty else None,
            })
        return {"service": service, "window": [a, b], "series": out}

    def _t_search_logs(self, service: str | None = None, pattern: str | None = None, start: int = -600,
                       end: int = 600, limit: int = 8) -> dict[str, Any]:
        c = self.case
        a, b = _snap(start, end)
        df = c.logs[(c.logs["t"] >= a) & (c.logs["t"] < b)]
        if service:
            df = df[df["service"] == service]
        if pattern:
            rx = re.compile(pattern, re.IGNORECASE)
            df = df[df["message"].map(lambda m: bool(rx.search(m)))]
        if df.empty:
            return {"window": [a, b], "templates": [], "note": "no matching log lines"}
        pre_min = max(0, min(b, 0) - a) / 60.0
        post_min = max(0, b - max(a, 0)) / 60.0
        groups = []
        for (svc, tid), g in df.groupby(["service", "tid"]):
            pre = int((g["t"] < 0).sum())
            post = int((g["t"] >= 0).sum())
            ex = g[g["t"] >= 0].head(2)
            groups.append({
                "id": log_id(svc, tid, a, b),
                "service": svc,
                "template": c.templates.get(tid, {}).get("template", "")[:LOG_EXAMPLE_CHARS],
                "per_min_before": _r(pre / pre_min, 2) if pre_min else None,
                "per_min_after": _r(post / post_min, 2) if post_min else None,
                "examples": [{"id": f"line:{r.line}", "t": int(r.t), "message": str(r.message)[:LOG_EXAMPLE_CHARS]}
                             for r in ex.itertuples()],
            })

        def change(g: dict[str, Any]) -> float:
            pb, pa = g["per_min_before"] or 0.0, g["per_min_after"] or 0.0
            return abs(pa - pb) / (pb + 1.0)

        groups.sort(key=lambda g: (-change(g), g["id"]))
        k = max(1, min(12, int(limit)))
        return {"window": [a, b], "n_templates": len(groups), "templates": groups[:k],
                "note": "sorted by relative change in rate across the alarm"}

    def _t_trace_stats(self, service: str, start: int = -600, end: int = 600) -> dict[str, Any]:
        c = self.case
        a, b = _snap(start, end)
        df = c.spans[(c.spans["service"] == service) & (c.spans["t"] >= a) & (c.spans["t"] < b)]
        if df.empty:
            raise KeyError(f"no spans for service {service!r} (some services are not traced)")
        pre_min = max(0, min(b, 0) - a) / 60.0
        post_min = max(0, b - max(a, 0)) / 60.0
        ops = []
        for op, g in df.groupby("operation"):
            pre, post = g[g["t"] < 0], g[g["t"] >= 0]

            def st(x: Any, n: float) -> list[float | None]:
                if x.empty:
                    return [0.0, None, None, None]
                return [_r(len(x) / n, 1) if n else None, _r(100 * x["error"].mean(), 2),
                        _r(x["duration_ms"].quantile(0.5), 2), _r(x["duration_ms"].quantile(0.9), 2)]

            alias = op_alias(c, service, op)
            ops.append({
                "op": alias,
                "operation": op,
                "calls_service": operation_target(op),
                "before": st(pre, pre_min),
                "after": st(post, post_min),
                "ids": {s: trace_id(service, alias, s, a, b) for s in TRACE_STATS},
            })
        ops.sort(key=lambda o: int(o["op"][2:]))
        return {"service": service, "window": [a, b],
                "columns": ["per_min", "err_pct", "p50_ms", "p90_ms"], "operations": ops[:16]}


def _collect_ids(obj: Any) -> set[str]:
    out: set[str] = set()
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == "id" and isinstance(v, str):
                out.add(v)
            elif k == "ids" and isinstance(v, dict):
                out.update(x for x in v.values() if isinstance(x, str))
            else:
                out |= _collect_ids(v)
    elif isinstance(obj, list):
        for v in obj:
            out |= _collect_ids(v)
    return out
