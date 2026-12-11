from __future__ import annotations

from rca_agent.scoring import abstention_pr, arm_summary, mean_ci, paired_diff, repeat_stats, run_row


def run(case: str, named: str | None, *, variant: str = "original", repeat: int = 0, holds: bool = True,
        arm: str = "a") -> dict:
    abstain = named is None
    key = case if variant == "original" else f"{case}~{variant}"
    return {"case": key, "arm": arm, "variant": variant, "repeat": repeat,
            "label": {"service": "svc", "fault": "cpu"},
            "verdict": {"abstain": abstain, "root_cause_service": named, "fault_type": None if abstain else "cpu",
                        "ranked_services": [] if abstain else [named], "evidence": ["x"], "confidence": 0.5},
            "evidence_check": None if abstain else {"holds": holds, "on_named_service": holds},
            "cost_usd": 0.01, "wall_ms": 1000.0, "n_tool_calls": 3, "usage": {}, "status": "submitted"}


def test_run_row_scores_original_and_ablated():
    r = run_row(run("c1", "svc"))
    assert r["top1"] and r["fault"] and r["evidence_holds"] and not r["ablated"]
    r = run_row(run("c1", "svc", variant="mask_root_cause"))
    assert r["ablated"] and not r["top1"] and r["named_label_on_ablation"]
    r = run_row(run("c1", None, variant="mask_root_cause"))
    assert r["abstained"]


def test_mean_ci_is_case_level_and_deterministic():
    rows = [run_row(run(f"c{i}", "svc" if i % 2 else "other", repeat=k)) for i in range(20) for k in range(3)]
    a, b = mean_ci(rows, "top1"), mean_ci(rows, "top1")
    assert a == b and a["n_cases"] == 20 and a["n_runs"] == 60
    assert abs(a["mean"] - 0.5) < 1e-9 and a["lo"] < 0.5 < a["hi"]


def test_abstention_precision_recall():
    rows = [run_row(run("c1", "svc")), run_row(run("c2", None)),
            run_row(run("c1", None, variant="mask_root_cause")), run_row(run("c2", "svc", variant="mask_root_cause"))]
    pr = abstention_pr(rows)
    assert pr["precision"]["mean"] == 0.5 and pr["recall"]["mean"] == 0.5


def test_repeat_stats_flip_and_pass():
    rows = [run_row(run("c1", "svc", repeat=k)) for k in range(3)]
    rows += [run_row(run("c2", n, repeat=k)) for k, n in enumerate(["svc", "other", "svc"])]
    s = repeat_stats(rows)
    assert s["k"] == 3
    assert s["flip_rate"]["mean"] == 0.5 and s["pass_at_k"]["mean"] == 1.0 and s["pass_hat_k"]["mean"] == 0.5


def test_paired_diff_marks_noise():
    a = [run_row(run(f"c{i}", "svc", arm="a")) for i in range(30)]
    b = [run_row(run(f"c{i}", "other", arm="b")) for i in range(30)]
    d = paired_diff(a, b, "top1")
    assert d["diff"] == 1.0 and d["distinguishable"]
    d = paired_diff(a, a, "top1")
    assert d["diff"] == 0.0 and not d["distinguishable"]


def test_arm_summary_cost_per_correct():
    rows = [run_row(run("c1", "svc")), run_row(run("c2", "other"))]
    s = arm_summary(rows)
    assert abs(s["cost_per_correct_usd"] - 0.02) < 1e-9
