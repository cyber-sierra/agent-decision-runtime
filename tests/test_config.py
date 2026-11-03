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
    ["intervention: {claude_code: loud}", "surprise: 1", "decomposer: {model: gemini:x}", "[: x"],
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


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost.evil.example",
        "http://localhost@evil.example/",
        "http://127.0.0.1.nip.io/",
        "https://u:p@x.example",
        "http://evil.example/v1",
        "ftp://x.example",
    ],
)
def test_model_urls_must_be_https_or_local(url: str) -> None:
    with pytest.raises(ValueError):
        cfg.ModelRole(model="openai:gpt-6", base_url=url)
    with pytest.raises(ValueError):
        cfg.DecisionRole(backend="openai_decisions", model="m", endpoint=url)


def test_key_variables_must_look_like_keys() -> None:
    assert cfg.ModelRole(model="openai:x", api_key_env="GW_API_KEY").api_key_env == "GW_API_KEY"
    for name in ("GITHUB_TOKEN", "AWS_SECRET_ACCESS_KEY", "HOME"):
        with pytest.raises(ValueError):
            cfg.ModelRole(model="openai:x", api_key_env=name)


def test_role_overrides_keep_the_role_and_never_crash(capsys: pytest.CaptureFixture[str]) -> None:
    judge = cfg.ModelRole(
        model="openai:llama-3",
        base_url="https://gw.example/v1",
        api_key_env="GW_API_KEY",
        max_tokens=900,
    )
    config = cfg.Config(judge=judge)
    moved = cfg._env_overrides(config, {"ADR_JUDGE_MODEL": "openai:llama-3.1"}).judge
    assert moved is not None and moved.model == "openai:llama-3.1"
    assert (moved.base_url, moved.api_key_env, moved.max_tokens) == (
        judge.base_url,
        judge.api_key_env,
        900,
    )
    assert cfg._env_overrides(config, {"ADR_JUDGE_MODEL": "OFF"}).judge is None
    assert cfg._env_overrides(config, {"ADR_JUDGE_MODEL": "anthropic"}).judge == judge
    assert "ignoring ADR_JUDGE_*" in capsys.readouterr().err


def test_the_watcher_reloads_on_a_new_calibration(tmp_path: Path) -> None:
    watcher = cfg.ConfigWatcher(tmp_path)
    assert watcher.poll() is None
    (tmp_path / ".adr" / "calibration").mkdir(parents=True)
    (tmp_path / ".adr" / "calibration" / "current").write_text("abc\n")
    assert watcher.poll() is not None


def test_setup_sets_and_clears_the_reconciler(tmp_path: Path) -> None:
    from adr.cli import main

    base = ["setup", "--project", str(tmp_path)]
    assert main([*base, "--reconciler-model", "anthropic:claude-haiku-5-5"]) == 0
    assert cfg.read_file(tmp_path).reconciler == cfg.ModelRole(model="anthropic:claude-haiku-5-5")
    assert main([*base, "--reconciler-key-env", "ADR_RECONCILER_API_KEY"]) == 0  # keeps the model
    role = cfg.read_file(tmp_path).reconciler
    assert role is not None and role.model == "anthropic:claude-haiku-5-5"
    assert role.api_key_env == "ADR_RECONCILER_API_KEY"
    assert main([*base, "--reconciler-model", "off"]) == 0
    assert cfg.read_file(tmp_path).reconciler is None


def test_reconciler_can_use_the_decision_model(tmp_path: Path) -> None:
    from adr.cli import main

    with pytest.raises(ValueError, match="needs a decision model"):
        cfg.Config(reconciler="decision")
    decision = ["--decision-backend", "jev", "--decision-model", "jev-latest"]
    decision += ["--decision-endpoint", "https://api.typesafe.ai"]
    base = ["setup", "--project", str(tmp_path)]
    assert main([*base, *decision, "--reconciler-model", "decision"]) == 0
    assert cfg.read_file(tmp_path).reconciler == "decision"
    assert "reconciler: decision" in (tmp_path / ".adr" / "adr.yaml").read_text()
    # Naming a model afterwards replaces it; the decision section stays.
    assert main([*base, "--reconciler-model", "anthropic:claude-haiku-5-5"]) == 0
    read = cfg.read_file(tmp_path)
    assert read.reconciler == cfg.ModelRole(model="anthropic:claude-haiku-5-5")
    assert read.decision is not None


def test_apply_config_gives_the_runtime_a_decision_labeller(tmp_path: Path) -> None:
    from adr.claims.label import DecisionLabeller, Labeller
    from adr.daemon import apply_config
    from adr.record.artifacts import ArtifactStore
    from adr.record.store import RecordStore
    from adr.runtime import Runtime

    runtime = Runtime(RecordStore(tmp_path / "r.sqlite"), ArtifactStore(tmp_path / "a"))
    decision = cfg.DecisionRole(
        backend="jev", model="jev-latest", endpoint="https://api.typesafe.ai"
    )
    apply_config(runtime, cfg.Config(decision=decision, reconciler="decision"), tmp_path)
    assert isinstance(runtime.labeller, DecisionLabeller)
    apply_config(runtime, cfg.Config(), tmp_path)
    assert runtime.labeller is None
    role = cfg.ModelRole(model="anthropic:claude-haiku-5-5", api_key_env="ADR_X_API_KEY")
    apply_config(runtime, cfg.Config(reconciler=role), tmp_path)
    assert isinstance(runtime.labeller, Labeller)
    runtime.store.close()
