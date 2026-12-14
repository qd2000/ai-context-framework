from __future__ import annotations

import ast
from copy import deepcopy
from dataclasses import FrozenInstanceError, replace
from inspect import signature
from pathlib import Path
import unittest
from unittest.mock import patch

from ai_context_framework import continuation_reservation_capacity_evidence as capacity
from ai_context_framework import continuation_reservation_enumeration as enumeration
from ai_context_framework.continuation_reservation import reservation_digest
from ai_context_framework.continuation_transaction_contracts import (
    ContinuationCanonicalJsonError,
)
from tests import test_continuation_reservation_artifact_binding as artifact_fixtures
from tests import test_continuation_reservation_cross_namespace_observation as cross_fixtures
from tests import test_continuation_reservation_enumeration as enumeration_fixtures


ROOT = Path(__file__).resolve().parents[1]
TASK_INSTANCE_ID = "task-instance-1"


class ContinuationReservationCapacityEvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        enumeration_fixtures.ContinuationReservationEnumerationTests.setUpClass()

    def setUp(self) -> None:
        self.enumeration_fixture = (
            enumeration_fixtures.ContinuationReservationEnumerationTests(
                methodName="runTest"
            )
        )
        self.enumeration_fixture.setUp()
        self.artifact_fixture = (
            artifact_fixtures.ContinuationReservationArtifactBindingTests(
                methodName="runTest"
            )
        )
        self.artifact_fixture.setUp()

    def tearDown(self) -> None:
        self.artifact_fixture.tearDown()
        self.enumeration_fixture.tearDown()

    @staticmethod
    def inventory(reservations: list[dict[str, object]]):
        return (
            cross_fixtures.ContinuationReservationCrossNamespaceObservationTests.inventory(
                reservations
            )
        )

    def create_desired(
        self,
        reservation_id: str = "reservation-create",
    ) -> dict[str, object]:
        desired = self.enumeration_fixture.reservation(
            reservation_id,
            state="held",
            ordinal=1,
        )
        desired["revision"] = 1
        desired["updated_at"] = "2026-10-13T05:00:00Z"
        self.enumeration_fixture._rehash(desired)
        return desired

    def package_desired_create(
        self,
        package: dict[str, object],
    ) -> dict[str, object]:
        desired = self.artifact_fixture.reservation_for_package(package)
        desired["revision"] = 1
        desired["updated_at"] = "2026-10-13T05:00:00Z"
        desired["reservation_digest"] = reservation_digest(desired)
        return desired

    def package_desired_update(
        self,
        existing: dict[str, object],
    ) -> dict[str, object]:
        desired = deepcopy(existing)
        desired["revision"] = int(existing["revision"]) + 1
        desired["reserved_bytes"] = int(existing["reserved_bytes"]) + 4096
        desired["updated_at"] = "2026-10-13T05:00:00Z"
        desired["reservation_digest"] = reservation_digest(desired)
        return desired

    def compose_inputs(
        self,
        *,
        reservations: list[dict[str, object]],
        desired: dict[str, object],
        expected: dict[str, object] | None,
        packages: list[dict[str, object]],
        prefix_state: str = "expected",
        package_states: dict[str, str] | None = None,
        guard: dict[str, object] | str | None = None,
        receipts: dict[str, dict[str, object] | str] | None = None,
    ) -> dict[str, object]:
        records = {
            str(reservation["reservation_id"]): reservation
            for reservation in reservations
        }
        transition = self.enumeration_fixture.fresh_transition(
            records,
            desired,
            expected=expected,
        )
        publication_observation = (
            self.enumeration_fixture.fresh_publication_observation(
                transition,
                prefix_state,
            )
        )
        reservation_inventory = self.inventory(reservations)
        accounting = enumeration.validate_reservation_namespace_ledger_coverage(
            reservation_inventory,
            transition.clean_ledger_record,
        )
        candidate_enumeration = self.artifact_fixture.candidate_enumeration(
            packages
        )
        candidate_package_assembly = (
            self.artifact_fixture.candidate_package_assembly(
                candidate_enumeration,
                packages,
                states=package_states,
            )
        )
        candidate_package_evidence = self.artifact_fixture.package_evidence(
            candidate_enumeration,
            candidate_package_assembly,
            packages,
        )
        guard_receipt_observation = self.artifact_fixture.guard_receipt_observation(
            reservation_inventory,
            accounting,
            candidate_enumeration,
            guard=guard,
            receipts=receipts,
        )
        return {
            "transition": transition,
            "publication_observation": publication_observation,
            "reservation_inventory": reservation_inventory,
            "candidate_enumeration": candidate_enumeration,
            "candidate_package_assembly": candidate_package_assembly,
            "candidate_package_evidence": candidate_package_evidence,
            "guard_receipt_observation": guard_receipt_observation,
        }

    def update_inputs(
        self,
        *,
        prefix_state: str = "expected",
        package_state: str | None = None,
    ) -> tuple[dict[str, object], dict[str, object], dict[str, object]]:
        package = self.artifact_fixture.package(1)
        existing = self.artifact_fixture.reservation_for_package(package)
        desired = self.package_desired_update(existing)
        package_states = (
            None
            if package_state is None
            else {str(package["operation_id"]): package_state}
        )
        inputs = self.compose_inputs(
            reservations=[existing],
            desired=desired,
            expected=existing,
            packages=[package],
            prefix_state=prefix_state,
            package_states=package_states,
        )
        return inputs, package, existing

    def assemble(self, inputs: dict[str, object]):
        return capacity.assemble_fresh_capacity_bounded_artifact_evidence(
            **inputs
        )

    def test_accounting_only_create_preserves_each_known_prefix(self) -> None:
        for prefix_state in (
            "expected",
            "measurement_published",
            "published",
        ):
            with self.subTest(prefix_state=prefix_state):
                desired = self.create_desired(
                    reservation_id=f"reservation-{prefix_state}"
                )
                result = self.assemble(
                    self.compose_inputs(
                        reservations=[],
                        desired=desired,
                        expected=None,
                        packages=[],
                        prefix_state=prefix_state,
                    )
                )

                self.assertEqual("complete", result.classification)
                self.assertEqual(prefix_state, result.prefix_state)
                self.assertEqual("complete", result.local_classification)
                self.assertEqual("complete", result.artifact_classification)
                self.assertEqual("accounting_only", result.desired_operation_seed_state)
                self.assertIsNone(result.desired_operation_id)
                self.assertEqual(0, result.operation_count)
                self.assertEqual((), result.operation_ids)
                self.assertEqual((), result.reason_codes)

    def test_update_existing_operation_seed_is_complete(self) -> None:
        inputs, package, existing = self.update_inputs()
        result = self.assemble(inputs)

        self.assertEqual("complete", result.classification)
        self.assertEqual(str(package["operation_id"]), result.desired_operation_id)
        self.assertEqual("present", result.desired_operation_seed_state)
        self.assertEqual((str(package["operation_id"]),), result.operation_ids)
        self.assertEqual(1, result.operation_count)
        self.assertEqual(
            str(existing["reservation_id"]),
            result.local_namespace_snapshot.reservation_id,
        )
        self.assertEqual(
            result.operation_ids,
            result.artifact_state_assembly.operation_ids,
        )

    def test_create_candidate_before_reservation_is_third(self) -> None:
        package = self.artifact_fixture.package(1)
        desired = self.package_desired_create(package)
        result = self.assemble(
            self.compose_inputs(
                reservations=[],
                desired=desired,
                expected=None,
                packages=[package],
            )
        )

        self.assertEqual("third", result.classification)
        self.assertEqual("present", result.desired_operation_seed_state)
        self.assertIn(
            "formal_operation_reservation_missing",
            result.reason_codes,
        )

    def test_local_unknown_and_third_map_to_aggregate_classification(self) -> None:
        for prefix_state, expected_classification, expected_reason in (
            (
                "unknown",
                "unknown",
                "fresh_capacity_publication_prefix_unknown",
            ),
            (
                "third",
                "third",
                "fresh_capacity_publication_prefix_third",
            ),
        ):
            with self.subTest(prefix_state=prefix_state):
                inputs, _package, _existing = self.update_inputs(
                    prefix_state=prefix_state
                )
                result = self.assemble(inputs)
                self.assertEqual(expected_classification, result.classification)
                self.assertEqual(expected_classification, result.local_classification)
                self.assertIn(expected_reason, result.reason_codes)

    def test_artifact_partial_unknown_and_third_are_preserved(self) -> None:
        inputs, package, _existing = self.update_inputs(
            package_state="verified_absent"
        )
        partial = self.assemble(inputs)
        self.assertEqual("partial", partial.classification)
        self.assertEqual("partial", partial.artifact_classification)
        self.assertIn("candidate_package_missing", partial.reason_codes)

        inputs, _package, _existing = self.update_inputs(package_state="unknown")
        unknown = self.assemble(inputs)
        self.assertEqual("unknown", unknown.classification)
        self.assertEqual("unknown", unknown.artifact_classification)
        self.assertIn("candidate_package_unknown", unknown.reason_codes)

        desired = self.package_desired_create(package)
        third = self.assemble(
            self.compose_inputs(
                reservations=[],
                desired=desired,
                expected=None,
                packages=[package],
            )
        )
        self.assertEqual("third", third.artifact_classification)
        self.assertEqual("third", third.classification)

    def test_classification_rank_is_third_over_unknown_over_partial(self) -> None:
        inputs, _package, _existing = self.update_inputs(
            prefix_state="unknown",
            package_state="verified_absent",
        )
        unknown_over_partial = self.assemble(inputs)
        self.assertEqual("unknown", unknown_over_partial.classification)
        self.assertIn(
            "fresh_capacity_publication_prefix_unknown",
            unknown_over_partial.reason_codes,
        )
        self.assertIn("candidate_package_missing", unknown_over_partial.reason_codes)

        inputs, _package, _existing = self.update_inputs(
            prefix_state="third",
            package_state="unknown",
        )
        third_over_unknown = self.assemble(inputs)
        self.assertEqual("third", third_over_unknown.classification)
        self.assertIn(
            "fresh_capacity_publication_prefix_third",
            third_over_unknown.reason_codes,
        )
        self.assertIn("candidate_package_unknown", third_over_unknown.reason_codes)

    def test_candidate_and_receipt_order_drift_fail_closed(self) -> None:
        package_one = self.artifact_fixture.package(1)
        package_two = self.artifact_fixture.package(2)
        existing = self.artifact_fixture.reservation_for_package(package_one)
        desired = self.package_desired_update(existing)
        inputs = self.compose_inputs(
            reservations=[existing],
            desired=desired,
            expected=existing,
            packages=[package_one, package_two],
        )

        candidate_enumeration = inputs["candidate_enumeration"]
        drifted_enumeration = replace(
            candidate_enumeration,
            operation_ids=tuple(reversed(candidate_enumeration.operation_ids)),
            marker_locators=tuple(reversed(candidate_enumeration.marker_locators)),
            markers=tuple(reversed(candidate_enumeration.markers)),
        )
        with self.assertRaises(ContinuationCanonicalJsonError):
            self.assemble({**inputs, "candidate_enumeration": drifted_enumeration})

        observation = inputs["guard_receipt_observation"]
        drifted_observation = replace(
            observation,
            receipts=tuple(reversed(observation.receipts)),
        )
        with self.assertRaises(ContinuationCanonicalJsonError):
            self.assemble(
                {**inputs, "guard_receipt_observation": drifted_observation}
            )

    def test_task_ledger_inventory_and_clean_authority_drift_fail_closed(self) -> None:
        inputs, _package, _existing = self.update_inputs()

        transition = deepcopy(inputs["transition"])
        transition.clean_ledger_record["ledger_digest"] = "f" * 64
        with self.assertRaises(ContinuationCanonicalJsonError):
            self.assemble({**inputs, "transition": transition})

        inventory = deepcopy(inputs["reservation_inventory"])
        inventory.reservation_records[0]["task_instance_id"] = "task-instance-2"
        with self.assertRaises(ContinuationCanonicalJsonError):
            self.assemble({**inputs, "reservation_inventory": inventory})

        candidate_enumeration = inputs["candidate_enumeration"]
        authority = replace(
            candidate_enumeration.clean_authority_snapshot,
            task_instance_id="task-instance-2",
        )
        with self.assertRaises(ContinuationCanonicalJsonError):
            self.assemble(
                {
                    **inputs,
                    "candidate_enumeration": replace(
                        candidate_enumeration,
                        clean_authority_snapshot=authority,
                    ),
                }
            )

    def test_nested_mutation_and_forged_authority_fail_closed(self) -> None:
        inputs, _package, _existing = self.update_inputs()

        publication_observation = deepcopy(inputs["publication_observation"])
        object.__setattr__(
            publication_observation,
            "fresh_capacity_admission_granted",
            True,
        )
        with self.assertRaises(ContinuationCanonicalJsonError):
            self.assemble(
                {
                    **inputs,
                    "publication_observation": publication_observation,
                }
            )

        evidence = deepcopy(inputs["candidate_package_evidence"])
        evidence[0].package_record["storage_reservation_bytes"] = (
            int(evidence[0].package_record["storage_reservation_bytes"]) + 1
        )
        with self.assertRaises(ContinuationCanonicalJsonError):
            self.assemble({**inputs, "candidate_package_evidence": evidence})

    def test_result_is_frozen_zero_authority_and_inputs_are_not_mutated(self) -> None:
        inputs, _package, _existing = self.update_inputs()
        before = deepcopy(inputs)

        result = self.assemble(inputs)

        self.assertEqual(before, inputs)
        for field_name in (
            "state_lock_proven",
            "volume_identity_proven",
            "filesystem_proven",
            "path_protection_proven",
            "same_volume_proven",
            "measurement_publication_proven",
            "sample_currentness_proven",
            "terminal_history_completeness_proven",
            "namespace_completeness_proven",
            "attempt_identity_proven",
            "measurement_publication_authority_granted",
            "fresh_capacity_admission_granted",
            "capacity_cas_authority_granted",
            "gc_eligibility_proven",
            "write_authority_granted",
        ):
            self.assertFalse(getattr(result, field_name), field_name)
            self.assertNotIn(
                field_name,
                signature(
                    capacity.FreshCapacityBoundedArtifactEvidenceSnapshot
                ).parameters,
            )
        self.assertEqual(0, result.business_write_count)
        self.assertNotIn(
            "business_write_count",
            signature(
                capacity.FreshCapacityBoundedArtifactEvidenceSnapshot
            ).parameters,
        )
        with self.assertRaises(FrozenInstanceError):
            result.write_authority_granted = True  # type: ignore[misc]

    def test_module_is_pure_dependency_bounded_and_under_size_limit(self) -> None:
        module_path = (
            ROOT
            / "ai_context_framework"
            / "continuation_reservation_capacity_evidence.py"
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
                "dataclasses",
                "ai_context_framework.continuation_receipt_index_candidate_assembly",
                "ai_context_framework.continuation_receipt_index_candidate_enumeration",
                "ai_context_framework.continuation_reservation",
                "ai_context_framework.continuation_reservation_artifact_binding",
                "ai_context_framework.continuation_reservation_cross_namespace",
                "ai_context_framework.continuation_reservation_cross_namespace_observation",
                "ai_context_framework.continuation_reservation_enumeration",
                "ai_context_framework.continuation_reservation_storage",
                "ai_context_framework.continuation_transaction_contracts",
            },
            imported,
        )
        for forbidden in (
            "continuation_transaction_storage",
            "commands.",
            "Path(",
            "open(",
            "read_bytes",
            "write_bytes",
            "scandir",
            "publish_immutable_bytes",
            "_cas_replace_canonical_bytes",
        ):
            self.assertNotIn(forbidden, source)
        self.assertLessEqual(len(source.splitlines()), 2000)

        inputs, _package, _existing = self.update_inputs()
        with patch(
            "builtins.open",
            side_effect=AssertionError("pure composition must not open files"),
        ):
            result = self.assemble(inputs)
        self.assertEqual("complete", result.classification)


if __name__ == "__main__":
    unittest.main()
