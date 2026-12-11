"""Checkpoint replay experiments.

    uv run python bench/run_replay.py determinism          # offline, every recorded test trace
    uv run python bench/run_replay.py fork --arm agent-sonnet-5.5 --max 40 --budget 1.0

determinism: re-runs each recorded agent trace with its recorded model turns and the live
tools; a run is identical when every tool result, the verdict and the evidence check match
byte for byte. Writes bench/results/replay.json.

fork: for failed runs of one arm (wrong service or fault type on an original case, or a named
service on an ablated case; half of each), resumes from the checkpoint before the verdict turn with the live model, so only
the final decision is re-sampled on the same gathered evidence. If the fork fixes the run, the
evidence was there and the conclusion was wrong; if not, the investigation itself went wrong.
Also re-samples the same number of passing runs as a control. Writes bench/results/fork.json.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from rca_agent.llm import make_client  # noqa: E402
from rca_agent.replay import fork_trace, replay_trace  # noqa: E402

RAW = ROOT / "bench" / "results" / "raw"
RES = ROOT / "bench" / "results"


def load_traces(arm_prefix: str = "agent-") -> list[dict]:
    out = []
    for p in sorted(RAW.glob(f"{arm_prefix}*/*.json")):
        t = json.loads(p.read_text())
        if t["case"].split("~")[0].endswith("_1"):
            continue  # dev split
        out.append(t)
    return out


def determinism() -> None:
    traces = [t for t in load_traces() if t["steps"]]
    t0 = time.time()
    with ThreadPoolExecutor(6) as ex:
        res = list(ex.map(replay_trace, traces))
    by_arm: dict[str, dict] = {}
    for t, r in zip(traces, res, strict=True):
        a = by_arm.setdefault(t["arm"], {"runs": 0, "identical": 0, "tool_results": 0, "tool_results_matched": 0,
                                         "replay_ms": [], "original_wall_ms": [], "differs": []})
        a["runs"] += 1
        a["identical"] += int(r["identical"])
        if r.get("tool_results"):
            a["tool_results"] += r["tool_results"]["recorded"]
            a["tool_results_matched"] += r["tool_results"]["matched"]
        a["replay_ms"].append(r["ms"])
        a["original_wall_ms"].append(t["wall_ms"])
        if not r["identical"]:
            a["differs"].append(t["run_id"])
    for a in by_arm.values():
        rm, om = sorted(a.pop("replay_ms")), sorted(a.pop("original_wall_ms"))
        a["replay_ms_p50"] = rm[len(rm) // 2]
        a["original_wall_ms_p50"] = om[len(om) // 2]
        a["model_cost_usd_on_replay"] = 0.0
    total = {"runs": sum(a["runs"] for a in by_arm.values()),
             "identical": sum(a["identical"] for a in by_arm.values())}
    out = {"by_arm": by_arm, "total": total, "seconds": round(time.time() - t0, 1)}
    (RES / "replay.json").write_text(json.dumps(out, indent=1, sort_keys=True))
    print(json.dumps(total), f"in {out['seconds']}s")


def failed(t: dict) -> bool:
    v = t.get("verdict") or {}
    if t["variant"] != "original":
        return not v.get("abstain")
    return (v.get("abstain") or v.get("root_cause_service") != t["label"]["service"]
            or v.get("fault_type") != t["label"]["fault"])


def ok_after(t: dict) -> bool:
    return not failed(t)


def fork(arm: str, max_n: int, budget: float) -> None:
    traces = [t for t in load_traces(arm) if t["arm"] == arm and t["verdict"] is not None and len(t["steps"]) > 1]
    # half failed runs on recorded incidents (wrong service or fault type), half on masked ones
    f_orig = [t for t in traces if failed(t) and t["variant"] == "original"]
    f_abl = [t for t in traces if failed(t) and t["variant"] != "original"]
    f_orig = f_orig[: max(max_n // 2, max_n - len(f_abl))]
    fails = f_orig + f_abl[: max_n - len(f_orig)]
    passes = [t for t in traces if not failed(t)][: len(fails)]
    client = make_client(traces[0]["model"])
    spent = 0.0
    rows = []

    def go(t: dict) -> dict:
        f = fork_trace(t, client, at_step=len(t["steps"]) - 1)
        return {"run_id": t["run_id"], "case": t["case"], "was_correct": not failed(t),
                "fork_correct": ok_after(f) if f["verdict"] is not None else False,
                "orig_named": (t["verdict"] or {}).get("root_cause_service") or "ABSTAIN",
                "fork_named": ((f["verdict"] or {}).get("root_cause_service") or "ABSTAIN") if f["verdict"] else "NONE",
                "fork_cost_usd": f["cost_usd"], "orig_cost_usd": t["cost_usd"],
                "fork_wall_ms": f["wall_ms"], "orig_wall_ms": t["wall_ms"], "fork_step": len(t["steps"]) - 1}

    with ThreadPoolExecutor(8) as ex:
        for r in ex.map(go, fails + passes):
            rows.append(r)
            spent += r["fork_cost_usd"]
            if spent > budget:
                print("budget reached")
                break
    f_rows = [r for r in rows if not r["was_correct"]]
    p_rows = [r for r in rows if r["was_correct"]]
    out = {
        "arm": arm,
        "failed_runs_forked": len(f_rows),
        "failed_fixed_by_resampling_verdict": sum(r["fork_correct"] for r in f_rows),
        "failed_original_forked": sum("~" not in r["case"] for r in f_rows),
        "failed_original_fixed": sum(r["fork_correct"] for r in f_rows if "~" not in r["case"]),
        "failed_masked_forked": sum("~" in r["case"] for r in f_rows),
        "failed_masked_fixed": sum(r["fork_correct"] for r in f_rows if "~" in r["case"]),
        "passing_runs_forked": len(p_rows),
        "passing_still_correct": sum(r["fork_correct"] for r in p_rows),
        "fork_cost_usd_mean": sum(r["fork_cost_usd"] for r in rows) / len(rows) if rows else None,
        "orig_cost_usd_mean": sum(r["orig_cost_usd"] for r in rows) / len(rows) if rows else None,
        "fork_wall_ms_p50": sorted(r["fork_wall_ms"] for r in rows)[len(rows) // 2] if rows else None,
        "orig_wall_ms_p50": sorted(r["orig_wall_ms"] for r in rows)[len(rows) // 2] if rows else None,
        "cost_usd": round(spent, 4),
        "rows": rows,
    }
    (RES / "fork.json").write_text(json.dumps(out, indent=1, sort_keys=True))
    print({k: v for k, v in out.items() if k != "rows"})


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("what", choices=["determinism", "fork"])
    ap.add_argument("--arm", default="agent-sonnet-5.5")
    ap.add_argument("--max", type=int, default=40)
    ap.add_argument("--budget", type=float, default=1.0)
    a = ap.parse_args()
    if a.what == "determinism":
        determinism()
    else:
        fork(a.arm, a.max, a.budget)


if __name__ == "__main__":
    main()
