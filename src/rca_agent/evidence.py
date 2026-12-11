"""Programmatic check of the evidence a verdict cites.

Each cited identifier is checked three ways:

1. it parses and names telemetry that exists in the case;
2. it was returned by a tool during this run (a model cannot cite an identifier it made up,
   even a well-formed one);
3. for anomaly evidence (metric, log, line, trace), the cited window is anomalous relative to
   the pre-alarm baseline (`stats.judge_window`). A log line is anomalous when it is at or
   after the alarm and its template is anomalous over [0, 600).

A verdict's evidence holds when it cites at least one anomaly item and every cited item
passes all three checks. Abstentions are not scored here.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import asdict, dataclass, field

from .data import CaseData
from .series import BadEvidenceId, buckets_for, log_buckets, parse_id, services_of
from .stats import judge_window


@dataclass
class ItemCheck:
    id: str
    exists: bool
    returned_by_tool: bool
    anomalous: bool | None  # None for graph edges (context, not anomaly evidence)
    services: list[str]
    reason: str
    max_abs_z: float = 0.0

    @property
    def ok(self) -> bool:
        return self.exists and self.returned_by_tool and self.anomalous is not False


@dataclass
class VerdictCheck:
    items: list[ItemCheck] = field(default_factory=list)
    holds: bool = False
    cites_anomaly: bool = False
    on_named_service: bool = False
    reason: str = ""

    def to_dict(self) -> dict:
        d = asdict(self)
        d["items"] = [asdict(i) | {"ok": i.ok} for i in self.items]
        return d


def check_item(case: CaseData, eid: str, returned: set[str] | None) -> ItemCheck:
    seen = True if returned is None else eid in returned
    try:
        ref = parse_id(eid)
    except BadEvidenceId:
        return ItemCheck(eid, False, seen, False, [], "identifier does not parse")
    svcs = sorted(services_of(ref, case))
    if ref.kind == "graph":
        exists = any(e["caller"] == ref.key[0] and e["callee"] == ref.key[1] for e in case.graph)
        return ItemCheck(eid, exists, seen, None, svcs, "call edge" if exists else "no such call edge")
    if ref.kind == "line":
        row = case.logs[case.logs["line"] == ref.key[0]]
        if row.empty:
            return ItemCheck(eid, False, seen, False, svcs, "no such log line in the case window")
        r = row.iloc[0]
        if int(r["t"]) < 0:
            return ItemCheck(eid, True, seen, False, svcs, "log line is before the alarm")
        wv = judge_window(log_buckets(case, r["service"], r["tid"]), 0, 600, new_if_absent=True)
        return ItemCheck(eid, True, seen, wv.anomalous, svcs, f"template: {wv.reason}", wv.max_abs_z)
    try:
        b = buckets_for(case, ref)
    except KeyError:
        return ItemCheck(eid, False, seen, False, svcs, "no such series in the case")
    wv = judge_window(b, ref.start, ref.end, new_if_absent=ref.kind == "log")
    return ItemCheck(eid, True, seen, wv.anomalous, svcs, wv.reason, wv.max_abs_z)


def check_verdict(
    case: CaseData, evidence: Iterable[str], named_service: str | None, returned: set[str] | None
) -> VerdictCheck:
    items = [check_item(case, e, returned) for e in dict.fromkeys(evidence)]
    out = VerdictCheck(items=items)
    anomaly_items = [i for i in items if i.anomalous is not None]
    out.cites_anomaly = bool(anomaly_items)
    out.on_named_service = bool(named_service) and any(
        named_service in i.services and i.ok for i in anomaly_items
    )
    if not items:
        out.reason = "no evidence cited"
    elif not anomaly_items:
        out.reason = "only context (graph) evidence cited"
    elif not all(i.ok for i in items):
        bad = [i for i in items if not i.ok]
        out.reason = f"{len(bad)} of {len(items)} cited items fail: " + "; ".join(
            f"{i.id}: {'not returned by any tool' if not i.returned_by_tool else i.reason}" for i in bad[:3]
        )
    else:
        out.holds = True
        out.reason = "every cited item exists, was returned by a tool, and is anomalous"
    return out
