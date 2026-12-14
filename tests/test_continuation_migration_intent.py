from __future__ import annotations

import ast
import json
import unittest
from copy import deepcopy
from dataclasses import FrozenInstanceError, replace
from inspect import signature
from pathlib import Path

from ai_context_framework import continuation_migration as migration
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


class ContinuationMigrationIntentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.golden = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))

    def source(self) -> dict[str, object]:
        return deepcopy(
            self.golden["source_control_digest"]["payload"]["source_control"]
        )

    def staged_chain(
        self,
    ) -> tuple[
        migration.MigrationSourceSnapshotMapping,
        migration.MigrationStagedConfig,
        migration.MigrationActivatingControl,
        migration.MigrationStagedReceiptCandidate,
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
        return (
            source_mapping,
            staged_config,
            activating_control,
            staged_receipt,
        )

    def build(
        self,
        *,
        revision: int = 7,
        legacy_binary_manifest_locator: str = "migration/legacy-writers.json",
        updated_at: str = "2026-10-03T09:00:00Z",
    ) -> intent.MigrationPreparedIntentCandidate:
        source_mapping, staged_config, activating_control, staged_receipt = (
            self.staged_chain()
        )
        return intent.build_migration_prepared_intent_candidate(
            source_mapping=source_mapping,
            staged_config=staged_config,
            activating_control=activating_control,
            staged_receipt=staged_receipt,
            revision=revision,
            legacy_binary_manifest_locator=legacy_binary_manifest_locator,
            updated_at=updated_at,
        )

    def transition_chain(
        self,
        *,
        revision: int = 7,
    ) -> tuple[
        migration.MigrationSourceSnapshotMapping,
        migration.MigrationStagedConfig,
        migration.MigrationActivatingControl,
        migration.MigrationStagedReceiptCandidate,
        intent.MigrationPreparedIntentCandidate,
        intent.MigrationIntentActivatingTransition,
        receipt.MigrationFinalReceiptCandidate,
    ]:
        source_mapping, staged_config, activating_control, staged_receipt = (
            self.staged_chain()
        )
        prepared = intent.build_migration_prepared_intent_candidate(
            source_mapping=source_mapping,
            staged_config=staged_config,
            activating_control=activating_control,
            staged_receipt=staged_receipt,
            revision=revision,
            legacy_binary_manifest_locator="migration/legacy-writers.json",
            updated_at="2026-10-03T09:00:00Z",
        )
        activating = intent.build_migration_intent_activating_transition(
            source_mapping=source_mapping,
            staged_config=staged_config,
            activating_control=activating_control,
            staged_receipt=staged_receipt,
            prepared_intent=prepared,
            updated_at="2026-10-03T09:00:01Z",
        )
        final_receipt = receipt.build_migration_final_receipt_candidate(
            source_mapping=source_mapping,
            staged_config=staged_config,
            activating_control=activating_control,
            staged_receipt=staged_receipt,
            published_at="2026-10-03T09:00:00Z",
        )
        return (
            source_mapping,
            staged_config,
            activating_control,
            staged_receipt,
            prepared,
            activating,
            final_receipt,
        )

    def test_prepared_intent_matches_golden_digest_and_bytes(self) -> None:
        source_mapping, staged_config, activating_control, staged_receipt = (
            self.staged_chain()
        )
        result = intent.build_migration_prepared_intent_candidate(
            source_mapping=source_mapping,
            staged_config=staged_config,
            activating_control=activating_control,
            staged_receipt=staged_receipt,
            revision=7,
            legacy_binary_manifest_locator="migration/legacy-writers.json",
            updated_at="2026-10-03T09:00:00Z",
        )
        golden = self.golden["migration_record_digest"]
        expected_record = deepcopy(golden["payload"])
        expected_record["record_digest"] = golden["sha256"]
        expected_record["updated_at"] = "2026-10-03T09:00:00Z"

        self.assertEqual(golden["sha256"], result.record_digest)
        self.assertEqual(
            golden["canonical_utf8"].encode(),
            result.intent_projection_bytes,
        )
        self.assertEqual(expected_record, result.intent_record)
        self.assertEqual(
            canonical_json_bytes(expected_record),
            result.intent_record_bytes,
        )
        self.assertEqual(
            expected_record,
            intent.validate_migration_prepared_intent_record(
                expected_record,
                source_mapping=source_mapping,
                staged_config=staged_config,
                activating_control=activating_control,
                staged_receipt=staged_receipt,
            ),
        )

    def test_prepared_intent_cross_binds_only_the_staged_chain(self) -> None:
        source_mapping, staged_config, activating_control, staged_receipt = (
            self.staged_chain()
        )
        result = intent.build_migration_prepared_intent_candidate(
            source_mapping=source_mapping,
            staged_config=staged_config,
            activating_control=activating_control,
            staged_receipt=staged_receipt,
            revision=7,
            legacy_binary_manifest_locator="migration/legacy-writers.json",
            updated_at="2026-10-03T09:00:00Z",
        )
        record = result.intent_record

        self.assertEqual("prepared", record["state"])
        self.assertEqual("prepared", record["staging_prefix"])
        self.assertIsNone(record["receipt_digest"])
        self.assertEqual(staged_receipt.migration_id, record["migration_id"])
        self.assertEqual(
            staged_receipt.task_instance_id,
            record["task_instance_id"],
        )
        self.assertEqual(
            staged_receipt.source_control_digest,
            record["source_control_digest"],
        )
        self.assertEqual(
            staged_receipt.source_config_projection_digest,
            record["source_config_projection_digest"],
        )
        self.assertEqual(
            staged_receipt.staged_control_digest,
            record["staged_control_digest"],
        )
        self.assertEqual(
            staged_receipt.staged_receipt_digest,
            record["staged_receipt_digest"],
        )
        self.assertNotIn("intent_published", record.values())
        self.assertNotIn("activating", record.values())
        self.assertNotIn("enabled", record.values())

    def test_revision_is_explicit_positive_and_not_sequence_authority(self) -> None:
        first = self.build(revision=7)
        second = self.build(revision=8)

        self.assertEqual(7, first.revision)
        self.assertEqual(8, second.revision)
        self.assertNotEqual(first.record_digest, second.record_digest)
        self.assertFalse(first.intent_revision_sequence_proven)
        for bad in (True, 1.0, 0, -1):
            with self.subTest(revision=bad):
                with self.assertRaises(ContinuationCanonicalJsonError):
                    self.build(revision=bad)  # type: ignore[arg-type]

    def test_manifest_locator_is_structural_only_and_digest_bound(self) -> None:
        golden = self.build(
            legacy_binary_manifest_locator="migration/legacy-writers.json"
        )
        alternate = self.build(
            legacy_binary_manifest_locator="migration/custom-manifest.json"
        )

        self.assertEqual(
            "migration/custom-manifest.json",
            alternate.legacy_binary_manifest_locator,
        )
        self.assertNotEqual(golden.record_digest, alternate.record_digest)
        self.assertFalse(alternate.legacy_binary_manifest_locator_authoritative)
        for bad in ("", "/absolute.json", "migration\\legacy.json", "bad path"):
            with self.subTest(locator=bad):
                with self.assertRaises(ContinuationCanonicalJsonError):
                    self.build(legacy_binary_manifest_locator=bad)

    def test_prepared_intent_validator_rejects_shape_binding_and_digest_drift(
        self,
    ) -> None:
        source_mapping, staged_config, activating_control, staged_receipt = (
            self.staged_chain()
        )
        result = intent.build_migration_prepared_intent_candidate(
            source_mapping=source_mapping,
            staged_config=staged_config,
            activating_control=activating_control,
            staged_receipt=staged_receipt,
            revision=7,
            legacy_binary_manifest_locator="migration/legacy-writers.json",
            updated_at="2026-10-03T09:00:00Z",
        )
        mutations: list[tuple[str, object]] = [
            ("extra", lambda record: record.__setitem__("extra", 1)),
            ("schema", lambda record: record.__setitem__("schema_version", "wrong")),
            ("migration", lambda record: record.__setitem__("migration_id", "other")),
            ("task", lambda record: record.__setitem__("task_instance_id", "other")),
            ("source", lambda record: record.__setitem__("source_control_digest", "0" * 64)),
            ("source schema", lambda record: record.__setitem__("source_control_schema_version", "wrong")),
            ("source config", lambda record: record.__setitem__("source_config_projection_digest", "0" * 64)),
            ("mapping version", lambda record: record.__setitem__("mapping_version", 2)),
            ("mapping", lambda record: record.__setitem__("mapping_digest", "0" * 64)),
            ("protocol", lambda record: record.__setitem__("target_protocol_version", 1)),
            ("snapshot", lambda record: record.__setitem__("source_snapshot_digest", "0" * 64)),
            ("snapshot locator", lambda record: record.__setitem__("source_snapshot_locator", "migration/other.json")),
            ("target", lambda record: record.__setitem__("target_config_digest", "0" * 64)),
            ("target locator", lambda record: record.__setitem__("target_config_locator", "other.json")),
            ("revision", lambda record: record.__setitem__("revision", 0)),
            ("state", lambda record: record.__setitem__("state", "activating")),
            ("prefix", lambda record: record.__setitem__("staging_prefix", "receipt_staged")),
            ("control", lambda record: record.__setitem__("staged_control_digest", "0" * 64)),
            ("staged", lambda record: record.__setitem__("staged_receipt_digest", "0" * 64)),
            ("matrix", lambda record: record.__setitem__("legacy_writer_matrix_digest", "0" * 64)),
            ("manifest", lambda record: record.__setitem__("legacy_binary_manifest_digest", "0" * 64)),
            ("locator", lambda record: record.__setitem__("legacy_binary_manifest_locator", "bad path")),
            ("receipt", lambda record: record.__setitem__("receipt_digest", "0" * 64)),
            ("digest", lambda record: record.__setitem__("record_digest", "0" * 64)),
            ("updated", lambda record: record.__setitem__("updated_at", "yesterday")),
        ]
        for label, mutate in mutations:
            with self.subTest(label=label):
                record = deepcopy(result.intent_record)
                mutate(record)
                with self.assertRaises(ContinuationCanonicalJsonError):
                    intent.validate_migration_prepared_intent_record(
                        record,
                        source_mapping=source_mapping,
                        staged_config=staged_config,
                        activating_control=activating_control,
                        staged_receipt=staged_receipt,
                    )

    def test_intent_digest_excludes_timestamp_and_self_only(self) -> None:
        first = self.build(updated_at="2026-10-03T09:00:00Z")
        second = self.build(updated_at="2026-10-03T09:00:01Z")

        self.assertEqual(first.record_digest, second.record_digest)
        self.assertEqual(
            first.intent_projection_bytes,
            second.intent_projection_bytes,
        )
        self.assertNotEqual(first.intent_record_bytes, second.intent_record_bytes)

        self_digest_only = deepcopy(first.intent_record)
        self_digest_only["record_digest"] = "f" * 64
        self.assertEqual(
            first.record_digest,
            intent.migration_record_digest(self_digest_only),
        )
        updated_only = deepcopy(first.intent_record)
        updated_only["updated_at"] = "2026-10-03T09:00:02Z"
        self.assertEqual(
            first.record_digest,
            intent.migration_record_digest(updated_only),
        )
        changed_revision = deepcopy(first.intent_record)
        changed_revision["revision"] = 8
        self.assertNotEqual(
            first.record_digest,
            intent.migration_record_digest(changed_revision),
        )
        missing = deepcopy(first.intent_record)
        missing.pop("legacy_binary_manifest_locator")
        with self.assertRaises(ContinuationCanonicalJsonError):
            intent.migration_record_digest(missing)

    def test_prepared_intent_revalidates_inputs_and_never_grants_authority(
        self,
    ) -> None:
        source_mapping, staged_config, activating_control, staged_receipt = (
            self.staged_chain()
        )
        before = (
            deepcopy(source_mapping),
            deepcopy(staged_config),
            deepcopy(activating_control),
            deepcopy(staged_receipt),
        )
        result = intent.build_migration_prepared_intent_candidate(
            source_mapping=source_mapping,
            staged_config=staged_config,
            activating_control=activating_control,
            staged_receipt=staged_receipt,
            revision=7,
            legacy_binary_manifest_locator="migration/legacy-writers.json",
            updated_at="2026-10-03T09:00:00Z",
        )

        self.assertEqual(before[0], source_mapping)
        self.assertEqual(before[1], staged_config)
        self.assertEqual(before[2], activating_control)
        self.assertEqual(before[3], staged_receipt)
        self.assertFalse(result.legacy_writer_matrix_verified)
        self.assertFalse(result.legacy_binary_manifest_verified)
        self.assertFalse(result.legacy_evidence_completeness_proven)
        self.assertFalse(result.legacy_binary_manifest_locator_authoritative)
        self.assertFalse(result.intent_revision_sequence_proven)
        self.assertFalse(result.durable_publication_proven)
        self.assertFalse(result.migration_prepare_authority_granted)
        self.assertFalse(result.intent_cas_authority_granted)
        self.assertEqual(0, result.business_write_count)
        self.assertFalse(result.write_authority_granted)
        with self.assertRaises(FrozenInstanceError):
            result.migration_id = "other"  # type: ignore[misc]
        with self.assertRaises(ValueError):
            replace(result, intent_cas_authority_granted=True)

        staged_receipt.staged_receipt_record["published_at"] = (
            "2026-10-03T09:00:01Z"
        )
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "internally inconsistent",
        ):
            intent.build_migration_prepared_intent_candidate(
                source_mapping=source_mapping,
                staged_config=staged_config,
                activating_control=activating_control,
                staged_receipt=staged_receipt,
                revision=7,
                legacy_binary_manifest_locator="migration/legacy-writers.json",
                updated_at="2026-10-03T09:00:00Z",
            )

    def test_transaction_facade_reexports_same_digest_objects(self) -> None:
        from ai_context_framework import continuation_transaction as transaction

        result = self.build()
        self.assertIs(intent.MIGRATION_RECORD_DOMAIN, transaction.MIGRATION_RECORD_DOMAIN)
        self.assertIs(intent.MIGRATION_RECORD_FIELDS, transaction.MIGRATION_RECORD_FIELDS)
        self.assertIs(intent.migration_record_digest, transaction.migration_record_digest)
        self.assertEqual(
            result.record_digest,
            transaction.migration_record_digest(result.intent_record),
        )

    def test_activating_transition_matches_exact_golden_successor(self) -> None:
        (
            source_mapping,
            staged_config,
            activating_control,
            staged_receipt,
            prepared,
            activating,
            _final_receipt,
        ) = self.transition_chain()
        expected = deepcopy(prepared.intent_record)
        expected.update(
            revision=8,
            state="activating",
            receipt_digest=None,
            record_digest="0" * 64,
            updated_at="2026-10-03T09:00:01Z",
        )
        expected["record_digest"] = intent.migration_record_digest(expected)

        self.assertEqual(prepared.intent_record, activating.predecessor_record)
        self.assertEqual(
            prepared.intent_record_bytes,
            activating.predecessor_record_bytes,
        )
        self.assertEqual(prepared.record_digest, activating.predecessor_record_digest)
        self.assertEqual(7, activating.predecessor_revision)
        self.assertEqual(expected, activating.successor_record)
        self.assertEqual(
            canonical_json_bytes(expected),
            activating.successor_record_bytes,
        )
        self.assertEqual(
            "07647a26eda8f589a17d8819cd9d87b90fa13d5a9fe52fed754462a949b25266",
            activating.successor_record_digest,
        )
        self.assertEqual(8, activating.successor_revision)

        rebuilt = intent.build_migration_intent_activating_transition(
            source_mapping=source_mapping,
            staged_config=staged_config,
            activating_control=activating_control,
            staged_receipt=staged_receipt,
            prepared_intent=prepared,
            updated_at="2026-10-03T09:00:01Z",
        )
        self.assertEqual(activating, rebuilt)

    def test_receipt_binding_transition_matches_exact_golden_successor(self) -> None:
        (
            source_mapping,
            staged_config,
            activating_control,
            staged_receipt,
            prepared,
            activating,
            final_receipt,
        ) = self.transition_chain()
        bound = intent.build_migration_intent_receipt_binding_transition(
            source_mapping=source_mapping,
            staged_config=staged_config,
            activating_control=activating_control,
            staged_receipt=staged_receipt,
            prepared_intent=prepared,
            activating_transition=activating,
            final_receipt=final_receipt,
            updated_at="2026-10-03T09:00:02Z",
        )
        expected = deepcopy(activating.successor_record)
        expected.update(
            revision=9,
            state="activating",
            receipt_digest=final_receipt.receipt_digest,
            record_digest="0" * 64,
            updated_at="2026-10-03T09:00:02Z",
        )
        expected["record_digest"] = intent.migration_record_digest(expected)

        self.assertEqual(activating.successor_record, bound.predecessor_record)
        self.assertEqual(
            activating.successor_record_bytes,
            bound.predecessor_record_bytes,
        )
        self.assertEqual(
            activating.successor_record_digest,
            bound.predecessor_record_digest,
        )
        self.assertEqual(8, bound.predecessor_revision)
        self.assertEqual(expected, bound.successor_record)
        self.assertEqual(canonical_json_bytes(expected), bound.successor_record_bytes)
        self.assertEqual(
            "39612873571d9cbfc82cdab295f923af416206ba05e2cd10e1b3596ef5df1af7",
            bound.successor_record_digest,
        )
        self.assertEqual(9, bound.successor_revision)
        self.assertEqual(final_receipt.receipt_digest, bound.receipt_digest)

    def test_transition_results_are_zero_authority_frozen_and_nonmutating(
        self,
    ) -> None:
        (
            source_mapping,
            staged_config,
            activating_control,
            staged_receipt,
            prepared,
            activating,
            final_receipt,
        ) = self.transition_chain(revision=4)
        before = (
            deepcopy(source_mapping),
            deepcopy(staged_config),
            deepcopy(activating_control),
            deepcopy(staged_receipt),
            deepcopy(prepared),
            deepcopy(activating),
            deepcopy(final_receipt),
        )
        bound = intent.build_migration_intent_receipt_binding_transition(
            source_mapping=source_mapping,
            staged_config=staged_config,
            activating_control=activating_control,
            staged_receipt=staged_receipt,
            prepared_intent=prepared,
            activating_transition=activating,
            final_receipt=final_receipt,
            updated_at="2026-10-03T09:00:02Z",
        )

        self.assertEqual(before, (
            source_mapping,
            staged_config,
            activating_control,
            staged_receipt,
            prepared,
            activating,
            final_receipt,
        ))
        self.assertEqual(4, activating.predecessor_revision)
        self.assertEqual(5, activating.successor_revision)
        self.assertEqual(6, bound.successor_revision)
        for result in (activating, bound):
            self.assertFalse(result.state_lock_proven)
            self.assertFalse(result.intent_revision_sequence_proven)
            self.assertFalse(result.legacy_evidence_completeness_proven)
            self.assertFalse(result.final_receipt_publication_proven)
            self.assertFalse(result.durable_predecessor_proven)
            self.assertFalse(result.durable_successor_proven)
            self.assertFalse(result.intent_cas_authority_granted)
            self.assertFalse(result.migration_enable_authority_granted)
            self.assertEqual(0, result.business_write_count)
            self.assertFalse(result.write_authority_granted)
            with self.assertRaises(FrozenInstanceError):
                result.successor_revision = 99  # type: ignore[misc]
            with self.assertRaises(ValueError):
                replace(result, intent_cas_authority_granted=True)

    def test_transition_builders_revalidate_nested_inputs_and_timestamps(
        self,
    ) -> None:
        (
            source_mapping,
            staged_config,
            activating_control,
            staged_receipt,
            prepared,
            activating,
            final_receipt,
        ) = self.transition_chain()
        prepared.intent_record["updated_at"] = "2026-10-03T09:00:03Z"
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "internally inconsistent",
        ):
            intent.build_migration_intent_activating_transition(
                source_mapping=source_mapping,
                staged_config=staged_config,
                activating_control=activating_control,
                staged_receipt=staged_receipt,
                prepared_intent=prepared,
                updated_at="2026-10-03T09:00:01Z",
            )

        (
            source_mapping,
            staged_config,
            activating_control,
            staged_receipt,
            prepared,
            activating,
            final_receipt,
        ) = self.transition_chain()
        activating.successor_record["revision"] = 99
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "internally inconsistent",
        ):
            intent.build_migration_intent_receipt_binding_transition(
                source_mapping=source_mapping,
                staged_config=staged_config,
                activating_control=activating_control,
                staged_receipt=staged_receipt,
                prepared_intent=prepared,
                activating_transition=activating,
                final_receipt=final_receipt,
                updated_at="2026-10-03T09:00:02Z",
            )

        (
            source_mapping,
            staged_config,
            activating_control,
            staged_receipt,
            prepared,
            activating,
            final_receipt,
        ) = self.transition_chain()
        object.__setattr__(final_receipt, "durable_publication_proven", True)
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "internally inconsistent",
        ):
            intent.build_migration_intent_receipt_binding_transition(
                source_mapping=source_mapping,
                staged_config=staged_config,
                activating_control=activating_control,
                staged_receipt=staged_receipt,
                prepared_intent=prepared,
                activating_transition=activating,
                final_receipt=final_receipt,
                updated_at="2026-10-03T09:00:02Z",
            )

        with self.assertRaises(ContinuationCanonicalJsonError):
            intent.build_migration_intent_activating_transition(
                source_mapping=source_mapping,
                staged_config=staged_config,
                activating_control=activating_control,
                staged_receipt=staged_receipt,
                prepared_intent=prepared,
                updated_at="tomorrow",
            )

    def test_module_is_pure_dependency_bounded_and_under_size_limit(self) -> None:
        path = ROOT / "ai_context_framework" / "continuation_migration_intent.py"
        transaction_path = ROOT / "ai_context_framework" / "continuation_transaction.py"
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
        self.assertIn(
            "ai_context_framework.continuation_migration_receipt",
            imports,
        )
        self.assertLessEqual(len(source.splitlines()), 2000)
        self.assertLessEqual(
            len(transaction_path.read_text(encoding="utf-8").splitlines()),
            2000,
        )
        self.assertEqual(
            (
                "source_mapping",
                "staged_config",
                "activating_control",
                "staged_receipt",
                "revision",
                "legacy_binary_manifest_locator",
                "updated_at",
            ),
            tuple(
                signature(
                    intent.build_migration_prepared_intent_candidate
                ).parameters
            ),
        )
        self.assertEqual(
            (
                "source_mapping",
                "staged_config",
                "activating_control",
                "staged_receipt",
                "prepared_intent",
                "updated_at",
            ),
            tuple(
                signature(
                    intent.build_migration_intent_activating_transition
                ).parameters
            ),
        )
        self.assertEqual(
            (
                "source_mapping",
                "staged_config",
                "activating_control",
                "staged_receipt",
                "prepared_intent",
                "activating_transition",
                "final_receipt",
                "updated_at",
            ),
            tuple(
                signature(
                    intent.build_migration_intent_receipt_binding_transition
                ).parameters
            ),
        )


if __name__ == "__main__":
    unittest.main()
