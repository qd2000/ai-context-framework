"""Focused Gate B0 regression for complete effect coverage and handoff mapping.

Stdlib-only contract oracle. It does not implement the Phase B/C runtime.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[5]
BASE = ROOT / "docs/ai/reference/continuation-finalize"


def load_json(relative: str) -> dict:
    return json.loads((BASE / relative).read_text(encoding="utf-8"))


def canonical(value: object) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


ENTRY_FIELDS = (
    "effect_id",
    "effect_contract_digest",
    "status",
    "external_identity",
    "responsibility",
    "local_writer_live",
    "terminality",
)


def normalized_entries(entries: list[dict]) -> list[dict]:
    ids = [entry["effect_id"] for entry in entries]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate effect_id")
    if len(entries) > 256:
        raise ValueError("journal too large")
    return [
        {field: entry[field] for field in ENTRY_FIELDS}
        for entry in sorted(entries, key=lambda item: item["effect_id"])
    ]


def journal_digest(revision: int, entries: list[dict]) -> str:
    payload = {
        "schema_version": "acf.continuation.effect-journal-projection.v1",
        "journal_revision": revision,
        "entries": normalized_entries(entries),
    }
    return hashlib.sha256(
        b"acf.finalize.effect-journal.v1\0" + canonical(payload)
    ).hexdigest()


def unresolved(entries: list[dict]) -> list[dict]:
    return [
        entry
        for entry in normalized_entries(entries)
        if entry["status"] != "none" and entry["terminality"] != "terminal"
    ]


def v1_coverage(revision: int, entries: list[dict]) -> dict:
    ordered = normalized_entries(entries)
    open_entries = unresolved(entries)
    if len(open_entries) > 1:
        raise ValueError("v1 supports at most one unresolved effect")
    return {
        "effect_journal_revision": revision,
        "effect_journal_digest": journal_digest(revision, ordered),
        "effect_journal_entry_count": len(ordered),
        "unresolved_effect_count": len(open_entries),
        "covered_effect_ids": [entry["effect_id"] for entry in open_entries],
    }


def handoff_mapping(
    status: str, unresolved_count: int, allowed_states: set[str]
) -> tuple[str, int, str, bool]:
    if status == "running":
        if unresolved_count:
            raise ValueError("running cannot retain unresolved effects")
        return "released_to_running_handoff", 0, "normal_handoff", False
    if status in {"waiting_external", "reconciling"}:
        if unresolved_count > 1:
            raise ValueError("v1 unresolved cardinality")
        if unresolved_count == 1 and status not in allowed_states:
            raise ValueError("effect contract does not allow exact final status")
        return "released_to_reconciling", 4, "reconcile", True
    raise ValueError("unsupported v2 handoff status")


def effect(
    effect_id: str,
    contract: str,
    *,
    status: str,
    terminality: str,
    responsibility: str = "external_system",
) -> dict:
    return {
        "effect_id": effect_id,
        "effect_contract_digest": contract,
        "status": status,
        "external_identity": f"external-{effect_id}",
        "responsibility": responsibility,
        "local_writer_live": False,
        "terminality": terminality,
    }


class EffectHandoffContractRegression(unittest.TestCase):
    def test_effect_snapshot_requires_complete_coverage_proof(self) -> None:
        schema = load_json("schemas/effect-snapshot.schema.json")
        required = set(schema["required"])
        self.assertTrue(
            {
                "effect_journal_revision",
                "effect_journal_digest",
                "effect_journal_entry_count",
                "unresolved_effect_count",
                "covered_effect_ids",
                "effect_id",
            }
            <= required
        )
        self.assertEqual(
            schema["properties"]["effect_journal_entry_count"]["maximum"], 256
        )
        self.assertEqual(
            schema["properties"]["unresolved_effect_count"]["maximum"], 1
        )
        self.assertEqual(schema["properties"]["covered_effect_ids"]["maxItems"], 1)

    def test_omitted_prepared_effect_and_mixed_contracts_cannot_reuse_snapshot(self) -> None:
        a = [
            effect("a", "a" * 64, status="submitted", terminality="nonterminal"),
            effect("done", "c" * 64, status="acknowledged", terminality="terminal"),
        ]
        proof_a = v1_coverage(7, a)
        self.assertEqual(proof_a["covered_effect_ids"], ["a"])
        b = a + [
            effect("b", "b" * 64, status="prepared", terminality="nonterminal")
        ]
        self.assertNotEqual(journal_digest(7, a), journal_digest(8, b))
        with self.assertRaisesRegex(ValueError, "at most one unresolved"):
            v1_coverage(8, b)

    def test_journal_semantic_or_revision_drift_changes_proof(self) -> None:
        a = [effect("a", "a" * 64, status="submitted", terminality="nonterminal")]
        changed = [
            effect(
                "a",
                "a" * 64,
                status="submitted",
                terminality="nonterminal",
                responsibility="reconciler",
            )
        ]
        self.assertNotEqual(journal_digest(4, a), journal_digest(4, changed))
        self.assertNotEqual(journal_digest(4, a), journal_digest(5, a))
        with self.assertRaisesRegex(ValueError, "duplicate effect_id"):
            normalized_entries(a + a)
        with self.assertRaisesRegex(ValueError, "journal too large"):
            normalized_entries(
                [
                    effect(
                        f"e{i:03}",
                        "a" * 64,
                        status="acknowledged",
                        terminality="terminal",
                    )
                    for i in range(257)
                ]
            )

    def test_handoff_schema_status_domain_is_frozen(self) -> None:
        durable = load_json("schemas/checkpoint-payload.schema.json")
        wire = load_json("schemas/finalize-request-wire.schema.json")
        durable_values = set(durable["properties"]["status"]["anyOf"][0]["enum"])
        wire_values = set(
            wire["$defs"]["checkpoint_wire"]["properties"]["status"]["anyOf"][0][
                "enum"
            ]
        )
        expected = {"running", "waiting_external", "reconciling"}
        self.assertEqual(durable_values, expected)
        self.assertEqual(wire_values, expected)

    def test_final_state_to_public_outcome_mapping(self) -> None:
        self.assertEqual(
            handoff_mapping("running", 0, set()),
            ("released_to_running_handoff", 0, "normal_handoff", False),
        )
        self.assertEqual(
            handoff_mapping("waiting_external", 1, {"waiting_external"}),
            ("released_to_reconciling", 4, "reconcile", True),
        )
        self.assertEqual(
            handoff_mapping("reconciling", 1, {"reconciling"}),
            ("released_to_reconciling", 4, "reconcile", True),
        )
        self.assertEqual(
            handoff_mapping("reconciling", 0, set()),
            ("released_to_reconciling", 4, "reconcile", True),
        )
        with self.assertRaises(ValueError):
            handoff_mapping("waiting_external", 1, {"reconciling"})
        with self.assertRaises(ValueError):
            handoff_mapping("running", 1, {"running"})
        for unsupported in ("ready", "blocked_human", "paused", "done"):
            with self.assertRaises(ValueError):
                handoff_mapping(unsupported, 0, set())

    def test_authority_text_freezes_second_gate_and_case_37(self) -> None:
        protocol = (BASE / "Protocol_State_Machine.md").read_text(encoding="utf-8")
        plan = (
            ROOT
            / "docs/ai/reference/update-plan/ACF_Scheduled_Writer_Reliability_Final_Plan.md"
        ).read_text(encoding="utf-8")
        tests = (BASE / "Test_Contract.md").read_text(encoding="utf-8")
        catalog = (BASE / "Schema_Catalog.md").read_text(encoding="utf-8")
        self.assertIn("effect_journal_entry_count", protocol)
        self.assertIn("terminal publication 前", protocol)
        self.assertIn("waiting_external | fresh unresolved_effect_count", protocol)
        self.assertIn("omitted prepared B", tests)
        self.assertIn("waiting_external/reconciling final handoff", plan)
        self.assertIn("effect_journal_digest", catalog)


if __name__ == "__main__":
    unittest.main(verbosity=2)
