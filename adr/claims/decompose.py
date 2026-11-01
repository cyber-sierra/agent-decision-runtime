"""Required claims for a task.

M1 derives them from the policy's templates for the task type, with no model
call. A template with ``applies_when`` is a claim only while its evidence can
exist. The LLM decomposer (which adds request-specific claims under these) comes
with the live slice; the templates stay, so a run still has its required claims
if that call fails.
"""

from __future__ import annotations

from adr.core.claims import Claim
from adr.core.verdict import CheckSpec
from adr.policy.schema import ClaimTemplate
from adr.policy.store import LoadedPolicy


def template_key(task_type: str, template: ClaimTemplate) -> str:
    return f"{task_type}/{template.kind}/{template.template}"


def claim_id(run_id: str, template: ClaimTemplate) -> str:
    return f"{run_id}/{template.template}"


def check_specs(template: ClaimTemplate) -> list[CheckSpec]:
    return [
        CheckSpec(kind=c.kind, params=c.params, description=template.do) for c in template.checks
    ]


def required_claims(policy: LoadedPolicy, task_type: str, run_id: str) -> list[Claim]:
    templates = policy.policy.required_claims[task_type]
    return [
        Claim(
            id=claim_id(run_id, t),
            run_id=run_id,
            text=t.text,
            kind=t.kind,
            source="policy",
            # A claim whose evidence may not exist starts outside the required set;
            # the runtime brings it in once its conditions hold (applies_when).
            required=t.required and not t.applies_when,
            risk=t.risk,
            check_plan=check_specs(t),
            template_key=template_key(task_type, t),
        )
        for t in templates
    ]
