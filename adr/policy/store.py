"""Load a policy file and pin it by content hash."""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass
from pathlib import Path

import yaml

from adr.policy.schema import Policy

DEFAULT_POLICY_PATH = Path(__file__).with_name("default.yaml")
# A candidate policy for this process, such as an eval arm's. Environment only:
# the agent can write .adr/adr.yaml, and must not swap in a weaker policy.
POLICY_ENV = "ADR_POLICY"


@dataclass(frozen=True)
class LoadedPolicy:
    policy: Policy
    hash: str  # sha256 of the file bytes; each run pins it

    def classify(self, request: str) -> str:
        """The task type for a request, by the policy's keyword rules."""
        text = request.lower()
        for rule in self.policy.task_types.classify:
            if any(re.search(rf"\b{re.escape(k.lower())}\b", text) for k in rule.keywords):
                return rule.task_type
        return self.policy.task_types.default


def load_policy(path: Path | None = None) -> LoadedPolicy:
    """The policy at ``path``, else at $ADR_POLICY, else the packaged default. A
    named file that is missing or invalid raises: falling back to the default
    would score a candidate as if it were the default."""
    if path is None:
        named = os.environ.get(POLICY_ENV)
        path = Path(named) if named else DEFAULT_POLICY_PATH
    raw = path.read_bytes()
    try:
        data = yaml.safe_load(raw)
    except yaml.YAMLError as exc:  # callers handle ValueError, as for a bad schema
        raise ValueError(f"{path}: not valid YAML: {exc}") from exc
    policy = Policy.model_validate(data)
    return LoadedPolicy(policy=policy, hash=hashlib.sha256(raw).hexdigest())
