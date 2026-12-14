"""Pure authoritative-record projections for Protocol v2 receipt indexes.

This module converts already-durable, independently validated Protocol v2
authorities into the frozen receipt-index typed-entry shape.  It performs no
I/O, directory enumeration, locking, publication, or repair and deliberately
does not import the transaction compatibility facade or command modules.
"""

from __future__ import annotations

from typing import Any, Mapping

from ai_context_framework.continuation_operation import (
    finalize_scope_id,
    operation_id,
    terminal_receipt_locator,
    validate_terminal_receipt,
)
from ai_context_framework.continuation_receipt_index import (
    validate_receipt_index_entry,
)
from ai_context_framework.continuation_transaction_contracts import (
    ContinuationCanonicalJsonError,
    _require_safe_identity,
    validate_transaction_package,
)
from ai_context_framework.continuation_transaction_guard import (
    TRANSACTION_GUARD_LOCATOR,
    validate_candidate_marker,
    validate_transaction_guard,
)


def build_candidate_package_index_entry(
    marker: Mapping[str, Any],
    package: Mapping[str, Any],
    *,
    expected_task_instance_id: str,
) -> dict[str, Any]:
    """Project one formal candidate marker and its exact package into an entry.

    The candidate marker is the formal-operation publication authority.  The
    receipt-index entry itself points at the immutable transaction package and
    uses the package digest.  A package that merely exists without a matching
    marker must therefore never produce an entry.
    """

    marker = validate_candidate_marker(marker)
    package = validate_transaction_package(package)
    expected_task_instance_id = _require_safe_identity(
        expected_task_instance_id,
        label="expected receipt-index task_instance_id",
    )

    if package["task_instance_id"] != expected_task_instance_id:
        raise ContinuationCanonicalJsonError(
            "candidate package task_instance_id does not match the expected task"
        )
    for field in (
        "task_instance_id",
        "operation_id",
        "transaction_epoch",
        "package_digest",
    ):
        if marker[field] != package[field]:
            raise ContinuationCanonicalJsonError(
                f"candidate marker {field} does not match transaction package"
            )

    deterministic_operation_id = operation_id(
        task_instance_id=package["task_instance_id"],
        lease_id=package["lease_id"],
        generation=package["generation"],
        client_request_id=package["client_request_id"],
    )
    if package["operation_id"] != deterministic_operation_id:
        raise ContinuationCanonicalJsonError(
            "candidate package operation_id does not match deterministic identity"
        )

    deterministic_scope_id = finalize_scope_id(
        task_instance_id=package["task_instance_id"],
        lease_id=package["lease_id"],
        generation=package["generation"],
    )
    if package["finalize_scope_id"] != deterministic_scope_id:
        raise ContinuationCanonicalJsonError(
            "candidate package finalize_scope_id does not match deterministic identity"
        )

    return validate_receipt_index_entry(
        {
            "entry_type": "candidate_package",
            "operation_id": package["operation_id"],
            "client_request_id": package["client_request_id"],
            "lease_id": package["lease_id"],
            "generation": package["generation"],
            "record_digest": package["package_digest"],
            "record_locator": (
                f"transactions/{package['operation_id']}/package.json"
            ),
        }
    )


def build_transaction_guard_index_entry(
    guard: Mapping[str, Any],
    *,
    expected_task_instance_id: str,
) -> dict[str, Any]:
    """Project one exact live transaction guard into a typed index entry.

    The live guard does not store ``task_instance_id`` directly.  The caller
    must therefore supply the independently verified task instance and this
    builder recomputes both deterministic identities from the guard's request,
    lease, and generation fields before exposing it to receipt-index coverage.
    """

    guard = validate_transaction_guard(guard)
    expected_task_instance_id = _require_safe_identity(
        expected_task_instance_id,
        label="expected receipt-index task_instance_id",
    )

    deterministic_operation_id = operation_id(
        task_instance_id=expected_task_instance_id,
        lease_id=guard["lease_id"],
        generation=guard["generation"],
        client_request_id=guard["client_request_id"],
    )
    if guard["operation_id"] != deterministic_operation_id:
        raise ContinuationCanonicalJsonError(
            "transaction guard operation_id does not match deterministic identity"
        )

    deterministic_scope_id = finalize_scope_id(
        task_instance_id=expected_task_instance_id,
        lease_id=guard["lease_id"],
        generation=guard["generation"],
    )
    if guard["finalize_scope_id"] != deterministic_scope_id:
        raise ContinuationCanonicalJsonError(
            "transaction guard finalize_scope_id does not match deterministic identity"
        )

    return validate_receipt_index_entry(
        {
            "entry_type": "transaction_guard",
            "operation_id": guard["operation_id"],
            "client_request_id": guard["client_request_id"],
            "lease_id": guard["lease_id"],
            "generation": guard["generation"],
            "record_digest": guard["guard_digest"],
            "record_locator": TRANSACTION_GUARD_LOCATOR,
        }
    )


def build_terminal_receipt_index_entry(
    receipt: Mapping[str, Any],
    *,
    expected_task_instance_id: str,
) -> dict[str, Any]:
    """Project one immutable terminal receipt into a typed index entry.

    Terminal receipts are historical authority independent of whether the
    candidate package remains available.  The builder therefore validates the
    receipt directly, binds it to the independently verified task instance,
    and recomputes both deterministic identities before exposing its digest
    and exact stable receipt locator to index coverage.
    """

    receipt = validate_terminal_receipt(receipt)
    expected_task_instance_id = _require_safe_identity(
        expected_task_instance_id,
        label="expected receipt-index task_instance_id",
    )

    if receipt["task_instance_id"] != expected_task_instance_id:
        raise ContinuationCanonicalJsonError(
            "terminal receipt task_instance_id does not match the expected task"
        )

    deterministic_operation_id = operation_id(
        task_instance_id=receipt["task_instance_id"],
        lease_id=receipt["lease_id"],
        generation=receipt["generation"],
        client_request_id=receipt["client_request_id"],
    )
    if receipt["operation_id"] != deterministic_operation_id:
        raise ContinuationCanonicalJsonError(
            "terminal receipt operation_id does not match deterministic identity"
        )

    deterministic_scope_id = finalize_scope_id(
        task_instance_id=receipt["task_instance_id"],
        lease_id=receipt["lease_id"],
        generation=receipt["generation"],
    )
    if receipt["finalize_scope_id"] != deterministic_scope_id:
        raise ContinuationCanonicalJsonError(
            "terminal receipt finalize_scope_id does not match deterministic identity"
        )

    return validate_receipt_index_entry(
        {
            "entry_type": "terminal_receipt",
            "operation_id": receipt["operation_id"],
            "client_request_id": receipt["client_request_id"],
            "lease_id": receipt["lease_id"],
            "generation": receipt["generation"],
            "record_digest": receipt["receipt_digest"],
            "record_locator": terminal_receipt_locator(receipt["operation_id"]),
        }
    )


__all__ = [
    "build_candidate_package_index_entry",
    "build_terminal_receipt_index_entry",
    "build_transaction_guard_index_entry",
]
 
