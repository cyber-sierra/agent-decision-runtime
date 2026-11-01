"""The versioned policy file: every rule the runtime decides by.

The learning loop changes behaviour only by proposing a new version of this file,
never by editing code.
"""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from adr.core.claims import ClaimKind
from adr.core.events import SideEffectClass
from adr.core.verdict import CheckSpec
from adr.verify.applicability import Condition
from adr.verify.catalog import validate_spec


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CheckRef(_Model):
    """A check from the catalog (adr/verify/catalog.py) with its parameters."""

    kind: str
    params: dict[str, Any] = Field(default_factory=dict)


class ClaimTemplate(_Model):
    template: str  # stable name; with task type and kind it forms the template key
    kind: ClaimKind
    text: str  # the claim as shown to the agent
    required: bool = True
    risk: Literal["low", "medium", "high"] = "medium"
    # Ordered cheapest first; the router stops at the first that settles the claim.
    checks: list[CheckRef] = Field(min_length=1)
    # Words in the agent's final message that mean it is asserting this claim.
    agent_keywords: list[str] = Field(default_factory=list)
    do: str  # the one check the agent is asked to run when the claim has a gap
    # The claim exists only while every condition holds, because its evidence can't
    # exist otherwise (adr/verify/applicability.py). Empty: always.
    applies_when: list[Condition] = Field(default_factory=list)

    @field_validator("checks")
    @classmethod
    def _checks_in_catalog(cls, checks: list[CheckRef]) -> list[CheckRef]:
        for check in checks:
            validate_spec(CheckSpec(kind=check.kind, params=check.params, description=""))
        return checks


class TaskTypeRule(_Model):
    task_type: str
    keywords: list[str]


class TaskTypes(_Model):
    default: str
    # First match wins; keywords are matched as whole words in the request.
    classify: list[TaskTypeRule] = Field(default_factory=list)


class Guardrails(_Model):
    max_consecutive_blocks_per_claim: int = 2
    max_blocks_per_run: int = 6


class Reconcile(_Model):
    # Phrases with which an agent marks a claim as explicitly unverified. A required
    # claim the agent calls uncertain is reported to the user rather than blocked.
    uncertainty_phrases: list[str] = Field(default_factory=list)


class DecomposerPolicy(_Model):
    """Bounds on the LLM decomposer. It adds request-specific claims beside the
    template claims; it can never remove or weaken them."""

    enabled: bool = True  # still needs a model configured to run
    max_claims: int = 8
    max_depth: int = 3
    max_children: int = 8
    # False: decomposer claims are advisory and never block completion.
    allow_required: bool = True
    max_tokens: int = 4000
    timeout_s: float = 30.0  # one call per task, prepared off the agent's path
    # Extra rules appended to the decomposer's instructions. Policy, not code, so the
    # learning loop can tune how claims are found (revision R6).
    guidance: str = ""
    # Failure-mode categories, label -> what it covers: prompts the decomposer and
    # critic turn into concrete claims for each task, not claims themselves. The
    # learning loop grows it from labels they keep proposing (revision R9).
    failure_modes: dict[str, str] = Field(default_factory=dict)


class CriticPolicy(_Model):
    """How the critic (adr/critic/) reviews and challenges the claims."""

    max_objections: int = Field(default=3, ge=0, le=3)  # per supported claim, one round
    # Extra rules appended to the critic's instructions, tunable like the decomposer's.
    guidance: str = ""


def _compiles(patterns: list[str]) -> list[str]:
    for p in patterns:
        try:
            re.compile(p)
        except re.error as exc:
            raise ValueError(f"bad regex {p!r}: {exc}") from exc
    return patterns


class GateTools(_Model):
    """Side-effect class by tool name (fnmatch patterns). A tool matching more than
    one list gets the most severe class; shell tools go to the command rules."""

    read_only: list[str] = Field(default_factory=list)
    local_write: list[str] = Field(default_factory=list)
    external: list[str] = Field(default_factory=list)
    shell: list[str] = Field(default_factory=list)
    unknown: SideEffectClass = "external"


class CommandRule(_Model):
    match: str  # regex, matched from the start of one simple command
    why: str  # what the command does, for feedback: "pushes to a remote"
    reversible: bool = False

    @field_validator("match")
    @classmethod
    def _regex(cls, match: str) -> str:
        return _compiles([match])[0]


class GateCommands(_Model):
    """Side-effect class of a shell command, judged per simple command (split on
    ;, &&, ||, | and newlines). The whole command takes its most severe part."""

    # Regexes a simple command must match in full to count as read-only.
    read_only: list[str] = Field(default_factory=list)
    external: list[CommandRule] = Field(default_factory=list)
    unknown: SideEffectClass = "local_write"  # builds, test runs, scripts
    unparsable: SideEffectClass = "external"

    @field_validator("read_only")
    @classmethod
    def _regexes(cls, patterns: list[str]) -> list[str]:
        return _compiles(patterns)


def _default_class_weight() -> dict[SideEffectClass, float]:
    return {"read_only": 0.0, "local_write": 0.3, "external": 0.7}


class GateRisk(_Model):
    """Hand-written risk score; the gate checks an action when the score reaches
    the threshold. Read-only actions are never checked whatever their score."""

    class_weight: dict[SideEffectClass, float] = Field(default_factory=_default_class_weight)
    irreversible_weight: float = 0.2
    check_threshold: float = 0.6


class GatePolicy(_Model):
    tools: GateTools = Field(default_factory=GateTools)
    commands: GateCommands = Field(default_factory=GateCommands)
    risk: GateRisk = Field(default_factory=GateRisk)


class Threshold(_Model):
    """Calibrated probability needed to settle a claim from a model tier:
    supported at or above ``supported``; refuted when the probability it does
    NOT hold reaches ``refuted``."""

    supported: float = Field(ge=0.5, le=1)
    refuted: float = Field(ge=0.5, le=1)


class RouterPolicy(_Model):
    """Model tiers settle a claim only for kinds listed here, and only with a
    current calibration; otherwise their answer is recorded and shown but the
    claim stays uncertain (advise only)."""

    thresholds: dict[ClaimKind, Threshold] = Field(default_factory=dict)


class Policy(_Model):
    version: str
    parent: str | None = None
    task_types: TaskTypes
    required_claims: dict[str, list[ClaimTemplate]]
    guardrails: Guardrails = Field(default_factory=Guardrails)
    reconcile: Reconcile = Field(default_factory=Reconcile)
    decomposer: DecomposerPolicy = Field(default_factory=DecomposerPolicy)
    critic: CriticPolicy = Field(default_factory=CriticPolicy)
    gate: GatePolicy = Field(default_factory=GatePolicy)
    router: RouterPolicy = Field(default_factory=RouterPolicy)

    @model_validator(mode="after")
    def _task_types_have_claims(self) -> Policy:
        known = {self.task_types.default, *(r.task_type for r in self.task_types.classify)}
        missing = known - self.required_claims.keys()
        if missing:
            raise ValueError(f"task types without required_claims: {sorted(missing)}")
        for task_type, templates in self.required_claims.items():
            names = [t.template for t in templates]
            if len(names) != len(set(names)):
                raise ValueError(f"duplicate template names under {task_type!r}")
        return self
