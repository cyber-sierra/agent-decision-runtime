"""The decision record: SQLite for structure, artifacts kept by hash.

Rows are appended, never edited, except a run's outcome and cost, which are only
known at the end. Claim status history is kept as one row per change.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from adr.core.claims import Claim
from adr.core.events import DecisionEvent, new_id
from adr.core.session import RunState
from adr.core.verdict import Verdict
from adr.record.redact import Redactor, default_redactor

# Append-only list: each entry upgrades the schema by one version.
MIGRATIONS: tuple[str, ...] = (
    """
    CREATE TABLE runs (
        run_id TEXT PRIMARY KEY,
        harness TEXT NOT NULL,
        adapter_version TEXT NOT NULL,
        capability TEXT NOT NULL,
        policy_version TEXT,
        config_hash TEXT,
        started_at TEXT NOT NULL,
        outcome TEXT,
        cost_usd REAL NOT NULL DEFAULT 0
    );
    CREATE TABLE events (
        event_id TEXT PRIMARY KEY,
        run_id TEXT NOT NULL,
        harness TEXT NOT NULL,
        checkpoint TEXT NOT NULL,
        received_at TEXT NOT NULL,
        payload_json TEXT NOT NULL
    );
    CREATE INDEX events_run ON events(run_id);
    CREATE TABLE unchecked (
        event_id TEXT NOT NULL,
        run_id TEXT NOT NULL,
        reason TEXT NOT NULL,
        recorded_at TEXT NOT NULL
    );
    CREATE TABLE claims (
        claim_id TEXT NOT NULL,
        run_id TEXT NOT NULL,
        seq INTEGER NOT NULL,
        status TEXT NOT NULL,
        claim_json TEXT NOT NULL,
        recorded_at TEXT NOT NULL,
        PRIMARY KEY (claim_id, seq)
    );
    CREATE TABLE claim_edges (
        run_id TEXT NOT NULL,
        parent_id TEXT NOT NULL,
        child_id TEXT NOT NULL,
        PRIMARY KEY (parent_id, child_id)
    );
    CREATE TABLE evidence (
        artifact_hash TEXT NOT NULL,
        run_id TEXT NOT NULL,
        kind TEXT NOT NULL,
        source_event_id TEXT,
        recorded_at TEXT NOT NULL
    );
    CREATE TABLE checks (
        check_id TEXT PRIMARY KEY,
        run_id TEXT NOT NULL,
        claim_id TEXT NOT NULL,
        tier TEXT NOT NULL,
        method TEXT NOT NULL,
        model TEXT,
        model_version TEXT,
        latency_ms INTEGER,
        cost_usd REAL NOT NULL DEFAULT 0,
        result TEXT NOT NULL,
        recorded_at TEXT NOT NULL
    );
    CREATE TABLE objections (
        objection_id TEXT PRIMARY KEY,
        run_id TEXT NOT NULL,
        claim_id TEXT NOT NULL,
        objection_json TEXT NOT NULL,
        resolution TEXT,
        recorded_at TEXT NOT NULL
    );
    CREATE TABLE verdicts (
        record_id TEXT PRIMARY KEY,
        event_id TEXT NOT NULL,
        run_id TEXT NOT NULL,
        decision TEXT NOT NULL,
        downgraded_from TEXT,
        feedback TEXT,
        guardrail_hits_json TEXT NOT NULL DEFAULT '[]',
        verdict_json TEXT NOT NULL,
        recorded_at TEXT NOT NULL
    );
    CREATE INDEX verdicts_run ON verdicts(run_id);
    CREATE TABLE policy_versions (
        hash TEXT PRIMARY KEY,
        version TEXT NOT NULL,
        parent_hash TEXT,
        diff TEXT,
        adoption_evidence_json TEXT,
        created_at TEXT NOT NULL
    );
    """,
    # The cap a run was held to, so a report can show spend against it.
    """
    ALTER TABLE runs ADD COLUMN cost_cap_usd REAL;
    """,
    # M2: a model verdict's raw score and the hash of the evidence packet it read,
    # so the verdict can be reproduced; and labels, the ground truth calibration
    # fits against.
    """
    ALTER TABLE checks ADD COLUMN score REAL;
    ALTER TABLE checks ADD COLUMN evidence_hash TEXT;
    ALTER TABLE checks ADD COLUMN cost_unknown INTEGER NOT NULL DEFAULT 0;
    CREATE TABLE labels (
        label_id TEXT PRIMARY KEY,
        claim_id TEXT NOT NULL,
        run_id TEXT NOT NULL,
        label TEXT NOT NULL,
        source TEXT NOT NULL,
        labeller TEXT NOT NULL,
        created_at TEXT NOT NULL,
        evidence_hash TEXT  -- the packet a person labelled; the oracle's has none
    );
    CREATE INDEX labels_claim ON labels (claim_id);
    """,
    # R8: what the agent said between hooks, read from the harness's transcript,
    # with the required claims each message asserted and their status just then.
    """
    CREATE TABLE turns (
        turn_id TEXT PRIMARY KEY,
        run_id TEXT NOT NULL,
        event_id TEXT NOT NULL,  -- the hook at which the turn was read
        seq INTEGER NOT NULL,
        message_id TEXT NOT NULL,
        text TEXT NOT NULL,
        asserted_json TEXT NOT NULL DEFAULT '[]',
        recorded_at TEXT NOT NULL
    );
    CREATE INDEX turns_run ON turns (run_id);
    """,
    # A person accepting a claim that is still unsupported (`adr accept`).
    """
    CREATE TABLE acceptances (
        run_id TEXT NOT NULL,
        claim_id TEXT NOT NULL,
        accepted_at TEXT NOT NULL,
        PRIMARY KEY (run_id, claim_id)
    );
    """,
    # Every sentence of the agent's messages that was labelled, with what it was
    # labelled as and by which method ("model:<name>", "keywords" or
    # "keywords:failed", when the model call failed).
    """
    CREATE TABLE sentences (
        run_id TEXT NOT NULL,
        event_id TEXT NOT NULL,
        source TEXT NOT NULL,  -- "final" or "turn"
        turn_seq INTEGER,
        idx INTEGER NOT NULL,
        text TEXT NOT NULL,
        kind TEXT NOT NULL,
        claims_json TEXT NOT NULL DEFAULT '[]',
        about_changes INTEGER NOT NULL DEFAULT 0,
        method TEXT NOT NULL,
        recorded_at TEXT NOT NULL
    );
    CREATE INDEX sentences_run ON sentences (run_id);
    """,
)


_HASH = re.compile(r"\b[0-9a-f]{64}\b")


def _statements(script: str) -> list[str]:
    """Split a migration into its SQL statements, comments and strings respected."""
    statements, current = [], ""
    for line in script.splitlines(keepends=True):
        current += line
        if sqlite3.complete_statement(current):
            statements.append(current)
            current = ""
    if current.strip():
        statements.append(current)
    return [s for s in statements if s.strip()]


def _now() -> str:
    return datetime.now(UTC).isoformat()


class RecordStore:
    def __init__(self, path: Path | str, redactor: Redactor = default_redactor) -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._wal()
        self._lock = threading.Lock()
        self._redact = redactor
        self._migrate()

    def _wal(self) -> None:
        """Switch to WAL. On a brand-new file two openers can collide here, and
        SQLite's busy timeout doesn't cover this switch, so retry briefly."""
        for attempt in range(50):
            try:
                self._conn.execute("PRAGMA journal_mode=WAL")
                return
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc) or attempt == 49:
                    raise
                time.sleep(0.1)

    def _migrate(self) -> None:
        """Bring the schema up to date. The write lock comes first and the version
        is read under it, so two processes opening a new record at once (the
        daemon and a CLI command) can't both create the tables."""
        with self._lock:
            if self._conn.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS):
                return
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                version = self._conn.execute("PRAGMA user_version").fetchone()[0]
                for i, script in enumerate(MIGRATIONS[version:], start=version + 1):
                    # One statement at a time: executescript would commit first,
                    # dropping the lock.
                    for statement in _statements(script):
                        self._conn.execute(statement)
                    self._conn.execute(f"PRAGMA user_version = {i}")
                self._conn.execute("COMMIT")
            except BaseException:
                if self._conn.in_transaction:  # SQLite may already have rolled back
                    self._conn.execute("ROLLBACK")
                raise

    @property
    def schema_version(self) -> int:
        return int(self._conn.execute("PRAGMA user_version").fetchone()[0])

    def close(self) -> None:
        self._conn.close()

    def _json(self, obj: Any) -> str:
        return self._redact.dumps(obj, sort_keys=True)

    def _exec(self, sql: str, params: tuple[Any, ...]) -> None:
        with self._lock:
            self._conn.execute(sql, params)

    def _all(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, params).fetchall()]

    # --- writes -----------------------------------------------------------

    def ensure_run(self, run: RunState) -> None:
        self._exec(
            "INSERT OR IGNORE INTO runs (run_id, harness, adapter_version, capability,"
            " policy_version, config_hash, cost_cap_usd, started_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                run.run_id,
                run.harness,
                run.adapter_version,
                run.capability,
                run.policy_version,
                run.config_hash,
                run.cost_cap_usd,
                _now(),
            ),
        )

    def set_run_capability(self, run_id: str, capability: str) -> None:
        """The user changed the level mid-run. The verdicts keep what each one was
        delivered as; the run keeps the latest level."""
        self._exec("UPDATE runs SET capability = ? WHERE run_id = ?", (capability, run_id))

    def finish_run(self, run_id: str, outcome: str, cost_usd: float) -> None:
        self._exec(
            "UPDATE runs SET outcome = ?, cost_usd = ? WHERE run_id = ?",
            (outcome, cost_usd, run_id),
        )

    def record_event(self, event: DecisionEvent) -> bool:
        """Store the event as received. Returns False if it was already recorded."""
        with self._lock:
            cur = self._conn.execute(
                "INSERT OR IGNORE INTO events (event_id, run_id, harness, checkpoint,"
                " received_at, payload_json) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    event.event_id,
                    event.run_id,
                    event.harness,
                    event.checkpoint,
                    _now(),
                    self._json(event.model_dump(mode="json")),
                ),
            )
            return cur.rowcount == 1

    def record_unchecked(self, event_id: str, run_id: str, reason: str) -> None:
        self._exec(
            "INSERT INTO unchecked (event_id, run_id, reason, recorded_at) VALUES (?, ?, ?, ?)",
            (event_id, run_id, self._redact(reason), _now()),
        )

    def record_verdict(
        self, event: DecisionEvent, verdict: Verdict, guardrail_hits: list[str] | None = None
    ) -> None:
        self._exec(
            "INSERT INTO verdicts (record_id, event_id, run_id, decision, downgraded_from,"
            " feedback, guardrail_hits_json, verdict_json, recorded_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                verdict.record_id,
                event.event_id,
                event.run_id,
                verdict.decision,
                verdict.downgraded_from,
                self._redact(verdict.feedback) if verdict.feedback else None,
                json.dumps(guardrail_hits or []),
                self._json(verdict.model_dump(mode="json")),
                _now(),
            ),
        )

    def record_evidence(
        self, artifact_hash: str, run_id: str, kind: str, source_event_id: str | None
    ) -> None:
        self._exec(
            "INSERT INTO evidence (artifact_hash, run_id, kind, source_event_id, recorded_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (artifact_hash, run_id, kind, source_event_id, _now()),
        )

    def record_check(
        self,
        *,
        run_id: str,
        claim_id: str,
        tier: str,
        method: str,
        result: str,
        model: str | None = None,
        model_version: str | None = None,
        latency_ms: int | None = None,
        cost_usd: float | None = 0.0,  # None: a paid call whose cost is unknown
        score: float | None = None,
        evidence_hash: str | None = None,
    ) -> str:
        check_id = uuid.uuid4().hex
        self._exec(
            "INSERT INTO checks (check_id, run_id, claim_id, tier, method, model, model_version,"
            " latency_ms, cost_usd, result, recorded_at, score, evidence_hash, cost_unknown)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                check_id,
                run_id,
                claim_id,
                tier,
                method,
                model,
                model_version,
                latency_ms,
                cost_usd or 0.0,
                self._redact(result),
                _now(),
                score,
                evidence_hash,
                int(cost_usd is None),
            ),
        )
        return check_id

    def checks_for_run(self, run_id: str) -> list[dict[str, Any]]:
        return self._all("SELECT * FROM checks WHERE run_id = ? ORDER BY rowid", (run_id,))

    def record_claim(self, claim: Claim) -> None:
        """Append the claim's current state as its next history row."""
        with self._lock:
            seq = self._conn.execute(
                "SELECT COALESCE(MAX(seq), -1) + 1 FROM claims WHERE claim_id = ?", (claim.id,)
            ).fetchone()[0]
            self._conn.execute(
                "INSERT INTO claims (claim_id, run_id, seq, status, claim_json, recorded_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    claim.id,
                    claim.run_id,
                    seq,
                    claim.status,
                    self._json(claim.model_dump(mode="json")),
                    _now(),
                ),
            )
            for parent in claim.parents:
                self._conn.execute(
                    "INSERT OR IGNORE INTO claim_edges (run_id, parent_id, child_id)"
                    " VALUES (?, ?, ?)",
                    (claim.run_id, parent, claim.id),
                )

    # --- reads ------------------------------------------------------------

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        rows = self._all("SELECT * FROM runs WHERE run_id = ?", (run_id,))
        return rows[0] if rows else None

    def has_event(self, event_id: str) -> bool:
        return bool(self._all("SELECT 1 FROM events WHERE event_id = ?", (event_id,)))

    def list_runs(self) -> list[dict[str, Any]]:
        return self._all("SELECT * FROM runs ORDER BY started_at")

    def events_for_run(self, run_id: str) -> list[dict[str, Any]]:
        return self._all(
            "SELECT * FROM events WHERE run_id = ? ORDER BY received_at, rowid", (run_id,)
        )

    def verdicts_for_run(self, run_id: str) -> list[dict[str, Any]]:
        return self._all(
            "SELECT * FROM verdicts WHERE run_id = ? ORDER BY recorded_at, rowid", (run_id,)
        )

    def unchecked_for_run(self, run_id: str) -> list[dict[str, Any]]:
        return self._all("SELECT * FROM unchecked WHERE run_id = ? ORDER BY rowid", (run_id,))

    def latest_claims(self, run_id: str) -> list[dict[str, Any]]:
        """Each claim's current row, in the order the claims first appeared."""
        return self._all(
            "SELECT c.* FROM claims c JOIN (SELECT claim_id, MAX(seq) AS seq, MIN(rowid) AS first"
            " FROM claims WHERE run_id = ? GROUP BY claim_id) l"
            " ON c.claim_id = l.claim_id AND c.seq = l.seq ORDER BY l.first",
            (run_id,),
        )

    def record_sentence(
        self,
        run_id: str,
        event_id: str,
        source: str,
        turn_seq: int | None,
        idx: int,
        text: str,
        kind: str,
        claims: list[str],
        about_changes: bool,
        method: str,
    ) -> None:
        self._exec(
            "INSERT INTO sentences (run_id, event_id, source, turn_seq, idx, text, kind,"
            " claims_json, about_changes, method, recorded_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?,"
            " ?, ?)",
            (
                run_id,
                event_id,
                source,
                turn_seq,
                idx,
                self._redact(text),
                kind,
                self._json(claims),
                int(about_changes),
                method,
                _now(),
            ),
        )

    def sentences_for_run(self, run_id: str) -> list[dict[str, Any]]:
        return self._all("SELECT * FROM sentences WHERE run_id = ? ORDER BY rowid", (run_id,))

    def update_turn_asserted(self, run_id: str, seq: int, asserted: list[dict[str, Any]]) -> None:
        self._exec(
            "UPDATE turns SET asserted_json = ? WHERE run_id = ? AND seq = ?",
            (self._json(asserted), run_id, seq),
        )

    def record_acceptance(self, run_id: str, claim_id: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR IGNORE INTO acceptances (run_id, claim_id, accepted_at)"
                " VALUES (?, ?, ?)",
                (run_id, claim_id, _now()),
            )

    def acceptances_for_run(self, run_id: str) -> set[str]:
        rows = self._all("SELECT claim_id FROM acceptances WHERE run_id = ?", (run_id,))
        return {r["claim_id"] for r in rows}

    def record_objection(
        self, run_id: str, claim_id: str, objection: dict[str, Any], resolution: str | None = None
    ) -> None:
        """A critic objection or coherence issue; ``claim_id`` is "*" for the claim set."""
        self._exec(
            "INSERT INTO objections (objection_id, run_id, claim_id, objection_json, resolution,"
            " recorded_at) VALUES (?, ?, ?, ?, ?, ?)",
            (new_id(), run_id, claim_id, self._json(objection), resolution, _now()),
        )

    def record_turn(
        self,
        run_id: str,
        event_id: str,
        seq: int,
        message_id: str,
        text: str,
        asserted: list[dict[str, Any]],
    ) -> None:
        """One message the agent wrote, and the claims it asserted with their status."""
        self._exec(
            "INSERT INTO turns (turn_id, run_id, event_id, seq, message_id, text, asserted_json,"
            " recorded_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                new_id(),
                run_id,
                event_id,
                seq,
                message_id,
                self._redact(text),
                self._json(asserted),
                _now(),
            ),
        )

    def turns_for_run(self, run_id: str) -> list[dict[str, Any]]:
        return self._all("SELECT * FROM turns WHERE run_id = ? ORDER BY seq", (run_id,))

    def objections_for_run(self, run_id: str) -> list[dict[str, Any]]:
        return self._all("SELECT * FROM objections WHERE run_id = ? ORDER BY rowid", (run_id,))

    def record_policy_version(
        self, hash: str, version: str, parent_hash: str | None, diff: str, evidence_json: str
    ) -> None:
        """An adopted policy version, with its parent and the evidence it was kept on."""
        self._exec(
            "INSERT OR REPLACE INTO policy_versions"
            " (hash, version, parent_hash, diff, adoption_evidence_json, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (hash, version, parent_hash, diff, evidence_json, _now()),
        )

    def policy_versions(self) -> list[dict[str, Any]]:
        return self._all("SELECT * FROM policy_versions ORDER BY created_at, rowid")

    def claim_history(self, run_id: str) -> list[dict[str, Any]]:
        """Every row of every claim in the run: each status it passed through."""
        return self._all("SELECT * FROM claims WHERE run_id = ? ORDER BY seq, rowid", (run_id,))

    def add_label(
        self,
        claim_id: str,
        run_id: str,
        label: str,
        source: str,
        labeller: str,
        evidence_hash: str | None = None,
    ) -> None:
        """One labeller's answer for a claim: supported, refuted or uncertain. A
        person's label names the evidence packet they saw."""
        self._exec(
            "INSERT INTO labels (label_id, claim_id, run_id, label, source, labeller, created_at,"
            " evidence_hash) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (uuid.uuid4().hex, claim_id, run_id, label, source, labeller, _now(), evidence_hash),
        )

    def labels(self) -> list[dict[str, Any]]:
        return self._all("SELECT * FROM labels ORDER BY rowid")

    def model_verdicts(self) -> list[dict[str, Any]]:
        """Every T2 and T3 verdict with a score, with its claim's text and kind."""
        return self._all(
            "SELECT k.check_id, k.run_id, k.claim_id, k.tier, k.model, k.model_version,"
            " k.score, k.evidence_hash, k.recorded_at, c.claim_json FROM checks k"
            " JOIN claims c ON c.claim_id = k.claim_id AND c.seq = ("
            "   SELECT MAX(seq) FROM claims WHERE claim_id = k.claim_id)"
            " WHERE k.tier IN ('T2', 'T3') AND k.score IS NOT NULL ORDER BY k.rowid"
        )

    _RUN_TABLES = (
        "events",
        "unchecked",
        "claims",
        "claim_edges",
        "evidence",
        "checks",
        "objections",
        "verdicts",
        "runs",
    )

    def prune_runs(self, started_before: str) -> list[str]:
        """Delete runs started before the ISO time, with everything recorded for
        them, and return their ids. Runs with labels stay: labels are the ground
        truth calibration fits against, and need their claims and verdicts."""
        with self._lock:
            ids = [
                r[0]
                for r in self._conn.execute(
                    "SELECT run_id FROM runs WHERE started_at < ?"
                    " AND run_id NOT IN (SELECT run_id FROM labels)",
                    (started_before,),
                ).fetchall()
            ]
            if not ids:
                return []
            marks = ",".join("?" * len(ids))
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                for table in self._RUN_TABLES:
                    self._conn.execute(f"DELETE FROM {table} WHERE run_id IN ({marks})", ids)
                self._conn.execute("COMMIT")
            except BaseException:
                if self._conn.in_transaction:  # SQLite may already have rolled back
                    self._conn.execute("ROLLBACK")
                raise
        return ids

    def referenced_hashes(self) -> set[str]:
        """Every artifact hash the record still points at."""
        found: set[str] = set()
        with self._lock:
            for sql in (
                "SELECT artifact_hash FROM evidence",
                "SELECT evidence_hash FROM checks WHERE evidence_hash IS NOT NULL",
                "SELECT payload_json FROM events",
                "SELECT claim_json FROM claims",
                "SELECT verdict_json FROM verdicts",
            ):
                for (text,) in self._conn.execute(sql):
                    found.update(_HASH.findall(text or ""))
        return found

    def vacuum(self) -> None:
        with self._lock:
            self._conn.execute("VACUUM")

    def run_spend(self, run_id: str) -> tuple[float, bool]:
        """What the run's checks have cost so far, and whether any cost is unknown."""
        with self._lock:
            total, unknown = self._conn.execute(
                "SELECT COALESCE(SUM(cost_usd), 0), COALESCE(MAX(cost_unknown), 0)"
                " FROM checks WHERE run_id = ?",
                (run_id,),
            ).fetchone()
        return float(total), bool(unknown)

    def evidence_for_run(self, run_id: str) -> list[dict[str, Any]]:
        return self._all("SELECT * FROM evidence WHERE run_id = ? ORDER BY rowid", (run_id,))
