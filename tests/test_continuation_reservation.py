from __future__ import annotations

import ast
from copy import deepcopy
from dataclasses import FrozenInstanceError
from inspect import signature
import json
from pathlib import Path
import unittest

from ai_context_framework.continuation_reservation import (
    CleanReservationLedgerAccountingSnapshot,
    FreshReservationPairPublishingTransition,
    RESERVATION_LEDGER_ENTRY_FIELDS,
    ReservationPairPrefixClassification,
    StorageMeasurementPublicationCandidate,
    build_fresh_reservation_pair_publishing_transition,
    build_storage_measurement_publication_candidate,
    build_reservation_pair_publishing_transition,
    classify_reservation_pair_prefix,
    complete_reservation_pair_transition,
    gc_manifest_digest,
    reservation_digest,
    reservation_ledger_digest,
    storage_measurement_digest,
    validate_clean_reservation_ledger_accounting,
    validate_reservation,
    validate_reservation_ledger,
    validate_storage_measurement,
)
from ai_context_framework.continuation_transaction_contracts import (
    ContinuationCanonicalJsonError,
    canonical_json_bytes,
)


ROOT = Path(__file__).resolve().parents[1]
VALIDATION_ROOT = (
    ROOT / "docs" / "ai" / "reference" / "continuation-finalize" / "validation"
)


class ContinuationReservationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.closure = json.loads(
            (VALIDATION_ROOT / "closure_golden_vectors.json").read_text(
                encoding="utf-8"
            )
        )
        cls.final_p1 = json.loads(
            (VALIDATION_ROOT / "final_p1_golden_vectors.json").read_text(
                encoding="utf-8"
            )
        )

    def setUp(self) -> None:
        storage = deepcopy(self.final_p1["storage"])
        self.measurement = storage["measurement"]
        self.ledger = storage["ledger"]
        self.reservations = storage["reservations"]

    @staticmethod
    def _rehash_measurement(measurement: dict[str, object]) -> None:
        measurement["measurement_digest"] = storage_measurement_digest(measurement)

    @staticmethod
    def _rehash_reservation(reservation: dict[str, object]) -> None:
        if reservation["gc_state"] == "none":
            reservation["gc_manifest_digest"] = None
        else:
            reservation["gc_manifest_digest"] = gc_manifest_digest(reservation)
        reservation["reservation_digest"] = reservation_digest(reservation)

    @staticmethod
    def _rehash_ledger(ledger: dict[str, object]) -> None:
        ledger["ledger_digest"] = reservation_ledger_digest(ledger)

    @staticmethod
    def _ledger_entry(reservation: dict[str, object]) -> dict[str, object]:
        return {
            field: reservation[
                "revision" if field == "reservation_revision" else field
            ]
            for field in RESERVATION_LEDGER_ENTRY_FIELDS
        }

    def _new_reservation(
        self,
        reservation_id: str,
        *,
        reserved_bytes: int = 256,
        resolution_extra_bytes: int = 64,
    ) -> dict[str, object]:
        reservation = deepcopy(self.reservations["reservation-1"])
        reservation.update(
            {
                "reservation_id": reservation_id,
                "client_request_id": f"request-{reservation_id}",
                "operation_id": f"operation-{reservation_id}",
                "lease_id": f"lease-{reservation_id}",
                "generation": 9,
                "revision": 1,
                "reserved_bytes": reserved_bytes,
                "resolution_extra_bytes": resolution_extra_bytes,
                "created_at": "2026-10-12T12:00:00Z",
                "updated_at": "2026-10-12T12:00:00Z",
            }
        )
        self._rehash_reservation(reservation)
        return reservation

    def _measurement_candidate_for_ledger(
        self,
        ledger: dict[str, object],
        *,
        caller_available_bytes: int = 4096,
        measurement_id: str = "measurement-fresh",
        source_ledger_revision: int | None = None,
        task_instance_id: str | None = None,
    ) -> StorageMeasurementPublicationCandidate:
        capacity_bound = max(4096, caller_available_bytes)
        return build_storage_measurement_publication_candidate(
            task_instance_id=(
                ledger["task_instance_id"]
                if task_instance_id is None
                else task_instance_id
            ),
            measurement_id=measurement_id,
            source_ledger_revision=(
                ledger["ledger_revision"]
                if source_ledger_revision is None
                else source_ledger_revision
            ),
            volume_identity="volume-ntfs-1",
            total_bytes=capacity_bound,
            volume_free_bytes=capacity_bound,
            caller_available_bytes=caller_available_bytes,
            measured_at="2026-10-13T01:00:00Z",
        )

    def test_frozen_golden_digests(self) -> None:
        self.assertEqual(
            storage_measurement_digest(self.measurement),
            "900774b5d20c4edbcbbbb5fef91264e00b0f20c85fa6bfb0342c098f3c6c9eb9",
        )
        self.assertEqual(
            storage_measurement_digest(self.closure["measurement_digest"]["record"]),
            self.closure["measurement_digest"]["sha256"],
        )
        self.assertEqual(
            reservation_digest(self.closure["reservation_digest"]["record"]),
            "80b26f1b7bfaebcfac400e33833e3708cd770baa7423d33ec967fb9a04bebd30",
        )
        self.assertEqual(
            gc_manifest_digest(self.closure["gc_manifest_digest"]["record"]),
            "8112c508c395fafe38bdab0613e23eda0f5cdfa6cafc8301b16d78a3b6c4f879",
        )
        self.assertEqual(
            reservation_ledger_digest(self.closure["ledger_digest"]["record"]),
            "39476932dbf8c83bc7f2d7495ba34c600e159750e7d418e3b5af2e28cb9699c6",
        )

    def test_measurement_publication_candidate_matches_golden_and_grants_no_authority(
        self,
    ) -> None:
        inputs = {
            "task_instance_id": self.measurement["task_instance_id"],
            "measurement_id": self.measurement["measurement_id"],
            "source_ledger_revision": self.measurement[
                "source_ledger_revision"
            ],
            "volume_identity": self.measurement["volume_identity"],
            "total_bytes": self.measurement["total_bytes"],
            "volume_free_bytes": self.measurement["volume_free_bytes"],
            "caller_available_bytes": self.measurement[
                "caller_available_bytes"
            ],
            "measured_at": self.measurement["measured_at"],
        }
        before = deepcopy(inputs)

        candidate = build_storage_measurement_publication_candidate(**inputs)

        self.assertEqual(before, inputs)
        self.assertIsInstance(candidate, StorageMeasurementPublicationCandidate)
        self.assertIsNot(candidate.measurement_record, self.measurement)
        self.assertEqual(self.measurement, candidate.measurement_record)
        self.assertEqual(
            canonical_json_bytes(self.measurement),
            candidate.measurement_bytes,
        )
        self.assertEqual(
            "storage-measurements/measurement-1.json",
            candidate.measurement_locator,
        )
        self.assertEqual(
            self.measurement["measurement_digest"],
            candidate.measurement_digest,
        )
        self.assertFalse(candidate.volume_identity_proven)
        self.assertFalse(candidate.filesystem_proven)
        self.assertFalse(candidate.path_protection_proven)
        self.assertFalse(candidate.same_volume_proven)
        self.assertFalse(candidate.sample_currentness_proven)
        self.assertFalse(candidate.fresh_capacity_admission_granted)
        self.assertEqual(0, candidate.business_write_count)
        self.assertFalse(candidate.write_authority_granted)

        constructor_parameters = signature(
            StorageMeasurementPublicationCandidate
        ).parameters
        builder_parameters = signature(
            build_storage_measurement_publication_candidate
        ).parameters
        for field in (
            "volume_identity_proven",
            "filesystem_proven",
            "path_protection_proven",
            "same_volume_proven",
            "sample_currentness_proven",
            "fresh_capacity_admission_granted",
            "business_write_count",
            "write_authority_granted",
        ):
            self.assertNotIn(field, constructor_parameters)
            self.assertNotIn(field, builder_parameters)
        for fixed_field in (
            "schema_version",
            "storage_root_locator",
            "filesystem",
            "sampler_version",
            "measurement_method",
        ):
            self.assertNotIn(fixed_field, builder_parameters)
        with self.assertRaises(FrozenInstanceError):
            candidate.write_authority_granted = True  # type: ignore[misc]

    def test_measurement_publication_candidate_preserves_quota_aware_values(
        self,
    ) -> None:
        candidate = build_storage_measurement_publication_candidate(
            task_instance_id="task-1",
            measurement_id="measurement-quota",
            source_ledger_revision=3,
            volume_identity="volume-ntfs-1",
            total_bytes=100,
            volume_free_bytes=1000,
            caller_available_bytes=75,
            measured_at="2026-10-13T00:00:00Z",
        )

        self.assertEqual(100, candidate.measurement_record["total_bytes"])
        self.assertEqual(
            1000,
            candidate.measurement_record["volume_free_bytes"],
        )
        self.assertEqual(
            75,
            candidate.measurement_record["caller_available_bytes"],
        )
        self.assertEqual(
            validate_storage_measurement(candidate.measurement_record),
            candidate.measurement_record,
        )

    def test_measurement_publication_candidate_rejects_invalid_typed_inputs(
        self,
    ) -> None:
        base = {
            "task_instance_id": "task-1",
            "measurement_id": "measurement-1",
            "source_ledger_revision": 0,
            "volume_identity": "volume-ntfs-1",
            "total_bytes": 100,
            "volume_free_bytes": 80,
            "caller_available_bytes": 75,
            "measured_at": "2026-10-13T00:00:00Z",
        }
        cases = (
            ("task_instance_id", "bad/id"),
            ("measurement_id", "bad/id"),
            ("source_ledger_revision", True),
            ("source_ledger_revision", -1),
            ("volume_identity", "bad/id"),
            ("total_bytes", True),
            ("total_bytes", -1),
            ("total_bytes", 1.5),
            ("volume_free_bytes", False),
            ("volume_free_bytes", -1),
            ("caller_available_bytes", "75"),
            ("caller_available_bytes", -1),
            ("caller_available_bytes", 81),
            ("measured_at", "not-a-timestamp"),
        )
        for field, value in cases:
            with self.subTest(field=field, value=value):
                inputs = dict(base)
                inputs[field] = value
                with self.assertRaises(ContinuationCanonicalJsonError):
                    build_storage_measurement_publication_candidate(**inputs)

    def test_final_p1_clean_accounting_returns_frozen_zero_authority_snapshot(self) -> None:
        snapshot = validate_clean_reservation_ledger_accounting(
            self.measurement,
            self.ledger,
            self.reservations,
        )
        self.assertIsInstance(snapshot, CleanReservationLedgerAccountingSnapshot)
        self.assertEqual(snapshot.task_instance_id, "task-1")
        self.assertEqual(snapshot.ledger_revision, 1)
        self.assertEqual(snapshot.source_ledger_revision, 0)
        self.assertEqual(snapshot.held_total_bytes, 1024)
        self.assertEqual(len(snapshot.entries), 1)
        self.assertEqual(snapshot.entries[0].state, "operation_owned")
        self.assertFalse(snapshot.namespace_completeness_proven)
        self.assertFalse(snapshot.fresh_capacity_admission_granted)
        self.assertFalse(snapshot.write_authority_granted)
        constructor_parameters = signature(
            CleanReservationLedgerAccountingSnapshot
        ).parameters
        self.assertNotIn("namespace_completeness_proven", constructor_parameters)
        self.assertNotIn("fresh_capacity_admission_granted", constructor_parameters)
        self.assertNotIn("write_authority_granted", constructor_parameters)
        with self.assertRaises(FrozenInstanceError):
            snapshot.write_authority_granted = True  # type: ignore[misc]
        with self.assertRaises(FrozenInstanceError):
            snapshot.entries[0].reserved_bytes = 0  # type: ignore[misc]

    def test_quota_aware_measurement_allows_volume_free_above_total(self) -> None:
        measurement = deepcopy(self.measurement)
        measurement["total_bytes"] = 100
        measurement["volume_free_bytes"] = 1000
        measurement["caller_available_bytes"] = 75
        self._rehash_measurement(measurement)
        checked = validate_storage_measurement(measurement)
        self.assertEqual(checked["volume_free_bytes"], 1000)
        self.assertEqual(checked["total_bytes"], 100)

    def test_measurement_rejects_non_integer_capacity_and_impossible_values(self) -> None:
        cases = (
            ("total_bytes", True),
            ("total_bytes", 1.5),
            ("volume_free_bytes", False),
            ("caller_available_bytes", "1"),
        )
        for field, value in cases:
            with self.subTest(field=field, value=value):
                measurement = deepcopy(self.measurement)
                measurement[field] = value
                with self.assertRaises(ContinuationCanonicalJsonError):
                    validate_storage_measurement(measurement)

        for total, volume_free, caller_available in (
            (10, 20, 11),
            (20, 10, 11),
        ):
            with self.subTest(
                total=total,
                volume_free=volume_free,
                caller_available=caller_available,
            ):
                measurement = deepcopy(self.measurement)
                measurement["total_bytes"] = total
                measurement["volume_free_bytes"] = volume_free
                measurement["caller_available_bytes"] = caller_available
                self._rehash_measurement(measurement)
                with self.assertRaises(ContinuationCanonicalJsonError):
                    validate_storage_measurement(measurement)

    def test_measurement_rejects_wrong_constants_identity_and_self_digest(self) -> None:
        cases = (
            ("storage_root_locator", "../continuation"),
            ("filesystem", "ReFS"),
            ("sampler_version", 2),
            ("measurement_method", "statvfs"),
            ("measurement_id", "bad/id"),
        )
        for field, value in cases:
            with self.subTest(field=field):
                measurement = deepcopy(self.measurement)
                measurement[field] = value
                with self.assertRaises(ContinuationCanonicalJsonError):
                    validate_storage_measurement(measurement)

        measurement = deepcopy(self.measurement)
        measurement["measurement_digest"] = "0" * 64
        with self.assertRaises(ContinuationCanonicalJsonError):
            validate_storage_measurement(measurement)

    def test_accounting_rejects_measurement_locator_digest_and_free_byte_drift(self) -> None:
        ledger = deepcopy(self.ledger)
        ledger["measurement_locator"] = "storage-measurements/other.json"
        self._rehash_ledger(ledger)
        with self.assertRaises(ContinuationCanonicalJsonError):
            validate_clean_reservation_ledger_accounting(
                self.measurement, ledger, self.reservations
            )

        ledger = deepcopy(self.ledger)
        ledger["measured_free_bytes"] += 1
        self._rehash_ledger(ledger)
        with self.assertRaises(ContinuationCanonicalJsonError):
            validate_clean_reservation_ledger_accounting(
                self.measurement, ledger, self.reservations
            )

        measurement = deepcopy(self.measurement)
        measurement["measured_at"] = "2026-10-04T04:00:01Z"
        self._rehash_measurement(measurement)
        with self.assertRaises(ContinuationCanonicalJsonError):
            validate_clean_reservation_ledger_accounting(
                measurement, self.ledger, self.reservations
            )

    def test_accounting_rejects_non_earlier_measurement_source_revision(self) -> None:
        measurement = deepcopy(self.measurement)
        measurement["source_ledger_revision"] = self.ledger["ledger_revision"]
        self._rehash_measurement(measurement)
        ledger = deepcopy(self.ledger)
        ledger["measurement_digest"] = measurement["measurement_digest"]
        self._rehash_ledger(ledger)
        with self.assertRaises(ContinuationCanonicalJsonError):
            validate_clean_reservation_ledger_accounting(
                measurement, ledger, self.reservations
            )

    def test_reservation_rejects_bool_float_and_operation_owned_without_operation(self) -> None:
        original = self.reservations["reservation-1"]
        for field, value in (
            ("generation", True),
            ("revision", 1.0),
            ("reserved_bytes", False),
            ("resolution_extra_bytes", 0.5),
        ):
            with self.subTest(field=field):
                reservation = deepcopy(original)
                reservation[field] = value
                with self.assertRaises(ContinuationCanonicalJsonError):
                    validate_reservation(reservation)

        reservation = deepcopy(original)
        reservation["operation_id"] = None
        self._rehash_reservation(reservation)
        with self.assertRaises(ContinuationCanonicalJsonError):
            validate_reservation(reservation)

    def test_reservation_gc_manifest_must_be_unique_sorted_and_self_bound(self) -> None:
        original = self.reservations["reservation-1"]
        for manifest in (
            ["transactions/op-1/z", "transactions/op-1/a"],
            ["transactions/op-1/a", "transactions/op-1/a"],
        ):
            with self.subTest(manifest=manifest):
                reservation = deepcopy(original)
                reservation["state"] = "reclaimable"
                reservation["gc_state"] = "deleting"
                reservation["gc_manifest"] = manifest
                self._rehash_reservation(reservation)
                with self.assertRaises(ContinuationCanonicalJsonError):
                    validate_reservation(reservation)

        reservation = deepcopy(original)
        reservation["state"] = "reclaimable"
        reservation["gc_state"] = "deleting"
        reservation["gc_manifest"] = ["transactions/op-1/a"]
        self._rehash_reservation(reservation)
        reservation["gc_manifest_digest"] = "0" * 64
        reservation["reservation_digest"] = reservation_digest(reservation)
        with self.assertRaises(ContinuationCanonicalJsonError):
            validate_reservation(reservation)

    def test_reservation_gc_state_machine_is_fail_closed(self) -> None:
        original = self.reservations["reservation-1"]
        mutations = (
            ("held", "deleting"),
            ("operation_owned", "deleting"),
            ("released", "none"),
        )
        for state, gc_state in mutations:
            with self.subTest(state=state, gc_state=gc_state):
                reservation = deepcopy(original)
                reservation["state"] = state
                reservation["gc_state"] = gc_state
                reservation["gc_manifest"] = (
                    [] if gc_state == "none" else ["transactions/op-1/a"]
                )
                self._rehash_reservation(reservation)
                with self.assertRaises(ContinuationCanonicalJsonError):
                    validate_reservation(reservation)

        released = deepcopy(original)
        released["state"] = "released"
        released["gc_state"] = "complete"
        released["gc_manifest"] = ["transactions/op-1/a"]
        self._rehash_reservation(released)
        self.assertEqual(validate_reservation(released)["state"], "released")

    def test_ledger_clean_publishing_and_pending_contracts(self) -> None:
        publishing = deepcopy(self.ledger)
        publishing["accounting_state"] = "publishing"
        publishing["pending_transition"] = None
        self._rehash_ledger(publishing)
        with self.assertRaises(ContinuationCanonicalJsonError):
            validate_reservation_ledger(publishing)

        pending = {
            "reservation_id": "reservation-1",
            "expected_reservation_digest": self.reservations["reservation-1"][
                "reservation_digest"
            ],
            "desired_reservation": deepcopy(self.reservations["reservation-1"]),
        }
        publishing["pending_transition"] = pending
        self._rehash_ledger(publishing)
        self.assertEqual(
            validate_reservation_ledger(publishing)["accounting_state"],
            "publishing",
        )

        clean_with_pending = deepcopy(publishing)
        clean_with_pending["accounting_state"] = "clean"
        self._rehash_ledger(clean_with_pending)
        with self.assertRaises(ContinuationCanonicalJsonError):
            validate_reservation_ledger(clean_with_pending)

    def test_needs_review_ledger_never_satisfies_clean_accounting(self) -> None:
        ledger = deepcopy(self.ledger)
        ledger["accounting_state"] = "needs_review"
        self._rehash_ledger(ledger)
        self.assertEqual(
            validate_reservation_ledger(ledger)["accounting_state"],
            "needs_review",
        )
        with self.assertRaises(ContinuationCanonicalJsonError):
            validate_clean_reservation_ledger_accounting(
                self.measurement, ledger, self.reservations
            )

    def test_ledger_rejects_duplicate_reservation_id(self) -> None:
        ledger = deepcopy(self.ledger)
        ledger["entries"].append(deepcopy(ledger["entries"][0]))
        ledger["held_total_bytes"] *= 2
        self._rehash_ledger(ledger)
        with self.assertRaises(ContinuationCanonicalJsonError):
            validate_reservation_ledger(ledger)

    def test_accounting_rejects_entry_record_drift(self) -> None:
        reservations = deepcopy(self.reservations)
        reservation = reservations["reservation-1"]
        reservation["reserved_bytes"] += 1
        self._rehash_reservation(reservation)
        with self.assertRaises(ContinuationCanonicalJsonError):
            validate_clean_reservation_ledger_accounting(
                self.measurement, self.ledger, reservations
            )

    def test_resolution_extra_bytes_are_fully_charged(self) -> None:
        reservations = deepcopy(self.reservations)
        reservation = reservations["reservation-1"]
        reservation["resolution_extra_bytes"] = 512
        self._rehash_reservation(reservation)

        ledger = deepcopy(self.ledger)
        entry = ledger["entries"][0]
        entry["resolution_extra_bytes"] = 512
        entry["reservation_digest"] = reservation["reservation_digest"]
        self._rehash_ledger(ledger)
        with self.assertRaises(ContinuationCanonicalJsonError):
            validate_reservation_ledger(ledger)

        ledger["held_total_bytes"] = 1536
        self._rehash_ledger(ledger)
        snapshot = validate_clean_reservation_ledger_accounting(
            self.measurement, ledger, reservations
        )
        self.assertEqual(snapshot.held_total_bytes, 1536)
        self.assertEqual(snapshot.entries[0].resolution_extra_bytes, 512)

    def test_supplied_records_must_exactly_cover_entries(self) -> None:
        with self.assertRaises(ContinuationCanonicalJsonError):
            validate_clean_reservation_ledger_accounting(
                self.measurement, self.ledger, {}
            )

        records = deepcopy(self.reservations)
        extra = deepcopy(records["reservation-1"])
        extra["reservation_id"] = "reservation-2"
        self._rehash_reservation(extra)
        records["reservation-2"] = extra
        with self.assertRaises(ContinuationCanonicalJsonError):
            validate_clean_reservation_ledger_accounting(
                self.measurement, self.ledger, records
            )

        with self.assertRaises(ContinuationCanonicalJsonError):
            validate_clean_reservation_ledger_accounting(
                self.measurement,
                self.ledger,
                [
                    deepcopy(self.reservations["reservation-1"]),
                    deepcopy(self.reservations["reservation-1"]),
                ],
            )

    def test_released_tombstone_is_excluded_from_chargeable_entries(self) -> None:
        released = deepcopy(self.reservations["reservation-1"])
        released["state"] = "released"
        released["gc_state"] = "complete"
        released["gc_manifest"] = ["transactions/op-1/a"]
        self._rehash_reservation(released)
        validate_reservation(released)

        ledger = deepcopy(self.ledger)
        ledger["entries"] = []
        ledger["held_total_bytes"] = 0
        self._rehash_ledger(ledger)
        snapshot = validate_clean_reservation_ledger_accounting(
            self.measurement,
            ledger,
            {},
        )
        self.assertEqual(snapshot.entries, ())
        self.assertFalse(snapshot.namespace_completeness_proven)

        with self.assertRaises(ContinuationCanonicalJsonError):
            validate_clean_reservation_ledger_accounting(
                self.measurement,
                ledger,
                {"reservation-1": released},
            )

    def test_mapping_key_must_match_reservation_identity(self) -> None:
        with self.assertRaises(ContinuationCanonicalJsonError):
            validate_clean_reservation_ledger_accounting(
                self.measurement,
                self.ledger,
                {"wrong-id": self.reservations["reservation-1"]},
            )

    def test_fresh_pair_create_builds_exact_zero_authority_proposal(self) -> None:
        desired = self._new_reservation("reservation-2")
        candidate = self._measurement_candidate_for_ledger(self.ledger)
        clean_bytes = canonical_json_bytes(self.ledger)
        before = deepcopy((self.ledger, desired, candidate.measurement_record))

        result = build_fresh_reservation_pair_publishing_transition(
            self.ledger,
            clean_bytes,
            candidate,
            None,
            desired,
            updated_at="2026-10-13T01:01:00Z",
        )

        self.assertEqual(before, (self.ledger, desired, candidate.measurement_record))
        self.assertIsInstance(result, FreshReservationPairPublishingTransition)
        self.assertEqual(self.ledger, result.clean_ledger_record)
        self.assertEqual(clean_bytes, result.clean_ledger_bytes)
        self.assertEqual(self.ledger["ledger_digest"], result.clean_ledger_digest)
        self.assertEqual(candidate.measurement_record, result.measurement_record)
        self.assertEqual(candidate.measurement_bytes, result.measurement_bytes)
        self.assertEqual(candidate.measurement_locator, result.measurement_locator)
        self.assertEqual(candidate.measurement_digest, result.measurement_digest)
        self.assertEqual(320, result.required_capacity_delta_bytes)
        self.assertEqual(3072, result.usable_headroom_bytes)

        publishing = result.publishing_ledger_record
        self.assertEqual(self.ledger["ledger_revision"] + 1, publishing["ledger_revision"])
        self.assertEqual("publishing", publishing["accounting_state"])
        self.assertEqual(self.ledger["entries"], publishing["entries"])
        self.assertEqual(self.ledger["held_total_bytes"], publishing["held_total_bytes"])
        self.assertEqual(
            candidate.measurement_record["caller_available_bytes"],
            publishing["measured_free_bytes"],
        )
        self.assertEqual(candidate.measurement_digest, publishing["measurement_digest"])
        self.assertEqual(candidate.measurement_locator, publishing["measurement_locator"])
        self.assertEqual(desired, publishing["pending_transition"]["desired_reservation"])
        self.assertEqual(
            canonical_json_bytes(publishing),
            result.publishing_ledger_bytes,
        )
        self.assertEqual(publishing["ledger_digest"], result.publishing_ledger_digest)

        for field in (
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
            self.assertFalse(getattr(result, field))
            self.assertNotIn(
                field,
                signature(FreshReservationPairPublishingTransition).parameters,
            )
            self.assertNotIn(
                field,
                signature(build_fresh_reservation_pair_publishing_transition).parameters,
            )
        self.assertEqual(0, result.business_write_count)
        self.assertNotIn(
            "business_write_count",
            signature(FreshReservationPairPublishingTransition).parameters,
        )
        with self.assertRaises(FrozenInstanceError):
            result.write_authority_granted = True  # type: ignore[misc]

        clean = complete_reservation_pair_transition(
            publishing,
            desired,
            updated_at="2026-10-13T01:02:00Z",
        )
        self.assertEqual(1344, clean["held_total_bytes"])
        self.assertEqual(candidate.measurement_digest, clean["measurement_digest"])
        self.assertEqual(candidate.measurement_locator, clean["measurement_locator"])

    def test_fresh_pair_update_charges_only_the_increment(self) -> None:
        expected = deepcopy(self.reservations["reservation-1"])
        desired = deepcopy(expected)
        desired["revision"] += 1
        desired["resolution_extra_bytes"] = 512
        desired["updated_at"] = "2026-10-13T01:03:00Z"
        self._rehash_reservation(desired)
        expected_charge = expected["reserved_bytes"] + expected["resolution_extra_bytes"]
        desired_charge = desired["reserved_bytes"] + desired["resolution_extra_bytes"]
        delta = desired_charge - expected_charge
        candidate = self._measurement_candidate_for_ledger(
            self.ledger,
            caller_available_bytes=self.ledger["held_total_bytes"] + delta,
            measurement_id="measurement-update",
        )

        result = build_fresh_reservation_pair_publishing_transition(
            self.ledger,
            canonical_json_bytes(self.ledger),
            candidate,
            expected,
            desired,
            updated_at="2026-10-13T01:04:00Z",
        )

        self.assertEqual(delta, result.required_capacity_delta_bytes)
        self.assertEqual(delta, result.usable_headroom_bytes)
        self.assertEqual(
            self.ledger["held_total_bytes"],
            result.publishing_ledger_record["held_total_bytes"],
        )
        clean = complete_reservation_pair_transition(
            result.publishing_ledger_record,
            desired,
            updated_at="2026-10-13T01:05:00Z",
        )
        self.assertEqual(self.ledger["held_total_bytes"] + delta, clean["held_total_bytes"])

    def test_fresh_pair_supports_revision_zero_and_zero_charge_create(self) -> None:
        initial = deepcopy(self.ledger)
        initial.update(
            {
                "ledger_revision": 0,
                "measured_free_bytes": 0,
                "held_total_bytes": 0,
                "entries": [],
                "accounting_state": "clean",
                "pending_transition": None,
                "updated_at": "2026-10-13T01:06:00Z",
            }
        )
        self._rehash_ledger(initial)
        desired = self._new_reservation("reservation-first")
        candidate = self._measurement_candidate_for_ledger(
            initial,
            caller_available_bytes=320,
            measurement_id="measurement-first",
        )
        result = build_fresh_reservation_pair_publishing_transition(
            initial,
            canonical_json_bytes(initial),
            candidate,
            None,
            desired,
            updated_at="2026-10-13T01:07:00Z",
        )
        self.assertEqual(1, result.publishing_ledger_record["ledger_revision"])
        self.assertEqual(0, result.measurement_record["source_ledger_revision"])

        zero_charge = self._new_reservation(
            "reservation-zero",
            reserved_bytes=0,
            resolution_extra_bytes=0,
        )
        no_headroom = self._measurement_candidate_for_ledger(
            self.ledger,
            caller_available_bytes=0,
            measurement_id="measurement-zero",
        )
        zero_result = build_fresh_reservation_pair_publishing_transition(
            self.ledger,
            canonical_json_bytes(self.ledger),
            no_headroom,
            None,
            zero_charge,
            updated_at="2026-10-13T01:08:00Z",
        )
        self.assertEqual(0, zero_result.required_capacity_delta_bytes)
        self.assertEqual(0, zero_result.usable_headroom_bytes)
        self.assertFalse(zero_result.fresh_capacity_admission_granted)

    def test_fresh_pair_rejects_insufficient_capacity_and_nonincrease_updates(self) -> None:
        desired = self._new_reservation("reservation-2")
        insufficient = self._measurement_candidate_for_ledger(
            self.ledger,
            caller_available_bytes=self.ledger["held_total_bytes"] + 319,
            measurement_id="measurement-insufficient",
        )
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "exceeds usable capacity headroom",
        ):
            build_fresh_reservation_pair_publishing_transition(
                self.ledger,
                canonical_json_bytes(self.ledger),
                insufficient,
                None,
                desired,
                updated_at="2026-10-13T01:09:00Z",
            )

        expected = deepcopy(self.reservations["reservation-1"])
        for reserved_bytes, resolution_extra_bytes in (
            (expected["reserved_bytes"], expected["resolution_extra_bytes"]),
            (expected["reserved_bytes"] - 1, expected["resolution_extra_bytes"]),
        ):
            with self.subTest(
                reserved_bytes=reserved_bytes,
                resolution_extra_bytes=resolution_extra_bytes,
            ):
                update = deepcopy(expected)
                update["revision"] += 1
                update["reserved_bytes"] = reserved_bytes
                update["resolution_extra_bytes"] = resolution_extra_bytes
                update["updated_at"] = "2026-10-13T01:10:00Z"
                self._rehash_reservation(update)
                candidate = self._measurement_candidate_for_ledger(
                    self.ledger,
                    measurement_id=f"measurement-nonincrease-{reserved_bytes}",
                )
                with self.assertRaisesRegex(
                    ContinuationCanonicalJsonError,
                    "requires a capacity-increasing update",
                ):
                    build_fresh_reservation_pair_publishing_transition(
                        self.ledger,
                        canonical_json_bytes(self.ledger),
                        candidate,
                        expected,
                        update,
                        updated_at="2026-10-13T01:11:00Z",
                    )

                metadata_only = build_reservation_pair_publishing_transition(
                    self.ledger,
                    expected,
                    update,
                    updated_at="2026-10-13T01:11:00Z",
                )
                self.assertEqual(
                    self.ledger["measurement_digest"],
                    metadata_only["measurement_digest"],
                )
                self.assertEqual(
                    self.ledger["measurement_locator"],
                    metadata_only["measurement_locator"],
                )

    def test_fresh_pair_revalidates_candidate_identity_bytes_and_authority(self) -> None:
        desired = self._new_reservation("reservation-2")
        clean_bytes = canonical_json_bytes(self.ledger)
        valid = self._measurement_candidate_for_ledger(self.ledger)

        def rebuilt(**changes: object) -> StorageMeasurementPublicationCandidate:
            values: dict[str, object] = {
                "measurement_record": deepcopy(valid.measurement_record),
                "measurement_bytes": valid.measurement_bytes,
                "measurement_locator": valid.measurement_locator,
                "measurement_digest": valid.measurement_digest,
            }
            values.update(changes)
            return StorageMeasurementPublicationCandidate(**values)  # type: ignore[arg-type]

        bad_record = deepcopy(valid.measurement_record)
        bad_record["measured_at"] = "2026-10-13T01:12:00Z"
        cases = (
            rebuilt(measurement_record=bad_record),
            rebuilt(measurement_bytes=b"{}"),
            rebuilt(measurement_locator="storage-measurements/other.json"),
            rebuilt(measurement_digest="0" * 64),
            self._measurement_candidate_for_ledger(
                self.ledger,
                task_instance_id="task-other",
                measurement_id="measurement-other-task",
            ),
            self._measurement_candidate_for_ledger(
                self.ledger,
                source_ledger_revision=self.ledger["ledger_revision"] + 1,
                measurement_id="measurement-wrong-source",
            ),
        )
        for candidate in cases:
            with self.subTest(candidate=candidate):
                with self.assertRaises(ContinuationCanonicalJsonError):
                    build_fresh_reservation_pair_publishing_transition(
                        self.ledger,
                        clean_bytes,
                        candidate,
                        None,
                        desired,
                        updated_at="2026-10-13T01:13:00Z",
                    )

        forged_flag = deepcopy(valid)
        object.__setattr__(forged_flag, "sample_currentness_proven", True)
        forged_count = deepcopy(valid)
        object.__setattr__(forged_count, "business_write_count", 1)
        for candidate in (forged_flag, forged_count):
            with self.subTest(forged=candidate):
                with self.assertRaises(ContinuationCanonicalJsonError):
                    build_fresh_reservation_pair_publishing_transition(
                        self.ledger,
                        clean_bytes,
                        candidate,
                        None,
                        desired,
                        updated_at="2026-10-13T01:14:00Z",
                    )

        with self.assertRaises(ContinuationCanonicalJsonError):
            build_fresh_reservation_pair_publishing_transition(
                self.ledger,
                clean_bytes,
                object(),  # type: ignore[arg-type]
                None,
                desired,
                updated_at="2026-10-13T01:15:00Z",
            )

    def test_fresh_pair_requires_exact_clean_predecessor_bytes_and_state(self) -> None:
        desired = self._new_reservation("reservation-2")
        candidate = self._measurement_candidate_for_ledger(self.ledger)
        for bad_bytes in (
            b"{}",
            canonical_json_bytes(self.ledger) + b"\n",
            bytearray(canonical_json_bytes(self.ledger)),
        ):
            with self.subTest(bad_bytes=bad_bytes):
                with self.assertRaises(ContinuationCanonicalJsonError):
                    build_fresh_reservation_pair_publishing_transition(
                        self.ledger,
                        bad_bytes,  # type: ignore[arg-type]
                        candidate,
                        None,
                        desired,
                        updated_at="2026-10-13T01:16:00Z",
                    )

        bad_digest = deepcopy(self.ledger)
        bad_digest["ledger_digest"] = "0" * 64
        with self.assertRaises(ContinuationCanonicalJsonError):
            build_fresh_reservation_pair_publishing_transition(
                bad_digest,
                canonical_json_bytes(bad_digest),
                candidate,
                None,
                desired,
                updated_at="2026-10-13T01:17:00Z",
            )

        nonclean = deepcopy(self.ledger)
        nonclean["accounting_state"] = "needs_review"
        self._rehash_ledger(nonclean)
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "requires a clean ledger predecessor",
        ):
            build_fresh_reservation_pair_publishing_transition(
                nonclean,
                canonical_json_bytes(nonclean),
                candidate,
                None,
                desired,
                updated_at="2026-10-13T01:18:00Z",
            )

    def test_pair_update_preserves_accounting_until_exact_completion(self) -> None:
        expected = deepcopy(self.reservations["reservation-1"])
        desired = deepcopy(expected)
        desired["revision"] += 1
        desired["resolution_extra_bytes"] = 512
        desired["updated_at"] = "2026-10-12T12:30:00Z"
        self._rehash_reservation(desired)
        before = deepcopy((self.ledger, expected, desired))

        publishing = build_reservation_pair_publishing_transition(
            self.ledger,
            expected,
            desired,
            updated_at="2026-10-12T12:31:00Z",
        )

        self.assertEqual(before, (self.ledger, expected, desired))
        self.assertEqual(self.ledger["ledger_revision"] + 1, publishing["ledger_revision"])
        self.assertEqual("publishing", publishing["accounting_state"])
        self.assertEqual(self.ledger["entries"], publishing["entries"])
        self.assertEqual(
            self.ledger["held_total_bytes"], publishing["held_total_bytes"]
        )
        pending = publishing["pending_transition"]
        self.assertEqual(expected["reservation_digest"], pending["expected_reservation_digest"])
        self.assertEqual(desired, pending["desired_reservation"])

        expected_prefix = classify_reservation_pair_prefix(publishing, expected)
        desired_prefix = classify_reservation_pair_prefix(publishing, desired)
        self.assertEqual("expected", expected_prefix.prefix_state)
        self.assertEqual("desired", desired_prefix.prefix_state)

        clean = complete_reservation_pair_transition(
            publishing,
            desired,
            updated_at="2026-10-12T12:32:00Z",
        )
        self.assertEqual(self.ledger["ledger_revision"] + 2, clean["ledger_revision"])
        self.assertEqual("clean", clean["accounting_state"])
        self.assertIsNone(clean["pending_transition"])
        self.assertEqual(1536, clean["held_total_bytes"])
        self.assertEqual(self._ledger_entry(desired), clean["entries"][0])

    def test_pair_create_appends_exact_new_entry(self) -> None:
        desired = self._new_reservation("reservation-2")
        publishing = build_reservation_pair_publishing_transition(
            self.ledger,
            None,
            desired,
            updated_at="2026-10-12T12:31:00Z",
        )
        pending = publishing["pending_transition"]
        self.assertIsNone(pending["expected_reservation_digest"])
        self.assertEqual(self.ledger["entries"], publishing["entries"])
        absent = classify_reservation_pair_prefix(publishing, None)
        self.assertEqual("absent", absent.observed_state)
        self.assertEqual("expected", absent.prefix_state)

        clean = complete_reservation_pair_transition(
            publishing,
            desired,
            updated_at="2026-10-12T12:32:00Z",
        )
        self.assertEqual(
            ["reservation-1", "reservation-2"],
            [entry["reservation_id"] for entry in clean["entries"]],
        )
        self.assertEqual(1024 + 256 + 64, clean["held_total_bytes"])
        self.assertEqual(self._ledger_entry(desired), clean["entries"][1])

    def test_pair_update_replaces_entry_without_reordering_other_entries(self) -> None:
        second = self._new_reservation(
            "reservation-2",
            reserved_bytes=128,
            resolution_extra_bytes=32,
        )
        ledger = deepcopy(self.ledger)
        ledger["entries"].append(self._ledger_entry(second))
        ledger["held_total_bytes"] += 160
        self._rehash_ledger(ledger)

        desired = deepcopy(self.reservations["reservation-1"])
        desired["revision"] += 1
        desired["reserved_bytes"] = 2048
        desired["updated_at"] = "2026-10-12T12:30:00Z"
        self._rehash_reservation(desired)
        publishing = build_reservation_pair_publishing_transition(
            ledger,
            self.reservations["reservation-1"],
            desired,
            updated_at="2026-10-12T12:31:00Z",
        )
        clean = complete_reservation_pair_transition(
            publishing,
            desired,
            updated_at="2026-10-12T12:32:00Z",
        )

        self.assertEqual(
            ["reservation-1", "reservation-2"],
            [entry["reservation_id"] for entry in clean["entries"]],
        )
        self.assertEqual(self._ledger_entry(desired), clean["entries"][0])
        self.assertEqual(self._ledger_entry(second), clean["entries"][1])
        self.assertEqual(2048 + 160, clean["held_total_bytes"])

    def test_pair_prefix_classifies_expected_desired_absent_and_third(self) -> None:
        expected = deepcopy(self.reservations["reservation-1"])
        desired = deepcopy(expected)
        desired["revision"] += 1
        desired["reserved_bytes"] += 1
        desired["updated_at"] = "2026-10-12T12:30:00Z"
        self._rehash_reservation(desired)
        publishing = build_reservation_pair_publishing_transition(
            self.ledger,
            expected,
            desired,
            updated_at="2026-10-12T12:31:00Z",
        )

        self.assertEqual(
            "expected",
            classify_reservation_pair_prefix(publishing, expected).prefix_state,
        )
        self.assertEqual(
            "desired",
            classify_reservation_pair_prefix(publishing, desired).prefix_state,
        )
        absent = classify_reservation_pair_prefix(publishing, None)
        self.assertEqual("absent", absent.observed_state)
        self.assertEqual("third", absent.prefix_state)

        third = deepcopy(desired)
        third["revision"] += 1
        third["updated_at"] = "2026-10-12T12:33:00Z"
        self._rehash_reservation(third)
        classified = classify_reservation_pair_prefix(publishing, third)
        self.assertEqual("present", classified.observed_state)
        self.assertEqual(third["reservation_digest"], classified.observed_reservation_digest)
        self.assertEqual("third", classified.prefix_state)

        other_identity = self._new_reservation("reservation-2")
        self.assertEqual(
            "third",
            classify_reservation_pair_prefix(
                publishing,
                other_identity,
            ).prefix_state,
        )

    def test_pair_completion_rejects_expected_absent_and_third_prefixes(self) -> None:
        expected = deepcopy(self.reservations["reservation-1"])
        desired = deepcopy(expected)
        desired["revision"] += 1
        desired["reserved_bytes"] += 1
        desired["updated_at"] = "2026-10-12T12:30:00Z"
        self._rehash_reservation(desired)
        publishing = build_reservation_pair_publishing_transition(
            self.ledger,
            expected,
            desired,
            updated_at="2026-10-12T12:31:00Z",
        )
        third = deepcopy(desired)
        third["revision"] += 1
        third["updated_at"] = "2026-10-12T12:33:00Z"
        self._rehash_reservation(third)

        for observed in (expected, None, third):
            with self.subTest(observed=observed):
                with self.assertRaises(ContinuationCanonicalJsonError):
                    complete_reservation_pair_transition(
                        publishing,
                        observed,  # type: ignore[arg-type]
                        updated_at="2026-10-12T12:34:00Z",
                    )

    def test_pair_transition_rejects_nonclean_or_conflicting_predecessor(self) -> None:
        desired = deepcopy(self.reservations["reservation-1"])
        desired["revision"] += 1
        desired["updated_at"] = "2026-10-12T12:30:00Z"
        self._rehash_reservation(desired)

        nonclean = deepcopy(self.ledger)
        nonclean["accounting_state"] = "needs_review"
        self._rehash_ledger(nonclean)
        with self.assertRaises(ContinuationCanonicalJsonError):
            build_reservation_pair_publishing_transition(
                nonclean,
                self.reservations["reservation-1"],
                desired,
                updated_at="2026-10-12T12:31:00Z",
            )

        wrong_expected = deepcopy(self.reservations["reservation-1"])
        wrong_expected["reserved_bytes"] += 1
        self._rehash_reservation(wrong_expected)
        with self.assertRaises(ContinuationCanonicalJsonError):
            build_reservation_pair_publishing_transition(
                self.ledger,
                wrong_expected,
                desired,
                updated_at="2026-10-12T12:31:00Z",
            )

        with self.assertRaises(ContinuationCanonicalJsonError):
            build_reservation_pair_publishing_transition(
                self.ledger,
                None,
                self.reservations["reservation-1"],
                updated_at="2026-10-12T12:31:00Z",
            )

    def test_pair_transition_rejects_identity_revision_and_released_desired(self) -> None:
        expected = deepcopy(self.reservations["reservation-1"])

        wrong_revision = deepcopy(expected)
        wrong_revision["revision"] += 2
        wrong_revision["updated_at"] = "2026-10-12T12:30:00Z"
        self._rehash_reservation(wrong_revision)

        wrong_identity = deepcopy(expected)
        wrong_identity["revision"] += 1
        wrong_identity["lease_id"] = "different-lease"
        wrong_identity["updated_at"] = "2026-10-12T12:30:00Z"
        self._rehash_reservation(wrong_identity)

        released = deepcopy(expected)
        released["revision"] += 1
        released["state"] = "released"
        released["gc_state"] = "complete"
        released["gc_manifest"] = ["transactions/op-1/a"]
        released["updated_at"] = "2026-10-12T12:30:00Z"
        self._rehash_reservation(released)

        for desired in (wrong_revision, wrong_identity, released):
            with self.subTest(desired=desired):
                with self.assertRaises(ContinuationCanonicalJsonError):
                    build_reservation_pair_publishing_transition(
                        self.ledger,
                        expected,
                        desired,
                        updated_at="2026-10-12T12:31:00Z",
                    )

    def test_pair_prefix_rejects_forged_publishing_context(self) -> None:
        expected = deepcopy(self.reservations["reservation-1"])
        desired = deepcopy(expected)
        desired["revision"] += 1
        desired["updated_at"] = "2026-10-12T12:30:00Z"
        self._rehash_reservation(desired)
        publishing = build_reservation_pair_publishing_transition(
            self.ledger,
            expected,
            desired,
            updated_at="2026-10-12T12:31:00Z",
        )

        wrong_expected = deepcopy(publishing)
        wrong_expected["pending_transition"]["expected_reservation_digest"] = "f" * 64
        self._rehash_ledger(wrong_expected)
        with self.assertRaises(ContinuationCanonicalJsonError):
            classify_reservation_pair_prefix(wrong_expected, desired)

        wrong_revision = deepcopy(publishing)
        wrong_revision["pending_transition"]["desired_reservation"]["revision"] += 1
        self._rehash_reservation(
            wrong_revision["pending_transition"]["desired_reservation"]
        )
        self._rehash_ledger(wrong_revision)
        with self.assertRaises(ContinuationCanonicalJsonError):
            classify_reservation_pair_prefix(wrong_revision, desired)

    def test_pair_classification_is_frozen_and_grants_no_authority(self) -> None:
        desired = self._new_reservation("reservation-2")
        publishing = build_reservation_pair_publishing_transition(
            self.ledger,
            None,
            desired,
            updated_at="2026-10-12T12:31:00Z",
        )
        classification = classify_reservation_pair_prefix(publishing, None)

        self.assertIsInstance(classification, ReservationPairPrefixClassification)
        self.assertFalse(classification.namespace_completeness_proven)
        self.assertFalse(classification.fresh_capacity_admission_granted)
        self.assertEqual(0, classification.business_write_count)
        self.assertFalse(classification.write_authority_granted)
        constructor_parameters = signature(ReservationPairPrefixClassification).parameters
        self.assertNotIn("namespace_completeness_proven", constructor_parameters)
        self.assertNotIn("fresh_capacity_admission_granted", constructor_parameters)
        self.assertNotIn("business_write_count", constructor_parameters)
        self.assertNotIn("write_authority_granted", constructor_parameters)
        with self.assertRaises(FrozenInstanceError):
            classification.write_authority_granted = True  # type: ignore[misc]

        for function in (
            build_reservation_pair_publishing_transition,
            classify_reservation_pair_prefix,
            complete_reservation_pair_transition,
        ):
            parameters = signature(function).parameters
            self.assertNotIn("namespace_completeness_proven", parameters)
            self.assertNotIn("fresh_capacity_admission_granted", parameters)
            self.assertNotIn("write_authority_granted", parameters)

    def test_reservation_module_remains_dependency_light_and_io_free(self) -> None:
        path = ROOT / "ai_context_framework" / "continuation_reservation.py"
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
        imported = {
            node.module
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module is not None
        }
        imported.update(
            alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.Import)
            for alias in node.names
        )
        self.assertNotIn("ai_context_framework.continuation_transaction", imported)
        self.assertFalse(
            any(module.startswith("ai_context_framework.commands") for module in imported)
        )
        self.assertTrue(
            imported.isdisjoint({"ctypes", "os", "pathlib", "subprocess"})
        )
        for forbidden_symbol in (
            "GetVolumeInformationW",
            "GetVolumeNameForVolumeMountPointW",
            "publish_immutable_bytes",
            "_resolve_runtime_locator",
        ):
            self.assertNotIn(forbidden_symbol, source)
        called_attributes = {
            node.func.attr
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        }
        self.assertTrue(
            called_attributes.isdisjoint(
                {
                    "glob",
                    "iterdir",
                    "mkdir",
                    "open",
                    "read_bytes",
                    "read_text",
                    "replace",
                    "rglob",
                    "scandir",
                    "unlink",
                    "write_bytes",
                    "write_text",
                }
            )
        )
        self.assertLessEqual(len(source.splitlines()), 2000)


if __name__ == "__main__":
    unittest.main()
