from __future__ import annotations

import ast
import copy
import json
import unittest
from pathlib import Path

from ai_context_framework import continuation_resolution_authority as authority_contract
from ai_context_framework import continuation_resolution_intent as intent_contract
from ai_context_framework import continuation_resolution_package as package_contract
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


class ResolutionPackageContractTests(unittest.TestCase):
    @staticmethod
    def golden(name: str) -> dict[str, object]:
        vectors = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))
        return copy.deepcopy(vectors[name]["record"])

    @classmethod
    def package_context(cls) -> dict[str, object]:
        package = cls.golden("resolution_package_digest")
        return {
            "task_instance_id": package["task_instance_id"],
            "operation_id": package["operation_id"],
            "lease_id": package["lease_id"],
            "generation": package["generation"],
            "transaction_epoch": package["transaction_epoch"],
            "prepared_workspace_fingerprint": package[
                "prepared_workspace_fingerprint"
            ],
            "effect_snapshot_digest": package["effect_snapshot_digest"],
            "reservation_id": package["reservation_id"],
        }

    def validate_bindings(
        self,
        package: dict[str, object],
        *,
        context: dict[str, object] | None = None,
        intent: dict[str, object] | None = None,
        authority: dict[str, object] | None = None,
        plan: dict[str, object] | None = None,
    ) -> dict[str, object]:
        return package_contract.validate_resolution_package_bindings(
            package,
            intent or self.golden("resolution_intent_digest"),
            authority or self.golden("authority_digest"),
            plan or self.golden("resolution_plan_digest"),
            **(context or self.package_context()),
        )

    def test_frozen_golden_package_digest_and_validator(self) -> None:
        package = self.golden("resolution_package_digest")
        self.assertEqual(
            "8f2605f3ba6f6f722e53d1136beba7f003484d8fb6ec32a9047571de5c5d7f9d",
            package_contract.resolution_package_digest(package),
        )
        self.assertEqual(package, package_contract.validate_resolution_package(package))
        self.assertEqual(package, self.validate_bindings(package))

    def test_builder_matches_frozen_golden_and_does_not_mutate_inputs(self) -> None:
        intent = self.golden("resolution_intent_digest")
        authority = self.golden("authority_digest")
        plan = self.golden("resolution_plan_digest")
        expected = self.golden("resolution_package_digest")
        before = copy.deepcopy((intent, authority, plan))

        actual = package_contract.build_resolution_package(
            intent=intent,
            authority=authority,
            plan=plan,
            published_at=str(expected["published_at"]),
            **self.package_context(),
        )

        self.assertEqual(expected, actual)
        self.assertEqual(before, (intent, authority, plan))

    def test_published_at_is_metadata_not_package_identity(self) -> None:
        package = self.golden("resolution_package_digest")
        changed = copy.deepcopy(package)
        changed["published_at"] = "2026-10-03T09:00:01Z"

        self.assertEqual(
            package["package_digest"],
            package_contract.resolution_package_digest(changed),
        )
        self.assertEqual(changed, package_contract.validate_resolution_package(changed))

    def test_validator_rejects_field_schema_and_self_digest_drift(self) -> None:
        extra = self.golden("resolution_package_digest")
        extra["original_plan_digest"] = "a" * 64
        with self.assertRaises(ContinuationCanonicalJsonError):
            package_contract.validate_resolution_package(extra)

        missing = self.golden("resolution_package_digest")
        del missing["reservation_id"]
        with self.assertRaises(ContinuationCanonicalJsonError):
            package_contract.validate_resolution_package(missing)

        wrong_schema = self.golden("resolution_package_digest")
        wrong_schema["schema_version"] = "acf.continuation.resolution-package.v2"
        with self.assertRaises(ContinuationCanonicalJsonError):
            package_contract.validate_resolution_package(wrong_schema)

        corrupt = self.golden("resolution_package_digest")
        corrupt["package_digest"] = "f" * 64
        with self.assertRaises(ContinuationCanonicalJsonError):
            package_contract.validate_resolution_package(corrupt)

    def test_validator_rejects_identity_integer_digest_and_time_errors(self) -> None:
        cases = (
            ("task_instance_id", "bad identity with spaces"),
            ("generation", -1),
            ("effect_snapshot_digest", "not-a-digest"),
            ("published_at", "not-a-time"),
        )
        for field, value in cases:
            with self.subTest(field=field):
                record = self.golden("resolution_package_digest")
                record[field] = value
                with self.assertRaises(ContinuationCanonicalJsonError):
                    package_contract.validate_resolution_package(record)

    def test_binding_rejects_each_runtime_context_drift(self) -> None:
        package = self.golden("resolution_package_digest")
        variants = {
            "task_instance_id": "task-other",
            "operation_id": "operation-other",
            "lease_id": "lease-other",
            "generation": 8,
            "transaction_epoch": "tx-other",
            "prepared_workspace_fingerprint": "b" * 64,
            "effect_snapshot_digest": "b" * 64,
            "reservation_id": "reservation-other",
        }
        for field, value in variants.items():
            with self.subTest(field=field):
                context = self.package_context()
                context[field] = value
                with self.assertRaises(ContinuationCanonicalJsonError):
                    self.validate_bindings(package, context=context)

    def test_binding_rejects_each_chain_digest_or_identity_substitution(self) -> None:
        fields = (
            "resolution_id",
            "resolution_intent_digest",
            "resolution_manifest_digest",
            "authority_digest",
            "resolution_plan_digest",
        )
        for field in fields:
            with self.subTest(field=field):
                package = self.golden("resolution_package_digest")
                package[field] = (
                    "resolution-other" if field == "resolution_id" else "f" * 64
                )
                package["package_digest"] = package_contract.resolution_package_digest(
                    package
                )
                self.assertEqual(
                    package,
                    package_contract.validate_resolution_package(package),
                )
                with self.assertRaises(ContinuationCanonicalJsonError):
                    self.validate_bindings(package)

    def test_builder_rejects_structural_chain_or_context_drift(self) -> None:
        intent = self.golden("resolution_intent_digest")
        authority = self.golden("authority_digest")
        plan = self.golden("resolution_plan_digest")

        authority["workspace_fingerprint"] = "b" * 64
        authority["authority_digest"] = authority_contract.authority_digest(authority)
        plan["authority_digest"] = authority["authority_digest"]
        plan["resolution_plan_digest"] = plan_contract.resolution_plan_digest(plan)

        with self.assertRaises(ContinuationCanonicalJsonError):
            package_contract.build_resolution_package(
                intent=intent,
                authority=authority,
                plan=plan,
                published_at="2026-10-03T09:00:00Z",
                **self.package_context(),
            )

        altered_intent = intent_contract.build_resolution_intent(
            operation_id=str(intent["operation_id"]),
            resolution_id="resolution-other",
            original_plan_digest=str(intent["original_plan_digest"]),
            mode=str(intent["mode"]),
            targets=copy.deepcopy(intent["targets"]),
            published_at=str(intent["published_at"]),
        )
        with self.assertRaises(ContinuationCanonicalJsonError):
            package_contract.build_resolution_package(
                intent=altered_intent,
                authority=self.golden("authority_digest"),
                plan=self.golden("resolution_plan_digest"),
                published_at="2026-10-03T09:00:00Z",
                **self.package_context(),
            )

    def test_structural_package_does_not_claim_activation_or_authenticity(self) -> None:
        package = package_contract.validate_resolution_package(
            self.golden("resolution_package_digest")
        )
        self.assertIn("package_digest", package)
        self.assertFalse(hasattr(package_contract, "authenticate_resolution_authority"))
        self.assertFalse(hasattr(package_contract, "publish_resolution_package"))
        self.assertFalse(hasattr(package_contract, "activate_resolution_package"))

    def test_module_remains_dependency_light_and_io_free(self) -> None:
        path = ROOT / "ai_context_framework" / "continuation_resolution_package.py"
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
