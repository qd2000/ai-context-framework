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


def validate_initial_guard_publication(record: Mapping[str, Any]) -> dict[str, Any]:
    """Validate the exact revision-0 publication proof bound into a candidate marker."""

    if not isinstance(record, Mapping):
        raise ContinuationCanonicalJsonError("guard publication must be an object")
    _require_exact_fields(record, GUARD_PUBLICATION_RECORD_FIELDS, label="guard publication")
    if record["schema_version"] != GUARD_PUBLICATION_SCHEMA_VERSION:
        raise ContinuationCanonicalJsonError("guard publication schema_version is invalid")
    _require_safe_identity(record["task_instance_id"], label="task_instance_id")
    _require_safe_identity(record["operation_id"], label="operation_id")
    _require_safe_identity(record["transaction_epoch"], label="transaction_epoch")
    _require_digest(record["package_digest"], label="package_digest")
    if (
        record["state"] != "not_attempted"
        or type(record["revision"]) is not int
        or record["revision"] != 0
    ):
        raise ContinuationCanonicalJsonError(
            "candidate marker requires the initial not_attempted revision-0 publication proof"
        )
    if record["published_guard_revision"] is not None or record["published_guard_digest"] is not None:
        raise ContinuationCanonicalJsonError("initial guard publication cannot already bind a guard")
    if record["initial_guard_cancellation"] is not None:
        raise ContinuationCanonicalJsonError("initial guard publication cannot already be cancelled")
    _require_digest(record["record_digest"], label="guard publication record_digest")
    _require_timestamp(record["updated_at"], label="guard publication updated_at")
    expected_digest = guard_publication_digest(record)
    if record["record_digest"] != expected_digest:
        raise ContinuationCanonicalJsonError("guard publication record_digest does not match content")
    return dict(record)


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
    "ContinuationIdempotencyConflict",
    "ContinuationImmutableConflict",
    "ContinuationRequestInvalid",
    "ContinuationTransactionError",
    "bind_caller_request_envelope",
    "build_caller_request_envelope",
    "FINALIZE_OPERATION_DOMAIN",
    "FINALIZE_REQUEST_DOMAIN",
    "FINALIZE_SCOPE_DOMAIN",
    "FileSnapshot",
    "GUARD_PUBLICATION_DIGEST_FIELDS",
    "GUARD_PUBLICATION_DOMAIN",
    "GUARD_PUBLICATION_RECORD_FIELDS",
    "GUARD_PUBLICATION_SCHEMA_VERSION",
    "MIGRATION_RECORD_DOMAIN",
    "MIGRATION_RECORD_FIELDS",
    "REQUEST_PAYLOAD_FIELDS",
    "TERMINAL_RECEIPT_DOMAIN",
    "TRANSACTION_GUARD_DOMAIN",
    "TRANSACTION_PACKAGE_DOMAIN",
    "TRANSACTION_PACKAGE_FIELDS",
    "TRANSACTION_PACKAGE_SCHEMA_VERSION",
    "build_candidate_marker",
    "build_initial_guard_publication",
    "candidate_marker_digest",
    "caller_request_locator",
    "canonical_domain_digest",
    "canonical_excluding_digest",
    "canonical_json_bytes",
    "canonical_projection",
    "canonical_projection_digest",
    "config_v2_record_digest",
    "control_v2_record_digest",
    "finalize_scope_id",
    "guard_publication_digest",
    "migration_record_digest",
    "operation_id",
    "publish_immutable_bytes",
    "request_payload_digest",
    "restore_paths",
    "snapshot_paths",
    "terminal_receipt_digest",
    "transaction_guard_digest",
    "transaction_package_digest",
    "validate_transaction_package",
    "validate_candidate_marker",
    "validate_caller_request_envelope",
    "validate_initial_guard_publication",
]
