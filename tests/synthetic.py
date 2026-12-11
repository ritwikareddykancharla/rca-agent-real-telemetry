"""A small synthetic case for tests and CI (no data download). Not used for any result.

Four services: frontend -> checkoutservice -> paymentservice, plus redis. At t >= 0 the
checkoutservice CPU rises fourfold and its latency doubles; it logs a new error template; its
spans get slower. Everything else is stationary noise with a fixed seed.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from rca_agent.data import CaseData, CaseRef, log_template, template_id

RC = "checkoutservice"


def make_case(fault: str = "cpu", variant: str = "original", seed: int = 7) -> CaseData:
    rng = np.random.default_rng(seed)
    t = np.arange(-600, 600)
    after = t >= 0
    cols: dict[str, np.ndarray] = {"t": t}
    for svc in ("frontend", "checkoutservice", "paymentservice", "redis"):
        cols[f"{svc}_cpu"] = 0.2 + 0.01 * rng.standard_normal(len(t))
        cols[f"{svc}_mem"] = 1e8 + 1e5 * rng.standard_normal(len(t))
        cols[f"{svc}_latency"] = 20 + 0.5 * rng.standard_normal(len(t))
        cols[f"{svc}_workload"] = 10 + 0.3 * rng.standard_normal(len(t))
    cols["redis_diskio"] = np.zeros(len(t))
    cols[f"{RC}_cpu"] = np.where(after, cols[f"{RC}_cpu"] * 4, cols[f"{RC}_cpu"])
    cols[f"{RC}_latency"] = np.where(after, cols[f"{RC}_latency"] * 2, cols[f"{RC}_latency"])
    metrics = pd.DataFrame(cols)

    rows = []
    for s in range(-600, 600, 5):
        rows.append((s, "frontend", f"request served in {rng.integers(5, 30)} ms"))
        rows.append((s, RC, f"placing order for user {rng.integers(1000, 9999)}"))
        if s >= 0:
            rows.append((s, RC, f"payment call timed out after {rng.integers(900, 1100)} ms"))
    logs = pd.DataFrame(rows, columns=["t", "service", "message"])
    logs["tid"] = [template_id(sv, log_template(m)) for sv, m in zip(logs["service"], logs["message"], strict=True)]
    logs = logs.sort_values(["t", "service", "message"], kind="stable").reset_index(drop=True)
    logs["line"] = [f"L{i}" for i in range(len(logs))]
    logs = logs[["t", "service", "tid", "message", "line"]]
    templates: dict[str, dict[str, str]] = {}
    for sv, tid, m in zip(logs["service"], logs["tid"], logs["message"], strict=True):
        templates.setdefault(tid, {"service": sv, "template": log_template(m)})

    sp = []
    for s in range(-600, 600, 2):
        slow = 2.0 if s >= 0 else 1.0
        sp.append((s, "frontend", "hipstershop.CheckoutService/PlaceOrder", 30 * slow + rng.random(), 0))
        sp.append((s, RC, "/hipstershop.CheckoutService/PlaceOrder", 25 * slow + rng.random(), 0))
        sp.append((s, RC, "hipstershop.PaymentService/Charge", 5 + rng.random(), 0))
        sp.append((s, "paymentservice", "/hipstershop.PaymentService/Charge", 4 + rng.random(), 0))
    spans = pd.DataFrame(sp, columns=["t", "service", "operation", "duration_ms", "error"])
    spans["error"] = spans["error"].astype("int8")
    graph = [
        {"caller": "frontend", "callee": RC, "calls": 600},
        {"caller": RC, "callee": "paymentservice", "calls": 600},
    ]
    ref = CaseRef(f"synthetic_{RC}_{fault}_1", RC, fault, 2, 1_700_000_000, "test", variant)
    case = CaseData(ref, metrics, logs, templates, spans, graph)
    if variant == "mask_root_cause":
        from rca_agent.ablation import mask_root_cause

        case = mask_root_cause(case)
    return case
