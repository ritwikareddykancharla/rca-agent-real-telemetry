"""Run model arms over the cases and write one JSON trace per run.

    uv run python bench/run_bench.py --arms agent-haiku-5.5 --split test --repeats 3
    uv run python bench/run_bench.py --arms agent-haiku-5.5 --split dev --limit 5 --repeats 1   # pilot

Traces go to bench/results/raw/<arm>/<case>__r<k>.json (not committed; a selection is copied to
bench/traces/). Existing traces are skipped, so an interrupted run resumes without paying twice.
The run stops starting new cases once the recorded spend of this invocation passes --budget.

Case sets: `original` cases of the chosen split; `mask_root_cause` ablations use the
repetition-2 cases of the test split (30) or the repetition-1 cases of the dev split (30).
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from rca_agent.agent import run_agent  # noqa: E402
from rca_agent.data import CaseRef, load_case, load_manifest  # noqa: E402
from rca_agent.llm import make_client  # noqa: E402
from rca_agent.single_shot import run_single_shot  # noqa: E402

HAIKU = "us.anthropic.claude-haiku-5-5"
SONNET = "us.anthropic.claude-sonnet-5-5"
QWEN = "qwen.qwen3-235b-a22b-2507-v1:0"

ARMS: dict[str, dict] = {
    "agent-haiku-5.5": {"kind": "agent", "model": HAIKU},
    "agent-sonnet-5.5": {"kind": "agent", "model": SONNET},
    "agent-qwen3-235b": {"kind": "agent", "model": QWEN},
    "agent-haiku-5.5-noscan": {"kind": "agent", "model": HAIKU, "disabled": ("scan_anomalies",)},
    "single-shot-haiku-5.5": {"kind": "single", "model": HAIKU},
    "single-shot-sonnet-5.5": {"kind": "single", "model": SONNET},
    "agent-scripted": {"kind": "agent", "model": "scripted"},
}
RAW = ROOT / "bench" / "results" / "raw"


def case_set(split: str, variants: list[str]) -> list[CaseRef]:
    refs = [r for r in load_manifest() if r.split == split]
    out: list[CaseRef] = []
    if "original" in variants:
        out += refs
    if "mask_root_cause" in variants:
        rep = 2 if split == "test" else 1
        out += [dataclasses.replace(r, variant="mask_root_cause") for r in refs if r.repetition == rep]
    return out


def trace_path(arm: str, ref: CaseRef, k: int) -> Path:
    return RAW / arm / f"{ref.run_key}__r{k}.json"


def run_one(arm: str, ref: CaseRef, k: int) -> dict:
    spec = ARMS[arm]
    case = load_case(ref)
    client = make_client(spec["model"])
    if spec["kind"] == "agent":
        return run_agent(case, client, arm=arm, repeat=k, disabled_tools=tuple(spec.get("disabled", ())))
    return run_single_shot(case, client, arm=arm, repeat=k)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--arms", required=True)
    ap.add_argument("--split", default="test", choices=["dev", "test"])
    ap.add_argument("--variants", default="original,mask_root_cause")
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--limit", type=int, default=0, help="first N cases of each variant (pilot)")
    ap.add_argument("--cases", default="", help="comma-separated run keys")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--budget", type=float, default=5.0, help="USD for this invocation")
    a = ap.parse_args()
    os.environ.setdefault("AWS_REGION", "us-west-2")

    refs = case_set(a.split, a.variants.split(","))
    if a.cases:
        keep = set(a.cases.split(","))
        refs = [r for r in refs if r.run_key in keep]
    if a.limit:
        by_v: dict[str, list[CaseRef]] = {}
        for r in refs:
            by_v.setdefault(r.variant, []).append(r)
        refs = [r for v in by_v.values() for r in v[: a.limit]]
    jobs = [(arm, r, k) for arm in a.arms.split(",") for k in range(a.repeats) for r in refs
            if not trace_path(arm, r, k).exists()]
    print(f"{len(jobs)} runs to do", flush=True)
    spent = 0.0
    lock = threading.Lock()
    stop = threading.Event()
    t0 = time.time()

    def work(job: tuple) -> tuple:
        arm, ref, k = job
        if stop.is_set():
            return job, None
        tr = run_one(arm, ref, k)
        p = trace_path(arm, ref, k)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(tr, sort_keys=True))
        return job, tr

    done = 0
    with ThreadPoolExecutor(a.workers) as ex:
        futs = [ex.submit(work, j) for j in jobs]
        for f in as_completed(futs):
            (arm, ref, k), tr = f.result()
            if tr is None:
                continue
            with lock:
                spent += tr["cost_usd"]
                done += 1
                if spent > a.budget:
                    stop.set()
            v = tr["verdict"] or {}
            named = "ABSTAIN" if v.get("abstain") else v.get("root_cause_service")
            ok = (named == "ABSTAIN") if ref.variant != "original" else (named == ref.service)
            print(f"[{done}/{len(jobs)}] {arm} {ref.run_key} r{k}: {named}/{v.get('fault_type')} "
                  f"label={ref.service}/{ref.fault} {'OK' if ok else 'x'} tools={tr['n_tool_calls']} "
                  f"${tr['cost_usd']:.4f} {tr['wall_ms'] / 1000:.1f}s status={tr['status']} "
                  f"spent=${spent:.3f}", flush=True)
    print(f"finished {done} runs in {time.time() - t0:.0f}s, spent ${spent:.3f}"
          + (" (stopped at budget)" if stop.is_set() else ""))


if __name__ == "__main__":
    main()
