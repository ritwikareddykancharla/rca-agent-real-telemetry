"""Download the RCAEval RE2-OB subset from Hugging Face, pinned to one dataset revision.

    uv run --extra data python bench/download_data.py            # download and write checksums
    uv run --extra data python bench/download_data.py --verify   # check files against bench/data_manifest.json

Subset: all 90 RE2-OB cases (Online Boutique: 5 root-cause services x 6 fault types x
3 repetitions). Repetition 1 is the development split used while writing prompts and
thresholds; repetitions 2 and 3 are the held-out test split that the headline numbers use.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

REPO_ID = "phamquiluan/RCAEval"
REVISION = "8b6c06a7a15bcecdbf70b611a13b789c5925dc17"  # HF dataset commit, checked 2026-12-11
DATASET = "RE2-OB"
ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data" / "raw"
MANIFEST = ROOT / "bench" / "data_manifest.json"
FILES = ("inject_time.txt", "metrics.parquet", "logs.parquet", "traces.parquet")


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def select_cases(index_path: Path) -> list[dict]:
    import pandas as pd

    idx = pd.read_parquet(index_path)
    sub = idx[idx.dataset == DATASET].sort_values("case")
    cols = ["case", "root_cause_service", "fault", "repetition", "inject_time", "n_metrics", "n_logs", "n_traces"]
    out = []
    for row in sub[cols].to_dict("records"):
        row = {k: (v.item() if hasattr(v, "item") else v) for k, v in row.items()}
        row["split"] = "dev" if row["repetition"] == 1 else "test"
        out.append(row)
    return out


def download() -> None:
    from huggingface_hub import hf_hub_download, snapshot_download

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    idx = Path(hf_hub_download(REPO_ID, "cases.parquet", repo_type="dataset", revision=REVISION,
                               local_dir=DATA_DIR))
    cases = select_cases(idx)
    snapshot_download(
        REPO_ID,
        repo_type="dataset",
        revision=REVISION,
        allow_patterns=[f"{c['case']}/*" for c in cases],
        local_dir=DATA_DIR,
        max_workers=8,
    )
    files: dict[str, str] = {"cases.parquet": sha256(idx)}
    for c in cases:
        for name in FILES:
            p = DATA_DIR / c["case"] / name
            if p.exists():
                files[f"{c['case']}/{name}"] = sha256(p)
    MANIFEST.write_text(json.dumps({
        "source": f"https://huggingface.co/datasets/{REPO_ID}",
        "revision": REVISION,
        "dataset": DATASET,
        "selection": "all RE2-OB cases; split = dev if repetition == 1 else test",
        "cases": cases,
        "sha256": files,
    }, indent=1) + "\n")
    print(f"{len(cases)} cases, {len(files)} files; manifest at {MANIFEST.relative_to(ROOT)}")


def verify() -> int:
    man = json.loads(MANIFEST.read_text())
    bad = 0
    for rel, digest in man["sha256"].items():
        p = DATA_DIR / rel
        if not p.exists() or sha256(p) != digest:
            print(f"mismatch: {rel}")
            bad += 1
    print(f"{len(man['sha256']) - bad} of {len(man['sha256'])} files match")
    return 1 if bad else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--verify", action="store_true")
    a = ap.parse_args()
    sys.exit(verify() if a.verify else download())
