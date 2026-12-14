from __future__ import annotations

import ast
import hashlib
import json
from copy import deepcopy
from dataclasses import FrozenInstanceError, replace
from inspect import signature
from pathlib import Path
import unittest
from unittest.mock import patch

from ai_context_framework import continuation_reservation_cross_namespace as cross
from ai_context_framework.continuation_operation import operation_id
from ai_context_framework.continuation_receipt_index import (
    CleanLookupAuthoritySnapshot,
    LOOKUP_AUTHORITY_SCHEMA_VERSION,
    lookup_authority_snapshot_digest,
)
from ai_context_framework.continuation_receipt_index_candidate_enumeration import (
    ActiveCandidateMarkerEnumeration,
)
from ai_context_framework.continuation_reservation import (
    gc_manifest_digest,
    reservation_digest,
    reservation_ledger_digest,
)
from ai_context_framework.continuation_reservation_enumeration import (
    ReservationNamespaceAccountingSnapshot,
    ReservationNamespaceInventory,
    validate_reservation_namespace_ledger_coverage,
)
from ai_context_framework.continuation_transaction_contracts import (
    ContinuationCanonicalJsonError,
    canonical_json_bytes,
)
from ai_context_framework.continuation_transaction_guard import (
    CANDIDATE_MARKER_SCHEMA_VERSION,
    candidate_marker_digest,
    candidate_marker_locator,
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
TIMESTAMP = "2026-10-12T15:45:00Z"


class ContinuationReservationCrossNamespaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        vectors = json.loads(FINAL_P1.read_text(encoding="utf-8"))
        cls.base_reservation = vectors["storage"]["reservations"]["reservation-1"]
        cls.base_ledger = vectors["storage"]["ledger"]

    @staticmethod
    def derived_operation(
        ordinal: int,
        *,
        task_instance_id: str = TASK_INSTANCE_ID,
    ) -> str:
        return operation_id(
            task_instance_id=task_instance_id,
            lease_id=f"lease-{ordinal}",
            generation=ordinal,
            client_request_id=f"request-{ordinal}",
        )

    @staticmethod
    def candidate_only_operation(label: str) -> str:
        return hashlib.sha256(f"candidate:{label}".encode("ascii")).hexdigest()

    @staticmethod
    def _rehash_reservation(record: dict[str, object]) -> None:
        if record["gc_state"] == "none":
            record["gc_manifest_digest"] = None
        else:
            record["gc_manifest_digest"] = gc_manifest_digest(record)
        record["reservation_digest"] = reservation_digest(record)

    def reservation(
        self,
        reservation_id: str,
        *,
        ordinal: int,
        state: str,
        operation_identity: str | None | object = ...,
        task_instance_id: str = TASK_INSTANCE_ID,
    ) -> dict[str, object]:
        if operation_identity is ...:
            operation_identity = (
                None if state == "held" else self.derived_operation(
                    ordinal,
                    task_instance_id=task_instance_id,
                )
            )
        record = deepcopy(self.base_reservation)
        record.update(
            {
                "reservation_id": reservation_id,
                "task_instance_id": task_instance_id,
                "client_request_id": f"request-{ordinal}",
                "operation_id": operation_identity,
                "lease_id": f"lease-{ordinal}",
                "generation": ordinal,
                "revision": ordinal + 1,
                "state": state,
                "reserved_bytes": 4096 + ordinal,
                "resolution_extra_bytes": ordinal,
                "created_at": TIMESTAMP,
                "updated_at": TIMESTAMP,
                "gc_state": "none",
                "gc_manifest": [],
                "gc_manifest_digest": None,
            }
        )
        if state == "reclaimable":
            record["gc_state"] = "deleting"
            record["gc_manifest"] = [
                f"transactions/{reservation_id}/before.bin"
            ]
        elif state == "released":
            record["gc_state"] = "complete"
        self._rehash_reservation(record)
        return record

    @staticmethod
    def inventory(
        records: list[dict[str, object]],
    ) -> ReservationNamespaceInventory:
        ordered = sorted(records, key=lambda record: str(record["reservation_id"]))
        ids = tuple(str(record["reservation_id"]) for record in ordered)
        return ReservationNamespaceInventory(
            task_instance_id=TASK_INSTANCE_ID,
            reservation_count=len(ordered),
            reservation_ids=ids,
            reservation_locators=tuple(
                f"reservations/{reservation_id}.json" for reservation_id in ids
            ),
            reservation_records=tuple(deepcopy(record) for record in ordered),
            reservation_record_bytes=tuple(
                canonical_json_bytes(record) for record in ordered
            ),
        )

    def accounting(
        self,
        inventory: ReservationNamespaceInventory,
    ) -> ReservationNamespaceAccountingSnapshot:
        ledger = deepcopy(self.base_ledger)
        ledger["task_instance_id"] = TASK_INSTANCE_ID
        ledger["ledger_revision"] = 9
        entries: list[dict[str, object]] = []
        held_total = 0
        for record in reversed(inventory.reservation_records):
            if record["state"] == "released":
                continue
            entry = {
                "reservation_id": record["reservation_id"],
                "reservation_revision": record["revision"],
                "state": record["state"],
                "reserved_bytes": record["reserved_bytes"],
                "resolution_extra_bytes": record["resolution_extra_bytes"],
                "reservation_digest": record["reservation_digest"],
                "operation_id": record["operation_id"],
                "client_request_id": record["client_request_id"],
                "lease_id": record["lease_id"],
                "generation": record["generation"],
            }
            held_total += int(record["reserved_bytes"]) + int(
                record["resolution_extra_bytes"]
            )
            entries.append(entry)
        ledger["entries"] = entries
        ledger["held_total_bytes"] = held_total
        ledger["accounting_state"] = "clean"
        ledger["pending_transition"] = None
        ledger["updated_at"] = TIMESTAMP
        ledger["ledger_digest"] = reservation_ledger_digest(ledger)
        return validate_reservation_namespace_ledger_coverage(inventory, ledger)

    @staticmethod
    def authority_snapshot() -> CleanLookupAuthoritySnapshot:
        projection = {
            "schema_version": LOOKUP_AUTHORITY_SCHEMA_VERSION,
            "task_instance_id": TASK_INSTANCE_ID,
            "authority_epoch": 1,
            "authority_revision": 11,
        }
        return CleanLookupAuthoritySnapshot(
            **projection,
            snapshot_digest=lookup_authority_snapshot_digest(projection),
        )

    @staticmethod
    def marker(operation_identity: str) -> dict[str, object]:
        marker: dict[str, object] = {
            "schema_version": CANDIDATE_MARKER_SCHEMA_VERSION,
            "task_instance_id": TASK_INSTANCE_ID,
            "operation_id": operation_identity,
            "transaction_epoch": "epoch-1",
            "package_digest": hashlib.sha256(
                f"package:{operation_identity}".encode("ascii")
            ).hexdigest(),
            "guard_publication_digest": hashlib.sha256(
                f"guard:{operation_identity}".encode("ascii")
            ).hexdigest(),
            "marker_digest": "0" * 64,
            "published_at": TIMESTAMP,
        }
        marker["marker_digest"] = candidate_marker_digest(marker)
        return marker

    def candidate_enumeration(
        self,
        operation_ids: list[str],
        *,
        snapshot: CleanLookupAuthoritySnapshot | None = None,
    ) -> ActiveCandidateMarkerEnumeration:
        ordered = tuple(sorted(operation_ids))
        return ActiveCandidateMarkerEnumeration(
            clean_authority_snapshot=snapshot or self.authority_snapshot(),
            candidate_count=len(ordered),
            operation_ids=ordered,
            marker_locators=tuple(
                candidate_marker_locator(operation_identity)
                for operation_identity in ordered
            ),
            markers=tuple(self.marker(operation_identity) for operation_identity in ordered),
        )

    def build(
        self,
        records: list[dict[str, object]],
        candidate_operation_ids: list[str],
    ) -> cross.BoundedCrossNamespaceOperationSeedUnion:
        inventory = self.inventory(records)
        return cross.build_bounded_cross_namespace_operation_seed_union(
            expected_task_instance_id=TASK_INSTANCE_ID,
            reservation_inventory=inventory,
            reservation_accounting_snapshot=self.accounting(inventory),
            candidate_enumeration=self.candidate_enumeration(candidate_operation_ids),
        )

    def test_mixed_reservation_candidate_union_is_canonical_and_zero_authority(self) -> None:
        operation_one = self.derived_operation(1)
        operation_two = self.derived_operation(2)
        operation_three = self.derived_operation(3)
        operation_five = self.derived_operation(5)
        candidate_only = self.candidate_only_operation("only")
        result = self.build(
            [
                self.reservation("reservation-held", ordinal=4, state="held"),
                self.reservation(
                    "reservation-owned",
                    ordinal=1,
                    state="operation_owned",
                ),
                self.reservation(
                    "reservation-reclaimable",
                    ordinal=2,
                    state="reclaimable",
                ),
                self.reservation(
                    "reservation-released",
                    ordinal=3,
                    state="released",
                ),
                self.reservation(
                    "reservation-held-seeded",
                    ordinal=5,
                    state="held",
                    operation_identity=operation_five,
                ),
            ],
            [operation_one, candidate_only],
        )

        expected_operations = tuple(
            sorted(
                {
                    operation_one,
                    operation_two,
                    operation_three,
                    operation_five,
                    candidate_only,
                }
            )
        )
        self.assertEqual(expected_operations, result.operation_ids)
        self.assertEqual(len(expected_operations), result.operation_count)
        self.assertEqual(("reservation-held",), result.accounting_only_reservation_ids)
        self.assertEqual(
            tuple(sorted({operation_one, operation_two, operation_three, operation_five})),
            result.reservation_operation_ids,
        )
        self.assertEqual(tuple(sorted((operation_one, candidate_only))), result.candidate_operation_ids)
        seeds = {seed.operation_id: seed for seed in result.seeds}
        self.assertTrue(seeds[operation_one].candidate_marker_present)
        self.assertEqual(("reservation-owned",), seeds[operation_one].reservation_ids)
        self.assertEqual(("operation_owned",), seeds[operation_one].reservation_states)
        self.assertTrue(seeds[candidate_only].candidate_marker_present)
        self.assertEqual((), seeds[candidate_only].reservation_ids)
        self.assertFalse(seeds[operation_two].candidate_marker_present)

        self.assertFalse(result.namespace_completeness_proven)
        self.assertFalse(result.fresh_capacity_admission_granted)
        self.assertEqual(0, result.business_write_count)
        self.assertFalse(result.write_authority_granted)
        for field_name in (
            "namespace_completeness_proven",
            "fresh_capacity_admission_granted",
            "business_write_count",
            "write_authority_granted",
        ):
            self.assertNotIn(
                field_name,
                signature(cross.BoundedCrossNamespaceOperationSeedUnion).parameters,
            )
        with self.assertRaises(FrozenInstanceError):
            result.write_authority_granted = True  # type: ignore[misc]

    def test_empty_inputs_produce_empty_union(self) -> None:
        result = self.build([], [])
        self.assertEqual(0, result.reservation_count)
        self.assertEqual(0, result.candidate_count)
        self.assertEqual(0, result.operation_count)
        self.assertEqual((), result.operation_ids)
        self.assertEqual((), result.seeds)
        self.assertEqual((), result.accounting_only_reservation_ids)

    def test_multiple_reservations_for_one_operation_are_grouped_not_double_counted(self) -> None:
        shared_operation = self.derived_operation(7)
        first = self.reservation(
            "reservation-a",
            ordinal=7,
            state="operation_owned",
            operation_identity=shared_operation,
        )
        second = self.reservation(
            "reservation-b",
            ordinal=7,
            state="reclaimable",
            operation_identity=shared_operation,
        )
        result = self.build([first, second], [shared_operation])
        self.assertEqual(1, result.operation_count)
        self.assertEqual((shared_operation,), result.operation_ids)
        self.assertEqual(
            ("reservation-a", "reservation-b"),
            result.seeds[0].reservation_ids,
        )
        self.assertEqual(
            ("operation_owned", "reclaimable"),
            result.seeds[0].reservation_states,
        )

    def test_reservation_operation_identity_is_recomputed_not_trusted(self) -> None:
        forged = self.reservation(
            "reservation-forged",
            ordinal=1,
            state="operation_owned",
            operation_identity="f" * 64,
        )
        inventory = self.inventory([forged])
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "does not match deterministic identity",
        ):
            cross.build_bounded_cross_namespace_operation_seed_union(
                expected_task_instance_id=TASK_INSTANCE_ID,
                reservation_inventory=inventory,
                reservation_accounting_snapshot=self.accounting(inventory),
                candidate_enumeration=self.candidate_enumeration([]),
            )

    def test_inventory_and_accounting_snapshot_are_strictly_revalidated(self) -> None:
        record = self.reservation(
            "reservation-1",
            ordinal=1,
            state="operation_owned",
        )
        inventory = self.inventory([record])
        accounting = self.accounting(inventory)
        enumeration = self.candidate_enumeration([])

        cases: list[tuple[object, object]] = [
            (object(), accounting),
            (inventory, object()),
            (inventory, replace(accounting, task_instance_id="task-instance-2")),
            (inventory, replace(accounting, reservation_count=0)),
            (inventory, replace(accounting, ledger_digest="f" * 63)),
            (inventory, replace(accounting, held_total_bytes=0)),
        ]
        for supplied_inventory, supplied_accounting in cases:
            with self.subTest(
                inventory_type=type(supplied_inventory).__name__,
                accounting_type=type(supplied_accounting).__name__,
            ):
                with self.assertRaises(ContinuationCanonicalJsonError):
                    cross.build_bounded_cross_namespace_operation_seed_union(
                        expected_task_instance_id=TASK_INSTANCE_ID,
                        reservation_inventory=supplied_inventory,  # type: ignore[arg-type]
                        reservation_accounting_snapshot=supplied_accounting,  # type: ignore[arg-type]
                        candidate_enumeration=enumeration,
                    )

        forged_inventory = replace(
            inventory,
            reservation_record_bytes=(b"{}",),
        )
        with self.assertRaises(ContinuationCanonicalJsonError):
            cross.build_bounded_cross_namespace_operation_seed_union(
                expected_task_instance_id=TASK_INSTANCE_ID,
                reservation_inventory=forged_inventory,
                reservation_accounting_snapshot=accounting,
                candidate_enumeration=enumeration,
            )

        forged_authority = replace(accounting)
        object.__setattr__(forged_authority, "business_write_count", False)
        with self.assertRaises(ContinuationCanonicalJsonError):
            cross.build_bounded_cross_namespace_operation_seed_union(
                expected_task_instance_id=TASK_INSTANCE_ID,
                reservation_inventory=inventory,
                reservation_accounting_snapshot=forged_authority,
                candidate_enumeration=enumeration,
            )

    def test_accounting_entry_order_and_fields_are_bound_to_inventory(self) -> None:
        records = [
            self.reservation(
                "reservation-a",
                ordinal=1,
                state="operation_owned",
            ),
            self.reservation(
                "reservation-b",
                ordinal=2,
                state="reclaimable",
            ),
        ]
        inventory = self.inventory(records)
        accounting = self.accounting(inventory)
        enumeration = self.candidate_enumeration([])

        with self.assertRaises(ContinuationCanonicalJsonError):
            cross.build_bounded_cross_namespace_operation_seed_union(
                expected_task_instance_id=TASK_INSTANCE_ID,
                reservation_inventory=inventory,
                reservation_accounting_snapshot=replace(
                    accounting,
                    entries=tuple(reversed(accounting.entries)),
                ),
                candidate_enumeration=enumeration,
            )

        changed_entry = replace(
            accounting.entries[0],
            resolution_extra_bytes=accounting.entries[0].resolution_extra_bytes + 1,
        )
        with self.assertRaises(ContinuationCanonicalJsonError):
            cross.build_bounded_cross_namespace_operation_seed_union(
                expected_task_instance_id=TASK_INSTANCE_ID,
                reservation_inventory=inventory,
                reservation_accounting_snapshot=replace(
                    accounting,
                    entries=(changed_entry, *accounting.entries[1:]),
                ),
                candidate_enumeration=enumeration,
            )

    def test_candidate_enumeration_snapshot_order_locator_and_marker_are_revalidated(self) -> None:
        operation_a = self.candidate_only_operation("a")
        operation_b = self.candidate_only_operation("b")
        enumeration = self.candidate_enumeration([operation_a, operation_b])
        inventory = self.inventory([])
        accounting = self.accounting(inventory)

        bad_snapshot = replace(
            enumeration.clean_authority_snapshot,
            snapshot_digest="f" * 64,
        )
        cases = (
            replace(enumeration, clean_authority_snapshot=bad_snapshot),
            replace(enumeration, operation_ids=tuple(reversed(enumeration.operation_ids))),
            replace(
                enumeration,
                marker_locators=("candidates/wrong.json", *enumeration.marker_locators[1:]),
            ),
            replace(
                enumeration,
                markers=(self.marker("f" * 64), *enumeration.markers[1:]),
            ),
            replace(enumeration, candidate_count=False),
            replace(enumeration, candidate_count=65),
        )
        for candidate_input in cases:
            with self.subTest(candidate_count=candidate_input.candidate_count):
                with self.assertRaises(ContinuationCanonicalJsonError):
                    cross.build_bounded_cross_namespace_operation_seed_union(
                        expected_task_instance_id=TASK_INSTANCE_ID,
                        reservation_inventory=inventory,
                        reservation_accounting_snapshot=accounting,
                        candidate_enumeration=candidate_input,
                    )

    def test_distinct_union_limit_fails_on_sixty_fifth_seed(self) -> None:
        candidate_operations = [
            hashlib.sha256(f"candidate-{index}".encode("ascii")).hexdigest()
            for index in range(cross.CROSS_NAMESPACE_OPERATION_SEED_LIMIT)
        ]
        extra_reservation = self.reservation(
            "reservation-extra",
            ordinal=900,
            state="operation_owned",
        )
        inventory = self.inventory([extra_reservation])
        with self.assertRaises(cross.OperationSeedUnionLimitExceeded) as captured:
            cross.build_bounded_cross_namespace_operation_seed_union(
                expected_task_instance_id=TASK_INSTANCE_ID,
                reservation_inventory=inventory,
                reservation_accounting_snapshot=self.accounting(inventory),
                candidate_enumeration=self.candidate_enumeration(candidate_operations),
            )
        self.assertEqual(cross.CROSS_NAMESPACE_OPERATION_SEED_LIMIT, captured.exception.limit)
        self.assertEqual(65, captured.exception.observed_count)

        overlap_operation = candidate_operations[0]
        overlap = self.reservation(
            "reservation-overlap",
            ordinal=901,
            state="operation_owned",
            operation_identity=overlap_operation,
        )
        overlap["lease_id"] = "lease-901"
        overlap["generation"] = 901
        overlap["client_request_id"] = "request-901"
        deterministic_overlap = operation_id(
            task_instance_id=TASK_INSTANCE_ID,
            lease_id="lease-901",
            generation=901,
            client_request_id="request-901",
        )
        candidate_operations[0] = deterministic_overlap
        overlap["operation_id"] = deterministic_overlap
        self._rehash_reservation(overlap)
        overlap_inventory = self.inventory([overlap])
        result = cross.build_bounded_cross_namespace_operation_seed_union(
            expected_task_instance_id=TASK_INSTANCE_ID,
            reservation_inventory=overlap_inventory,
            reservation_accounting_snapshot=self.accounting(overlap_inventory),
            candidate_enumeration=self.candidate_enumeration(candidate_operations),
        )
        self.assertEqual(64, result.operation_count)

    def test_module_is_pure_dependency_light_and_does_not_import_runtime_observers(self) -> None:
        record = self.reservation(
            "reservation-1",
            ordinal=1,
            state="operation_owned",
        )
        with patch("builtins.open", side_effect=AssertionError("pure union must not open")):
            result = self.build([record], [])
        self.assertEqual(1, result.operation_count)

        module_path = (
            ROOT
            / "ai_context_framework"
            / "continuation_reservation_cross_namespace.py"
        )
        source = module_path.read_text(encoding="utf-8")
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
                "collections.abc",
                "dataclasses",
                "typing",
                "ai_context_framework.continuation_operation",
                "ai_context_framework.continuation_receipt_index",
                "ai_context_framework.continuation_receipt_index_candidate_enumeration",
                "ai_context_framework.continuation_reservation",
                "ai_context_framework.continuation_reservation_enumeration",
                "ai_context_framework.continuation_transaction_contracts",
                "ai_context_framework.continuation_transaction_guard",
            },
            imported,
        )
        for forbidden in (
            "continuation_receipt_index_observation",
            "continuation_reservation_storage",
            "continuation_transaction import",
            "commands.",
            "os.scandir",
            ".read_bytes(",
            ".write_bytes(",
            "GetDiskFreeSpaceExW",
        ):
            self.assertNotIn(forbidden, source)


if __name__ == "__main__":
    unittest.main()
