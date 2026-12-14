from __future__ import annotations

import ast
import json
import unittest
from copy import deepcopy
from dataclasses import FrozenInstanceError
from inspect import signature
from pathlib import Path
from typing import Any, Callable

from ai_context_framework import continuation_migration as migration
from ai_context_framework import continuation_migration_completion as completion
from ai_context_framework import (
    continuation_migration_completion_observation as observation,
)
from ai_context_framework import continuation_migration_intent as intent
from ai_context_framework import continuation_migration_receipt as receipt
from ai_context_framework.continuation_transaction_contracts import (
    ContinuationCanonicalJsonError,
    canonical_json_bytes,
)


ROOT = Path(__file__).resolve().parents[1]
GOLDEN_PATH = (
    ROOT
    / "docs"
    / "ai"
    / "reference"
    / "continuation-finalize"
    / "validation"
    / "migration_golden_vectors.json"
)


class ContinuationMigrationCompletionObservationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.golden = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))

    def source(self) -> dict[str, object]:
        return deepcopy(
            self.golden["source_control_digest"]["payload"]["source_control"]
        )

    def bundle(self) -> dict[str, Any]:
        source_mapping = migration.build_migration_source_snapshot_mapping(
            migration_id="m-1",
            task_instance_id="t-1",
            source_control=self.source(),
        )
        staged_config = migration.build_migration_staged_config(
            source_mapping=source_mapping,
        )
        activating_control = migration.build_migration_activating_control(
            source_mapping=source_mapping,
            staged_config=staged_config,
            updated_at="2026-10-04T10:00:00Z",
        )
        staged_receipt = migration.build_migration_staged_receipt_candidate(
            source_mapping=source_mapping,
            staged_config=staged_config,
            activating_control=activating_control,
            legacy_writer_matrix_digest="4" * 64,
            legacy_binary_manifest_digest="5" * 64,
            published_at="2026-10-03T09:00:00Z",
        )
        prepared_intent = intent.build_migration_prepared_intent_candidate(
            source_mapping=source_mapping,
            staged_config=staged_config,
            activating_control=activating_control,
            staged_receipt=staged_receipt,
            revision=7,
            legacy_binary_manifest_locator="migration/legacy-writers.json",
            updated_at="2026-10-03T09:00:00Z",
        )
        activating_transition = intent.build_migration_intent_activating_transition(
            source_mapping=source_mapping,
            staged_config=staged_config,
            activating_control=activating_control,
            staged_receipt=staged_receipt,
            prepared_intent=prepared_intent,
            updated_at="2026-10-03T09:00:01Z",
        )
        final_receipt = receipt.build_migration_final_receipt_candidate(
            source_mapping=source_mapping,
            staged_config=staged_config,
            activating_control=activating_control,
            staged_receipt=staged_receipt,
            published_at="2026-10-03T09:00:02Z",
        )
        receipt_binding = intent.build_migration_intent_receipt_binding_transition(
            source_mapping=source_mapping,
            staged_config=staged_config,
            activating_control=activating_control,
            staged_receipt=staged_receipt,
            prepared_intent=prepared_intent,
            activating_transition=activating_transition,
            final_receipt=final_receipt,
            updated_at="2026-10-03T09:00:03Z",
        )
        plan = completion.build_migration_enabled_completion_plan(
            source_mapping=source_mapping,
            staged_config=staged_config,
            activating_control=activating_control,
            staged_receipt=staged_receipt,
            prepared_intent=prepared_intent,
            activating_transition=activating_transition,
            final_receipt=final_receipt,
            receipt_binding_transition=receipt_binding,
            control_updated_at="2026-10-03T09:00:04Z",
            intent_updated_at="2026-10-03T09:00:05Z",
        )
        return {
            "source_mapping": source_mapping,
            "staged_config": staged_config,
            "activating_control": activating_control,
            "staged_receipt": staged_receipt,
            "prepared_intent": prepared_intent,
            "activating_transition": activating_transition,
            "final_receipt": final_receipt,
            "receipt_binding_transition": receipt_binding,
            "completion_plan": plan,
        }

    @staticmethod
    def observer(
        label: str,
        value: tuple[str, dict[str, Any] | None, bytes | None],
        calls: list[str],
    ) -> Callable[[], tuple[str, dict[str, Any] | None, bytes | None]]:
        state, record, record_bytes = value

        def observe() -> tuple[str, dict[str, Any] | None, bytes | None]:
            calls.append(label)
            return (
                state,
                None if record is None else deepcopy(record),
                record_bytes,
            )

        return observe

    def run_observation(
        self,
        bundle: dict[str, Any],
        *,
        final_receipt_value: tuple[str, dict[str, Any] | None, bytes | None],
        config_value: tuple[str, dict[str, Any] | None, bytes | None],
        control_value: tuple[str, dict[str, Any] | None, bytes | None],
        intent_value: tuple[str, dict[str, Any] | None, bytes | None],
        calls: list[str] | None = None,
    ) -> observation.MigrationEnabledCompletionObservation:
        call_log = [] if calls is None else calls
        return observation.observe_migration_enabled_completion_under_state_lock(
            **bundle,
            observe_final_receipt=self.observer(
                "final_receipt",
                final_receipt_value,
                call_log,
            ),
            observe_config=self.observer("config", config_value, call_log),
            observe_control=self.observer("control", control_value, call_log),
            observe_intent=self.observer("intent", intent_value, call_log),
        )

    @staticmethod
    def present(
        record: dict[str, Any],
        record_bytes: bytes,
    ) -> tuple[str, dict[str, Any], bytes]:
        return "present", deepcopy(record), record_bytes

    def test_legal_prefixes_preserve_exact_payloads_and_fixed_order(self) -> None:
        bundle = self.bundle()
        plan = bundle["completion_plan"]
        final_receipt = bundle["final_receipt"]
        transitions = (
            plan.config_transition,
            plan.control_transition,
            plan.intent_transition,
        )
        cases = (
            ("receipt_bound", ("expected", "expected", "expected")),
            ("config_enabled", ("successor", "expected", "expected")),
            ("control_enabled", ("successor", "successor", "expected")),
            ("enabled", ("successor", "successor", "successor")),
        )

        for expected_prefix, mutable_states in cases:
            with self.subTest(prefix=expected_prefix):
                calls: list[str] = []
                values = []
                for transition, state in zip(
                    transitions,
                    mutable_states,
                    strict=True,
                ):
                    if state == "expected":
                        values.append(
                            self.present(
                                transition.predecessor_record,
                                transition.predecessor_record_bytes,
                            )
                        )
                    else:
                        values.append(
                            self.present(
                                transition.successor_record,
                                transition.successor_record_bytes,
                            )
                        )

                result = self.run_observation(
                    bundle,
                    final_receipt_value=self.present(
                        final_receipt.final_receipt_record,
                        final_receipt.final_receipt_record_bytes,
                    ),
                    config_value=values[0],
                    control_value=values[1],
                    intent_value=values[2],
                    calls=calls,
                )

                self.assertEqual(expected_prefix, result.prefix_state)
                self.assertEqual(
                    ["final_receipt", "config", "control", "intent"],
                    calls,
                )
                self.assertEqual(
                    ("final_receipt", "config", "control", "intent"),
                    result.observation_order,
                )
                self.assertEqual("exact", result.final_receipt.classification)
                self.assertEqual(mutable_states[0], result.config.classification)
                self.assertEqual(mutable_states[1], result.control.classification)
                self.assertEqual(mutable_states[2], result.intent.classification)
                self.assertEqual(
                    final_receipt.final_receipt_record_bytes,
                    result.final_receipt.record_bytes,
                )

    def test_third_precedes_unknown_and_other_states_fail_closed(self) -> None:
        bundle = self.bundle()
        plan = bundle["completion_plan"]
        final_receipt = bundle["final_receipt"]
        exact_receipt = self.present(
            final_receipt.final_receipt_record,
            final_receipt.final_receipt_record_bytes,
        )
        config_expected = self.present(
            plan.config_transition.predecessor_record,
            plan.config_transition.predecessor_record_bytes,
        )
        control_expected = self.present(
            plan.control_transition.predecessor_record,
            plan.control_transition.predecessor_record_bytes,
        )
        intent_expected = self.present(
            plan.intent_transition.predecessor_record,
            plan.intent_transition.predecessor_record_bytes,
        )

        unknown = self.run_observation(
            bundle,
            final_receipt_value=("unknown", None, None),
            config_value=config_expected,
            control_value=control_expected,
            intent_value=intent_expected,
        )
        self.assertEqual("unknown", unknown.prefix_state)

        out_of_order = self.run_observation(
            bundle,
            final_receipt_value=exact_receipt,
            config_value=config_expected,
            control_value=self.present(
                plan.control_transition.successor_record,
                plan.control_transition.successor_record_bytes,
            ),
            intent_value=("unknown", None, None),
        )
        self.assertEqual("third", out_of_order.prefix_state)

        missing_receipt = self.run_observation(
            bundle,
            final_receipt_value=("verified_absent", None, None),
            config_value=config_expected,
            control_value=control_expected,
            intent_value=intent_expected,
        )
        self.assertEqual("third", missing_receipt.prefix_state)
        self.assertEqual("third", missing_receipt.final_receipt.classification)

        other_receipt = deepcopy(final_receipt.final_receipt_record)
        other_receipt["published_at"] = "2026-10-03T09:00:09Z"
        mismatched_receipt = self.run_observation(
            bundle,
            final_receipt_value=self.present(
                other_receipt,
                canonical_json_bytes(other_receipt),
            ),
            config_value=config_expected,
            control_value=control_expected,
            intent_value=intent_expected,
        )
        self.assertEqual("third", mismatched_receipt.prefix_state)

        needs_review = deepcopy(plan.config_transition.predecessor_record)
        needs_review["config_state"] = "needs_review"
        reviewed = self.run_observation(
            bundle,
            final_receipt_value=exact_receipt,
            config_value=self.present(
                needs_review,
                canonical_json_bytes(needs_review),
            ),
            control_value=control_expected,
            intent_value=intent_expected,
        )
        self.assertEqual("third", reviewed.prefix_state)

    def test_observer_payload_contract_is_strict(self) -> None:
        bundle = self.bundle()
        plan = bundle["completion_plan"]
        final_receipt = bundle["final_receipt"]
        valid_config = self.present(
            plan.config_transition.predecessor_record,
            plan.config_transition.predecessor_record_bytes,
        )
        valid_control = self.present(
            plan.control_transition.predecessor_record,
            plan.control_transition.predecessor_record_bytes,
        )
        valid_intent = self.present(
            plan.intent_transition.predecessor_record,
            plan.intent_transition.predecessor_record_bytes,
        )
        invalid_receipts = (
            (
                "present",
                deepcopy(final_receipt.final_receipt_record),
                b"{}",
            ),
            (
                "verified_absent",
                deepcopy(final_receipt.final_receipt_record),
                None,
            ),
            ("unknown", None, b"{}"),
            ("invalid", None, None),
            ("present", None, None),
        )

        for invalid in invalid_receipts:
            with self.subTest(invalid=invalid[0]):
                with self.assertRaises(ContinuationCanonicalJsonError):
                    self.run_observation(
                        bundle,
                        final_receipt_value=invalid,
                        config_value=valid_config,
                        control_value=valid_control,
                        intent_value=valid_intent,
                    )

        calls: list[str] = []
        with self.assertRaises(ContinuationCanonicalJsonError):
            self.run_observation(
                bundle,
                final_receipt_value=self.present(
                    final_receipt.final_receipt_record,
                    final_receipt.final_receipt_record_bytes,
                ),
                config_value=(
                    "present",
                    deepcopy(plan.config_transition.predecessor_record),
                    b"{}",
                ),
                control_value=valid_control,
                intent_value=valid_intent,
                calls=calls,
            )
        self.assertEqual(["final_receipt", "config"], calls)

    def test_plan_and_chain_are_revalidated_before_first_observer(self) -> None:
        for mutation in ("nested_record", "authority"):
            with self.subTest(mutation=mutation):
                bundle = self.bundle()
                bad_plan = deepcopy(bundle["completion_plan"])
                if mutation == "nested_record":
                    bad_plan.config_transition.successor_record["revision"] = 3
                else:
                    object.__setattr__(bad_plan, "write_authority_granted", True)
                bundle["completion_plan"] = bad_plan
                calls: list[str] = []

                def must_not_run() -> tuple[str, None, None]:
                    calls.append("called")
                    return "unknown", None, None

                with self.assertRaises(ContinuationCanonicalJsonError):
                    observation.observe_migration_enabled_completion_under_state_lock(
                        **bundle,
                        observe_final_receipt=must_not_run,
                        observe_config=must_not_run,
                        observe_control=must_not_run,
                        observe_intent=must_not_run,
                    )
                self.assertEqual([], calls)

    def test_result_is_frozen_nonmutating_and_zero_authority(self) -> None:
        bundle = self.bundle()
        before = deepcopy(bundle)
        plan = bundle["completion_plan"]
        final_receipt = bundle["final_receipt"]
        result = self.run_observation(
            bundle,
            final_receipt_value=self.present(
                final_receipt.final_receipt_record,
                final_receipt.final_receipt_record_bytes,
            ),
            config_value=self.present(
                plan.config_transition.successor_record,
                plan.config_transition.successor_record_bytes,
            ),
            control_value=self.present(
                plan.control_transition.successor_record,
                plan.control_transition.successor_record_bytes,
            ),
            intent_value=self.present(
                plan.intent_transition.successor_record,
                plan.intent_transition.successor_record_bytes,
            ),
        )

        self.assertEqual(before, bundle)
        self.assertEqual("enabled", result.prefix_state)
        for field_name in (
            "state_lock_proven",
            "production_locator_authority_proven",
            "intent_revision_sequence_proven",
            "legacy_evidence_completeness_proven",
            "final_receipt_publication_proven",
            "protocol_completeness_proven",
            "durable_current_bytes_proven",
            "config_cas_authority_granted",
            "control_cas_authority_granted",
            "intent_cas_authority_granted",
            "migration_enable_authority_granted",
            "already_enabled_proven",
            "write_authority_granted",
        ):
            self.assertFalse(getattr(result, field_name), field_name)
        self.assertEqual(0, result.business_write_count)
        with self.assertRaises(FrozenInstanceError):
            result.prefix_state = "third"  # type: ignore[misc]
        with self.assertRaises(FrozenInstanceError):
            result.config.classification = "third"  # type: ignore[misc]

    def test_module_is_pure_dependency_bounded_and_packaged(self) -> None:
        module_path = (
            ROOT
            / "ai_context_framework"
            / "continuation_migration_completion_observation.py"
        )
        source = module_path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        imported_modules: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                imported_modules.add(node.module)
            elif isinstance(node, ast.Import):
                imported_modules.update(alias.name for alias in node.names)

        forbidden = {
            "os",
            "pathlib",
            "ai_context_framework.continuation_transaction",
            "ai_context_framework.continuation_transaction_storage",
            "ai_context_framework.commands.continuation",
        }
        self.assertTrue(forbidden.isdisjoint(imported_modules))
        self.assertLessEqual(len(source.splitlines()), 2000)

        parameters = signature(
            observation.observe_migration_enabled_completion_under_state_lock
        ).parameters
        for forbidden_fragment in (
            "runtime_root",
            "path",
            "locator",
            "resolver",
            "publisher",
            "writer",
            "cas",
            "lock_token",
        ):
            self.assertFalse(
                any(forbidden_fragment in name for name in parameters),
                forbidden_fragment,
            )

        sources_path = ROOT / "ai_context_framework.egg-info" / "SOURCES.txt"
        sources_bytes = sources_path.read_bytes()
        sources = sources_bytes.decode("utf-8").splitlines()
        self.assertIn(
            "ai_context_framework/continuation_migration_completion_observation.py",
            sources,
        )
        self.assertIn(
            "tests/test_continuation_migration_completion_observation.py",
            sources,
        )
        self.assertFalse(sources_bytes.endswith(b"\n"))


if __name__ == "__main__":
    unittest.main()
