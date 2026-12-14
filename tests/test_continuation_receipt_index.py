from __future__ import annotations

import ast
import copy
import unittest
from pathlib import Path

from ai_context_framework import continuation_receipt_index as receipt_index
from ai_context_framework.continuation_transaction_contracts import (
    ContinuationCanonicalJsonError,
    ContinuationLookupIncomplete,
)
from ai_context_framework.continuation_transaction_guard import (
    build_initial_lookup_authority,
)


TIMESTAMP = "2026-10-03T09:00:00Z"
OPERATION_A = "4" * 64
OPERATION_B = "5" * 64


class ReceiptIndexContractTests(unittest.TestCase):
    def entry(
        self,
        entry_type: str,
        *,
        operation_id: str = OPERATION_A,
        locator: str | None = None,
    ) -> dict[str, object]:
        if locator is None:
            locator = {
                "terminal_receipt": f"receipts/{operation_id}.json",
                "candidate_package": f"transactions/{operation_id}/package.json",
                "transaction_guard": "transaction_guard.json",
            }[entry_type]
        return {
            "entry_type": entry_type,
            "operation_id": operation_id,
            "client_request_id": "request-1",
            "lease_id": "lease-1",
            "generation": 7,
            "record_digest": {
                "terminal_receipt": "a" * 64,
                "candidate_package": "b" * 64,
                "transaction_guard": "c" * 64,
            }[entry_type],
            "record_locator": locator,
        }

    def record(
        self,
        entries: list[dict[str, object]] | None = None,
        *,
        completeness: str = "complete",
        authority_epoch: int = 1,
        authority_revision: int = 0,
        covered_start: str = "operations/" + "0" * 64,
        covered_end: str = "operations/" + "f" * 64,
    ) -> dict[str, object]:
        if entries is None:
            entries = [self.entry("terminal_receipt")]
        entries = sorted(
            entries,
            key=lambda entry: (
                str(entry["record_locator"]),
                str(entry["entry_type"]),
                str(entry["operation_id"]),
            ),
        )
        record: dict[str, object] = {
            "schema_version": receipt_index.RECEIPT_INDEX_SCHEMA_VERSION,
            "shard": "shard-1",
            "covered_path_start": covered_start,
            "covered_path_end": covered_end,
            "last_rebuilt_revision": 1,
            "authority_epoch": authority_epoch,
            "coverage_through_authority_revision": authority_revision,
            "coverage_snapshot_digest": "0" * 64,
            "completeness": completeness,
            "index_digest": "0" * 64,
            "entries": entries,
            "updated_at": TIMESTAMP,
            "task_instance_id": "task-1",
        }
        record["coverage_snapshot_digest"] = receipt_index.coverage_snapshot_digest(
            record
        )
        record["index_digest"] = receipt_index.receipt_index_digest(record)
        return record

    def authority_snapshot(self) -> receipt_index.CleanLookupAuthoritySnapshot:
        authority = build_initial_lookup_authority(
            task_instance_id="task-1",
            updated_at=TIMESTAMP,
        )
        return receipt_index.CleanLookupAuthoritySnapshot.from_verified_authority(
            authority
        )

    def test_frozen_golden_snapshot_digests_and_virtual_key(self) -> None:
        authority = build_initial_lookup_authority(
            task_instance_id="task-1",
            updated_at=TIMESTAMP,
        )
        self.assertEqual(
            "be2f3bb0ca58342d315df9174a9491cebc8547e1bb73503f89a0ee577d005356",
            receipt_index.lookup_authority_snapshot_digest(authority),
        )
        golden = self.record(
            [
                {
                    "entry_type": "terminal_receipt",
                    "operation_id": (
                        "41c7275e1c173d6bf11d36821a94912e740ba855395ab1acb0ab6dec2b851e5a"
                    ),
                    "client_request_id": "req-1",
                    "lease_id": "lease-1",
                    "generation": 7,
                    "record_digest": "a" * 64,
                    "record_locator": (
                        "receipts/41c7275e1c173d6bf11d36821a94912e740ba855395ab1acb0ab6dec2b851e5a.json"
                    ),
                }
            ],
            authority_revision=1,
        )
        self.assertEqual(
            "4862d0d5c4e7885f8eed5bb323042931a1960835887c61c42ee40bb9e1d818db",
            golden["coverage_snapshot_digest"],
        )
        self.assertEqual(
            "operations/" + OPERATION_A,
            receipt_index.virtual_operation_key(OPERATION_A),
        )

    def test_strict_validator_accepts_complete_canonical_record(self) -> None:
        record = self.record()
        self.assertEqual(record, receipt_index.validate_receipt_index(record))

    def test_validator_rejects_fields_digests_ranges_order_and_duplicates(self) -> None:
        record = self.record()
        invalid_extra = dict(record, unexpected=True)
        with self.assertRaises(ContinuationCanonicalJsonError):
            receipt_index.validate_receipt_index(invalid_extra)

        invalid_digest = dict(record, index_digest="f" * 64)
        with self.assertRaises(ContinuationCanonicalJsonError):
            receipt_index.validate_receipt_index(invalid_digest)

        reversed_range = self.record(
            covered_start="operations/" + "f" * 64,
            covered_end="operations/" + "0" * 64,
        )
        with self.assertRaises(ContinuationCanonicalJsonError):
            receipt_index.validate_receipt_index(reversed_range)

        entries = [
            self.entry("candidate_package"),
            self.entry("terminal_receipt"),
        ]
        misordered = self.record(entries)
        misordered["entries"] = list(reversed(misordered["entries"]))
        misordered["coverage_snapshot_digest"] = receipt_index.coverage_snapshot_digest(
            misordered
        )
        misordered["index_digest"] = receipt_index.receipt_index_digest(misordered)
        with self.assertRaises(ContinuationCanonicalJsonError):
            receipt_index.validate_receipt_index(misordered)

        duplicate = self.record([self.entry("terminal_receipt")] * 2)
        with self.assertRaises(ContinuationCanonicalJsonError):
            receipt_index.validate_receipt_index(duplicate)

    def test_complete_coverage_accepts_all_namespaces_for_one_operation(self) -> None:
        entries = [
            self.entry("candidate_package"),
            self.entry("transaction_guard"),
            self.entry("terminal_receipt"),
        ]
        record = self.record(entries)
        verified = receipt_index.verify_receipt_index_coverage(
            record,
            clean_authority_snapshot=self.authority_snapshot(),
            verified_entries=list(reversed(entries)),
            query_operation_id=OPERATION_A,
        )
        self.assertEqual(record, verified)

    def test_complete_empty_range_can_prove_exact_absence(self) -> None:
        record = self.record([])
        verified = receipt_index.verify_receipt_index_coverage(
            record,
            clean_authority_snapshot=self.authority_snapshot(),
            verified_entries=[],
            query_operation_id=OPERATION_A,
        )
        self.assertEqual([], verified["entries"])

    def test_partial_unknown_and_stale_authority_fail_closed(self) -> None:
        snapshot = self.authority_snapshot()
        for completeness in ("partial", "unknown"):
            with self.subTest(completeness=completeness):
                record = self.record(completeness=completeness)
                with self.assertRaises(ContinuationLookupIncomplete):
                    receipt_index.verify_receipt_index_coverage(
                        record,
                        clean_authority_snapshot=snapshot,
                        verified_entries=record["entries"],
                    )

        stale_revision = self.record(authority_revision=1)
        with self.assertRaises(ContinuationLookupIncomplete):
            receipt_index.verify_receipt_index_coverage(
                stale_revision,
                clean_authority_snapshot=snapshot,
                verified_entries=stale_revision["entries"],
            )

        stale_epoch = self.record(authority_epoch=2)
        with self.assertRaises(ContinuationLookupIncomplete):
            receipt_index.verify_receipt_index_coverage(
                stale_epoch,
                clean_authority_snapshot=snapshot,
                verified_entries=stale_epoch["entries"],
            )

    def test_omitted_namespace_and_range_mismatch_cannot_prove_absence(self) -> None:
        complete_entries = [
            self.entry("candidate_package"),
            self.entry("transaction_guard"),
        ]
        omitted = self.record(complete_entries[1:])
        with self.assertRaises(ContinuationLookupIncomplete):
            receipt_index.verify_receipt_index_coverage(
                omitted,
                clean_authority_snapshot=self.authority_snapshot(),
                verified_entries=complete_entries,
                query_operation_id=OPERATION_A,
            )

        single_key = receipt_index.virtual_operation_key(OPERATION_A)
        bounded = self.record(
            [self.entry("terminal_receipt")],
            covered_start=single_key,
            covered_end=single_key,
        )
        with self.assertRaises(ContinuationLookupIncomplete):
            receipt_index.verify_receipt_index_coverage(
                bounded,
                clean_authority_snapshot=self.authority_snapshot(),
                verified_entries=bounded["entries"],
                query_operation_id=OPERATION_B,
            )

        outside_entry = self.record(
            [self.entry("terminal_receipt", operation_id=OPERATION_B)],
            covered_start=single_key,
            covered_end=single_key,
        )
        with self.assertRaises(ContinuationCanonicalJsonError):
            receipt_index.validate_receipt_index(outside_entry)

    def test_corrupt_snapshot_and_invalid_operation_identity_are_rejected(self) -> None:
        snapshot = self.authority_snapshot()
        corrupt_snapshot = receipt_index.CleanLookupAuthoritySnapshot(
            schema_version=snapshot.schema_version,
            task_instance_id=snapshot.task_instance_id,
            authority_epoch=snapshot.authority_epoch,
            authority_revision=snapshot.authority_revision,
            snapshot_digest="f" * 64,
        )
        with self.assertRaises(ContinuationCanonicalJsonError):
            receipt_index.verify_receipt_index_coverage(
                self.record(),
                clean_authority_snapshot=corrupt_snapshot,
                verified_entries=self.record()["entries"],
            )
        with self.assertRaises(ContinuationCanonicalJsonError):
            receipt_index.virtual_operation_key("operation-1")

    def test_module_remains_dependency_light_and_io_free(self) -> None:
        path = (
            Path(__file__).resolve().parents[1]
            / "ai_context_framework"
            / "continuation_receipt_index.py"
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
        self.assertNotIn(
            "ai_context_framework.continuation_transaction_storage",
            imported,
        )


if __name__ == "__main__":
    unittest.main()
