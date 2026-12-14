from __future__ import annotations

import ast
import json
import tempfile
import unittest
from copy import deepcopy
from dataclasses import FrozenInstanceError, replace
from pathlib import Path

from ai_context_framework import continuation_reservation_artifact_binding as binding
from ai_context_framework import (
    continuation_receipt_index_candidate_assembly as candidate_assembly,
    continuation_reservation_cross_namespace_observation as cross_observation,
    continuation_resolution_authority as resolution_authority,
    continuation_resolution_intent as resolution_intent,
    continuation_resolution_package as resolution_package,
    continuation_resolution_plan as resolution_plan,
    continuation_resolution_reauthorization as resolution_reauthorization,
)
from ai_context_framework.continuation_operation import build_terminal_receipt
from ai_context_framework.continuation_receipt_index_candidate_assembly import (
    ActiveCandidatePackageAssembly,
    assemble_active_candidate_packages_under_state_lock,
)
from ai_context_framework.continuation_receipt_index_candidate_enumeration import (
    ActiveCandidateMarkerEnumeration,
)
from ai_context_framework.continuation_receipt_index_projection import (
    build_candidate_package_index_entry,
)
from ai_context_framework.continuation_reservation import reservation_digest
from ai_context_framework.continuation_transaction_contracts import (
    ContinuationCanonicalJsonError,
    canonical_json_bytes,
    transaction_package_digest,
)
from ai_context_framework.continuation_transaction_guard import (
    TRANSACTION_GUARD_LOCATOR,
    build_initial_transaction_guard,
    candidate_marker_locator,
    transaction_guard_digest,
)
from tests import (
    test_continuation_reservation_cross_namespace_observation as observation_fixtures,
)


ROOT = Path(__file__).resolve().parents[1]
GOLDEN_PATH = (
    ROOT
    / "docs"
    / "ai"
    / "reference"
    / "continuation-finalize"
    / "validation"
    / "closure_golden_vectors.json"
)
TASK_INSTANCE_ID = "task-instance-1"
TIMESTAMP = "2026-10-12T17:15:00Z"


class ContinuationReservationArtifactBindingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.runtime_root = Path(self.temporary.name)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    @staticmethod
    def golden(name: str) -> dict[str, object]:
        vectors = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))
        return deepcopy(vectors[name]["record"])

    @staticmethod
    def package(ordinal: int) -> dict[str, object]:
        package = (
            observation_fixtures.ContinuationReservationCrossNamespaceObservationTests.package(
                ordinal
            )
        )
        package["published_at"] = TIMESTAMP
        package["package_digest"] = transaction_package_digest(package)
        return package

    @staticmethod
    def reservation_for_package(
        package: dict[str, object],
        *,
        state: str = "operation_owned",
        reservation_id: str | None = None,
    ) -> dict[str, object]:
        ordinal = int(package["generation"])
        reservation = (
            observation_fixtures.ContinuationReservationCrossNamespaceObservationTests.reservation(
            ordinal,
            state=state,
            operation_identity=str(package["operation_id"]),
            )
        )
        reservation.update(
            {
                "reservation_id": reservation_id or str(package["reservation_id"]),
                "task_instance_id": package["task_instance_id"],
                "client_request_id": package["client_request_id"],
                "operation_id": package["operation_id"],
                "lease_id": package["lease_id"],
                "generation": package["generation"],
                "reserved_bytes": package["storage_reservation_bytes"],
                "updated_at": TIMESTAMP,
            }
        )
        reservation["reservation_digest"] = reservation_digest(reservation)
        return reservation

    @staticmethod
    def candidate_enumeration(
        packages: list[dict[str, object]],
    ) -> ActiveCandidateMarkerEnumeration:
        ordered = sorted(packages, key=lambda item: str(item["operation_id"]))
        operation_ids = tuple(str(package["operation_id"]) for package in ordered)
        return ActiveCandidateMarkerEnumeration(
            clean_authority_snapshot=(
                observation_fixtures.ContinuationReservationCrossNamespaceObservationTests.authority_snapshot()
            ),
            candidate_count=len(ordered),
            operation_ids=operation_ids,
            marker_locators=tuple(
                candidate_marker_locator(operation_id) for operation_id in operation_ids
            ),
            markers=tuple(
                observation_fixtures.ContinuationReservationCrossNamespaceObservationTests.marker(
                    package
                )
                for package in ordered
            ),
        )

    @staticmethod
    def resolver(runtime_root: Path, locator: str) -> Path:
        return runtime_root / Path(locator)

    def candidate_package_assembly(
        self,
        enumeration: ActiveCandidateMarkerEnumeration,
        packages: list[dict[str, object]],
        *,
        states: dict[str, str] | None = None,
    ) -> ActiveCandidatePackageAssembly:
        packages_by_locator = {
            f"transactions/{package['operation_id']}/package.json": package
            for package in packages
        }
        state_map = states or {}

        def observer(path: Path, validator):
            locator = path.relative_to(self.runtime_root).as_posix()
            operation_id = locator.split("/")[1]
            state = state_map.get(operation_id, "present")
            if state == "verified_absent":
                return "verified_absent", None
            if state == "unknown":
                return "unknown", None
            return "present", validator(deepcopy(packages_by_locator[locator]))

        return assemble_active_candidate_packages_under_state_lock(
            self.runtime_root,
            clean_authority_snapshot=enumeration.clean_authority_snapshot,
            enumeration=enumeration,
            expected_task_instance_id=TASK_INSTANCE_ID,
            resolve_runtime_locator=self.resolver,
            observe_optional_canonical_record=observer,
        )

    @staticmethod
    def package_evidence(
        enumeration: ActiveCandidateMarkerEnumeration,
        assembly: ActiveCandidatePackageAssembly,
        packages: list[dict[str, object]],
    ) -> tuple[binding.CandidatePackageRecordEvidence, ...]:
        markers = dict(
            zip(
                enumeration.operation_ids,
                enumeration.markers,
                strict=True,
            )
        )
        entries = {
            str(entry["operation_id"]): entry for entry in assembly.entries
        }
        package_map = {
            str(package["operation_id"]): package for package in packages
        }
        result = []
        for operation_id in sorted(entries):
            package = package_map[operation_id]
            entry = build_candidate_package_index_entry(
                markers[operation_id],
                package,
                expected_task_instance_id=TASK_INSTANCE_ID,
            )
            result.append(
                binding.CandidatePackageRecordEvidence(
                    operation_id=operation_id,
                    package_record=deepcopy(package),
                    package_record_bytes=canonical_json_bytes(package),
                    index_entry=entry,
                )
            )
        return tuple(result)

    def resolution_chain_evidence(
        self,
        package: dict[str, object],
        *,
        resolution_id: str | None = None,
    ) -> binding.ResolutionChainRecordEvidence:
        intent = self.golden("resolution_intent_digest")
        intent.update(
            {
                "operation_id": package["operation_id"],
                "resolution_id": resolution_id
                or f"resolution-{package['generation']}",
                "original_plan_digest": package["original_plan_digest"],
                "published_at": TIMESTAMP,
            }
        )
        intent["resolution_manifest_digest"] = (
            resolution_intent.resolution_manifest_digest(intent)
        )
        intent["resolution_intent_digest"] = (
            resolution_intent.resolution_intent_digest(intent)
        )

        authority = self.golden("authority_digest")
        authority.update(
            {
                "task_instance_id": package["task_instance_id"],
                "operation_id": package["operation_id"],
                "lease_id": package["lease_id"],
                "generation": package["generation"],
                "credential_verifier_digest": package[
                    "credential_verifier_digest"
                ],
                "transaction_epoch": package["transaction_epoch"],
                "guard_revision": 1,
                "original_request_digest": package["request_digest"],
                "original_plan_digest": package["original_plan_digest"],
                "active_plan_digest": package["original_plan_digest"],
                "resolution_manifest_digest": intent[
                    "resolution_manifest_digest"
                ],
                "workspace_fingerprint": package[
                    "prepared_workspace_fingerprint"
                ],
                "effect_snapshot_digest": package["effect_snapshot_digest"],
                "permitted_resolution_mode": intent["mode"],
                "resolution_id": intent["resolution_id"],
                "resolution_intent_digest": intent[
                    "resolution_intent_digest"
                ],
            }
        )
        authority["authority_digest"] = resolution_authority.authority_digest(
            authority
        )
        plan = resolution_plan.build_resolution_plan(
            intent=intent,
            authority=authority,
            published_at=TIMESTAMP,
        )
        resolved_package = resolution_package.build_resolution_package(
            intent=intent,
            authority=authority,
            plan=plan,
            task_instance_id=str(package["task_instance_id"]),
            operation_id=str(package["operation_id"]),
            lease_id=str(package["lease_id"]),
            generation=int(package["generation"]),
            transaction_epoch=str(package["transaction_epoch"]),
            prepared_workspace_fingerprint=str(
                package["prepared_workspace_fingerprint"]
            ),
            effect_snapshot_digest=str(package["effect_snapshot_digest"]),
            reservation_id=str(package["reservation_id"]),
            published_at=TIMESTAMP,
        )
        return binding.ResolutionChainRecordEvidence(
            operation_id=str(package["operation_id"]),
            intent_record=intent,
            intent_record_bytes=canonical_json_bytes(intent),
            authority_record=authority,
            authority_record_bytes=canonical_json_bytes(authority),
            plan_record=plan,
            plan_record_bytes=canonical_json_bytes(plan),
            package_record=resolved_package,
            package_record_bytes=canonical_json_bytes(resolved_package),
        )

    @staticmethod
    def resolution_guard(
        package: dict[str, object],
        chain: binding.ResolutionChainRecordEvidence,
    ) -> dict[str, object]:
        guard = build_initial_transaction_guard(package, updated_at=TIMESTAMP)
        guard.update(
            {
                "state": "resolution_prepared",
                "active_plan_kind": "resolution",
                "active_plan_digest": chain.plan_record[
                    "resolution_plan_digest"
                ],
                "active_package_digest": chain.package_record["package_digest"],
                "resolution_id": chain.intent_record["resolution_id"],
            }
        )
        guard["guard_digest"] = transaction_guard_digest(guard)
        return guard

    @staticmethod
    def resolution_receipt(
        package: dict[str, object],
        chain: binding.ResolutionChainRecordEvidence,
        *,
        resolution_id: str | None = None,
        effective_plan_digest: str | None = None,
        resolution_authority_digest: str | None = None,
        resolution_package_digest: str | None = None,
        effective_resolution_authority_digest: str | None = None,
        resolution_reauthorization_digests: tuple[str, ...] = (),
    ) -> dict[str, object]:
        initial_authority_digest = str(
            chain.authority_record["authority_digest"]
        )
        return build_terminal_receipt(
            package,
            terminal_outcome="committed",
            domain_outcome="released_to_reconciling",
            published_at=TIMESTAMP,
            effective_plan_kind="resolution",
            effective_plan_digest=(
                effective_plan_digest
                or str(chain.plan_record["resolution_plan_digest"])
            ),
            resolution_id=(
                resolution_id or str(chain.intent_record["resolution_id"])
            ),
            resolution_authority_digest=(
                resolution_authority_digest or initial_authority_digest
            ),
            resolution_package_digest=(
                resolution_package_digest
                or str(chain.package_record["package_digest"])
            ),
            effective_resolution_authority_digest=(
                effective_resolution_authority_digest
                or initial_authority_digest
            ),
            resolution_reauthorization_digests=(
                resolution_reauthorization_digests
            ),
        )

    def reauthorization_audit_fixture(
        self,
        package: dict[str, object],
        chain: binding.ResolutionChainRecordEvidence,
        *,
        with_consumption: bool = True,
        reauthorization_digest: str = "d" * 64,
        fresh_authority_digest: str = "f" * 64,
    ):
        predecessor = self.resolution_guard(package, chain)
        if with_consumption:
            head = deepcopy(predecessor)
            head.update(
                {
                    "guard_revision": 2,
                    "previous_guard_digest": predecessor["guard_digest"],
                    "consumed_reauthorization_digest": reauthorization_digest,
                    "updated_at": "2026-10-12T17:15:01Z",
                }
            )
            head["guard_digest"] = transaction_guard_digest(head)
            entries = (
                resolution_reauthorization.ResolutionReauthorizationAuditEntry(
                    reauthorization_id="reauth-1",
                    reauthorization_digest=reauthorization_digest,
                    previous_reauthorization_digest=None,
                    fresh_authority_digest=fresh_authority_digest,
                    predecessor_guard_revision=1,
                    predecessor_guard_digest=str(predecessor["guard_digest"]),
                    successor_guard_revision=2,
                    successor_guard_digest=str(head["guard_digest"]),
                ),
            )
            consumed_digests = (reauthorization_digest,)
            history_revisions = (1, 2)
            history_digests = (
                str(predecessor["guard_digest"]),
                str(head["guard_digest"]),
            )
            effective_authority = fresh_authority_digest
        else:
            head = predecessor
            entries = ()
            consumed_digests = ()
            history_revisions = (1,)
            history_digests = (str(head["guard_digest"]),)
            effective_authority = str(chain.authority_record["authority_digest"])
        receipt = self.resolution_receipt(
            package,
            chain,
            effective_resolution_authority_digest=effective_authority,
            resolution_reauthorization_digests=consumed_digests,
        )
        snapshot = (
            resolution_reauthorization.ResolutionTerminalReceiptReauthorizationAuditSnapshot(
                operation_id=str(package["operation_id"]),
                resolution_id=str(chain.intent_record["resolution_id"]),
                original_authority_digest=str(
                    chain.authority_record["authority_digest"]
                ),
                resolution_plan_digest=str(
                    chain.plan_record["resolution_plan_digest"]
                ),
                resolution_package_digest=str(
                    chain.package_record["package_digest"]
                ),
                guard_history_revisions=history_revisions,
                guard_history_digests=history_digests,
                consumed_reauthorizations=entries,
                consumed_reauthorization_digests=consumed_digests,
                effective_resolution_authority_digest=effective_authority,
                terminal_receipt_digest=str(receipt["receipt_digest"]),
                live_guard_revision=int(head["guard_revision"]),
                live_guard_digest=str(head["guard_digest"]),
            )
        )
        observation = binding.ResolutionReauthorizationAuditObservation(
            operation_id=str(package["operation_id"]),
            state="present",
            snapshot=snapshot,
            reason_codes=(),
        )
        return receipt, head, snapshot, observation

    def guard_receipt_observation(
        self,
        inventory,
        accounting,
        enumeration,
        *,
        guard: dict[str, object] | str | None = None,
        receipts: dict[str, dict[str, object] | str] | None = None,
    ):
        receipt_map = receipts or {}

        def observer(path: Path, validator):
            locator = path.relative_to(self.runtime_root).as_posix()
            if locator == TRANSACTION_GUARD_LOCATOR:
                value = "verified_absent" if guard is None else guard
            else:
                operation_id = locator.removeprefix("receipts/").removesuffix(
                    ".json"
                )
                value = receipt_map.get(operation_id, "verified_absent")
            if value == "verified_absent":
                return "verified_absent", None
            if value == "unknown":
                return "unknown", None
            return "present", validator(deepcopy(value))

        return cross_observation.observe_cross_namespace_guard_and_receipts_under_state_lock(
            self.runtime_root,
            expected_task_instance_id=TASK_INSTANCE_ID,
            reservation_inventory=inventory,
            reservation_accounting_snapshot=accounting,
            candidate_enumeration=enumeration,
            resolve_runtime_locator=self.resolver,
            observe_optional_canonical_record=observer,
        )

    def inputs(
        self,
        *,
        reservations: list[dict[str, object]],
        packages: list[dict[str, object]],
        package_states: dict[str, str] | None = None,
        guard: dict[str, object] | str | None = None,
        receipts: dict[str, dict[str, object] | str] | None = None,
        resolution_chain_evidence: tuple[
            binding.ResolutionChainRecordEvidence, ...
        ] = (),
        resolution_reauthorization_audit_observations: tuple[
            binding.ResolutionReauthorizationAuditObservation, ...
        ] = (),
    ) -> dict[str, object]:
        inventory = (
            observation_fixtures.ContinuationReservationCrossNamespaceObservationTests.inventory(
                reservations
            )
        )
        accounting = (
            observation_fixtures.ContinuationReservationCrossNamespaceObservationTests.accounting(
                inventory
            )
        )
        enumeration = self.candidate_enumeration(packages)
        package_assembly = self.candidate_package_assembly(
            enumeration,
            packages,
            states=package_states,
        )
        evidence = self.package_evidence(
            enumeration,
            package_assembly,
            packages,
        )
        observation = self.guard_receipt_observation(
            inventory,
            accounting,
            enumeration,
            guard=guard,
            receipts=receipts,
        )
        return {
            "expected_task_instance_id": TASK_INSTANCE_ID,
            "reservation_inventory": inventory,
            "reservation_accounting_snapshot": accounting,
            "candidate_enumeration": enumeration,
            "candidate_package_assembly": package_assembly,
            "candidate_package_evidence": evidence,
            "guard_receipt_observation": observation,
            "resolution_chain_evidence": resolution_chain_evidence,
            "resolution_reauthorization_audit_observations": (
                resolution_reauthorization_audit_observations
            ),
        }

    def test_operation_owned_terminal_closeout_is_complete_and_zero_authority(self) -> None:
        package = self.package(1)
        reservation = self.reservation_for_package(package)
        guard = build_initial_transaction_guard(package, updated_at=TIMESTAMP)
        receipt = build_terminal_receipt(
            package,
            terminal_outcome="committed",
            domain_outcome="released_to_running_handoff",
            published_at=TIMESTAMP,
        )
        result = binding.assemble_bounded_reservation_artifact_states(
            **self.inputs(
                reservations=[reservation],
                packages=[package],
                guard=guard,
                receipts={str(package["operation_id"]): receipt},
            )
        )

        self.assertEqual("complete", result.classification)
        self.assertEqual(1, result.operation_count)
        operation = result.operations[0]
        self.assertEqual("present", operation.candidate_package_state)
        self.assertEqual("present", operation.live_guard_state)
        self.assertEqual("present", operation.terminal_receipt_state)
        self.assertEqual((), operation.reason_codes)
        self.assertFalse(result.namespace_completeness_proven)
        self.assertFalse(result.gc_eligibility_proven)
        self.assertFalse(result.fresh_capacity_admission_granted)
        self.assertEqual(0, result.business_write_count)
        self.assertFalse(result.write_authority_granted)
        with self.assertRaises(FrozenInstanceError):
            result.classification = "third"  # type: ignore[misc]

    def test_exact_package_evidence_producer_integrates_and_reexports_same_type(self) -> None:
        package = self.package(8)
        reservation = self.reservation_for_package(package)
        inventory = (
            observation_fixtures.ContinuationReservationCrossNamespaceObservationTests.inventory(
                [reservation]
            )
        )
        accounting = (
            observation_fixtures.ContinuationReservationCrossNamespaceObservationTests.accounting(
                inventory
            )
        )
        enumeration = self.candidate_enumeration([package])
        locator = f"transactions/{package['operation_id']}/package.json"

        def exact_observer(path: Path, validator):
            self.assertEqual(locator, path.relative_to(self.runtime_root).as_posix())
            checked = validator(deepcopy(package))
            return "present", checked, canonical_json_bytes(checked)

        exact = (
            candidate_assembly.assemble_active_candidate_package_evidence_under_state_lock(
                self.runtime_root,
                clean_authority_snapshot=enumeration.clean_authority_snapshot,
                enumeration=enumeration,
                expected_task_instance_id=TASK_INSTANCE_ID,
                resolve_runtime_locator=self.resolver,
                observe_optional_canonical_record_with_bytes=exact_observer,
            )
        )
        observation = self.guard_receipt_observation(
            inventory,
            accounting,
            enumeration,
        )

        result = binding.assemble_bounded_reservation_artifact_states(
            expected_task_instance_id=TASK_INSTANCE_ID,
            reservation_inventory=inventory,
            reservation_accounting_snapshot=accounting,
            candidate_enumeration=enumeration,
            candidate_package_assembly=exact.package_assembly,
            candidate_package_evidence=exact.package_evidence,
            guard_receipt_observation=observation,
        )

        self.assertIs(
            candidate_assembly.CandidatePackageRecordEvidence,
            binding.CandidatePackageRecordEvidence,
        )
        self.assertEqual("complete", result.classification)
        self.assertEqual("present", result.operations[0].candidate_package_state)

    def test_candidate_package_missing_is_partial_and_unknown_dominates(self) -> None:
        package = self.package(1)
        reservation = self.reservation_for_package(package)
        operation_id = str(package["operation_id"])
        for package_state, expected, reason in (
            ("verified_absent", "partial", "candidate_package_missing"),
            ("unknown", "unknown", "candidate_package_unknown"),
        ):
            with self.subTest(package_state=package_state):
                result = binding.assemble_bounded_reservation_artifact_states(
                    **self.inputs(
                        reservations=[reservation],
                        packages=[package],
                        package_states={operation_id: package_state},
                    )
                )
                self.assertEqual(expected, result.classification)
                self.assertIn(reason, result.operations[0].reason_codes)

    def test_package_evidence_requires_exact_complete_entry_coverage(self) -> None:
        package = self.package(1)
        reservation = self.reservation_for_package(package)
        arguments = self.inputs(reservations=[reservation], packages=[package])

        arguments["candidate_package_evidence"] = ()
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "does not exactly cover",
        ):
            binding.assemble_bounded_reservation_artifact_states(**arguments)

        arguments = self.inputs(reservations=[reservation], packages=[package])
        evidence = arguments["candidate_package_evidence"][0]
        arguments["candidate_package_evidence"] = (
            replace(evidence, package_record_bytes=evidence.package_record_bytes + b" "),
        )
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "exact canonical bytes",
        ):
            binding.assemble_bounded_reservation_artifact_states(**arguments)

    def test_package_reservation_charge_and_locator_conflicts_are_third(self) -> None:
        package = self.package(1)
        reservation = self.reservation_for_package(package)
        reservation["reserved_bytes"] = int(reservation["reserved_bytes"]) + 1
        reservation["reservation_digest"] = reservation_digest(reservation)
        result = binding.assemble_bounded_reservation_artifact_states(
            **self.inputs(reservations=[reservation], packages=[package])
        )
        self.assertEqual("third", result.classification)
        self.assertIn(
            "candidate_package_reservation_charge_mismatch",
            result.operations[0].reason_codes,
        )

        package = self.package(2)
        package["reservation_id"] = "reservation-missing"
        package["package_digest"] = transaction_package_digest(package)
        reservation = self.reservation_for_package(
            package,
            reservation_id="reservation-present",
        )
        result = binding.assemble_bounded_reservation_artifact_states(
            **self.inputs(reservations=[reservation], packages=[package])
        )
        self.assertEqual("third", result.classification)
        self.assertIn(
            "candidate_package_reservation_missing",
            result.operations[0].reason_codes,
        )

    def test_held_candidate_is_third_and_null_operation_held_is_accounting_only(self) -> None:
        package = self.package(1)
        held = self.reservation_for_package(package, state="held")
        result = binding.assemble_bounded_reservation_artifact_states(
            **self.inputs(reservations=[held], packages=[package])
        )
        self.assertEqual("third", result.classification)
        self.assertIn("held_reservation_has_candidate", result.reason_codes)

        accounting_only = (
            observation_fixtures.ContinuationReservationCrossNamespaceObservationTests.reservation(
            2,
            state="held",
            operation_identity=None,
            )
        )
        result = binding.assemble_bounded_reservation_artifact_states(
            **self.inputs(reservations=[accounting_only], packages=[])
        )
        self.assertEqual("complete", result.classification)
        self.assertEqual(0, result.operation_count)
        self.assertEqual(
            (str(accounting_only["reservation_id"]),),
            result.accounting_only_reservation_ids,
        )

    def test_preformal_operation_owned_is_complete_and_multiple_reservations_are_third(self) -> None:
        package = self.package(1)
        reservation = self.reservation_for_package(package)
        result = binding.assemble_bounded_reservation_artifact_states(
            **self.inputs(reservations=[reservation], packages=[])
        )
        self.assertEqual("complete", result.classification)
        self.assertFalse(result.operations[0].candidate_marker_present)

        duplicate = deepcopy(reservation)
        duplicate["reservation_id"] = "reservation-duplicate"
        duplicate["reservation_digest"] = reservation_digest(duplicate)
        result = binding.assemble_bounded_reservation_artifact_states(
            **self.inputs(
                reservations=[reservation, duplicate],
                packages=[package],
            )
        )
        self.assertEqual("third", result.classification)
        self.assertIn(
            "operation_reservation_cardinality_third",
            result.operations[0].reason_codes,
        )

    def test_reclaimable_and_released_formal_prefix_require_receipt_and_absent_guard(self) -> None:
        for ordinal, state in ((1, "reclaimable"), (2, "released")):
            with self.subTest(state=state):
                package = self.package(ordinal)
                reservation = self.reservation_for_package(package, state=state)
                receipt = build_terminal_receipt(
                    package,
                    terminal_outcome="committed",
                    domain_outcome="released_to_running_handoff",
                    published_at=TIMESTAMP,
                )
                operation_id = str(package["operation_id"])
                result = binding.assemble_bounded_reservation_artifact_states(
                    **self.inputs(
                        reservations=[reservation],
                        packages=[package],
                        receipts={operation_id: receipt},
                    )
                )
                self.assertEqual("complete", result.classification)
                self.assertFalse(result.gc_eligibility_proven)

                missing_receipt = binding.assemble_bounded_reservation_artifact_states(
                    **self.inputs(
                        reservations=[reservation],
                        packages=[package],
                    )
                )
                self.assertEqual("third", missing_receipt.classification)
                self.assertIn(
                    "terminal_gc_reservation_receipt_missing",
                    missing_receipt.reason_codes,
                )

                guard = build_initial_transaction_guard(
                    package,
                    updated_at=TIMESTAMP,
                )
                guarded = binding.assemble_bounded_reservation_artifact_states(
                    **self.inputs(
                        reservations=[reservation],
                        packages=[package],
                        guard=guard,
                        receipts={operation_id: receipt},
                    )
                )
                self.assertEqual("third", guarded.classification)
                self.assertIn(
                    "terminal_gc_reservation_has_live_guard",
                    guarded.reason_codes,
                )

    def test_resolution_guard_is_partial_without_resolution_package_evidence(self) -> None:
        package = self.package(1)
        reservation = self.reservation_for_package(package)
        guard = build_initial_transaction_guard(package, updated_at=TIMESTAMP)
        guard.update(
            {
                "state": "resolution_prepared",
                "active_plan_kind": "resolution",
                "active_plan_digest": "a" * 64,
                "active_package_digest": "b" * 64,
                "resolution_id": "resolution-1",
            }
        )
        guard["guard_digest"] = transaction_guard_digest(guard)
        result = binding.assemble_bounded_reservation_artifact_states(
            **self.inputs(
                reservations=[reservation],
                packages=[package],
                guard=guard,
            )
        )
        self.assertEqual("partial", result.classification)
        self.assertIn(
            "resolution_package_evidence_missing",
            result.operations[0].reason_codes,
        )

    def test_resolution_chain_closes_guard_receipt_and_closeout_evidence(self) -> None:
        package = self.package(1)
        reservation = self.reservation_for_package(package)
        chain = self.resolution_chain_evidence(package)
        guard = self.resolution_guard(package, chain)
        receipt = self.resolution_receipt(package, chain)
        operation_id = str(package["operation_id"])

        cases = (
            ("guard", guard, None),
            ("receipt", None, {operation_id: receipt}),
            ("closeout", guard, {operation_id: receipt}),
        )
        for label, active_guard, receipts in cases:
            with self.subTest(label=label):
                result = binding.assemble_bounded_reservation_artifact_states(
                    **self.inputs(
                        reservations=[reservation],
                        packages=[package],
                        guard=active_guard,
                        receipts=receipts,
                        resolution_chain_evidence=(chain,),
                    )
                )
                self.assertEqual("complete", result.classification)
                operation = result.operations[0]
                self.assertEqual("present", operation.resolution_chain_state)
                self.assertEqual(
                    chain.intent_record["resolution_id"],
                    operation.resolution_id,
                )
                self.assertEqual(
                    chain.intent_record["resolution_intent_digest"],
                    operation.resolution_intent_digest,
                )
                self.assertEqual(
                    chain.authority_record["authority_digest"],
                    operation.resolution_authority_digest,
                )
                self.assertEqual(
                    chain.plan_record["resolution_plan_digest"],
                    operation.resolution_plan_digest,
                )
                self.assertEqual(
                    chain.package_record["package_digest"],
                    operation.resolution_package_digest,
                )
                self.assertEqual((), operation.reason_codes)
                with self.assertRaises(FrozenInstanceError):
                    operation.resolution_chain_state = "partial"  # type: ignore[misc]

    def test_resolution_reauthorization_without_exact_evidence_is_partial(self) -> None:
        package = self.package(1)
        reservation = self.reservation_for_package(package)
        chain = self.resolution_chain_evidence(package)
        receipt = self.resolution_receipt(
            package,
            chain,
            effective_resolution_authority_digest="f" * 64,
            resolution_reauthorization_digests=("e" * 64,),
        )
        result = binding.assemble_bounded_reservation_artifact_states(
            **self.inputs(
                reservations=[reservation],
                packages=[package],
                receipts={str(package["operation_id"]): receipt},
                resolution_chain_evidence=(chain,),
            )
        )
        self.assertEqual("partial", result.classification)
        operation = result.operations[0]
        self.assertEqual("present", operation.resolution_chain_state)
        self.assertEqual("partial", operation.resolution_reauthorization_audit_state)
        self.assertIsNone(operation.resolution_reauthorization_digests)
        self.assertIsNone(operation.effective_resolution_authority_digest)
        self.assertIn(
            "resolution_reauthorization_evidence_missing",
            result.reason_codes,
        )

    def test_reauthorization_audit_closes_receipt_only_and_closeout(self) -> None:
        package = self.package(1)
        reservation = self.reservation_for_package(package)
        chain = self.resolution_chain_evidence(package)
        receipt, head, snapshot, audit = self.reauthorization_audit_fixture(
            package,
            chain,
        )
        operation_id = str(package["operation_id"])

        for label, guard in (("receipt-only", None), ("closeout", head)):
            with self.subTest(label=label):
                result = binding.assemble_bounded_reservation_artifact_states(
                    **self.inputs(
                        reservations=[reservation],
                        packages=[package],
                        guard=guard,
                        receipts={operation_id: receipt},
                        resolution_chain_evidence=(chain,),
                        resolution_reauthorization_audit_observations=(audit,),
                    )
                )
                self.assertEqual("complete", result.classification)
                operation = result.operations[0]
                self.assertEqual(
                    "present",
                    operation.resolution_reauthorization_audit_state,
                )
                self.assertEqual(
                    snapshot.consumed_reauthorization_digests,
                    operation.resolution_reauthorization_digests,
                )
                self.assertEqual(
                    snapshot.effective_resolution_authority_digest,
                    operation.effective_resolution_authority_digest,
                )
                self.assertEqual((), operation.reason_codes)
                with self.assertRaises(FrozenInstanceError):
                    operation.resolution_reauthorization_audit_state = "partial"  # type: ignore[misc]

    def test_empty_reauthorization_audit_is_optional_or_present(self) -> None:
        package = self.package(1)
        reservation = self.reservation_for_package(package)
        chain = self.resolution_chain_evidence(package)
        receipt, _, snapshot, audit = self.reauthorization_audit_fixture(
            package,
            chain,
            with_consumption=False,
        )
        operation_id = str(package["operation_id"])

        absent = binding.assemble_bounded_reservation_artifact_states(
            **self.inputs(
                reservations=[reservation],
                packages=[package],
                receipts={operation_id: receipt},
                resolution_chain_evidence=(chain,),
            )
        )
        self.assertEqual("complete", absent.classification)
        self.assertEqual(
            "not_applicable",
            absent.operations[0].resolution_reauthorization_audit_state,
        )
        self.assertIsNone(absent.operations[0].resolution_reauthorization_digests)

        present = binding.assemble_bounded_reservation_artifact_states(
            **self.inputs(
                reservations=[reservation],
                packages=[package],
                receipts={operation_id: receipt},
                resolution_chain_evidence=(chain,),
                resolution_reauthorization_audit_observations=(audit,),
            )
        )
        self.assertEqual("complete", present.classification)
        self.assertEqual(
            "present",
            present.operations[0].resolution_reauthorization_audit_state,
        )
        self.assertEqual((), present.operations[0].resolution_reauthorization_digests)
        self.assertEqual(
            snapshot.original_authority_digest,
            present.operations[0].effective_resolution_authority_digest,
        )

    def test_unknown_reauthorization_audit_dominates_missing_chain(self) -> None:
        package = self.package(1)
        reservation = self.reservation_for_package(package)
        chain = self.resolution_chain_evidence(package)
        receipt, _, _, _ = self.reauthorization_audit_fixture(package, chain)
        operation_id = str(package["operation_id"])
        unknown = binding.ResolutionReauthorizationAuditObservation(
            operation_id=operation_id,
            state="unknown",
            snapshot=None,
            reason_codes=("resolution_reauthorization_audit_unknown",),
        )
        result = binding.assemble_bounded_reservation_artifact_states(
            **self.inputs(
                reservations=[reservation],
                packages=[package],
                receipts={operation_id: receipt},
                resolution_reauthorization_audit_observations=(unknown,),
            )
        )
        self.assertEqual("unknown", result.classification)
        self.assertEqual(
            "unknown",
            result.operations[0].resolution_reauthorization_audit_state,
        )
        self.assertIn(
            "resolution_reauthorization_audit_unknown",
            result.reason_codes,
        )
        self.assertIn("resolution_package_evidence_missing", result.reason_codes)

    def test_reauthorization_audit_snapshot_conflicts_are_third(self) -> None:
        package = self.package(1)
        reservation = self.reservation_for_package(package)
        chain = self.resolution_chain_evidence(package)
        receipt, _, snapshot, audit = self.reauthorization_audit_fixture(
            package,
            chain,
        )
        operation_id = str(package["operation_id"])
        entry = snapshot.consumed_reauthorizations[0]
        changed_digest = "e" * 64
        changed_entry = replace(entry, reauthorization_digest=changed_digest)
        changed_authority = "a" * 64
        changed_authority_entry = replace(
            entry,
            fresh_authority_digest=changed_authority,
        )
        cases = (
            (
                replace(snapshot, operation_id="operation-other"),
                "resolution_reauthorization_audit_operation_mismatch",
            ),
            (
                replace(snapshot, resolution_id="resolution-other"),
                "resolution_reauthorization_audit_resolution_id_mismatch",
            ),
            (
                replace(snapshot, original_authority_digest="b" * 64),
                "resolution_reauthorization_audit_original_authority_mismatch",
            ),
            (
                replace(snapshot, resolution_plan_digest="c" * 64),
                "resolution_reauthorization_audit_plan_mismatch",
            ),
            (
                replace(snapshot, resolution_package_digest="d" * 64),
                "resolution_reauthorization_audit_package_mismatch",
            ),
            (
                replace(snapshot, terminal_receipt_digest="1" * 64),
                "resolution_reauthorization_audit_receipt_mismatch",
            ),
            (
                replace(
                    snapshot,
                    consumed_reauthorizations=(changed_entry,),
                    consumed_reauthorization_digests=(changed_digest,),
                ),
                "resolution_reauthorization_audit_digests_mismatch",
            ),
            (
                replace(
                    snapshot,
                    consumed_reauthorizations=(changed_authority_entry,),
                    effective_resolution_authority_digest=changed_authority,
                ),
                "resolution_reauthorization_audit_effective_authority_mismatch",
            ),
        )
        for bad_snapshot, reason in cases:
            with self.subTest(reason=reason):
                bad_audit = replace(audit, snapshot=bad_snapshot)
                result = binding.assemble_bounded_reservation_artifact_states(
                    **self.inputs(
                        reservations=[reservation],
                        packages=[package],
                        receipts={operation_id: receipt},
                        resolution_chain_evidence=(chain,),
                        resolution_reauthorization_audit_observations=(bad_audit,),
                    )
                )
                self.assertEqual("third", result.classification)
                self.assertIn(reason, result.reason_codes)

    def test_reauthorization_audit_live_guard_conflicts_are_third(self) -> None:
        package = self.package(1)
        reservation = self.reservation_for_package(package)
        chain = self.resolution_chain_evidence(package)
        receipt, head, _, audit = self.reauthorization_audit_fixture(package, chain)
        operation_id = str(package["operation_id"])

        revision_drift = deepcopy(head)
        revision_drift.update(
            {
                "guard_revision": 3,
                "previous_guard_digest": head["guard_digest"],
            }
        )
        revision_drift["guard_digest"] = transaction_guard_digest(revision_drift)
        digest_drift = deepcopy(head)
        digest_drift["state"] = "needs_review"
        digest_drift["guard_digest"] = transaction_guard_digest(digest_drift)
        pointer_drift = deepcopy(head)
        pointer_drift["consumed_reauthorization_digest"] = "2" * 64
        pointer_drift["guard_digest"] = transaction_guard_digest(pointer_drift)
        cases = (
            (
                revision_drift,
                "resolution_reauthorization_audit_live_guard_revision_mismatch",
            ),
            (
                digest_drift,
                "resolution_reauthorization_audit_live_guard_digest_mismatch",
            ),
            (
                pointer_drift,
                "resolution_reauthorization_audit_live_guard_pointer_mismatch",
            ),
        )
        for guard, reason in cases:
            with self.subTest(reason=reason):
                result = binding.assemble_bounded_reservation_artifact_states(
                    **self.inputs(
                        reservations=[reservation],
                        packages=[package],
                        guard=guard,
                        receipts={operation_id: receipt},
                        resolution_chain_evidence=(chain,),
                        resolution_reauthorization_audit_observations=(audit,),
                    )
                )
                self.assertEqual("third", result.classification)
                self.assertIn(reason, result.reason_codes)

    def test_reauthorization_audit_observation_applicability_is_fail_closed(self) -> None:
        package = self.package(1)
        reservation = self.reservation_for_package(package)
        chain = self.resolution_chain_evidence(package)
        receipt, head, _, audit = self.reauthorization_audit_fixture(package, chain)
        operation_id = str(package["operation_id"])

        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "not applicable",
        ):
            binding.assemble_bounded_reservation_artifact_states(
                **self.inputs(
                    reservations=[reservation],
                    packages=[package],
                    guard=head,
                    resolution_chain_evidence=(chain,),
                    resolution_reauthorization_audit_observations=(audit,),
                )
            )

        original_receipt = build_terminal_receipt(
            package,
            terminal_outcome="committed",
            domain_outcome="released_to_running_handoff",
            published_at=TIMESTAMP,
        )
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "not applicable",
        ):
            binding.assemble_bounded_reservation_artifact_states(
                **self.inputs(
                    reservations=[reservation],
                    packages=[package],
                    receipts={operation_id: original_receipt},
                    resolution_reauthorization_audit_observations=(audit,),
                )
            )

        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "not applicable",
        ):
            binding.assemble_bounded_reservation_artifact_states(
                **self.inputs(
                    reservations=[reservation],
                    packages=[package],
                    receipts={operation_id: "unknown"},
                    resolution_reauthorization_audit_observations=(audit,),
                )
            )

        empty_receipt, _, _, _ = self.reauthorization_audit_fixture(
            package,
            chain,
            with_consumption=False,
        )
        unknown = binding.ResolutionReauthorizationAuditObservation(
            operation_id=operation_id,
            state="unknown",
            snapshot=None,
            reason_codes=("resolution_reauthorization_audit_unknown",),
        )
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "cannot be unknown",
        ):
            binding.assemble_bounded_reservation_artifact_states(
                **self.inputs(
                    reservations=[reservation],
                    packages=[package],
                    receipts={operation_id: empty_receipt},
                    resolution_chain_evidence=(chain,),
                    resolution_reauthorization_audit_observations=(unknown,),
                )
            )

    def test_reauthorization_audit_observation_shape_is_fail_closed(self) -> None:
        package = self.package(1)
        reservation = self.reservation_for_package(package)
        chain = self.resolution_chain_evidence(package)
        receipt, _, snapshot, audit = self.reauthorization_audit_fixture(
            package,
            chain,
        )
        operation_id = str(package["operation_id"])
        base = self.inputs(
            reservations=[reservation],
            packages=[package],
            receipts={operation_id: receipt},
            resolution_chain_evidence=(chain,),
        )

        invalid_observations = (
            [audit],
            (replace(audit, state="partial"),),
            (replace(audit, snapshot=None),),
            (
                binding.ResolutionReauthorizationAuditObservation(
                    operation_id=operation_id,
                    state="unknown",
                    snapshot=None,
                    reason_codes=("wrong",),
                ),
            ),
            (audit, audit),
        )
        for index, observations in enumerate(invalid_observations):
            with self.subTest(observation_case=index):
                arguments = dict(base)
                arguments["resolution_reauthorization_audit_observations"] = (
                    observations
                )
                with self.assertRaises(ContinuationCanonicalJsonError):
                    binding.assemble_bounded_reservation_artifact_states(
                        **arguments
                    )

        broken_history = replace(
            snapshot,
            guard_history_revisions=(1, 3),
        )
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "guard revisions are not continuous",
        ):
            arguments = dict(base)
            arguments["resolution_reauthorization_audit_observations"] = (
                replace(audit, snapshot=broken_history),
            )
            binding.assemble_bounded_reservation_artifact_states(**arguments)

        forged_authority = deepcopy(snapshot)
        object.__setattr__(forged_authority, "write_authority_granted", True)
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "cannot carry authority",
        ):
            arguments = dict(base)
            arguments["resolution_reauthorization_audit_observations"] = (
                replace(audit, snapshot=forged_authority),
            )
            binding.assemble_bounded_reservation_artifact_states(**arguments)

    def test_resolution_chain_rejects_exact_bytes_and_chain_drift(self) -> None:
        package = self.package(1)
        reservation = self.reservation_for_package(package)
        chain = self.resolution_chain_evidence(package)
        guard = self.resolution_guard(package, chain)

        changed_intent = deepcopy(chain.intent_record)
        changed_intent["published_at"] = "2026-10-12T17:15:01Z"
        bytes_drift = replace(chain, intent_record=changed_intent)
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "exact canonical bytes",
        ):
            binding.assemble_bounded_reservation_artifact_states(
                **self.inputs(
                    reservations=[reservation],
                    packages=[package],
                    guard=guard,
                    resolution_chain_evidence=(bytes_drift,),
                )
            )

        bad_intent_digest = deepcopy(chain.intent_record)
        bad_intent_digest["resolution_intent_digest"] = "0" * 64
        bad_authority_digest = deepcopy(chain.authority_record)
        bad_authority_digest["authority_digest"] = "0" * 64
        bad_plan_digest = deepcopy(chain.plan_record)
        bad_plan_digest["resolution_plan_digest"] = "0" * 64
        bad_package_digest = deepcopy(chain.package_record)
        bad_package_digest["package_digest"] = "0" * 64
        self_digest_drifted = (
            replace(
                chain,
                intent_record=bad_intent_digest,
                intent_record_bytes=canonical_json_bytes(bad_intent_digest),
            ),
            replace(
                chain,
                authority_record=bad_authority_digest,
                authority_record_bytes=canonical_json_bytes(
                    bad_authority_digest
                ),
            ),
            replace(
                chain,
                plan_record=bad_plan_digest,
                plan_record_bytes=canonical_json_bytes(bad_plan_digest),
            ),
            replace(
                chain,
                package_record=bad_package_digest,
                package_record_bytes=canonical_json_bytes(bad_package_digest),
            ),
        )
        for index, bad_chain in enumerate(self_digest_drifted):
            with self.subTest(self_digest_record_index=index):
                with self.assertRaises(ContinuationCanonicalJsonError):
                    binding.assemble_bounded_reservation_artifact_states(
                        **self.inputs(
                            reservations=[reservation],
                            packages=[package],
                            guard=guard,
                            resolution_chain_evidence=(bad_chain,),
                        )
                    )

        changed_intent = deepcopy(chain.intent_record)
        changed_intent["resolution_id"] = "resolution-other"
        changed_intent["resolution_manifest_digest"] = (
            resolution_intent.resolution_manifest_digest(changed_intent)
        )
        changed_intent["resolution_intent_digest"] = (
            resolution_intent.resolution_intent_digest(changed_intent)
        )

        changed_authority = deepcopy(chain.authority_record)
        changed_authority["authority_id"] = "authority-other"
        changed_authority["authority_digest"] = (
            resolution_authority.authority_digest(changed_authority)
        )

        changed_plan = deepcopy(chain.plan_record)
        changed_plan["authority_digest"] = "f" * 64
        changed_plan["resolution_plan_digest"] = (
            resolution_plan.resolution_plan_digest(changed_plan)
        )

        changed_package = deepcopy(chain.package_record)
        changed_package["reservation_id"] = "reservation-other"
        changed_package["package_digest"] = (
            resolution_package.resolution_package_digest(changed_package)
        )

        drifted = (
            replace(
                chain,
                intent_record=changed_intent,
                intent_record_bytes=canonical_json_bytes(changed_intent),
            ),
            replace(
                chain,
                authority_record=changed_authority,
                authority_record_bytes=canonical_json_bytes(changed_authority),
            ),
            replace(
                chain,
                plan_record=changed_plan,
                plan_record_bytes=canonical_json_bytes(changed_plan),
            ),
            replace(
                chain,
                package_record=changed_package,
                package_record_bytes=canonical_json_bytes(changed_package),
            ),
        )
        for index, bad_chain in enumerate(drifted):
            with self.subTest(record_index=index):
                with self.assertRaises(ContinuationCanonicalJsonError):
                    binding.assemble_bounded_reservation_artifact_states(
                        **self.inputs(
                            reservations=[reservation],
                            packages=[package],
                            guard=guard,
                            resolution_chain_evidence=(bad_chain,),
                        )
                    )

    def test_resolution_guard_pointer_drift_is_third(self) -> None:
        package = self.package(1)
        reservation = self.reservation_for_package(package)
        chain = self.resolution_chain_evidence(package)
        cases = {
            "resolution_id": (
                "resolution-other",
                "transaction_guard_resolution_id_mismatch",
            ),
            "active_plan_digest": (
                "f" * 64,
                "transaction_guard_resolution_plan_mismatch",
            ),
            "active_package_digest": (
                "e" * 64,
                "transaction_guard_resolution_package_mismatch",
            ),
        }
        for field, (value, reason) in cases.items():
            with self.subTest(field=field):
                guard = self.resolution_guard(package, chain)
                guard[field] = value
                guard["guard_digest"] = transaction_guard_digest(guard)
                result = binding.assemble_bounded_reservation_artifact_states(
                    **self.inputs(
                        reservations=[reservation],
                        packages=[package],
                        guard=guard,
                        resolution_chain_evidence=(chain,),
                    )
                )
                self.assertEqual("third", result.classification)
                self.assertIn(reason, result.reason_codes)

    def test_resolution_terminal_receipt_pointer_drift_is_third(self) -> None:
        package = self.package(1)
        reservation = self.reservation_for_package(package)
        chain = self.resolution_chain_evidence(package)
        cases = {
            "resolution_id": (
                "resolution-other",
                "terminal_receipt_resolution_id_mismatch",
            ),
            "effective_plan_digest": (
                "f" * 64,
                "terminal_receipt_resolution_plan_mismatch",
            ),
            "resolution_authority_digest": (
                "e" * 64,
                "terminal_receipt_resolution_authority_mismatch",
            ),
            "resolution_package_digest": (
                "d" * 64,
                "terminal_receipt_resolution_package_mismatch",
            ),
            "effective_resolution_authority_digest": (
                "c" * 64,
                "terminal_receipt_effective_resolution_authority_mismatch",
            ),
        }
        for field, (value, reason) in cases.items():
            with self.subTest(field=field):
                receipt = self.resolution_receipt(
                    package,
                    chain,
                    **{field: value},
                )
                result = binding.assemble_bounded_reservation_artifact_states(
                    **self.inputs(
                        reservations=[reservation],
                        packages=[package],
                        receipts={str(package["operation_id"]): receipt},
                        resolution_chain_evidence=(chain,),
                    )
                )
                self.assertEqual("third", result.classification)
                self.assertIn(reason, result.reason_codes)

    def test_resolution_evidence_collection_contract_is_fail_closed(self) -> None:
        package = self.package(1)
        reservation = self.reservation_for_package(package)
        chain = self.resolution_chain_evidence(package)
        guard = self.resolution_guard(package, chain)

        for evidence in ([chain], (object(),), (chain, chain)):
            with self.subTest(evidence_type=type(evidence).__name__):
                arguments = self.inputs(
                    reservations=[reservation],
                    packages=[package],
                    guard=guard,
                )
                arguments["resolution_chain_evidence"] = evidence
                with self.assertRaises(ContinuationCanonicalJsonError):
                    binding.assemble_bounded_reservation_artifact_states(**arguments)

        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "original-only operation",
        ):
            binding.assemble_bounded_reservation_artifact_states(
                **self.inputs(
                    reservations=[reservation],
                    packages=[package],
                    resolution_chain_evidence=(chain,),
                )
            )

        package_two = self.package(2)
        reservation_two = self.reservation_for_package(package_two)
        chain_two = self.resolution_chain_evidence(package_two)
        receipt_one = self.resolution_receipt(package, chain)
        receipt_two = self.resolution_receipt(package_two, chain_two)
        reverse_order = tuple(
            reversed(
                sorted(
                    (chain, chain_two),
                    key=lambda item: item.operation_id,
                )
            )
        )
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "unsorted",
        ):
            binding.assemble_bounded_reservation_artifact_states(
                **self.inputs(
                    reservations=[reservation, reservation_two],
                    packages=[package, package_two],
                    receipts={
                        str(package["operation_id"]): receipt_one,
                        str(package_two["operation_id"]): receipt_two,
                    },
                    resolution_chain_evidence=reverse_order,
                )
            )

    def test_original_guard_and_terminal_receipt_package_drift_are_third(self) -> None:
        package = self.package(1)
        reservation = self.reservation_for_package(package)
        drifted_package = deepcopy(package)
        drifted_package["original_plan_digest"] = "f" * 64
        drifted_package["package_digest"] = transaction_package_digest(
            drifted_package
        )
        guard = build_initial_transaction_guard(
            drifted_package,
            updated_at=TIMESTAMP,
        )
        receipt = build_terminal_receipt(
            drifted_package,
            terminal_outcome="committed",
            domain_outcome="released_to_running_handoff",
            published_at=TIMESTAMP,
        )
        result = binding.assemble_bounded_reservation_artifact_states(
            **self.inputs(
                reservations=[reservation],
                packages=[package],
                guard=guard,
                receipts={str(package["operation_id"]): receipt},
            )
        )
        self.assertEqual("third", result.classification)
        self.assertIn(
            "transaction_guard_original_plan_mismatch",
            result.reason_codes,
        )
        self.assertIn(
            "terminal_receipt_package_binding_mismatch",
            result.reason_codes,
        )

    def test_global_unknown_and_third_are_preserved_without_operations(self) -> None:
        empty = self.inputs(reservations=[], packages=[], guard="unknown")
        unknown = binding.assemble_bounded_reservation_artifact_states(**empty)
        self.assertEqual("unknown", unknown.classification)
        self.assertEqual((), unknown.operations)

        unseeded_package = self.package(1)
        unseeded_guard = build_initial_transaction_guard(
            unseeded_package,
            updated_at=TIMESTAMP,
        )
        third = binding.assemble_bounded_reservation_artifact_states(
            **self.inputs(
                reservations=[],
                packages=[],
                guard=unseeded_guard,
            )
        )
        self.assertEqual("third", third.classification)
        self.assertIn("transaction_guard_operation_unseeded", third.reason_codes)

    def test_third_dominates_unknown_and_partial(self) -> None:
        package = self.package(1)
        held = self.reservation_for_package(package, state="held")
        operation_id = str(package["operation_id"])
        result = binding.assemble_bounded_reservation_artifact_states(
            **self.inputs(
                reservations=[held],
                packages=[package],
                package_states={operation_id: "verified_absent"},
                guard="unknown",
            )
        )
        self.assertEqual("third", result.classification)
        self.assertIn("candidate_package_missing", result.reason_codes)
        self.assertIn("transaction_guard_unknown", result.reason_codes)
        self.assertIn("held_reservation_has_candidate", result.reason_codes)

    def test_forged_assembly_and_observation_are_rejected(self) -> None:
        package = self.package(1)
        reservation = self.reservation_for_package(package)
        arguments = self.inputs(reservations=[reservation], packages=[package])
        assembly = arguments["candidate_package_assembly"]
        arguments["candidate_package_assembly"] = replace(
            assembly,
            candidate_count=2,
        )
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "count conflicts",
        ):
            binding.assemble_bounded_reservation_artifact_states(**arguments)

        receipt = build_terminal_receipt(
            package,
            terminal_outcome="committed",
            domain_outcome="released_to_running_handoff",
            published_at=TIMESTAMP,
        )
        arguments = self.inputs(
            reservations=[reservation],
            packages=[package],
            receipts={str(package["operation_id"]): receipt},
        )
        observation = arguments["guard_receipt_observation"]
        observed_receipt = observation.receipts[0]
        invalid_record = deepcopy(observed_receipt.record)
        invalid_record["receipt_digest"] = "0" * 64
        forged_receipt = replace(
            observed_receipt,
            state="third",
            record=invalid_record,
            index_entry=None,
            reason_codes=("terminal_receipt_identity_third",),
        )
        arguments["guard_receipt_observation"] = replace(
            observation,
            receipts=(forged_receipt,),
            observation_state="third",
            reason_codes=("terminal_receipt_identity_third",),
        )
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "receipt_digest does not match",
        ):
            binding.assemble_bounded_reservation_artifact_states(**arguments)

        arguments = self.inputs(reservations=[reservation], packages=[package])
        observation = arguments["guard_receipt_observation"]
        arguments["guard_receipt_observation"] = replace(
            observation,
            receipt_observation_count=0,
        )
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "count conflicts",
        ):
            binding.assemble_bounded_reservation_artifact_states(**arguments)

    def test_module_is_pure_dependency_bounded_and_under_size_limit(self) -> None:
        source_path = (
            ROOT
            / "ai_context_framework"
            / "continuation_reservation_artifact_binding.py"
        )
        source = source_path.read_text(encoding="utf-8")
        self.assertLessEqual(len(source.splitlines()), 2000)
        tree = ast.parse(source)
        imported_modules: list[str] = []
        forbidden_calls: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported_modules.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported_modules.append(node.module)
            elif isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name):
                    name = node.func.id
                elif isinstance(node.func, ast.Attribute):
                    name = node.func.attr
                else:
                    continue
                if name in {
                    "open",
                    "read_bytes",
                    "read_text",
                    "write_bytes",
                    "write_text",
                    "unlink",
                    "replace",
                    "scandir",
                }:
                    forbidden_calls.append(name)
        self.assertFalse(forbidden_calls)
        self.assertFalse(
            any(
                module == "ai_context_framework.continuation_transaction"
                or module.startswith("ai_context_framework.commands")
                for module in imported_modules
            )
        )


if __name__ == "__main__":
    unittest.main()
