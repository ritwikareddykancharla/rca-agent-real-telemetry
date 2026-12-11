"""Build bench/results/results.json from the raw traces and the baseline results.

    uv run python bench/summarize.py

Reads bench/results/raw/<arm>/*.json (model runs), baselines.json, replay.json, fork.json and
checker_calibration.json. Writes results.json, a per-run table per arm (runs_<arm>.jsonl,
committed; the full traces are not), and copies example traces per error category to
bench/traces/. Only test-split runs (repetitions 2 and 3; ablations from repetition 2) are
scored; dev-split runs are listed with their cost only.
"""

from __future__ import annotations

import json
import shutil
import sys
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from rca_agent.data import load_manifest  # noqa: E402
from rca_agent.llm import PRICE_SOURCES, PRICES  # noqa: E402
from rca_agent.prompts import PROMPT_VERSION  # noqa: E402
from rca_agent.scoring import arm_summary, paired_diff, run_row  # noqa: E402

RES = ROOT / "bench" / "results"
RAW = RES / "raw"
TRACES = ROOT / "bench" / "traces"
BASELINE_LABELS = {
    "baro": "BARO (RCAEval, metrics)",
    "baro_dx": "BARO + drop_extra",
    "mmbaro": "Multi-source BARO (RCAEval)",
    "mmbaro_dx": "Multi-source BARO + drop_extra",
}
ARM_LABELS = {
    "agent-haiku-5.5": "Agent, Claude Haiku 5.5",
    "agent-sonnet-5.5": "Agent, Claude Sonnet 5.5",
    "agent-qwen3-235b": "Agent, Qwen3-235B (open weights)",
    "agent-haiku-5.5-noscan": "Agent, Haiku 5.5, no scan tool",
    "single-shot-haiku-5.5": "Single-shot, Haiku 5.5 + summary",
    "single-shot-sonnet-5.5": "Single-shot, Sonnet 5.5 + summary",
}
INFRA = {"redis", "frontend-external"}


def load_runs() -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = defaultdict(list)
    for p in sorted(RAW.glob("*/*.json")):
        out[p.parent.name].append(json.loads(p.read_text()))
    return out


def split_of(case_key: str, reps: dict[str, int]) -> str:
    return "dev" if reps[case_key.split("~")[0]] == 1 else "test"


# --------------------------------------------------------------------------- baselines
def baseline_rows(bl: dict, refs: dict, config: str, split: str, threshold: float | None = None) -> list[dict]:
    rows = []
    for case, r in refs.items():
        if r.split != split:
            continue
        variants = ["original"] + (["mask_root_cause"] if r.repetition == (2 if split == "test" else 1) else [])
        for v in variants:
            o = bl["cases"][case][v][config]
            abstain = threshold is not None and o["top_score"] < threshold
            run = {
                "case": case if v == "original" else f"{case}~{v}",
                "arm": config + ("+threshold" if threshold is not None else ""),
                "variant": v,
                "repeat": 0,
                "label": {"service": r.service, "fault": r.fault},
                "verdict": {"abstain": abstain, "root_cause_service": None if abstain else o["top_service"],
                            "fault_type": None if abstain else o["fault_type"],
                            "ranked_services": o["ranked_services"][:3], "evidence": o["evidence"],
                            "confidence": 1.0},
                "evidence_check": {"holds": o["evidence_holds"],
                                   "on_named_service": o["evidence_holds"] and bool(o["evidence"])
                                   and o["evidence"][0].split(":")[1].rsplit("_", 1)[0].split("@")[0]
                                   == o["top_service"]},
                "cost_usd": 0.0,
                "wall_ms": o["ms"],
                "n_tool_calls": 0,
                "usage": {},
                "status": "submitted",
            }
            rows.append(run_row(run))
    return rows


def pick_threshold(bl: dict, refs: dict, config: str) -> float:
    """Threshold on the top score that best separates dev originals (answer) from dev
    ablations (abstain), by balanced accuracy. Chosen on dev only."""
    pos, neg = [], []
    for case, r in refs.items():
        if r.split != "dev":
            continue
        neg.append(bl["cases"][case]["original"][config]["top_score"])
        pos.append(bl["cases"][case]["mask_root_cause"][config]["top_score"])
    best, best_t = -1.0, 0.0
    for t in sorted(set(pos + neg)):
        tpr = sum(x < t for x in pos) / len(pos)
        tnr = sum(x >= t for x in neg) / len(neg)
        if (tpr + tnr) / 2 > best:
            best, best_t = (tpr + tnr) / 2, t
    return best_t


# --------------------------------------------------------------------------- error analysis
def reaches(graph: list[dict], src: str, dst: str) -> bool:
    adj: dict[str, set[str]] = defaultdict(set)
    for e in graph:
        adj[e["caller"]].add(e["callee"])
    seen, stack = set(), [src]
    while stack:
        n = stack.pop()
        if n == dst:
            return True
        if n in seen:
            continue
        seen.add(n)
        stack.extend(adj[n])
    return False


def graph_of(trace: dict) -> list[dict]:
    for s in trace.get("steps", []):
        for c in s.get("tool_calls", []):
            if c["name"] == "get_service_graph" and "edges" in c["result"]:
                return c["result"]["edges"]
    return GRAPH


GRAPH: list[dict] = []


def categorise(trace: dict) -> str | None:
    v = trace.get("verdict")
    lab = trace["label"]
    ablated = trace.get("variant", "original") != "original"
    if v is None:
        return "no_verdict"
    if ablated:
        if v.get("abstain"):
            return None
        named = v.get("root_cause_service")
        if named == lab["service"]:
            return "ablation_named_masked_service"
        return ("ablation_named_caller_of_masked" if reaches(graph_of(trace), named, lab["service"])
                else "ablation_named_other")
    if v.get("abstain"):
        return "abstained_on_real_fault"
    named = v.get("root_cause_service")
    if named == lab["service"]:
        return None if v.get("fault_type") == lab["fault"] else "right_service_wrong_fault"
    if named in INFRA:
        return "blamed_infrastructure_noise"
    g = graph_of(trace)
    if reaches(g, named, lab["service"]):
        return "blamed_caller_of_root_cause"
    if reaches(g, lab["service"], named):
        return "blamed_callee_of_root_cause"
    return "blamed_unrelated_service"


def evidence_failures(trace: dict) -> list[str]:
    chk = trace.get("evidence_check") or {}
    out = []
    for it in chk.get("items", []):
        if it.get("ok"):
            continue
        if not it.get("exists"):
            out.append("cited_series_does_not_exist")
        elif not it.get("returned_by_tool"):
            out.append("cited_id_not_returned_by_any_tool")
        else:
            out.append("cited_window_not_anomalous")
    if chk and not chk.get("cites_anomaly"):
        out.append("no_anomaly_evidence_cited")
    return out


def strip(trace: dict) -> dict:
    keep = {k: trace[k] for k in ("run_id", "arm", "model", "case", "variant", "repeat", "label", "verdict", "status",
                                  "evidence_check", "n_tool_calls", "usage", "cost_usd", "model_ms", "wall_ms",
                                  "prompt_version")}
    keep["tool_sequence"] = [c["name"] for s in trace["steps"] for c in s.get("tool_calls", [])]
    return keep


def confidence_curve(rows: list[dict]) -> list[dict]:
    """Accuracy among answered original runs at or above each confidence threshold."""
    orig = [r for r in rows if not r["ablated"] and r["answered"]]
    n_all = len([r for r in rows if not r["ablated"]])
    out = []
    for t in (0.0, 0.5, 0.6, 0.7, 0.8, 0.9):
        sub = [r for r in orig if r["confidence"] >= t]
        out.append({"min_confidence": t, "coverage": len(sub) / n_all if n_all else 0.0,
                    "selective_top1": (sum(r["top1"] for r in sub) / len(sub)) if sub else None, "n": len(sub)})
    return out


def clean(x):
    """NaN and infinity (an empty bootstrap) become null so the file is valid JSON."""
    if isinstance(x, float) and (x != x or x in (float("inf"), float("-inf"))):
        return None
    if isinstance(x, dict):
        return {k: clean(v) for k, v in x.items()}
    if isinstance(x, list | tuple):
        return [clean(v) for v in x]
    return x


def main() -> None:
    global GRAPH
    refs = {r.case: r for r in load_manifest()}
    reps = {c: r.repetition for c, r in refs.items()}
    runs = load_runs()
    bl = json.loads((RES / "baselines.json").read_text())

    # Baselines
    dev_top1 = {}
    for cfg in BASELINE_LABELS:
        dev = baseline_rows(bl, refs, cfg, "dev")
        dev_top1[cfg] = sum(r["top1"] for r in dev if not r["ablated"]) / sum(not r["ablated"] for r in dev)
    best_cfg = max(dev_top1, key=lambda c: (dev_top1[c], c))
    thr = pick_threshold(bl, refs, best_cfg)
    baselines = {}
    baseline_test_rows = {}
    for cfg in BASELINE_LABELS:
        rows = baseline_rows(bl, refs, cfg, "test")
        baseline_test_rows[cfg] = rows
        baselines[cfg] = {"label": BASELINE_LABELS[cfg], "dev_top1": dev_top1[cfg], **arm_summary(rows)}
    rows_t = baseline_rows(bl, refs, best_cfg, "test", threshold=thr)
    baseline_test_rows[best_cfg + "+threshold"] = rows_t
    baselines[best_cfg + "+threshold"] = {"label": BASELINE_LABELS[best_cfg] + " + abstain threshold",
                                         "threshold": thr, **arm_summary(rows_t)}

    # Model arms
    arms, arm_rows, dev_costs, errors, ev_fail = {}, {}, {}, {}, {}
    examples: dict[str, list[dict]] = defaultdict(list)
    for arm, traces in sorted(runs.items()):
        if arm not in ARM_LABELS:
            continue
        test = [t for t in traces if split_of(t["case"], reps) == "test"]
        dev = [t for t in traces if split_of(t["case"], reps) == "dev"]
        dev_costs[arm] = {"runs": len(dev), "cost_usd": round(sum(t["cost_usd"] for t in dev), 4)}
        if not test:
            continue
        if not GRAPH:
            for t in test:
                g = graph_of(t)
                if g:
                    GRAPH = g
                    break
        rows = [run_row(t) for t in test]
        arm_rows[arm] = rows
        s = arm_summary(rows)
        s["label"] = ARM_LABELS[arm]
        s["model"] = test[0]["model"]
        s["confidence_curve"] = confidence_curve(rows)
        s["model_ms_p50"] = float(sorted(t["model_ms"] for t in test)[len(test) // 2])
        arms[arm] = s
        cats = Counter()
        evc = Counter()
        for t in test:
            c = categorise(t)
            if c:
                cats[c] += 1
                examples[c].append(t)
            if t.get("verdict") and not t["verdict"].get("abstain"):
                fails = evidence_failures(t)
                for f in set(fails):
                    evc[f] += 1
                    examples["evidence_" + f].append(t)
        errors[arm] = dict(cats.most_common())
        ev_fail[arm] = dict(evc.most_common())
        with (RES / f"runs_{arm}.jsonl").open("w") as fh:
            for t in sorted(test, key=lambda x: (x["case"], x["repeat"])):
                fh.write(json.dumps(strip(t), sort_keys=True) + "\n")

    # Paired comparisons (same cases; per-case means over repeats)
    best_rows = baseline_test_rows[best_cfg]
    comparisons = []

    def add(a: str, b: str, ra: list[dict], rb: list[dict], key: str, where=lambda r: not r["ablated"]) -> None:
        d = paired_diff([r for r in ra if where(r)], [r for r in rb if where(r)], key)
        comparisons.append({"a": a, "b": b, "metric": key, **d})

    for arm, rows in arm_rows.items():
        add(arm, best_cfg, rows, best_rows, "top1")
        add(arm, best_cfg, rows, best_rows, "top3")
        add(arm, best_cfg, rows, best_rows, "fault")
        thr_key = best_cfg + "+threshold"
        add(arm, thr_key, rows, baseline_test_rows[thr_key], "abstained", lambda r: r["ablated"])
    pairs = [("agent-sonnet-5.5", "agent-haiku-5.5"), ("agent-sonnet-5.5", "single-shot-sonnet-5.5"),
             ("agent-haiku-5.5", "single-shot-haiku-5.5"), ("agent-haiku-5.5", "agent-haiku-5.5-noscan"),
             ("agent-sonnet-5.5", "agent-qwen3-235b"), ("agent-haiku-5.5", "agent-qwen3-235b")]
    for a, b in pairs:
        if a in arm_rows and b in arm_rows:
            for key in ("top1", "fault", "evidence_holds"):
                add(a, b, arm_rows[a], arm_rows[b], key,
                    (lambda r: r["answered"]) if key == "evidence_holds" else (lambda r: not r["ablated"]))
            add(a, b, arm_rows[a], arm_rows[b], "abstained", lambda r: r["ablated"])

    # Example traces: up to 3 per category, preferring Sonnet, then Haiku, then others
    if TRACES.exists():
        shutil.rmtree(TRACES)
    order = {"agent-sonnet-5.5": 0, "agent-haiku-5.5": 1, "agent-qwen3-235b": 2}
    index = {}
    for cat, ts in sorted(examples.items()):
        ts = sorted(ts, key=lambda t: (order.get(t["arm"], 9), t["case"], t["repeat"]))
        chosen, seen = [], set()
        for t in ts:
            if t["case"] in seen:
                continue
            seen.add(t["case"])
            chosen.append(t)
            if len(chosen) == 3:
                break
        index[cat] = []
        for t in chosen:
            p = TRACES / cat / f"{t['arm']}__{t['case'].replace('~', '__')}__r{t['repeat']}.json"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(t, indent=1, sort_keys=True))
            index[cat].append(str(p.relative_to(ROOT)))

    def maybe(name: str) -> dict | None:
        p = RES / name
        return json.loads(p.read_text()) if p.exists() else None

    total_spend = sum(t["cost_usd"] for ts in runs.values() for t in ts)
    pilot = maybe("pilot_cost.json")
    fork = maybe("fork.json")
    results = {
        "generated": datetime.now(UTC).isoformat(timespec="seconds"),
        "dataset": {
            "name": "RCAEval RE2-OB (Online Boutique)",
            "source": "https://huggingface.co/datasets/phamquiluan/RCAEval",
            "revision": json.loads((ROOT / "bench" / "data_manifest.json").read_text())["revision"],
            "cases": len(refs),
            "dev_cases": sum(r.split == "dev" for r in refs.values()),
            "test_cases": sum(r.split == "test" for r in refs.values()),
            "test_ablation_cases": sum(r.split == "test" and r.repetition == 2 for r in refs.values()),
            "selection": "all 90 RE2-OB cases: 5 root-cause services x 6 fault types x 3 repetitions; "
                         "repetition 1 = dev (prompt and threshold tuning), repetitions 2-3 = test; "
                         "ablation = repetition-2 test cases with the root-cause service's signals masked",
        },
        "prompt_version": PROMPT_VERSION,
        "prices_usd_per_1m": PRICES,
        "price_sources": PRICE_SOURCES,
        "bootstrap": {"resamples": 2000, "seed": 20261211, "unit": "case"},
        "best_baseline": best_cfg,
        "baselines": baselines,
        "arms": arms,
        "comparisons": comparisons,
        "errors": errors,
        "evidence_failures": ev_fail,
        "example_traces": index,
        "dev_runs": dev_costs,
        "replay": maybe("replay.json"),
        "fork": fork,
        "checker_calibration": maybe("checker_calibration.json"),
        "spend": {
            "bedrock_usd_all_recorded_runs": round(total_spend, 4),
            "bedrock_usd_pilot": (pilot or {}).get("cost_usd", 0.0),
            "bedrock_usd_fork_runs": (fork or {}).get("cost_usd", 0.0),
            "bedrock_usd_total": round(total_spend + (pilot or {}).get("cost_usd", 0.0)
                                       + (fork or {}).get("cost_usd", 0.0), 4),
            "hf_jobs_usd": 0.0,
        },
    }
    (RES / "results.json").write_text(json.dumps(clean(results), indent=1, sort_keys=True, allow_nan=False))
    print(f"wrote results.json: {len(arms)} arms, best baseline {best_cfg} (threshold {thr:.3f}), "
          f"spend ${results['spend']['bedrock_usd_total']:.2f}")


if __name__ == "__main__":
    main()
