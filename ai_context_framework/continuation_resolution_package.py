"""Dependency-light pure contracts for resolution activation packages.

A resolution package binds the already validated intent, structural authority,
and immutable resolution plan to one exact task/operation owner context plus
the prepared workspace, effect snapshot, and storage reservation identities
that must be revalidated before activation.  Its self digest proves canonical
record identity only; it does not authenticate the authority, publish any
artifact, reserve storage, activate a guard, or authorize business writes.

This module deliberately performs no I/O, locking, workspace sampling,
cryptographic verification, command registration, publication, reservation
mutation, guard CAS, or target mutation.
"""

from __future__ import annotations

from typing import Any, Mapping

from ai_context_framework.continuation_resolution_authority import (
    validate_resolution_authority_intent_binding,
)
from ai_context_framework.continuation_resolution_intent import (
    validate_resolution_intent,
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
    _require_timestamp,
    canonical_projection_digest,
)


RESOLUTION_PACKAGE_SCHEMA_VERSION = "acf.continuation.resolution-package.v1"
RESOLUTION_PACKAGE_DOMAIN = "acf.finalize.resolution-package.v1"

RESOLUTION_PACKAGE_FIELDS = (
    "schema_version",
    "task_instance_id",
    "operation_id",
    "lease_id",
    "generation",
    "transaction_epoch",
    "resolution_id",
    "resolution_intent_digest",
    "resolution_manifest_digest",
    "authority_digest",
    "resolution_plan_digest",
    "prepared_workspace_fingerprint",
    "effect_snapshot_digest",
    "reservation_id",
    "package_digest",
    "published_at",
)
RESOLUTION_PACKAGE_DIGEST_FIELDS = (
    "schema_version",
    "task_instance_id",
    "operation_id",
    "lease_id",
    "generation",
    "transaction_epoch",
    "resolution_id",
    "resolution_intent_digest",
    "resolution_manifest_digest",
    "authority_digest",
    "resolution_plan_digest",
    "prepared_workspace_fingerprint",
    "effect_snapshot_digest",
    "reservation_id",
)


def resolution_package_digest(record: Mapping[str, Any]) -> str:
    """Hash the frozen activation-package identity and prerequisite bindings."""

    return canonical_projection_digest(
        RESOLUTION_PACKAGE_DOMAIN,
        record,
        RESOLUTION_PACKAGE_DIGEST_FIELDS,
    )


def validate_resolution_package(record: Mapping[str, Any]) -> dict[str, Any]:
    """Validate one schema-complete resolution package and its self digest."""

    if not isinstance(record, Mapping):
        raise ContinuationCanonicalJsonError("resolution package must be an object")
    _require_exact_fields(
        record,
        RESOLUTION_PACKAGE_FIELDS,
        label="resolution package",
    )
    if record["schema_version"] != RESOLUTION_PACKAGE_SCHEMA_VERSION:
        raise ContinuationCanonicalJsonError(
            "resolution package schema_version is invalid"
        )

    normalized: dict[str, Any] = {
        "schema_version": RESOLUTION_PACKAGE_SCHEMA_VERSION,
        "task_instance_id": _require_safe_identity(
            record["task_instance_id"],
            label="resolution package task_instance_id",
        ),
        "operation_id": _require_safe_identity(
            record["operation_id"], label="resolution package operation_id"
        ),
        "lease_id": _require_safe_identity(
            record["lease_id"], label="resolution package lease_id"
        ),
        "generation": _require_non_negative_integer(
            record["generation"], label="resolution package generation"
        ),
        "transaction_epoch": _require_safe_identity(
            record["transaction_epoch"],
            label="resolution package transaction_epoch",
        ),
        "resolution_id": _require_safe_identity(
            record["resolution_id"], label="resolution package resolution_id"
        ),
        "resolution_intent_digest": _require_digest(
            record["resolution_intent_digest"],
            label="resolution package resolution_intent_digest",
        ),
        "resolution_manifest_digest": _require_digest(
            record["resolution_manifest_digest"],
            label="resolution package resolution_manifest_digest",
        ),
        "authority_digest": _require_digest(
            record["authority_digest"],
            label="resolution package authority_digest",
        ),
        "resolution_plan_digest": _require_digest(
            record["resolution_plan_digest"],
            label="resolution package resolution_plan_digest",
        ),
        "prepared_workspace_fingerprint": _require_digest(
            record["prepared_workspace_fingerprint"],
            label="resolution package prepared_workspace_fingerprint",
        ),
        "effect_snapshot_digest": _require_digest(
            record["effect_snapshot_digest"],
            label="resolution package effect_snapshot_digest",
        ),
        "reservation_id": _require_safe_identity(
            record["reservation_id"], label="resolution package reservation_id"
        ),
        "package_digest": _require_digest(
            record["package_digest"], label="resolution package package_digest"
        ),
        "published_at": _require_timestamp(
            record["published_at"], label="resolution package published_at"
        ),
    }
    if normalized["package_digest"] != resolution_package_digest(normalized):
        raise ContinuationCanonicalJsonError(
            "resolution package package_digest does not match content"
        )
    return normalized


def _validate_expected_context(
    *,
    task_instance_id: Any,
    operation_id: Any,
    lease_id: Any,
    generation: Any,
    transaction_epoch: Any,
    prepared_workspace_fingerprint: Any,
    effect_snapshot_digest: Any,
    reservation_id: Any,
) -> dict[str, Any]:
    return {
        "task_instance_id": _require_safe_identity(
            task_instance_id,
            label="resolution package expected task_instance_id",
        ),
        "operation_id": _require_safe_identity(
            operation_id,
            label="resolution package expected operation_id",
        ),
        "lease_id": _require_safe_identity(
            lease_id,
            label="resolution package expected lease_id",
        ),
        "generation": _require_non_negative_integer(
            generation,
            label="resolution package expected generation",
        ),
        "transaction_epoch": _require_safe_identity(
            transaction_epoch,
            label="resolution package expected transaction_epoch",
        ),
        "prepared_workspace_fingerprint": _require_digest(
            prepared_workspace_fingerprint,
            label="resolution package expected prepared_workspace_fingerprint",
        ),
        "effect_snapshot_digest": _require_digest(
            effect_snapshot_digest,
            label="resolution package expected effect_snapshot_digest",
        ),
        "reservation_id": _require_safe_identity(
            reservation_id,
            label="resolution package expected reservation_id",
        ),
    }


def _validate_resolution_chain(
    intent: Mapping[str, Any],
    authority: Mapping[str, Any],
    plan: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    checked_intent = validate_resolution_intent(intent)
    checked_authority = validate_resolution_authority_intent_binding(
        authority,
        checked_intent,
    )
    checked_plan = validate_resolution_plan_bindings(
        plan,
        checked_intent,
        checked_authority,
    )
    return checked_intent, checked_authority, checked_plan


def validate_resolution_package_bindings(
    package: Mapping[str, Any],
    intent: Mapping[str, Any],
    authority: Mapping[str, Any],
    plan: Mapping[str, Any],
    *,
    task_instance_id: str,
    operation_id: str,
    lease_id: str,
    generation: int,
    transaction_epoch: str,
    prepared_workspace_fingerprint: str,
    effect_snapshot_digest: str,
    reservation_id: str,
) -> dict[str, Any]:
    """Validate the pure copied-field and fresh-context package bindings.

    The authority and plan checks performed here are structural only.  A
    caller must separately establish external authority authenticity and the
    freshness of workspace/effect/reservation observations before publication
    or guard activation.
    """

    checked_package = validate_resolution_package(package)
    checked_intent, checked_authority, checked_plan = _validate_resolution_chain(
        intent,
        authority,
        plan,
    )
    expected = _validate_expected_context(
        task_instance_id=task_instance_id,
        operation_id=operation_id,
        lease_id=lease_id,
        generation=generation,
        transaction_epoch=transaction_epoch,
        prepared_workspace_fingerprint=prepared_workspace_fingerprint,
        effect_snapshot_digest=effect_snapshot_digest,
        reservation_id=reservation_id,
    )

    authority_context_bindings = (
        ("task_instance_id", "task_instance_id"),
        ("operation_id", "operation_id"),
        ("lease_id", "lease_id"),
        ("generation", "generation"),
        ("transaction_epoch", "transaction_epoch"),
        ("workspace_fingerprint", "prepared_workspace_fingerprint"),
        ("effect_snapshot_digest", "effect_snapshot_digest"),
    )
    for authority_field, expected_field in authority_context_bindings:
        if checked_authority[authority_field] != expected[expected_field]:
            raise ContinuationCanonicalJsonError(
                "resolution package context does not match structural authority: "
                f"{authority_field}"
            )

    chain_bindings: dict[str, Any] = {
        **expected,
        "resolution_id": checked_intent["resolution_id"],
        "resolution_intent_digest": checked_intent[
            "resolution_intent_digest"
        ],
        "resolution_manifest_digest": checked_intent[
            "resolution_manifest_digest"
        ],
        "authority_digest": checked_authority["authority_digest"],
        "resolution_plan_digest": checked_plan["resolution_plan_digest"],
    }
    for field, expected_value in chain_bindings.items():
        if checked_package[field] != expected_value:
            raise ContinuationCanonicalJsonError(
                f"resolution package does not match approved chain/context field: {field}"
            )
    return checked_package


def build_resolution_package(
    *,
    intent: Mapping[str, Any],
    authority: Mapping[str, Any],
    plan: Mapping[str, Any],
    task_instance_id: str,
    operation_id: str,
    lease_id: str,
    generation: int,
    transaction_epoch: str,
    prepared_workspace_fingerprint: str,
    effect_snapshot_digest: str,
    reservation_id: str,
    published_at: str,
) -> dict[str, Any]:
    """Build a zero-mutation package from a structurally valid chain/context."""

    checked_intent, checked_authority, checked_plan = _validate_resolution_chain(
        intent,
        authority,
        plan,
    )
    expected = _validate_expected_context(
        task_instance_id=task_instance_id,
        operation_id=operation_id,
        lease_id=lease_id,
        generation=generation,
        transaction_epoch=transaction_epoch,
        prepared_workspace_fingerprint=prepared_workspace_fingerprint,
        effect_snapshot_digest=effect_snapshot_digest,
        reservation_id=reservation_id,
    )
    record: dict[str, Any] = {
        "schema_version": RESOLUTION_PACKAGE_SCHEMA_VERSION,
        **expected,
        "resolution_id": checked_intent["resolution_id"],
        "resolution_intent_digest": checked_intent[
            "resolution_intent_digest"
        ],
        "resolution_manifest_digest": checked_intent[
            "resolution_manifest_digest"
        ],
        "authority_digest": checked_authority["authority_digest"],
        "resolution_plan_digest": checked_plan["resolution_plan_digest"],
        "package_digest": "0" * 64,
        "published_at": published_at,
    }
    record["package_digest"] = resolution_package_digest(record)
    return validate_resolution_package_bindings(
        record,
        checked_intent,
        checked_authority,
        checked_plan,
        **expected,
    )


__all__ = [
    "RESOLUTION_PACKAGE_DIGEST_FIELDS",
    "RESOLUTION_PACKAGE_DOMAIN",
    "RESOLUTION_PACKAGE_FIELDS",
    "RESOLUTION_PACKAGE_SCHEMA_VERSION",
    "build_resolution_package",
    "resolution_package_digest",
    "validate_resolution_package",
    "validate_resolution_package_bindings",
]
