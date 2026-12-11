"""Load RCAEval RE2-OB cases and derive compact, queryable telemetry from the raw files.

Raw files (from Hugging Face, pinned revision): metrics.parquet (1 s samples, one column per
`<service>_<indicator>`), logs.parquet (one row per log line), traces.parquet (one row per span).

Derived files, written once per case under data/derived/<case>/ by `derive_case`:

- metrics.parquet: the raw metrics with `*_latency-50` dropped and `*_latency-90` renamed to
  `*_latency`, NaN forward-filled then zero-filled (the same preparation RCAEval's main.py does).
- logs.parquet: timestamp, service, template id, message, sorted by time; row number is the log
  line id that evidence can cite.
- log_templates.json: template id -> masked template text.
- spans.parquet: timestamp (s), service, operation, duration (ms), error flag, for server spans.
- graph.json: caller -> callee edges with call counts, from parent/child span pairs.

All times the agent sees are seconds relative to the alarm time (the fault injection time,
which is also what BARO is given).
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
RAW_DIR = ROOT / "data" / "raw"
DERIVED_DIR = ROOT / "data" / "derived"
MANIFEST = ROOT / "bench" / "data_manifest.json"

FAULT_TYPES = ("cpu", "mem", "disk", "delay", "loss", "socket")
# Width of the window each side of the alarm, as RCAEval main.py with --length 20.
HALF_WINDOW_S = 600

_SERVICE_ALIASES = {"frontendservice": "frontend"}


def norm_service(name: str) -> str:
    name = str(name).strip().lower()
    return _SERVICE_ALIASES.get(name, name)


@dataclass(frozen=True)
class CaseRef:
    case: str
    service: str
    fault: str
    repetition: int
    inject_time: int
    split: str
    variant: str = "original"  # "original" or "mask_root_cause"

    @property
    def run_key(self) -> str:
        return self.case if self.variant == "original" else f"{self.case}~{self.variant}"

    @property
    def expect_abstain(self) -> bool:
        return self.variant != "original"


def load_manifest(path: Path = MANIFEST) -> list[CaseRef]:
    man = json.loads(path.read_text())
    return [
        CaseRef(
            case=c["case"],
            service=norm_service(c["root_cause_service"]),
            fault=c["fault"],
            repetition=int(c["repetition"]),
            inject_time=int(c["inject_time"]),
            split=c["split"],
        )
        for c in man["cases"]
    ]


# --------------------------------------------------------------------------- log templates
_MASKS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"), "<id>"),
    (re.compile(r"=\[[^\]]*\]"), "=[<*>]"),
    (re.compile(r"\(context_words=\[[^\]]*\]\)"), "(context_words=[<*>])"),
    (re.compile(r'"[^"]*"'), '"<*>"'),
    (re.compile(r"\b[0-9A-Z]{10}\b"), "<id>"),
    (re.compile(r"\b[0-9a-f]{16,}\b"), "<hex>"),
    (re.compile(r"\d+(\.\d+)?"), "<n>"),
    (re.compile(r"\s+"), " "),
]


def log_template(message: str) -> str:
    s = str(message)
    for pat, rep in _MASKS:
        s = pat.sub(rep, s)
    return s.strip()[:200]


def template_id(service: str, template: str) -> str:
    return hashlib.sha1(f"{service}|{template}".encode()).hexdigest()[:8]


# --------------------------------------------------------------------------- derivation
def derive_case(case: str, raw_dir: Path = RAW_DIR, out_dir: Path = DERIVED_DIR) -> Path:
    src, dst = raw_dir / case, out_dir / case
    if (dst / "graph.json").exists():
        return dst
    dst.mkdir(parents=True, exist_ok=True)
    inject = int((src / "inject_time.txt").read_text().strip())

    m = pd.read_parquet(src / "metrics.parquet")
    m = m.loc[:, ~m.columns.str.endswith("_latency-50")]
    m = m.rename(columns={c: c.replace("_latency-90", "_latency") for c in m.columns})
    m = m.replace([np.inf, -np.inf], np.nan).ffill().fillna(0)
    m["time"] = m["time"].astype("int64")
    m.to_parquet(dst / "metrics.parquet", index=False)

    logs = pd.read_parquet(src / "logs.parquet")
    logs = logs.rename(columns={"container_name": "service"})
    logs["service"] = logs["service"].map(norm_service)
    logs["timestamp"] = logs["timestamp"].astype("int64")
    logs["message"] = logs["message"].astype(str)
    logs["template"] = logs["message"].map(log_template)
    logs["tid"] = [template_id(s, t) for s, t in zip(logs["service"], logs["template"], strict=True)]
    logs = logs.sort_values(["timestamp", "service", "message"], kind="stable").reset_index(drop=True)
    templates = (
        logs.drop_duplicates("tid")[["tid", "service", "template"]].set_index("tid").to_dict("index")
    )
    logs[["timestamp", "service", "tid", "message"]].to_parquet(dst / "logs.parquet", index=False)
    (dst / "log_templates.json").write_text(json.dumps(templates, sort_keys=True))

    t = pd.read_parquet(
        src / "traces.parquet",
        columns=["spanID", "parentSpanID", "serviceName", "operationName", "startTime", "duration",
                 "statusCode"],
    )
    t["service"] = t["serviceName"].map(norm_service)
    parent = t[["spanID", "service"]].rename(columns={"spanID": "parentSpanID", "service": "caller"})
    pairs = t[["parentSpanID", "service"]].merge(parent, on="parentSpanID", how="inner")
    pairs = pairs[pairs["caller"] != pairs["service"]]
    edges = pairs.groupby(["caller", "service"]).size().reset_index(name="calls")
    graph = {
        "edges": [
            {"caller": r.caller, "callee": r.service, "calls": int(r.calls)}
            for r in edges.sort_values(["caller", "service"]).itertuples()
        ]
    }
    # Server spans only: a span is the service's own work when its operation names its own
    # gRPC service ("grpc.hipstershop.CurrencyService/Convert" on currencyservice) or when it
    # is the root (frontend HTTP). Client spans of a caller are kept too, under the caller,
    # since that is how the caller observes a slow dependency.
    spans = pd.DataFrame({
        "ts": (t["startTime"].astype("int64") // 1_000_000).astype("int64"),
        "service": t["service"],
        "operation": t["operationName"].astype(str),
        "duration_ms": t["duration"].astype("float64") / 1000.0,
        "error": t["statusCode"].fillna(0).astype("int64").ne(0).astype("int8"),
    })
    spans = spans[(spans["ts"] >= inject - HALF_WINDOW_S - 120) & (spans["ts"] < inject + HALF_WINDOW_S + 120)]
    spans = spans.sort_values(["ts", "service", "operation"], kind="stable").reset_index(drop=True)
    spans.to_parquet(dst / "spans.parquet", index=False)
    (dst / "graph.json").write_text(json.dumps(graph, sort_keys=True))
    return dst


# --------------------------------------------------------------------------- loaded case
@dataclass
class CaseData:
    """Telemetry of one case, times relative to the alarm (seconds)."""

    ref: CaseRef
    metrics: pd.DataFrame  # columns: t, <service>_<indicator>...
    logs: pd.DataFrame  # t, service, tid, message, line (stable line id)
    templates: dict[str, dict[str, str]]
    spans: pd.DataFrame  # t, service, operation, duration_ms, error
    graph: list[dict]
    meta: dict = field(default_factory=dict)

    @property
    def services(self) -> list[str]:
        svcs = {c.rsplit("_", 1)[0] for c in self.metrics.columns if c != "t"}
        svcs |= set(self.logs["service"].unique()) | set(self.spans["service"].unique())
        return sorted(svcs)

    def metric_names(self, service: str | None = None) -> list[str]:
        cols = [c for c in self.metrics.columns if c != "t"]
        if service is None:
            return cols
        return [c for c in cols if c.rsplit("_", 1)[0] == service]


def load_case(ref: CaseRef, derived_dir: Path = DERIVED_DIR) -> CaseData:
    base = _load_original(ref.case, ref.inject_time, str(derived_dir))
    data = CaseData(
        ref=ref,
        metrics=base.metrics,
        logs=base.logs,
        templates=base.templates,
        spans=base.spans,
        graph=base.graph,
    )
    if ref.variant == "mask_root_cause":
        from .ablation import mask_root_cause

        data = mask_root_cause(data)
    return data


@lru_cache(maxsize=16)
def _load_original(case: str, inject: int, derived_dir: str) -> CaseData:
    d = Path(derived_dir) / case
    if not (d / "graph.json").exists():
        derive_case(case, out_dir=Path(derived_dir))
    lo, hi = -HALF_WINDOW_S, HALF_WINDOW_S
    m = pd.read_parquet(d / "metrics.parquet")
    m.insert(0, "t", m.pop("time") - inject)
    m = m[(m["t"] >= lo) & (m["t"] < hi)].reset_index(drop=True)
    logs = pd.read_parquet(d / "logs.parquet")
    logs["line"] = [f"L{i}" for i in range(len(logs))]
    logs.insert(0, "t", logs.pop("timestamp") - inject)
    logs = logs[(logs["t"] >= lo) & (logs["t"] < hi)].reset_index(drop=True)
    spans = pd.read_parquet(d / "spans.parquet")
    spans.insert(0, "t", spans.pop("ts") - inject)
    spans = spans[(spans["t"] >= lo) & (spans["t"] < hi)].reset_index(drop=True)
    templates = json.loads((d / "log_templates.json").read_text())
    graph = json.loads((d / "graph.json").read_text())["edges"]
    ref = CaseRef(case, "", "", 0, inject, "")
    return CaseData(ref, m, logs, templates, spans, graph)
