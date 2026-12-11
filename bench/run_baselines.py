"""Run the statistical baselines (RCAEval BARO and multi-source BARO) on every case and ablation.

    uv run python bench/run_baselines.py      # about 10 minutes on a laptop, no credentials

Writes bench/results/baselines.json: for each case and variant (original, mask_root_cause), the
ranking from four configurations:

- baro:       RCAEval `baro` on metrics, prepared as RCAEval main.py does (--length 20)
- baro_dx:    the same after RCAEval's `drop_extra` (drops redis and frontend-external columns)
- mmbaro:     RCAEval `mmbaro` on metrics + Drain3 log template counts + trace error/slow series,
              the series built with RCAEval's own `convert.derive` functions
- mmbaro_dx:  the same after `drop_extra`
"""

from __future__ import annotations

import dataclasses
import json
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from rca_agent.baro_baseline import run_baro, run_mmbaro  # noqa: E402
from rca_agent.data import CaseRef, load_case, load_manifest  # noqa: E402
from rca_agent.evidence import check_verdict  # noqa: E402

OUT = ROOT / "bench" / "results" / "baselines.json"
CONFIGS = ("baro", "baro_dx", "mmbaro", "mmbaro_dx")


def one(ref: CaseRef) -> tuple[str, dict]:
    out: dict[str, dict] = {}
    for variant in ("original", "mask_root_cause"):
        c = load_case(dataclasses.replace(ref, variant=variant))
        out[variant] = {
            "baro": run_baro(c),
            "baro_dx": run_baro(c, drop_extra=True),
            "mmbaro": run_mmbaro(c),
            "mmbaro_dx": run_mmbaro(c, drop_extra=True),
        }
        for r in out[variant].values():
            # BARO's evidence is its top metric over the post-alarm window; checked with the same
            # rule as the agents' citations (no "returned by a tool" requirement applies).
            r["evidence_holds"] = check_verdict(c, r["evidence"], r["top_service"], None).holds
    return ref.case, out


def main() -> None:
    refs = load_manifest()
    t0 = time.time()
    res: dict[str, dict] = {}
    with ProcessPoolExecutor(4) as ex:
        for case, out in ex.map(one, refs):
            res[case] = out
            print(case, {k: out["original"][k]["top_service"] for k in CONFIGS}, flush=True)
    OUT.write_text(json.dumps({"rcaeval_commit": "3c3e25f3f50a511beb777117b63ead4acb8fdf5a",
                               "seconds": round(time.time() - t0, 1), "cases": res}, sort_keys=True))
    print(f"wrote {OUT.relative_to(ROOT)} in {time.time() - t0:.0f}s")


if __name__ == "__main__":
    main()
