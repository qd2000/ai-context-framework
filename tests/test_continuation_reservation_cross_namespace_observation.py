from __future__ import annotations

import ast
import hashlib
import tempfile
import unittest
from copy import deepcopy
from dataclasses import FrozenInstanceError, replace
from pathlib import Path

from ai_context_framework import (
    continuation_reservation_cross_namespace_observation as observation,
)
from ai_context_framework.continuation_operation import (
    build_terminal_receipt,
    finalize_scope_id,
    operation_id,
)
from ai_context_framework.continuation_receipt_index import (
    CleanLookupAuthoritySnapshot,
    LOOKUP_AUTHORITY_SCHEMA_VERSION,
    lookup_authority_snapshot_digest,
)
from ai_context_framework.continuation_receipt_index_candidate_enumeration import (
    ActiveCandidateMarkerEnumeration,
)
from ai_context_framework.continuation_reservation import (
    ReservationAccountingEntrySnapshot,
    gc_manifest_digest,
    reservation_digest,
)
from ai_context_framework.continuation_reservation_cross_namespace import (
    BoundedCrossNamespaceOperationSeedUnion,
    OperationSeedUnionLimitExceeded,
    build_bounded_cross_namespace_operation_seed_union,
)
from ai_context_framework.continuation_reservation_enumeration import (
    ReservationNamespaceAccountingSnapshot,
    ReservationNamespaceInventory,
)
from ai_context_framework.continuation_transaction_contracts import (
    ContinuationCanonicalJsonError,
    canonical_json_bytes,
    transaction_package_digest,
)
from ai_context_framework.continuation_transaction_guard import (
    TRANSACTION_GUARD_LOCATOR,
    build_candidate_marker,
    build_initial_guard_publication,
    build_initial_transaction_guard,
    candidate_marker_locator,
    transaction_guard_digest,
)
from tests import test_continuation_receipt_index_projection as projection_fixtures


ROOT = Path(__file__).resolve().parents[1]
TASK_INSTANCE_ID = projection_fixtures.TASK_INSTANCE_ID
TIMESTAMP = "2026-10-12T16:30:00Z"


class ContinuationReservationCrossNamespaceObservationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.runtime_root = Path(self.temporary.name)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    @staticmethod
    def authority_snapshot() -> CleanLookupAuthoritySnapshot:
        projection = {
            "schema_version": LOOKUP_AUTHORITY_SCHEMA_VERSION,
            "task_instance_id": TASK_INSTANCE_ID,
            "authority_epoch": 1,
            "authority_revision": 17,
        }
        return CleanLookupAuthoritySnapshot(
            **projection,
            snapshot_digest=lookup_authority_snapshot_digest(projection),
        )

    @staticmethod
    def package(ordinal: int) -> dict[str, object]:
        package = deepcopy(
            projection_fixtures.ReceiptIndexProjectionTests.package()
        )
        lease_id = f"lease-{ordinal}"
        generation = ordinal
        client_request_id = f"request-{ordinal}"
        operation_identity = operation_id(
            task_instance_id=TASK_INSTANCE_ID,
            lease_id=lease_id,
            generation=generation,
            client_request_id=client_request_id,
        )
        package.update(
            {
                "operation_id": operation_identity,
                "finalize_scope_id": finalize_scope_id(
                    task_instance_id=TASK_INSTANCE_ID,
                    lease_id=lease_id,
                    generation=generation,
                ),
                "client_request_id": client_request_id,
                "lease_id": lease_id,
                "generation": generation,
                "transaction_epoch": f"epoch-{ordinal}",
                "reservation_id": f"reservation-{ordinal}",
                "published_at": TIMESTAMP,
            }
        )
        package["package_digest"] = transaction_package_digest(package)
        return package

    @staticmethod
    def marker(package: dict[str, object]) -> dict[str, object]:
        publication = build_initial_guard_publication(
            task_instance_id=str(package["task_instance_id"]),
            operation_id=str(package["operation_id"]),
            transaction_epoch=str(package["transaction_epoch"]),
            package_digest=str(package["package_digest"]),
            updated_at=TIMESTAMP,
        )
        return build_candidate_marker(
            package,
            publication,
            published_at=TIMESTAMP,
        )

    def candidate_enumeration(
        self,
        packages: list[dict[str, object]],
    ) -> ActiveCandidateMarkerEnumeration:
        ordered = sorted(packages, key=lambda item: str(item["operation_id"]))
        operation_ids = tuple(str(package["operation_id"]) for package in ordered)
        return ActiveCandidateMarkerEnumeration(
            clean_authority_snapshot=self.authority_snapshot(),
            candidate_count=len(ordered),
            operation_ids=operation_ids,
            marker_locators=tuple(
                candidate_marker_locator(operation_identity)
                for operation_identity in operation_ids
            ),
            markers=tuple(self.marker(package) for package in ordered),
        )

    @staticmethod
    def empty_inventory() -> ReservationNamespaceInventory:
        return ReservationNamespaceInventory(
            task_instance_id=TASK_INSTANCE_ID,
            reservation_count=0,
            reservation_ids=(),
            reservation_locators=(),
            reservation_records=(),
            reservation_record_bytes=(),
        )

    @staticmethod
    def reservation(
        ordinal: int,
        *,
        state: str = "operation_owned",
        operation_identity: str | None | object = ...,
    ) -> dict[str, object]:
        if operation_identity is ...:
            operation_identity = operation_id(
                task_instance_id=TASK_INSTANCE_ID,
                lease_id=f"lease-{ordinal}",
                generation=ordinal,
                client_request_id=f"request-{ordinal}",
            )
        record: dict[str, object] = {
            "schema_version": "acf.continuation.reservation.v1",
            "reservation_id": f"reservation-{ordinal}",
            "task_instance_id": TASK_INSTANCE_ID,
            "client_request_id": f"request-{ordinal}",
            "operation_id": operation_identity,
            "lease_id": f"lease-{ordinal}",
            "generation": ordinal,
            "revision": 1,
            "state": state,
            "reserved_bytes": 4096 + ordinal,
            "resolution_extra_bytes": ordinal,
            "created_at": TIMESTAMP,
            "updated_at": TIMESTAMP,
            "reservation_digest": "0" * 64,
            "gc_state": "none",
            "gc_manifest": [],
            "gc_manifest_digest": None,
        }
        if state == "reclaimable":
            record["gc_state"] = "deleting"
            record["gc_manifest"] = [
                f"transactions/reservation-{ordinal}/before.bin"
            ]
            record["gc_manifest_digest"] = gc_manifest_digest(record)
        elif state == "released":
            record["gc_state"] = "complete"
            record["gc_manifest_digest"] = gc_manifest_digest(record)
        record["reservation_digest"] = reservation_digest(record)
        return record

    @staticmethod
    def inventory(
        records: list[dict[str, object]],
    ) -> ReservationNamespaceInventory:
        ordered = sorted(records, key=lambda item: str(item["reservation_id"]))
        reservation_ids = tuple(
            str(record["reservation_id"]) for record in ordered
        )
        return ReservationNamespaceInventory(
            task_instance_id=TASK_INSTANCE_ID,
            reservation_count=len(ordered),
            reservation_ids=reservation_ids,
            reservation_locators=tuple(
                f"reservations/{reservation_id}.json"
                for reservation_id in reservation_ids
            ),
            reservation_records=tuple(deepcopy(record) for record in ordered),
            reservation_record_bytes=tuple(
                canonical_json_bytes(record) for record in ordered
            ),
        )

    @staticmethod
    def accounting(
        inventory: ReservationNamespaceInventory,
    ) -> ReservationNamespaceAccountingSnapshot:
        records_by_id = dict(
            zip(
                inventory.reservation_ids,
                inventory.reservation_records,
                strict=True,
            )
        )
        chargeable_ids = tuple(
            reservation_id
            for reservation_id in inventory.reservation_ids
            if records_by_id[reservation_id]["state"] != "released"
        )
        released_ids = tuple(
            reservation_id
            for reservation_id in inventory.reservation_ids
            if records_by_id[reservation_id]["state"] == "released"
        )
        ledger_ids = tuple(reversed(chargeable_ids))
        entries: list[ReservationAccountingEntrySnapshot] = []
        held_total = 0
        for reservation_id in ledger_ids:
            record = records_by_id[reservation_id]
            entry = ReservationAccountingEntrySnapshot(
                reservation_id=reservation_id,
                reservation_revision=int(record["revision"]),
                state=str(record["state"]),
                reserved_bytes=int(record["reserved_bytes"]),
                resolution_extra_bytes=int(record["resolution_extra_bytes"]),
                reservation_digest=str(record["reservation_digest"]),
                operation_id=(
                    None
                    if record["operation_id"] is None
                    else str(record["operation_id"])
                ),
                client_request_id=str(record["client_request_id"]),
                lease_id=str(record["lease_id"]),
                generation=int(record["generation"]),
            )
            entries.append(entry)
            held_total += entry.reserved_bytes + entry.resolution_extra_bytes
        return ReservationNamespaceAccountingSnapshot(
            task_instance_id=TASK_INSTANCE_ID,
            reservation_count=inventory.reservation_count,
            chargeable_reservation_ids=chargeable_ids,
            released_reservation_ids=released_ids,
            ledger_reservation_ids=ledger_ids,
            ledger_revision=3,
            ledger_digest=hashlib.sha256(b"ledger").hexdigest(),
            held_total_bytes=held_total,
            entries=tuple(entries),
        )

    def observe(
        self,
        *,
        records: list[dict[str, object]] | None = None,
        packages: list[dict[str, object]] | None = None,
        durable_records: dict[str, object] | None = None,
        events: list[str] | None = None,
        **overrides,
    ) -> observation.CrossNamespaceGuardReceiptObservation:
        inventory = self.inventory(records or [])
        candidate_enumeration = self.candidate_enumeration(packages or [])
        arguments = {
            "expected_task_instance_id": TASK_INSTANCE_ID,
            "reservation_inventory": inventory,
            "reservation_accounting_snapshot": self.accounting(inventory),
            "candidate_enumeration": candidate_enumeration,
        }
        if durable_records is not None or events is not None:
            record_map = durable_records or {}
            read_events = events if events is not None else []

            def observer(path, validator):
                locator = path.relative_to(self.runtime_root).as_posix()
                read_events.append(locator)
                value = record_map.get(locator, "verified_absent")
                if value == "verified_absent":
                    return "verified_absent", None
                if value == "unknown":
                    return "unknown", None
                return "present", deepcopy(value)

            arguments["observe_optional_canonical_record"] = observer
        arguments.update(overrides)
        return observation.observe_cross_namespace_guard_and_receipts_under_state_lock(
            self.runtime_root,
            **arguments,
        )

    def write_record(self, locator: str, record: dict[str, object]) -> None:
        path = self.runtime_root.joinpath(*locator.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(canonical_json_bytes(record))

    def test_empty_union_reads_singleton_guard_once_and_grants_no_authority(self) -> None:
        events: list[str] = []

        result = self.observe(events=events)

        self.assertEqual([TRANSACTION_GUARD_LOCATOR], events)
        self.assertEqual(0, result.operation_seed_union.operation_count)
        self.assertEqual("verified_absent", result.live_guard.state)
        self.assertEqual((), result.receipts)
        self.assertEqual(0, result.receipt_observation_count)
        self.assertEqual("complete", result.observation_state)
        self.assertEqual((), result.reason_codes)
        self.assertFalse(result.namespace_completeness_proven)
        self.assertFalse(result.fresh_capacity_admission_granted)
        self.assertEqual(0, result.business_write_count)
        self.assertFalse(result.write_authority_granted)
        with self.assertRaises((FrozenInstanceError, ValueError)):
            result.namespace_completeness_proven = True
        with self.assertRaises(ValueError):
            replace(result, namespace_completeness_proven=True)

    def test_guard_then_receipts_are_observed_once_in_canonical_order(self) -> None:
        packages = [self.package(3), self.package(1), self.package(2)]
        ordered = sorted(packages, key=lambda item: str(item["operation_id"]))
        guard = build_initial_transaction_guard(packages[1], updated_at=TIMESTAMP)
        first_receipt_locator = f"receipts/{ordered[0]['operation_id']}.json"
        durable_records: dict[str, object] = {
            TRANSACTION_GUARD_LOCATOR: guard,
            first_receipt_locator: build_terminal_receipt(
                ordered[0],
                terminal_outcome="committed",
                domain_outcome="released_to_running_handoff",
                published_at=TIMESTAMP,
            ),
            f"receipts/{ordered[1]['operation_id']}.json": "verified_absent",
            f"receipts/{ordered[2]['operation_id']}.json": build_terminal_receipt(
                ordered[2],
                terminal_outcome="aborted",
                domain_outcome="owner_authorized_abort",
                published_at=TIMESTAMP,
            ),
        }
        events: list[str] = []

        result = self.observe(
            packages=packages,
            durable_records=durable_records,
            events=events,
        )

        self.assertEqual(
            [
                TRANSACTION_GUARD_LOCATOR,
                *(f"receipts/{item['operation_id']}.json" for item in ordered),
            ],
            events,
        )
        self.assertEqual("present", result.live_guard.state)
        self.assertEqual(
            tuple(str(item["operation_id"]) for item in ordered),
            tuple(item.operation_id for item in result.receipts),
        )
        self.assertEqual(
            ("present", "verified_absent", "present"),
            tuple(item.state for item in result.receipts),
        )
        self.assertEqual("complete", result.observation_state)
        self.assertIn(first_receipt_locator, events)

    def test_sixty_fifth_union_seed_fails_before_any_io(self) -> None:
        packages = [self.package(index) for index in range(1, 65)]
        reservation = self.reservation(1000)
        calls: list[str] = []

        def observer(path, validator):
            calls.append(str(path))
            raise AssertionError("I/O occurred before union limit validation")

        with self.assertRaises(OperationSeedUnionLimitExceeded):
            self.observe(
                records=[reservation],
                packages=packages,
                observe_optional_canonical_record=observer,
            )
        self.assertEqual([], calls)

    def test_matching_guard_is_present_and_epoch_mismatch_is_third(self) -> None:
        package = self.package(1)
        guard = build_initial_transaction_guard(package, updated_at=TIMESTAMP)
        self.write_record(TRANSACTION_GUARD_LOCATOR, guard)

        matching = self.observe(packages=[package])
        self.assertEqual("present", matching.live_guard.state)
        self.assertEqual(package["operation_id"], matching.live_guard.operation_id)
        self.assertEqual((), matching.live_guard.reason_codes)

        guard["transaction_epoch"] = "epoch-drift"
        guard["guard_digest"] = transaction_guard_digest(guard)
        self.write_record(TRANSACTION_GUARD_LOCATOR, guard)
        drifted = self.observe(packages=[package])
        self.assertEqual("third", drifted.live_guard.state)
        self.assertEqual(
            ("transaction_guard_epoch_mismatch",),
            drifted.live_guard.reason_codes,
        )
        self.assertEqual("third", drifted.observation_state)

    def test_guard_without_retained_candidate_is_third_and_does_not_expand_union(self) -> None:
        reservation = self.reservation(1)
        package = self.package(1)
        guard = build_initial_transaction_guard(package, updated_at=TIMESTAMP)
        events: list[str] = []

        result = self.observe(
            records=[reservation],
            durable_records={TRANSACTION_GUARD_LOCATOR: guard},
            events=events,
        )

        self.assertEqual("third", result.live_guard.state)
        self.assertEqual(
            ("transaction_guard_candidate_missing",),
            result.live_guard.reason_codes,
        )
        self.assertEqual(1, result.operation_seed_union.operation_count)
        self.assertEqual(
            [
                TRANSACTION_GUARD_LOCATOR,
                f"receipts/{reservation['operation_id']}.json",
            ],
            events,
        )

    def test_unseeded_guard_is_third_and_invalid_guard_is_unknown(self) -> None:
        candidate = self.package(1)
        other = self.package(2)
        other_guard = build_initial_transaction_guard(other, updated_at=TIMESTAMP)
        unseeded = self.observe(
            packages=[candidate],
            durable_records={TRANSACTION_GUARD_LOCATOR: other_guard},
        )
        self.assertEqual("third", unseeded.live_guard.state)
        self.assertEqual(
            ("transaction_guard_operation_unseeded",),
            unseeded.live_guard.reason_codes,
        )

        other_guard["guard_digest"] = "0" * 64
        unknown = self.observe(
            packages=[candidate],
            durable_records={TRANSACTION_GUARD_LOCATOR: other_guard},
        )
        self.assertEqual("unknown", unknown.live_guard.state)
        self.assertEqual(
            ("transaction_guard_unknown",),
            unknown.live_guard.reason_codes,
        )

    def test_receipt_present_requires_matching_loop_identity_and_candidate(self) -> None:
        candidate = self.package(1)
        other = self.package(2)
        candidate_receipt = build_terminal_receipt(
            candidate,
            terminal_outcome="committed",
            domain_outcome="released_to_running_handoff",
            published_at=TIMESTAMP,
        )
        matching = self.observe(
            packages=[candidate],
            durable_records={
                f"receipts/{candidate['operation_id']}.json": candidate_receipt
            },
        )
        self.assertEqual("present", matching.receipts[0].state)

        other_receipt = build_terminal_receipt(
            other,
            terminal_outcome="committed",
            domain_outcome="released_to_running_handoff",
            published_at=TIMESTAMP,
        )
        mismatched = self.observe(
            packages=[candidate],
            durable_records={
                f"receipts/{candidate['operation_id']}.json": other_receipt
            },
        )
        self.assertEqual("third", mismatched.receipts[0].state)
        self.assertEqual(
            ("terminal_receipt_operation_mismatch",),
            mismatched.receipts[0].reason_codes,
        )

        reservation = self.reservation(2)
        reservation_only = self.observe(
            records=[reservation],
            durable_records={
                f"receipts/{reservation['operation_id']}.json": other_receipt
            },
        )
        self.assertEqual("third", reservation_only.receipts[0].state)
        self.assertEqual(
            ("terminal_receipt_candidate_missing",),
            reservation_only.receipts[0].reason_codes,
        )

    def test_invalid_receipt_is_unknown_and_absence_is_operation_local_complete(self) -> None:
        package = self.package(1)
        receipt = build_terminal_receipt(
            package,
            terminal_outcome="committed",
            domain_outcome="released_to_running_handoff",
            published_at=TIMESTAMP,
        )
        receipt["receipt_digest"] = "0" * 64
        invalid = self.observe(
            packages=[package],
            durable_records={
                f"receipts/{package['operation_id']}.json": receipt
            },
        )
        self.assertEqual("unknown", invalid.receipts[0].state)
        self.assertEqual(
            ("terminal_receipt_unknown",),
            invalid.receipts[0].reason_codes,
        )
        self.assertEqual("unknown", invalid.observation_state)

        absent = self.observe(packages=[package])
        self.assertEqual("verified_absent", absent.receipts[0].state)
        self.assertEqual("complete", absent.observation_state)
        self.assertFalse(absent.namespace_completeness_proven)

    def test_malformed_observer_shape_is_a_contract_error(self) -> None:
        package = self.package(1)

        def malformed(path, validator):
            return "present", None

        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "present transaction guard observation requires a record",
        ):
            self.observe(
                packages=[package],
                observe_optional_canonical_record=malformed,
            )

    def test_forged_union_builder_is_rejected_before_io(self) -> None:
        package = self.package(1)
        inventory = self.empty_inventory()
        accounting = self.accounting(inventory)
        candidate_enumeration = self.candidate_enumeration([package])
        canonical = build_bounded_cross_namespace_operation_seed_union(
            expected_task_instance_id=TASK_INSTANCE_ID,
            reservation_inventory=inventory,
            reservation_accounting_snapshot=accounting,
            candidate_enumeration=candidate_enumeration,
        )
        forged = BoundedCrossNamespaceOperationSeedUnion(
            task_instance_id=canonical.task_instance_id,
            clean_authority_snapshot=canonical.clean_authority_snapshot,
            reservation_accounting_snapshot=canonical.reservation_accounting_snapshot,
            reservation_count=canonical.reservation_count,
            candidate_count=canonical.candidate_count,
            accounting_only_reservation_ids=canonical.accounting_only_reservation_ids,
            reservation_operation_ids=canonical.reservation_operation_ids,
            candidate_operation_ids=canonical.candidate_operation_ids,
            operation_count=0,
            operation_ids=(),
            seeds=(),
        )
        calls: list[str] = []

        def observer(path, validator):
            calls.append(str(path))
            return "verified_absent", None

        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "noncanonical evidence",
        ):
            observation.observe_cross_namespace_guard_and_receipts_under_state_lock(
                self.runtime_root,
                expected_task_instance_id=TASK_INSTANCE_ID,
                reservation_inventory=inventory,
                reservation_accounting_snapshot=accounting,
                candidate_enumeration=candidate_enumeration,
                build_operation_seed_union=lambda **kwargs: forged,
                observe_optional_canonical_record=observer,
            )
        self.assertEqual([], calls)

    def test_forged_guard_and_receipt_projection_seams_are_contract_errors(self) -> None:
        package = self.package(1)
        guard = build_initial_transaction_guard(package, updated_at=TIMESTAMP)
        receipt = build_terminal_receipt(
            package,
            terminal_outcome="committed",
            domain_outcome="released_to_running_handoff",
            published_at=TIMESTAMP,
        )
        durable_records = {
            TRANSACTION_GUARD_LOCATOR: guard,
            f"receipts/{package['operation_id']}.json": receipt,
        }

        def forged_guard_entry(record, *, expected_task_instance_id):
            return {
                "entry_type": "transaction_guard",
                "operation_id": record["operation_id"],
            }

        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "guard projection seam returned noncanonical evidence",
        ):
            self.observe(
                packages=[package],
                durable_records=durable_records,
                build_guard_entry=forged_guard_entry,
            )

        def forged_receipt_entry(record, *, expected_task_instance_id):
            return {
                "entry_type": "terminal_receipt",
                "operation_id": record["operation_id"],
            }

        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "receipt projection seam returned noncanonical evidence",
        ):
            self.observe(
                packages=[package],
                durable_records=durable_records,
                build_receipt_entry=forged_receipt_entry,
            )

    def test_module_is_read_only_dependency_bounded_and_under_size_limit(self) -> None:
        path = (
            ROOT
            / "ai_context_framework"
            / "continuation_reservation_cross_namespace_observation.py"
        )
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        imports = {
            alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.Import)
            for alias in node.names
        }
        imports.update(
            node.module or ""
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom)
        )
        self.assertFalse(any(name.endswith("continuation_transaction") for name in imports))
        self.assertFalse(any("commands" in name for name in imports))
        forbidden_calls = {
            "open",
            "write_bytes",
            "write_text",
            "unlink",
            "replace",
            "mkdir",
            "scandir",
            "rglob",
        }
        called_names = {
            node.func.id
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        }
        called_attributes = {
            node.func.attr
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        }
        self.assertTrue(forbidden_calls.isdisjoint(called_names | called_attributes))
        self.assertLessEqual(len(source.splitlines()), 2000)


if __name__ == "__main__":
    unittest.main()
