from __future__ import annotations

import ast
import json
import unittest
from copy import deepcopy
from dataclasses import FrozenInstanceError, replace
from inspect import signature
from pathlib import Path

from ai_context_framework import continuation_migration as migration
from ai_context_framework import continuation_migration_completion as completion
from ai_context_framework import continuation_migration_intent as intent
from ai_context_framework import continuation_migration_receipt as receipt
from ai_context_framework.continuation_transaction_contracts import (
    ContinuationCanonicalJsonError,
    canonical_json_bytes,
)


ROOT = Path(__file__).resolve().parents[1]
GOLDEN_PATH = (
    ROOT
    / "docs"
    / "ai"
    / "reference"
    / "continuation-finalize"
    / "validation"
    / "migration_golden_vectors.json"
)


class ContinuationMigrationCompletionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.golden = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))

    def source(self) -> dict[str, object]:
        return deepcopy(
            self.golden["source_control_digest"]["payload"]["source_control"]
        )

    def chain(self) -> tuple[
        migration.MigrationSourceSnapshotMapping,
        migration.MigrationStagedConfig,
        migration.MigrationActivatingControl,
        migration.MigrationStagedReceiptCandidate,
        intent.MigrationPreparedIntentCandidate,
        intent.MigrationIntentActivatingTransition,
        receipt.MigrationFinalReceiptCandidate,
        intent.MigrationIntentReceiptBindingTransition,
    ]:
        source_mapping = migration.build_migration_source_snapshot_mapping(
            migration_id="m-1",
            task_instance_id="t-1",
            source_control=self.source(),
        )
        staged_config = migration.build_migration_staged_config(
            source_mapping=source_mapping,
        )
        activating_control = migration.build_migration_activating_control(
            source_mapping=source_mapping,
            staged_config=staged_config,
            updated_at="2026-10-04T10:00:00Z",
        )
        staged_receipt = migration.build_migration_staged_receipt_candidate(
            source_mapping=source_mapping,
            staged_config=staged_config,
            activating_control=activating_control,
            legacy_writer_matrix_digest="4" * 64,
            legacy_binary_manifest_digest="5" * 64,
            published_at="2026-10-03T09:00:00Z",
        )
        prepared_intent = intent.build_migration_prepared_intent_candidate(
            source_mapping=source_mapping,
            staged_config=staged_config,
            activating_control=activating_control,
            staged_receipt=staged_receipt,
            revision=7,
            legacy_binary_manifest_locator="migration/legacy-writers.json",
            updated_at="2026-10-03T09:00:00Z",
        )
        activating_transition = (
            intent.build_migration_intent_activating_transition(
                source_mapping=source_mapping,
                staged_config=staged_config,
                activating_control=activating_control,
                staged_receipt=staged_receipt,
                prepared_intent=prepared_intent,
                updated_at="2026-10-03T09:00:01Z",
            )
        )
        final_receipt = receipt.build_migration_final_receipt_candidate(
            source_mapping=source_mapping,
            staged_config=staged_config,
            activating_control=activating_control,
            staged_receipt=staged_receipt,
            published_at="2026-10-03T09:00:02Z",
        )
        receipt_binding = (
            intent.build_migration_intent_receipt_binding_transition(
                source_mapping=source_mapping,
                staged_config=staged_config,
                activating_control=activating_control,
                staged_receipt=staged_receipt,
                prepared_intent=prepared_intent,
                activating_transition=activating_transition,
                final_receipt=final_receipt,
                updated_at="2026-10-03T09:00:03Z",
            )
        )
        return (
            source_mapping,
            staged_config,
            activating_control,
            staged_receipt,
            prepared_intent,
            activating_transition,
            final_receipt,
            receipt_binding,
        )

    def build(
        self,
        *,
        control_updated_at: str = "2026-10-03T09:00:04Z",
        intent_updated_at: str = "2026-10-03T09:00:05Z",
    ) -> completion.MigrationEnabledCompletionPlan:
        (
            source_mapping,
            staged_config,
            activating_control,
            staged_receipt,
            prepared_intent,
            activating_transition,
            final_receipt,
            receipt_binding,
        ) = self.chain()
        return completion.build_migration_enabled_completion_plan(
            source_mapping=source_mapping,
            staged_config=staged_config,
            activating_control=activating_control,
            staged_receipt=staged_receipt,
            prepared_intent=prepared_intent,
            activating_transition=activating_transition,
            final_receipt=final_receipt,
            receipt_binding_transition=receipt_binding,
            control_updated_at=control_updated_at,
            intent_updated_at=intent_updated_at,
        )

    def test_completion_plan_matches_golden_digests_and_exact_bytes(self) -> None:
        chain = self.chain()
        staged_config = chain[1]
        activating_control = chain[2]
        final_receipt = chain[6]
        receipt_binding = chain[7]
        result = completion.build_migration_enabled_completion_plan(
            source_mapping=chain[0],
            staged_config=staged_config,
            activating_control=activating_control,
            staged_receipt=chain[3],
            prepared_intent=chain[4],
            activating_transition=chain[5],
            final_receipt=final_receipt,
            receipt_binding_transition=receipt_binding,
            control_updated_at="2026-10-03T09:00:04Z",
            intent_updated_at="2026-10-03T09:00:05Z",
        )

        expected_config = deepcopy(staged_config.config_record)
        expected_config.update(config_state="enabled", revision=2, record_digest="0" * 64)
        expected_config["record_digest"] = migration.migration_config_record_digest(
            expected_config
        )
        expected_control = deepcopy(activating_control.control_record)
        expected_control.update(
            migration_state="enabled",
            migration_receipt_digest=final_receipt.receipt_digest,
            revision=2,
            record_digest="0" * 64,
            updated_at="2026-10-03T09:00:04Z",
        )
        expected_control["record_digest"] = migration.migration_control_record_digest(
            expected_control
        )
        expected_intent = deepcopy(receipt_binding.successor_record)
        expected_intent.update(
            state="enabled",
            revision=10,
            record_digest="0" * 64,
            updated_at="2026-10-03T09:00:05Z",
        )
        expected_intent["record_digest"] = intent.migration_record_digest(
            expected_intent
        )

        self.assertEqual(
            "35df4cf62d4e0104f4d098a53f99aa9e293434195048a554e6a813f5f3f7c92b",
            result.config_transition.successor_record_digest,
        )
        self.assertEqual(
            "68ddf755afc35e05fa13a0a6ca67565b014fffb2bd0b38369e44a67686e7d8cc",
            result.control_transition.successor_record_digest,
        )
        self.assertEqual(
            "34ef33d03d55f76094d4feab966412d8102e48be4132ad6d1d6659c4b98edf18",
            result.intent_transition.successor_record_digest,
        )
        self.assertEqual(expected_config, result.config_transition.successor_record)
        self.assertEqual(expected_control, result.control_transition.successor_record)
        self.assertEqual(expected_intent, result.intent_transition.successor_record)
        self.assertEqual(
            canonical_json_bytes(expected_config),
            result.config_transition.successor_record_bytes,
        )
        self.assertEqual(
            canonical_json_bytes(expected_control),
            result.control_transition.successor_record_bytes,
        )
        self.assertEqual(
            canonical_json_bytes(expected_intent),
            result.intent_transition.successor_record_bytes,
        )

    def test_completion_order_revisions_receipt_and_allowed_changes(self) -> None:
        result = self.build()
        self.assertEqual(("config", "control", "intent"), result.transition_order)
        self.assertEqual(
            result.receipt_digest,
            result.control_transition.successor_record["migration_receipt_digest"],
        )
        self.assertEqual(
            result.receipt_digest,
            result.intent_transition.successor_record["receipt_digest"],
        )
        self.assertEqual((1, 2), (
            result.config_transition.predecessor_revision,
            result.config_transition.successor_revision,
        ))
        self.assertEqual((1, 2), (
            result.control_transition.predecessor_revision,
            result.control_transition.successor_revision,
        ))
        self.assertEqual((9, 10), (
            result.intent_transition.predecessor_revision,
            result.intent_transition.successor_revision,
        ))

        allowed = {
            "config": {"config_state", "revision", "record_digest"},
            "control": {
                "migration_state",
                "migration_receipt_digest",
                "revision",
                "record_digest",
                "updated_at",
            },
            "intent": {"state", "revision", "record_digest", "updated_at"},
        }
        for label, transition in (
            ("config", result.config_transition),
            ("control", result.control_transition),
            ("intent", result.intent_transition),
        ):
            changed = {
                key
                for key in transition.predecessor_record
                if transition.predecessor_record[key] != transition.successor_record[key]
            }
            self.assertEqual(allowed[label], changed)

    def test_control_and_intent_timestamps_change_bytes_not_digests(self) -> None:
        first = self.build(
            control_updated_at="2026-10-03T09:00:04Z",
            intent_updated_at="2026-10-03T09:00:05Z",
        )
        second = self.build(
            control_updated_at="2026-10-03T09:01:04Z",
            intent_updated_at="2026-10-03T09:01:05Z",
        )
        self.assertEqual(first.config_transition, second.config_transition)
        self.assertEqual(
            first.control_transition.successor_record_digest,
            second.control_transition.successor_record_digest,
        )
        self.assertEqual(
            first.intent_transition.successor_record_digest,
            second.intent_transition.successor_record_digest,
        )
        self.assertNotEqual(
            first.control_transition.successor_record_bytes,
            second.control_transition.successor_record_bytes,
        )
        self.assertNotEqual(
            first.intent_transition.successor_record_bytes,
            second.intent_transition.successor_record_bytes,
        )

    def test_builder_revalidates_nested_inputs_and_rejects_timestamp_drift(
        self,
    ) -> None:
        args = list(self.chain())
        args[1].config_record["config_state"] = "enabled"
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "internally inconsistent",
        ):
            completion.build_migration_enabled_completion_plan(
                source_mapping=args[0],
                staged_config=args[1],
                activating_control=args[2],
                staged_receipt=args[3],
                prepared_intent=args[4],
                activating_transition=args[5],
                final_receipt=args[6],
                receipt_binding_transition=args[7],
                control_updated_at="2026-10-03T09:00:04Z",
                intent_updated_at="2026-10-03T09:00:05Z",
            )

        args = list(self.chain())
        args[7].successor_record["receipt_digest"] = "0" * 64
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "internally inconsistent",
        ):
            completion.build_migration_enabled_completion_plan(
                source_mapping=args[0],
                staged_config=args[1],
                activating_control=args[2],
                staged_receipt=args[3],
                prepared_intent=args[4],
                activating_transition=args[5],
                final_receipt=args[6],
                receipt_binding_transition=args[7],
                control_updated_at="2026-10-03T09:00:04Z",
                intent_updated_at="2026-10-03T09:00:05Z",
            )

        for control_time, intent_time in (
            ("yesterday", "2026-10-03T09:00:05Z"),
            ("2026-10-03T09:00:04Z", "tomorrow"),
        ):
            with self.subTest(control=control_time, intent=intent_time):
                with self.assertRaises(ContinuationCanonicalJsonError):
                    self.build(
                        control_updated_at=control_time,
                        intent_updated_at=intent_time,
                    )

    def test_inputs_are_unchanged_and_all_authority_remains_closed(self) -> None:
        chain = self.chain()
        before = deepcopy(chain)
        result = completion.build_migration_enabled_completion_plan(
            source_mapping=chain[0],
            staged_config=chain[1],
            activating_control=chain[2],
            staged_receipt=chain[3],
            prepared_intent=chain[4],
            activating_transition=chain[5],
            final_receipt=chain[6],
            receipt_binding_transition=chain[7],
            control_updated_at="2026-10-03T09:00:04Z",
            intent_updated_at="2026-10-03T09:00:05Z",
        )
        self.assertEqual(before, chain)

        for transition in (
            result.config_transition,
            result.control_transition,
            result.intent_transition,
        ):
            self.assertFalse(transition.state_lock_proven)
            self.assertFalse(transition.intent_revision_sequence_proven)
            self.assertFalse(transition.legacy_evidence_completeness_proven)
            self.assertFalse(transition.final_receipt_publication_proven)
            self.assertFalse(transition.durable_predecessor_proven)
            self.assertFalse(transition.durable_successor_proven)
            self.assertFalse(transition.config_cas_authority_granted)
            self.assertFalse(transition.control_cas_authority_granted)
            self.assertFalse(transition.intent_cas_authority_granted)
            self.assertFalse(transition.migration_enable_authority_granted)
            self.assertEqual(0, transition.business_write_count)
            self.assertFalse(transition.write_authority_granted)

        self.assertFalse(result.state_lock_proven)
        self.assertFalse(result.intent_revision_sequence_proven)
        self.assertFalse(result.legacy_evidence_completeness_proven)
        self.assertFalse(result.final_receipt_publication_proven)
        self.assertFalse(result.durable_predecessors_proven)
        self.assertFalse(result.durable_successors_proven)
        self.assertFalse(result.config_cas_authority_granted)
        self.assertFalse(result.control_cas_authority_granted)
        self.assertFalse(result.intent_cas_authority_granted)
        self.assertFalse(result.migration_enable_authority_granted)
        self.assertEqual(0, result.business_write_count)
        self.assertFalse(result.write_authority_granted)
        with self.assertRaises(FrozenInstanceError):
            result.receipt_digest = "0" * 64  # type: ignore[misc]
        with self.assertRaises(ValueError):
            replace(result, state_lock_proven=True)
        with self.assertRaises(ValueError):
            replace(result.config_transition, config_cas_authority_granted=True)

    def test_module_is_pure_dependency_bounded_and_packaged(self) -> None:
        path = ROOT / "ai_context_framework" / "continuation_migration_completion.py"
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
        imports: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imports.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imports.add(node.module)
        forbidden = {
            "ctypes",
            "os",
            "pathlib",
            "subprocess",
            "tempfile",
            "time",
            "ai_context_framework.commands.continuation",
            "ai_context_framework.continuation_transaction",
            "ai_context_framework.continuation_transaction_storage",
        }
        self.assertTrue(imports.isdisjoint(forbidden), imports & forbidden)
        self.assertLessEqual(len(source.splitlines()), 2000)
        self.assertEqual(
            (
                "source_mapping",
                "staged_config",
                "activating_control",
                "staged_receipt",
                "prepared_intent",
                "activating_transition",
                "final_receipt",
                "receipt_binding_transition",
                "control_updated_at",
                "intent_updated_at",
            ),
            tuple(
                signature(
                    completion.build_migration_enabled_completion_plan
                ).parameters
            ),
        )
        sources = (
            ROOT / "ai_context_framework.egg-info" / "SOURCES.txt"
        ).read_text(encoding="utf-8")
        self.assertIn(
            "ai_context_framework/continuation_migration_completion.py\n",
            sources,
        )
        self.assertIn(
            "tests/test_continuation_migration_completion.py\n",
            sources + "\n",
        )


if __name__ == "__main__":
    unittest.main()
