from __future__ import annotations

import ast
import json
import unittest
from copy import deepcopy
from dataclasses import FrozenInstanceError, replace
from inspect import signature
from pathlib import Path

from ai_context_framework import continuation_migration as migration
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


class ContinuationMigrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.golden = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))

    def source(self) -> dict[str, object]:
        return deepcopy(
            self.golden["source_control_digest"]["payload"]["source_control"]
        )

    def build(
        self,
        source: dict[str, object] | None = None,
    ) -> migration.MigrationSourceSnapshotMapping:
        return migration.build_migration_source_snapshot_mapping(
            migration_id="m-1",
            task_instance_id="t-1",
            source_control=self.source() if source is None else source,
        )

    def staged_config(
        self,
        source_mapping: migration.MigrationSourceSnapshotMapping | None = None,
    ) -> migration.MigrationStagedConfig:
        return migration.build_migration_staged_config(
            source_mapping=self.build() if source_mapping is None else source_mapping,
        )

    def activating_control(
        self,
        source_mapping: migration.MigrationSourceSnapshotMapping | None = None,
        staged_config: migration.MigrationStagedConfig | None = None,
        *,
        updated_at: str = "2026-10-04T10:00:00Z",
    ) -> migration.MigrationActivatingControl:
        mapping = self.build() if source_mapping is None else source_mapping
        config = self.staged_config(mapping) if staged_config is None else staged_config
        return migration.build_migration_activating_control(
            source_mapping=mapping,
            staged_config=config,
            updated_at=updated_at,
        )

    def staged_receipt_candidate(
        self,
        source_mapping: migration.MigrationSourceSnapshotMapping | None = None,
        staged_config: migration.MigrationStagedConfig | None = None,
        activating_control: migration.MigrationActivatingControl | None = None,
        *,
        legacy_writer_matrix_digest: str = "4" * 64,
        legacy_binary_manifest_digest: str = "5" * 64,
        published_at: str = "2026-10-03T09:00:00Z",
    ) -> migration.MigrationStagedReceiptCandidate:
        mapping = self.build() if source_mapping is None else source_mapping
        config = self.staged_config(mapping) if staged_config is None else staged_config
        control = (
            self.activating_control(mapping, config)
            if activating_control is None
            else activating_control
        )
        return migration.build_migration_staged_receipt_candidate(
            source_mapping=mapping,
            staged_config=config,
            activating_control=control,
            legacy_writer_matrix_digest=legacy_writer_matrix_digest,
            legacy_binary_manifest_digest=legacy_binary_manifest_digest,
            published_at=published_at,
        )

    def test_golden_source_snapshot_mapping_and_config_digests(self) -> None:
        result = self.build()

        self.assertEqual(
            self.golden["source_control_digest"]["sha256"],
            result.source_control_digest,
        )
        self.assertEqual(
            self.golden["source_control_digest"]["canonical_utf8"].encode(),
            result.source_control_projection_bytes,
        )
        self.assertEqual(
            self.golden["source_snapshot_digest"]["sha256"],
            result.source_snapshot_digest,
        )
        self.assertEqual(
            self.golden["source_snapshot_digest"]["canonical_utf8"].encode(),
            result.source_snapshot_projection_bytes,
        )
        self.assertEqual(
            self.golden["mapping_digest"]["sha256"],
            result.mapping_digest,
        )
        self.assertEqual(
            self.golden["mapping_digest"]["canonical_utf8"].encode(),
            result.mapping_descriptor_bytes,
        )
        self.assertEqual(
            self.golden["source_config_projection_digest"]["sha256"],
            result.source_config_projection_digest,
        )
        self.assertEqual(
            self.golden["source_config_projection_digest"][
                "canonical_utf8"
            ].encode(),
            result.effective_config_projection_bytes,
        )
        self.assertEqual(
            self.golden["target_config_digest"]["sha256"],
            result.target_config_digest,
        )
        self.assertEqual(
            self.golden["target_config_digest"]["canonical_utf8"].encode(),
            result.target_config_projection_bytes,
        )
        self.assertEqual(7, result.preserved_generation)
        self.assertEqual(
            result.source_snapshot_record,
            migration.validate_migration_source_snapshot(
                result.source_snapshot_record
            ),
        )
        self.assertEqual(
            canonical_json_bytes(result.source_snapshot_record),
            result.source_snapshot_record_bytes,
        )

    def test_public_digest_helpers_match_the_golden_chain(self) -> None:
        result = self.build()

        self.assertEqual(
            result.source_control_digest,
            migration.migration_source_control_digest(result.source_control),
        )
        self.assertEqual(
            result.source_snapshot_digest,
            migration.migration_source_snapshot_digest(
                result.source_snapshot_record
            ),
        )
        self.assertEqual(
            result.mapping_digest,
            migration.migration_mapping_digest(result.mapping_descriptor),
        )
        self.assertEqual(
            result.source_config_projection_digest,
            migration.migration_source_config_projection_digest(
                result.effective_config_projection
            ),
        )
        self.assertEqual(
            result.target_config_digest,
            migration.migration_target_config_digest(
                result.target_config_projection
            ),
        )
        self.assertEqual(
            result.source_config_projection_digest,
            result.target_config_digest,
        )

    def test_missing_optional_fields_preserve_raw_shape_and_apply_defaults(self) -> None:
        source = self.source()
        for field in (
            "work_selection_mode",
            "timing_profile",
            "heartbeat_interval_minutes",
            "stale_after_minutes",
            "generation",
        ):
            source.pop(field)
        source.update(
            {
                "interval_minutes": 60,
                "lease_ttl_minutes": 120,
                "renew_interval_minutes": 30,
            }
        )

        result = self.build(source)

        for field in migration.MIGRATION_SOURCE_CONTROL_OPTIONAL_FIELDS:
            self.assertNotIn(field, result.source_control)
            self.assertNotIn(
                field,
                result.source_snapshot_record["source_control"],
            )
        self.assertEqual("mission_wide", result.effective_config_projection["work_selection_mode"])
        self.assertEqual(10, result.effective_config_projection["heartbeat_interval_minutes"])
        self.assertEqual(30, result.effective_config_projection["stale_after_minutes"])
        self.assertEqual("standard", result.effective_config_projection["timing_profile"])
        self.assertEqual(0, result.preserved_generation)

    def test_long_running_timing_is_inferred_only_for_blank_profile(self) -> None:
        source = self.source()
        source.update(
            {
                "interval_minutes": 60,
                "lease_ttl_minutes": 180,
                "renew_interval_minutes": 45,
                "heartbeat_interval_minutes": 10,
                "stale_after_minutes": 25,
                "timing_profile": "\u3000\x1c",
            }
        )

        result = self.build(source)

        self.assertEqual("\u3000\x1c", result.source_control["timing_profile"])
        self.assertEqual(
            "long-running",
            result.effective_config_projection["timing_profile"],
        )

    def test_raw_timing_profile_variants_are_preserved_and_normalized(self) -> None:
        blank_values = (None, False, 0, "", " \u3000", [], {})
        for raw in blank_values:
            with self.subTest(raw=raw):
                source = self.source()
                source.update(migration.MIGRATION_STANDARD_TIMING)
                source["timing_profile"] = deepcopy(raw)
                result = self.build(source)
                self.assertEqual(raw, result.source_control["timing_profile"])
                self.assertEqual(
                    "standard",
                    result.effective_config_projection["timing_profile"],
                )

        source = self.source()
        source["timing_profile"] = "\x1c standard \u3000"
        result = self.build(source)
        self.assertEqual("\x1c standard \u3000", result.source_control["timing_profile"])
        self.assertEqual("standard", result.effective_config_projection["timing_profile"])

        source = self.source()
        source["timing_profile"] = "legacy"
        result = self.build(source)
        self.assertEqual("legacy", result.source_control["timing_profile"])
        self.assertEqual("legacy", result.effective_config_projection["timing_profile"])

    def test_unknown_or_truthy_non_string_timing_profile_is_rejected(self) -> None:
        for raw in ("unknown", True, 1, 2, ["standard"], {"value": "standard"}, 0.0):
            with self.subTest(raw=raw):
                source = self.source()
                source["timing_profile"] = raw
                with self.assertRaises(ContinuationCanonicalJsonError):
                    self.build(source)

    def test_generation_mapping_preserves_present_value_and_rejects_bad_types(self) -> None:
        source = self.source()
        source["generation"] = 41
        self.assertEqual(41, self.build(source).preserved_generation)

        for value in (-1, True, False, 1.0, "1"):
            with self.subTest(value=value):
                source = self.source()
                source["generation"] = value
                with self.assertRaisesRegex(
                    ContinuationCanonicalJsonError,
                    "generation",
                ):
                    self.build(source)

    def test_source_control_shape_and_scalar_types_fail_closed(self) -> None:
        mutations: list[tuple[str, object]] = [
            ("missing required", lambda source: source.pop("task_id")),
            ("extra field", lambda source: source.__setitem__("extra", 1)),
            ("wrong schema", lambda source: source.__setitem__("schema_version", "v2")),
            ("unsafe task", lambda source: source.__setitem__("task_id", "bad/task")),
            ("empty title", lambda source: source.__setitem__("title", "")),
            ("bad head", lambda source: source.__setitem__("bootstrap_head", "ABC")),
            ("unsafe workstream", lambda source: source.__setitem__("workstream_id", "bad/path")),
            ("bad mode", lambda source: source.__setitem__("work_selection_mode", "free")),
            ("bool interval", lambda source: source.__setitem__("interval_minutes", True)),
            ("ttl too large", lambda source: source.__setitem__("lease_ttl_minutes", 1441)),
            ("bad policy", lambda source: source.__setitem__("history_policy", "remote_first")),
            ("bad time", lambda source: source.__setitem__("updated_at", "yesterday")),
        ]
        for label, mutate in mutations:
            with self.subTest(label=label):
                source = self.source()
                mutate(source)
                with self.assertRaises(ContinuationCanonicalJsonError):
                    self.build(source)

    def test_source_snapshot_validator_rejects_identity_locator_and_digest_drift(self) -> None:
        result = self.build()
        mutations: list[tuple[str, object]] = [
            ("extra", lambda record: record.__setitem__("extra", 1)),
            ("schema", lambda record: record.__setitem__("schema_version", "wrong")),
            ("locator", lambda record: record.__setitem__("source_snapshot_locator", "migration/other.json")),
            ("source digest", lambda record: record.__setitem__("source_control_digest", "0" * 64)),
            ("snapshot digest", lambda record: record.__setitem__("source_snapshot_digest", "0" * 64)),
            (
                "nested raw drift",
                lambda record: record["source_control"].__setitem__("title", "changed"),
            ),
        ]
        for label, mutate in mutations:
            with self.subTest(label=label):
                record = deepcopy(result.source_snapshot_record)
                mutate(record)
                with self.assertRaises(ContinuationCanonicalJsonError):
                    migration.validate_migration_source_snapshot(record)

    def test_mapping_descriptor_is_exact_versioned_and_detached(self) -> None:
        first = migration.migration_mapping_descriptor()
        second = migration.migration_mapping_descriptor()
        self.assertEqual(first, second)
        first["target_constants"]["revision"] = 2
        self.assertEqual(1, second["target_constants"]["revision"])
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "mapping version 1",
        ):
            migration.validate_migration_mapping_descriptor(first)

        missing = migration.migration_mapping_descriptor()
        missing.pop("bound_fields")
        with self.assertRaises(ContinuationCanonicalJsonError):
            migration.validate_migration_mapping_descriptor(missing)

    def test_projection_validator_and_digests_reject_semantic_drift(self) -> None:
        result = self.build()
        projection = deepcopy(result.effective_config_projection)
        projection["renew_interval_minutes"] = 31
        checked = migration.validate_migration_config_projection(projection)
        self.assertEqual(projection, checked)
        self.assertNotEqual(
            result.source_config_projection_digest,
            migration.migration_source_config_projection_digest(projection),
        )

        projection["timing_profile"] = "unknown"
        with self.assertRaises(ContinuationCanonicalJsonError):
            migration.validate_migration_config_projection(projection)

    def test_builder_does_not_mutate_inputs_and_authority_fields_are_frozen(self) -> None:
        source = self.source()
        before = deepcopy(source)
        result = self.build(source)

        self.assertEqual(before, source)
        self.assertFalse(result.identity_derivation_proven)
        self.assertFalse(result.durable_publication_proven)
        self.assertFalse(result.legacy_writer_gate_proven)
        self.assertFalse(result.migration_activation_authority_granted)
        self.assertEqual(0, result.business_write_count)
        self.assertFalse(result.write_authority_granted)
        with self.assertRaises(FrozenInstanceError):
            result.migration_id = "other"  # type: ignore[misc]
        with self.assertRaises(ValueError):
            replace(result, write_authority_granted=True)

    def test_builder_identity_is_caller_supplied_and_strict(self) -> None:
        with self.assertRaisesRegex(ContinuationCanonicalJsonError, "migration_id"):
            migration.build_migration_source_snapshot_mapping(
                migration_id="bad/path",
                task_instance_id="t-1",
                source_control=self.source(),
            )

    def test_staged_config_matches_golden_record_digest_and_bytes(self) -> None:
        source_mapping = self.build()
        result = self.staged_config(source_mapping)
        golden = self.golden["config_record_digest"]
        expected_record = deepcopy(golden["payload"])
        expected_record["record_digest"] = golden["sha256"]

        self.assertEqual(expected_record, result.config_record)
        self.assertEqual(golden["sha256"], result.config_record_digest)
        self.assertEqual(
            golden["canonical_utf8"].encode(),
            result.config_record_projection_bytes,
        )
        self.assertEqual(
            canonical_json_bytes(expected_record),
            result.config_record_bytes,
        )
        self.assertEqual(7, result.preserved_generation)
        self.assertEqual(
            expected_record,
            migration.validate_migration_staged_config_record(
                expected_record,
                source_mapping=source_mapping,
            ),
        )

    def test_staged_config_cross_binds_every_source_and_mapping_identity(self) -> None:
        source_mapping = self.build()
        result = self.staged_config(source_mapping)
        record = result.config_record

        self.assertEqual(source_mapping.migration_id, record["migration_id"])
        self.assertEqual(source_mapping.task_instance_id, record["task_instance_id"])
        self.assertEqual(
            source_mapping.source_snapshot_digest,
            record["source_snapshot_digest"],
        )
        self.assertEqual(
            source_mapping.source_control_digest,
            record["source_control_digest"],
        )
        self.assertEqual(
            source_mapping.source_config_projection_digest,
            record["source_config_projection_digest"],
        )
        self.assertEqual(source_mapping.mapping_digest, record["mapping_digest"])
        self.assertEqual(
            source_mapping.target_config_digest,
            record["target_config_digest"],
        )
        self.assertEqual(
            source_mapping.target_config_projection,
            {field: record[field] for field in migration.MIGRATION_CONFIG_FIELDS},
        )
        self.assertEqual("staged", record["config_state"])
        self.assertEqual(1, record["revision"])
        self.assertEqual("config-v2.json", record["config_locator"])

    def test_staged_config_validator_rejects_shape_binding_and_digest_drift(self) -> None:
        source_mapping = self.build()
        result = self.staged_config(source_mapping)
        mutations: list[tuple[str, object]] = [
            ("extra", lambda record: record.__setitem__("extra", 1)),
            ("schema", lambda record: record.__setitem__("schema_version", "wrong")),
            ("migration", lambda record: record.__setitem__("migration_id", "other")),
            ("task", lambda record: record.__setitem__("task_instance_id", "other")),
            ("snapshot", lambda record: record.__setitem__("source_snapshot_digest", "0" * 64)),
            ("snapshot locator", lambda record: record.__setitem__("source_snapshot_locator", "migration/other.json")),
            ("source", lambda record: record.__setitem__("source_control_digest", "0" * 64)),
            ("source config", lambda record: record.__setitem__("source_config_projection_digest", "0" * 64)),
            ("mapping version", lambda record: record.__setitem__("mapping_version", 2)),
            ("mapping", lambda record: record.__setitem__("mapping_digest", "0" * 64)),
            ("state", lambda record: record.__setitem__("config_state", "enabled")),
            ("revision", lambda record: record.__setitem__("revision", 2)),
            ("locator", lambda record: record.__setitem__("config_locator", "other.json")),
            ("target", lambda record: record.__setitem__("target_config_digest", "0" * 64)),
            ("content", lambda record: record.__setitem__("title", "changed")),
            ("record", lambda record: record.__setitem__("record_digest", "0" * 64)),
        ]
        for label, mutate in mutations:
            with self.subTest(label=label):
                record = deepcopy(result.config_record)
                mutate(record)
                with self.assertRaises(ContinuationCanonicalJsonError):
                    migration.validate_migration_staged_config_record(
                        record,
                        source_mapping=source_mapping,
                    )

    def test_staged_config_revalidates_nested_mapping_and_authority_fields(self) -> None:
        source_mapping = self.build()
        source_mapping.target_config_projection["title"] = "changed"
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "internally inconsistent",
        ):
            self.staged_config(source_mapping)

        source_mapping = self.build()
        object.__setattr__(source_mapping, "write_authority_granted", True)
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "internally inconsistent",
        ):
            self.staged_config(source_mapping)

    def test_config_record_digest_projection_and_zero_authority_result(self) -> None:
        source_mapping = self.build()
        before = deepcopy(source_mapping)
        result = self.staged_config(source_mapping)
        self.assertEqual(before, source_mapping)
        self.assertEqual(
            result.config_record_digest,
            migration.migration_config_record_digest(result.config_record),
        )
        self_digest_only = deepcopy(result.config_record)
        self_digest_only["record_digest"] = "f" * 64
        self.assertEqual(
            result.config_record_digest,
            migration.migration_config_record_digest(self_digest_only),
        )
        changed_revision = deepcopy(result.config_record)
        changed_revision["revision"] = 2
        self.assertNotEqual(
            result.config_record_digest,
            migration.migration_config_record_digest(changed_revision),
        )
        missing = deepcopy(result.config_record)
        missing.pop("mapping_digest")
        with self.assertRaises(ContinuationCanonicalJsonError):
            migration.migration_config_record_digest(missing)

        self.assertFalse(result.identity_derivation_proven)
        self.assertFalse(result.durable_publication_proven)
        self.assertFalse(result.legacy_writer_gate_proven)
        self.assertFalse(result.migration_activation_authority_granted)
        self.assertEqual(0, result.business_write_count)
        self.assertFalse(result.write_authority_granted)
        with self.assertRaises(FrozenInstanceError):
            result.migration_id = "other"  # type: ignore[misc]
        with self.assertRaises(ValueError):
            replace(result, durable_publication_proven=True)
        with self.assertRaisesRegex(ContinuationCanonicalJsonError, "task_instance_id"):
            migration.build_migration_source_snapshot_mapping(
                migration_id="m-1",
                task_instance_id="bad/path",
                source_control=self.source(),
            )

    def test_activating_control_matches_golden_digests_and_bytes(self) -> None:
        source_mapping = self.build()
        staged_config = self.staged_config(source_mapping)
        result = self.activating_control(source_mapping, staged_config)
        staged_golden = self.golden["staged_control_digest"]
        record_golden = self.golden["control_record_digest"]
        expected_record = deepcopy(record_golden["payload"])
        expected_record["record_digest"] = record_golden["sha256"]
        expected_record["updated_at"] = "2026-10-04T10:00:00Z"

        self.assertEqual(staged_golden["sha256"], result.staged_control_digest)
        self.assertEqual(
            staged_golden["canonical_utf8"].encode(),
            result.staged_control_projection_bytes,
        )
        self.assertEqual(record_golden["sha256"], result.control_record_digest)
        self.assertEqual(
            record_golden["canonical_utf8"].encode(),
            result.control_record_projection_bytes,
        )
        self.assertEqual(expected_record, result.control_record)
        self.assertEqual(canonical_json_bytes(expected_record), result.control_record_bytes)
        self.assertEqual(
            expected_record,
            migration.validate_migration_activating_control_record(
                expected_record,
                source_mapping=source_mapping,
                staged_config=staged_config,
            ),
        )

    def test_activating_control_cross_binds_mapping_and_staged_config(self) -> None:
        source_mapping = self.build()
        staged_config = self.staged_config(source_mapping)
        result = self.activating_control(source_mapping, staged_config)
        record = result.control_record

        self.assertEqual(source_mapping.migration_id, record["migration_id"])
        self.assertEqual(source_mapping.task_instance_id, record["task_instance_id"])
        self.assertEqual(
            source_mapping.preserved_generation,
            record["preserved_generation"],
        )
        self.assertEqual(
            source_mapping.source_snapshot_digest,
            record["source_snapshot_digest"],
        )
        self.assertEqual(
            staged_config.target_config_digest,
            record["target_config_digest"],
        )
        self.assertEqual("activating", record["migration_state"])
        self.assertEqual(1, record["revision"])
        self.assertIsNone(record["migration_receipt_digest"])
        self.assertEqual(
            result.staged_control_digest,
            migration.migration_staged_control_digest(record),
        )
        self.assertEqual(
            result.control_record_digest,
            migration.migration_control_record_digest(record),
        )

    def test_activating_control_validator_rejects_shape_and_binding_drift(self) -> None:
        source_mapping = self.build()
        staged_config = self.staged_config(source_mapping)
        result = self.activating_control(source_mapping, staged_config)
        mutations: list[tuple[str, object]] = [
            ("extra", lambda record: record.__setitem__("extra", 1)),
            ("schema", lambda record: record.__setitem__("schema_version", "wrong")),
            ("protocol", lambda record: record.__setitem__("protocol_version", 1)),
            ("task", lambda record: record.__setitem__("task_instance_id", "other")),
            ("state", lambda record: record.__setitem__("migration_state", "enabled")),
            ("migration", lambda record: record.__setitem__("migration_id", "other")),
            ("generation", lambda record: record.__setitem__("preserved_generation", -1)),
            ("snapshot", lambda record: record.__setitem__("source_snapshot_digest", "0" * 64)),
            ("snapshot locator", lambda record: record.__setitem__("source_snapshot_locator", "migration/other.json")),
            ("target", lambda record: record.__setitem__("target_config_digest", "0" * 64)),
            ("target locator", lambda record: record.__setitem__("target_config_locator", "other.json")),
            ("receipt", lambda record: record.__setitem__("migration_receipt_digest", "0" * 64)),
            ("revision", lambda record: record.__setitem__("revision", 2)),
            ("record", lambda record: record.__setitem__("record_digest", "0" * 64)),
            ("updated", lambda record: record.__setitem__("updated_at", "yesterday")),
        ]
        for label, mutate in mutations:
            with self.subTest(label=label):
                record = deepcopy(result.control_record)
                mutate(record)
                with self.assertRaises(ContinuationCanonicalJsonError):
                    migration.validate_migration_activating_control_record(
                        record,
                        source_mapping=source_mapping,
                        staged_config=staged_config,
                    )

    def test_activating_control_revalidates_nested_staged_inputs(self) -> None:
        source_mapping = self.build()
        staged_config = self.staged_config(source_mapping)
        staged_config.config_record["title"] = "changed"
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "internally inconsistent",
        ):
            self.activating_control(source_mapping, staged_config)

        source_mapping = self.build()
        staged_config = self.staged_config(source_mapping)
        object.__setattr__(staged_config, "durable_publication_proven", True)
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "internally inconsistent",
        ):
            self.activating_control(source_mapping, staged_config)

    def test_control_digest_projection_excludes_only_mutable_metadata(self) -> None:
        first = self.activating_control(updated_at="2026-10-04T10:00:00Z")
        second = self.activating_control(updated_at="2026-10-04T10:00:01Z")

        self.assertEqual(first.staged_control_digest, second.staged_control_digest)
        self.assertEqual(first.control_record_digest, second.control_record_digest)
        self.assertEqual(
            first.control_record_projection_bytes,
            second.control_record_projection_bytes,
        )
        self.assertNotEqual(first.control_record_bytes, second.control_record_bytes)

        mutable_metadata = deepcopy(first.control_record)
        mutable_metadata["migration_state"] = "needs_review"
        mutable_metadata["migration_receipt_digest"] = "f" * 64
        mutable_metadata["revision"] = 99
        mutable_metadata["record_digest"] = "e" * 64
        mutable_metadata["updated_at"] = "2026-10-04T10:00:02Z"
        self.assertEqual(
            first.staged_control_digest,
            migration.migration_staged_control_digest(mutable_metadata),
        )
        self.assertNotEqual(
            first.control_record_digest,
            migration.migration_control_record_digest(mutable_metadata),
        )

        changed_identity = deepcopy(first.control_record)
        changed_identity["preserved_generation"] = 8
        self.assertNotEqual(
            first.staged_control_digest,
            migration.migration_staged_control_digest(changed_identity),
        )
        missing = deepcopy(first.control_record)
        missing.pop("target_config_digest")
        with self.assertRaises(ContinuationCanonicalJsonError):
            migration.migration_staged_control_digest(missing)

    def test_activating_control_zero_authority_and_facade_digest_compatibility(self) -> None:
        from ai_context_framework import continuation_transaction as transaction

        source_mapping = self.build()
        staged_config = self.staged_config(source_mapping)
        before_mapping = deepcopy(source_mapping)
        before_config = deepcopy(staged_config)
        result = self.activating_control(source_mapping, staged_config)

        self.assertEqual(before_mapping, source_mapping)
        self.assertEqual(before_config, staged_config)
        self.assertFalse(result.identity_derivation_proven)
        self.assertFalse(result.durable_publication_proven)
        self.assertFalse(result.legacy_writer_gate_proven)
        self.assertFalse(result.migration_activation_authority_granted)
        self.assertEqual(0, result.business_write_count)
        self.assertFalse(result.write_authority_granted)
        with self.assertRaises(FrozenInstanceError):
            result.migration_id = "other"  # type: ignore[misc]
        with self.assertRaises(ValueError):
            replace(result, migration_activation_authority_granted=True)

        self.assertEqual(
            migration.MIGRATION_CONTROL_RECORD_DOMAIN,
            transaction.CONTROL_V2_RECORD_DOMAIN,
        )
        self.assertEqual(
            migration.MIGRATION_CONTROL_RECORD_FIELDS,
            transaction.CONTROL_V2_RECORD_FIELDS,
        )
        self.assertEqual(
            result.control_record_digest,
            transaction.control_v2_record_digest(result.control_record),
        )

    def test_staged_receipt_candidate_matches_golden_digest_and_bytes(self) -> None:
        source_mapping = self.build()
        staged_config = self.staged_config(source_mapping)
        activating_control = self.activating_control(source_mapping, staged_config)
        result = self.staged_receipt_candidate(
            source_mapping,
            staged_config,
            activating_control,
        )
        golden = self.golden["staged_receipt_digest"]
        expected_record = deepcopy(golden["payload"])
        expected_record["staged_receipt_digest"] = golden["sha256"]
        expected_record["published_at"] = "2026-10-03T09:00:00Z"

        self.assertEqual(golden["sha256"], result.staged_receipt_digest)
        self.assertEqual(
            golden["canonical_utf8"].encode(),
            result.staged_receipt_projection_bytes,
        )
        self.assertEqual(expected_record, result.staged_receipt_record)
        self.assertEqual(
            canonical_json_bytes(expected_record),
            result.staged_receipt_record_bytes,
        )
        self.assertEqual(
            expected_record,
            migration.validate_migration_staged_receipt_record(
                expected_record,
                source_mapping=source_mapping,
                staged_config=staged_config,
                activating_control=activating_control,
            ),
        )

    def test_staged_receipt_candidate_cross_binds_the_staged_chain(self) -> None:
        source_mapping = self.build()
        staged_config = self.staged_config(source_mapping)
        activating_control = self.activating_control(source_mapping, staged_config)
        result = self.staged_receipt_candidate(
            source_mapping,
            staged_config,
            activating_control,
        )
        record = result.staged_receipt_record

        self.assertEqual(source_mapping.migration_id, record["migration_id"])
        self.assertEqual(source_mapping.task_instance_id, record["task_instance_id"])
        self.assertEqual(
            source_mapping.source_control_digest,
            record["source_control_digest"],
        )
        self.assertEqual(
            source_mapping.source_config_projection_digest,
            record["source_config_projection_digest"],
        )
        self.assertEqual(source_mapping.mapping_digest, record["mapping_digest"])
        self.assertEqual(
            source_mapping.source_snapshot_digest,
            record["source_snapshot_digest"],
        )
        self.assertEqual(
            staged_config.target_config_digest,
            record["target_config_digest"],
        )
        self.assertEqual(
            activating_control.staged_control_digest,
            record["staged_control_digest"],
        )
        self.assertEqual("4" * 64, record["legacy_writer_matrix_digest"])
        self.assertEqual("5" * 64, record["legacy_binary_manifest_digest"])
        self.assertEqual(
            result.staged_receipt_digest,
            migration.migration_staged_receipt_digest(record),
        )

    def test_staged_receipt_validator_rejects_shape_binding_and_digest_drift(self) -> None:
        source_mapping = self.build()
        staged_config = self.staged_config(source_mapping)
        activating_control = self.activating_control(source_mapping, staged_config)
        result = self.staged_receipt_candidate(
            source_mapping,
            staged_config,
            activating_control,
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
            ("receipt", lambda record: record.__setitem__("staged_receipt_digest", "0" * 64)),
            ("published", lambda record: record.__setitem__("published_at", "yesterday")),
        ]
        for label, mutate in mutations:
            with self.subTest(label=label):
                record = deepcopy(result.staged_receipt_record)
                mutate(record)
                with self.assertRaises(ContinuationCanonicalJsonError):
                    migration.validate_migration_staged_receipt_record(
                        record,
                        source_mapping=source_mapping,
                        staged_config=staged_config,
                        activating_control=activating_control,
                    )

    def test_staged_receipt_digest_excludes_timestamp_and_self_only(self) -> None:
        first = self.staged_receipt_candidate(
            published_at="2026-10-03T09:00:00Z",
        )
        second = self.staged_receipt_candidate(
            published_at="2026-10-03T09:00:01Z",
        )
        self.assertEqual(first.staged_receipt_digest, second.staged_receipt_digest)
        self.assertEqual(
            first.staged_receipt_projection_bytes,
            second.staged_receipt_projection_bytes,
        )
        self.assertNotEqual(
            first.staged_receipt_record_bytes,
            second.staged_receipt_record_bytes,
        )

        self_digest_only = deepcopy(first.staged_receipt_record)
        self_digest_only["staged_receipt_digest"] = "f" * 64
        self.assertEqual(
            first.staged_receipt_digest,
            migration.migration_staged_receipt_digest(self_digest_only),
        )
        published_only = deepcopy(first.staged_receipt_record)
        published_only["published_at"] = "2026-10-03T09:00:02Z"
        self.assertEqual(
            first.staged_receipt_digest,
            migration.migration_staged_receipt_digest(published_only),
        )
        changed_matrix = deepcopy(first.staged_receipt_record)
        changed_matrix["legacy_writer_matrix_digest"] = "6" * 64
        self.assertNotEqual(
            first.staged_receipt_digest,
            migration.migration_staged_receipt_digest(changed_matrix),
        )
        missing = deepcopy(first.staged_receipt_record)
        missing.pop("legacy_binary_manifest_digest")
        with self.assertRaises(ContinuationCanonicalJsonError):
            migration.migration_staged_receipt_digest(missing)

    def test_staged_receipt_revalidates_inputs_and_never_grants_authority(self) -> None:
        source_mapping = self.build()
        staged_config = self.staged_config(source_mapping)
        activating_control = self.activating_control(source_mapping, staged_config)
        before_mapping = deepcopy(source_mapping)
        before_config = deepcopy(staged_config)
        before_control = deepcopy(activating_control)
        result = self.staged_receipt_candidate(
            source_mapping,
            staged_config,
            activating_control,
        )

        self.assertEqual(before_mapping, source_mapping)
        self.assertEqual(before_config, staged_config)
        self.assertEqual(before_control, activating_control)
        self.assertFalse(result.legacy_writer_matrix_verified)
        self.assertFalse(result.legacy_binary_manifest_verified)
        self.assertFalse(result.legacy_evidence_completeness_proven)
        self.assertFalse(result.durable_publication_proven)
        self.assertFalse(result.migration_prepare_authority_granted)
        self.assertEqual(0, result.business_write_count)
        self.assertFalse(result.write_authority_granted)
        with self.assertRaises(FrozenInstanceError):
            result.migration_id = "other"  # type: ignore[misc]
        with self.assertRaises(ValueError):
            replace(result, legacy_writer_matrix_verified=True)

        activating_control.control_record["revision"] = 2
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "internally inconsistent",
        ):
            self.staged_receipt_candidate(
                source_mapping,
                staged_config,
                activating_control,
            )

        source_mapping = self.build()
        staged_config = self.staged_config(source_mapping)
        activating_control = self.activating_control(source_mapping, staged_config)
        with self.assertRaisesRegex(ContinuationCanonicalJsonError, "digest"):
            self.staged_receipt_candidate(
                source_mapping,
                staged_config,
                activating_control,
                legacy_writer_matrix_digest="not-a-digest",
            )

    def test_module_is_pure_dependency_bounded_and_under_size_limit(self) -> None:
        path = ROOT / "ai_context_framework" / "continuation_migration.py"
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
            ("migration_id", "task_instance_id", "source_control"),
            tuple(signature(migration.build_migration_source_snapshot_mapping).parameters),
        )
        self.assertEqual(
            ("source_mapping",),
            tuple(signature(migration.build_migration_staged_config).parameters),
        )
        self.assertEqual(
            ("source_mapping", "staged_config", "updated_at"),
            tuple(signature(migration.build_migration_activating_control).parameters),
        )
        self.assertEqual(
            (
                "source_mapping",
                "staged_config",
                "activating_control",
                "legacy_writer_matrix_digest",
                "legacy_binary_manifest_digest",
                "published_at",
            ),
            tuple(
                signature(
                    migration.build_migration_staged_receipt_candidate
                ).parameters
            ),
        )


if __name__ == "__main__":
    unittest.main()
