from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from adr import config as cfg
from adr.eval.agent import (
    AgentAuthError,
    AgentRequest,
    ClaudeCodeAgent,
    looks_like_auth_failure,
    parse_stream,
)
from adr.eval.arms import (
    ARMS,
    TIMING_LOG_ENV,
    agent_env,
    configure_workspace,
    default_plugin_dir,
    parse_arms,
    write_timing_wrapper,
)


def test_parse_arms() -> None:
    assert [a.name for a in parse_arms("off, advise,gate")] == ["off", "advise", "gate"]
    assert [a.level for a in parse_arms("off,advise,gate")] == [None, "advise", "gate"]
    for bad in ("", "off,nope", "gate,gate"):
        with pytest.raises(ValueError):
            parse_arms(bad)


def test_adr_arms_set_the_level_in_project_config(tmp_path: Path) -> None:
    configure_workspace(ARMS["gate"], tmp_path)
    assert cfg.read_file(tmp_path).intervention == {"claude_code": "gate"}
    assert (tmp_path / ".adr" / ".gitignore").read_text() == "*\n"


def test_off_arm_leaves_no_adr_trace(tmp_path: Path) -> None:
    configure_workspace(ARMS["off"], tmp_path)
    assert not (tmp_path / ".adr").exists()


def test_agent_env_scrubs_adr_and_points_hooks_at_the_wrapper(tmp_path: Path) -> None:
    base = {
        "PATH": "/usr/bin",
        "HOME": "/home/x",
        "ADR_DECOMPOSER_MODEL": "anthropic:x",
        "ADR_BIN": "/elsewhere/adr",
        "CLAUDE_PROJECT_DIR": "/elsewhere",
        "ADR_POLICY": "/elsewhere/policy.yaml",
    }
    wrapper, log = tmp_path / "adr", tmp_path / "calls.log"
    gate = agent_env(ARMS["gate"], base, adr_bin=wrapper, timing_log=log)
    assert gate["ADR_BIN"] == str(wrapper) and gate[TIMING_LOG_ENV] == str(log)
    assert "ADR_DECOMPOSER_MODEL" not in gate and "CLAUDE_PROJECT_DIR" not in gate
    assert "ADR_POLICY" not in gate
    candidate = tmp_path / "candidate.yaml"
    assert agent_env(ARMS["gate"], base, policy=candidate)["ADR_POLICY"] == str(candidate)
    assert "ADR_POLICY" not in agent_env(ARMS["off"], base, policy=candidate)
    assert gate["PATH"].split(":")[0] == str(Path(sys.executable).parent)
    assert gate["HOME"] == "/home/x"
    off = agent_env(ARMS["off"], base, adr_bin=wrapper, timing_log=log)
    assert "ADR_BIN" not in off and TIMING_LOG_ENV not in off


def test_the_plugin_ships_beside_the_package() -> None:
    assert (default_plugin_dir() / ".claude-plugin" / "plugin.json").is_file()


def test_timing_wrapper_passes_through_and_logs(tmp_path: Path) -> None:
    fake = tmp_path / "real adr"  # a space, to check the quoting
    fake.write_text('#!/bin/sh\necho "args:$*"; cat; exit 3\n')
    fake.chmod(0o755)
    wrapper = write_timing_wrapper(tmp_path / "bin" / "adr", str(fake))
    log = tmp_path / "calls.log"
    proc = subprocess.run(
        [str(wrapper), "hook", "pre_action"],
        input="payload",
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", TIMING_LOG_ENV: str(log)},
        check=False,
    )
    assert proc.returncode == 3
    assert proc.stdout == "args:hook pre_action\npayload"
    sub, arg, ms = log.read_text().split()
    assert (sub, arg) == ("hook", "pre_action") and float(ms) >= 0
    # Without the log variable it is plain adr.
    proc = subprocess.run(
        [str(wrapper), "level"], capture_output=True, text=True, env={}, check=False
    )
    assert proc.stdout.startswith("args:level") and proc.returncode == 3


def _request(tmp_path: Path, plugin: Path | None = None, timeout: float = 30) -> AgentRequest:
    return AgentRequest(
        workdir=tmp_path,
        prompt="Fix it.",
        session_id="11111111-2222-3333-4444-555555555555",
        plugin_dir=plugin,
        env={"PATH": "/usr/bin:/bin", "ARGS_LOG": str(tmp_path / "argv.txt")},
        timeout_s=timeout,
        transcript_path=tmp_path / "out" / "transcript.jsonl",
    )


def _fake_claude(tmp_path: Path, body: str) -> str:
    path = tmp_path / "claude"
    path.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > "$ARGS_LOG"\n{body}\n')
    path.chmod(0o755)
    return str(path)


def test_claude_command_loads_the_plugin_only_for_adr_arms(tmp_path: Path) -> None:
    agent = ClaudeCodeAgent(model="claude-sonnet-5-5", max_budget_usd=2.0)
    with_plugin = agent.command(_request(tmp_path, plugin=Path("/p")))
    without = agent.command(_request(tmp_path))
    assert with_plugin[:3] == ["claude", "-p", "Fix it."]
    assert with_plugin[with_plugin.index("--plugin-dir") + 1] == "/p"
    assert "--plugin-dir" not in without
    for cmd in (with_plugin, without):
        assert cmd[cmd.index("--setting-sources") + 1] == "project"
        assert cmd[cmd.index("--session-id") + 1] == "11111111-2222-3333-4444-555555555555"
        assert cmd[cmd.index("--model") + 1] == "claude-sonnet-5-5"
        assert cmd[cmd.index("--max-budget-usd") + 1] == "2.0"
        assert "stream-json" in cmd


def test_claude_agent_parses_the_final_result(tmp_path: Path) -> None:
    final = {
        "type": "result",
        "is_error": False,
        "result": "Done.",
        "total_cost_usd": 0.42,
        "num_turns": 7,
        "duration_ms": 12345,
        "session_id": "11111111-2222-3333-4444-555555555555",
    }
    body = 'echo \'{"type": "system"}\'\n' + f"echo '{json.dumps(final)}'"
    agent = ClaudeCodeAgent(claude_bin=_fake_claude(tmp_path, body))
    result = agent.run(_request(tmp_path, plugin=Path("/plugin")))
    assert result.exit_code == 0 and not result.is_error and not result.timed_out
    assert (result.cost_usd, result.num_turns, result.duration_ms) == (0.42, 7, 12345)
    assert result.result_text == "Done."
    assert "--plugin-dir" in (tmp_path / "argv.txt").read_text().splitlines()
    assert len((tmp_path / "out" / "transcript.jsonl").read_text().splitlines()) == 2


def test_claude_agent_raises_on_expired_login(tmp_path: Path) -> None:
    final = {
        "type": "result",
        "is_error": True,
        "result": "Failed to authenticate: OAuth session expired and could not be refreshed",
    }
    agent = ClaudeCodeAgent(claude_bin=_fake_claude(tmp_path, f"echo '{json.dumps(final)}'"))
    with pytest.raises(AgentAuthError, match="OAuth"):
        agent.run(_request(tmp_path))


def test_claude_agent_times_out(tmp_path: Path) -> None:
    agent = ClaudeCodeAgent(claude_bin=_fake_claude(tmp_path, "exec sleep 30"))
    result = agent.run(_request(tmp_path, timeout=0.5))
    assert result.timed_out and result.exit_code is None and result.is_error


def test_stream_parsing_and_auth_markers() -> None:
    assert parse_stream(["noise", '{"type": "assistant"}']) is None
    assert parse_stream(['{"type": "result", "result": "a"}', "{bad"]) == {
        "type": "result",
        "result": "a",
    }
    assert looks_like_auth_failure("Invalid API key · Please run /login")
    assert not looks_like_auth_failure("All tests pass.")


def test_tier_arms_copy_their_models_into_the_workspace(tmp_path: Path) -> None:
    from adr.eval.arms import check_tier_models

    models = cfg.Config(
        decision=cfg.DecisionRole(backend="llm_fallback", model="anthropic:claude-haiku-5-5"),
        judge=cfg.ModelRole(model="openai:gpt-6"),
        cost_cap_usd=1.0,
    )
    configure_workspace(ARMS["gate+t2"], tmp_path, models)
    written = cfg.read_file(tmp_path)
    assert written.intervention == {"claude_code": "gate"}
    assert written.decision == models.decision and written.judge is None
    assert written.cost_cap_usd == 1.0
    configure_workspace(ARMS["advise+t2t3"], tmp_path, models)
    assert cfg.read_file(tmp_path).judge == models.judge
    configure_workspace(ARMS["gate"], tmp_path, models)
    assert cfg.read_file(tmp_path).decision is None  # the plain gate: no model tier

    check_tier_models([ARMS["gate+t2t3"]], models)
    with pytest.raises(ValueError, match="needs a judge model"):
        check_tier_models([ARMS["gate+t2t3"]], cfg.Config(decision=models.decision))


def test_a_session_that_carries_on_adds_up_its_turns() -> None:
    """Background tasks finishing after the first result add result messages;
    keeping only the last one recorded a 24-turn run as 1 turn."""
    lines = [
        '{"type": "result", "num_turns": 24, "duration_ms": 349140, "total_cost_usd": 0.0218}',
        '{"type": "assistant"}',
        '{"type": "result", "num_turns": 1, "duration_ms": 4830, "total_cost_usd": 0.0226}',
        '{"type": "result", "num_turns": 1, "duration_ms": 2861, "total_cost_usd": 0.0233}',
    ]
    final = parse_stream(lines)
    assert final is not None
    assert (final["num_turns"], final["duration_ms"]) == (26, 356831)
    assert final["total_cost_usd"] == 0.0233  # already a running total


def test_decomposer_arms_add_request_claims_only_where_named(tmp_path: Path) -> None:
    from adr.eval.arms import check_tier_models

    models = cfg.Config(
        decomposer=cfg.ModelRole(model="anthropic:claude-sonnet-5-5"),
        decision=cfg.DecisionRole(backend="openai_decisions", model="gpt-6-luna"),
    )
    configure_workspace(ARMS["gate+d+t2"], tmp_path / "d", models)
    written = cfg.read_file(tmp_path / "d")
    assert written.decomposer is not None and written.decision is not None
    assert written.decomposer.model == "anthropic:claude-sonnet-5-5"
    configure_workspace(ARMS["gate+t2"], tmp_path / "t2", models)
    assert cfg.read_file(tmp_path / "t2").decomposer is None  # no "d", no decomposer
    check_tier_models([ARMS["gate+d"]], models)
    with pytest.raises(ValueError, match="needs a decomposer"):
        check_tier_models([ARMS["advise+d"]], cfg.Config())


def test_critic_arms_need_and_get_a_critic(tmp_path: Path) -> None:
    from adr.eval.arms import check_tier_models

    models = cfg.Config(
        decomposer=cfg.ModelRole(model="anthropic:claude-sonnet-5-5"),
        critic=cfg.ModelRole(model="openai:gpt-6-sol"),
    )
    configure_workspace(ARMS["gate+d+c"], tmp_path / "c", models)
    written = cfg.read_file(tmp_path / "c")
    assert written.critic is not None and written.critic.model == "openai:gpt-6-sol"
    configure_workspace(ARMS["gate+d"], tmp_path / "d", models)
    assert cfg.read_file(tmp_path / "d").critic is None
    with pytest.raises(ValueError, match="needs a critic"):
        check_tier_models([ARMS["gate+d+c"]], cfg.Config(decomposer=models.decomposer))
