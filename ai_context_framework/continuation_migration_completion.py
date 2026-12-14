"""Pure Protocol v2 migration enabled-completion structural contracts.

This leaf rebuilds the validated migration chain and derives the exact
config, control, and intent successors for the final M3 completion prefix.
It performs no path resolution, locking, publication, CAS, or business write.
Structural validity never grants runtime authority.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any, Mapping

from ai_context_framework.continuation_migration import (
    MigrationActivatingControl,
    MigrationSourceSnapshotMapping,
    MigrationStagedConfig,
    MigrationStagedReceiptCandidate,
    build_migration_activating_control,
    build_migration_source_snapshot_mapping,
    build_migration_staged_config,
    build_migration_staged_receipt_candidate,
    migration_config_record_digest,
    migration_control_record_digest,
)
from ai_context_framework.continuation_migration_intent import (
    MigrationIntentActivatingTransition,
    MigrationIntentReceiptBindingTransition,
    MigrationPreparedIntentCandidate,
    build_migration_intent_activating_transition,
    build_migration_intent_receipt_binding_transition,
    build_migration_prepared_intent_candidate,
    migration_record_digest,
)
from ai_context_framework.continuation_migration_receipt import (
    MigrationFinalReceiptCandidate,
    build_migration_final_receipt_candidate,
)
from ai_context_framework.continuation_transaction_contracts import (
    ContinuationCanonicalJsonError,
    _require_timestamp,
    canonical_json_bytes,
)


@dataclass(frozen=True, slots=True)
class MigrationConfigEnabledTransition:
    """Exact staged-to-enabled config pair without CAS authority."""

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
    config_cas_authority_granted: bool = field(default=False, init=False)
    control_cas_authority_granted: bool = field(default=False, init=False)
    intent_cas_authority_granted: bool = field(default=False, init=False)
    migration_enable_authority_granted: bool = field(default=False, init=False)
    business_write_count: int = field(default=0, init=False)
    write_authority_granted: bool = field(default=False, init=False)


@dataclass(frozen=True, slots=True)
class MigrationControlEnabledTransition:
    """Exact activating-to-enabled control pair without CAS authority."""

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
    config_cas_authority_granted: bool = field(default=False, init=False)
    control_cas_authority_granted: bool = field(default=False, init=False)
    intent_cas_authority_granted: bool = field(default=False, init=False)
    migration_enable_authority_granted: bool = field(default=False, init=False)
    business_write_count: int = field(default=0, init=False)
    write_authority_granted: bool = field(default=False, init=False)


@dataclass(frozen=True, slots=True)
class MigrationIntentEnabledTransition:
    """Exact receipt-bound-to-enabled intent pair without CAS authority."""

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
    config_cas_authority_granted: bool = field(default=False, init=False)
    control_cas_authority_granted: bool = field(default=False, init=False)
    intent_cas_authority_granted: bool = field(default=False, init=False)
    migration_enable_authority_granted: bool = field(default=False, init=False)
    business_write_count: int = field(default=0, init=False)
    write_authority_granted: bool = field(default=False, init=False)


@dataclass(frozen=True, slots=True)
class MigrationEnabledCompletionPlan:
    """Ordered zero-authority proposal for the final migration completion."""

    config_transition: MigrationConfigEnabledTransition
    control_transition: MigrationControlEnabledTransition
    intent_transition: MigrationIntentEnabledTransition
    receipt_digest: str
    transition_order: tuple[str, str, str] = field(
        default=("config", "control", "intent"),
        init=False,
    )
    state_lock_proven: bool = field(default=False, init=False)
    intent_revision_sequence_proven: bool = field(default=False, init=False)
    legacy_evidence_completeness_proven: bool = field(default=False, init=False)
    final_receipt_publication_proven: bool = field(default=False, init=False)
    durable_predecessors_proven: bool = field(default=False, init=False)
    durable_successors_proven: bool = field(default=False, init=False)
    config_cas_authority_granted: bool = field(default=False, init=False)
    control_cas_authority_granted: bool = field(default=False, init=False)
    intent_cas_authority_granted: bool = field(default=False, init=False)
    migration_enable_authority_granted: bool = field(default=False, init=False)
    business_write_count: int = field(default=0, init=False)
    write_authority_granted: bool = field(default=False, init=False)


def _validate_completion_chain(
    *,
    source_mapping: MigrationSourceSnapshotMapping,
    staged_config: MigrationStagedConfig,
    activating_control: MigrationActivatingControl,
    staged_receipt: MigrationStagedReceiptCandidate,
    prepared_intent: MigrationPreparedIntentCandidate,
    activating_transition: MigrationIntentActivatingTransition,
    final_receipt: MigrationFinalReceiptCandidate,
    receipt_binding_transition: MigrationIntentReceiptBindingTransition,
) -> tuple[
    MigrationSourceSnapshotMapping,
    MigrationStagedConfig,
    MigrationActivatingControl,
    MigrationStagedReceiptCandidate,
    MigrationPreparedIntentCandidate,
    MigrationIntentActivatingTransition,
    MigrationFinalReceiptCandidate,
    MigrationIntentReceiptBindingTransition,
]:
    if not isinstance(source_mapping, MigrationSourceSnapshotMapping):
        raise ContinuationCanonicalJsonError(
            "migration completion requires a source-snapshot mapping"
        )
    mapping = build_migration_source_snapshot_mapping(
        migration_id=source_mapping.migration_id,
        task_instance_id=source_mapping.task_instance_id,
        source_control=source_mapping.source_control,
    )
    if source_mapping != mapping:
        raise ContinuationCanonicalJsonError(
            "migration source-snapshot mapping is internally inconsistent"
        )

    if not isinstance(staged_config, MigrationStagedConfig):
        raise ContinuationCanonicalJsonError(
            "migration completion requires a staged config-v2 record"
        )
    config = build_migration_staged_config(source_mapping=mapping)
    if staged_config != config:
        raise ContinuationCanonicalJsonError(
            "migration staged config is internally inconsistent"
        )

    if not isinstance(activating_control, MigrationActivatingControl):
        raise ContinuationCanonicalJsonError(
            "migration completion requires an activating control-v2 record"
        )
    if not isinstance(activating_control.control_record, Mapping):
        raise ContinuationCanonicalJsonError(
            "migration activating control is internally inconsistent"
        )
    control = build_migration_activating_control(
        source_mapping=mapping,
        staged_config=config,
        updated_at=activating_control.control_record.get("updated_at"),
    )
    if activating_control != control:
        raise ContinuationCanonicalJsonError(
            "migration activating control is internally inconsistent"
        )

    if not isinstance(staged_receipt, MigrationStagedReceiptCandidate):
        raise ContinuationCanonicalJsonError(
            "migration completion requires a staged receipt candidate"
        )
    if not isinstance(staged_receipt.staged_receipt_record, Mapping):
        raise ContinuationCanonicalJsonError(
            "migration staged receipt candidate is internally inconsistent"
        )
    staged = build_migration_staged_receipt_candidate(
        source_mapping=mapping,
        staged_config=config,
        activating_control=control,
        legacy_writer_matrix_digest=staged_receipt.legacy_writer_matrix_digest,
        legacy_binary_manifest_digest=staged_receipt.legacy_binary_manifest_digest,
        published_at=staged_receipt.staged_receipt_record.get("published_at"),
    )
    if staged_receipt != staged:
        raise ContinuationCanonicalJsonError(
            "migration staged receipt candidate is internally inconsistent"
        )

    if not isinstance(prepared_intent, MigrationPreparedIntentCandidate):
        raise ContinuationCanonicalJsonError(
            "migration completion requires a prepared intent candidate"
        )
    if not isinstance(prepared_intent.intent_record, Mapping):
        raise ContinuationCanonicalJsonError(
            "migration prepared intent candidate is internally inconsistent"
        )
    prepared = build_migration_prepared_intent_candidate(
        source_mapping=mapping,
        staged_config=config,
        activating_control=control,
        staged_receipt=staged,
        revision=prepared_intent.revision,
        legacy_binary_manifest_locator=(
            prepared_intent.legacy_binary_manifest_locator
        ),
        updated_at=prepared_intent.intent_record.get("updated_at"),
    )
    if prepared_intent != prepared:
        raise ContinuationCanonicalJsonError(
            "migration prepared intent candidate is internally inconsistent"
        )

    if not isinstance(activating_transition, MigrationIntentActivatingTransition):
        raise ContinuationCanonicalJsonError(
            "migration completion requires an activating intent transition"
        )
    if not isinstance(activating_transition.successor_record, Mapping):
        raise ContinuationCanonicalJsonError(
            "migration activating intent transition is internally inconsistent"
        )
    activating = build_migration_intent_activating_transition(
        source_mapping=mapping,
        staged_config=config,
        activating_control=control,
        staged_receipt=staged,
        prepared_intent=prepared,
        updated_at=activating_transition.successor_record.get("updated_at"),
    )
    if activating_transition != activating:
        raise ContinuationCanonicalJsonError(
            "migration activating intent transition is internally inconsistent"
        )

    if not isinstance(final_receipt, MigrationFinalReceiptCandidate):
        raise ContinuationCanonicalJsonError(
            "migration completion requires a final receipt candidate"
        )
    if not isinstance(final_receipt.final_receipt_record, Mapping):
        raise ContinuationCanonicalJsonError(
            "migration final receipt candidate is internally inconsistent"
        )
    receipt = build_migration_final_receipt_candidate(
        source_mapping=mapping,
        staged_config=config,
        activating_control=control,
        staged_receipt=staged,
        published_at=final_receipt.final_receipt_record.get("published_at"),
    )
    if final_receipt != receipt:
        raise ContinuationCanonicalJsonError(
            "migration final receipt candidate is internally inconsistent"
        )

    if not isinstance(
        receipt_binding_transition,
        MigrationIntentReceiptBindingTransition,
    ):
        raise ContinuationCanonicalJsonError(
            "migration completion requires a receipt-binding intent transition"
        )
    if not isinstance(receipt_binding_transition.successor_record, Mapping):
        raise ContinuationCanonicalJsonError(
            "migration receipt-binding transition is internally inconsistent"
        )
    receipt_binding = build_migration_intent_receipt_binding_transition(
        source_mapping=mapping,
        staged_config=config,
        activating_control=control,
        staged_receipt=staged,
        prepared_intent=prepared,
        activating_transition=activating,
        final_receipt=receipt,
        updated_at=receipt_binding_transition.successor_record.get("updated_at"),
    )
    if receipt_binding_transition != receipt_binding:
        raise ContinuationCanonicalJsonError(
            "migration receipt-binding transition is internally inconsistent"
        )

    return (
        mapping,
        config,
        control,
        staged,
        prepared,
        activating,
        receipt,
        receipt_binding,
    )


def _config_enabled_transition(
    config: MigrationStagedConfig,
) -> MigrationConfigEnabledTransition:
    predecessor = deepcopy(config.config_record)
    successor = deepcopy(predecessor)
    successor.update(
        config_state="enabled",
        revision=int(predecessor["revision"]) + 1,
        record_digest="0" * 64,
    )
    successor["record_digest"] = migration_config_record_digest(successor)
    canonical_json_bytes(successor)
    return MigrationConfigEnabledTransition(
        predecessor_record=predecessor,
        predecessor_record_bytes=config.config_record_bytes,
        predecessor_record_digest=config.config_record_digest,
        predecessor_revision=int(predecessor["revision"]),
        successor_record=deepcopy(successor),
        successor_record_bytes=canonical_json_bytes(successor),
        successor_record_digest=str(successor["record_digest"]),
        successor_revision=int(successor["revision"]),
    )


def _control_enabled_transition(
    control: MigrationActivatingControl,
    *,
    receipt_digest: str,
    updated_at: str,
) -> MigrationControlEnabledTransition:
    checked_updated_at = _require_timestamp(
        updated_at,
        label="migration enabled control updated_at",
    )
    predecessor = deepcopy(control.control_record)
    successor = deepcopy(predecessor)
    successor.update(
        migration_state="enabled",
        migration_receipt_digest=receipt_digest,
        revision=int(predecessor["revision"]) + 1,
        record_digest="0" * 64,
        updated_at=checked_updated_at,
    )
    successor["record_digest"] = migration_control_record_digest(successor)
    canonical_json_bytes(successor)
    return MigrationControlEnabledTransition(
        predecessor_record=predecessor,
        predecessor_record_bytes=control.control_record_bytes,
        predecessor_record_digest=control.control_record_digest,
        predecessor_revision=int(predecessor["revision"]),
        successor_record=deepcopy(successor),
        successor_record_bytes=canonical_json_bytes(successor),
        successor_record_digest=str(successor["record_digest"]),
        successor_revision=int(successor["revision"]),
    )


def _intent_enabled_transition(
    receipt_binding: MigrationIntentReceiptBindingTransition,
    *,
    receipt_digest: str,
    updated_at: str,
) -> MigrationIntentEnabledTransition:
    checked_updated_at = _require_timestamp(
        updated_at,
        label="migration enabled intent updated_at",
    )
    predecessor = deepcopy(receipt_binding.successor_record)
    if predecessor.get("receipt_digest") != receipt_digest:
        raise ContinuationCanonicalJsonError(
            "migration enabled intent receipt does not match the final receipt"
        )
    successor = deepcopy(predecessor)
    successor.update(
        state="enabled",
        revision=int(predecessor["revision"]) + 1,
        record_digest="0" * 64,
        updated_at=checked_updated_at,
    )
    successor["record_digest"] = migration_record_digest(successor)
    canonical_json_bytes(successor)
    return MigrationIntentEnabledTransition(
        predecessor_record=predecessor,
        predecessor_record_bytes=receipt_binding.successor_record_bytes,
        predecessor_record_digest=receipt_binding.successor_record_digest,
        predecessor_revision=receipt_binding.successor_revision,
        successor_record=deepcopy(successor),
        successor_record_bytes=canonical_json_bytes(successor),
        successor_record_digest=str(successor["record_digest"]),
        successor_revision=int(successor["revision"]),
    )


def build_migration_enabled_completion_plan(
    *,
    source_mapping: MigrationSourceSnapshotMapping,
    staged_config: MigrationStagedConfig,
    activating_control: MigrationActivatingControl,
    staged_receipt: MigrationStagedReceiptCandidate,
    prepared_intent: MigrationPreparedIntentCandidate,
    activating_transition: MigrationIntentActivatingTransition,
    final_receipt: MigrationFinalReceiptCandidate,
    receipt_binding_transition: MigrationIntentReceiptBindingTransition,
    control_updated_at: str,
    intent_updated_at: str,
) -> MigrationEnabledCompletionPlan:
    """Build the ordered zero-authority config/control/intent completion plan."""

    (
        _mapping,
        config,
        control,
        _staged,
        _prepared,
        _activating,
        receipt,
        receipt_binding,
    ) = _validate_completion_chain(
        source_mapping=source_mapping,
        staged_config=staged_config,
        activating_control=activating_control,
        staged_receipt=staged_receipt,
        prepared_intent=prepared_intent,
        activating_transition=activating_transition,
        final_receipt=final_receipt,
        receipt_binding_transition=receipt_binding_transition,
    )
    config_transition = _config_enabled_transition(config)
    control_transition = _control_enabled_transition(
        control,
        receipt_digest=receipt.receipt_digest,
        updated_at=control_updated_at,
    )
    intent_transition = _intent_enabled_transition(
        receipt_binding,
        receipt_digest=receipt.receipt_digest,
        updated_at=intent_updated_at,
    )
    return MigrationEnabledCompletionPlan(
        config_transition=config_transition,
        control_transition=control_transition,
        intent_transition=intent_transition,
        receipt_digest=receipt.receipt_digest,
    )


__all__ = [
    "MigrationConfigEnabledTransition",
    "MigrationControlEnabledTransition",
    "MigrationEnabledCompletionPlan",
    "MigrationIntentEnabledTransition",
    "build_migration_enabled_completion_plan",
]
