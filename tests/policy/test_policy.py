from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from adr.policy.schema import Policy
from adr.policy.store import DEFAULT_POLICY_PATH, load_policy


def test_default_policy_loads_and_is_pinned_by_hash() -> None:
    a, b = load_policy(), load_policy()
    assert a.hash == b.hash and len(a.hash) == 64
    assert set(a.policy.required_claims) == {"bugfix", "feature", "refactor"}


def test_adr_policy_names_a_candidate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    raw = _raw()
    raw["version"] = "candidate"
    candidate = tmp_path / "candidate.yaml"
    candidate.write_text(yaml.safe_dump(raw))
    monkeypatch.setenv("ADR_POLICY", str(candidate))
    loaded = load_policy()
    assert (
        loaded.policy.version == "candidate"
        and loaded.hash != load_policy(DEFAULT_POLICY_PATH).hash
    )
    # A named file that's missing raises rather than quietly using the default.
    monkeypatch.setenv("ADR_POLICY", str(tmp_path / "missing.yaml"))
    with pytest.raises(FileNotFoundError):
        load_policy()


@pytest.mark.parametrize(
    ("request_text", "task_type"),
    [
        ("Files sometimes fail to finish uploading. Fix it.", "bugfix"),
        ("parse_date crashes on ISO strings", "bugfix"),
        ("Refactor the upload module", "refactor"),
        ("Please clean up the config loader", "refactor"),
        ("Add a --dry-run flag", "feature"),
        ("Prefix the log lines", "feature"),  # "fix" inside "Prefix" is not a match
    ],
)
def test_classify(request_text: str, task_type: str) -> None:
    assert load_policy().classify(request_text) == task_type


def _raw() -> dict:  # type: ignore[type-arg]
    return yaml.safe_load(DEFAULT_POLICY_PATH.read_text())  # type: ignore[no-any-return]


def test_task_type_without_claims_is_rejected() -> None:
    raw = _raw()
    del raw["required_claims"]["refactor"]
    with pytest.raises(ValidationError, match="without required_claims"):
        Policy.model_validate(raw)


def test_duplicate_templates_are_rejected() -> None:
    raw = _raw()
    raw["required_claims"]["bugfix"].append(raw["required_claims"]["bugfix"][0])
    with pytest.raises(ValidationError, match="duplicate template"):
        Policy.model_validate(raw)


@pytest.mark.parametrize(
    ("check", "message"),
    [
        ({"kind": "trust_the_agent"}, "unknown check kind"),
        ({"kind": "file_exists"}, "bad params"),
        ({"kind": "file_exists", "params": {"path": "a", "mode": "x"}}, "bad params"),
        (
            {"kind": "test_passes_after_change", "params": {"test": {"slot": "nope"}}},
            "unknown slot",
        ),
    ],
)
def test_checks_must_come_from_the_catalog(check: dict, message: str) -> None:  # type: ignore[type-arg]
    raw = _raw()
    raw["required_claims"]["bugfix"][0]["checks"] = [check]
    with pytest.raises(ValidationError, match=message):
        Policy.model_validate(raw)


def test_slots_are_accepted_in_templates() -> None:
    raw = _raw()
    raw["required_claims"]["bugfix"][0]["checks"] = [
        {"kind": "test_passes_after_change", "params": {"test": {"slot": "reproducing_test"}}}
    ]
    Policy.model_validate(raw)


def test_decomposer_bounds() -> None:
    limits = load_policy().policy.decomposer
    assert (limits.max_claims, limits.max_depth, limits.max_children) == (8, 3, 8)
    assert limits.enabled and limits.allow_required
    raw = _raw()
    del raw["decomposer"]
    # The section is optional; without it there are no failure-mode categories.
    assert Policy.model_validate(raw).decomposer == limits.model_copy(update={"failure_modes": {}})
    assert "boundary" in limits.failure_modes
    raw["decomposer"] = {"max_claims": 2, "surprise": True}
    with pytest.raises(ValidationError):
        Policy.model_validate(raw)


def test_a_policy_with_broken_yaml_is_a_value_error(tmp_path: Path) -> None:
    broken = tmp_path / "broken.yaml"
    broken.write_text("version: '7\n  task_types: [")
    with pytest.raises(ValueError, match="not valid YAML"):
        load_policy(broken)
