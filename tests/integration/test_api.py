from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rca_agent import replay as replay_mod  # noqa: E402
from rca_agent.agent import run_agent  # noqa: E402
from rca_agent.api import create_app  # noqa: E402
from rca_agent.llm import ScriptedClient  # noqa: E402
from synthetic import RC, make_case  # noqa: E402


@pytest.fixture()
def client(tmp_path, monkeypatch):
    ref = make_case().ref
    loader = lambda r: make_case(variant=r.variant)  # noqa: E731
    monkeypatch.setattr(replay_mod, "ref_for", lambda trace: ref.__class__(
        ref.case, ref.service, ref.fault, ref.repetition, ref.inject_time, ref.split,
        trace["case"].partition("~")[2] or "original"))
    # one recorded run (scripted client: test fixture only)
    trace = run_agent(make_case(), ScriptedClient(), arm="agent-scripted")
    d = tmp_path / "agent-scripted"
    d.mkdir()
    (d / f"{ref.case}__r0.json").write_text(json.dumps(trace))
    app = create_app(refs=[ref], case_loader=loader, runs_dir=tmp_path, allow_live=False)
    return TestClient(app), ref, trace


def test_health_and_cases(client):
    c, ref, _ = client
    assert c.get("/health").json()["status"] == "ok"
    cases = c.get("/api/cases").json()
    assert cases[0]["case"] == ref.case and cases[0]["service"] == RC


def test_tool_call_and_evidence_check(client):
    c, ref, _ = client
    r = c.post("/api/tools/call", json={"case": ref.case, "name": "scan_anomalies", "args": {"modality": "metrics"}})
    assert r.status_code == 200
    top = r.json()["result"]["top"][0]["id"]
    chk = c.post("/api/evidence/check", json={"case": ref.case, "evidence": [top], "service": RC}).json()
    assert chk["holds"] is True
    chk = c.post("/api/evidence/check", json={"case": ref.case, "variant": "mask_root_cause", "evidence": [top],
                                              "service": RC}).json()
    assert chk["holds"] is False


def test_submit_verdict_not_exposed(client):
    c, ref, _ = client
    r = c.post("/api/tools/call", json={"case": ref.case, "name": "submit_verdict", "args": {}})
    assert r.status_code == 422


def test_unknown_case_and_variant(client):
    c, ref, _ = client
    assert c.post("/api/tools/call", json={"case": "nope", "name": "list_services"}).status_code == 404
    assert c.post("/api/tools/call", json={"case": ref.case, "variant": "x", "name": "list_services"}
                  ).status_code == 422


def test_recorded_run_and_replay(client):
    c, ref, trace = client
    r = c.get(f"/api/runs/agent-scripted/{ref.case}")
    assert r.status_code == 200 and r.json()["run_id"] == trace["run_id"]
    out = c.post("/api/investigate", json={"case": ref.case, "arm": "agent-scripted", "mode": "replay"}).json()
    assert out["replay"]["identical"] is True


def test_live_disabled(client):
    c, ref, _ = client
    r = c.post("/api/investigate", json={"case": ref.case, "mode": "live"})
    assert r.status_code == 403
