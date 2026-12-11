"""Anomaly statistics shared by the tools, the evidence check and the telemetry summary.

Every series is put into 15-second buckets. The baseline is the pre-alarm part of the case
window, [-600 s, 0). A bucket's score is its robust z: (value - baseline median) / baseline IQR,
the same scaling BARO uses (sklearn RobustScaler). A bucket counts as anomalous when
|z| > 3 and it also differs from the baseline median by more than 10% (so that a series with
almost no baseline spread does not flag on noise). When the baseline IQR is zero the scale falls
back to the baseline standard deviation, then to 5% of the baseline median, then to 1e-6, so a
series that never moved before the alarm and moves after it scores high.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

BUCKET_S = 15
BASELINE = (-600, 0)
Z_THRESHOLD = 3.0
MIN_ANOMALOUS_BUCKETS = 2
MIN_RELATIVE_CHANGE = 0.10  # a bucket must also differ from the baseline median by 10%


@dataclass(frozen=True)
class Baseline:
    median: float
    scale: float


def baseline_of(values: np.ndarray) -> Baseline:
    v = values[~np.isnan(values)]
    if v.size == 0:
        return Baseline(0.0, 1e-6)
    med = float(np.median(v))
    q75, q25 = np.percentile(v, [75, 25])
    scale = float(q75 - q25)
    if scale <= 0:
        scale = float(np.std(v))
    if scale <= 0:
        scale = abs(med) * 0.05
    if scale <= 0:
        scale = 1e-6
    return Baseline(med, scale)


def bucketize(t: np.ndarray, values: np.ndarray | None, how: str, lo: int = -600, hi: int = 600) -> pd.Series:
    """Aggregate samples into 15 s buckets labelled by their start time.

    how: "mean" (metrics), "count" (log lines, spans), "p90" (latency), "error_rate".
    Buckets with no samples are 0 for "count" and NaN otherwise."""
    edges = np.arange(lo, hi + BUCKET_S, BUCKET_S)
    labels = edges[:-1]
    idx = np.floor((np.asarray(t) - lo) / BUCKET_S).astype(int)
    ok = (idx >= 0) & (idx < len(labels))
    idx = idx[ok]
    if how == "count":
        counts = np.bincount(idx, minlength=len(labels)).astype(float)
        return pd.Series(counts, index=labels)
    vals = np.asarray(values, dtype=float)[ok]
    df = pd.DataFrame({"b": labels[idx], "v": vals})
    g = df.groupby("b")["v"]
    if how == "mean":
        out = g.mean()
    elif how == "p90":
        out = g.quantile(0.9)
    elif how == "error_rate":
        out = g.mean()
    else:
        raise ValueError(how)
    return out.reindex(labels)


def zscores(buckets: pd.Series) -> pd.Series:
    base = buckets[(buckets.index >= BASELINE[0]) & (buckets.index < BASELINE[1])].to_numpy()
    b = baseline_of(base)
    return (buckets - b.median) / b.scale


def _material(buckets: pd.Series) -> pd.Series:
    """True where a bucket differs from the baseline median by more than 10% of it."""
    base = buckets[(buckets.index >= BASELINE[0]) & (buckets.index < BASELINE[1])].dropna()
    med = float(base.median()) if not base.empty else 0.0
    if med == 0:
        return buckets.notna()
    return (buckets - med).abs() > MIN_RELATIVE_CHANGE * abs(med)


@dataclass(frozen=True)
class WindowVerdict:
    anomalous: bool
    max_abs_z: float
    anomalous_buckets: int
    post_buckets: int
    direction: str  # "up", "down" or "flat"
    reason: str


def judge_window(buckets: pd.Series, start: int, end: int, *, new_if_absent: bool = False) -> WindowVerdict:
    """Is the cited window [start, end) anomalous relative to the pre-alarm baseline?

    Only buckets at or after the alarm (t >= 0) that fall inside the window count. The window
    is anomalous when at least two of them (one, if the window holds only one post-alarm
    bucket) have |z| > 3. With `new_if_absent` (log templates), a template that never appeared
    in the baseline and appears 3 or more times in the window is anomalous."""
    z = zscores(buckets)
    sel = (z.index >= max(start, 0)) & (z.index < end) & (z.index + BUCKET_S > max(start, 0))
    post = z[sel].dropna()
    if post.empty:
        return WindowVerdict(False, 0.0, 0, 0, "flat", "window has no post-alarm data")
    material = _material(buckets)[post.index]
    hits = int(((post.abs() > Z_THRESHOLD) & material).sum())
    need = min(MIN_ANOMALOUS_BUCKETS, len(post))
    peak = float(post.abs().max())
    direction = "up" if post.mean() > 0 else "down"
    if new_if_absent:
        base = buckets[(buckets.index >= BASELINE[0]) & (buckets.index < BASELINE[1])]
        after = buckets[sel]
        if float(base.sum()) == 0 and float(after.sum()) >= 3:
            return WindowVerdict(True, peak, hits, len(post), "up", "absent before the alarm, present after")
    if hits >= need:
        return WindowVerdict(True, peak, hits, len(post), direction,
                             f"{hits} of {len(post)} post-alarm buckets beyond |z|>3")
    return WindowVerdict(False, peak, hits, len(post), direction if peak > 1 else "flat",
                         f"only {hits} of {len(post)} post-alarm buckets beyond |z|>3 (need {need})")


def series_score(buckets: pd.Series) -> float:
    """Ranking score: largest |z| over post-alarm buckets."""
    z = zscores(buckets)
    post = z[z.index >= 0].dropna()
    return float(post.abs().max()) if not post.empty else 0.0


def relative_change(buckets: pd.Series) -> float | None:
    """Post-alarm median bucket vs baseline median, in percent (None when the baseline is 0)."""
    base = buckets[(buckets.index >= BASELINE[0]) & (buckets.index < BASELINE[1])].dropna()
    post = buckets[buckets.index >= 0].dropna()
    if base.empty or post.empty or float(base.median()) == 0:
        return None
    return round(100.0 * (float(post.median()) - float(base.median())) / abs(float(base.median())), 1)
