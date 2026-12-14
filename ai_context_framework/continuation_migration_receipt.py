"""Pure Protocol v2 final migration-receipt structural contracts.

This leaf module derives the immutable final receipt from the validated
source/mapping/config/control/staged-receipt chain.  It intentionally performs
no path resolution, locking, publication, CAS, legacy-writer discovery, or
migration enablement.  Structural validity never grants runtime authority.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any, Mapping

from ai_context_framework.continuation_migration import (
    MIGRATION_MAPPING_VERSION,
    MIGRATION_SOURCE_CONTROL_SCHEMA_VERSION,
    MIGRATION_SOURCE_SNAPSHOT_LOCATOR,
    MIGRATION_TARGET_CONFIG_LOCATOR,
    MigrationActivatingControl,
    MigrationSourceSnapshotMapping,
    MigrationStagedConfig,
    MigrationStagedReceiptCandidate,
    build_migration_activating_control,
    build_migration_source_snapshot_mapping,
    build_migration_staged_config,
    build_migration_staged_receipt_candidate,
)
from ai_context_framework.continuation_transaction_contracts import (
    ContinuationCanonicalJsonError,
    _require_digest,
    _require_exact_fields,
    _require_safe_identity,
    _require_timestamp,
    canonical_json_bytes,
    canonical_projection,
    canonical_projection_digest,
)


MIGRATION_FINAL_RECEIPT_SCHEMA_VERSION = (
    "acf.continuation.migration-receipt.v1"
)
MIGRATION_FINAL_RECEIPT_DOMAIN = "acf.finalize.migration-receipt.v1"
MIGRATION_FINAL_RECEIPT_FIELDS = (
    "schema_version",
    "migration_id",
    "task_instance_id",
    "source_control_digest",
    "source_control_schema_version",
    "source_config_projection_digest",
    "mapping_version",
    "mapping_digest",
    "source_snapshot_digest",
    "source_snapshot_locator",
    "target_config_digest",
    "target_config_locator",
    "target_protocol_version",
    "staged_control_digest",
    "legacy_writer_matrix_digest",
    "legacy_binary_manifest_digest",
    "staged_receipt_digest",
)
MIGRATION_FINAL_RECEIPT_EXACT_FIELDS = (
    *MIGRATION_FINAL_RECEIPT_FIELDS,
    "receipt_digest",
    "published_at",
)


@dataclass(frozen=True, slots=True)
class MigrationFinalReceiptCandidate:
    """Canonical final receipt structure with all runtime authority closed."""

    migration_id: str
    task_instance_id: str
    source_control_digest: str
    source_config_projection_digest: str
    mapping_version: int
    mapping_digest: str
    source_snapshot_digest: str
    source_snapshot_locator: str
    target_config_digest: str
    target_config_locator: str
    target_protocol_version: int
    staged_control_digest: str
    legacy_writer_matrix_digest: str
    legacy_binary_manifest_digest: str
    staged_receipt_digest: str
    final_receipt_record: dict[str, Any]
    final_receipt_projection_bytes: bytes
    final_receipt_record_bytes: bytes
    receipt_digest: str
    legacy_writer_matrix_verified: bool = field(default=False, init=False)
    legacy_binary_manifest_verified: bool = field(default=False, init=False)
    legacy_evidence_completeness_proven: bool = field(default=False, init=False)
    durable_publication_proven: bool = field(default=False, init=False)
    final_receipt_publication_authority_granted: bool = field(
        default=False,
        init=False,
    )
    migration_enable_authority_granted: bool = field(default=False, init=False)
    business_write_count: int = field(default=0, init=False)
    write_authority_granted: bool = field(default=False, init=False)


def migration_final_receipt_digest(record: Mapping[str, Any]) -> str:
    """Hash the frozen final-receipt identity projection."""

    return canonical_projection_digest(
        MIGRATION_FINAL_RECEIPT_DOMAIN,
        record,
        MIGRATION_FINAL_RECEIPT_FIELDS,
    )


def _validate_staged_chain(
    *,
    source_mapping: MigrationSourceSnapshotMapping,
    staged_config: MigrationStagedConfig,
    activating_control: MigrationActivatingControl,
    staged_receipt: MigrationStagedReceiptCandidate,
) -> tuple[
    MigrationSourceSnapshotMapping,
    MigrationStagedConfig,
    MigrationActivatingControl,
    MigrationStagedReceiptCandidate,
]:
    if not isinstance(source_mapping, MigrationSourceSnapshotMapping):
        raise ContinuationCanonicalJsonError(
            "migration final receipt requires a source-snapshot mapping"
        )
    expected_mapping = build_migration_source_snapshot_mapping(
        migration_id=source_mapping.migration_id,
        task_instance_id=source_mapping.task_instance_id,
        source_control=source_mapping.source_control,
    )
    if source_mapping != expected_mapping:
        raise ContinuationCanonicalJsonError(
            "migration source-snapshot mapping is internally inconsistent"
        )

    if not isinstance(staged_config, MigrationStagedConfig):
        raise ContinuationCanonicalJsonError(
            "migration final receipt requires a staged config-v2 record"
        )
    expected_config = build_migration_staged_config(
        source_mapping=expected_mapping,
    )
    if staged_config != expected_config:
        raise ContinuationCanonicalJsonError(
            "migration staged config is internally inconsistent"
        )

    if not isinstance(activating_control, MigrationActivatingControl):
        raise ContinuationCanonicalJsonError(
            "migration final receipt requires an activating control-v2 record"
        )
    if not isinstance(activating_control.control_record, Mapping):
        raise ContinuationCanonicalJsonError(
            "migration activating control record is internally inconsistent"
        )
    expected_control = build_migration_activating_control(
        source_mapping=expected_mapping,
        staged_config=expected_config,
        updated_at=activating_control.control_record.get("updated_at"),
    )
    if activating_control != expected_control:
        raise ContinuationCanonicalJsonError(
            "migration activating control is internally inconsistent"
        )

    if not isinstance(staged_receipt, MigrationStagedReceiptCandidate):
        raise ContinuationCanonicalJsonError(
            "migration final receipt requires a staged receipt candidate"
        )
    if not isinstance(staged_receipt.staged_receipt_record, Mapping):
        raise ContinuationCanonicalJsonError(
            "migration staged receipt record is internally inconsistent"
        )
    expected_staged_receipt = build_migration_staged_receipt_candidate(
        source_mapping=expected_mapping,
        staged_config=expected_config,
        activating_control=expected_control,
        legacy_writer_matrix_digest=staged_receipt.legacy_writer_matrix_digest,
        legacy_binary_manifest_digest=(
            staged_receipt.legacy_binary_manifest_digest
        ),
        published_at=staged_receipt.staged_receipt_record.get("published_at"),
    )
    if staged_receipt != expected_staged_receipt:
        raise ContinuationCanonicalJsonError(
            "migration staged receipt candidate is internally inconsistent"
        )
    return (
        expected_mapping,
        expected_config,
        expected_control,
        expected_staged_receipt,
    )


def validate_migration_final_receipt_record(
    record: Mapping[str, Any],
    *,
    source_mapping: MigrationSourceSnapshotMapping,
    staged_config: MigrationStagedConfig,
    activating_control: MigrationActivatingControl,
    staged_receipt: MigrationStagedReceiptCandidate,
) -> dict[str, Any]:
    """Validate a final receipt and the complete structural staged chain."""

    mapping, config, control, staged = _validate_staged_chain(
        source_mapping=source_mapping,
        staged_config=staged_config,
        activating_control=activating_control,
        staged_receipt=staged_receipt,
    )
    if not isinstance(record, Mapping):
        raise ContinuationCanonicalJsonError(
            "migration final receipt must be an object"
        )
    _require_exact_fields(
        record,
        MIGRATION_FINAL_RECEIPT_EXACT_FIELDS,
        label="migration final receipt",
    )
    if record["schema_version"] != MIGRATION_FINAL_RECEIPT_SCHEMA_VERSION:
        raise ContinuationCanonicalJsonError(
            "migration final receipt schema_version is invalid"
        )
    migration_id = _require_safe_identity(
        record["migration_id"],
        label="migration final receipt migration_id",
    )
    task_instance_id = _require_safe_identity(
        record["task_instance_id"],
        label="migration final receipt task_instance_id",
    )
    source_control_digest = _require_digest(
        record["source_control_digest"],
        label="migration final receipt source_control_digest",
    )
    if (
        record["source_control_schema_version"]
        != MIGRATION_SOURCE_CONTROL_SCHEMA_VERSION
    ):
        raise ContinuationCanonicalJsonError(
            "migration final receipt source control schema is invalid"
        )
    source_config_projection_digest = _require_digest(
        record["source_config_projection_digest"],
        label="migration final receipt source_config_projection_digest",
    )
    if type(record["mapping_version"]) is not int or record["mapping_version"] != 1:
        raise ContinuationCanonicalJsonError(
            "migration final receipt mapping_version must be 1"
        )
    mapping_digest = _require_digest(
        record["mapping_digest"],
        label="migration final receipt mapping_digest",
    )
    source_snapshot_digest = _require_digest(
        record["source_snapshot_digest"],
        label="migration final receipt source_snapshot_digest",
    )
    if record["source_snapshot_locator"] != MIGRATION_SOURCE_SNAPSHOT_LOCATOR:
        raise ContinuationCanonicalJsonError(
            "migration final receipt source_snapshot_locator is invalid"
        )
    target_config_digest = _require_digest(
        record["target_config_digest"],
        label="migration final receipt target_config_digest",
    )
    if record["target_config_locator"] != MIGRATION_TARGET_CONFIG_LOCATOR:
        raise ContinuationCanonicalJsonError(
            "migration final receipt target_config_locator is invalid"
        )
    if (
        type(record["target_protocol_version"]) is not int
        or record["target_protocol_version"] != 2
    ):
        raise ContinuationCanonicalJsonError(
            "migration final receipt target_protocol_version must be 2"
        )
    staged_control_digest = _require_digest(
        record["staged_control_digest"],
        label="migration final receipt staged_control_digest",
    )
    legacy_writer_matrix_digest = _require_digest(
        record["legacy_writer_matrix_digest"],
        label="migration final receipt legacy_writer_matrix_digest",
    )
    legacy_binary_manifest_digest = _require_digest(
        record["legacy_binary_manifest_digest"],
        label="migration final receipt legacy_binary_manifest_digest",
    )
    staged_receipt_digest = _require_digest(
        record["staged_receipt_digest"],
        label="migration final receipt staged_receipt_digest",
    )
    receipt_digest = _require_digest(
        record["receipt_digest"],
        label="migration final receipt receipt_digest",
    )
    published_at = _require_timestamp(
        record["published_at"],
        label="migration final receipt published_at",
    )

    expected_bindings = {
        "migration_id": staged.migration_id,
        "task_instance_id": staged.task_instance_id,
        "source_control_digest": staged.source_control_digest,
        "source_config_projection_digest": (
            staged.source_config_projection_digest
        ),
        "mapping_digest": staged.mapping_digest,
        "source_snapshot_digest": staged.source_snapshot_digest,
        "target_config_digest": staged.target_config_digest,
        "staged_control_digest": staged.staged_control_digest,
        "legacy_writer_matrix_digest": staged.legacy_writer_matrix_digest,
        "legacy_binary_manifest_digest": (
            staged.legacy_binary_manifest_digest
        ),
        "staged_receipt_digest": staged.staged_receipt_digest,
    }
    actual_bindings = {
        "migration_id": migration_id,
        "task_instance_id": task_instance_id,
        "source_control_digest": source_control_digest,
        "source_config_projection_digest": source_config_projection_digest,
        "mapping_digest": mapping_digest,
        "source_snapshot_digest": source_snapshot_digest,
        "target_config_digest": target_config_digest,
        "staged_control_digest": staged_control_digest,
        "legacy_writer_matrix_digest": legacy_writer_matrix_digest,
        "legacy_binary_manifest_digest": legacy_binary_manifest_digest,
        "staged_receipt_digest": staged_receipt_digest,
    }
    if actual_bindings != expected_bindings:
        raise ContinuationCanonicalJsonError(
            "migration final receipt does not match the staged migration chain"
        )
    if (
        mapping.migration_id != migration_id
        or config.task_instance_id != task_instance_id
        or control.staged_control_digest != staged_control_digest
        or staged.mapping_version != MIGRATION_MAPPING_VERSION
    ):
        raise ContinuationCanonicalJsonError(
            "migration final receipt inputs are internally inconsistent"
        )

    normalized: dict[str, Any] = {
        "schema_version": MIGRATION_FINAL_RECEIPT_SCHEMA_VERSION,
        "migration_id": migration_id,
        "task_instance_id": task_instance_id,
        "source_control_digest": source_control_digest,
        "source_control_schema_version": MIGRATION_SOURCE_CONTROL_SCHEMA_VERSION,
        "source_config_projection_digest": source_config_projection_digest,
        "mapping_version": MIGRATION_MAPPING_VERSION,
        "mapping_digest": mapping_digest,
        "source_snapshot_digest": source_snapshot_digest,
        "source_snapshot_locator": MIGRATION_SOURCE_SNAPSHOT_LOCATOR,
        "target_config_digest": target_config_digest,
        "target_config_locator": MIGRATION_TARGET_CONFIG_LOCATOR,
        "target_protocol_version": 2,
        "staged_control_digest": staged_control_digest,
        "legacy_writer_matrix_digest": legacy_writer_matrix_digest,
        "legacy_binary_manifest_digest": legacy_binary_manifest_digest,
        "staged_receipt_digest": staged_receipt_digest,
        "receipt_digest": receipt_digest,
        "published_at": published_at,
    }
    if receipt_digest != migration_final_receipt_digest(normalized):
        raise ContinuationCanonicalJsonError(
            "migration final receipt digest does not match the record"
        )
    canonical_json_bytes(normalized)
    return normalized


def build_migration_final_receipt_candidate(
    *,
    source_mapping: MigrationSourceSnapshotMapping,
    staged_config: MigrationStagedConfig,
    activating_control: MigrationActivatingControl,
    staged_receipt: MigrationStagedReceiptCandidate,
    published_at: str,
) -> MigrationFinalReceiptCandidate:
    """Build a zero-authority final receipt from validated staged artifacts."""

    mapping, config, control, staged = _validate_staged_chain(
        source_mapping=source_mapping,
        staged_config=staged_config,
        activating_control=activating_control,
        staged_receipt=staged_receipt,
    )
    checked_published_at = _require_timestamp(
        published_at,
        label="migration final receipt published_at",
    )
    record: dict[str, Any] = {
        "schema_version": MIGRATION_FINAL_RECEIPT_SCHEMA_VERSION,
        "migration_id": staged.migration_id,
        "task_instance_id": staged.task_instance_id,
        "source_control_digest": staged.source_control_digest,
        "source_control_schema_version": MIGRATION_SOURCE_CONTROL_SCHEMA_VERSION,
        "source_config_projection_digest": (
            staged.source_config_projection_digest
        ),
        "mapping_version": MIGRATION_MAPPING_VERSION,
        "mapping_digest": staged.mapping_digest,
        "source_snapshot_digest": staged.source_snapshot_digest,
        "source_snapshot_locator": MIGRATION_SOURCE_SNAPSHOT_LOCATOR,
        "target_config_digest": staged.target_config_digest,
        "target_config_locator": MIGRATION_TARGET_CONFIG_LOCATOR,
        "target_protocol_version": 2,
        "staged_control_digest": staged.staged_control_digest,
        "legacy_writer_matrix_digest": staged.legacy_writer_matrix_digest,
        "legacy_binary_manifest_digest": (
            staged.legacy_binary_manifest_digest
        ),
        "staged_receipt_digest": staged.staged_receipt_digest,
        "receipt_digest": "0" * 64,
        "published_at": checked_published_at,
    }
    record["receipt_digest"] = migration_final_receipt_digest(record)
    checked = validate_migration_final_receipt_record(
        record,
        source_mapping=mapping,
        staged_config=config,
        activating_control=control,
        staged_receipt=staged,
    )
    projection_bytes = canonical_json_bytes(
        canonical_projection(checked, MIGRATION_FINAL_RECEIPT_FIELDS)
    )
    record_bytes = canonical_json_bytes(checked)
    return MigrationFinalReceiptCandidate(
        migration_id=staged.migration_id,
        task_instance_id=staged.task_instance_id,
        source_control_digest=staged.source_control_digest,
        source_config_projection_digest=(
            staged.source_config_projection_digest
        ),
        mapping_version=MIGRATION_MAPPING_VERSION,
        mapping_digest=staged.mapping_digest,
        source_snapshot_digest=staged.source_snapshot_digest,
        source_snapshot_locator=MIGRATION_SOURCE_SNAPSHOT_LOCATOR,
        target_config_digest=staged.target_config_digest,
        target_config_locator=MIGRATION_TARGET_CONFIG_LOCATOR,
        target_protocol_version=2,
        staged_control_digest=staged.staged_control_digest,
        legacy_writer_matrix_digest=staged.legacy_writer_matrix_digest,
        legacy_binary_manifest_digest=staged.legacy_binary_manifest_digest,
        staged_receipt_digest=staged.staged_receipt_digest,
        final_receipt_record=deepcopy(checked),
        final_receipt_projection_bytes=projection_bytes,
        final_receipt_record_bytes=record_bytes,
        receipt_digest=str(checked["receipt_digest"]),
    )


__all__ = [
    "MIGRATION_FINAL_RECEIPT_DOMAIN",
    "MIGRATION_FINAL_RECEIPT_EXACT_FIELDS",
    "MIGRATION_FINAL_RECEIPT_FIELDS",
    "MIGRATION_FINAL_RECEIPT_SCHEMA_VERSION",
    "MigrationFinalReceiptCandidate",
    "build_migration_final_receipt_candidate",
    "migration_final_receipt_digest",
    "validate_migration_final_receipt_record",
]
