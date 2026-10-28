"""The frozen SWE-bench Pro manifests (build plan 5.0 and 5.1)."""

from __future__ import annotations

from adr.eval import swebench

HELDOUT_SHA256 = "5f7b91e88e301e1af945b18181d9f42bde53670a2ec8da2eece4a3f60db53596"
DEV_SHA256 = "dde0eee8b04a6a1b2ace36ed8983e6168ed4a2278a5ca9c4756bf518066688f6"


def test_the_held_out_manifest_is_frozen() -> None:
    """Its hash is in the build plan and every M3 report; any edit is a new freeze."""
    assert swebench.manifest_hash(swebench.SUITES / "heldout.yaml") == HELDOUT_SHA256
    assert swebench.manifest_hash(swebench.SUITES / "dev.yaml") == DEV_SHA256


def test_dev_and_held_out_share_no_repo_and_no_task() -> None:
    dev = swebench.load_manifest("dev")
    held = swebench.load_manifest("heldout")
    assert not set(dev["repos"]) & set(held["repos"])
    dev_ids = [i for ids in dev["splits"].values() for i in ids]
    assert len(dev_ids) == len(set(dev_ids)) == 163
    assert len(held["tasks"]) == len(set(held["tasks"])) == 479
    assert not set(dev_ids) & set(held["tasks"])
    assert {k: len(v) for k, v in dev["splits"].items()} == {
        "tuning": 15,
        "validation": 30,
        "spare": 118,
    }


def test_every_prefix_is_spread_across_repos() -> None:
    rows = [{"instance_id": f"{r}-{n}", "repo": r} for r in ("a", "b", "c") for n in range(5)]
    order = swebench.interleaved(rows)
    assert {i.split("-")[0] for i in order[:3]} == {"a", "b", "c"}
    assert order == swebench.interleaved(list(reversed(rows)))  # input order doesn't matter
