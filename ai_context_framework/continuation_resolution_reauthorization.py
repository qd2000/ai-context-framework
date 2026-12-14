"""Dependency-light structural contracts for exact-plan reauthorization.

This module owns the canonical shape, signature payload, self digest and pure
cross-record bindings for one activated-resolution reauthorization record.  A
successful validation proves only that caller-supplied records are structurally
self-consistent and bind the same immutable resolution plan/package and current
guard predecessor.

It deliberately performs no I/O, locking, publication, directory enumeration,
cryptographic verification, trust-policy evaluation, clock/currentness check,
guard proposal construction, CAS, terminal-receipt publication or business
write.  Structural validity must never be treated as external authenticity,
consumption authority or write authority.
"""

from __future__ import annotations

import base64
import binascii
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from ai_context_framework.continuation_operation import (
    finalize_scope_id as deterministic_finalize_scope_id,
    operation_id as deterministic_operation_id,
    validate_terminal_receipt_package_binding,
)
from ai_context_framework.continuation_resolution_authority import (
    AUTHORITY_VERIFICATION_METHODS,
    validate_resolution_authority_intent_binding,
)
from ai_context_framework.continuation_resolution_intent import (
    validate_resolution_intent,
)
from ai_context_framework.continuation_resolution_package import (
    validate_resolution_package_bindings,
)
from ai_context_framework.continuation_resolution_plan import (
    validate_resolution_plan_bindings,
)
from ai_context_framework.continuation_transaction_contracts import (
    ContinuationCanonicalJsonError,
    _require_digest,
    _require_exact_fields,
    _require_non_negative_integer,
    _require_safe_identity,
    _require_safe_locator,
    _require_timestamp,
    canonical_json_bytes,
    canonical_projection,
    canonical_projection_digest,
    validate_transaction_package,
)
from ai_context_framework.continuation_transaction_guard import (
    validate_transaction_guard,
)


RESOLUTION_REAUTHORIZATION_SCHEMA_VERSION = (
    "acf.continuation.resolution-reauthorization.v1"
)
RESOLUTION_REAUTHORIZATION_SIGNATURE_DOMAIN = (
    "acf.finalize.resolution-reauthorization-signature.v1"
)
RESOLUTION_REAUTHORIZATION_DOMAIN = "acf.finalize.resolution-reauthorization.v1"

RESOLUTION_REAUTHORIZATION_FIELDS = (
    "schema_version",
    "reauthorization_id",
    "task_instance_id",
    "operation_id",
    "transaction_epoch",
    "resolution_id",
    "original_authority_digest",
    "fresh_authority_digest",
    "resolution_intent_digest",
    "resolution_manifest_digest",
    "resolution_plan_digest",
    "resolution_package_digest",
    "active_plan_digest",
    "active_package_digest",
    "expected_guard_revision",
    "workspace_fingerprint",
    "effect_snapshot_digest",
    "reason",
    "issued_at",
    "expires_at",
    "reauthorization_digest",
    "published_at",
    "issuer",
    "trust_root_id",
    "trust_policy_id",
    "verification_method",
    "authorization_evidence_digest",
    "authorization_evidence_locator",
    "verification_key_id",
    "signature_algorithm",
    "signature_b64",
    "revocation_snapshot_digest",
    "revocation_snapshot_locator",
    "authority_epoch",
    "revocation_epoch",
    "lease_id",
    "generation",
    "credential_verifier_digest",
    "credential_epoch",
    "fresh_authority_locator",
    "previous_reauthorization_digest",
    "expected_guard_state",
    "expected_commit_started",
    "expected_guard_digest",
)

RESOLUTION_REAUTHORIZATION_SIGNATURE_PAYLOAD_FIELDS = (
    "schema_version",
    "reauthorization_id",
    "task_instance_id",
    "operation_id",
    "transaction_epoch",
    "resolution_id",
    "original_authority_digest",
    "fresh_authority_digest",
    "resolution_intent_digest",
    "resolution_manifest_digest",
    "resolution_plan_digest",
    "resolution_package_digest",
    "active_plan_digest",
    "active_package_digest",
    "expected_guard_revision",
    "workspace_fingerprint",
    "effect_snapshot_digest",
    "reason",
    "issued_at",
    "expires_at",
    "issuer",
    "trust_root_id",
    "trust_policy_id",
    "verification_method",
    "authorization_evidence_digest",
    "authorization_evidence_locator",
    "verification_key_id",
    "signature_algorithm",
    "revocation_snapshot_digest",
    "revocation_snapshot_locator",
    "authority_epoch",
    "revocation_epoch",
    "lease_id",
    "generation",
    "credential_verifier_digest",
    "credential_epoch",
    "fresh_authority_locator",
    "previous_reauthorization_digest",
    "expected_guard_state",
    "expected_commit_started",
    "expected_guard_digest",
)

RESOLUTION_REAUTHORIZATION_DIGEST_FIELDS = tuple(
    field
    for field in RESOLUTION_REAUTHORIZATION_FIELDS
    if field not in {"reauthorization_digest", "published_at"}
)

RESOLUTION_REAUTHORIZATION_REASONS = frozenset(
    {"authority_expired", "authority_revoked", "credential_epoch_changed"}
)
RESOLUTION_REAUTHORIZATION_GUARD_STATES = frozenset(
    {
        "needs_review",
        "resolution_prepared",
        "resolution_committing",
        "needs_recovery",
        "needs_workspace_review",
    }
)

_RESOLUTION_GUARD_ALLOWED_STATE_EDGES = {
    "prepared": frozenset(
        {
            "committing",
            "needs_recovery",
            "needs_workspace_review",
            "resolution_candidate",
            "needs_review",
        }
    ),
    "committing": frozenset(
        {
            "needs_recovery",
            "needs_workspace_review",
            "resolution_candidate",
            "needs_review",
        }
    ),
    "needs_recovery": frozenset(
        {
            "prepared",
            "committing",
            "needs_workspace_review",
            "resolution_candidate",
            "needs_review",
        }
    ),
    "needs_workspace_review": frozenset(
        {"prepared", "resolution_candidate", "needs_review"}
    ),
    "resolution_candidate": frozenset({"resolution_prepared", "needs_review"}),
    "resolution_prepared": frozenset({"resolution_committing", "needs_review"}),
    "resolution_committing": frozenset({"needs_review"}),
    "needs_review": frozenset(
        {
            "prepared",
            "resolution_candidate",
            "resolution_prepared",
            "resolution_committing",
        }
    ),
}

_ED25519_SIGNATURE_RE = re.compile(r"^[A-Za-z0-9+/]{86}==$")


@dataclass(frozen=True, slots=True)
class ResolutionReauthorizationExpectedGuardCas:
    """Complete caller-supplied guard predecessor tuple for later CAS."""

    operation_id: str
    finalize_scope_id: str
    client_request_id: str
    lease_id: str
    generation: int
    transaction_epoch: str
    guard_revision: int
    state: str
    active_plan_kind: str
    active_plan_digest: str
    active_package_digest: str
    resolution_id: str
    commit_started: bool
    commit_started_at: str | None
    consumed_reauthorization_digest: str | None
    previous_guard_digest: str | None
    guard_digest: str


@dataclass(frozen=True, slots=True)
class ResolutionReauthorizationSuccessorPointers:
    """Pointer-only successor values; not a publishable guard record."""

    guard_revision: int
    state: str
    active_plan_kind: str
    active_plan_digest: str
    active_package_digest: str
    resolution_id: str
    commit_started: bool
    commit_started_at: str | None
    consumed_reauthorization_digest: str
    previous_guard_digest: str


@dataclass(frozen=True, slots=True)
class ResolutionReauthorizationBindingSnapshot:
    """Normalized structural identities with every authority flag closed."""

    task_instance_id: str
    operation_id: str
    finalize_scope_id: str
    client_request_id: str
    request_digest: str
    lease_id: str
    generation: int
    transaction_epoch: str
    original_plan_digest: str
    original_package_digest: str
    resolution_id: str
    resolution_manifest_digest: str
    resolution_intent_digest: str
    original_authority_digest: str
    fresh_authority_digest: str
    resolution_plan_digest: str
    resolution_package_digest: str
    reauthorization_id: str
    reauthorization_digest: str
    previous_reauthorization_digest: str | None
    reason: str
    fresh_authority_locator: str
    expected_guard_cas: ResolutionReauthorizationExpectedGuardCas
    successor_pointers: ResolutionReauthorizationSuccessorPointers
    external_authenticity_verified: bool = field(default=False, init=False)
    consumption_authority_granted: bool = field(default=False, init=False)
    business_write_count: int = field(default=0, init=False)
    write_authority_granted: bool = field(default=False, init=False)


@dataclass(frozen=True, slots=True)
class ResolutionGuardHistoryRecordEvidence:
    """One caller-supplied guard-history record and its exact durable bytes."""

    record: Mapping[str, Any]
    canonical_bytes: bytes


@dataclass(frozen=True, slots=True)
class ConsumedResolutionReauthorizationRecordEvidence:
    """Exact immutable evidence for one guard-consumed reauthorization."""

    reauthorization_record: Mapping[str, Any]
    reauthorization_canonical_bytes: bytes
    fresh_authority_record: Mapping[str, Any]
    fresh_authority_canonical_bytes: bytes


@dataclass(frozen=True, slots=True)
class ResolutionReauthorizationConsumptionEvent:
    """One same-state guard edge that changes only the consumed pointer."""

    predecessor_guard_revision: int
    predecessor_guard_digest: str
    successor_guard_revision: int
    successor_guard_digest: str
    state: str
    commit_started: bool
    previous_reauthorization_digest: str | None
    reauthorization_digest: str


@dataclass(frozen=True, slots=True)
class ResolutionReauthorizationAuditEntry:
    """Normalized exact-record evidence for one consumed authorization."""

    reauthorization_id: str
    reauthorization_digest: str
    previous_reauthorization_digest: str | None
    fresh_authority_digest: str
    predecessor_guard_revision: int
    predecessor_guard_digest: str
    successor_guard_revision: int
    successor_guard_digest: str


@dataclass(frozen=True, slots=True)
class ResolutionTerminalReceiptReauthorizationAuditSnapshot:
    """Pure cross-record proof for one resolution terminal receipt audit."""

    operation_id: str
    resolution_id: str
    original_authority_digest: str
    resolution_plan_digest: str
    resolution_package_digest: str
    guard_history_revisions: tuple[int, ...]
    guard_history_digests: tuple[str, ...]
    consumed_reauthorizations: tuple[ResolutionReauthorizationAuditEntry, ...]
    consumed_reauthorization_digests: tuple[str, ...]
    effective_resolution_authority_digest: str
    terminal_receipt_digest: str
    live_guard_revision: int
    live_guard_digest: str
    live_head_currentness_proven: bool = field(default=False, init=False)
    namespace_completeness_proven: bool = field(default=False, init=False)
    external_authenticity_verified: bool = field(default=False, init=False)
    terminal_publication_authority_granted: bool = field(default=False, init=False)
    business_write_count: int = field(default=0, init=False)
    write_authority_granted: bool = field(default=False, init=False)


def resolution_reauthorization_signature_payload_bytes(
    record: Mapping[str, Any],
) -> bytes:
    """Return the exact domain-separated bytes signed by an external issuer."""

    projection = canonical_projection(
        record,
        RESOLUTION_REAUTHORIZATION_SIGNATURE_PAYLOAD_FIELDS,
    )
    return (
        RESOLUTION_REAUTHORIZATION_SIGNATURE_DOMAIN.encode("ascii")
        + b"\x00"
        + canonical_json_bytes(projection)
    )


def resolution_reauthorization_digest(record: Mapping[str, Any]) -> str:
    """Hash one reauthorization record after its signature is populated."""

    return canonical_projection_digest(
        RESOLUTION_REAUTHORIZATION_DOMAIN,
        record,
        RESOLUTION_REAUTHORIZATION_DIGEST_FIELDS,
    )


def _require_optional_timestamp(value: Any, *, label: str) -> str | None:
    if value is None:
        return None
    return _require_timestamp(value, label=label)


def _require_optional_safe_identity(value: Any, *, label: str) -> str | None:
    if value is None:
        return None
    return _require_safe_identity(value, label=label)


def _require_optional_digest(value: Any, *, label: str) -> str | None:
    if value is None:
        return None
    return _require_digest(value, label=label)


def _require_positive_integer(value: Any, *, label: str) -> int:
    checked = _require_non_negative_integer(value, label=label)
    if checked < 1:
        raise ContinuationCanonicalJsonError(f"{label} must be at least 1")
    return checked


def _validate_signature_fields(
    *,
    verification_method: str,
    verification_key_id: Any,
    signature_algorithm: Any,
    signature_b64: Any,
) -> tuple[str | None, str | None, str | None]:
    key_id = _require_optional_safe_identity(
        verification_key_id,
        label="resolution reauthorization verification_key_id",
    )
    if verification_method == "signed_authority_record":
        if key_id is None:
            raise ContinuationCanonicalJsonError(
                "signed resolution reauthorization requires verification_key_id"
            )
        if signature_algorithm != "Ed25519":
            raise ContinuationCanonicalJsonError(
                "signed resolution reauthorization requires Ed25519"
            )
        if (
            not isinstance(signature_b64, str)
            or _ED25519_SIGNATURE_RE.fullmatch(signature_b64) is None
        ):
            raise ContinuationCanonicalJsonError(
                "signed resolution reauthorization requires a canonical 64-byte signature"
            )
        try:
            decoded = base64.b64decode(signature_b64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ContinuationCanonicalJsonError(
                "resolution reauthorization signature_b64 is invalid"
            ) from exc
        if len(decoded) != 64:
            raise ContinuationCanonicalJsonError(
                "resolution reauthorization Ed25519 signature must decode to 64 bytes"
            )
        return key_id, "Ed25519", signature_b64

    if signature_algorithm is not None or signature_b64 is not None:
        raise ContinuationCanonicalJsonError(
            "non-signed resolution reauthorization requires null signature fields"
        )
    return key_id, None, None


def validate_resolution_reauthorization(
    record: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate structural fields, signature shape and the canonical self digest.

    This function intentionally does not prove issuer authenticity, authority
    currentness, the observed failure reason or whether any guard consumed the
    record.
    """

    if not isinstance(record, Mapping):
        raise ContinuationCanonicalJsonError(
            "resolution reauthorization must be an object"
        )
    _require_exact_fields(
        record,
        RESOLUTION_REAUTHORIZATION_FIELDS,
        label="resolution reauthorization",
    )
    if record["schema_version"] != RESOLUTION_REAUTHORIZATION_SCHEMA_VERSION:
        raise ContinuationCanonicalJsonError(
            "resolution reauthorization schema_version is invalid"
        )

    verification_method = record["verification_method"]
    if (
        not isinstance(verification_method, str)
        or verification_method not in AUTHORITY_VERIFICATION_METHODS
    ):
        raise ContinuationCanonicalJsonError(
            "resolution reauthorization verification_method is invalid"
        )
    verification_key_id, signature_algorithm, signature_b64 = (
        _validate_signature_fields(
            verification_method=verification_method,
            verification_key_id=record["verification_key_id"],
            signature_algorithm=record["signature_algorithm"],
            signature_b64=record["signature_b64"],
        )
    )
    reason = record["reason"]
    if not isinstance(reason, str) or reason not in RESOLUTION_REAUTHORIZATION_REASONS:
        raise ContinuationCanonicalJsonError(
            "resolution reauthorization reason is invalid"
        )
    expected_guard_state = record["expected_guard_state"]
    if (
        not isinstance(expected_guard_state, str)
        or expected_guard_state not in RESOLUTION_REAUTHORIZATION_GUARD_STATES
    ):
        raise ContinuationCanonicalJsonError(
            "resolution reauthorization expected_guard_state is invalid"
        )
    expected_commit_started = record["expected_commit_started"]
    if type(expected_commit_started) is not bool:
        raise ContinuationCanonicalJsonError(
            "resolution reauthorization expected_commit_started must be boolean"
        )
    if expected_guard_state == "resolution_committing" and not expected_commit_started:
        raise ContinuationCanonicalJsonError(
            "resolution_committing reauthorization requires expected_commit_started true"
        )

    normalized: dict[str, Any] = {
        "schema_version": RESOLUTION_REAUTHORIZATION_SCHEMA_VERSION,
        "reauthorization_id": _require_safe_identity(
            record["reauthorization_id"],
            label="resolution reauthorization reauthorization_id",
        ),
        "task_instance_id": _require_safe_identity(
            record["task_instance_id"],
            label="resolution reauthorization task_instance_id",
        ),
        "operation_id": _require_safe_identity(
            record["operation_id"],
            label="resolution reauthorization operation_id",
        ),
        "transaction_epoch": _require_safe_identity(
            record["transaction_epoch"],
            label="resolution reauthorization transaction_epoch",
        ),
        "resolution_id": _require_safe_identity(
            record["resolution_id"],
            label="resolution reauthorization resolution_id",
        ),
        "original_authority_digest": _require_digest(
            record["original_authority_digest"],
            label="resolution reauthorization original_authority_digest",
        ),
        "fresh_authority_digest": _require_digest(
            record["fresh_authority_digest"],
            label="resolution reauthorization fresh_authority_digest",
        ),
        "resolution_intent_digest": _require_digest(
            record["resolution_intent_digest"],
            label="resolution reauthorization resolution_intent_digest",
        ),
        "resolution_manifest_digest": _require_digest(
            record["resolution_manifest_digest"],
            label="resolution reauthorization resolution_manifest_digest",
        ),
        "resolution_plan_digest": _require_digest(
            record["resolution_plan_digest"],
            label="resolution reauthorization resolution_plan_digest",
        ),
        "resolution_package_digest": _require_digest(
            record["resolution_package_digest"],
            label="resolution reauthorization resolution_package_digest",
        ),
        "active_plan_digest": _require_digest(
            record["active_plan_digest"],
            label="resolution reauthorization active_plan_digest",
        ),
        "active_package_digest": _require_digest(
            record["active_package_digest"],
            label="resolution reauthorization active_package_digest",
        ),
        "expected_guard_revision": _require_positive_integer(
            record["expected_guard_revision"],
            label="resolution reauthorization expected_guard_revision",
        ),
        "workspace_fingerprint": _require_digest(
            record["workspace_fingerprint"],
            label="resolution reauthorization workspace_fingerprint",
        ),
        "effect_snapshot_digest": _require_digest(
            record["effect_snapshot_digest"],
            label="resolution reauthorization effect_snapshot_digest",
        ),
        "reason": reason,
        "issued_at": _require_timestamp(
            record["issued_at"],
            label="resolution reauthorization issued_at",
        ),
        "expires_at": _require_optional_timestamp(
            record["expires_at"],
            label="resolution reauthorization expires_at",
        ),
        "reauthorization_digest": _require_digest(
            record["reauthorization_digest"],
            label="resolution reauthorization reauthorization_digest",
        ),
        "published_at": _require_timestamp(
            record["published_at"],
            label="resolution reauthorization published_at",
        ),
        "issuer": _require_safe_identity(
            record["issuer"], label="resolution reauthorization issuer"
        ),
        "trust_root_id": _require_safe_identity(
            record["trust_root_id"],
            label="resolution reauthorization trust_root_id",
        ),
        "trust_policy_id": _require_safe_identity(
            record["trust_policy_id"],
            label="resolution reauthorization trust_policy_id",
        ),
        "verification_method": verification_method,
        "authorization_evidence_digest": _require_digest(
            record["authorization_evidence_digest"],
            label="resolution reauthorization authorization_evidence_digest",
        ),
        "authorization_evidence_locator": _require_safe_locator(
            record["authorization_evidence_locator"],
            label="resolution reauthorization authorization_evidence_locator",
        ),
        "verification_key_id": verification_key_id,
        "signature_algorithm": signature_algorithm,
        "signature_b64": signature_b64,
        "revocation_snapshot_digest": _require_digest(
            record["revocation_snapshot_digest"],
            label="resolution reauthorization revocation_snapshot_digest",
        ),
        "revocation_snapshot_locator": _require_safe_locator(
            record["revocation_snapshot_locator"],
            label="resolution reauthorization revocation_snapshot_locator",
        ),
        "authority_epoch": _require_non_negative_integer(
            record["authority_epoch"],
            label="resolution reauthorization authority_epoch",
        ),
        "revocation_epoch": _require_non_negative_integer(
            record["revocation_epoch"],
            label="resolution reauthorization revocation_epoch",
        ),
        "lease_id": _require_safe_identity(
            record["lease_id"], label="resolution reauthorization lease_id"
        ),
        "generation": _require_non_negative_integer(
            record["generation"],
            label="resolution reauthorization generation",
        ),
        "credential_verifier_digest": _require_digest(
            record["credential_verifier_digest"],
            label="resolution reauthorization credential_verifier_digest",
        ),
        "credential_epoch": _require_non_negative_integer(
            record["credential_epoch"],
            label="resolution reauthorization credential_epoch",
        ),
        "fresh_authority_locator": _require_safe_locator(
            record["fresh_authority_locator"],
            label="resolution reauthorization fresh_authority_locator",
        ),
        "previous_reauthorization_digest": _require_optional_digest(
            record["previous_reauthorization_digest"],
            label="resolution reauthorization previous_reauthorization_digest",
        ),
        "expected_guard_state": expected_guard_state,
        "expected_commit_started": expected_commit_started,
        "expected_guard_digest": _require_digest(
            record["expected_guard_digest"],
            label="resolution reauthorization expected_guard_digest",
        ),
    }

    if normalized["active_plan_digest"] != normalized["resolution_plan_digest"]:
        raise ContinuationCanonicalJsonError(
            "resolution reauthorization active_plan_digest must match resolution_plan_digest"
        )
    if normalized["active_package_digest"] != normalized["resolution_package_digest"]:
        raise ContinuationCanonicalJsonError(
            "resolution reauthorization active_package_digest must match resolution_package_digest"
        )
    if normalized["reauthorization_digest"] != resolution_reauthorization_digest(
        normalized
    ):
        raise ContinuationCanonicalJsonError(
            "resolution reauthorization reauthorization_digest does not match content"
        )
    return normalized


def _require_equal(actual: Any, expected: Any, *, label: str) -> None:
    if actual != expected:
        raise ContinuationCanonicalJsonError(f"{label} does not match")


def validate_resolution_reauthorization_bindings(
    reauthorization: Mapping[str, Any],
    *,
    original_package: Mapping[str, Any],
    intent: Mapping[str, Any],
    original_authority: Mapping[str, Any],
    plan: Mapping[str, Any],
    resolution_package: Mapping[str, Any],
    fresh_authority: Mapping[str, Any],
    current_guard: Mapping[str, Any],
) -> ResolutionReauthorizationBindingSnapshot:
    """Validate immutable chain, fresh-authority and current-guard bindings.

    The returned snapshot freezes only caller-supplied structural identities.
    It does not establish authenticity, failure-reason truth, currentness,
    target/workspace/effect freshness, durable publication or CAS authority.
    """

    checked_original = validate_transaction_package(original_package)
    expected_operation_id = deterministic_operation_id(
        task_instance_id=checked_original["task_instance_id"],
        lease_id=checked_original["lease_id"],
        generation=checked_original["generation"],
        client_request_id=checked_original["client_request_id"],
    )
    _require_equal(
        checked_original["operation_id"],
        expected_operation_id,
        label="original package deterministic operation_id",
    )
    expected_finalize_scope_id = deterministic_finalize_scope_id(
        task_instance_id=checked_original["task_instance_id"],
        lease_id=checked_original["lease_id"],
        generation=checked_original["generation"],
    )
    _require_equal(
        checked_original["finalize_scope_id"],
        expected_finalize_scope_id,
        label="original package deterministic finalize_scope_id",
    )

    checked_intent = validate_resolution_intent(intent)
    checked_original_authority = validate_resolution_authority_intent_binding(
        original_authority,
        checked_intent,
    )
    checked_plan = validate_resolution_plan_bindings(
        plan,
        checked_intent,
        checked_original_authority,
    )
    checked_resolution_package = validate_resolution_package_bindings(
        resolution_package,
        checked_intent,
        checked_original_authority,
        checked_plan,
        task_instance_id=checked_original["task_instance_id"],
        operation_id=checked_original["operation_id"],
        lease_id=checked_original["lease_id"],
        generation=checked_original["generation"],
        transaction_epoch=checked_original["transaction_epoch"],
        prepared_workspace_fingerprint=checked_original_authority[
            "workspace_fingerprint"
        ],
        effect_snapshot_digest=checked_original_authority[
            "effect_snapshot_digest"
        ],
        reservation_id=checked_original["reservation_id"],
    )
    checked_fresh_authority = validate_resolution_authority_intent_binding(
        fresh_authority,
        checked_intent,
    )
    checked_reauthorization = validate_resolution_reauthorization(reauthorization)
    checked_guard = validate_transaction_guard(current_guard)

    original_authority_bindings = {
        "task_instance_id": checked_original["task_instance_id"],
        "operation_id": checked_original["operation_id"],
        "lease_id": checked_original["lease_id"],
        "generation": checked_original["generation"],
        "transaction_epoch": checked_original["transaction_epoch"],
        "original_request_digest": checked_original["request_digest"],
        "original_plan_digest": checked_original["original_plan_digest"],
        "active_plan_digest": checked_original["original_plan_digest"],
    }
    for field_name, expected_value in original_authority_bindings.items():
        _require_equal(
            checked_original_authority[field_name],
            expected_value,
            label=f"original resolution authority {field_name}",
        )

    reauthorization_chain_bindings = {
        "task_instance_id": checked_original["task_instance_id"],
        "operation_id": checked_original["operation_id"],
        "transaction_epoch": checked_original["transaction_epoch"],
        "resolution_id": checked_intent["resolution_id"],
        "original_authority_digest": checked_original_authority[
            "authority_digest"
        ],
        "resolution_intent_digest": checked_intent[
            "resolution_intent_digest"
        ],
        "resolution_manifest_digest": checked_intent[
            "resolution_manifest_digest"
        ],
        "resolution_plan_digest": checked_plan["resolution_plan_digest"],
        "resolution_package_digest": checked_resolution_package["package_digest"],
        "active_plan_digest": checked_plan["resolution_plan_digest"],
        "active_package_digest": checked_resolution_package["package_digest"],
        "lease_id": checked_original["lease_id"],
        "generation": checked_original["generation"],
    }
    for field_name, expected_value in reauthorization_chain_bindings.items():
        _require_equal(
            checked_reauthorization[field_name],
            expected_value,
            label=f"resolution reauthorization {field_name}",
        )

    fresh_authority_original_bindings = {
        "task_instance_id": checked_original["task_instance_id"],
        "operation_id": checked_original["operation_id"],
        "lease_id": checked_original["lease_id"],
        "generation": checked_original["generation"],
        "transaction_epoch": checked_original["transaction_epoch"],
        "original_request_digest": checked_original["request_digest"],
        "original_plan_digest": checked_original["original_plan_digest"],
        "active_plan_digest": checked_plan["resolution_plan_digest"],
        "guard_revision": checked_reauthorization["expected_guard_revision"],
    }
    for field_name, expected_value in fresh_authority_original_bindings.items():
        _require_equal(
            checked_fresh_authority[field_name],
            expected_value,
            label=f"fresh resolution authority {field_name}",
        )
    _require_equal(
        checked_fresh_authority["authority_digest"],
        checked_reauthorization["fresh_authority_digest"],
        label="fresh resolution authority authority_digest",
    )

    fresh_authority_reauthorization_fields = (
        "task_instance_id",
        "operation_id",
        "transaction_epoch",
        "resolution_id",
        "resolution_intent_digest",
        "resolution_manifest_digest",
        "active_plan_digest",
        "workspace_fingerprint",
        "effect_snapshot_digest",
        "issuer",
        "trust_root_id",
        "trust_policy_id",
        "verification_method",
        "authorization_evidence_digest",
        "authorization_evidence_locator",
        "verification_key_id",
        "signature_algorithm",
        "revocation_snapshot_digest",
        "revocation_snapshot_locator",
        "authority_epoch",
        "revocation_epoch",
        "lease_id",
        "generation",
        "credential_verifier_digest",
        "credential_epoch",
        "issued_at",
        "expires_at",
    )
    for field_name in fresh_authority_reauthorization_fields:
        _require_equal(
            checked_fresh_authority[field_name],
            checked_reauthorization[field_name],
            label=f"fresh authority vs reauthorization {field_name}",
        )

    guard_original_bindings = {
        "operation_id": checked_original["operation_id"],
        "finalize_scope_id": checked_original["finalize_scope_id"],
        "client_request_id": checked_original["client_request_id"],
        "lease_id": checked_original["lease_id"],
        "generation": checked_original["generation"],
        "transaction_epoch": checked_original["transaction_epoch"],
    }
    for field_name, expected_value in guard_original_bindings.items():
        _require_equal(
            checked_guard[field_name],
            expected_value,
            label=f"current guard {field_name}",
        )
    guard_reauthorization_bindings = {
        "active_plan_kind": "resolution",
        "active_plan_digest": checked_reauthorization["active_plan_digest"],
        "active_package_digest": checked_reauthorization["active_package_digest"],
        "resolution_id": checked_reauthorization["resolution_id"],
        "guard_revision": checked_reauthorization["expected_guard_revision"],
        "state": checked_reauthorization["expected_guard_state"],
        "commit_started": checked_reauthorization["expected_commit_started"],
        "consumed_reauthorization_digest": checked_reauthorization[
            "previous_reauthorization_digest"
        ],
        "guard_digest": checked_reauthorization["expected_guard_digest"],
    }
    for field_name, expected_value in guard_reauthorization_bindings.items():
        _require_equal(
            checked_guard[field_name],
            expected_value,
            label=f"current guard reauthorization binding {field_name}",
        )

    expected_guard_cas = ResolutionReauthorizationExpectedGuardCas(
        operation_id=checked_guard["operation_id"],
        finalize_scope_id=checked_guard["finalize_scope_id"],
        client_request_id=checked_guard["client_request_id"],
        lease_id=checked_guard["lease_id"],
        generation=checked_guard["generation"],
        transaction_epoch=checked_guard["transaction_epoch"],
        guard_revision=checked_guard["guard_revision"],
        state=checked_guard["state"],
        active_plan_kind=checked_guard["active_plan_kind"],
        active_plan_digest=checked_guard["active_plan_digest"],
        active_package_digest=checked_guard["active_package_digest"],
        resolution_id=checked_guard["resolution_id"],
        commit_started=checked_guard["commit_started"],
        commit_started_at=checked_guard["commit_started_at"],
        consumed_reauthorization_digest=checked_guard[
            "consumed_reauthorization_digest"
        ],
        previous_guard_digest=checked_guard["previous_guard_digest"],
        guard_digest=checked_guard["guard_digest"],
    )
    successor_pointers = ResolutionReauthorizationSuccessorPointers(
        guard_revision=checked_guard["guard_revision"] + 1,
        state=checked_guard["state"],
        active_plan_kind="resolution",
        active_plan_digest=checked_guard["active_plan_digest"],
        active_package_digest=checked_guard["active_package_digest"],
        resolution_id=checked_guard["resolution_id"],
        commit_started=checked_guard["commit_started"],
        commit_started_at=checked_guard["commit_started_at"],
        consumed_reauthorization_digest=checked_reauthorization[
            "reauthorization_digest"
        ],
        previous_guard_digest=checked_guard["guard_digest"],
    )
    return ResolutionReauthorizationBindingSnapshot(
        task_instance_id=checked_original["task_instance_id"],
        operation_id=checked_original["operation_id"],
        finalize_scope_id=checked_original["finalize_scope_id"],
        client_request_id=checked_original["client_request_id"],
        request_digest=checked_original["request_digest"],
        lease_id=checked_original["lease_id"],
        generation=checked_original["generation"],
        transaction_epoch=checked_original["transaction_epoch"],
        original_plan_digest=checked_original["original_plan_digest"],
        original_package_digest=checked_original["package_digest"],
        resolution_id=checked_intent["resolution_id"],
        resolution_manifest_digest=checked_intent["resolution_manifest_digest"],
        resolution_intent_digest=checked_intent["resolution_intent_digest"],
        original_authority_digest=checked_original_authority["authority_digest"],
        fresh_authority_digest=checked_fresh_authority["authority_digest"],
        resolution_plan_digest=checked_plan["resolution_plan_digest"],
        resolution_package_digest=checked_resolution_package["package_digest"],
        reauthorization_id=checked_reauthorization["reauthorization_id"],
        reauthorization_digest=checked_reauthorization["reauthorization_digest"],
        previous_reauthorization_digest=checked_reauthorization[
            "previous_reauthorization_digest"
        ],
        reason=checked_reauthorization["reason"],
        fresh_authority_locator=checked_reauthorization["fresh_authority_locator"],
        expected_guard_cas=expected_guard_cas,
        successor_pointers=successor_pointers,
    )


def _validate_exact_canonical_record(
    record: Mapping[str, Any],
    exact_bytes: bytes,
    *,
    validator: Any,
    label: str,
) -> dict[str, Any]:
    if type(exact_bytes) is not bytes:
        raise ContinuationCanonicalJsonError(f"{label} canonical bytes must be bytes")
    checked = validator(record)
    if canonical_json_bytes(checked) != exact_bytes:
        raise ContinuationCanonicalJsonError(
            f"{label} canonical bytes do not match the validated record"
        )
    return checked


def _validate_original_resolution_audit_chain(
    *,
    original_package: Mapping[str, Any],
    intent: Mapping[str, Any],
    original_authority: Mapping[str, Any],
    plan: Mapping[str, Any],
    resolution_package: Mapping[str, Any],
) -> tuple[
    dict[str, Any],
    dict[str, Any],
    dict[str, Any],
    dict[str, Any],
    dict[str, Any],
]:
    """Validate the immutable original package through resolution package chain."""

    checked_original = validate_transaction_package(original_package)
    expected_operation_id = deterministic_operation_id(
        task_instance_id=checked_original["task_instance_id"],
        lease_id=checked_original["lease_id"],
        generation=checked_original["generation"],
        client_request_id=checked_original["client_request_id"],
    )
    _require_equal(
        checked_original["operation_id"],
        expected_operation_id,
        label="original package deterministic operation_id",
    )
    expected_finalize_scope_id = deterministic_finalize_scope_id(
        task_instance_id=checked_original["task_instance_id"],
        lease_id=checked_original["lease_id"],
        generation=checked_original["generation"],
    )
    _require_equal(
        checked_original["finalize_scope_id"],
        expected_finalize_scope_id,
        label="original package deterministic finalize_scope_id",
    )

    checked_intent = validate_resolution_intent(intent)
    checked_original_authority = validate_resolution_authority_intent_binding(
        original_authority,
        checked_intent,
    )
    checked_plan = validate_resolution_plan_bindings(
        plan,
        checked_intent,
        checked_original_authority,
    )
    checked_resolution_package = validate_resolution_package_bindings(
        resolution_package,
        checked_intent,
        checked_original_authority,
        checked_plan,
        task_instance_id=checked_original["task_instance_id"],
        operation_id=checked_original["operation_id"],
        lease_id=checked_original["lease_id"],
        generation=checked_original["generation"],
        transaction_epoch=checked_original["transaction_epoch"],
        prepared_workspace_fingerprint=checked_original_authority[
            "workspace_fingerprint"
        ],
        effect_snapshot_digest=checked_original_authority[
            "effect_snapshot_digest"
        ],
        reservation_id=checked_original["reservation_id"],
    )
    original_authority_bindings = {
        "task_instance_id": checked_original["task_instance_id"],
        "operation_id": checked_original["operation_id"],
        "lease_id": checked_original["lease_id"],
        "generation": checked_original["generation"],
        "transaction_epoch": checked_original["transaction_epoch"],
        "original_request_digest": checked_original["request_digest"],
        "original_plan_digest": checked_original["original_plan_digest"],
        "active_plan_digest": checked_original["original_plan_digest"],
    }
    for field_name, expected_value in original_authority_bindings.items():
        _require_equal(
            checked_original_authority[field_name],
            expected_value,
            label=f"original resolution authority {field_name}",
        )
    return (
        checked_original,
        checked_intent,
        checked_original_authority,
        checked_plan,
        checked_resolution_package,
    )


def _validate_resolution_guard_history(
    guard_history: Iterable[ResolutionGuardHistoryRecordEvidence],
    *,
    original_package: Mapping[str, Any],
    resolution_id: str,
    resolution_plan_digest: str,
    resolution_package_digest: str,
) -> tuple[
    tuple[dict[str, Any], ...],
    tuple[ResolutionReauthorizationConsumptionEvent, ...],
]:
    try:
        evidence_items = tuple(guard_history)
    except TypeError as exc:
        raise ContinuationCanonicalJsonError(
            "resolution guard history evidence must be iterable"
        ) from exc
    if not evidence_items:
        raise ContinuationCanonicalJsonError(
            "resolution guard history evidence must not be empty"
        )

    checked_history: list[dict[str, Any]] = []
    for index, evidence in enumerate(evidence_items):
        if not isinstance(evidence, ResolutionGuardHistoryRecordEvidence):
            raise ContinuationCanonicalJsonError(
                f"resolution guard history evidence[{index}] has invalid type"
            )
        checked_history.append(
            _validate_exact_canonical_record(
                evidence.record,
                evidence.canonical_bytes,
                validator=validate_transaction_guard,
                label=f"resolution guard history evidence[{index}]",
            )
        )

    fixed_identity = {
        "operation_id": original_package["operation_id"],
        "finalize_scope_id": original_package["finalize_scope_id"],
        "client_request_id": original_package["client_request_id"],
        "lease_id": original_package["lease_id"],
        "generation": original_package["generation"],
        "transaction_epoch": original_package["transaction_epoch"],
    }
    for index, guard in enumerate(checked_history):
        for field_name, expected_value in fixed_identity.items():
            _require_equal(
                guard[field_name],
                expected_value,
                label=f"resolution guard history[{index}] {field_name}",
            )
        if guard["active_plan_kind"] == "original":
            original_bindings = {
                "active_plan_digest": original_package["original_plan_digest"],
                "active_package_digest": original_package["package_digest"],
                "resolution_id": None,
                "consumed_reauthorization_digest": None,
            }
            for field_name, expected_value in original_bindings.items():
                _require_equal(
                    guard[field_name],
                    expected_value,
                    label=(
                        f"resolution guard history[{index}] original {field_name}"
                    ),
                )
        else:
            resolution_bindings = {
                "active_plan_digest": resolution_plan_digest,
                "active_package_digest": resolution_package_digest,
                "resolution_id": resolution_id,
            }
            for field_name, expected_value in resolution_bindings.items():
                _require_equal(
                    guard[field_name],
                    expected_value,
                    label=(
                        f"resolution guard history[{index}] resolution {field_name}"
                    ),
                )

    first = checked_history[0]
    first_expected = {
        "guard_revision": 1,
        "state": "prepared",
        "active_plan_kind": "original",
        "commit_started": False,
        "commit_started_at": None,
        "previous_guard_digest": None,
    }
    for field_name, expected_value in first_expected.items():
        _require_equal(
            first[field_name],
            expected_value,
            label=f"resolution guard history initial {field_name}",
        )

    events: list[ResolutionReauthorizationConsumptionEvent] = []
    seen_consumed_digests: set[str] = set()
    for predecessor, successor in zip(checked_history, checked_history[1:]):
        if successor["guard_revision"] != predecessor["guard_revision"] + 1:
            raise ContinuationCanonicalJsonError(
                "resolution guard history revisions are not continuous"
            )
        if successor["previous_guard_digest"] != predecessor["guard_digest"]:
            raise ContinuationCanonicalJsonError(
                "resolution guard history predecessor digest is broken"
            )
        if predecessor["commit_started"]:
            if not successor["commit_started"]:
                raise ContinuationCanonicalJsonError(
                    "resolution guard history commit_started regressed"
                )
            if successor["commit_started_at"] != predecessor["commit_started_at"]:
                raise ContinuationCanonicalJsonError(
                    "resolution guard history commit_started_at changed"
                )
        elif successor["commit_started"] and (
            predecessor["state"], successor["state"]
        ) not in {
            ("prepared", "committing"),
            ("resolution_prepared", "resolution_committing"),
        }:
            raise ContinuationCanonicalJsonError(
                "resolution guard history commit_started changed on an illegal edge"
            )

        if (
            predecessor["active_plan_kind"] == "resolution"
            and successor["active_plan_kind"] != "resolution"
        ):
            raise ContinuationCanonicalJsonError(
                "resolution guard history cannot return to the original plan"
            )
        if (
            predecessor["active_plan_kind"] == "original"
            and successor["active_plan_kind"] == "resolution"
            and (
                predecessor["state"],
                successor["state"],
            )
            != ("resolution_candidate", "resolution_prepared")
        ):
            raise ContinuationCanonicalJsonError(
                "resolution guard history activated resolution on an illegal edge"
            )

        if successor["state"] == predecessor["state"]:
            if (
                predecessor["active_plan_kind"] != "resolution"
                or successor["active_plan_kind"] != "resolution"
            ):
                raise ContinuationCanonicalJsonError(
                    "same-state guard revision requires an active resolution"
                )
            if (
                successor["commit_started"] != predecessor["commit_started"]
                or successor["commit_started_at"]
                != predecessor["commit_started_at"]
            ):
                raise ContinuationCanonicalJsonError(
                    "reauthorization consumption changed commit_started"
                )
            next_digest = successor["consumed_reauthorization_digest"]
            previous_digest = predecessor["consumed_reauthorization_digest"]
            if next_digest is None or next_digest == previous_digest:
                raise ContinuationCanonicalJsonError(
                    "same-state resolution edge did not consume a new reauthorization"
                )
            if next_digest in seen_consumed_digests:
                raise ContinuationCanonicalJsonError(
                    "resolution guard history repeats a consumed reauthorization"
                )
            seen_consumed_digests.add(next_digest)
            events.append(
                ResolutionReauthorizationConsumptionEvent(
                    predecessor_guard_revision=predecessor["guard_revision"],
                    predecessor_guard_digest=predecessor["guard_digest"],
                    successor_guard_revision=successor["guard_revision"],
                    successor_guard_digest=successor["guard_digest"],
                    state=successor["state"],
                    commit_started=successor["commit_started"],
                    previous_reauthorization_digest=previous_digest,
                    reauthorization_digest=next_digest,
                )
            )
        else:
            allowed = _RESOLUTION_GUARD_ALLOWED_STATE_EDGES.get(
                predecessor["state"],
                frozenset(),
            )
            if successor["state"] not in allowed:
                raise ContinuationCanonicalJsonError(
                    "resolution guard history contains an illegal state transition"
                )
            if (
                successor["consumed_reauthorization_digest"]
                != predecessor["consumed_reauthorization_digest"]
            ):
                raise ContinuationCanonicalJsonError(
                    "non-consumption guard edge changed reauthorization pointer"
                )

    head = checked_history[-1]
    if head["active_plan_kind"] != "resolution":
        raise ContinuationCanonicalJsonError(
            "resolution terminal audit requires an active resolution guard head"
        )
    return tuple(checked_history), tuple(events)


def validate_resolution_terminal_receipt_reauthorization_audit(
    receipt: Mapping[str, Any],
    *,
    original_package: Mapping[str, Any],
    intent: Mapping[str, Any],
    original_authority: Mapping[str, Any],
    plan: Mapping[str, Any],
    resolution_package: Mapping[str, Any],
    guard_history: Iterable[ResolutionGuardHistoryRecordEvidence],
    consumed_reauthorizations: Iterable[
        ConsumedResolutionReauthorizationRecordEvidence
    ],
) -> ResolutionTerminalReceiptReauthorizationAuditSnapshot:
    """Validate ordered guard-consumed authorization evidence against a receipt.

    All inputs are caller-supplied and already observed.  The result proves a
    bounded structural relationship only; it grants no currentness,
    authenticity, publication, CAS or business-write authority.
    """

    (
        checked_original,
        checked_intent,
        checked_original_authority,
        checked_plan,
        checked_resolution_package,
    ) = _validate_original_resolution_audit_chain(
        original_package=original_package,
        intent=intent,
        original_authority=original_authority,
        plan=plan,
        resolution_package=resolution_package,
    )
    checked_receipt = validate_terminal_receipt_package_binding(
        receipt,
        checked_original,
    )
    if checked_receipt["effective_plan_kind"] != "resolution":
        raise ContinuationCanonicalJsonError(
            "reauthorization audit requires a resolution terminal receipt"
        )
    receipt_bindings = {
        "resolution_id": checked_intent["resolution_id"],
        "effective_plan_digest": checked_plan["resolution_plan_digest"],
        "resolution_authority_digest": checked_original_authority[
            "authority_digest"
        ],
        "resolution_package_digest": checked_resolution_package["package_digest"],
    }
    for field_name, expected_value in receipt_bindings.items():
        _require_equal(
            checked_receipt[field_name],
            expected_value,
            label=f"resolution terminal receipt {field_name}",
        )

    checked_history, events = _validate_resolution_guard_history(
        guard_history,
        original_package=checked_original,
        resolution_id=checked_intent["resolution_id"],
        resolution_plan_digest=checked_plan["resolution_plan_digest"],
        resolution_package_digest=checked_resolution_package["package_digest"],
    )
    try:
        consumed_items = tuple(consumed_reauthorizations)
    except TypeError as exc:
        raise ContinuationCanonicalJsonError(
            "consumed reauthorization evidence must be iterable"
        ) from exc
    if len(consumed_items) != len(events):
        raise ContinuationCanonicalJsonError(
            "consumed reauthorization evidence count does not match guard history"
        )

    audit_entries: list[ResolutionReauthorizationAuditEntry] = []
    seen_ids: set[str] = set()
    seen_digests: set[str] = set()
    for index, (event, evidence) in enumerate(
        zip(events, consumed_items, strict=True)
    ):
        if not isinstance(
            evidence,
            ConsumedResolutionReauthorizationRecordEvidence,
        ):
            raise ContinuationCanonicalJsonError(
                f"consumed reauthorization evidence[{index}] has invalid type"
            )
        checked_reauthorization = _validate_exact_canonical_record(
            evidence.reauthorization_record,
            evidence.reauthorization_canonical_bytes,
            validator=validate_resolution_reauthorization,
            label=f"consumed reauthorization evidence[{index}] record",
        )
        checked_fresh_authority = _validate_exact_canonical_record(
            evidence.fresh_authority_record,
            evidence.fresh_authority_canonical_bytes,
            validator=lambda record: validate_resolution_authority_intent_binding(
                record,
                checked_intent,
            ),
            label=f"consumed reauthorization evidence[{index}] fresh authority",
        )
        if checked_reauthorization["reauthorization_id"] in seen_ids:
            raise ContinuationCanonicalJsonError(
                "consumed reauthorization evidence repeats reauthorization_id"
            )
        if checked_reauthorization["reauthorization_digest"] in seen_digests:
            raise ContinuationCanonicalJsonError(
                "consumed reauthorization evidence repeats reauthorization_digest"
            )
        seen_ids.add(checked_reauthorization["reauthorization_id"])
        seen_digests.add(checked_reauthorization["reauthorization_digest"])
        _require_equal(
            checked_reauthorization["previous_reauthorization_digest"],
            event.previous_reauthorization_digest,
            label=f"consumed reauthorization evidence[{index}] previous pointer",
        )
        _require_equal(
            checked_reauthorization["reauthorization_digest"],
            event.reauthorization_digest,
            label=f"consumed reauthorization evidence[{index}] consumed digest",
        )

        predecessor = checked_history[event.predecessor_guard_revision - 1]
        successor = checked_history[event.successor_guard_revision - 1]
        binding = validate_resolution_reauthorization_bindings(
            checked_reauthorization,
            original_package=checked_original,
            intent=checked_intent,
            original_authority=checked_original_authority,
            plan=checked_plan,
            resolution_package=checked_resolution_package,
            fresh_authority=checked_fresh_authority,
            current_guard=predecessor,
        )
        successor_bindings = {
            "guard_revision": binding.successor_pointers.guard_revision,
            "state": binding.successor_pointers.state,
            "active_plan_kind": binding.successor_pointers.active_plan_kind,
            "active_plan_digest": (
                binding.successor_pointers.active_plan_digest
            ),
            "active_package_digest": (
                binding.successor_pointers.active_package_digest
            ),
            "resolution_id": binding.successor_pointers.resolution_id,
            "commit_started": binding.successor_pointers.commit_started,
            "commit_started_at": binding.successor_pointers.commit_started_at,
            "consumed_reauthorization_digest": (
                binding.successor_pointers.consumed_reauthorization_digest
            ),
            "previous_guard_digest": (
                binding.successor_pointers.previous_guard_digest
            ),
        }
        for field_name, expected_value in successor_bindings.items():
            _require_equal(
                successor[field_name],
                expected_value,
                label=(
                    f"consumed reauthorization evidence[{index}] successor "
                    f"{field_name}"
                ),
            )
        audit_entries.append(
            ResolutionReauthorizationAuditEntry(
                reauthorization_id=checked_reauthorization[
                    "reauthorization_id"
                ],
                reauthorization_digest=checked_reauthorization[
                    "reauthorization_digest"
                ],
                previous_reauthorization_digest=checked_reauthorization[
                    "previous_reauthorization_digest"
                ],
                fresh_authority_digest=checked_fresh_authority[
                    "authority_digest"
                ],
                predecessor_guard_revision=event.predecessor_guard_revision,
                predecessor_guard_digest=event.predecessor_guard_digest,
                successor_guard_revision=event.successor_guard_revision,
                successor_guard_digest=event.successor_guard_digest,
            )
        )

    consumed_digests = tuple(
        entry.reauthorization_digest for entry in audit_entries
    )
    if tuple(checked_receipt["resolution_reauthorization_digests"]) != consumed_digests:
        raise ContinuationCanonicalJsonError(
            "terminal receipt reauthorization digest audit does not match guard history"
        )
    effective_authority_digest = (
        audit_entries[-1].fresh_authority_digest
        if audit_entries
        else checked_original_authority["authority_digest"]
    )
    _require_equal(
        checked_receipt["effective_resolution_authority_digest"],
        effective_authority_digest,
        label="terminal receipt effective resolution authority",
    )

    head = checked_history[-1]
    return ResolutionTerminalReceiptReauthorizationAuditSnapshot(
        operation_id=checked_original["operation_id"],
        resolution_id=checked_intent["resolution_id"],
        original_authority_digest=checked_original_authority["authority_digest"],
        resolution_plan_digest=checked_plan["resolution_plan_digest"],
        resolution_package_digest=checked_resolution_package["package_digest"],
        guard_history_revisions=tuple(
            guard["guard_revision"] for guard in checked_history
        ),
        guard_history_digests=tuple(
            guard["guard_digest"] for guard in checked_history
        ),
        consumed_reauthorizations=tuple(audit_entries),
        consumed_reauthorization_digests=consumed_digests,
        effective_resolution_authority_digest=effective_authority_digest,
        terminal_receipt_digest=checked_receipt["receipt_digest"],
        live_guard_revision=head["guard_revision"],
        live_guard_digest=head["guard_digest"],
    )


__all__ = [
    "ConsumedResolutionReauthorizationRecordEvidence",
    "RESOLUTION_REAUTHORIZATION_DIGEST_FIELDS",
    "RESOLUTION_REAUTHORIZATION_DOMAIN",
    "RESOLUTION_REAUTHORIZATION_FIELDS",
    "RESOLUTION_REAUTHORIZATION_GUARD_STATES",
    "RESOLUTION_REAUTHORIZATION_REASONS",
    "RESOLUTION_REAUTHORIZATION_SCHEMA_VERSION",
    "RESOLUTION_REAUTHORIZATION_SIGNATURE_DOMAIN",
    "RESOLUTION_REAUTHORIZATION_SIGNATURE_PAYLOAD_FIELDS",
    "ResolutionReauthorizationBindingSnapshot",
    "ResolutionReauthorizationAuditEntry",
    "ResolutionReauthorizationConsumptionEvent",
    "ResolutionReauthorizationExpectedGuardCas",
    "ResolutionReauthorizationSuccessorPointers",
    "ResolutionGuardHistoryRecordEvidence",
    "ResolutionTerminalReceiptReauthorizationAuditSnapshot",
    "resolution_reauthorization_digest",
    "resolution_reauthorization_signature_payload_bytes",
    "validate_resolution_reauthorization",
    "validate_resolution_reauthorization_bindings",
    "validate_resolution_terminal_receipt_reauthorization_audit",
]
