from __future__ import annotations

import ast
import copy
import json
import unittest
from pathlib import Path

from ai_context_framework import continuation_resolution_authority as authority_contract
from ai_context_framework import continuation_resolution_intent as intent_contract
from ai_context_framework import continuation_resolution_plan as plan_contract
from ai_context_framework.continuation_transaction_contracts import (
    ContinuationCanonicalJsonError,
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


class ResolutionPlanContractTests(unittest.TestCase):
    @staticmethod
    def golden(name: str) -> dict[str, object]:
        vectors = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))
        return copy.deepcopy(vectors[name]["record"])

    def test_frozen_golden_plan_digest_and_validator(self) -> None:
        plan = self.golden("resolution_plan_digest")
        self.assertEqual(
            "13805a5a0af38c0d87f33df4644fb63b090b67fb34c2b8f68b72445157942b6b",
            plan_contract.resolution_plan_digest(plan),
        )
        self.assertEqual(plan, plan_contract.validate_resolution_plan(plan))

    def test_builder_matches_frozen_golden_and_does_not_mutate_inputs(self) -> None:
        intent = self.golden("resolution_intent_digest")
        authority = self.golden("authority_digest")
        expected = self.golden("resolution_plan_digest")
        before_intent = copy.deepcopy(intent)
        before_authority = copy.deepcopy(authority)

        actual = plan_contract.build_resolution_plan(
            intent=intent,
            authority=authority,
            published_at=str(expected["published_at"]),
        )

        self.assertEqual(expected, actual)
        self.assertEqual(before_intent, intent)
        self.assertEqual(before_authority, authority)
        self.assertIsNot(actual["targets"], intent["targets"])

    def test_plan_published_at_is_metadata_not_digest_or_authority(self) -> None:
        plan = self.golden("resolution_plan_digest")
        changed = copy.deepcopy(plan)
        changed["published_at"] = "2026-10-03T09:00:01Z"

        self.assertEqual(
            plan["resolution_plan_digest"],
            plan_contract.resolution_plan_digest(changed),
        )
        self.assertEqual(changed, plan_contract.validate_resolution_plan(changed))

    def test_validator_rejects_exact_field_schema_and_digest_drift(self) -> None:
        extra = self.golden("resolution_plan_digest")
        extra["task_instance_id"] = "task-1"
        with self.assertRaises(ContinuationCanonicalJsonError):
            plan_contract.validate_resolution_plan(extra)

        missing = self.golden("resolution_plan_digest")
        del missing["authority_digest"]
        with self.assertRaises(ContinuationCanonicalJsonError):
            plan_contract.validate_resolution_plan(missing)

        wrong_schema = self.golden("resolution_plan_digest")
        wrong_schema["schema_version"] = "acf.continuation.resolution-plan.v2"
        with self.assertRaises(ContinuationCanonicalJsonError):
            plan_contract.validate_resolution_plan(wrong_schema)

        corrupt = self.golden("resolution_plan_digest")
        corrupt["resolution_plan_digest"] = "f" * 64
        with self.assertRaises(ContinuationCanonicalJsonError):
            plan_contract.validate_resolution_plan(corrupt)

    def test_plan_reuses_all_intent_target_semantics(self) -> None:
        invalid = self.golden("resolution_plan_digest")
        invalid["targets"][0]["resolution_current_blob_locator"] = None
        invalid["resolution_plan_digest"] = plan_contract.resolution_plan_digest(
            invalid
        )
        with self.assertRaises(ContinuationCanonicalJsonError):
            plan_contract.validate_resolution_plan(invalid)

        swapped = self.golden("resolution_plan_digest")
        swapped["targets"][0], swapped["targets"][1] = (
            swapped["targets"][1],
            swapped["targets"][0],
        )
        swapped["resolution_plan_digest"] = plan_contract.resolution_plan_digest(
            swapped
        )
        with self.assertRaises(ContinuationCanonicalJsonError):
            plan_contract.validate_resolution_plan(swapped)

    def test_binding_rejects_plan_authority_digest_substitution(self) -> None:
        plan = self.golden("resolution_plan_digest")
        plan["authority_digest"] = "f" * 64
        plan["resolution_plan_digest"] = plan_contract.resolution_plan_digest(plan)

        with self.assertRaises(ContinuationCanonicalJsonError):
            plan_contract.validate_resolution_plan_bindings(
                plan,
                self.golden("resolution_intent_digest"),
                self.golden("authority_digest"),
            )

    def test_binding_rejects_a_different_valid_intent_authority_pair(self) -> None:
        source_intent = self.golden("resolution_intent_digest")
        altered_intent = intent_contract.build_resolution_intent(
            operation_id=str(source_intent["operation_id"]),
            resolution_id="resolution-other",
            original_plan_digest=str(source_intent["original_plan_digest"]),
            mode=str(source_intent["mode"]),
            targets=copy.deepcopy(source_intent["targets"]),
            published_at=str(source_intent["published_at"]),
        )
        altered_authority = self.golden("authority_digest")
        altered_authority["resolution_id"] = altered_intent["resolution_id"]
        altered_authority["resolution_manifest_digest"] = altered_intent[
            "resolution_manifest_digest"
        ]
        altered_authority["resolution_intent_digest"] = altered_intent[
            "resolution_intent_digest"
        ]
        altered_authority["authority_digest"] = authority_contract.authority_digest(
            altered_authority
        )

        with self.assertRaises(ContinuationCanonicalJsonError):
            plan_contract.validate_resolution_plan_bindings(
                self.golden("resolution_plan_digest"),
                altered_intent,
                altered_authority,
            )

    def test_builder_rejects_authority_intent_binding_drift(self) -> None:
        authority = self.golden("authority_digest")
        authority["permitted_resolution_mode"] = "restore_original_before"
        authority["authority_digest"] = authority_contract.authority_digest(authority)

        with self.assertRaises(ContinuationCanonicalJsonError):
            plan_contract.build_resolution_plan(
                intent=self.golden("resolution_intent_digest"),
                authority=authority,
                published_at="2026-10-03T09:00:00Z",
            )

    def test_structural_plan_validation_does_not_claim_authenticity(self) -> None:
        plan = plan_contract.validate_resolution_plan(
            self.golden("resolution_plan_digest")
        )
        self.assertIn("authority_digest", plan)
        self.assertFalse(hasattr(plan_contract, "authenticate_resolution_authority"))
        self.assertFalse(hasattr(plan_contract, "activate_resolution_plan"))

    def test_module_remains_dependency_light_and_io_free(self) -> None:
        path = ROOT / "ai_context_framework" / "continuation_resolution_plan.py"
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
