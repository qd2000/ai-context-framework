"""Dependency-light structural contracts for resolution authority records.

This module owns only the canonical identity and schema-level validation of
authority evidence and resolution authority records.  A self-consistent
``authority_digest`` proves record identity, not issuer authenticity or write
authority.  Trust roots, policies, revocation state, credential freshness,
clock validity and Ed25519 verification remain explicit responsibilities of a
later caller-supplied runtime adapter.

The foundation deliberately performs no I/O, locking, publication, workspace
sampling, cryptographic verification, command registration or business writes.
"""

from __future__ import annotations

import base64
import binascii
import re
from typing import Any, Mapping

from ai_context_framework.continuation_resolution_intent import (
    RESOLUTION_MODES,
    validate_resolution_intent,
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
)


AUTHORITY_EVIDENCE_SCHEMA_VERSION = "acf.continuation.authority-evidence.v1"
AUTHORITY_EVIDENCE_DOMAIN = "acf.finalize.authority-evidence.v1"
RESOLUTION_AUTHORITY_SCHEMA_VERSION = "acf.continuation.resolution-authority.v1"
RESOLUTION_SIGNATURE_DOMAIN = "acf.finalize.resolution-signature.v1"
RESOLUTION_AUTHORITY_DOMAIN = "acf.finalize.resolution-authority.v1"

AUTHORITY_EVIDENCE_FIELDS = (
    "schema_version",
    "evidence_id",
    "trust_root_id",
    "trust_policy_id",
    "issuer",
    "verification_key_id",
    "verification_method",
    "policy_digest",
    "authority_epoch",
    "revocation_epoch",
    "status",
    "valid_from",
    "expires_at",
    "evidence_digest",
)
AUTHORITY_EVIDENCE_DIGEST_FIELDS = tuple(
    field for field in AUTHORITY_EVIDENCE_FIELDS if field != "evidence_digest"
)

RESOLUTION_AUTHORITY_FIELDS = (
    "schema_version",
    "authority_id",
    "issuer",
    "trust_root_id",
    "trust_policy_id",
    "verification_method",
    "authorization_evidence_digest",
    "authorization_evidence_locator",
    "verification_key_id",
    "signature_b64",
    "revocation_snapshot_digest",
    "revocation_snapshot_locator",
    "authority_epoch",
    "task_instance_id",
    "operation_id",
    "lease_id",
    "generation",
    "credential_verifier_digest",
    "credential_epoch",
    "transaction_epoch",
    "guard_revision",
    "original_request_digest",
    "original_plan_digest",
    "active_plan_digest",
    "resolution_manifest_digest",
    "workspace_fingerprint",
    "effect_snapshot_digest",
    "permitted_resolution_mode",
    "issued_at",
    "expires_at",
    "revocation_epoch",
    "authority_digest",
    "resolution_id",
    "resolution_intent_digest",
    "signature_algorithm",
)
RESOLUTION_SIGNATURE_PAYLOAD_FIELDS = (
    "schema_version",
    "authority_id",
    "issuer",
    "trust_root_id",
    "trust_policy_id",
    "verification_method",
    "authorization_evidence_digest",
    "authorization_evidence_locator",
    "verification_key_id",
    "revocation_snapshot_digest",
    "revocation_snapshot_locator",
    "authority_epoch",
    "task_instance_id",
    "operation_id",
    "lease_id",
    "generation",
    "credential_verifier_digest",
    "credential_epoch",
    "transaction_epoch",
    "guard_revision",
    "original_request_digest",
    "original_plan_digest",
    "active_plan_digest",
    "resolution_manifest_digest",
    "workspace_fingerprint",
    "effect_snapshot_digest",
    "permitted_resolution_mode",
    "issued_at",
    "expires_at",
    "revocation_epoch",
    "resolution_id",
    "resolution_intent_digest",
    "signature_algorithm",
)
RESOLUTION_AUTHORITY_DIGEST_FIELDS = tuple(
    field for field in RESOLUTION_AUTHORITY_FIELDS if field != "authority_digest"
)

AUTHORITY_VERIFICATION_METHODS = frozenset(
    {"durable_approval_record", "signed_authority_record", "configured_policy"}
)
AUTHORITY_EVIDENCE_STATUSES = frozenset({"active", "revoked"})
_ED25519_SIGNATURE_RE = re.compile(r"^[A-Za-z0-9+/]{86}==$")


def authority_evidence_digest(record: Mapping[str, Any]) -> str:
    """Hash one exact authority-evidence record without its self digest."""

    return canonical_projection_digest(
        AUTHORITY_EVIDENCE_DOMAIN,
        record,
        AUTHORITY_EVIDENCE_DIGEST_FIELDS,
    )


def resolution_signature_payload_bytes(record: Mapping[str, Any]) -> bytes:
    """Return the exact domain-separated bytes signed by an external issuer."""

    projection = canonical_projection(record, RESOLUTION_SIGNATURE_PAYLOAD_FIELDS)
    return (
        RESOLUTION_SIGNATURE_DOMAIN.encode("ascii")
        + b"\x00"
        + canonical_json_bytes(projection)
    )


def authority_digest(record: Mapping[str, Any]) -> str:
    """Hash one resolution authority after its signature field is populated."""

    return canonical_projection_digest(
        RESOLUTION_AUTHORITY_DOMAIN,
        record,
        RESOLUTION_AUTHORITY_DIGEST_FIELDS,
    )


def _require_optional_timestamp(value: Any, *, label: str) -> str | None:
    if value is None:
        return None
    return _require_timestamp(value, label=label)


def _require_optional_safe_identity(value: Any, *, label: str) -> str | None:
    if value is None:
        return None
    return _require_safe_identity(value, label=label)


def _require_positive_integer(value: Any, *, label: str) -> int:
    checked = _require_non_negative_integer(value, label=label)
    if checked < 1:
        raise ContinuationCanonicalJsonError(f"{label} must be at least 1")
    return checked


def _validate_signature_fields(
    *,
    verification_method: str,
    verification_key_id: Any,
    signature_b64: Any,
    signature_algorithm: Any,
) -> tuple[str | None, str | None, str | None]:
    checked_key = _require_optional_safe_identity(
        verification_key_id,
        label="resolution authority verification_key_id",
    )
    if verification_method == "signed_authority_record":
        if checked_key is None:
            raise ContinuationCanonicalJsonError(
                "signed resolution authority requires verification_key_id"
            )
        if signature_algorithm != "Ed25519":
            raise ContinuationCanonicalJsonError(
                "signed resolution authority requires Ed25519"
            )
        if (
            not isinstance(signature_b64, str)
            or _ED25519_SIGNATURE_RE.fullmatch(signature_b64) is None
        ):
            raise ContinuationCanonicalJsonError(
                "signed resolution authority requires a canonical 64-byte signature"
            )
        try:
            decoded = base64.b64decode(signature_b64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ContinuationCanonicalJsonError(
                "resolution authority signature_b64 is invalid"
            ) from exc
        if len(decoded) != 64:
            raise ContinuationCanonicalJsonError(
                "resolution authority Ed25519 signature must decode to 64 bytes"
            )
        return checked_key, signature_b64, "Ed25519"

    if signature_b64 is not None or signature_algorithm is not None:
        raise ContinuationCanonicalJsonError(
            "non-signed resolution authority requires null signature fields"
        )
    return checked_key, None, None


def validate_authority_evidence(record: Mapping[str, Any]) -> dict[str, Any]:
    """Validate one authority-evidence record and its canonical self digest."""

    if not isinstance(record, Mapping):
        raise ContinuationCanonicalJsonError("authority evidence must be an object")
    _require_exact_fields(record, AUTHORITY_EVIDENCE_FIELDS, label="authority evidence")
    if record["schema_version"] != AUTHORITY_EVIDENCE_SCHEMA_VERSION:
        raise ContinuationCanonicalJsonError(
            "authority evidence schema_version is invalid"
        )
    method = record["verification_method"]
    if not isinstance(method, str) or method not in AUTHORITY_VERIFICATION_METHODS:
        raise ContinuationCanonicalJsonError(
            "authority evidence verification_method is invalid"
        )
    status = record["status"]
    if not isinstance(status, str) or status not in AUTHORITY_EVIDENCE_STATUSES:
        raise ContinuationCanonicalJsonError("authority evidence status is invalid")

    normalized: dict[str, Any] = {
        "schema_version": AUTHORITY_EVIDENCE_SCHEMA_VERSION,
        "evidence_id": _require_safe_identity(
            record["evidence_id"], label="authority evidence evidence_id"
        ),
        "trust_root_id": _require_safe_identity(
            record["trust_root_id"], label="authority evidence trust_root_id"
        ),
        "trust_policy_id": _require_safe_identity(
            record["trust_policy_id"], label="authority evidence trust_policy_id"
        ),
        "issuer": _require_safe_identity(
            record["issuer"], label="authority evidence issuer"
        ),
        "verification_key_id": _require_safe_identity(
            record["verification_key_id"],
            label="authority evidence verification_key_id",
        ),
        "verification_method": method,
        "policy_digest": _require_digest(
            record["policy_digest"], label="authority evidence policy_digest"
        ),
        "authority_epoch": _require_non_negative_integer(
            record["authority_epoch"], label="authority evidence authority_epoch"
        ),
        "revocation_epoch": _require_non_negative_integer(
            record["revocation_epoch"], label="authority evidence revocation_epoch"
        ),
        "status": status,
        "valid_from": _require_timestamp(
            record["valid_from"], label="authority evidence valid_from"
        ),
        "expires_at": _require_optional_timestamp(
            record["expires_at"], label="authority evidence expires_at"
        ),
        "evidence_digest": _require_digest(
            record["evidence_digest"], label="authority evidence evidence_digest"
        ),
    }
    if normalized["evidence_digest"] != authority_evidence_digest(normalized):
        raise ContinuationCanonicalJsonError(
            "authority evidence evidence_digest does not match content"
        )
    return normalized


def validate_resolution_authority(record: Mapping[str, Any]) -> dict[str, Any]:
    """Validate structural fields, signature shape and the authority self digest.

    This function intentionally does not prove external authenticity.
    """

    if not isinstance(record, Mapping):
        raise ContinuationCanonicalJsonError("resolution authority must be an object")
    _require_exact_fields(
        record,
        RESOLUTION_AUTHORITY_FIELDS,
        label="resolution authority",
    )
    if record["schema_version"] != RESOLUTION_AUTHORITY_SCHEMA_VERSION:
        raise ContinuationCanonicalJsonError(
            "resolution authority schema_version is invalid"
        )
    method = record["verification_method"]
    if not isinstance(method, str) or method not in AUTHORITY_VERIFICATION_METHODS:
        raise ContinuationCanonicalJsonError(
            "resolution authority verification_method is invalid"
        )
    key_id, signature_b64, signature_algorithm = _validate_signature_fields(
        verification_method=method,
        verification_key_id=record["verification_key_id"],
        signature_b64=record["signature_b64"],
        signature_algorithm=record["signature_algorithm"],
    )
    permitted_mode = record["permitted_resolution_mode"]
    if not isinstance(permitted_mode, str) or permitted_mode not in RESOLUTION_MODES:
        raise ContinuationCanonicalJsonError(
            "resolution authority permitted_resolution_mode is invalid"
        )

    normalized: dict[str, Any] = {
        "schema_version": RESOLUTION_AUTHORITY_SCHEMA_VERSION,
        "authority_id": _require_safe_identity(
            record["authority_id"], label="resolution authority authority_id"
        ),
        "issuer": _require_safe_identity(
            record["issuer"], label="resolution authority issuer"
        ),
        "trust_root_id": _require_safe_identity(
            record["trust_root_id"], label="resolution authority trust_root_id"
        ),
        "trust_policy_id": _require_safe_identity(
            record["trust_policy_id"], label="resolution authority trust_policy_id"
        ),
        "verification_method": method,
        "authorization_evidence_digest": _require_digest(
            record["authorization_evidence_digest"],
            label="resolution authority authorization_evidence_digest",
        ),
        "authorization_evidence_locator": _require_safe_locator(
            record["authorization_evidence_locator"],
            label="resolution authority authorization_evidence_locator",
        ),
        "verification_key_id": key_id,
        "signature_b64": signature_b64,
        "revocation_snapshot_digest": _require_digest(
            record["revocation_snapshot_digest"],
            label="resolution authority revocation_snapshot_digest",
        ),
        "revocation_snapshot_locator": _require_safe_locator(
            record["revocation_snapshot_locator"],
            label="resolution authority revocation_snapshot_locator",
        ),
        "authority_epoch": _require_non_negative_integer(
            record["authority_epoch"], label="resolution authority authority_epoch"
        ),
        "task_instance_id": _require_safe_identity(
            record["task_instance_id"],
            label="resolution authority task_instance_id",
        ),
        "operation_id": _require_safe_identity(
            record["operation_id"], label="resolution authority operation_id"
        ),
        "lease_id": _require_safe_identity(
            record["lease_id"], label="resolution authority lease_id"
        ),
        "generation": _require_non_negative_integer(
            record["generation"], label="resolution authority generation"
        ),
        "credential_verifier_digest": _require_digest(
            record["credential_verifier_digest"],
            label="resolution authority credential_verifier_digest",
        ),
        "credential_epoch": _require_non_negative_integer(
            record["credential_epoch"],
            label="resolution authority credential_epoch",
        ),
        "transaction_epoch": _require_safe_identity(
            record["transaction_epoch"],
            label="resolution authority transaction_epoch",
        ),
        "guard_revision": _require_positive_integer(
            record["guard_revision"], label="resolution authority guard_revision"
        ),
        "original_request_digest": _require_digest(
            record["original_request_digest"],
            label="resolution authority original_request_digest",
        ),
        "original_plan_digest": _require_digest(
            record["original_plan_digest"],
            label="resolution authority original_plan_digest",
        ),
        "active_plan_digest": _require_digest(
            record["active_plan_digest"],
            label="resolution authority active_plan_digest",
        ),
        "resolution_manifest_digest": _require_digest(
            record["resolution_manifest_digest"],
            label="resolution authority resolution_manifest_digest",
        ),
        "workspace_fingerprint": _require_digest(
            record["workspace_fingerprint"],
            label="resolution authority workspace_fingerprint",
        ),
        "effect_snapshot_digest": _require_digest(
            record["effect_snapshot_digest"],
            label="resolution authority effect_snapshot_digest",
        ),
        "permitted_resolution_mode": permitted_mode,
        "issued_at": _require_timestamp(
            record["issued_at"], label="resolution authority issued_at"
        ),
        "expires_at": _require_optional_timestamp(
            record["expires_at"], label="resolution authority expires_at"
        ),
        "revocation_epoch": _require_non_negative_integer(
            record["revocation_epoch"],
            label="resolution authority revocation_epoch",
        ),
        "authority_digest": _require_digest(
            record["authority_digest"], label="resolution authority authority_digest"
        ),
        "resolution_id": _require_safe_identity(
            record["resolution_id"], label="resolution authority resolution_id"
        ),
        "resolution_intent_digest": _require_digest(
            record["resolution_intent_digest"],
            label="resolution authority resolution_intent_digest",
        ),
        "signature_algorithm": signature_algorithm,
    }
    if normalized["authority_digest"] != authority_digest(normalized):
        raise ContinuationCanonicalJsonError(
            "resolution authority authority_digest does not match content"
        )
    return normalized


def validate_resolution_authority_intent_binding(
    authority: Mapping[str, Any],
    intent: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate the pure copied-field binding from unsigned intent to authority."""

    checked_authority = validate_resolution_authority(authority)
    checked_intent = validate_resolution_intent(intent)
    bindings = (
        ("operation_id", "operation_id"),
        ("resolution_id", "resolution_id"),
        ("original_plan_digest", "original_plan_digest"),
        ("resolution_manifest_digest", "resolution_manifest_digest"),
        ("resolution_intent_digest", "resolution_intent_digest"),
        ("permitted_resolution_mode", "mode"),
    )
    for authority_field, intent_field in bindings:
        if checked_authority[authority_field] != checked_intent[intent_field]:
            raise ContinuationCanonicalJsonError(
                "resolution authority does not match the approved intent: "
                f"{authority_field}"
            )
    return checked_authority


__all__ = [
    "AUTHORITY_EVIDENCE_DIGEST_FIELDS",
    "AUTHORITY_EVIDENCE_DOMAIN",
    "AUTHORITY_EVIDENCE_FIELDS",
    "AUTHORITY_EVIDENCE_SCHEMA_VERSION",
    "AUTHORITY_EVIDENCE_STATUSES",
    "AUTHORITY_VERIFICATION_METHODS",
    "RESOLUTION_AUTHORITY_DIGEST_FIELDS",
    "RESOLUTION_AUTHORITY_DOMAIN",
    "RESOLUTION_AUTHORITY_FIELDS",
    "RESOLUTION_AUTHORITY_SCHEMA_VERSION",
    "RESOLUTION_SIGNATURE_DOMAIN",
    "RESOLUTION_SIGNATURE_PAYLOAD_FIELDS",
    "authority_digest",
    "authority_evidence_digest",
    "resolution_signature_payload_bytes",
    "validate_authority_evidence",
    "validate_resolution_authority",
    "validate_resolution_authority_intent_binding",
]
