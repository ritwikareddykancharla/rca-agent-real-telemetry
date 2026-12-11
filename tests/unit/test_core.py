from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rca_agent.agent import parse_verdict, run_agent  # noqa: E402
from rca_agent.evidence import check_verdict  # noqa: E402
from rca_agent.llm import ReplayClient, ScriptedClient, Usage  # noqa: E402
from rca_agent.series import BadEvidenceId, metric_id, parse_id  # noqa: E402
from rca_agent.stats import bucketize, judge_window, zscores  # noqa: E402
from rca_agent.tools import Toolkit  # noqa: E402
from synthetic import RC, make_case  # noqa: E402


@pytest.fixture(scope="module")
def case():
    return make_case()


@pytest.fixture(scope="module")
def masked():
    return make_case(variant="mask_root_cause")


# ------------------------------------------------------------------ stats
def test_bucketize_mean_and_count():
    t = np.arange(-600, 600)
    b = bucketize(t, np.ones(len(t)), "mean")
    assert len(b) == 80 and float(b.iloc[0]) == 1.0
    c = bucketize(t, None, "count")
    assert int(c.iloc[0]) == 15


def test_judge_window_flags_step_and_not_noise():
    rng = np.random.default_rng(0)
    t = np.arange(-600, 600)
    base = 1 + 0.01 * rng.standard_normal(len(t))
    step = np.where(t >= 0, base * 3, base)
    assert judge_window(bucketize(t, step, "mean"), 0, 600).anomalous
    assert not judge_window(bucketize(t, base, "mean"), 0, 600).anomalous


def test_material_change_rule_rejects_tiny_moves_on_flat_baseline():
    t = np.arange(-600, 600)
    v = np.where(t >= 0, 1.02, 1.0)  # 2% move, infinite z on a zero-IQR baseline
    assert not judge_window(bucketize(t, v, "mean"), 0, 600).anomalous


def test_zscores_robust():
    s = pd.Series([1.0] * 40 + [10.0] * 40, index=range(-600, 600, 15))
    z = zscores(s)
    assert z[s.index >= 0].min() > 3


# ------------------------------------------------------------------ ids
def test_parse_ids():
    r = parse_id("metric:checkoutservice_cpu@0..600")
    assert r.kind == "metric" and r.start == 0 and r.end == 600
    r = parse_id("trace:checkoutservice|op0|p90@-60..120")
    assert r.kind == "trace" and r.start == -60
    assert parse_id("graph:frontend->checkoutservice").kind == "graph"
    with pytest.raises(BadEvidenceId):
        parse_id("checkoutservice cpu is high")


# ------------------------------------------------------------------ tools
def test_tools_are_deterministic(case):
    a = Toolkit(case).call("scan_anomalies", {"modality": "metrics", "top_k": 5})
    b = Toolkit(case).call("scan_anomalies", {"modality": "metrics", "top_k": 5})
    assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)
    assert a["top"][0]["id"].startswith(f"metric:{RC}_")


def test_tools_record_returned_ids(case):
    tk = Toolkit(case)
    out = tk.call("query_metric", {"service": RC, "indicator": "cpu"})
    assert metric_id(f"{RC}_cpu", 0, 600) in tk.returned_ids or any(
        i.startswith(f"metric:{RC}_cpu") for i in tk.returned_ids)
    assert "error" not in out


def test_tool_errors_are_returned_not_raised(case):
    out = Toolkit(case).call("query_metric", {"service": "nosuchservice"})
    assert "error" in out
    out = Toolkit(case).call("no_such_tool", {})
    assert "error" in out


def test_trace_and_log_tools(case):
    tk = Toolkit(case)
    tr = tk.call("trace_stats", {"service": RC})
    assert tr["operations"]
    lg = tk.call("search_logs", {"service": RC, "start": 0, "end": 600})
    assert any("timed out" in g["template"] for g in lg["templates"])


# ------------------------------------------------------------------ evidence check
def test_evidence_check_accepts_returned_anomalous(case):
    eid = metric_id(f"{RC}_cpu", 0, 600)
    chk = check_verdict(case, [eid], RC, {eid})
    assert chk.holds and chk.on_named_service


def test_evidence_check_rejects_not_returned(case):
    eid = metric_id(f"{RC}_cpu", 0, 600)
    assert not check_verdict(case, [eid], RC, set()).holds


def test_evidence_check_rejects_pre_alarm_and_flat(case):
    pre = metric_id(f"{RC}_cpu", -600, -300)
    flat = metric_id("paymentservice_cpu", 0, 600)
    assert not check_verdict(case, [pre], RC, {pre}).holds
    assert not check_verdict(case, [flat], RC, {flat}).holds


def test_evidence_check_rejects_invented_and_graph_only(case):
    fake = "metric:checkoutservice_gpu@0..600"
    assert not check_verdict(case, [fake], RC, {fake}).holds
    g = "graph:frontend->checkoutservice"
    chk = check_verdict(case, [g], RC, {g})
    assert not chk.holds and not chk.cites_anomaly


# ------------------------------------------------------------------ ablation
def test_mask_removes_root_cause_signal(case, masked):
    eid = metric_id(f"{RC}_cpu", 0, 600)
    assert check_verdict(case, [eid], RC, {eid}).holds
    assert not check_verdict(masked, [eid], RC, {eid}).holds
    assert masked.logs[(masked.logs["service"] == RC) & (masked.logs["t"] >= 0)]["message"].str.contains(
        "timed out").sum() == 0
    # other services untouched
    pd.testing.assert_series_equal(case.metrics["frontend_cpu"], masked.metrics["frontend_cpu"])


# ------------------------------------------------------------------ verdict parsing
def test_parse_verdict():
    svcs = ["checkoutservice", "frontend"]
    v, err = parse_verdict({"abstain": False, "root_cause_service": "CheckoutService", "fault_type": "cpu",
                            "evidence": ["x"], "confidence": 2}, svcs)
    assert err is None and v.root_cause_service == "checkoutservice" and v.confidence == 1.0
    assert v.ranked_services[0] == "checkoutservice"
    v, err = parse_verdict({"abstain": False, "root_cause_service": "nope", "fault_type": "cpu"}, svcs)
    assert v is None and "root_cause_service" in err
    v, err = parse_verdict({"abstain": False, "root_cause_service": "frontend", "fault_type": "gpu"}, svcs)
    assert v is None
    v, err = parse_verdict({"abstain": True}, svcs)
    assert v.abstain and v.root_cause_service is None


# ------------------------------------------------------------------ agent loop and replay
def test_scripted_agent_and_exact_replay(case):
    tr = run_agent(case, ScriptedClient(), arm="test", repeat=0)
    assert tr["status"] == "submitted" and tr["simulated"]
    assert tr["verdict"]["root_cause_service"] == RC
    assert tr["evidence_check"]["holds"]
    turns = [s["model_turn"] for s in tr["steps"]]
    again = run_agent(case, ReplayClient(turns, tr["model"]), arm="test", repeat=0)
    assert again["verdict"] == tr["verdict"]
    assert [c["result"] for s in again["steps"] for c in s["tool_calls"]] == [
        c["result"] for s in tr["steps"] for c in s["tool_calls"]]


def test_scripted_agent_abstains_on_masked(masked):
    tr = run_agent(masked, ScriptedClient(), arm="test")
    assert tr["verdict"]["abstain"] or tr["verdict"]["root_cause_service"] != RC


def test_fork_from_checkpoint_reuses_recorded_turns(case):
    tr = run_agent(case, ScriptedClient(), arm="test")
    n = len(tr["steps"])
    forked = run_agent(case, ScriptedClient(), arm="test", fork_from=tr, fork_step=n - 1)
    assert [s["from_checkpoint"] for s in forked["steps"]][: n - 1] == [True] * (n - 1)
    assert forked["verdict"] == tr["verdict"]


def test_usage_cost():
    u = Usage(input_tokens=1_000_000, output_tokens=0)
    assert u.cost("us.anthropic.claude-sonnet-5-5") == pytest.approx(2.0)
