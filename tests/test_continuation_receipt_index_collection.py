from __future__ import annotations

import ast
import copy
import unittest
from pathlib import Path
from unittest.mock import patch

from ai_context_framework import continuation_receipt_index_collection as collection
from ai_context_framework.continuation_operation import operation_id
from ai_context_framework.continuation_receipt_index import (
    validate_receipt_index_entry,
)
from ai_context_framework.continuation_transaction_contracts import (
    ContinuationCanonicalJsonError,
    transaction_package_digest,
)
from ai_context_framework.continuation_transaction_guard import (
    build_initial_transaction_guard,
)
from tests import test_continuation_receipt_index_projection as projection_fixtures


ABSENT = ("verified_absent", None)
UNKNOWN = ("unknown", None)


class ReceiptIndexCollectionTests(unittest.TestCase):
    @staticmethod
    def fixtures() -> tuple[dict[str, object], ...]:
        package = projection_fixtures.ReceiptIndexProjectionTests.package()
        marker = projection_fixtures.ReceiptIndexProjectionTests.marker(package)
        guard = projection_fixtures.ReceiptIndexProjectionTests.guard()
        receipt = projection_fixtures.ReceiptIndexProjectionTests.receipt()
        return package, marker, guard, receipt

    @staticmethod
    def assemble(
        *,
        marker: tuple[str, object | None] = ABSENT,
        package: tuple[str, object | None] = ABSENT,
        guard: tuple[str, object | None] = ABSENT,
        receipt: tuple[str, object | None] = ABSENT,
    ) -> collection.ReceiptIndexOperationAssembly:
        expected_operation_id = operation_id(
            task_instance_id=projection_fixtures.TASK_INSTANCE_ID,
            lease_id=projection_fixtures.LEASE_ID,
            generation=projection_fixtures.GENERATION,
            client_request_id=projection_fixtures.CLIENT_REQUEST_ID,
        )
        return collection.assemble_receipt_index_operation_entries(
            expected_task_instance_id=projection_fixtures.TASK_INSTANCE_ID,
            expected_operation_id=expected_operation_id,
            candidate_marker_observation=marker,
            candidate_package_observation=package,
            transaction_guard_observation=guard,
            terminal_receipt_observation=receipt,
        )

    @staticmethod
    def other_package() -> dict[str, object]:
        package = projection_fixtures.ReceiptIndexProjectionTests.package()
        package["client_request_id"] = "request-2"
        package["operation_id"] = operation_id(
            task_instance_id=projection_fixtures.TASK_INSTANCE_ID,
            lease_id=projection_fixtures.LEASE_ID,
            generation=projection_fixtures.GENERATION,
            client_request_id="request-2",
        )
        package["package_digest"] = transaction_package_digest(package)
        return package

    def test_all_three_namespaces_are_retained_and_canonically_sorted(self) -> None:
        package, marker, guard, receipt = self.fixtures()
        before = copy.deepcopy((package, marker, guard, receipt))

        result = self.assemble(
            marker=("present", marker),
            package=("present", package),
            guard=("present", guard),
            receipt=("present", receipt),
        )

        self.assertEqual("complete", result.completeness)
        self.assertEqual((), result.reason_codes)
        self.assertEqual((), result.seed_operation_ids)
        self.assertEqual(
            [
                f"receipts/{result.operation_id}.json",
                "transaction-guard.json",
                f"transactions/{result.operation_id}/package.json",
            ],
            [entry["record_locator"] for entry in result.entries],
        )
        self.assertEqual(before, (package, marker, guard, receipt))

    def test_all_verified_absent_is_complete_empty(self) -> None:
        result = self.assemble()
        self.assertEqual("complete", result.completeness)
        self.assertEqual((), result.entries)
        self.assertEqual((), result.reason_codes)
        self.assertEqual((), result.seed_operation_ids)

    def test_package_without_formal_marker_is_ignored(self) -> None:
        package = projection_fixtures.ReceiptIndexProjectionTests.package()
        for observation in (("present", package), UNKNOWN):
            with self.subTest(observation=observation[0]):
                result = self.assemble(package=observation)
                self.assertEqual("complete", result.completeness)
                self.assertEqual((), result.entries)
                self.assertEqual((), result.reason_codes)

    def test_present_marker_with_missing_package_is_partial(self) -> None:
        package = projection_fixtures.ReceiptIndexProjectionTests.package()
        marker = projection_fixtures.ReceiptIndexProjectionTests.marker(package)

        result = self.assemble(marker=("present", marker))

        self.assertEqual("partial", result.completeness)
        self.assertEqual(("candidate_package_missing",), result.reason_codes)
        self.assertEqual((), result.entries)

    def test_unknown_outweighs_partial_and_retains_valid_entries(self) -> None:
        package, marker, _, receipt = self.fixtures()
        partial_and_unknown = self.assemble(
            marker=("present", marker),
            package=ABSENT,
            guard=UNKNOWN,
        )
        self.assertEqual("unknown", partial_and_unknown.completeness)
        self.assertEqual(
            ("candidate_package_missing", "transaction_guard_unknown"),
            partial_and_unknown.reason_codes,
        )

        valid_entries_retained = self.assemble(
            marker=("present", marker),
            package=("present", package),
            guard=UNKNOWN,
            receipt=("present", receipt),
        )
        self.assertEqual("unknown", valid_entries_retained.completeness)
        self.assertEqual(2, len(valid_entries_retained.entries))
        self.assertEqual(
            {"candidate_package", "terminal_receipt"},
            {entry["entry_type"] for entry in valid_entries_retained.entries},
        )

    def test_each_relevant_unknown_state_is_fail_closed(self) -> None:
        package = projection_fixtures.ReceiptIndexProjectionTests.package()
        marker = projection_fixtures.ReceiptIndexProjectionTests.marker(package)
        cases = (
            (UNKNOWN, ABSENT, ABSENT, ABSENT, "candidate_marker_unknown"),
            (("present", marker), UNKNOWN, ABSENT, ABSENT, "candidate_package_unknown"),
            (ABSENT, ABSENT, UNKNOWN, ABSENT, "transaction_guard_unknown"),
            (ABSENT, ABSENT, ABSENT, UNKNOWN, "terminal_receipt_unknown"),
        )
        for marker_obs, package_obs, guard_obs, receipt_obs, reason in cases:
            with self.subTest(reason=reason):
                result = self.assemble(
                    marker=marker_obs,
                    package=package_obs,
                    guard=guard_obs,
                    receipt=receipt_obs,
                )
                self.assertEqual("unknown", result.completeness)
                self.assertIn(reason, result.reason_codes)

    def test_global_guard_for_another_operation_becomes_a_seed(self) -> None:
        other_package = self.other_package()
        other_guard = build_initial_transaction_guard(
            other_package,
            updated_at=projection_fixtures.TIMESTAMP,
        )

        result = self.assemble(guard=("present", other_guard))

        self.assertEqual("complete", result.completeness)
        self.assertEqual((), result.entries)
        self.assertEqual((other_package["operation_id"],), result.seed_operation_ids)

    def test_projection_identity_or_digest_failures_become_unknown(self) -> None:
        other_package = self.other_package()
        other_marker = projection_fixtures.ReceiptIndexProjectionTests.marker(
            other_package
        )
        candidate_mismatch = self.assemble(
            marker=("present", other_marker),
            package=("present", other_package),
        )
        self.assertEqual("unknown", candidate_mismatch.completeness)
        self.assertIn("candidate_operation_mismatch", candidate_mismatch.reason_codes)

        bad_guard = projection_fixtures.ReceiptIndexProjectionTests.guard()
        bad_guard["guard_digest"] = "0" * 64
        guard_invalid = self.assemble(guard=("present", bad_guard))
        self.assertEqual("unknown", guard_invalid.completeness)
        self.assertIn("transaction_guard_invalid", guard_invalid.reason_codes)

        bad_receipt = projection_fixtures.ReceiptIndexProjectionTests.receipt()
        bad_receipt["receipt_digest"] = "0" * 64
        receipt_invalid = self.assemble(receipt=("present", bad_receipt))
        self.assertEqual("unknown", receipt_invalid.completeness)
        self.assertIn("terminal_receipt_invalid", receipt_invalid.reason_codes)

    def test_terminal_receipt_for_another_operation_is_unknown_not_seeded(self) -> None:
        other_package = self.other_package()
        other_receipt = projection_fixtures.build_terminal_receipt(
            other_package,
            terminal_outcome="committed",
            domain_outcome="released_to_running_handoff",
            published_at=projection_fixtures.TIMESTAMP,
        )

        result = self.assemble(receipt=("present", other_receipt))

        self.assertEqual("unknown", result.completeness)
        self.assertIn("terminal_receipt_operation_mismatch", result.reason_codes)
        self.assertEqual((), result.seed_operation_ids)

    def test_invalid_observation_envelopes_are_contract_errors(self) -> None:
        invalid = (
            ("present", None),
            ("verified_absent", {}),
            ("unknown", {}),
            ("invalid", None),
            ["verified_absent", None],
        )
        for observation in invalid:
            with self.subTest(observation=observation):
                with self.assertRaises(ContinuationCanonicalJsonError):
                    self.assemble(marker=observation)  # type: ignore[arg-type]

    def test_duplicate_locator_and_typed_identity_are_rejected(self) -> None:
        operation = operation_id(
            task_instance_id=projection_fixtures.TASK_INSTANCE_ID,
            lease_id=projection_fixtures.LEASE_ID,
            generation=projection_fixtures.GENERATION,
            client_request_id=projection_fixtures.CLIENT_REQUEST_ID,
        )
        candidate_entry = validate_receipt_index_entry(
            {
                "entry_type": "candidate_package",
                "operation_id": operation,
                "client_request_id": projection_fixtures.CLIENT_REQUEST_ID,
                "lease_id": projection_fixtures.LEASE_ID,
                "generation": projection_fixtures.GENERATION,
                "record_digest": "1" * 64,
                "record_locator": "duplicate.json",
            }
        )
        duplicate_locator = validate_receipt_index_entry(
            {
                **candidate_entry,
                "entry_type": "terminal_receipt",
                "record_digest": "2" * 64,
            }
        )
        duplicate_type = validate_receipt_index_entry(
            {
                **candidate_entry,
                "record_digest": "3" * 64,
                "record_locator": "other.json",
            }
        )

        package = projection_fixtures.ReceiptIndexProjectionTests.package()
        marker = projection_fixtures.ReceiptIndexProjectionTests.marker(package)
        receipt = projection_fixtures.ReceiptIndexProjectionTests.receipt()
        with patch.object(
            collection,
            "build_candidate_package_index_entry",
            return_value=candidate_entry,
        ), patch.object(
            collection,
            "build_terminal_receipt_index_entry",
            return_value=duplicate_locator,
        ):
            with self.assertRaisesRegex(
                ContinuationCanonicalJsonError,
                "duplicate record locators",
            ):
                self.assemble(
                    marker=("present", marker),
                    package=("present", package),
                    receipt=("present", receipt),
                )

        with patch.object(
            collection,
            "build_candidate_package_index_entry",
            return_value=candidate_entry,
        ), patch.object(
            collection,
            "build_terminal_receipt_index_entry",
            return_value=duplicate_type,
        ):
            with self.assertRaisesRegex(
                ContinuationCanonicalJsonError,
                "repeats an entry type",
            ):
                self.assemble(
                    marker=("present", marker),
                    package=("present", package),
                    receipt=("present", receipt),
                )

    def test_collection_module_has_no_io_scan_lock_or_facade_dependency(self) -> None:
        source = Path(collection.__file__).read_text(encoding="utf-8")
        tree = ast.parse(source)
        imported_modules: set[str] = set()
        called_attributes: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported_modules.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported_modules.add(node.module)
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                called_attributes.add(node.func.attr)

        forbidden_imports = {
            "ai_context_framework.continuation_transaction",
            "ai_context_framework.continuation_transaction_storage",
            "ai_context_framework.continuation_receipt_index_storage",
        }
        for module_name in imported_modules:
            self.assertFalse(
                module_name in forbidden_imports
                or module_name.startswith("ai_context_framework.commands"),
                module_name,
            )
        self.assertTrue(
            called_attributes.isdisjoint(
                {
                    "read_bytes",
                    "write_bytes",
                    "open",
                    "iterdir",
                    "glob",
                    "rglob",
                    "mkdir",
                    "unlink",
                    "replace",
                    "acquire",
                }
            )
        )


if __name__ == "__main__":
    unittest.main()
