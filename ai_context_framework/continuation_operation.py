"""Dependency-light Continuation operation and caller-request contracts.

This module owns deterministic finalize-scope and operation identity derivation
plus pure caller-request payload and envelope validation. It depends only on
the shared canonical contracts so operation/query code can reuse the same
frozen contracts without importing the transaction facade.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from ai_context_framework.continuation_transaction_contracts import (
    CLEANUP_INTENT_SOURCE_FIELDS,
    ContinuationCasConflict,
    ContinuationCanonicalJsonError,
    ContinuationIdempotencyConflict,
    ContinuationImmutableConflict,
    ContinuationLookupIncomplete,
    ContinuationRequestInvalid,
    _EXPECTED_HEAD_RE,
    _WINDOWS_RESERVED_BASENAMES,
    _require_digest,
    _require_exact_fields,
    _require_identity,
    _require_non_negative_integer,
    _require_safe_identity,
    _require_safe_locator,
    _require_timestamp,
    _validate_cleanup_intent_source,
    _validate_guard_cancellation_pointer,
    _validate_nullable_digest,
    _validate_nullable_safe_identity,
    canonical_domain_digest,
    canonical_excluding_digest,
    canonical_json_bytes,
    canonical_projection_digest,
    validate_transaction_package,
)


FINALIZE_SCOPE_DOMAIN = "acf.finalize.scope.v1"
FINALIZE_OPERATION_DOMAIN = "acf.finalize.operation.v1"
FINALIZE_REQUEST_DOMAIN = "acf.finalize.request.v1"
TERMINAL_RECEIPT_DOMAIN = "acf.finalize.receipt.v1"
CANONICAL_RESULT_DOMAIN = "acf.finalize.result.v1"

REQUEST_PAYLOAD_FIELDS = (
    "schema_version",
    "task_instance_id",
    "task_id",
    "client_request_id",
    "lease_id",
    "generation",
    "expected_head",
    "mode",
    "checkpoint",
)
REQUEST_PAYLOAD_SCHEMA_VERSION = "acf.continuation.request-payload.v1"
CALLER_REQUEST_ENVELOPE_SCHEMA_VERSION = "acf.continuation.caller-request-envelope.v1"
CALLER_REQUEST_ENVELOPE_FIELDS = (
    "schema_version",
    "payload",
    "request_digest",
    "canonical_request_bytes_b64",
    "finalize_scope_id",
    "operation_id",
    "request_file_locator",
    "persisted_at",
)
TERMINAL_RECEIPT_SCHEMA_VERSION = "acf.continuation.terminal-receipt.v1"
TERMINAL_RECEIPT_RECORD_FIELDS = (
    "schema_version",
    "operation_id",
    "finalize_scope_id",
    "task_instance_id",
    "client_request_id",
    "request_digest",
    "lease_id",
    "generation",
    "transaction_epoch",
    "terminal_outcome",
    "business_committed",
    "domain_outcome",
    "original_plan_digest",
    "effective_plan_kind",
    "effective_plan_digest",
    "resolution_id",
    "resolution_authority_digest",
    "canonical_result_digest",
    "cleanup_intent_digest",
    "receipt_digest",
    "published_at",
    "resolution_package_digest",
    "effective_resolution_authority_digest",
    "resolution_reauthorization_digests",
    "initial_guard_cancellation",
)
TERMINAL_RECEIPT_RESULT_FIELDS = (
    "schema_version",
    "operation_id",
    "finalize_scope_id",
    "task_instance_id",
    "client_request_id",
    "request_digest",
    "lease_id",
    "generation",
    "transaction_epoch",
    "terminal_outcome",
    "business_committed",
    "domain_outcome",
    "original_plan_digest",
    "effective_plan_kind",
    "effective_plan_digest",
    "resolution_id",
    "resolution_authority_digest",
    "cleanup_intent_digest",
    "resolution_package_digest",
    "effective_resolution_authority_digest",
    "resolution_reauthorization_digests",
    "initial_guard_cancellation",
)
TERMINAL_RECEIPT_COMMITTED_OUTCOMES = frozenset(
    {"released_to_running_handoff", "released_to_reconciling"}
)
TERMINAL_RECEIPT_ABORTED_OUTCOMES = frozenset(
    {
        "owner_authorized_abort",
        "abandoned_before_guard",
        "resolution_restored_original_before",
        "externally_cancelled_guard_publication",
    }
)
CLEANUP_INTENT_FIELDS = (
    "task_instance_id", "operation_id", "lease_id", "generation",
    "transaction_epoch", "owner_context_id", "owner_context_digest", "runner_id",
    "handoff_obligation_id", "handoff_payload_digest", "handoff_payload_locator",
)
CLEANUP_RECORD_FIELDS = (
    "schema_version", *CLEANUP_INTENT_FIELDS, "terminal_receipt_digest",
    "cleanup_intent_digest", "handoff_ack_digest", "cleanup_revision", "state",
    "index_state", "handoff_state", "warning", "updated_at",
)
CHECKPOINT_PAYLOAD_SCHEMA_VERSION = "acf.continuation.checkpoint-payload.v1"
CHECKPOINT_PAYLOAD_FIELDS = (
    "schema_version",
    "status",
    "stage",
    "next_action",
    "completed",
    "constraints",
    "supersede_constraints",
    "evidence_refs",
    "open_questions",
    "resolve_open_questions",
    "plan_refs",
    "verification",
)
CHECKPOINT_TEXT_LIST_FIELDS = (
    "completed",
    "constraints",
    "supersede_constraints",
    "evidence_refs",
    "open_questions",
    "resolve_open_questions",
    "plan_refs",
    "verification",
)
_CHECKPOINT_STATUSES = {"running", "waiting_external", "reconciling"}
_SAFE_LOCATOR_IDENTITY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,255}$")


def finalize_scope_id(*, task_instance_id: str, lease_id: str, generation: int) -> str:
    return canonical_domain_digest(
        FINALIZE_SCOPE_DOMAIN,
        {
            "task_instance_id": task_instance_id,
            "lease_id": lease_id,
            "generation": generation,
            "kind": "finalize-handoff",
        },
    )


def operation_id(
    *,
    task_instance_id: str,
    lease_id: str,
    generation: int,
    client_request_id: str,
) -> str:
    return canonical_domain_digest(
        FINALIZE_OPERATION_DOMAIN,
        {
            "task_instance_id": task_instance_id,
            "lease_id": lease_id,
            "generation": generation,
            "client_request_id": client_request_id,
        },
    )


def terminal_receipt_digest(record: Mapping[str, Any]) -> str:
    return canonical_excluding_digest(
        TERMINAL_RECEIPT_DOMAIN,
        record,
        ("receipt_digest", "published_at"),
    )


def canonical_result_digest(record: Mapping[str, Any]) -> str:
    """Return the frozen business/domain result digest for a terminal receipt."""

    return canonical_projection_digest(
        CANONICAL_RESULT_DOMAIN,
        record,
        TERMINAL_RECEIPT_RESULT_FIELDS,
    )


def terminal_receipt_locator(operation_id_value: str) -> str:
    """Return the stable task-runtime locator for one terminal receipt."""

    _require_safe_identity(operation_id_value, label="operation_id")
    return f"receipts/{operation_id_value}.json"


def cleanup_intent_digest(record: Mapping[str, Any]) -> str:
    """Hash the frozen flat responsibility projection, without receipt/progress."""

    return canonical_projection_digest(
        "acf.finalize.cleanup-intent.v1", record, CLEANUP_INTENT_FIELDS
    )


def validate_terminal_cleanup(record: Mapping[str, Any]) -> dict[str, Any]:
    """Validate the exact cleanup observation without granting cleanup authority."""

    if not isinstance(record, Mapping):
        raise ContinuationCanonicalJsonError("cleanup must be an object")
    _require_exact_fields(record, CLEANUP_RECORD_FIELDS, label="cleanup")
    if record["schema_version"] != "acf.continuation.cleanup.v1":
        raise ContinuationCanonicalJsonError("cleanup schema_version is invalid")
    for field in ("task_instance_id", "operation_id", "lease_id", "transaction_epoch"):
        _require_safe_identity(record[field], label=field)
    for field in ("generation", "cleanup_revision"):
        _require_non_negative_integer(record[field], label=field)
    _validate_cleanup_intent_source({
        field: record[field] for field in CLEANUP_INTENT_SOURCE_FIELDS
    })
    _require_digest(record["terminal_receipt_digest"], label="terminal_receipt_digest")
    _validate_nullable_digest(record["handoff_ack_digest"], label="handoff_ack_digest")
    _require_timestamp(record["updated_at"], label="cleanup updated_at")
    if (record["owner_context_id"] is None) != (record["owner_context_digest"] is None):
        raise ContinuationCanonicalJsonError("cleanup owner context identity is incomplete")
    handoff = [record[field] for field in (
        "handoff_obligation_id", "handoff_payload_digest", "handoff_payload_locator"
    )]
    if any(value is not None for value in handoff) and any(value is None for value in handoff):
        raise ContinuationCanonicalJsonError("cleanup handoff identity is incomplete")
    for field, allowed in (
        ("state", {"not_started", "pending", "completed", "warning", "not_required"}),
        ("index_state", {"not_started", "pending", "completed", "warning", "not_required"}),
        ("handoff_state", {"not_started", "pending", "acknowledged", "warning", "not_required"}),
    ):
        if not isinstance(record[field], str) or record[field] not in allowed:
            raise ContinuationCanonicalJsonError(f"cleanup {field} is invalid")
    if record["handoff_state"] in {"pending", "acknowledged"} and handoff[0] is None:
        raise ContinuationCanonicalJsonError("cleanup handoff responsibility is missing")
    if record["handoff_state"] == "acknowledged" and record["handoff_ack_digest"] is None:
        raise ContinuationCanonicalJsonError("cleanup handoff acknowledgement is missing")
    terminal_states = {
        "completed": ({"completed", "not_required"}, {"acknowledged", "not_required"}),
        "warning": ({"completed", "warning", "not_required"}, {"acknowledged", "warning", "not_required"}),
        "not_required": ({"not_required"}, {"not_required"}),
    }
    if record["state"] in terminal_states:
        index_states, handoff_states = terminal_states[record["state"]]
        if record["index_state"] not in index_states or record["handoff_state"] not in handoff_states:
            raise ContinuationCanonicalJsonError("cleanup obligations are not terminal")
    warning = record["warning"]
    if warning is not None and (
        not isinstance(warning, str)
        or re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", warning) is None
    ):
        raise ContinuationCanonicalJsonError("cleanup warning is invalid")
    if cleanup_intent_digest(record) != record["cleanup_intent_digest"]:
        raise ContinuationCanonicalJsonError("cleanup intent digest does not match responsibility")
    return dict(record)


def validate_terminal_receipt(record: Mapping[str, Any]) -> dict[str, Any]:
    """Validate one immutable historical terminal authority record."""

    if not isinstance(record, Mapping):
        raise ContinuationCanonicalJsonError("terminal receipt must be an object")
    _require_exact_fields(record, TERMINAL_RECEIPT_RECORD_FIELDS, label="terminal receipt")
    if record["schema_version"] != TERMINAL_RECEIPT_SCHEMA_VERSION:
        raise ContinuationCanonicalJsonError("terminal receipt schema_version is invalid")
    for field in (
        "operation_id",
        "finalize_scope_id",
        "task_instance_id",
        "client_request_id",
        "lease_id",
        "transaction_epoch",
    ):
        _require_safe_identity(record[field], label=field)
    _require_non_negative_integer(record["generation"], label="generation")
    for field in (
        "request_digest",
        "original_plan_digest",
        "effective_plan_digest",
        "canonical_result_digest",
        "cleanup_intent_digest",
        "receipt_digest",
    ):
        _require_digest(record[field], label=field)
    _require_timestamp(record["published_at"], label="terminal receipt published_at")

    terminal_outcome = record["terminal_outcome"]
    if not isinstance(terminal_outcome, str) or terminal_outcome not in {
        "committed",
        "aborted",
    }:
        raise ContinuationCanonicalJsonError("terminal receipt terminal_outcome is invalid")
    if type(record["business_committed"]) is not bool:
        raise ContinuationCanonicalJsonError("terminal receipt business_committed must be a boolean")
    domain_outcome = record["domain_outcome"]
    if not isinstance(domain_outcome, str) or domain_outcome not in (
        TERMINAL_RECEIPT_COMMITTED_OUTCOMES | TERMINAL_RECEIPT_ABORTED_OUTCOMES
    ):
        raise ContinuationCanonicalJsonError("terminal receipt domain_outcome is invalid")
    if terminal_outcome == "committed":
        if record["business_committed"] is not True:
            raise ContinuationCanonicalJsonError(
                "committed terminal receipt requires business_committed=true"
            )
        if domain_outcome not in TERMINAL_RECEIPT_COMMITTED_OUTCOMES:
            raise ContinuationCanonicalJsonError(
                "committed terminal receipt domain_outcome is invalid"
            )
    else:
        if record["business_committed"] is not False:
            raise ContinuationCanonicalJsonError(
                "aborted terminal receipt requires business_committed=false"
            )
        if domain_outcome not in TERMINAL_RECEIPT_ABORTED_OUTCOMES:
            raise ContinuationCanonicalJsonError(
                "aborted terminal receipt domain_outcome is invalid"
            )

    effective_plan_kind = record["effective_plan_kind"]
    if not isinstance(effective_plan_kind, str) or effective_plan_kind not in {
        "original",
        "resolution",
    }:
        raise ContinuationCanonicalJsonError("terminal receipt effective_plan_kind is invalid")
    resolution_id = record["resolution_id"]
    resolution_authority_digest = record["resolution_authority_digest"]
    resolution_package_digest = record["resolution_package_digest"]
    effective_resolution_authority_digest = record[
        "effective_resolution_authority_digest"
    ]
    reauthorization_digests = record["resolution_reauthorization_digests"]
    if not isinstance(reauthorization_digests, list):
        raise ContinuationCanonicalJsonError(
            "terminal receipt resolution_reauthorization_digests must be an array"
        )
    for index, digest in enumerate(reauthorization_digests):
        _require_digest(digest, label=f"resolution_reauthorization_digests[{index}]")
    if len(set(reauthorization_digests)) != len(reauthorization_digests):
        raise ContinuationCanonicalJsonError(
            "terminal receipt resolution_reauthorization_digests must be unique"
        )

    if effective_plan_kind == "original":
        if record["effective_plan_digest"] != record["original_plan_digest"]:
            raise ContinuationCanonicalJsonError(
                "original terminal receipt effective_plan_digest must match original_plan_digest"
            )
        if any(
            value is not None
            for value in (
                resolution_id,
                resolution_authority_digest,
                resolution_package_digest,
                effective_resolution_authority_digest,
            )
        ) or reauthorization_digests:
            raise ContinuationCanonicalJsonError(
                "original terminal receipt cannot carry resolution identity"
            )
    else:
        _require_identity(resolution_id, label="resolution_id")
        _require_digest(
            resolution_authority_digest,
            label="resolution_authority_digest",
        )
        _require_digest(
            resolution_package_digest,
            label="resolution_package_digest",
        )
        _require_digest(
            effective_resolution_authority_digest,
            label="effective_resolution_authority_digest",
        )

    if domain_outcome in {
        "owner_authorized_abort",
        "abandoned_before_guard",
        "externally_cancelled_guard_publication",
    } and effective_plan_kind != "original":
        raise ContinuationCanonicalJsonError(
            f"{domain_outcome} requires effective_plan_kind=original"
        )
    if (
        domain_outcome == "resolution_restored_original_before"
        and effective_plan_kind != "resolution"
    ):
        raise ContinuationCanonicalJsonError(
            "resolution_restored_original_before requires effective_plan_kind=resolution"
        )

    cancellation = _validate_guard_cancellation_pointer(
        record["initial_guard_cancellation"],
        label="terminal receipt initial_guard_cancellation",
    )
    if domain_outcome == "externally_cancelled_guard_publication":
        if cancellation is None:
            raise ContinuationCanonicalJsonError(
                "externally cancelled terminal receipt requires initial_guard_cancellation"
            )
    elif cancellation is not None:
        raise ContinuationCanonicalJsonError(
            "terminal receipt initial_guard_cancellation is only valid for external cancellation"
        )

    if record["canonical_result_digest"] != canonical_result_digest(record):
        raise ContinuationCanonicalJsonError(
            "terminal receipt canonical_result_digest does not match content"
        )
    if record["receipt_digest"] != terminal_receipt_digest(record):
        raise ContinuationCanonicalJsonError(
            "terminal receipt receipt_digest does not match content"
        )
    return dict(record)


def build_terminal_receipt(
    package: Mapping[str, Any],
    *,
    terminal_outcome: str,
    domain_outcome: str,
    published_at: str,
    effective_plan_kind: str = "original",
    effective_plan_digest: str | None = None,
    resolution_id: str | None = None,
    resolution_authority_digest: str | None = None,
    resolution_package_digest: str | None = None,
    effective_resolution_authority_digest: str | None = None,
    resolution_reauthorization_digests: Iterable[str] = (),
    initial_guard_cancellation: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build one schema-complete immutable terminal receipt from its package."""

    package = validate_transaction_package(package)
    if effective_plan_digest is None and effective_plan_kind == "original":
        effective_plan_digest = package["original_plan_digest"]
    cancellation = _validate_guard_cancellation_pointer(
        initial_guard_cancellation,
        label="terminal receipt initial_guard_cancellation",
    )
    record: dict[str, Any] = {
        "schema_version": TERMINAL_RECEIPT_SCHEMA_VERSION,
        "operation_id": package["operation_id"],
        "finalize_scope_id": package["finalize_scope_id"],
        "task_instance_id": package["task_instance_id"],
        "client_request_id": package["client_request_id"],
        "request_digest": package["request_digest"],
        "lease_id": package["lease_id"],
        "generation": package["generation"],
        "transaction_epoch": package["transaction_epoch"],
        "terminal_outcome": terminal_outcome,
        "business_committed": terminal_outcome == "committed",
        "domain_outcome": domain_outcome,
        "original_plan_digest": package["original_plan_digest"],
        "effective_plan_kind": effective_plan_kind,
        "effective_plan_digest": effective_plan_digest,
        "resolution_id": resolution_id,
        "resolution_authority_digest": resolution_authority_digest,
        "cleanup_intent_digest": package["cleanup_intent_source"][
            "cleanup_intent_digest"
        ],
        "published_at": published_at,
        "resolution_package_digest": resolution_package_digest,
        "effective_resolution_authority_digest": (
            effective_resolution_authority_digest
        ),
        "resolution_reauthorization_digests": list(
            resolution_reauthorization_digests
        ),
        "initial_guard_cancellation": cancellation,
    }
    record["canonical_result_digest"] = canonical_result_digest(record)
    record["receipt_digest"] = terminal_receipt_digest(record)
    return validate_terminal_receipt(record)


def validate_terminal_receipt_package_binding(
    receipt: Mapping[str, Any],
    package: Mapping[str, Any],
) -> dict[str, Any]:
    """Prove that one terminal receipt closes the exact immutable package."""

    receipt = validate_terminal_receipt(receipt)
    package = validate_transaction_package(package)
    expected = {
        "operation_id": package["operation_id"],
        "finalize_scope_id": package["finalize_scope_id"],
        "task_instance_id": package["task_instance_id"],
        "client_request_id": package["client_request_id"],
        "request_digest": package["request_digest"],
        "lease_id": package["lease_id"],
        "generation": package["generation"],
        "transaction_epoch": package["transaction_epoch"],
        "original_plan_digest": package["original_plan_digest"],
        "cleanup_intent_digest": package["cleanup_intent_source"][
            "cleanup_intent_digest"
        ],
    }
    for field, value in expected.items():
        if receipt[field] != value:
            raise ContinuationCanonicalJsonError(
                f"terminal receipt {field} does not match transaction package"
            )
    return receipt


def build_terminal_cleanup(
    package: Mapping[str, Any],
    receipt: Mapping[str, Any],
    *,
    updated_at: str,
) -> dict[str, Any]:
    """Freeze exact old responsibility; execution/ack/index repair remain separate."""

    package = validate_transaction_package(package)
    receipt = validate_terminal_receipt_package_binding(receipt, package)
    aborted = receipt["terminal_outcome"] == "aborted"
    if (
        receipt["domain_outcome"] == "released_to_reconciling"
        and package["cleanup_intent_source"]["handoff_obligation_id"] is None
    ):
        raise ContinuationCanonicalJsonError(
            "reconciling receipt lacks exact handoff responsibility"
        )
    record = {
        "schema_version": "acf.continuation.cleanup.v1",
        **{field: package[field] for field in CLEANUP_INTENT_FIELDS[:5]},
        **package["cleanup_intent_source"],
        "terminal_receipt_digest": receipt["receipt_digest"],
        "handoff_ack_digest": None,
        "cleanup_revision": 0,
        "state": "not_required" if aborted else "pending",
        "index_state": "not_required" if aborted else "pending",
        "handoff_state": (
            "not_required"
            if aborted
            or package["cleanup_intent_source"]["handoff_obligation_id"] is None
            else "pending"
        ),
        "warning": None,
        "updated_at": updated_at,
    }
    return validate_terminal_cleanup(record)


def _observe_terminal_reservation_responsibility(
    runtime_root: Path,
    package: Mapping[str, Any],
    *,
    resolve_runtime_locator: Callable[[Path, str], Path],
    decode_canonical_record: Callable[
        [Path, bytes], tuple[Mapping[str, Any], bytes]
    ],
) -> str:
    """Validate the exact terminal reservation/ledger pair without mutation.

    ``operation_owned`` and ``reclaimable`` remain fully charged in the clean
    ledger. A ``released`` tombstone remains durable but its entry is absent
    and no longer contributes to ``held_total_bytes``. Missing records never
    prove that a package-bound reservation was unnecessary.
    """

    package = validate_transaction_package(package)
    _require_safe_identity(package["reservation_id"], label="reservation_id")
    reservation_path = resolve_runtime_locator(
        runtime_root, f"reservations/{package['reservation_id']}.json"
    )
    ledger_path = resolve_runtime_locator(runtime_root, "reservation-ledger.json")
    try:
        reservation_bytes = reservation_path.read_bytes()
    except FileNotFoundError:
        reservation_bytes = None
    try:
        ledger_bytes = ledger_path.read_bytes()
    except FileNotFoundError:
        ledger_bytes = None
    if reservation_bytes is None or ledger_bytes is None:
        raise ContinuationLookupIncomplete(
            "terminal reservation responsibility pair is incomplete"
        )
    reservation, _ = decode_canonical_record(reservation_path, reservation_bytes)
    ledger, _ = decode_canonical_record(ledger_path, ledger_bytes)
    reservation_fields = (
        "schema_version",
        "reservation_id",
        "task_instance_id",
        "client_request_id",
        "operation_id",
        "lease_id",
        "generation",
        "revision",
        "state",
        "reserved_bytes",
        "resolution_extra_bytes",
        "created_at",
        "gc_state",
        "gc_manifest",
        "gc_manifest_digest",
    )
    ledger_fields = (
        "schema_version",
        "task_instance_id",
        "ledger_revision",
        "measured_free_bytes",
        "measurement_digest",
        "held_total_bytes",
        "entries",
        "accounting_state",
        "pending_transition",
        "measurement_locator",
    )
    _require_exact_fields(
        reservation,
        (*reservation_fields, "reservation_digest", "updated_at"),
        label="reservation",
    )
    _require_exact_fields(
        ledger,
        (*ledger_fields, "ledger_digest", "updated_at"),
        label="reservation ledger",
    )
    if reservation["schema_version"] != "acf.continuation.reservation.v1":
        raise ContinuationCanonicalJsonError("terminal reservation schema is invalid")
    if ledger["schema_version"] != "acf.continuation.reservation-ledger.v1":
        raise ContinuationCanonicalJsonError(
            "terminal reservation ledger schema is invalid"
        )
    state = reservation["state"]
    if not isinstance(state, str) or state not in {
        "operation_owned",
        "reclaimable",
        "released",
    }:
        raise ContinuationCanonicalJsonError("terminal reservation state is invalid")
    gc_state = reservation["gc_state"]
    if not isinstance(gc_state, str) or gc_state not in {
        "none",
        "deleting",
        "complete",
    }:
        raise ContinuationCanonicalJsonError(
            "terminal reservation gc_state is invalid"
        )
    manifest = reservation["gc_manifest"]
    if not isinstance(manifest, list):
        raise ContinuationCanonicalJsonError(
            "terminal reservation gc_manifest must be an array"
        )
    validated_manifest = [
        _require_safe_locator(locator, label="gc_manifest locator")
        for locator in manifest
    ]
    if (
        len(set(validated_manifest)) != len(validated_manifest)
        or validated_manifest != sorted(validated_manifest)
    ):
        raise ContinuationCanonicalJsonError(
            "terminal reservation gc_manifest is not unique/sorted"
        )
    if gc_state == "none":
        if (
            state != "operation_owned"
            or manifest != []
            or reservation["gc_manifest_digest"] is not None
        ):
            raise ContinuationCanonicalJsonError(
                "terminal owned reservation GC metadata is invalid"
            )
    else:
        if state == "operation_owned" or (
            state == "released" and gc_state != "complete"
        ):
            raise ContinuationCanonicalJsonError(
                "terminal reservation state conflicts with GC progress"
            )
        _require_digest(
            reservation["gc_manifest_digest"], label="gc_manifest_digest"
        )
        expected_manifest_digest = canonical_projection_digest(
            "acf.finalize.gc-manifest.v1",
            reservation,
            (
                "schema_version",
                "task_instance_id",
                "operation_id",
                "reservation_id",
                "gc_manifest",
            ),
        )
        if reservation["gc_manifest_digest"] != expected_manifest_digest:
            raise ContinuationCanonicalJsonError(
                "terminal reservation gc_manifest_digest conflicts"
            )
    if ledger["accounting_state"] != "clean" or ledger["pending_transition"] is not None:
        raise ContinuationCanonicalJsonError(
            "terminal reservation ledger is not clean"
        )
    for field in (
        "reservation_id",
        "task_instance_id",
        "client_request_id",
        "operation_id",
        "lease_id",
        "generation",
    ):
        if reservation[field] != package[field]:
            raise ContinuationCanonicalJsonError(
                f"terminal reservation {field} does not match package"
            )
    if ledger["task_instance_id"] != package["task_instance_id"]:
        raise ContinuationCanonicalJsonError(
            "terminal reservation ledger task identity conflicts"
        )
    for field in (
        "generation",
        "revision",
        "reserved_bytes",
        "resolution_extra_bytes",
    ):
        _require_non_negative_integer(reservation[field], label=field)
    if (
        reservation["revision"] < 1
        or reservation["reserved_bytes"] != package["storage_reservation_bytes"]
    ):
        raise ContinuationCanonicalJsonError(
            "terminal reservation revision/charge conflicts"
        )
    for field in ("created_at", "updated_at"):
        _require_timestamp(reservation[field], label=field)
    _require_timestamp(ledger["updated_at"], label="ledger updated_at")
    _require_digest(ledger["measurement_digest"], label="measurement_digest")
    if not isinstance(ledger["measurement_locator"], str) or re.fullmatch(
        r"storage-measurements/[A-Za-z0-9_-]+\.json",
        ledger["measurement_locator"],
    ) is None:
        raise ContinuationCanonicalJsonError(
            "ledger measurement locator is invalid"
        )
    for field in ("ledger_revision", "measured_free_bytes", "held_total_bytes"):
        _require_non_negative_integer(ledger[field], label=field)
    for record, domain, fields, digest_field in (
        (
            reservation,
            "acf.finalize.reservation.v1",
            reservation_fields,
            "reservation_digest",
        ),
        (
            ledger,
            "acf.finalize.reservation-ledger.v1",
            ledger_fields,
            "ledger_digest",
        ),
    ):
        _require_digest(record[digest_field], label=digest_field)
        if canonical_projection_digest(domain, record, fields) != record[digest_field]:
            raise ContinuationCanonicalJsonError(
                f"terminal {digest_field} conflicts"
            )
    entries = ledger["entries"]
    if not isinstance(entries, list):
        raise ContinuationCanonicalJsonError(
            "reservation ledger entries must be an array"
        )
    entry_fields = (
        "reservation_id",
        "reservation_revision",
        "state",
        "reserved_bytes",
        "resolution_extra_bytes",
        "reservation_digest",
        "operation_id",
        "client_request_id",
        "lease_id",
        "generation",
    )
    seen: set[str] = set()
    own_entry = None
    total = 0
    for entry in entries:
        if not isinstance(entry, Mapping):
            raise ContinuationCanonicalJsonError(
                "reservation ledger entry must be an object"
            )
        _require_exact_fields(entry, entry_fields, label="reservation ledger entry")
        for field in ("reservation_id", "client_request_id", "lease_id"):
            _require_safe_identity(entry[field], label=field)
        _validate_nullable_safe_identity(entry["operation_id"], label="operation_id")
        _require_digest(entry["reservation_digest"], label="reservation_digest")
        for field in (
            "reservation_revision",
            "generation",
            "reserved_bytes",
            "resolution_extra_bytes",
        ):
            _require_non_negative_integer(entry[field], label=field)
        if (
            entry["reservation_revision"] < 1
            or not isinstance(entry["state"], str)
            or entry["state"] not in {"held", "operation_owned", "reclaimable"}
        ):
            raise ContinuationCanonicalJsonError(
                "reservation ledger entry revision/state is invalid"
            )
        if entry["reservation_id"] in seen:
            raise ContinuationCanonicalJsonError(
                "reservation ledger repeats an identity"
            )
        seen.add(entry["reservation_id"])
        total += entry["reserved_bytes"] + entry["resolution_extra_bytes"]
        if entry["reservation_id"] == reservation["reservation_id"]:
            own_entry = entry
    expected_entry = {
        field: reservation["revision" if field == "reservation_revision" else field]
        for field in entry_fields
    }
    if state == "released":
        exact_accounting = own_entry is None
    else:
        exact_accounting = own_entry == expected_entry
    if not exact_accounting or total != ledger["held_total_bytes"]:
        raise ContinuationCanonicalJsonError(
            "terminal reservation is not exactly fully accounted"
        )
    return state


def _validate_terminal_reservation_responsibility(
    runtime_root: Path,
    package: Mapping[str, Any],
    *,
    observe_terminal_reservation_responsibility: Callable[
        [Path, Mapping[str, Any]], str
    ],
) -> None:
    """Require the pre-GC operation-owned pair used to clear an own guard."""

    if (
        observe_terminal_reservation_responsibility(runtime_root, package)
        != "operation_owned"
    ):
        raise ContinuationCanonicalJsonError(
            "terminal own-guard cleanup requires operation-owned reservation responsibility"
        )


def validate_terminal_receipt_request_binding(
    receipt: Mapping[str, Any],
    envelope: Mapping[str, Any],
) -> dict[str, Any]:
    """Bind a terminal result to the task-instance-wide caller request."""

    receipt = validate_terminal_receipt(receipt)
    envelope = validate_caller_request_envelope(envelope)
    payload = envelope["payload"]
    expected = {
        "operation_id": envelope["operation_id"],
        "finalize_scope_id": envelope["finalize_scope_id"],
        "task_instance_id": payload["task_instance_id"],
        "client_request_id": payload["client_request_id"],
        "request_digest": envelope["request_digest"],
        "lease_id": payload["lease_id"],
        "generation": payload["generation"],
    }
    for field, value in expected.items():
        if receipt[field] != value:
            raise ContinuationCanonicalJsonError(
                f"terminal receipt {field} does not match caller request"
            )
    return receipt


def _publish_terminal_receipt(
    runtime_root: Path,
    record: Mapping[str, Any],
    *,
    resolve_runtime_locator: Callable[[Path, str], Path],
    read_canonical_record: Callable[
        [Path], tuple[Mapping[str, Any], bytes]
    ],
    publish_immutable_bytes: Callable[[Path, bytes], str],
) -> tuple[str, str, dict[str, Any]]:
    """Create or exact-replay one immutable historical terminal receipt."""

    receipt = validate_terminal_receipt(record)
    locator = terminal_receipt_locator(receipt["operation_id"])
    path = resolve_runtime_locator(Path(runtime_root), locator)
    receipt_bytes = canonical_json_bytes(receipt)

    def replay_existing() -> dict[str, Any]:
        try:
            existing_record, existing_bytes = read_canonical_record(path)
            existing = validate_terminal_receipt(existing_record)
        except (ContinuationCasConflict, ContinuationCanonicalJsonError) as exc:
            raise ContinuationImmutableConflict(path) from exc
        expected_existing = dict(receipt)
        expected_existing["published_at"] = existing["published_at"]
        if canonical_json_bytes(expected_existing) != existing_bytes:
            raise ContinuationImmutableConflict(path)
        return existing

    try:
        path.read_bytes()
    except FileNotFoundError:
        try:
            publication = publish_immutable_bytes(path, receipt_bytes)
        except ContinuationImmutableConflict:
            return "replayed", locator, replay_existing()
        if publication == "created":
            return "created", locator, receipt
        return "replayed", locator, replay_existing()
    except OSError as exc:
        raise ContinuationImmutableConflict(path) from exc
    return "replayed", locator, replay_existing()


def caller_request_locator(client_request_id: str) -> str:
    if _SAFE_LOCATOR_IDENTITY_RE.fullmatch(client_request_id) is None:
        raise ContinuationCanonicalJsonError("client_request_id is not a safe locator identity")
    if client_request_id.endswith("."):
        raise ContinuationCanonicalJsonError("client_request_id has a Windows-unsafe trailing dot")
    basename = client_request_id.split(".", 1)[0].upper()
    if basename in _WINDOWS_RESERVED_BASENAMES:
        raise ContinuationCanonicalJsonError("client_request_id is not a safe identity")
    return f"continuation/requests/{client_request_id}.json"


def request_payload_digest(payload: Mapping[str, Any]) -> str:
    _require_exact_fields(payload, REQUEST_PAYLOAD_FIELDS, label="request payload")
    return canonical_projection_digest(
        FINALIZE_REQUEST_DOMAIN,
        payload,
        REQUEST_PAYLOAD_FIELDS,
    )


def _validate_checkpoint_payload(checkpoint: Any) -> None:
    if not isinstance(checkpoint, Mapping):
        raise ContinuationCanonicalJsonError("checkpoint must be an object")
    _require_exact_fields(checkpoint, CHECKPOINT_PAYLOAD_FIELDS, label="checkpoint payload")
    if checkpoint["schema_version"] != CHECKPOINT_PAYLOAD_SCHEMA_VERSION:
        raise ContinuationCanonicalJsonError("checkpoint schema_version is invalid")
    status = checkpoint["status"]
    if status is not None and status not in _CHECKPOINT_STATUSES:
        raise ContinuationCanonicalJsonError("checkpoint status is invalid")
    for field in ("stage", "next_action"):
        value = checkpoint[field]
        if value is None:
            continue
        if not isinstance(value, str) or not value or len(value) > 512:
            raise ContinuationCanonicalJsonError(
                f"checkpoint {field} must be null or a non-empty string up to 512 characters"
            )
    for field in CHECKPOINT_TEXT_LIST_FIELDS:
        value = checkpoint[field]
        if not isinstance(value, list):
            raise ContinuationCanonicalJsonError(f"checkpoint {field} must be an array")
        if len(value) > 64:
            raise ContinuationCanonicalJsonError(f"checkpoint {field} exceeds 64 items")
        for item in value:
            if not isinstance(item, str) or not item or len(item) > 4096:
                raise ContinuationCanonicalJsonError(
                    f"checkpoint {field} items must be non-empty strings up to 4096 characters"
                )
        if len(set(value)) != len(value):
            raise ContinuationCanonicalJsonError(f"checkpoint {field} items must be unique strings")


def _validate_request_payload(payload: Mapping[str, Any]) -> None:
    _require_exact_fields(payload, REQUEST_PAYLOAD_FIELDS, label="request payload")
    if payload["schema_version"] != REQUEST_PAYLOAD_SCHEMA_VERSION:
        raise ContinuationCanonicalJsonError("request payload schema_version is invalid")
    _require_safe_identity(payload["task_instance_id"], label="task_instance_id")
    _require_safe_identity(payload["task_id"], label="task_id")
    _require_safe_identity(payload["client_request_id"], label="client_request_id")
    _require_safe_identity(payload["lease_id"], label="lease_id")
    generation = payload["generation"]
    if type(generation) is not int or generation < 0:
        raise ContinuationCanonicalJsonError("generation must be a non-negative integer")
    expected_head = payload["expected_head"]
    if not isinstance(expected_head, str) or _EXPECTED_HEAD_RE.fullmatch(expected_head) is None:
        raise ContinuationCanonicalJsonError("expected_head must be lowercase 40-64 hex")
    if payload["mode"] != "handoff":
        raise ContinuationCanonicalJsonError("Protocol v2 caller request mode must be handoff")
    _validate_checkpoint_payload(payload["checkpoint"])


def build_caller_request_envelope(
    payload: Mapping[str, Any],
    *,
    persisted_at: str,
) -> dict[str, Any]:
    """Build the frozen task-instance-wide caller-request binding.

    The caller must already hold the task state lock and supply a normalized,
    schema-validated handoff payload.  This helper rechecks the exact top-level
    payload field set and all deterministic request/scope/operation identities
    before any durable publication.
    """

    if not isinstance(persisted_at, str) or not persisted_at:
        raise ContinuationRequestInvalid("caller-request persisted_at must be a non-empty string")
    payload_copy = dict(payload)
    try:
        _require_timestamp(persisted_at, label="caller-request persisted_at")
        _validate_request_payload(payload_copy)
        task_instance_id = payload_copy["task_instance_id"]
        lease_id = payload_copy["lease_id"]
        generation = payload_copy["generation"]
        client_request_id = payload_copy["client_request_id"]
        request_digest = request_payload_digest(payload_copy)
        canonical_request_bytes = canonical_json_bytes(payload_copy)
        scope_id = finalize_scope_id(
            task_instance_id=task_instance_id,
            lease_id=lease_id,
            generation=generation,
        )
        deterministic_operation_id = operation_id(
            task_instance_id=task_instance_id,
            lease_id=lease_id,
            generation=generation,
            client_request_id=client_request_id,
        )
        locator = caller_request_locator(client_request_id)
    except ContinuationCanonicalJsonError as exc:
        raise ContinuationRequestInvalid(str(exc)) from exc
    return {
        "schema_version": CALLER_REQUEST_ENVELOPE_SCHEMA_VERSION,
        "payload": payload_copy,
        "request_digest": request_digest,
        "canonical_request_bytes_b64": base64.b64encode(canonical_request_bytes).decode("ascii"),
        "finalize_scope_id": scope_id,
        "operation_id": deterministic_operation_id,
        "request_file_locator": locator,
        "persisted_at": persisted_at,
    }


def validate_caller_request_envelope(
    record: Mapping[str, Any],
    *,
    path: Path | None = None,
) -> dict[str, Any]:
    """Recompute every durable caller-request identity and reject drift."""

    try:
        _require_exact_fields(record, CALLER_REQUEST_ENVELOPE_FIELDS, label="caller-request envelope")
        if record["schema_version"] != CALLER_REQUEST_ENVELOPE_SCHEMA_VERSION:
            raise ContinuationCanonicalJsonError("caller-request envelope schema_version is invalid")
        _require_digest(record["request_digest"], label="request_digest")
        _require_safe_identity(record["finalize_scope_id"], label="finalize_scope_id")
        _require_safe_identity(record["operation_id"], label="operation_id")
        request_file_locator = record["request_file_locator"]
        _require_safe_locator(
            request_file_locator,
            label="request_file_locator",
        )
        _require_timestamp(record["persisted_at"], label="caller-request persisted_at")
        payload = record["payload"]
        if not isinstance(payload, Mapping):
            raise ContinuationCanonicalJsonError("caller-request payload must be an object")
        expected = build_caller_request_envelope(
            payload,
            persisted_at=record["persisted_at"],
        )
        canonical_request_bytes_b64 = record["canonical_request_bytes_b64"]
        if (
            not isinstance(canonical_request_bytes_b64, str)
            or not 4 <= len(canonical_request_bytes_b64) <= 1048576
        ):
            raise ContinuationCanonicalJsonError(
                "canonical_request_bytes_b64 must be a bounded ASCII base64 string"
            )
        try:
            decoded_request = base64.b64decode(
                canonical_request_bytes_b64.encode("ascii"),
                validate=True,
            )
        except (UnicodeEncodeError, ValueError, binascii.Error) as exc:
            raise ContinuationCanonicalJsonError(
                "canonical_request_bytes_b64 is invalid"
            ) from exc
        canonical_request_bytes = canonical_json_bytes(dict(payload))
        if decoded_request != canonical_request_bytes:
            raise ContinuationCanonicalJsonError(
                "canonical_request_bytes_b64 does not match payload canonical bytes"
            )
        for field in (
            "request_digest",
            "canonical_request_bytes_b64",
            "finalize_scope_id",
            "operation_id",
            "request_file_locator",
        ):
            if record[field] != expected[field]:
                raise ContinuationCanonicalJsonError(
                    f"caller-request envelope {field} is inconsistent"
                )
    except (ContinuationCanonicalJsonError, ContinuationRequestInvalid) as exc:
        if isinstance(exc, ContinuationRequestInvalid):
            raise
        raise ContinuationRequestInvalid(str(exc), path=path) from exc
    return dict(record)


def _decode_caller_request_envelope(content: bytes, *, path: Path) -> dict[str, Any]:
    def reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ContinuationRequestInvalid(
                    f"caller-request envelope contains duplicate key: {key}",
                    path=path,
                )
            result[key] = value
        return result

    try:
        decoded = content.decode("utf-8")
        record = json.loads(decoded, object_pairs_hook=reject_duplicate_keys)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ContinuationRequestInvalid(
            "caller-request envelope is not valid UTF-8 JSON",
            path=path,
        ) from exc
    if not isinstance(record, Mapping):
        raise ContinuationRequestInvalid("caller-request envelope must be an object", path=path)
    return validate_caller_request_envelope(record, path=path)


def _bind_caller_request_envelope(
    runtime_root: Path,
    payload: Mapping[str, Any],
    *,
    persisted_at: str,
    resolve_runtime_locator: Callable[[Path, str], Path],
    publish_immutable_bytes: Callable[[Path, bytes], str],
) -> tuple[str, dict[str, Any]]:
    """Create or replay the task-instance-wide request binding."""

    incoming = build_caller_request_envelope(payload, persisted_at=persisted_at)
    path = resolve_runtime_locator(runtime_root, incoming["request_file_locator"])
    try:
        existing_bytes = path.read_bytes()
    except FileNotFoundError:
        incoming_bytes = canonical_json_bytes(incoming)
        try:
            publication = publish_immutable_bytes(path, incoming_bytes)
        except ContinuationImmutableConflict:
            try:
                existing_bytes = path.read_bytes()
            except OSError as exc:
                raise ContinuationRequestInvalid(
                    "caller-request publication result is indeterminate",
                    path=path,
                ) from exc
        else:
            return publication, incoming
    except OSError as exc:
        raise ContinuationRequestInvalid(
            "caller-request envelope cannot be read",
            path=path,
        ) from exc

    existing = _decode_caller_request_envelope(existing_bytes, path=path)
    existing_payload = existing["payload"]
    incoming_payload = incoming["payload"]
    assert isinstance(existing_payload, Mapping)
    assert isinstance(incoming_payload, Mapping)
    if existing["request_file_locator"] != incoming["request_file_locator"]:
        raise ContinuationRequestInvalid(
            "caller-request envelope locator identity does not match the requested locator",
            path=path,
        )
    same_binding = (
        existing_payload["task_instance_id"] == incoming_payload["task_instance_id"]
        and existing_payload["client_request_id"] == incoming_payload["client_request_id"]
        and existing["request_digest"] == incoming["request_digest"]
        and existing["canonical_request_bytes_b64"] == incoming["canonical_request_bytes_b64"]
        and existing["finalize_scope_id"] == incoming["finalize_scope_id"]
        and existing["operation_id"] == incoming["operation_id"]
        and existing["request_file_locator"] == incoming["request_file_locator"]
    )
    if not same_binding:
        raise ContinuationIdempotencyConflict(path)
    return "replayed", existing


def _direct_lookup_operation(
    runtime_root: Path,
    operation_id_value: str,
    *,
    resolve_runtime_locator: Callable[[Path, str], Path],
    observe_optional_canonical_record: Callable[..., tuple[str, dict[str, Any] | None]],
    candidate_marker_locator: Callable[[str], str],
    validate_candidate_marker: Callable[[Mapping[str, Any]], dict[str, Any]],
    validate_lookup_authority: Callable[[Mapping[str, Any]], dict[str, Any]],
    verify_lookup_guard_cancellation_chain: Callable[[Path, Mapping[str, Any]], Any],
) -> dict[str, Any]:
    """Perform exact receipt/candidate lookup without index or directory scan.

    The compatibility facade injects its current runtime resolver, optional
    canonical observer and guard-cancellation verifier so exact-path lookup and
    fault-injection seams remain dynamic without importing storage or guard
    modules here.
    """

    runtime_root = Path(runtime_root)
    receipt_locator = terminal_receipt_locator(operation_id_value)
    receipt_path = resolve_runtime_locator(runtime_root, receipt_locator)
    receipt_observation, receipt = observe_optional_canonical_record(
        receipt_path,
        validate_terminal_receipt,
    )
    if receipt_observation == "unknown":
        raise ContinuationLookupIncomplete(
            "terminal receipt lookup is unreadable or invalid",
            path=receipt_path,
        )
    if receipt is not None:
        if receipt["operation_id"] != operation_id_value:
            raise ContinuationLookupIncomplete(
                "terminal receipt operation identity does not match its locator",
                path=receipt_path,
            )
        return {
            "status": "terminal",
            "operation_id": operation_id_value,
            "candidate_marker_locator": candidate_marker_locator(operation_id_value),
            "terminal_receipt_locator": receipt_locator,
            "candidate_marker": None,
            "terminal_receipt": receipt,
        }

    marker_locator = candidate_marker_locator(operation_id_value)
    marker_path = resolve_runtime_locator(runtime_root, marker_locator)
    marker_observation, marker = observe_optional_canonical_record(
        marker_path,
        validate_candidate_marker,
    )
    if marker_observation == "unknown":
        raise ContinuationLookupIncomplete(
            "candidate marker lookup is unreadable or invalid",
            path=marker_path,
        )
    if marker is not None:
        if marker["operation_id"] != operation_id_value:
            raise ContinuationLookupIncomplete(
                "candidate marker operation identity does not match its locator",
                path=marker_path,
            )
        return {
            "status": "nonterminal",
            "operation_id": operation_id_value,
            "candidate_marker_locator": marker_locator,
            "terminal_receipt_locator": receipt_locator,
            "candidate_marker": marker,
            "terminal_receipt": None,
        }

    # Exact-path absence is authoritative only while the task-level lookup
    # authority is a complete clean snapshot. A missing/corrupt authority or
    # an in-flight publication can have a durable staged record whose final
    # candidate/receipt locator is not yet visible; reporting not-found here
    # would turn an unknown response-loss prefix into false absence.
    authority_path = resolve_runtime_locator(runtime_root, "lookup-authority.json")
    authority_observation, authority = observe_optional_canonical_record(
        authority_path,
        validate_lookup_authority,
    )
    if authority_observation != "present" or authority is None:
        raise ContinuationLookupIncomplete(
            "lookup authority is missing, unreadable or invalid",
            path=authority_path,
        )
    if authority["state"] != "clean" or authority["pending"] is not None:
        raise ContinuationLookupIncomplete(
            "lookup authority has an incomplete publication",
            path=authority_path,
        )
    try:
        verify_lookup_guard_cancellation_chain(runtime_root, authority)
    except (ContinuationCasConflict, ContinuationCanonicalJsonError) as exc:
        raise ContinuationLookupIncomplete(
            "lookup authority guard cancellation evidence is corrupt",
            path=authority_path,
        ) from exc
    return {
        "status": "absent",
        "operation_id": operation_id_value,
        "candidate_marker_locator": marker_locator,
        "terminal_receipt_locator": receipt_locator,
        "candidate_marker": None,
        "terminal_receipt": None,
    }


def _direct_lookup_request(
    runtime_root: Path,
    client_request_id: str,
    *,
    resolve_runtime_locator: Callable[[Path, str], Path],
    direct_lookup_operation: Callable[[Path, str], dict[str, Any]],
) -> dict[str, Any]:
    """Resolve a task-instance-wide request binding to its exact operation.

    The compatibility facade injects its current runtime resolver and public
    operation lookup so path-safety and CLI/test patch seams remain dynamic
    without importing the transaction facade or storage module here.
    """

    runtime_root = Path(runtime_root)
    request_locator = caller_request_locator(client_request_id)
    request_path = resolve_runtime_locator(runtime_root, request_locator)
    try:
        request_bytes = request_path.read_bytes()
    except FileNotFoundError:
        return {
            "status": "absent",
            "client_request_id": client_request_id,
            "request_file_locator": request_locator,
            "caller_request_envelope": None,
            "operation_id": None,
            "operation_lookup": None,
        }
    except OSError as exc:
        raise ContinuationLookupIncomplete(
            "caller-request lookup is unreadable",
            path=request_path,
        ) from exc
    try:
        envelope = _decode_caller_request_envelope(request_bytes, path=request_path)
    except ContinuationRequestInvalid as exc:
        # A caller request already on disk is lookup evidence, not new input.
        # Damage must not escape as a request-validation error or false absence.
        raise ContinuationLookupIncomplete(
            "caller-request lookup evidence is invalid",
            path=request_path,
        ) from exc
    if envelope["payload"]["client_request_id"] != client_request_id:
        raise ContinuationLookupIncomplete(
            "caller-request identity does not match its locator",
            path=request_path,
        )
    operation_lookup = direct_lookup_operation(
        runtime_root,
        envelope["operation_id"],
    )
    if operation_lookup["status"] == "terminal":
        receipt = operation_lookup["terminal_receipt"]
        assert isinstance(receipt, Mapping)
        try:
            validate_terminal_receipt_request_binding(receipt, envelope)
        except ContinuationCanonicalJsonError as exc:
            raise ContinuationLookupIncomplete(
                "terminal receipt does not match caller-request binding",
                path=resolve_runtime_locator(
                    runtime_root,
                    operation_lookup["terminal_receipt_locator"],
                ),
            ) from exc
        status = "terminal"
    elif operation_lookup["status"] == "nonterminal":
        marker = operation_lookup["candidate_marker"]
        assert isinstance(marker, Mapping)
        if (
            marker["operation_id"] != envelope["operation_id"]
            or marker["task_instance_id"] != envelope["payload"]["task_instance_id"]
        ):
            raise ContinuationLookupIncomplete(
                "candidate marker does not match caller-request binding",
                path=resolve_runtime_locator(
                    runtime_root,
                    operation_lookup["candidate_marker_locator"],
                ),
            )
        status = "nonterminal"
    else:
        status = "request_bound"
    return {
        "status": status,
        "client_request_id": client_request_id,
        "request_file_locator": request_locator,
        "caller_request_envelope": envelope,
        "operation_id": envelope["operation_id"],
        "operation_lookup": operation_lookup,
    }


def _replay_terminal_preparation(
    runtime_root: Path,
    request_payload: Mapping[str, Any],
    package: Mapping[str, Any],
    *,
    prepared_at: str,
    resolve_runtime_locator: Callable[[Path, str], Path],
    observe_optional_canonical_record: Callable[..., tuple[str, dict[str, Any] | None]],
    direct_lookup_request: Callable[[Path, str], dict[str, Any]],
    validate_transaction_package_request_binding: Callable[
        [Mapping[str, Any], Mapping[str, Any]], dict[str, Any]
    ],
) -> dict[str, Any] | None:
    """Replay an immutable terminal result without restarting an operation.

    The transaction facade injects its current path resolver, optional
    canonical observer, public request lookup and package/request binding
    validator.  This keeps response-loss replay read-only and preserves the
    facade's runtime patch seams without importing storage or the facade here.
    """

    incoming = build_caller_request_envelope(request_payload, persisted_at=prepared_at)
    receipt_path = resolve_runtime_locator(
        runtime_root, terminal_receipt_locator(incoming["operation_id"])
    )
    receipt_observation, _ = observe_optional_canonical_record(
        receipt_path, validate_terminal_receipt
    )
    if receipt_observation == "verified_absent":
        # In-flight candidate/guard publications are handled by the normal
        # recovery path.  A direct lookup here would incorrectly reject a
        # valid pending authority before the terminal receipt exists.
        return None
    if receipt_observation == "unknown":
        raise ContinuationLookupIncomplete(
            "terminal receipt is unreadable or invalid", path=receipt_path
        )
    lookup = direct_lookup_request(
        runtime_root, incoming["payload"]["client_request_id"]
    )
    request_path = resolve_runtime_locator(
        runtime_root, incoming["request_file_locator"]
    )
    if lookup["status"] != "terminal":
        raise ContinuationLookupIncomplete(
            "terminal receipt exists without its durable caller-request binding",
            path=request_path,
        )
    result = lookup["operation_lookup"]
    assert isinstance(result, Mapping)
    receipt = result["terminal_receipt"]
    assert isinstance(receipt, Mapping)
    if (
        lookup["operation_id"] != incoming["operation_id"]
        or receipt["request_digest"] != incoming["request_digest"]
    ):
        raise ContinuationIdempotencyConflict(request_path)
    try:
        validate_transaction_package_request_binding(package, incoming)
        validate_terminal_receipt_package_binding(receipt, package)
    except ContinuationCanonicalJsonError as exc:
        raise ContinuationIdempotencyConflict(request_path) from exc
    return {
        "status": "terminal_replayed",
        "call_disposition": "replayed",
        "operation_id": lookup["operation_id"],
        "formal_operation_created": False,
        "write_authority_granted": False,
        "ordinary_write_authority_frozen": True,
        "terminal_receipt_locator": result["terminal_receipt_locator"],
        "terminal_receipt": dict(receipt),
        "steps": {"request": "replayed", "terminal_receipt": "replayed"},
    }


__all__ = [
    "CANONICAL_RESULT_DOMAIN",
    "CALLER_REQUEST_ENVELOPE_FIELDS",
    "CALLER_REQUEST_ENVELOPE_SCHEMA_VERSION",
    "CHECKPOINT_PAYLOAD_FIELDS",
    "CHECKPOINT_PAYLOAD_SCHEMA_VERSION",
    "CHECKPOINT_TEXT_LIST_FIELDS",
    "CLEANUP_INTENT_FIELDS",
    "CLEANUP_RECORD_FIELDS",
    "FINALIZE_OPERATION_DOMAIN",
    "FINALIZE_REQUEST_DOMAIN",
    "FINALIZE_SCOPE_DOMAIN",
    "REQUEST_PAYLOAD_FIELDS",
    "REQUEST_PAYLOAD_SCHEMA_VERSION",
    "TERMINAL_RECEIPT_DOMAIN",
    "TERMINAL_RECEIPT_RECORD_FIELDS",
    "TERMINAL_RECEIPT_RESULT_FIELDS",
    "TERMINAL_RECEIPT_SCHEMA_VERSION",
    "build_terminal_cleanup",
    "build_terminal_receipt",
    "build_caller_request_envelope",
    "caller_request_locator",
    "canonical_result_digest",
    "cleanup_intent_digest",
    "finalize_scope_id",
    "operation_id",
    "request_payload_digest",
    "terminal_receipt_digest",
    "terminal_receipt_locator",
    "validate_caller_request_envelope",
    "validate_terminal_cleanup",
    "validate_terminal_receipt",
    "validate_terminal_receipt_package_binding",
    "validate_terminal_receipt_request_binding",
]
