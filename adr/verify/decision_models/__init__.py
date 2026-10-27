"""T2 decision models; see base.py."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from adr.verify.decision_models.base import CachedDecisions, Decision, DecisionModel
from adr.verify.decision_models.llm_fallback import LLMFallback
from adr.verify.decision_models.vendors import JevDecisions, OpenAIDecisions
from adr.verify.gateway import model_from_spec

if TYPE_CHECKING:
    from adr.config import DecisionRole

__all__ = ["Decision", "DecisionModel", "build_decision_model"]


def build_decision_model(role: DecisionRole, cache_dir: Path | None = None) -> DecisionModel:
    """The configured T2 backend, cached on disk when ``cache_dir`` is given."""
    model: DecisionModel
    if role.backend == "llm_fallback":
        model = LLMFallback(
            model_from_spec(role.model, base_url=role.endpoint, api_key_env=role.api_key_env),
            abstain=role.abstain_threshold,
        )
    elif role.backend == "jev":
        if not role.endpoint:
            raise ValueError("jev needs an endpoint: TypeSafe's API, or a gateway that routes it")
        model = JevDecisions(
            role.model, role.endpoint, role.api_key_env or "ADR_JEV_TOKEN", role.abstain_threshold
        )
    else:
        model = OpenAIDecisions(
            role.model,
            role.endpoint or "https://api.openai.com",
            role.api_key_env or "OPENAI_API_KEY",
            role.abstain_threshold,
        )
    return CachedDecisions(model, cache_dir) if cache_dir is not None else model
