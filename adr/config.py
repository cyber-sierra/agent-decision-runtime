"""Project config: ``.adr/adr.yaml``.

What the user chose, as opposed to what the policy says: the intervention level
per harness, the decomposer model and the per-run cost cap. ``/adr setup`` and
``adr level`` write it; the daemon reads it and reloads it when it changes, so a
level change reaches a running session. The environment still wins for the model
and the cap (ADR_DECOMPOSER_MODEL, ADR_DECOMPOSER_EFFORT, ADR_COST_CAP_USD), so CI
and one-off runs need no file.
"""

from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path
from typing import Any, get_args

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from adr.core import paths
from adr.core.events import Capability

LEVELS: tuple[Capability, ...] = get_args(Capability)
DEFAULT_DECOMPOSER_EFFORT = "low"


def config_path(project: Path) -> Path:
    return paths.adr_dir(project) / "adr.yaml"


class ModelRole(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: str  # provider:model, e.g. anthropic:claude-opus-5-5
    effort: str = DEFAULT_DECOMPOSER_EFFORT

    @field_validator("model")
    @classmethod
    def _provider_model(cls, v: str) -> str:
        provider, _, model = v.partition(":")
        if provider != "anthropic" or not model:
            raise ValueError(f"unsupported model spec {v!r}; expected anthropic:<model-id>")
        return v


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # By harness name. A harness missing here gets the runtime's default (advise).
    intervention: dict[str, Capability] = Field(default_factory=dict)
    decomposer: ModelRole | None = None
    cost_cap_usd: float | None = Field(default=None, ge=0)

    def to_yaml(self) -> str:
        return yaml.safe_dump(self.model_dump(mode="json", exclude_none=True), sort_keys=False)

    @property
    def hash(self) -> str:
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()


def read_file(project: Path) -> Config:
    """The file alone, without environment overrides; what setup edits. A missing
    file is an empty config. A broken one raises ValueError."""
    path = config_path(project)
    try:
        raw: Any = yaml.safe_load(path.read_text())
    except FileNotFoundError:
        return Config()
    except yaml.YAMLError as exc:
        raise ValueError(f"{path}: not valid YAML: {exc}") from exc
    try:
        return Config.model_validate(raw or {})
    except ValidationError as exc:
        raise ValueError(f"{path}: {exc}") from exc


def write_file(project: Path, config: Config) -> Path:
    """Write atomically, so a daemon reloading mid-write never sees half a file."""
    path = config_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(
        "# ADR project config. Written by /adr setup and `adr level`; safe to edit.\n"
        + config.to_yaml()
    )
    os.replace(tmp, path)
    return path


def _env_overrides(config: Config, env: dict[str, str]) -> Config:
    update: dict[str, Any] = {}
    model = env.get("ADR_DECOMPOSER_MODEL")
    effort = env.get("ADR_DECOMPOSER_EFFORT")
    if model:
        update["decomposer"] = ModelRole(
            model=model,
            effort=effort or (config.decomposer.effort if config.decomposer else "low"),
        )
    elif effort and config.decomposer is not None:
        update["decomposer"] = config.decomposer.model_copy(update={"effort": effort})
    cap = env.get("ADR_COST_CAP_USD")
    if cap:
        try:
            update["cost_cap_usd"] = float(cap)
        except ValueError:
            print(f"adr: ignoring ADR_COST_CAP_USD={cap!r}: not a number", file=sys.stderr)
    return config.model_copy(update=update)


def load(project: Path, env: dict[str, str] | None = None) -> Config:
    """The effective config: the file, then the environment on top. A broken file
    is reported and ignored, so ADR keeps running at its defaults."""
    try:
        config = read_file(project)
    except ValueError as exc:
        print(f"adr: ignoring config: {exc}", file=sys.stderr)
        config = Config()
    return _env_overrides(config, dict(os.environ) if env is None else env)


class ConfigWatcher:
    """Reloads the config when the file changes. A stat per call, so the daemon can
    check on every event."""

    def __init__(self, project: Path) -> None:
        self.project = project
        self._stamp: tuple[int, int, int] | None = None
        self.config = load(project)
        self._stamp = self._current_stamp()

    def _current_stamp(self) -> tuple[int, int, int] | None:
        try:
            st = config_path(self.project).stat()
        except FileNotFoundError:
            return None
        # The inode too: write_file replaces the file, and mtimes can be coarse.
        return (st.st_ino, st.st_mtime_ns, st.st_size)

    def poll(self) -> Config | None:
        """The new config if the file changed since the last call, else None."""
        stamp = self._current_stamp()
        if stamp == self._stamp:
            return None
        self._stamp = stamp
        self.config = load(self.project)
        return self.config
