"""Scoring of runs, with uncertainty.

A run is one investigation of one case (original or ablated) by one arm. Per run:

- top1: answered and the named service equals the label (original cases only);
- top3: the label is in ranked_services (an abstention scores 0 on both);
- fault: answered and the named fault type equals the label;
- evidence_holds: answered and every cited item passed the evidence check;
- abstained.

On ablated cases the correct behaviour is to abstain. Abstention precision and recall pool the
original test cases (should answer) and the ablated test cases (should abstain).

Intervals are 95% percentile bootstrap intervals over cases (runs of the same case are kept
together), 2,000 resamples with a fixed seed. Paired differences resample the same cases for
both arms.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Sequence
from typing import Any

import numpy as np

N_BOOT = 2000
SEED = 20261211


def run_row(run: dict[str, Any]) -> dict[str, Any]:
    v = run.get("verdict")
    label = run["label"]
    ablated = run.get("variant", "original") != "original"
    answered = bool(v) and not v.get("abstain")
    abstained = bool(v) and bool(v.get("abstain"))
    ranked = (v or {}).get("ranked_services") or []
    chk = run.get("evidence_check") or {}
    named = (v or {}).get("root_cause_service")
    return {
        "case": run["case"],
        "base_case": run["case"].split("~")[0],
        "arm": run["arm"],
        "repeat": run.get("repeat", 0),
        "ablated": ablated,
        "answered": answered,
        "abstained": abstained,
        "no_verdict": v is None,
        "named": named if answered else ("ABSTAIN" if abstained else "NONE"),
        "top1": (not ablated) and answered and named == label["service"],
        "top3": (not ablated) and answered and label["service"] in ranked[:3],
        "fault": (not ablated) and answered and (v or {}).get("fault_type") == label["fault"],
        "evidence_holds": answered and bool(chk.get("holds")),
        "evidence_on_named": answered and bool(chk.get("on_named_service")),
        "cited": len((v or {}).get("evidence") or []),
        "named_label_on_ablation": ablated and answered and named == label["service"],
        "confidence": float((v or {}).get("confidence") or 0.0),
        "cost_usd": float(run.get("cost_usd") or 0.0),
        "wall_ms": float(run.get("wall_ms") or 0.0),
        "n_tool_calls": int(run.get("n_tool_calls") or 0),
        "input_tokens": int((run.get("usage") or {}).get("input_tokens", 0)),
        "output_tokens": int((run.get("usage") or {}).get("output_tokens", 0)),
        "cache_read_tokens": int((run.get("usage") or {}).get("cache_read_tokens", 0)),
        "fault_label": label["fault"],
        "status": run.get("status"),
    }


def _by_case(rows: Sequence[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        out[r["case"]].append(r)
    return dict(sorted(out.items()))


def boot_ci(groups: list[list[float]], stat: Callable[[list[list[float]]], float] | None = None,
            seed: int = SEED) -> tuple[float, float, float]:
    """Mean of per-case means (or a custom statistic) with a case-level bootstrap interval."""
    if not groups:
        return (float("nan"),) * 3  # type: ignore[return-value]

    def default(gs: list[list[float]]) -> float:
        return float(np.mean([np.mean(g) for g in gs]))

    f = stat or default
    rng = np.random.default_rng(seed)
    n = len(groups)
    point = f(groups)
    bs = [f([groups[i] for i in rng.integers(0, n, n)]) for _ in range(N_BOOT)]
    lo, hi = np.nanpercentile(bs, [2.5, 97.5])
    return float(point), float(lo), float(hi)


def mean_ci(rows: Sequence[dict[str, Any]], key: str, where: Callable[[dict[str, Any]], bool] = lambda r: True
            ) -> dict[str, Any]:
    groups = [[float(r[key]) for r in rs if where(r)] for rs in _by_case(rows).values()]
    groups = [g for g in groups if g]
    p, lo, hi = boot_ci(groups)
    return {"mean": p, "lo": lo, "hi": hi, "n_cases": len(groups), "n_runs": sum(len(g) for g in groups)}


def abstention_pr(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Precision and recall of abstaining, pooling original (should answer) and ablated
    (should abstain) runs, bootstrapped over base cases."""
    by_base: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        by_base[r["base_case"]].append(r)
    groups = list(by_base.values())

    def prec(gs: list[list[dict[str, Any]]]) -> float:
        tp = sum(r["abstained"] and r["ablated"] for g in gs for r in g)
        fp = sum(r["abstained"] and not r["ablated"] for g in gs for r in g)
        return tp / (tp + fp) if tp + fp else float("nan")

    def rec(gs: list[list[dict[str, Any]]]) -> float:
        tp = sum(r["abstained"] and r["ablated"] for g in gs for r in g)
        pos = sum(r["ablated"] for g in gs for r in g)
        return tp / pos if pos else float("nan")

    out = {}
    for name, f in (("precision", prec), ("recall", rec)):
        p, lo, hi = boot_ci(groups, f)  # type: ignore[arg-type]
        out[name] = {"mean": p, "lo": lo, "hi": hi}
    out["abstained_on_ablated"] = sum(r["abstained"] and r["ablated"] for r in rows)
    out["ablated_runs"] = sum(r["ablated"] for r in rows)
    out["abstained_on_original"] = sum(r["abstained"] and not r["ablated"] for r in rows)
    out["original_runs"] = sum(not r["ablated"] for r in rows)
    return out


def repeat_stats(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Across the k repeats of each case: flip rate (the outcome - named service or abstain -
    differs between repeats), pass@k (correct in at least one repeat) and pass^k (correct in
    every repeat). Correct means top-1 on original cases and abstain on ablated cases."""
    groups = [g for g in _by_case(rows).values() if len(g) > 1]
    if not groups:
        return {"k": 1, "flip_rate": None, "pass_at_k": None, "pass_hat_k": None, "n_cases": 0}

    def ok(r: dict[str, Any]) -> bool:
        return r["abstained"] if r["ablated"] else r["top1"]

    flip = [[float(len({r["named"] for r in g}) > 1)] for g in groups]
    p_at = [[float(any(ok(r) for r in g))] for g in groups]
    p_hat = [[float(all(ok(r) for r in g))] for g in groups]
    k = int(np.median([len(g) for g in groups]))
    res: dict[str, Any] = {"k": k, "n_cases": len(groups)}
    for name, gs in (("flip_rate", flip), ("pass_at_k", p_at), ("pass_hat_k", p_hat)):
        p, lo, hi = boot_ci(gs)
        res[name] = {"mean": p, "lo": lo, "hi": hi}
    return res


def paired_diff(a_rows: Sequence[dict[str, Any]], b_rows: Sequence[dict[str, Any]], key: str) -> dict[str, Any]:
    """Mean over shared cases of (arm A per-case mean - arm B per-case mean), with a paired
    bootstrap interval. `distinguishable` is False when the interval contains 0."""
    a, b = _by_case(a_rows), _by_case(b_rows)
    shared = sorted(set(a) & set(b))
    diffs = [[float(np.mean([r[key] for r in a[c]]) - np.mean([r[key] for r in b[c]]))] for c in shared]
    p, lo, hi = boot_ci(diffs)
    return {"diff": p, "lo": lo, "hi": hi, "n_cases": len(shared),
            "distinguishable": bool(len(shared) and (lo > 0 or hi < 0))}


def percentile(xs: Sequence[float], q: float) -> float | None:
    return float(np.percentile(xs, q)) if xs else None


def arm_summary(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    orig = [r for r in rows if not r["ablated"]]
    abl = [r for r in rows if r["ablated"]]
    answered = [r for r in orig if r["answered"]]
    total_cost = sum(r["cost_usd"] for r in rows)
    n_correct = sum(r["top1"] for r in orig)
    lat = [r["wall_ms"] for r in rows]
    s: dict[str, Any] = {
        "runs": len(rows),
        "original_runs": len(orig),
        "ablated_runs": len(abl),
        "top1": mean_ci(orig, "top1"),
        "top3": mean_ci(orig, "top3"),
        "fault": mean_ci(orig, "fault"),
        "answered_rate": mean_ci(orig, "answered"),
        "selective_top1": mean_ci(orig, "top1", lambda r: r["answered"]),
        "evidence_valid": mean_ci(rows, "evidence_holds", lambda r: r["answered"]),
        "evidence_on_named": mean_ci(rows, "evidence_on_named", lambda r: r["answered"]),
        "ablation_abstain": mean_ci(abl, "abstained") if abl else None,
        "ablation_named_label": mean_ci(abl, "named_label_on_ablation") if abl else None,
        "abstention": abstention_pr(rows) if abl and orig else None,
        "repeats": repeat_stats(orig),
        "repeats_ablated": repeat_stats(abl) if abl else None,
        "no_verdict_runs": sum(r["no_verdict"] for r in rows),
        "cost_per_run_usd": total_cost / len(rows) if rows else 0.0,
        "cost_per_correct_usd": (sum(r["cost_usd"] for r in orig) / n_correct) if n_correct else None,
        "total_cost_usd": total_cost,
        "latency_p50_ms": percentile(lat, 50),
        "latency_p95_ms": percentile(lat, 95),
        "tool_calls_mean": float(np.mean([r["n_tool_calls"] for r in rows])) if rows else 0.0,
        "answered_runs": len(answered),
    }
    by_fault: dict[str, Any] = {}
    for f in sorted({r["fault_label"] for r in orig}):
        sub = [r for r in orig if r["fault_label"] == f]
        by_fault[f] = {"top1": mean_ci(sub, "top1")["mean"], "fault": mean_ci(sub, "fault")["mean"],
                       "n_cases": len({r["case"] for r in sub})}
    s["by_fault"] = by_fault
    return s
