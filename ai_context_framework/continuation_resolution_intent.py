"""Dependency-light Protocol v2 unsigned resolution-intent contracts.

The resolution intent is the first immutable artifact in the resolution
chain.  It binds the exact six canonical targets, their original and current
images, and the proposed mixed dispositions before any external authority,
plan, package, guard activation, or business write exists.

This module intentionally performs no I/O, workspace sampling, locking,
authority verification, publication, or command registration.  It depends
only on the frozen canonical transaction primitives so later adapters can
preserve the façade/patch seams without importing command modules back into a
foundation.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping

from ai_context_framework.continuation_transaction_contracts import (
    ContinuationCanonicalJsonError,
    _require_digest,
    _require_exact_fields,
    _require_safe_identity,
    _require_safe_locator,
    _require_timestamp,
    canonical_json_bytes,
    canonical_projection_digest,
)


RESOLUTION_INTENT_SCHEMA_VERSION = "acf.continuation.resolution-intent.v1"
RESOLUTION_MANIFEST_DOMAIN = "acf.finalize.resolution-manifest.v1"
RESOLUTION_INTENT_DOMAIN = "acf.finalize.resolution-intent.v1"

RESOLUTION_INTENT_FIELDS = (
    "schema_version",
    "operation_id",
    "resolution_id",
    "original_plan_digest",
    "mode",
    "targets",
    "resolution_manifest_digest",
    "resolution_intent_digest",
    "published_at",
)
RESOLUTION_MANIFEST_FIELDS = (
    "schema_version",
    "operation_id",
    "resolution_id",
    "targets",
)
RESOLUTION_INTENT_DIGEST_FIELDS = (
    "schema_version",
    "operation_id",
    "resolution_id",
    "original_plan_digest",
    "mode",
    "targets",
    "resolution_manifest_digest",
)
RESOLUTION_TARGET_FIELDS = (
    "ordinal",
    "logical_target",
    "original_before_state",
    "original_before_digest",
    "original_before_blob_locator",
    "original_after_state",
    "original_after_digest",
    "original_after_blob_locator",
    "disposition",
    "resolution_state",
    "resolution_digest",
    "resolution_blob_locator",
    "resolution_current_state",
    "resolution_current_digest",
    "resolution_current_blob_locator",
)
RESOLUTION_TARGET_LAYOUT = (
    "state.json",
    "rounds.json",
    "workspace.json",
    "last_run.json",
    "coordination.json",
    "lease.json",
)
RESOLUTION_MODES = frozenset(
    {
        "preserve_current_workspace_and_release_to_reconciling",
        "restore_original_before",
        "apply_explicit_resolution_after",
    }
)
RESOLUTION_DISPOSITIONS = frozenset(
    {"preserve_current", "restore_before", "apply_resolution_after"}
)


def resolution_manifest_digest(record: Mapping[str, Any]) -> str:
    """Hash the canonical six-target manifest before intent/authority fields."""

    return canonical_projection_digest(
        RESOLUTION_MANIFEST_DOMAIN,
        record,
        RESOLUTION_MANIFEST_FIELDS,
    )


def resolution_intent_digest(record: Mapping[str, Any]) -> str:
    """Hash the unsigned intent after binding its manifest digest."""

    return canonical_projection_digest(
        RESOLUTION_INTENT_DOMAIN,
        record,
        RESOLUTION_INTENT_DIGEST_FIELDS,
    )


def _require_state_evidence(
    *,
    state: Any,
    digest: Any,
    locator: Any,
    label: str,
    require_locator_when_present: bool,
) -> tuple[str, str | None, str | None]:
    if not isinstance(state, str) or state not in {"present", "absent"}:
        raise ContinuationCanonicalJsonError(
            f"{label} state must be present or absent"
        )
    if state == "absent":
        if digest is not None or locator is not None:
            raise ContinuationCanonicalJsonError(
                f"{label} absent state requires null digest and locator"
            )
        return "absent", None, None

    checked_digest = _require_digest(digest, label=f"{label} digest")
    if locator is None:
        if require_locator_when_present:
            raise ContinuationCanonicalJsonError(
                f"{label} present state requires a blob locator"
            )
        checked_locator = None
    else:
        checked_locator = _require_safe_locator(locator, label=f"{label} blob locator")
    return "present", checked_digest, checked_locator


def _validate_resolution_target(
    target: Any,
    *,
    ordinal: int,
    logical_target: str,
) -> dict[str, Any]:
    label = f"resolution intent target {ordinal}"
    if not isinstance(target, Mapping):
        raise ContinuationCanonicalJsonError(f"{label} must be an object")
    _require_exact_fields(target, RESOLUTION_TARGET_FIELDS, label=label)
    if type(target["ordinal"]) is not int or target["ordinal"] != ordinal:
        raise ContinuationCanonicalJsonError(f"{label} ordinal is invalid")
    if target["logical_target"] != logical_target:
        raise ContinuationCanonicalJsonError(f"{label} logical_target is invalid")

    original_before = _require_state_evidence(
        state=target["original_before_state"],
        digest=target["original_before_digest"],
        locator=target["original_before_blob_locator"],
        label=f"{label} original before",
        require_locator_when_present=True,
    )
    original_after = _require_state_evidence(
        state=target["original_after_state"],
        digest=target["original_after_digest"],
        locator=target["original_after_blob_locator"],
        label=f"{label} original after",
        require_locator_when_present=False,
    )
    if original_after[0] == "present" and original_after[2] is None:
        if (
            original_before[0] != "present"
            or original_after[1] != original_before[1]
        ):
            raise ContinuationCanonicalJsonError(
                f"{label} original present after without a blob locator must preserve the before image"
            )

    resolution_current = _require_state_evidence(
        state=target["resolution_current_state"],
        digest=target["resolution_current_digest"],
        locator=target["resolution_current_blob_locator"],
        label=f"{label} resolution current",
        require_locator_when_present=True,
    )

    disposition = target["disposition"]
    if not isinstance(disposition, str) or disposition not in RESOLUTION_DISPOSITIONS:
        raise ContinuationCanonicalJsonError(f"{label} disposition is invalid")

    resolution_state = target["resolution_state"]
    resolution_digest = target["resolution_digest"]
    resolution_locator = target["resolution_blob_locator"]
    if disposition == "preserve_current":
        if (
            resolution_state != "preserve"
            or resolution_digest is not None
            or resolution_locator is not None
        ):
            raise ContinuationCanonicalJsonError(
                f"{label} preserve_current requires preserve state and null resolution evidence"
            )
        normalized_resolution = ("preserve", None, None)
    else:
        normalized_resolution = _require_state_evidence(
            state=resolution_state,
            digest=resolution_digest,
            locator=resolution_locator,
            label=f"{label} resolution after",
            require_locator_when_present=True,
        )
        if disposition == "restore_before" and normalized_resolution != original_before:
            raise ContinuationCanonicalJsonError(
                f"{label} restore_before must exactly reproduce the original before image"
            )

    return {
        "ordinal": ordinal,
        "logical_target": logical_target,
        "original_before_state": original_before[0],
        "original_before_digest": original_before[1],
        "original_before_blob_locator": original_before[2],
        "original_after_state": original_after[0],
        "original_after_digest": original_after[1],
        "original_after_blob_locator": original_after[2],
        "disposition": str(disposition),
        "resolution_state": normalized_resolution[0],
        "resolution_digest": normalized_resolution[1],
        "resolution_blob_locator": normalized_resolution[2],
        "resolution_current_state": resolution_current[0],
        "resolution_current_digest": resolution_current[1],
        "resolution_current_blob_locator": resolution_current[2],
    }


def _validate_resolution_targets(
    targets: Any,
    *,
    mode: str,
) -> list[dict[str, Any]]:
    if not isinstance(targets, list) or len(targets) != len(RESOLUTION_TARGET_LAYOUT):
        raise ContinuationCanonicalJsonError(
            "resolution intent targets must contain exactly six items"
        )
    normalized = [
        _validate_resolution_target(
            targets[ordinal],
            ordinal=ordinal,
            logical_target=logical_target,
        )
        for ordinal, logical_target in enumerate(RESOLUTION_TARGET_LAYOUT)
    ]
    if len({canonical_json_bytes(target) for target in normalized}) != len(normalized):
        raise ContinuationCanonicalJsonError(
            "resolution intent targets must be unique"
        )
    if mode == "restore_original_before" and any(
        target["disposition"] != "restore_before" for target in normalized
    ):
        raise ContinuationCanonicalJsonError(
            "restore_original_before requires restore_before for every target"
        )
    return normalized


def validate_resolution_intent(record: Mapping[str, Any]) -> dict[str, Any]:
    """Validate one schema-complete unsigned resolution intent and both digests."""

    if not isinstance(record, Mapping):
        raise ContinuationCanonicalJsonError("resolution intent must be an object")
    _require_exact_fields(record, RESOLUTION_INTENT_FIELDS, label="resolution intent")
    if record["schema_version"] != RESOLUTION_INTENT_SCHEMA_VERSION:
        raise ContinuationCanonicalJsonError(
            "resolution intent schema_version is invalid"
        )
    operation_id = _require_safe_identity(
        record["operation_id"], label="resolution intent operation_id"
    )
    resolution_id = _require_safe_identity(
        record["resolution_id"], label="resolution intent resolution_id"
    )
    original_plan_digest = _require_digest(
        record["original_plan_digest"],
        label="resolution intent original_plan_digest",
    )
    mode = record["mode"]
    if not isinstance(mode, str) or mode not in RESOLUTION_MODES:
        raise ContinuationCanonicalJsonError("resolution intent mode is invalid")
    targets = _validate_resolution_targets(record["targets"], mode=str(mode))
    published_at = _require_timestamp(
        record["published_at"], label="resolution intent published_at"
    )

    normalized: dict[str, Any] = {
        "schema_version": RESOLUTION_INTENT_SCHEMA_VERSION,
        "operation_id": operation_id,
        "resolution_id": resolution_id,
        "original_plan_digest": original_plan_digest,
        "mode": mode,
        "targets": targets,
        "resolution_manifest_digest": _require_digest(
            record["resolution_manifest_digest"],
            label="resolution_manifest_digest",
        ),
        "resolution_intent_digest": _require_digest(
            record["resolution_intent_digest"],
            label="resolution_intent_digest",
        ),
        "published_at": published_at,
    }
    if normalized["resolution_manifest_digest"] != resolution_manifest_digest(
        normalized
    ):
        raise ContinuationCanonicalJsonError(
            "resolution_manifest_digest does not match the target manifest"
        )
    if normalized["resolution_intent_digest"] != resolution_intent_digest(normalized):
        raise ContinuationCanonicalJsonError(
            "resolution_intent_digest does not match the unsigned intent"
        )
    return normalized


def build_resolution_intent(
    *,
    operation_id: str,
    resolution_id: str,
    original_plan_digest: str,
    mode: str,
    targets: Iterable[Mapping[str, Any]],
    published_at: str,
) -> dict[str, Any]:
    """Build and validate the frozen unsigned intent without mutating inputs."""

    detached_targets: list[dict[str, Any]] = []
    for target in targets:
        if not isinstance(target, Mapping):
            raise ContinuationCanonicalJsonError(
                "resolution intent builder targets must contain objects"
            )
        detached_targets.append(dict(target))

    record: dict[str, Any] = {
        "schema_version": RESOLUTION_INTENT_SCHEMA_VERSION,
        "operation_id": operation_id,
        "resolution_id": resolution_id,
        "original_plan_digest": original_plan_digest,
        "mode": mode,
        "targets": detached_targets,
        "resolution_manifest_digest": "0" * 64,
        "resolution_intent_digest": "0" * 64,
        "published_at": published_at,
    }
    # Validate and detach every target before computing either digest.  The
    # manifest digest is deliberately first and becomes an input to the intent
    # digest, preserving the frozen acyclic resolution chain.
    record["targets"] = _validate_resolution_targets(
        record["targets"], mode=mode
    )
    record["resolution_manifest_digest"] = resolution_manifest_digest(record)
    record["resolution_intent_digest"] = resolution_intent_digest(record)
    return validate_resolution_intent(record)


__all__ = [
    "RESOLUTION_DISPOSITIONS",
    "RESOLUTION_INTENT_DIGEST_FIELDS",
    "RESOLUTION_INTENT_DOMAIN",
    "RESOLUTION_INTENT_FIELDS",
    "RESOLUTION_INTENT_SCHEMA_VERSION",
    "RESOLUTION_MANIFEST_DOMAIN",
    "RESOLUTION_MANIFEST_FIELDS",
    "RESOLUTION_MODES",
    "RESOLUTION_TARGET_FIELDS",
    "RESOLUTION_TARGET_LAYOUT",
    "build_resolution_intent",
    "resolution_intent_digest",
    "resolution_manifest_digest",
    "validate_resolution_intent",
]
