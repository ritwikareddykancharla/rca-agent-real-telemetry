"""Statistical baseline: BARO, run from RCAEval's own code (pinned commit 3c3e25f).

`RCAEval.e2e.baro.baro` is called on the metrics exactly as RCAEval's main.py prepares them for
RE2-OB with the default --length 20: p50 latency dropped, p90 latency renamed `*_latency`, inf
and NaN forward-filled then zero-filled, 600 rows (10 min) each side of the injection time.

BARO ranks metric columns. Services are ranked by the first appearance of any of their columns.
BARO has no fault-type output; for comparison the top column of the top service is mapped to a
fault type (cpu->cpu, mem->mem, diskio->disk, socket->socket, latency->delay, error and
workload->loss). That mapping is ours, not part of BARO.

`BARO + threshold` abstains when the top score is below a threshold chosen on the development
split, which gives the statistical method the same option to decline that the agent has.
"""

from __future__ import annotations

import time
import warnings
from typing import Any

import pandas as pd

from .data import CaseData

INDICATOR_TO_FAULT = {"cpu": "cpu", "mem": "mem", "diskio": "disk", "socket": "socket",
                      "latency": "delay", "error": "loss", "workload": "loss"}


def run_baro(case: CaseData, drop_extra: bool = False) -> dict[str, Any]:
    """BARO on metrics. With `drop_extra`, RCAEval's own `drop_extra` preprocessing removes the
    redis and frontend-external columns first (infrastructure that is not a candidate)."""
    warnings.filterwarnings("ignore")
    from RCAEval.e2e.baro import baro  # imported lazily: the package import takes several seconds
    from RCAEval.io.time_series import drop_extra as rcaeval_drop_extra

    t0 = time.perf_counter()
    m = case.metrics.copy()
    inject = case.ref.inject_time
    df = m.rename(columns={"t": "time"})
    df["time"] = df["time"] + inject
    df = pd.concat([df[df["time"] < inject].tail(600), df[df["time"] >= inject].head(600)],
                   ignore_index=True)
    if drop_extra:
        df = rcaeval_drop_extra(df)
    out = baro(df, inject, dataset="re2-ob")
    ranks: list[str] = list(out["ranks"])
    scores: dict[str, float] = {k: float(v) for k, v in out.get("scores", {}).items()}
    services: list[str] = []
    for col in ranks:
        s = col.rsplit("_", 1)[0]
        if s not in services:
            services.append(s)
    top_col = ranks[0] if ranks else None
    fault = INDICATOR_TO_FAULT.get(top_col.rsplit("_", 1)[1], "delay") if top_col else None
    return {
        "ranks": ranks[:20],
        "scores_top": {c: round(scores.get(c, 0.0), 3) for c in ranks[:20]},
        "ranked_services": services,
        "top_service": services[0] if services else None,
        "top_score": float(scores.get(top_col, 0.0)) if top_col else 0.0,
        "fault_type": fault,
        "evidence": [f"metric:{top_col}@0..600"] if top_col else [],
        "ms": round((time.perf_counter() - t0) * 1000, 1),
    }


def _norm(col: str) -> str:
    from .data import norm_service

    return norm_service(col.split("_", 1)[0])


def run_mmbaro(case: CaseData, drop_extra: bool = False) -> dict[str, Any]:
    """Multi-source BARO (RCAEval `mmbaro`) over metrics, log template counts and trace series.

    The log and trace series are built with RCAEval's own `RCAEval.convert.derive.log_series`
    (Drain3 templates) and `trace_series` (error spans and slow spans per operation, 15 s bins)
    from the case's log lines and spans, then windowed as main.py does (40 bins each side)."""
    warnings.filterwarnings("ignore")
    import logging

    logging.getLogger("drain3").setLevel(logging.ERROR)
    from RCAEval.convert.derive import log_series, trace_series
    from RCAEval.e2e.baro import mmbaro
    from RCAEval.io.time_series import drop_extra as rcaeval_drop_extra

    t0 = time.perf_counter()
    inject = case.ref.inject_time
    m = case.metrics.rename(columns={"t": "time"}).copy()
    m["time"] = m["time"] + inject
    m = pd.concat([m[m["time"] < inject].tail(600), m[m["time"] >= inject].head(600)], ignore_index=True)

    logs = pd.DataFrame({
        "timestamp": (case.logs["t"].astype("int64") + inject) * 1_000_000_000,
        "container_name": case.logs["service"],
        "message": case.logs["message"],
    })
    logts, _, _ = log_series(logs)
    sp = case.spans
    traces = pd.DataFrame({
        "serviceName": sp["service"],
        "methodName": None,
        "operationName": sp["operation"],
        "startTime": (sp["t"].astype("int64") + inject) * 1_000_000,
        "duration": (sp["duration_ms"] * 1000).round().astype("int64"),
        "statusCode": sp["error"].astype("int64"),
    })
    err, lat = trace_series(traces, inject)

    def win(df: pd.DataFrame) -> pd.DataFrame:
        a = df[df["time"] < inject].tail(40)
        b = df[df["time"] >= inject].head(40)
        return pd.concat([a, b], ignore_index=True)

    logts = win(logts)
    if drop_extra:
        m = rcaeval_drop_extra(m)
        logts = rcaeval_drop_extra(logts)
    data = {"metric": m, "logts": logts, "tracets_err": win(err), "tracets_lat": win(lat)}
    out = mmbaro(data, inject_time=inject, dataset="re2-ob")
    ranks: list[str] = list(out["ranks"])
    services: list[str] = []
    for col in ranks:
        s = _norm(col)
        if s not in services:
            services.append(s)
    top_metric = next((c for c in ranks if c in m.columns), None)
    top_col = ranks[0] if ranks else None
    ind = top_col.rsplit("_", 1)[1] if top_col and top_col in m.columns else "latency"
    return {
        "ranks": ranks[:20],
        "ranked_services": services,
        "top_service": services[0] if services else None,
        "top_score": _mm_top_score(data, top_col, inject),
        "fault_type": INDICATOR_TO_FAULT.get(ind, "delay"),
        "evidence": [f"metric:{top_metric}@0..600"] if top_metric else [],
        "ms": round((time.perf_counter() - t0) * 1000, 1),
    }


def _mm_top_score(data: dict[str, pd.DataFrame], col: str | None, inject: int) -> float:
    """Recompute the robust z behind mmbaro's top entry (mmbaro returns ranks only)."""
    from sklearn.preprocessing import RobustScaler

    if col is None:
        return 0.0
    for key in ("metric", "logts", "tracets_err", "tracets_lat"):
        df = data[key]
        if col in df.columns:
            if key == "metric":
                df = df.iloc[::15, :]
            a = df[df["time"] < inject][col].to_numpy(dtype=float).reshape(-1, 1)
            b = df[df["time"] >= inject][col].to_numpy(dtype=float).reshape(-1, 1)
            if key == "metric" and col.endswith("_mem"):
                a, b = a / 1e6, b / 1e6
            return float(RobustScaler().fit(a).transform(b).max())
    return 0.0
