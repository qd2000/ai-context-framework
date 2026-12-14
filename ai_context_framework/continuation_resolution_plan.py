"""Dependency-light pure contracts for immutable resolution plans.

A resolution plan is created only after an unsigned resolution intent and a
structurally valid resolution authority exist.  It copies the intent's exact
semantic payload, binds the authority record identity, and adds its own
domain-separated digest.  Structural validation here deliberately does not
prove external authority authenticity or grant write authority.

This module performs no I/O, locking, publication, workspace sampling,
cryptographic verification, command registration, guard activation, or
business writes.
"""

from __future__ import annotations

from typing import Any, Mapping

from ai_context_framework.continuation_resolution_authority import (
    validate_resolution_authority_intent_binding,
)
from ai_context_framework.continuation_resolution_intent import (
    RESOLUTION_INTENT_SCHEMA_VERSION,
    validate_resolution_intent,
)
from ai_context_framework.continuation_transaction_contracts import (
    ContinuationCanonicalJsonError,
    _require_digest,
    _require_exact_fields,
    _require_timestamp,
    canonical_projection_digest,
)


RESOLUTION_PLAN_SCHEMA_VERSION = "acf.continuation.resolution-plan.v1"
RESOLUTION_PLAN_DOMAIN = "acf.finalize.resolution-plan.v1"

RESOLUTION_PLAN_FIELDS = (
    "schema_version",
    "operation_id",
    "resolution_id",
    "original_plan_digest",
    "mode",
    "targets",
    "resolution_manifest_digest",
    "resolution_intent_digest",
    "published_at",
    "authority_digest",
    "resolution_plan_digest",
)
RESOLUTION_PLAN_DIGEST_FIELDS = (
    "schema_version",
    "operation_id",
    "resolution_id",
    "original_plan_digest",
    "mode",
    "targets",
    "resolution_manifest_digest",
    "resolution_intent_digest",
    "authority_digest",
)
RESOLUTION_PLAN_INTENT_BINDING_FIELDS = (
    "operation_id",
    "resolution_id",
    "original_plan_digest",
    "mode",
    "targets",
    "resolution_manifest_digest",
    "resolution_intent_digest",
)


def resolution_plan_digest(record: Mapping[str, Any]) -> str:
    """Hash the frozen intent copy plus the structural authority identity."""

    return canonical_projection_digest(
        RESOLUTION_PLAN_DOMAIN,
        record,
        RESOLUTION_PLAN_DIGEST_FIELDS,
    )


def _intent_projection_from_plan(record: Mapping[str, Any]) -> dict[str, Any]:
    """Build the exact intent-shaped payload used to validate plan semantics."""

    return {
        "schema_version": RESOLUTION_INTENT_SCHEMA_VERSION,
        "operation_id": record["operation_id"],
        "resolution_id": record["resolution_id"],
        "original_plan_digest": record["original_plan_digest"],
        "mode": record["mode"],
        "targets": record["targets"],
        "resolution_manifest_digest": record["resolution_manifest_digest"],
        "resolution_intent_digest": record["resolution_intent_digest"],
        # The plan owns a distinct publication timestamp.  Intent validation
        # only needs a valid timestamp because published_at is excluded from
        # both the manifest and intent digests.
        "published_at": record["published_at"],
    }


def validate_resolution_plan(record: Mapping[str, Any]) -> dict[str, Any]:
    """Validate one schema-complete resolution plan and its self digest."""

    if not isinstance(record, Mapping):
        raise ContinuationCanonicalJsonError("resolution plan must be an object")
    _require_exact_fields(record, RESOLUTION_PLAN_FIELDS, label="resolution plan")
    if record["schema_version"] != RESOLUTION_PLAN_SCHEMA_VERSION:
        raise ContinuationCanonicalJsonError(
            "resolution plan schema_version is invalid"
        )

    checked_intent = validate_resolution_intent(
        _intent_projection_from_plan(record)
    )
    normalized: dict[str, Any] = {
        "schema_version": RESOLUTION_PLAN_SCHEMA_VERSION,
        "operation_id": checked_intent["operation_id"],
        "resolution_id": checked_intent["resolution_id"],
        "original_plan_digest": checked_intent["original_plan_digest"],
        "mode": checked_intent["mode"],
        "targets": checked_intent["targets"],
        "resolution_manifest_digest": checked_intent[
            "resolution_manifest_digest"
        ],
        "resolution_intent_digest": checked_intent[
            "resolution_intent_digest"
        ],
        "published_at": _require_timestamp(
            record["published_at"], label="resolution plan published_at"
        ),
        "authority_digest": _require_digest(
            record["authority_digest"], label="resolution plan authority_digest"
        ),
        "resolution_plan_digest": _require_digest(
            record["resolution_plan_digest"],
            label="resolution plan resolution_plan_digest",
        ),
    }
    if normalized["resolution_plan_digest"] != resolution_plan_digest(normalized):
        raise ContinuationCanonicalJsonError(
            "resolution plan resolution_plan_digest does not match content"
        )
    return normalized


def validate_resolution_plan_bindings(
    plan: Mapping[str, Any],
    intent: Mapping[str, Any],
    authority: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate copied intent fields and the structural authority digest.

    The authority validator used here proves only structural/self-digest
    validity and its binding to the intent.  External authenticity remains a
    separate runtime gate.
    """

    checked_plan = validate_resolution_plan(plan)
    checked_intent = validate_resolution_intent(intent)
    checked_authority = validate_resolution_authority_intent_binding(
        authority,
        checked_intent,
    )

    for field in RESOLUTION_PLAN_INTENT_BINDING_FIELDS:
        if checked_plan[field] != checked_intent[field]:
            raise ContinuationCanonicalJsonError(
                f"resolution plan does not copy approved intent field: {field}"
            )
    if checked_plan["authority_digest"] != checked_authority["authority_digest"]:
        raise ContinuationCanonicalJsonError(
            "resolution plan authority_digest does not match the structural authority"
        )
    return checked_plan


def build_resolution_plan(
    *,
    intent: Mapping[str, Any],
    authority: Mapping[str, Any],
    published_at: str,
) -> dict[str, Any]:
    """Build a zero-mutation plan from a validated intent and authority record."""

    checked_intent = validate_resolution_intent(intent)
    checked_authority = validate_resolution_authority_intent_binding(
        authority,
        checked_intent,
    )
    record: dict[str, Any] = {
        "schema_version": RESOLUTION_PLAN_SCHEMA_VERSION,
        "operation_id": checked_intent["operation_id"],
        "resolution_id": checked_intent["resolution_id"],
        "original_plan_digest": checked_intent["original_plan_digest"],
        "mode": checked_intent["mode"],
        "targets": [dict(target) for target in checked_intent["targets"]],
        "resolution_manifest_digest": checked_intent[
            "resolution_manifest_digest"
        ],
        "resolution_intent_digest": checked_intent[
            "resolution_intent_digest"
        ],
        "published_at": published_at,
        "authority_digest": checked_authority["authority_digest"],
        "resolution_plan_digest": "0" * 64,
    }
    record["resolution_plan_digest"] = resolution_plan_digest(record)
    return validate_resolution_plan_bindings(record, checked_intent, checked_authority)


__all__ = [
    "RESOLUTION_PLAN_DIGEST_FIELDS",
    "RESOLUTION_PLAN_DOMAIN",
    "RESOLUTION_PLAN_FIELDS",
    "RESOLUTION_PLAN_INTENT_BINDING_FIELDS",
    "RESOLUTION_PLAN_SCHEMA_VERSION",
    "build_resolution_plan",
    "resolution_plan_digest",
    "validate_resolution_plan",
    "validate_resolution_plan_bindings",
]
