"""The versioned policy file: every rule the runtime decides by.

The learning loop changes behaviour only by proposing a new version of this file,
never by editing code.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from adr.core.claims import ClaimKind

# Deterministic T0 rules a claim template can name. Each is implemented in
# adr/verify/deterministic/rules.py.
RuleName = Literal[
    "test_failed_then_passed",
    "suite_passes_after_last_change",
    "test_passes_after_last_change",
]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ClaimTemplate(_Model):
    template: str  # stable name; with task type and kind it forms the template key
    kind: ClaimKind
    text: str  # the claim as shown to the agent
    required: bool = True
    risk: Literal["low", "medium", "high"] = "medium"
    # Ordered cheapest first: "ledger" (T0), then T1 check kinds such as
    # "run_named_test" or "run_test_suite", then "judge" (T3, not built yet).
    check_plan: list[str] = Field(default_factory=lambda: ["ledger"])
    rule: RuleName  # how the ledger tier settles this claim
    # Words in the agent's final message that mean it is asserting this claim.
    agent_keywords: list[str] = Field(default_factory=list)
    do: str  # the one check the agent is asked to run when the claim has a gap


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


class Policy(_Model):
    version: str
    parent: str | None = None
    task_types: TaskTypes
    required_claims: dict[str, list[ClaimTemplate]]
    guardrails: Guardrails = Field(default_factory=Guardrails)
    reconcile: Reconcile = Field(default_factory=Reconcile)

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
