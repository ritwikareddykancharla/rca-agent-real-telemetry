"""How often does the evidence check call a fault-free window anomalous?

    uv run python bench/checker_calibration.py

For every test case and every series (each metric column, each log template, each trace
operation's p90 / error rate / call rate) the check is run twice:

- pseudo-alarm, no fault: the pre-alarm 10 minutes are split in two; [-600, -300) becomes the
  baseline and [-300, 0) the window under test (both before the real fault). A series judged
  anomalous here is a false positive of the rule.
- real alarm: the usual baseline [-600, 0) against [0, 600), for the root-cause service's own
  series and for all series.

Writes bench/results/checker_calibration.json.
"""

from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from rca_agent.data import load_case, load_manifest  # noqa: E402
from rca_agent.series import log_buckets, metric_buckets, operations_of, trace_buckets  # noqa: E402
from rca_agent.stats import judge_window  # noqa: E402

OUT = ROOT / "bench" / "results" / "checker_calibration.json"


def pseudo(b: pd.Series) -> pd.Series:
    out = pd.Series(np.nan, index=b.index)
    first = b[(b.index >= -600) & (b.index < -300)]
    second = b[(b.index >= -300) & (b.index < 0)]
    out.loc[first.index + 300] = first.to_numpy()
    out.loc[second.index + 300] = second.to_numpy()
    return out


def series_of(case):
    for col in case.metric_names():
        yield "metrics", col.rsplit("_", 1)[0], metric_buckets(case, col), False
    for (svc, tid), _ in case.logs.groupby(["service", "tid"]):
        yield "logs", svc, log_buckets(case, svc, tid), True
    for svc in sorted(case.spans["service"].unique()):
        for op in operations_of(case, svc):
            for stat in ("p90", "err", "rate"):
                yield "traces", svc, trace_buckets(case, svc, op, stat), False


def main() -> None:
    counts: dict[str, dict[str, list[int]]] = defaultdict(lambda: defaultdict(lambda: [0, 0]))
    refs = [r for r in load_manifest() if r.split == "test"]
    for i, ref in enumerate(refs):
        case = load_case(ref)
        for modality, svc, b, new_if_absent in series_of(case):
            if b.dropna().empty:
                continue
            fp = judge_window(pseudo(b), 0, 600, new_if_absent=new_if_absent).anomalous
            real = judge_window(b, 0, 600, new_if_absent=new_if_absent).anomalous
            for key, hit in ((f"pseudo_alarm_all_series/{modality}", fp),
                             (f"real_alarm_all_series/{modality}", real)):
                counts[key]["n"][0] += int(hit)
                counts[key]["n"][1] += 1
            if svc == ref.service:
                k = f"real_alarm_root_cause_series/{modality}"
                counts[k]["n"][0] += int(real)
                counts[k]["n"][1] += 1
                k = f"pseudo_alarm_root_cause_series/{modality}"
                counts[k]["n"][0] += int(fp)
                counts[k]["n"][1] += 1
        print(f"[{i + 1}/{len(refs)}] {ref.case}", flush=True)
    out = {k: {"anomalous": v["n"][0], "series": v["n"][1], "rate": v["n"][0] / v["n"][1] if v["n"][1] else None}
           for k, v in sorted(counts.items())}
    OUT.write_text(json.dumps({"cases": len(refs), "results": out}, indent=1, sort_keys=True))
    for k, v in out.items():
        print(f"{k:50s} {v['anomalous']:6d}/{v['series']:6d} = {v['rate']:.3f}")


if __name__ == "__main__":
    main()
