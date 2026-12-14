"""Pure exact-operation assembly for Protocol v2 receipt-index entries.

The caller supplies already-observed candidate, package, live-guard, and
terminal-receipt evidence for one deterministic operation.  This module only
combines those observations into validated typed entries.  It performs no
I/O, enumeration, locking, shard aggregation, publication, or repair.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from ai_context_framework.continuation_receipt_index import (
    validate_receipt_index_entry,
    virtual_operation_key,
)
from ai_context_framework.continuation_receipt_index_projection import (
    build_candidate_package_index_entry,
    build_terminal_receipt_index_entry,
    build_transaction_guard_index_entry,
)
from ai_context_framework.continuation_transaction_contracts import (
    ContinuationCanonicalJsonError,
    _require_safe_identity,
)


RECEIPT_INDEX_OBSERVATION_STATES = frozenset(
    {"present", "verified_absent", "unknown"}
)
RECEIPT_INDEX_OPERATION_COMPLETENESS = frozenset(
    {"complete", "partial", "unknown"}
)

_COMPLETENESS_RANK = {"complete": 0, "partial": 1, "unknown": 2}


@dataclass(frozen=True, slots=True)
class ReceiptIndexOperationAssembly:
    """Validated no-scan evidence for one deterministic operation.

    ``complete`` is operation-local only.  It does not prove a receipt-index
    shard complete because this assembler never enumerates candidate markers,
    terminal history, or any covered virtual-key range.
    """

    operation_id: str
    completeness: str
    entries: tuple[dict[str, Any], ...]
    reason_codes: tuple[str, ...]
    seed_operation_ids: tuple[str, ...]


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


def _entry_sort_key(entry: Mapping[str, Any]) -> tuple[str, str, str]:
    return (
        str(entry["record_locator"]),
        str(entry["entry_type"]),
        str(entry["operation_id"]),
    )


def _finalize_entries(entries: list[Mapping[str, Any]]) -> tuple[dict[str, Any], ...]:
    normalized = [validate_receipt_index_entry(entry) for entry in entries]
    normalized.sort(key=_entry_sort_key)

    locators = [entry["record_locator"] for entry in normalized]
    if len(locators) != len(set(locators)):
        raise ContinuationCanonicalJsonError(
            "receipt-index operation assembly contains duplicate record locators"
        )
    typed_operations = [
        (entry["entry_type"], entry["operation_id"]) for entry in normalized
    ]
    if len(typed_operations) != len(set(typed_operations)):
        raise ContinuationCanonicalJsonError(
            "receipt-index operation assembly repeats an entry type for one operation"
        )
    return tuple(normalized)


def assemble_receipt_index_operation_entries(
    *,
    expected_task_instance_id: str,
    expected_operation_id: str,
    candidate_marker_observation: Any,
    candidate_package_observation: Any,
    transaction_guard_observation: Any,
    terminal_receipt_observation: Any,
) -> ReceiptIndexOperationAssembly:
    """Assemble already-observed exact evidence without scanning storage.

    Unknown evidence outranks a known partial prefix, which outranks complete
    evidence.  Independently validated entries are retained even when another
    namespace is incomplete so repair and diagnostics can use the proven
    subset without treating it as an absence proof.
    """

    expected_task_instance_id = _require_safe_identity(
        expected_task_instance_id,
        label="expected receipt-index task_instance_id",
    )
    virtual_operation_key(expected_operation_id)

    marker_state, marker = _normalize_observation(
        candidate_marker_observation,
        label="candidate marker",
    )
    package_state, package = _normalize_observation(
        candidate_package_observation,
        label="candidate package",
    )
    guard_state, guard = _normalize_observation(
        transaction_guard_observation,
        label="transaction guard",
    )
    receipt_state, receipt = _normalize_observation(
        terminal_receipt_observation,
        label="terminal receipt",
    )

    completeness = "complete"
    reason_codes: list[str] = []
    entries: list[Mapping[str, Any]] = []
    seed_operation_ids: set[str] = set()

    def degrade(target: str, reason: str) -> None:
        nonlocal completeness
        if _COMPLETENESS_RANK[target] > _COMPLETENESS_RANK[completeness]:
            completeness = target
        if reason not in reason_codes:
            reason_codes.append(reason)

    if marker_state == "unknown":
        degrade("unknown", "candidate_marker_unknown")
    elif marker_state == "present":
        assert marker is not None
        marker_operation_id = marker.get("operation_id")
        if marker_operation_id != expected_operation_id:
            degrade("unknown", "candidate_operation_mismatch")
        elif package_state == "verified_absent":
            degrade("partial", "candidate_package_missing")
        elif package_state == "unknown":
            degrade("unknown", "candidate_package_unknown")
        else:
            assert package is not None
            try:
                candidate_entry = build_candidate_package_index_entry(
                    marker,
                    package,
                    expected_task_instance_id=expected_task_instance_id,
                )
            except ContinuationCanonicalJsonError:
                degrade("unknown", "candidate_package_invalid")
            else:
                if candidate_entry["operation_id"] != expected_operation_id:
                    degrade("unknown", "candidate_operation_mismatch")
                else:
                    entries.append(candidate_entry)

    if guard_state == "unknown":
        degrade("unknown", "transaction_guard_unknown")
    elif guard_state == "present":
        assert guard is not None
        try:
            guard_entry = build_transaction_guard_index_entry(
                guard,
                expected_task_instance_id=expected_task_instance_id,
            )
        except ContinuationCanonicalJsonError:
            degrade("unknown", "transaction_guard_invalid")
        else:
            if guard_entry["operation_id"] == expected_operation_id:
                entries.append(guard_entry)
            else:
                seed_operation_ids.add(guard_entry["operation_id"])

    if receipt_state == "unknown":
        degrade("unknown", "terminal_receipt_unknown")
    elif receipt_state == "present":
        assert receipt is not None
        try:
            receipt_entry = build_terminal_receipt_index_entry(
                receipt,
                expected_task_instance_id=expected_task_instance_id,
            )
        except ContinuationCanonicalJsonError:
            degrade("unknown", "terminal_receipt_invalid")
        else:
            if receipt_entry["operation_id"] != expected_operation_id:
                degrade("unknown", "terminal_receipt_operation_mismatch")
            else:
                entries.append(receipt_entry)

    if completeness not in RECEIPT_INDEX_OPERATION_COMPLETENESS:
        raise AssertionError("receipt-index operation completeness escaped frozen domain")
    return ReceiptIndexOperationAssembly(
        operation_id=expected_operation_id,
        completeness=completeness,
        entries=_finalize_entries(entries),
        reason_codes=tuple(reason_codes),
        seed_operation_ids=tuple(sorted(seed_operation_ids)),
    )


__all__ = [
    "RECEIPT_INDEX_OBSERVATION_STATES",
    "RECEIPT_INDEX_OPERATION_COMPLETENESS",
    "ReceiptIndexOperationAssembly",
    "assemble_receipt_index_operation_entries",
]
