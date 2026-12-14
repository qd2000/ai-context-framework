"""Pure bounded operation seeds across reservation and candidate evidence.

The caller supplies already-validated, caller-locked reservation inventory,
clean-ledger accounting, and active-candidate marker enumeration.  This module
strictly revalidates those frozen values, recomputes every reservation-backed
operation identity, and returns a canonical distinct operation union capped at
64.  It performs no I/O, locking, guard or receipt observation, publication,
capacity admission, or compatibility-facade import.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from ai_context_framework.continuation_operation import operation_id
from ai_context_framework.continuation_receipt_index import (
    CleanLookupAuthoritySnapshot,
    virtual_operation_key,
)
from ai_context_framework.continuation_receipt_index_candidate_enumeration import (
    ACTIVE_CANDIDATE_SCAN_LIMIT,
    ActiveCandidateMarkerEnumeration,
    _validate_clean_authority_snapshot,
)
from ai_context_framework.continuation_reservation import (
    CHARGEABLE_RESERVATION_STATES,
    ReservationAccountingEntrySnapshot,
)
from ai_context_framework.continuation_reservation_enumeration import (
    RESERVATION_SCAN_LIMIT,
    ReservationNamespaceAccountingSnapshot,
    ReservationNamespaceInventory,
    _validate_reservation_namespace_inventory,
)
from ai_context_framework.continuation_transaction_contracts import (
    ContinuationCanonicalJsonError,
    ContinuationLookupIncomplete,
    _require_digest,
    _require_non_negative_integer,
    _require_safe_identity,
)
from ai_context_framework.continuation_transaction_guard import (
    candidate_marker_locator,
    validate_candidate_marker,
)


CROSS_NAMESPACE_OPERATION_SEED_LIMIT = 64


class OperationSeedUnionLimitExceeded(ContinuationLookupIncomplete):
    """The distinct reservation/candidate operation union contains a 65th seed."""

    error_code = "operation_seed_union_limit_exceeded"

    def __init__(
        self,
        *,
        limit: int = CROSS_NAMESPACE_OPERATION_SEED_LIMIT,
        observed_count: int = CROSS_NAMESPACE_OPERATION_SEED_LIMIT + 1,
    ) -> None:
        super().__init__(
            "cross-namespace operation seed union exceeds the frozen bounded limit"
        )
        self.limit = limit
        self.observed_count = observed_count


@dataclass(frozen=True, slots=True)
class CrossNamespaceOperationSeed:
    """One canonical distinct operation and its currently known seed sources."""

    operation_id: str
    reservation_ids: tuple[str, ...]
    reservation_states: tuple[str, ...]
    candidate_marker_present: bool


@dataclass(frozen=True, slots=True)
class BoundedCrossNamespaceOperationSeedUnion:
    """Pure bounded union that deliberately grants no completeness authority."""

    task_instance_id: str
    clean_authority_snapshot: CleanLookupAuthoritySnapshot
    reservation_accounting_snapshot: ReservationNamespaceAccountingSnapshot
    reservation_count: int
    candidate_count: int
    accounting_only_reservation_ids: tuple[str, ...]
    reservation_operation_ids: tuple[str, ...]
    candidate_operation_ids: tuple[str, ...]
    operation_count: int
    operation_ids: tuple[str, ...]
    seeds: tuple[CrossNamespaceOperationSeed, ...]
    namespace_completeness_proven: bool = field(default=False, init=False)
    fresh_capacity_admission_granted: bool = field(default=False, init=False)
    business_write_count: int = field(default=0, init=False)
    write_authority_granted: bool = field(default=False, init=False)


def _validate_zero_authority_fields(value: Any, *, label: str) -> None:
    if (
        value.namespace_completeness_proven is not False
        or value.fresh_capacity_admission_granted is not False
        or type(value.business_write_count) is not int
        or value.business_write_count != 0
        or value.write_authority_granted is not False
    ):
        raise ContinuationCanonicalJsonError(
            f"{label} cannot carry completeness, business-write, or write authority"
        )


def _entry_from_reservation(
    reservation: Mapping[str, Any],
) -> ReservationAccountingEntrySnapshot:
    return ReservationAccountingEntrySnapshot(
        reservation_id=reservation["reservation_id"],
        reservation_revision=reservation["revision"],
        state=reservation["state"],
        reserved_bytes=reservation["reserved_bytes"],
        resolution_extra_bytes=reservation["resolution_extra_bytes"],
        reservation_digest=reservation["reservation_digest"],
        operation_id=reservation["operation_id"],
        client_request_id=reservation["client_request_id"],
        lease_id=reservation["lease_id"],
        generation=reservation["generation"],
    )


def _validate_accounting_entry(
    value: Any,
    *,
    index: int,
) -> ReservationAccountingEntrySnapshot:
    if not isinstance(value, ReservationAccountingEntrySnapshot):
        raise ContinuationCanonicalJsonError(
            "reservation accounting snapshot entry type is invalid"
        )
    reservation_id = _require_safe_identity(
        value.reservation_id,
        label=f"reservation accounting entry {index} reservation_id",
    )
    reservation_revision = _require_non_negative_integer(
        value.reservation_revision,
        label=f"reservation accounting entry {index} reservation_revision",
    )
    if reservation_revision < 1:
        raise ContinuationCanonicalJsonError(
            "reservation accounting entry revision must be at least 1"
        )
    if value.state not in CHARGEABLE_RESERVATION_STATES:
        raise ContinuationCanonicalJsonError(
            "reservation accounting entry state is not chargeable"
        )
    reserved_bytes = _require_non_negative_integer(
        value.reserved_bytes,
        label=f"reservation accounting entry {index} reserved_bytes",
    )
    resolution_extra_bytes = _require_non_negative_integer(
        value.resolution_extra_bytes,
        label=f"reservation accounting entry {index} resolution_extra_bytes",
    )
    reservation_digest = _require_digest(
        value.reservation_digest,
        label=f"reservation accounting entry {index} reservation_digest",
    )
    operation_value = value.operation_id
    operation_identity = (
        None
        if operation_value is None
        else _require_safe_identity(
            operation_value,
            label=f"reservation accounting entry {index} operation_id",
        )
    )
    client_request_id = _require_safe_identity(
        value.client_request_id,
        label=f"reservation accounting entry {index} client_request_id",
    )
    lease_id = _require_safe_identity(
        value.lease_id,
        label=f"reservation accounting entry {index} lease_id",
    )
    generation = _require_non_negative_integer(
        value.generation,
        label=f"reservation accounting entry {index} generation",
    )
    return ReservationAccountingEntrySnapshot(
        reservation_id=reservation_id,
        reservation_revision=reservation_revision,
        state=value.state,
        reserved_bytes=reserved_bytes,
        resolution_extra_bytes=resolution_extra_bytes,
        reservation_digest=reservation_digest,
        operation_id=operation_identity,
        client_request_id=client_request_id,
        lease_id=lease_id,
        generation=generation,
    )


def _validate_reservation_accounting_snapshot(
    inventory: ReservationNamespaceInventory,
    snapshot: Any,
) -> tuple[ReservationNamespaceInventory, ReservationNamespaceAccountingSnapshot]:
    checked_inventory = _validate_reservation_namespace_inventory(inventory)
    if not isinstance(snapshot, ReservationNamespaceAccountingSnapshot):
        raise ContinuationCanonicalJsonError(
            "operation seed union requires ReservationNamespaceAccountingSnapshot"
        )
    _validate_zero_authority_fields(snapshot, label="reservation accounting snapshot")

    task_instance_id = _require_safe_identity(
        snapshot.task_instance_id,
        label="reservation accounting snapshot task_instance_id",
    )
    if task_instance_id != checked_inventory.task_instance_id:
        raise ContinuationCanonicalJsonError(
            "reservation accounting snapshot task identity conflicts with inventory"
        )
    reservation_count = _require_non_negative_integer(
        snapshot.reservation_count,
        label="reservation accounting snapshot reservation_count",
    )
    if (
        reservation_count != checked_inventory.reservation_count
        or reservation_count > RESERVATION_SCAN_LIMIT
    ):
        raise ContinuationCanonicalJsonError(
            "reservation accounting snapshot count conflicts with inventory"
        )
    for label, value in (
        ("chargeable_reservation_ids", snapshot.chargeable_reservation_ids),
        ("released_reservation_ids", snapshot.released_reservation_ids),
        ("ledger_reservation_ids", snapshot.ledger_reservation_ids),
        ("entries", snapshot.entries),
    ):
        if not isinstance(value, tuple):
            raise ContinuationCanonicalJsonError(
                f"reservation accounting snapshot {label} must be a tuple"
            )

    records_by_id = dict(
        zip(
            checked_inventory.reservation_ids,
            checked_inventory.reservation_records,
            strict=True,
        )
    )
    expected_chargeable_ids = tuple(
        reservation_id
        for reservation_id in checked_inventory.reservation_ids
        if records_by_id[reservation_id]["state"] in CHARGEABLE_RESERVATION_STATES
    )
    expected_released_ids = tuple(
        reservation_id
        for reservation_id in checked_inventory.reservation_ids
        if records_by_id[reservation_id]["state"] == "released"
    )
    if snapshot.chargeable_reservation_ids != expected_chargeable_ids:
        raise ContinuationCanonicalJsonError(
            "reservation accounting chargeable identities conflict with inventory"
        )
    if snapshot.released_reservation_ids != expected_released_ids:
        raise ContinuationCanonicalJsonError(
            "reservation accounting released identities conflict with inventory"
        )

    ledger_ids = tuple(
        _require_safe_identity(
            reservation_id,
            label=f"reservation accounting ledger identity {index}",
        )
        for index, reservation_id in enumerate(snapshot.ledger_reservation_ids)
    )
    if len(ledger_ids) != len(set(ledger_ids)):
        raise ContinuationCanonicalJsonError(
            "reservation accounting ledger identities are not unique"
        )
    if set(ledger_ids) != set(expected_chargeable_ids):
        raise ContinuationCanonicalJsonError(
            "reservation accounting ledger identities do not cover chargeable inventory"
        )
    if len(snapshot.entries) != len(ledger_ids):
        raise ContinuationCanonicalJsonError(
            "reservation accounting entries do not match ledger identity count"
        )

    checked_entries: list[ReservationAccountingEntrySnapshot] = []
    held_total_bytes = 0
    for index, (reservation_id, raw_entry) in enumerate(
        zip(ledger_ids, snapshot.entries, strict=True)
    ):
        entry = _validate_accounting_entry(raw_entry, index=index)
        if entry.reservation_id != reservation_id:
            raise ContinuationCanonicalJsonError(
                "reservation accounting entry order conflicts with ledger identities"
            )
        expected_entry = _entry_from_reservation(records_by_id[reservation_id])
        if entry != expected_entry:
            raise ContinuationCanonicalJsonError(
                "reservation accounting entry conflicts with inventory record"
            )
        held_total_bytes += entry.reserved_bytes + entry.resolution_extra_bytes
        checked_entries.append(entry)

    ledger_revision = _require_non_negative_integer(
        snapshot.ledger_revision,
        label="reservation accounting snapshot ledger_revision",
    )
    ledger_digest = _require_digest(
        snapshot.ledger_digest,
        label="reservation accounting snapshot ledger_digest",
    )
    supplied_total = _require_non_negative_integer(
        snapshot.held_total_bytes,
        label="reservation accounting snapshot held_total_bytes",
    )
    if supplied_total != held_total_bytes:
        raise ContinuationCanonicalJsonError(
            "reservation accounting snapshot held_total_bytes conflicts"
        )

    return checked_inventory, ReservationNamespaceAccountingSnapshot(
        task_instance_id=task_instance_id,
        reservation_count=reservation_count,
        chargeable_reservation_ids=expected_chargeable_ids,
        released_reservation_ids=expected_released_ids,
        ledger_reservation_ids=ledger_ids,
        ledger_revision=ledger_revision,
        ledger_digest=ledger_digest,
        held_total_bytes=held_total_bytes,
        entries=tuple(checked_entries),
    )


def _validate_candidate_enumeration(
    enumeration: Any,
    *,
    expected_task_instance_id: str,
) -> tuple[CleanLookupAuthoritySnapshot, tuple[str, ...]]:
    if not isinstance(enumeration, ActiveCandidateMarkerEnumeration):
        raise ContinuationCanonicalJsonError(
            "operation seed union requires ActiveCandidateMarkerEnumeration"
        )
    clean_snapshot = _validate_clean_authority_snapshot(
        enumeration.clean_authority_snapshot,
        expected_task_instance_id=expected_task_instance_id,
    )
    candidate_count = _require_non_negative_integer(
        enumeration.candidate_count,
        label="candidate marker enumeration candidate_count",
    )
    if candidate_count > ACTIVE_CANDIDATE_SCAN_LIMIT:
        raise ContinuationCanonicalJsonError(
            "candidate marker enumeration exceeds the frozen bounded limit"
        )
    for label, value in (
        ("operation_ids", enumeration.operation_ids),
        ("marker_locators", enumeration.marker_locators),
        ("markers", enumeration.markers),
    ):
        if not isinstance(value, tuple):
            raise ContinuationCanonicalJsonError(
                f"candidate marker enumeration {label} must be a tuple"
            )
        if len(value) != candidate_count:
            raise ContinuationCanonicalJsonError(
                f"candidate marker enumeration {label} length conflicts"
            )

    operation_ids: list[str] = []
    previous_operation_id: str | None = None
    for operation_id_value, locator, raw_marker in zip(
        enumeration.operation_ids,
        enumeration.marker_locators,
        enumeration.markers,
        strict=True,
    ):
        operation_identity = virtual_operation_key(operation_id_value).removeprefix(
            "operations/"
        )
        if (
            previous_operation_id is not None
            and operation_identity <= previous_operation_id
        ):
            raise ContinuationCanonicalJsonError(
                "candidate marker operation identities are not strictly ordered"
            )
        if locator != candidate_marker_locator(operation_identity):
            raise ContinuationCanonicalJsonError(
                "candidate marker locator conflicts with operation identity"
            )
        marker = validate_candidate_marker(raw_marker)
        if marker["task_instance_id"] != expected_task_instance_id:
            raise ContinuationCanonicalJsonError(
                "candidate marker task identity conflicts with expected task"
            )
        if marker["operation_id"] != operation_identity:
            raise ContinuationCanonicalJsonError(
                "candidate marker operation identity conflicts with enumeration"
            )
        operation_ids.append(operation_identity)
        previous_operation_id = operation_identity
    return clean_snapshot, tuple(operation_ids)


def build_bounded_cross_namespace_operation_seed_union(
    *,
    expected_task_instance_id: str,
    reservation_inventory: ReservationNamespaceInventory,
    reservation_accounting_snapshot: ReservationNamespaceAccountingSnapshot,
    candidate_enumeration: ActiveCandidateMarkerEnumeration,
) -> BoundedCrossNamespaceOperationSeedUnion:
    """Build the canonical reservation/candidate operation seed union.

    Every non-null reservation operation identity is independently recomputed
    from task, lease, generation, and client-request identity.  Candidate
    markers remain the only formal-operation publication authority; this result
    merely records a bounded read plan and cannot prove retained-receipt or
    cross-namespace completeness.
    """

    task_instance_id = _require_safe_identity(
        expected_task_instance_id,
        label="expected cross-namespace task_instance_id",
    )
    checked_inventory, checked_accounting = (
        _validate_reservation_accounting_snapshot(
            reservation_inventory,
            reservation_accounting_snapshot,
        )
    )
    if checked_inventory.task_instance_id != task_instance_id:
        raise ContinuationCanonicalJsonError(
            "reservation inventory task identity conflicts with expected task"
        )
    clean_snapshot, candidate_operation_ids = _validate_candidate_enumeration(
        candidate_enumeration,
        expected_task_instance_id=task_instance_id,
    )

    reservation_groups: dict[str, list[tuple[str, str]]] = {}
    accounting_only_reservation_ids: list[str] = []
    for reservation_id, reservation in zip(
        checked_inventory.reservation_ids,
        checked_inventory.reservation_records,
        strict=True,
    ):
        reservation_operation_id = reservation["operation_id"]
        if reservation_operation_id is None:
            accounting_only_reservation_ids.append(reservation_id)
            continue
        deterministic_operation_id = operation_id(
            task_instance_id=reservation["task_instance_id"],
            lease_id=reservation["lease_id"],
            generation=reservation["generation"],
            client_request_id=reservation["client_request_id"],
        )
        if reservation_operation_id != deterministic_operation_id:
            raise ContinuationCanonicalJsonError(
                "reservation operation_id does not match deterministic identity"
            )
        virtual_operation_key(reservation_operation_id)
        reservation_groups.setdefault(reservation_operation_id, []).append(
            (reservation_id, reservation["state"])
        )

    reservation_operation_ids = tuple(sorted(reservation_groups))
    candidate_set = set(candidate_operation_ids)
    ordered_union = sorted(set(reservation_operation_ids) | candidate_set)
    for observed_count, _operation_id in enumerate(ordered_union, start=1):
        if observed_count > CROSS_NAMESPACE_OPERATION_SEED_LIMIT:
            raise OperationSeedUnionLimitExceeded(observed_count=observed_count)

    seeds = tuple(
        CrossNamespaceOperationSeed(
            operation_id=seed_operation_id,
            reservation_ids=tuple(
                reservation_id
                for reservation_id, _state in reservation_groups.get(
                    seed_operation_id, ()
                )
            ),
            reservation_states=tuple(
                state
                for _reservation_id, state in reservation_groups.get(
                    seed_operation_id, ()
                )
            ),
            candidate_marker_present=seed_operation_id in candidate_set,
        )
        for seed_operation_id in ordered_union
    )
    return BoundedCrossNamespaceOperationSeedUnion(
        task_instance_id=task_instance_id,
        clean_authority_snapshot=clean_snapshot,
        reservation_accounting_snapshot=checked_accounting,
        reservation_count=checked_inventory.reservation_count,
        candidate_count=len(candidate_operation_ids),
        accounting_only_reservation_ids=tuple(accounting_only_reservation_ids),
        reservation_operation_ids=reservation_operation_ids,
        candidate_operation_ids=candidate_operation_ids,
        operation_count=len(ordered_union),
        operation_ids=tuple(ordered_union),
        seeds=seeds,
    )


__all__ = [
    "CROSS_NAMESPACE_OPERATION_SEED_LIMIT",
    "BoundedCrossNamespaceOperationSeedUnion",
    "CrossNamespaceOperationSeed",
    "OperationSeedUnionLimitExceeded",
    "build_bounded_cross_namespace_operation_seed_union",
]
