"""The versioned policy file: every rule the runtime decides by.

The learning loop changes behaviour only by proposing a new version of this file,
never by editing code.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from adr.core.claims import ClaimKind
from adr.core.verdict import CheckSpec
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
    timeout_s: float = 8.0


class Policy(_Model):
    version: str
    parent: str | None = None
    task_types: TaskTypes
    required_claims: dict[str, list[ClaimTemplate]]
    guardrails: Guardrails = Field(default_factory=Guardrails)
    reconcile: Reconcile = Field(default_factory=Reconcile)
    decomposer: DecomposerPolicy = Field(default_factory=DecomposerPolicy)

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
