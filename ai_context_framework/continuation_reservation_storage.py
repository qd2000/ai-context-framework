"""Caller-locked reservation pair observation and bounded persistence.

The caller must already hold the task ``state.lock``.  This module performs
bounded exact-path operations against the singleton reservation ledger and the
reservation selected by that ledger's durable publishing transition.  The
mutations implemented here are the exact create/update of that pending desired
reservation record and the final publishing-to-clean ledger CAS.  It never
acquires locks, enumerates directories, samples capacity, starts a clean-to-
publishing admission, activates a transaction, or grants write authority.

Storage seams are injected at the call boundary so a future compatibility
facade can preserve its current path/canonical-record fault-injection hooks
without creating a foundation-to-facade import cycle.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ai_context_framework.continuation_reservation import (
    CHARGEABLE_RESERVATION_STATES,
    FreshReservationPairPublishingTransition,
    RESERVATION_LEDGER_ENTRY_FIELDS,
    ReservationPairPrefixClassification,
    classify_reservation_pair_prefix,
    complete_reservation_pair_transition,
    validate_reservation,
    validate_reservation_ledger,
    validate_storage_measurement,
)
from ai_context_framework.continuation_transaction_contracts import (
    ContinuationCanonicalJsonError,
    ContinuationCasConflict,
    _require_safe_identity,
    canonical_json_bytes,
)
from ai_context_framework.continuation_transaction_storage import (
    _cas_replace_canonical_bytes,
    _decode_canonical_record,
    _observe_optional_canonical_record,
    _read_canonical_record,
    _resolve_runtime_locator,
    publish_immutable_bytes,
)


RESERVATION_LEDGER_LOCATOR = "reservation-ledger.json"
RESERVATION_NAMESPACE_PREFIX = "reservations/"
RESERVATION_OBSERVATION_STATES = frozenset(
    {"present", "verified_absent", "unknown"}
)
FRESH_RESERVATION_LEDGER_STATES = frozenset(
    {"expected", "published", "third"}
)
FRESH_RESERVATION_PUBLICATION_PREFIX_STATES = frozenset(
    {"expected", "measurement_published", "published", "third", "unknown"}
)

ResolveRuntimeLocator = Callable[[Path, str], Path]
ReadCanonicalRecord = Callable[[Path], tuple[Mapping[str, Any], bytes]]
ObserveOptionalRecord = Callable[
    [Path, Callable[[Mapping[str, Any]], dict[str, Any]]],
    tuple[str, Mapping[str, Any] | None],
]
ObserveOptionalRecordWithBytes = Callable[
    [Path, Callable[[Mapping[str, Any]], dict[str, Any]]],
    tuple[str, Mapping[str, Any] | None, bytes | None],
]
ClassifyReservationPairPrefix = Callable[
    [Mapping[str, Any], Mapping[str, Any] | None],
    ReservationPairPrefixClassification,
]
CreateReservationIfAbsent = Callable[[Path, bytes], str]
CasReplaceReservation = Callable[..., str]
CompleteReservationPairTransition = Callable[..., Mapping[str, Any]]
CasReplaceLedger = Callable[..., str]


@dataclass(frozen=True, slots=True)
class FreshReservationPairPublicationObservation:
    """Read-only exact prefix for one known fresh reservation transition.

    ``ledger_state`` is ``expected``, ``published`` or ``third``.  The
    measurement is not read at all for a third ledger, represented by a null
    ``measurement_observation_state`` and null payloads.  A successful exact
    prefix observation still proves no provider currentness, immutable
    publication authority, capacity admission or write authority.
    """

    task_instance_id: str
    reservation_id: str
    clean_ledger_digest: str
    publishing_ledger_digest: str
    measurement_digest: str
    required_capacity_delta_bytes: int
    usable_headroom_bytes: int
    ledger_locator: str
    ledger_state: str
    ledger_record: dict[str, Any]
    ledger_bytes: bytes
    measurement_locator: str
    measurement_observation_state: str | None
    measurement_record: dict[str, Any] | None
    measurement_bytes: bytes | None
    prefix_state: str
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
class PublishingReservationPairObservation:
    """One exact publishing-prefix snapshot under the caller-held task lock.

    ``classification`` is absent only when the optional reservation observation
    is ``unknown``.  A verified absence remains explicit and is delegated to
    the pure pair classifier, which distinguishes legal create absence from an
    update third-state prefix.
    """

    ledger_locator: str
    ledger_record: dict[str, Any]
    ledger_bytes: bytes
    reservation_locator: str
    reservation_observation_state: str
    reservation_record: dict[str, Any] | None
    classification: ReservationPairPrefixClassification | None
    namespace_completeness_proven: bool = field(default=False, init=False)
    fresh_capacity_admission_granted: bool = field(default=False, init=False)
    business_write_count: int = field(default=0, init=False)
    write_authority_granted: bool = field(default=False, init=False)


@dataclass(frozen=True, slots=True)
class DesiredReservationPersistence:
    """Exact durable desired reservation after create/update/replay.

    ``persistence_outcome`` is ``created``, ``updated`` or ``replayed``.
    Even a successful metadata persistence does not complete the reservation
    pair: the publishing ledger remains unchanged and no capacity or business
    write authority is granted.
    """

    ledger_locator: str
    ledger_record: dict[str, Any]
    ledger_bytes: bytes
    reservation_locator: str
    persistence_outcome: str
    reservation_record: dict[str, Any]
    reservation_bytes: bytes
    classification: ReservationPairPrefixClassification
    namespace_completeness_proven: bool = field(default=False, init=False)
    fresh_capacity_admission_granted: bool = field(default=False, init=False)
    business_write_count: int = field(default=0, init=False)
    write_authority_granted: bool = field(default=False, init=False)


@dataclass(frozen=True, slots=True)
class CleanReservationLedgerCompletion:
    """Exact durable clean ledger after publishing completion or replay.

    ``completion_outcome`` is ``updated`` or ``replayed``.  The clean ledger
    is the reservation pair's accounting linearization point, but this result
    still does not prove physical namespace completeness, a fresh capacity
    admission, transaction activation, or business write authority.
    """

    ledger_locator: str
    completion_outcome: str
    ledger_record: dict[str, Any]
    ledger_bytes: bytes
    reservation_locator: str
    reservation_record: dict[str, Any]
    reservation_bytes: bytes
    namespace_completeness_proven: bool = field(default=False, init=False)
    fresh_capacity_admission_granted: bool = field(default=False, init=False)
    business_write_count: int = field(default=0, init=False)
    write_authority_granted: bool = field(default=False, init=False)


def reservation_record_locator(reservation_id: Any) -> str:
    """Return the exact task-runtime locator for one typed reservation."""

    checked = _require_safe_identity(
        reservation_id,
        label="reservation storage reservation_id",
    )
    return f"{RESERVATION_NAMESPACE_PREFIX}{checked}.json"


def _normalize_optional_reservation_observation(
    observation: Any,
) -> tuple[str, dict[str, Any] | None]:
    if not isinstance(observation, tuple) or len(observation) != 2:
        raise ContinuationCanonicalJsonError(
            "reservation storage observation must be a (state, record) tuple"
        )
    state, record = observation
    if state not in RESERVATION_OBSERVATION_STATES:
        raise ContinuationCanonicalJsonError(
            "reservation storage observation state is invalid"
        )
    if state == "present":
        if not isinstance(record, Mapping):
            raise ContinuationCanonicalJsonError(
                "present reservation storage observation requires a record"
            )
        return "present", validate_reservation(record)
    if record is not None:
        raise ContinuationCanonicalJsonError(
            "non-present reservation storage observation cannot carry a record"
        )
    return str(state), None


def _validate_classification_binding(
    classification: Any,
    *,
    ledger: Mapping[str, Any],
    reservation_id: str,
    observation_state: str,
    observed_reservation: Mapping[str, Any] | None,
) -> ReservationPairPrefixClassification:
    if not isinstance(classification, ReservationPairPrefixClassification):
        raise ContinuationCanonicalJsonError(
            "reservation storage classifier returned an invalid result"
        )
    pending = ledger["pending_transition"]
    assert pending is not None
    desired = pending["desired_reservation"]
    expected_observed_state = (
        "present" if observation_state == "present" else "absent"
    )
    expected_observed_digest = (
        None
        if observed_reservation is None
        else observed_reservation["reservation_digest"]
    )
    if (
        classification.task_instance_id != ledger["task_instance_id"]
        or classification.reservation_id != reservation_id
        or classification.expected_reservation_digest
        != pending["expected_reservation_digest"]
        or classification.desired_reservation_digest
        != desired["reservation_digest"]
        or classification.observed_state != expected_observed_state
        or classification.observed_reservation_digest
        != expected_observed_digest
        or classification.prefix_state not in {"expected", "desired", "third"}
        or classification.namespace_completeness_proven is not False
        or classification.fresh_capacity_admission_granted is not False
        or classification.business_write_count != 0
        or classification.write_authority_granted is not False
    ):
        raise ContinuationCanonicalJsonError(
            "reservation storage classification conflicts with durable publishing context"
        )
    return classification


def _read_exact_reservation_record(
    path: Path,
    reader: ReadCanonicalRecord,
) -> tuple[dict[str, Any], bytes]:
    result = reader(path)
    if not isinstance(result, tuple) or len(result) != 2:
        raise ContinuationCanonicalJsonError(
            "reservation storage reader must return a (record, bytes) tuple"
        )
    record, content = result
    if not isinstance(content, bytes):
        raise ContinuationCanonicalJsonError(
            "reservation storage reader must return exact bytes"
        )
    checked = validate_reservation(record)
    if canonical_json_bytes(checked) != content:
        raise ContinuationCanonicalJsonError(
            "reservation storage record does not match exact durable bytes"
        )
    return checked, content


def _read_exact_reservation_ledger(
    path: Path,
    reader: ReadCanonicalRecord,
) -> tuple[dict[str, Any], bytes]:
    result = reader(path)
    if not isinstance(result, tuple) or len(result) != 2:
        raise ContinuationCanonicalJsonError(
            "reservation storage ledger reader must return a (record, bytes) tuple"
        )
    record, content = result
    if not isinstance(content, bytes):
        raise ContinuationCanonicalJsonError(
            "reservation storage ledger reader must return exact bytes"
        )
    checked = validate_reservation_ledger(record)
    if canonical_json_bytes(checked) != content:
        raise ContinuationCanonicalJsonError(
            "reservation storage ledger record does not match exact durable bytes"
        )
    return checked, content


def _validate_fresh_reservation_pair_transition(
    value: Any,
) -> tuple[
    dict[str, Any],
    bytes,
    dict[str, Any],
    bytes,
    str,
    dict[str, Any],
    bytes,
    str,
    int,
    int,
]:
    """Revalidate one caller-supplied zero-authority fresh transition."""

    if type(value) is not FreshReservationPairPublishingTransition:
        raise ContinuationCanonicalJsonError(
            "fresh publication observation requires a fresh reservation transition"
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
        if getattr(value, field_name) is not False:
            raise ContinuationCanonicalJsonError(
                f"fresh reservation transition authority field is invalid: {field_name}"
            )
    if type(value.business_write_count) is not int or value.business_write_count != 0:
        raise ContinuationCanonicalJsonError(
            "fresh reservation transition business_write_count must be zero"
        )

    if type(value.clean_ledger_record) is not dict:
        raise ContinuationCanonicalJsonError(
            "fresh reservation transition clean ledger must be a plain object"
        )
    clean = validate_reservation_ledger(value.clean_ledger_record)
    clean_bytes = canonical_json_bytes(clean)
    if type(value.clean_ledger_bytes) is not bytes or value.clean_ledger_bytes != clean_bytes:
        raise ContinuationCanonicalJsonError(
            "fresh reservation transition clean ledger bytes conflict"
        )
    if value.clean_ledger_digest != clean["ledger_digest"]:
        raise ContinuationCanonicalJsonError(
            "fresh reservation transition clean ledger digest conflicts"
        )
    if clean["accounting_state"] != "clean" or clean["pending_transition"] is not None:
        raise ContinuationCanonicalJsonError(
            "fresh reservation transition requires an exact clean predecessor"
        )

    if type(value.measurement_record) is not dict:
        raise ContinuationCanonicalJsonError(
            "fresh reservation transition measurement must be a plain object"
        )
    measurement = validate_storage_measurement(value.measurement_record)
    measurement_bytes = canonical_json_bytes(measurement)
    if (
        type(value.measurement_bytes) is not bytes
        or value.measurement_bytes != measurement_bytes
    ):
        raise ContinuationCanonicalJsonError(
            "fresh reservation transition measurement bytes conflict"
        )
    measurement_locator = f"storage-measurements/{measurement['measurement_id']}.json"
    if value.measurement_locator != measurement_locator:
        raise ContinuationCanonicalJsonError(
            "fresh reservation transition measurement locator conflicts"
        )
    if value.measurement_digest != measurement["measurement_digest"]:
        raise ContinuationCanonicalJsonError(
            "fresh reservation transition measurement digest conflicts"
        )

    if type(value.publishing_ledger_record) is not dict:
        raise ContinuationCanonicalJsonError(
            "fresh reservation transition publishing ledger must be a plain object"
        )
    publishing = validate_reservation_ledger(value.publishing_ledger_record)
    publishing_bytes = canonical_json_bytes(publishing)
    if (
        type(value.publishing_ledger_bytes) is not bytes
        or value.publishing_ledger_bytes != publishing_bytes
    ):
        raise ContinuationCanonicalJsonError(
            "fresh reservation transition publishing ledger bytes conflict"
        )
    if value.publishing_ledger_digest != publishing["ledger_digest"]:
        raise ContinuationCanonicalJsonError(
            "fresh reservation transition publishing ledger digest conflicts"
        )

    if measurement["task_instance_id"] != clean["task_instance_id"]:
        raise ContinuationCanonicalJsonError(
            "fresh reservation transition measurement task identity conflicts"
        )
    if measurement["source_ledger_revision"] != clean["ledger_revision"]:
        raise ContinuationCanonicalJsonError(
            "fresh reservation transition measurement source revision conflicts"
        )
    if (
        publishing["task_instance_id"] != clean["task_instance_id"]
        or publishing["ledger_revision"] != clean["ledger_revision"] + 1
        or publishing["accounting_state"] != "publishing"
        or publishing["pending_transition"] is None
        or publishing["entries"] != clean["entries"]
        or publishing["held_total_bytes"] != clean["held_total_bytes"]
    ):
        raise ContinuationCanonicalJsonError(
            "fresh reservation transition publishing ledger lineage conflicts"
        )
    if (
        publishing["measured_free_bytes"] != measurement["caller_available_bytes"]
        or publishing["measurement_digest"] != measurement["measurement_digest"]
        or publishing["measurement_locator"] != measurement_locator
    ):
        raise ContinuationCanonicalJsonError(
            "fresh reservation transition publishing measurement binding conflicts"
        )

    pending = publishing["pending_transition"]
    assert pending is not None
    desired = validate_reservation(pending["desired_reservation"])
    if (
        desired["task_instance_id"] != clean["task_instance_id"]
        or desired["state"] not in CHARGEABLE_RESERVATION_STATES
    ):
        raise ContinuationCanonicalJsonError(
            "fresh reservation transition desired reservation is invalid"
        )
    desired_entry = {
        field: desired["revision" if field == "reservation_revision" else field]
        for field in RESERVATION_LEDGER_ENTRY_FIELDS
    }
    matching_entries = [
        entry
        for entry in clean["entries"]
        if entry["reservation_id"] == desired["reservation_id"]
    ]
    desired_charge = desired["reserved_bytes"] + desired["resolution_extra_bytes"]
    expected_digest = pending["expected_reservation_digest"]
    if expected_digest is None:
        if matching_entries or desired["revision"] != 1:
            raise ContinuationCanonicalJsonError(
                "fresh reservation transition create lineage conflicts"
            )
        required_capacity_delta = desired_charge
    else:
        if len(matching_entries) != 1:
            raise ContinuationCanonicalJsonError(
                "fresh reservation transition update predecessor is missing"
            )
        expected_entry = matching_entries[0]
        if (
            expected_entry["reservation_digest"] != expected_digest
            or desired["revision"] != expected_entry["reservation_revision"] + 1
        ):
            raise ContinuationCanonicalJsonError(
                "fresh reservation transition update revision or digest conflicts"
            )
        for field in (
            "reservation_id",
            "client_request_id",
            "operation_id",
            "lease_id",
            "generation",
        ):
            if desired_entry[field] != expected_entry[field]:
                raise ContinuationCanonicalJsonError(
                    f"fresh reservation transition update identity conflicts: {field}"
                )
        expected_charge = (
            expected_entry["reserved_bytes"]
            + expected_entry["resolution_extra_bytes"]
        )
        required_capacity_delta = max(0, desired_charge - expected_charge)
        if required_capacity_delta == 0:
            raise ContinuationCanonicalJsonError(
                "fresh reservation transition update does not increase capacity"
            )

    usable_headroom = max(
        0,
        measurement["caller_available_bytes"] - clean["held_total_bytes"],
    )
    if (
        type(value.required_capacity_delta_bytes) is not int
        or value.required_capacity_delta_bytes != required_capacity_delta
        or type(value.usable_headroom_bytes) is not int
        or value.usable_headroom_bytes != usable_headroom
        or required_capacity_delta > usable_headroom
    ):
        raise ContinuationCanonicalJsonError(
            "fresh reservation transition capacity arithmetic conflicts"
        )

    return (
        clean,
        clean_bytes,
        measurement,
        measurement_bytes,
        measurement_locator,
        publishing,
        publishing_bytes,
        desired["reservation_id"],
        required_capacity_delta,
        usable_headroom,
    )


def _normalize_optional_storage_measurement_observation(
    observation: Any,
) -> tuple[str, dict[str, Any] | None, bytes | None]:
    if not isinstance(observation, tuple) or len(observation) != 3:
        raise ContinuationCanonicalJsonError(
            "storage measurement observation must be a (state, record, bytes) tuple"
        )
    state, record, content = observation
    if state not in RESERVATION_OBSERVATION_STATES:
        raise ContinuationCanonicalJsonError(
            "storage measurement observation state is invalid"
        )
    if state == "present":
        if not isinstance(record, Mapping) or type(content) is not bytes:
            raise ContinuationCanonicalJsonError(
                "present storage measurement observation requires a record and bytes"
            )
        checked = validate_storage_measurement(record)
        if canonical_json_bytes(checked) != content:
            raise ContinuationCanonicalJsonError(
                "storage measurement observation does not match exact canonical bytes"
            )
        return "present", checked, content
    if record is not None or content is not None:
        raise ContinuationCanonicalJsonError(
            "non-present storage measurement observation cannot carry payload"
        )
    return str(state), None, None


def _observe_optional_storage_measurement_with_bytes(
    path: Path,
    validator: Callable[[Mapping[str, Any]], dict[str, Any]],
) -> tuple[str, dict[str, Any] | None, bytes | None]:
    """Read one optional measurement once while preserving canonical bytes."""

    try:
        content = path.read_bytes()
    except FileNotFoundError:
        return "verified_absent", None, None
    except OSError:
        return "unknown", None, None
    try:
        record, _ = _decode_canonical_record(path, content)
        checked = validator(record)
        if canonical_json_bytes(checked) != content:
            raise ContinuationCanonicalJsonError(
                "storage measurement validator changed durable canonical bytes"
            )
    except (ContinuationCasConflict, ContinuationCanonicalJsonError):
        return "unknown", None, None
    return "present", checked, content


def _create_reservation_record_if_absent(
    path: Path,
    content: bytes,
) -> str:
    """Create the first reservation revision without naming it immutable authority."""

    return publish_immutable_bytes(path, content)


def _require_persistence_outcome(
    value: Any,
    *,
    allowed: frozenset[str],
) -> str:
    if not isinstance(value, str) or value not in allowed:
        raise ContinuationCanonicalJsonError(
            "reservation storage persistence seam returned an invalid outcome"
        )
    return value


def _validate_desired_persistence(
    value: Any,
) -> tuple[dict[str, Any], dict[str, Any]]:
    if not isinstance(value, DesiredReservationPersistence):
        raise ContinuationCanonicalJsonError(
            "reservation ledger completion requires desired persistence evidence"
        )
    if (
        value.namespace_completeness_proven is not False
        or value.fresh_capacity_admission_granted is not False
        or value.business_write_count != 0
        or value.write_authority_granted is not False
    ):
        raise ContinuationCanonicalJsonError(
            "reservation desired persistence cannot grant authority"
        )
    _require_persistence_outcome(
        value.persistence_outcome,
        allowed=frozenset({"created", "updated", "replayed"}),
    )
    if value.ledger_locator != RESERVATION_LEDGER_LOCATOR:
        raise ContinuationCanonicalJsonError(
            "reservation desired persistence ledger locator is invalid"
        )
    if not isinstance(value.ledger_bytes, bytes):
        raise ContinuationCanonicalJsonError(
            "reservation desired persistence ledger bytes are invalid"
        )
    ledger = validate_reservation_ledger(value.ledger_record)
    if (
        canonical_json_bytes(ledger) != value.ledger_bytes
        or ledger["accounting_state"] != "publishing"
        or ledger["pending_transition"] is None
    ):
        raise ContinuationCanonicalJsonError(
            "reservation desired persistence lacks an exact publishing ledger"
        )
    pending = ledger["pending_transition"]
    expected_locator = reservation_record_locator(pending["reservation_id"])
    if value.reservation_locator != expected_locator:
        raise ContinuationCanonicalJsonError(
            "reservation desired persistence locator conflicts with publishing ledger"
        )
    if not isinstance(value.reservation_bytes, bytes):
        raise ContinuationCanonicalJsonError(
            "reservation desired persistence bytes are invalid"
        )
    reservation = validate_reservation(value.reservation_record)
    if (
        canonical_json_bytes(reservation) != value.reservation_bytes
        or reservation != pending["desired_reservation"]
    ):
        raise ContinuationCanonicalJsonError(
            "reservation desired persistence does not contain exact desired bytes"
        )
    classification = _validate_classification_binding(
        value.classification,
        ledger=ledger,
        reservation_id=pending["reservation_id"],
        observation_state="present",
        observed_reservation=reservation,
    )
    if classification.prefix_state != "desired":
        raise ContinuationCanonicalJsonError(
            "reservation desired persistence is not classified as desired"
        )
    return ledger, reservation


def observe_fresh_reservation_pair_publication_under_state_lock(
    runtime_root: Path,
    transition: FreshReservationPairPublishingTransition,
    *,
    resolve_runtime_locator: ResolveRuntimeLocator | None = None,
    read_canonical_record: ReadCanonicalRecord | None = None,
    observe_optional_canonical_record_with_bytes: (
        ObserveOptionalRecordWithBytes | None
    ) = None,
) -> FreshReservationPairPublicationObservation:
    """Observe one known fresh-admission publication prefix without mutation.

    The caller must already hold the task state lock and supply the exact pure
    transition that identifies both legal ledger bytes and the immutable
    measurement locator.  The singleton ledger is read once.  A third ledger
    stops the observation before measurement resolution or I/O.  Otherwise the
    exact measurement locator is observed once with canonical bytes retained.

    The result distinguishes ``expected``, ``measurement_published``,
    ``published``, ``third`` and ``unknown`` prefixes but grants no immutable
    publication, fresh-capacity admission, CAS or business-write authority.
    """

    (
        clean,
        clean_bytes,
        measurement,
        measurement_bytes,
        measurement_locator,
        publishing,
        publishing_bytes,
        reservation_id,
        required_capacity_delta,
        usable_headroom,
    ) = _validate_fresh_reservation_pair_transition(transition)

    root = Path(runtime_root)
    resolver = resolve_runtime_locator or _resolve_runtime_locator
    reader = read_canonical_record or _read_canonical_record
    measurement_observer = (
        observe_optional_canonical_record_with_bytes
        or _observe_optional_storage_measurement_with_bytes
    )

    ledger_path = resolver(root, RESERVATION_LEDGER_LOCATOR)
    ledger, ledger_bytes = _read_exact_reservation_ledger(ledger_path, reader)
    if ledger_bytes == clean_bytes and ledger == clean:
        ledger_state = "expected"
    elif ledger_bytes == publishing_bytes and ledger == publishing:
        ledger_state = "published"
    else:
        ledger_state = "third"

    if ledger_state == "third":
        return FreshReservationPairPublicationObservation(
            task_instance_id=clean["task_instance_id"],
            reservation_id=reservation_id,
            clean_ledger_digest=clean["ledger_digest"],
            publishing_ledger_digest=publishing["ledger_digest"],
            measurement_digest=measurement["measurement_digest"],
            required_capacity_delta_bytes=required_capacity_delta,
            usable_headroom_bytes=usable_headroom,
            ledger_locator=RESERVATION_LEDGER_LOCATOR,
            ledger_state=ledger_state,
            ledger_record=deepcopy(ledger),
            ledger_bytes=ledger_bytes,
            measurement_locator=measurement_locator,
            measurement_observation_state=None,
            measurement_record=None,
            measurement_bytes=None,
            prefix_state="third",
        )

    measurement_path = resolver(root, measurement_locator)
    measurement_state, observed_measurement, observed_measurement_bytes = (
        _normalize_optional_storage_measurement_observation(
            measurement_observer(measurement_path, validate_storage_measurement)
        )
    )

    if measurement_state == "unknown":
        prefix_state = "unknown"
    elif measurement_state == "verified_absent":
        prefix_state = "expected" if ledger_state == "expected" else "third"
    else:
        assert observed_measurement is not None
        assert observed_measurement_bytes is not None
        exact_measurement = (
            observed_measurement == measurement
            and observed_measurement_bytes == measurement_bytes
        )
        if not exact_measurement:
            prefix_state = "third"
        elif ledger_state == "expected":
            prefix_state = "measurement_published"
        else:
            prefix_state = "published"

    if prefix_state not in FRESH_RESERVATION_PUBLICATION_PREFIX_STATES:
        raise ContinuationCanonicalJsonError(
            "fresh reservation publication prefix classification is invalid"
        )
    return FreshReservationPairPublicationObservation(
        task_instance_id=clean["task_instance_id"],
        reservation_id=reservation_id,
        clean_ledger_digest=clean["ledger_digest"],
        publishing_ledger_digest=publishing["ledger_digest"],
        measurement_digest=measurement["measurement_digest"],
        required_capacity_delta_bytes=required_capacity_delta,
        usable_headroom_bytes=usable_headroom,
        ledger_locator=RESERVATION_LEDGER_LOCATOR,
        ledger_state=ledger_state,
        ledger_record=deepcopy(ledger),
        ledger_bytes=ledger_bytes,
        measurement_locator=measurement_locator,
        measurement_observation_state=measurement_state,
        measurement_record=(
            None
            if observed_measurement is None
            else deepcopy(observed_measurement)
        ),
        measurement_bytes=observed_measurement_bytes,
        prefix_state=prefix_state,
    )


def observe_publishing_reservation_pair_under_state_lock(
    runtime_root: Path,
    *,
    resolve_runtime_locator: ResolveRuntimeLocator | None = None,
    read_canonical_record: ReadCanonicalRecord | None = None,
    observe_optional_canonical_record: ObserveOptionalRecord | None = None,
    classify_prefix: ClassifyReservationPairPrefix | None = None,
) -> PublishingReservationPairObservation:
    """Observe one durable publishing reservation pair without mutation.

    Read order is frozen as the mandatory singleton ledger followed by the
    exact reservation selected by its validated pending transition.  Missing,
    unreadable or malformed ledgers fail closed.  The optional reservation
    path preserves ``present``/``verified_absent``/``unknown``; only the first
    two states are delegated to the pure prefix classifier.
    """

    root = Path(runtime_root)
    resolver = resolve_runtime_locator or _resolve_runtime_locator
    reader = read_canonical_record or _read_canonical_record
    observer = (
        observe_optional_canonical_record or _observe_optional_canonical_record
    )
    classifier = classify_prefix or classify_reservation_pair_prefix

    ledger_path = resolver(root, RESERVATION_LEDGER_LOCATOR)
    checked_ledger, ledger_bytes = _read_exact_reservation_ledger(
        ledger_path,
        reader,
    )
    if (
        checked_ledger["accounting_state"] != "publishing"
        or checked_ledger["pending_transition"] is None
    ):
        raise ContinuationCanonicalJsonError(
            "reservation storage observation requires a publishing ledger"
        )

    pending = checked_ledger["pending_transition"]
    reservation_id = pending["reservation_id"]
    reservation_locator = reservation_record_locator(reservation_id)
    reservation_path = resolver(root, reservation_locator)
    observation_state, checked_reservation = (
        _normalize_optional_reservation_observation(
            observer(reservation_path, validate_reservation)
        )
    )

    classification: ReservationPairPrefixClassification | None = None
    if observation_state != "unknown":
        classification = _validate_classification_binding(
            classifier(
                checked_ledger,
                checked_reservation if observation_state == "present" else None,
            ),
            ledger=checked_ledger,
            reservation_id=reservation_id,
            observation_state=observation_state,
            observed_reservation=checked_reservation,
        )

    return PublishingReservationPairObservation(
        ledger_locator=RESERVATION_LEDGER_LOCATOR,
        ledger_record=deepcopy(checked_ledger),
        ledger_bytes=ledger_bytes,
        reservation_locator=reservation_locator,
        reservation_observation_state=observation_state,
        reservation_record=(
            None if checked_reservation is None else deepcopy(checked_reservation)
        ),
        classification=classification,
    )


def persist_desired_reservation_under_state_lock(
    runtime_root: Path,
    *,
    resolve_runtime_locator: ResolveRuntimeLocator | None = None,
    read_canonical_record: ReadCanonicalRecord | None = None,
    observe_optional_canonical_record: ObserveOptionalRecord | None = None,
    classify_prefix: ClassifyReservationPairPrefix | None = None,
    create_reservation_if_absent: CreateReservationIfAbsent | None = None,
    cas_replace_reservation: CasReplaceReservation | None = None,
) -> DesiredReservationPersistence:
    """Persist the durable pending desired reservation under the caller-held lock.

    The function first obtains a fresh publishing-prefix observation.  A
    ``desired`` prefix is a read-only replay.  An ``expected`` update is
    canonical-read again so the exact durable bytes, not the reservation
    digest, become the CAS predecessor.  A verified-absent create uses an
    exact create-if-absent seam.  Every successful path finishes with a
    mandatory canonical reopen and pure reclassification to ``desired``.

    ``third`` and ``unknown`` prefixes are rejected before either write seam
    is called.  This function deliberately does not perform the final
    publishing-ledger-to-clean CAS.
    """

    root = Path(runtime_root)
    resolver = resolve_runtime_locator or _resolve_runtime_locator
    reader = read_canonical_record or _read_canonical_record
    observer = (
        observe_optional_canonical_record or _observe_optional_canonical_record
    )
    classifier = classify_prefix or classify_reservation_pair_prefix
    creator = create_reservation_if_absent or _create_reservation_record_if_absent
    replacer = cas_replace_reservation or _cas_replace_canonical_bytes

    observation = observe_publishing_reservation_pair_under_state_lock(
        root,
        resolve_runtime_locator=resolver,
        read_canonical_record=reader,
        observe_optional_canonical_record=observer,
        classify_prefix=classifier,
    )
    classification = observation.classification
    if classification is None:
        raise ContinuationCanonicalJsonError(
            "reservation storage cannot persist an unknown reservation prefix"
        )
    if classification.prefix_state == "third":
        raise ContinuationCanonicalJsonError(
            "reservation storage cannot persist a third reservation prefix"
        )

    ledger = validate_reservation_ledger(observation.ledger_record)
    if canonical_json_bytes(ledger) != observation.ledger_bytes:
        raise ContinuationCanonicalJsonError(
            "reservation storage observation ledger bytes changed"
        )
    pending = ledger["pending_transition"]
    assert pending is not None
    desired = validate_reservation(pending["desired_reservation"])
    desired_bytes = canonical_json_bytes(desired)
    reservation_path = resolver(root, observation.reservation_locator)

    persistence_outcome: str
    final_record: dict[str, Any]
    final_bytes: bytes

    if classification.prefix_state == "desired":
        final_record, final_bytes = _read_exact_reservation_record(
            reservation_path,
            reader,
        )
        persistence_outcome = "replayed"
    elif observation.reservation_observation_state == "verified_absent":
        persistence_outcome = _require_persistence_outcome(
            creator(reservation_path, desired_bytes),
            allowed=frozenset({"created", "replayed"}),
        )
        final_record, final_bytes = _read_exact_reservation_record(
            reservation_path,
            reader,
        )
    elif observation.reservation_observation_state == "present":
        current_record, current_bytes = _read_exact_reservation_record(
            reservation_path,
            reader,
        )
        current_classification = _validate_classification_binding(
            classifier(ledger, current_record),
            ledger=ledger,
            reservation_id=pending["reservation_id"],
            observation_state="present",
            observed_reservation=current_record,
        )
        if current_classification.prefix_state == "desired":
            persistence_outcome = "replayed"
            final_record, final_bytes = current_record, current_bytes
        elif current_classification.prefix_state == "expected":
            persistence_outcome = _require_persistence_outcome(
                replacer(
                    reservation_path,
                    expected_bytes=current_bytes,
                    replacement_bytes=desired_bytes,
                ),
                allowed=frozenset({"updated", "replayed"}),
            )
            final_record, final_bytes = _read_exact_reservation_record(
                reservation_path,
                reader,
            )
        else:
            raise ContinuationCanonicalJsonError(
                "reservation storage update reread found a third prefix"
            )
    else:  # pragma: no cover - normalized observation exhaustiveness
        raise ContinuationCanonicalJsonError(
            "reservation storage persistence observation is invalid"
        )

    final_classification = _validate_classification_binding(
        classifier(ledger, final_record),
        ledger=ledger,
        reservation_id=pending["reservation_id"],
        observation_state="present",
        observed_reservation=final_record,
    )
    if (
        final_classification.prefix_state != "desired"
        or final_record != desired
        or final_bytes != desired_bytes
    ):
        raise ContinuationCanonicalJsonError(
            "reservation storage desired persistence did not reopen exact desired bytes"
        )

    return DesiredReservationPersistence(
        ledger_locator=observation.ledger_locator,
        ledger_record=deepcopy(ledger),
        ledger_bytes=observation.ledger_bytes,
        reservation_locator=observation.reservation_locator,
        persistence_outcome=persistence_outcome,
        reservation_record=deepcopy(final_record),
        reservation_bytes=final_bytes,
        classification=final_classification,
    )


def complete_reservation_pair_ledger_under_state_lock(
    runtime_root: Path,
    desired_persistence: DesiredReservationPersistence,
    *,
    updated_at: str,
    resolve_runtime_locator: ResolveRuntimeLocator | None = None,
    read_canonical_record: ReadCanonicalRecord | None = None,
    complete_transition: CompleteReservationPairTransition | None = None,
    cas_replace_ledger: CasReplaceLedger | None = None,
) -> CleanReservationLedgerCompletion:
    """Complete publishing→clean under the caller-held task state lock.

    The caller supplies the previously validated exact desired-persistence
    evidence and must reuse the same ``updated_at`` on response-loss retry.
    The adapter fresh-reads the singleton ledger and exact desired reservation.
    An exact publishing predecessor is advanced with one ledger CAS; an exact
    clean successor is returned as a read-only replay.  Any other ledger or
    reservation state fails closed before mutation.

    This function does not start clean→publishing admission, sample capacity,
    enumerate reservation namespaces, activate a transaction, or grant write
    authority.
    """

    publishing, desired = _validate_desired_persistence(desired_persistence)
    root = Path(runtime_root)
    resolver = resolve_runtime_locator or _resolve_runtime_locator
    reader = read_canonical_record or _read_canonical_record
    completer = complete_transition or complete_reservation_pair_transition
    replacer = cas_replace_ledger or _cas_replace_canonical_bytes

    ledger_path = resolver(root, RESERVATION_LEDGER_LOCATOR)
    current_ledger, current_ledger_bytes = _read_exact_reservation_ledger(
        ledger_path,
        reader,
    )

    reservation_path = resolver(root, desired_persistence.reservation_locator)
    current_reservation, current_reservation_bytes = _read_exact_reservation_record(
        reservation_path,
        reader,
    )
    if (
        current_reservation != desired
        or current_reservation_bytes != desired_persistence.reservation_bytes
    ):
        raise ContinuationCanonicalJsonError(
            "reservation ledger completion requires exact durable desired reservation"
        )

    canonical_clean = complete_reservation_pair_transition(
        publishing,
        desired,
        updated_at=updated_at,
    )
    candidate_clean = validate_reservation_ledger(
        completer(
            publishing,
            desired,
            updated_at=updated_at,
        )
    )
    if candidate_clean != canonical_clean:
        raise ContinuationCanonicalJsonError(
            "reservation ledger completion builder returned a noncanonical successor"
        )
    clean_bytes = canonical_json_bytes(canonical_clean)

    if current_ledger_bytes == desired_persistence.ledger_bytes:
        if current_ledger != publishing:
            raise ContinuationCanonicalJsonError(
                "reservation ledger completion publishing bytes conflict"
            )
        completion_outcome = _require_persistence_outcome(
            replacer(
                ledger_path,
                expected_bytes=current_ledger_bytes,
                replacement_bytes=clean_bytes,
            ),
            allowed=frozenset({"updated", "replayed"}),
        )
        final_ledger, final_ledger_bytes = _read_exact_reservation_ledger(
            ledger_path,
            reader,
        )
        final_reservation, final_reservation_bytes = _read_exact_reservation_record(
            reservation_path,
            reader,
        )
    elif current_ledger_bytes == clean_bytes:
        if current_ledger != canonical_clean:
            raise ContinuationCanonicalJsonError(
                "reservation ledger completion clean bytes conflict"
            )
        completion_outcome = "replayed"
        final_ledger, final_ledger_bytes = current_ledger, current_ledger_bytes
        final_reservation, final_reservation_bytes = (
            current_reservation,
            current_reservation_bytes,
        )
    else:
        raise ContinuationCanonicalJsonError(
            "reservation ledger completion found neither exact publishing nor clean bytes"
        )

    if (
        final_ledger != canonical_clean
        or final_ledger_bytes != clean_bytes
        or final_ledger["accounting_state"] != "clean"
        or final_ledger["pending_transition"] is not None
        or final_reservation != desired
        or final_reservation_bytes != desired_persistence.reservation_bytes
    ):
        raise ContinuationCanonicalJsonError(
            "reservation ledger completion did not reopen exact clean accounting"
        )

    return CleanReservationLedgerCompletion(
        ledger_locator=RESERVATION_LEDGER_LOCATOR,
        completion_outcome=completion_outcome,
        ledger_record=deepcopy(final_ledger),
        ledger_bytes=final_ledger_bytes,
        reservation_locator=desired_persistence.reservation_locator,
        reservation_record=deepcopy(final_reservation),
        reservation_bytes=final_reservation_bytes,
    )


__all__ = [
    "CleanReservationLedgerCompletion",
    "DesiredReservationPersistence",
    "FRESH_RESERVATION_LEDGER_STATES",
    "FRESH_RESERVATION_PUBLICATION_PREFIX_STATES",
    "FreshReservationPairPublicationObservation",
    "PublishingReservationPairObservation",
    "RESERVATION_LEDGER_LOCATOR",
    "RESERVATION_NAMESPACE_PREFIX",
    "RESERVATION_OBSERVATION_STATES",
    "complete_reservation_pair_ledger_under_state_lock",
    "observe_fresh_reservation_pair_publication_under_state_lock",
    "observe_publishing_reservation_pair_under_state_lock",
    "persist_desired_reservation_under_state_lock",
    "reservation_record_locator",
]
