"""Caller-locked bounded inventory for durable reservation records.

The caller must already hold the task ``state.lock``.  The I/O adapter scans
only the exact ``reservations/`` namespace, accepts at most 64 regular
canonical records, and validates every filename/task binding.  A separate pure
validator can bind that caller-supplied inventory to a caller-supplied clean
ledger, but this module never reads any candidate, guard, or receipt namespace;
therefore neither result is a cross-namespace completeness proof or capacity
authority.

Resolver, canonical-reader, and directory-scan seams are injected at the call
boundary so a future compatibility facade can preserve fault injection without
creating a foundation-to-facade import cycle.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ai_context_framework.continuation_reservation import (
    CHARGEABLE_RESERVATION_STATES,
    FreshReservationPairPublishingTransition,
    RESERVATION_LEDGER_ENTRY_FIELDS,
    ReservationAccountingEntrySnapshot,
    validate_reservation,
    validate_reservation_ledger,
    validate_storage_measurement,
)
from ai_context_framework.continuation_reservation_storage import (
    FRESH_RESERVATION_LEDGER_STATES,
    FRESH_RESERVATION_PUBLICATION_PREFIX_STATES,
    RESERVATION_LEDGER_LOCATOR,
    RESERVATION_OBSERVATION_STATES,
    FreshReservationPairPublicationObservation,
    _validate_fresh_reservation_pair_transition,
    reservation_record_locator,
)
from ai_context_framework.continuation_transaction_contracts import (
    ContinuationCanonicalJsonError,
    ContinuationCasConflict,
    ContinuationLookupIncomplete,
    ContinuationRequestInvalid,
    _require_safe_identity,
    canonical_json_bytes,
)
from ai_context_framework.continuation_transaction_storage import (
    _read_canonical_record,
    _resolve_runtime_locator,
)


RESERVATION_NAMESPACE_LOCATOR = "reservations"
RESERVATION_SCAN_LIMIT = 64

_RESERVATION_FILENAME_RE = re.compile(
    r"^([A-Za-z0-9][A-Za-z0-9_-]{0,127})\.json$"
)

ResolveRuntimeLocator = Callable[[Path, str], Path]
ReadCanonicalRecord = Callable[[Path], tuple[Mapping[str, Any], bytes]]
ScanDirectory = Callable[[Path], Any]


class ReservationScanLimitExceeded(ContinuationLookupIncomplete):
    """The bounded reservation namespace contains a 65th record."""

    error_code = "reservation_scan_limit_exceeded"

    def __init__(
        self,
        *,
        path: Path,
        limit: int = RESERVATION_SCAN_LIMIT,
        observed_count: int = RESERVATION_SCAN_LIMIT + 1,
    ) -> None:
        super().__init__(
            "reservation namespace scan exceeds the frozen bounded limit",
            path=path,
        )
        self.limit = limit
        self.observed_count = observed_count


@dataclass(frozen=True, slots=True)
class ReservationNamespaceInventory:
    """Canonical bounded reservation inventory under one caller-held lock.

    ``namespace_completeness_proven`` deliberately remains false: this object
    covers only ``reservations/`` and does not correlate the ledger, candidates,
    the live guard, or retained terminal receipts.
    """

    task_instance_id: str
    reservation_count: int
    reservation_ids: tuple[str, ...]
    reservation_locators: tuple[str, ...]
    reservation_records: tuple[dict[str, Any], ...]
    reservation_record_bytes: tuple[bytes, ...]
    namespace_completeness_proven: bool = field(default=False, init=False)
    fresh_capacity_admission_granted: bool = field(default=False, init=False)
    business_write_count: int = field(default=0, init=False)
    write_authority_granted: bool = field(default=False, init=False)


@dataclass(frozen=True, slots=True)
class ReservationNamespaceAccountingSnapshot:
    """Pure exact coverage binding for one inventory and clean ledger.

    The snapshot proves only that the supplied bounded reservation inventory
    exactly covers the supplied clean ledger: every chargeable reservation has
    one exact ledger entry, every ledger entry has one exact chargeable record,
    and released tombstones remain inventory-only.  It does not inspect any
    candidate, guard, receipt, measurement freshness, ACL, or volume evidence.
    """

    task_instance_id: str
    reservation_count: int
    chargeable_reservation_ids: tuple[str, ...]
    released_reservation_ids: tuple[str, ...]
    ledger_reservation_ids: tuple[str, ...]
    ledger_revision: int
    ledger_digest: str
    held_total_bytes: int
    entries: tuple[ReservationAccountingEntrySnapshot, ...]
    namespace_completeness_proven: bool = field(default=False, init=False)
    fresh_capacity_admission_granted: bool = field(default=False, init=False)
    business_write_count: int = field(default=0, init=False)
    write_authority_granted: bool = field(default=False, init=False)


@dataclass(frozen=True, slots=True)
class FreshCapacityReservationNamespaceSnapshot:
    """Pure local reservation-namespace binding for one fresh transition.

    The snapshot binds a validated fresh transition and its read-only durable
    prefix observation to exact bounded reservation inventory coverage of the
    transition's clean-ledger predecessor.  It proves neither the caller-held
    lock, runtime provider/currentness, cross-namespace completeness, durable
    attempt identity, publication/CAS authority, nor any business write.
    """

    task_instance_id: str
    reservation_id: str
    expected_reservation_digest: str | None
    expected_reservation_revision: int | None
    desired_reservation_digest: str
    desired_reservation_revision: int
    ledger_state: str
    measurement_observation_state: str | None
    prefix_state: str
    clean_ledger_revision: int
    clean_ledger_digest: str
    publishing_ledger_revision: int
    publishing_ledger_digest: str
    measurement_digest: str
    measurement_locator: str
    required_capacity_delta_bytes: int
    usable_headroom_bytes: int
    reservation_count: int
    inventory_reservation_ids: tuple[str, ...]
    chargeable_reservation_ids: tuple[str, ...]
    released_reservation_ids: tuple[str, ...]
    ledger_reservation_ids: tuple[str, ...]
    state_lock_proven: bool = field(default=False, init=False)
    volume_identity_proven: bool = field(default=False, init=False)
    filesystem_proven: bool = field(default=False, init=False)
    path_protection_proven: bool = field(default=False, init=False)
    same_volume_proven: bool = field(default=False, init=False)
    measurement_publication_proven: bool = field(default=False, init=False)
    sample_currentness_proven: bool = field(default=False, init=False)
    namespace_completeness_proven: bool = field(default=False, init=False)
    attempt_identity_proven: bool = field(default=False, init=False)
    measurement_publication_authority_granted: bool = field(
        default=False,
        init=False,
    )
    fresh_capacity_admission_granted: bool = field(default=False, init=False)
    capacity_cas_authority_granted: bool = field(default=False, init=False)
    business_write_count: int = field(default=0, init=False)
    write_authority_granted: bool = field(default=False, init=False)


def _empty_inventory(task_instance_id: str) -> ReservationNamespaceInventory:
    return ReservationNamespaceInventory(
        task_instance_id=task_instance_id,
        reservation_count=0,
        reservation_ids=(),
        reservation_locators=(),
        reservation_records=(),
        reservation_record_bytes=(),
    )


def _reservation_id_from_filename(name: Any, *, path: Path) -> str:
    if not isinstance(name, str):
        raise ContinuationLookupIncomplete(
            "reservation namespace entry name is not text",
            path=path,
        )
    match = _RESERVATION_FILENAME_RE.fullmatch(name)
    if match is None:
        raise ContinuationLookupIncomplete(
            "reservation namespace contains an unexpected entry name",
            path=path,
        )
    return match.group(1)


def _read_exact_reservation_record(
    path: Path,
    reader: ReadCanonicalRecord,
) -> tuple[dict[str, Any], bytes]:
    result = reader(path)
    if not isinstance(result, tuple) or len(result) != 2:
        raise ContinuationCanonicalJsonError(
            "reservation enumeration reader must return a (record, bytes) tuple"
        )
    record, content = result
    if not isinstance(record, Mapping) or not isinstance(content, bytes):
        raise ContinuationCanonicalJsonError(
            "reservation enumeration reader must return a mapping and exact bytes"
        )
    checked = validate_reservation(record)
    if canonical_json_bytes(checked) != content:
        raise ContinuationCanonicalJsonError(
            "reservation enumeration record does not match exact canonical bytes"
        )
    return checked, content


def _validate_reservation_namespace_inventory(
    inventory: Any,
) -> ReservationNamespaceInventory:
    """Revalidate a caller-supplied inventory without trusting construction."""

    if not isinstance(inventory, ReservationNamespaceInventory):
        raise ContinuationCanonicalJsonError(
            "reservation ledger coverage requires ReservationNamespaceInventory"
        )
    if (
        inventory.namespace_completeness_proven is not False
        or inventory.fresh_capacity_admission_granted is not False
        or type(inventory.business_write_count) is not int
        or inventory.business_write_count != 0
        or inventory.write_authority_granted is not False
    ):
        raise ContinuationCanonicalJsonError(
            "reservation inventory cannot carry completeness or write authority"
        )

    task_instance_id = _require_safe_identity(
        inventory.task_instance_id,
        label="reservation inventory task_instance_id",
    )
    reservation_count = inventory.reservation_count
    if (
        isinstance(reservation_count, bool)
        or not isinstance(reservation_count, int)
        or reservation_count < 0
        or reservation_count > RESERVATION_SCAN_LIMIT
    ):
        raise ContinuationCanonicalJsonError(
            "reservation inventory reservation_count is invalid"
        )
    collections = (
        inventory.reservation_ids,
        inventory.reservation_locators,
        inventory.reservation_records,
        inventory.reservation_record_bytes,
    )
    if any(not isinstance(value, tuple) for value in collections):
        raise ContinuationCanonicalJsonError(
            "reservation inventory collections must be tuples"
        )
    if any(len(value) != reservation_count for value in collections):
        raise ContinuationCanonicalJsonError(
            "reservation inventory collection lengths conflict with reservation_count"
        )

    checked_records: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_casefold_ids: set[str] = set()
    previous_sort_key: bytes | None = None
    for index, reservation_id_value in enumerate(inventory.reservation_ids):
        reservation_id = _require_safe_identity(
            reservation_id_value,
            label=f"reservation inventory id {index}",
        )
        sort_key = reservation_id.encode("ascii")
        casefold_id = reservation_id.casefold()
        if (
            reservation_id in seen_ids
            or casefold_id in seen_casefold_ids
            or (previous_sort_key is not None and sort_key <= previous_sort_key)
        ):
            raise ContinuationCanonicalJsonError(
                "reservation inventory identities are duplicate, aliased, or unsorted"
            )
        seen_ids.add(reservation_id)
        seen_casefold_ids.add(casefold_id)
        previous_sort_key = sort_key

        expected_locator = reservation_record_locator(reservation_id)
        if inventory.reservation_locators[index] != expected_locator:
            raise ContinuationCanonicalJsonError(
                "reservation inventory locator conflicts with reservation identity"
            )
        raw_record = inventory.reservation_records[index]
        raw_bytes = inventory.reservation_record_bytes[index]
        if not isinstance(raw_record, Mapping) or not isinstance(raw_bytes, bytes):
            raise ContinuationCanonicalJsonError(
                "reservation inventory record and bytes types are invalid"
            )
        checked_record = validate_reservation(raw_record)
        if checked_record["reservation_id"] != reservation_id:
            raise ContinuationCanonicalJsonError(
                "reservation inventory record identity conflicts with inventory"
            )
        if checked_record["task_instance_id"] != task_instance_id:
            raise ContinuationCanonicalJsonError(
                "reservation inventory record task identity conflicts"
            )
        if canonical_json_bytes(checked_record) != raw_bytes:
            raise ContinuationCanonicalJsonError(
                "reservation inventory record does not match exact canonical bytes"
            )
        checked_records.append(checked_record)

    return ReservationNamespaceInventory(
        task_instance_id=task_instance_id,
        reservation_count=reservation_count,
        reservation_ids=tuple(inventory.reservation_ids),
        reservation_locators=tuple(inventory.reservation_locators),
        reservation_records=tuple(dict(record) for record in checked_records),
        reservation_record_bytes=tuple(inventory.reservation_record_bytes),
    )


def validate_reservation_namespace_ledger_coverage(
    inventory: ReservationNamespaceInventory,
    ledger: Mapping[str, Any],
) -> ReservationNamespaceAccountingSnapshot:
    """Bind one bounded reservation inventory to exact clean ledger coverage.

    Chargeable records (held, operation-owned, and reclaimable) must cover the
    clean ledger entries in both directions and match every typed field.
    Released tombstones must remain in the inventory and must not appear in the
    ledger.  The result is structural accounting evidence only and grants no
    cross-namespace completeness, fresh capacity, or write authority.
    """

    checked_inventory = _validate_reservation_namespace_inventory(inventory)
    checked_ledger = validate_reservation_ledger(ledger)
    if (
        checked_ledger["accounting_state"] != "clean"
        or checked_ledger["pending_transition"] is not None
    ):
        raise ContinuationCanonicalJsonError(
            "reservation inventory coverage requires a clean ledger"
        )
    if checked_ledger["task_instance_id"] != checked_inventory.task_instance_id:
        raise ContinuationCanonicalJsonError(
            "reservation inventory task identity conflicts with ledger"
        )

    records_by_id = {
        reservation_id: record
        for reservation_id, record in zip(
            checked_inventory.reservation_ids,
            checked_inventory.reservation_records,
            strict=True,
        )
    }
    chargeable_reservation_ids = tuple(
        reservation_id
        for reservation_id in checked_inventory.reservation_ids
        if records_by_id[reservation_id]["state"] in CHARGEABLE_RESERVATION_STATES
    )
    released_reservation_ids = tuple(
        reservation_id
        for reservation_id in checked_inventory.reservation_ids
        if records_by_id[reservation_id]["state"] == "released"
    )
    ledger_reservation_ids = tuple(
        entry["reservation_id"] for entry in checked_ledger["entries"]
    )
    if set(ledger_reservation_ids) != set(chargeable_reservation_ids):
        raise ContinuationCanonicalJsonError(
            "reservation inventory and clean ledger do not exactly cover chargeable identities"
        )

    snapshots: list[ReservationAccountingEntrySnapshot] = []
    calculated_total = 0
    for entry in checked_ledger["entries"]:
        reservation = records_by_id[entry["reservation_id"]]
        expected_entry = {
            field: reservation[
                "revision" if field == "reservation_revision" else field
            ]
            for field in RESERVATION_LEDGER_ENTRY_FIELDS
        }
        if entry != expected_entry:
            raise ContinuationCanonicalJsonError(
                "reservation inventory record conflicts with its clean ledger entry"
            )
        calculated_total += entry["reserved_bytes"] + entry["resolution_extra_bytes"]
        snapshots.append(
            ReservationAccountingEntrySnapshot(
                reservation_id=entry["reservation_id"],
                reservation_revision=entry["reservation_revision"],
                state=entry["state"],
                reserved_bytes=entry["reserved_bytes"],
                resolution_extra_bytes=entry["resolution_extra_bytes"],
                reservation_digest=entry["reservation_digest"],
                operation_id=entry["operation_id"],
                client_request_id=entry["client_request_id"],
                lease_id=entry["lease_id"],
                generation=entry["generation"],
            )
        )
    if calculated_total != checked_ledger["held_total_bytes"]:
        raise ContinuationCanonicalJsonError(
            "reservation inventory coverage conflicts with ledger held_total_bytes"
        )

    return ReservationNamespaceAccountingSnapshot(
        task_instance_id=checked_inventory.task_instance_id,
        reservation_count=checked_inventory.reservation_count,
        chargeable_reservation_ids=chargeable_reservation_ids,
        released_reservation_ids=released_reservation_ids,
        ledger_reservation_ids=ledger_reservation_ids,
        ledger_revision=checked_ledger["ledger_revision"],
        ledger_digest=checked_ledger["ledger_digest"],
        held_total_bytes=checked_ledger["held_total_bytes"],
        entries=tuple(snapshots),
    )


def _validate_fresh_publication_observation(
    observation: Any,
    *,
    clean_ledger: Mapping[str, Any],
    clean_ledger_bytes: bytes,
    measurement: Mapping[str, Any],
    measurement_bytes: bytes,
    measurement_locator: str,
    publishing_ledger: Mapping[str, Any],
    publishing_ledger_bytes: bytes,
    reservation_id: str,
    required_capacity_delta_bytes: int,
    usable_headroom_bytes: int,
) -> FreshReservationPairPublicationObservation:
    """Revalidate one read-only fresh-publication prefix observation."""

    if type(observation) is not FreshReservationPairPublicationObservation:
        raise ContinuationCanonicalJsonError(
            "fresh capacity namespace binding requires a publication observation"
        )
    for field_name in (
        "volume_identity_proven",
        "filesystem_proven",
        "path_protection_proven",
        "same_volume_proven",
        "measurement_publication_proven",
        "sample_currentness_proven",
        "namespace_completeness_proven",
        "fresh_capacity_admission_granted",
        "capacity_cas_authority_granted",
        "write_authority_granted",
    ):
        if getattr(observation, field_name) is not False:
            raise ContinuationCanonicalJsonError(
                f"fresh publication observation authority field is invalid: {field_name}"
            )
    if (
        type(observation.business_write_count) is not int
        or observation.business_write_count != 0
    ):
        raise ContinuationCanonicalJsonError(
            "fresh publication observation business_write_count must be zero"
        )

    identity_bindings = {
        "task_instance_id": clean_ledger["task_instance_id"],
        "reservation_id": reservation_id,
        "clean_ledger_digest": clean_ledger["ledger_digest"],
        "publishing_ledger_digest": publishing_ledger["ledger_digest"],
        "measurement_digest": measurement["measurement_digest"],
        "ledger_locator": RESERVATION_LEDGER_LOCATOR,
        "measurement_locator": measurement_locator,
    }
    for field_name, expected in identity_bindings.items():
        if getattr(observation, field_name) != expected:
            raise ContinuationCanonicalJsonError(
                f"fresh publication observation binding conflicts: {field_name}"
            )
    for field_name, expected in (
        ("required_capacity_delta_bytes", required_capacity_delta_bytes),
        ("usable_headroom_bytes", usable_headroom_bytes),
    ):
        value = getattr(observation, field_name)
        if type(value) is not int or value != expected:
            raise ContinuationCanonicalJsonError(
                f"fresh publication observation capacity conflicts: {field_name}"
            )
    if observation.ledger_state not in FRESH_RESERVATION_LEDGER_STATES:
        raise ContinuationCanonicalJsonError(
            "fresh publication observation ledger_state is invalid"
        )
    if observation.prefix_state not in FRESH_RESERVATION_PUBLICATION_PREFIX_STATES:
        raise ContinuationCanonicalJsonError(
            "fresh publication observation prefix_state is invalid"
        )
    if type(observation.ledger_record) is not dict or type(observation.ledger_bytes) is not bytes:
        raise ContinuationCanonicalJsonError(
            "fresh publication observation ledger payload is invalid"
        )
    checked_ledger = validate_reservation_ledger(observation.ledger_record)
    if canonical_json_bytes(checked_ledger) != observation.ledger_bytes:
        raise ContinuationCanonicalJsonError(
            "fresh publication observation ledger bytes conflict"
        )

    if observation.ledger_state == "expected":
        if checked_ledger != clean_ledger or observation.ledger_bytes != clean_ledger_bytes:
            raise ContinuationCanonicalJsonError(
                "fresh publication observation expected ledger conflicts"
            )
    elif observation.ledger_state == "published":
        if (
            checked_ledger != publishing_ledger
            or observation.ledger_bytes != publishing_ledger_bytes
        ):
            raise ContinuationCanonicalJsonError(
                "fresh publication observation published ledger conflicts"
            )
    elif (
        (checked_ledger == clean_ledger and observation.ledger_bytes == clean_ledger_bytes)
        or (
            checked_ledger == publishing_ledger
            and observation.ledger_bytes == publishing_ledger_bytes
        )
    ):
        raise ContinuationCanonicalJsonError(
            "fresh publication observation third ledger is not third"
        )

    if observation.ledger_state == "third":
        if (
            observation.measurement_observation_state is not None
            or observation.measurement_record is not None
            or observation.measurement_bytes is not None
            or observation.prefix_state != "third"
        ):
            raise ContinuationCanonicalJsonError(
                "fresh publication observation third ledger shape is invalid"
            )
        return observation

    measurement_state = observation.measurement_observation_state
    if measurement_state not in RESERVATION_OBSERVATION_STATES:
        raise ContinuationCanonicalJsonError(
            "fresh publication observation measurement state is invalid"
        )
    checked_measurement: dict[str, Any] | None
    if measurement_state == "present":
        if (
            not isinstance(observation.measurement_record, Mapping)
            or type(observation.measurement_bytes) is not bytes
        ):
            raise ContinuationCanonicalJsonError(
                "fresh publication observation present measurement payload is invalid"
            )
        checked_measurement = validate_storage_measurement(
            observation.measurement_record
        )
        if canonical_json_bytes(checked_measurement) != observation.measurement_bytes:
            raise ContinuationCanonicalJsonError(
                "fresh publication observation measurement bytes conflict"
            )
    else:
        if (
            observation.measurement_record is not None
            or observation.measurement_bytes is not None
        ):
            raise ContinuationCanonicalJsonError(
                "fresh publication observation non-present measurement carries payload"
            )
        checked_measurement = None

    if measurement_state == "unknown":
        expected_prefix = "unknown"
    elif measurement_state == "verified_absent":
        expected_prefix = (
            "expected" if observation.ledger_state == "expected" else "third"
        )
    else:
        assert checked_measurement is not None
        assert observation.measurement_bytes is not None
        exact_measurement = (
            checked_measurement == measurement
            and observation.measurement_bytes == measurement_bytes
        )
        if not exact_measurement:
            expected_prefix = "third"
        elif observation.ledger_state == "expected":
            expected_prefix = "measurement_published"
        else:
            expected_prefix = "published"
    if observation.prefix_state != expected_prefix:
        raise ContinuationCanonicalJsonError(
            "fresh publication observation prefix classification conflicts"
        )
    return observation


def validate_fresh_capacity_reservation_namespace_bindings(
    transition: FreshReservationPairPublishingTransition,
    publication_observation: FreshReservationPairPublicationObservation,
    reservation_inventory: ReservationNamespaceInventory,
) -> FreshCapacityReservationNamespaceSnapshot:
    """Bind one fresh transition to exact local reservation coverage only.

    This pure validator deliberately stops at the bounded ``reservations/``
    namespace.  It accepts no lock/provider/currentness/completeness verdict,
    performs no I/O, and grants no publication, capacity-CAS, or write
    authority.
    """

    (
        clean_ledger,
        clean_ledger_bytes,
        measurement,
        measurement_bytes,
        measurement_locator,
        publishing_ledger,
        publishing_ledger_bytes,
        reservation_id,
        required_capacity_delta_bytes,
        usable_headroom_bytes,
    ) = _validate_fresh_reservation_pair_transition(transition)
    observation = _validate_fresh_publication_observation(
        publication_observation,
        clean_ledger=clean_ledger,
        clean_ledger_bytes=clean_ledger_bytes,
        measurement=measurement,
        measurement_bytes=measurement_bytes,
        measurement_locator=measurement_locator,
        publishing_ledger=publishing_ledger,
        publishing_ledger_bytes=publishing_ledger_bytes,
        reservation_id=reservation_id,
        required_capacity_delta_bytes=required_capacity_delta_bytes,
        usable_headroom_bytes=usable_headroom_bytes,
    )
    inventory = _validate_reservation_namespace_inventory(reservation_inventory)
    accounting = validate_reservation_namespace_ledger_coverage(
        inventory,
        clean_ledger,
    )

    pending = publishing_ledger["pending_transition"]
    assert pending is not None
    desired = validate_reservation(pending["desired_reservation"])
    expected_digest = pending["expected_reservation_digest"]
    records_by_id = {
        inventory_id: record
        for inventory_id, record in zip(
            inventory.reservation_ids,
            inventory.reservation_records,
            strict=True,
        )
    }
    expected_revision: int | None
    if expected_digest is None:
        reservation_id_casefold = reservation_id.casefold()
        if any(
            inventory_id.casefold() == reservation_id_casefold
            for inventory_id in records_by_id
        ):
            raise ContinuationCanonicalJsonError(
                "fresh capacity create cannot reuse any reservation identity"
            )
        expected_revision = None
    else:
        expected = records_by_id.get(reservation_id)
        if expected is None:
            raise ContinuationCanonicalJsonError(
                "fresh capacity update predecessor is absent from inventory"
            )
        if (
            expected["reservation_digest"] != expected_digest
            or desired["revision"] != expected["revision"] + 1
            or expected["state"] not in CHARGEABLE_RESERVATION_STATES
        ):
            raise ContinuationCanonicalJsonError(
                "fresh capacity update predecessor digest or revision conflicts"
            )
        for field_name in (
            "reservation_id",
            "task_instance_id",
            "client_request_id",
            "operation_id",
            "lease_id",
            "generation",
        ):
            if expected[field_name] != desired[field_name]:
                raise ContinuationCanonicalJsonError(
                    f"fresh capacity update predecessor identity conflicts: {field_name}"
                )
        expected_revision = expected["revision"]

    return FreshCapacityReservationNamespaceSnapshot(
        task_instance_id=clean_ledger["task_instance_id"],
        reservation_id=reservation_id,
        expected_reservation_digest=expected_digest,
        expected_reservation_revision=expected_revision,
        desired_reservation_digest=desired["reservation_digest"],
        desired_reservation_revision=desired["revision"],
        ledger_state=observation.ledger_state,
        measurement_observation_state=observation.measurement_observation_state,
        prefix_state=observation.prefix_state,
        clean_ledger_revision=clean_ledger["ledger_revision"],
        clean_ledger_digest=clean_ledger["ledger_digest"],
        publishing_ledger_revision=publishing_ledger["ledger_revision"],
        publishing_ledger_digest=publishing_ledger["ledger_digest"],
        measurement_digest=measurement["measurement_digest"],
        measurement_locator=measurement_locator,
        required_capacity_delta_bytes=required_capacity_delta_bytes,
        usable_headroom_bytes=usable_headroom_bytes,
        reservation_count=inventory.reservation_count,
        inventory_reservation_ids=inventory.reservation_ids,
        chargeable_reservation_ids=accounting.chargeable_reservation_ids,
        released_reservation_ids=accounting.released_reservation_ids,
        ledger_reservation_ids=accounting.ledger_reservation_ids,
    )


def enumerate_reservations_under_state_lock(
    runtime_root: Path,
    *,
    expected_task_instance_id: str,
    resolve_runtime_locator: ResolveRuntimeLocator | None = None,
    read_canonical_record: ReadCanonicalRecord | None = None,
    scandir: ScanDirectory | None = None,
) -> ReservationNamespaceInventory:
    """Return at most 64 canonical reservation records under the caller's lock.

    The 65th valid-shaped regular-file entry raises
    :class:`ReservationScanLimitExceeded` before its record bytes are read.
    Missing ``reservations/`` is a verified empty reservation inventory; every
    other namespace or record anomaly fails closed as lookup-incomplete.
    """

    task_instance_id = _require_safe_identity(
        expected_task_instance_id,
        label="expected reservation task_instance_id",
    )
    root = Path(runtime_root)
    resolver = resolve_runtime_locator or _resolve_runtime_locator
    reader = read_canonical_record or _read_canonical_record
    scan = scandir or os.scandir

    try:
        reservations_directory = resolver(root, RESERVATION_NAMESPACE_LOCATOR)
    except (ContinuationRequestInvalid, OSError) as exc:
        raise ContinuationLookupIncomplete(
            "reservation namespace cannot be resolved safely",
            path=root / RESERVATION_NAMESPACE_LOCATOR,
        ) from exc

    try:
        scan_context = scan(reservations_directory)
    except FileNotFoundError:
        return _empty_inventory(task_instance_id)
    except OSError as exc:
        raise ContinuationLookupIncomplete(
            "reservation namespace cannot be enumerated",
            path=reservations_directory,
        ) from exc

    collected: list[tuple[str, str, dict[str, Any], bytes]] = []
    seen_reservation_ids: set[str] = set()
    seen_locators: set[str] = set()
    seen_casefold_names: set[str] = set()
    try:
        with scan_context as entries:
            for entry in entries:
                raw_name = getattr(entry, "name", None)
                entry_path = reservations_directory / str(raw_name or "")
                try:
                    is_regular_file = entry.is_file(follow_symlinks=False)
                except OSError as exc:
                    raise ContinuationLookupIncomplete(
                        "reservation namespace entry type cannot be inspected",
                        path=entry_path,
                    ) from exc
                if not is_regular_file:
                    raise ContinuationLookupIncomplete(
                        "reservation namespace contains a non-regular entry",
                        path=entry_path,
                    )

                reservation_id = _reservation_id_from_filename(
                    raw_name,
                    path=entry_path,
                )
                filename_key = raw_name.casefold()
                locator = reservation_record_locator(reservation_id)
                if (
                    filename_key in seen_casefold_names
                    or reservation_id in seen_reservation_ids
                    or locator in seen_locators
                ):
                    raise ContinuationLookupIncomplete(
                        "reservation namespace contains a duplicate or case-fold alias",
                        path=entry_path,
                    )
                seen_casefold_names.add(filename_key)
                seen_reservation_ids.add(reservation_id)
                seen_locators.add(locator)

                observed_count = len(seen_reservation_ids)
                if observed_count > RESERVATION_SCAN_LIMIT:
                    raise ReservationScanLimitExceeded(
                        path=reservations_directory,
                        observed_count=observed_count,
                    )

                try:
                    reservation_path = resolver(root, locator)
                    reservation, content = _read_exact_reservation_record(
                        reservation_path,
                        reader,
                    )
                except (
                    ContinuationRequestInvalid,
                    ContinuationCasConflict,
                    ContinuationCanonicalJsonError,
                    OSError,
                ) as exc:
                    raise ContinuationLookupIncomplete(
                        "reservation record is unreadable, noncanonical, or invalid",
                        path=root / locator,
                    ) from exc
                if reservation["reservation_id"] != reservation_id:
                    raise ContinuationLookupIncomplete(
                        "reservation record identity does not match its filename",
                        path=reservation_path,
                    )
                if reservation["task_instance_id"] != task_instance_id:
                    raise ContinuationLookupIncomplete(
                        "reservation record task identity does not match the expected task",
                        path=reservation_path,
                    )
                collected.append(
                    (reservation_id, locator, dict(reservation), content)
                )
    except ReservationScanLimitExceeded:
        raise
    except ContinuationLookupIncomplete:
        raise
    except OSError as exc:
        raise ContinuationLookupIncomplete(
            "reservation namespace enumeration failed",
            path=reservations_directory,
        ) from exc

    collected.sort(key=lambda item: item[0].encode("ascii"))
    return ReservationNamespaceInventory(
        task_instance_id=task_instance_id,
        reservation_count=len(collected),
        reservation_ids=tuple(item[0] for item in collected),
        reservation_locators=tuple(item[1] for item in collected),
        reservation_records=tuple(item[2] for item in collected),
        reservation_record_bytes=tuple(item[3] for item in collected),
    )


__all__ = [
    "FreshCapacityReservationNamespaceSnapshot",
    "RESERVATION_NAMESPACE_LOCATOR",
    "RESERVATION_SCAN_LIMIT",
    "ReservationNamespaceInventory",
    "ReservationNamespaceAccountingSnapshot",
    "ReservationScanLimitExceeded",
    "enumerate_reservations_under_state_lock",
    "validate_fresh_capacity_reservation_namespace_bindings",
    "validate_reservation_namespace_ledger_coverage",
]
