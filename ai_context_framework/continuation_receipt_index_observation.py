"""Caller-locked exact-operation observation for Protocol v2 receipt indexes.

The caller must already hold the task state lock.  This module performs only
bounded exact-path reads for one deterministic operation, validates the clean
lookup-authority absence proof, and delegates pure entry assembly.  It never
acquires a lock, enumerates directories, writes files, publishes indexes, or
imports the transaction compatibility facade or command modules.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ai_context_framework.continuation_operation import (
    terminal_receipt_locator,
    validate_terminal_receipt,
)
from ai_context_framework.continuation_receipt_index import (
    CleanLookupAuthoritySnapshot,
    virtual_operation_key,
)
from ai_context_framework.continuation_receipt_index_collection import (
    RECEIPT_INDEX_OBSERVATION_STATES,
    ReceiptIndexOperationAssembly,
    assemble_receipt_index_operation_entries,
)
from ai_context_framework.continuation_transaction_contracts import (
    ContinuationCanonicalJsonError,
    ContinuationCasConflict,
    ContinuationImmutableConflict,
    ContinuationLookupIncomplete,
    ContinuationRequestInvalid,
    _require_safe_identity,
    validate_transaction_package,
)
from ai_context_framework.continuation_transaction_guard import (
    TRANSACTION_GUARD_LOCATOR,
    candidate_marker_locator,
    validate_candidate_marker,
    validate_lookup_authority,
    validate_transaction_guard,
)
from ai_context_framework.continuation_transaction_storage import (
    _observe_optional_canonical_record,
    _resolve_runtime_locator,
)


LOOKUP_AUTHORITY_LOCATOR = "lookup-authority.json"

ResolveRuntimeLocator = Callable[[Path, str], Path]
ObserveOptionalRecord = Callable[
    [Path, Callable[[Mapping[str, Any]], dict[str, Any]]],
    tuple[str, dict[str, Any] | None],
]
VerifyCancellationChain = Callable[[Path, Mapping[str, Any]], Any]
AssembleOperationEntries = Callable[..., ReceiptIndexOperationAssembly]

_DURABLE_OBSERVATION_ERRORS = (
    ContinuationLookupIncomplete,
    ContinuationCasConflict,
    ContinuationImmutableConflict,
    ContinuationCanonicalJsonError,
    ContinuationRequestInvalid,
    OSError,
)


@dataclass(frozen=True, slots=True)
class ReceiptIndexOperationObservation:
    """One caller-locked exact-operation snapshot.

    ``assembly.complete`` remains operation-local.  ``absence_proven`` is true
    only when the same lock snapshot also includes a fully validated clean
    lookup authority and the exact operation has no authoritative entries.
    """

    clean_authority_snapshot: CleanLookupAuthoritySnapshot | None
    assembly: ReceiptIndexOperationAssembly
    absence_proven: bool
    reason_codes: tuple[str, ...]


def _normalize_observation(
    observation: Any,
    *,
    label: str,
) -> tuple[str, Mapping[str, Any] | None]:
    if not isinstance(observation, tuple) or len(observation) != 2:
        raise ContinuationCanonicalJsonError(
            f"{label} observation must be a (state, record) tuple"
        )
    state, record = observation
    if state not in RECEIPT_INDEX_OBSERVATION_STATES:
        raise ContinuationCanonicalJsonError(f"{label} observation state is invalid")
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


def _observe_exact_record(
    runtime_root: Path,
    locator: str,
    validator: Callable[[Mapping[str, Any]], dict[str, Any]],
    *,
    label: str,
    resolve_runtime_locator: ResolveRuntimeLocator,
    observe_optional_canonical_record: ObserveOptionalRecord,
) -> tuple[str, Mapping[str, Any] | None]:
    try:
        path = resolve_runtime_locator(runtime_root, locator)
        observation = observe_optional_canonical_record(path, validator)
    except _DURABLE_OBSERVATION_ERRORS:
        return "unknown", None
    return _normalize_observation(observation, label=label)


def _deduplicate_reasons(reasons: list[str]) -> tuple[str, ...]:
    result: list[str] = []
    for reason in reasons:
        if reason not in result:
            result.append(reason)
    return tuple(result)


def _downgrade_unproven_absence(
    observation: tuple[str, Mapping[str, Any] | None],
    *,
    reason: str,
    reasons: list[str],
) -> tuple[str, Mapping[str, Any] | None]:
    if observation[0] == "verified_absent":
        reasons.append(reason)
        return "unknown", None
    return observation


def observe_receipt_index_operation_under_state_lock(
    runtime_root: Path,
    *,
    expected_task_instance_id: str,
    expected_operation_id: str,
    verify_lookup_guard_cancellation_chain: VerifyCancellationChain,
    resolve_runtime_locator: ResolveRuntimeLocator | None = None,
    observe_optional_canonical_record: ObserveOptionalRecord | None = None,
    assemble_operation_entries: AssembleOperationEntries | None = None,
) -> ReceiptIndexOperationObservation:
    """Read one exact operation while the caller holds the task state lock.

    Read order is frozen as lookup authority/cancellation chain, terminal
    receipt, candidate marker, marker-bound package, then the global live
    guard.  Clean authority is needed only to preserve verified absence; valid
    present records remain usable diagnostic evidence when authority is
    unavailable.
    """

    expected_task_instance_id = _require_safe_identity(
        expected_task_instance_id,
        label="expected receipt-index task_instance_id",
    )
    virtual_operation_key(expected_operation_id)
    runtime_root = Path(runtime_root)
    resolver = resolve_runtime_locator or _resolve_runtime_locator
    observer = observe_optional_canonical_record or _observe_optional_canonical_record
    assembler = assemble_operation_entries or assemble_receipt_index_operation_entries
    reasons: list[str] = []

    authority_state, authority = _observe_exact_record(
        runtime_root,
        LOOKUP_AUTHORITY_LOCATOR,
        validate_lookup_authority,
        label="lookup authority",
        resolve_runtime_locator=resolver,
        observe_optional_canonical_record=observer,
    )
    clean_authority_snapshot: CleanLookupAuthoritySnapshot | None = None
    if authority_state == "verified_absent":
        reasons.append("lookup_authority_missing")
    elif authority_state == "unknown":
        reasons.append("lookup_authority_unknown")
    else:
        assert authority is not None
        if authority["task_instance_id"] != expected_task_instance_id:
            reasons.append("lookup_authority_task_mismatch")
        elif authority["state"] != "clean" or authority["pending"] is not None:
            reasons.append("lookup_authority_not_clean")
        else:
            try:
                verify_lookup_guard_cancellation_chain(runtime_root, authority)
                clean_authority_snapshot = (
                    CleanLookupAuthoritySnapshot.from_verified_authority(authority)
                )
            except _DURABLE_OBSERVATION_ERRORS:
                reasons.append("lookup_authority_cancellation_chain_incomplete")

    receipt_locator = terminal_receipt_locator(expected_operation_id)
    receipt_observation = _observe_exact_record(
        runtime_root,
        receipt_locator,
        validate_terminal_receipt,
        label="terminal receipt",
        resolve_runtime_locator=resolver,
        observe_optional_canonical_record=observer,
    )

    marker_locator = candidate_marker_locator(expected_operation_id)
    marker_observation = _observe_exact_record(
        runtime_root,
        marker_locator,
        validate_candidate_marker,
        label="candidate marker",
        resolve_runtime_locator=resolver,
        observe_optional_canonical_record=observer,
    )
    package_observation: tuple[str, Mapping[str, Any] | None] = ("unknown", None)
    if marker_observation[0] == "present":
        marker = marker_observation[1]
        assert marker is not None
        if (
            marker.get("task_instance_id") != expected_task_instance_id
            or marker.get("operation_id") != expected_operation_id
        ):
            reasons.append("candidate_marker_identity_mismatch")
            marker_observation = "unknown", None
        else:
            package_locator = (
                f"transactions/{expected_operation_id}/package.json"
            )
            package_observation = _observe_exact_record(
                runtime_root,
                package_locator,
                validate_transaction_package,
                label="candidate package",
                resolve_runtime_locator=resolver,
                observe_optional_canonical_record=observer,
            )

    guard_observation = _observe_exact_record(
        runtime_root,
        TRANSACTION_GUARD_LOCATOR,
        validate_transaction_guard,
        label="transaction guard",
        resolve_runtime_locator=resolver,
        observe_optional_canonical_record=observer,
    )

    if clean_authority_snapshot is None:
        receipt_observation = _downgrade_unproven_absence(
            receipt_observation,
            reason="terminal_receipt_absence_unproven",
            reasons=reasons,
        )
        marker_observation = _downgrade_unproven_absence(
            marker_observation,
            reason="candidate_marker_absence_unproven",
            reasons=reasons,
        )
        guard_observation = _downgrade_unproven_absence(
            guard_observation,
            reason="transaction_guard_absence_unproven",
            reasons=reasons,
        )

    assembly = assembler(
        expected_task_instance_id=expected_task_instance_id,
        expected_operation_id=expected_operation_id,
        candidate_marker_observation=marker_observation,
        candidate_package_observation=package_observation,
        transaction_guard_observation=guard_observation,
        terminal_receipt_observation=receipt_observation,
    )
    absence_proven = (
        clean_authority_snapshot is not None
        and assembly.completeness == "complete"
        and not assembly.entries
    )
    return ReceiptIndexOperationObservation(
        clean_authority_snapshot=clean_authority_snapshot,
        assembly=assembly,
        absence_proven=absence_proven,
        reason_codes=_deduplicate_reasons(
            [*reasons, *assembly.reason_codes]
        ),
    )


__all__ = [
    "LOOKUP_AUTHORITY_LOCATOR",
    "ReceiptIndexOperationObservation",
    "observe_receipt_index_operation_under_state_lock",
]
