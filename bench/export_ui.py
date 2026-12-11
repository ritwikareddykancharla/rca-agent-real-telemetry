"""Copy what the UI needs into ui/data/.

    uv run python bench/export_ui.py

- ui/data/results.json: bench/results/results.json as is.
- ui/data/index.json: the test cases (original and ablated) with label and available runs.
- ui/data/cases/<case>.json: per case and variant, robust z-scores of every service's metrics in
  15 s buckets, the baseline rankings, and the recorded runs of every arm (tool calls in order
  with their arguments and returned-id counts, verdict, evidence check). Large tool results are
  summarised, not copied.
"""

from __future__ import annotations

import json
import shutil
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from rca_agent.data import CaseRef, load_case, load_manifest  # noqa: E402
from rca_agent.series import metric_buckets  # noqa: E402
from rca_agent.stats import zscores  # noqa: E402

RES = ROOT / "bench" / "results"
RAW = RES / "raw"
OUT = ROOT / "ui" / "data"
ARMS = ["agent-sonnet-5.5", "agent-haiku-5.5", "agent-qwen3-235b", "agent-haiku-5.5-noscan",
        "single-shot-sonnet-5.5", "single-shot-haiku-5.5"]
INDICATORS = ("cpu", "mem", "latency", "socket", "diskio", "workload")


def summarise_result(name: str, res: dict) -> str:
    if "error" in res:
        return "error: " + str(res["error"])[:120]
    if name == "scan_anomalies":
        top = res.get("top", [])[:3]
        return "top: " + ", ".join(f"{t['id'].split('@')[0]} (z {t['score']:.0f})" for t in top)
    if name == "query_metric":
        return ", ".join(f"{s['metric']} z {s['max_post_alarm_z']}" for s in res.get("series", [])[:6])
    if name == "trace_stats":
        return f"{len(res.get('operations', []))} operations"
    if name == "search_logs":
        return f"{res.get('n_templates', len(res.get('templates', [])))} templates"
    if name == "list_services":
        return f"{len(res.get('services', []))} services"
    if name == "get_service_graph":
        return f"{len(res.get('edges', []))} edges"
    if name == "submit_verdict":
        return "accepted" if res.get("accepted") else "rejected"
    return ""


def window_of(args: dict) -> list[int] | None:
    if "start" in args or "end" in args:
        try:
            return [int(float(args.get("start", -600))), int(float(args.get("end", 600)))]
        except (TypeError, ValueError):
            return None
    return None


def run_view(t: dict) -> dict:
    calls = []
    n = 0
    for s in t["steps"]:
        for c in s.get("tool_calls", []):
            n += 1
            calls.append({"n": n, "name": c["name"], "args": {k: v for k, v in c["args"].items() if k != "evidence"},
                          "service": c["args"].get("service"), "window": window_of(c["args"]),
                          "ids": len(c.get("ids") or []), "summary": summarise_result(c["name"], c["result"])})
    chk = t.get("evidence_check") or {}
    return {
        "repeat": t["repeat"], "model": t["model"], "status": t["status"], "verdict": t["verdict"],
        "evidence_check": {"holds": chk.get("holds"), "on_named_service": chk.get("on_named_service"),
                           "reason": chk.get("reason"),
                           "items": [{"id": i["id"], "ok": i.get("ok", bool(i.get("exists")) and bool(
                               i.get("returned_by_tool")) and i.get("anomalous") is not False),
                                      "reason": i.get("reason"), "services": i.get("services")}
                                     for i in chk.get("items", [])]} if chk else None,
        "calls": calls, "cost_usd": t["cost_usd"], "wall_ms": t["wall_ms"], "n_tool_calls": t["n_tool_calls"],
    }


def main() -> None:
    if (OUT / "cases").exists():
        shutil.rmtree(OUT / "cases")
    (OUT / "cases").mkdir(parents=True)
    shutil.copy(RES / "results.json", OUT / "results.json")
    bl = json.loads((RES / "baselines.json").read_text())["cases"]
    runs: dict[str, dict[str, list[dict]]] = defaultdict(lambda: defaultdict(list))
    for arm in ARMS:
        for p in sorted((RAW / arm).glob("*.json")):
            t = json.loads(p.read_text())
            runs[t["case"]][arm].append(run_view(t))
    index = []
    for r in load_manifest():
        if r.split != "test":
            continue
        variants = ["original"] + (["mask_root_cause"] if r.repetition == 2 else [])
        for v in variants:
            ref = CaseRef(r.case, r.service, r.fault, r.repetition, r.inject_time, r.split, v)
            case = load_case(ref)
            series: dict[str, dict[str, list]] = {}
            for svc in case.services:
                for ind in INDICATORS:
                    col = f"{svc}_{ind}"
                    if col not in case.metrics.columns:
                        continue
                    z = zscores(metric_buckets(case, col)).to_numpy()
                    z = np.where(np.isfinite(z), np.clip(z, -9999, 9999), np.nan)
                    series.setdefault(svc, {})[ind] = [None if np.isnan(x) else round(float(x), 2) for x in z]
            key = ref.run_key
            baro = {k: bl[r.case][v][k]["ranked_services"][:5] for k in bl[r.case][v]}
            doc = {"case": r.case, "variant": v, "key": key, "label": {"service": r.service, "fault": r.fault},
                   "buckets": list(range(-600, 600, 15)), "series": series, "baro": baro,
                   "runs": {arm: sorted(rs, key=lambda x: x["repeat"]) for arm, rs in runs[key].items()}}
            (OUT / "cases" / f"{key.replace('~', '__')}.json").write_text(json.dumps(doc, separators=(",", ":")))
            outcome = {}
            for arm, rs in runs[key].items():
                ok = [((x["verdict"] or {}).get("abstain") if v != "original" else
                       (x["verdict"] or {}).get("root_cause_service") == r.service) for x in rs]
                outcome[arm] = f"{sum(bool(o) for o in ok)}/{len(ok)}"
            index.append({"key": key, "file": f"cases/{key.replace('~', '__')}.json", "case": r.case, "variant": v,
                          "service": r.service, "fault": r.fault, "outcome": outcome})
    (OUT / "index.json").write_text(json.dumps(index, indent=0))
    print(f"exported {len(index)} case views to {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
