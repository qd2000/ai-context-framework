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
from typing import Any, Callable, Iterable, Mapping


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


class ContinuationTargetBeforeImageDrift(ContinuationCasConflict):
    """A live canonical target no longer matches its package before-image."""


class ContinuationLookupIncomplete(RuntimeError):
    """Bounded durable lookup evidence is missing, unreadable, or over budget."""

    def __init__(self, message: str, *, path: Path | None = None) -> None:
        super().__init__(message)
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
CANONICAL_RESULT_DOMAIN = "acf.finalize.result.v1"
CONTROL_V2_RECORD_DOMAIN = "acf.finalize.control-v2.v1"
CONFIG_V2_RECORD_DOMAIN = "acf.finalize.config-v2.v1"
MIGRATION_RECORD_DOMAIN = "acf.finalize.migration.v1"
WORKSPACE_CONTENT_DOMAIN = "acf.finalize.workspace-content.v1"
WORKSPACE_COMPONENTS_SCHEMA_VERSION = "acf.continuation.workspace-components.v1"
WORKSPACE_FINGERPRINT_SCHEMA_VERSION = "acf.continuation.workspace-fingerprint.v1"
WORKSPACE_FINGERPRINT_DOMAIN = "acf.finalize.workspace-fingerprint.v1"
PREPARED_WORKSPACE_SNAPSHOT_DOMAIN = "acf.finalize.prepared-workspace-snapshot.v1"
WORKSPACE_COMPONENT_DOMAINS = {
    "index_stage": "acf.finalize.workspace.index-stage.v1",
    "tracked_dirty": "acf.finalize.workspace.tracked-dirty.v1",
    "untracked": "acf.finalize.workspace.untracked.v1",
    "rename_copy": "acf.finalize.workspace.rename-copy.v1",
    "symlink": "acf.finalize.workspace.symlink.v1",
    "stat_only": "acf.finalize.workspace.stat-only.v1",
    "submodule": "acf.finalize.workspace.submodule.v1",
}
WORKSPACE_COMPONENTS_FIELDS = (
    "schema_version",
    "snapshot_version",
    "head",
    "index_stage",
    "tracked_dirty",
    "untracked",
    "rename_copy",
    "symlink",
    "stat_only",
    "submodule",
    "sampled_at",
)
WORKSPACE_FINGERPRINT_FIELDS = (
    "schema_version",
    "snapshot_version",
    "head",
    "index_stage_digest",
    "tracked_dirty_digest",
    "untracked_digest",
    "rename_copy_digest",
    "symlink_digest",
    "stat_only_digest",
    "submodule_digest",
    "fingerprint_digest",
    "sampled_at",
)
WORKSPACE_FINGERPRINT_DIGEST_FIELDS = WORKSPACE_FINGERPRINT_FIELDS[:-2]
WORKSPACE_COMPONENT_ENTRY_FIELDS = {
    "index_stage": ("path", "mode", "oid", "stage"),
    "tracked_dirty": (
        "path",
        "staged_state",
        "staged_digest",
        "unstaged_state",
        "unstaged_digest",
    ),
    "untracked": ("path", "kind", "content_digest", "symlink_target"),
    "rename_copy": ("kind", "source", "destination"),
    "symlink": ("path", "target"),
    "stat_only": ("path",),
    "submodule": ("path", "head", "index_head", "dirty"),
}
EFFECT_JOURNAL_SCHEMA_VERSION = "acf.continuation.effect-journal-projection.v1"
EFFECT_JOURNAL_DOMAIN = "acf.finalize.effect-journal.v1"
EFFECT_SNAPSHOT_SCHEMA_VERSION = "acf.continuation.effect-snapshot.v1"
EFFECT_SNAPSHOT_DOMAIN = "acf.finalize.effect-snapshot.v1"
EFFECT_CONTRACT_SCHEMA_VERSION = "acf.continuation.effect-contract.v1"
EFFECT_CONTRACT_DOMAIN = "acf.finalize.effect-contract.v1"
EFFECT_JOURNAL_FIELDS = ("schema_version", "journal_revision", "entries")
EFFECT_JOURNAL_ENTRY_FIELDS = (
    "effect_id",
    "effect_contract_digest",
    "status",
    "external_identity",
    "responsibility",
    "local_writer_live",
    "terminality",
)
EFFECT_SNAPSHOT_FIELDS = (
    "schema_version",
    "effect_journal_revision",
    "effect_journal_digest",
    "effect_journal_entry_count",
    "unresolved_effect_count",
    "covered_effect_ids",
    "effect_id",
    "effect_contract_digest",
    "status",
    "external_identity",
    "responsibility",
    "local_writer_live",
    "terminality",
    "snapshot_digest",
    "sampled_at",
)
EFFECT_CONTRACT_FIELDS = (
    "schema_version",
    "effect_contract_id",
    "effect_kind",
    "allowed_proposed_states",
    "requires_external_identity",
    "contract_digest",
)
EFFECT_STATUSES = frozenset({"none", "prepared", "submitted", "acknowledged", "failed", "unknown"})
EFFECT_RESPONSIBILITIES = frozenset(
    {"none", "current_owner", "external_system", "reconciler", "unknown"}
)
EFFECT_TERMINALITIES = frozenset({"none", "nonterminal", "terminal", "unknown"})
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
GUARD_PROPOSAL_CANCELLATION_SCHEMA_VERSION = (
    "acf.continuation.guard-proposal-cancellation.v1"
)
GUARD_PROPOSAL_CANCELLATION_DOMAIN = "acf.finalize.guard-proposal-cancellation.v1"
GUARD_PROPOSAL_CANCELLATION_DIGEST_FIELDS = (
    "schema_version",
    "task_instance_id",
    "operation_id",
    "authority_epoch",
    "source_authority_revision",
    "source_record_revision",
    "source_authority_digest",
    "pending",
    "expected_guard",
    "reason",
    "previous_cancellation",
    "published_at",
)
GUARD_PROPOSAL_CANCELLATION_RECORD_FIELDS = (
    *GUARD_PROPOSAL_CANCELLATION_DIGEST_FIELDS,
    "cancellation_digest",
)
GUARD_PROPOSAL_CANCELLATION_REASONS = frozenset(
    {"authority_expired", "authority_revoked", "credential_epoch_changed"}
)
# Protocol requires a bounded cancellation walk but does not freeze a dedicated
# chain-count constant.  Keep the production reader deliberately conservative
# and fixed (not caller-expandable) until that value is separately frozen.
GUARD_CANCELLATION_CHAIN_MAX_DEPTH = 64
GUARD_CANCELLATION_RECORD_MAX_BYTES = 1024 * 1024
GUARD_CANCELLATION_CHAIN_MAX_BYTES = 8 * 1024 * 1024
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
TRANSACTION_TARGET_LAYOUT = (
    ("state.json", frozenset({"write_after"})),
    ("rounds.json", frozenset({"write_after", "preserve_current"})),
    ("workspace.json", frozenset({"write_after", "preserve_current"})),
    ("last_run.json", frozenset({"write_after"})),
    ("coordination.json", frozenset({"write_after", "preserve_current"})),
    ("lease.json", frozenset({"delete_after"})),
)
TRANSACTION_DURABILITY_LEVELS = frozenset({"E", "P", "R", "L"})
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


@dataclass(frozen=True)
class RuntimeGitIndexStageEntry:
    """One byte-faithful Git index entry from a runtime observation.

    This is deliberately not a ``workspace-components.v1`` record.  It is a
    partial runtime observation that can later feed the complete workspace
    sampler without accidentally granting recovery authority on its own.
    """

    path: str
    raw_path: bytes
    mode: str
    oid: str
    stage: int


def _require_workspace_path(value: Any, *, label: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 4096:
        raise ContinuationCanonicalJsonError(
            f"{label} must be a non-empty repository-relative path up to 4096 characters"
        )
    if value.startswith(("/", "\\")) or "\\" in value or ":" in value or "\x00" in value:
        raise ContinuationCanonicalJsonError(f"{label} is not a safe repository-relative path")
    segments = value.split("/")
    for segment in segments:
        if not segment or segment in {".", ".."} or segment.endswith((".", " ")):
            raise ContinuationCanonicalJsonError(f"{label} contains an unsafe path segment")
        basename = segment.split(".", 1)[0].upper()
        if basename in _WINDOWS_RESERVED_BASENAMES:
            raise ContinuationCanonicalJsonError(f"{label} uses a Windows reserved device name")
    return value


def _workspace_path_sort_key(value: str) -> bytes:
    return value.encode("utf-8")


def parse_runtime_git_index_stage(
    raw: bytes,
    *,
    head: str,
) -> tuple[RuntimeGitIndexStageEntry, ...]:
    """Parse ``git ls-files --stage -z`` without lossy path decoding.

    The parser accepts only the subset of index modes Protocol v2 can later
    represent.  Gitlinks and sparse-directory entries fail closed instead of
    being filtered from the observation.
    """

    if not isinstance(raw, bytes):
        raise ContinuationCanonicalJsonError("runtime Git index observation must be bytes")
    if not isinstance(head, str) or _EXPECTED_HEAD_RE.fullmatch(head) is None:
        raise ContinuationCanonicalJsonError("runtime Git HEAD must be lowercase 40-64 hex")
    if raw and not raw.endswith(b"\x00"):
        raise ContinuationCanonicalJsonError("runtime Git index observation is truncated")

    oid_length = len(head)
    alias_spellings: dict[str, str] = {}
    logical_keys: set[tuple[str, int]] = set()
    parsed: list[RuntimeGitIndexStageEntry] = []
    records = raw[:-1].split(b"\x00") if raw else []
    for index, record in enumerate(records):
        if not record:
            raise ContinuationCanonicalJsonError("runtime Git index contains an empty record")
        try:
            metadata, raw_path = record.split(b"\t", 1)
        except ValueError as exc:
            raise ContinuationCanonicalJsonError(
                f"runtime Git index record {index} is missing its path separator"
            ) from exc
        if not raw_path:
            raise ContinuationCanonicalJsonError(
                f"runtime Git index record {index} has an empty path"
            )
        try:
            metadata_text = metadata.decode("ascii")
        except UnicodeDecodeError as exc:
            raise ContinuationCanonicalJsonError(
                f"runtime Git index record {index} metadata is not ASCII"
            ) from exc
        metadata_parts = metadata_text.split(" ")
        if len(metadata_parts) != 3 or any(not part for part in metadata_parts):
            raise ContinuationCanonicalJsonError(
                f"runtime Git index record {index} metadata is malformed"
            )
        mode, oid, stage_text = metadata_parts
        if mode == "160000":
            raise ContinuationCanonicalJsonError(
                "Protocol v2 runtime workspace observation rejects Git gitlinks"
            )
        if mode not in {"100644", "100755", "120000"}:
            raise ContinuationCanonicalJsonError("runtime Git index mode is unsupported")
        if len(oid) != oid_length or _EXPECTED_HEAD_RE.fullmatch(oid) is None:
            raise ContinuationCanonicalJsonError(
                "runtime Git index oid does not match the repository object format"
            )
        if stage_text not in {"0", "1", "2", "3"}:
            raise ContinuationCanonicalJsonError("runtime Git index stage is invalid")
        stage = int(stage_text)
        try:
            path = raw_path.decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            raise ContinuationCanonicalJsonError(
                f"runtime Git index record {index} path is not strict UTF-8"
            ) from exc
        if path.encode("utf-8") != raw_path:
            raise ContinuationCanonicalJsonError(
                f"runtime Git index record {index} path does not round-trip to the observed bytes"
            )
        path = _require_workspace_path(path, label=f"runtime Git index record {index} path")
        alias = path.casefold()
        prior = alias_spellings.get(alias)
        if prior is not None and prior != path:
            raise ContinuationCanonicalJsonError(
                f"runtime Git index contains a Windows case-fold alias: {prior!r} / {path!r}"
            )
        alias_spellings[alias] = path
        logical_key = (path, stage)
        if logical_key in logical_keys:
            raise ContinuationCanonicalJsonError(
                "runtime Git index contains a duplicate (path, stage) entry"
            )
        logical_keys.add(logical_key)
        parsed.append(
            RuntimeGitIndexStageEntry(
                path=path,
                raw_path=raw_path,
                mode=mode,
                oid=oid,
                stage=stage,
            )
        )

    parsed.sort(key=lambda entry: (entry.raw_path, entry.stage))
    return tuple(parsed)


def validate_runtime_git_head_tree(raw: bytes, *, head: str) -> None:
    """Validate a fixed-HEAD ``git ls-tree -r -z`` for unsupported gitlinks."""

    if not isinstance(raw, bytes):
        raise ContinuationCanonicalJsonError("runtime Git HEAD tree observation must be bytes")
    if not isinstance(head, str) or _EXPECTED_HEAD_RE.fullmatch(head) is None:
        raise ContinuationCanonicalJsonError("runtime Git HEAD must be lowercase 40-64 hex")
    if raw and not raw.endswith(b"\x00"):
        raise ContinuationCanonicalJsonError("runtime Git HEAD tree observation is truncated")

    oid_length = len(head)
    alias_spellings: dict[str, str] = {}
    records = raw[:-1].split(b"\x00") if raw else []
    for index, record in enumerate(records):
        if not record:
            raise ContinuationCanonicalJsonError("runtime Git HEAD tree contains an empty record")
        try:
            metadata, raw_path = record.split(b"\t", 1)
        except ValueError as exc:
            raise ContinuationCanonicalJsonError(
                f"runtime Git HEAD tree record {index} is missing its path separator"
            ) from exc
        try:
            metadata_text = metadata.decode("ascii")
        except UnicodeDecodeError as exc:
            raise ContinuationCanonicalJsonError(
                f"runtime Git HEAD tree record {index} metadata is not ASCII"
            ) from exc
        metadata_parts = metadata_text.split(" ")
        if len(metadata_parts) != 3 or any(not part for part in metadata_parts):
            raise ContinuationCanonicalJsonError(
                f"runtime Git HEAD tree record {index} metadata is malformed"
            )
        mode, object_type, oid = metadata_parts
        if mode == "160000" or object_type == "commit":
            raise ContinuationCanonicalJsonError(
                "Protocol v2 runtime workspace observation rejects Git gitlinks"
            )
        if mode not in {"100644", "100755", "120000"} or object_type != "blob":
            raise ContinuationCanonicalJsonError("runtime Git HEAD tree entry is unsupported")
        if len(oid) != oid_length or _EXPECTED_HEAD_RE.fullmatch(oid) is None:
            raise ContinuationCanonicalJsonError(
                "runtime Git HEAD tree oid does not match the repository object format"
            )
        try:
            path = raw_path.decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            raise ContinuationCanonicalJsonError(
                f"runtime Git HEAD tree record {index} path is not strict UTF-8"
            ) from exc
        if path.encode("utf-8") != raw_path:
            raise ContinuationCanonicalJsonError(
                f"runtime Git HEAD tree record {index} path does not round-trip"
            )
        path = _require_workspace_path(path, label=f"runtime Git HEAD tree record {index} path")
        alias = path.casefold()
        prior = alias_spellings.get(alias)
        if prior is not None and prior != path:
            raise ContinuationCanonicalJsonError(
                f"runtime Git HEAD tree contains a Windows case-fold alias: {prior!r} / {path!r}"
            )
        alias_spellings[alias] = path


def _workspace_detached_copy(value: Mapping[str, Any]) -> dict[str, Any]:
    return json.loads(canonical_json_bytes(value).decode("utf-8"))


def _validate_workspace_components_structure(
    record: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[tuple[str, int, str], str]]:
    if not isinstance(record, Mapping):
        raise ContinuationCanonicalJsonError("workspace components must be an object")
    _require_exact_fields(record, WORKSPACE_COMPONENTS_FIELDS, label="workspace components")
    if record["schema_version"] != WORKSPACE_COMPONENTS_SCHEMA_VERSION:
        raise ContinuationCanonicalJsonError("workspace components schema_version is invalid")
    if type(record["snapshot_version"]) is not int or record["snapshot_version"] != 1:
        raise ContinuationCanonicalJsonError("workspace components snapshot_version must be 1")
    head = record["head"]
    if not isinstance(head, str) or _EXPECTED_HEAD_RE.fullmatch(head) is None:
        raise ContinuationCanonicalJsonError("workspace components head must be lowercase 40-64 hex")
    _require_timestamp(record["sampled_at"], label="workspace components sampled_at")

    alias_spellings: dict[str, str] = {}
    required_witnesses: dict[tuple[str, int, str], str] = {}

    def register_path(path: str, *, label: str) -> str:
        checked = _require_workspace_path(path, label=label)
        alias = checked.casefold()
        prior = alias_spellings.get(alias)
        if prior is not None and prior != checked:
            raise ContinuationCanonicalJsonError(
                f"workspace paths contain a Windows case-fold alias: {prior!r} / {checked!r}"
            )
        alias_spellings[alias] = checked
        return checked

    for component in WORKSPACE_COMPONENT_DOMAINS:
        entries = record[component]
        if not isinstance(entries, list):
            raise ContinuationCanonicalJsonError(f"workspace component {component} must be an array")
        if component == "submodule" and entries:
            raise ContinuationCanonicalJsonError("Protocol v2 workspace submodule component must be empty")
        canonical_entries: list[bytes] = []
        logical_keys: list[Any] = []
        sort_keys: list[Any] = []
        for index, entry in enumerate(entries):
            if not isinstance(entry, Mapping):
                raise ContinuationCanonicalJsonError(
                    f"workspace component {component}[{index}] must be an object"
                )
            _require_exact_fields(
                entry,
                WORKSPACE_COMPONENT_ENTRY_FIELDS[component],
                label=f"workspace component {component}[{index}]",
            )
            canonical_entries.append(canonical_json_bytes(entry))

            if component == "index_stage":
                path = register_path(entry["path"], label=f"{component}[{index}].path")
                mode = entry["mode"]
                if not isinstance(mode, str) or re.fullmatch(r"[0-7]{6}", mode) is None:
                    raise ContinuationCanonicalJsonError("workspace index mode must be six octal digits")
                if mode not in {"100644", "100755", "120000"}:
                    raise ContinuationCanonicalJsonError("workspace index mode is unsupported")
                oid = entry["oid"]
                if not isinstance(oid, str) or _EXPECTED_HEAD_RE.fullmatch(oid) is None:
                    raise ContinuationCanonicalJsonError("workspace index oid must be lowercase 40-64 hex")
                stage = entry["stage"]
                if type(stage) is not int or stage not in {0, 1, 2, 3}:
                    raise ContinuationCanonicalJsonError("workspace index stage is invalid")
                logical_keys.append((path, stage))
                sort_keys.append((_workspace_path_sort_key(path), stage))
            elif component == "tracked_dirty":
                path = register_path(entry["path"], label=f"{component}[{index}].path")
                for prefix in ("staged", "unstaged"):
                    state = entry[f"{prefix}_state"]
                    digest = entry[f"{prefix}_digest"]
                    if not isinstance(state, str) or state not in {"present", "absent"}:
                        raise ContinuationCanonicalJsonError(
                            f"workspace tracked {prefix}_state is invalid"
                        )
                    if state == "present":
                        _require_digest(digest, label=f"{component}[{index}].{prefix}_digest")
                        required_witnesses[(component, index, f"{prefix}_digest")] = digest
                    elif digest is not None:
                        raise ContinuationCanonicalJsonError(
                            f"workspace tracked absent {prefix} state requires null digest"
                        )
                logical_keys.append(path)
                sort_keys.append(_workspace_path_sort_key(path))
            elif component == "untracked":
                path = register_path(entry["path"], label=f"{component}[{index}].path")
                kind = entry["kind"]
                if not isinstance(kind, str):
                    raise ContinuationCanonicalJsonError("workspace untracked kind is invalid")
                if kind == "file":
                    digest = _require_digest(
                        entry["content_digest"], label=f"{component}[{index}].content_digest"
                    )
                    if entry["symlink_target"] is not None:
                        raise ContinuationCanonicalJsonError(
                            "workspace untracked file requires null symlink_target"
                        )
                    required_witnesses[(component, index, "content_digest")] = digest
                elif kind == "symlink":
                    if entry["content_digest"] is not None:
                        raise ContinuationCanonicalJsonError(
                            "workspace untracked symlink requires null content_digest"
                        )
                    target = entry["symlink_target"]
                    if not isinstance(target, str) or not target or len(target) > 4096:
                        raise ContinuationCanonicalJsonError(
                            "workspace untracked symlink target is invalid"
                        )
                else:
                    raise ContinuationCanonicalJsonError("workspace untracked kind is invalid")
                logical_keys.append(path)
                sort_keys.append(_workspace_path_sort_key(path))
            elif component == "rename_copy":
                kind = entry["kind"]
                if not isinstance(kind, str) or kind not in {"rename", "copy"}:
                    raise ContinuationCanonicalJsonError("workspace rename_copy kind is invalid")
                source = register_path(entry["source"], label=f"{component}[{index}].source")
                destination = register_path(
                    entry["destination"], label=f"{component}[{index}].destination"
                )
                sort_keys.append(
                    (_workspace_path_sort_key(source), _workspace_path_sort_key(destination), kind)
                )
                logical_keys.append((source, destination, kind))
            elif component == "symlink":
                path = register_path(entry["path"], label=f"{component}[{index}].path")
                target = entry["target"]
                if not isinstance(target, str) or not target or len(target) > 4096:
                    raise ContinuationCanonicalJsonError("workspace symlink target is invalid")
                logical_keys.append(path)
                sort_keys.append(_workspace_path_sort_key(path))
            elif component == "stat_only":
                path = register_path(entry["path"], label=f"{component}[{index}].path")
                logical_keys.append(path)
                sort_keys.append(_workspace_path_sort_key(path))

        if len(set(canonical_entries)) != len(canonical_entries):
            raise ContinuationCanonicalJsonError(f"workspace component {component} contains duplicates")
        if len(set(logical_keys)) != len(logical_keys):
            raise ContinuationCanonicalJsonError(
                f"workspace component {component} contains duplicate logical entries"
            )
        if sort_keys != sorted(sort_keys):
            raise ContinuationCanonicalJsonError(
                f"workspace component {component} is not in frozen canonical order"
            )

    return _workspace_detached_copy(record), required_witnesses


def validate_workspace_components(
    record: Mapping[str, Any],
    *,
    content_witnesses: Mapping[tuple[str, int, str], bytes],
) -> dict[str, Any]:
    """Validate typed workspace structure and all raw-byte content witnesses.

    The result proves self-consistency of the supplied evidence only. Runtime
    freshness, complete Git enumeration and concurrent-writer exclusion remain
    separate outer-sampler obligations.
    """

    validated, required_witnesses = _validate_workspace_components_structure(record)
    if not isinstance(content_witnesses, Mapping):
        raise ContinuationCanonicalJsonError("workspace content_witnesses must be a mapping")
    supplied_witness_keys = set(content_witnesses)
    for key in supplied_witness_keys:
        if (
            not isinstance(key, tuple)
            or len(key) != 3
            or not isinstance(key[0], str)
            or type(key[1]) is not int
            or not isinstance(key[2], str)
        ):
            raise ContinuationCanonicalJsonError("workspace content witness key is invalid")
    if supplied_witness_keys != set(required_witnesses):
        raise ContinuationCanonicalJsonError(
            "workspace content witnesses do not exactly cover present content digests"
        )
    for key, expected_digest in required_witnesses.items():
        content = content_witnesses[key]
        if not isinstance(content, bytes):
            raise ContinuationCanonicalJsonError("workspace content witness must contain exact bytes")
        if workspace_content_digest(content) != expected_digest:
            raise ContinuationCanonicalJsonError("workspace content witness digest does not match")
    return validated


def workspace_component_digests(record: Mapping[str, Any]) -> dict[str, str]:
    """Compute frozen component projections after structural validation only."""

    validated, _ = _validate_workspace_components_structure(record)
    result: dict[str, str] = {}
    for component, domain in WORKSPACE_COMPONENT_DOMAINS.items():
        projection = {
            "schema_version": validated["schema_version"],
            "snapshot_version": validated["snapshot_version"],
            "entries": validated[component],
        }
        result[f"{component}_digest"] = canonical_domain_digest(domain, projection)
    return result


def workspace_fingerprint_digest(record: Mapping[str, Any]) -> str:
    if not isinstance(record, Mapping):
        raise ContinuationCanonicalJsonError("workspace fingerprint must be an object")
    _require_exact_fields(record, WORKSPACE_FINGERPRINT_FIELDS, label="workspace fingerprint")
    if record["schema_version"] != WORKSPACE_FINGERPRINT_SCHEMA_VERSION:
        raise ContinuationCanonicalJsonError("workspace fingerprint schema_version is invalid")
    if type(record["snapshot_version"]) is not int or record["snapshot_version"] != 1:
        raise ContinuationCanonicalJsonError("workspace fingerprint snapshot_version must be 1")
    head = record["head"]
    if not isinstance(head, str) or _EXPECTED_HEAD_RE.fullmatch(head) is None:
        raise ContinuationCanonicalJsonError("workspace fingerprint head is invalid")
    for field in WORKSPACE_FINGERPRINT_DIGEST_FIELDS[3:]:
        _require_digest(record[field], label=field)
    _require_digest(record["fingerprint_digest"], label="fingerprint_digest")
    _require_timestamp(record["sampled_at"], label="workspace fingerprint sampled_at")
    return canonical_projection_digest(
        WORKSPACE_FINGERPRINT_DOMAIN, record, WORKSPACE_FINGERPRINT_DIGEST_FIELDS
    )


def build_workspace_fingerprint(
    record: Mapping[str, Any],
) -> dict[str, Any]:
    """Build the typed fingerprint from an already sampled structural record.

    This digest builder does not prove raw content witnesses or sampler freshness.
    Call ``validate_workspace_components`` before using the result as evidence.
    """

    validated, _ = _validate_workspace_components_structure(record)
    fingerprint: dict[str, Any] = {
        "schema_version": WORKSPACE_FINGERPRINT_SCHEMA_VERSION,
        "snapshot_version": validated["snapshot_version"],
        "head": validated["head"],
        **workspace_component_digests(validated),
        "fingerprint_digest": "0" * 64,
        "sampled_at": validated["sampled_at"],
    }
    fingerprint["fingerprint_digest"] = workspace_fingerprint_digest(fingerprint)
    return fingerprint


def validate_workspace_fingerprint(record: Mapping[str, Any]) -> dict[str, Any]:
    calculated = workspace_fingerprint_digest(record)
    if record["fingerprint_digest"] != calculated:
        raise ContinuationCanonicalJsonError("workspace fingerprint digest does not match content")
    return _workspace_detached_copy(record)


def prepared_workspace_snapshot_digest(
    record: Mapping[str, Any],
) -> str:
    """Compute the frozen prepared-workspace projection digest.

    Raw content witness verification is intentionally separate so Closure golden
    vectors can be recomputed from their typed record alone.
    """

    validated, _ = _validate_workspace_components_structure(record)
    projection = {field: validated[field] for field in WORKSPACE_COMPONENTS_FIELDS if field != "sampled_at"}
    return canonical_domain_digest(PREPARED_WORKSPACE_SNAPSHOT_DOMAIN, projection)


def validate_prepared_workspace_binding(
    package: Mapping[str, Any],
    components: Mapping[str, Any],
    fingerprint: Mapping[str, Any],
    *,
    content_witnesses: Mapping[tuple[str, int, str], bytes],
) -> dict[str, Any]:
    metadata_binding = validate_prepared_workspace_metadata_binding(
        package,
        components,
        fingerprint,
    )
    validated_components = validate_workspace_components(
        components, content_witnesses=content_witnesses
    )
    if canonical_json_bytes(validated_components) != canonical_json_bytes(
        metadata_binding["components"]
    ):
        raise ContinuationCanonicalJsonError(
            "prepared workspace content validation changed component bytes"
        )
    return {
        **metadata_binding,
        "components": validated_components,
    }


def validate_prepared_workspace_metadata_binding(
    package: Mapping[str, Any],
    components: Mapping[str, Any],
    fingerprint: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate frozen prepared-workspace metadata without rereading workspace bytes.

    Initial prepare still requires ``validate_prepared_workspace_binding`` with
    exact content witnesses.  This narrower validator exists for response-loss
    replay after the initial guard has already been durably consumed: immutable
    prepared bytes must remain self-consistent, while current user workspace
    drift is review evidence rather than a reason to block metadata completion.
    """

    validated_package = validate_transaction_package(package)
    validated_components, _ = _validate_workspace_components_structure(components)
    validated_fingerprint = validate_workspace_fingerprint(fingerprint)
    expected_fingerprint = build_workspace_fingerprint(validated_components)
    if canonical_json_bytes(validated_fingerprint) != canonical_json_bytes(expected_fingerprint):
        raise ContinuationCanonicalJsonError(
            "prepared workspace fingerprint does not match components"
        )
    if validated_package["expected_head"] != validated_components["head"]:
        raise ContinuationCanonicalJsonError("prepared workspace head does not match package")
    if validated_package["prepared_workspace_fingerprint"] != validated_fingerprint["fingerprint_digest"]:
        raise ContinuationCanonicalJsonError(
            "prepared workspace fingerprint digest does not match package"
        )
    snapshot_digest = prepared_workspace_snapshot_digest(validated_components)
    if validated_package["prepared_workspace_snapshot_digest"] != snapshot_digest:
        raise ContinuationCanonicalJsonError(
            "prepared workspace snapshot digest does not match package"
        )
    return {
        "components": validated_components,
        "fingerprint": validated_fingerprint,
        "snapshot_digest": snapshot_digest,
    }


def verify_prepared_workspace_components(
    operation_root: Path,
    package: Mapping[str, Any],
    components: Mapping[str, Any],
    fingerprint: Mapping[str, Any],
) -> dict[str, Any]:
    """Reopen an existing immutable prepared-workspace record for replay.

    This performs no publication and does not assert that the *current*
    checkout still equals the prepare snapshot.  It is therefore suitable only
    after durable guard consumption, or as a precursor to a separate fresh
    strict workspace gate.
    """

    binding = validate_prepared_workspace_metadata_binding(
        package,
        components,
        fingerprint,
    )
    validated_package = validate_transaction_package(package)
    locator = validated_package["prepared_workspace_snapshot_locator"]
    path = _resolve_runtime_locator(Path(operation_root), locator)
    expected = canonical_json_bytes(binding["components"])
    _require_exact_artifact_bytes(path, expected)
    return {
        "publication": "replayed",
        "locator": locator,
        "snapshot_digest": binding["snapshot_digest"],
        "fingerprint_digest": binding["fingerprint"]["fingerprint_digest"],
    }


def publish_prepared_workspace_components(
    operation_root: Path,
    package: Mapping[str, Any],
    components: Mapping[str, Any],
    fingerprint: Mapping[str, Any],
    *,
    content_witnesses: Mapping[tuple[str, int, str], bytes],
) -> dict[str, Any]:
    """Publish and reopen the immutable prepared workspace component record.

    The package fixes the locator to ``prepared-workspace-components.json``.
    Publication is create-if-absent and exact-byte replay only; an existing
    mismatch is therefore an immutable conflict rather than an overwrite.
    The reopened record is parsed and rebound to the package/fingerprint so a
    successful return proves the durable bytes, not merely the caller object.
    """

    binding = validate_prepared_workspace_binding(
        package,
        components,
        fingerprint,
        content_witnesses=content_witnesses,
    )
    validated_package = validate_transaction_package(package)
    locator = validated_package["prepared_workspace_snapshot_locator"]
    path = _resolve_runtime_locator(Path(operation_root), locator)
    canonical_components = canonical_json_bytes(binding["components"])
    publication = publish_immutable_bytes(path, canonical_components)
    try:
        reopened_bytes = path.read_bytes()
        reopened = json.loads(reopened_bytes.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ContinuationImmutableConflict(path) from exc
    if reopened_bytes != canonical_components:
        raise ContinuationImmutableConflict(path)
    reopened_binding = validate_prepared_workspace_binding(
        validated_package,
        reopened,
        binding["fingerprint"],
        content_witnesses=content_witnesses,
    )
    return {
        "publication": publication,
        "locator": locator,
        "snapshot_digest": reopened_binding["snapshot_digest"],
        "fingerprint_digest": reopened_binding["fingerprint"]["fingerprint_digest"],
    }


def _validate_effect_journal_entry(entry: Any, *, index: int) -> dict[str, Any]:
    if not isinstance(entry, Mapping):
        raise ContinuationCanonicalJsonError(f"effect journal entry {index} must be an object")
    _require_exact_fields(entry, EFFECT_JOURNAL_ENTRY_FIELDS, label=f"effect journal entry {index}")
    _require_safe_identity(entry["effect_id"], label=f"effect journal entry {index} effect_id")
    _require_digest(
        entry["effect_contract_digest"],
        label=f"effect journal entry {index} effect_contract_digest",
    )
    if not isinstance(entry["status"], str) or entry["status"] not in EFFECT_STATUSES:
        raise ContinuationCanonicalJsonError(f"effect journal entry {index} status is invalid")
    if entry["external_identity"] is not None:
        _require_safe_identity(
            entry["external_identity"], label=f"effect journal entry {index} external_identity"
        )
    if (
        not isinstance(entry["responsibility"], str)
        or entry["responsibility"] not in EFFECT_RESPONSIBILITIES
    ):
        raise ContinuationCanonicalJsonError(
            f"effect journal entry {index} responsibility is invalid"
        )
    if type(entry["local_writer_live"]) is not bool:
        raise ContinuationCanonicalJsonError(
            f"effect journal entry {index} local_writer_live must be boolean"
        )
    if (
        not isinstance(entry["terminality"], str)
        or entry["terminality"] not in EFFECT_TERMINALITIES
    ):
        raise ContinuationCanonicalJsonError(
            f"effect journal entry {index} terminality is invalid"
        )
    return _workspace_detached_copy(entry)


def build_effect_journal_projection(
    journal_revision: int,
    entries: Iterable[Mapping[str, Any]],
) -> dict[str, Any]:
    _require_non_negative_integer(journal_revision, label="effect journal revision")
    copied: list[dict[str, Any]] = []
    for index, entry in enumerate(entries):
        if index >= 256:
            raise ContinuationCanonicalJsonError("effect journal exceeds 256 entries")
        copied.append(_validate_effect_journal_entry(entry, index=index))
    copied.sort(key=lambda entry: entry["effect_id"])
    ids = [entry["effect_id"] for entry in copied]
    if len(set(ids)) != len(ids):
        raise ContinuationCanonicalJsonError("effect journal effect_id values must be unique")
    return {
        "schema_version": EFFECT_JOURNAL_SCHEMA_VERSION,
        "journal_revision": journal_revision,
        "entries": copied,
    }


def validate_effect_journal_projection(record: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(record, Mapping):
        raise ContinuationCanonicalJsonError("effect journal projection must be an object")
    _require_exact_fields(record, EFFECT_JOURNAL_FIELDS, label="effect journal projection")
    if record["schema_version"] != EFFECT_JOURNAL_SCHEMA_VERSION:
        raise ContinuationCanonicalJsonError("effect journal projection schema_version is invalid")
    _require_non_negative_integer(record["journal_revision"], label="effect journal revision")
    entries = record["entries"]
    if not isinstance(entries, list) or len(entries) > 256:
        raise ContinuationCanonicalJsonError("effect journal entries must be an array of at most 256 items")
    validated = [_validate_effect_journal_entry(entry, index=index) for index, entry in enumerate(entries)]
    ids = [entry["effect_id"] for entry in validated]
    if len(set(ids)) != len(ids):
        raise ContinuationCanonicalJsonError("effect journal effect_id values must be unique")
    if ids != sorted(ids):
        raise ContinuationCanonicalJsonError("effect journal entries are not in frozen effect_id order")
    return {
        "schema_version": EFFECT_JOURNAL_SCHEMA_VERSION,
        "journal_revision": record["journal_revision"],
        "entries": validated,
    }


def effect_journal_digest(record: Mapping[str, Any]) -> str:
    validated = validate_effect_journal_projection(record)
    return canonical_domain_digest(EFFECT_JOURNAL_DOMAIN, validated)


def effect_contract_digest(record: Mapping[str, Any]) -> str:
    if not isinstance(record, Mapping):
        raise ContinuationCanonicalJsonError("effect contract must be an object")
    _require_exact_fields(record, EFFECT_CONTRACT_FIELDS, label="effect contract")
    if record["schema_version"] != EFFECT_CONTRACT_SCHEMA_VERSION:
        raise ContinuationCanonicalJsonError("effect contract schema_version is invalid")
    _require_safe_identity(record["effect_contract_id"], label="effect_contract_id")
    _require_safe_identity(record["effect_kind"], label="effect_kind")
    states = record["allowed_proposed_states"]
    if not isinstance(states, list):
        raise ContinuationCanonicalJsonError("effect contract allowed_proposed_states must be an array")
    if any(
        not isinstance(state, str) or state not in {"waiting_external", "reconciling"}
        for state in states
    ):
        raise ContinuationCanonicalJsonError("effect contract allowed_proposed_states is invalid")
    if len(set(states)) != len(states):
        raise ContinuationCanonicalJsonError("effect contract allowed_proposed_states must be unique")
    if type(record["requires_external_identity"]) is not bool:
        raise ContinuationCanonicalJsonError("effect contract requires_external_identity must be boolean")
    _require_digest(record["contract_digest"], label="effect contract contract_digest")
    return canonical_excluding_digest(EFFECT_CONTRACT_DOMAIN, record, ("contract_digest",))


def validate_effect_contract(record: Mapping[str, Any]) -> dict[str, Any]:
    calculated = effect_contract_digest(record)
    if record["contract_digest"] != calculated:
        raise ContinuationCanonicalJsonError("effect contract digest does not match content")
    return _workspace_detached_copy(record)


def effect_snapshot_digest(record: Mapping[str, Any]) -> str:
    if not isinstance(record, Mapping):
        raise ContinuationCanonicalJsonError("effect snapshot must be an object")
    _require_exact_fields(record, EFFECT_SNAPSHOT_FIELDS, label="effect snapshot")
    if record["schema_version"] != EFFECT_SNAPSHOT_SCHEMA_VERSION:
        raise ContinuationCanonicalJsonError("effect snapshot schema_version is invalid")
    _require_non_negative_integer(record["effect_journal_revision"], label="effect journal revision")
    _require_digest(record["effect_journal_digest"], label="effect_journal_digest")
    entry_count = _require_non_negative_integer(
        record["effect_journal_entry_count"], label="effect_journal_entry_count"
    )
    if entry_count > 256:
        raise ContinuationCanonicalJsonError("effect_journal_entry_count exceeds 256")
    unresolved_count = _require_non_negative_integer(
        record["unresolved_effect_count"], label="unresolved_effect_count"
    )
    if unresolved_count > 1:
        raise ContinuationCanonicalJsonError("Protocol v2 supports at most one unresolved effect")
    covered = record["covered_effect_ids"]
    if not isinstance(covered, list) or len(covered) > 1:
        raise ContinuationCanonicalJsonError("covered_effect_ids must contain at most one item")
    for effect_id in covered:
        _require_safe_identity(effect_id, label="covered_effect_id")
    if len(set(covered)) != len(covered):
        raise ContinuationCanonicalJsonError("covered_effect_ids must be unique")
    if record["effect_id"] is not None:
        _require_safe_identity(record["effect_id"], label="effect_id")
    if record["effect_contract_digest"] is not None:
        _require_digest(record["effect_contract_digest"], label="effect_contract_digest")
    if record["external_identity"] is not None:
        _require_safe_identity(record["external_identity"], label="external_identity")
    if not isinstance(record["status"], str) or record["status"] not in EFFECT_STATUSES:
        raise ContinuationCanonicalJsonError("effect snapshot status is invalid")
    if (
        not isinstance(record["responsibility"], str)
        or record["responsibility"] not in EFFECT_RESPONSIBILITIES
    ):
        raise ContinuationCanonicalJsonError("effect snapshot responsibility is invalid")
    if type(record["local_writer_live"]) is not bool:
        raise ContinuationCanonicalJsonError("effect snapshot local_writer_live must be boolean")
    if (
        not isinstance(record["terminality"], str)
        or record["terminality"] not in EFFECT_TERMINALITIES
    ):
        raise ContinuationCanonicalJsonError("effect snapshot terminality is invalid")
    _require_digest(record["snapshot_digest"], label="snapshot_digest")
    _require_timestamp(record["sampled_at"], label="effect snapshot sampled_at")
    if unresolved_count == 0:
        expected_empty = (
            not covered
            and record["effect_id"] is None
            and record["effect_contract_digest"] is None
            and record["status"] == "none"
            and record["external_identity"] is None
            and record["responsibility"] == "none"
            and record["local_writer_live"] is False
            and record["terminality"] == "none"
        )
        if not expected_empty:
            raise ContinuationCanonicalJsonError("zero-unresolved effect snapshot summary is invalid")
    else:
        if (
            len(covered) != 1
            or record["effect_id"] is None
            or record["effect_contract_digest"] is None
            or record["status"] == "none"
            or record["responsibility"] == "none"
            or record["terminality"] in {"none", "terminal"}
        ):
            raise ContinuationCanonicalJsonError("single-unresolved effect snapshot summary is invalid")
    return canonical_excluding_digest(
        EFFECT_SNAPSHOT_DOMAIN, record, ("snapshot_digest", "sampled_at")
    )


def build_effect_snapshot(
    journal_projection: Mapping[str, Any],
    *,
    sampled_at: str,
) -> dict[str, Any]:
    journal = validate_effect_journal_projection(journal_projection)
    _require_timestamp(sampled_at, label="effect snapshot sampled_at")
    unresolved = [
        entry
        for entry in journal["entries"]
        if entry["status"] != "none" and entry["terminality"] != "terminal"
    ]
    if len(unresolved) > 1:
        raise ContinuationCanonicalJsonError("Protocol v2 supports at most one unresolved effect")
    if unresolved:
        sole = unresolved[0]
        summary = {field: sole[field] for field in EFFECT_JOURNAL_ENTRY_FIELDS}
        covered = [sole["effect_id"]]
    else:
        summary = {
            "effect_id": None,
            "effect_contract_digest": None,
            "status": "none",
            "external_identity": None,
            "responsibility": "none",
            "local_writer_live": False,
            "terminality": "none",
        }
        covered = []
    snapshot: dict[str, Any] = {
        "schema_version": EFFECT_SNAPSHOT_SCHEMA_VERSION,
        "effect_journal_revision": journal["journal_revision"],
        "effect_journal_digest": effect_journal_digest(journal),
        "effect_journal_entry_count": len(journal["entries"]),
        "unresolved_effect_count": len(unresolved),
        "covered_effect_ids": covered,
        **summary,
        "snapshot_digest": "0" * 64,
        "sampled_at": sampled_at,
    }
    snapshot["snapshot_digest"] = effect_snapshot_digest(snapshot)
    return snapshot


def validate_effect_snapshot(
    record: Mapping[str, Any],
    *,
    journal_projection: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate snapshot shape/digest and complete-journal coverage only.

    A successful return is not Effect Gate authorization.  In particular the
    wire schema can represent ``unknown`` semantic values; the later Gate must
    reject those unless a frozen contract explicitly proves the required fact.
    """

    calculated_snapshot_digest = effect_snapshot_digest(record)
    if record["snapshot_digest"] != calculated_snapshot_digest:
        raise ContinuationCanonicalJsonError("effect snapshot digest does not match content")
    journal = validate_effect_journal_projection(journal_projection)
    if record["effect_journal_revision"] != journal["journal_revision"]:
        raise ContinuationCanonicalJsonError("effect snapshot journal revision does not match")
    if record["effect_journal_digest"] != effect_journal_digest(journal):
        raise ContinuationCanonicalJsonError("effect snapshot journal digest does not match")
    if record["effect_journal_entry_count"] != len(journal["entries"]):
        raise ContinuationCanonicalJsonError("effect snapshot journal entry count does not match")
    unresolved = [
        entry
        for entry in journal["entries"]
        if entry["status"] != "none" and entry["terminality"] != "terminal"
    ]
    if len(unresolved) > 1:
        raise ContinuationCanonicalJsonError("Protocol v2 supports at most one unresolved effect")
    if record["unresolved_effect_count"] != len(unresolved):
        raise ContinuationCanonicalJsonError("effect snapshot unresolved effect count does not match")
    expected_ids = [entry["effect_id"] for entry in unresolved]
    if record["covered_effect_ids"] != expected_ids:
        raise ContinuationCanonicalJsonError("effect snapshot covered_effect_ids do not match")
    expected = build_effect_snapshot(journal, sampled_at=record["sampled_at"])
    summary_fields = EFFECT_JOURNAL_ENTRY_FIELDS
    for field in summary_fields:
        if record[field] != expected[field]:
            raise ContinuationCanonicalJsonError(
                f"effect snapshot {field} does not match complete journal coverage"
            )
    return _workspace_detached_copy(record)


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


def validate_transaction_package_request_binding(
    package: Mapping[str, Any],
    envelope: Mapping[str, Any],
) -> dict[str, Any]:
    """Bind one immutable package to the exact durable caller request.

    The caller request is task-instance-wide idempotency authority.  A package
    must therefore inherit every request/scope/owner identity from the durable
    envelope instead of merely carrying a self-consistent package digest.
    """

    validated_package = validate_transaction_package(package)
    validated_envelope = validate_caller_request_envelope(envelope)
    payload = validated_envelope["payload"]
    expected = {
        "operation_id": validated_envelope["operation_id"],
        "finalize_scope_id": validated_envelope["finalize_scope_id"],
        "task_instance_id": payload["task_instance_id"],
        "task_id": payload["task_id"],
        "client_request_id": payload["client_request_id"],
        "request_digest": validated_envelope["request_digest"],
        "lease_id": payload["lease_id"],
        "generation": payload["generation"],
        "expected_head": payload["expected_head"],
    }
    for field, value in expected.items():
        if validated_package[field] != value:
            raise ContinuationCanonicalJsonError(
                f"transaction package {field} does not match caller request"
            )
    return validated_package


def publish_transaction_package(
    operation_root: Path,
    record: Mapping[str, Any],
    *,
    locator: str = "package.json",
) -> tuple[str, dict[str, Any]]:
    """Create or replay one immutable transaction package.

    Package identity excludes ``published_at``.  A retry with the same frozen
    semantic package therefore reopens and preserves the first durable
    timestamp instead of treating timestamp-only reconstruction as conflict.
    """

    package = validate_transaction_package(record)
    path = _resolve_runtime_locator(Path(operation_root), locator)
    package_bytes = canonical_json_bytes(package)

    def replay_existing() -> dict[str, Any]:
        try:
            existing_record, existing_bytes = _read_canonical_record(path)
            existing = validate_transaction_package(existing_record)
        except (ContinuationCasConflict, ContinuationCanonicalJsonError) as exc:
            raise ContinuationImmutableConflict(path) from exc
        expected_existing = dict(package)
        expected_existing["published_at"] = existing["published_at"]
        expected_existing["package_digest"] = transaction_package_digest(
            expected_existing
        )
        if canonical_json_bytes(expected_existing) != existing_bytes:
            raise ContinuationImmutableConflict(path)
        return existing

    try:
        path.read_bytes()
    except FileNotFoundError:
        try:
            publication = publish_immutable_bytes(path, package_bytes)
        except ContinuationImmutableConflict:
            return "replayed", replay_existing()
        if publication == "created":
            return "created", package
        return "replayed", replay_existing()
    except OSError as exc:
        raise ContinuationImmutableConflict(path) from exc
    return "replayed", replay_existing()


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


def candidate_marker_locator(operation_id: str) -> str:
    """Return the stable task-runtime locator for one formal candidate marker."""

    _require_safe_identity(operation_id, label="operation_id")
    return f"candidates/{operation_id}.json"


def candidate_marker_staging_locator() -> str:
    """Return the operation-local immutable staging locator for a candidate."""

    return "candidate-marker.json"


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


def publish_candidate_marker(
    runtime_root: Path,
    record: Mapping[str, Any],
) -> tuple[str, str, dict[str, Any]]:
    """Create or replay the formal-operation publication marker.

    ``published_at`` is deliberately outside the marker digest.  A retry may
    therefore reconstruct the same semantic marker at a later time; the first
    durable canonical bytes remain authoritative and are returned unchanged.
    """

    marker = validate_candidate_marker(record)
    locator = candidate_marker_locator(marker["operation_id"])
    path = _resolve_runtime_locator(Path(runtime_root), locator)
    marker_bytes = canonical_json_bytes(marker)

    def replay_existing() -> dict[str, Any]:
        try:
            existing_record, existing_bytes = _read_canonical_record(path)
            existing = validate_candidate_marker(existing_record)
        except (ContinuationCasConflict, ContinuationCanonicalJsonError) as exc:
            raise ContinuationImmutableConflict(path) from exc
        expected_existing = dict(marker)
        expected_existing["published_at"] = existing["published_at"]
        expected_existing["marker_digest"] = candidate_marker_digest(expected_existing)
        if canonical_json_bytes(expected_existing) != existing_bytes:
            raise ContinuationImmutableConflict(path)
        return existing

    try:
        path.read_bytes()
    except FileNotFoundError:
        try:
            publication = publish_immutable_bytes(path, marker_bytes)
        except ContinuationImmutableConflict:
            return "replayed", locator, replay_existing()
        if publication == "created":
            return "created", locator, marker
        return "replayed", locator, replay_existing()
    except OSError as exc:
        raise ContinuationImmutableConflict(path) from exc
    return "replayed", locator, replay_existing()


def stage_candidate_marker(
    operation_root: Path,
    record: Mapping[str, Any],
) -> tuple[str, str, dict[str, Any]]:
    """Create or replay exact candidate bytes before lookup pending is durable."""

    marker = validate_candidate_marker(record)
    locator = candidate_marker_staging_locator()
    path = _resolve_runtime_locator(Path(operation_root), locator)
    marker_bytes = canonical_json_bytes(marker)
    publication = publish_immutable_bytes(path, marker_bytes)
    try:
        reopened_record, reopened_bytes = _read_canonical_record(path)
        reopened = validate_candidate_marker(reopened_record)
    except (ContinuationCasConflict, ContinuationCanonicalJsonError) as exc:
        raise ContinuationImmutableConflict(path) from exc
    if reopened_bytes != marker_bytes:
        raise ContinuationImmutableConflict(path)
    return publication, locator, reopened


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


def guard_proposal_cancellation_digest(record: Mapping[str, Any]) -> str:
    """Return the frozen digest for one immutable guard-cancellation audit."""

    return canonical_projection_digest(
        GUARD_PROPOSAL_CANCELLATION_DOMAIN,
        record,
        GUARD_PROPOSAL_CANCELLATION_DIGEST_FIELDS,
    )


def _validate_guard_cancellation_pointer(
    pointer: Any,
    *,
    label: str,
) -> dict[str, str] | None:
    if pointer is None:
        return None
    if not isinstance(pointer, Mapping):
        raise ContinuationCanonicalJsonError(f"{label} must be an object or null")
    _require_exact_fields(pointer, ("record_locator", "record_digest"), label=label)
    _require_safe_locator(pointer["record_locator"], label=f"{label} record_locator")
    _require_digest(pointer["record_digest"], label=f"{label} record_digest")
    return {
        "record_locator": str(pointer["record_locator"]),
        "record_digest": str(pointer["record_digest"]),
    }


def guard_proposal_cancellation_source_authority_digest(
    record: Mapping[str, Any],
) -> str:
    """Reconstruct the exact publishing lookup-authority digest bound by an audit."""

    source_projection = {
        "schema_version": LOOKUP_AUTHORITY_SCHEMA_VERSION,
        "task_instance_id": record["task_instance_id"],
        "authority_epoch": record["authority_epoch"],
        "authority_revision": record["source_authority_revision"],
        "record_revision": record["source_record_revision"],
        "state": "publishing",
        "pending": record["pending"],
        "last_guard_cancellation": record["previous_cancellation"],
    }
    return lookup_authority_record_digest(source_projection)


def guard_proposal_cancellation_locator(record: Mapping[str, Any]) -> str:
    """Return the frozen runtime-relative locator for one cancellation audit."""

    return (
        f"transactions/{record['operation_id']}/guard-cancellations/"
        f"{record['source_authority_digest']}.json"
    )


def validate_guard_proposal_cancellation(record: Mapping[str, Any]) -> dict[str, Any]:
    """Validate one immutable Protocol §6.1.1 cancellation audit and source binding."""

    if not isinstance(record, Mapping):
        raise ContinuationCanonicalJsonError("guard cancellation audit must be an object")
    _require_exact_fields(
        record,
        GUARD_PROPOSAL_CANCELLATION_RECORD_FIELDS,
        label="guard cancellation audit",
    )
    if record["schema_version"] != GUARD_PROPOSAL_CANCELLATION_SCHEMA_VERSION:
        raise ContinuationCanonicalJsonError("guard cancellation schema_version is invalid")
    _require_safe_identity(record["task_instance_id"], label="task_instance_id")
    _require_safe_identity(record["operation_id"], label="operation_id")
    authority_epoch = _require_non_negative_integer(
        record["authority_epoch"], label="authority_epoch"
    )
    source_authority_revision = _require_non_negative_integer(
        record["source_authority_revision"], label="source_authority_revision"
    )
    source_record_revision = _require_non_negative_integer(
        record["source_record_revision"], label="source_record_revision"
    )
    if authority_epoch < 1:
        raise ContinuationCanonicalJsonError("guard cancellation authority_epoch must be at least 1")
    if source_authority_revision < 1:
        raise ContinuationCanonicalJsonError(
            "guard cancellation source_authority_revision must be at least 1"
        )
    if source_record_revision < 2:
        raise ContinuationCanonicalJsonError(
            "guard cancellation source_record_revision must be at least 2"
        )
    _require_digest(record["source_authority_digest"], label="source_authority_digest")
    pending = _validate_lookup_pending(record["pending"])
    if pending["namespace"] != "guard" or pending["action"] != "update":
        raise ContinuationCanonicalJsonError(
            "guard cancellation requires guard/update lookup pending"
        )
    if pending["record_locator"] != TRANSACTION_GUARD_LOCATOR:
        raise ContinuationCanonicalJsonError(
            "guard cancellation pending record_locator must be transaction-guard.json"
        )
    expected_guard = validate_transaction_guard(record["expected_guard"])
    if not (
        pending["operation_id"]
        == record["operation_id"]
        == expected_guard["operation_id"]
    ):
        raise ContinuationCanonicalJsonError(
            "guard cancellation operation identity is inconsistent"
        )
    if pending["expected_record_digest"] != expected_guard["guard_digest"]:
        raise ContinuationCanonicalJsonError(
            "guard cancellation expected digest does not match predecessor guard"
        )
    expected_staged_locator = (
        f"transactions/{record['operation_id']}/guard-history/"
        f"{expected_guard['guard_revision'] + 1}/{pending['new_record_digest']}.json"
    )
    if pending["staged_record_locator"] != expected_staged_locator:
        raise ContinuationCanonicalJsonError(
            "guard cancellation staged proposal locator is inconsistent"
        )
    if record["reason"] not in GUARD_PROPOSAL_CANCELLATION_REASONS:
        raise ContinuationCanonicalJsonError("guard cancellation reason is invalid")
    previous_cancellation = _validate_guard_cancellation_pointer(
        record["previous_cancellation"], label="previous_cancellation"
    )
    _require_timestamp(record["published_at"], label="guard cancellation published_at")
    _require_digest(record["cancellation_digest"], label="cancellation_digest")

    validated = dict(record)
    validated["pending"] = pending
    validated["expected_guard"] = expected_guard
    validated["previous_cancellation"] = previous_cancellation
    if guard_proposal_cancellation_digest(validated) != validated["cancellation_digest"]:
        raise ContinuationCanonicalJsonError(
            "guard cancellation digest does not match content"
        )
    if (
        guard_proposal_cancellation_source_authority_digest(validated)
        != validated["source_authority_digest"]
    ):
        raise ContinuationCanonicalJsonError(
            "guard cancellation source authority digest does not match reconstructed publishing record"
        )
    return validated


def verify_lookup_guard_cancellation_chain(
    runtime_root: Path,
    authority: Mapping[str, Any],
) -> tuple[dict[str, Any], ...]:
    """Verify the consumed guard-cancellation chain from the live authority head.

    The Protocol v2 authority pointer is the only traversal root.  The reader
    never enumerates cancellation directories and never treats a missing,
    unreadable or over-budget audit as proof of absence.  Those storage and
    completeness failures remain distinct from proven canonical or lineage
    corruption so callers can preserve the frozen lookup-incomplete contract.
    """

    current = validate_lookup_authority(authority)
    pointer = _validate_guard_cancellation_pointer(
        current["last_guard_cancellation"],
        label="last_guard_cancellation",
    )
    if pointer is None:
        return ()

    runtime_root = Path(runtime_root)
    records: list[dict[str, Any]] = []
    seen_locators: set[str] = set()
    seen_digests: set[str] = set()
    seen_source_digests: set[str] = set()
    total_bytes = 0
    previous_epoch: int | None = None
    previous_authority_revision: int | None = None
    previous_record_revision: int | None = None

    while pointer is not None:
        if len(records) >= GUARD_CANCELLATION_CHAIN_MAX_DEPTH:
            raise ContinuationLookupIncomplete(
                "guard cancellation chain exceeds the bounded traversal depth"
            )
        locator = pointer["record_locator"]
        pointer_digest = pointer["record_digest"]
        if locator in seen_locators or pointer_digest in seen_digests:
            raise ContinuationCanonicalJsonError(
                "guard cancellation chain contains a repeated pointer"
            )
        seen_locators.add(locator)
        seen_digests.add(pointer_digest)

        try:
            path = _resolve_runtime_locator(runtime_root, locator)
        except ContinuationRequestInvalid as exc:
            raise ContinuationCanonicalJsonError(
                "guard cancellation pointer locator cannot be resolved safely"
            ) from exc

        try:
            size = path.stat().st_size
        except FileNotFoundError as exc:
            raise ContinuationLookupIncomplete(
                "guard cancellation audit is missing",
                path=path,
            ) from exc
        except OSError as exc:
            raise ContinuationLookupIncomplete(
                "guard cancellation audit cannot be inspected",
                path=path,
            ) from exc
        if size > GUARD_CANCELLATION_RECORD_MAX_BYTES:
            raise ContinuationLookupIncomplete(
                "guard cancellation audit exceeds the bounded record budget",
                path=path,
            )
        try:
            content = path.read_bytes()
        except OSError as exc:
            raise ContinuationLookupIncomplete(
                "guard cancellation audit cannot be read",
                path=path,
            ) from exc
        if len(content) > GUARD_CANCELLATION_RECORD_MAX_BYTES:
            raise ContinuationLookupIncomplete(
                "guard cancellation audit exceeds the bounded record budget",
                path=path,
            )
        total_bytes += len(content)
        if total_bytes > GUARD_CANCELLATION_CHAIN_MAX_BYTES:
            raise ContinuationLookupIncomplete(
                "guard cancellation chain exceeds the bounded aggregate budget",
                path=path,
            )

        record, _ = _decode_canonical_record(path, content)
        validated = validate_guard_proposal_cancellation(record)
        if pointer_digest != validated["cancellation_digest"]:
            raise ContinuationCanonicalJsonError(
                "guard cancellation pointer digest does not match the audit"
            )
        if locator != guard_proposal_cancellation_locator(validated):
            raise ContinuationCanonicalJsonError(
                "guard cancellation pointer locator does not match the audit source"
            )
        if validated["task_instance_id"] != current["task_instance_id"]:
            raise ContinuationCanonicalJsonError(
                "guard cancellation task instance does not match lookup authority"
            )

        source_digest = validated["source_authority_digest"]
        if source_digest in seen_source_digests:
            raise ContinuationCanonicalJsonError(
                "guard cancellation chain repeats a source authority"
            )
        seen_source_digests.add(source_digest)

        epoch = validated["authority_epoch"]
        authority_revision = validated["source_authority_revision"]
        record_revision = validated["source_record_revision"]
        if epoch > current["authority_epoch"]:
            raise ContinuationCanonicalJsonError(
                "guard cancellation chain contains a future authority epoch"
            )
        if authority_revision > current["authority_revision"]:
            raise ContinuationCanonicalJsonError(
                "guard cancellation chain contains a future authority revision"
            )
        if record_revision >= current["record_revision"]:
            raise ContinuationCanonicalJsonError(
                "guard cancellation chain contains a non-historical record revision"
            )
        if not records:
            epoch_delta = current["authority_epoch"] - epoch
            authority_delta = current["authority_revision"] - authority_revision
            if current["state"] == "clean":
                expected_record_delta = 1 + epoch_delta + (2 * authority_delta)
            elif current["state"] == "publishing":
                if authority_delta < 1:
                    raise ContinuationCanonicalJsonError(
                        "publishing lookup authority is not reachable after the cancellation head"
                    )
                expected_record_delta = epoch_delta + (2 * authority_delta)
            else:
                expected_record_delta = None
            if (
                expected_record_delta is not None
                and current["record_revision"] - record_revision != expected_record_delta
            ):
                raise ContinuationCanonicalJsonError(
                    "lookup authority revisions are not reachable from the cancellation head"
                )
        if previous_epoch is not None and epoch > previous_epoch:
            raise ContinuationCanonicalJsonError(
                "guard cancellation authority epochs advance while walking history"
            )
        if (
            previous_authority_revision is not None
            and authority_revision >= previous_authority_revision
        ):
            raise ContinuationCanonicalJsonError(
                "guard cancellation authority revisions do not move backward"
            )
        if previous_record_revision is not None and record_revision >= previous_record_revision:
            raise ContinuationCanonicalJsonError(
                "guard cancellation record revisions do not move backward"
            )
        if (
            previous_epoch is not None
            and previous_authority_revision is not None
            and previous_record_revision is not None
        ):
            epoch_delta = previous_epoch - epoch
            authority_delta = previous_authority_revision - authority_revision
            if authority_delta < 1 or (
                previous_record_revision - record_revision
                != epoch_delta + (2 * authority_delta)
            ):
                raise ContinuationCanonicalJsonError(
                    "guard cancellation source revisions are not reachable across authority history"
                )

        records.append(validated)
        previous_epoch = epoch
        previous_authority_revision = authority_revision
        previous_record_revision = record_revision
        pointer = validated["previous_cancellation"]

    return tuple(records)


def _validate_lookup_pending(pending: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(pending, Mapping):
        raise ContinuationCanonicalJsonError("lookup-authority pending must be an object")
    _require_exact_fields(pending, LOOKUP_PENDING_FIELDS, label="lookup-authority pending")
    _require_safe_identity(pending["operation_id"], label="lookup pending operation_id")
    namespace = pending["namespace"]
    if not isinstance(namespace, str) or namespace not in {"candidate", "guard", "receipt"}:
        raise ContinuationCanonicalJsonError("lookup pending namespace is invalid")
    action = pending["action"]
    if not isinstance(action, str) or action not in {"create", "update", "delete"}:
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
    if not isinstance(state, str) or state not in {"clean", "publishing", "needs_review"}:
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


def build_candidate_lookup_pending(
    authority: Mapping[str, Any],
    package: Mapping[str, Any],
    marker: Mapping[str, Any],
    *,
    staged_record_locator: str,
    updated_at: str,
) -> dict[str, Any]:
    """Bind one candidate/create publication into durable lookup authority."""

    package = validate_transaction_package(package)
    marker = validate_candidate_marker(marker)
    for field in ("task_instance_id", "operation_id", "transaction_epoch", "package_digest"):
        if marker[field] != package[field]:
            raise ContinuationCanonicalJsonError(
                f"candidate marker {field} does not match transaction package"
            )
    if staged_record_locator != candidate_marker_staging_locator():
        raise ContinuationCanonicalJsonError(
            "candidate staged_record_locator is not the canonical operation-local locator"
        )
    authority = validate_lookup_authority(authority)
    if authority["task_instance_id"] != package["task_instance_id"]:
        raise ContinuationCanonicalJsonError(
            "lookup authority task_instance_id does not match transaction package"
        )
    return advance_lookup_authority_to_publishing_create(
        authority,
        operation_id=package["operation_id"],
        namespace="candidate",
        record_locator=candidate_marker_locator(package["operation_id"]),
        new_record_digest=marker["marker_digest"],
        staged_record_locator=staged_record_locator,
        updated_at=updated_at,
    )


def publish_candidate_marker_from_lookup_pending(
    runtime_root: Path,
    operation_root: Path,
    authority: Mapping[str, Any],
    marker: Mapping[str, Any],
) -> tuple[str, str, dict[str, Any]]:
    """Consume exact candidate/create pending into the formal marker path."""

    authority = validate_lookup_authority(authority)
    if authority["state"] != "publishing" or authority["pending"] is None:
        raise ContinuationCanonicalJsonError(
            "candidate publication requires publishing lookup authority"
        )
    pending = _validate_lookup_pending(authority["pending"])
    marker = validate_candidate_marker(marker)
    expected_pending = {
        "operation_id": marker["operation_id"],
        "namespace": "candidate",
        "action": "create",
        "record_locator": candidate_marker_locator(marker["operation_id"]),
        "expected_record_digest": None,
        "new_record_digest": marker["marker_digest"],
        "staged_record_locator": candidate_marker_staging_locator(),
    }
    if pending != expected_pending:
        raise ContinuationCanonicalJsonError(
            "lookup authority pending does not match the candidate marker"
        )
    # Candidate publication is the formal-operation linearization point.  A
    # non-null cancellation head is therefore authority input, not optional
    # historical decoration: prove the complete bounded chain before either a
    # create or response-loss replay can make the marker authoritative.
    verify_lookup_guard_cancellation_chain(runtime_root, authority)
    staged_path = _resolve_runtime_locator(
        Path(operation_root),
        pending["staged_record_locator"],
    )
    expected_bytes = canonical_json_bytes(marker)
    _require_exact_artifact_bytes(staged_path, expected_bytes)
    return publish_candidate_marker(runtime_root, marker)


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
        or authority["last_guard_cancellation"] is not None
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
        verify_lookup_guard_cancellation_chain(runtime_root, before)
    elif before["state"] == "publishing" and after["state"] == "clean":
        if (
            after["authority_revision"] != before["authority_revision"]
            or after["record_revision"] != before["record_revision"] + 1
            or after["pending"] is not None
        ):
            raise ContinuationCanonicalJsonError(
                "lookup-authority completion CAS counters are invalid"
            )
        verify_lookup_guard_cancellation_chain(runtime_root, before)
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

    terminal_locator = terminal_receipt_locator(package["operation_id"])
    receipt_path = _resolve_runtime_locator(runtime_root, terminal_locator)
    receipt_observation, terminal_receipt = _observe_optional_canonical_record(
        receipt_path,
        validate_terminal_receipt,
    )
    if terminal_receipt is not None:
        try:
            validate_terminal_receipt_package_binding(terminal_receipt, package)
        except ContinuationCanonicalJsonError:
            receipt_observation = "unknown"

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
        terminal_receipt_locator=terminal_locator,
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
    verify_lookup_guard_cancellation_chain(runtime_root, authority)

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
    drift_path: Path | None = None
    for target in package["targets"]:
        logical_target = str(target["logical_target"])
        live_path = _resolve_runtime_locator(Path(runtime_root), logical_target)
        if target["before_state"] == "absent":
            try:
                live_path.stat()
            except FileNotFoundError:
                verified.append(logical_target)
            except OSError as exc:
                raise ContinuationCasConflict(live_path) from exc
            else:
                if drift_path is None:
                    drift_path = live_path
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
        except FileNotFoundError:
            if drift_path is None:
                drift_path = live_path
            continue
        except OSError as exc:
            raise ContinuationCasConflict(live_path) from exc
        if current_bytes != expected_bytes:
            if drift_path is None:
                drift_path = live_path
        else:
            verified.append(logical_target)

    if drift_path is not None:
        raise ContinuationTargetBeforeImageDrift(drift_path)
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
    if authority["state"] != "clean" or authority["pending"] is not None:
        raise ContinuationCanonicalJsonError(
            "initial guard pending persistence requires clean lookup authority"
        )
    verify_lookup_guard_cancellation_chain(runtime_root, authority)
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
    try:
        live_path.stat()
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise ContinuationCasConflict(live_path) from exc
    else:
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
    # Branch 2 consumes an already-durable publishing authority.  A non-null
    # cancellation head is part of that authority's identity and must be
    # proven complete before either response-loss replay or live-guard write.
    verify_lookup_guard_cancellation_chain(runtime_root, authority)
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


def publish_terminal_receipt(
    runtime_root: Path,
    record: Mapping[str, Any],
) -> tuple[str, str, dict[str, Any]]:
    """Create or exact-replay the immutable historical terminal receipt."""

    receipt = validate_terminal_receipt(record)
    locator = terminal_receipt_locator(receipt["operation_id"])
    path = _resolve_runtime_locator(Path(runtime_root), locator)
    receipt_bytes = canonical_json_bytes(receipt)

    def replay_existing() -> dict[str, Any]:
        try:
            existing_record, existing_bytes = _read_canonical_record(path)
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
        raise ContinuationCanonicalJsonError("reconciling receipt lacks exact handoff responsibility")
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
            "not_required" if aborted or package["cleanup_intent_source"]["handoff_obligation_id"] is None
            else "pending"
        ),
        "warning": None,
        "updated_at": updated_at,
    }
    return validate_terminal_cleanup(record)


def _validate_terminal_reservation_responsibility(
    runtime_root: Path, package: Mapping[str, Any]
) -> None:
    """Verify an existing exact future-GC pair, without reclaiming any bytes.

    Reservation publication/admission is outside this slice.  An own guard
    requires both sides to prove fully charged operation-owned responsibility;
    missing accounting is never inferred to mean that no reservation exists.
    """

    _require_safe_identity(package["reservation_id"], label="reservation_id")
    reservation_path = _resolve_runtime_locator(
        runtime_root, f"reservations/{package['reservation_id']}.json"
    )
    ledger_path = _resolve_runtime_locator(runtime_root, "reservation-ledger.json")
    try:
        reservation_bytes = reservation_path.read_bytes()
    except FileNotFoundError:
        reservation_bytes = None
    try:
        ledger_bytes = ledger_path.read_bytes()
    except FileNotFoundError:
        ledger_bytes = None
    if reservation_bytes is None or ledger_bytes is None:
        raise ContinuationLookupIncomplete("terminal reservation responsibility pair is incomplete")
    reservation, _ = _decode_canonical_record(reservation_path, reservation_bytes)
    ledger, _ = _decode_canonical_record(ledger_path, ledger_bytes)
    reservation_fields = (
        "schema_version", "reservation_id", "task_instance_id", "client_request_id",
        "operation_id", "lease_id", "generation", "revision", "state", "reserved_bytes",
        "resolution_extra_bytes", "created_at", "gc_state", "gc_manifest", "gc_manifest_digest",
    )
    ledger_fields = (
        "schema_version", "task_instance_id", "ledger_revision", "measured_free_bytes",
        "measurement_digest", "held_total_bytes", "entries", "accounting_state",
        "pending_transition", "measurement_locator",
    )
    _require_exact_fields(reservation, (*reservation_fields, "reservation_digest", "updated_at"), label="reservation")
    _require_exact_fields(ledger, (*ledger_fields, "ledger_digest", "updated_at"), label="reservation ledger")
    if (
        reservation["schema_version"] != "acf.continuation.reservation.v1"
        or ledger["schema_version"] != "acf.continuation.reservation-ledger.v1"
        or reservation["state"] != "operation_owned"
        or reservation["gc_state"] != "none"
        or reservation["gc_manifest"] != []
        or reservation["gc_manifest_digest"] is not None
        or ledger["accounting_state"] != "clean"
        or ledger["pending_transition"] is not None
    ):
        raise ContinuationCanonicalJsonError("terminal future-GC responsibility is not clean/owned")
    for field in ("reservation_id", "task_instance_id", "client_request_id", "operation_id", "lease_id", "generation"):
        if reservation[field] != package[field]:
            raise ContinuationCanonicalJsonError(f"terminal reservation {field} does not match package")
    if ledger["task_instance_id"] != package["task_instance_id"]:
        raise ContinuationCanonicalJsonError("terminal reservation ledger task identity conflicts")
    for field in ("generation", "revision", "reserved_bytes", "resolution_extra_bytes"):
        _require_non_negative_integer(reservation[field], label=field)
    if reservation["revision"] < 1 or reservation["reserved_bytes"] != package["storage_reservation_bytes"]:
        raise ContinuationCanonicalJsonError("terminal reservation revision/charge conflicts")
    for field in ("created_at", "updated_at"):
        _require_timestamp(reservation[field], label=field)
    _require_timestamp(ledger["updated_at"], label="ledger updated_at")
    _require_digest(ledger["measurement_digest"], label="measurement_digest")
    if not isinstance(ledger["measurement_locator"], str) or re.fullmatch(
        r"storage-measurements/[A-Za-z0-9_-]+\.json", ledger["measurement_locator"]
    ) is None:
        raise ContinuationCanonicalJsonError("ledger measurement locator is invalid")
    for field in ("ledger_revision", "measured_free_bytes", "held_total_bytes"):
        _require_non_negative_integer(ledger[field], label=field)
    for record, domain, fields, digest_field in (
        (reservation, "acf.finalize.reservation.v1", reservation_fields, "reservation_digest"),
        (ledger, "acf.finalize.reservation-ledger.v1", ledger_fields, "ledger_digest"),
    ):
        _require_digest(record[digest_field], label=digest_field)
        if canonical_projection_digest(domain, record, fields) != record[digest_field]:
            raise ContinuationCanonicalJsonError(f"terminal {digest_field} conflicts")
    entries = ledger["entries"]
    if not isinstance(entries, list):
        raise ContinuationCanonicalJsonError("reservation ledger entries must be an array")
    entry_fields = (
        "reservation_id", "reservation_revision", "state", "reserved_bytes", "resolution_extra_bytes",
        "reservation_digest", "operation_id", "client_request_id", "lease_id", "generation",
    )
    seen: set[str] = set()
    own_entry = None
    total = 0
    for entry in entries:
        if not isinstance(entry, Mapping):
            raise ContinuationCanonicalJsonError("reservation ledger entry must be an object")
        _require_exact_fields(entry, entry_fields, label="reservation ledger entry")
        for field in ("reservation_id", "client_request_id", "lease_id"):
            _require_safe_identity(entry[field], label=field)
        _validate_nullable_safe_identity(entry["operation_id"], label="operation_id")
        _require_digest(entry["reservation_digest"], label="reservation_digest")
        for field in ("reservation_revision", "generation", "reserved_bytes", "resolution_extra_bytes"):
            _require_non_negative_integer(entry[field], label=field)
        if entry["reservation_revision"] < 1 or not isinstance(entry["state"], str) or entry["state"] not in {"held", "operation_owned", "reclaimable"}:
            raise ContinuationCanonicalJsonError("reservation ledger entry revision/state is invalid")
        if entry["reservation_id"] in seen:
            raise ContinuationCanonicalJsonError("reservation ledger repeats an identity")
        seen.add(entry["reservation_id"])
        total += entry["reserved_bytes"] + entry["resolution_extra_bytes"]
        if entry["reservation_id"] == reservation["reservation_id"]:
            own_entry = entry
    expected_entry = {
        field: reservation["revision" if field == "reservation_revision" else field]
        for field in entry_fields
    }
    if own_entry != expected_entry or total != ledger["held_total_bytes"]:
        raise ContinuationCanonicalJsonError("terminal reservation is not exactly fully accounted")


def recover_terminal_own_guard(
    runtime_root: Path,
    operation_id_value: str,
    expected_guard: Mapping[str, Any],
    *,
    updated_at: str,
) -> dict[str, Any]:
    """Recover only receipt→responsibility→own guard delete under a held task lock.

    The command adapter owns the single five-second task lock.  This helper
    never samples/replays the business write-set or revokes an owner context.
    A different operation's live guard makes the old invocation read-only.
    """

    runtime_root = Path(runtime_root)
    _require_safe_identity(operation_id_value, label="operation_id")
    expected_guard = validate_transaction_guard(expected_guard)
    if expected_guard["operation_id"] != operation_id_value:
        raise ContinuationCanonicalJsonError("terminal cleanup expected guard operation conflicts")
    operation_root = _resolve_runtime_locator(runtime_root, f"transactions/{operation_id_value}")
    package_record, _ = _read_canonical_record(_resolve_runtime_locator(operation_root, "package.json"))
    package = validate_transaction_package(package_record)
    receipt_path = _resolve_runtime_locator(runtime_root, terminal_receipt_locator(operation_id_value))
    receipt_record, receipt_bytes = _read_canonical_record(receipt_path)
    receipt = validate_terminal_receipt_package_binding(receipt_record, package)
    for field in ("operation_id", "finalize_scope_id", "client_request_id", "lease_id", "generation", "transaction_epoch"):
        if expected_guard[field] != receipt[field]:
            raise ContinuationCanonicalJsonError(f"terminal cleanup guard {field} conflicts")
    for guard_field, receipt_field in (
        ("active_plan_kind", "effective_plan_kind"), ("active_plan_digest", "effective_plan_digest"),
        ("resolution_id", "resolution_id"),
    ):
        if expected_guard[guard_field] != receipt[receipt_field]:
            raise ContinuationCanonicalJsonError(f"terminal cleanup guard {guard_field} conflicts")
    expected_package_digest = (
        package["package_digest"] if receipt["effective_plan_kind"] == "original"
        else receipt["resolution_package_digest"]
    )
    if expected_guard["active_package_digest"] != expected_package_digest:
        raise ContinuationCanonicalJsonError("terminal cleanup active package conflicts")
    cleanup_seed = build_terminal_cleanup(package, receipt, updated_at=updated_at)
    cleanup_path = _resolve_runtime_locator(operation_root, "cleanup.json")
    cleanup_observation, cleanup = _observe_optional_canonical_record(cleanup_path, validate_terminal_cleanup)
    if cleanup_observation == "unknown":
        raise ContinuationLookupIncomplete("terminal cleanup responsibility is unreadable/invalid", path=cleanup_path)
    if cleanup is not None:
        for field in (*CLEANUP_INTENT_FIELDS, "cleanup_intent_digest", "terminal_receipt_digest"):
            if cleanup[field] != cleanup_seed[field]:
                raise ContinuationCanonicalJsonError(f"terminal cleanup {field} conflicts")
        if receipt["terminal_outcome"] == "aborted" and cleanup["state"] not in {"not_required", "completed", "warning"}:
            raise ContinuationCanonicalJsonError("aborted cleanup responsibility is not terminal")
    guard_path = _resolve_runtime_locator(runtime_root, TRANSACTION_GUARD_LOCATOR)
    guard_observation, live_guard = _observe_optional_canonical_record(guard_path, validate_transaction_guard)
    if guard_observation == "unknown":
        raise ContinuationLookupIncomplete("terminal live guard is unreadable/invalid", path=guard_path)
    result = {
        "terminal_receipt": receipt, "cleanup": cleanup,
        "business_write_count": 0, "write_authority_granted": False,
        "runtime_changed_files": [],
    }
    if live_guard is not None and live_guard["operation_id"] != operation_id_value:
        return {**result, "status": "successor_preserved", "requires_recovery": cleanup is None}
    if live_guard is not None and canonical_json_bytes(live_guard) != canonical_json_bytes(expected_guard):
        raise ContinuationCasConflict(guard_path)
    authority_path = _resolve_runtime_locator(runtime_root, "lookup-authority.json")
    authority_record, _ = _read_canonical_record(authority_path)
    authority = validate_lookup_authority(authority_record)
    if authority["task_instance_id"] != receipt["task_instance_id"]:
        raise ContinuationCanonicalJsonError("terminal lookup authority task identity conflicts")
    verify_lookup_guard_cancellation_chain(runtime_root, authority)
    pending = {
        "operation_id": operation_id_value, "namespace": "guard", "action": "delete",
        "record_locator": TRANSACTION_GUARD_LOCATOR,
        "expected_record_digest": expected_guard["guard_digest"],
        "new_record_digest": None, "staged_record_locator": None,
    }
    if authority["state"] != "clean" and not (
        authority["state"] == "publishing" and authority["pending"] == pending
    ):
        raise ContinuationLookupIncomplete("terminal guard cleanup has unrelated/incomplete lookup publication")
    if live_guard is not None or authority["state"] == "publishing":
        _require_exact_artifact_bytes(
            _resolve_runtime_locator(operation_root, guard_history_locator(expected_guard)),
            canonical_json_bytes(expected_guard),
        )
        _validate_terminal_reservation_responsibility(runtime_root, package)
    if authority["state"] == "publishing" and cleanup is None:
        raise ContinuationLookupIncomplete("guard/delete pending lacks durable responsibility")
    changed: list[str] = []
    if cleanup is None:
        publish_immutable_bytes(cleanup_path, canonical_json_bytes(cleanup_seed))
        cleanup = cleanup_seed
        changed.append(str(cleanup_path.relative_to(runtime_root)).replace("\\", "/"))
    _require_exact_artifact_bytes(cleanup_path, canonical_json_bytes(cleanup))
    if authority["state"] == "clean" and live_guard is None:
        return {**result, "cleanup": cleanup, "status": "own_guard_absent", "requires_recovery": False,
                "runtime_changed_files": changed}
    if authority["state"] == "clean":
        publishing = {
            **authority, "state": "publishing", "pending": pending,
            "authority_revision": authority["authority_revision"] + 1,
            "record_revision": authority["record_revision"] + 1, "updated_at": updated_at,
        }
        publishing["record_digest"] = lookup_authority_record_digest(publishing)
        persist_lookup_authority_cas(runtime_root, authority, publishing)
        authority = publishing
        changed.append("lookup-authority.json")
    # Compare all guard bytes at the deletion boundary, under the same task
    # lock.  Only an already-durable exact delete pending permits absent replay.
    _require_exact_artifact_bytes(authority_path, canonical_json_bytes(authority))
    _require_exact_artifact_bytes(receipt_path, receipt_bytes)
    _require_exact_artifact_bytes(cleanup_path, canonical_json_bytes(cleanup))
    try:
        current_guard_bytes = guard_path.read_bytes()
    except FileNotFoundError:
        current_guard_bytes = None
    if current_guard_bytes is not None:
        if current_guard_bytes != canonical_json_bytes(expected_guard):
            raise ContinuationCasConflict(guard_path)
        guard_path.unlink()
        changed.append(TRANSACTION_GUARD_LOCATOR)
    try:
        guard_path.read_bytes()
    except FileNotFoundError:
        pass
    else:
        raise ContinuationCasConflict(guard_path)
    completed = complete_lookup_authority_publication(authority, updated_at=updated_at)
    persist_lookup_authority_cas(runtime_root, authority, completed)
    if "lookup-authority.json" not in changed:
        changed.append("lookup-authority.json")
    return {**result, "cleanup": cleanup, "status": "own_guard_cleared", "requires_recovery": False,
            "runtime_changed_files": changed}


def direct_lookup_operation(
    runtime_root: Path,
    operation_id_value: str,
) -> dict[str, Any]:
    """Perform exact receipt/candidate lookup without index or directory scan."""

    runtime_root = Path(runtime_root)
    receipt_locator = terminal_receipt_locator(operation_id_value)
    receipt_path = _resolve_runtime_locator(runtime_root, receipt_locator)
    receipt_observation, receipt = _observe_optional_canonical_record(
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
    marker_path = _resolve_runtime_locator(runtime_root, marker_locator)
    marker_observation, marker = _observe_optional_canonical_record(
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
    # authority is a complete clean snapshot.  A missing/corrupt authority or
    # an in-flight publication can have a durable staged record whose final
    # candidate/receipt locator is not yet visible; reporting not-found here
    # would turn an unknown response-loss prefix into false absence.
    authority_path = _resolve_runtime_locator(runtime_root, "lookup-authority.json")
    authority_observation, authority = _observe_optional_canonical_record(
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


def direct_lookup_request(
    runtime_root: Path,
    client_request_id: str,
) -> dict[str, Any]:
    """Resolve a task-instance-wide request binding to its exact operation."""

    runtime_root = Path(runtime_root)
    request_locator = caller_request_locator(client_request_id)
    request_path = _resolve_runtime_locator(runtime_root, request_locator)
    try:
        request_bytes = request_path.read_bytes()
    except FileNotFoundError:
        return {
            "status": "absent",
            "client_request_id": client_request_id,
            "request_file_locator": request_locator,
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
                path=_resolve_runtime_locator(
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
                path=_resolve_runtime_locator(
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
        "operation_id": envelope["operation_id"],
        "operation_lookup": operation_lookup,
    }


def replay_terminal_preparation(
    runtime_root: Path,
    request_payload: Mapping[str, Any],
    package: Mapping[str, Any],
    *,
    prepared_at: str,
) -> dict[str, Any] | None:
    """Return an immutable terminal result without restarting a formal operation.

    This is a read-only response-loss path, not transaction recovery or a
    grant of write authority.  Outstanding cleanup/guard responsibility is
    deliberately *not* advanced by a caller retry.
    """

    incoming = build_caller_request_envelope(request_payload, persisted_at=prepared_at)
    receipt_path = _resolve_runtime_locator(
        runtime_root, terminal_receipt_locator(incoming["operation_id"])
    )
    receipt_observation, _ = _observe_optional_canonical_record(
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
    lookup = direct_lookup_request(runtime_root, incoming["payload"]["client_request_id"])
    request_path = _resolve_runtime_locator(runtime_root, incoming["request_file_locator"])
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


def prepare_initial_transaction_guard(
    runtime_root: Path,
    request_payload: Mapping[str, Any],
    package: Mapping[str, Any],
    components: Mapping[str, Any],
    fingerprint: Mapping[str, Any],
    *,
    content_witnesses: Mapping[tuple[str, int, str], bytes] | None,
    prepared_at: str,
    refresh_prepared_workspace: Callable[[Mapping[str, Any]], Mapping[str, Any]],
    request_binding: tuple[str, Mapping[str, Any]] | None = None,
    observe_current_workspace: Callable[[], Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Durably prepare one formal transaction and publish its initial guard.

    The caller must hold the canonical task state lock and must already have
    established owner/capability, Effect, storage, path/ACL and exclusive
    writer gates.  This function does not accept synthetic authorization
    booleans.  Instead it binds the caller request, immutable package and exact
    workspace evidence, publishes the candidate marker (the formal-operation
    linearization point), and drives the existing response-loss-safe initial
    guard state machine to ``published/2``.

    ``refresh_prepared_workspace`` is invoked immediately before a new formal
    marker and before guard publication/recovery.  It must perform a fresh
    exact runtime observation and return the ordinary
    ``validate_prepared_workspace_binding`` result for the supplied durable
    package.  Any drift therefore fails before the next protocol write.
    """

    runtime_root = Path(runtime_root)
    _require_timestamp(prepared_at, label="transaction prepare timestamp")

    terminal_replay = replay_terminal_preparation(
        runtime_root, request_payload, package, prepared_at=prepared_at
    )
    if terminal_replay is not None:
        return terminal_replay

    if request_binding is None:
        request_publication, envelope = bind_caller_request_envelope(
            runtime_root,
            request_payload,
            persisted_at=prepared_at,
        )
    else:
        request_publication, raw_envelope = request_binding
        if request_publication not in {"created", "replayed"}:
            raise ContinuationCanonicalJsonError(
                "prebound caller-request publication state is invalid"
            )
        envelope = validate_caller_request_envelope(raw_envelope)
        incoming = build_caller_request_envelope(
            request_payload,
            persisted_at=prepared_at,
        )
        for field in (
            "request_digest",
            "canonical_request_bytes_b64",
            "finalize_scope_id",
            "operation_id",
            "request_file_locator",
        ):
            if envelope[field] != incoming[field]:
                path = _resolve_runtime_locator(
                    runtime_root,
                    incoming["request_file_locator"],
                )
                raise ContinuationIdempotencyConflict(path)
    validated_package = validate_transaction_package_request_binding(
        package,
        envelope,
    )
    frozen_binding = validate_prepared_workspace_metadata_binding(
        validated_package,
        components,
        fingerprint,
    )
    operation_id_value = validated_package["operation_id"]
    lookup_path = _resolve_runtime_locator(runtime_root, "lookup-authority.json")
    authority_observation, durable_authority = _observe_optional_canonical_record(
        lookup_path,
        validate_lookup_authority,
    )
    if authority_observation == "unknown":
        raise ContinuationCasConflict(lookup_path)
    if authority_observation == "verified_absent":
        raise ContinuationLookupIncomplete(
            "lookup authority is missing; Protocol v2 migration completeness must "
            "initialize it only after proving the namespace empty",
            path=lookup_path,
        )
    assert durable_authority is not None
    durable_authority = validate_lookup_authority(durable_authority)
    if durable_authority["task_instance_id"] != validated_package["task_instance_id"]:
        raise ContinuationCanonicalJsonError(
            "lookup authority task_instance_id does not match transaction package"
        )
    operation_root = _resolve_runtime_locator(
        runtime_root,
        f"transactions/{operation_id_value}",
    )

    marker_locator = candidate_marker_locator(operation_id_value)
    marker_path = _resolve_runtime_locator(runtime_root, marker_locator)
    marker_observation, durable_marker = _observe_optional_canonical_record(
        marker_path,
        validate_candidate_marker,
    )
    if marker_observation == "unknown":
        raise ContinuationImmutableConflict(marker_path)

    def validate_refreshed_workspace(
        package_record: Mapping[str, Any],
    ) -> dict[str, Any]:
        refreshed = refresh_prepared_workspace(package_record)
        if not isinstance(refreshed, Mapping):
            raise ContinuationCanonicalJsonError(
                "fresh prepared workspace binding must be an object"
            )
        witnesses = refreshed.get("content_witnesses", content_witnesses)
        if not isinstance(witnesses, Mapping):
            raise ContinuationCanonicalJsonError(
                "fresh prepared workspace binding must include exact content witnesses"
            )
        validated = validate_prepared_workspace_binding(
            package_record,
            refreshed.get("components"),
            refreshed.get("fingerprint"),
            content_witnesses=witnesses,
        )
        if validated["snapshot_digest"] != frozen_binding["snapshot_digest"]:
            raise ContinuationCanonicalJsonError(
                "fresh prepared workspace snapshot does not match frozen binding"
            )
        if canonical_json_bytes(validated["fingerprint"]) != canonical_json_bytes(
            frozen_binding["fingerprint"]
        ):
            raise ContinuationCanonicalJsonError(
                "fresh prepared workspace fingerprint does not match frozen binding"
            )
        if canonical_json_bytes(validated["components"]) != canonical_json_bytes(
            frozen_binding["components"]
        ):
            raise ContinuationCanonicalJsonError(
                "fresh prepared workspace components do not match frozen binding"
            )
        return {
            **validated,
            "content_witnesses": dict(witnesses),
        }

    # The caller request is already durable.  For a not-yet-formal operation,
    # finish the blocking exact workspace preflight before package or candidate
    # bytes are published.  A consumed candidate instead reopens its immutable
    # prepared evidence without requiring the current checkout to roll back.
    initial_strict_workspace: dict[str, Any] | None = None
    if marker_observation == "verified_absent":
        if content_witnesses is not None:
            direct_binding = validate_prepared_workspace_binding(
                validated_package,
                components,
                fingerprint,
                content_witnesses=content_witnesses,
            )
            initial_strict_workspace = {
                **direct_binding,
                "content_witnesses": dict(content_witnesses),
            }
        else:
            initial_strict_workspace = validate_refreshed_workspace(validated_package)

    try:
        operation_root.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ContinuationRequestInvalid(
            "transaction operation root cannot be created",
            path=operation_root,
        ) from exc
    operation_root = _resolve_runtime_locator(
        runtime_root,
        f"transactions/{operation_id_value}",
    )
    package_publication, durable_package = publish_transaction_package(
        operation_root,
        validated_package,
    )
    durable_package = validate_transaction_package_request_binding(
        durable_package,
        envelope,
    )

    prepared_binding = frozen_binding
    strict_workspace_verified = initial_strict_workspace is not None
    if initial_strict_workspace is not None:
        prepared_binding = {
            key: initial_strict_workspace[key]
            for key in ("components", "fingerprint", "snapshot_digest")
        }
        workspace_publication = publish_prepared_workspace_components(
            operation_root,
            durable_package,
            prepared_binding["components"],
            prepared_binding["fingerprint"],
            content_witnesses=initial_strict_workspace["content_witnesses"],
        )
    else:
        workspace_publication = verify_prepared_workspace_components(
            operation_root,
            durable_package,
            frozen_binding["components"],
            frozen_binding["fingerprint"],
        )

    initial_publication = build_initial_guard_publication(
        task_instance_id=durable_package["task_instance_id"],
        operation_id=operation_id_value,
        transaction_epoch=durable_package["transaction_epoch"],
        package_digest=durable_package["package_digest"],
        updated_at=durable_package["published_at"],
    )
    publication_path = _resolve_runtime_locator(
        operation_root,
        durable_package["guard_publication_locator"],
    )
    publication_observation, current_publication = _observe_optional_canonical_record(
        publication_path,
        validate_guard_publication_progress_record,
    )
    if publication_observation == "unknown":
        raise ContinuationCasConflict(publication_path)
    if publication_observation == "verified_absent":
        if marker_observation != "verified_absent":
            raise ContinuationImmutableConflict(publication_path)
        publication_initialization = initialize_guard_publication_record(
            operation_root,
            initial_publication,
            locator=durable_package["guard_publication_locator"],
        )
        current_publication = initial_publication
    else:
        publication_initialization = "replayed"
    assert current_publication is not None
    if (
        initial_guard_publication_digest(current_publication)
        != initial_publication["record_digest"]
    ):
        raise ContinuationCanonicalJsonError(
            "durable guard publication does not match transaction package lineage"
        )

    marker_seed = build_candidate_marker(
        durable_package,
        initial_publication,
        published_at=durable_package["published_at"],
    )

    guard_seed = build_initial_transaction_guard(
        durable_package,
        updated_at=durable_package["published_at"],
    )
    proposal_locator = guard_history_locator(guard_seed)
    proposal_path = _resolve_runtime_locator(operation_root, proposal_locator)
    proposal_observation, _ = _observe_optional_canonical_record(
        proposal_path,
        validate_transaction_guard,
    )
    if proposal_observation == "unknown":
        raise ContinuationImmutableConflict(proposal_path)

    live_guard_path = _resolve_runtime_locator(runtime_root, TRANSACTION_GUARD_LOCATOR)
    live_guard_observation, _ = _observe_optional_canonical_record(
        live_guard_path,
        validate_transaction_guard,
    )
    receipt_path = _resolve_runtime_locator(
        runtime_root,
        f"receipts/{operation_id_value}.json",
    )
    try:
        receipt_path.read_bytes()
    except FileNotFoundError:
        receipt_observation = "verified_absent"
    except OSError:
        receipt_observation = "unknown"
    else:
        receipt_observation = "present"

    authority_initialization = "existing"
    current_workspace_observation: dict[str, Any] | None = None

    def refresh_workspace() -> dict[str, Any]:
        return validate_refreshed_workspace(durable_package)

    def ensure_strict_prepared_workspace() -> None:
        nonlocal prepared_binding, workspace_publication, strict_workspace_verified
        refreshed = refresh_workspace()
        prepared_binding = {
            key: refreshed[key]
            for key in ("components", "fingerprint", "snapshot_digest")
        }
        workspace_publication = publish_prepared_workspace_components(
            operation_root,
            durable_package,
            prepared_binding["components"],
            prepared_binding["fingerprint"],
            content_witnesses=refreshed["content_witnesses"],
        )
        strict_workspace_verified = True

    def ensure_frozen_workspace_artifact() -> None:
        nonlocal workspace_publication
        workspace_publication = verify_prepared_workspace_components(
            operation_root,
            durable_package,
            frozen_binding["components"],
            frozen_binding["fingerprint"],
        )

    def observe_consumed_workspace(*, require_complete: bool) -> None:
        nonlocal current_workspace_observation
        if observe_current_workspace is None:
            current_workspace_observation = {"status": "not_observed"}
            if require_complete:
                raise ContinuationLookupIncomplete(
                    "complete current workspace evidence is unavailable before metadata publication"
                )
            return
        observed = observe_current_workspace()
        if not isinstance(observed, Mapping):
            raise ContinuationCanonicalJsonError(
                "current workspace observation must be an object"
            )
        current = dict(observed)
        status = current.get("status")
        if status not in {"observed", "unknown"}:
            raise ContinuationCanonicalJsonError(
                "current workspace observation status is invalid"
            )
        if type(current.get("review_required")) is not bool:
            raise ContinuationCanonicalJsonError(
                "current workspace observation review_required must be a boolean"
            )
        if current.get("write_authority_granted") is not False:
            raise ContinuationCanonicalJsonError(
                "current workspace observation cannot grant write authority"
            )
        if status == "observed":
            head = current.get("head")
            if not isinstance(head, str) or _EXPECTED_HEAD_RE.fullmatch(head) is None:
                raise ContinuationCanonicalJsonError(
                    "current workspace observation head is invalid"
                )
            for field in (
                "raw_index_digest",
                "raw_flags_digest",
                "raw_status_digest",
                "current_workspace_fingerprint",
                "current_workspace_snapshot_digest",
            ):
                _require_digest(current.get(field), label=field)
            for field in ("status_candidate_count", "content_witness_count"):
                _require_non_negative_integer(current.get(field), label=field)
        elif require_complete:
            reason = current.get("error_code")
            detail = f": {reason}" if isinstance(reason, str) and reason else ""
            current_workspace_observation = current
            raise ContinuationLookupIncomplete(
                "complete current workspace evidence is unavailable before metadata publication"
                + detail
            )
        current_workspace_observation = current

    marker_publication = "replayed"
    candidate_staging_publication = "not_needed"
    candidate_lookup_pending = "not_needed"
    candidate_lookup_completion = "not_needed"
    formal_operation_created = False

    if marker_observation == "verified_absent":
        if (
            current_publication["state"] != "not_attempted"
            or proposal_observation != "verified_absent"
            or live_guard_observation != "verified_absent"
            or receipt_observation != "verified_absent"
        ):
            raise ContinuationImmutableConflict(marker_path)
        if durable_authority["state"] == "publishing":
            pending = _validate_lookup_pending(durable_authority["pending"])
            expected_pending = {
                "operation_id": operation_id_value,
                "namespace": "candidate",
                "action": "create",
                "record_locator": marker_locator,
                "expected_record_digest": None,
                "new_record_digest": marker_seed["marker_digest"],
                "staged_record_locator": candidate_marker_staging_locator(),
            }
            if pending != expected_pending:
                raise ContinuationLookupIncomplete(
                    "lookup authority carries another pending publication before candidate marker"
                )
            ensure_strict_prepared_workspace()
            verify_transaction_targets_all_before(
                runtime_root,
                operation_root,
                durable_package,
            )
            marker_publication, marker_locator, durable_marker = (
                publish_candidate_marker_from_lookup_pending(
                    runtime_root,
                    operation_root,
                    durable_authority,
                    marker_seed,
                )
            )
            formal_operation_created = marker_publication == "created"
            clean_authority = complete_lookup_authority_publication(
                durable_authority,
                updated_at=prepared_at,
            )
            candidate_lookup_completion = persist_lookup_authority_cas(
                runtime_root,
                durable_authority,
                clean_authority,
            )
            durable_authority = clean_authority
        elif durable_authority["state"] == "clean" and durable_authority["pending"] is None:
            ensure_strict_prepared_workspace()
            # The candidate marker is the formal-operation linearization point.
            # Revalidate the complete business write-set immediately before the
            # authority intent and final marker publication.
            verify_transaction_targets_all_before(
                runtime_root,
                operation_root,
                durable_package,
            )
            (
                candidate_staging_publication,
                staged_marker_locator,
                staged_marker,
            ) = stage_candidate_marker(operation_root, marker_seed)
            publishing_authority = build_candidate_lookup_pending(
                durable_authority,
                durable_package,
                staged_marker,
                staged_record_locator=staged_marker_locator,
                updated_at=prepared_at,
            )
            candidate_lookup_pending = persist_lookup_authority_cas(
                runtime_root,
                durable_authority,
                publishing_authority,
            )
            marker_publication, marker_locator, durable_marker = (
                publish_candidate_marker_from_lookup_pending(
                    runtime_root,
                    operation_root,
                    publishing_authority,
                    staged_marker,
                )
            )
            formal_operation_created = marker_publication == "created"
            clean_authority = complete_lookup_authority_publication(
                publishing_authority,
                updated_at=prepared_at,
            )
            candidate_lookup_completion = persist_lookup_authority_cas(
                runtime_root,
                publishing_authority,
                clean_authority,
            )
            durable_authority = clean_authority
        else:
            raise ContinuationLookupIncomplete(
                "lookup authority is not eligible for candidate publication"
            )
    else:
        ensure_frozen_workspace_artifact()
        if durable_authority["state"] == "publishing":
            pending = _validate_lookup_pending(durable_authority["pending"])
            if pending["namespace"] == "candidate":
                marker_publication, marker_locator, durable_marker = (
                    publish_candidate_marker_from_lookup_pending(
                        runtime_root,
                        operation_root,
                        durable_authority,
                        marker_seed,
                    )
                )
                clean_authority = complete_lookup_authority_publication(
                    durable_authority,
                    updated_at=prepared_at,
                )
                candidate_lookup_completion = persist_lookup_authority_cas(
                    runtime_root,
                    durable_authority,
                    clean_authority,
                )
                durable_authority = clean_authority
            elif pending["namespace"] != "guard":
                raise ContinuationLookupIncomplete(
                    "candidate marker exists while another namespace publication is pending"
                )
        elif durable_authority["state"] == "clean":
            if durable_authority["authority_revision"] < 1:
                raise ContinuationLookupIncomplete(
                    "candidate marker exists without lookup-authority publication history"
                )
        else:
            raise ContinuationLookupIncomplete(
                "candidate marker cannot proceed while lookup authority needs review"
            )
    assert durable_marker is not None
    validate_candidate_publication_lineage(
        durable_package,
        durable_marker,
        current_publication,
    )

    if proposal_observation == "verified_absent" and current_publication["state"] != "not_attempted":
        raise ContinuationImmutableConflict(proposal_path)
    proposal_publication, proposal_locator, durable_guard = publish_transaction_guard_proposal(
        operation_root,
        guard_seed,
    )

    snapshot = read_initial_guard_recovery_snapshot(
        runtime_root,
        operation_root,
        package_locator="package.json",
        candidate_marker_locator=marker_locator,
        live_guard_locator=TRANSACTION_GUARD_LOCATOR,
    )
    decision = classify_initial_guard_recovery_prefix(
        snapshot.package,
        snapshot.marker,
        snapshot.publication,
        snapshot.proposal,
        snapshot.authority,
        live_guard_locator=snapshot.live_guard_locator,
        live_guard_observation=snapshot.live_guard_observation,
        live_guard=snapshot.live_guard,
        receipt_observation=snapshot.receipt_observation,
    )
    assert workspace_publication is not None
    steps = {
        "request": request_publication,
        "package": package_publication,
        "prepared_workspace": workspace_publication["publication"],
        "guard_publication_initialization": publication_initialization,
        "lookup_authority_initialization": authority_initialization,
        "candidate_staging": candidate_staging_publication,
        "candidate_lookup_pending": candidate_lookup_pending,
        "candidate_marker": marker_publication,
        "candidate_lookup_completion": candidate_lookup_completion,
        "guard_proposal": proposal_publication,
        "guard_publication_intent": "not_needed",
        "lookup_pending": "not_needed",
        "live_guard": "not_needed",
        "lookup_completion": "not_needed",
        "guard_publication_completion": "not_needed",
    }
    initial_decision = decision.kind

    def persist_pending(
        publication: Mapping[str, Any],
        authority: Mapping[str, Any],
        *,
        advance_intent: bool,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        ensure_strict_prepared_workspace()
        active_publication = dict(publication)
        if advance_intent:
            intent = advance_guard_publication_to_publish_intent(
                active_publication,
                updated_at=prepared_at,
            )
            steps["guard_publication_intent"] = persist_guard_publication_cas(
                operation_root,
                active_publication,
                intent,
            )
            active_publication = intent
        publishing_authority = build_initial_guard_lookup_pending(
            authority,
            snapshot.package,
            snapshot.marker,
            active_publication,
            durable_guard,
            live_guard_locator=TRANSACTION_GUARD_LOCATOR,
            updated_at=prepared_at,
        )
        steps["lookup_pending"] = persist_initial_guard_pending_after_fresh_gates(
            runtime_root,
            operation_root,
            snapshot.package,
            snapshot.marker,
            active_publication,
            durable_guard,
            authority,
            publishing_authority,
            live_guard_locator=TRANSACTION_GUARD_LOCATOR,
        )
        return active_publication, publishing_authority

    def resume_pending(
        publication: Mapping[str, Any],
        publishing_authority: Mapping[str, Any],
    ) -> None:
        if snapshot.live_guard_observation == "verified_absent":
            ensure_strict_prepared_workspace()
        else:
            observe_consumed_workspace(require_complete=True)
        live_result, lookup_result, clean_authority = resume_initial_guard_lookup_publication(
            runtime_root,
            operation_root,
            snapshot.package,
            snapshot.marker,
            publication,
            durable_guard,
            publishing_authority,
            live_guard_locator=TRANSACTION_GUARD_LOCATOR,
            completed_at=prepared_at,
        )
        steps["live_guard"] = live_result
        steps["lookup_completion"] = lookup_result
        completion_result, _ = complete_initial_guard_publication_after_fresh_proof(
            runtime_root,
            operation_root,
            snapshot.package,
            snapshot.marker,
            publication,
            durable_guard,
            clean_authority,
            live_guard_locator=TRANSACTION_GUARD_LOCATOR,
            updated_at=prepared_at,
        )
        steps["guard_publication_completion"] = completion_result

    if decision.kind == "outside_initial_recovery_lane":
        active_publication, publishing_authority = persist_pending(
            snapshot.publication,
            snapshot.authority,
            advance_intent=True,
        )
        resume_pending(active_publication, publishing_authority)
    elif decision.kind == "branch1_needs_fresh_gates":
        active_publication, publishing_authority = persist_pending(
            snapshot.publication,
            snapshot.authority,
            advance_intent=False,
        )
        resume_pending(active_publication, publishing_authority)
    elif decision.kind == "branch2_resume_pending":
        resume_pending(
            snapshot.publication,
            snapshot.authority,
        )
    elif decision.kind == "branch3_complete_metadata":
        observe_consumed_workspace(require_complete=True)
        completion_result, _ = complete_initial_guard_publication_after_fresh_proof(
            runtime_root,
            operation_root,
            snapshot.package,
            snapshot.marker,
            snapshot.publication,
            durable_guard,
            snapshot.authority,
            live_guard_locator=TRANSACTION_GUARD_LOCATOR,
            updated_at=prepared_at,
        )
        steps["guard_publication_completion"] = completion_result
    elif decision.kind == "published_replay":
        observe_consumed_workspace(require_complete=False)
    else:
        raise ContinuationLookupIncomplete(
            f"initial transaction prepare requires another recovery lane: "
            f"{decision.kind}: {decision.reason}"
        )

    final_snapshot = read_initial_guard_recovery_snapshot(
        runtime_root,
        operation_root,
        package_locator="package.json",
        candidate_marker_locator=marker_locator,
        live_guard_locator=TRANSACTION_GUARD_LOCATOR,
    )
    final_decision = classify_initial_guard_recovery_prefix(
        final_snapshot.package,
        final_snapshot.marker,
        final_snapshot.publication,
        final_snapshot.proposal,
        final_snapshot.authority,
        live_guard_locator=final_snapshot.live_guard_locator,
        live_guard_observation=final_snapshot.live_guard_observation,
        live_guard=final_snapshot.live_guard,
        receipt_observation=final_snapshot.receipt_observation,
    )
    if final_decision.kind != "published_replay" or final_snapshot.live_guard is None:
        raise ContinuationLookupIncomplete(
            "initial transaction prepare did not reach the durable prepared guard state"
        )
    if current_workspace_observation is None:
        if strict_workspace_verified:
            current_workspace_observation = {
                "status": "matches_prepared",
                "review_required": False,
                "prepared_snapshot_digest": prepared_binding["snapshot_digest"],
            }
        else:
            observe_consumed_workspace(require_complete=False)
    status = (
        "replayed"
        if initial_decision == "published_replay"
        else "prepared"
        if formal_operation_created
        else "recovered"
        if initial_decision.startswith("branch")
        or marker_observation == "present"
        or candidate_lookup_completion != "not_needed"
        else "prepared"
    )
    return {
        "status": status,
        "operation_id": operation_id_value,
        "formal_operation_created": formal_operation_created,
        "write_authority_granted": False,
        "ordinary_write_authority_frozen": True,
        "operation_root": str(operation_root),
        "candidate_marker_locator": marker_locator,
        "package_digest": final_snapshot.package["package_digest"],
        "prepared_workspace_snapshot_digest": prepared_binding["snapshot_digest"],
        "guard_digest": final_snapshot.live_guard["guard_digest"],
        "guard_state": final_snapshot.live_guard["state"],
        "guard_publication_state": final_snapshot.publication["state"],
        "lookup_authority_state": final_snapshot.authority["state"],
        "prepared_workspace_revalidation": (
            "exact_match"
            if strict_workspace_verified
            else "consumed_guard_observation_only"
            if current_workspace_observation.get("status") == "observed"
            else "consumed_guard_observation_unknown"
        ),
        "current_workspace_observation": current_workspace_observation,
        "steps": steps,
        "package": final_snapshot.package,
        "marker": final_snapshot.marker,
        "guard": final_snapshot.live_guard,
        "guard_publication": final_snapshot.publication,
        "lookup_authority": final_snapshot.authority,
    }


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
    "CANONICAL_RESULT_DOMAIN",
    "CONFIG_V2_RECORD_DOMAIN",
    "CONFIG_V2_RECORD_FIELDS",
    "CONTROL_V2_RECORD_DOMAIN",
    "CONTROL_V2_RECORD_FIELDS",
    "ContinuationCanonicalJsonError",
    "ContinuationCasConflict",
    "ContinuationLookupIncomplete",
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
    "WORKSPACE_COMPONENTS_SCHEMA_VERSION",
    "WORKSPACE_FINGERPRINT_SCHEMA_VERSION",
    "WORKSPACE_FINGERPRINT_DOMAIN",
    "PREPARED_WORKSPACE_SNAPSHOT_DOMAIN",
    "EFFECT_JOURNAL_SCHEMA_VERSION",
    "EFFECT_JOURNAL_DOMAIN",
    "EFFECT_SNAPSHOT_SCHEMA_VERSION",
    "EFFECT_SNAPSHOT_DOMAIN",
    "EFFECT_CONTRACT_SCHEMA_VERSION",
    "EFFECT_CONTRACT_DOMAIN",
    "REQUEST_PAYLOAD_FIELDS",
    "TERMINAL_RECEIPT_DOMAIN",
    "TERMINAL_RECEIPT_RECORD_FIELDS",
    "TERMINAL_RECEIPT_RESULT_FIELDS",
    "TERMINAL_RECEIPT_SCHEMA_VERSION",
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
    "candidate_marker_locator",
    "caller_request_locator",
    "canonical_result_digest",
    "canonical_domain_digest",
    "canonical_excluding_digest",
    "canonical_json_bytes",
    "cleanup_intent_digest",
    "build_terminal_cleanup",
    "canonical_projection",
    "canonical_projection_digest",
    "classify_initial_guard_recovery_prefix",
    "complete_initial_guard_publication_after_fresh_proof",
    "config_v2_record_digest",
    "control_v2_record_digest",
    "finalize_scope_id",
    "guard_publication_digest",
    "guard_proposal_cancellation_digest",
    "guard_proposal_cancellation_locator",
    "guard_proposal_cancellation_source_authority_digest",
    "guard_history_locator",
    "initial_guard_publication_digest",
    "migration_record_digest",
    "lookup_authority_record_digest",
    "persist_guard_publication_cas",
    "persist_initial_guard_pending_after_fresh_gates",
    "persist_lookup_authority_cas",
    "publish_live_guard_from_lookup_pending",
    "operation_id",
    "direct_lookup_operation",
    "direct_lookup_request",
    "prepare_initial_transaction_guard",
    "publish_candidate_marker",
    "publish_immutable_bytes",
    "publish_prepared_workspace_components",
    "publish_terminal_receipt",
    "publish_transaction_package",
    "publish_transaction_guard_proposal",
    "read_initial_guard_recovery_snapshot",
    "recover_terminal_own_guard",
    "request_payload_digest",
    "resume_initial_guard_lookup_publication",
    "restore_paths",
    "snapshot_paths",
    "terminal_receipt_digest",
    "terminal_receipt_locator",
    "transaction_guard_digest",
    "transaction_package_digest",
    "advance_lookup_authority_to_publishing_create",
    "complete_lookup_authority_publication",
    "validate_transaction_package",
    "validate_transaction_package_request_binding",
    "validate_terminal_receipt",
    "validate_terminal_cleanup",
    "validate_terminal_receipt_package_binding",
    "validate_terminal_receipt_request_binding",
    "validate_candidate_marker",
    "validate_candidate_publication_lineage",
    "validate_caller_request_envelope",
    "validate_guard_publication_progress_record",
    "validate_guard_proposal_cancellation",
    "validate_initial_guard_publication",
    "validate_lookup_authority",
    "validate_transaction_guard",
    "verify_transaction_targets_all_before",
    "verify_lookup_guard_cancellation_chain",
    "workspace_content_digest",
    "validate_workspace_components",
    "workspace_component_digests",
    "workspace_fingerprint_digest",
    "build_workspace_fingerprint",
    "validate_workspace_fingerprint",
    "prepared_workspace_snapshot_digest",
    "validate_prepared_workspace_binding",
    "build_effect_journal_projection",
    "validate_effect_journal_projection",
    "effect_journal_digest",
    "effect_contract_digest",
    "validate_effect_contract",
    "effect_snapshot_digest",
    "build_effect_snapshot",
    "validate_effect_snapshot",
]
