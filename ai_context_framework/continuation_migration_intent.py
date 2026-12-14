"""Pure Protocol v2 migration-intent structural contracts.

This leaf module derives the prepared migration intent and the exact pure
prepared-to-activating and activating-to-receipt-bound transition pairs from
the validated source/mapping/config/control/staged-receipt chain.  It
intentionally performs no path resolution, locking, publication, CAS, prefix
sequencing, legacy-writer discovery, or migration enablement.  Structural
validity never grants runtime authority.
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
from ai_context_framework.continuation_migration_receipt import (
    MigrationFinalReceiptCandidate,
    build_migration_final_receipt_candidate,
)
from ai_context_framework.continuation_transaction_contracts import (
    ContinuationCanonicalJsonError,
    _require_digest,
    _require_exact_fields,
    _require_safe_identity,
    _require_safe_locator,
    _require_timestamp,
    canonical_json_bytes,
    canonical_projection,
    canonical_projection_digest,
)


MIGRATION_INTENT_SCHEMA_VERSION = "acf.continuation.migration.v1"
MIGRATION_RECORD_DOMAIN = "acf.finalize.migration.v1"
MIGRATION_RECORD_FIELDS = (
    "schema_version",
    "migration_id",
    "task_instance_id",
    "source_control_digest",
    "source_control_schema_version",
    "source_config_projection_digest",
    "mapping_version",
    "mapping_digest",
    "target_protocol_version",
    "source_snapshot_digest",
    "source_snapshot_locator",
    "target_config_digest",
    "target_config_locator",
    "revision",
    "state",
    "staging_prefix",
    "staged_control_digest",
    "staged_receipt_digest",
    "legacy_writer_matrix_digest",
    "legacy_binary_manifest_digest",
    "legacy_binary_manifest_locator",
    "receipt_digest",
)
MIGRATION_RECORD_EXACT_FIELDS = (
    *MIGRATION_RECORD_FIELDS,
    "record_digest",
    "updated_at",
)


@dataclass(frozen=True, slots=True)
class MigrationPreparedIntentCandidate:
    """Canonical prepared intent with every runtime authority closed."""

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
    revision: int
    staged_control_digest: str
    staged_receipt_digest: str
    legacy_writer_matrix_digest: str
    legacy_binary_manifest_digest: str
    legacy_binary_manifest_locator: str
    intent_record: dict[str, Any]
    intent_projection_bytes: bytes
    intent_record_bytes: bytes
    record_digest: str
    legacy_writer_matrix_verified: bool = field(default=False, init=False)
    legacy_binary_manifest_verified: bool = field(default=False, init=False)
    legacy_evidence_completeness_proven: bool = field(default=False, init=False)
    legacy_binary_manifest_locator_authoritative: bool = field(
        default=False,
        init=False,
    )
    intent_revision_sequence_proven: bool = field(default=False, init=False)
    durable_publication_proven: bool = field(default=False, init=False)
    migration_prepare_authority_granted: bool = field(default=False, init=False)
    intent_cas_authority_granted: bool = field(default=False, init=False)
    business_write_count: int = field(default=0, init=False)
    write_authority_granted: bool = field(default=False, init=False)


@dataclass(frozen=True, slots=True)
class MigrationIntentActivatingTransition:
    """Exact prepared-to-activating intent pair with no CAS authority."""

    predecessor_record: dict[str, Any]
    predecessor_record_bytes: bytes
    predecessor_record_digest: str
    predecessor_revision: int
    successor_record: dict[str, Any]
    successor_record_bytes: bytes
    successor_record_digest: str
    successor_revision: int
    state_lock_proven: bool = field(default=False, init=False)
    intent_revision_sequence_proven: bool = field(default=False, init=False)
    legacy_evidence_completeness_proven: bool = field(default=False, init=False)
    final_receipt_publication_proven: bool = field(default=False, init=False)
    durable_predecessor_proven: bool = field(default=False, init=False)
    durable_successor_proven: bool = field(default=False, init=False)
    intent_cas_authority_granted: bool = field(default=False, init=False)
    migration_enable_authority_granted: bool = field(default=False, init=False)
    business_write_count: int = field(default=0, init=False)
    write_authority_granted: bool = field(default=False, init=False)


@dataclass(frozen=True, slots=True)
class MigrationIntentReceiptBindingTransition:
    """Exact activating receipt-binding intent pair with no CAS authority."""

    predecessor_record: dict[str, Any]
    predecessor_record_bytes: bytes
    predecessor_record_digest: str
    predecessor_revision: int
    successor_record: dict[str, Any]
    successor_record_bytes: bytes
    successor_record_digest: str
    successor_revision: int
    receipt_digest: str
    state_lock_proven: bool = field(default=False, init=False)
    intent_revision_sequence_proven: bool = field(default=False, init=False)
    legacy_evidence_completeness_proven: bool = field(default=False, init=False)
    final_receipt_publication_proven: bool = field(default=False, init=False)
    durable_predecessor_proven: bool = field(default=False, init=False)
    durable_successor_proven: bool = field(default=False, init=False)
    intent_cas_authority_granted: bool = field(default=False, init=False)
    migration_enable_authority_granted: bool = field(default=False, init=False)
    business_write_count: int = field(default=0, init=False)
    write_authority_granted: bool = field(default=False, init=False)


def migration_record_digest(record: Mapping[str, Any]) -> str:
    """Hash the frozen mutable migration-intent identity projection."""

    return canonical_projection_digest(
        MIGRATION_RECORD_DOMAIN,
        record,
        MIGRATION_RECORD_FIELDS,
    )


def _require_positive_integer(value: Any, *, label: str) -> int:
    if type(value) is not int or value < 1:
        raise ContinuationCanonicalJsonError(f"{label} must be a positive integer")
    return value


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
            "migration prepared intent requires a source-snapshot mapping"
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
            "migration prepared intent requires a staged config-v2 record"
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
            "migration prepared intent requires an activating control-v2 record"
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
            "migration prepared intent requires a staged receipt candidate"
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


def validate_migration_prepared_intent_record(
    record: Mapping[str, Any],
    *,
    source_mapping: MigrationSourceSnapshotMapping,
    staged_config: MigrationStagedConfig,
    activating_control: MigrationActivatingControl,
    staged_receipt: MigrationStagedReceiptCandidate,
) -> dict[str, Any]:
    """Validate one prepared intent and its complete structural staged chain."""

    mapping, config, control, staged = _validate_staged_chain(
        source_mapping=source_mapping,
        staged_config=staged_config,
        activating_control=activating_control,
        staged_receipt=staged_receipt,
    )
    if not isinstance(record, Mapping):
        raise ContinuationCanonicalJsonError(
            "migration prepared intent must be an object"
        )
    _require_exact_fields(
        record,
        MIGRATION_RECORD_EXACT_FIELDS,
        label="migration prepared intent",
    )
    if record["schema_version"] != MIGRATION_INTENT_SCHEMA_VERSION:
        raise ContinuationCanonicalJsonError(
            "migration prepared intent schema_version is invalid"
        )
    migration_id = _require_safe_identity(
        record["migration_id"],
        label="migration prepared intent migration_id",
    )
    task_instance_id = _require_safe_identity(
        record["task_instance_id"],
        label="migration prepared intent task_instance_id",
    )
    source_control_digest = _require_digest(
        record["source_control_digest"],
        label="migration prepared intent source_control_digest",
    )
    if (
        record["source_control_schema_version"]
        != MIGRATION_SOURCE_CONTROL_SCHEMA_VERSION
    ):
        raise ContinuationCanonicalJsonError(
            "migration prepared intent source control schema is invalid"
        )
    source_config_projection_digest = _require_digest(
        record["source_config_projection_digest"],
        label="migration prepared intent source_config_projection_digest",
    )
    if type(record["mapping_version"]) is not int or record["mapping_version"] != 1:
        raise ContinuationCanonicalJsonError(
            "migration prepared intent mapping_version must be 1"
        )
    mapping_digest = _require_digest(
        record["mapping_digest"],
        label="migration prepared intent mapping_digest",
    )
    if (
        type(record["target_protocol_version"]) is not int
        or record["target_protocol_version"] != 2
    ):
        raise ContinuationCanonicalJsonError(
            "migration prepared intent target_protocol_version must be 2"
        )
    source_snapshot_digest = _require_digest(
        record["source_snapshot_digest"],
        label="migration prepared intent source_snapshot_digest",
    )
    if record["source_snapshot_locator"] != MIGRATION_SOURCE_SNAPSHOT_LOCATOR:
        raise ContinuationCanonicalJsonError(
            "migration prepared intent source_snapshot_locator is invalid"
        )
    target_config_digest = _require_digest(
        record["target_config_digest"],
        label="migration prepared intent target_config_digest",
    )
    if record["target_config_locator"] != MIGRATION_TARGET_CONFIG_LOCATOR:
        raise ContinuationCanonicalJsonError(
            "migration prepared intent target_config_locator is invalid"
        )
    revision = _require_positive_integer(
        record["revision"],
        label="migration prepared intent revision",
    )
    if record["state"] != "prepared":
        raise ContinuationCanonicalJsonError(
            "migration prepared intent state must be prepared"
        )
    if record["staging_prefix"] != "prepared":
        raise ContinuationCanonicalJsonError(
            "migration prepared intent staging_prefix must be prepared"
        )
    staged_control_digest = _require_digest(
        record["staged_control_digest"],
        label="migration prepared intent staged_control_digest",
    )
    staged_receipt_digest = _require_digest(
        record["staged_receipt_digest"],
        label="migration prepared intent staged_receipt_digest",
    )
    legacy_writer_matrix_digest = _require_digest(
        record["legacy_writer_matrix_digest"],
        label="migration prepared intent legacy_writer_matrix_digest",
    )
    legacy_binary_manifest_digest = _require_digest(
        record["legacy_binary_manifest_digest"],
        label="migration prepared intent legacy_binary_manifest_digest",
    )
    legacy_binary_manifest_locator = _require_safe_locator(
        record["legacy_binary_manifest_locator"],
        label="migration prepared intent legacy_binary_manifest_locator",
    )
    if record["receipt_digest"] is not None:
        raise ContinuationCanonicalJsonError(
            "migration prepared intent receipt_digest must be null"
        )
    record_digest = _require_digest(
        record["record_digest"],
        label="migration prepared intent record_digest",
    )
    updated_at = _require_timestamp(
        record["updated_at"],
        label="migration prepared intent updated_at",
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
        "staged_receipt_digest": staged.staged_receipt_digest,
        "legacy_writer_matrix_digest": staged.legacy_writer_matrix_digest,
        "legacy_binary_manifest_digest": (
            staged.legacy_binary_manifest_digest
        ),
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
        "staged_receipt_digest": staged_receipt_digest,
        "legacy_writer_matrix_digest": legacy_writer_matrix_digest,
        "legacy_binary_manifest_digest": legacy_binary_manifest_digest,
    }
    if actual_bindings != expected_bindings:
        raise ContinuationCanonicalJsonError(
            "migration prepared intent does not match the staged migration chain"
        )
    if (
        mapping.migration_id != migration_id
        or config.task_instance_id != task_instance_id
        or control.staged_control_digest != staged_control_digest
        or staged.mapping_version != MIGRATION_MAPPING_VERSION
    ):
        raise ContinuationCanonicalJsonError(
            "migration prepared intent inputs are internally inconsistent"
        )

    normalized: dict[str, Any] = {
        "schema_version": MIGRATION_INTENT_SCHEMA_VERSION,
        "migration_id": migration_id,
        "task_instance_id": task_instance_id,
        "source_control_digest": source_control_digest,
        "source_control_schema_version": MIGRATION_SOURCE_CONTROL_SCHEMA_VERSION,
        "source_config_projection_digest": source_config_projection_digest,
        "mapping_version": MIGRATION_MAPPING_VERSION,
        "mapping_digest": mapping_digest,
        "target_protocol_version": 2,
        "source_snapshot_digest": source_snapshot_digest,
        "source_snapshot_locator": MIGRATION_SOURCE_SNAPSHOT_LOCATOR,
        "target_config_digest": target_config_digest,
        "target_config_locator": MIGRATION_TARGET_CONFIG_LOCATOR,
        "revision": revision,
        "record_digest": record_digest,
        "state": "prepared",
        "staging_prefix": "prepared",
        "staged_control_digest": staged_control_digest,
        "staged_receipt_digest": staged_receipt_digest,
        "legacy_writer_matrix_digest": legacy_writer_matrix_digest,
        "legacy_binary_manifest_digest": legacy_binary_manifest_digest,
        "legacy_binary_manifest_locator": legacy_binary_manifest_locator,
        "receipt_digest": None,
        "updated_at": updated_at,
    }
    if record_digest != migration_record_digest(normalized):
        raise ContinuationCanonicalJsonError(
            "migration prepared intent digest does not match the record"
        )
    canonical_json_bytes(normalized)
    return normalized


def build_migration_prepared_intent_candidate(
    *,
    source_mapping: MigrationSourceSnapshotMapping,
    staged_config: MigrationStagedConfig,
    activating_control: MigrationActivatingControl,
    staged_receipt: MigrationStagedReceiptCandidate,
    revision: int,
    legacy_binary_manifest_locator: str,
    updated_at: str,
) -> MigrationPreparedIntentCandidate:
    """Build a zero-authority prepared intent from validated staged artifacts."""

    mapping, config, control, staged = _validate_staged_chain(
        source_mapping=source_mapping,
        staged_config=staged_config,
        activating_control=activating_control,
        staged_receipt=staged_receipt,
    )
    checked_revision = _require_positive_integer(
        revision,
        label="migration prepared intent revision",
    )
    checked_manifest_locator = _require_safe_locator(
        legacy_binary_manifest_locator,
        label="migration prepared intent legacy_binary_manifest_locator",
    )
    checked_updated_at = _require_timestamp(
        updated_at,
        label="migration prepared intent updated_at",
    )
    record: dict[str, Any] = {
        "schema_version": MIGRATION_INTENT_SCHEMA_VERSION,
        "migration_id": staged.migration_id,
        "task_instance_id": staged.task_instance_id,
        "source_control_digest": staged.source_control_digest,
        "source_control_schema_version": MIGRATION_SOURCE_CONTROL_SCHEMA_VERSION,
        "source_config_projection_digest": (
            staged.source_config_projection_digest
        ),
        "mapping_version": MIGRATION_MAPPING_VERSION,
        "mapping_digest": staged.mapping_digest,
        "target_protocol_version": 2,
        "source_snapshot_digest": staged.source_snapshot_digest,
        "source_snapshot_locator": MIGRATION_SOURCE_SNAPSHOT_LOCATOR,
        "target_config_digest": staged.target_config_digest,
        "target_config_locator": MIGRATION_TARGET_CONFIG_LOCATOR,
        "revision": checked_revision,
        "record_digest": "0" * 64,
        "state": "prepared",
        "staging_prefix": "prepared",
        "staged_control_digest": staged.staged_control_digest,
        "staged_receipt_digest": staged.staged_receipt_digest,
        "legacy_writer_matrix_digest": staged.legacy_writer_matrix_digest,
        "legacy_binary_manifest_digest": (
            staged.legacy_binary_manifest_digest
        ),
        "legacy_binary_manifest_locator": checked_manifest_locator,
        "receipt_digest": None,
        "updated_at": checked_updated_at,
    }
    record["record_digest"] = migration_record_digest(record)
    checked = validate_migration_prepared_intent_record(
        record,
        source_mapping=mapping,
        staged_config=config,
        activating_control=control,
        staged_receipt=staged,
    )
    projection_bytes = canonical_json_bytes(
        canonical_projection(checked, MIGRATION_RECORD_FIELDS)
    )
    record_bytes = canonical_json_bytes(checked)
    return MigrationPreparedIntentCandidate(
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
        revision=checked_revision,
        staged_control_digest=staged.staged_control_digest,
        staged_receipt_digest=staged.staged_receipt_digest,
        legacy_writer_matrix_digest=staged.legacy_writer_matrix_digest,
        legacy_binary_manifest_digest=staged.legacy_binary_manifest_digest,
        legacy_binary_manifest_locator=checked_manifest_locator,
        intent_record=deepcopy(checked),
        intent_projection_bytes=projection_bytes,
        intent_record_bytes=record_bytes,
        record_digest=str(checked["record_digest"]),
    )


def _validate_prepared_intent_candidate(
    *,
    source_mapping: MigrationSourceSnapshotMapping,
    staged_config: MigrationStagedConfig,
    activating_control: MigrationActivatingControl,
    staged_receipt: MigrationStagedReceiptCandidate,
    prepared_intent: MigrationPreparedIntentCandidate,
) -> MigrationPreparedIntentCandidate:
    if not isinstance(prepared_intent, MigrationPreparedIntentCandidate):
        raise ContinuationCanonicalJsonError(
            "migration intent transition requires a prepared intent candidate"
        )
    if not isinstance(prepared_intent.intent_record, Mapping):
        raise ContinuationCanonicalJsonError(
            "migration prepared intent candidate is internally inconsistent"
        )
    expected = build_migration_prepared_intent_candidate(
        source_mapping=source_mapping,
        staged_config=staged_config,
        activating_control=activating_control,
        staged_receipt=staged_receipt,
        revision=prepared_intent.revision,
        legacy_binary_manifest_locator=(
            prepared_intent.legacy_binary_manifest_locator
        ),
        updated_at=prepared_intent.intent_record.get("updated_at"),
    )
    if prepared_intent != expected:
        raise ContinuationCanonicalJsonError(
            "migration prepared intent candidate is internally inconsistent"
        )
    return expected


def _validate_transition_successor(
    record: Mapping[str, Any],
    *,
    predecessor_record: Mapping[str, Any],
    state: str,
    revision: int,
    receipt_digest: str | None,
    label: str,
) -> dict[str, Any]:
    if not isinstance(record, Mapping):
        raise ContinuationCanonicalJsonError(f"{label} must be an object")
    _require_exact_fields(record, MIGRATION_RECORD_EXACT_FIELDS, label=label)
    for field_name in MIGRATION_RECORD_EXACT_FIELDS:
        if field_name in {
            "revision",
            "state",
            "receipt_digest",
            "record_digest",
            "updated_at",
        }:
            continue
        if record[field_name] != predecessor_record[field_name]:
            raise ContinuationCanonicalJsonError(
                f"{label} changed immutable field {field_name}"
            )
    checked_revision = _require_positive_integer(
        record["revision"],
        label=f"{label} revision",
    )
    if checked_revision != revision:
        raise ContinuationCanonicalJsonError(
            f"{label} revision must equal predecessor revision plus one"
        )
    if record["state"] != state:
        raise ContinuationCanonicalJsonError(f"{label} state is invalid")
    if record["staging_prefix"] != "prepared":
        raise ContinuationCanonicalJsonError(
            f"{label} staging_prefix must remain prepared"
        )
    if receipt_digest is None:
        if record["receipt_digest"] is not None:
            raise ContinuationCanonicalJsonError(
                f"{label} receipt_digest must remain null"
            )
    else:
        checked_receipt_digest = _require_digest(
            record["receipt_digest"],
            label=f"{label} receipt_digest",
        )
        if checked_receipt_digest != receipt_digest:
            raise ContinuationCanonicalJsonError(
                f"{label} receipt_digest does not match the final receipt"
            )
    checked_updated_at = _require_timestamp(
        record["updated_at"],
        label=f"{label} updated_at",
    )
    checked_record_digest = _require_digest(
        record["record_digest"],
        label=f"{label} record_digest",
    )
    normalized = deepcopy(dict(predecessor_record))
    normalized.update(
        revision=checked_revision,
        state=state,
        receipt_digest=receipt_digest,
        record_digest=checked_record_digest,
        updated_at=checked_updated_at,
    )
    if dict(record) != normalized:
        raise ContinuationCanonicalJsonError(
            f"{label} does not match the exact predecessor-derived successor"
        )
    if checked_record_digest != migration_record_digest(normalized):
        raise ContinuationCanonicalJsonError(
            f"{label} digest does not match the record"
        )
    canonical_json_bytes(normalized)
    return normalized


def build_migration_intent_activating_transition(
    *,
    source_mapping: MigrationSourceSnapshotMapping,
    staged_config: MigrationStagedConfig,
    activating_control: MigrationActivatingControl,
    staged_receipt: MigrationStagedReceiptCandidate,
    prepared_intent: MigrationPreparedIntentCandidate,
    updated_at: str,
) -> MigrationIntentActivatingTransition:
    """Build the pure exact prepared-to-activating intent transition pair."""

    prepared = _validate_prepared_intent_candidate(
        source_mapping=source_mapping,
        staged_config=staged_config,
        activating_control=activating_control,
        staged_receipt=staged_receipt,
        prepared_intent=prepared_intent,
    )
    checked_updated_at = _require_timestamp(
        updated_at,
        label="migration activating intent updated_at",
    )
    successor = deepcopy(prepared.intent_record)
    successor.update(
        revision=prepared.revision + 1,
        state="activating",
        receipt_digest=None,
        record_digest="0" * 64,
        updated_at=checked_updated_at,
    )
    successor["record_digest"] = migration_record_digest(successor)
    checked_successor = _validate_transition_successor(
        successor,
        predecessor_record=prepared.intent_record,
        state="activating",
        revision=prepared.revision + 1,
        receipt_digest=None,
        label="migration activating intent successor",
    )
    return MigrationIntentActivatingTransition(
        predecessor_record=deepcopy(prepared.intent_record),
        predecessor_record_bytes=prepared.intent_record_bytes,
        predecessor_record_digest=prepared.record_digest,
        predecessor_revision=prepared.revision,
        successor_record=deepcopy(checked_successor),
        successor_record_bytes=canonical_json_bytes(checked_successor),
        successor_record_digest=str(checked_successor["record_digest"]),
        successor_revision=int(checked_successor["revision"]),
    )


def _validate_activating_transition(
    *,
    source_mapping: MigrationSourceSnapshotMapping,
    staged_config: MigrationStagedConfig,
    activating_control: MigrationActivatingControl,
    staged_receipt: MigrationStagedReceiptCandidate,
    prepared_intent: MigrationPreparedIntentCandidate,
    activating_transition: MigrationIntentActivatingTransition,
) -> MigrationIntentActivatingTransition:
    if not isinstance(
        activating_transition,
        MigrationIntentActivatingTransition,
    ):
        raise ContinuationCanonicalJsonError(
            "migration receipt binding requires an activating transition"
        )
    if not isinstance(activating_transition.successor_record, Mapping):
        raise ContinuationCanonicalJsonError(
            "migration activating transition is internally inconsistent"
        )
    expected = build_migration_intent_activating_transition(
        source_mapping=source_mapping,
        staged_config=staged_config,
        activating_control=activating_control,
        staged_receipt=staged_receipt,
        prepared_intent=prepared_intent,
        updated_at=activating_transition.successor_record.get("updated_at"),
    )
    if activating_transition != expected:
        raise ContinuationCanonicalJsonError(
            "migration activating transition is internally inconsistent"
        )
    return expected


def _validate_final_receipt_candidate(
    *,
    source_mapping: MigrationSourceSnapshotMapping,
    staged_config: MigrationStagedConfig,
    activating_control: MigrationActivatingControl,
    staged_receipt: MigrationStagedReceiptCandidate,
    final_receipt: MigrationFinalReceiptCandidate,
) -> MigrationFinalReceiptCandidate:
    if not isinstance(final_receipt, MigrationFinalReceiptCandidate):
        raise ContinuationCanonicalJsonError(
            "migration receipt binding requires a final receipt candidate"
        )
    if not isinstance(final_receipt.final_receipt_record, Mapping):
        raise ContinuationCanonicalJsonError(
            "migration final receipt candidate is internally inconsistent"
        )
    expected = build_migration_final_receipt_candidate(
        source_mapping=source_mapping,
        staged_config=staged_config,
        activating_control=activating_control,
        staged_receipt=staged_receipt,
        published_at=final_receipt.final_receipt_record.get("published_at"),
    )
    if final_receipt != expected:
        raise ContinuationCanonicalJsonError(
            "migration final receipt candidate is internally inconsistent"
        )
    return expected


def build_migration_intent_receipt_binding_transition(
    *,
    source_mapping: MigrationSourceSnapshotMapping,
    staged_config: MigrationStagedConfig,
    activating_control: MigrationActivatingControl,
    staged_receipt: MigrationStagedReceiptCandidate,
    prepared_intent: MigrationPreparedIntentCandidate,
    activating_transition: MigrationIntentActivatingTransition,
    final_receipt: MigrationFinalReceiptCandidate,
    updated_at: str,
) -> MigrationIntentReceiptBindingTransition:
    """Build the pure exact activating-to-receipt-bound intent pair."""

    activating = _validate_activating_transition(
        source_mapping=source_mapping,
        staged_config=staged_config,
        activating_control=activating_control,
        staged_receipt=staged_receipt,
        prepared_intent=prepared_intent,
        activating_transition=activating_transition,
    )
    receipt = _validate_final_receipt_candidate(
        source_mapping=source_mapping,
        staged_config=staged_config,
        activating_control=activating_control,
        staged_receipt=staged_receipt,
        final_receipt=final_receipt,
    )
    checked_updated_at = _require_timestamp(
        updated_at,
        label="migration receipt-bound intent updated_at",
    )
    successor = deepcopy(activating.successor_record)
    successor.update(
        revision=activating.successor_revision + 1,
        state="activating",
        receipt_digest=receipt.receipt_digest,
        record_digest="0" * 64,
        updated_at=checked_updated_at,
    )
    successor["record_digest"] = migration_record_digest(successor)
    checked_successor = _validate_transition_successor(
        successor,
        predecessor_record=activating.successor_record,
        state="activating",
        revision=activating.successor_revision + 1,
        receipt_digest=receipt.receipt_digest,
        label="migration receipt-bound intent successor",
    )
    return MigrationIntentReceiptBindingTransition(
        predecessor_record=deepcopy(activating.successor_record),
        predecessor_record_bytes=activating.successor_record_bytes,
        predecessor_record_digest=activating.successor_record_digest,
        predecessor_revision=activating.successor_revision,
        successor_record=deepcopy(checked_successor),
        successor_record_bytes=canonical_json_bytes(checked_successor),
        successor_record_digest=str(checked_successor["record_digest"]),
        successor_revision=int(checked_successor["revision"]),
        receipt_digest=receipt.receipt_digest,
    )


__all__ = [
    "MIGRATION_INTENT_SCHEMA_VERSION",
    "MIGRATION_RECORD_DOMAIN",
    "MIGRATION_RECORD_EXACT_FIELDS",
    "MIGRATION_RECORD_FIELDS",
    "MigrationIntentActivatingTransition",
    "MigrationIntentReceiptBindingTransition",
    "MigrationPreparedIntentCandidate",
    "build_migration_intent_activating_transition",
    "build_migration_intent_receipt_binding_transition",
    "build_migration_prepared_intent_candidate",
    "migration_record_digest",
    "validate_migration_prepared_intent_record",
]
