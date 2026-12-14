from __future__ import annotations

import ast
import copy
import json
import unittest
from pathlib import Path

from ai_context_framework import continuation_resolution_intent as resolution_intent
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


class ResolutionIntentContractTests(unittest.TestCase):
    @staticmethod
    def golden_record() -> dict[str, object]:
        vectors = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))
        return copy.deepcopy(vectors["resolution_intent_digest"]["record"])

    def test_frozen_golden_manifest_and_intent_digests(self) -> None:
        record = self.golden_record()
        self.assertEqual(
            "246d2919eafa9b6ee5dc11ce15772d454410e1e38e6dde99cbc717e765d40410",
            resolution_intent.resolution_manifest_digest(record),
        )
        self.assertEqual(
            "fb8bb5f74818f50fb3cef02b758d31dc068395b6fc2b382d5a31d0f375b5c2bc",
            resolution_intent.resolution_intent_digest(record),
        )
        self.assertEqual(record, resolution_intent.validate_resolution_intent(record))

    def test_builder_is_schema_complete_and_does_not_mutate_targets(self) -> None:
        expected = self.golden_record()
        targets = copy.deepcopy(expected["targets"])
        before = copy.deepcopy(targets)
        actual = resolution_intent.build_resolution_intent(
            operation_id=str(expected["operation_id"]),
            resolution_id=str(expected["resolution_id"]),
            original_plan_digest=str(expected["original_plan_digest"]),
            mode=str(expected["mode"]),
            targets=targets,
            published_at=str(expected["published_at"]),
        )
        self.assertEqual(expected, actual)
        self.assertEqual(before, targets)
        self.assertIsNot(actual["targets"], targets)

    def test_validator_rejects_top_level_fields_and_digest_drift(self) -> None:
        extra = self.golden_record()
        extra["authority_digest"] = "a" * 64
        with self.assertRaises(ContinuationCanonicalJsonError):
            resolution_intent.validate_resolution_intent(extra)

        for field in ("resolution_manifest_digest", "resolution_intent_digest"):
            with self.subTest(field=field):
                corrupt = self.golden_record()
                corrupt[field] = "f" * 64
                with self.assertRaises(ContinuationCanonicalJsonError):
                    resolution_intent.validate_resolution_intent(corrupt)

    def test_exact_six_target_layout_is_required(self) -> None:
        invalid = self.golden_record()
        invalid["targets"] = invalid["targets"][:-1]
        with self.assertRaises(ContinuationCanonicalJsonError):
            resolution_intent.validate_resolution_intent(invalid)

        swapped = self.golden_record()
        swapped["targets"][0], swapped["targets"][1] = (
            swapped["targets"][1],
            swapped["targets"][0],
        )
        with self.assertRaises(ContinuationCanonicalJsonError):
            resolution_intent.validate_resolution_intent(swapped)

        wrong_target = self.golden_record()
        wrong_target["targets"][0]["logical_target"] = "control.json"
        with self.assertRaises(ContinuationCanonicalJsonError):
            resolution_intent.validate_resolution_intent(wrong_target)

    def test_original_and_current_state_evidence_must_be_consistent(self) -> None:
        cases = []

        original_before = self.golden_record()
        original_before["targets"][0]["original_before_state"] = "absent"
        cases.append(original_before)

        original_after = self.golden_record()
        original_after["targets"][0]["original_after_blob_locator"] = None
        original_after["targets"][0]["original_after_digest"] = "c" * 64
        cases.append(original_after)

        current = self.golden_record()
        current["targets"][0]["resolution_current_blob_locator"] = None
        cases.append(current)

        for index, record in enumerate(cases):
            with self.subTest(case=index):
                with self.assertRaises(ContinuationCanonicalJsonError):
                    resolution_intent.validate_resolution_intent(record)

    def test_disposition_controls_resolution_after_evidence(self) -> None:
        preserve = self.golden_record()
        preserve["targets"][1].update(
            {
                "resolution_state": "present",
                "resolution_digest": "d" * 64,
                "resolution_blob_locator": "transactions/op/blobs/resolution-1",
            }
        )
        with self.assertRaises(ContinuationCanonicalJsonError):
            resolution_intent.validate_resolution_intent(preserve)

        restore = self.golden_record()
        restore["targets"][0].update(
            {
                "disposition": "restore_before",
                "resolution_state": "present",
                "resolution_digest": "e" * 64,
                "resolution_blob_locator": restore["targets"][0][
                    "original_before_blob_locator"
                ],
            }
        )
        with self.assertRaises(ContinuationCanonicalJsonError):
            resolution_intent.validate_resolution_intent(restore)

        explicit = self.golden_record()
        explicit["targets"][0]["resolution_blob_locator"] = None
        with self.assertRaises(ContinuationCanonicalJsonError):
            resolution_intent.validate_resolution_intent(explicit)

    def test_restore_original_before_requires_exact_restore_for_all_targets(self) -> None:
        source = self.golden_record()
        targets = copy.deepcopy(source["targets"])
        for target in targets:
            target.update(
                {
                    "disposition": "restore_before",
                    "resolution_state": target["original_before_state"],
                    "resolution_digest": target["original_before_digest"],
                    "resolution_blob_locator": target[
                        "original_before_blob_locator"
                    ],
                }
            )
        record = resolution_intent.build_resolution_intent(
            operation_id=str(source["operation_id"]),
            resolution_id="resolution-restore",
            original_plan_digest=str(source["original_plan_digest"]),
            mode="restore_original_before",
            targets=targets,
            published_at=str(source["published_at"]),
        )
        self.assertTrue(
            all(target["disposition"] == "restore_before" for target in record["targets"])
        )

        targets[0]["disposition"] = "preserve_current"
        targets[0]["resolution_state"] = "preserve"
        targets[0]["resolution_digest"] = None
        targets[0]["resolution_blob_locator"] = None
        with self.assertRaises(ContinuationCanonicalJsonError):
            resolution_intent.build_resolution_intent(
                operation_id=str(source["operation_id"]),
                resolution_id="resolution-invalid-restore",
                original_plan_digest=str(source["original_plan_digest"]),
                mode="restore_original_before",
                targets=targets,
                published_at=str(source["published_at"]),
            )

    def test_non_restore_modes_allow_mixed_dispositions(self) -> None:
        source = self.golden_record()
        for mode in (
            "preserve_current_workspace_and_release_to_reconciling",
            "apply_explicit_resolution_after",
        ):
            with self.subTest(mode=mode):
                record = resolution_intent.build_resolution_intent(
                    operation_id=str(source["operation_id"]),
                    resolution_id=f"resolution-{mode[:8]}",
                    original_plan_digest=str(source["original_plan_digest"]),
                    mode=mode,
                    targets=copy.deepcopy(source["targets"]),
                    published_at=str(source["published_at"]),
                )
                self.assertGreater(
                    len({target["disposition"] for target in record["targets"]}),
                    1,
                )

    def test_invalid_identity_time_and_target_shape_fail_closed(self) -> None:
        source = self.golden_record()
        for field, value in (
            ("operation_id", "bad identity with spaces"),
            ("resolution_id", ""),
            ("published_at", "not-a-time"),
        ):
            with self.subTest(field=field):
                record = copy.deepcopy(source)
                record[field] = value
                with self.assertRaises(ContinuationCanonicalJsonError):
                    resolution_intent.validate_resolution_intent(record)

        target_extra = self.golden_record()
        target_extra["targets"][0]["authority_digest"] = "a" * 64
        with self.assertRaises(ContinuationCanonicalJsonError):
            resolution_intent.validate_resolution_intent(target_extra)

    def test_module_remains_dependency_light_and_io_free(self) -> None:
        path = (
            ROOT
            / "ai_context_framework"
            / "continuation_resolution_intent.py"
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
