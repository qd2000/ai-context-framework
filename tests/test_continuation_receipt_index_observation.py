from __future__ import annotations

import ast
import tempfile
import unittest
from pathlib import Path

from ai_context_framework import continuation_receipt_index_observation as observation
from ai_context_framework.continuation_operation import operation_id
from ai_context_framework.continuation_transaction_contracts import (
    ContinuationLookupIncomplete,
    ContinuationRequestInvalid,
    canonical_json_bytes,
)
from ai_context_framework.continuation_transaction_guard import (
    TRANSACTION_GUARD_LOCATOR,
    build_initial_lookup_authority,
    build_initial_transaction_guard,
    candidate_marker_locator,
    lookup_authority_record_digest,
)
from ai_context_framework.continuation_transaction_storage import (
    _observe_optional_canonical_record,
    _resolve_runtime_locator,
)
from tests import test_continuation_receipt_index_projection as projection_fixtures


class ReceiptIndexObservationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.runtime_root = Path(self.temporary.name)
        self.expected_operation_id = operation_id(
            task_instance_id=projection_fixtures.TASK_INSTANCE_ID,
            lease_id=projection_fixtures.LEASE_ID,
            generation=projection_fixtures.GENERATION,
            client_request_id=projection_fixtures.CLIENT_REQUEST_ID,
        )

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def write_record(self, locator: str, record: dict[str, object]) -> None:
        path = self.runtime_root.joinpath(*locator.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(canonical_json_bytes(record))

    def authority(self) -> dict[str, object]:
        return build_initial_lookup_authority(
            task_instance_id=projection_fixtures.TASK_INSTANCE_ID,
            updated_at=projection_fixtures.TIMESTAMP,
        )

    def fixtures(self) -> tuple[dict[str, object], ...]:
        package = projection_fixtures.ReceiptIndexProjectionTests.package()
        marker = projection_fixtures.ReceiptIndexProjectionTests.marker(package)
        guard = projection_fixtures.ReceiptIndexProjectionTests.guard()
        receipt = projection_fixtures.ReceiptIndexProjectionTests.receipt()
        return package, marker, guard, receipt

    def observe(self, **overrides):
        arguments = {
            "expected_task_instance_id": projection_fixtures.TASK_INSTANCE_ID,
            "expected_operation_id": self.expected_operation_id,
            "verify_lookup_guard_cancellation_chain": lambda root, authority: (),
        }
        arguments.update(overrides)
        return observation.observe_receipt_index_operation_under_state_lock(
            self.runtime_root,
            **arguments,
        )

    def tree_snapshot(self) -> dict[str, bytes]:
        return {
            path.relative_to(self.runtime_root).as_posix(): path.read_bytes()
            for path in self.runtime_root.rglob("*")
            if path.is_file()
        }

    def test_clean_authority_all_absent_proves_exact_operation_absence(self) -> None:
        self.write_record(observation.LOOKUP_AUTHORITY_LOCATOR, self.authority())

        result = self.observe()

        self.assertIsNotNone(result.clean_authority_snapshot)
        self.assertEqual("complete", result.assembly.completeness)
        self.assertEqual((), result.assembly.entries)
        self.assertTrue(result.absence_proven)
        self.assertEqual((), result.reason_codes)

    def test_all_present_retains_three_entries_and_frozen_read_order(self) -> None:
        package, marker, guard, receipt = self.fixtures()
        self.write_record(observation.LOOKUP_AUTHORITY_LOCATOR, self.authority())
        self.write_record(
            f"receipts/{self.expected_operation_id}.json",
            receipt,
        )
        self.write_record(candidate_marker_locator(self.expected_operation_id), marker)
        self.write_record(
            f"transactions/{self.expected_operation_id}/package.json",
            package,
        )
        self.write_record(TRANSACTION_GUARD_LOCATOR, guard)
        before = self.tree_snapshot()
        events: list[str] = []

        def observer(path, validator):
            events.append(path.relative_to(self.runtime_root).as_posix())
            return _observe_optional_canonical_record(path, validator)

        def verify_chain(root, authority):
            events.append("<guard-cancellation-chain>")
            return ()

        result = self.observe(
            observe_optional_canonical_record=observer,
            verify_lookup_guard_cancellation_chain=verify_chain,
        )

        self.assertEqual(
            [
                "lookup-authority.json",
                "<guard-cancellation-chain>",
                f"receipts/{self.expected_operation_id}.json",
                f"candidates/{self.expected_operation_id}.json",
                f"transactions/{self.expected_operation_id}/package.json",
                "transaction-guard.json",
            ],
            events,
        )
        self.assertEqual("complete", result.assembly.completeness)
        self.assertEqual(3, len(result.assembly.entries))
        self.assertFalse(result.absence_proven)
        self.assertEqual(before, self.tree_snapshot())

    def test_missing_authority_downgrades_only_absence(self) -> None:
        absent = self.observe()
        self.assertIsNone(absent.clean_authority_snapshot)
        self.assertEqual("unknown", absent.assembly.completeness)
        self.assertFalse(absent.absence_proven)
        self.assertIn("lookup_authority_missing", absent.reason_codes)
        self.assertIn("candidate_marker_absence_unproven", absent.reason_codes)
        self.assertIn("terminal_receipt_absence_unproven", absent.reason_codes)
        self.assertIn("transaction_guard_absence_unproven", absent.reason_codes)

        package, marker, guard, receipt = self.fixtures()
        self.write_record(
            f"receipts/{self.expected_operation_id}.json",
            receipt,
        )
        self.write_record(candidate_marker_locator(self.expected_operation_id), marker)
        self.write_record(
            f"transactions/{self.expected_operation_id}/package.json",
            package,
        )
        self.write_record(TRANSACTION_GUARD_LOCATOR, guard)
        present = self.observe()
        self.assertIsNone(present.clean_authority_snapshot)
        self.assertEqual("complete", present.assembly.completeness)
        self.assertEqual(3, len(present.assembly.entries))
        self.assertFalse(present.absence_proven)
        self.assertEqual(("lookup_authority_missing",), present.reason_codes)

    def test_nonclean_authority_and_cancellation_failure_do_not_prove_absence(self) -> None:
        for state in ("publishing", "needs_review"):
            authority = self.authority()
            authority["state"] = state
            if state == "publishing":
                authority["authority_revision"] = 1
                authority["record_revision"] = 2
                authority["pending"] = {
                    "operation_id": self.expected_operation_id,
                    "namespace": "receipt",
                    "action": "create",
                    "record_locator": f"receipts/{self.expected_operation_id}.json",
                    "expected_record_digest": None,
                    "new_record_digest": "f" * 64,
                    "staged_record_locator": (
                        f"transactions/{self.expected_operation_id}/staged-receipt.json"
                    ),
                }
            authority["record_digest"] = lookup_authority_record_digest(authority)
            self.write_record(observation.LOOKUP_AUTHORITY_LOCATOR, authority)
            with self.subTest(state=state):
                result = self.observe()
                self.assertIsNone(result.clean_authority_snapshot)
                self.assertEqual("unknown", result.assembly.completeness)
                self.assertIn("lookup_authority_not_clean", result.reason_codes)

        self.write_record(observation.LOOKUP_AUTHORITY_LOCATOR, self.authority())

        def fail_chain(root, authority):
            raise ContinuationLookupIncomplete("cancellation chain unavailable")

        failed_chain = self.observe(
            verify_lookup_guard_cancellation_chain=fail_chain,
        )
        self.assertIsNone(failed_chain.clean_authority_snapshot)
        self.assertIn(
            "lookup_authority_cancellation_chain_incomplete",
            failed_chain.reason_codes,
        )

    def test_marker_present_package_missing_is_known_partial(self) -> None:
        package = projection_fixtures.ReceiptIndexProjectionTests.package()
        marker = projection_fixtures.ReceiptIndexProjectionTests.marker(package)
        self.write_record(observation.LOOKUP_AUTHORITY_LOCATOR, self.authority())
        self.write_record(candidate_marker_locator(self.expected_operation_id), marker)

        result = self.observe()

        self.assertEqual("partial", result.assembly.completeness)
        self.assertIn("candidate_package_missing", result.reason_codes)
        self.assertFalse(result.absence_proven)

    def test_marker_absent_does_not_read_or_promote_orphan_package(self) -> None:
        package = projection_fixtures.ReceiptIndexProjectionTests.package()
        self.write_record(observation.LOOKUP_AUTHORITY_LOCATOR, self.authority())
        package_locator = f"transactions/{self.expected_operation_id}/package.json"
        self.write_record(package_locator, package)
        reads: list[str] = []

        def observer(path, validator):
            reads.append(path.relative_to(self.runtime_root).as_posix())
            return _observe_optional_canonical_record(path, validator)

        result = self.observe(observe_optional_canonical_record=observer)

        self.assertNotIn(package_locator, reads)
        self.assertEqual("complete", result.assembly.completeness)
        self.assertEqual((), result.assembly.entries)
        self.assertTrue(result.absence_proven)

    def test_other_operation_guard_is_returned_as_seed(self) -> None:
        self.write_record(observation.LOOKUP_AUTHORITY_LOCATOR, self.authority())
        other_package = projection_fixtures.ReceiptIndexProjectionTests.package()
        other_package["client_request_id"] = "request-2"
        other_package["operation_id"] = operation_id(
            task_instance_id=projection_fixtures.TASK_INSTANCE_ID,
            lease_id=projection_fixtures.LEASE_ID,
            generation=projection_fixtures.GENERATION,
            client_request_id="request-2",
        )
        from ai_context_framework.continuation_transaction_contracts import (
            transaction_package_digest,
        )

        other_package["package_digest"] = transaction_package_digest(other_package)
        other_guard = build_initial_transaction_guard(
            other_package,
            updated_at=projection_fixtures.TIMESTAMP,
        )
        self.write_record(TRANSACTION_GUARD_LOCATOR, other_guard)

        result = self.observe()

        self.assertEqual("complete", result.assembly.completeness)
        self.assertEqual((), result.assembly.entries)
        self.assertEqual(
            (other_package["operation_id"],),
            result.assembly.seed_operation_ids,
        )
        self.assertTrue(result.absence_proven)

    def test_corrupt_exact_record_and_unsafe_resolver_map_to_unknown(self) -> None:
        self.write_record(observation.LOOKUP_AUTHORITY_LOCATOR, self.authority())
        receipt = projection_fixtures.ReceiptIndexProjectionTests.receipt()
        receipt["receipt_digest"] = "0" * 64
        self.write_record(
            f"receipts/{self.expected_operation_id}.json",
            receipt,
        )
        corrupt = self.observe()
        self.assertEqual("unknown", corrupt.assembly.completeness)
        self.assertIn("terminal_receipt_unknown", corrupt.reason_codes)

        def resolver(root, locator):
            if locator == TRANSACTION_GUARD_LOCATOR:
                raise ContinuationRequestInvalid("unsafe runtime root")
            return _resolve_runtime_locator(root, locator)

        unsafe = self.observe(resolve_runtime_locator=resolver)
        self.assertEqual("unknown", unsafe.assembly.completeness)
        self.assertIn("transaction_guard_unknown", unsafe.reason_codes)

    def test_authority_task_identity_drift_is_fail_closed(self) -> None:
        authority = self.authority()
        authority["task_instance_id"] = "other-task-instance"
        authority["record_digest"] = lookup_authority_record_digest(authority)
        self.write_record(observation.LOOKUP_AUTHORITY_LOCATOR, authority)

        result = self.observe()

        self.assertIsNone(result.clean_authority_snapshot)
        self.assertIn("lookup_authority_task_mismatch", result.reason_codes)
        self.assertEqual("unknown", result.assembly.completeness)

    def test_observation_module_has_no_write_scan_lock_or_facade_dependency(self) -> None:
        source_path = Path(observation.__file__)
        tree = ast.parse(source_path.read_text(encoding="utf-8"))
        imported_modules: set[str] = set()
        called_attributes: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                imported_modules.add(node.module)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                called_attributes.add(node.func.attr)

        self.assertNotIn("ai_context_framework.continuation_transaction", imported_modules)
        self.assertFalse(
            any(module.startswith("ai_context_framework.commands") for module in imported_modules)
        )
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


if __name__ == "__main__":
    unittest.main()
