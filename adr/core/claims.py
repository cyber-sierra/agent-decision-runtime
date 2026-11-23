"""Claim graph data model, shared by the core, the replay adapter and the record."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from adr.core.verdict import CheckSpec

ClaimKind = Literal[
    "outcome",
    "preserved_behavior",
    "state",
    "evidence_validity",
    "assumption",
    "scope",
    # ADR's own claim for a request part no other claim covers (adr/claims/coverage.py).
    # Its own kind keeps its calibration and threshold apart from the decomposer's.
    "coverage",
]
ClaimStatus = Literal["open", "supported", "refuted", "uncertain", "waived"]


class EvidenceRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    artifact_hash: str
    kind: str  # e.g. "command_output", "diff", "file_hash", "api_response"
    stance: Literal["supports", "refutes"]
    note: str | None = None


class VerifierInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    method: str  # "ledger" | "deterministic" | "decision_model" | "judge" | "human" | "policy"
    model: str | None = None
    version: str | None = None


class RequestPart(BaseModel):
    """One thing the request asks for, as split out by the decomposer. The coverage
    check (adr/claims/coverage.py) flags a part that no claim covers."""

    model_config = ConfigDict(extra="forbid")

    id: str
    text: str


class Claim(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    run_id: str
    parents: list[str] = Field(default_factory=list)
    text: str
    kind: ClaimKind
    source: Literal["request", "agent", "critic", "policy"]
    required: bool
    risk: Literal["low", "medium", "high"]
    combine: Literal["all", "any"] = "all"
    # Ids of the request parts this claim covers (coverage check). Empty for template,
    # failure-mode and agent claims that map to no single part of the request.
    covers: list[str] = Field(default_factory=list)
    check_plan: list[CheckSpec] = Field(default_factory=list)  # ordered cheapest first
    evidence: list[EvidenceRef] = Field(default_factory=list)
    status: ClaimStatus = "open"
    confidence: float | None = None
    resolved_by: VerifierInfo | None = None
    template_key: str
    # For a claim that guards against a way the task can go wrong rather than stating
    # a requirement: a short label, such as "boundary". It repeats across tasks where
    # the claim's text doesn't, so the learning loop can see a failure mode recur.
    failure_mode: str | None = None
    # For a request that is a process: the step the claim belongs to, 1 first. A
    # risky action in step n is held only to the claims of steps before n.
    step: int | None = None
