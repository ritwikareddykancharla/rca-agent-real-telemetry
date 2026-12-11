"""Generates doc/architecture.excalidraw. Run from the repository root:

    python doc/make_architecture.py
    node ../scripts/excalidraw-render/render.mjs doc/architecture.excalidraw doc/architecture.svg

The .excalidraw file opens and edits at excalidraw.com; doc/architecture.svg is the rendered copy
shown in the README. Boxes sit on a 5 x 4 grid and every arrow is horizontal or vertical.
"""

import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from excal import (  # noqa: E402
    BG_BLUE,
    BG_GRAY,
    BG_GREEN,
    BG_ORANGE,
    BG_RED,
    BG_YELLOW,
    RED,
    STROKE_BLUE,
    STROKE_GREEN,
    STROKE_YELLOW,
    Diagram,
)

W, H = 250, 110
COL = [40, 380, 720, 1060, 1400]
ROW = [130, 310, 490, 670]


def x(c: int, f: float = 0.5) -> float:
    return COL[c] + W * f


def y(r: int, f: float = 0.5) -> float:
    return ROW[r] + H * f


d = Diagram()
d.title(
    "rca-agent-real-telemetry",
    "Black arrows: data and control path.   Red dashed arrows: failure handling (throttled model calls, citations that fail the check).",
)


def box(id_, c, r, text, **kw):
    d.box(id_, COL[c], ROW[r], W, H, text, size=kw.pop("size", 15), **kw)


box("hf", 0, 0, "RCAEval RE2-OB dataset\n(Hugging Face), pinned\nrevision, sha256 per file", bg=BG_YELLOW, stroke=STROKE_YELLOW)
box("derive", 0, 1, "download_data.py, derive_case\nmetrics, log templates,\nspans, call graph", bg=BG_GRAY)
box("case", 0, 2, "Case telemetry\n[-600 s, +600 s) around\nthe alarm", bg=BG_YELLOW, stroke=STROKE_YELLOW)
box("mask", 0, 3, "mask_root_cause\nroot-cause service gets its\nown pre-alarm data", bg=BG_ORANGE)
box("baro", 1, 1, "BARO (RCAEval code)\nmetrics and multi-source,\noriginal and masked", bg=BG_GREEN, stroke=STROKE_GREEN)
box("tools", 1, 2, "Read-only tools\nscan, query_metric, search_logs,\ntrace_stats, graph", bg=BG_BLUE, stroke=STROKE_BLUE)
box("llm", 2, 1, "LLMClient (Bedrock Converse)\nHaiku 5.5, Sonnet 5.5,\nQwen3-235B", bg=BG_GRAY)
box("loop", 2, 2, "Agent loop\nplain tool-use loop,\nat most 12 tool calls", bg=BG_BLUE, stroke=STROKE_BLUE)
box("throttle", 2, 3, "Throttled or failed call\nbackoff and retry;\nrun kept, marked error", bg=BG_RED, stroke=RED)
box("single", 3, 1, "Single-shot baseline\nsummary built with the same\ntools, one model call", bg=BG_GRAY)
box("verdict", 3, 2, "Verdict\nservice, fault type, evidence ids,\nconfidence, or abstain", bg=BG_BLUE, stroke=STROKE_BLUE)
box("check", 3, 3, "Evidence check\nreturned by a tool? exists?\nanomalous vs baseline?", bg=BG_GREEN, stroke=STROKE_GREEN)
box("ui", 4, 0, "FastAPI + static UI\nincident timeline,\nresult tables", bg=BG_GRAY)
box("score", 4, 1, "summarize.py\nbootstrap CIs, paired diffs,\nerror categories", bg=BG_GRAY)
box("trace", 4, 2, "Trace JSON per run\nevery model turn and\nevery tool result", bg=BG_YELLOW, stroke=STROKE_YELLOW)
box("replay", 4, 3, "Replay and fork\nrecorded turns, live tools;\nresume from a checkpoint", bg=BG_BLUE, stroke=STROKE_BLUE)

# data preparation (column 0, top to bottom)
d.arrow([(x(0), y(0, 1)), (x(0), y(1, 0))], start="hf", end="derive", label="snapshot", label_at=(x(0) + 12, y(0, 1) + 22))
d.arrow([(x(0), y(1, 1)), (x(0), y(2, 0))], start="derive", end="case", label="parquet", label_at=(x(0) + 12, y(1, 1) + 22))
d.arrow([(x(0), y(2, 1)), (x(0), y(3, 0))], start="case", end="mask", label="ablation set", label_at=(x(0) + 12, y(2, 1) + 22))
# telemetry into the baseline and the tools
d.arrow([(COL[0] + W, y(2, 0.25)), (COL[0] + W + 40, y(2, 0.25)), (COL[0] + W + 40, y(1, 0.5)), (COL[1], y(1, 0.5))],
        start="case", end="baro")
d.arrow([(COL[0] + W, y(2, 0.6)), (COL[1], y(2, 0.6))], start="case", end="tools")
d.arrow([(COL[0] + W, y(3)), (COL[0] + W + 40, y(3)), (COL[0] + W + 40, y(2, 0.85)), (COL[1], y(2, 0.85))],
        start="mask", end="tools", label="masked case", label_at=(COL[0] + W + 50, y(3) - 4))
# agent loop
d.arrow([(COL[2], y(2, 0.3)), (COL[1] + W, y(2, 0.3))], start="loop", end="tools", label="tool call", label_at=(COL[1] + W + 10, y(2, 0.3) - 24))
d.arrow([(COL[1] + W, y(2, 0.7)), (COL[2], y(2, 0.7))], start="tools", end="loop", label="results", label_at=(COL[1] + W + 6, y(2, 0.7) + 6))
d.arrow([(x(2), y(1, 1)), (x(2), y(2, 0))], start="llm", end="loop", both=True, label="model turns", label_at=(x(2) + 12, y(1, 1) + 22))
d.arrow([(COL[2] + W, y(2)), (COL[3], y(2))], start="loop", end="verdict", label="verdict", label_at=(COL[2] + W + 14, y(2) - 26))
d.arrow([(COL[3], y(1)), (COL[2] + W, y(1))], start="single", end="llm", label="one call", label_at=(COL[2] + W + 14, y(1) - 26))
d.arrow([(x(3), y(1, 1)), (x(3), y(2, 0))], start="single", end="verdict", label="JSON verdict", label_at=(x(3) + 12, y(1, 1) + 22))
d.arrow([(x(3), y(2, 1)), (x(3), y(3, 0))], start="verdict", end="check", label="cited ids", label_at=(x(3) + 12, y(2, 1) + 22))
d.arrow([(COL[3] + W, y(2, 0.35)), (COL[4], y(2, 0.35))], start="verdict", end="trace", label="recorded", label_at=(COL[3] + W + 8, y(2, 0.35) - 26))
# results
d.arrow([(x(4), y(2, 0)), (x(4), y(1, 1))], start="trace", end="score", label="test runs", label_at=(x(4) + 12, y(1, 1) + 22))
d.arrow([(x(4), y(1, 0)), (x(4), y(0, 1))], start="score", end="ui", label="results.json", label_at=(x(4) + 12, y(0, 1) + 22))
d.arrow([(x(1), y(1, 0)), (x(1), ROW[1] - 35), (x(4, 0.25), ROW[1] - 35), (x(4, 0.25), y(1, 0))], start="baro", end="score",
        label="rankings, scores", label_at=(x(1) + 14, ROW[1] - 62))
# replay
d.arrow([(x(4), y(2, 1)), (x(4), y(3, 0))], start="trace", end="replay", label="checkpoint", label_at=(x(4) + 12, y(2, 1) + 22))
d.arrow([(x(4), y(3, 1)), (x(4), y(3, 1) + 50), (x(1), y(3, 1) + 50), (x(1), y(2, 1))], start="replay", end="tools",
        label="re-run tools with the recorded model turns; compare byte for byte", label_at=(x(1) + 14, y(3, 1) + 56))
# failure paths
d.arrow([(x(2, 0.65), y(2, 1)), (x(2, 0.65), y(3, 0))], start="loop", end="throttle", color=RED, dashed=True,
        label="ThrottlingException", label_at=(x(2, 0.65) + 10, y(2, 1) + 22))
d.arrow([(x(2, 0.35), y(3, 0)), (x(2, 0.35), y(2, 1))], start="throttle", end="loop", color=RED, dashed=True,
        label="retry", label_at=(x(2, 0.35) - 52, y(2, 1) + 22))
d.arrow([(COL[3] + W, y(3)), (COL[3] + W + 45, y(3)), (COL[3] + W + 45, y(2, 0.75)), (COL[4], y(2, 0.75))],
        start="check", end="trace", color=RED, dashed=True, label="fails", label_at=(COL[3] + W + 8, y(3) + 8))

d.save(str(pathlib.Path(__file__).resolve().parent / "architecture.excalidraw"))
print("wrote doc/architecture.excalidraw")
