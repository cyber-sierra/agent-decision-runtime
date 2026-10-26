"""Load a policy file and pin it by content hash."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

import yaml

from adr.policy.schema import Policy

DEFAULT_POLICY_PATH = Path(__file__).with_name("default.yaml")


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


def load_policy(path: Path = DEFAULT_POLICY_PATH) -> LoadedPolicy:
    raw = path.read_bytes()
    policy = Policy.model_validate(yaml.safe_load(raw))
    return LoadedPolicy(policy=policy, hash=hashlib.sha256(raw).hexdigest())
