"""Pure Protocol v2 reservation and ledger accounting contracts.

This dependency-light module validates caller-supplied storage measurements,
reservation records and reservation ledgers, and builds the pure typed states
for one reservation/ledger pair transition.  It deliberately performs no
sampling, path resolution, directory enumeration, locking, publication, I/O,
CAS execution, capacity admission, activation, or business write.

Even a successful clean-accounting validation proves only that the supplied
records exactly cover the supplied ledger entries.  It never proves physical
reservation-namespace completeness, freshness for a new capacity admission,
or write authority.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any, Mapping

from ai_context_framework.continuation_transaction_contracts import (
    ContinuationCanonicalJsonError,
    _require_digest,
    _require_exact_fields,
    _require_non_negative_integer,
    _require_safe_identity,
    _require_safe_locator,
    _require_timestamp,
    canonical_json_bytes,
    canonical_projection_digest,
)


STORAGE_MEASUREMENT_SCHEMA_VERSION = "acf.continuation.storage-measurement.v1"
STORAGE_MEASUREMENT_DOMAIN = "acf.finalize.storage-measurement.v1"
RESERVATION_SCHEMA_VERSION = "acf.continuation.reservation.v1"
RESERVATION_DOMAIN = "acf.finalize.reservation.v1"
GC_MANIFEST_DOMAIN = "acf.finalize.gc-manifest.v1"
RESERVATION_LEDGER_SCHEMA_VERSION = "acf.continuation.reservation-ledger.v1"
RESERVATION_LEDGER_DOMAIN = "acf.finalize.reservation-ledger.v1"

STORAGE_MEASUREMENT_FIELDS = (
    "schema_version",
    "task_instance_id",
    "measurement_id",
    "source_ledger_revision",
    "storage_root_locator",
    "volume_identity",
    "filesystem",
    "sampler_version",
    "measurement_method",
    "total_bytes",
    "volume_free_bytes",
    "caller_available_bytes",
    "measured_at",
    "measurement_digest",
)
STORAGE_MEASUREMENT_DIGEST_FIELDS = STORAGE_MEASUREMENT_FIELDS[:-1]

RESERVATION_FIELDS = (
    "schema_version",
    "reservation_id",
    "task_instance_id",
    "client_request_id",
    "operation_id",
    "lease_id",
    "generation",
    "revision",
    "state",
    "reserved_bytes",
    "resolution_extra_bytes",
    "created_at",
    "updated_at",
    "reservation_digest",
    "gc_state",
    "gc_manifest",
    "gc_manifest_digest",
)
RESERVATION_DIGEST_FIELDS = (
    "schema_version",
    "reservation_id",
    "task_instance_id",
    "client_request_id",
    "operation_id",
    "lease_id",
    "generation",
    "revision",
    "state",
    "reserved_bytes",
    "resolution_extra_bytes",
    "created_at",
    "gc_state",
    "gc_manifest",
    "gc_manifest_digest",
)
GC_MANIFEST_DIGEST_FIELDS = (
    "schema_version",
    "task_instance_id",
    "operation_id",
    "reservation_id",
    "gc_manifest",
)

RESERVATION_LEDGER_FIELDS = (
    "schema_version",
    "task_instance_id",
    "ledger_revision",
    "measured_free_bytes",
    "measurement_digest",
    "held_total_bytes",
    "entries",
    "ledger_digest",
    "updated_at",
    "accounting_state",
    "pending_transition",
    "measurement_locator",
)
RESERVATION_LEDGER_DIGEST_FIELDS = (
    "schema_version",
    "task_instance_id",
    "ledger_revision",
    "measured_free_bytes",
    "measurement_digest",
    "held_total_bytes",
    "entries",
    "accounting_state",
    "pending_transition",
    "measurement_locator",
)
RESERVATION_LEDGER_ENTRY_FIELDS = (
    "reservation_id",
    "reservation_revision",
    "state",
    "reserved_bytes",
    "resolution_extra_bytes",
    "reservation_digest",
    "operation_id",
    "client_request_id",
    "lease_id",
    "generation",
)
RESERVATION_LEDGER_PENDING_FIELDS = (
    "reservation_id",
    "expected_reservation_digest",
    "desired_reservation",
)

RESERVATION_STATES = frozenset(
    {"held", "operation_owned", "reclaimable", "released"}
)
CHARGEABLE_RESERVATION_STATES = frozenset(
    {"held", "operation_owned", "reclaimable"}
)
RESERVATION_GC_STATES = frozenset({"none", "deleting", "complete"})
RESERVATION_LEDGER_ACCOUNTING_STATES = frozenset(
    {"clean", "publishing", "needs_review"}
)
_RESERVATION_PAIR_IDENTITY_FIELDS = (
    "reservation_id",
    "task_instance_id",
    "client_request_id",
    "operation_id",
    "lease_id",
    "generation",
)

_MEASUREMENT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
_MEASUREMENT_LOCATOR_RE = re.compile(
    r"^storage-measurements/[A-Za-z0-9_-]+\.json$"
)


@dataclass(frozen=True, slots=True)
class StorageMeasurementPublicationCandidate:
    """Exact pure input for a future immutable measurement publisher.

    The caller supplies every variable typed field.  This candidate fixes the
    schema/root/filesystem/sampler/method constants and freezes the validated
    record, canonical bytes, locator and digest without proving where the
    values came from or granting any publication, capacity or write authority.
    """

    measurement_record: dict[str, Any]
    measurement_bytes: bytes
    measurement_locator: str
    measurement_digest: str
    volume_identity_proven: bool = field(default=False, init=False)
    filesystem_proven: bool = field(default=False, init=False)
    path_protection_proven: bool = field(default=False, init=False)
    same_volume_proven: bool = field(default=False, init=False)
    sample_currentness_proven: bool = field(default=False, init=False)
    fresh_capacity_admission_granted: bool = field(default=False, init=False)
    business_write_count: int = field(default=0, init=False)
    write_authority_granted: bool = field(default=False, init=False)


@dataclass(frozen=True, slots=True)
class FreshReservationPairPublishingTransition:
    """Pure fresh-measurement proposal for one reservation pair admission.

    The result freezes the exact clean-ledger predecessor, validated
    measurement candidate, capacity arithmetic, and publishing-ledger
    successor bytes.  It performs no sampling, publication, locking, CAS, or
    business write and grants no runtime authority.
    """

    clean_ledger_record: dict[str, Any]
    clean_ledger_bytes: bytes
    clean_ledger_digest: str
    measurement_record: dict[str, Any]
    measurement_bytes: bytes
    measurement_locator: str
    measurement_digest: str
    required_capacity_delta_bytes: int
    usable_headroom_bytes: int
    publishing_ledger_record: dict[str, Any]
    publishing_ledger_bytes: bytes
    publishing_ledger_digest: str
    volume_identity_proven: bool = field(default=False, init=False)
    filesystem_proven: bool = field(default=False, init=False)
    path_protection_proven: bool = field(default=False, init=False)
    same_volume_proven: bool = field(default=False, init=False)
    measurement_publication_proven: bool = field(default=False, init=False)
    sample_currentness_proven: bool = field(default=False, init=False)
    namespace_completeness_proven: bool = field(default=False, init=False)
    fresh_capacity_admission_granted: bool = field(default=False, init=False)
    capacity_cas_authority_granted: bool = field(default=False, init=False)
    business_write_count: int = field(default=0, init=False)
    write_authority_granted: bool = field(default=False, init=False)


@dataclass(frozen=True, slots=True)
class ReservationAccountingEntrySnapshot:
    """One fully validated chargeable reservation/ledger entry pair."""

    reservation_id: str
    reservation_revision: int
    state: str
    reserved_bytes: int
    resolution_extra_bytes: int
    reservation_digest: str
    operation_id: str | None
    client_request_id: str
    lease_id: str
    generation: int


@dataclass(frozen=True, slots=True)
class CleanReservationLedgerAccountingSnapshot:
    """Frozen structural proof for caller-supplied clean accounting only."""

    task_instance_id: str
    ledger_revision: int
    ledger_digest: str
    measurement_id: str
    measurement_digest: str
    measurement_locator: str
    source_ledger_revision: int
    measured_free_bytes: int
    held_total_bytes: int
    entries: tuple[ReservationAccountingEntrySnapshot, ...]
    namespace_completeness_proven: bool = field(default=False, init=False)
    fresh_capacity_admission_granted: bool = field(default=False, init=False)
    write_authority_granted: bool = field(default=False, init=False)


@dataclass(frozen=True, slots=True)
class ReservationPairPrefixClassification:
    """Pure classification of one observed reservation pair prefix.

    ``prefix_state`` is one of ``expected``, ``desired`` or ``third``.
    ``observed_state`` separately records whether the durable reservation was
    supplied as ``present`` or ``absent``.  An absent record is ``expected``
    only for a create transition whose expected digest is null.

    The result says nothing about physical namespace completeness, storage
    freshness or write authority.
    """

    task_instance_id: str
    reservation_id: str
    expected_reservation_digest: str | None
    desired_reservation_digest: str
    observed_state: str
    observed_reservation_digest: str | None
    prefix_state: str
    namespace_completeness_proven: bool = field(default=False, init=False)
    fresh_capacity_admission_granted: bool = field(default=False, init=False)
    business_write_count: int = field(default=0, init=False)
    write_authority_granted: bool = field(default=False, init=False)


def storage_measurement_digest(record: Mapping[str, Any]) -> str:
    """Return the frozen storage-measurement projection digest."""

    return canonical_projection_digest(
        STORAGE_MEASUREMENT_DOMAIN,
        record,
        STORAGE_MEASUREMENT_DIGEST_FIELDS,
    )


def reservation_digest(record: Mapping[str, Any]) -> str:
    """Return the frozen reservation identity digest."""

    return canonical_projection_digest(
        RESERVATION_DOMAIN,
        record,
        RESERVATION_DIGEST_FIELDS,
    )


def gc_manifest_digest(record: Mapping[str, Any]) -> str:
    """Return the frozen reservation GC-manifest digest."""

    return canonical_projection_digest(
        GC_MANIFEST_DOMAIN,
        record,
        GC_MANIFEST_DIGEST_FIELDS,
    )


def reservation_ledger_digest(record: Mapping[str, Any]) -> str:
    """Return the frozen reservation-ledger projection digest."""

    return canonical_projection_digest(
        RESERVATION_LEDGER_DOMAIN,
        record,
        RESERVATION_LEDGER_DIGEST_FIELDS,
    )


def _require_mapping(value: Any, *, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ContinuationCanonicalJsonError(f"{label} must be an object")
    return value


def _require_positive_integer(value: Any, *, label: str) -> int:
    checked = _require_non_negative_integer(value, label=label)
    if checked < 1:
        raise ContinuationCanonicalJsonError(f"{label} must be at least 1")
    return checked


def _require_nullable_safe_identity(value: Any, *, label: str) -> str | None:
    if value is None:
        return None
    return _require_safe_identity(value, label=label)


def _require_nullable_digest(value: Any, *, label: str) -> str | None:
    if value is None:
        return None
    return _require_digest(value, label=label)


def _require_measurement_id(value: Any) -> str:
    if not isinstance(value, str) or _MEASUREMENT_ID_RE.fullmatch(value) is None:
        raise ContinuationCanonicalJsonError(
            "storage measurement measurement_id is invalid"
        )
    return value


def _require_measurement_locator(value: Any) -> str:
    if not isinstance(value, str) or _MEASUREMENT_LOCATOR_RE.fullmatch(value) is None:
        raise ContinuationCanonicalJsonError(
            "reservation ledger measurement_locator is invalid"
        )
    return value


def _validate_gc_manifest(value: Any) -> list[str]:
    if not isinstance(value, list):
        raise ContinuationCanonicalJsonError(
            "reservation gc_manifest must be an array"
        )
    checked = [
        _require_safe_locator(locator, label="reservation gc_manifest locator")
        for locator in value
    ]
    if len(set(checked)) != len(checked) or checked != sorted(checked):
        raise ContinuationCanonicalJsonError(
            "reservation gc_manifest must be unique and sorted"
        )
    return checked


def validate_storage_measurement(record: Mapping[str, Any]) -> dict[str, Any]:
    """Strictly validate one typed immutable storage measurement."""

    record = _require_mapping(record, label="storage measurement")
    _require_exact_fields(
        record,
        STORAGE_MEASUREMENT_FIELDS,
        label="storage measurement",
    )
    if record["schema_version"] != STORAGE_MEASUREMENT_SCHEMA_VERSION:
        raise ContinuationCanonicalJsonError(
            "storage measurement schema_version is invalid"
        )
    _require_safe_identity(
        record["task_instance_id"], label="storage measurement task_instance_id"
    )
    _require_measurement_id(record["measurement_id"])
    _require_non_negative_integer(
        record["source_ledger_revision"],
        label="storage measurement source_ledger_revision",
    )
    if record["storage_root_locator"] != "continuation":
        raise ContinuationCanonicalJsonError(
            "storage measurement storage_root_locator is invalid"
        )
    _require_safe_identity(
        record["volume_identity"], label="storage measurement volume_identity"
    )
    if record["filesystem"] != "NTFS":
        raise ContinuationCanonicalJsonError(
            "storage measurement filesystem must be NTFS"
        )
    sampler_version = _require_non_negative_integer(
        record["sampler_version"], label="storage measurement sampler_version"
    )
    if sampler_version != 1:
        raise ContinuationCanonicalJsonError(
            "storage measurement sampler_version must be 1"
        )
    if record["measurement_method"] != "GetDiskFreeSpaceExW":
        raise ContinuationCanonicalJsonError(
            "storage measurement measurement_method is invalid"
        )
    total_bytes = _require_non_negative_integer(
        record["total_bytes"], label="storage measurement total_bytes"
    )
    volume_free_bytes = _require_non_negative_integer(
        record["volume_free_bytes"],
        label="storage measurement volume_free_bytes",
    )
    caller_available_bytes = _require_non_negative_integer(
        record["caller_available_bytes"],
        label="storage measurement caller_available_bytes",
    )
    if caller_available_bytes > min(volume_free_bytes, total_bytes):
        raise ContinuationCanonicalJsonError(
            "storage measurement caller_available_bytes exceeds its typed bounds"
        )
    _require_timestamp(
        record["measured_at"], label="storage measurement measured_at"
    )
    stored_digest = _require_digest(
        record["measurement_digest"], label="storage measurement measurement_digest"
    )
    if stored_digest != storage_measurement_digest(record):
        raise ContinuationCanonicalJsonError(
            "storage measurement measurement_digest conflicts"
        )
    return dict(record)


def build_storage_measurement_publication_candidate(
    *,
    task_instance_id: str,
    measurement_id: str,
    source_ledger_revision: int,
    volume_identity: str,
    total_bytes: int,
    volume_free_bytes: int,
    caller_available_bytes: int,
    measured_at: str,
) -> StorageMeasurementPublicationCandidate:
    """Build one validated canonical measurement publication candidate.

    This pure builder intentionally accepts no filesystem/provider verdict,
    currentness flag, lock proof, publisher seam or capacity-authority input.
    It does not generate identities or timestamps and performs no I/O.
    """

    record: dict[str, Any] = {
        "schema_version": STORAGE_MEASUREMENT_SCHEMA_VERSION,
        "task_instance_id": task_instance_id,
        "measurement_id": measurement_id,
        "source_ledger_revision": source_ledger_revision,
        "storage_root_locator": "continuation",
        "volume_identity": volume_identity,
        "filesystem": "NTFS",
        "sampler_version": 1,
        "measurement_method": "GetDiskFreeSpaceExW",
        "total_bytes": total_bytes,
        "volume_free_bytes": volume_free_bytes,
        "caller_available_bytes": caller_available_bytes,
        "measured_at": measured_at,
    }
    record["measurement_digest"] = storage_measurement_digest(record)
    checked = validate_storage_measurement(record)
    locator = f"storage-measurements/{checked['measurement_id']}.json"
    return StorageMeasurementPublicationCandidate(
        measurement_record=checked,
        measurement_bytes=canonical_json_bytes(checked),
        measurement_locator=locator,
        measurement_digest=checked["measurement_digest"],
    )


def _validate_storage_measurement_publication_candidate(
    candidate: Any,
) -> tuple[dict[str, Any], bytes, str]:
    """Revalidate every caller-visible field of one typed candidate."""

    if type(candidate) is not StorageMeasurementPublicationCandidate:
        raise ContinuationCanonicalJsonError(
            "fresh reservation transition requires a storage measurement candidate"
        )
    if type(candidate.measurement_record) is not dict:
        raise ContinuationCanonicalJsonError(
            "storage measurement candidate record must be a plain object"
        )
    checked = validate_storage_measurement(candidate.measurement_record)
    expected_bytes = canonical_json_bytes(checked)
    if (
        type(candidate.measurement_bytes) is not bytes
        or candidate.measurement_bytes != expected_bytes
    ):
        raise ContinuationCanonicalJsonError(
            "storage measurement candidate canonical bytes conflict"
        )
    expected_locator = f"storage-measurements/{checked['measurement_id']}.json"
    if candidate.measurement_locator != expected_locator:
        raise ContinuationCanonicalJsonError(
            "storage measurement candidate locator conflicts"
        )
    if candidate.measurement_digest != checked["measurement_digest"]:
        raise ContinuationCanonicalJsonError(
            "storage measurement candidate digest conflicts"
        )
    for field_name in (
        "volume_identity_proven",
        "filesystem_proven",
        "path_protection_proven",
        "same_volume_proven",
        "sample_currentness_proven",
        "fresh_capacity_admission_granted",
        "write_authority_granted",
    ):
        if getattr(candidate, field_name) is not False:
            raise ContinuationCanonicalJsonError(
                f"storage measurement candidate authority field is invalid: {field_name}"
            )
    if (
        type(candidate.business_write_count) is not int
        or candidate.business_write_count != 0
    ):
        raise ContinuationCanonicalJsonError(
            "storage measurement candidate business_write_count must be zero"
        )
    return checked, expected_bytes, expected_locator


def validate_reservation(record: Mapping[str, Any]) -> dict[str, Any]:
    """Strictly validate one durable reservation record and its self-digests."""

    record = _require_mapping(record, label="reservation")
    _require_exact_fields(record, RESERVATION_FIELDS, label="reservation")
    if record["schema_version"] != RESERVATION_SCHEMA_VERSION:
        raise ContinuationCanonicalJsonError("reservation schema_version is invalid")
    for field in (
        "reservation_id",
        "task_instance_id",
        "client_request_id",
        "lease_id",
    ):
        _require_safe_identity(record[field], label=f"reservation {field}")
    operation_id = _require_nullable_safe_identity(
        record["operation_id"], label="reservation operation_id"
    )
    _require_non_negative_integer(
        record["generation"], label="reservation generation"
    )
    _require_positive_integer(record["revision"], label="reservation revision")
    state = record["state"]
    if not isinstance(state, str) or state not in RESERVATION_STATES:
        raise ContinuationCanonicalJsonError("reservation state is invalid")
    if state == "operation_owned" and operation_id is None:
        raise ContinuationCanonicalJsonError(
            "operation_owned reservation requires operation_id"
        )
    _require_non_negative_integer(
        record["reserved_bytes"], label="reservation reserved_bytes"
    )
    _require_non_negative_integer(
        record["resolution_extra_bytes"],
        label="reservation resolution_extra_bytes",
    )
    _require_timestamp(record["created_at"], label="reservation created_at")
    _require_timestamp(record["updated_at"], label="reservation updated_at")
    manifest = _validate_gc_manifest(record["gc_manifest"])
    gc_state = record["gc_state"]
    if not isinstance(gc_state, str) or gc_state not in RESERVATION_GC_STATES:
        raise ContinuationCanonicalJsonError("reservation gc_state is invalid")

    if gc_state == "none":
        if manifest or record["gc_manifest_digest"] is not None:
            raise ContinuationCanonicalJsonError(
                "reservation gc_state none requires empty manifest and null digest"
            )
    else:
        if state in {"held", "operation_owned"}:
            raise ContinuationCanonicalJsonError(
                "held or operation_owned reservation cannot enter GC"
            )
        stored_manifest_digest = _require_digest(
            record["gc_manifest_digest"], label="reservation gc_manifest_digest"
        )
        if stored_manifest_digest != gc_manifest_digest(record):
            raise ContinuationCanonicalJsonError(
                "reservation gc_manifest_digest conflicts"
            )
    if gc_state == "deleting" and state != "reclaimable":
        raise ContinuationCanonicalJsonError(
            "deleting reservation must be reclaimable"
        )
    if state == "released" and gc_state != "complete":
        raise ContinuationCanonicalJsonError(
            "released reservation requires verified complete GC"
        )

    stored_reservation_digest = _require_digest(
        record["reservation_digest"], label="reservation reservation_digest"
    )
    if stored_reservation_digest != reservation_digest(record):
        raise ContinuationCanonicalJsonError(
            "reservation reservation_digest conflicts"
        )
    checked = dict(record)
    checked["gc_manifest"] = list(manifest)
    return checked


def _validate_reservation_ledger_entry(
    entry: Any,
    *,
    index: int,
) -> dict[str, Any]:
    label = f"reservation ledger entry {index}"
    entry = _require_mapping(entry, label=label)
    _require_exact_fields(entry, RESERVATION_LEDGER_ENTRY_FIELDS, label=label)
    for field in ("reservation_id", "client_request_id", "lease_id"):
        _require_safe_identity(entry[field], label=f"{label} {field}")
    operation_id = _require_nullable_safe_identity(
        entry["operation_id"], label=f"{label} operation_id"
    )
    _require_positive_integer(
        entry["reservation_revision"], label=f"{label} reservation_revision"
    )
    state = entry["state"]
    if not isinstance(state, str) or state not in CHARGEABLE_RESERVATION_STATES:
        raise ContinuationCanonicalJsonError(f"{label} state is invalid")
    if state == "operation_owned" and operation_id is None:
        raise ContinuationCanonicalJsonError(
            f"{label} operation_owned state requires operation_id"
        )
    _require_non_negative_integer(
        entry["reserved_bytes"], label=f"{label} reserved_bytes"
    )
    _require_non_negative_integer(
        entry["resolution_extra_bytes"],
        label=f"{label} resolution_extra_bytes",
    )
    _require_digest(
        entry["reservation_digest"], label=f"{label} reservation_digest"
    )
    _require_non_negative_integer(
        entry["generation"], label=f"{label} generation"
    )
    return dict(entry)


def _validate_pending_transition(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    value = _require_mapping(value, label="reservation ledger pending_transition")
    _require_exact_fields(
        value,
        RESERVATION_LEDGER_PENDING_FIELDS,
        label="reservation ledger pending_transition",
    )
    reservation_id = _require_safe_identity(
        value["reservation_id"],
        label="reservation ledger pending_transition reservation_id",
    )
    _require_nullable_digest(
        value["expected_reservation_digest"],
        label="reservation ledger pending_transition expected_reservation_digest",
    )
    desired = validate_reservation(value["desired_reservation"])
    if desired["reservation_id"] != reservation_id:
        raise ContinuationCanonicalJsonError(
            "reservation ledger pending_transition reservation identity conflicts"
        )
    return {
        "reservation_id": reservation_id,
        "expected_reservation_digest": value["expected_reservation_digest"],
        "desired_reservation": desired,
    }


def validate_reservation_ledger(record: Mapping[str, Any]) -> dict[str, Any]:
    """Strictly validate a reservation ledger without granting capacity."""

    record = _require_mapping(record, label="reservation ledger")
    _require_exact_fields(
        record,
        RESERVATION_LEDGER_FIELDS,
        label="reservation ledger",
    )
    if record["schema_version"] != RESERVATION_LEDGER_SCHEMA_VERSION:
        raise ContinuationCanonicalJsonError(
            "reservation ledger schema_version is invalid"
        )
    _require_safe_identity(
        record["task_instance_id"], label="reservation ledger task_instance_id"
    )
    _require_non_negative_integer(
        record["ledger_revision"], label="reservation ledger ledger_revision"
    )
    _require_non_negative_integer(
        record["measured_free_bytes"],
        label="reservation ledger measured_free_bytes",
    )
    _require_digest(
        record["measurement_digest"],
        label="reservation ledger measurement_digest",
    )
    held_total = _require_non_negative_integer(
        record["held_total_bytes"], label="reservation ledger held_total_bytes"
    )
    if not isinstance(record["entries"], list):
        raise ContinuationCanonicalJsonError(
            "reservation ledger entries must be an array"
        )
    entries: list[dict[str, Any]] = []
    seen: set[str] = set()
    calculated_total = 0
    for index, raw_entry in enumerate(record["entries"]):
        entry = _validate_reservation_ledger_entry(raw_entry, index=index)
        reservation_id = entry["reservation_id"]
        if reservation_id in seen:
            raise ContinuationCanonicalJsonError(
                "reservation ledger repeats a reservation identity"
            )
        seen.add(reservation_id)
        calculated_total += entry["reserved_bytes"] + entry["resolution_extra_bytes"]
        entries.append(entry)
    if calculated_total != held_total:
        raise ContinuationCanonicalJsonError(
            "reservation ledger held_total_bytes is not fully accounted"
        )
    _require_timestamp(record["updated_at"], label="reservation ledger updated_at")
    accounting_state = record["accounting_state"]
    if (
        not isinstance(accounting_state, str)
        or accounting_state not in RESERVATION_LEDGER_ACCOUNTING_STATES
    ):
        raise ContinuationCanonicalJsonError(
            "reservation ledger accounting_state is invalid"
        )
    pending = _validate_pending_transition(record["pending_transition"])
    if accounting_state == "clean" and pending is not None:
        raise ContinuationCanonicalJsonError(
            "clean reservation ledger requires null pending_transition"
        )
    if accounting_state == "publishing" and pending is None:
        raise ContinuationCanonicalJsonError(
            "publishing reservation ledger requires pending_transition"
        )
    _require_measurement_locator(record["measurement_locator"])
    stored_digest = _require_digest(
        record["ledger_digest"], label="reservation ledger ledger_digest"
    )
    if stored_digest != reservation_ledger_digest(record):
        raise ContinuationCanonicalJsonError(
            "reservation ledger ledger_digest conflicts"
        )
    checked = dict(record)
    checked["entries"] = entries
    checked["pending_transition"] = pending
    return checked


def _reservation_ledger_entry_from_record(
    reservation: Mapping[str, Any],
) -> dict[str, Any]:
    checked = validate_reservation(reservation)
    if checked["state"] not in CHARGEABLE_RESERVATION_STATES:
        raise ContinuationCanonicalJsonError(
            "reservation pair transition requires a chargeable desired state"
        )
    return {
        field: checked["revision" if field == "reservation_revision" else field]
        for field in RESERVATION_LEDGER_ENTRY_FIELDS
    }


def _require_reservation_pair_identity(
    left: Mapping[str, Any],
    right: Mapping[str, Any],
) -> None:
    for field in _RESERVATION_PAIR_IDENTITY_FIELDS:
        if left[field] != right[field]:
            raise ContinuationCanonicalJsonError(
                f"reservation pair identity changed: {field}"
            )


def _validate_publishing_pair_context(
    ledger: Mapping[str, Any],
) -> tuple[
    dict[str, Any],
    dict[str, Any],
    dict[str, Any],
    int | None,
]:
    checked_ledger = validate_reservation_ledger(ledger)
    if (
        checked_ledger["accounting_state"] != "publishing"
        or checked_ledger["pending_transition"] is None
    ):
        raise ContinuationCanonicalJsonError(
            "reservation pair recovery requires a publishing ledger"
        )

    pending = checked_ledger["pending_transition"]
    desired = validate_reservation(pending["desired_reservation"])
    if desired["task_instance_id"] != checked_ledger["task_instance_id"]:
        raise ContinuationCanonicalJsonError(
            "reservation pair desired task identity conflicts with ledger"
        )
    desired_entry = _reservation_ledger_entry_from_record(desired)

    matching_indexes = [
        index
        for index, entry in enumerate(checked_ledger["entries"])
        if entry["reservation_id"] == desired["reservation_id"]
    ]
    expected_digest = pending["expected_reservation_digest"]
    if expected_digest is None:
        if matching_indexes:
            raise ContinuationCanonicalJsonError(
                "reservation pair create conflicts with an existing ledger entry"
            )
        if desired["revision"] != 1:
            raise ContinuationCanonicalJsonError(
                "reservation pair create requires desired revision 1"
            )
        existing_index = None
    else:
        if len(matching_indexes) != 1:
            raise ContinuationCanonicalJsonError(
                "reservation pair update requires one expected ledger entry"
            )
        existing_index = matching_indexes[0]
        existing_entry = checked_ledger["entries"][existing_index]
        if existing_entry["reservation_digest"] != expected_digest:
            raise ContinuationCanonicalJsonError(
                "reservation pair expected digest conflicts with ledger entry"
            )
        if desired["revision"] != existing_entry["reservation_revision"] + 1:
            raise ContinuationCanonicalJsonError(
                "reservation pair desired revision must advance exactly once"
            )
        for field in (
            "reservation_id",
            "client_request_id",
            "operation_id",
            "lease_id",
            "generation",
        ):
            if desired_entry[field] != existing_entry[field]:
                raise ContinuationCanonicalJsonError(
                    f"reservation pair desired identity conflicts with ledger entry: {field}"
                )

    return checked_ledger, pending, desired, existing_index


def build_reservation_pair_publishing_transition(
    ledger: Mapping[str, Any],
    expected_reservation: Mapping[str, Any] | None,
    desired_reservation: Mapping[str, Any],
    *,
    updated_at: str,
) -> dict[str, Any]:
    """Build the pure clean→publishing half of one reservation pair CAS.

    The caller supplies the complete expected record for an update, or
    ``None`` for a create.  This function validates that the clean ledger
    contains exactly that predecessor, freezes the desired typed reservation
    in ``pending_transition`` and advances only the ledger revision/state.
    Entries and held-total accounting remain unchanged until completion.
    """

    checked_ledger = validate_reservation_ledger(ledger)
    if (
        checked_ledger["accounting_state"] != "clean"
        or checked_ledger["pending_transition"] is not None
    ):
        raise ContinuationCanonicalJsonError(
            "reservation pair transition must start from a clean ledger"
        )
    desired = validate_reservation(desired_reservation)
    if desired["task_instance_id"] != checked_ledger["task_instance_id"]:
        raise ContinuationCanonicalJsonError(
            "reservation pair desired task identity conflicts with ledger"
        )
    _reservation_ledger_entry_from_record(desired)

    matching_entries = [
        entry
        for entry in checked_ledger["entries"]
        if entry["reservation_id"] == desired["reservation_id"]
    ]
    if expected_reservation is None:
        if matching_entries:
            raise ContinuationCanonicalJsonError(
                "reservation pair create conflicts with an existing ledger entry"
            )
        if desired["revision"] != 1:
            raise ContinuationCanonicalJsonError(
                "reservation pair create requires desired revision 1"
            )
        expected_digest = None
    else:
        expected = validate_reservation(expected_reservation)
        if expected["state"] not in CHARGEABLE_RESERVATION_STATES:
            raise ContinuationCanonicalJsonError(
                "reservation pair expected record must be chargeable"
            )
        _require_reservation_pair_identity(expected, desired)
        if desired["revision"] != expected["revision"] + 1:
            raise ContinuationCanonicalJsonError(
                "reservation pair desired revision must advance exactly once"
            )
        expected_entry = _reservation_ledger_entry_from_record(expected)
        if len(matching_entries) != 1 or matching_entries[0] != expected_entry:
            raise ContinuationCanonicalJsonError(
                "reservation pair expected record conflicts with clean ledger"
            )
        expected_digest = expected["reservation_digest"]

    checked_updated_at = _require_timestamp(
        updated_at, label="reservation pair publishing updated_at"
    )
    publishing = {
        **checked_ledger,
        "ledger_revision": checked_ledger["ledger_revision"] + 1,
        "accounting_state": "publishing",
        "pending_transition": {
            "reservation_id": desired["reservation_id"],
            "expected_reservation_digest": expected_digest,
            "desired_reservation": desired,
        },
        "updated_at": checked_updated_at,
    }
    publishing["ledger_digest"] = reservation_ledger_digest(publishing)
    validated = validate_reservation_ledger(publishing)
    _validate_publishing_pair_context(validated)
    return validated


def build_fresh_reservation_pair_publishing_transition(
    clean_ledger: Mapping[str, Any],
    clean_ledger_bytes: bytes,
    measurement_candidate: StorageMeasurementPublicationCandidate,
    expected_reservation: Mapping[str, Any] | None,
    desired_reservation: Mapping[str, Any],
    *,
    updated_at: str,
) -> FreshReservationPairPublishingTransition:
    """Build a capacity-checked zero-authority publishing proposal.

    The caller supplies the exact canonical clean-ledger bytes and an already
    constructed measurement candidate.  This function revalidates both, binds
    the candidate to the clean predecessor revision, computes only the newly
    required reservation charge, and returns the publishing successor bytes.
    It does not prove freshness or publication and performs no CAS.
    """

    checked_clean = validate_reservation_ledger(clean_ledger)
    if (
        checked_clean["accounting_state"] != "clean"
        or checked_clean["pending_transition"] is not None
    ):
        raise ContinuationCanonicalJsonError(
            "fresh reservation transition requires a clean ledger predecessor"
        )
    expected_clean_bytes = canonical_json_bytes(checked_clean)
    if (
        type(clean_ledger_bytes) is not bytes
        or clean_ledger_bytes != expected_clean_bytes
    ):
        raise ContinuationCanonicalJsonError(
            "fresh reservation transition clean ledger bytes conflict"
        )

    checked_measurement, measurement_bytes, measurement_locator = (
        _validate_storage_measurement_publication_candidate(measurement_candidate)
    )
    if checked_measurement["task_instance_id"] != checked_clean["task_instance_id"]:
        raise ContinuationCanonicalJsonError(
            "fresh storage measurement task identity conflicts with clean ledger"
        )
    if (
        checked_measurement["source_ledger_revision"]
        != checked_clean["ledger_revision"]
    ):
        raise ContinuationCanonicalJsonError(
            "fresh storage measurement source revision conflicts with clean ledger"
        )

    base_publishing = build_reservation_pair_publishing_transition(
        checked_clean,
        expected_reservation,
        desired_reservation,
        updated_at=updated_at,
    )
    desired = base_publishing["pending_transition"]["desired_reservation"]
    desired_charge = desired["reserved_bytes"] + desired["resolution_extra_bytes"]
    if expected_reservation is None:
        required_capacity_delta = desired_charge
    else:
        expected = validate_reservation(expected_reservation)
        expected_charge = (
            expected["reserved_bytes"] + expected["resolution_extra_bytes"]
        )
        required_capacity_delta = max(0, desired_charge - expected_charge)
        if required_capacity_delta == 0:
            raise ContinuationCanonicalJsonError(
                "fresh reservation transition requires a capacity-increasing update"
            )

    usable_headroom = max(
        0,
        checked_measurement["caller_available_bytes"]
        - checked_clean["held_total_bytes"],
    )
    if required_capacity_delta > usable_headroom:
        raise ContinuationCanonicalJsonError(
            "fresh reservation transition exceeds usable capacity headroom"
        )

    publishing = {
        **base_publishing,
        "measured_free_bytes": checked_measurement["caller_available_bytes"],
        "measurement_digest": checked_measurement["measurement_digest"],
        "measurement_locator": measurement_locator,
    }
    publishing["ledger_digest"] = reservation_ledger_digest(publishing)
    checked_publishing = validate_reservation_ledger(publishing)
    _validate_publishing_pair_context(checked_publishing)
    publishing_bytes = canonical_json_bytes(checked_publishing)

    return FreshReservationPairPublishingTransition(
        clean_ledger_record=checked_clean,
        clean_ledger_bytes=expected_clean_bytes,
        clean_ledger_digest=checked_clean["ledger_digest"],
        measurement_record=checked_measurement,
        measurement_bytes=measurement_bytes,
        measurement_locator=measurement_locator,
        measurement_digest=checked_measurement["measurement_digest"],
        required_capacity_delta_bytes=required_capacity_delta,
        usable_headroom_bytes=usable_headroom,
        publishing_ledger_record=checked_publishing,
        publishing_ledger_bytes=publishing_bytes,
        publishing_ledger_digest=checked_publishing["ledger_digest"],
    )


def classify_reservation_pair_prefix(
    publishing_ledger: Mapping[str, Any],
    observed_reservation: Mapping[str, Any] | None,
) -> ReservationPairPrefixClassification:
    """Classify one caller-observed reservation as expected/desired/third.

    A structurally invalid supplied record is rejected.  A valid record with a
    different identity or digest is classified as ``third`` rather than being
    interpreted as absence or a recoverable predecessor.
    """

    checked_ledger, pending, desired, _existing_index = (
        _validate_publishing_pair_context(publishing_ledger)
    )
    expected_digest = pending["expected_reservation_digest"]
    if observed_reservation is None:
        observed_state = "absent"
        observed_digest = None
        prefix_state = "expected" if expected_digest is None else "third"
    else:
        observed = validate_reservation(observed_reservation)
        observed_state = "present"
        observed_digest = observed["reservation_digest"]
        same_identity = all(
            observed[field] == desired[field]
            for field in _RESERVATION_PAIR_IDENTITY_FIELDS
        )
        if observed == desired:
            prefix_state = "desired"
        elif (
            same_identity
            and expected_digest is not None
            and observed_digest == expected_digest
        ):
            prefix_state = "expected"
        else:
            prefix_state = "third"

    return ReservationPairPrefixClassification(
        task_instance_id=checked_ledger["task_instance_id"],
        reservation_id=desired["reservation_id"],
        expected_reservation_digest=expected_digest,
        desired_reservation_digest=desired["reservation_digest"],
        observed_state=observed_state,
        observed_reservation_digest=observed_digest,
        prefix_state=prefix_state,
    )


def complete_reservation_pair_transition(
    publishing_ledger: Mapping[str, Any],
    actual_reservation: Mapping[str, Any],
    *,
    updated_at: str,
) -> dict[str, Any]:
    """Build the pure publishing→clean successor for an exact desired record.

    Completion is allowed only when the caller-supplied durable reservation is
    the exact desired record stored in the publishing ledger.  Existing entry
    order is preserved; a create appends the new entry.  The successor fully
    recomputes held bytes, including ``resolution_extra_bytes``.
    """

    checked_ledger, _pending, desired, existing_index = (
        _validate_publishing_pair_context(publishing_ledger)
    )
    classification = classify_reservation_pair_prefix(
        checked_ledger,
        actual_reservation,
    )
    if classification.prefix_state != "desired":
        raise ContinuationCanonicalJsonError(
            "reservation pair completion requires the exact desired record"
        )

    desired_entry = _reservation_ledger_entry_from_record(desired)
    entries = [dict(entry) for entry in checked_ledger["entries"]]
    if existing_index is None:
        entries.append(desired_entry)
    else:
        entries[existing_index] = desired_entry
    held_total = sum(
        entry["reserved_bytes"] + entry["resolution_extra_bytes"]
        for entry in entries
    )
    checked_updated_at = _require_timestamp(
        updated_at, label="reservation pair completion updated_at"
    )
    clean = {
        **checked_ledger,
        "ledger_revision": checked_ledger["ledger_revision"] + 1,
        "held_total_bytes": held_total,
        "entries": entries,
        "accounting_state": "clean",
        "pending_transition": None,
        "updated_at": checked_updated_at,
    }
    clean["ledger_digest"] = reservation_ledger_digest(clean)
    return validate_reservation_ledger(clean)


def _validate_supplied_reservation_records(
    value: Any,
) -> dict[str, dict[str, Any]]:
    records: dict[str, dict[str, Any]] = {}
    if isinstance(value, Mapping):
        raw_items = list(value.items())
        for key, raw_record in raw_items:
            reservation_id = _require_safe_identity(
                key, label="supplied reservation record key"
            )
            checked = validate_reservation(raw_record)
            if checked["reservation_id"] != reservation_id:
                raise ContinuationCanonicalJsonError(
                    "supplied reservation key conflicts with record identity"
                )
            records[reservation_id] = checked
        return records
    if not isinstance(value, (list, tuple)):
        raise ContinuationCanonicalJsonError(
            "supplied reservation records must be an object or array"
        )
    for raw_record in value:
        checked = validate_reservation(raw_record)
        reservation_id = checked["reservation_id"]
        if reservation_id in records:
            raise ContinuationCanonicalJsonError(
                "supplied reservation records repeat an identity"
            )
        records[reservation_id] = checked
    return records


def validate_clean_reservation_ledger_accounting(
    measurement: Mapping[str, Any],
    ledger: Mapping[str, Any],
    reservation_records: Any,
) -> CleanReservationLedgerAccountingSnapshot:
    """Validate exact caller-supplied clean reservation accounting.

    The caller is responsible for acquiring the required task state lock,
    safely resolving and reading the artifacts, proving the physical namespace
    complete, and deciding whether a measurement is current enough for a new
    admission.  This pure function validates only the supplied typed records
    and always returns all authority flags as ``False``.
    """

    checked_measurement = validate_storage_measurement(measurement)
    checked_ledger = validate_reservation_ledger(ledger)
    if (
        checked_ledger["accounting_state"] != "clean"
        or checked_ledger["pending_transition"] is not None
    ):
        raise ContinuationCanonicalJsonError(
            "clean reservation accounting requires a clean ledger"
        )
    if checked_measurement["task_instance_id"] != checked_ledger["task_instance_id"]:
        raise ContinuationCanonicalJsonError(
            "storage measurement task identity conflicts with reservation ledger"
        )
    if checked_measurement["source_ledger_revision"] >= checked_ledger["ledger_revision"]:
        raise ContinuationCanonicalJsonError(
            "storage measurement must reference an earlier ledger revision"
        )
    expected_locator = (
        f"storage-measurements/{checked_measurement['measurement_id']}.json"
    )
    if checked_ledger["measurement_locator"] != expected_locator:
        raise ContinuationCanonicalJsonError(
            "reservation ledger measurement_locator conflicts with measurement_id"
        )
    if checked_ledger["measurement_digest"] != checked_measurement["measurement_digest"]:
        raise ContinuationCanonicalJsonError(
            "reservation ledger measurement_digest conflicts with measurement"
        )
    if (
        checked_ledger["measured_free_bytes"]
        != checked_measurement["caller_available_bytes"]
    ):
        raise ContinuationCanonicalJsonError(
            "reservation ledger measured_free_bytes conflicts with measurement"
        )

    supplied = _validate_supplied_reservation_records(reservation_records)
    entry_ids = tuple(entry["reservation_id"] for entry in checked_ledger["entries"])
    if set(supplied) != set(entry_ids):
        raise ContinuationCanonicalJsonError(
            "supplied reservation records do not exactly cover ledger entries"
        )

    snapshots: list[ReservationAccountingEntrySnapshot] = []
    calculated_total = 0
    for entry in checked_ledger["entries"]:
        reservation = supplied[entry["reservation_id"]]
        if reservation["task_instance_id"] != checked_ledger["task_instance_id"]:
            raise ContinuationCanonicalJsonError(
                "reservation task identity conflicts with ledger"
            )
        expected_entry = {
            field: reservation[
                "revision" if field == "reservation_revision" else field
            ]
            for field in RESERVATION_LEDGER_ENTRY_FIELDS
        }
        if entry != expected_entry:
            raise ContinuationCanonicalJsonError(
                "reservation record conflicts with its ledger entry"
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
            "reservation accounting total conflicts with ledger held_total_bytes"
        )

    return CleanReservationLedgerAccountingSnapshot(
        task_instance_id=checked_ledger["task_instance_id"],
        ledger_revision=checked_ledger["ledger_revision"],
        ledger_digest=checked_ledger["ledger_digest"],
        measurement_id=checked_measurement["measurement_id"],
        measurement_digest=checked_measurement["measurement_digest"],
        measurement_locator=checked_ledger["measurement_locator"],
        source_ledger_revision=checked_measurement["source_ledger_revision"],
        measured_free_bytes=checked_ledger["measured_free_bytes"],
        held_total_bytes=checked_ledger["held_total_bytes"],
        entries=tuple(snapshots),
    )


__all__ = [
    "CHARGEABLE_RESERVATION_STATES",
    "CleanReservationLedgerAccountingSnapshot",
    "FreshReservationPairPublishingTransition",
    "GC_MANIFEST_DIGEST_FIELDS",
    "GC_MANIFEST_DOMAIN",
    "RESERVATION_DIGEST_FIELDS",
    "RESERVATION_DOMAIN",
    "RESERVATION_FIELDS",
    "RESERVATION_GC_STATES",
    "RESERVATION_LEDGER_ACCOUNTING_STATES",
    "RESERVATION_LEDGER_DIGEST_FIELDS",
    "RESERVATION_LEDGER_DOMAIN",
    "RESERVATION_LEDGER_ENTRY_FIELDS",
    "RESERVATION_LEDGER_FIELDS",
    "RESERVATION_LEDGER_PENDING_FIELDS",
    "RESERVATION_LEDGER_SCHEMA_VERSION",
    "RESERVATION_SCHEMA_VERSION",
    "RESERVATION_STATES",
    "ReservationAccountingEntrySnapshot",
    "ReservationPairPrefixClassification",
    "STORAGE_MEASUREMENT_DIGEST_FIELDS",
    "STORAGE_MEASUREMENT_DOMAIN",
    "STORAGE_MEASUREMENT_FIELDS",
    "STORAGE_MEASUREMENT_SCHEMA_VERSION",
    "StorageMeasurementPublicationCandidate",
    "build_fresh_reservation_pair_publishing_transition",
    "build_storage_measurement_publication_candidate",
    "build_reservation_pair_publishing_transition",
    "classify_reservation_pair_prefix",
    "complete_reservation_pair_transition",
    "gc_manifest_digest",
    "reservation_digest",
    "reservation_ledger_digest",
    "storage_measurement_digest",
    "validate_clean_reservation_ledger_accounting",
    "validate_reservation",
    "validate_reservation_ledger",
    "validate_storage_measurement",
]
