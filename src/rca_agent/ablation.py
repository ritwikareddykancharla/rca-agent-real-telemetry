"""Ablation: delete the decisive signal of a case.

`mask_root_cause` removes every post-alarm signal that belongs to or names the root-cause
service and puts that service's own pre-alarm telemetry in its place, shifted forward by
600 s. Nothing is synthesised: the replacement is the same service's recorded baseline.

Removed, for t >= 0:
- the root-cause service's metric columns (replaced by its values at t - 600);
- its log lines (replaced by its pre-alarm lines, times shifted by +600, new line ids);
- its spans, and callers' client spans whose operation names its gRPC service (replaced by
  the pre-alarm spans of the same service/operation, shifted by +600).

Symptoms on other services (for example the frontend's overall latency) are left alone. The
root cause can no longer be supported by anomalous evidence on that service, so the expected
behaviour is to abstain; naming any service counts as a wrong answer on this set.
"""

from __future__ import annotations

import pandas as pd

from .data import HALF_WINDOW_S, CaseData
from .series import operation_target


def mask_root_cause(case: CaseData) -> CaseData:
    svc = case.ref.service
    shift = HALF_WINDOW_S

    m = case.metrics.copy()
    cols = [c for c in m.columns if c != "t" and c.rsplit("_", 1)[0] == svc]
    pre = m[m["t"] < 0].set_index("t")[cols]
    post_mask = m["t"] >= 0
    src_t = m.loc[post_mask, "t"] - shift
    m.loc[post_mask, cols] = pre.reindex(src_t.to_numpy()).to_numpy()

    logs = case.logs
    keep = ~((logs["service"] == svc) & (logs["t"] >= 0))
    moved = logs[(logs["service"] == svc) & (logs["t"] < 0)].copy()
    moved["t"] = moved["t"] + shift
    base_n = 10_000_000
    moved["line"] = [f"L{base_n + i}" for i in range(len(moved))]
    logs2 = pd.concat([logs[keep], moved], ignore_index=True)
    logs2 = logs2.sort_values(["t", "service", "message"], kind="stable").reset_index(drop=True)

    sp = case.spans
    names = sp["operation"].map(operation_target)
    owned = (sp["service"] == svc) | (names == svc)
    keep_s = ~(owned & (sp["t"] >= 0))
    moved_s = sp[owned & (sp["t"] < 0)].copy()
    moved_s["t"] = moved_s["t"] + shift
    sp2 = pd.concat([sp[keep_s], moved_s], ignore_index=True)
    sp2 = sp2.sort_values(["t", "service", "operation"], kind="stable").reset_index(drop=True)

    return CaseData(ref=case.ref, metrics=m, logs=logs2, templates=case.templates, spans=sp2,
                    graph=case.graph, meta={"masked_service": svc})
