"""The agent under test, behind an interface so tests can fake it.

``ClaudeCodeAgent`` runs headless Claude Code (``claude -p``). Settings come from
the project only (``--setting-sources project``), so the user's own plugins and
hooks stay out of every arm; the ADR arms add the plugin with ``--plugin-dir``.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

# Phrases Claude Code prints when it cannot reach the API as the user.
_AUTH_MARKERS = (
    "failed to authenticate",
    "oauth session expired",
    "invalid api key",
    "please run /login",
    "not logged in",
)

# Phrases for a usage or rate limit: later runs would hit it too.
_LIMIT_MARKERS = (
    "usage limit",
    "rate limit",
    "rate_limit",
    "hit your limit",
)


class AgentAuthError(RuntimeError):
    """The agent could not authenticate. No run after this one would work, and a
    failed run must not be scored as a task failure."""


class AgentLimitError(AgentAuthError):
    """The agent hit a usage or rate limit. Stops the suite like an auth failure."""


@dataclass
class AgentRequest:
    workdir: Path
    prompt: str
    session_id: str  # Claude Code's session id, which ADR uses as the run id
    plugin_dir: Path | None  # None: no plugin (the off arm)
    env: dict[str, str]
    timeout_s: float
    transcript_path: Path


@dataclass
class AgentResult:
    exit_code: int | None
    timed_out: bool = False
    is_error: bool = False
    result_text: str = ""
    cost_usd: float | None = None
    num_turns: int | None = None
    duration_ms: int | None = None
    session_id: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)


class AgentRunner(Protocol):
    def run(self, request: AgentRequest) -> AgentResult: ...


def looks_like_auth_failure(text: str) -> bool:
    lowered = text.lower()
    return any(marker in lowered for marker in _AUTH_MARKERS)


def looks_like_limit(text: str) -> bool:
    lowered = text.lower()
    return any(marker in lowered for marker in _LIMIT_MARKERS)


def is_api_error(result: AgentResult) -> bool:
    """The API failed the run (a 5xx, an overload): the harness's problem, not the
    agent's, so the run is not scored."""
    return result.is_error and result.result_text.startswith("API Error")


def parse_stream(lines: list[str]) -> dict[str, Any] | None:
    """The final ``result`` message of a stream-json transcript. A session that
    carries on after its first result (background tasks finishing) reports one
    result per segment: their turns and durations add up, while
    ``total_cost_usd`` is already the session's running total."""
    results = []
    for line in lines:
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if isinstance(message, dict) and message.get("type") == "result":
            results.append(message)
    if not results:
        return None
    final = dict(results[-1])
    for key in ("num_turns", "duration_ms"):
        values = [r.get(key) for r in results]
        if all(isinstance(v, int) for v in values):
            final[key] = sum(values)
    return final


class ClaudeCodeAgent:
    def __init__(
        self,
        claude_bin: str = "claude",
        model: str | None = None,
        max_budget_usd: float | None = None,
        extra_args: tuple[str, ...] = (),
    ) -> None:
        self.claude_bin = claude_bin
        self.model = model
        self.max_budget_usd = max_budget_usd
        self.extra_args = extra_args

    def command(self, request: AgentRequest) -> list[str]:
        cmd = [
            self.claude_bin,
            "-p",
            request.prompt,
            "--output-format",
            "stream-json",
            "--verbose",
            "--session-id",
            request.session_id,
            "--dangerously-skip-permissions",
            "--setting-sources",
            "project",
        ]
        if request.plugin_dir is not None:
            cmd += ["--plugin-dir", str(request.plugin_dir)]
        if self.model:
            cmd += ["--model", self.model]
        if self.max_budget_usd is not None:
            cmd += ["--max-budget-usd", str(self.max_budget_usd)]
        return cmd + list(self.extra_args)

    def run(self, request: AgentRequest) -> AgentResult:
        request.transcript_path.parent.mkdir(parents=True, exist_ok=True)
        timed_out = False
        with request.transcript_path.open("w") as out:
            proc = subprocess.Popen(
                self.command(request),
                cwd=request.workdir,
                env=request.env,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.PIPE,
                text=True,
            )
            try:
                _, stderr = proc.communicate(timeout=request.timeout_s)
            except subprocess.TimeoutExpired:
                timed_out = True
                proc.kill()
                _, stderr = proc.communicate()
        lines = request.transcript_path.read_text().splitlines()
        final = parse_stream(lines) or {}
        text = str(final.get("result") or "")
        if looks_like_auth_failure(text) or (not final and looks_like_auth_failure(stderr)):
            raise AgentAuthError(text or stderr.strip())
        if looks_like_limit(text) or (not final and looks_like_limit(stderr)):
            raise AgentLimitError(text or stderr.strip())
        if not final and stderr.strip():
            text = stderr.strip()[-2000:]
        cost = final.get("total_cost_usd")
        turns = final.get("num_turns")
        duration = final.get("duration_ms")
        return AgentResult(
            exit_code=None if timed_out else proc.returncode,
            timed_out=timed_out,
            is_error=bool(final.get("is_error")) or not final,
            result_text=text,
            cost_usd=float(cost) if isinstance(cost, int | float) else None,
            num_turns=int(turns) if isinstance(turns, int) else None,
            duration_ms=int(duration) if isinstance(duration, int | float) else None,
            session_id=final.get("session_id") or request.session_id,
            raw=final,
        )
