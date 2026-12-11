"""Write the generated tables into README.md from bench/results/results.json.

    uv run python bench/render_readme.py

Each table sits between <!-- BEGIN:name --> and <!-- END:name --> markers; the text around the
markers is written by hand. CI re-runs this and fails if README.md changes, so a number in a
generated table always comes from the committed results file.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RES = json.loads((ROOT / "bench" / "results" / "results.json").read_text())
ORDER = ["agent-sonnet-5.5", "agent-haiku-5.5", "agent-haiku-5.5-noscan", "agent-qwen3-235b",
         "single-shot-sonnet-5.5", "single-shot-haiku-5.5"]


def pct(x: float | None) -> str:
    return "n/a" if x is None or x != x else f"{100 * x:.1f}%"


def pci(m: dict | None) -> str:
    if not m or m.get("mean") is None:
        return "n/a"
    if m.get("lo") is None:
        return pct(m["mean"])
    return f"{pct(m['mean'])} [{100 * m['lo']:.1f}, {100 * m['hi']:.1f}]"


def usd(x: float | None) -> str:
    return "n/a" if x is None else f"${x:.4f}" if x < 0.01 else f"${x:.3f}"


def rows() -> list[tuple[str, dict, bool]]:
    out = [(a, RES["arms"][a], False) for a in ORDER if a in RES["arms"]]
    out += [(k, v, True) for k, v in RES["baselines"].items()]
    return out


def label(key: str) -> str:
    if key in RES["arms"]:
        return RES["arms"][key]["label"]
    if key in RES["baselines"]:
        return RES["baselines"][key]["label"]
    return key


def t_results() -> str:
    s = ["| Arm | Top-1 | Top-3 | Fault type | Evidence holds | Answered | Flip rate (k=3) | pass@3 | pass^3 |",
         "|---|---|---|---|---|---|---|---|---|"]
    for _k, r, base in rows():
        rep = r.get("repeats") or {}
        s.append(f"| {r['label']}{' (baseline)' if base else ''} | {pci(r['top1'])} | {pci(r['top3'])} | "
                 f"{pci(r['fault'])} | {pci(r['evidence_valid'])} | {pct(r['answered_rate']['mean'])} | "
                 f"{pct(rep['flip_rate']['mean']) if rep.get('flip_rate') else 'n/a'} | "
                 f"{pct(rep['pass_at_k']['mean']) if rep.get('pass_at_k') else 'n/a'} | "
                 f"{pct(rep['pass_hat_k']['mean']) if rep.get('pass_hat_k') else 'n/a'} |")
    return "\n".join(s)


def t_compare() -> str:
    s = ["| A minus B | Metric | Difference (pts) | 95% interval | Reading |", "|---|---|---|---|---|"]
    for c in RES["comparisons"]:
        read = f"{label(c['a'] if c['diff'] > 0 else c['b'])} higher" if c["distinguishable"] else "within noise"
        s.append(f"| {label(c['a'])} minus {label(c['b'])} | {c['metric']} | {100 * c['diff']:+.1f} | "
                 f"[{100 * c['lo']:.1f}, {100 * c['hi']:.1f}] | {read} |")
    return "\n".join(s)


def t_abstention() -> str:
    s = ["| Arm | Abstained on masked | Named the masked service | Abstain precision | Abstain recall | "
         "Abstained on recorded |", "|---|---|---|---|---|---|"]
    for _k, r, base in rows():
        if not r.get("ablation_abstain"):
            continue
        a = r.get("abstention") or {}
        s.append(f"| {r['label']}{' (baseline)' if base else ''} | {pci(r['ablation_abstain'])} | "
                 f"{pct(r['ablation_named_label']['mean'])} | {pci(a.get('precision'))} | {pci(a.get('recall'))} | "
                 f"{a.get('abstained_on_original', 0)} of {a.get('original_runs', 0)} |")
    return "\n".join(s)


def t_cost() -> str:
    s = ["| Arm | Runs | Cost per run | Cost per correct top-1 | p50 latency | p95 latency | Mean tool calls | Total |",
         "|---|---|---|---|---|---|---|---|"]
    for _k, r, base in rows():
        s.append(f"| {r['label']}{' (baseline)' if base else ''} | {r['runs']} | {usd(r['cost_per_run_usd'])} | "
                 f"{usd(r['cost_per_correct_usd'])} | {r['latency_p50_ms'] / 1000:.1f} s | "
                 f"{r['latency_p95_ms'] / 1000:.1f} s | {r['tool_calls_mean']:.1f} | {usd(r['total_cost_usd'])} |")
    return "\n".join(s)


def t_by_fault() -> str:
    keys = [k for k in ORDER if k in RES["arms"]] + [RES["best_baseline"]]
    faults = sorted(next(iter(RES["arms"].values()))["by_fault"]) if RES["arms"] else []
    s = ["| Fault | " + " | ".join(label(k) for k in keys) + " |", "|---|" + "---|" * len(keys)]
    for f in faults:
        cells = []
        for k in keys:
            src = RES["arms"].get(k) or RES["baselines"][k]
            b = src["by_fault"].get(f)
            cells.append(f"{pct(b['top1'])} / {pct(b['fault'])}" if b else "n/a")
        s.append(f"| {f} | " + " | ".join(cells) + " |")
    return "\n".join(s)


def t_errors() -> str:
    arms = list(RES["errors"])
    cats = sorted({c for a in arms for c in RES["errors"][a]})
    s = ["| Category | " + " | ".join(label(a) for a in arms) + " | Example traces |", "|---|" + "---|" * (len(arms) + 1)]
    for c in cats:
        ex = ", ".join(f"[{i + 1}]({p})" for i, p in enumerate(RES["example_traces"].get(c, [])))
        s.append(f"| {c.replace('_', ' ')} | " + " | ".join(str(RES["errors"][a].get(c, 0)) for a in arms) + f" | {ex} |")
    ev_arms = list(RES["evidence_failures"])
    ev_cats = sorted({c for a in ev_arms for c in RES["evidence_failures"][a]})
    s += ["", "| Evidence failure (answered runs) | " + " | ".join(label(a) for a in ev_arms) + " | Example traces |",
          "|---|" + "---|" * (len(ev_arms) + 1)]
    for c in ev_cats:
        ex = ", ".join(f"[{i + 1}]({p})" for i, p in enumerate(RES["example_traces"].get("evidence_" + c, [])))
        s.append(f"| {c.replace('_', ' ')} | " + " | ".join(str(RES["evidence_failures"][a].get(c, 0))
                                                            for a in ev_arms) + f" | {ex} |")
    return "\n".join(s)


def t_replay() -> str:
    rp, fk = RES.get("replay"), RES.get("fork")
    s = []
    if rp:
        s += ["| Arm | Runs replayed | Identical | Tool results matched | Replay p50 | Original run p50 | Model cost of replay |",
              "|---|---|---|---|---|---|---|"]
        for a, v in sorted(rp["by_arm"].items()):
            s.append(f"| {label(a)} | {v['runs']} | {v['identical']} | {v['tool_results_matched']} of {v['tool_results']} | "
                     f"{v['replay_ms_p50'] / 1000:.2f} s | {v['original_wall_ms_p50'] / 1000:.1f} s | $0 |")
    if fk:
        s += ["", "| Fork experiment | Value |", "|---|---|",
              f"| Arm | {label(fk['arm'])} |",
              f"| Failed runs forked at the checkpoint before the verdict | {fk['failed_runs_forked']} |",
              f"| ... fixed by re-sampling only the verdict | {fk['failed_fixed_by_resampling_verdict']} |",
              f"| ... of which recorded incidents (wrong service or fault type): forked / fixed | "
              f"{fk.get('failed_original_forked', 'n/a')} / {fk.get('failed_original_fixed', 'n/a')} |",
              f"| ... of which masked incidents (named a service): forked / now abstain | "
              f"{fk.get('failed_masked_forked', 'n/a')} / {fk.get('failed_masked_fixed', 'n/a')} |",
              f"| Passing runs forked (control) | {fk['passing_runs_forked']} |",
              f"| ... still correct | {fk['passing_still_correct']} |",
              f"| Mean cost of a fork / of the original run | {usd(fk['fork_cost_usd_mean'])} / {usd(fk['orig_cost_usd_mean'])} |",
              f"| p50 wall time of a fork / of the original run | {fk['fork_wall_ms_p50'] / 1000:.1f} s / {fk['orig_wall_ms_p50'] / 1000:.1f} s |",
              f"| Spend | {usd(fk['cost_usd'])} |"]
    return "\n".join(s)


def t_calibration() -> str:
    c = RES.get("checker_calibration")
    if not c:
        return ""
    s = ["| Series | Fault-free window flagged (pseudo-alarm) | Real alarm, root-cause service | Real alarm, all services |",
         "|---|---|---|---|"]
    for m in ("metrics", "traces", "logs"):
        res = c["results"]
        p, rc, al = (res[f"{k}/{m}"] for k in ("pseudo_alarm_all_series", "real_alarm_root_cause_series",
                                               "real_alarm_all_series"))
        s.append(f"| {m} | {p['anomalous']} of {p['series']} ({pct(p['rate'])}) | {rc['anomalous']} of {rc['series']} "
                 f"({pct(rc['rate'])}) | {al['anomalous']} of {al['series']} ({pct(al['rate'])}) |")
    return "\n".join(s)


def t_spend() -> str:
    sp = RES["spend"]
    p = RES["prices_usd_per_1m"]
    s = ["| Item | USD |", "|---|---|",
         f"| Bedrock, recorded runs (test and dev, all arms) | {sp['bedrock_usd_all_recorded_runs']:.2f} |",
         f"| Bedrock, pilot and prompt-v1 dev runs | {sp['bedrock_usd_pilot']:.2f} |",
         f"| Bedrock, fork experiment | {sp['bedrock_usd_fork_runs']:.2f} |",
         f"| **Bedrock total** | **{sp['bedrock_usd_total']:.2f}** |",
         f"| Hugging Face Jobs | {sp['hf_jobs_usd']:.2f} |", "",
         "| Model | Input | Output | Cache write | Cache read |", "|---|---|---|---|---|"]
    for m, v in p.items():
        s.append(f"| `{m}` | {v['input']} | {v['output']} | {v.get('cache_write', 'n/a')} | {v.get('cache_read', 'n/a')} |")
    return "\n".join(s)


BLOCKS = {"results": t_results, "compare": t_compare, "abstention": t_abstention, "cost": t_cost,
          "by_fault": t_by_fault, "errors": t_errors, "replay": t_replay, "calibration": t_calibration,
          "spend": t_spend}


def main() -> None:
    path = ROOT / "README.md"
    text = path.read_text()
    for name, fn in BLOCKS.items():
        pat = re.compile(rf"(<!-- BEGIN:{name} -->\n).*?(<!-- END:{name} -->)", re.S)
        if not pat.search(text):
            continue
        body = fn()
        text = pat.sub(lambda m, b=body: m.group(1) + b + "\n" + m.group(2), text)
    path.write_text(text)
    print("README.md tables updated")


if __name__ == "__main__":
    main()
