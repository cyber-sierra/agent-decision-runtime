"""The claim graph for one run, and how child statuses decide their parents.

Rules (design, "Graph rules"):
- combine="all": supported only when every required child is supported. One
  refuted required child refutes it; otherwise one uncertain child leaves it
  uncertain.
- combine="any": any one supported child is enough.
- A parent whose children are all optional is decided by those children; with
  none required it would otherwise never leave "open".
- waived needs a human or an explicit policy rule, and counts as satisfied.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator

from adr.core.claims import Claim, ClaimStatus, EvidenceRef, VerifierInfo

_SATISFIED: frozenset[ClaimStatus] = frozenset({"supported", "waived"})


def combine_status(combine: str, children: Iterable[ClaimStatus]) -> ClaimStatus:
    statuses = list(children)
    if not statuses:
        return "open"
    if combine == "any":
        if any(s in _SATISFIED for s in statuses):
            return "supported"
        if all(s == "refuted" for s in statuses):
            return "refuted"
        return "uncertain" if any(s == "uncertain" for s in statuses) else "open"
    if all(s in _SATISFIED for s in statuses):
        return "supported"
    if any(s == "refuted" for s in statuses):
        return "refuted"
    return "uncertain" if any(s == "uncertain" for s in statuses) else "open"


class ClaimGraph:
    def __init__(self, claims: Iterable[Claim] = ()) -> None:
        self._claims: dict[str, Claim] = {}
        for claim in claims:
            self.add(claim)

    def add(self, claim: Claim) -> None:
        if claim.id in self._claims:
            raise ValueError(f"duplicate claim id {claim.id!r}")
        missing = [p for p in claim.parents if p not in self._claims]
        if missing:
            raise ValueError(f"claim {claim.id!r} has unknown parents {missing}")
        self._claims[claim.id] = claim

    def __iter__(self) -> Iterator[Claim]:
        return iter(self._claims.values())

    def __len__(self) -> int:
        return len(self._claims)

    def get(self, claim_id: str) -> Claim:
        return self._claims[claim_id]

    def children(self, claim_id: str) -> list[Claim]:
        return [c for c in self._claims.values() if claim_id in c.parents]

    def deciding_children(self, claim_id: str) -> list[Claim]:
        """The children whose statuses decide a parent: the required ones, or all of
        them when none is required."""
        kids = self.children(claim_id)
        required = [k for k in kids if k.required]
        return required or kids

    def leaves(self) -> list[Claim]:
        return [c for c in self._claims.values() if not self.children(c.id)]

    def required(self) -> list[Claim]:
        return [c for c in self._claims.values() if c.required]

    def set_required(self, claim_id: str, required: bool) -> list[Claim]:
        """Put a claim in or out of the required set. Returns it if it changed."""
        claim = self._claims[claim_id]
        if claim.required == required:
            return []
        self._claims[claim_id] = claim.model_copy(update={"required": required})
        return [self._claims[claim_id]]

    def demote(self, claim_id: str) -> list[Claim]:
        """Make a claim and everything under it advisory (not required). Returns the
        claims that changed, for the record."""
        changed = []
        todo = [claim_id]
        while todo:
            claim = self._claims[todo.pop()]
            todo += [c.id for c in self.children(claim.id)]
            if claim.required:
                self._claims[claim.id] = claim.model_copy(update={"required": False})
                changed.append(self._claims[claim.id])
        return changed

    def roots(self) -> list[Claim]:
        return [c for c in self._claims.values() if not c.parents]

    def settle(
        self,
        claim_id: str,
        status: ClaimStatus,
        evidence: list[EvidenceRef],
        resolved_by: VerifierInfo,
        confidence: float | None = None,
    ) -> list[Claim]:
        """Set a leaf's status from a verifier and propagate upwards.

        Returns every claim whose status changed, in the order it changed, so the
        caller can append them to the record.
        """
        claim = self._claims[claim_id]
        if self.children(claim_id):
            raise ValueError(f"{claim_id!r} has children; its status comes from them")
        if claim.status == "waived":
            return []
        changed: list[Claim] = []
        if claim.status != status or claim.evidence != evidence:
            self._claims[claim_id] = claim.model_copy(
                update={
                    "status": status,
                    "evidence": evidence,
                    "resolved_by": resolved_by,
                    "confidence": confidence,
                }
            )
            changed.append(self._claims[claim_id])
        if claim.status != status:
            changed.extend(self._propagate(claim.parents))
        return changed

    def waive(self, claim_id: str, by: str) -> list[Claim]:
        """Waive a claim. ``by`` names the person or policy rule, for the record."""
        claim = self._claims[claim_id]
        self._claims[claim_id] = claim.model_copy(
            update={"status": "waived", "resolved_by": VerifierInfo(method="waiver", model=by)}
        )
        return [self._claims[claim_id], *self._propagate(claim.parents)]

    def _propagate(self, parent_ids: list[str]) -> list[Claim]:
        changed: list[Claim] = []
        for pid in parent_ids:
            parent = self._claims[pid]
            if parent.status == "waived":
                continue
            kids = [c.status for c in self.deciding_children(pid)]
            status = combine_status(parent.combine, kids)
            if status != parent.status:
                self._claims[pid] = parent.model_copy(
                    update={"status": status, "resolved_by": VerifierInfo(method="graph")}
                )
                changed.append(self._claims[pid])
                changed.extend(self._propagate(parent.parents))
        return changed
