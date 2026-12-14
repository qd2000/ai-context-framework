from __future__ import annotations

import ast
import copy
import unittest
from pathlib import Path

from ai_context_framework import continuation_receipt_index_projection as projection
from ai_context_framework.continuation_operation import (
    build_terminal_receipt,
    canonical_result_digest,
    finalize_scope_id,
    operation_id,
    terminal_receipt_digest,
    terminal_receipt_locator,
)
from ai_context_framework.continuation_transaction_contracts import (
    ContinuationCanonicalJsonError,
    transaction_package_digest,
)
from ai_context_framework.continuation_transaction_guard import (
    TRANSACTION_GUARD_LOCATOR,
    build_candidate_marker,
    build_initial_transaction_guard,
    build_initial_guard_publication,
    candidate_marker_digest,
    transaction_guard_digest,
)


TIMESTAMP = "2026-10-12T00:00:00Z"
TASK_INSTANCE_ID = "task-instance-1"
LEASE_ID = "lease-1"
GENERATION = 7
CLIENT_REQUEST_ID = "request-1"


class ReceiptIndexProjectionTests(unittest.TestCase):
    @staticmethod
    def package() -> dict[str, object]:
        operation_id_value = operation_id(
            task_instance_id=TASK_INSTANCE_ID,
            lease_id=LEASE_ID,
            generation=GENERATION,
            client_request_id=CLIENT_REQUEST_ID,
        )
        target_contracts = (
            ("state.json", "write_after"),
            ("rounds.json", "preserve_current"),
            ("workspace.json", "preserve_current"),
            ("last_run.json", "write_after"),
            ("coordination.json", "preserve_current"),
            ("lease.json", "delete_after"),
        )
        targets: list[dict[str, object]] = []
        for ordinal, (logical_target, disposition) in enumerate(target_contracts):
            writes_after = disposition == "write_after"
            targets.append(
                {
                    "logical_target": logical_target,
                    "classification": "canonical_state",
                    "path_safety": "allowlisted",
                    "ordinal": ordinal,
                    "disposition": disposition,
                    "before_state": "absent",
                    "before_digest": None,
                    "before_blob_locator": None,
                    "after_state": "present" if writes_after else "absent",
                    "after_digest": (f"{ordinal + 1:x}" * 64) if writes_after else None,
                    "after_blob_locator": (
                        f"blobs/after-{logical_target}" if writes_after else None
                    ),
                }
            )
        package: dict[str, object] = {
            "schema_version": "acf.continuation.transaction-package.v1",
            "operation_id": operation_id_value,
            "finalize_scope_id": finalize_scope_id(
                task_instance_id=TASK_INSTANCE_ID,
                lease_id=LEASE_ID,
                generation=GENERATION,
            ),
            "task_instance_id": TASK_INSTANCE_ID,
            "task_id": "WS028",
            "client_request_id": CLIENT_REQUEST_ID,
            "request_digest": "1" * 64,
            "lease_id": LEASE_ID,
            "generation": GENERATION,
            "expected_head": "a" * 40,
            "transaction_epoch": "epoch-1",
            "package_digest": "0" * 64,
            "credential_verifier_digest": "2" * 64,
            "effect_contract_digest": "3" * 64,
            "effect_snapshot_digest": "4" * 64,
            "effect_snapshot_locator": "evidence/effect-snapshot.json",
            "original_plan_digest": "5" * 64,
            "original_plan_locator": "evidence/original-plan.json",
            "target_manifest_digest": "6" * 64,
            "targets": targets,
            "prepared_workspace_fingerprint": "7" * 64,
            "prepared_workspace_snapshot_digest": "8" * 64,
            "reservation_id": "reservation-1",
            "durability_level": "E",
            "storage_reservation_bytes": 4096,
            "cleanup_intent_source": {
                "owner_context_id": None,
                "owner_context_digest": None,
                "runner_id": None,
                "handoff_obligation_id": None,
                "handoff_payload_digest": None,
                "handoff_payload_locator": None,
                "cleanup_intent_digest": "9" * 64,
            },
            "guard_publication_locator": "guard-publication.json",
            "published_at": TIMESTAMP,
            "prepared_workspace_snapshot_locator": "prepared-workspace-components.json",
        }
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
        return build_candidate_marker(package, publication, published_at=TIMESTAMP)

    @classmethod
    def guard(cls) -> dict[str, object]:
        return build_initial_transaction_guard(cls.package(), updated_at=TIMESTAMP)

    @classmethod
    def receipt(cls, *, resolution: bool = False) -> dict[str, object]:
        package = cls.package()
        if not resolution:
            return build_terminal_receipt(
                package,
                terminal_outcome="committed",
                domain_outcome="released_to_running_handoff",
                published_at=TIMESTAMP,
            )
        return build_terminal_receipt(
            package,
            terminal_outcome="committed",
            domain_outcome="released_to_running_handoff",
            published_at=TIMESTAMP,
            effective_plan_kind="resolution",
            effective_plan_digest="a" * 64,
            resolution_id="resolution-1",
            resolution_authority_digest="b" * 64,
            resolution_package_digest="c" * 64,
            effective_resolution_authority_digest="d" * 64,
            resolution_reauthorization_digests=("e" * 64,),
        )

    def test_candidate_package_entry_uses_exact_package_identity_and_locator(self) -> None:
        package = self.package()
        marker = self.marker(package)
        before_package = copy.deepcopy(package)
        before_marker = copy.deepcopy(marker)

        entry = projection.build_candidate_package_index_entry(
            marker,
            package,
            expected_task_instance_id=TASK_INSTANCE_ID,
        )

        self.assertEqual(
            {
                "entry_type": "candidate_package",
                "operation_id": package["operation_id"],
                "client_request_id": CLIENT_REQUEST_ID,
                "lease_id": LEASE_ID,
                "generation": GENERATION,
                "record_digest": package["package_digest"],
                "record_locator": (
                    f"transactions/{package['operation_id']}/package.json"
                ),
            },
            entry,
        )
        self.assertEqual(before_package, package)
        self.assertEqual(before_marker, marker)

    def test_expected_task_instance_must_match_package_and_marker(self) -> None:
        package = self.package()
        marker = self.marker(package)
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "task_instance_id does not match the expected task",
        ):
            projection.build_candidate_package_index_entry(
                marker,
                package,
                expected_task_instance_id="task-instance-2",
            )

    def test_marker_package_binding_fields_must_match(self) -> None:
        package = self.package()
        marker = self.marker(package)
        mutations = {
            "task_instance_id": "task-instance-2",
            "operation_id": "f" * 64,
            "transaction_epoch": "epoch-2",
            "package_digest": "e" * 64,
        }
        for field, value in mutations.items():
            with self.subTest(field=field):
                drifted = dict(marker)
                drifted[field] = value
                drifted["marker_digest"] = candidate_marker_digest(drifted)
                with self.assertRaisesRegex(
                    ContinuationCanonicalJsonError,
                    f"candidate marker {field} does not match transaction package",
                ):
                    projection.build_candidate_package_index_entry(
                        drifted,
                        package,
                        expected_task_instance_id=TASK_INSTANCE_ID,
                    )

    def test_operation_id_is_recomputed_from_package_identity(self) -> None:
        package = self.package()
        package["operation_id"] = "f" * 64
        package["package_digest"] = transaction_package_digest(package)
        marker = self.marker(package)

        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "operation_id does not match deterministic identity",
        ):
            projection.build_candidate_package_index_entry(
                marker,
                package,
                expected_task_instance_id=TASK_INSTANCE_ID,
            )

    def test_finalize_scope_id_is_recomputed_from_package_identity(self) -> None:
        package = self.package()
        package["finalize_scope_id"] = "f" * 64
        package["package_digest"] = transaction_package_digest(package)
        marker = self.marker(package)

        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "finalize_scope_id does not match deterministic identity",
        ):
            projection.build_candidate_package_index_entry(
                marker,
                package,
                expected_task_instance_id=TASK_INSTANCE_ID,
            )

    def test_marker_and_package_self_digest_failures_are_rejected(self) -> None:
        package = self.package()
        marker = self.marker(package)

        bad_marker = dict(marker, marker_digest="0" * 64)
        with self.assertRaises(ContinuationCanonicalJsonError):
            projection.build_candidate_package_index_entry(
                bad_marker,
                package,
                expected_task_instance_id=TASK_INSTANCE_ID,
            )

        bad_package = dict(package, package_digest="0" * 64)
        with self.assertRaises(ContinuationCanonicalJsonError):
            projection.build_candidate_package_index_entry(
                marker,
                bad_package,
                expected_task_instance_id=TASK_INSTANCE_ID,
            )

    def test_transaction_guard_entry_uses_exact_identity_digest_and_locator(self) -> None:
        guard = self.guard()
        before_guard = copy.deepcopy(guard)

        entry = projection.build_transaction_guard_index_entry(
            guard,
            expected_task_instance_id=TASK_INSTANCE_ID,
        )

        self.assertEqual(
            {
                "entry_type": "transaction_guard",
                "operation_id": guard["operation_id"],
                "client_request_id": CLIENT_REQUEST_ID,
                "lease_id": LEASE_ID,
                "generation": GENERATION,
                "record_digest": guard["guard_digest"],
                "record_locator": TRANSACTION_GUARD_LOCATOR,
            },
            entry,
        )
        self.assertEqual("transaction-guard.json", entry["record_locator"])
        self.assertNotEqual(guard["active_package_digest"], entry["record_digest"])
        self.assertEqual(before_guard, guard)

    def test_transaction_guard_identity_is_recomputed_from_expected_task(self) -> None:
        guard = self.guard()

        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "operation_id does not match deterministic identity",
        ):
            projection.build_transaction_guard_index_entry(
                guard,
                expected_task_instance_id="task-instance-2",
            )

        drifted_operation = dict(guard, operation_id="f" * 64)
        drifted_operation["guard_digest"] = transaction_guard_digest(
            drifted_operation
        )
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "operation_id does not match deterministic identity",
        ):
            projection.build_transaction_guard_index_entry(
                drifted_operation,
                expected_task_instance_id=TASK_INSTANCE_ID,
            )

    def test_transaction_guard_finalize_scope_is_recomputed(self) -> None:
        guard = self.guard()
        guard["finalize_scope_id"] = "f" * 64
        guard["guard_digest"] = transaction_guard_digest(guard)

        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "finalize_scope_id does not match deterministic identity",
        ):
            projection.build_transaction_guard_index_entry(
                guard,
                expected_task_instance_id=TASK_INSTANCE_ID,
            )

    def test_transaction_guard_self_digest_failure_is_rejected(self) -> None:
        guard = self.guard()
        guard["guard_digest"] = "0" * 64

        with self.assertRaises(ContinuationCanonicalJsonError):
            projection.build_transaction_guard_index_entry(
                guard,
                expected_task_instance_id=TASK_INSTANCE_ID,
            )

    def test_resolution_guard_still_uses_guard_digest_and_live_locator(self) -> None:
        guard = self.guard()
        previous_digest = str(guard["guard_digest"])
        guard.update(
            {
                "guard_revision": 2,
                "state": "resolution_prepared",
                "active_plan_kind": "resolution",
                "active_plan_digest": "d" * 64,
                "resolution_id": "resolution-1",
                "active_package_digest": "e" * 64,
                "previous_guard_digest": previous_digest,
            }
        )
        guard["guard_digest"] = transaction_guard_digest(guard)

        entry = projection.build_transaction_guard_index_entry(
            guard,
            expected_task_instance_id=TASK_INSTANCE_ID,
        )

        self.assertEqual("transaction_guard", entry["entry_type"])
        self.assertEqual(guard["guard_digest"], entry["record_digest"])
        self.assertEqual(TRANSACTION_GUARD_LOCATOR, entry["record_locator"])

    def test_terminal_receipt_entry_uses_exact_identity_digest_and_locator(self) -> None:
        receipt = self.receipt()
        before_receipt = copy.deepcopy(receipt)

        entry = projection.build_terminal_receipt_index_entry(
            receipt,
            expected_task_instance_id=TASK_INSTANCE_ID,
        )

        self.assertEqual(
            {
                "entry_type": "terminal_receipt",
                "operation_id": receipt["operation_id"],
                "client_request_id": CLIENT_REQUEST_ID,
                "lease_id": LEASE_ID,
                "generation": GENERATION,
                "record_digest": receipt["receipt_digest"],
                "record_locator": terminal_receipt_locator(
                    str(receipt["operation_id"])
                ),
            },
            entry,
        )
        self.assertEqual(before_receipt, receipt)

    def test_terminal_receipt_expected_task_must_match(self) -> None:
        receipt = self.receipt()

        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "task_instance_id does not match the expected task",
        ):
            projection.build_terminal_receipt_index_entry(
                receipt,
                expected_task_instance_id="task-instance-2",
            )

    def test_terminal_receipt_operation_identity_is_recomputed(self) -> None:
        receipt = self.receipt()
        receipt["operation_id"] = "f" * 64
        receipt["canonical_result_digest"] = canonical_result_digest(receipt)
        receipt["receipt_digest"] = terminal_receipt_digest(receipt)

        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "operation_id does not match deterministic identity",
        ):
            projection.build_terminal_receipt_index_entry(
                receipt,
                expected_task_instance_id=TASK_INSTANCE_ID,
            )

    def test_terminal_receipt_finalize_scope_is_recomputed(self) -> None:
        receipt = self.receipt()
        receipt["finalize_scope_id"] = "f" * 64
        receipt["canonical_result_digest"] = canonical_result_digest(receipt)
        receipt["receipt_digest"] = terminal_receipt_digest(receipt)

        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "finalize_scope_id does not match deterministic identity",
        ):
            projection.build_terminal_receipt_index_entry(
                receipt,
                expected_task_instance_id=TASK_INSTANCE_ID,
            )

    def test_terminal_receipt_digest_failures_are_rejected(self) -> None:
        receipt = self.receipt()

        bad_result = dict(receipt, canonical_result_digest="0" * 64)
        bad_result["receipt_digest"] = terminal_receipt_digest(bad_result)
        with self.assertRaises(ContinuationCanonicalJsonError):
            projection.build_terminal_receipt_index_entry(
                bad_result,
                expected_task_instance_id=TASK_INSTANCE_ID,
            )

        bad_receipt = dict(receipt, receipt_digest="0" * 64)
        with self.assertRaises(ContinuationCanonicalJsonError):
            projection.build_terminal_receipt_index_entry(
                bad_receipt,
                expected_task_instance_id=TASK_INSTANCE_ID,
            )

    def test_resolution_terminal_receipt_uses_receipt_digest_and_locator(self) -> None:
        receipt = self.receipt(resolution=True)

        entry = projection.build_terminal_receipt_index_entry(
            receipt,
            expected_task_instance_id=TASK_INSTANCE_ID,
        )

        self.assertEqual("terminal_receipt", entry["entry_type"])
        self.assertEqual(receipt["receipt_digest"], entry["record_digest"])
        self.assertEqual(
            terminal_receipt_locator(str(receipt["operation_id"])),
            entry["record_locator"],
        )

    def test_projection_module_has_no_io_scan_lock_or_facade_dependency(self) -> None:
        source = Path(projection.__file__).read_text(encoding="utf-8")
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

