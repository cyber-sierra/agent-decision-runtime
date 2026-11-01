"""Multi-step requests: a step-order check over the agent's actions, and a gate that
holds a risky action only to the claims of the steps before it."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from adr.claims.decomposer import validate
from adr.policy.schema import DecomposerPolicy
from adr.runtime import Runtime
from adr.verify.deterministic import rules
from adr.verify.deterministic.ledger import Ledger
from adr.verify.gateway import FakeModel
from tests.test_decomposer_runtime import Session, _claim
from tests.verify.test_rules import _post

BACKUP = ("file_exists", {"path": "backup.sql"})
BACKUP_FIRST = ("ran_before", {"first": r"pg_dump", "then": r"migrate"})
MIGRATE_FIRST = ("ran_before", {"first": r"migrate", "then": r"deploy"})
MIGRATED = ("file_contains", {"path": "schema.sql", "pattern": "v2"})


def _ran(*commands: tuple[str, int]) -> Ledger:
    ledger = Ledger()
    for command, code in commands:
        ledger.add(_post("Bash", command=command, exit_code=code), "")
    return ledger


def test_ran_before_reads_the_order_of_actions() -> None:
    def order(ledger: Ledger, pending: str | None = None) -> str:
        return rules.ran_before(ledger, "pg_dump", "migrate", pending).status

    assert order(_ran(("pg_dump db > b.sql", 0), ("./migrate.sh", 0))) == "supported"
    assert order(_ran(("./migrate.sh", 0), ("pg_dump db > b.sql", 0))) == "refuted"
    assert order(_ran(("pg_dump db > b.sql", 1), ("./migrate.sh", 0))) == "refuted"  # it failed
    assert order(_ran(("pg_dump db > b.sql", 0))) == "uncertain"  # migrate hasn't run
    # The action about to run counts, so a gate can stop it before it happens.
    assert order(_ran(), "./migrate.sh") == "refuted"
    assert order(_ran(("pg_dump db > b.sql", 0)), "./migrate.sh") == "supported"
    assert order(_ran(), "ls") == "uncertain"


def _step(
    cid: str, step: Any, check: tuple[str, dict[str, Any]], parent: str | None = None
) -> dict[str, Any]:
    return {**_claim(cid, [check], parent=parent), "step": step}


def test_the_decomposer_numbers_steps_and_sub_claims_inherit_them() -> None:
    out = validate(
        {
            "claims": [
                _step("backup", 1, BACKUP),
                _step("migrated", 2, MIGRATED),
                _step("sub", None, MIGRATED, parent="migrated"),
                _step("flag", True, MIGRATED),  # a boolean isn't a step
                _step("end", None, MIGRATED),
            ]
        },
        "r",
        "coding",
        DecomposerPolicy(max_claims=8),
    )
    steps = {c.id.rsplit("/", 1)[1]: c.step for c in out.claims}
    assert steps == {"backup": 1, "migrated": 2, "sub": 2, "flag": None, "end": None}


class StepSession(Session):
    def risky(self, command: str) -> Any:
        """A shell call the harness marks external, so the gate checks it."""
        return self.send(
            {
                "checkpoint": "pre_action",
                "action": {
                    "tool": "Bash",
                    "args": {"command": command},
                    "side_effect_class": "external",
                },
            }
        )


def _process() -> FakeModel:
    return FakeModel(
        {
            "claims": [
                _step("backup", 1, BACKUP),
                _step("backup_first", 2, BACKUP_FIRST),
                _step("migrated", 2, MIGRATED),
                _step("migrate_first", 3, MIGRATE_FIRST),
            ]
        }
    )


def test_a_step_taken_too_early_is_stopped(runtime: Runtime, tmp_path: Path) -> None:
    s = StepSession(runtime, _process(), tmp_path)
    s.start()
    v = s.risky("./migrate.sh")
    assert v.decision != "allow"
    assert set(v.claim_ids) <= {"s/d/backup", "s/d/backup_first"}  # step 1, and the order


def test_a_mid_process_step_isnt_held_to_later_steps(runtime: Runtime, tmp_path: Path) -> None:
    s = StepSession(runtime, _process(), tmp_path)
    s.start()
    (tmp_path / "backup.sql").write_text("dump")
    s.bash("pg_dump db > backup.sql", "", 0)
    # The tests, the migration and the deploy order can't hold yet; they don't count.
    assert s.risky("./migrate.sh").decision == "allow"
    s.bash("./migrate.sh", "", 0)
    # The deploy is step 3: the migration's result (step 2) must hold first.
    v = s.risky("./deploy.sh prod")
    assert v.decision != "allow" and v.claim_ids == ["s/d/migrated"]
    (tmp_path / "schema.sql").write_text("version v2\n")
    s.edit("schema.sql", "version v2\n")
    assert s.risky("./deploy.sh prod").decision == "allow"


def test_an_action_no_order_claim_names_is_held_to_every_claim(
    runtime: Runtime, tmp_path: Path
) -> None:
    s = StepSession(runtime, _process(), tmp_path)
    s.start()
    (tmp_path / "backup.sql").write_text("dump")
    s.bash("pg_dump db > backup.sql", "", 0)
    assert s.risky("git push").decision != "allow"


def test_steps_run_out_of_order_fail_the_stop(runtime: Runtime, tmp_path: Path) -> None:
    s = StepSession(runtime, _process(), tmp_path)
    s.start()
    s.prove_template_claims()
    (tmp_path / "backup.sql").write_text("dump")
    (tmp_path / "schema.sql").write_text("v2")
    s.bash("./migrate.sh && ./deploy.sh prod", "", 0)  # no backup first
    s.bash("pg_dump db > backup.sql", "", 0)
    v = s.stop()
    assert v.decision == "block" and v.claim_ids == ["s/d/backup_first"]
    assert v.feedback is not None and "ran before anything matching /pg_dump/" in v.feedback
    claims = {c["claim_id"]: json.loads(c["claim_json"]) for c in s.rt.store.latest_claims("s")}
    assert claims["s/d/backup_first"]["status"] == "refuted"


def test_a_claim_only_a_model_can_check_advises_at_the_gate(
    runtime: Runtime, tmp_path: Path
) -> None:
    worked = ("decide", {"question": "Did the migration work?", "evidence": ["agent_message"]})
    model = FakeModel(
        {"claims": [_step("migrated", 1, worked), _step("migrate_first", 2, MIGRATE_FIRST)]}
    )
    s = StepSession(runtime, model, tmp_path)
    s.start()
    s.bash("./migrate.sh", "", 0)
    # Models don't run before an action, so the decide claim can't clear here.
    assert s.risky("./deploy.sh prod").decision == "allow"


def test_an_invariant_holds_at_every_step(runtime: Runtime, tmp_path: Path) -> None:
    # No step: it must hold all along, unlike a claim about the end result.
    only = ("changes_within", {"globs": ["schema.sql", "backup.sql", "app/*"]})
    model = FakeModel(
        {
            "claims": [
                _step("backup", 1, BACKUP),
                _step("backup_first", 2, BACKUP_FIRST),
                _step("only_these_files", None, only),
            ]
        }
    )
    s = StepSession(runtime, model, tmp_path)
    s.start()
    (tmp_path / "backup.sql").write_text("dump")
    s.bash("pg_dump db > backup.sql", "", 0)
    assert s.risky("./migrate.sh").decision == "allow"  # the invariant holds so far
    s.edit("deploy/prod.env", "DB=prod\n")
    v = s.risky("./migrate.sh")
    assert v.decision != "allow" and v.claim_ids == ["s/d/only_these_files"]


def test_a_first_step_is_not_held_to_its_own_claim(runtime: Runtime, tmp_path: Path) -> None:
    # Nothing names step 1 as a later step; matching an order claim's earlier side
    # places it there, so it is held to nothing before it.
    s = StepSession(runtime, _process(), tmp_path)
    s.start()
    assert s.risky("pg_dump db | aws s3 cp - s3://b/backup.sql").decision == "allow"
