from __future__ import annotations

import random
from pathlib import Path

import pytest

from adr.verify.calibration import (
    Calibration,
    ece,
    fit,
    fit_isotonic,
    fit_temperature,
    split,
    wilson_low,
)


def test_isotonic_is_monotone_and_pools_violations() -> None:
    xs, ys = fit_isotonic([(0.1, 0), (0.2, 1), (0.3, 0), (0.9, 1)])
    assert ys == sorted(ys)
    assert ys[-1] == 1.0 and xs[0] == 0.1


def test_temperature_softens_an_overconfident_model() -> None:
    rng = random.Random(0)
    # The model says 0.99 or 0.01, but is right only 80% of the time.
    points = [(0.99, int(rng.random() < 0.8)) for _ in range(200)]
    points += [(0.01, int(rng.random() < 0.2)) for _ in range(200)]
    assert fit_temperature(points) > 1.5


def test_ece_and_wilson() -> None:
    assert ece([0.9, 0.9], [1, 1]) == pytest.approx(0.1)
    assert wilson_low(100, 100) > 0.96 and wilson_low(19, 20) < 0.95
    assert wilson_low(0, 0) == 0.0


def test_fit_enables_a_tier_only_when_held_apart_precision_clears_the_bar(tmp_path: Path) -> None:
    rng = random.Random(1)
    good = [(f"g{i}", 0.99, 1) for i in range(400)] + [(f"b{i}", 0.02, 0) for i in range(400)]
    fit_set, eval_set = split(good)
    assert 150 < len(eval_set) < 330  # about 30% held apart
    entry = fit("judge:m", "judge-1", "evidence_validity", fit_set, eval_set, threshold=0.95)
    assert entry.method == "isotonic" and entry.enabled and entry.precision == 1.0

    noisy = [(f"n{i}", 0.99, int(rng.random() < 0.85)) for i in range(400)]
    entry = fit("judge:m", "judge-1", "outcome", *split(noisy), threshold=0.5)
    assert not entry.enabled and entry.precision_low is not None and entry.precision_low < 0.95

    calibration = Calibration({"a": entry})
    path = calibration.save(tmp_path)
    loaded = Calibration.load(tmp_path)
    assert loaded is not None and loaded.id == calibration.id == path.stem
    path.write_text(path.read_text().replace('"enabled": false', '"enabled": true'))
    assert Calibration.load(tmp_path) is None  # hand-edited: not trusted


def test_calibrate_is_none_for_unknown_or_disabled_entries() -> None:
    entry = fit("t2:m", "v1", "evidence_validity", [(0.9, 1)] * 60, [(0.9, 1)] * 80, threshold=0.5)
    cal = Calibration({"t2:m|v1|evidence_validity": entry})
    p, may_support, may_refute = cal.calibrate("t2:m", "v1", "evidence_validity", 0.9) or (0, 0, 0)
    assert p == pytest.approx(1.0) and may_support and not may_refute  # no refuted data
    assert cal.calibrate("t2:m", "v2", "evidence_validity", 0.9) is None  # new version: stale


def test_tied_scores_map_to_their_observed_rate() -> None:
    """LLM scores repeat; a tie used to split into steps and map 0.9 to 1.0."""
    xs, ys = fit_isotonic([(0.9, 1)] * 90 + [(0.9, 0)] * 10 + [(0.3, 1)] * 10 + [(0.3, 0)] * 40)
    assert xs == [0.3, 0.9] and ys == pytest.approx([0.2, 0.9])


def test_refuted_has_its_own_bar() -> None:
    clean = [(f"r{i}", 0.01, 0) for i in range(400)] + [(f"s{i}", 0.99, 1) for i in range(400)]
    entry = fit("j", "v", "k", *split(clean), threshold=0.95, refuted_threshold=0.8)
    assert entry.enabled and entry.refuted_enabled
    noisy_refuted = [(f"r{i}", 0.01, int(i % 5 == 0)) for i in range(400)]
    noisy_refuted += [(f"s{i}", 0.99, 1) for i in range(400)]
    entry = fit("j", "v", "k", *split(noisy_refuted), threshold=0.95, refuted_threshold=0.8)
    assert not entry.refuted_enabled
