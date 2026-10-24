"""Look up an adapter by harness name. Imports lazily so the hook only pays for
the adapter it uses."""

from __future__ import annotations

from adr.core.adapter import HarnessAdapter


def get_adapter(name: str) -> HarnessAdapter:
    if name == "claude_code":
        from adr.adapters.claude_code import ClaudeCodeAdapter

        return ClaudeCodeAdapter()
    if name == "replay":
        from adr.adapters.replay import ReplayAdapter

        return ReplayAdapter()
    raise ValueError(f"unknown harness {name!r}; available: claude_code, replay")
