"""Project config: ``.adr/adr.yaml``.

What the user chose, as opposed to what the policy says: the intervention level
per harness, a model per role (decomposer, judge, critic), the T2 decision model
and the per-run cost cap. ``/runtime-verdict:setup`` and ``adr level`` write it; the daemon
reads it and reloads it when it changes, so a level change reaches a running
session. The environment still wins for the model roles and the cap
(ADR_<ROLE>_MODEL, ADR_<ROLE>_EFFORT, ADR_COST_CAP_USD), so CI and one-off runs
need no file. API keys are only ever named by their environment variable.
"""

from __future__ import annotations

import hashlib
import os
import re
import sys
from pathlib import Path
from typing import Any, Literal, get_args
from urllib.parse import urlparse

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from adr.core import paths
from adr.core.events import Capability
from adr.verify.gateway import PROVIDERS

LEVELS: tuple[Capability, ...] = get_args(Capability)
DEFAULT_DECOMPOSER_EFFORT = "low"
MODEL_ROLES = ("decomposer", "judge", "critic", "reconciler")
# A key variable must look like one, so a committed adr.yaml can't send, say,
# GITHUB_TOKEN or AWS_SECRET_ACCESS_KEY to a model endpoint.
_KEY_ENV = re.compile(r"ADR_[A-Z0-9_]+|[A-Z0-9_]*API_KEY")


def safe_url(v: str | None) -> str | None:
    """An API base URL: https, or plain http to this machine only, with no
    credentials in it. Evidence and a key go to this URL."""
    if v is None:
        return v
    url = urlparse(v)
    local = url.scheme == "http" and url.hostname in ("127.0.0.1", "localhost", "::1")
    if not (url.scheme == "https" or local) or not url.hostname or url.username or url.password:
        raise ValueError(f"{v!r}: must be https (or http to localhost), with no credentials")
    return v


def safe_key_env(v: str | None) -> str | None:
    if v is not None and not _KEY_ENV.fullmatch(v):
        raise ValueError(f"{v!r}: a key variable must start with ADR_ or end in API_KEY")
    return v


def config_path(project: Path) -> Path:
    return paths.adr_dir(project) / "adr.yaml"


class ModelRole(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: str  # provider:model, e.g. anthropic:claude-opus-5-5 or openai:gpt-6
    effort: str = DEFAULT_DECOMPOSER_EFFORT
    # For an OpenAI-compatible provider other than OpenAI itself.
    base_url: str | None = None
    api_key_env: str | None = None  # the variable holding the key, never the key
    timeout_s: float | None = Field(default=None, gt=0)  # None: the policy's
    max_tokens: int | None = Field(default=None, gt=0)

    _base_url = field_validator("base_url")(classmethod(lambda cls, v: safe_url(v)))
    _key_env = field_validator("api_key_env")(classmethod(lambda cls, v: safe_key_env(v)))

    @field_validator("model")
    @classmethod
    def _provider_model(cls, v: str) -> str:
        provider, _, model = v.partition(":")
        if provider not in PROVIDERS or not model:
            raise ValueError(
                f"unsupported model spec {v!r}; expected anthropic:<id> or openai:<id>"
            )
        return v


class DecisionRole(BaseModel):
    """The T2 decision model ("System 1"): a vendor decision API, or a gateway
    model forced to a choice and a score (the LLM fallback)."""

    model_config = ConfigDict(extra="forbid")

    backend: Literal["llm_fallback", "jev", "openai_decisions"]
    # llm_fallback: a provider:model spec. jev, openai_decisions: the vendor's model id.
    model: str
    endpoint: str | None = None  # the API base URL; jev has no public default
    api_key_env: str | None = None
    latency_budget_ms: int = Field(default=1000, gt=0)
    # A probability within this distance of 0.5 is an abstention.
    abstain_threshold: float = Field(default=0.1, ge=0, le=0.5)

    @model_validator(mode="after")
    def _backend_fields(self) -> DecisionRole:
        if self.backend == "jev" and not self.endpoint:
            raise ValueError("jev needs an endpoint: TypeSafe's API, or a gateway that routes it")
        if not self.model:
            raise ValueError("the decision model needs a model")
        if self.backend == "llm_fallback":
            ModelRole(model=self.model)  # the fallback's model is a provider:model spec
        return self

    _endpoint = field_validator("endpoint")(classmethod(lambda cls, v: safe_url(v)))
    _key_env = field_validator("api_key_env")(classmethod(lambda cls, v: safe_key_env(v)))


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # By harness name. A harness missing here gets the runtime's default (advise).
    intervention: dict[str, Capability] = Field(default_factory=dict)
    decomposer: ModelRole | None = None
    judge: ModelRole | None = None  # T3
    critic: ModelRole | None = None  # adversarial review of the claims (adr/critic/)
    # Labels what the agent says (adr/claims/label.py); off: keywords match it to claims.
    # "decision" uses the T2 decision model's yes/no answers instead of a model of its own.
    reconciler: ModelRole | Literal["decision"] | None = None
    decision: DecisionRole | None = None  # T2
    cost_cap_usd: float | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _reconciler_decision(self) -> Config:
        if self.reconciler == "decision" and self.decision is None:
            raise ValueError("reconciler: decision needs a decision model (set `decision`)")
        return self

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
        "# ADR project config. Written by /runtime-verdict:setup and `adr level`; safe to edit.\n"
        + config.to_yaml()
    )
    os.replace(tmp, path)
    return path


def _env_overrides(config: Config, env: dict[str, str]) -> Config:
    update: dict[str, Any] = {}
    for role in MODEL_ROLES:
        current: ModelRole | None = getattr(config, role)
        model = env.get(f"ADR_{role.upper()}_MODEL")
        effort = env.get(f"ADR_{role.upper()}_EFFORT")
        if model and model.lower() in ("off", "none"):
            update[role] = None
            continue
        if not (model or (effort and current is not None)):
            continue
        # An override changes the model or effort only: the role's base URL, key
        # variable and limits stay.
        changes = {k: v for k, v in (("model", model), ("effort", effort)) if v}
        base = current.model_dump() if current is not None else {"effort": "low"}
        try:
            update[role] = ModelRole.model_validate({**base, **changes})
        except ValidationError as exc:
            print(f"adr: ignoring ADR_{role.upper()}_* override: {exc}", file=sys.stderr)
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
        self._stamp: tuple[tuple[int, int, int] | None, ...] | None = None
        self.config = load(project)
        self._stamp = self._current_stamp()

    def _current_stamp(self) -> tuple[tuple[int, int, int] | None, ...]:
        """The config file's stamp, and the current calibration's: a new
        calibration from `adr calibrate` reloads the model tiers too."""
        stamps: list[tuple[int, int, int] | None] = []
        for path in (
            config_path(self.project),
            paths.adr_dir(self.project) / "calibration" / "current",
        ):
            try:
                st = path.stat()
            except FileNotFoundError:
                stamps.append(None)
                continue
            # The inode too: files are replaced, and mtimes can be coarse.
            stamps.append((st.st_ino, st.st_mtime_ns, st.st_size))
        return tuple(stamps)

    def poll(self) -> Config | None:
        """The new config if the file changed since the last call, else None."""
        stamp = self._current_stamp()
        if stamp == self._stamp:
            return None
        self._stamp = stamp
        self.config = load(self.project)
        return self.config
