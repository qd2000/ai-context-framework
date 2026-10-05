"""Exception-atomic helpers for bounded Continuation multi-file commits.

Continuation state is intentionally plain JSON rather than a database.  A
single owner transition can still touch several JSON files, so a Python-level
write failure must not leave a partially advanced generation behind.  This
module snapshots the exact pre-call bytes/existence of the bounded target set
and can restore them with independent low-level atomic writes.

This protects ordinary exceptions/fault injection.  It is not a claim of
cross-file crash atomicity across sudden process or machine loss; existing
reconcile/recovery evidence remains authoritative for abnormal termination.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re
import stat
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Mapping


class ContinuationTransactionError(RuntimeError):
    """A bounded rollback could not restore every target."""

    def __init__(self, failures: list[str]) -> None:
        super().__init__("continuation transaction rollback failed")
        self.failures = failures


class ContinuationCanonicalJsonError(ValueError):
    """A Protocol v2 value cannot be represented by frozen canonical JSON."""


class ContinuationImmutableConflict(RuntimeError):
    """An immutable Protocol v2 locator already contains different bytes."""

    def __init__(self, path: Path) -> None:
        super().__init__(f"immutable continuation artifact conflicts with existing bytes: {path}")
        self.path = path


class ContinuationCasConflict(RuntimeError):
    """A mutable Protocol v2 record no longer matches the expected CAS bytes."""

    def __init__(self, path: Path) -> None:
        super().__init__(f"continuation CAS precondition does not match current bytes: {path}")
        self.path = path


class ContinuationRequestInvalid(RuntimeError):
    """A durable caller-request envelope is malformed or self-inconsistent."""

    def __init__(self, message: str, *, path: Path | None = None) -> None:
        super().__init__(message)
        self.path = path


class ContinuationIdempotencyConflict(RuntimeError):
    """A task-instance-wide client request ID is already bound to another request."""

    def __init__(self, path: Path) -> None:
        super().__init__(f"client_request_id is already bound to a different request: {path}")
        self.path = path


@dataclass(frozen=True)
class FileSnapshot:
    path: Path
    existed: bool
    content: bytes | None


@dataclass(frozen=True)
class InitialGuardRecoveryPrefixDecision:
    """Pure classification of one already-durable initial-guard prefix.

    A decision never grants write authority.  The state-lock orchestrator must
    obtain the branch-specific fresh proofs before invoking any mutating helper.
    """

    kind: str
    reason: str


@dataclass(frozen=True)
class InitialGuardRecoverySnapshot:
    """Fresh durable inputs for Protocol §3.1 prefix classification.

    Required lineage artifacts are reopened from disk and validated before the
    snapshot is returned.  Optional live guard / terminal receipt observations
    preserve the distinction between verified absence and an unreadable or
    otherwise unknown state so recovery cannot turn I/O ambiguity into
    permission to write.
    """

    package: dict[str, Any]
    marker: dict[str, Any]
    publication: dict[str, Any]
    proposal: dict[str, Any]
    authority: dict[str, Any]
    proposal_locator: str
    live_guard_locator: str
    live_guard_observation: str
    live_guard: dict[str, Any] | None
    terminal_receipt_locator: str
    receipt_observation: str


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
FINALIZE_SCOPE_DOMAIN = "acf.finalize.scope.v1"
FINALIZE_OPERATION_DOMAIN = "acf.finalize.operation.v1"
FINALIZE_REQUEST_DOMAIN = "acf.finalize.request.v1"
CANDIDATE_MARKER_DOMAIN = "acf.finalize.candidate-marker.v1"
TRANSACTION_PACKAGE_DOMAIN = "acf.finalize.package.v1"
TRANSACTION_GUARD_DOMAIN = "acf.finalize.guard.v1"
TERMINAL_RECEIPT_DOMAIN = "acf.finalize.receipt.v1"
CONTROL_V2_RECORD_DOMAIN = "acf.finalize.control-v2.v1"
CONFIG_V2_RECORD_DOMAIN = "acf.finalize.config-v2.v1"
MIGRATION_RECORD_DOMAIN = "acf.finalize.migration.v1"
WORKSPACE_CONTENT_DOMAIN = "acf.finalize.workspace-content.v1"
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
CANDIDATE_MARKER_FIELDS = (
    "schema_version",
    "task_instance_id",
    "operation_id",
    "transaction_epoch",
    "package_digest",
    "guard_publication_digest",
)
CANDIDATE_MARKER_SCHEMA_VERSION = "acf.continuation.candidate-marker.v1"
CANDIDATE_MARKER_RECORD_FIELDS = CANDIDATE_MARKER_FIELDS + (
    "marker_digest",
    "published_at",
)
GUARD_PUBLICATION_SCHEMA_VERSION = "acf.continuation.guard-publication.v1"
GUARD_PUBLICATION_DOMAIN = "acf.finalize.guard-publication.v1"
GUARD_PUBLICATION_DIGEST_FIELDS = (
    "schema_version",
    "task_instance_id",
    "operation_id",
    "transaction_epoch",
    "package_digest",
    "state",
    "revision",
    "published_guard_revision",
    "published_guard_digest",
    "initial_guard_cancellation",
)
GUARD_PUBLICATION_RECORD_FIELDS = GUARD_PUBLICATION_DIGEST_FIELDS + (
    "record_digest",
    "updated_at",
)
TRANSACTION_GUARD_SCHEMA_VERSION = "acf.continuation.transaction-guard.v1"
TRANSACTION_GUARD_LOCATOR = "transaction-guard.json"
TRANSACTION_GUARD_RECORD_FIELDS = (
    "schema_version",
    "operation_id",
    "finalize_scope_id",
    "client_request_id",
    "lease_id",
    "generation",
    "transaction_epoch",
    "guard_revision",
    "guard_digest",
    "state",
    "active_plan_kind",
    "active_plan_digest",
    "resolution_id",
    "commit_started",
    "commit_started_at",
    "updated_at",
    "active_package_digest",
    "consumed_reauthorization_digest",
    "previous_guard_digest",
)
TRANSACTION_GUARD_STATES = frozenset(
    {
        "prepared",
        "committing",
        "needs_recovery",
        "needs_workspace_review",
        "resolution_candidate",
        "resolution_prepared",
        "resolution_committing",
        "needs_review",
    }
)
LOOKUP_AUTHORITY_SCHEMA_VERSION = "acf.continuation.lookup-authority.v1"
LOOKUP_AUTHORITY_DOMAIN = "acf.finalize.lookup-authority.v1"
LOOKUP_AUTHORITY_DIGEST_FIELDS = (
    "schema_version",
    "task_instance_id",
    "authority_epoch",
    "authority_revision",
    "record_revision",
    "state",
    "pending",
    "last_guard_cancellation",
)
LOOKUP_AUTHORITY_RECORD_FIELDS = LOOKUP_AUTHORITY_DIGEST_FIELDS + (
    "record_digest",
    "updated_at",
)
LOOKUP_PENDING_FIELDS = (
    "operation_id",
    "namespace",
    "action",
    "record_locator",
    "expected_record_digest",
    "new_record_digest",
    "staged_record_locator",
)
TRANSACTION_PACKAGE_SCHEMA_VERSION = "acf.continuation.transaction-package.v1"
TRANSACTION_PACKAGE_FIELDS = (
    "schema_version",
    "operation_id",
    "finalize_scope_id",
    "task_instance_id",
    "task_id",
    "client_request_id",
    "request_digest",
    "lease_id",
    "generation",
    "expected_head",
    "transaction_epoch",
    "package_digest",
    "credential_verifier_digest",
    "effect_contract_digest",
    "effect_snapshot_digest",
    "effect_snapshot_locator",
    "original_plan_digest",
    "original_plan_locator",
    "target_manifest_digest",
    "targets",
    "prepared_workspace_fingerprint",
    "prepared_workspace_snapshot_digest",
    "reservation_id",
    "durability_level",
    "storage_reservation_bytes",
    "cleanup_intent_source",
    "guard_publication_locator",
    "published_at",
    "prepared_workspace_snapshot_locator",
)
TRANSACTION_TARGET_FIELDS = (
    "logical_target",
    "classification",
    "path_safety",
    "ordinal",
    "disposition",
    "before_state",
    "before_digest",
    "before_blob_locator",
    "after_state",
    "after_digest",
    "after_blob_locator",
)
CLEANUP_INTENT_SOURCE_FIELDS = (
    "owner_context_id",
    "owner_context_digest",
    "runner_id",
    "handoff_obligation_id",
    "handoff_payload_digest",
    "handoff_payload_locator",
    "cleanup_intent_digest",
)
TRANSACTION_TARGET_LAYOUT = (
    ("state.json", frozenset({"write_after"})),
    ("rounds.json", frozenset({"write_after", "preserve_current"})),
    ("workspace.json", frozenset({"write_after", "preserve_current"})),
    ("last_run.json", frozenset({"write_after"})),
    ("coordination.json", frozenset({"write_after", "preserve_current"})),
    ("lease.json", frozenset({"delete_after"})),
)
TRANSACTION_DURABILITY_LEVELS = frozenset({"E", "P", "R", "L"})
CONTROL_V2_RECORD_FIELDS = (
    "schema_version",
    "protocol_version",
    "task_instance_id",
    "migration_state",
    "migration_id",
    "preserved_generation",
    "source_snapshot_digest",
    "source_snapshot_locator",
    "target_config_digest",
    "target_config_locator",
    "migration_receipt_digest",
    "revision",
)
CONFIG_V2_RECORD_FIELDS = (
    "schema_version",
    "migration_id",
    "task_instance_id",
    "source_snapshot_digest",
    "source_snapshot_locator",
    "source_control_digest",
    "source_config_projection_digest",
    "mapping_version",
    "mapping_digest",
    "config_state",
    "revision",
    "config_locator",
    "target_config_digest",
    "task_id",
    "title",
    "objective",
    "workspace_root",
    "expected_branch",
    "bootstrap_head",
    "workstream_id",
    "work_selection_mode",
    "timing_profile",
    "interval_minutes",
    "lease_ttl_minutes",
    "renew_interval_minutes",
    "heartbeat_interval_minutes",
    "stale_after_minutes",
    "history_policy",
    "created_at",
    "updated_at",
)
MIGRATION_RECORD_FIELDS = (
    "schema_version",
    "migration_id",
    "task_instance_id",
    "source_control_digest",
    "source_control_schema_version",
    "source_config_projection_digest",
    "mapping_version",
    "mapping_digest",
    "target_protocol_version",
    "source_snapshot_digest",
    "source_snapshot_locator",
    "target_config_digest",
    "target_config_locator",
    "revision",
    "state",
    "staging_prefix",
    "staged_control_digest",
    "staged_receipt_digest",
    "legacy_writer_matrix_digest",
    "legacy_binary_manifest_digest",
    "legacy_binary_manifest_locator",
    "receipt_digest",
)
_SAFE_LOCATOR_IDENTITY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,255}$")
_SAFE_IDENTITY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,255}$")
_SAFE_LOCATOR_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,1023}$")
_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
_EXPECTED_HEAD_RE = re.compile(r"^[0-9a-f]{40,64}$")
_RFC3339_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$"
)
_CHECKPOINT_STATUSES = {"running", "waiting_external", "reconciling"}
_WINDOWS_RESERVED_BASENAMES = {
    "AUX",
    "CON",
    "NUL",
    "PRN",
    *(f"COM{index}" for index in range(1, 10)),
    *(f"LPT{index}" for index in range(1, 10)),
}


def _require_safe_identity(value: Any, *, label: str) -> str:
    if not isinstance(value, str) or _SAFE_IDENTITY_RE.fullmatch(value) is None:
        raise ContinuationCanonicalJsonError(f"{label} must match safe_identity")
    return value


def _require_identity(value: Any, *, label: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 256:
        raise ContinuationCanonicalJsonError(f"{label} must be a non-empty string up to 256 characters")
    return value


def _require_safe_locator(value: Any, *, label: str) -> str:
    if not isinstance(value, str) or _SAFE_LOCATOR_RE.fullmatch(value) is None:
        raise ContinuationCanonicalJsonError(f"{label} must match safe_locator")
    return value


def _require_transaction_guard_locator(value: Any) -> str:
    locator = _require_safe_locator(value, label="transaction guard locator")
    if locator != TRANSACTION_GUARD_LOCATOR:
        raise ContinuationCanonicalJsonError(
            f"transaction guard locator must be {TRANSACTION_GUARD_LOCATOR}"
        )
    return locator


def _require_non_negative_integer(value: Any, *, label: str) -> int:
    if type(value) is not int or value < 0:
        raise ContinuationCanonicalJsonError(f"{label} must be a non-negative integer")
    return value


def _require_digest(value: Any, *, label: str) -> str:
    if not isinstance(value, str) or _DIGEST_RE.fullmatch(value) is None:
        raise ContinuationCanonicalJsonError(f"{label} must be a lowercase SHA-256 digest")
    return value


def _require_timestamp(value: Any, *, label: str) -> str:
    if not isinstance(value, str) or _RFC3339_RE.fullmatch(value) is None:
        raise ContinuationCanonicalJsonError(f"{label} must be an RFC3339 date-time")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ContinuationCanonicalJsonError(f"{label} must be an RFC3339 date-time") from exc
    if parsed.tzinfo is None:
        raise ContinuationCanonicalJsonError(f"{label} must include a timezone")
    return value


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


def _canonical_string(value: str) -> str:
    chunks: list[str] = ['"']
    for char in value:
        codepoint = ord(char)
        if 0xD800 <= codepoint <= 0xDFFF:
            raise ContinuationCanonicalJsonError("canonical JSON rejects surrogate code points")
        if char == '"':
            chunks.append('\\"')
        elif char == "\\":
            chunks.append("\\\\")
        elif codepoint <= 0x1F:
            chunks.append(f"\\u00{codepoint:02x}")
        else:
            chunks.append(char)
    chunks.append('"')
    return "".join(chunks)


def _canonical_text(value: Any) -> str:
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if type(value) is int:
        return str(value)
    if isinstance(value, str):
        return _canonical_string(value)
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(_canonical_text(item) for item in value) + "]"
    if isinstance(value, Mapping):
        keys = list(value.keys())
        if any(not isinstance(key, str) for key in keys):
            raise ContinuationCanonicalJsonError("canonical JSON object keys must be strings")
        return "{" + ",".join(
            f"{_canonical_string(key)}:{_canonical_text(value[key])}" for key in sorted(keys)
        ) + "}"
    raise ContinuationCanonicalJsonError(
        f"canonical JSON rejects value type {type(value).__name__}"
    )


def canonical_json_bytes(value: Any) -> bytes:
    """Encode ADR-0008 byte-unique canonical JSON."""

    return _canonical_text(value).encode("utf-8")


def canonical_domain_digest(domain: str, value: Any) -> str:
    if not domain or "\x00" in domain:
        raise ContinuationCanonicalJsonError("canonical digest domain must be non-empty and NUL-free")
    try:
        domain_bytes = domain.encode("ascii")
    except UnicodeEncodeError as exc:
        raise ContinuationCanonicalJsonError("canonical digest domain must be ASCII") from exc
    return hashlib.sha256(domain_bytes + b"\x00" + canonical_json_bytes(value)).hexdigest()


def workspace_content_digest(content: bytes) -> str:
    """Hash exact workspace bytes using the frozen Protocol v2 file-content domain."""

    if not isinstance(content, bytes):
        raise ContinuationCanonicalJsonError("workspace content digest requires exact bytes")
    return hashlib.sha256(
        WORKSPACE_CONTENT_DOMAIN.encode("ascii") + b"\x00" + content
    ).hexdigest()


def canonical_projection(record: Mapping[str, Any], fields: Iterable[str]) -> dict[str, Any]:
    projection: dict[str, Any] = {}
    missing: list[str] = []
    for field in fields:
        if field not in record:
            missing.append(field)
            continue
        projection[field] = record[field]
    if missing:
        raise ContinuationCanonicalJsonError(
            "canonical projection is missing required fields: " + ", ".join(missing)
        )
    return projection


def canonical_projection_digest(
    domain: str,
    record: Mapping[str, Any],
    fields: Iterable[str],
) -> str:
    return canonical_domain_digest(domain, canonical_projection(record, fields))


def canonical_excluding_digest(
    domain: str,
    record: Mapping[str, Any],
    excluded_fields: Iterable[str],
) -> str:
    excluded = set(excluded_fields)
    return canonical_domain_digest(
        domain,
        {key: value for key, value in record.items() if key not in excluded},
    )


def _require_exact_fields(
    record: Mapping[str, Any],
    fields: Iterable[str],
    *,
    label: str,
) -> None:
    expected = tuple(fields)
    expected_set = set(expected)
    missing = [field for field in expected if field not in record]
    unexpected = [str(field) for field in record if field not in expected_set]
    if not missing and not unexpected:
        return
    details: list[str] = []
    if missing:
        details.append("missing: " + ", ".join(missing))
    if unexpected:
        details.append("unexpected: " + ", ".join(sorted(unexpected)))
    raise ContinuationCanonicalJsonError(f"{label} fields are invalid ({'; '.join(details)})")


def request_payload_digest(payload: Mapping[str, Any]) -> str:
    _require_exact_fields(payload, REQUEST_PAYLOAD_FIELDS, label="request payload")
    return canonical_projection_digest(FINALIZE_REQUEST_DOMAIN, payload, REQUEST_PAYLOAD_FIELDS)


def candidate_marker_digest(record: Mapping[str, Any]) -> str:
    return canonical_projection_digest(
        CANDIDATE_MARKER_DOMAIN,
        record,
        CANDIDATE_MARKER_FIELDS,
    )


def guard_publication_digest(record: Mapping[str, Any]) -> str:
    return canonical_projection_digest(
        GUARD_PUBLICATION_DOMAIN,
        record,
        GUARD_PUBLICATION_DIGEST_FIELDS,
    )


def _validate_nullable_safe_identity(value: Any, *, label: str) -> None:
    if value is not None:
        _require_safe_identity(value, label=label)


def _validate_nullable_digest(value: Any, *, label: str) -> None:
    if value is not None:
        _require_digest(value, label=label)


def _validate_nullable_safe_locator(value: Any, *, label: str) -> None:
    if value is not None:
        _require_safe_locator(value, label=label)


def _validate_transaction_target(
    target: Any,
    *,
    ordinal: int,
    logical_target: str,
    allowed_dispositions: frozenset[str],
) -> None:
    label = f"transaction package target {ordinal}"
    if not isinstance(target, Mapping):
        raise ContinuationCanonicalJsonError(f"{label} must be an object")
    _require_exact_fields(target, TRANSACTION_TARGET_FIELDS, label=label)
    if target["logical_target"] != logical_target:
        raise ContinuationCanonicalJsonError(f"{label} logical_target is invalid")
    if target["classification"] != "canonical_state":
        raise ContinuationCanonicalJsonError(f"{label} classification is invalid")
    if target["path_safety"] != "allowlisted":
        raise ContinuationCanonicalJsonError(f"{label} path_safety is invalid")
    if type(target["ordinal"]) is not int or target["ordinal"] != ordinal:
        raise ContinuationCanonicalJsonError(f"{label} ordinal is invalid")
    disposition = target["disposition"]
    if not isinstance(disposition, str) or disposition not in allowed_dispositions:
        raise ContinuationCanonicalJsonError(f"{label} disposition is invalid")

    before_state = target["before_state"]
    if not isinstance(before_state, str) or before_state not in {"present", "absent"}:
        raise ContinuationCanonicalJsonError(f"{label} before_state is invalid")
    if before_state == "present":
        _require_digest(target["before_digest"], label=f"{label} before_digest")
        _require_safe_locator(
            target["before_blob_locator"], label=f"{label} before_blob_locator"
        )
    elif target["before_digest"] is not None or target["before_blob_locator"] is not None:
        raise ContinuationCanonicalJsonError(
            f"{label} absent before_state requires null digest and locator"
        )

    after_state = target["after_state"]
    if not isinstance(after_state, str) or after_state not in {"present", "absent"}:
        raise ContinuationCanonicalJsonError(f"{label} after_state is invalid")
    if disposition == "write_after":
        if after_state != "present":
            raise ContinuationCanonicalJsonError(f"{label} write_after requires present after_state")
        _require_digest(target["after_digest"], label=f"{label} after_digest")
        _require_safe_locator(target["after_blob_locator"], label=f"{label} after_blob_locator")
    elif disposition == "delete_after":
        if (
            after_state != "absent"
            or target["after_digest"] is not None
            or target["after_blob_locator"] is not None
        ):
            raise ContinuationCanonicalJsonError(
                f"{label} delete_after requires absent state and null after evidence"
            )
    else:
        if target["after_blob_locator"] is not None:
            raise ContinuationCanonicalJsonError(
                f"{label} preserve_current requires a null after_blob_locator"
            )
        if after_state == "present":
            _require_digest(target["after_digest"], label=f"{label} after_digest")
        elif target["after_digest"] is not None:
            raise ContinuationCanonicalJsonError(
                f"{label} absent after_state requires a null after_digest"
            )


def _validate_cleanup_intent_source(source: Any) -> None:
    if not isinstance(source, Mapping):
        raise ContinuationCanonicalJsonError("cleanup_intent_source must be an object")
    _require_exact_fields(
        source,
        CLEANUP_INTENT_SOURCE_FIELDS,
        label="cleanup_intent_source",
    )
    _validate_nullable_safe_identity(source["owner_context_id"], label="owner_context_id")
    _validate_nullable_digest(source["owner_context_digest"], label="owner_context_digest")
    _validate_nullable_safe_identity(source["runner_id"], label="runner_id")
    _validate_nullable_safe_identity(
        source["handoff_obligation_id"], label="handoff_obligation_id"
    )
    _validate_nullable_digest(source["handoff_payload_digest"], label="handoff_payload_digest")
    _validate_nullable_safe_locator(
        source["handoff_payload_locator"], label="handoff_payload_locator"
    )
    _require_digest(source["cleanup_intent_digest"], label="cleanup_intent_digest")


def validate_transaction_package(record: Mapping[str, Any]) -> dict[str, Any]:
    """Validate the frozen top-level and nested transaction-package v1 contract."""

    if not isinstance(record, Mapping):
        raise ContinuationCanonicalJsonError("transaction package must be an object")
    _require_exact_fields(record, TRANSACTION_PACKAGE_FIELDS, label="transaction package")
    if record["schema_version"] != TRANSACTION_PACKAGE_SCHEMA_VERSION:
        raise ContinuationCanonicalJsonError("transaction package schema_version is invalid")
    for field in (
        "operation_id",
        "finalize_scope_id",
        "task_instance_id",
        "task_id",
        "client_request_id",
        "lease_id",
        "transaction_epoch",
    ):
        _require_safe_identity(record[field], label=field)
    _require_non_negative_integer(record["generation"], label="generation")
    expected_head = record["expected_head"]
    if not isinstance(expected_head, str) or _EXPECTED_HEAD_RE.fullmatch(expected_head) is None:
        raise ContinuationCanonicalJsonError("expected_head must be lowercase 40-64 hex")
    for field in (
        "request_digest",
        "package_digest",
        "credential_verifier_digest",
        "effect_contract_digest",
        "effect_snapshot_digest",
        "original_plan_digest",
        "target_manifest_digest",
        "prepared_workspace_fingerprint",
        "prepared_workspace_snapshot_digest",
    ):
        _require_digest(record[field], label=field)
    for field in ("effect_snapshot_locator", "original_plan_locator"):
        _require_safe_locator(record[field], label=field)

    targets = record["targets"]
    if not isinstance(targets, list) or len(targets) != len(TRANSACTION_TARGET_LAYOUT):
        raise ContinuationCanonicalJsonError("transaction package targets must contain exactly six items")
    for ordinal, (logical_target, dispositions) in enumerate(TRANSACTION_TARGET_LAYOUT):
        _validate_transaction_target(
            targets[ordinal],
            ordinal=ordinal,
            logical_target=logical_target,
            allowed_dispositions=dispositions,
        )
    if len({canonical_json_bytes(target) for target in targets}) != len(targets):
        raise ContinuationCanonicalJsonError("transaction package targets must be unique")

    _require_identity(record["reservation_id"], label="reservation_id")
    if (
        not isinstance(record["durability_level"], str)
        or record["durability_level"] not in TRANSACTION_DURABILITY_LEVELS
    ):
        raise ContinuationCanonicalJsonError("durability_level is invalid")
    _require_non_negative_integer(
        record["storage_reservation_bytes"], label="storage_reservation_bytes"
    )
    _validate_cleanup_intent_source(record["cleanup_intent_source"])
    if record["guard_publication_locator"] != "guard-publication.json":
        raise ContinuationCanonicalJsonError("guard_publication_locator is invalid")
    if record["prepared_workspace_snapshot_locator"] != "prepared-workspace-components.json":
        raise ContinuationCanonicalJsonError("prepared_workspace_snapshot_locator is invalid")
    _require_timestamp(record["published_at"], label="transaction package published_at")
    if record["package_digest"] != transaction_package_digest(record):
        raise ContinuationCanonicalJsonError("transaction package package_digest does not match content")
    return dict(record)


def build_initial_guard_publication(
    *,
    task_instance_id: str,
    operation_id: str,
    transaction_epoch: str,
    package_digest: str,
    updated_at: str,
) -> dict[str, Any]:
    """Build the frozen revision-0 proof that no live guard was published yet."""

    _require_safe_identity(task_instance_id, label="task_instance_id")
    _require_safe_identity(operation_id, label="operation_id")
    _require_safe_identity(transaction_epoch, label="transaction_epoch")
    _require_digest(package_digest, label="package_digest")
    _require_timestamp(updated_at, label="guard publication updated_at")
    record: dict[str, Any] = {
        "schema_version": GUARD_PUBLICATION_SCHEMA_VERSION,
        "task_instance_id": task_instance_id,
        "operation_id": operation_id,
        "transaction_epoch": transaction_epoch,
        "package_digest": package_digest,
        "state": "not_attempted",
        "revision": 0,
        "published_guard_revision": None,
        "published_guard_digest": None,
        "initial_guard_cancellation": None,
    }
    record["record_digest"] = guard_publication_digest(record)
    record["updated_at"] = updated_at
    return record


def validate_guard_publication_progress_record(
    record: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate the normal non-cancelled guard-publication progression."""

    if not isinstance(record, Mapping):
        raise ContinuationCanonicalJsonError("guard publication must be an object")
    _require_exact_fields(record, GUARD_PUBLICATION_RECORD_FIELDS, label="guard publication")
    if record["schema_version"] != GUARD_PUBLICATION_SCHEMA_VERSION:
        raise ContinuationCanonicalJsonError("guard publication schema_version is invalid")
    _require_safe_identity(record["task_instance_id"], label="task_instance_id")
    _require_safe_identity(record["operation_id"], label="operation_id")
    _require_safe_identity(record["transaction_epoch"], label="transaction_epoch")
    _require_digest(record["package_digest"], label="package_digest")
    revision = _require_non_negative_integer(record["revision"], label="guard publication revision")
    state = record["state"]
    if state == "not_attempted":
        if revision != 0:
            raise ContinuationCanonicalJsonError(
                "not_attempted guard publication must have revision 0"
            )
        if record["published_guard_revision"] is not None or record["published_guard_digest"] is not None:
            raise ContinuationCanonicalJsonError(
                "not_attempted guard publication cannot already bind a guard"
            )
    elif state == "publish_intent":
        if revision != 1:
            raise ContinuationCanonicalJsonError(
                "publish_intent guard publication must have revision 1"
            )
        if record["published_guard_revision"] is not None or record["published_guard_digest"] is not None:
            raise ContinuationCanonicalJsonError(
                "publish_intent guard publication cannot already bind a guard"
            )
    elif state == "published":
        if revision != 2:
            raise ContinuationCanonicalJsonError(
                "published guard publication must have revision 2"
            )
        if type(record["published_guard_revision"]) is not int or record["published_guard_revision"] != 1:
            raise ContinuationCanonicalJsonError(
                "published guard publication must bind guard revision 1"
            )
        _require_digest(record["published_guard_digest"], label="published_guard_digest")
    elif state == "cancelled":
        raise ContinuationCanonicalJsonError(
            "cancelled guard publication requires the external cancellation contract"
        )
    else:
        raise ContinuationCanonicalJsonError("guard publication state is invalid")
    if record["initial_guard_cancellation"] is not None:
        raise ContinuationCanonicalJsonError(
            "non-cancelled guard publication cannot carry initial_guard_cancellation"
        )
    _require_digest(record["record_digest"], label="guard publication record_digest")
    _require_timestamp(record["updated_at"], label="guard publication updated_at")
    if record["record_digest"] != guard_publication_digest(record):
        raise ContinuationCanonicalJsonError(
            "guard publication record_digest does not match content"
        )
    return dict(record)


def validate_initial_guard_publication(record: Mapping[str, Any]) -> dict[str, Any]:
    """Validate the exact revision-0 publication proof bound into a candidate marker."""

    if (
        isinstance(record, Mapping)
        and (
            record.get("state") != "not_attempted"
            or type(record.get("revision")) is not int
            or record.get("revision") != 0
        )
    ):
        raise ContinuationCanonicalJsonError(
            "candidate marker requires the initial not_attempted revision-0 publication proof"
        )
    return validate_guard_publication_progress_record(record)


def advance_guard_publication_to_publish_intent(
    record: Mapping[str, Any],
    *,
    updated_at: str,
) -> dict[str, Any]:
    """Advance revision 0 to the durable first-guard publication intent."""

    current = validate_initial_guard_publication(record)
    _require_timestamp(updated_at, label="guard publication updated_at")
    advanced = {
        **current,
        "state": "publish_intent",
        "revision": 1,
        "published_guard_revision": None,
        "published_guard_digest": None,
        "initial_guard_cancellation": None,
        "updated_at": updated_at,
    }
    advanced["record_digest"] = guard_publication_digest(advanced)
    return validate_guard_publication_progress_record(advanced)


def advance_guard_publication_to_published(
    record: Mapping[str, Any],
    *,
    published_guard_digest: str,
    updated_at: str,
) -> dict[str, Any]:
    """Bind the first durable live guard after publish-intent is durable."""

    current = validate_guard_publication_progress_record(record)
    if current["state"] != "publish_intent" or current["revision"] != 1:
        raise ContinuationCanonicalJsonError(
            "guard publication can become published only from publish_intent revision 1"
        )
    _require_digest(published_guard_digest, label="published_guard_digest")
    _require_timestamp(updated_at, label="guard publication updated_at")
    advanced = {
        **current,
        "state": "published",
        "revision": 2,
        "published_guard_revision": 1,
        "published_guard_digest": published_guard_digest,
        "initial_guard_cancellation": None,
        "updated_at": updated_at,
    }
    advanced["record_digest"] = guard_publication_digest(advanced)
    return validate_guard_publication_progress_record(advanced)


def initial_guard_publication_digest(record: Mapping[str, Any]) -> str:
    """Reconstruct the frozen revision-0 digest from a later publication state."""

    current = validate_guard_publication_progress_record(record)
    return guard_publication_digest(
        {
            "schema_version": current["schema_version"],
            "task_instance_id": current["task_instance_id"],
            "operation_id": current["operation_id"],
            "transaction_epoch": current["transaction_epoch"],
            "package_digest": current["package_digest"],
            "state": "not_attempted",
            "revision": 0,
            "published_guard_revision": None,
            "published_guard_digest": None,
            "initial_guard_cancellation": None,
        }
    )


def build_candidate_marker(
    package: Mapping[str, Any],
    initial_guard_publication: Mapping[str, Any],
    *,
    published_at: str,
) -> dict[str, Any]:
    """Build the immutable formal-operation marker from package and revision-0 lineage."""

    package = validate_transaction_package(package)
    publication = validate_initial_guard_publication(initial_guard_publication)
    for field in ("task_instance_id", "operation_id", "transaction_epoch", "package_digest"):
        if publication[field] != package[field]:
            raise ContinuationCanonicalJsonError(
                f"guard publication {field} does not match transaction package"
            )
    _require_timestamp(published_at, label="candidate marker published_at")
    marker: dict[str, Any] = {
        "schema_version": CANDIDATE_MARKER_SCHEMA_VERSION,
        "task_instance_id": package["task_instance_id"],
        "operation_id": package["operation_id"],
        "transaction_epoch": package["transaction_epoch"],
        "package_digest": package["package_digest"],
        "guard_publication_digest": publication["record_digest"],
    }
    marker["marker_digest"] = candidate_marker_digest(marker)
    marker["published_at"] = published_at
    return marker


def validate_candidate_marker(record: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(record, Mapping):
        raise ContinuationCanonicalJsonError("candidate marker must be an object")
    _require_exact_fields(record, CANDIDATE_MARKER_RECORD_FIELDS, label="candidate marker")
    if record["schema_version"] != CANDIDATE_MARKER_SCHEMA_VERSION:
        raise ContinuationCanonicalJsonError("candidate marker schema_version is invalid")
    _require_safe_identity(record["task_instance_id"], label="task_instance_id")
    _require_safe_identity(record["operation_id"], label="operation_id")
    _require_safe_identity(record["transaction_epoch"], label="transaction_epoch")
    _require_digest(record["package_digest"], label="package_digest")
    _require_digest(record["guard_publication_digest"], label="guard_publication_digest")
    _require_digest(record["marker_digest"], label="marker_digest")
    _require_timestamp(record["published_at"], label="candidate marker published_at")
    if record["marker_digest"] != candidate_marker_digest(record):
        raise ContinuationCanonicalJsonError("candidate marker marker_digest does not match content")
    return dict(record)


def validate_candidate_publication_lineage(
    package: Mapping[str, Any],
    marker: Mapping[str, Any],
    current_publication: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate candidate identity plus frozen and current publication lineage."""

    package = validate_transaction_package(package)
    marker = validate_candidate_marker(marker)
    publication = validate_guard_publication_progress_record(current_publication)
    for field in ("task_instance_id", "operation_id", "transaction_epoch", "package_digest"):
        if marker[field] != package[field]:
            raise ContinuationCanonicalJsonError(
                f"candidate marker {field} does not match transaction package"
            )
        if publication[field] != package[field]:
            raise ContinuationCanonicalJsonError(
                f"guard publication {field} does not match transaction package"
            )
    if marker["guard_publication_digest"] != initial_guard_publication_digest(publication):
        raise ContinuationCanonicalJsonError(
            "candidate marker guard_publication_digest does not match frozen initial publication"
        )
    return publication


def validate_transaction_guard(record: Mapping[str, Any]) -> dict[str, Any]:
    """Validate the frozen transaction-guard schema and digest invariants."""

    if not isinstance(record, Mapping):
        raise ContinuationCanonicalJsonError("transaction guard must be an object")
    _require_exact_fields(record, TRANSACTION_GUARD_RECORD_FIELDS, label="transaction guard")
    if record["schema_version"] != TRANSACTION_GUARD_SCHEMA_VERSION:
        raise ContinuationCanonicalJsonError("transaction guard schema_version is invalid")
    for field in (
        "operation_id",
        "finalize_scope_id",
        "client_request_id",
        "lease_id",
        "transaction_epoch",
    ):
        _require_safe_identity(record[field], label=field)
    _require_non_negative_integer(record["generation"], label="generation")
    revision = _require_non_negative_integer(record["guard_revision"], label="guard_revision")
    if revision < 1:
        raise ContinuationCanonicalJsonError("guard_revision must be at least 1")
    _require_digest(record["guard_digest"], label="guard_digest")
    state = record["state"]
    if not isinstance(state, str) or state not in TRANSACTION_GUARD_STATES:
        raise ContinuationCanonicalJsonError("transaction guard state is invalid")
    active_plan_kind = record["active_plan_kind"]
    if not isinstance(active_plan_kind, str) or active_plan_kind not in {"original", "resolution"}:
        raise ContinuationCanonicalJsonError("transaction guard active_plan_kind is invalid")
    _require_digest(record["active_plan_digest"], label="active_plan_digest")
    _require_digest(record["active_package_digest"], label="active_package_digest")
    resolution_id = record["resolution_id"]
    if active_plan_kind == "original":
        if resolution_id is not None:
            raise ContinuationCanonicalJsonError("original transaction guard cannot carry resolution_id")
        if record["consumed_reauthorization_digest"] is not None:
            raise ContinuationCanonicalJsonError(
                "original transaction guard cannot carry consumed_reauthorization_digest"
            )
    else:
        _require_identity(resolution_id, label="resolution_id")
        if record["consumed_reauthorization_digest"] is not None:
            _require_digest(
                record["consumed_reauthorization_digest"],
                label="consumed_reauthorization_digest",
            )
    commit_started = record["commit_started"]
    if type(commit_started) is not bool:
        raise ContinuationCanonicalJsonError("commit_started must be boolean")
    if commit_started:
        _require_timestamp(record["commit_started_at"], label="commit_started_at")
    elif record["commit_started_at"] is not None:
        raise ContinuationCanonicalJsonError(
            "commit_started_at must be null while commit_started is false"
        )
    if state in {"prepared", "committing", "resolution_candidate"}:
        if active_plan_kind != "original" or resolution_id is not None:
            raise ContinuationCanonicalJsonError(
                f"{state} guard must use original plan before resolution activation"
            )
    if state == "prepared" and commit_started:
        raise ContinuationCanonicalJsonError(
            "prepared guard must use original plan before commit starts"
        )
    if state in {"committing", "resolution_committing"} and not commit_started:
        raise ContinuationCanonicalJsonError(
            f"{state} guard requires commit_started true"
        )
    if state == "committing" and active_plan_kind != "original":
        raise ContinuationCanonicalJsonError(
            "committing guard must use original plan with commit started"
        )
    if state in {"resolution_prepared", "resolution_committing"}:
        if active_plan_kind != "resolution" or resolution_id is None:
            raise ContinuationCanonicalJsonError(
                "resolution guard state requires an active resolution plan"
            )
    previous_guard_digest = record["previous_guard_digest"]
    if revision == 1:
        if previous_guard_digest is not None:
            raise ContinuationCanonicalJsonError(
                "guard revision 1 cannot have previous_guard_digest"
            )
    else:
        _require_digest(previous_guard_digest, label="previous_guard_digest")
    _require_timestamp(record["updated_at"], label="transaction guard updated_at")
    if record["guard_digest"] != transaction_guard_digest(record):
        raise ContinuationCanonicalJsonError("transaction guard guard_digest does not match content")
    return dict(record)


def build_initial_transaction_guard(
    package: Mapping[str, Any],
    *,
    updated_at: str,
) -> dict[str, Any]:
    """Build the unique revision-1 prepared/original guard proposal for a package."""

    package = validate_transaction_package(package)
    _require_timestamp(updated_at, label="transaction guard updated_at")
    guard: dict[str, Any] = {
        "schema_version": TRANSACTION_GUARD_SCHEMA_VERSION,
        "operation_id": package["operation_id"],
        "finalize_scope_id": package["finalize_scope_id"],
        "client_request_id": package["client_request_id"],
        "lease_id": package["lease_id"],
        "generation": package["generation"],
        "transaction_epoch": package["transaction_epoch"],
        "guard_revision": 1,
        "guard_digest": "0" * 64,
        "state": "prepared",
        "active_plan_kind": "original",
        "active_plan_digest": package["original_plan_digest"],
        "resolution_id": None,
        "commit_started": False,
        "commit_started_at": None,
        "updated_at": updated_at,
        "active_package_digest": package["package_digest"],
        "consumed_reauthorization_digest": None,
        "previous_guard_digest": None,
    }
    guard["guard_digest"] = transaction_guard_digest(guard)
    return validate_transaction_guard(guard)


def guard_history_locator(record: Mapping[str, Any]) -> str:
    """Return the content-addressed immutable proposal locator for one guard revision."""

    guard = validate_transaction_guard(record)
    return f"guard-history/{guard['guard_revision']}/{guard['guard_digest']}.json"


def publish_transaction_guard_proposal(
    runtime_root: Path,
    record: Mapping[str, Any],
) -> tuple[str, str, dict[str, Any]]:
    """Create-or-replay an immutable content-addressed guard-history proposal.

    guard_digest deliberately excludes updated_at. Therefore a retry may
    reconstruct the same proposal projection with a later timestamp while
    still addressing the same immutable locator. In that case the first
    durable proposal wins: reopen and validate it, preserve its exact bytes and
    timestamp, and report a replay rather than treating the timestamp-only
    difference as an immutable conflict.
    """

    guard = validate_transaction_guard(record)
    locator = guard_history_locator(guard)
    path = _resolve_runtime_locator(Path(runtime_root), locator)
    guard_bytes = canonical_json_bytes(guard)

    def replay_existing() -> dict[str, Any]:
        try:
            existing_record, existing_bytes = _read_canonical_record(path)
            existing = validate_transaction_guard(existing_record)
        except (ContinuationCasConflict, ContinuationCanonicalJsonError) as exc:
            raise ContinuationImmutableConflict(path) from exc
        if guard_history_locator(existing) != locator:
            raise ContinuationImmutableConflict(path)
        expected_existing = dict(guard)
        expected_existing["updated_at"] = existing["updated_at"]
        expected_existing["guard_digest"] = transaction_guard_digest(expected_existing)
        if canonical_json_bytes(expected_existing) != existing_bytes:
            raise ContinuationImmutableConflict(path)
        return existing

    try:
        path.read_bytes()
    except FileNotFoundError:
        try:
            publication = publish_immutable_bytes(path, guard_bytes)
        except ContinuationImmutableConflict:
            return "replayed", locator, replay_existing()
        if publication == "created":
            return "created", locator, guard
        return "replayed", locator, replay_existing()
    except OSError as exc:
        raise ContinuationImmutableConflict(path) from exc
    return "replayed", locator, replay_existing()


def lookup_authority_record_digest(record: Mapping[str, Any]) -> str:
    return canonical_projection_digest(
        LOOKUP_AUTHORITY_DOMAIN,
        record,
        LOOKUP_AUTHORITY_DIGEST_FIELDS,
    )


def _validate_lookup_pending(pending: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(pending, Mapping):
        raise ContinuationCanonicalJsonError("lookup-authority pending must be an object")
    _require_exact_fields(pending, LOOKUP_PENDING_FIELDS, label="lookup-authority pending")
    _require_safe_identity(pending["operation_id"], label="lookup pending operation_id")
    namespace = pending["namespace"]
    if namespace not in {"candidate", "guard", "receipt"}:
        raise ContinuationCanonicalJsonError("lookup pending namespace is invalid")
    action = pending["action"]
    if action not in {"create", "update", "delete"}:
        raise ContinuationCanonicalJsonError("lookup pending action is invalid")
    _require_safe_locator(pending["record_locator"], label="lookup pending record_locator")
    expected = pending["expected_record_digest"]
    new_digest = pending["new_record_digest"]
    staged = pending["staged_record_locator"]
    if action == "create":
        if expected is not None:
            raise ContinuationCanonicalJsonError(
                "lookup create pending requires null expected_record_digest"
            )
        _require_digest(new_digest, label="lookup pending new_record_digest")
        _require_safe_locator(staged, label="lookup pending staged_record_locator")
    elif action == "update":
        _require_digest(expected, label="lookup pending expected_record_digest")
        _require_digest(new_digest, label="lookup pending new_record_digest")
        _require_safe_locator(staged, label="lookup pending staged_record_locator")
    else:
        _require_digest(expected, label="lookup pending expected_record_digest")
        if new_digest is not None or staged is not None:
            raise ContinuationCanonicalJsonError(
                "lookup delete pending requires null new digest and staged locator"
            )
    return dict(pending)


def validate_lookup_authority(record: Mapping[str, Any]) -> dict[str, Any]:
    """Validate lookup-authority schema, monotonic counters and self digest."""

    if not isinstance(record, Mapping):
        raise ContinuationCanonicalJsonError("lookup authority must be an object")
    _require_exact_fields(record, LOOKUP_AUTHORITY_RECORD_FIELDS, label="lookup authority")
    if record["schema_version"] != LOOKUP_AUTHORITY_SCHEMA_VERSION:
        raise ContinuationCanonicalJsonError("lookup authority schema_version is invalid")
    _require_safe_identity(record["task_instance_id"], label="task_instance_id")
    authority_epoch = _require_non_negative_integer(record["authority_epoch"], label="authority_epoch")
    if authority_epoch < 1:
        raise ContinuationCanonicalJsonError("authority_epoch must be at least 1")
    _require_non_negative_integer(record["authority_revision"], label="authority_revision")
    record_revision = _require_non_negative_integer(record["record_revision"], label="record_revision")
    if record_revision < 1:
        raise ContinuationCanonicalJsonError("record_revision must be at least 1")
    state = record["state"]
    if state not in {"clean", "publishing", "needs_review"}:
        raise ContinuationCanonicalJsonError("lookup authority state is invalid")
    pending = record["pending"]
    if state == "clean":
        if pending is not None:
            raise ContinuationCanonicalJsonError("clean lookup authority cannot carry pending")
    elif state == "publishing":
        _validate_lookup_pending(pending)
    elif pending is not None:
        _validate_lookup_pending(pending)
    cancellation = record["last_guard_cancellation"]
    if cancellation is not None:
        if not isinstance(cancellation, Mapping):
            raise ContinuationCanonicalJsonError(
                "last_guard_cancellation must be an object or null"
            )
        _require_exact_fields(
            cancellation,
            ("record_locator", "record_digest"),
            label="last_guard_cancellation",
        )
        _require_safe_locator(
            cancellation["record_locator"],
            label="last_guard_cancellation record_locator",
        )
        _require_digest(
            cancellation["record_digest"],
            label="last_guard_cancellation record_digest",
        )
    _require_digest(record["record_digest"], label="lookup authority record_digest")
    _require_timestamp(record["updated_at"], label="lookup authority updated_at")
    if record["record_digest"] != lookup_authority_record_digest(record):
        raise ContinuationCanonicalJsonError(
            "lookup authority record_digest does not match content"
        )
    return dict(record)


def build_initial_lookup_authority(
    *,
    task_instance_id: str,
    updated_at: str,
) -> dict[str, Any]:
    """Build the clean epoch-1/revision-0 namespace publication authority."""

    _require_safe_identity(task_instance_id, label="task_instance_id")
    _require_timestamp(updated_at, label="lookup authority updated_at")
    record: dict[str, Any] = {
        "schema_version": LOOKUP_AUTHORITY_SCHEMA_VERSION,
        "task_instance_id": task_instance_id,
        "authority_epoch": 1,
        "authority_revision": 0,
        "record_revision": 1,
        "state": "clean",
        "pending": None,
        "last_guard_cancellation": None,
        "record_digest": "0" * 64,
        "updated_at": updated_at,
    }
    record["record_digest"] = lookup_authority_record_digest(record)
    return validate_lookup_authority(record)


def advance_lookup_authority_to_publishing_create(
    record: Mapping[str, Any],
    *,
    operation_id: str,
    namespace: str,
    record_locator: str,
    new_record_digest: str,
    staged_record_locator: str,
    updated_at: str,
) -> dict[str, Any]:
    """CAS-shape transition from clean to one create publication intent."""

    current = validate_lookup_authority(record)
    if current["state"] != "clean":
        raise ContinuationCanonicalJsonError(
            "lookup authority can begin publication only from clean"
        )
    pending = _validate_lookup_pending(
        {
            "operation_id": operation_id,
            "namespace": namespace,
            "action": "create",
            "record_locator": record_locator,
            "expected_record_digest": None,
            "new_record_digest": new_record_digest,
            "staged_record_locator": staged_record_locator,
        }
    )
    _require_timestamp(updated_at, label="lookup authority updated_at")
    advanced = {
        **current,
        "authority_revision": current["authority_revision"] + 1,
        "record_revision": current["record_revision"] + 1,
        "state": "publishing",
        "pending": pending,
        "updated_at": updated_at,
    }
    advanced["record_digest"] = lookup_authority_record_digest(advanced)
    return validate_lookup_authority(advanced)


def complete_lookup_authority_publication(
    record: Mapping[str, Any],
    *,
    updated_at: str,
) -> dict[str, Any]:
    """Complete one already-durable publication intent without advancing authority twice."""

    current = validate_lookup_authority(record)
    if current["state"] != "publishing" or current["pending"] is None:
        raise ContinuationCanonicalJsonError(
            "lookup authority completion requires a publishing pending record"
        )
    _require_timestamp(updated_at, label="lookup authority updated_at")
    completed = {
        **current,
        "record_revision": current["record_revision"] + 1,
        "state": "clean",
        "pending": None,
        "updated_at": updated_at,
    }
    completed["record_digest"] = lookup_authority_record_digest(completed)
    return validate_lookup_authority(completed)


def build_initial_guard_lookup_pending(
    authority: Mapping[str, Any],
    package: Mapping[str, Any],
    marker: Mapping[str, Any],
    publication: Mapping[str, Any],
    guard: Mapping[str, Any],
    *,
    live_guard_locator: str,
    updated_at: str,
) -> dict[str, Any]:
    """Bind the exact initial guard proposal into lookup-authority guard/create pending."""

    live_guard_locator = _require_transaction_guard_locator(live_guard_locator)
    package = validate_transaction_package(package)
    marker = validate_candidate_marker(marker)
    publication = validate_candidate_publication_lineage(package, marker, publication)
    if publication["state"] != "publish_intent" or publication["revision"] != 1:
        raise ContinuationCanonicalJsonError(
            "initial guard lookup pending requires durable publish_intent revision 1"
        )
    guard = validate_transaction_guard(guard)
    if guard["guard_revision"] != 1 or guard["state"] != "prepared":
        raise ContinuationCanonicalJsonError(
            "initial guard lookup pending requires prepared guard revision 1"
        )
    _validate_initial_guard_package_binding(package, guard)
    authority = validate_lookup_authority(authority)
    if authority["task_instance_id"] != package["task_instance_id"]:
        raise ContinuationCanonicalJsonError(
            "lookup authority task_instance_id does not match transaction package"
        )
    return advance_lookup_authority_to_publishing_create(
        authority,
        operation_id=package["operation_id"],
        namespace="guard",
        record_locator=live_guard_locator,
        new_record_digest=guard["guard_digest"],
        staged_record_locator=guard_history_locator(guard),
        updated_at=updated_at,
    )


def _validate_initial_guard_package_binding(
    package: Mapping[str, Any],
    guard: Mapping[str, Any],
) -> dict[str, Any]:
    package = validate_transaction_package(package)
    guard = validate_transaction_guard(guard)
    if guard["guard_revision"] != 1 or guard["state"] != "prepared":
        raise ContinuationCanonicalJsonError(
            "initial guard requires prepared guard revision 1"
        )
    expected_bindings = {
        "operation_id": package["operation_id"],
        "finalize_scope_id": package["finalize_scope_id"],
        "client_request_id": package["client_request_id"],
        "lease_id": package["lease_id"],
        "generation": package["generation"],
        "transaction_epoch": package["transaction_epoch"],
        "active_plan_digest": package["original_plan_digest"],
        "active_package_digest": package["package_digest"],
    }
    for field, expected in expected_bindings.items():
        if guard[field] != expected:
            raise ContinuationCanonicalJsonError(
                f"initial guard {field} does not match transaction package"
            )
    return guard


def _validate_existing_initial_guard_pending(
    authority: Mapping[str, Any],
    package: Mapping[str, Any],
    guard: Mapping[str, Any],
    *,
    live_guard_locator: str,
) -> dict[str, Any]:
    live_guard_locator = _require_transaction_guard_locator(live_guard_locator)
    authority = validate_lookup_authority(authority)
    package = validate_transaction_package(package)
    guard = _validate_initial_guard_package_binding(package, guard)
    if authority["task_instance_id"] != package["task_instance_id"]:
        raise ContinuationCanonicalJsonError(
            "lookup authority task_instance_id does not match transaction package"
        )
    if authority["state"] != "publishing" or authority["pending"] is None:
        raise ContinuationCanonicalJsonError(
            "initial guard recovery requires exact publishing guard/create pending"
        )
    pending = _validate_lookup_pending(authority["pending"])
    _require_transaction_guard_locator(pending["record_locator"])
    expected_pending = {
        "operation_id": package["operation_id"],
        "namespace": "guard",
        "action": "create",
        "record_locator": live_guard_locator,
        "expected_record_digest": None,
        "new_record_digest": guard["guard_digest"],
        "staged_record_locator": guard_history_locator(guard),
    }
    if pending != expected_pending:
        raise ContinuationCanonicalJsonError(
            "lookup authority pending does not match the initial guard proposal"
        )
    return authority


def classify_initial_guard_recovery_prefix(
    package: Mapping[str, Any],
    marker: Mapping[str, Any],
    publication: Mapping[str, Any],
    proposal: Mapping[str, Any],
    authority: Mapping[str, Any],
    *,
    live_guard_locator: str,
    live_guard_observation: str,
    live_guard: Mapping[str, Any] | None,
    receipt_observation: str,
) -> InitialGuardRecoveryPrefixDecision:
    """Classify Protocol §3.1 durable state without performing I/O or writes.

    ``verified_absent`` is intentionally distinct from ``unknown`` so callers
    cannot turn a read failure into absence.  The classifier validates the
    normal, non-cancelled publication lineage and exact initial proposal/live
    guard/pending bindings, but it does not prove owner, workspace, Effect,
    all-before, receipt contents, or concurrent-writer conditions.
    """

    live_guard_locator = _require_transaction_guard_locator(live_guard_locator)
    observations = {"present", "verified_absent", "unknown"}
    if live_guard_observation not in observations:
        raise ContinuationCanonicalJsonError("live guard observation is invalid")
    if receipt_observation not in observations:
        raise ContinuationCanonicalJsonError("terminal receipt observation is invalid")
    if live_guard_observation == "present" and live_guard is None:
        raise ContinuationCanonicalJsonError("present live guard observation requires a record")
    if live_guard_observation != "present" and live_guard is not None:
        raise ContinuationCanonicalJsonError("non-present live guard observation cannot carry a record")

    package = validate_transaction_package(package)
    marker = validate_candidate_marker(marker)
    if not isinstance(publication, Mapping):
        raise ContinuationCanonicalJsonError("guard publication must be an object")

    if receipt_observation == "present":
        return InitialGuardRecoveryPrefixDecision(
            "delegate_direct_lookup",
            "terminal receipt exists; initial publication recovery must not continue",
        )
    if receipt_observation == "unknown":
        return InitialGuardRecoveryPrefixDecision(
            "needs_review",
            "terminal receipt absence is not proven",
        )
    if live_guard_observation == "unknown":
        return InitialGuardRecoveryPrefixDecision(
            "needs_review",
            "live guard presence is not proven",
        )

    if publication.get("state") == "cancelled":
        return InitialGuardRecoveryPrefixDecision(
            "delegate_cancellation_lane",
            "cancelled state requires Protocol §3.2 typed cancellation validation",
        )

    publication = validate_candidate_publication_lineage(package, marker, publication)
    proposal = _validate_initial_guard_package_binding(package, proposal)
    authority = validate_lookup_authority(authority)
    if authority["task_instance_id"] != package["task_instance_id"]:
        raise ContinuationCanonicalJsonError(
            "lookup authority task_instance_id does not match transaction package"
        )

    exact_live_guard: dict[str, Any] | None = None
    current_live_guard: dict[str, Any] | None = None
    if live_guard_observation == "present":
        assert live_guard is not None
        current_live_guard = validate_transaction_guard(live_guard)
        if canonical_json_bytes(current_live_guard) == canonical_json_bytes(proposal):
            exact_live_guard = _validate_initial_guard_package_binding(package, current_live_guard)

    if publication["state"] == "not_attempted":
        if current_live_guard is not None:
            return InitialGuardRecoveryPrefixDecision(
                "needs_review",
                "live guard exists before durable publish_intent",
            )
        if authority["state"] != "clean" or authority["pending"] is not None:
            return InitialGuardRecoveryPrefixDecision(
                "needs_review",
                "lookup authority is not clean before durable publish_intent",
            )
        return InitialGuardRecoveryPrefixDecision(
            "outside_initial_recovery_lane",
            "initial guard publication has not reached publish_intent",
        )

    if publication["state"] == "publish_intent":
        if current_live_guard is not None and exact_live_guard is None:
            return InitialGuardRecoveryPrefixDecision(
                "needs_review",
                "non-initial live guard exists while publication remains publish_intent",
            )
        if authority["state"] == "publishing":
            _validate_existing_initial_guard_pending(
                authority,
                package,
                proposal,
                live_guard_locator=live_guard_locator,
            )
            return InitialGuardRecoveryPrefixDecision(
                "branch2_resume_pending",
                "exact guard/create pending is durable",
            )
        if authority["state"] != "clean" or authority["pending"] is not None:
            return InitialGuardRecoveryPrefixDecision(
                "needs_review",
                "lookup authority is neither exact initial pending nor clean",
            )
        if live_guard_observation == "verified_absent":
            return InitialGuardRecoveryPrefixDecision(
                "branch1_needs_fresh_gates",
                "publish_intent is durable while live guard is absent and lookup is clean",
            )
        return InitialGuardRecoveryPrefixDecision(
            "branch3_complete_metadata",
            "exact initial live guard is durable while publication remains publish_intent",
        )

    if publication["state"] == "published":
        if publication["published_guard_digest"] != proposal["guard_digest"]:
            raise ContinuationCanonicalJsonError(
                "published guard digest does not match immutable initial proposal"
            )
        if current_live_guard is not None and exact_live_guard is None:
            return InitialGuardRecoveryPrefixDecision(
                "delegate_direct_lookup",
                "live guard has advanced beyond the immutable initial proposal",
            )
        if authority["state"] != "clean" or authority["pending"] is not None:
            return InitialGuardRecoveryPrefixDecision(
                "needs_review",
                "published initial guard requires clean lookup authority",
            )
        if exact_live_guard is None:
            return InitialGuardRecoveryPrefixDecision(
                "needs_review",
                "published initial guard is missing from the live namespace",
            )
        return InitialGuardRecoveryPrefixDecision(
            "published_replay",
            "published/2 and exact initial live guard are already durable",
        )

    raise ContinuationCanonicalJsonError("guard publication state is outside normal recovery progression")


def initialize_guard_publication_record(
    operation_root: Path,
    record: Mapping[str, Any],
    *,
    locator: str = "guard-publication.json",
) -> str:
    """Create-or-replay the durable revision-0 guard-publication record."""

    publication = validate_initial_guard_publication(record)
    path = _resolve_runtime_locator(Path(operation_root), locator)
    return publish_immutable_bytes(path, canonical_json_bytes(publication))


def initialize_lookup_authority_record(
    runtime_root: Path,
    record: Mapping[str, Any],
    *,
    locator: str = "lookup-authority.json",
) -> str:
    """Create-or-replay the initial clean lookup-authority record.

    The caller remains responsible for the frozen Protocol v2 prerequisite
    that the v2 namespace has been independently proven empty before first
    initialization.
    """

    authority = validate_lookup_authority(record)
    if (
        authority["authority_epoch"] != 1
        or authority["authority_revision"] != 0
        or authority["record_revision"] != 1
        or authority["state"] != "clean"
        or authority["pending"] is not None
    ):
        raise ContinuationCanonicalJsonError(
            "lookup-authority initialization requires clean epoch-1 revision-0/record-1"
        )
    path = _resolve_runtime_locator(Path(runtime_root), locator)
    return publish_immutable_bytes(path, canonical_json_bytes(authority))


def _cas_replace_canonical_bytes(
    path: Path,
    *,
    expected_bytes: bytes,
    replacement_bytes: bytes,
) -> str:
    """Replace one mutable record only from exact expected canonical bytes.

    This helper assumes the caller already holds the task state lock required
    by Protocol v2.  It also recognizes response-loss replay: if the durable
    bytes already equal the requested replacement, no second write occurs.
    """

    try:
        current = path.read_bytes()
    except OSError as exc:
        raise ContinuationCasConflict(path) from exc
    if current == replacement_bytes:
        return "replayed"
    if current != expected_bytes:
        raise ContinuationCasConflict(path)
    _atomic_write_bytes(path, replacement_bytes)
    try:
        reopened = path.read_bytes()
    except OSError as exc:
        raise ContinuationCasConflict(path) from exc
    if reopened != replacement_bytes:
        raise ContinuationCasConflict(path)
    return "updated"


def persist_guard_publication_cas(
    operation_root: Path,
    expected: Mapping[str, Any],
    replacement: Mapping[str, Any],
    *,
    locator: str = "guard-publication.json",
) -> str:
    """Durably CAS the normal guard-publication 0→1→2 progression."""

    before = validate_guard_publication_progress_record(expected)
    after = validate_guard_publication_progress_record(replacement)
    for field in ("task_instance_id", "operation_id", "transaction_epoch", "package_digest"):
        if before[field] != after[field]:
            raise ContinuationCanonicalJsonError(
                f"guard-publication CAS cannot change {field}"
            )
    transition = (
        before["state"],
        before["revision"],
        after["state"],
        after["revision"],
    )
    if transition not in {
        ("not_attempted", 0, "publish_intent", 1),
        ("publish_intent", 1, "published", 2),
    }:
        raise ContinuationCanonicalJsonError(
            "guard-publication CAS transition is not permitted"
        )
    path = _resolve_runtime_locator(Path(operation_root), locator)
    return _cas_replace_canonical_bytes(
        path,
        expected_bytes=canonical_json_bytes(before),
        replacement_bytes=canonical_json_bytes(after),
    )


def persist_lookup_authority_cas(
    runtime_root: Path,
    expected: Mapping[str, Any],
    replacement: Mapping[str, Any],
    *,
    locator: str = "lookup-authority.json",
) -> str:
    """Durably CAS one normal lookup-authority publish/complete transition."""

    before = validate_lookup_authority(expected)
    after = validate_lookup_authority(replacement)
    if before["task_instance_id"] != after["task_instance_id"]:
        raise ContinuationCanonicalJsonError(
            "lookup-authority CAS cannot change task_instance_id"
        )
    if before["authority_epoch"] != after["authority_epoch"]:
        raise ContinuationCanonicalJsonError(
            "lookup-authority CAS cannot change authority_epoch"
        )
    if before["last_guard_cancellation"] != after["last_guard_cancellation"]:
        raise ContinuationCanonicalJsonError(
            "normal lookup-authority publication cannot change cancellation head"
        )
    if before["state"] == "clean" and after["state"] == "publishing":
        if (
            after["authority_revision"] != before["authority_revision"] + 1
            or after["record_revision"] != before["record_revision"] + 1
            or after["pending"] is None
        ):
            raise ContinuationCanonicalJsonError(
                "lookup-authority publish CAS counters are invalid"
            )
    elif before["state"] == "publishing" and after["state"] == "clean":
        if (
            after["authority_revision"] != before["authority_revision"]
            or after["record_revision"] != before["record_revision"] + 1
            or after["pending"] is not None
        ):
            raise ContinuationCanonicalJsonError(
                "lookup-authority completion CAS counters are invalid"
            )
    else:
        raise ContinuationCanonicalJsonError(
            "lookup-authority CAS transition is not permitted"
        )
    path = _resolve_runtime_locator(Path(runtime_root), locator)
    return _cas_replace_canonical_bytes(
        path,
        expected_bytes=canonical_json_bytes(before),
        replacement_bytes=canonical_json_bytes(after),
    )


def publish_live_guard_from_lookup_pending(
    runtime_root: Path,
    operation_root: Path,
    authority: Mapping[str, Any],
    guard: Mapping[str, Any],
) -> str:
    """Consume an exact durable guard/create pending into the live guard file.

    Only the authoritative artifact publication is performed here.  The
    caller must persist the publishing lookup-authority before this call and
    persist the deterministic clean successor afterwards while holding the
    same task state lock.
    """

    authority = validate_lookup_authority(authority)
    if authority["state"] != "publishing" or authority["pending"] is None:
        raise ContinuationCanonicalJsonError(
            "live guard publication requires publishing lookup authority"
        )
    pending = _validate_lookup_pending(authority["pending"])
    if pending["namespace"] != "guard" or pending["action"] != "create":
        raise ContinuationCanonicalJsonError(
            "live guard publication requires guard/create pending"
        )
    _require_transaction_guard_locator(pending["record_locator"])
    if pending["expected_record_digest"] is not None:
        raise ContinuationCanonicalJsonError(
            "initial live guard create requires null expected digest"
        )
    guard = validate_transaction_guard(guard)
    if pending["operation_id"] != guard["operation_id"]:
        raise ContinuationCanonicalJsonError(
            "lookup pending operation_id does not match guard"
        )
    if pending["new_record_digest"] != guard["guard_digest"]:
        raise ContinuationCanonicalJsonError(
            "lookup pending new_record_digest does not match guard"
        )
    expected_staged = guard_history_locator(guard)
    if pending["staged_record_locator"] != expected_staged:
        raise ContinuationCanonicalJsonError(
            "lookup pending staged_record_locator does not match guard proposal"
        )
    guard_bytes = canonical_json_bytes(guard)
    staged_path = _resolve_runtime_locator(Path(operation_root), expected_staged)
    try:
        staged_bytes = staged_path.read_bytes()
    except OSError as exc:
        raise ContinuationCasConflict(staged_path) from exc
    if staged_bytes != guard_bytes:
        raise ContinuationCasConflict(staged_path)
    live_path = _resolve_runtime_locator(Path(runtime_root), pending["record_locator"])
    return publish_immutable_bytes(live_path, guard_bytes)


def _require_exact_artifact_bytes(path: Path, expected: bytes) -> None:
    try:
        current = path.read_bytes()
    except OSError as exc:
        raise ContinuationCasConflict(path) from exc
    if current != expected:
        raise ContinuationCasConflict(path)


def _decode_canonical_record(path: Path, content: bytes) -> tuple[dict[str, Any], bytes]:
    """Decode exact canonical JSON bytes already read from one protocol path."""

    def reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        record: dict[str, Any] = {}
        for key, value in pairs:
            if key in record:
                raise ContinuationCanonicalJsonError(
                    f"mutable record contains duplicate key: {key}"
                )
            record[key] = value
        return record

    try:
        decoded = content.decode("utf-8")
        record = json.loads(decoded, object_pairs_hook=reject_duplicate_keys)
    except (UnicodeDecodeError, json.JSONDecodeError, ContinuationCanonicalJsonError) as exc:
        raise ContinuationCasConflict(path) from exc
    if not isinstance(record, Mapping):
        raise ContinuationCasConflict(path)
    candidate = dict(record)
    try:
        if canonical_json_bytes(candidate) != content:
            raise ContinuationCasConflict(path)
    except ContinuationCanonicalJsonError as exc:
        raise ContinuationCasConflict(path) from exc
    return candidate, content


def _read_canonical_record(path: Path) -> tuple[dict[str, Any], bytes]:
    """Read one mutable Protocol v2 record without accepting non-canonical JSON."""

    try:
        content = path.read_bytes()
    except OSError as exc:
        raise ContinuationCasConflict(path) from exc
    return _decode_canonical_record(path, content)


def _observe_optional_canonical_record(
    path: Path,
    validator: Any,
) -> tuple[str, dict[str, Any] | None]:
    """Observe one optional record without collapsing unknown into absence."""

    try:
        content = path.read_bytes()
    except FileNotFoundError:
        return "verified_absent", None
    except OSError:
        return "unknown", None
    try:
        record, _ = _decode_canonical_record(path, content)
        validated = validator(record)
    except (ContinuationCasConflict, ContinuationCanonicalJsonError):
        return "unknown", None
    return "present", validated


def read_initial_guard_recovery_snapshot(
    runtime_root: Path,
    operation_root: Path,
    *,
    package_locator: str,
    candidate_marker_locator: str,
    live_guard_locator: str = TRANSACTION_GUARD_LOCATOR,
) -> InitialGuardRecoverySnapshot:
    """Reopen the durable Protocol §3.1 classification inputs from disk.

    ``package_locator`` is relative to ``operation_root``.  The candidate marker
    locator is relative to ``runtime_root`` so callers can keep the namespace
    layout outside the operation directory.  The stable terminal receipt
    locator is derived from the validated operation id.

    Package, marker, publication, proposal and lookup-authority are mandatory:
    missing, malformed or cross-bound records fail closed.  The live guard and
    terminal receipt are observations because verified absence is a legitimate
    recovery prefix while unreadable/corrupt state must remain ``unknown``.
    """

    runtime_root = Path(runtime_root)
    operation_root = Path(operation_root)
    live_guard_locator = _require_transaction_guard_locator(live_guard_locator)

    package_path = _resolve_runtime_locator(operation_root, package_locator)
    package_record, _ = _read_canonical_record(package_path)
    package = validate_transaction_package(package_record)

    marker_path = _resolve_runtime_locator(runtime_root, candidate_marker_locator)
    marker_record, _ = _read_canonical_record(marker_path)
    marker = validate_candidate_marker(marker_record)

    publication_path = _resolve_runtime_locator(
        operation_root,
        package["guard_publication_locator"],
    )
    publication_record, _ = _read_canonical_record(publication_path)
    publication = validate_candidate_publication_lineage(
        package,
        marker,
        publication_record,
    )

    proposal_seed = build_initial_transaction_guard(
        package,
        updated_at=package["published_at"],
    )
    proposal_locator = guard_history_locator(proposal_seed)
    proposal_path = _resolve_runtime_locator(operation_root, proposal_locator)
    proposal_record, _ = _read_canonical_record(proposal_path)
    proposal = _validate_initial_guard_package_binding(package, proposal_record)
    if proposal["guard_digest"] != proposal_seed["guard_digest"]:
        raise ContinuationCanonicalJsonError(
            "initial guard proposal digest does not match deterministic package binding"
        )

    lookup_path = _resolve_runtime_locator(runtime_root, "lookup-authority.json")
    authority_record, _ = _read_canonical_record(lookup_path)
    authority = validate_lookup_authority(authority_record)
    if authority["task_instance_id"] != package["task_instance_id"]:
        raise ContinuationCanonicalJsonError(
            "lookup authority task_instance_id does not match transaction package"
        )

    live_path = _resolve_runtime_locator(runtime_root, live_guard_locator)
    live_guard_observation, live_guard = _observe_optional_canonical_record(
        live_path,
        validate_transaction_guard,
    )

    terminal_receipt_locator = f"receipts/{package['operation_id']}.json"
    receipt_path = _resolve_runtime_locator(runtime_root, terminal_receipt_locator)
    try:
        receipt_path.read_bytes()
    except FileNotFoundError:
        receipt_observation = "verified_absent"
    except OSError:
        receipt_observation = "unknown"
    else:
        receipt_observation = "present"

    return InitialGuardRecoverySnapshot(
        package=package,
        marker=marker,
        publication=publication,
        proposal=proposal,
        authority=authority,
        proposal_locator=proposal_locator,
        live_guard_locator=live_guard_locator,
        live_guard_observation=live_guard_observation,
        live_guard=live_guard,
        terminal_receipt_locator=terminal_receipt_locator,
        receipt_observation=receipt_observation,
    )


def _verify_initial_guard_publication_snapshot(
    runtime_root: Path,
    operation_root: Path,
    package: Mapping[str, Any],
    guard: Mapping[str, Any],
    authority: Mapping[str, Any],
    *,
    live_guard_locator: str,
) -> dict[str, Any]:
    """Reopen the immutable initial guard and exact live/lookup snapshot.

    Published-revision replay is valid only while the current live guard still
    equals the immutable revision-1 proposal and lookup authority is the exact
    clean successor supplied by the caller.  An advanced guard, terminal
    receipt, successor or other lineage change must be routed through normal
    direct lookup instead of being misreported as initial-publication replay.
    """

    live_guard_locator = _require_transaction_guard_locator(live_guard_locator)
    package = validate_transaction_package(package)
    guard = _validate_initial_guard_package_binding(package, guard)
    authority = validate_lookup_authority(authority)
    if authority["task_instance_id"] != package["task_instance_id"]:
        raise ContinuationCanonicalJsonError(
            "lookup authority task_instance_id does not match transaction package"
        )
    if authority["state"] != "clean" or authority["pending"] is not None:
        raise ContinuationCanonicalJsonError(
            "initial guard publication snapshot requires clean lookup authority"
        )

    guard_bytes = canonical_json_bytes(guard)
    proposal_path = _resolve_runtime_locator(
        Path(operation_root),
        guard_history_locator(guard),
    )
    _require_exact_artifact_bytes(proposal_path, guard_bytes)
    live_path = _resolve_runtime_locator(Path(runtime_root), live_guard_locator)
    _require_exact_artifact_bytes(live_path, guard_bytes)
    lookup_path = _resolve_runtime_locator(Path(runtime_root), "lookup-authority.json")
    _require_exact_artifact_bytes(
        lookup_path,
        canonical_json_bytes(authority),
    )
    return authority


def verify_transaction_targets_all_before(
    runtime_root: Path,
    operation_root: Path,
    package: Mapping[str, Any],
) -> tuple[str, ...]:
    """Reopen every canonical business target and prove the package before-image.

    Protocol v2 recovery must compare the current filesystem state with the
    immutable package witnesses; a cached ``all_before`` boolean is not
    sufficient.  Present before-images are verified against their immutable
    blob bytes and SHA-256 digest before those bytes are compared with the live
    target.  Absent before-images require the live target to remain absent.

    This helper is deliberately read-only.  It is suitable for use while the
    caller holds the task state lock, but it does not itself prove owner,
    workspace, Effect, receipt, or concurrent-writer conditions.
    """

    package = validate_transaction_package(package)
    verified: list[str] = []
    for target in package["targets"]:
        logical_target = str(target["logical_target"])
        live_path = _resolve_runtime_locator(Path(runtime_root), logical_target)
        if target["before_state"] == "absent":
            if live_path.exists():
                raise ContinuationCasConflict(live_path)
            verified.append(logical_target)
            continue

        blob_locator = target["before_blob_locator"]
        if not isinstance(blob_locator, str):
            raise ContinuationCanonicalJsonError(
                "present transaction before-image requires a blob locator"
            )
        blob_path = _resolve_runtime_locator(Path(operation_root), blob_locator)
        try:
            expected_bytes = blob_path.read_bytes()
        except OSError as exc:
            raise ContinuationCasConflict(blob_path) from exc
        expected_digest = str(target["before_digest"])
        if workspace_content_digest(expected_bytes) != expected_digest:
            raise ContinuationCasConflict(blob_path)
        try:
            current_bytes = live_path.read_bytes()
        except OSError as exc:
            raise ContinuationCasConflict(live_path) from exc
        if current_bytes != expected_bytes:
            raise ContinuationCasConflict(live_path)
        verified.append(logical_target)

    return tuple(verified)


def persist_initial_guard_pending_after_fresh_gates(
    runtime_root: Path,
    operation_root: Path,
    package: Mapping[str, Any],
    marker: Mapping[str, Any],
    publication: Mapping[str, Any],
    guard: Mapping[str, Any],
    authority: Mapping[str, Any],
    publishing_authority: Mapping[str, Any],
    *,
    live_guard_locator: str,
) -> str:
    """Persist branch-1 guard/create pending after the caller's fresh gates pass.

    This helper deliberately accepts no boolean "authorized" flag.  The caller
    must hold the task state lock and independently satisfy Protocol §3.1
    branch-1 owner/capability/workspace/effect/business-target gates before
    constructing the supplied publishing_authority successor.  This function
    only revalidates exact durable lineage and persists that exact successor.
    """

    package = validate_transaction_package(package)
    marker = validate_candidate_marker(marker)
    publication = validate_candidate_publication_lineage(package, marker, publication)
    if publication["state"] != "publish_intent" or publication["revision"] != 1:
        raise ContinuationCanonicalJsonError(
            "initial guard pending persistence requires publish_intent revision 1"
        )
    guard = _validate_initial_guard_package_binding(package, guard)
    authority = validate_lookup_authority(authority)
    successor = validate_lookup_authority(publishing_authority)
    expected_successor = build_initial_guard_lookup_pending(
        authority,
        package,
        marker,
        publication,
        guard,
        live_guard_locator=live_guard_locator,
        updated_at=successor["updated_at"],
    )
    if canonical_json_bytes(successor) != canonical_json_bytes(expected_successor):
        raise ContinuationCanonicalJsonError(
            "publishing lookup authority is not the exact initial guard successor"
        )

    publication_path = _resolve_runtime_locator(
        Path(operation_root),
        package["guard_publication_locator"],
    )
    _require_exact_artifact_bytes(
        publication_path,
        canonical_json_bytes(publication),
    )
    proposal_path = _resolve_runtime_locator(
        Path(operation_root),
        guard_history_locator(guard),
    )
    _require_exact_artifact_bytes(proposal_path, canonical_json_bytes(guard))
    live_path = _resolve_runtime_locator(Path(runtime_root), live_guard_locator)
    if live_path.exists():
        raise ContinuationCasConflict(live_path)
    verify_transaction_targets_all_before(runtime_root, operation_root, package)
    return persist_lookup_authority_cas(
        runtime_root,
        authority,
        successor,
    )


def resume_initial_guard_lookup_publication(
    runtime_root: Path,
    operation_root: Path,
    package: Mapping[str, Any],
    marker: Mapping[str, Any],
    publication: Mapping[str, Any],
    guard: Mapping[str, Any],
    authority: Mapping[str, Any],
    *,
    live_guard_locator: str,
    completed_at: str,
) -> tuple[str, str, dict[str, Any]]:
    """Complete Protocol §3.1 branch 2 without changing guard bytes.

    The caller must hold the same task state lock.  Immediately before the live
    guard create/replay, this helper rechecks the exact durable publish-intent
    fence so a cancelled/stale publication cannot consume the staged guard.
    """

    package = validate_transaction_package(package)
    marker = validate_candidate_marker(marker)
    publication = validate_candidate_publication_lineage(package, marker, publication)
    if publication["state"] != "publish_intent" or publication["revision"] != 1:
        raise ContinuationCanonicalJsonError(
            "initial guard lookup recovery requires publish_intent revision 1"
        )
    guard = _validate_initial_guard_package_binding(package, guard)
    authority = _validate_existing_initial_guard_pending(
        authority,
        package,
        guard,
        live_guard_locator=live_guard_locator,
    )
    publication_path = _resolve_runtime_locator(
        Path(operation_root),
        package["guard_publication_locator"],
    )
    _require_exact_artifact_bytes(
        publication_path,
        canonical_json_bytes(publication),
    )
    proposal_path = _resolve_runtime_locator(
        Path(operation_root),
        guard_history_locator(guard),
    )
    _require_exact_artifact_bytes(proposal_path, canonical_json_bytes(guard))
    verify_transaction_targets_all_before(runtime_root, operation_root, package)

    lookup_path = _resolve_runtime_locator(Path(runtime_root), "lookup-authority.json")
    durable_authority_record, durable_authority_bytes = _read_canonical_record(lookup_path)
    try:
        durable_authority = validate_lookup_authority(durable_authority_record)
    except ContinuationCanonicalJsonError as exc:
        raise ContinuationCasConflict(lookup_path) from exc

    authority_bytes = canonical_json_bytes(authority)
    guard_bytes = canonical_json_bytes(guard)
    live_path = _resolve_runtime_locator(Path(runtime_root), live_guard_locator)
    if durable_authority_bytes != authority_bytes:
        if durable_authority["state"] != "clean" or durable_authority["pending"] is not None:
            raise ContinuationCasConflict(lookup_path)
        expected_replayed_clean = complete_lookup_authority_publication(
            authority,
            updated_at=durable_authority["updated_at"],
        )
        if canonical_json_bytes(expected_replayed_clean) != durable_authority_bytes:
            raise ContinuationCasConflict(lookup_path)
        _require_exact_artifact_bytes(live_path, guard_bytes)
        return "replayed", "replayed", durable_authority

    live_result = publish_live_guard_from_lookup_pending(
        runtime_root,
        operation_root,
        authority,
        guard,
    )
    clean = complete_lookup_authority_publication(
        authority,
        updated_at=completed_at,
    )
    lookup_result = persist_lookup_authority_cas(
        runtime_root,
        authority,
        clean,
    )
    return live_result, lookup_result, clean


def complete_initial_guard_publication_after_fresh_proof(
    runtime_root: Path,
    operation_root: Path,
    package: Mapping[str, Any],
    marker: Mapping[str, Any],
    publication: Mapping[str, Any],
    guard: Mapping[str, Any],
    authority: Mapping[str, Any],
    *,
    live_guard_locator: str,
    updated_at: str,
) -> tuple[str, dict[str, Any]]:
    """Perform only Protocol §3.1 branch-3 metadata completion.

    The caller must already hold the task state lock and complete the full
    branch-3 fresh proof: receipt absence, six all-before targets, current
    workspace/HEAD/effect evidence and concurrent-writer exclusion.  This
    helper accepts no synthetic proof flag; it verifies the durable lineage,
    exact proposal/live-guard bytes and clean lookup state, then performs only
    the publish_intent/1 -> published/2 CAS.  A response-loss replay preserves
    the first durable published bytes.
    """

    package = validate_transaction_package(package)
    marker = validate_candidate_marker(marker)
    publication = validate_candidate_publication_lineage(package, marker, publication)
    guard = _validate_initial_guard_package_binding(package, guard)
    live_guard_locator = _require_transaction_guard_locator(live_guard_locator)

    publication_path = _resolve_runtime_locator(
        Path(operation_root),
        package["guard_publication_locator"],
    )
    durable_publication_record, durable_publication_bytes = _read_canonical_record(
        publication_path
    )
    try:
        durable_publication = validate_candidate_publication_lineage(
            package,
            marker,
            durable_publication_record,
        )
    except ContinuationCanonicalJsonError as exc:
        raise ContinuationCasConflict(publication_path) from exc

    if publication["state"] == "published" and publication["revision"] == 2:
        if (
            publication["published_guard_revision"] != 1
            or publication["published_guard_digest"] != guard["guard_digest"]
            or durable_publication_bytes != canonical_json_bytes(publication)
        ):
            raise ContinuationCasConflict(publication_path)
        _verify_initial_guard_publication_snapshot(
            runtime_root,
            operation_root,
            package,
            guard,
            authority,
            live_guard_locator=live_guard_locator,
        )
        return "replayed", publication
    if publication["state"] != "publish_intent" or publication["revision"] != 1:
        raise ContinuationCanonicalJsonError(
            "initial guard metadata completion requires publish_intent revision 1 or exact published revision 2 replay"
        )

    intent_bytes = canonical_json_bytes(publication)
    if durable_publication_bytes != intent_bytes:
        if (
            durable_publication["state"] != "published"
            or durable_publication["revision"] != 2
            or durable_publication["published_guard_revision"] != 1
            or durable_publication["published_guard_digest"] != guard["guard_digest"]
        ):
            raise ContinuationCasConflict(publication_path)
        expected_replayed_publication = advance_guard_publication_to_published(
            publication,
            published_guard_digest=guard["guard_digest"],
            updated_at=durable_publication["updated_at"],
        )
        if canonical_json_bytes(expected_replayed_publication) != durable_publication_bytes:
            raise ContinuationCasConflict(publication_path)
        _verify_initial_guard_publication_snapshot(
            runtime_root,
            operation_root,
            package,
            guard,
            authority,
            live_guard_locator=live_guard_locator,
        )
        return "replayed", durable_publication

    _verify_initial_guard_publication_snapshot(
        runtime_root,
        operation_root,
        package,
        guard,
        authority,
        live_guard_locator=live_guard_locator,
    )

    published = advance_guard_publication_to_published(
        publication,
        published_guard_digest=guard["guard_digest"],
        updated_at=updated_at,
    )
    result = persist_guard_publication_cas(
        operation_root,
        publication,
        published,
    )
    return result, published


def transaction_package_digest(record: Mapping[str, Any]) -> str:
    return canonical_excluding_digest(
        TRANSACTION_PACKAGE_DOMAIN,
        record,
        ("package_digest", "published_at"),
    )


def transaction_guard_digest(record: Mapping[str, Any]) -> str:
    return canonical_excluding_digest(
        TRANSACTION_GUARD_DOMAIN,
        record,
        ("guard_digest", "updated_at"),
    )


def terminal_receipt_digest(record: Mapping[str, Any]) -> str:
    return canonical_excluding_digest(
        TERMINAL_RECEIPT_DOMAIN,
        record,
        ("receipt_digest", "published_at"),
    )


def control_v2_record_digest(record: Mapping[str, Any]) -> str:
    return canonical_projection_digest(CONTROL_V2_RECORD_DOMAIN, record, CONTROL_V2_RECORD_FIELDS)


def config_v2_record_digest(record: Mapping[str, Any]) -> str:
    return canonical_projection_digest(CONFIG_V2_RECORD_DOMAIN, record, CONFIG_V2_RECORD_FIELDS)


def migration_record_digest(record: Mapping[str, Any]) -> str:
    return canonical_projection_digest(MIGRATION_RECORD_DOMAIN, record, MIGRATION_RECORD_FIELDS)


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


def caller_request_locator(client_request_id: str) -> str:
    if _SAFE_LOCATOR_IDENTITY_RE.fullmatch(client_request_id) is None:
        raise ContinuationCanonicalJsonError("client_request_id is not a safe locator identity")
    if client_request_id.endswith("."):
        raise ContinuationCanonicalJsonError("client_request_id has a Windows-unsafe trailing dot")
    basename = client_request_id.split(".", 1)[0].upper()
    if basename in _WINDOWS_RESERVED_BASENAMES:
        raise ContinuationCanonicalJsonError("client_request_id is not a safe identity")
    return f"continuation/requests/{client_request_id}.json"


def _runtime_locator_component_redirects(path: Path) -> bool:
    if path.is_symlink():
        return True
    is_junction = getattr(path, "is_junction", None)
    if callable(is_junction) and is_junction():
        return True
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        return False
    attributes = int(getattr(metadata, "st_file_attributes", 0) or 0)
    reparse_flag = int(getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))
    return bool(attributes & reparse_flag)


def _resolve_runtime_locator(runtime_root: Path, locator: str) -> Path:
    """Resolve one protocol locator without permitting path redirection.

    Safe-locator schemas are only the first layer.  Durable protocol reads and
    writes must also reject filesystem aliases that can redirect a syntactically
    valid task-local locator outside the runtime root.
    """

    if not isinstance(locator, str) or not locator or "\\" in locator:
        raise ContinuationRequestInvalid("caller-request locator is not a safe relative path")
    segments = locator.split("/")
    if any(not segment or segment in {".", ".."} for segment in segments):
        raise ContinuationRequestInvalid("caller-request locator contains an invalid path segment")
    for segment in segments:
        if ":" in segment or segment.endswith((" ", ".")):
            raise ContinuationRequestInvalid("caller-request locator contains a Windows-unsafe path segment")
        basename = segment.split(".", 1)[0].upper()
        if basename in _WINDOWS_RESERVED_BASENAMES:
            raise ContinuationRequestInvalid("caller-request locator contains a reserved path segment")

    root = Path(os.path.abspath(os.fspath(runtime_root)))
    candidate = root.joinpath(*segments)
    try:
        if _runtime_locator_component_redirects(root):
            raise ContinuationRequestInvalid(
                "caller-request runtime root cannot be a symbolic link, junction, or reparse point",
                path=root,
            )
        current = root
        for segment in segments:
            current = current / segment
            if _runtime_locator_component_redirects(current):
                raise ContinuationRequestInvalid(
                    "caller-request locator cannot traverse a symbolic link, junction, or reparse point",
                    path=current,
                )
        resolved_root = root.resolve(strict=True)
        resolved_candidate = candidate.resolve(strict=False)
    except ContinuationRequestInvalid:
        raise
    except OSError as exc:
        raise ContinuationRequestInvalid(
            "caller-request locator cannot be validated",
            path=candidate,
        ) from exc
    if resolved_candidate != resolved_root and not resolved_candidate.is_relative_to(resolved_root):
        raise ContinuationRequestInvalid(
            "caller-request locator resolves outside the runtime root",
            path=candidate,
        )
    return candidate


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
        if not isinstance(request_file_locator, str) or _SAFE_LOCATOR_RE.fullmatch(request_file_locator) is None:
            raise ContinuationCanonicalJsonError("request_file_locator must match safe_locator")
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


def bind_caller_request_envelope(
    runtime_root: Path,
    payload: Mapping[str, Any],
    *,
    persisted_at: str,
) -> tuple[str, dict[str, Any]]:
    """Create or replay the task-instance-wide request binding.

    A valid existing record with the same canonical request is a replay even
    when the new attempt carries a later persisted_at.  A valid existing
    record bound to a different canonical request is an idempotency conflict.
    Corrupt or self-inconsistent existing bytes fail closed as request-invalid.
    """

    incoming = build_caller_request_envelope(payload, persisted_at=persisted_at)
    path = _resolve_runtime_locator(runtime_root, incoming["request_file_locator"])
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


def _write_all(fd: int, content: bytes) -> None:
    view = memoryview(content)
    while view:
        written = os.write(fd, view)
        if written <= 0:  # pragma: no cover - defensive OS boundary
            raise OSError("continuation write made no progress")
        view = view[written:]


def publish_immutable_bytes(path: Path, content: bytes) -> str:
    """Create one immutable artifact and verify exact-byte replay.

    New bytes are first written and flushed to a same-directory staging file.
    The final locator is then published with an atomic create-if-absent hard
    link, so a process crash while writing can leave only an orphan staging
    file, never a partial final artifact. Existing final bytes are replayed
    exactly and are never replaced. Windows parent-directory durability still
    has the Protocol v2 P-level limitation documented by the frozen contract.
    """

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        existing = path.read_bytes()
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise ContinuationImmutableConflict(path) from exc
    else:
        if existing != content:
            raise ContinuationImmutableConflict(path)
        return "replayed"

    temp_path = path.with_name(f".{path.name}.publish-{os.getpid()}-{time.time_ns()}")
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(temp_path, flags, 0o600)
        try:
            _write_all(fd, content)
            os.fsync(fd)
        finally:
            os.close(fd)

        try:
            os.link(temp_path, path)
        except FileExistsError:
            try:
                existing = path.read_bytes()
            except OSError as exc:
                raise ContinuationImmutableConflict(path) from exc
            if existing != content:
                raise ContinuationImmutableConflict(path)
            return "replayed"
        except OSError as exc:
            raise ContinuationImmutableConflict(path) from exc

        try:
            reopened = path.read_bytes()
        except OSError as exc:
            raise ContinuationImmutableConflict(path) from exc
        if reopened != content:
            raise ContinuationImmutableConflict(path)
        return "created"
    finally:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass


def snapshot_paths(paths: Iterable[Path]) -> list[FileSnapshot]:
    snapshots: list[FileSnapshot] = []
    seen: set[Path] = set()
    for raw_path in paths:
        path = Path(raw_path)
        if path in seen:
            continue
        seen.add(path)
        try:
            content = path.read_bytes()
        except FileNotFoundError:
            snapshots.append(FileSnapshot(path=path, existed=False, content=None))
        else:
            snapshots.append(FileSnapshot(path=path, existed=True, content=content))
    return snapshots


def _atomic_write_bytes(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(f".{path.name}.rollback-{os.getpid()}-{time.time_ns()}")
    try:
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)
        fd = os.open(temp_path, flags, 0o600)
        try:
            _write_all(fd, content)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(temp_path, path)
    finally:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass


def restore_paths(snapshots: Iterable[FileSnapshot]) -> None:
    failures: list[str] = []
    for snapshot in reversed(list(snapshots)):
        try:
            if snapshot.existed:
                assert snapshot.content is not None
                _atomic_write_bytes(snapshot.path, snapshot.content)
            else:
                snapshot.path.unlink(missing_ok=True)
        except OSError:
            failures.append(str(snapshot.path))
    if failures:
        raise ContinuationTransactionError(failures)


__all__ = [
    "CALLER_REQUEST_ENVELOPE_FIELDS",
    "CALLER_REQUEST_ENVELOPE_SCHEMA_VERSION",
    "CANDIDATE_MARKER_DOMAIN",
    "CANDIDATE_MARKER_FIELDS",
    "CANDIDATE_MARKER_RECORD_FIELDS",
    "CANDIDATE_MARKER_SCHEMA_VERSION",
    "CONFIG_V2_RECORD_DOMAIN",
    "CONFIG_V2_RECORD_FIELDS",
    "CONTROL_V2_RECORD_DOMAIN",
    "CONTROL_V2_RECORD_FIELDS",
    "ContinuationCanonicalJsonError",
    "ContinuationCasConflict",
    "ContinuationIdempotencyConflict",
    "ContinuationImmutableConflict",
    "ContinuationRequestInvalid",
    "ContinuationTransactionError",
    "advance_guard_publication_to_publish_intent",
    "advance_guard_publication_to_published",
    "bind_caller_request_envelope",
    "build_caller_request_envelope",
    "initialize_guard_publication_record",
    "initialize_lookup_authority_record",
    "FINALIZE_OPERATION_DOMAIN",
    "FINALIZE_REQUEST_DOMAIN",
    "FINALIZE_SCOPE_DOMAIN",
    "FileSnapshot",
    "InitialGuardRecoverySnapshot",
    "InitialGuardRecoveryPrefixDecision",
    "GUARD_PUBLICATION_DIGEST_FIELDS",
    "GUARD_PUBLICATION_DOMAIN",
    "GUARD_PUBLICATION_RECORD_FIELDS",
    "GUARD_PUBLICATION_SCHEMA_VERSION",
    "LOOKUP_AUTHORITY_DIGEST_FIELDS",
    "LOOKUP_AUTHORITY_DOMAIN",
    "LOOKUP_AUTHORITY_RECORD_FIELDS",
    "LOOKUP_AUTHORITY_SCHEMA_VERSION",
    "LOOKUP_PENDING_FIELDS",
    "MIGRATION_RECORD_DOMAIN",
    "MIGRATION_RECORD_FIELDS",
    "WORKSPACE_CONTENT_DOMAIN",
    "REQUEST_PAYLOAD_FIELDS",
    "TERMINAL_RECEIPT_DOMAIN",
    "TRANSACTION_GUARD_DOMAIN",
    "TRANSACTION_GUARD_LOCATOR",
    "TRANSACTION_GUARD_RECORD_FIELDS",
    "TRANSACTION_GUARD_SCHEMA_VERSION",
    "TRANSACTION_GUARD_STATES",
    "TRANSACTION_PACKAGE_DOMAIN",
    "TRANSACTION_PACKAGE_FIELDS",
    "TRANSACTION_PACKAGE_SCHEMA_VERSION",
    "build_candidate_marker",
    "build_initial_guard_lookup_pending",
    "build_initial_guard_publication",
    "build_initial_lookup_authority",
    "build_initial_transaction_guard",
    "candidate_marker_digest",
    "caller_request_locator",
    "canonical_domain_digest",
    "canonical_excluding_digest",
    "canonical_json_bytes",
    "canonical_projection",
    "canonical_projection_digest",
    "classify_initial_guard_recovery_prefix",
    "complete_initial_guard_publication_after_fresh_proof",
    "config_v2_record_digest",
    "control_v2_record_digest",
    "finalize_scope_id",
    "guard_publication_digest",
    "guard_history_locator",
    "initial_guard_publication_digest",
    "migration_record_digest",
    "lookup_authority_record_digest",
    "persist_guard_publication_cas",
    "persist_initial_guard_pending_after_fresh_gates",
    "persist_lookup_authority_cas",
    "publish_live_guard_from_lookup_pending",
    "operation_id",
    "publish_immutable_bytes",
    "publish_transaction_guard_proposal",
    "read_initial_guard_recovery_snapshot",
    "request_payload_digest",
    "resume_initial_guard_lookup_publication",
    "restore_paths",
    "snapshot_paths",
    "terminal_receipt_digest",
    "transaction_guard_digest",
    "transaction_package_digest",
    "advance_lookup_authority_to_publishing_create",
    "complete_lookup_authority_publication",
    "validate_transaction_package",
    "validate_candidate_marker",
    "validate_candidate_publication_lineage",
    "validate_caller_request_envelope",
    "validate_guard_publication_progress_record",
    "validate_initial_guard_publication",
    "validate_lookup_authority",
    "validate_transaction_guard",
    "verify_transaction_targets_all_before",
    "workspace_content_digest",
]
