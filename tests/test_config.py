from __future__ import annotations

from pathlib import Path

import pytest

from adr import config as cfg
from adr.daemon import open_runtime


def test_missing_file_is_the_defaults(tmp_path: Path) -> None:
    assert cfg.load(tmp_path, env={}) == cfg.Config()


def test_file_round_trip(tmp_path: Path) -> None:
    written = cfg.Config(
        intervention={"claude_code": "gate"},
        decomposer=cfg.ModelRole(model="anthropic:claude-haiku-5-5"),
        cost_cap_usd=1.5,
    )
    path = cfg.write_file(tmp_path, written)
    assert path == tmp_path / ".adr" / "adr.yaml"
    assert cfg.read_file(tmp_path) == written
    assert cfg.load(tmp_path, env={}) == written


def test_environment_overrides_the_file(tmp_path: Path) -> None:
    cfg.write_file(
        tmp_path,
        cfg.Config(
            intervention={"claude_code": "gate"},
            decomposer=cfg.ModelRole(model="anthropic:claude-haiku-5-5", effort="medium"),
            cost_cap_usd=1.5,
        ),
    )
    env = {"ADR_DECOMPOSER_MODEL": "anthropic:claude-opus-5-5", "ADR_COST_CAP_USD": "0.25"}
    loaded = cfg.load(tmp_path, env=env)
    assert loaded.decomposer == cfg.ModelRole(model="anthropic:claude-opus-5-5", effort="medium")
    assert loaded.cost_cap_usd == 0.25
    assert loaded.intervention == {"claude_code": "gate"}  # no env override for the level
    # Effort alone adjusts the file's model.
    effort_only = cfg.load(tmp_path, env={"ADR_DECOMPOSER_EFFORT": "high"})
    assert effort_only.decomposer == cfg.ModelRole(
        model="anthropic:claude-haiku-5-5", effort="high"
    )


def test_bad_cost_cap_in_env_is_ignored(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cfg.load(tmp_path, env={"ADR_COST_CAP_USD": "lots"}).cost_cap_usd is None
    assert "not a number" in capsys.readouterr().err


@pytest.mark.parametrize(
    "text",
    ["intervention: {claude_code: loud}", "surprise: 1", "decomposer: {model: openai:gpt}", "[: x"],
)
def test_broken_file_is_reported_and_ignored(
    tmp_path: Path, text: str, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg.config_path(tmp_path).parent.mkdir()
    cfg.config_path(tmp_path).write_text(text)
    with pytest.raises(ValueError):
        cfg.read_file(tmp_path)
    assert cfg.load(tmp_path, env={}) == cfg.Config()
    assert "ignoring config" in capsys.readouterr().err


def test_watcher_reloads_on_change(tmp_path: Path) -> None:
    watcher = cfg.ConfigWatcher(tmp_path)
    assert watcher.poll() is None
    cfg.write_file(tmp_path, cfg.Config(intervention={"claude_code": "gate"}))
    changed = watcher.poll()
    assert changed is not None and changed.intervention == {"claude_code": "gate"}
    assert watcher.poll() is None
    cfg.config_path(tmp_path).unlink()
    assert watcher.poll() == cfg.Config()


def test_open_runtime_uses_the_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for var in ("ADR_DECOMPOSER_MODEL", "ADR_DECOMPOSER_EFFORT", "ADR_COST_CAP_USD"):
        monkeypatch.delenv(var, raising=False)
    cfg.write_file(
        tmp_path,
        cfg.Config(
            intervention={"claude_code": "gate"},
            decomposer=cfg.ModelRole(model="anthropic:claude-haiku-5-5"),
            cost_cap_usd=2.0,
        ),
    )
    runtime = open_runtime(tmp_path)
    try:
        assert runtime._user_levels == {"claude_code": "gate"}
        assert runtime._cost_cap_usd == 2.0
        assert runtime.decomposer is not None
    finally:
        runtime.store.close()
