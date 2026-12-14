from __future__ import annotations

import ast
import base64
import copy
import hashlib
import json
import unittest
from dataclasses import FrozenInstanceError
from pathlib import Path

from ai_context_framework import continuation_resolution_authority as authority_contract
from ai_context_framework import (
    continuation_resolution_reauthorization as reauthorization_contract,
)
from ai_context_framework.continuation_operation import (
    build_terminal_receipt,
    finalize_scope_id,
)
from ai_context_framework.continuation_transaction_contracts import (
    ContinuationCanonicalJsonError,
    canonical_json_bytes,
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
TIMESTAMP = "2026-10-04T00:00:00Z"
PUBLISHED_AT = "2026-10-04T00:00:01Z"


class ResolutionReauthorizationContractTests(unittest.TestCase):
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
    def active_guard(
        cls,
        original_package: dict[str, object],
        plan: dict[str, object],
        resolution_package: dict[str, object],
        *,
        state: str = "needs_review",
        commit_started: bool = True,
        consumed_reauthorization_digest: str | None = None,
    ) -> dict[str, object]:
        guard = build_initial_transaction_guard(
            original_package,
            updated_at=TIMESTAMP,
        )
        predecessor_digest = str(guard["guard_digest"])
        guard.update(
            {
                "guard_revision": 2,
                "state": state,
                "active_plan_kind": "resolution",
                "active_plan_digest": plan["resolution_plan_digest"],
                "active_package_digest": resolution_package["package_digest"],
                "resolution_id": resolution_package["resolution_id"],
                "commit_started": commit_started,
                "commit_started_at": TIMESTAMP if commit_started else None,
                "consumed_reauthorization_digest": (
                    consumed_reauthorization_digest
                ),
                "previous_guard_digest": predecessor_digest,
            }
        )
        guard["guard_digest"] = transaction_guard_digest(guard)
        return validate_transaction_guard(guard)

    @classmethod
    def fresh_authority(
        cls,
        original_authority: dict[str, object],
        plan: dict[str, object],
        guard: dict[str, object],
    ) -> dict[str, object]:
        authority = copy.deepcopy(original_authority)
        authority.update(
            {
                "authority_id": "fresh-authority-1",
                "active_plan_digest": plan["resolution_plan_digest"],
                "guard_revision": guard["guard_revision"],
                "issued_at": TIMESTAMP,
                "expires_at": None,
            }
        )
        authority["authority_digest"] = authority_contract.authority_digest(
            authority
        )
        return authority_contract.validate_resolution_authority(authority)

    @classmethod
    def reauthorization_record(
        cls,
        *,
        original_package: dict[str, object],
        intent: dict[str, object],
        original_authority: dict[str, object],
        plan: dict[str, object],
        resolution_package: dict[str, object],
        fresh_authority: dict[str, object],
        guard: dict[str, object],
    ) -> dict[str, object]:
        record: dict[str, object] = {
            "schema_version": (
                reauthorization_contract.RESOLUTION_REAUTHORIZATION_SCHEMA_VERSION
            ),
            "reauthorization_id": "reauth-1",
            "task_instance_id": original_package["task_instance_id"],
            "operation_id": original_package["operation_id"],
            "transaction_epoch": original_package["transaction_epoch"],
            "resolution_id": intent["resolution_id"],
            "original_authority_digest": original_authority["authority_digest"],
            "fresh_authority_digest": fresh_authority["authority_digest"],
            "resolution_intent_digest": intent["resolution_intent_digest"],
            "resolution_manifest_digest": intent["resolution_manifest_digest"],
            "resolution_plan_digest": plan["resolution_plan_digest"],
            "resolution_package_digest": resolution_package["package_digest"],
            "active_plan_digest": plan["resolution_plan_digest"],
            "active_package_digest": resolution_package["package_digest"],
            "expected_guard_revision": guard["guard_revision"],
            "workspace_fingerprint": fresh_authority["workspace_fingerprint"],
            "effect_snapshot_digest": fresh_authority["effect_snapshot_digest"],
            "reason": "authority_expired",
            "issued_at": fresh_authority["issued_at"],
            "expires_at": fresh_authority["expires_at"],
            "reauthorization_digest": "0" * 64,
            "published_at": PUBLISHED_AT,
            "issuer": fresh_authority["issuer"],
            "trust_root_id": fresh_authority["trust_root_id"],
            "trust_policy_id": fresh_authority["trust_policy_id"],
            "verification_method": fresh_authority["verification_method"],
            "authorization_evidence_digest": fresh_authority[
                "authorization_evidence_digest"
            ],
            "authorization_evidence_locator": fresh_authority[
                "authorization_evidence_locator"
            ],
            "verification_key_id": fresh_authority["verification_key_id"],
            "signature_algorithm": fresh_authority["signature_algorithm"],
            "signature_b64": base64.b64encode(b"\x00" * 64).decode("ascii"),
            "revocation_snapshot_digest": fresh_authority[
                "revocation_snapshot_digest"
            ],
            "revocation_snapshot_locator": fresh_authority[
                "revocation_snapshot_locator"
            ],
            "authority_epoch": fresh_authority["authority_epoch"],
            "revocation_epoch": fresh_authority["revocation_epoch"],
            "lease_id": original_package["lease_id"],
            "generation": original_package["generation"],
            "credential_verifier_digest": fresh_authority[
                "credential_verifier_digest"
            ],
            "credential_epoch": fresh_authority["credential_epoch"],
            "fresh_authority_locator": (
                "transactions/"
                f"{original_package['operation_id']}/resolutions/"
                f"{intent['resolution_id']}/fresh-authority-1.json"
            ),
            "previous_reauthorization_digest": guard[
                "consumed_reauthorization_digest"
            ],
            "expected_guard_state": guard["state"],
            "expected_commit_started": guard["commit_started"],
            "expected_guard_digest": guard["guard_digest"],
        }
        record["reauthorization_digest"] = (
            reauthorization_contract.resolution_reauthorization_digest(record)
        )
        return reauthorization_contract.validate_resolution_reauthorization(record)

    @classmethod
    def binding_inputs(cls) -> dict[str, dict[str, object]]:
        original_package = cls.original_package()
        intent = cls.golden("resolution_intent_digest")
        original_authority = cls.golden("authority_digest")
        plan = cls.golden("resolution_plan_digest")
        resolution_package = cls.golden("resolution_package_digest")
        guard = cls.active_guard(original_package, plan, resolution_package)
        fresh_authority = cls.fresh_authority(original_authority, plan, guard)
        reauthorization = cls.reauthorization_record(
            original_package=original_package,
            intent=intent,
            original_authority=original_authority,
            plan=plan,
            resolution_package=resolution_package,
            fresh_authority=fresh_authority,
            guard=guard,
        )
        return {
            "reauthorization": reauthorization,
            "original_package": original_package,
            "intent": intent,
            "original_authority": original_authority,
            "plan": plan,
            "resolution_package": resolution_package,
            "fresh_authority": fresh_authority,
            "current_guard": guard,
        }

    @staticmethod
    def validate_bindings(inputs: dict[str, dict[str, object]]):
        reauthorization = inputs["reauthorization"]
        return reauthorization_contract.validate_resolution_reauthorization_bindings(
            reauthorization,
            original_package=inputs["original_package"],
            intent=inputs["intent"],
            original_authority=inputs["original_authority"],
            plan=inputs["plan"],
            resolution_package=inputs["resolution_package"],
            fresh_authority=inputs["fresh_authority"],
            current_guard=inputs["current_guard"],
        )

    @staticmethod
    def advance_guard(
        previous: dict[str, object],
        *,
        second: int,
        **changes: object,
    ) -> dict[str, object]:
        guard = copy.deepcopy(previous)
        guard.update(changes)
        guard["guard_revision"] = int(previous["guard_revision"]) + 1
        guard["previous_guard_digest"] = previous["guard_digest"]
        guard["updated_at"] = f"2026-10-04T00:00:{second:02d}Z"
        guard["guard_digest"] = transaction_guard_digest(guard)
        return validate_transaction_guard(guard)

    @classmethod
    def audit_inputs(cls, consumption_count: int) -> dict[str, object]:
        original_package = cls.original_package()
        intent = cls.golden("resolution_intent_digest")
        original_authority = cls.golden("authority_digest")
        plan = cls.golden("resolution_plan_digest")
        resolution_package = cls.golden("resolution_package_digest")

        initial = build_initial_transaction_guard(
            original_package,
            updated_at="2026-10-04T00:00:00Z",
        )
        candidate = cls.advance_guard(
            initial,
            second=1,
            state="resolution_candidate",
        )
        activated = cls.advance_guard(
            candidate,
            second=2,
            state="resolution_prepared",
            active_plan_kind="resolution",
            active_plan_digest=plan["resolution_plan_digest"],
            active_package_digest=resolution_package["package_digest"],
            resolution_id=resolution_package["resolution_id"],
        )
        head = cls.advance_guard(
            activated,
            second=3,
            state="needs_review",
        )
        history: list[dict[str, object]] = [initial, candidate, activated, head]
        consumed: list[
            reauthorization_contract.ConsumedResolutionReauthorizationRecordEvidence
        ] = []
        consumed_digests: list[str] = []
        fresh_authority_digests: list[str] = []

        for offset in range(consumption_count):
            ordinal = offset + 1
            fresh_authority = cls.fresh_authority(
                original_authority,
                plan,
                head,
            )
            fresh_authority["authority_id"] = f"fresh-authority-{ordinal}"
            fresh_authority["issued_at"] = (
                f"2026-10-04T00:00:{10 + offset:02d}Z"
            )
            fresh_authority["authority_digest"] = authority_contract.authority_digest(
                fresh_authority
            )
            fresh_authority = authority_contract.validate_resolution_authority(
                fresh_authority
            )
            reauthorization = cls.reauthorization_record(
                original_package=original_package,
                intent=intent,
                original_authority=original_authority,
                plan=plan,
                resolution_package=resolution_package,
                fresh_authority=fresh_authority,
                guard=head,
            )
            reauthorization["reauthorization_id"] = f"reauth-{ordinal}"
            reauthorization["published_at"] = (
                f"2026-10-04T00:00:{20 + offset:02d}Z"
            )
            reauthorization["fresh_authority_locator"] = (
                "transactions/"
                f"{original_package['operation_id']}/resolutions/"
                f"{intent['resolution_id']}/fresh-authority-{ordinal}.json"
            )
            reauthorization["reauthorization_digest"] = (
                reauthorization_contract.resolution_reauthorization_digest(
                    reauthorization
                )
            )
            reauthorization = (
                reauthorization_contract.validate_resolution_reauthorization(
                    reauthorization
                )
            )
            successor = cls.advance_guard(
                head,
                second=30 + offset,
                consumed_reauthorization_digest=reauthorization[
                    "reauthorization_digest"
                ],
            )
            history.append(successor)
            head = successor
            consumed_digests.append(str(reauthorization["reauthorization_digest"]))
            fresh_authority_digests.append(
                str(fresh_authority["authority_digest"])
            )
            consumed.append(
                reauthorization_contract.ConsumedResolutionReauthorizationRecordEvidence(
                    reauthorization_record=reauthorization,
                    reauthorization_canonical_bytes=canonical_json_bytes(
                        reauthorization
                    ),
                    fresh_authority_record=fresh_authority,
                    fresh_authority_canonical_bytes=canonical_json_bytes(
                        fresh_authority
                    ),
                )
            )

        receipt = build_terminal_receipt(
            original_package,
            terminal_outcome="committed",
            domain_outcome="released_to_running_handoff",
            published_at="2026-10-04T00:01:00Z",
            effective_plan_kind="resolution",
            effective_plan_digest=str(plan["resolution_plan_digest"]),
            resolution_id=str(intent["resolution_id"]),
            resolution_authority_digest=str(
                original_authority["authority_digest"]
            ),
            resolution_package_digest=str(resolution_package["package_digest"]),
            effective_resolution_authority_digest=(
                fresh_authority_digests[-1]
                if fresh_authority_digests
                else str(original_authority["authority_digest"])
            ),
            resolution_reauthorization_digests=consumed_digests,
        )
        return {
            "receipt": receipt,
            "original_package": original_package,
            "intent": intent,
            "original_authority": original_authority,
            "plan": plan,
            "resolution_package": resolution_package,
            "guard_records": history,
            "guard_history": tuple(
                reauthorization_contract.ResolutionGuardHistoryRecordEvidence(
                    record=guard,
                    canonical_bytes=canonical_json_bytes(guard),
                )
                for guard in history
            ),
            "consumed_reauthorizations": tuple(consumed),
        }

    @staticmethod
    def validate_audit(inputs: dict[str, object]):
        return (
            reauthorization_contract.validate_resolution_terminal_receipt_reauthorization_audit(
                inputs["receipt"],
                original_package=inputs["original_package"],
                intent=inputs["intent"],
                original_authority=inputs["original_authority"],
                plan=inputs["plan"],
                resolution_package=inputs["resolution_package"],
                guard_history=inputs["guard_history"],
                consumed_reauthorizations=inputs["consumed_reauthorizations"],
            )
        )

    def test_frozen_golden_signature_payload_digest_and_validator(self) -> None:
        vectors = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))
        signature_vector = vectors["reauthorization_signature_payload"]
        digest_vector = vectors["reauthorization_digest"]
        signature_record = copy.deepcopy(signature_vector["record"])
        digest_record = copy.deepcopy(digest_vector["record"])

        payload = (
            reauthorization_contract.resolution_reauthorization_signature_payload_bytes(
                signature_record
            )
        )
        self.assertEqual(signature_vector["wire_hex"], payload.hex())
        self.assertEqual(signature_vector["sha256"], hashlib.sha256(payload).hexdigest())
        self.assertEqual(
            "28442746c908468af87419c73c57550ed4f72371065b30cd157ed23de49ff82c",
            reauthorization_contract.resolution_reauthorization_digest(
                digest_record
            ),
        )
        self.assertEqual(
            digest_record,
            reauthorization_contract.validate_resolution_reauthorization(
                digest_record
            ),
        )

    def test_published_at_is_metadata_but_signature_is_record_identity(self) -> None:
        record = self.golden("reauthorization_digest")
        changed_time = copy.deepcopy(record)
        changed_time["published_at"] = "2026-10-04T00:00:02Z"
        self.assertEqual(
            record["reauthorization_digest"],
            reauthorization_contract.resolution_reauthorization_digest(
                changed_time
            ),
        )
        self.assertEqual(
            changed_time,
            reauthorization_contract.validate_resolution_reauthorization(
                changed_time
            ),
        )

        changed_signature = copy.deepcopy(record)
        changed_signature["signature_b64"] = base64.b64encode(b"\x01" * 64).decode(
            "ascii"
        )
        self.assertNotEqual(
            record["reauthorization_digest"],
            reauthorization_contract.resolution_reauthorization_digest(
                changed_signature
            ),
        )

    def test_validator_rejects_schema_fields_self_digest_and_cross_alias_drift(self) -> None:
        mutations = []
        extra = self.golden("reauthorization_digest")
        extra["extra"] = True
        mutations.append(extra)
        missing = self.golden("reauthorization_digest")
        del missing["reason"]
        mutations.append(missing)
        wrong_schema = self.golden("reauthorization_digest")
        wrong_schema["schema_version"] = "acf.continuation.resolution-reauthorization.v2"
        mutations.append(wrong_schema)
        bad_digest = self.golden("reauthorization_digest")
        bad_digest["reauthorization_digest"] = "0" * 64
        mutations.append(bad_digest)
        plan_alias = self.golden("reauthorization_digest")
        plan_alias["active_plan_digest"] = "0" * 64
        plan_alias["reauthorization_digest"] = (
            reauthorization_contract.resolution_reauthorization_digest(plan_alias)
        )
        mutations.append(plan_alias)
        package_alias = self.golden("reauthorization_digest")
        package_alias["active_package_digest"] = "0" * 64
        package_alias["reauthorization_digest"] = (
            reauthorization_contract.resolution_reauthorization_digest(package_alias)
        )
        mutations.append(package_alias)

        for index, mutation in enumerate(mutations):
            with self.subTest(index=index):
                with self.assertRaises(ContinuationCanonicalJsonError):
                    reauthorization_contract.validate_resolution_reauthorization(
                        mutation
                    )

    def test_validator_enforces_reason_guard_state_revision_and_signature_shape(self) -> None:
        cases = (
            ("reason", "manual_override"),
            ("expected_guard_state", "prepared"),
            ("expected_guard_revision", 0),
            ("expected_commit_started", 1),
            ("signature_algorithm", "RSA"),
            ("signature_b64", "not-base64"),
            ("previous_reauthorization_digest", "bad"),
        )
        for field, value in cases:
            with self.subTest(field=field):
                record = self.golden("reauthorization_digest")
                record[field] = value
                record["reauthorization_digest"] = (
                    reauthorization_contract.resolution_reauthorization_digest(record)
                )
                with self.assertRaises(ContinuationCanonicalJsonError):
                    reauthorization_contract.validate_resolution_reauthorization(
                        record
                    )

        record = self.golden("reauthorization_digest")
        record["expected_guard_state"] = "resolution_committing"
        record["expected_commit_started"] = False
        record["reauthorization_digest"] = (
            reauthorization_contract.resolution_reauthorization_digest(record)
        )
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "requires expected_commit_started true",
        ):
            reauthorization_contract.validate_resolution_reauthorization(record)

    def test_non_signed_method_requires_null_signature_fields(self) -> None:
        record = self.golden("reauthorization_digest")
        record.update(
            {
                "verification_method": "configured_policy",
                "verification_key_id": None,
                "signature_algorithm": None,
                "signature_b64": None,
            }
        )
        record["reauthorization_digest"] = (
            reauthorization_contract.resolution_reauthorization_digest(record)
        )
        self.assertEqual(
            record,
            reauthorization_contract.validate_resolution_reauthorization(record),
        )

        invalid = copy.deepcopy(record)
        invalid["signature_b64"] = base64.b64encode(b"\x00" * 64).decode("ascii")
        invalid["reauthorization_digest"] = (
            reauthorization_contract.resolution_reauthorization_digest(invalid)
        )
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "requires null signature fields",
        ):
            reauthorization_contract.validate_resolution_reauthorization(invalid)

    def test_binding_freezes_exact_guard_and_zero_authority_successor(self) -> None:
        inputs = self.binding_inputs()
        snapshot = self.validate_bindings(inputs)
        guard = inputs["current_guard"]
        reauthorization = inputs["reauthorization"]

        self.assertEqual(guard["guard_digest"], snapshot.expected_guard_cas.guard_digest)
        self.assertEqual(
            guard["guard_revision"] + 1,
            snapshot.successor_pointers.guard_revision,
        )
        self.assertEqual(
            reauthorization["reauthorization_digest"],
            snapshot.successor_pointers.consumed_reauthorization_digest,
        )
        self.assertEqual(
            guard["guard_digest"],
            snapshot.successor_pointers.previous_guard_digest,
        )
        self.assertEqual(guard["state"], snapshot.successor_pointers.state)
        self.assertEqual(
            guard["commit_started"],
            snapshot.successor_pointers.commit_started,
        )
        self.assertFalse(snapshot.external_authenticity_verified)
        self.assertFalse(snapshot.consumption_authority_granted)
        self.assertEqual(0, snapshot.business_write_count)
        self.assertFalse(snapshot.write_authority_granted)
        with self.assertRaises(FrozenInstanceError):
            snapshot.business_write_count = 1  # type: ignore[misc]

    def test_binding_rejects_fresh_authority_and_reauthorization_drift(self) -> None:
        inputs = self.binding_inputs()
        reauthorization = copy.deepcopy(inputs["reauthorization"])
        reauthorization["workspace_fingerprint"] = "0" * 64
        reauthorization["reauthorization_digest"] = (
            reauthorization_contract.resolution_reauthorization_digest(
                reauthorization
            )
        )
        inputs["reauthorization"] = reauthorization
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "fresh authority vs reauthorization workspace_fingerprint",
        ):
            self.validate_bindings(inputs)

        inputs = self.binding_inputs()
        fresh_authority = copy.deepcopy(inputs["fresh_authority"])
        fresh_authority["original_request_digest"] = "0" * 64
        fresh_authority["authority_digest"] = authority_contract.authority_digest(
            fresh_authority
        )
        reauthorization = copy.deepcopy(inputs["reauthorization"])
        reauthorization["fresh_authority_digest"] = fresh_authority[
            "authority_digest"
        ]
        reauthorization["reauthorization_digest"] = (
            reauthorization_contract.resolution_reauthorization_digest(
                reauthorization
            )
        )
        inputs["fresh_authority"] = fresh_authority
        inputs["reauthorization"] = reauthorization
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "fresh resolution authority original_request_digest",
        ):
            self.validate_bindings(inputs)

    def test_binding_rejects_guard_pointer_and_previous_pointer_drift(self) -> None:
        inputs = self.binding_inputs()
        guard = copy.deepcopy(inputs["current_guard"])
        guard["active_package_digest"] = "0" * 64
        guard["guard_digest"] = transaction_guard_digest(guard)
        reauthorization = copy.deepcopy(inputs["reauthorization"])
        reauthorization["expected_guard_digest"] = guard["guard_digest"]
        reauthorization["reauthorization_digest"] = (
            reauthorization_contract.resolution_reauthorization_digest(
                reauthorization
            )
        )
        inputs["current_guard"] = guard
        inputs["reauthorization"] = reauthorization
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "current guard reauthorization binding active_package_digest",
        ):
            self.validate_bindings(inputs)

        inputs = self.binding_inputs()
        reauthorization = copy.deepcopy(inputs["reauthorization"])
        reauthorization["previous_reauthorization_digest"] = "1" * 64
        reauthorization["reauthorization_digest"] = (
            reauthorization_contract.resolution_reauthorization_digest(
                reauthorization
            )
        )
        inputs["reauthorization"] = reauthorization
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "consumed_reauthorization_digest",
        ):
            self.validate_bindings(inputs)

    def test_binding_rejects_original_package_request_drift(self) -> None:
        inputs = self.binding_inputs()
        original_package = copy.deepcopy(inputs["original_package"])
        original_package["request_digest"] = "0" * 64
        original_package["package_digest"] = transaction_package_digest(
            original_package
        )
        inputs["original_package"] = original_package
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "original resolution authority original_request_digest",
        ):
            self.validate_bindings(inputs)

    def test_terminal_audit_accepts_zero_one_and_two_consumptions(self) -> None:
        for consumption_count in (0, 1, 2):
            with self.subTest(consumption_count=consumption_count):
                inputs = self.audit_inputs(consumption_count)
                snapshot = self.validate_audit(inputs)
                evidence = inputs["consumed_reauthorizations"]
                expected_digests = tuple(
                    item.reauthorization_record["reauthorization_digest"]
                    for item in evidence
                )
                self.assertEqual(
                    expected_digests,
                    snapshot.consumed_reauthorization_digests,
                )
                self.assertEqual(
                    len(inputs["guard_history"]),
                    len(snapshot.guard_history_revisions),
                )
                expected_effective = (
                    evidence[-1].fresh_authority_record["authority_digest"]
                    if evidence
                    else inputs["original_authority"]["authority_digest"]
                )
                self.assertEqual(
                    expected_effective,
                    snapshot.effective_resolution_authority_digest,
                )
                self.assertFalse(snapshot.live_head_currentness_proven)
                self.assertFalse(snapshot.namespace_completeness_proven)
                self.assertFalse(snapshot.external_authenticity_verified)
                self.assertFalse(snapshot.terminal_publication_authority_granted)
                self.assertEqual(0, snapshot.business_write_count)
                self.assertFalse(snapshot.write_authority_granted)
                with self.assertRaises(FrozenInstanceError):
                    snapshot.business_write_count = 1  # type: ignore[misc]

    def test_terminal_audit_uses_only_consumed_history_not_unreferenced_records(
        self,
    ) -> None:
        inputs = self.audit_inputs(1)
        consumed = inputs["consumed_reauthorizations"]
        unused_record = copy.deepcopy(consumed[0].reauthorization_record)
        unused_record["reauthorization_id"] = "unused-reauth-a"
        unused_record["reauthorization_digest"] = (
            reauthorization_contract.resolution_reauthorization_digest(
                unused_record
            )
        )
        unused_evidence = (
            reauthorization_contract.ConsumedResolutionReauthorizationRecordEvidence(
                reauthorization_record=unused_record,
                reauthorization_canonical_bytes=canonical_json_bytes(unused_record),
                fresh_authority_record=consumed[0].fresh_authority_record,
                fresh_authority_canonical_bytes=(
                    consumed[0].fresh_authority_canonical_bytes
                ),
            )
        )

        snapshot = self.validate_audit(inputs)
        self.assertEqual(
            consumed[0].reauthorization_record["reauthorization_digest"],
            snapshot.consumed_reauthorization_digests[0],
        )

        inputs["consumed_reauthorizations"] = (unused_evidence, *consumed)
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "count does not match guard history",
        ):
            self.validate_audit(inputs)

    def test_terminal_audit_rejects_exact_byte_drift(self) -> None:
        inputs = self.audit_inputs(1)
        history = list(inputs["guard_history"])
        first = history[0]
        history[0] = reauthorization_contract.ResolutionGuardHistoryRecordEvidence(
            record=first.record,
            canonical_bytes=first.canonical_bytes + b" ",
        )
        inputs["guard_history"] = tuple(history)
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            r"guard history evidence\[0\].*canonical bytes",
        ):
            self.validate_audit(inputs)

        inputs = self.audit_inputs(1)
        consumed = list(inputs["consumed_reauthorizations"])
        item = consumed[0]
        consumed[0] = (
            reauthorization_contract.ConsumedResolutionReauthorizationRecordEvidence(
                reauthorization_record=item.reauthorization_record,
                reauthorization_canonical_bytes=(
                    item.reauthorization_canonical_bytes + b" "
                ),
                fresh_authority_record=item.fresh_authority_record,
                fresh_authority_canonical_bytes=item.fresh_authority_canonical_bytes,
            )
        )
        inputs["consumed_reauthorizations"] = tuple(consumed)
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "record canonical bytes",
        ):
            self.validate_audit(inputs)

        inputs = self.audit_inputs(1)
        consumed = list(inputs["consumed_reauthorizations"])
        item = consumed[0]
        consumed[0] = (
            reauthorization_contract.ConsumedResolutionReauthorizationRecordEvidence(
                reauthorization_record=item.reauthorization_record,
                reauthorization_canonical_bytes=(
                    item.reauthorization_canonical_bytes
                ),
                fresh_authority_record=item.fresh_authority_record,
                fresh_authority_canonical_bytes=(
                    item.fresh_authority_canonical_bytes + b" "
                ),
            )
        )
        inputs["consumed_reauthorizations"] = tuple(consumed)
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "fresh authority canonical bytes",
        ):
            self.validate_audit(inputs)

    def test_terminal_audit_rejects_broken_or_illegal_guard_history(self) -> None:
        inputs = self.audit_inputs(0)
        history = inputs["guard_history"]
        inputs["guard_history"] = (history[0], *history[2:])
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "revisions are not continuous",
        ):
            self.validate_audit(inputs)

        inputs = self.audit_inputs(0)
        history = inputs["guard_history"]
        inputs["guard_history"] = (*history, history[-1])
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "revisions are not continuous",
        ):
            self.validate_audit(inputs)

        inputs = self.audit_inputs(0)
        records = inputs["guard_records"]
        broken = copy.deepcopy(records[2])
        broken["previous_guard_digest"] = "0" * 64
        broken["guard_digest"] = transaction_guard_digest(broken)
        history = list(inputs["guard_history"])
        history[2] = reauthorization_contract.ResolutionGuardHistoryRecordEvidence(
            record=broken,
            canonical_bytes=canonical_json_bytes(broken),
        )
        inputs["guard_history"] = tuple(history)
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "predecessor digest is broken",
        ):
            self.validate_audit(inputs)

        inputs = self.audit_inputs(0)
        initial = inputs["guard_records"][0]
        illegal_activation = self.advance_guard(
            initial,
            second=1,
            state="resolution_prepared",
            active_plan_kind="resolution",
            active_plan_digest=inputs["plan"]["resolution_plan_digest"],
            active_package_digest=inputs["resolution_package"]["package_digest"],
            resolution_id=inputs["resolution_package"]["resolution_id"],
        )
        inputs["guard_history"] = tuple(
            reauthorization_contract.ResolutionGuardHistoryRecordEvidence(
                record=guard,
                canonical_bytes=canonical_json_bytes(guard),
            )
            for guard in (initial, illegal_activation)
        )
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "activated resolution on an illegal edge",
        ):
            self.validate_audit(inputs)

        inputs = self.audit_inputs(0)
        records = list(inputs["guard_records"])
        rollback = self.advance_guard(
            records[-1],
            second=4,
            active_plan_kind="original",
            active_plan_digest=inputs["original_package"]["original_plan_digest"],
            active_package_digest=inputs["original_package"]["package_digest"],
            resolution_id=None,
            consumed_reauthorization_digest=None,
        )
        records.append(rollback)
        inputs["guard_history"] = tuple(
            reauthorization_contract.ResolutionGuardHistoryRecordEvidence(
                record=guard,
                canonical_bytes=canonical_json_bytes(guard),
            )
            for guard in records
        )
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "cannot return to the original plan",
        ):
            self.validate_audit(inputs)

        inputs = self.audit_inputs(0)
        records = list(inputs["guard_records"])
        resolution_prepared = self.advance_guard(
            records[-1],
            second=4,
            state="resolution_prepared",
        )
        resolution_committing = self.advance_guard(
            resolution_prepared,
            second=5,
            state="resolution_committing",
            commit_started=True,
            commit_started_at="2026-10-04T00:00:05Z",
        )
        review_after_commit = self.advance_guard(
            resolution_committing,
            second=6,
            state="needs_review",
        )
        commit_rollback = self.advance_guard(
            review_after_commit,
            second=7,
            state="resolution_prepared",
            commit_started=False,
            commit_started_at=None,
        )
        records.extend(
            [
                resolution_prepared,
                resolution_committing,
                review_after_commit,
                commit_rollback,
            ]
        )
        inputs["guard_history"] = tuple(
            reauthorization_contract.ResolutionGuardHistoryRecordEvidence(
                record=guard,
                canonical_bytes=canonical_json_bytes(guard),
            )
            for guard in records
        )
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "commit_started regressed",
        ):
            self.validate_audit(inputs)

    def test_terminal_audit_rejects_missing_duplicate_and_reordered_evidence(
        self,
    ) -> None:
        inputs = self.audit_inputs(2)
        consumed = inputs["consumed_reauthorizations"]

        inputs["consumed_reauthorizations"] = consumed[:1]
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "count does not match guard history",
        ):
            self.validate_audit(inputs)

        inputs = self.audit_inputs(2)
        consumed = inputs["consumed_reauthorizations"]
        inputs["consumed_reauthorizations"] = (*consumed, consumed[-1])
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "count does not match guard history",
        ):
            self.validate_audit(inputs)

        inputs = self.audit_inputs(2)
        consumed = inputs["consumed_reauthorizations"]
        inputs["consumed_reauthorizations"] = tuple(reversed(consumed))
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "previous pointer|consumed digest",
        ):
            self.validate_audit(inputs)

        inputs = self.audit_inputs(2)
        consumed = inputs["consumed_reauthorizations"]
        inputs["consumed_reauthorizations"] = (consumed[0], consumed[0])
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "repeats|previous pointer|consumed digest",
        ):
            self.validate_audit(inputs)

        inputs = self.audit_inputs(1)
        consumed = inputs["consumed_reauthorizations"]
        changed_record = copy.deepcopy(consumed[0].reauthorization_record)
        changed_record["previous_reauthorization_digest"] = "f" * 64
        changed_record["reauthorization_digest"] = (
            reauthorization_contract.resolution_reauthorization_digest(
                changed_record
            )
        )
        records = list(inputs["guard_records"])
        predecessor = records[-2]
        records[-1] = self.advance_guard(
            predecessor,
            second=30,
            consumed_reauthorization_digest=changed_record[
                "reauthorization_digest"
            ],
        )
        inputs["guard_records"] = records
        inputs["guard_history"] = tuple(
            reauthorization_contract.ResolutionGuardHistoryRecordEvidence(
                record=guard,
                canonical_bytes=canonical_json_bytes(guard),
            )
            for guard in records
        )
        inputs["consumed_reauthorizations"] = (
            reauthorization_contract.ConsumedResolutionReauthorizationRecordEvidence(
                reauthorization_record=changed_record,
                reauthorization_canonical_bytes=canonical_json_bytes(
                    changed_record
                ),
                fresh_authority_record=consumed[0].fresh_authority_record,
                fresh_authority_canonical_bytes=(
                    consumed[0].fresh_authority_canonical_bytes
                ),
            ),
        )
        inputs["receipt"] = build_terminal_receipt(
            inputs["original_package"],
            terminal_outcome="committed",
            domain_outcome="released_to_running_handoff",
            published_at="2026-10-04T00:01:00Z",
            effective_plan_kind="resolution",
            effective_plan_digest=str(
                inputs["plan"]["resolution_plan_digest"]
            ),
            resolution_id=str(inputs["intent"]["resolution_id"]),
            resolution_authority_digest=str(
                inputs["original_authority"]["authority_digest"]
            ),
            resolution_package_digest=str(
                inputs["resolution_package"]["package_digest"]
            ),
            effective_resolution_authority_digest=str(
                consumed[0].fresh_authority_record["authority_digest"]
            ),
            resolution_reauthorization_digests=[
                str(changed_record["reauthorization_digest"])
            ],
        )
        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "previous pointer|consumed_reauthorization_digest",
        ):
            self.validate_audit(inputs)

    def test_terminal_audit_rejects_receipt_audit_drift(self) -> None:
        base = self.audit_inputs(2)
        consumed = base["consumed_reauthorizations"]
        digests = [
            str(item.reauthorization_record["reauthorization_digest"])
            for item in consumed
        ]
        effective = str(consumed[-1].fresh_authority_record["authority_digest"])

        def receipt_with(
            *,
            audit_digests: list[str] | None = None,
            effective_authority: str | None = None,
            original_authority: str | None = None,
            package_digest: str | None = None,
            plan_digest: str | None = None,
        ) -> dict[str, object]:
            return build_terminal_receipt(
                base["original_package"],
                terminal_outcome="committed",
                domain_outcome="released_to_running_handoff",
                published_at="2026-10-04T00:01:00Z",
                effective_plan_kind="resolution",
                effective_plan_digest=(
                    plan_digest
                    or str(base["plan"]["resolution_plan_digest"])
                ),
                resolution_id=str(base["intent"]["resolution_id"]),
                resolution_authority_digest=(
                    original_authority
                    or str(base["original_authority"]["authority_digest"])
                ),
                resolution_package_digest=(
                    package_digest
                    or str(base["resolution_package"]["package_digest"])
                ),
                effective_resolution_authority_digest=(
                    effective_authority or effective
                ),
                resolution_reauthorization_digests=(
                    digests if audit_digests is None else audit_digests
                ),
            )

        cases = (
            ("missing", {"audit_digests": digests[:1]}),
            ("extra", {"audit_digests": [*digests, "f" * 64]}),
            ("reordered", {"audit_digests": list(reversed(digests))}),
            ("effective", {"effective_authority": "e" * 64}),
            ("original", {"original_authority": "d" * 64}),
            ("package", {"package_digest": "c" * 64}),
            ("plan", {"plan_digest": "b" * 64}),
        )
        for label, changes in cases:
            with self.subTest(label=label):
                inputs = self.audit_inputs(2)
                inputs["receipt"] = receipt_with(**changes)
                with self.assertRaises(ContinuationCanonicalJsonError):
                    self.validate_audit(inputs)

        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "must be unique",
        ):
            receipt_with(audit_digests=[digests[0], digests[0]])

    def test_module_is_dependency_light_io_free_and_under_size_limit(self) -> None:
        path = (
            ROOT
            / "ai_context_framework"
            / "continuation_resolution_reauthorization.py"
        )
        source = path.read_text(encoding="utf-8")
        self.assertLessEqual(len(source.splitlines()), 2000)
        tree = ast.parse(source, filename=str(path))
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
        self.assertFalse(
            hasattr(reauthorization_contract, "publish_resolution_reauthorization")
        )
        self.assertFalse(
            hasattr(reauthorization_contract, "authenticate_resolution_reauthorization")
        )


if __name__ == "__main__":
    unittest.main()
