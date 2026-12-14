from __future__ import annotations

import ast
from copy import deepcopy
from dataclasses import FrozenInstanceError, replace
from inspect import signature
import json
from pathlib import Path
import tempfile
import unittest

from ai_context_framework.continuation_reservation import (
    FreshReservationPairPublishingTransition,
    RESERVATION_LEDGER_ENTRY_FIELDS,
    build_fresh_reservation_pair_publishing_transition,
    build_reservation_pair_publishing_transition,
    build_storage_measurement_publication_candidate,
    classify_reservation_pair_prefix,
    complete_reservation_pair_transition,
    gc_manifest_digest,
    reservation_digest,
    reservation_ledger_digest,
    storage_measurement_digest,
)
from ai_context_framework.continuation_reservation_storage import (
    CleanReservationLedgerCompletion,
    DesiredReservationPersistence,
    FRESH_RESERVATION_PUBLICATION_PREFIX_STATES,
    FreshReservationPairPublicationObservation,
    PublishingReservationPairObservation,
    RESERVATION_LEDGER_LOCATOR,
    complete_reservation_pair_ledger_under_state_lock,
    observe_fresh_reservation_pair_publication_under_state_lock,
    observe_publishing_reservation_pair_under_state_lock,
    persist_desired_reservation_under_state_lock,
    reservation_record_locator,
)
from ai_context_framework.continuation_transaction_contracts import (
    ContinuationCanonicalJsonError,
    ContinuationCasConflict,
    canonical_json_bytes,
)
from ai_context_framework.continuation_transaction_storage import (
    _cas_replace_canonical_bytes,
    publish_immutable_bytes,
)


ROOT = Path(__file__).resolve().parents[1]
FINAL_P1 = (
    ROOT
    / "docs"
    / "ai"
    / "reference"
    / "continuation-finalize"
    / "validation"
    / "final_p1_golden_vectors.json"
)


class ContinuationReservationStorageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.vectors = json.loads(FINAL_P1.read_text(encoding="utf-8"))

    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.runtime_root = Path(self.tempdir.name)
        storage = deepcopy(self.vectors["storage"])
        self.clean_ledger = storage["ledger"]
        self.expected = storage["reservations"]["reservation-1"]
        self.desired = deepcopy(self.expected)
        self.desired["revision"] += 1
        self.desired["resolution_extra_bytes"] = 512
        self.desired["updated_at"] = "2026-10-12T13:10:00Z"
        self._rehash_reservation(self.desired)
        self.publishing = build_reservation_pair_publishing_transition(
            self.clean_ledger,
            self.expected,
            self.desired,
            updated_at="2026-10-12T13:11:00Z",
        )

    def tearDown(self) -> None:
        self.tempdir.cleanup()

    @staticmethod
    def _rehash_reservation(reservation: dict[str, object]) -> None:
        if reservation["gc_state"] == "none":
            reservation["gc_manifest_digest"] = None
        else:
            reservation["gc_manifest_digest"] = gc_manifest_digest(reservation)
        reservation["reservation_digest"] = reservation_digest(reservation)

    @staticmethod
    def _ledger_entry(reservation: dict[str, object]) -> dict[str, object]:
        return {
            field: reservation[
                "revision" if field == "reservation_revision" else field
            ]
            for field in RESERVATION_LEDGER_ENTRY_FIELDS
        }

    def _new_reservation(self, reservation_id: str) -> dict[str, object]:
        reservation = deepcopy(self.expected)
        reservation.update(
            {
                "reservation_id": reservation_id,
                "client_request_id": f"request-{reservation_id}",
                "operation_id": f"operation-{reservation_id}",
                "lease_id": f"lease-{reservation_id}",
                "generation": 9,
                "revision": 1,
                "reserved_bytes": 256,
                "resolution_extra_bytes": 64,
                "created_at": "2026-10-12T13:00:00Z",
                "updated_at": "2026-10-12T13:00:00Z",
                "state": "held",
                "gc_state": "none",
                "gc_manifest": [],
                "gc_manifest_digest": None,
            }
        )
        self._rehash_reservation(reservation)
        return reservation

    def _fresh_transition(
        self,
        *,
        measurement_id: str = "measurement-fresh-observation",
    ) -> FreshReservationPairPublishingTransition:
        candidate = build_storage_measurement_publication_candidate(
            task_instance_id=self.clean_ledger["task_instance_id"],
            measurement_id=measurement_id,
            source_ledger_revision=self.clean_ledger["ledger_revision"],
            volume_identity="volume-ntfs-1",
            total_bytes=8192,
            volume_free_bytes=8192,
            caller_available_bytes=4096,
            measured_at="2026-10-13T02:00:00Z",
        )
        return build_fresh_reservation_pair_publishing_transition(
            self.clean_ledger,
            canonical_json_bytes(self.clean_ledger),
            candidate,
            self.expected,
            self.desired,
            updated_at="2026-10-13T02:01:00Z",
        )

    def _write_ledger(self, ledger: dict[str, object]) -> bytes:
        content = canonical_json_bytes(ledger)
        (self.runtime_root / RESERVATION_LEDGER_LOCATOR).write_bytes(content)
        return content

    def _write_measurement(
        self,
        transition: FreshReservationPairPublishingTransition,
        measurement: dict[str, object] | None = None,
    ) -> bytes:
        path = self.runtime_root / transition.measurement_locator
        path.parent.mkdir(parents=True, exist_ok=True)
        content = canonical_json_bytes(
            transition.measurement_record if measurement is None else measurement
        )
        path.write_bytes(content)
        return content

    def _write_reservation(self, reservation: dict[str, object]) -> bytes:
        path = self.runtime_root / reservation_record_locator(
            reservation["reservation_id"]
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        content = canonical_json_bytes(reservation)
        path.write_bytes(content)
        return content

    def _persist_update(self) -> DesiredReservationPersistence:
        self._write_ledger(self.publishing)
        self._write_reservation(self.expected)
        return persist_desired_reservation_under_state_lock(self.runtime_root)

    def test_fresh_publication_expected_prefix_is_frozen_and_zero_authority(
        self,
    ) -> None:
        transition = self._fresh_transition()
        before = deepcopy(transition)
        ledger_bytes = self._write_ledger(transition.clean_ledger_record)

        observed = observe_fresh_reservation_pair_publication_under_state_lock(
            self.runtime_root,
            transition,
        )

        self.assertEqual(before, transition)
        self.assertIsInstance(
            observed,
            FreshReservationPairPublicationObservation,
        )
        self.assertEqual("expected", observed.ledger_state)
        self.assertEqual("verified_absent", observed.measurement_observation_state)
        self.assertEqual("expected", observed.prefix_state)
        self.assertIn(
            observed.prefix_state,
            FRESH_RESERVATION_PUBLICATION_PREFIX_STATES,
        )
        self.assertEqual(transition.clean_ledger_record, observed.ledger_record)
        self.assertEqual(ledger_bytes, observed.ledger_bytes)
        self.assertEqual(transition.measurement_locator, observed.measurement_locator)
        self.assertIsNone(observed.measurement_record)
        self.assertIsNone(observed.measurement_bytes)
        self.assertEqual(
            transition.required_capacity_delta_bytes,
            observed.required_capacity_delta_bytes,
        )
        self.assertEqual(
            transition.usable_headroom_bytes,
            observed.usable_headroom_bytes,
        )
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
            self.assertFalse(getattr(observed, field))
            self.assertNotIn(
                field,
                signature(FreshReservationPairPublicationObservation).parameters,
            )
            self.assertNotIn(
                field,
                signature(
                    observe_fresh_reservation_pair_publication_under_state_lock
                ).parameters,
            )
        self.assertEqual(0, observed.business_write_count)
        self.assertNotIn(
            "business_write_count",
            signature(FreshReservationPairPublicationObservation).parameters,
        )
        for forbidden_seam in (
            "create_measurement_if_absent",
            "cas_replace_ledger",
            "publish_immutable_bytes",
        ):
            self.assertNotIn(
                forbidden_seam,
                signature(
                    observe_fresh_reservation_pair_publication_under_state_lock
                ).parameters,
            )
        with self.assertRaises(FrozenInstanceError):
            observed.write_authority_granted = True  # type: ignore[misc]

    def test_fresh_publication_exact_measurement_and_published_ledger_prefixes(
        self,
    ) -> None:
        transition = self._fresh_transition()
        measurement_bytes = self._write_measurement(transition)

        self._write_ledger(transition.clean_ledger_record)
        measurement_published = (
            observe_fresh_reservation_pair_publication_under_state_lock(
                self.runtime_root,
                transition,
            )
        )
        self.assertEqual("expected", measurement_published.ledger_state)
        self.assertEqual("present", measurement_published.measurement_observation_state)
        self.assertEqual(
            "measurement_published",
            measurement_published.prefix_state,
        )
        self.assertEqual(
            transition.measurement_record,
            measurement_published.measurement_record,
        )
        self.assertEqual(measurement_bytes, measurement_published.measurement_bytes)
        self.assertFalse(measurement_published.measurement_publication_proven)
        self.assertFalse(measurement_published.capacity_cas_authority_granted)

        publishing_bytes = self._write_ledger(transition.publishing_ledger_record)
        published = observe_fresh_reservation_pair_publication_under_state_lock(
            self.runtime_root,
            transition,
        )
        self.assertEqual("published", published.ledger_state)
        self.assertEqual("present", published.measurement_observation_state)
        self.assertEqual("published", published.prefix_state)
        self.assertEqual(publishing_bytes, published.ledger_bytes)
        self.assertEqual(measurement_bytes, published.measurement_bytes)
        self.assertFalse(published.fresh_capacity_admission_granted)

    def test_fresh_publication_published_without_measurement_is_third(self) -> None:
        transition = self._fresh_transition()
        self._write_ledger(transition.publishing_ledger_record)

        observed = observe_fresh_reservation_pair_publication_under_state_lock(
            self.runtime_root,
            transition,
        )

        self.assertEqual("published", observed.ledger_state)
        self.assertEqual("verified_absent", observed.measurement_observation_state)
        self.assertEqual("third", observed.prefix_state)
        self.assertIsNone(observed.measurement_record)
        self.assertIsNone(observed.measurement_bytes)

    def test_fresh_publication_conflicting_measurement_is_third(self) -> None:
        transition = self._fresh_transition()
        conflicting = deepcopy(transition.measurement_record)
        conflicting["measured_at"] = "2026-10-13T02:00:01Z"
        conflicting["measurement_digest"] = storage_measurement_digest(conflicting)
        conflicting_bytes = self._write_measurement(transition, conflicting)

        for ledger in (
            transition.clean_ledger_record,
            transition.publishing_ledger_record,
        ):
            with self.subTest(accounting_state=ledger["accounting_state"]):
                self._write_ledger(ledger)
                observed = (
                    observe_fresh_reservation_pair_publication_under_state_lock(
                        self.runtime_root,
                        transition,
                    )
                )
                self.assertEqual("present", observed.measurement_observation_state)
                self.assertEqual(conflicting, observed.measurement_record)
                self.assertEqual(conflicting_bytes, observed.measurement_bytes)
                self.assertEqual("third", observed.prefix_state)

    def test_fresh_publication_unknown_measurement_is_unknown(self) -> None:
        transition = self._fresh_transition()
        self._write_ledger(transition.clean_ledger_record)
        measurement_path = self.runtime_root / transition.measurement_locator
        measurement_path.parent.mkdir(parents=True, exist_ok=True)
        measurement_path.write_bytes(b"{}")

        durable_unknown = (
            observe_fresh_reservation_pair_publication_under_state_lock(
                self.runtime_root,
                transition,
            )
        )
        self.assertEqual("unknown", durable_unknown.measurement_observation_state)
        self.assertEqual("unknown", durable_unknown.prefix_state)
        self.assertIsNone(durable_unknown.measurement_record)
        self.assertIsNone(durable_unknown.measurement_bytes)

        measurement_path.unlink()
        calls: list[Path] = []

        def unknown_observer(path: Path, _validator):
            calls.append(path)
            return "unknown", None, None

        observed = observe_fresh_reservation_pair_publication_under_state_lock(
            self.runtime_root,
            transition,
            observe_optional_canonical_record_with_bytes=unknown_observer,
        )

        self.assertEqual(
            [measurement_path],
            calls,
        )
        self.assertEqual("unknown", observed.measurement_observation_state)
        self.assertEqual("unknown", observed.prefix_state)
        self.assertIsNone(observed.measurement_record)
        self.assertIsNone(observed.measurement_bytes)

    def test_fresh_publication_third_ledger_skips_measurement_resolution_and_read(
        self,
    ) -> None:
        transition = self._fresh_transition()
        third = deepcopy(transition.clean_ledger_record)
        third["updated_at"] = "2026-10-13T02:02:00Z"
        third["ledger_digest"] = reservation_ledger_digest(third)
        third_bytes = self._write_ledger(third)
        resolved: list[str] = []

        def resolver(root: Path, locator: str) -> Path:
            resolved.append(locator)
            return root / locator

        def forbidden_observer(*_args, **_kwargs):
            raise AssertionError("third ledger must not read measurement")

        observed = observe_fresh_reservation_pair_publication_under_state_lock(
            self.runtime_root,
            transition,
            resolve_runtime_locator=resolver,
            observe_optional_canonical_record_with_bytes=forbidden_observer,
        )

        self.assertEqual([RESERVATION_LEDGER_LOCATOR], resolved)
        self.assertEqual("third", observed.ledger_state)
        self.assertEqual("third", observed.prefix_state)
        self.assertEqual(third, observed.ledger_record)
        self.assertEqual(third_bytes, observed.ledger_bytes)
        self.assertIsNone(observed.measurement_observation_state)
        self.assertIsNone(observed.measurement_record)
        self.assertIsNone(observed.measurement_bytes)

    def test_fresh_publication_mandatory_ledger_missing_or_invalid_fails_closed(
        self,
    ) -> None:
        transition = self._fresh_transition()
        with self.assertRaises(ContinuationCasConflict):
            observe_fresh_reservation_pair_publication_under_state_lock(
                self.runtime_root,
                transition,
            )

        (self.runtime_root / RESERVATION_LEDGER_LOCATOR).write_bytes(b"{}")
        with self.assertRaises(
            (ContinuationCanonicalJsonError, ContinuationCasConflict)
        ):
            observe_fresh_reservation_pair_publication_under_state_lock(
                self.runtime_root,
                transition,
            )

    def test_fresh_publication_rejects_transition_drift_before_any_path_read(
        self,
    ) -> None:
        transition = self._fresh_transition()
        nested_drift = deepcopy(transition)
        nested_drift.measurement_record["measured_at"] = "2026-10-13T02:03:00Z"
        forged_authority = deepcopy(transition)
        object.__setattr__(
            forged_authority,
            "capacity_cas_authority_granted",
            True,
        )
        cases = (
            replace(transition, clean_ledger_bytes=b"{}"),
            replace(
                transition,
                measurement_locator="storage-measurements/other.json",
            ),
            replace(
                transition,
                required_capacity_delta_bytes=(
                    transition.required_capacity_delta_bytes + 1
                ),
            ),
            nested_drift,
            forged_authority,
        )

        for case in cases:
            with self.subTest(case=case):
                resolved: list[str] = []
                with self.assertRaises(ContinuationCanonicalJsonError):
                    observe_fresh_reservation_pair_publication_under_state_lock(
                        self.runtime_root,
                        case,
                        resolve_runtime_locator=lambda root, locator: (
                            resolved.append(locator) or root / locator
                        ),
                    )
                self.assertEqual([], resolved)

    def test_fresh_publication_reads_ledger_and_measurement_once_with_exact_bytes(
        self,
    ) -> None:
        transition = self._fresh_transition()
        ledger_calls: list[Path] = []
        measurement_calls: list[Path] = []

        def reader(path: Path):
            ledger_calls.append(path)
            return (
                deepcopy(transition.clean_ledger_record),
                transition.clean_ledger_bytes,
            )

        def observer(path: Path, validator):
            measurement_calls.append(path)
            return (
                "present",
                validator(deepcopy(transition.measurement_record)),
                transition.measurement_bytes,
            )

        observed = observe_fresh_reservation_pair_publication_under_state_lock(
            self.runtime_root,
            transition,
            resolve_runtime_locator=lambda root, locator: root / locator,
            read_canonical_record=reader,
            observe_optional_canonical_record_with_bytes=observer,
        )

        self.assertEqual(
            [self.runtime_root / RESERVATION_LEDGER_LOCATOR],
            ledger_calls,
        )
        self.assertEqual(
            [self.runtime_root / transition.measurement_locator],
            measurement_calls,
        )
        self.assertEqual("measurement_published", observed.prefix_state)
        self.assertEqual(transition.clean_ledger_bytes, observed.ledger_bytes)
        self.assertEqual(transition.measurement_bytes, observed.measurement_bytes)

    def test_update_expected_present_returns_exact_frozen_snapshot(self) -> None:
        ledger_bytes = self._write_ledger(self.publishing)
        reservation_bytes = self._write_reservation(self.expected)

        observed = observe_publishing_reservation_pair_under_state_lock(
            self.runtime_root
        )

        self.assertIsInstance(observed, PublishingReservationPairObservation)
        self.assertEqual(RESERVATION_LEDGER_LOCATOR, observed.ledger_locator)
        self.assertEqual(self.publishing, observed.ledger_record)
        self.assertEqual(ledger_bytes, observed.ledger_bytes)
        self.assertEqual(
            "reservations/reservation-1.json",
            observed.reservation_locator,
        )
        self.assertEqual("present", observed.reservation_observation_state)
        self.assertEqual(self.expected, observed.reservation_record)
        self.assertIsNotNone(observed.classification)
        assert observed.classification is not None
        self.assertEqual("expected", observed.classification.prefix_state)
        self.assertFalse(observed.namespace_completeness_proven)
        self.assertFalse(observed.fresh_capacity_admission_granted)
        self.assertEqual(0, observed.business_write_count)
        self.assertFalse(observed.write_authority_granted)
        self.assertNotIn(
            "write_authority_granted",
            signature(PublishingReservationPairObservation).parameters,
        )
        with self.assertRaises(FrozenInstanceError):
            observed.write_authority_granted = True  # type: ignore[misc]
        self.assertEqual(
            ledger_bytes,
            (self.runtime_root / RESERVATION_LEDGER_LOCATOR).read_bytes(),
        )
        self.assertEqual(
            reservation_bytes,
            (
                self.runtime_root
                / "reservations"
                / "reservation-1.json"
            ).read_bytes(),
        )

    def test_update_desired_present_classifies_desired(self) -> None:
        self._write_ledger(self.publishing)
        self._write_reservation(self.desired)

        observed = observe_publishing_reservation_pair_under_state_lock(
            self.runtime_root
        )

        self.assertEqual(self.desired, observed.reservation_record)
        self.assertIsNotNone(observed.classification)
        assert observed.classification is not None
        self.assertEqual("desired", observed.classification.prefix_state)

    def test_create_absence_is_preserved_and_classified_expected(self) -> None:
        desired = self._new_reservation("reservation-2")
        publishing = build_reservation_pair_publishing_transition(
            self.clean_ledger,
            None,
            desired,
            updated_at="2026-10-12T13:11:00Z",
        )
        self._write_ledger(publishing)

        observed = observe_publishing_reservation_pair_under_state_lock(
            self.runtime_root
        )

        self.assertEqual("verified_absent", observed.reservation_observation_state)
        self.assertIsNone(observed.reservation_record)
        self.assertIsNotNone(observed.classification)
        assert observed.classification is not None
        self.assertEqual("absent", observed.classification.observed_state)
        self.assertEqual("expected", observed.classification.prefix_state)
        self.assertEqual(
            "reservations/reservation-2.json",
            observed.reservation_locator,
        )

    def test_update_absence_is_preserved_and_classified_third(self) -> None:
        self._write_ledger(self.publishing)

        observed = observe_publishing_reservation_pair_under_state_lock(
            self.runtime_root
        )

        self.assertEqual("verified_absent", observed.reservation_observation_state)
        self.assertIsNotNone(observed.classification)
        assert observed.classification is not None
        self.assertEqual("third", observed.classification.prefix_state)

    def test_malformed_reservation_is_unknown_not_absent(self) -> None:
        self._write_ledger(self.publishing)
        path = self.runtime_root / "reservations" / "reservation-1.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"{}")

        observed = observe_publishing_reservation_pair_under_state_lock(
            self.runtime_root
        )

        self.assertEqual("unknown", observed.reservation_observation_state)
        self.assertIsNone(observed.reservation_record)
        self.assertIsNone(observed.classification)

    def test_unknown_observation_does_not_call_classifier(self) -> None:
        self._write_ledger(self.publishing)
        classifier_called = False

        def classifier(*_args):
            nonlocal classifier_called
            classifier_called = True
            raise AssertionError("unknown reservation must not be classified")

        observed = observe_publishing_reservation_pair_under_state_lock(
            self.runtime_root,
            observe_optional_canonical_record=lambda _path, _validator: (
                "unknown",
                None,
            ),
            classify_prefix=classifier,
        )

        self.assertFalse(classifier_called)
        self.assertEqual("unknown", observed.reservation_observation_state)
        self.assertIsNone(observed.classification)

    def test_dynamic_seams_preserve_ledger_then_reservation_read_order(self) -> None:
        ledger_bytes = canonical_json_bytes(self.publishing)
        events: list[tuple[str, object]] = []

        def resolver(root: Path, locator: str) -> Path:
            events.append(("resolve", locator))
            return root / locator

        def reader(path: Path):
            events.append(("read", path.name))
            return deepcopy(self.publishing), ledger_bytes

        def observer(path: Path, validator):
            events.append(("observe", path.as_posix()))
            return "present", validator(deepcopy(self.expected))

        def classifier(ledger, reservation):
            events.append(("classify", reservation["reservation_id"]))
            return classify_reservation_pair_prefix(ledger, reservation)

        observed = observe_publishing_reservation_pair_under_state_lock(
            self.runtime_root,
            resolve_runtime_locator=resolver,
            read_canonical_record=reader,
            observe_optional_canonical_record=observer,
            classify_prefix=classifier,
        )

        self.assertEqual("expected", observed.classification.prefix_state)  # type: ignore[union-attr]
        self.assertEqual(
            [
                ("resolve", "reservation-ledger.json"),
                ("read", "reservation-ledger.json"),
                ("resolve", "reservations/reservation-1.json"),
                (
                    "observe",
                    (self.runtime_root / "reservations/reservation-1.json").as_posix(),
                ),
                ("classify", "reservation-1"),
            ],
            events,
        )

    def test_missing_or_nonpublishing_ledger_fails_closed(self) -> None:
        with self.assertRaises(ContinuationCasConflict):
            observe_publishing_reservation_pair_under_state_lock(
                self.runtime_root
            )

        self._write_ledger(self.clean_ledger)
        with self.assertRaises(ContinuationCanonicalJsonError):
            observe_publishing_reservation_pair_under_state_lock(
                self.runtime_root
            )

    def test_reader_must_return_exact_bytes_for_validated_ledger(self) -> None:
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "exact durable bytes",
        ):
            observe_publishing_reservation_pair_under_state_lock(
                self.runtime_root,
                resolve_runtime_locator=lambda root, locator: root / locator,
                read_canonical_record=lambda _path: (
                    deepcopy(self.publishing),
                    b"{}",
                ),
            )

        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "exact bytes",
        ):
            observe_publishing_reservation_pair_under_state_lock(
                self.runtime_root,
                resolve_runtime_locator=lambda root, locator: root / locator,
                read_canonical_record=lambda _path: (
                    deepcopy(self.publishing),
                    bytearray(canonical_json_bytes(self.publishing)),
                ),  # type: ignore[arg-type]
            )

    def test_optional_observer_shape_and_classifier_result_are_strict(self) -> None:
        self._write_ledger(self.publishing)
        invalid_observations = (
            ("invented", None),
            ("present", None),
            ("verified_absent", self.expected),
            "not-a-tuple",
        )
        for value in invalid_observations:
            with self.subTest(value=value):
                with self.assertRaises(ContinuationCanonicalJsonError):
                    observe_publishing_reservation_pair_under_state_lock(
                        self.runtime_root,
                        observe_optional_canonical_record=(
                            lambda _path, _validator, value=value: value
                        ),  # type: ignore[arg-type]
                    )

        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "classifier returned",
        ):
            observe_publishing_reservation_pair_under_state_lock(
                self.runtime_root,
                observe_optional_canonical_record=lambda _path, validator: (
                    "present",
                    validator(deepcopy(self.expected)),
                ),
                classify_prefix=lambda _ledger, _record: object(),  # type: ignore[arg-type]
            )

        valid = classify_reservation_pair_prefix(
            self.publishing,
            self.expected,
        )
        forged = replace(valid, observed_reservation_digest="f" * 64)
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "classification conflicts",
        ):
            observe_publishing_reservation_pair_under_state_lock(
                self.runtime_root,
                observe_optional_canonical_record=lambda _path, validator: (
                    "present",
                    validator(deepcopy(self.expected)),
                ),
                classify_prefix=lambda _ledger, _record: forged,
            )

    def test_reservation_locator_rejects_unsafe_identity(self) -> None:
        for value in ("../reservation", "bad identity", "", None):
            with self.subTest(value=value):
                with self.assertRaises(ContinuationCanonicalJsonError):
                    reservation_record_locator(value)

    def test_desired_prefix_is_read_only_replay_with_frozen_zero_authority(self) -> None:
        ledger_bytes = self._write_ledger(self.publishing)
        reservation_bytes = self._write_reservation(self.desired)
        writer_calls: list[str] = []

        def forbidden_create(_path: Path, _content: bytes) -> str:
            writer_calls.append("create")
            raise AssertionError("desired replay must not create")

        def forbidden_cas(*_args, **_kwargs) -> str:
            writer_calls.append("cas")
            raise AssertionError("desired replay must not CAS")

        persisted = persist_desired_reservation_under_state_lock(
            self.runtime_root,
            create_reservation_if_absent=forbidden_create,
            cas_replace_reservation=forbidden_cas,
        )

        self.assertIsInstance(persisted, DesiredReservationPersistence)
        self.assertEqual("replayed", persisted.persistence_outcome)
        self.assertEqual(self.desired, persisted.reservation_record)
        self.assertEqual(reservation_bytes, persisted.reservation_bytes)
        self.assertEqual("desired", persisted.classification.prefix_state)
        self.assertEqual([], writer_calls)
        self.assertEqual(
            ledger_bytes,
            (self.runtime_root / RESERVATION_LEDGER_LOCATOR).read_bytes(),
        )
        self.assertEqual(
            reservation_bytes,
            (
                self.runtime_root
                / "reservations"
                / "reservation-1.json"
            ).read_bytes(),
        )
        self.assertFalse(persisted.namespace_completeness_proven)
        self.assertFalse(persisted.fresh_capacity_admission_granted)
        self.assertEqual(0, persisted.business_write_count)
        self.assertFalse(persisted.write_authority_granted)
        self.assertNotIn(
            "write_authority_granted",
            signature(DesiredReservationPersistence).parameters,
        )
        with self.assertRaises(FrozenInstanceError):
            persisted.write_authority_granted = True  # type: ignore[misc]

    def test_expected_update_uses_reread_exact_bytes_then_reopens_desired(self) -> None:
        ledger_bytes = self._write_ledger(self.publishing)
        current_expected = deepcopy(self.expected)
        current_expected["updated_at"] = "2026-10-12T13:09:59Z"
        self._rehash_reservation(current_expected)
        self.assertEqual(
            self.expected["reservation_digest"],
            current_expected["reservation_digest"],
        )
        current_bytes = self._write_reservation(current_expected)
        desired_bytes = canonical_json_bytes(self.desired)
        cas_calls: list[tuple[Path, bytes, bytes]] = []

        def exact_cas(
            path: Path,
            *,
            expected_bytes: bytes,
            replacement_bytes: bytes,
        ) -> str:
            cas_calls.append((path, expected_bytes, replacement_bytes))
            return _cas_replace_canonical_bytes(
                path,
                expected_bytes=expected_bytes,
                replacement_bytes=replacement_bytes,
            )

        persisted = persist_desired_reservation_under_state_lock(
            self.runtime_root,
            cas_replace_reservation=exact_cas,
        )

        self.assertEqual("updated", persisted.persistence_outcome)
        self.assertEqual(self.desired, persisted.reservation_record)
        self.assertEqual(desired_bytes, persisted.reservation_bytes)
        self.assertEqual(1, len(cas_calls))
        self.assertEqual(current_bytes, cas_calls[0][1])
        self.assertEqual(desired_bytes, cas_calls[0][2])
        self.assertEqual(
            desired_bytes,
            (
                self.runtime_root
                / "reservations"
                / "reservation-1.json"
            ).read_bytes(),
        )
        self.assertEqual(
            ledger_bytes,
            (self.runtime_root / RESERVATION_LEDGER_LOCATOR).read_bytes(),
        )

    def test_verified_absent_create_uses_exact_create_and_mandatory_reopen(self) -> None:
        desired = self._new_reservation("reservation-2")
        publishing = build_reservation_pair_publishing_transition(
            self.clean_ledger,
            None,
            desired,
            updated_at="2026-10-12T13:11:00Z",
        )
        ledger_bytes = self._write_ledger(publishing)
        desired_bytes = canonical_json_bytes(desired)
        create_calls: list[tuple[Path, bytes]] = []

        def exact_create(path: Path, content: bytes) -> str:
            create_calls.append((path, content))
            return publish_immutable_bytes(path, content)

        def forbidden_cas(*_args, **_kwargs) -> str:
            raise AssertionError("create prefix must not use update CAS")

        persisted = persist_desired_reservation_under_state_lock(
            self.runtime_root,
            create_reservation_if_absent=exact_create,
            cas_replace_reservation=forbidden_cas,
        )

        self.assertEqual("created", persisted.persistence_outcome)
        self.assertEqual(desired, persisted.reservation_record)
        self.assertEqual(desired_bytes, persisted.reservation_bytes)
        self.assertEqual(1, len(create_calls))
        self.assertEqual(
            self.runtime_root / "reservations" / "reservation-2.json",
            create_calls[0][0],
        )
        self.assertEqual(desired_bytes, create_calls[0][1])
        self.assertEqual(
            desired_bytes,
            (self.runtime_root / "reservations" / "reservation-2.json").read_bytes(),
        )
        self.assertEqual(
            ledger_bytes,
            (self.runtime_root / RESERVATION_LEDGER_LOCATOR).read_bytes(),
        )

    def test_third_and_unknown_prefixes_are_zero_write(self) -> None:
        self._write_ledger(self.publishing)
        write_calls: list[str] = []

        def forbidden_create(_path: Path, _content: bytes) -> str:
            write_calls.append("create")
            raise AssertionError("invalid prefix must not create")

        def forbidden_cas(*_args, **_kwargs) -> str:
            write_calls.append("cas")
            raise AssertionError("invalid prefix must not CAS")

        third = deepcopy(self.desired)
        third["revision"] += 1
        third["updated_at"] = "2026-10-12T13:12:00Z"
        self._rehash_reservation(third)
        self._write_reservation(third)
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "third reservation prefix",
        ):
            persist_desired_reservation_under_state_lock(
                self.runtime_root,
                create_reservation_if_absent=forbidden_create,
                cas_replace_reservation=forbidden_cas,
            )

        path = self.runtime_root / "reservations" / "reservation-1.json"
        path.write_bytes(b"{}")
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "unknown reservation prefix",
        ):
            persist_desired_reservation_under_state_lock(
                self.runtime_root,
                create_reservation_if_absent=forbidden_create,
                cas_replace_reservation=forbidden_cas,
            )
        self.assertEqual([], write_calls)

    def test_update_reread_third_state_rejects_before_cas(self) -> None:
        ledger_bytes = canonical_json_bytes(self.publishing)
        third = deepcopy(self.desired)
        third["revision"] += 1
        third["updated_at"] = "2026-10-12T13:12:00Z"
        self._rehash_reservation(third)
        third_bytes = canonical_json_bytes(third)
        cas_called = False

        def reader(path: Path):
            if path.name == RESERVATION_LEDGER_LOCATOR:
                return deepcopy(self.publishing), ledger_bytes
            return deepcopy(third), third_bytes

        def observer(_path: Path, validator):
            return "present", validator(deepcopy(self.expected))

        def forbidden_cas(*_args, **_kwargs) -> str:
            nonlocal cas_called
            cas_called = True
            raise AssertionError("third reread must not CAS")

        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "reread found a third prefix",
        ):
            persist_desired_reservation_under_state_lock(
                self.runtime_root,
                resolve_runtime_locator=lambda root, locator: root / locator,
                read_canonical_record=reader,
                observe_optional_canonical_record=observer,
                cas_replace_reservation=forbidden_cas,
            )
        self.assertFalse(cas_called)

    def test_response_loss_retry_observes_desired_without_second_write(self) -> None:
        self._write_ledger(self.publishing)
        self._write_reservation(self.expected)

        def lose_update_response(
            path: Path,
            *,
            expected_bytes: bytes,
            replacement_bytes: bytes,
        ) -> str:
            _cas_replace_canonical_bytes(
                path,
                expected_bytes=expected_bytes,
                replacement_bytes=replacement_bytes,
            )
            raise OSError("simulated reservation update response loss")

        with self.assertRaisesRegex(OSError, "response loss"):
            persist_desired_reservation_under_state_lock(
                self.runtime_root,
                cas_replace_reservation=lose_update_response,
            )

        def forbidden_writer(*_args, **_kwargs) -> str:
            raise AssertionError("retry after durable desired must be read-only")

        replay = persist_desired_reservation_under_state_lock(
            self.runtime_root,
            create_reservation_if_absent=forbidden_writer,
            cas_replace_reservation=forbidden_writer,
        )
        self.assertEqual("replayed", replay.persistence_outcome)
        self.assertEqual(self.desired, replay.reservation_record)

    def test_writer_claim_without_exact_desired_reopen_fails_closed(self) -> None:
        self._write_ledger(self.publishing)
        self._write_reservation(self.expected)

        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "did not reopen exact desired bytes",
        ):
            persist_desired_reservation_under_state_lock(
                self.runtime_root,
                cas_replace_reservation=lambda *_args, **_kwargs: "updated",
            )

    def test_final_ledger_completion_updates_exact_clean_successor(self) -> None:
        persistence = self._persist_update()
        updated_at = "2026-10-12T13:20:00Z"
        expected_clean = complete_reservation_pair_transition(
            self.publishing,
            self.desired,
            updated_at=updated_at,
        )
        expected_clean_bytes = canonical_json_bytes(expected_clean)
        cas_calls: list[tuple[Path, bytes, bytes]] = []

        def exact_ledger_cas(
            path: Path,
            *,
            expected_bytes: bytes,
            replacement_bytes: bytes,
        ) -> str:
            cas_calls.append((path, expected_bytes, replacement_bytes))
            return _cas_replace_canonical_bytes(
                path,
                expected_bytes=expected_bytes,
                replacement_bytes=replacement_bytes,
            )

        completed = complete_reservation_pair_ledger_under_state_lock(
            self.runtime_root,
            persistence,
            updated_at=updated_at,
            cas_replace_ledger=exact_ledger_cas,
        )

        self.assertIsInstance(completed, CleanReservationLedgerCompletion)
        self.assertEqual("updated", completed.completion_outcome)
        self.assertEqual(expected_clean, completed.ledger_record)
        self.assertEqual(expected_clean_bytes, completed.ledger_bytes)
        self.assertEqual("clean", completed.ledger_record["accounting_state"])
        self.assertIsNone(completed.ledger_record["pending_transition"])
        self.assertEqual(
            self.publishing["ledger_revision"] + 1,
            completed.ledger_record["ledger_revision"],
        )
        self.assertEqual(1536, completed.ledger_record["held_total_bytes"])
        self.assertEqual(
            self._ledger_entry(self.desired),
            completed.ledger_record["entries"][0],
        )
        self.assertEqual(self.desired, completed.reservation_record)
        self.assertEqual(persistence.reservation_bytes, completed.reservation_bytes)
        self.assertEqual(1, len(cas_calls))
        self.assertEqual(persistence.ledger_bytes, cas_calls[0][1])
        self.assertEqual(expected_clean_bytes, cas_calls[0][2])
        self.assertFalse(completed.namespace_completeness_proven)
        self.assertFalse(completed.fresh_capacity_admission_granted)
        self.assertEqual(0, completed.business_write_count)
        self.assertFalse(completed.write_authority_granted)
        self.assertNotIn(
            "write_authority_granted",
            signature(CleanReservationLedgerCompletion).parameters,
        )
        with self.assertRaises(FrozenInstanceError):
            completed.write_authority_granted = True  # type: ignore[misc]

    def test_final_ledger_completion_appends_create_and_full_charge(self) -> None:
        desired = self._new_reservation("reservation-2")
        publishing = build_reservation_pair_publishing_transition(
            self.clean_ledger,
            None,
            desired,
            updated_at="2026-10-12T13:11:00Z",
        )
        self._write_ledger(publishing)
        persistence = persist_desired_reservation_under_state_lock(
            self.runtime_root
        )

        completed = complete_reservation_pair_ledger_under_state_lock(
            self.runtime_root,
            persistence,
            updated_at="2026-10-12T13:20:00Z",
        )

        self.assertEqual(
            ["reservation-1", "reservation-2"],
            [entry["reservation_id"] for entry in completed.ledger_record["entries"]],
        )
        self.assertEqual(
            self.clean_ledger["held_total_bytes"] + 256 + 64,
            completed.ledger_record["held_total_bytes"],
        )
        self.assertEqual(
            self._ledger_entry(desired),
            completed.ledger_record["entries"][1],
        )

    def test_final_ledger_response_loss_retry_is_read_only(self) -> None:
        persistence = self._persist_update()
        updated_at = "2026-10-12T13:20:00Z"

        def lose_clean_response(
            path: Path,
            *,
            expected_bytes: bytes,
            replacement_bytes: bytes,
        ) -> str:
            _cas_replace_canonical_bytes(
                path,
                expected_bytes=expected_bytes,
                replacement_bytes=replacement_bytes,
            )
            raise OSError("simulated clean ledger response loss")

        with self.assertRaisesRegex(OSError, "response loss"):
            complete_reservation_pair_ledger_under_state_lock(
                self.runtime_root,
                persistence,
                updated_at=updated_at,
                cas_replace_ledger=lose_clean_response,
            )

        cas_called = False

        def forbidden_cas(*_args, **_kwargs) -> str:
            nonlocal cas_called
            cas_called = True
            raise AssertionError("exact clean retry must be read-only")

        replay = complete_reservation_pair_ledger_under_state_lock(
            self.runtime_root,
            persistence,
            updated_at=updated_at,
            cas_replace_ledger=forbidden_cas,
        )
        self.assertFalse(cas_called)
        self.assertEqual("replayed", replay.completion_outcome)
        self.assertEqual("clean", replay.ledger_record["accounting_state"])

    def test_clean_replay_requires_same_completion_timestamp(self) -> None:
        persistence = self._persist_update()
        complete_reservation_pair_ledger_under_state_lock(
            self.runtime_root,
            persistence,
            updated_at="2026-10-12T13:20:00Z",
        )
        cas_called = False

        def forbidden_cas(*_args, **_kwargs) -> str:
            nonlocal cas_called
            cas_called = True
            raise AssertionError("mismatched replay must fail before CAS")

        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "neither exact publishing nor clean bytes",
        ):
            complete_reservation_pair_ledger_under_state_lock(
                self.runtime_root,
                persistence,
                updated_at="2026-10-12T13:20:01Z",
                cas_replace_ledger=forbidden_cas,
            )
        self.assertFalse(cas_called)

    def test_final_completion_requires_exact_durable_desired_reservation(self) -> None:
        persistence = self._persist_update()
        self._write_reservation(self.expected)
        cas_called = False

        def forbidden_cas(*_args, **_kwargs) -> str:
            nonlocal cas_called
            cas_called = True
            raise AssertionError("non-desired reservation must fail before ledger CAS")

        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "exact durable desired reservation",
        ):
            complete_reservation_pair_ledger_under_state_lock(
                self.runtime_root,
                persistence,
                updated_at="2026-10-12T13:20:00Z",
                cas_replace_ledger=forbidden_cas,
            )
        self.assertFalse(cas_called)

    def test_final_completion_rejects_forged_persistence_and_builder(self) -> None:
        persistence = self._persist_update()
        forged_persistence = replace(persistence, ledger_bytes=b"{}")
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "exact publishing ledger",
        ):
            complete_reservation_pair_ledger_under_state_lock(
                self.runtime_root,
                forged_persistence,
                updated_at="2026-10-12T13:20:00Z",
            )

        cas_called = False

        def forged_builder(ledger, reservation, *, updated_at):
            forged = complete_reservation_pair_transition(
                ledger,
                reservation,
                updated_at=updated_at,
            )
            forged["updated_at"] = "2026-10-12T13:20:01Z"
            forged["ledger_digest"] = reservation_ledger_digest(forged)
            return forged

        def forbidden_cas(*_args, **_kwargs) -> str:
            nonlocal cas_called
            cas_called = True
            raise AssertionError("forged clean builder must fail before CAS")

        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "noncanonical successor",
        ):
            complete_reservation_pair_ledger_under_state_lock(
                self.runtime_root,
                persistence,
                updated_at="2026-10-12T13:20:00Z",
                complete_transition=forged_builder,
                cas_replace_ledger=forbidden_cas,
            )
        self.assertFalse(cas_called)

    def test_final_completion_writer_claim_without_clean_reopen_fails(self) -> None:
        persistence = self._persist_update()
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "did not reopen exact clean accounting",
        ):
            complete_reservation_pair_ledger_under_state_lock(
                self.runtime_root,
                persistence,
                updated_at="2026-10-12T13:20:00Z",
                cas_replace_ledger=lambda *_args, **_kwargs: "updated",
            )

    def test_final_completion_third_clean_ledger_is_zero_write(self) -> None:
        persistence = self._persist_update()
        third_clean = complete_reservation_pair_transition(
            self.publishing,
            self.desired,
            updated_at="2026-10-12T13:20:01Z",
        )
        self._write_ledger(third_clean)
        cas_called = False

        def forbidden_cas(*_args, **_kwargs) -> str:
            nonlocal cas_called
            cas_called = True
            raise AssertionError("third clean ledger must fail before CAS")

        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "neither exact publishing nor clean bytes",
        ):
            complete_reservation_pair_ledger_under_state_lock(
                self.runtime_root,
                persistence,
                updated_at="2026-10-12T13:20:00Z",
                cas_replace_ledger=forbidden_cas,
            )
        self.assertFalse(cas_called)

    def test_module_remains_bounded_and_does_not_import_facades(self) -> None:
        path = (
            ROOT
            / "ai_context_framework"
            / "continuation_reservation_storage.py"
        )
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        imported = {
            node.module
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module is not None
        }
        self.assertNotIn("ai_context_framework.continuation_transaction", imported)
        self.assertFalse(
            any(module.startswith("ai_context_framework.commands") for module in imported)
        )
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
                    "open",
                    "replace",
                    "rglob",
                    "scandir",
                    "unlink",
                    "write_bytes",
                    "write_text",
                }
            )
        )


if __name__ == "__main__":
    unittest.main()
