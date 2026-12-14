"""Caller-locked read-only migration completion prefix observation.

The caller binds each zero-argument observer to one durable protocol role and
holds the task state lock for the whole call.  This leaf first rebuilds the
known completion plan, then observes final receipt, config, control, and intent
exactly once in that order.  It performs no path resolution, publication, CAS,
or business write, and an exact observation never grants runtime authority.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from ai_context_framework.continuation_migration import (
    MigrationActivatingControl,
    MigrationSourceSnapshotMapping,
    MigrationStagedConfig,
    MigrationStagedReceiptCandidate,
)
from ai_context_framework.continuation_migration_completion import (
    MigrationControlEnabledTransition,
    MigrationEnabledCompletionPlan,
    MigrationIntentEnabledTransition,
    build_migration_enabled_completion_plan,
)
from ai_context_framework.continuation_migration_intent import (
    MigrationIntentActivatingTransition,
    MigrationIntentReceiptBindingTransition,
    MigrationPreparedIntentCandidate,
)
from ai_context_framework.continuation_migration_receipt import (
    MigrationFinalReceiptCandidate,
)
from ai_context_framework.continuation_transaction_contracts import (
    ContinuationCanonicalJsonError,
    canonical_json_bytes,
)


MIGRATION_COMPLETION_OBSERVATION_STATES = frozenset(
    {"present", "verified_absent", "unknown"}
)
MIGRATION_COMPLETION_PREFIX_STATES = frozenset(
    {
        "receipt_bound",
        "config_enabled",
        "control_enabled",
        "enabled",
        "third",
        "unknown",
    }
)

ObserveMigrationCompletionRecord = Callable[
    [],
    tuple[str, Mapping[str, Any] | None, bytes | None],
]


@dataclass(frozen=True, slots=True)
class MigrationCompletionRecordObservation:
    """One role-bound observation with its exact canonical payload retained."""

    role: str
    observation_state: str
    classification: str
    record: dict[str, Any] | None
    record_bytes: bytes | None


@dataclass(frozen=True, slots=True)
class MigrationEnabledCompletionObservation:
    """Read-only completion prefix with every mutation authority closed."""

    final_receipt: MigrationCompletionRecordObservation
    config: MigrationCompletionRecordObservation
    control: MigrationCompletionRecordObservation
    intent: MigrationCompletionRecordObservation
    prefix_state: str
    observation_order: tuple[str, str, str, str] = field(
        default=("final_receipt", "config", "control", "intent"),
        init=False,
    )
    state_lock_proven: bool = field(default=False, init=False)
    production_locator_authority_proven: bool = field(default=False, init=False)
    intent_revision_sequence_proven: bool = field(default=False, init=False)
    legacy_evidence_completeness_proven: bool = field(default=False, init=False)
    final_receipt_publication_proven: bool = field(default=False, init=False)
    protocol_completeness_proven: bool = field(default=False, init=False)
    durable_current_bytes_proven: bool = field(default=False, init=False)
    config_cas_authority_granted: bool = field(default=False, init=False)
    control_cas_authority_granted: bool = field(default=False, init=False)
    intent_cas_authority_granted: bool = field(default=False, init=False)
    migration_enable_authority_granted: bool = field(default=False, init=False)
    already_enabled_proven: bool = field(default=False, init=False)
    business_write_count: int = field(default=0, init=False)
    write_authority_granted: bool = field(default=False, init=False)


def _validate_completion_plan(
    *,
    source_mapping: MigrationSourceSnapshotMapping,
    staged_config: MigrationStagedConfig,
    activating_control: MigrationActivatingControl,
    staged_receipt: MigrationStagedReceiptCandidate,
    prepared_intent: MigrationPreparedIntentCandidate,
    activating_transition: MigrationIntentActivatingTransition,
    final_receipt: MigrationFinalReceiptCandidate,
    receipt_binding_transition: MigrationIntentReceiptBindingTransition,
    completion_plan: MigrationEnabledCompletionPlan,
) -> MigrationEnabledCompletionPlan:
    if not isinstance(completion_plan, MigrationEnabledCompletionPlan):
        raise ContinuationCanonicalJsonError(
            "migration completion observation requires a completion plan"
        )
    if not isinstance(
        completion_plan.control_transition,
        MigrationControlEnabledTransition,
    ) or not isinstance(completion_plan.control_transition.successor_record, Mapping):
        raise ContinuationCanonicalJsonError(
            "migration completion control transition is internally inconsistent"
        )
    if not isinstance(
        completion_plan.intent_transition,
        MigrationIntentEnabledTransition,
    ) or not isinstance(completion_plan.intent_transition.successor_record, Mapping):
        raise ContinuationCanonicalJsonError(
            "migration completion intent transition is internally inconsistent"
        )
    expected = build_migration_enabled_completion_plan(
        source_mapping=source_mapping,
        staged_config=staged_config,
        activating_control=activating_control,
        staged_receipt=staged_receipt,
        prepared_intent=prepared_intent,
        activating_transition=activating_transition,
        final_receipt=final_receipt,
        receipt_binding_transition=receipt_binding_transition,
        control_updated_at=completion_plan.control_transition.successor_record.get(
            "updated_at"
        ),
        intent_updated_at=completion_plan.intent_transition.successor_record.get(
            "updated_at"
        ),
    )
    if completion_plan != expected:
        raise ContinuationCanonicalJsonError(
            "migration enabled completion plan is internally inconsistent"
        )
    return expected


def _normalize_observation(
    value: object,
    *,
    role: str,
) -> tuple[str, dict[str, Any] | None, bytes | None]:
    if not isinstance(value, tuple) or len(value) != 3:
        raise ContinuationCanonicalJsonError(
            f"migration {role} observer must return a three-item tuple"
        )
    state, record, record_bytes = value
    if (
        not isinstance(state, str)
        or state not in MIGRATION_COMPLETION_OBSERVATION_STATES
    ):
        raise ContinuationCanonicalJsonError(
            f"migration {role} observation state is invalid"
        )
    if state != "present":
        if record is not None or record_bytes is not None:
            raise ContinuationCanonicalJsonError(
                f"migration {role} non-present observation must not include payload"
            )
        return str(state), None, None

    if not isinstance(record, Mapping) or type(record_bytes) is not bytes:
        raise ContinuationCanonicalJsonError(
            f"migration {role} present observation requires record and bytes"
        )
    normalized = deepcopy(dict(record))
    if canonical_json_bytes(normalized) != record_bytes:
        raise ContinuationCanonicalJsonError(
            f"migration {role} observation record and bytes are inconsistent"
        )
    return "present", normalized, record_bytes


def _receipt_observation(
    value: object,
    *,
    expected_record: Mapping[str, Any],
    expected_bytes: bytes,
) -> MigrationCompletionRecordObservation:
    state, record, record_bytes = _normalize_observation(
        value,
        role="final receipt",
    )
    if state == "unknown":
        classification = "unknown"
    elif state == "present" and record == expected_record and record_bytes == expected_bytes:
        classification = "exact"
    else:
        classification = "third"
    return MigrationCompletionRecordObservation(
        role="final_receipt",
        observation_state=state,
        classification=classification,
        record=None if record is None else deepcopy(record),
        record_bytes=record_bytes,
    )


def _mutable_observation(
    value: object,
    *,
    role: str,
    predecessor_record: Mapping[str, Any],
    predecessor_bytes: bytes,
    successor_record: Mapping[str, Any],
    successor_bytes: bytes,
) -> MigrationCompletionRecordObservation:
    state, record, record_bytes = _normalize_observation(value, role=role)
    if state == "unknown":
        classification = "unknown"
    elif (
        state == "present"
        and record == predecessor_record
        and record_bytes == predecessor_bytes
    ):
        classification = "expected"
    elif (
        state == "present"
        and record == successor_record
        and record_bytes == successor_bytes
    ):
        classification = "successor"
    else:
        classification = "third"
    return MigrationCompletionRecordObservation(
        role=role,
        observation_state=state,
        classification=classification,
        record=None if record is None else deepcopy(record),
        record_bytes=record_bytes,
    )


_LEGAL_PREFIXES = {
    "receipt_bound": ("exact", "expected", "expected", "expected"),
    "config_enabled": ("exact", "successor", "expected", "expected"),
    "control_enabled": ("exact", "successor", "successor", "expected"),
    "enabled": ("exact", "successor", "successor", "successor"),
}


def _aggregate_prefix(
    final_receipt: MigrationCompletionRecordObservation,
    config: MigrationCompletionRecordObservation,
    control: MigrationCompletionRecordObservation,
    intent: MigrationCompletionRecordObservation,
) -> str:
    classifications = (
        final_receipt.classification,
        config.classification,
        control.classification,
        intent.classification,
    )
    if "third" in classifications:
        return "third"

    compatible = [
        prefix
        for prefix, pattern in _LEGAL_PREFIXES.items()
        if all(
            actual == "unknown" or actual == expected
            for actual, expected in zip(classifications, pattern, strict=True)
        )
    ]
    if not compatible:
        return "third"
    if "unknown" in classifications:
        return "unknown"
    if len(compatible) != 1:
        raise ContinuationCanonicalJsonError(
            "migration completion prefix classification is ambiguous"
        )
    return compatible[0]


def observe_migration_enabled_completion_under_state_lock(
    *,
    source_mapping: MigrationSourceSnapshotMapping,
    staged_config: MigrationStagedConfig,
    activating_control: MigrationActivatingControl,
    staged_receipt: MigrationStagedReceiptCandidate,
    prepared_intent: MigrationPreparedIntentCandidate,
    activating_transition: MigrationIntentActivatingTransition,
    final_receipt: MigrationFinalReceiptCandidate,
    receipt_binding_transition: MigrationIntentReceiptBindingTransition,
    completion_plan: MigrationEnabledCompletionPlan,
    observe_final_receipt: ObserveMigrationCompletionRecord,
    observe_config: ObserveMigrationCompletionRecord,
    observe_control: ObserveMigrationCompletionRecord,
    observe_intent: ObserveMigrationCompletionRecord,
) -> MigrationEnabledCompletionObservation:
    """Observe one known completion plan without path, lock, or write authority.

    The caller must hold the task state lock and bind each zero-argument seam to
    its durable protocol role.  The plan is rebuilt before the first observer
    call.  Observers are then invoked exactly once in final-receipt, config,
    control, intent order, preserving the same-read record and canonical bytes.
    """

    plan = _validate_completion_plan(
        source_mapping=source_mapping,
        staged_config=staged_config,
        activating_control=activating_control,
        staged_receipt=staged_receipt,
        prepared_intent=prepared_intent,
        activating_transition=activating_transition,
        final_receipt=final_receipt,
        receipt_binding_transition=receipt_binding_transition,
        completion_plan=completion_plan,
    )
    observers = {
        "final_receipt": observe_final_receipt,
        "config": observe_config,
        "control": observe_control,
        "intent": observe_intent,
    }
    for role, observer in observers.items():
        if not callable(observer):
            raise ContinuationCanonicalJsonError(
                f"migration {role} observer must be callable"
            )

    expected_receipt_record = deepcopy(final_receipt.final_receipt_record)
    expected_receipt_bytes = final_receipt.final_receipt_record_bytes
    config_predecessor_record = deepcopy(
        plan.config_transition.predecessor_record
    )
    config_predecessor_bytes = plan.config_transition.predecessor_record_bytes
    config_successor_record = deepcopy(plan.config_transition.successor_record)
    config_successor_bytes = plan.config_transition.successor_record_bytes
    control_predecessor_record = deepcopy(
        plan.control_transition.predecessor_record
    )
    control_predecessor_bytes = plan.control_transition.predecessor_record_bytes
    control_successor_record = deepcopy(plan.control_transition.successor_record)
    control_successor_bytes = plan.control_transition.successor_record_bytes
    intent_predecessor_record = deepcopy(
        plan.intent_transition.predecessor_record
    )
    intent_predecessor_bytes = plan.intent_transition.predecessor_record_bytes
    intent_successor_record = deepcopy(plan.intent_transition.successor_record)
    intent_successor_bytes = plan.intent_transition.successor_record_bytes

    receipt_observation = _receipt_observation(
        observe_final_receipt(),
        expected_record=expected_receipt_record,
        expected_bytes=expected_receipt_bytes,
    )
    config_observation = _mutable_observation(
        observe_config(),
        role="config",
        predecessor_record=config_predecessor_record,
        predecessor_bytes=config_predecessor_bytes,
        successor_record=config_successor_record,
        successor_bytes=config_successor_bytes,
    )
    control_observation = _mutable_observation(
        observe_control(),
        role="control",
        predecessor_record=control_predecessor_record,
        predecessor_bytes=control_predecessor_bytes,
        successor_record=control_successor_record,
        successor_bytes=control_successor_bytes,
    )
    intent_observation = _mutable_observation(
        observe_intent(),
        role="intent",
        predecessor_record=intent_predecessor_record,
        predecessor_bytes=intent_predecessor_bytes,
        successor_record=intent_successor_record,
        successor_bytes=intent_successor_bytes,
    )
    prefix_state = _aggregate_prefix(
        receipt_observation,
        config_observation,
        control_observation,
        intent_observation,
    )
    if prefix_state not in MIGRATION_COMPLETION_PREFIX_STATES:
        raise ContinuationCanonicalJsonError(
            "migration completion prefix classification is invalid"
        )
    return MigrationEnabledCompletionObservation(
        final_receipt=receipt_observation,
        config=config_observation,
        control=control_observation,
        intent=intent_observation,
        prefix_state=prefix_state,
    )


__all__ = [
    "MIGRATION_COMPLETION_OBSERVATION_STATES",
    "MIGRATION_COMPLETION_PREFIX_STATES",
    "MigrationCompletionRecordObservation",
    "MigrationEnabledCompletionObservation",
    "ObserveMigrationCompletionRecord",
    "observe_migration_enabled_completion_under_state_lock",
]
