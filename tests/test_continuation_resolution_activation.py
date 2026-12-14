from __future__ import annotations

import ast
import copy
import inspect
import json
import unittest
from dataclasses import FrozenInstanceError, replace
from pathlib import Path

from ai_context_framework import continuation_resolution_activation as activation
from ai_context_framework import continuation_resolution_authority as authority_contract
from ai_context_framework import continuation_reservation as reservation_contract
from ai_context_framework import continuation_resolution_package as resolution_package_contract
from ai_context_framework import continuation_resolution_plan as plan_contract
from ai_context_framework import continuation_runtime_workspace as workspace_contract
from ai_context_framework.continuation_operation import finalize_scope_id
from ai_context_framework.continuation_transaction_contracts import (
    ContinuationCanonicalJsonError,
    build_effect_journal_projection,
    build_effect_snapshot,
    transaction_package_digest,
    validate_transaction_package,
)
from ai_context_framework.continuation_transaction_guard import (
    build_initial_transaction_guard,
    transaction_guard_digest,
    validate_transaction_guard,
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
FINAL_P1_PATH = (
    ROOT
    / "docs"
    / "ai"
    / "reference"
    / "continuation-finalize"
    / "validation"
    / "final_p1_golden_vectors.json"
)
TIMESTAMP = "2026-10-03T09:00:00Z"


class ResolutionActivationIdentityTests(unittest.TestCase):
    @staticmethod
    def golden(name: str) -> dict[str, object]:
        vectors = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))
        return copy.deepcopy(vectors[name]["record"])

    @classmethod
    def original_package(cls) -> dict[str, object]:
        package = cls.golden("target_manifest_digest")
        authority = cls.golden("authority_digest")
        intent = cls.golden("resolution_intent_digest")
        package["finalize_scope_id"] = finalize_scope_id(
            task_instance_id=str(package["task_instance_id"]),
            lease_id=str(package["lease_id"]),
            generation=int(package["generation"]),
        )
        package["request_digest"] = authority["original_request_digest"]
        package["original_plan_digest"] = intent["original_plan_digest"]
        package["guard_publication_locator"] = "guard-publication.json"
        package["package_digest"] = transaction_package_digest(package)
        return validate_transaction_package(package)

    @classmethod
    def candidate_guard(
        cls,
        package: dict[str, object],
        *,
        commit_started: bool = False,
    ) -> dict[str, object]:
        guard = build_initial_transaction_guard(package, updated_at=TIMESTAMP)
        guard["state"] = "resolution_candidate"
        guard["commit_started"] = commit_started
        guard["commit_started_at"] = TIMESTAMP if commit_started else None
        guard["guard_digest"] = transaction_guard_digest(guard)
        return validate_transaction_guard(guard)

    @classmethod
    def chain(cls) -> tuple[dict[str, object], ...]:
        package = cls.original_package()
        return (
            package,
            cls.candidate_guard(package),
            cls.golden("resolution_intent_digest"),
            cls.golden("authority_digest"),
            cls.golden("resolution_plan_digest"),
            cls.golden("resolution_package_digest"),
        )

    @staticmethod
    def validate(chain: tuple[dict[str, object], ...]):
        return activation.validate_resolution_activation_identity_bindings(*chain)

    @classmethod
    def current_targets(
        cls,
        intent: dict[str, object] | None = None,
    ) -> list[dict[str, object]]:
        checked_intent = intent or cls.golden("resolution_intent_digest")
        return [
            {
                "ordinal": target["ordinal"],
                "logical_target": target["logical_target"],
                "state": target["resolution_current_state"],
                "digest": target["resolution_current_digest"],
            }
            for target in checked_intent["targets"]
        ]

    @staticmethod
    def workspace_evidence() -> tuple[
        dict[str, object],
        dict[str, object],
        dict[tuple[str, int, str], bytes],
    ]:
        content = b"activation workspace evidence\n"
        content_digest = workspace_contract.workspace_content_digest(content)
        components: dict[str, object] = {
            "schema_version": "acf.continuation.workspace-components.v1",
            "snapshot_version": 1,
            "head": "a" * 40,
            "index_stage": [
                {"path": "README.md", "mode": "100644", "oid": "b" * 40, "stage": 0}
            ],
            "tracked_dirty": [
                {
                    "path": "README.md",
                    "staged_state": "present",
                    "staged_digest": content_digest,
                    "unstaged_state": "absent",
                    "unstaged_digest": None,
                }
            ],
            "untracked": [],
            "rename_copy": [],
            "symlink": [],
            "stat_only": [],
            "submodule": [],
            "sampled_at": TIMESTAMP,
        }
        fingerprint = workspace_contract.build_workspace_fingerprint(components)
        witnesses = {("tracked_dirty", 0, "staged_digest"): content}
        return components, fingerprint, witnesses

    @staticmethod
    def effect_evidence(
        *,
        unresolved: bool = False,
    ) -> tuple[dict[str, object], dict[str, object]]:
        entries: list[dict[str, object]] = []
        if unresolved:
            entries.append(
                {
                    "effect_id": "effect-1",
                    "effect_contract_digest": "a" * 64,
                    "status": "submitted",
                    "external_identity": "external-1",
                    "responsibility": "external_system",
                    "local_writer_live": False,
                    "terminality": "nonterminal",
                }
            )
        journal = build_effect_journal_projection(7, entries)
        snapshot = build_effect_snapshot(journal, sampled_at=TIMESTAMP)
        return journal, snapshot

    @classmethod
    def evidence_identity(
        cls,
        fingerprint: dict[str, object],
        effect_snapshot: dict[str, object],
    ) -> activation.ResolutionActivationIdentitySnapshot:
        return replace(
            cls.validate(cls.chain()),
            prepared_workspace_fingerprint=str(fingerprint["fingerprint_digest"]),
            effect_snapshot_digest=str(effect_snapshot["snapshot_digest"]),
        )

    @classmethod
    def accounting_snapshot(
        cls,
        package: dict[str, object],
        *,
        resolution_extra_bytes: int = 256,
    ) -> reservation_contract.CleanReservationLedgerAccountingSnapshot:
        final_p1 = json.loads(FINAL_P1_PATH.read_text(encoding="utf-8"))
        measurement = copy.deepcopy(final_p1["storage"]["measurement"])
        measurement["task_instance_id"] = package["task_instance_id"]
        measurement["measurement_digest"] = (
            reservation_contract.storage_measurement_digest(measurement)
        )

        reservation = cls.golden("reservation_digest")
        for field in (
            "reservation_id",
            "task_instance_id",
            "client_request_id",
            "operation_id",
            "lease_id",
            "generation",
        ):
            reservation[field] = package[field]
        reservation["revision"] = 1
        reservation["state"] = "operation_owned"
        reservation["reserved_bytes"] = package["storage_reservation_bytes"]
        reservation["resolution_extra_bytes"] = resolution_extra_bytes
        reservation["created_at"] = TIMESTAMP
        reservation["updated_at"] = TIMESTAMP
        reservation["gc_state"] = "none"
        reservation["gc_manifest"] = []
        reservation["gc_manifest_digest"] = None
        reservation["reservation_digest"] = reservation_contract.reservation_digest(
            reservation
        )

        entry = {
            "reservation_id": reservation["reservation_id"],
            "reservation_revision": reservation["revision"],
            "state": reservation["state"],
            "reserved_bytes": reservation["reserved_bytes"],
            "resolution_extra_bytes": reservation["resolution_extra_bytes"],
            "reservation_digest": reservation["reservation_digest"],
            "operation_id": reservation["operation_id"],
            "client_request_id": reservation["client_request_id"],
            "lease_id": reservation["lease_id"],
            "generation": reservation["generation"],
        }
        ledger = cls.golden("ledger_digest")
        ledger["task_instance_id"] = package["task_instance_id"]
        ledger["ledger_revision"] = 1
        ledger["measured_free_bytes"] = measurement["caller_available_bytes"]
        ledger["measurement_digest"] = measurement["measurement_digest"]
        ledger["held_total_bytes"] = (
            int(reservation["reserved_bytes"])
            + int(reservation["resolution_extra_bytes"])
        )
        ledger["entries"] = [entry]
        ledger["updated_at"] = TIMESTAMP
        ledger["accounting_state"] = "clean"
        ledger["pending_transition"] = None
        ledger["measurement_locator"] = (
            f"storage-measurements/{measurement['measurement_id']}.json"
        )
        ledger["ledger_digest"] = reservation_contract.reservation_ledger_digest(
            ledger
        )
        return reservation_contract.validate_clean_reservation_ledger_accounting(
            measurement,
            ledger,
            {str(reservation["reservation_id"]): reservation},
        )

    def test_valid_chain_freezes_expected_cas_and_successor_pointers(self) -> None:
        chain = self.chain()
        before = copy.deepcopy(chain)

        snapshot = self.validate(chain)

        self.assertEqual(before, chain)
        self.assertEqual("task-1", snapshot.task_instance_id)
        self.assertEqual(chain[0]["operation_id"], snapshot.operation_id)
        self.assertEqual(chain[0]["package_digest"], snapshot.original_package_digest)
        self.assertEqual(
            chain[1]["guard_digest"], snapshot.expected_guard_cas.guard_digest
        )
        self.assertEqual(
            "resolution_candidate", snapshot.expected_guard_cas.state
        )
        self.assertEqual(
            chain[1]["guard_revision"] + 1,
            snapshot.successor_pointers.guard_revision,
        )
        self.assertEqual("resolution_prepared", snapshot.successor_pointers.state)
        self.assertEqual("resolution", snapshot.successor_pointers.active_plan_kind)
        self.assertEqual(
            chain[4]["resolution_plan_digest"],
            snapshot.successor_pointers.active_plan_digest,
        )
        self.assertEqual(
            chain[5]["package_digest"],
            snapshot.successor_pointers.active_package_digest,
        )
        self.assertEqual(0, snapshot.business_write_count)
        self.assertFalse(snapshot.write_authority_granted)
        with self.assertRaises(FrozenInstanceError):
            snapshot.write_authority_granted = True  # type: ignore[misc]

    def test_commit_started_is_preserved_without_granting_write_authority(self) -> None:
        chain = list(self.chain())
        chain[1] = self.candidate_guard(chain[0], commit_started=True)

        snapshot = self.validate(tuple(chain))

        self.assertTrue(snapshot.successor_pointers.commit_started)
        self.assertEqual(TIMESTAMP, snapshot.successor_pointers.commit_started_at)
        self.assertFalse(snapshot.write_authority_granted)

    def test_rejects_non_candidate_or_activated_source_guard(self) -> None:
        for mutation in ("prepared", "activated"):
            with self.subTest(mutation=mutation):
                chain = list(self.chain())
                guard = copy.deepcopy(chain[1])
                if mutation == "prepared":
                    guard["state"] = "prepared"
                else:
                    guard["state"] = "resolution_prepared"
                    guard["active_plan_kind"] = "resolution"
                    guard["resolution_id"] = "resolution-1"
                    guard["active_plan_digest"] = chain[4][
                        "resolution_plan_digest"
                    ]
                    guard["active_package_digest"] = chain[5]["package_digest"]
                guard["guard_digest"] = transaction_guard_digest(guard)
                chain[1] = validate_transaction_guard(guard)
                with self.assertRaises(ContinuationCanonicalJsonError):
                    self.validate(tuple(chain))

    def test_rejects_each_original_package_guard_binding_drift(self) -> None:
        variants = {
            "finalize_scope_id": "scope-other",
            "client_request_id": "request-other",
            "lease_id": "lease-other",
            "generation": 8,
            "transaction_epoch": "tx-other",
            "active_plan_digest": "f" * 64,
            "active_package_digest": "e" * 64,
        }
        for field, value in variants.items():
            with self.subTest(field=field):
                chain = list(self.chain())
                guard = copy.deepcopy(chain[1])
                guard[field] = value
                guard["guard_digest"] = transaction_guard_digest(guard)
                chain[1] = validate_transaction_guard(guard)
                with self.assertRaises(ContinuationCanonicalJsonError):
                    self.validate(tuple(chain))

    def test_rejects_nondeterministic_original_scope_even_if_guard_matches(self) -> None:
        chain = list(self.chain())
        package = copy.deepcopy(chain[0])
        package["finalize_scope_id"] = "scope-other"
        package["package_digest"] = transaction_package_digest(package)
        chain[0] = validate_transaction_package(package)
        guard = self.candidate_guard(chain[0])
        chain[1] = guard

        with self.assertRaises(ContinuationCanonicalJsonError):
            self.validate(tuple(chain))

    def test_rejects_authority_guard_revision_or_original_request_drift(self) -> None:
        for field, value in (
            ("guard_revision", 2),
            ("original_request_digest", "f" * 64),
        ):
            with self.subTest(field=field):
                chain = list(self.chain())
                authority = copy.deepcopy(chain[3])
                authority[field] = value
                authority["authority_digest"] = authority_contract.authority_digest(
                    authority
                )
                plan = copy.deepcopy(chain[4])
                plan["authority_digest"] = authority["authority_digest"]
                plan["resolution_plan_digest"] = plan_contract.resolution_plan_digest(
                    plan
                )
                resolution_package = copy.deepcopy(chain[5])
                resolution_package["authority_digest"] = authority[
                    "authority_digest"
                ]
                resolution_package["resolution_plan_digest"] = plan[
                    "resolution_plan_digest"
                ]
                resolution_package["package_digest"] = (
                    resolution_package_contract.resolution_package_digest(
                        resolution_package
                    )
                )
                chain[3] = authority
                chain[4] = plan
                chain[5] = resolution_package

                with self.assertRaises(ContinuationCanonicalJsonError):
                    self.validate(tuple(chain))

    def test_rejects_resolution_package_reservation_substitution(self) -> None:
        chain = list(self.chain())
        resolution_package = copy.deepcopy(chain[5])
        resolution_package["reservation_id"] = "reservation-other"
        resolution_package["package_digest"] = (
            resolution_package_contract.resolution_package_digest(
                resolution_package
            )
        )
        chain[5] = resolution_package

        with self.assertRaises(ContinuationCanonicalJsonError):
            self.validate(tuple(chain))

    def test_api_has_no_bare_authenticity_or_activation_flag(self) -> None:
        parameters = inspect.signature(
            activation.validate_resolution_activation_identity_bindings
        ).parameters
        self.assertNotIn("authenticity", parameters)
        self.assertNotIn("authenticated", parameters)
        self.assertNotIn("write_authority_granted", parameters)
        self.assertFalse(hasattr(activation, "activate_resolution_guard"))
        self.assertFalse(hasattr(activation, "publish_resolution_candidate"))

    def test_current_targets_bind_exactly_to_approved_current_before(self) -> None:
        intent = self.golden("resolution_intent_digest")
        observations = self.current_targets(intent)
        before = copy.deepcopy((intent, observations))

        snapshot = activation.validate_resolution_activation_current_target_bindings(
            intent,
            observations,
        )

        self.assertEqual(before, (intent, observations))
        self.assertEqual(intent["operation_id"], snapshot.operation_id)
        self.assertEqual(intent["resolution_id"], snapshot.resolution_id)
        self.assertEqual(intent["resolution_intent_digest"], snapshot.resolution_intent_digest)
        self.assertEqual(6, len(snapshot.targets))
        self.assertEqual(
            [
                (target["ordinal"], target["logical_target"])
                for target in observations
            ],
            [(target.ordinal, target.logical_target) for target in snapshot.targets],
        )
        self.assertEqual(0, snapshot.business_write_count)
        self.assertFalse(snapshot.write_authority_granted)
        with self.assertRaises(FrozenInstanceError):
            snapshot.targets = ()  # type: ignore[misc]

    def test_current_targets_reject_shape_order_and_identity_drift(self) -> None:
        intent = self.golden("resolution_intent_digest")
        variants: list[list[dict[str, object]]] = []

        variants.append(self.current_targets(intent)[:-1])

        wrong_ordinal = self.current_targets(intent)
        wrong_ordinal[0]["ordinal"] = 1
        variants.append(wrong_ordinal)

        wrong_target = self.current_targets(intent)
        wrong_target[0]["logical_target"] = "control.json"
        variants.append(wrong_target)

        extra_field = self.current_targets(intent)
        extra_field[0]["locator"] = "state.json"
        variants.append(extra_field)

        for index, observations in enumerate(variants):
            with self.subTest(index=index):
                with self.assertRaises(ContinuationCanonicalJsonError):
                    activation.validate_resolution_activation_current_target_bindings(
                        intent,
                        observations,
                    )

    def test_current_targets_reject_invalid_state_digest_pairs(self) -> None:
        intent = self.golden("resolution_intent_digest")

        invalid_state = self.current_targets(intent)
        invalid_state[0]["state"] = "unknown"

        present_without_digest = self.current_targets(intent)
        present_index = next(
            index
            for index, target in enumerate(present_without_digest)
            if target["state"] == "present"
        )
        present_without_digest[present_index]["digest"] = None

        absent_with_digest = self.current_targets(intent)
        absent_index = next(
            index
            for index, target in enumerate(absent_with_digest)
            if target["state"] == "absent"
        )
        absent_with_digest[absent_index]["digest"] = "a" * 64

        for observations in (
            invalid_state,
            present_without_digest,
            absent_with_digest,
        ):
            with self.assertRaises(ContinuationCanonicalJsonError):
                activation.validate_resolution_activation_current_target_bindings(
                    intent,
                    observations,
                )

    def test_current_targets_reject_approved_after_and_third_state(self) -> None:
        intent = self.golden("resolution_intent_digest")
        approved_after = self.current_targets(intent)
        after_index = next(
            index
            for index, target in enumerate(intent["targets"])
            if target["resolution_state"] in {"present", "absent"}
            and (
                target["resolution_state"],
                target["resolution_digest"],
            )
            != (
                target["resolution_current_state"],
                target["resolution_current_digest"],
            )
        )
        approved_after[after_index]["state"] = intent["targets"][after_index][
            "resolution_state"
        ]
        approved_after[after_index]["digest"] = intent["targets"][after_index][
            "resolution_digest"
        ]

        third_state = self.current_targets(intent)
        third_state[0]["state"] = "present"
        third_state[0]["digest"] = "c" * 64

        for observations in (approved_after, third_state):
            with self.assertRaises(ContinuationCanonicalJsonError):
                activation.validate_resolution_activation_current_target_bindings(
                    intent,
                    observations,
                )

    def test_workspace_effect_evidence_binds_typed_records_without_write_authority(
        self,
    ) -> None:
        components, fingerprint, witnesses = self.workspace_evidence()
        journal, effect_snapshot = self.effect_evidence()
        identity = self.evidence_identity(fingerprint, effect_snapshot)
        before = copy.deepcopy(
            (identity, components, fingerprint, witnesses, journal, effect_snapshot)
        )

        evidence = activation.validate_resolution_activation_workspace_effect_bindings(
            identity,
            components,
            fingerprint,
            effect_snapshot,
            workspace_content_witnesses=witnesses,
            effect_journal_projection=journal,
        )

        self.assertEqual(
            before,
            (identity, components, fingerprint, witnesses, journal, effect_snapshot),
        )
        self.assertEqual(identity.operation_id, evidence.operation_id)
        self.assertEqual(identity.resolution_id, evidence.resolution_id)
        self.assertEqual(
            identity.prepared_workspace_fingerprint,
            evidence.workspace_fingerprint_digest,
        )
        self.assertEqual(identity.effect_snapshot_digest, evidence.effect_snapshot_digest)
        self.assertEqual(0, evidence.unresolved_effect_count)
        self.assertEqual((), evidence.covered_effect_ids)
        self.assertFalse(evidence.semantic_effect_gate_granted)
        self.assertEqual(0, evidence.business_write_count)
        self.assertFalse(evidence.write_authority_granted)
        with self.assertRaises(FrozenInstanceError):
            evidence.write_authority_granted = True  # type: ignore[misc]

    def test_workspace_effect_evidence_rejects_workspace_witness_or_identity_drift(
        self,
    ) -> None:
        components, fingerprint, witnesses = self.workspace_evidence()
        journal, effect_snapshot = self.effect_evidence()
        identity = self.evidence_identity(fingerprint, effect_snapshot)

        corrupt_witnesses = dict(witnesses)
        corrupt_witnesses[("tracked_dirty", 0, "staged_digest")] = b"different\n"
        with self.assertRaises(ContinuationCanonicalJsonError):
            activation.validate_resolution_activation_workspace_effect_bindings(
                identity,
                components,
                fingerprint,
                effect_snapshot,
                workspace_content_witnesses=corrupt_witnesses,
                effect_journal_projection=journal,
            )

        drifted_components = copy.deepcopy(components)
        drifted_components["head"] = "c" * 40
        drifted_fingerprint = workspace_contract.build_workspace_fingerprint(
            drifted_components
        )
        with self.assertRaises(ContinuationCanonicalJsonError):
            activation.validate_resolution_activation_workspace_effect_bindings(
                identity,
                drifted_components,
                drifted_fingerprint,
                effect_snapshot,
                workspace_content_witnesses=witnesses,
                effect_journal_projection=journal,
            )

    def test_workspace_effect_evidence_rejects_incomplete_or_mismatched_effect(self) -> None:
        components, fingerprint, witnesses = self.workspace_evidence()
        journal, effect_snapshot = self.effect_evidence()
        identity = self.evidence_identity(fingerprint, effect_snapshot)

        drifted_journal, alternate_snapshot = self.effect_evidence(unresolved=True)
        with self.assertRaises(ContinuationCanonicalJsonError):
            activation.validate_resolution_activation_workspace_effect_bindings(
                identity,
                components,
                fingerprint,
                effect_snapshot,
                workspace_content_witnesses=witnesses,
                effect_journal_projection=drifted_journal,
            )
        with self.assertRaises(ContinuationCanonicalJsonError):
            activation.validate_resolution_activation_workspace_effect_bindings(
                identity,
                components,
                fingerprint,
                alternate_snapshot,
                workspace_content_witnesses=witnesses,
                effect_journal_projection=drifted_journal,
            )

    def test_complete_nonterminal_effect_remains_semantically_unauthorized(self) -> None:
        components, fingerprint, witnesses = self.workspace_evidence()
        journal, effect_snapshot = self.effect_evidence(unresolved=True)
        identity = self.evidence_identity(fingerprint, effect_snapshot)

        evidence = activation.validate_resolution_activation_workspace_effect_bindings(
            identity,
            components,
            fingerprint,
            effect_snapshot,
            workspace_content_witnesses=witnesses,
            effect_journal_projection=journal,
        )

        self.assertEqual(1, evidence.unresolved_effect_count)
        self.assertEqual(("effect-1",), evidence.covered_effect_ids)
        self.assertEqual("submitted", evidence.status)
        self.assertEqual("external_system", evidence.responsibility)
        self.assertEqual("nonterminal", evidence.terminality)
        self.assertFalse(evidence.semantic_effect_gate_granted)
        self.assertFalse(evidence.write_authority_granted)

    def test_reservation_accounting_binds_exact_operation_owned_charge(self) -> None:
        chain = self.chain()
        identity = self.validate(chain)
        accounting = self.accounting_snapshot(chain[0])
        before = copy.deepcopy((identity, chain[0], accounting))

        evidence = (
            activation.validate_resolution_activation_reservation_accounting_bindings(
                identity,
                chain[0],
                accounting,
            )
        )

        self.assertEqual(before, (identity, chain[0], accounting))
        self.assertEqual(identity.task_instance_id, evidence.task_instance_id)
        self.assertEqual(identity.operation_id, evidence.operation_id)
        self.assertEqual(identity.resolution_id, evidence.resolution_id)
        self.assertEqual(identity.reservation_id, evidence.reservation_id)
        self.assertEqual("operation_owned", evidence.reservation_state)
        self.assertEqual(chain[0]["storage_reservation_bytes"], evidence.reserved_bytes)
        self.assertEqual(256, evidence.resolution_extra_bytes)
        self.assertEqual(
            evidence.reserved_bytes + evidence.resolution_extra_bytes,
            evidence.held_total_bytes,
        )
        self.assertFalse(evidence.namespace_completeness_proven)
        self.assertFalse(evidence.fresh_capacity_admission_granted)
        self.assertEqual(0, evidence.business_write_count)
        self.assertFalse(evidence.write_authority_granted)
        with self.assertRaises(FrozenInstanceError):
            evidence.write_authority_granted = True  # type: ignore[misc]

    def test_reservation_accounting_rejects_package_storage_charge_drift(self) -> None:
        chain = self.chain()
        identity = self.validate(chain)
        accounting = self.accounting_snapshot(chain[0])
        package = copy.deepcopy(chain[0])
        package["storage_reservation_bytes"] = (
            int(package["storage_reservation_bytes"]) + 1
        )
        package["package_digest"] = transaction_package_digest(package)
        drifted_identity = replace(
            identity,
            original_package_digest=str(package["package_digest"]),
        )

        with self.assertRaises(ContinuationCanonicalJsonError):
            activation.validate_resolution_activation_reservation_accounting_bindings(
                drifted_identity,
                package,
                accounting,
            )

    def test_reservation_accounting_rejects_own_identity_or_state_drift(self) -> None:
        chain = self.chain()
        identity = self.validate(chain)
        accounting = self.accounting_snapshot(chain[0])
        own = accounting.entries[0]
        cases = (
            replace(own, state="held"),
            replace(own, reservation_id="reservation-other"),
            replace(own, operation_id="operation-other"),
            replace(own, client_request_id="request-other"),
            replace(own, lease_id="lease-other"),
            replace(own, generation=own.generation + 1),
        )

        for entry in cases:
            with self.subTest(entry=entry):
                snapshot = replace(accounting, entries=(entry,))
                with self.assertRaises(ContinuationCanonicalJsonError):
                    activation.validate_resolution_activation_reservation_accounting_bindings(
                        identity,
                        chain[0],
                        snapshot,
                    )

    def test_reservation_accounting_rejects_missing_duplicate_or_authorized_snapshot(
        self,
    ) -> None:
        chain = self.chain()
        identity = self.validate(chain)
        accounting = self.accounting_snapshot(chain[0])
        own = accounting.entries[0]

        missing = replace(accounting, entries=(), held_total_bytes=0)
        duplicate = replace(
            accounting,
            entries=(own, own),
            held_total_bytes=2
            * (own.reserved_bytes + own.resolution_extra_bytes),
        )
        for snapshot in (missing, duplicate):
            with self.assertRaises(ContinuationCanonicalJsonError):
                activation.validate_resolution_activation_reservation_accounting_bindings(
                    identity,
                    chain[0],
                    snapshot,
                )

        forged_authority = self.accounting_snapshot(chain[0])
        object.__setattr__(
            forged_authority,
            "fresh_capacity_admission_granted",
            True,
        )
        with self.assertRaises(ContinuationCanonicalJsonError):
            activation.validate_resolution_activation_reservation_accounting_bindings(
                identity,
                chain[0],
                forged_authority,
            )

    def test_reservation_accounting_api_exposes_no_capacity_or_write_flag(self) -> None:
        parameters = inspect.signature(
            activation.validate_resolution_activation_reservation_accounting_bindings
        ).parameters
        self.assertEqual(
            ("identity_snapshot", "original_package", "accounting_snapshot"),
            tuple(parameters),
        )
        constructor_parameters = inspect.signature(
            activation.ResolutionActivationReservationAccountingSnapshot
        ).parameters
        self.assertNotIn("namespace_completeness_proven", constructor_parameters)
        self.assertNotIn("fresh_capacity_admission_granted", constructor_parameters)
        self.assertNotIn("business_write_count", constructor_parameters)
        self.assertNotIn("write_authority_granted", constructor_parameters)

    def test_module_remains_dependency_light_and_io_free(self) -> None:
        path = (
            ROOT
            / "ai_context_framework"
            / "continuation_resolution_activation.py"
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
                    "mkdir",
                    "open",
                    "read_bytes",
                    "read_text",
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

