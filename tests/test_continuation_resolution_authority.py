from __future__ import annotations

import ast
import copy
import hashlib
import json
import unittest
from pathlib import Path

from ai_context_framework import continuation_resolution_authority as authority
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


class ResolutionAuthorityContractTests(unittest.TestCase):
    @staticmethod
    def vectors() -> dict[str, object]:
        return json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))

    @classmethod
    def golden_authority(cls) -> dict[str, object]:
        return copy.deepcopy(cls.vectors()["authority_digest"]["record"])

    @classmethod
    def golden_intent(cls) -> dict[str, object]:
        return copy.deepcopy(cls.vectors()["resolution_intent_digest"]["record"])

    @staticmethod
    def evidence_record() -> dict[str, object]:
        record: dict[str, object] = {
            "schema_version": "acf.continuation.authority-evidence.v1",
            "evidence_id": "evidence-1",
            "trust_root_id": "root-1",
            "trust_policy_id": "policy-1",
            "issuer": "issuer-1",
            "verification_key_id": "key-1",
            "verification_method": "signed_authority_record",
            "policy_digest": "1" * 64,
            "authority_epoch": 4,
            "revocation_epoch": 3,
            "status": "active",
            "valid_from": "2026-10-03T09:00:00Z",
            "expires_at": None,
            "evidence_digest": "0" * 64,
        }
        record["evidence_digest"] = authority.authority_evidence_digest(record)
        return record

    def test_frozen_signature_payload_and_authority_digest(self) -> None:
        vectors = self.vectors()
        record = self.golden_authority()
        payload = authority.resolution_signature_payload_bytes(record)
        self.assertEqual(bytes.fromhex(vectors["signature_payload"]["wire_hex"]), payload)
        self.assertEqual(
            "6b11a72b2dc5cff0cb86c7efc378ba8f01d3ca0a498ac260b85b8af65b6ba2da",
            hashlib.sha256(payload).hexdigest(),
        )
        self.assertEqual(
            "025cbcdc7d4b2d7bcf1a2cdecb2664924b8782668a772a2ed160e234b65ccff4",
            authority.authority_digest(record),
        )
        self.assertEqual(record, authority.validate_resolution_authority(record))

    def test_authority_evidence_digest_and_validation(self) -> None:
        record = self.evidence_record()
        self.assertEqual(record, authority.validate_authority_evidence(record))
        before = authority.authority_evidence_digest(record)
        changed = copy.deepcopy(record)
        changed["status"] = "revoked"
        self.assertNotEqual(before, authority.authority_evidence_digest(changed))

        corrupt = copy.deepcopy(record)
        corrupt["evidence_digest"] = "f" * 64
        with self.assertRaises(ContinuationCanonicalJsonError):
            authority.validate_authority_evidence(corrupt)

    def test_signature_payload_excludes_signature_and_authority_digest(self) -> None:
        record = self.golden_authority()
        expected = authority.resolution_signature_payload_bytes(record)
        changed = copy.deepcopy(record)
        changed["signature_b64"] = "B" * 86 + "=="
        changed["authority_digest"] = "f" * 64
        self.assertEqual(expected, authority.resolution_signature_payload_bytes(changed))

        changed["resolution_intent_digest"] = "e" * 64
        self.assertNotEqual(expected, authority.resolution_signature_payload_bytes(changed))

    def test_signed_and_non_signed_method_shapes(self) -> None:
        signed = self.golden_authority()
        for field, value in (
            ("verification_key_id", None),
            ("signature_algorithm", None),
            ("signature_b64", None),
            ("signature_b64", "not-base64"),
        ):
            with self.subTest(field=field, value=value):
                invalid = copy.deepcopy(signed)
                invalid[field] = value
                invalid["authority_digest"] = authority.authority_digest(invalid)
                with self.assertRaises(ContinuationCanonicalJsonError):
                    authority.validate_resolution_authority(invalid)

        configured = copy.deepcopy(signed)
        configured.update(
            {
                "verification_method": "configured_policy",
                "verification_key_id": None,
                "signature_b64": None,
                "signature_algorithm": None,
            }
        )
        configured["authority_digest"] = authority.authority_digest(configured)
        self.assertEqual(
            configured,
            authority.validate_resolution_authority(configured),
        )

        configured["signature_b64"] = signed["signature_b64"]
        configured["authority_digest"] = authority.authority_digest(configured)
        with self.assertRaises(ContinuationCanonicalJsonError):
            authority.validate_resolution_authority(configured)

    def test_authority_exact_fields_and_self_digest_fail_closed(self) -> None:
        extra = self.golden_authority()
        extra["resolution_plan_digest"] = "a" * 64
        with self.assertRaises(ContinuationCanonicalJsonError):
            authority.validate_resolution_authority(extra)

        corrupt = self.golden_authority()
        corrupt["authority_digest"] = "f" * 64
        with self.assertRaises(ContinuationCanonicalJsonError):
            authority.validate_resolution_authority(corrupt)

    def test_authority_structural_fields_are_strict(self) -> None:
        cases = (
            ("authority_id", "bad identity with spaces"),
            ("authorization_evidence_locator", "../escape.json"),
            ("guard_revision", 0),
            ("generation", True),
            ("issued_at", "not-a-time"),
            ("permitted_resolution_mode", "invented_mode"),
        )
        for field, value in cases:
            with self.subTest(field=field):
                record = self.golden_authority()
                record[field] = value
                record["authority_digest"] = authority.authority_digest(record)
                with self.assertRaises(ContinuationCanonicalJsonError):
                    authority.validate_resolution_authority(record)

    def test_evidence_exact_fields_and_structural_values_are_strict(self) -> None:
        extra = self.evidence_record()
        extra["signature_b64"] = None
        with self.assertRaises(ContinuationCanonicalJsonError):
            authority.validate_authority_evidence(extra)

        for field, value in (
            ("verification_key_id", None),
            ("verification_method", "unknown"),
            ("status", "unknown"),
            ("authority_epoch", -1),
            ("valid_from", "not-a-time"),
        ):
            with self.subTest(field=field):
                record = self.evidence_record()
                record[field] = value
                record["evidence_digest"] = authority.authority_evidence_digest(record)
                with self.assertRaises(ContinuationCanonicalJsonError):
                    authority.validate_authority_evidence(record)

    def test_intent_binding_validates_all_frozen_copied_fields(self) -> None:
        authority_record = self.golden_authority()
        intent = self.golden_intent()
        authority_before = copy.deepcopy(authority_record)
        intent_before = copy.deepcopy(intent)
        self.assertEqual(
            authority_record,
            authority.validate_resolution_authority_intent_binding(
                authority_record,
                intent,
            ),
        )
        self.assertEqual(authority_before, authority_record)
        self.assertEqual(intent_before, intent)

        mismatches = (
            ("operation_id", "operation_id", "other-operation"),
            ("resolution_id", "resolution_id", "other-resolution"),
            ("original_plan_digest", "original_plan_digest", "2" * 64),
            ("resolution_manifest_digest", "resolution_manifest_digest", "3" * 64),
            ("resolution_intent_digest", "resolution_intent_digest", "4" * 64),
            (
                "permitted_resolution_mode",
                "mode",
                "apply_explicit_resolution_after",
            ),
        )
        for authority_field, _intent_field, value in mismatches:
            with self.subTest(field=authority_field):
                changed = self.golden_authority()
                changed[authority_field] = value
                changed["authority_digest"] = authority.authority_digest(changed)
                with self.assertRaises(ContinuationCanonicalJsonError):
                    authority.validate_resolution_authority_intent_binding(
                        changed,
                        self.golden_intent(),
                    )

    def test_structural_validation_does_not_claim_authenticity(self) -> None:
        record = self.golden_authority()
        record["signature_b64"] = "A" * 86 + "=="
        record["authority_digest"] = authority.authority_digest(record)
        self.assertEqual(record, authority.validate_resolution_authority(record))
        self.assertFalse(
            hasattr(authority, "verify_resolution_authority_authenticity")
        )

    def test_module_remains_dependency_light_and_io_free(self) -> None:
        path = (
            ROOT
            / "ai_context_framework"
            / "continuation_resolution_authority.py"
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
