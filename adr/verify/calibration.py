"""Calibration of the model tiers, per (model, prompt version, claim kind).

A raw model probability means little until it is checked against labels. This
fits a map from raw score to calibrated probability: isotonic regression when
there are enough labels, temperature scaling when they are thin. It reports the
expected calibration error (ECE), and the precision on "supported" at the
policy's threshold with a Wilson interval. A kind whose interval's lower bound
misses the bar ships off: its tier stays advise-only.

Calibrations are files named by the hash of their content, pinned per verdict
through the verifier version. A model or prompt version change finds no entry,
so its tier is advise-only until it is recalibrated.
"""

from __future__ import annotations

import bisect
import hashlib
import json
import math
from dataclasses import asdict, dataclass, field
from pathlib import Path

ISOTONIC_MIN = 50  # fewer labels than this: temperature scaling
PRECISION_BAR = 0.95


@dataclass
class Entry:
    model: str
    version: str
    kind: str
    # "isotonic" or "temperature", fitted on labelled claims; or "outcome": the raw
    # score as is, enabled by the run outcomes of the decision it drives.
    method: str
    params: dict[str, list[float] | float]
    n: int  # labels it was fitted on
    ece: float  # on the held-apart labels
    threshold: float  # the policy's supported threshold, on the calibrated scale
    precision: float | None  # precision on supported at the threshold
    precision_low: float | None  # Wilson lower bound
    supported_n: int  # verdicts at or above the threshold
    enabled: bool  # the supported lower bound clears PRECISION_BAR
    # The same for refuted: 1 - p at or above the policy's refuted threshold.
    refuted_threshold: float = 0.8
    refuted_precision: float | None = None
    refuted_precision_low: float | None = None
    refuted_n: int = 0
    refuted_enabled: bool = False

    def apply(self, raw: float) -> float:
        if self.method == "outcome":
            return raw
        if self.method == "isotonic":
            xs = self.params["x"]
            ys = self.params["y"]
            assert isinstance(xs, list) and isinstance(ys, list)
            i = bisect.bisect_right(xs, raw) - 1
            return ys[max(0, min(i, len(ys) - 1))]
        t = self.params["t"]
        assert isinstance(t, float)
        return _sigmoid(_logit(raw) / t)


def _key(model: str, version: str, kind: str) -> str:
    return f"{model}|{version}|{kind}"


@dataclass
class Calibration:
    entries: dict[str, Entry] = field(default_factory=dict)

    @property
    def id(self) -> str:
        raw = json.dumps({k: asdict(e) for k, e in sorted(self.entries.items())}, sort_keys=True)
        return hashlib.sha256(raw.encode()).hexdigest()

    def calibrate(
        self, model: str, version: str, kind: str, raw: float
    ) -> tuple[float, bool, bool] | None:
        """The calibrated probability and whether it may settle supported and
        refuted, or None when this model, version and kind have no calibration
        enabled in either direction (advise only)."""
        entry = self.entries.get(_key(model, version, kind))
        if entry is None or not (entry.enabled or entry.refuted_enabled):
            return None
        return entry.apply(raw), entry.enabled, entry.refuted_enabled

    def save(self, directory: Path) -> Path:
        """Write the file under its content hash and point ``current`` at it."""
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{self.id}.json"
        path.write_text(json.dumps({k: asdict(e) for k, e in self.entries.items()}, indent=1))
        (directory / "current").write_text(self.id + "\n")
        return path

    @classmethod
    def load(cls, directory: Path) -> Calibration | None:
        """The current calibration, or None. A file whose content doesn't match its
        name was edited by hand and is not trusted."""
        try:
            cid = (directory / "current").read_text().strip()
            raw = json.loads((directory / f"{cid}.json").read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            return None
        calibration = cls({k: Entry(**v) for k, v in raw.items()})
        return calibration if calibration.id == cid else None


def _logit(p: float) -> float:
    p = min(max(p, 1e-6), 1 - 1e-6)
    return math.log(p / (1 - p))


def _sigmoid(x: float) -> float:
    return 1 / (1 + math.exp(-x))


def fit_isotonic(points: list[tuple[float, int]]) -> tuple[list[float], list[float]]:
    """Pool adjacent violators: a non-decreasing step function from score to the
    observed rate of label 1. Returns the step starts and their values. Equal
    scores are one block from the start, so a tie can't split into steps."""
    grouped: dict[float, list[float]] = {}
    for score, label in points:
        total = grouped.setdefault(score, [0.0, 0.0])
        total[0] += label
        total[1] += 1
    blocks: list[list[float]] = []  # [start score, sum of labels, count]
    for score in sorted(grouped):
        blocks.append([score, grouped[score][0], grouped[score][1]])
        while len(blocks) > 1 and blocks[-2][1] / blocks[-2][2] > blocks[-1][1] / blocks[-1][2]:
            start, s, n = blocks[-2]
            blocks[-2:] = [[start, s + blocks[-1][1], n + blocks[-1][2]]]
    return [b[0] for b in blocks], [b[1] / b[2] for b in blocks]


def fit_temperature(points: list[tuple[float, int]]) -> float:
    """The temperature that minimises log loss of sigmoid(logit(p) / t), by grid."""

    def loss(t: float) -> float:
        total = 0.0
        for p, y in points:
            q = min(max(_sigmoid(_logit(p) / t), 1e-9), 1 - 1e-9)
            total -= y * math.log(q) + (1 - y) * math.log(1 - q)
        return total

    return min((0.25 + 0.05 * i for i in range(96)), key=loss)


def ece(probabilities: list[float], labels: list[int], bins: int = 10) -> float:
    """Expected calibration error: the gap between confidence and accuracy,
    averaged over equal-width bins and weighted by their size."""
    total = len(probabilities)
    if total == 0:
        return 0.0
    error = 0.0
    for b in range(bins):
        lo, hi = b / bins, (b + 1) / bins
        idx = [i for i, p in enumerate(probabilities) if lo <= p < hi or (b == bins - 1 and p == 1)]
        if idx:
            conf = sum(probabilities[i] for i in idx) / len(idx)
            acc = sum(labels[i] for i in idx) / len(idx)
            error += len(idx) / total * abs(conf - acc)
    return error


def wilson_low(successes: int, n: int, z: float = 1.96) -> float:
    """The lower bound of the Wilson score interval for a proportion."""
    if n == 0:
        return 0.0
    p = successes / n
    centre = p + z * z / (2 * n)
    spread = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return (centre - spread) / (1 + z * z / n)


Points = list[tuple[float, int]]


def split(items: list[tuple[str, float, int]], held_out: float = 0.3) -> tuple[Points, Points]:
    """Split (id, score, label) items into fit and held-apart sets by a hash of
    the id, so the same item always lands on the same side."""
    fit_set: Points = []
    eval_set: Points = []
    for item_id, score, label in items:
        bucket = int(hashlib.sha256(item_id.encode()).hexdigest()[:8], 16) / 0xFFFFFFFF
        (eval_set if bucket < held_out else fit_set).append((score, label))
    return fit_set, eval_set


def fit(
    model: str,
    version: str,
    kind: str,
    fit_points: list[tuple[float, int]],
    eval_points: list[tuple[float, int]],
    threshold: float,
    refuted_threshold: float = 0.8,
    bar: float = PRECISION_BAR,
) -> Entry:
    """Fit one entry on (raw score, label) pairs, where label 1 means the claim
    holds, and measure it on held-apart pairs it never saw."""
    params: dict[str, list[float] | float]
    if len(fit_points) >= ISOTONIC_MIN:
        xs, ys = fit_isotonic(fit_points)
        method, params = "isotonic", {"x": xs, "y": ys}
    else:
        method, params = "temperature", {"t": fit_temperature(fit_points) if fit_points else 1.0}
    entry = Entry(
        model, version, kind, method, params, len(fit_points), 0.0, threshold, None, None, 0, False
    )
    calibrated = [entry.apply(p) for p, _ in eval_points]
    entry.ece = ece(calibrated, [y for _, y in eval_points])
    chosen = [y for q, (_, y) in zip(calibrated, eval_points, strict=True) if q >= threshold]
    entry.supported_n = len(chosen)
    if chosen:
        entry.precision = sum(chosen) / len(chosen)
        entry.precision_low = wilson_low(sum(chosen), len(chosen))
        entry.enabled = entry.precision_low >= bar
    entry.refuted_threshold = refuted_threshold
    rejected = [
        1 - y
        for q, (_, y) in zip(calibrated, eval_points, strict=True)
        if 1 - q >= refuted_threshold
    ]
    entry.refuted_n = len(rejected)
    if rejected:
        entry.refuted_precision = sum(rejected) / len(rejected)
        entry.refuted_precision_low = wilson_low(sum(rejected), len(rejected))
        entry.refuted_enabled = entry.refuted_precision_low >= bar
    return entry
