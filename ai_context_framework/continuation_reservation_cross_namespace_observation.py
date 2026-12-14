"""Caller-locked bounded guard and terminal-receipt observation.

The caller must already hold the task state lock and supply the original
reservation inventory/accounting and candidate-marker enumeration captured
under that same lock.  This module first rebuilds the pure bounded operation
seed union without I/O, then observes the singleton live guard once and each
union terminal-receipt locator once in canonical operation order.

It never enumerates terminal history, reads candidate packages or cleanup
records, acquires locks, writes files, grants capacity, or imports the
transaction compatibility facade or command modules.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ai_context_framework.continuation_operation import (
    terminal_receipt_locator,
    validate_terminal_receipt,
)
from ai_context_framework.continuation_receipt_index_candidate_enumeration import (
    ActiveCandidateMarkerEnumeration,
)
from ai_context_framework.continuation_receipt_index_projection import (
    build_terminal_receipt_index_entry,
    build_transaction_guard_index_entry,
)
from ai_context_framework.continuation_reservation_cross_namespace import (
    BoundedCrossNamespaceOperationSeedUnion,
    build_bounded_cross_namespace_operation_seed_union,
)
from ai_context_framework.continuation_reservation_enumeration import (
    ReservationNamespaceAccountingSnapshot,
    ReservationNamespaceInventory,
)
from ai_context_framework.continuation_transaction_contracts import (
    ContinuationCanonicalJsonError,
    ContinuationCasConflict,
    ContinuationImmutableConflict,
    ContinuationLookupIncomplete,
    ContinuationRequestInvalid,
)
from ai_context_framework.continuation_transaction_guard import (
    TRANSACTION_GUARD_LOCATOR,
    validate_candidate_marker,
    validate_transaction_guard,
)
from ai_context_framework.continuation_transaction_storage import (
    _observe_optional_canonical_record,
    _resolve_runtime_locator,
)


CROSS_NAMESPACE_ARTIFACT_OBSERVATION_STATES = frozenset(
    {"present", "verified_absent", "unknown", "third"}
)
CROSS_NAMESPACE_BOUNDED_OBSERVATION_STATES = frozenset(
    {"complete", "unknown", "third"}
)

ResolveRuntimeLocator = Callable[[Path, str], Path]
ObserveOptionalRecord = Callable[
    [Path, Callable[[Mapping[str, Any]], dict[str, Any]]],
    tuple[str, dict[str, Any] | None],
]
BuildOperationSeedUnion = Callable[..., BoundedCrossNamespaceOperationSeedUnion]
BuildGuardEntry = Callable[..., dict[str, Any]]
BuildReceiptEntry = Callable[..., dict[str, Any]]

_OPTIONAL_RECORD_STATES = frozenset({"present", "verified_absent", "unknown"})
_DURABLE_OBSERVATION_ERRORS = (
    ContinuationLookupIncomplete,
    ContinuationCasConflict,
    ContinuationImmutableConflict,
    ContinuationCanonicalJsonError,
    ContinuationRequestInvalid,
    OSError,
)


@dataclass(frozen=True, slots=True)
class CrossNamespaceLiveGuardObservation:
    """One singleton live-guard observation under the caller-held lock."""

    state: str
    operation_id: str | None
    record: dict[str, Any] | None
    index_entry: dict[str, Any] | None
    reason_codes: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class CrossNamespaceTerminalReceiptObservation:
    """One exact terminal-receipt observation for a bounded union operation."""

    operation_id: str
    locator: str
    state: str
    record: dict[str, Any] | None
    index_entry: dict[str, Any] | None
    reason_codes: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class CrossNamespaceGuardReceiptObservation:
    """Bounded read evidence that deliberately grants no global authority."""

    operation_seed_union: BoundedCrossNamespaceOperationSeedUnion
    live_guard: CrossNamespaceLiveGuardObservation
    receipt_observation_count: int
    receipts: tuple[CrossNamespaceTerminalReceiptObservation, ...]
    observation_state: str
    reason_codes: tuple[str, ...]
    namespace_completeness_proven: bool = field(default=False, init=False)
    fresh_capacity_admission_granted: bool = field(default=False, init=False)
    business_write_count: int = field(default=0, init=False)
    write_authority_granted: bool = field(default=False, init=False)


def _deduplicate_reasons(reasons: list[str]) -> tuple[str, ...]:
    result: list[str] = []
    for reason in reasons:
        if reason not in result:
            result.append(reason)
    return tuple(result)


def _normalize_optional_observation(
    value: Any,
    *,
    label: str,
) -> tuple[str, Mapping[str, Any] | None]:
    if not isinstance(value, tuple) or len(value) != 2:
        raise ContinuationCanonicalJsonError(
            f"{label} observation must be a (state, record) tuple"
        )
    state, record = value
    if state not in _OPTIONAL_RECORD_STATES:
        raise ContinuationCanonicalJsonError(
            f"{label} observation state is invalid"
        )
    if state == "present":
        if not isinstance(record, Mapping):
            raise ContinuationCanonicalJsonError(
                f"present {label} observation requires a record"
            )
    elif record is not None:
        raise ContinuationCanonicalJsonError(
            f"non-present {label} observation cannot carry a record"
        )
    return str(state), record


def _observe_exact_optional_record(
    runtime_root: Path,
    locator: str,
    validator: Callable[[Mapping[str, Any]], dict[str, Any]],
    *,
    label: str,
    resolve_runtime_locator: ResolveRuntimeLocator,
    observe_optional_canonical_record: ObserveOptionalRecord,
) -> tuple[str, dict[str, Any] | None]:
    try:
        path = resolve_runtime_locator(runtime_root, locator)
        raw_observation = observe_optional_canonical_record(path, validator)
    except _DURABLE_OBSERVATION_ERRORS:
        return "unknown", None

    state, raw_record = _normalize_optional_observation(
        raw_observation,
        label=label,
    )
    if state != "present":
        return state, None
    assert raw_record is not None
    try:
        checked = validator(raw_record)
    except ContinuationCanonicalJsonError:
        return "unknown", None
    return "present", checked


def _rebuild_operation_seed_union(
    *,
    expected_task_instance_id: str,
    reservation_inventory: ReservationNamespaceInventory,
    reservation_accounting_snapshot: ReservationNamespaceAccountingSnapshot,
    candidate_enumeration: ActiveCandidateMarkerEnumeration,
    build_operation_seed_union: BuildOperationSeedUnion | None,
) -> BoundedCrossNamespaceOperationSeedUnion:
    canonical = build_bounded_cross_namespace_operation_seed_union(
        expected_task_instance_id=expected_task_instance_id,
        reservation_inventory=reservation_inventory,
        reservation_accounting_snapshot=reservation_accounting_snapshot,
        candidate_enumeration=candidate_enumeration,
    )
    if build_operation_seed_union is None:
        return canonical
    supplied = build_operation_seed_union(
        expected_task_instance_id=expected_task_instance_id,
        reservation_inventory=reservation_inventory,
        reservation_accounting_snapshot=reservation_accounting_snapshot,
        candidate_enumeration=candidate_enumeration,
    )
    if not isinstance(supplied, BoundedCrossNamespaceOperationSeedUnion):
        raise ContinuationCanonicalJsonError(
            "cross-namespace operation-seed builder returned an invalid type"
        )
    if supplied != canonical:
        raise ContinuationCanonicalJsonError(
            "cross-namespace operation-seed builder returned noncanonical evidence"
        )
    return canonical


def _candidate_markers_by_operation(
    candidate_enumeration: ActiveCandidateMarkerEnumeration,
    *,
    expected_task_instance_id: str,
) -> dict[str, dict[str, Any]]:
    markers: dict[str, dict[str, Any]] = {}
    for operation_id, raw_marker in zip(
        candidate_enumeration.operation_ids,
        candidate_enumeration.markers,
        strict=True,
    ):
        marker = validate_candidate_marker(raw_marker)
        if marker["task_instance_id"] != expected_task_instance_id:
            raise ContinuationCanonicalJsonError(
                "candidate marker task identity conflicts during observation"
            )
        if marker["operation_id"] != operation_id:
            raise ContinuationCanonicalJsonError(
                "candidate marker operation identity conflicts during observation"
            )
        markers[operation_id] = marker
    return markers


def _validate_guard_entry_seam(
    guard: Mapping[str, Any],
    *,
    expected_task_instance_id: str,
    canonical_entry: Mapping[str, Any],
    build_guard_entry: BuildGuardEntry | None,
) -> dict[str, Any]:
    canonical = dict(canonical_entry)
    if build_guard_entry is None:
        return canonical
    supplied = build_guard_entry(
        guard,
        expected_task_instance_id=expected_task_instance_id,
    )
    if not isinstance(supplied, Mapping) or dict(supplied) != canonical:
        raise ContinuationCanonicalJsonError(
            "transaction-guard projection seam returned noncanonical evidence"
        )
    return canonical


def _validate_receipt_entry_seam(
    receipt: Mapping[str, Any],
    *,
    expected_task_instance_id: str,
    canonical_entry: Mapping[str, Any],
    build_receipt_entry: BuildReceiptEntry | None,
) -> dict[str, Any]:
    canonical = dict(canonical_entry)
    if build_receipt_entry is None:
        return canonical
    supplied = build_receipt_entry(
        receipt,
        expected_task_instance_id=expected_task_instance_id,
    )
    if not isinstance(supplied, Mapping) or dict(supplied) != canonical:
        raise ContinuationCanonicalJsonError(
            "terminal-receipt projection seam returned noncanonical evidence"
        )
    return canonical


def _observe_live_guard(
    runtime_root: Path,
    *,
    expected_task_instance_id: str,
    operation_seed_union: BoundedCrossNamespaceOperationSeedUnion,
    markers_by_operation: Mapping[str, Mapping[str, Any]],
    resolve_runtime_locator: ResolveRuntimeLocator,
    observe_optional_canonical_record: ObserveOptionalRecord,
    build_guard_entry: BuildGuardEntry | None,
) -> CrossNamespaceLiveGuardObservation:
    state, guard = _observe_exact_optional_record(
        runtime_root,
        TRANSACTION_GUARD_LOCATOR,
        validate_transaction_guard,
        label="transaction guard",
        resolve_runtime_locator=resolve_runtime_locator,
        observe_optional_canonical_record=observe_optional_canonical_record,
    )
    if state == "verified_absent":
        return CrossNamespaceLiveGuardObservation(
            state=state,
            operation_id=None,
            record=None,
            index_entry=None,
            reason_codes=(),
        )
    if state == "unknown":
        return CrossNamespaceLiveGuardObservation(
            state=state,
            operation_id=None,
            record=None,
            index_entry=None,
            reason_codes=("transaction_guard_unknown",),
        )

    assert guard is not None
    operation_id = str(guard["operation_id"])
    try:
        canonical_entry = build_transaction_guard_index_entry(
            guard,
            expected_task_instance_id=expected_task_instance_id,
        )
    except ContinuationCanonicalJsonError:
        return CrossNamespaceLiveGuardObservation(
            state="third",
            operation_id=operation_id,
            record=dict(guard),
            index_entry=None,
            reason_codes=("transaction_guard_identity_third",),
        )
    entry = _validate_guard_entry_seam(
        guard,
        expected_task_instance_id=expected_task_instance_id,
        canonical_entry=canonical_entry,
        build_guard_entry=build_guard_entry,
    )

    seeds_by_operation = {
        seed.operation_id: seed for seed in operation_seed_union.seeds
    }
    seed = seeds_by_operation.get(operation_id)
    if seed is None:
        return CrossNamespaceLiveGuardObservation(
            state="third",
            operation_id=operation_id,
            record=dict(guard),
            index_entry=entry,
            reason_codes=("transaction_guard_operation_unseeded",),
        )
    if not seed.candidate_marker_present:
        return CrossNamespaceLiveGuardObservation(
            state="third",
            operation_id=operation_id,
            record=dict(guard),
            index_entry=entry,
            reason_codes=("transaction_guard_candidate_missing",),
        )
    marker = markers_by_operation.get(operation_id)
    if marker is None:
        raise ContinuationCanonicalJsonError(
            "candidate marker evidence is missing for a candidate-backed seed"
        )
    if guard["transaction_epoch"] != marker["transaction_epoch"]:
        return CrossNamespaceLiveGuardObservation(
            state="third",
            operation_id=operation_id,
            record=dict(guard),
            index_entry=entry,
            reason_codes=("transaction_guard_epoch_mismatch",),
        )
    return CrossNamespaceLiveGuardObservation(
        state="present",
        operation_id=operation_id,
        record=dict(guard),
        index_entry=entry,
        reason_codes=(),
    )


def _observe_terminal_receipt(
    runtime_root: Path,
    operation_id: str,
    *,
    expected_task_instance_id: str,
    candidate_backed_operations: frozenset[str],
    resolve_runtime_locator: ResolveRuntimeLocator,
    observe_optional_canonical_record: ObserveOptionalRecord,
    build_receipt_entry: BuildReceiptEntry | None,
) -> CrossNamespaceTerminalReceiptObservation:
    locator = terminal_receipt_locator(operation_id)
    state, receipt = _observe_exact_optional_record(
        runtime_root,
        locator,
        validate_terminal_receipt,
        label="terminal receipt",
        resolve_runtime_locator=resolve_runtime_locator,
        observe_optional_canonical_record=observe_optional_canonical_record,
    )
    if state == "verified_absent":
        return CrossNamespaceTerminalReceiptObservation(
            operation_id=operation_id,
            locator=locator,
            state=state,
            record=None,
            index_entry=None,
            reason_codes=(),
        )
    if state == "unknown":
        return CrossNamespaceTerminalReceiptObservation(
            operation_id=operation_id,
            locator=locator,
            state=state,
            record=None,
            index_entry=None,
            reason_codes=("terminal_receipt_unknown",),
        )

    assert receipt is not None
    try:
        canonical_entry = build_terminal_receipt_index_entry(
            receipt,
            expected_task_instance_id=expected_task_instance_id,
        )
    except ContinuationCanonicalJsonError:
        return CrossNamespaceTerminalReceiptObservation(
            operation_id=operation_id,
            locator=locator,
            state="third",
            record=dict(receipt),
            index_entry=None,
            reason_codes=("terminal_receipt_identity_third",),
        )
    entry = _validate_receipt_entry_seam(
        receipt,
        expected_task_instance_id=expected_task_instance_id,
        canonical_entry=canonical_entry,
        build_receipt_entry=build_receipt_entry,
    )
    if entry["operation_id"] != operation_id:
        return CrossNamespaceTerminalReceiptObservation(
            operation_id=operation_id,
            locator=locator,
            state="third",
            record=dict(receipt),
            index_entry=entry,
            reason_codes=("terminal_receipt_operation_mismatch",),
        )
    if operation_id not in candidate_backed_operations:
        return CrossNamespaceTerminalReceiptObservation(
            operation_id=operation_id,
            locator=locator,
            state="third",
            record=dict(receipt),
            index_entry=entry,
            reason_codes=("terminal_receipt_candidate_missing",),
        )
    return CrossNamespaceTerminalReceiptObservation(
        operation_id=operation_id,
        locator=locator,
        state="present",
        record=dict(receipt),
        index_entry=entry,
        reason_codes=(),
    )


def observe_cross_namespace_guard_and_receipts_under_state_lock(
    runtime_root: Path,
    *,
    expected_task_instance_id: str,
    reservation_inventory: ReservationNamespaceInventory,
    reservation_accounting_snapshot: ReservationNamespaceAccountingSnapshot,
    candidate_enumeration: ActiveCandidateMarkerEnumeration,
    resolve_runtime_locator: ResolveRuntimeLocator | None = None,
    observe_optional_canonical_record: ObserveOptionalRecord | None = None,
    build_operation_seed_union: BuildOperationSeedUnion | None = None,
    build_guard_entry: BuildGuardEntry | None = None,
    build_receipt_entry: BuildReceiptEntry | None = None,
) -> CrossNamespaceGuardReceiptObservation:
    """Observe one guard and each bounded union receipt under the caller's lock.

    The operation union is rebuilt and validated before the first I/O.  The
    singleton guard is observed exactly once, followed by one exact receipt
    observation for each canonical union operation.  ``verified_absent`` is
    operation-local evidence under the supplied clean authority snapshot; it
    never proves global retained-receipt namespace completeness.
    """

    union = _rebuild_operation_seed_union(
        expected_task_instance_id=expected_task_instance_id,
        reservation_inventory=reservation_inventory,
        reservation_accounting_snapshot=reservation_accounting_snapshot,
        candidate_enumeration=candidate_enumeration,
        build_operation_seed_union=build_operation_seed_union,
    )
    markers_by_operation = _candidate_markers_by_operation(
        candidate_enumeration,
        expected_task_instance_id=union.task_instance_id,
    )
    runtime_root = Path(runtime_root)
    resolver = resolve_runtime_locator or _resolve_runtime_locator
    observer = observe_optional_canonical_record or _observe_optional_canonical_record

    live_guard = _observe_live_guard(
        runtime_root,
        expected_task_instance_id=union.task_instance_id,
        operation_seed_union=union,
        markers_by_operation=markers_by_operation,
        resolve_runtime_locator=resolver,
        observe_optional_canonical_record=observer,
        build_guard_entry=build_guard_entry,
    )
    candidate_backed_operations = frozenset(union.candidate_operation_ids)
    receipts = tuple(
        _observe_terminal_receipt(
            runtime_root,
            operation_id,
            expected_task_instance_id=union.task_instance_id,
            candidate_backed_operations=candidate_backed_operations,
            resolve_runtime_locator=resolver,
            observe_optional_canonical_record=observer,
            build_receipt_entry=build_receipt_entry,
        )
        for operation_id in union.operation_ids
    )

    artifact_states = [live_guard.state, *(receipt.state for receipt in receipts)]
    if "third" in artifact_states:
        observation_state = "third"
    elif "unknown" in artifact_states:
        observation_state = "unknown"
    else:
        observation_state = "complete"
    if observation_state not in CROSS_NAMESPACE_BOUNDED_OBSERVATION_STATES:
        raise AssertionError("bounded observation state escaped the frozen domain")

    reasons = [*live_guard.reason_codes]
    for receipt in receipts:
        reasons.extend(receipt.reason_codes)
    return CrossNamespaceGuardReceiptObservation(
        operation_seed_union=union,
        live_guard=live_guard,
        receipt_observation_count=len(receipts),
        receipts=receipts,
        observation_state=observation_state,
        reason_codes=_deduplicate_reasons(reasons),
    )


__all__ = [
    "CROSS_NAMESPACE_ARTIFACT_OBSERVATION_STATES",
    "CROSS_NAMESPACE_BOUNDED_OBSERVATION_STATES",
    "CrossNamespaceGuardReceiptObservation",
    "CrossNamespaceLiveGuardObservation",
    "CrossNamespaceTerminalReceiptObservation",
    "observe_cross_namespace_guard_and_receipts_under_state_lock",
]
