"""HTTP service: the read-only tools, the evidence check, recorded runs, replay, and the UI.

    uv run uvicorn rca_agent.api:app --port 8000

Live investigations call Bedrock and need AWS credentials (`mode: "live"`); everything else
works offline from the downloaded cases and the recorded traces.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .agent import run_agent
from .data import CaseData, CaseRef, load_case, load_manifest
from .evidence import check_verdict
from .llm import make_client
from .replay import replay_trace
from .tools import TOOL_SPECS, Toolkit

ROOT = Path(__file__).resolve().parents[2]
UI_DIR = ROOT / "ui"
RUNS_DIR = ROOT / "bench" / "results" / "raw"
VARIANTS = ("original", "mask_root_cause")


class ToolCallIn(BaseModel):
    case: str
    variant: str = "original"
    name: str
    args: dict[str, Any] = Field(default_factory=dict)


class EvidenceIn(BaseModel):
    case: str
    variant: str = "original"
    evidence: list[str]
    service: str | None = None


class InvestigateIn(BaseModel):
    case: str
    variant: str = "original"
    mode: str = "replay"  # replay a recorded run, or "live" (calls Bedrock)
    arm: str = "agent-sonnet-5.5"
    repeat: int = 0
    model: str = "us.anthropic.claude-sonnet-5-5"


def create_app(
    refs: list[CaseRef] | None = None,
    case_loader: Callable[[CaseRef], CaseData] = load_case,
    runs_dir: Path = RUNS_DIR,
    allow_live: bool | None = None,
) -> FastAPI:
    app = FastAPI(title="rca-agent-real-telemetry", version="0.1.0")
    by_case: dict[str, CaseRef] = {}

    def refs_now() -> dict[str, CaseRef]:
        if not by_case:
            for r in refs if refs is not None else _safe_manifest():
                by_case[r.case] = r
        return by_case

    live_ok = (os.environ.get("RCA_ALLOW_LIVE") == "1") if allow_live is None else allow_live

    def ref_of(case: str, variant: str) -> CaseRef:
        r = refs_now().get(case)
        if r is None:
            raise HTTPException(404, f"unknown case {case!r}")
        if variant not in VARIANTS:
            raise HTTPException(422, f"variant must be one of {VARIANTS}")
        return CaseRef(r.case, r.service, r.fault, r.repetition, r.inject_time, r.split, variant)

    def load(case: str, variant: str) -> CaseData:
        try:
            return case_loader(ref_of(case, variant))
        except FileNotFoundError as exc:
            raise HTTPException(503, f"case data not downloaded: {exc}") from exc

    def trace_path(arm: str, case: str, variant: str, repeat: int) -> Path:
        key = case if variant == "original" else f"{case}~{variant}"
        return runs_dir / arm / f"{key}__r{repeat}.json"

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {"status": "ok", "cases": len(refs_now()), "live_enabled": live_ok}

    @app.get("/api/cases")
    def cases() -> list[dict[str, Any]]:
        return [{"case": r.case, "service": r.service, "fault": r.fault, "repetition": r.repetition,
                 "split": r.split} for r in refs_now().values()]

    @app.get("/api/tools")
    def tools() -> list[dict[str, Any]]:
        return TOOL_SPECS

    @app.post("/api/tools/call")
    def call_tool(body: ToolCallIn) -> dict[str, Any]:
        if body.name == "submit_verdict":
            raise HTTPException(422, "submit_verdict is not a read-only tool")
        tk = Toolkit(load(body.case, body.variant))
        return {"result": tk.call(body.name, body.args), "returned_ids": sorted(tk.returned_ids)}

    @app.post("/api/evidence/check")
    def evidence(body: EvidenceIn) -> dict[str, Any]:
        # returned=None: check existence and anomaly only (no tool-provenance requirement)
        return check_verdict(load(body.case, body.variant), body.evidence, body.service, None).to_dict()

    @app.get("/api/runs/{arm}/{case}")
    def get_run(arm: str, case: str, variant: str = "original", repeat: int = 0) -> JSONResponse:
        p = trace_path(arm, case, variant, repeat)
        if not p.exists():
            raise HTTPException(404, "no recorded run")
        return JSONResponse(json.loads(p.read_text()))

    @app.post("/api/investigate")
    def investigate(body: InvestigateIn) -> dict[str, Any]:
        if body.mode == "replay":
            p = trace_path(body.arm, body.case, body.variant, body.repeat)
            if not p.exists():
                raise HTTPException(404, "no recorded run to replay")
            trace = json.loads(p.read_text())
            return {"trace": trace, "replay": replay_trace(trace, case_loader=lambda _r: load(body.case, body.variant))}
        if body.mode == "live":
            if not live_ok:
                raise HTTPException(403, "live investigations are disabled; set RCA_ALLOW_LIVE=1")
            case = load(body.case, body.variant)
            return {"trace": run_agent(case, make_client(body.model), arm=body.arm + "+live", repeat=body.repeat)}
        raise HTTPException(422, "mode must be replay or live")

    if UI_DIR.exists():
        # mounted last so the API routes above take precedence; serves index.html at /
        app.mount("/", StaticFiles(directory=UI_DIR, html=True), name="ui")

    return app


def _safe_manifest() -> list[CaseRef]:
    try:
        return load_manifest()
    except FileNotFoundError:
        return []


app = create_app()
