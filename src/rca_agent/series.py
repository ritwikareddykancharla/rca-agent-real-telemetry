"""Evidence identifiers and the bucketed series behind each of them.

Every tool result carries identifiers the agent must cite. An identifier names a series and a
time window, so the evidence check can recompute it from the telemetry without trusting
anything the tool printed or the model wrote:

    metric:<service>_<indicator>@<start>..<end>        e.g. metric:checkoutservice_cpu@0..600
    log:<service>:<template id>@<start>..<end>         a log template's line count per bucket
    line:L<n>                                          one log line (row n of the derived log)
    trace:<service>|op<k>|<stat>@<start>..<end>        stat is p90, err or rate; op<k> is the k-th
                                                       operation of the service in sorted order
    graph:<caller>-><callee>                           a call edge (context, not anomaly evidence)

Times are seconds relative to the alarm.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import pandas as pd

from .data import CaseData
from .stats import bucketize

_WINDOW = re.compile(r"^(?P<body>.+)@(?P<a>-?\d+)\.\.(?P<b>-?\d+)$")
TRACE_STATS = ("p90", "err", "rate")
# gRPC service in an operation name -> service name, e.g. hipstershop.CurrencyService/Convert
_GRPC = re.compile(r"hipstershop\.(\w+)Service/", re.IGNORECASE)


@dataclass(frozen=True)
class EvidenceRef:
    kind: str  # metric | log | line | trace | graph
    raw: str
    key: tuple[str, ...]
    start: int = -600
    end: int = 600

    @property
    def is_anomaly_evidence(self) -> bool:
        return self.kind != "graph"


class BadEvidenceId(ValueError):
    pass


def parse_id(eid: str) -> EvidenceRef:
    eid = str(eid).strip()
    kind, _, rest = eid.partition(":")
    if kind == "line":
        if not re.fullmatch(r"L\d+", rest):
            raise BadEvidenceId(eid)
        return EvidenceRef("line", eid, (rest,))
    if kind == "graph":
        a, sep, b = rest.partition("->")
        if not sep or not a or not b:
            raise BadEvidenceId(eid)
        return EvidenceRef("graph", eid, (a, b))
    m = _WINDOW.match(rest)
    if not m:
        raise BadEvidenceId(eid)
    body, a, b = m["body"], int(m["a"]), int(m["b"])
    if b <= a:
        raise BadEvidenceId(eid)
    if kind == "metric":
        return EvidenceRef("metric", eid, (body,), a, b)
    if kind == "log":
        svc, sep, tid = body.partition(":")
        if not sep:
            raise BadEvidenceId(eid)
        return EvidenceRef("log", eid, (svc, tid), a, b)
    if kind == "trace":
        parts = body.split("|")
        if len(parts) != 3 or parts[2] not in TRACE_STATS:
            raise BadEvidenceId(eid)
        return EvidenceRef("trace", eid, tuple(parts), a, b)
    raise BadEvidenceId(eid)


def metric_id(col: str, a: int, b: int) -> str:
    return f"metric:{col}@{a}..{b}"


def log_id(service: str, tid: str, a: int, b: int) -> str:
    return f"log:{service}:{tid}@{a}..{b}"


def trace_id(service: str, op: str, stat: str, a: int, b: int) -> str:
    return f"trace:{service}|{op}|{stat}@{a}..{b}"


def operations_of(case: CaseData, service: str) -> list[str]:
    key = ("ops", service)
    cache = case.meta.setdefault("_ops", {})
    if key not in cache:
        cache[key] = sorted(case.spans.loc[case.spans["service"] == service, "operation"].unique())
    return cache[key]


def op_alias(case: CaseData, service: str, op: str) -> str:
    return f"op{operations_of(case, service).index(op)}"


def resolve_op(case: CaseData, service: str, alias: str) -> str:
    ops = operations_of(case, service)
    if not alias.startswith("op") or not alias[2:].isdigit() or int(alias[2:]) >= len(ops):
        raise KeyError(f"{service}|{alias}")
    return ops[int(alias[2:])]


def operation_target(op: str) -> str | None:
    m = _GRPC.search(op)
    return f"{m.group(1).lower()}service" if m else None


def services_of(ref: EvidenceRef, case: CaseData) -> set[str]:
    """Services an evidence item is about: its owner, and for a client span the callee."""
    if ref.kind == "metric":
        return {ref.key[0].rsplit("_", 1)[0]}
    if ref.kind == "log":
        return {ref.key[0]}
    if ref.kind == "trace":
        out = {ref.key[0]}
        try:
            tgt = operation_target(resolve_op(case, ref.key[0], ref.key[1]))
        except KeyError:
            tgt = None
        if tgt:
            out.add(tgt)
        return out
    if ref.kind == "graph":
        return set(ref.key)
    if ref.kind == "line":
        row = case.logs[case.logs["line"] == ref.key[0]]
        return set(row["service"]) if not row.empty else set()
    return set()


def metric_buckets(case: CaseData, col: str) -> pd.Series:
    if col not in case.metrics.columns or col == "t":
        raise KeyError(col)
    return bucketize(case.metrics["t"].to_numpy(), case.metrics[col].to_numpy(), "mean")


def log_buckets(case: CaseData, service: str, tid: str) -> pd.Series:
    sel = case.logs[(case.logs["service"] == service) & (case.logs["tid"] == tid)]
    if sel.empty and tid not in case.templates:
        raise KeyError(f"{service}:{tid}")
    return bucketize(sel["t"].to_numpy(), None, "count")


def trace_buckets(case: CaseData, service: str, op: str, stat: str) -> pd.Series:
    """`op` is an alias (op<k>) or a full operation name."""
    if op.startswith("op") and op[2:].isdigit():
        op = resolve_op(case, service, op)
    sel = case.spans[(case.spans["service"] == service) & (case.spans["operation"] == op)]
    if sel.empty:
        raise KeyError(f"{service}|{op}")
    t = sel["t"].to_numpy()
    if stat == "rate":
        return bucketize(t, None, "count")
    if stat == "p90":
        return bucketize(t, sel["duration_ms"].to_numpy(), "p90")
    return bucketize(t, sel["error"].to_numpy(), "error_rate")


def buckets_for(case: CaseData, ref: EvidenceRef) -> pd.Series:
    if ref.kind == "metric":
        return metric_buckets(case, ref.key[0])
    if ref.kind == "log":
        return log_buckets(case, *ref.key)
    if ref.kind == "trace":
        return trace_buckets(case, *ref.key)
    raise KeyError(ref.kind)
