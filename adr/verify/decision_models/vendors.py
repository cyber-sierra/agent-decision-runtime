"""Vendor decision APIs: TypeSafe's Jev (System One) and OpenAI's Decisions API.

Both answer a yes/no question with a probability. The request shapes follow the
documented formats (OpenAI's Decisions guide; the System One format as documented
by gateways that route Jev), checked by contract tests against recorded replies.
Both have also been called live (2026-10-29), and T2 is picked between them by
replaying labelled packets through each. The opt-in live test runs only when its
tokens are set: ADR_JEV_TOKEN with ADR_JEV_ENDPOINT for Jev, or
ADR_OPENAI_DECISIONS_TOKEN for OpenAI Decisions.
"""

from __future__ import annotations

import os
import time
from typing import Any

from adr.verify.decision_models.base import Decision, choice_from, instructions
from adr.verify.evidence import Packet
from adr.verify.gateway import SHAPE_ERRORS, ModelError, post_json

QUESTION = "claim_holds"
# $ per million input tokens; output is free on both. Unknown models: None.
INPUT_PRICE_PER_MTOK = {"jev": 0.042, "gpt-6-luna": 0.10}


def _key(env_var: str) -> str:
    key = os.environ.get(env_var)
    if not key:
        raise ModelError(f"{env_var} is not set")
    return key


def _cost(model: str, usage: dict[str, Any]) -> float | None:
    price = next((p for name, p in INPUT_PRICE_PER_MTOK.items() if name in model), None)
    tokens = usage.get("input_tokens") if isinstance(usage, dict) else None
    return price * tokens / 1_000_000 if price is not None and isinstance(tokens, int) else None


def _probability(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or not 0 <= value <= 1:
        raise ModelError(f"bad probability {value!r}")
    return float(value)


class JevDecisions:
    """Jev through a System One endpoint: POST <endpoint>/v1/systemone with the
    packet as ``state`` and one ``noul`` (yes/no) question."""

    def __init__(
        self, model: str, endpoint: str, api_key_env: str = "ADR_JEV_TOKEN", abstain: float = 0.1
    ) -> None:
        self.model, self.endpoint, self.api_key_env, self.abstain = (
            model,
            endpoint.rstrip("/"),
            api_key_env,
            abstain,
        )
        self.name = f"jev:{model}"
        # v2: the criteria answer the packet's question; v1 hard-coded "the claim holds",
        # which contradicted any other question, such as the relevance check's.
        self.prompt_version = "t2-jev-2"
        self.cache_id = f"{self.name}|{self.endpoint}|abstain={abstain}|{self.prompt_version}"

    def decide(self, packet: Packet, timeout_s: float) -> Decision:
        body = {
            "model": self.model,
            "state": packet.to_json(),
            "questions": {
                QUESTION: {
                    "type": "noul",
                    "instructions": instructions(packet),
                    # Relative to the question, which the instructions carry: for a
                    # claim check "yes" means the claim holds; for the relevance
                    # check, that the claim belongs to the task.
                    "criteria": {
                        "true": "The evidence shows the answer to the question is yes.",
                        "false": "The evidence shows the answer is no, or doesn't show it is yes.",
                    },
                }
            },
        }
        start = time.monotonic()
        reply = post_json(f"{self.endpoint}/v1/systemone", body, _key(self.api_key_env), timeout_s)
        latency_ms = int((time.monotonic() - start) * 1000)
        try:
            answer = (reply.get("answers") or {}).get(QUESTION) or {}
            if answer.get("type") == "refusal":
                raise ModelError("refused")
            p = _probability(answer.get("noul"))
            served = str(reply.get("model") or self.model)
            usage = reply.get("usage") or {}
        except SHAPE_ERRORS as exc:
            raise ModelError(f"unexpected response shape: {exc!r}") from exc
        return Decision(
            choice_from(p, self.abstain),
            p,
            latency_ms,
            _cost(served, usage),
            served,
        )

    def decide_many(
        self, packet: Packet, questions: dict[str, str], timeout_s: float
    ) -> dict[str, Decision]:
        """Several yes/no questions about one packet in one request: ``questions``
        maps a name to its full instructions. System One answered three at once in
        the time of one (live, 2026-11-03). The request's cost is split evenly."""
        body = {
            "model": self.model,
            "state": packet.to_json(),
            "questions": {
                name: {
                    "type": "noul",
                    "instructions": text,
                    "criteria": {
                        "true": "The evidence shows the answer to the question is yes.",
                        "false": "The evidence shows the answer is no, or doesn't show it is yes.",
                    },
                }
                for name, text in questions.items()
            },
        }
        start = time.monotonic()
        reply = post_json(f"{self.endpoint}/v1/systemone", body, _key(self.api_key_env), timeout_s)
        latency_ms = int((time.monotonic() - start) * 1000)
        try:
            answers = reply.get("answers") or {}
            served = str(reply.get("model") or self.model)
            total = _cost(served, reply.get("usage") or {})
            out = {}
            for name in questions:
                answer = answers.get(name) or {}
                if answer.get("type") == "refusal":
                    raise ModelError(f"refused: {name}")
                p = _probability(answer.get("noul"))
                share = total / len(questions) if total is not None else None
                out[name] = Decision(choice_from(p, self.abstain), p, latency_ms, share, served)
        except SHAPE_ERRORS as exc:
            raise ModelError(f"unexpected response shape: {exc!r}") from exc
        return out


class OpenAIDecisions:
    """OpenAI's Decisions API: POST <endpoint>/v1/decisions with the packet as
    ``input`` and one ``predicate`` question; the answer is a probability."""

    def __init__(
        self,
        model: str,
        endpoint: str = "https://api.openai.com",
        api_key_env: str = "OPENAI_API_KEY",
        abstain: float = 0.1,
    ) -> None:
        self.model, self.endpoint, self.api_key_env, self.abstain = (
            model,
            endpoint.rstrip("/"),
            api_key_env,
            abstain,
        )
        self.name = f"openai_decisions:{model}"
        self.prompt_version = "t2-openai-decisions-1"
        self.cache_id = f"{self.name}|{self.endpoint}|abstain={abstain}|{self.prompt_version}"

    def decide(self, packet: Packet, timeout_s: float) -> Decision:
        body = {
            "model": self.model,
            "input": packet.to_json(),
            "questions": [
                {"type": "predicate", "name": QUESTION, "instructions": instructions(packet)}
            ],
        }
        start = time.monotonic()
        reply = post_json(f"{self.endpoint}/v1/decisions", body, _key(self.api_key_env), timeout_s)
        latency_ms = int((time.monotonic() - start) * 1000)
        try:
            answer: dict[str, Any] = next(
                (a for a in reply.get("answers") or [] if a.get("name") == QUESTION), {}
            )
            if answer.get("type") == "refusal":
                raise ModelError("refused")
            p = _probability(answer.get("probability"))
            served = str(reply.get("model") or self.model)
            usage = reply.get("usage") or {}
        except SHAPE_ERRORS as exc:
            raise ModelError(f"unexpected response shape: {exc!r}") from exc
        return Decision(
            choice_from(p, self.abstain),
            p,
            latency_ms,
            _cost(served, usage),
            served,
        )
