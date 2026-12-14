from __future__ import annotations

import ast
import json
import unittest
from copy import deepcopy
from dataclasses import FrozenInstanceError, replace
from inspect import signature
from pathlib import Path

from ai_context_framework import continuation_migration as migration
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


class ContinuationMigrationReceiptTests(unittest.TestCase):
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
        published_at: str = "2026-10-03T09:00:00Z",
    ) -> receipt.MigrationFinalReceiptCandidate:
        source_mapping, staged_config, activating_control, staged_receipt = (
            self.staged_chain()
        )
        return receipt.build_migration_final_receipt_candidate(
            source_mapping=source_mapping,
            staged_config=staged_config,
            activating_control=activating_control,
            staged_receipt=staged_receipt,
            published_at=published_at,
        )

    def test_final_receipt_matches_golden_digest_and_bytes(self) -> None:
        source_mapping, staged_config, activating_control, staged_receipt = (
            self.staged_chain()
        )
        result = receipt.build_migration_final_receipt_candidate(
            source_mapping=source_mapping,
            staged_config=staged_config,
            activating_control=activating_control,
            staged_receipt=staged_receipt,
            published_at="2026-10-03T09:00:00Z",
        )
        golden = self.golden["receipt_digest"]
        expected_record = deepcopy(golden["payload"])
        expected_record["receipt_digest"] = golden["sha256"]
        expected_record["published_at"] = "2026-10-03T09:00:00Z"

        self.assertEqual(golden["sha256"], result.receipt_digest)
        self.assertEqual(
            golden["canonical_utf8"].encode(),
            result.final_receipt_projection_bytes,
        )
        self.assertEqual(expected_record, result.final_receipt_record)
        self.assertEqual(
            canonical_json_bytes(expected_record),
            result.final_receipt_record_bytes,
        )
        self.assertEqual(
            expected_record,
            receipt.validate_migration_final_receipt_record(
                expected_record,
                source_mapping=source_mapping,
                staged_config=staged_config,
                activating_control=activating_control,
                staged_receipt=staged_receipt,
            ),
        )

    def test_final_receipt_derives_only_the_frozen_staged_payload(self) -> None:
        source_mapping, staged_config, activating_control, staged_receipt = (
            self.staged_chain()
        )
        result = receipt.build_migration_final_receipt_candidate(
            source_mapping=source_mapping,
            staged_config=staged_config,
            activating_control=activating_control,
            staged_receipt=staged_receipt,
            published_at="2026-10-03T09:00:00Z",
        )
        record = result.final_receipt_record

        self.assertEqual(
            receipt.MIGRATION_FINAL_RECEIPT_SCHEMA_VERSION,
            record["schema_version"],
        )
        self.assertEqual(
            staged_receipt.staged_receipt_digest,
            record["staged_receipt_digest"],
        )
        for field in receipt.MIGRATION_FINAL_RECEIPT_FIELDS[1:-1]:
            self.assertEqual(
                staged_receipt.staged_receipt_record[field],
                record[field],
                field,
            )
        self.assertNotIn("staged_receipt_record", record)
        self.assertNotIn("migration_state", record)
        self.assertNotIn("revision", record)
        self.assertNotIn("record_digest", record)
        self.assertNotIn("migration_receipt_digest", record)

    def test_final_receipt_validator_rejects_shape_binding_and_digest_drift(
        self,
    ) -> None:
        source_mapping, staged_config, activating_control, staged_receipt = (
            self.staged_chain()
        )
        result = receipt.build_migration_final_receipt_candidate(
            source_mapping=source_mapping,
            staged_config=staged_config,
            activating_control=activating_control,
            staged_receipt=staged_receipt,
            published_at="2026-10-03T09:00:00Z",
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
            ("snapshot", lambda record: record.__setitem__("source_snapshot_digest", "0" * 64)),
            ("snapshot locator", lambda record: record.__setitem__("source_snapshot_locator", "migration/other.json")),
            ("target", lambda record: record.__setitem__("target_config_digest", "0" * 64)),
            ("target locator", lambda record: record.__setitem__("target_config_locator", "other.json")),
            ("protocol", lambda record: record.__setitem__("target_protocol_version", 1)),
            ("control", lambda record: record.__setitem__("staged_control_digest", "0" * 64)),
            ("matrix", lambda record: record.__setitem__("legacy_writer_matrix_digest", "0" * 64)),
            ("manifest", lambda record: record.__setitem__("legacy_binary_manifest_digest", "0" * 64)),
            ("staged", lambda record: record.__setitem__("staged_receipt_digest", "0" * 64)),
            ("receipt", lambda record: record.__setitem__("receipt_digest", "0" * 64)),
            ("published", lambda record: record.__setitem__("published_at", "yesterday")),
        ]
        for label, mutate in mutations:
            with self.subTest(label=label):
                record = deepcopy(result.final_receipt_record)
                mutate(record)
                with self.assertRaises(ContinuationCanonicalJsonError):
                    receipt.validate_migration_final_receipt_record(
                        record,
                        source_mapping=source_mapping,
                        staged_config=staged_config,
                        activating_control=activating_control,
                        staged_receipt=staged_receipt,
                    )

    def test_final_receipt_digest_excludes_timestamp_and_self_only(self) -> None:
        first = self.build(published_at="2026-10-03T09:00:00Z")
        second = self.build(published_at="2026-10-03T09:00:01Z")

        self.assertEqual(first.receipt_digest, second.receipt_digest)
        self.assertEqual(
            first.final_receipt_projection_bytes,
            second.final_receipt_projection_bytes,
        )
        self.assertNotEqual(
            first.final_receipt_record_bytes,
            second.final_receipt_record_bytes,
        )

        self_digest_only = deepcopy(first.final_receipt_record)
        self_digest_only["receipt_digest"] = "f" * 64
        self.assertEqual(
            first.receipt_digest,
            receipt.migration_final_receipt_digest(self_digest_only),
        )
        published_only = deepcopy(first.final_receipt_record)
        published_only["published_at"] = "2026-10-03T09:00:02Z"
        self.assertEqual(
            first.receipt_digest,
            receipt.migration_final_receipt_digest(published_only),
        )
        changed_staged = deepcopy(first.final_receipt_record)
        changed_staged["staged_receipt_digest"] = "6" * 64
        self.assertNotEqual(
            first.receipt_digest,
            receipt.migration_final_receipt_digest(changed_staged),
        )
        missing = deepcopy(first.final_receipt_record)
        missing.pop("legacy_binary_manifest_digest")
        with self.assertRaises(ContinuationCanonicalJsonError):
            receipt.migration_final_receipt_digest(missing)

    def test_final_receipt_revalidates_nested_staged_inputs(self) -> None:
        source_mapping, staged_config, activating_control, staged_receipt = (
            self.staged_chain()
        )
        staged_receipt.staged_receipt_record["published_at"] = (
            "2026-10-03T09:00:01Z"
        )
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "internally inconsistent",
        ):
            receipt.build_migration_final_receipt_candidate(
                source_mapping=source_mapping,
                staged_config=staged_config,
                activating_control=activating_control,
                staged_receipt=staged_receipt,
                published_at="2026-10-03T09:00:00Z",
            )

        source_mapping, staged_config, activating_control, staged_receipt = (
            self.staged_chain()
        )
        object.__setattr__(staged_receipt, "durable_publication_proven", True)
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "internally inconsistent",
        ):
            receipt.build_migration_final_receipt_candidate(
                source_mapping=source_mapping,
                staged_config=staged_config,
                activating_control=activating_control,
                staged_receipt=staged_receipt,
                published_at="2026-10-03T09:00:00Z",
            )

    def test_final_receipt_inputs_are_unchanged_and_authority_is_closed(self) -> None:
        source_mapping, staged_config, activating_control, staged_receipt = (
            self.staged_chain()
        )
        before = (
            deepcopy(source_mapping),
            deepcopy(staged_config),
            deepcopy(activating_control),
            deepcopy(staged_receipt),
        )
        result = receipt.build_migration_final_receipt_candidate(
            source_mapping=source_mapping,
            staged_config=staged_config,
            activating_control=activating_control,
            staged_receipt=staged_receipt,
            published_at="2026-10-03T09:00:00Z",
        )

        self.assertEqual(before[0], source_mapping)
        self.assertEqual(before[1], staged_config)
        self.assertEqual(before[2], activating_control)
        self.assertEqual(before[3], staged_receipt)
        self.assertFalse(result.legacy_writer_matrix_verified)
        self.assertFalse(result.legacy_binary_manifest_verified)
        self.assertFalse(result.legacy_evidence_completeness_proven)
        self.assertFalse(result.durable_publication_proven)
        self.assertFalse(result.final_receipt_publication_authority_granted)
        self.assertFalse(result.migration_enable_authority_granted)
        self.assertEqual(0, result.business_write_count)
        self.assertFalse(result.write_authority_granted)
        with self.assertRaises(FrozenInstanceError):
            result.migration_id = "other"  # type: ignore[misc]
        with self.assertRaises(ValueError):
            replace(result, migration_enable_authority_granted=True)

    def test_module_is_pure_dependency_bounded_and_under_size_limit(self) -> None:
        path = ROOT / "ai_context_framework" / "continuation_migration_receipt.py"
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
                "published_at",
            ),
            tuple(
                signature(
                    receipt.build_migration_final_receipt_candidate
                ).parameters
            ),
        )


if __name__ == "__main__":
    unittest.main()
