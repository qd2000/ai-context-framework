from __future__ import annotations

import ast
from copy import deepcopy
from dataclasses import FrozenInstanceError, replace
from inspect import signature
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from ai_context_framework import continuation_reservation_enumeration as enumeration
from ai_context_framework.continuation_reservation import (
    FreshReservationPairPublishingTransition,
    RESERVATION_LEDGER_ENTRY_FIELDS,
    build_fresh_reservation_pair_publishing_transition,
    build_storage_measurement_publication_candidate,
    gc_manifest_digest,
    reservation_digest,
    reservation_ledger_digest,
)
from ai_context_framework.continuation_reservation_storage import (
    RESERVATION_LEDGER_LOCATOR,
    FreshReservationPairPublicationObservation,
    observe_fresh_reservation_pair_publication_under_state_lock,
)
from ai_context_framework.continuation_transaction_contracts import (
    ContinuationCanonicalJsonError,
    ContinuationCasConflict,
    ContinuationLookupIncomplete,
    canonical_json_bytes,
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
TASK_INSTANCE_ID = "task-instance-1"
TIMESTAMP = "2026-10-12T14:30:00Z"


class _FakeDirEntry:
    def __init__(self, name: object, *, regular_file: bool = True) -> None:
        self.name = name
        self._regular_file = regular_file

    def is_file(self, *, follow_symlinks: bool = True) -> bool:
        del follow_symlinks
        return self._regular_file


class _FakeScandir:
    def __init__(self, entries: list[_FakeDirEntry]) -> None:
        self._entries = entries

    def __enter__(self):
        return iter(self._entries)

    def __exit__(self, exc_type, exc_value, traceback) -> bool:
        del exc_type, exc_value, traceback
        return False


class ContinuationReservationEnumerationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        vectors = json.loads(FINAL_P1.read_text(encoding="utf-8"))
        cls.base_reservation = vectors["storage"]["reservations"]["reservation-1"]

    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)

    def tearDown(self) -> None:
        self.tempdir.cleanup()

    @staticmethod
    def _rehash(record: dict[str, object]) -> None:
        if record["gc_state"] == "none":
            record["gc_manifest_digest"] = None
        else:
            record["gc_manifest_digest"] = gc_manifest_digest(record)
        record["reservation_digest"] = reservation_digest(record)

    def reservation(
        self,
        reservation_id: str,
        *,
        state: str = "held",
        task_instance_id: str = TASK_INSTANCE_ID,
        ordinal: int = 1,
    ) -> dict[str, object]:
        record = deepcopy(self.base_reservation)
        record.update(
            {
                "reservation_id": reservation_id,
                "task_instance_id": task_instance_id,
                "client_request_id": f"request-{reservation_id}",
                "operation_id": f"operation-{reservation_id}",
                "lease_id": f"lease-{reservation_id}",
                "generation": ordinal,
                "revision": ordinal + 1,
                "state": state,
                "reserved_bytes": 1024 + ordinal,
                "resolution_extra_bytes": ordinal,
                "created_at": TIMESTAMP,
                "updated_at": TIMESTAMP,
                "gc_state": "none",
                "gc_manifest": [],
                "gc_manifest_digest": None,
            }
        )
        if state == "held":
            record["operation_id"] = None
        elif state == "reclaimable":
            record["gc_state"] = "deleting"
            record["gc_manifest"] = [
                f"transactions/{reservation_id}/before.bin"
            ]
        elif state == "released":
            record["gc_state"] = "complete"
            record["gc_manifest"] = []
        self._rehash(record)
        return record

    def write_reservation(
        self,
        record: dict[str, object],
        *,
        filename_id: str | None = None,
    ) -> tuple[Path, bytes]:
        directory = self.root / enumeration.RESERVATION_NAMESPACE_LOCATOR
        directory.mkdir(exist_ok=True)
        reservation_id = filename_id or str(record["reservation_id"])
        path = directory / f"{reservation_id}.json"
        content = canonical_json_bytes(record)
        path.write_bytes(content)
        return path, content

    def enumerate(self, **kwargs) -> enumeration.ReservationNamespaceInventory:
        return enumeration.enumerate_reservations_under_state_lock(
            self.root,
            expected_task_instance_id=TASK_INSTANCE_ID,
            **kwargs,
        )

    @staticmethod
    def ledger_entry(record: dict[str, object]) -> dict[str, object]:
        return {
            field: record[
                "revision" if field == "reservation_revision" else field
            ]
            for field in RESERVATION_LEDGER_ENTRY_FIELDS
        }

    def clean_ledger(
        self,
        records: dict[str, dict[str, object]],
        *,
        ledger_ids: tuple[str, ...] | None = None,
        accounting_state: str = "clean",
    ) -> dict[str, object]:
        selected_ids = (
            tuple(
                reservation_id
                for reservation_id, record in records.items()
                if record["state"] != "released"
            )
            if ledger_ids is None
            else ledger_ids
        )
        entries = [self.ledger_entry(records[reservation_id]) for reservation_id in selected_ids]
        ledger: dict[str, object] = {
            "schema_version": "acf.continuation.reservation-ledger.v1",
            "task_instance_id": TASK_INSTANCE_ID,
            "ledger_revision": 9,
            "measured_free_bytes": 2**30,
            "measurement_digest": "a" * 64,
            "held_total_bytes": sum(
                int(entry["reserved_bytes"])
                + int(entry["resolution_extra_bytes"])
                for entry in entries
            ),
            "entries": entries,
            "ledger_digest": "0" * 64,
            "updated_at": TIMESTAMP,
            "accounting_state": accounting_state,
            "pending_transition": None,
            "measurement_locator": "storage-measurements/measurement-1.json",
        }
        ledger["ledger_digest"] = reservation_ledger_digest(ledger)
        return ledger

    def fresh_transition(
        self,
        records: dict[str, dict[str, object]],
        desired: dict[str, object],
        *,
        expected: dict[str, object] | None = None,
        measurement_id: str = "measurement-fresh-capacity",
    ) -> FreshReservationPairPublishingTransition:
        ledger = self.clean_ledger(records)
        desired_charge = int(desired["reserved_bytes"]) + int(
            desired["resolution_extra_bytes"]
        )
        expected_charge = (
            0
            if expected is None
            else int(expected["reserved_bytes"])
            + int(expected["resolution_extra_bytes"])
        )
        required_delta = (
            desired_charge
            if expected is None
            else max(0, desired_charge - expected_charge)
        )
        caller_available = int(ledger["held_total_bytes"]) + required_delta + 4096
        candidate = build_storage_measurement_publication_candidate(
            task_instance_id=TASK_INSTANCE_ID,
            measurement_id=measurement_id,
            source_ledger_revision=int(ledger["ledger_revision"]),
            volume_identity="volume-ntfs-1",
            total_bytes=caller_available + 8192,
            volume_free_bytes=caller_available + 12288,
            caller_available_bytes=caller_available,
            measured_at="2026-10-13T03:00:00Z",
        )
        return build_fresh_reservation_pair_publishing_transition(
            ledger,
            canonical_json_bytes(ledger),
            candidate,
            expected,
            desired,
            updated_at="2026-10-13T03:00:01Z",
        )

    def fresh_publication_observation(
        self,
        transition: FreshReservationPairPublishingTransition,
        prefix_state: str,
    ) -> FreshReservationPairPublicationObservation:
        measurement_path = self.root / transition.measurement_locator
        if measurement_path.exists():
            measurement_path.unlink()
        if prefix_state in {"expected", "measurement_published", "unknown"}:
            ledger = transition.clean_ledger_record
        elif prefix_state in {"published", "third"}:
            ledger = transition.publishing_ledger_record
        else:
            raise AssertionError(f"unsupported test prefix: {prefix_state}")
        (self.root / RESERVATION_LEDGER_LOCATOR).write_bytes(
            canonical_json_bytes(ledger)
        )
        if prefix_state in {"measurement_published", "published"}:
            measurement_path.parent.mkdir(parents=True, exist_ok=True)
            measurement_path.write_bytes(transition.measurement_bytes)

        kwargs: dict[str, object] = {}
        if prefix_state == "unknown":
            kwargs["observe_optional_canonical_record_with_bytes"] = (
                lambda _path, _validator: ("unknown", None, None)
            )
        observation = observe_fresh_reservation_pair_publication_under_state_lock(
            self.root,
            transition,
            **kwargs,
        )
        self.assertEqual(prefix_state, observation.prefix_state)
        return observation

    @staticmethod
    def tree_bytes(root: Path) -> tuple[tuple[str, bytes], ...]:
        return tuple(
            sorted(
                (
                    path.relative_to(root).as_posix(),
                    path.read_bytes(),
                )
                for path in root.rglob("*")
                if path.is_file()
            )
        )

    def test_missing_namespace_returns_frozen_zero_authority_inventory(self) -> None:
        result = self.enumerate()

        self.assertIsInstance(result, enumeration.ReservationNamespaceInventory)
        self.assertEqual(TASK_INSTANCE_ID, result.task_instance_id)
        self.assertEqual(0, result.reservation_count)
        self.assertEqual((), result.reservation_ids)
        self.assertEqual((), result.reservation_locators)
        self.assertEqual((), result.reservation_records)
        self.assertEqual((), result.reservation_record_bytes)
        self.assertFalse(result.namespace_completeness_proven)
        self.assertFalse(result.fresh_capacity_admission_granted)
        self.assertEqual(0, result.business_write_count)
        self.assertFalse(result.write_authority_granted)
        self.assertNotIn(
            "write_authority_granted",
            signature(enumeration.ReservationNamespaceInventory).parameters,
        )
        with self.assertRaises(FrozenInstanceError):
            result.write_authority_granted = True  # type: ignore[misc]

    def test_one_and_sixty_four_records_are_validated_preserved_and_sorted(self) -> None:
        states = ("held", "operation_owned", "reclaimable", "released")
        for count in (1, enumeration.RESERVATION_SCAN_LIMIT):
            with self.subTest(count=count), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                records: dict[str, dict[str, object]] = {}
                for index in reversed(range(count)):
                    reservation_id = f"reservation-{index:03d}"
                    record = self.reservation(
                        reservation_id,
                        state=states[index % len(states)],
                        ordinal=index + 1,
                    )
                    records[reservation_id] = record
                    namespace = root / enumeration.RESERVATION_NAMESPACE_LOCATOR
                    namespace.mkdir(exist_ok=True)
                    (namespace / f"{reservation_id}.json").write_bytes(
                        canonical_json_bytes(record)
                    )

                result = enumeration.enumerate_reservations_under_state_lock(
                    root,
                    expected_task_instance_id=TASK_INSTANCE_ID,
                )
                expected_ids = tuple(sorted(records))
                self.assertEqual(count, result.reservation_count)
                self.assertEqual(expected_ids, result.reservation_ids)
                self.assertEqual(
                    tuple(f"reservations/{value}.json" for value in expected_ids),
                    result.reservation_locators,
                )
                self.assertEqual(
                    tuple(records[value] for value in expected_ids),
                    result.reservation_records,
                )
                self.assertEqual(
                    tuple(canonical_json_bytes(records[value]) for value in expected_ids),
                    result.reservation_record_bytes,
                )
                if count > 3:
                    self.assertIn(
                        "released",
                        {
                            str(record["state"])
                            for record in result.reservation_records
                        },
                    )

    def test_sixty_fifth_entry_stops_before_record_read(self) -> None:
        namespace = self.root / enumeration.RESERVATION_NAMESPACE_LOCATOR
        namespace.mkdir()
        reservation_ids = [
            f"reservation-{index:03d}"
            for index in range(enumeration.RESERVATION_SCAN_LIMIT + 1)
        ]
        entries = [
            _FakeDirEntry(f"{reservation_id}.json")
            for reservation_id in reservation_ids
        ]
        read_paths: list[Path] = []

        def read_record(path: Path):
            read_paths.append(path)
            record = self.reservation(path.stem, ordinal=len(read_paths))
            return record, canonical_json_bytes(record)

        with self.assertRaises(enumeration.ReservationScanLimitExceeded) as captured:
            self.enumerate(
                scandir=lambda _path: _FakeScandir(entries),
                read_canonical_record=read_record,
            )
        self.assertEqual(enumeration.RESERVATION_SCAN_LIMIT, captured.exception.limit)
        self.assertEqual(65, captured.exception.observed_count)
        self.assertEqual(enumeration.RESERVATION_SCAN_LIMIT, len(read_paths))
        self.assertNotIn(reservation_ids[-1], {path.stem for path in read_paths})

    def test_unexpected_name_nontext_and_nonregular_entry_fail_closed(self) -> None:
        namespace = self.root / enumeration.RESERVATION_NAMESPACE_LOCATOR
        namespace.mkdir()
        cases = (
            [_FakeDirEntry("temporary.json.tmp")],
            [_FakeDirEntry("bad identity.json")],
            [_FakeDirEntry(123)],
            [_FakeDirEntry("reservation-1.json", regular_file=False)],
        )
        for entries in cases:
            with self.subTest(entry=entries[0].name):
                with self.assertRaises(ContinuationLookupIncomplete):
                    self.enumerate(
                        scandir=lambda _path, entries=entries: _FakeScandir(entries)
                    )

    def test_casefold_alias_and_duplicate_are_rejected_before_second_read(self) -> None:
        namespace = self.root / enumeration.RESERVATION_NAMESPACE_LOCATOR
        namespace.mkdir()
        cases = (
            [
                _FakeDirEntry("Reservation-A.json"),
                _FakeDirEntry("reservation-a.json"),
            ],
            [
                _FakeDirEntry("reservation-a.json"),
                _FakeDirEntry("reservation-a.json"),
            ],
        )
        for entries in cases:
            reads: list[Path] = []

            def read_record(path: Path):
                reads.append(path)
                record = self.reservation(path.stem)
                return record, canonical_json_bytes(record)

            with self.subTest(names=[entry.name for entry in entries]):
                with self.assertRaises(ContinuationLookupIncomplete):
                    self.enumerate(
                        scandir=lambda _path, entries=entries: _FakeScandir(entries),
                        read_canonical_record=read_record,
                    )
                self.assertEqual(1, len(reads))

    def test_redirecting_namespace_is_lookup_incomplete(self) -> None:
        outside = self.root / "outside"
        outside.mkdir()
        redirected = self.root / enumeration.RESERVATION_NAMESPACE_LOCATOR
        linked = False
        try:
            redirected.symlink_to(outside, target_is_directory=True)
            linked = True
        except OSError:
            if os.name == "nt":
                completed = subprocess.run(
                    [
                        "cmd.exe",
                        "/d",
                        "/c",
                        "mklink",
                        "/J",
                        str(redirected),
                        str(outside),
                    ],
                    check=False,
                    capture_output=True,
                    text=True,
                )
                linked = completed.returncode == 0
        if not linked:
            self.skipTest("symlink/junction creation is unavailable")
        try:
            with self.assertRaises(ContinuationLookupIncomplete):
                self.enumerate()
        finally:
            if redirected.exists() or redirected.is_symlink():
                if redirected.is_symlink():
                    redirected.unlink()
                else:
                    redirected.rmdir()

    def test_scandir_or_record_read_failure_is_lookup_incomplete(self) -> None:
        namespace = self.root / enumeration.RESERVATION_NAMESPACE_LOCATOR
        namespace.mkdir()

        def fail_scan(_path: Path):
            raise OSError("scan failed")

        with self.assertRaises(ContinuationLookupIncomplete):
            self.enumerate(scandir=fail_scan)

        entries = [_FakeDirEntry("reservation-1.json")]

        def fail_read(path: Path):
            raise ContinuationCasConflict(path)

        with self.assertRaises(ContinuationLookupIncomplete):
            self.enumerate(
                scandir=lambda _path: _FakeScandir(entries),
                read_canonical_record=fail_read,
            )

    def test_windows_reserved_locator_is_rejected_before_record_read(self) -> None:
        namespace = self.root / enumeration.RESERVATION_NAMESPACE_LOCATOR
        namespace.mkdir()
        read_called = False

        def forbidden_read(_path: Path):
            nonlocal read_called
            read_called = True
            raise AssertionError("unsafe locator must fail before record read")

        with self.assertRaises(ContinuationLookupIncomplete):
            self.enumerate(
                scandir=lambda _path: _FakeScandir(
                    [_FakeDirEntry("CON.json")]
                ),
                read_canonical_record=forbidden_read,
            )
        self.assertFalse(read_called)

    def test_noncanonical_schema_digest_and_exact_byte_drift_fail_closed(self) -> None:
        record = self.reservation("reservation-1")
        path, _ = self.write_reservation(record)
        invalid_bytes = (
            b"{}",
            b'{"schema_version":"acf.continuation.reservation.v1",'
            b'"schema_version":"acf.continuation.reservation.v1"}',
        )
        for content in invalid_bytes:
            with self.subTest(content=content):
                path.write_bytes(content)
                with self.assertRaises(ContinuationLookupIncomplete):
                    self.enumerate()

        invalid_schema = self.reservation("reservation-1")
        invalid_schema["schema_version"] = "acf.continuation.reservation.v0"
        invalid_schema["reservation_digest"] = reservation_digest(invalid_schema)
        path.write_bytes(canonical_json_bytes(invalid_schema))
        with self.assertRaises(ContinuationLookupIncomplete):
            self.enumerate()

        invalid_digest = self.reservation("reservation-1")
        invalid_digest["reservation_digest"] = "f" * 64
        path.write_bytes(canonical_json_bytes(invalid_digest))
        with self.assertRaises(ContinuationLookupIncomplete):
            self.enumerate()

        valid = self.reservation("reservation-1")
        entries = [_FakeDirEntry("reservation-1.json")]
        with self.assertRaises(ContinuationLookupIncomplete):
            self.enumerate(
                scandir=lambda _path: _FakeScandir(entries),
                read_canonical_record=lambda _path: (valid, b"{}"),
            )

    def test_filename_and_task_identity_mismatch_fail_closed(self) -> None:
        record = self.reservation("reservation-record")
        self.write_reservation(record, filename_id="reservation-file")
        with self.assertRaises(ContinuationLookupIncomplete):
            self.enumerate()

        path = self.root / "reservations" / "reservation-file.json"
        wrong_task = self.reservation(
            "reservation-file",
            task_instance_id="task-instance-2",
        )
        path.write_bytes(canonical_json_bytes(wrong_task))
        with self.assertRaises(ContinuationLookupIncomplete):
            self.enumerate()

    def test_expected_task_identity_must_be_safe(self) -> None:
        for value in ("", "bad identity", "../task"):
            with self.subTest(value=value):
                with self.assertRaises(ContinuationCanonicalJsonError):
                    enumeration.enumerate_reservations_under_state_lock(
                        self.root,
                        expected_task_instance_id=value,
                    )

    def test_clean_ledger_coverage_binds_chargeable_records_and_released_tombstones(self) -> None:
        records = {
            "reservation-a": self.reservation(
                "reservation-a", state="held", ordinal=1
            ),
            "reservation-b": self.reservation(
                "reservation-b", state="operation_owned", ordinal=2
            ),
            "reservation-c": self.reservation(
                "reservation-c", state="reclaimable", ordinal=3
            ),
            "reservation-d": self.reservation(
                "reservation-d", state="released", ordinal=4
            ),
        }
        for record in records.values():
            self.write_reservation(record)
        inventory = self.enumerate()
        ledger_order = ("reservation-c", "reservation-a", "reservation-b")
        ledger = self.clean_ledger(records, ledger_ids=ledger_order)

        result = enumeration.validate_reservation_namespace_ledger_coverage(
            inventory,
            ledger,
        )

        self.assertIsInstance(
            result,
            enumeration.ReservationNamespaceAccountingSnapshot,
        )
        self.assertEqual(TASK_INSTANCE_ID, result.task_instance_id)
        self.assertEqual(4, result.reservation_count)
        self.assertEqual(
            ("reservation-a", "reservation-b", "reservation-c"),
            result.chargeable_reservation_ids,
        )
        self.assertEqual(("reservation-d",), result.released_reservation_ids)
        self.assertEqual(ledger_order, result.ledger_reservation_ids)
        self.assertEqual(ledger["ledger_revision"], result.ledger_revision)
        self.assertEqual(ledger["ledger_digest"], result.ledger_digest)
        self.assertEqual(ledger["held_total_bytes"], result.held_total_bytes)
        self.assertEqual(
            ledger_order,
            tuple(entry.reservation_id for entry in result.entries),
        )
        self.assertFalse(result.namespace_completeness_proven)
        self.assertFalse(result.fresh_capacity_admission_granted)
        self.assertEqual(0, result.business_write_count)
        self.assertFalse(result.write_authority_granted)
        for field in (
            "namespace_completeness_proven",
            "fresh_capacity_admission_granted",
            "business_write_count",
            "write_authority_granted",
        ):
            self.assertNotIn(
                field,
                signature(enumeration.ReservationNamespaceAccountingSnapshot).parameters,
            )
        with self.assertRaises(FrozenInstanceError):
            result.write_authority_granted = True  # type: ignore[misc]

    def test_empty_inventory_and_empty_clean_ledger_have_exact_zero_coverage(self) -> None:
        inventory = self.enumerate()
        ledger = self.clean_ledger({}, ledger_ids=())

        result = enumeration.validate_reservation_namespace_ledger_coverage(
            inventory,
            ledger,
        )

        self.assertEqual(0, result.reservation_count)
        self.assertEqual((), result.chargeable_reservation_ids)
        self.assertEqual((), result.released_reservation_ids)
        self.assertEqual((), result.ledger_reservation_ids)
        self.assertEqual((), result.entries)
        self.assertEqual(0, result.held_total_bytes)

    def test_coverage_rejects_missing_extra_and_released_ledger_identities(self) -> None:
        held = self.reservation("reservation-held", state="held", ordinal=1)
        released = self.reservation(
            "reservation-released", state="released", ordinal=2
        )
        for record in (held, released):
            self.write_reservation(record)
        inventory = self.enumerate()

        cases: list[tuple[str, dict[str, object]]] = []
        cases.append(("missing-chargeable", self.clean_ledger({}, ledger_ids=())))

        extra = self.reservation("reservation-extra", state="held", ordinal=3)
        cases.append(
            (
                "extra-ledger-entry",
                self.clean_ledger(
                    {
                        "reservation-held": held,
                        "reservation-extra": extra,
                    },
                    ledger_ids=("reservation-held", "reservation-extra"),
                ),
            )
        )

        released_as_chargeable = self.reservation(
            "reservation-released",
            state="reclaimable",
            ordinal=2,
        )
        cases.append(
            (
                "released-tombstone-in-ledger",
                self.clean_ledger(
                    {
                        "reservation-held": held,
                        "reservation-released": released_as_chargeable,
                    },
                    ledger_ids=("reservation-held", "reservation-released"),
                ),
            )
        )

        for label, ledger in cases:
            with self.subTest(label=label):
                with self.assertRaises(ContinuationCanonicalJsonError):
                    enumeration.validate_reservation_namespace_ledger_coverage(
                        inventory,
                        ledger,
                    )

    def test_coverage_rejects_each_entry_field_drift_and_total_drift(self) -> None:
        record = self.reservation(
            "reservation-1", state="operation_owned", ordinal=1
        )
        self.write_reservation(record)
        inventory = self.enumerate()
        base_ledger = self.clean_ledger({"reservation-1": record})

        mutations = {
            "reservation_revision": lambda entry: entry.__setitem__(
                "reservation_revision", int(entry["reservation_revision"]) + 1
            ),
            "state": lambda entry: entry.__setitem__("state", "reclaimable"),
            "reserved_bytes": lambda entry: entry.__setitem__(
                "reserved_bytes", int(entry["reserved_bytes"]) + 1
            ),
            "resolution_extra_bytes": lambda entry: entry.__setitem__(
                "resolution_extra_bytes",
                int(entry["resolution_extra_bytes"]) + 1,
            ),
            "reservation_digest": lambda entry: entry.__setitem__(
                "reservation_digest", "f" * 64
            ),
            "operation_id": lambda entry: entry.__setitem__(
                "operation_id", "operation-other"
            ),
            "client_request_id": lambda entry: entry.__setitem__(
                "client_request_id", "request-other"
            ),
            "lease_id": lambda entry: entry.__setitem__("lease_id", "lease-other"),
            "generation": lambda entry: entry.__setitem__(
                "generation", int(entry["generation"]) + 1
            ),
        }
        for label, mutate in mutations.items():
            ledger = deepcopy(base_ledger)
            entry = ledger["entries"][0]
            mutate(entry)
            ledger["held_total_bytes"] = int(entry["reserved_bytes"]) + int(
                entry["resolution_extra_bytes"]
            )
            ledger["ledger_digest"] = reservation_ledger_digest(ledger)
            with self.subTest(field=label):
                with self.assertRaises(ContinuationCanonicalJsonError):
                    enumeration.validate_reservation_namespace_ledger_coverage(
                        inventory,
                        ledger,
                    )

        invalid_total = deepcopy(base_ledger)
        invalid_total["held_total_bytes"] = int(invalid_total["held_total_bytes"]) + 1
        invalid_total["ledger_digest"] = reservation_ledger_digest(invalid_total)
        with self.assertRaises(ContinuationCanonicalJsonError):
            enumeration.validate_reservation_namespace_ledger_coverage(
                inventory,
                invalid_total,
            )

    def test_coverage_requires_clean_ledger_matching_task_and_unforged_inventory(self) -> None:
        record = self.reservation("reservation-1", state="held", ordinal=1)
        self.write_reservation(record)
        inventory = self.enumerate()
        ledger = self.clean_ledger({"reservation-1": record})

        not_clean = deepcopy(ledger)
        not_clean["accounting_state"] = "needs_review"
        not_clean["ledger_digest"] = reservation_ledger_digest(not_clean)
        wrong_task = deepcopy(ledger)
        wrong_task["task_instance_id"] = "task-instance-2"
        wrong_task["ledger_digest"] = reservation_ledger_digest(wrong_task)
        forged_bytes = replace(
            inventory,
            reservation_record_bytes=(b"{}",),
        )
        forged_count = replace(inventory, reservation_count=2)
        forged_locator = replace(
            inventory,
            reservation_locators=("reservations/other.json",),
        )
        forged_authority = replace(inventory)
        object.__setattr__(forged_authority, "namespace_completeness_proven", True)
        forged_write_count = replace(inventory)
        object.__setattr__(forged_write_count, "business_write_count", False)

        for label, candidate_inventory, candidate_ledger in (
            ("not-clean", inventory, not_clean),
            ("wrong-task", inventory, wrong_task),
            ("forged-bytes", forged_bytes, ledger),
            ("forged-count", forged_count, ledger),
            ("forged-locator", forged_locator, ledger),
            ("forged-authority", forged_authority, ledger),
            ("forged-write-count", forged_write_count, ledger),
        ):
            with self.subTest(label=label):
                with self.assertRaises(ContinuationCanonicalJsonError):
                    enumeration.validate_reservation_namespace_ledger_coverage(
                        candidate_inventory,
                        candidate_ledger,
                    )

    def test_fresh_capacity_create_binds_all_read_only_prefixes_without_authority(self) -> None:
        existing = self.reservation("reservation-existing", state="held", ordinal=1)
        self.write_reservation(existing)
        inventory = self.enumerate()
        desired = self.reservation("reservation-new", state="held", ordinal=0)
        transition = self.fresh_transition(
            {"reservation-existing": existing},
            desired,
        )
        before = deepcopy(
            (
                transition.clean_ledger_record,
                transition.measurement_record,
                transition.publishing_ledger_record,
                inventory.reservation_records,
            )
        )

        expected_measurement_states = {
            "expected": "verified_absent",
            "measurement_published": "present",
            "published": "present",
            "third": "verified_absent",
            "unknown": "unknown",
        }
        authority_fields = (
            "state_lock_proven",
            "volume_identity_proven",
            "filesystem_proven",
            "path_protection_proven",
            "same_volume_proven",
            "measurement_publication_proven",
            "sample_currentness_proven",
            "namespace_completeness_proven",
            "attempt_identity_proven",
            "measurement_publication_authority_granted",
            "fresh_capacity_admission_granted",
            "capacity_cas_authority_granted",
            "write_authority_granted",
        )
        for prefix_state in (
            "expected",
            "measurement_published",
            "published",
            "third",
            "unknown",
        ):
            with self.subTest(prefix_state=prefix_state):
                observation = self.fresh_publication_observation(
                    transition,
                    prefix_state,
                )
                snapshot = (
                    enumeration.validate_fresh_capacity_reservation_namespace_bindings(
                        transition,
                        observation,
                        inventory,
                    )
                )

                self.assertIsInstance(
                    snapshot,
                    enumeration.FreshCapacityReservationNamespaceSnapshot,
                )
                self.assertEqual(TASK_INSTANCE_ID, snapshot.task_instance_id)
                self.assertEqual("reservation-new", snapshot.reservation_id)
                self.assertIsNone(snapshot.expected_reservation_digest)
                self.assertIsNone(snapshot.expected_reservation_revision)
                self.assertEqual(
                    desired["reservation_digest"],
                    snapshot.desired_reservation_digest,
                )
                self.assertEqual(1, snapshot.desired_reservation_revision)
                self.assertEqual(prefix_state, snapshot.prefix_state)
                self.assertEqual(
                    expected_measurement_states[prefix_state],
                    snapshot.measurement_observation_state,
                )
                self.assertEqual(
                    transition.clean_ledger_digest,
                    snapshot.clean_ledger_digest,
                )
                self.assertEqual(
                    transition.publishing_ledger_digest,
                    snapshot.publishing_ledger_digest,
                )
                self.assertEqual(
                    transition.measurement_digest,
                    snapshot.measurement_digest,
                )
                self.assertEqual(
                    transition.measurement_locator,
                    snapshot.measurement_locator,
                )
                self.assertEqual(1, snapshot.reservation_count)
                self.assertEqual(
                    ("reservation-existing",),
                    snapshot.inventory_reservation_ids,
                )
                self.assertEqual(
                    ("reservation-existing",),
                    snapshot.chargeable_reservation_ids,
                )
                self.assertEqual((), snapshot.released_reservation_ids)
                self.assertEqual(
                    ("reservation-existing",),
                    snapshot.ledger_reservation_ids,
                )
                for field_name in authority_fields:
                    self.assertFalse(getattr(snapshot, field_name))
                    self.assertNotIn(
                        field_name,
                        signature(
                            enumeration.FreshCapacityReservationNamespaceSnapshot
                        ).parameters,
                    )
                    self.assertNotIn(
                        field_name,
                        signature(
                            enumeration.validate_fresh_capacity_reservation_namespace_bindings
                        ).parameters,
                    )
                self.assertEqual(0, snapshot.business_write_count)
                self.assertNotIn(
                    "business_write_count",
                    signature(
                        enumeration.FreshCapacityReservationNamespaceSnapshot
                    ).parameters,
                )
                self.assertNotIn(
                    "business_write_count",
                    signature(
                        enumeration.validate_fresh_capacity_reservation_namespace_bindings
                    ).parameters,
                )
                with self.assertRaises(FrozenInstanceError):
                    snapshot.write_authority_granted = True  # type: ignore[misc]

        self.assertEqual(
            before,
            (
                transition.clean_ledger_record,
                transition.measurement_record,
                transition.publishing_ledger_record,
                inventory.reservation_records,
            ),
        )

    def test_fresh_capacity_update_binds_exact_inventory_predecessor(self) -> None:
        expected = self.reservation(
            "reservation-update",
            state="operation_owned",
            ordinal=1,
        )
        self.write_reservation(expected)
        inventory = self.enumerate()
        desired = deepcopy(expected)
        desired["revision"] = int(expected["revision"]) + 1
        desired["resolution_extra_bytes"] = int(
            expected["resolution_extra_bytes"]
        ) + 512
        desired["updated_at"] = "2026-10-13T03:05:00Z"
        self._rehash(desired)
        transition = self.fresh_transition(
            {"reservation-update": expected},
            desired,
            expected=expected,
            measurement_id="measurement-update-capacity",
        )
        observation = self.fresh_publication_observation(
            transition,
            "measurement_published",
        )

        snapshot = enumeration.validate_fresh_capacity_reservation_namespace_bindings(
            transition,
            observation,
            inventory,
        )

        self.assertEqual(
            expected["reservation_digest"],
            snapshot.expected_reservation_digest,
        )
        self.assertEqual(expected["revision"], snapshot.expected_reservation_revision)
        self.assertEqual(desired["revision"], snapshot.desired_reservation_revision)
        self.assertEqual(
            desired["reservation_digest"],
            snapshot.desired_reservation_digest,
        )
        self.assertEqual("measurement_published", snapshot.prefix_state)
        self.assertEqual("present", snapshot.measurement_observation_state)
        self.assertGreater(snapshot.required_capacity_delta_bytes, 0)
        self.assertGreaterEqual(
            snapshot.usable_headroom_bytes,
            snapshot.required_capacity_delta_bytes,
        )

    def test_fresh_capacity_create_rejects_released_tombstone_identity_reuse(self) -> None:
        tombstone = self.reservation(
            "reservation-reused",
            state="released",
            ordinal=1,
        )
        self.write_reservation(tombstone)
        inventory = self.enumerate()
        desired = self.reservation(
            "reservation-reused",
            state="held",
            ordinal=0,
        )
        transition = self.fresh_transition(
            {"reservation-reused": tombstone},
            desired,
            measurement_id="measurement-no-id-reuse",
        )
        observation = self.fresh_publication_observation(transition, "expected")

        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "cannot reuse any reservation identity",
        ):
            enumeration.validate_fresh_capacity_reservation_namespace_bindings(
                transition,
                observation,
                inventory,
            )

    def test_fresh_capacity_create_rejects_casefold_alias_identity_reuse(self) -> None:
        tombstone = self.reservation(
            "Reservation-Reused",
            state="released",
            ordinal=1,
        )
        self.write_reservation(tombstone)
        inventory = self.enumerate()
        desired = self.reservation(
            "reservation-reused",
            state="held",
            ordinal=0,
        )
        transition = self.fresh_transition(
            {"Reservation-Reused": tombstone},
            desired,
            measurement_id="measurement-no-casefold-id-reuse",
        )
        observation = self.fresh_publication_observation(transition, "expected")

        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "cannot reuse any reservation identity",
        ):
            enumeration.validate_fresh_capacity_reservation_namespace_bindings(
                transition,
                observation,
                inventory,
            )

    def test_fresh_capacity_binding_rejects_transition_observation_and_inventory_drift(self) -> None:
        existing = self.reservation("reservation-existing", state="held", ordinal=1)
        self.write_reservation(existing)
        inventory = self.enumerate()
        desired = self.reservation("reservation-new", state="held", ordinal=0)
        transition = self.fresh_transition(
            {"reservation-existing": existing},
            desired,
        )
        observation = self.fresh_publication_observation(transition, "expected")

        forged_transition = replace(
            transition,
            clean_ledger_digest="f" * 64,
        )
        forged_observation_digest = replace(
            observation,
            publishing_ledger_digest="f" * 64,
        )
        forged_observation_prefix = replace(
            observation,
            prefix_state="published",
        )
        forged_observation_authority = replace(observation)
        object.__setattr__(
            forged_observation_authority,
            "capacity_cas_authority_granted",
            True,
        )
        forged_inventory = replace(
            inventory,
            reservation_record_bytes=(b"{}",),
        )
        empty_inventory = enumeration.ReservationNamespaceInventory(
            task_instance_id=TASK_INSTANCE_ID,
            reservation_count=0,
            reservation_ids=(),
            reservation_locators=(),
            reservation_records=(),
            reservation_record_bytes=(),
        )

        cases = (
            ("transition", forged_transition, observation, inventory),
            ("observation-digest", transition, forged_observation_digest, inventory),
            ("observation-prefix", transition, forged_observation_prefix, inventory),
            (
                "observation-authority",
                transition,
                forged_observation_authority,
                inventory,
            ),
            ("inventory-bytes", transition, observation, forged_inventory),
            ("inventory-coverage", transition, observation, empty_inventory),
        )
        for label, candidate_transition, candidate_observation, candidate_inventory in cases:
            with self.subTest(label=label):
                with self.assertRaises(ContinuationCanonicalJsonError):
                    enumeration.validate_fresh_capacity_reservation_namespace_bindings(
                        candidate_transition,
                        candidate_observation,
                        candidate_inventory,
                    )

    def test_fresh_capacity_binding_is_pure_and_never_uses_runtime_io(self) -> None:
        existing = self.reservation("reservation-existing", state="held", ordinal=1)
        self.write_reservation(existing)
        inventory = self.enumerate()
        desired = self.reservation("reservation-new", state="held", ordinal=0)
        transition = self.fresh_transition(
            {"reservation-existing": existing},
            desired,
        )
        observation = self.fresh_publication_observation(
            transition,
            "measurement_published",
        )
        before = self.tree_bytes(self.root)

        with (
            patch.object(
                enumeration,
                "_resolve_runtime_locator",
                side_effect=AssertionError("fresh binding must not resolve paths"),
            ),
            patch.object(
                enumeration,
                "_read_canonical_record",
                side_effect=AssertionError("fresh binding must not read files"),
            ),
            patch.object(
                enumeration.os,
                "scandir",
                side_effect=AssertionError("fresh binding must not scan"),
            ),
        ):
            snapshot = (
                enumeration.validate_fresh_capacity_reservation_namespace_bindings(
                    transition,
                    observation,
                    inventory,
                )
            )

        self.assertEqual("measurement_published", snapshot.prefix_state)
        self.assertEqual(before, self.tree_bytes(self.root))

    def test_coverage_binding_is_pure_and_does_not_touch_runtime_namespaces(self) -> None:
        record = self.reservation("reservation-1", state="held", ordinal=1)
        self.write_reservation(record)
        inventory = self.enumerate()
        ledger = self.clean_ledger({"reservation-1": record})
        before = self.tree_bytes(self.root)

        with (
            patch.object(
                enumeration,
                "_resolve_runtime_locator",
                side_effect=AssertionError("coverage binding must not resolve paths"),
            ),
            patch.object(
                enumeration,
                "_read_canonical_record",
                side_effect=AssertionError("coverage binding must not read files"),
            ),
            patch.object(
                enumeration.os,
                "scandir",
                side_effect=AssertionError("coverage binding must not scan"),
            ),
        ):
            result = enumeration.validate_reservation_namespace_ledger_coverage(
                inventory,
                ledger,
            )

        self.assertEqual(("reservation-1",), result.chargeable_reservation_ids)
        self.assertEqual(before, self.tree_bytes(self.root))

    def test_enumerator_is_read_only_and_dependency_bounded(self) -> None:
        record = self.reservation("reservation-1", state="released")
        self.write_reservation(record)
        before = self.tree_bytes(self.root)
        with (
            patch.object(Path, "mkdir", side_effect=AssertionError("must not mkdir")),
            patch.object(Path, "write_bytes", side_effect=AssertionError("must not write")),
            patch.object(Path, "unlink", side_effect=AssertionError("must not unlink")),
            patch.object(Path, "replace", side_effect=AssertionError("must not replace")),
            patch.object(
                enumeration,
                "_read_canonical_record",
                wraps=enumeration._read_canonical_record,
            ) as reader,
        ):
            result = self.enumerate()
        self.assertEqual(("reservation-1",), result.reservation_ids)
        self.assertEqual(before, self.tree_bytes(self.root))
        self.assertTrue(reader.call_args_list)
        for call in reader.call_args_list:
            path = call.args[0]
            self.assertEqual("reservations", path.parent.name)
            self.assertEqual(".json", path.suffix)

        module_path = (
            ROOT
            / "ai_context_framework"
            / "continuation_reservation_enumeration.py"
        )
        source = module_path.read_text(encoding="utf-8")
        self.assertLessEqual(len(source.splitlines()), 2000)
        tree = ast.parse(source, filename=str(module_path))
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
        self.assertEqual(
            {
                "__future__",
                "os",
                "re",
                "collections.abc",
                "dataclasses",
                "pathlib",
                "typing",
                "ai_context_framework.continuation_reservation",
                "ai_context_framework.continuation_reservation_storage",
                "ai_context_framework.continuation_transaction_contracts",
                "ai_context_framework.continuation_transaction_storage",
            },
            imported,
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
                    "mkdir",
                    "open",
                    "replace",
                    "rglob",
                    "unlink",
                    "write_bytes",
                    "write_text",
                }
            )
        )
        for forbidden in (
            "reservation-ledger",
            "candidates/",
            "receipts/",
            "transaction-guard",
            "GetDiskFreeSpaceExW",
            "_atomic_write_bytes",
            "_cas_replace_canonical_bytes",
            "publish_immutable_bytes",
            "continuation_transaction import",
            "commands.",
        ):
            self.assertNotIn(forbidden, source)


if __name__ == "__main__":
    unittest.main()
