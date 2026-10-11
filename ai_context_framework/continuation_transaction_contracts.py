"""Dependency-light Protocol v2 contract primitives.

This module owns the byte-unique canonical JSON encoder, domain-separated
digests and shared transaction contract errors.  It deliberately depends only
on the standard library so storage, guard, recovery and operation modules can
reuse the same objects without importing the compatibility facade.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Mapping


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


_WINDOWS_RESERVED_BASENAMES = {
    "AUX",
    "CON",
    "NUL",
    "PRN",
    *(f"COM{index}" for index in range(1, 10)),
    *(f"LPT{index}" for index in range(1, 10)),
}


WORKSPACE_CONTENT_DOMAIN = "acf.finalize.workspace-content.v1"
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
TRANSACTION_PACKAGE_DOMAIN = "acf.finalize.package.v1"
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
_SAFE_IDENTITY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,255}$")
_SAFE_LOCATOR_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,1023}$")
_EXPECTED_HEAD_RE = re.compile(r"^[0-9a-f]{40,64}$")
_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
_RFC3339_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$"
)


def _require_safe_identity(value: Any, *, label: str) -> str:
    if not isinstance(value, str) or _SAFE_IDENTITY_RE.fullmatch(value) is None:
        raise ContinuationCanonicalJsonError(f"{label} must match safe_identity")
    return value


def _require_identity(value: Any, *, label: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 256:
        raise ContinuationCanonicalJsonError(
            f"{label} must be a non-empty string up to 256 characters"
        )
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
            raise ContinuationCanonicalJsonError(
                f"{label} write_after requires present after_state"
            )
        _require_digest(target["after_digest"], label=f"{label} after_digest")
        _require_safe_locator(
            target["after_blob_locator"], label=f"{label} after_blob_locator"
        )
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
    _validate_nullable_safe_identity(
        source["owner_context_id"], label="owner_context_id"
    )
    _validate_nullable_digest(
        source["owner_context_digest"], label="owner_context_digest"
    )
    _validate_nullable_safe_identity(source["runner_id"], label="runner_id")
    _validate_nullable_safe_identity(
        source["handoff_obligation_id"], label="handoff_obligation_id"
    )
    _validate_nullable_digest(
        source["handoff_payload_digest"], label="handoff_payload_digest"
    )
    _validate_nullable_safe_locator(
        source["handoff_payload_locator"], label="handoff_payload_locator"
    )
    _require_digest(source["cleanup_intent_digest"], label="cleanup_intent_digest")


def transaction_package_digest(record: Mapping[str, Any]) -> str:
    return canonical_excluding_digest(
        TRANSACTION_PACKAGE_DOMAIN,
        record,
        ("package_digest", "published_at"),
    )


def validate_transaction_package(record: Mapping[str, Any]) -> dict[str, Any]:
    """Validate the frozen top-level and nested transaction-package v1 contract."""

    if not isinstance(record, Mapping):
        raise ContinuationCanonicalJsonError("transaction package must be an object")
    _require_exact_fields(record, TRANSACTION_PACKAGE_FIELDS, label="transaction package")
    if record["schema_version"] != TRANSACTION_PACKAGE_SCHEMA_VERSION:
        raise ContinuationCanonicalJsonError(
            "transaction package schema_version is invalid"
        )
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
    if (
        not isinstance(expected_head, str)
        or _EXPECTED_HEAD_RE.fullmatch(expected_head) is None
    ):
        raise ContinuationCanonicalJsonError(
            "expected_head must be lowercase 40-64 hex"
        )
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
        raise ContinuationCanonicalJsonError(
            "transaction package targets must contain exactly six items"
        )
    for ordinal, (logical_target, dispositions) in enumerate(TRANSACTION_TARGET_LAYOUT):
        _validate_transaction_target(
            targets[ordinal],
            ordinal=ordinal,
            logical_target=logical_target,
            allowed_dispositions=dispositions,
        )
    if len({canonical_json_bytes(target) for target in targets}) != len(targets):
        raise ContinuationCanonicalJsonError(
            "transaction package targets must be unique"
        )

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
        raise ContinuationCanonicalJsonError(
            "guard_publication_locator is invalid"
        )
    if (
        record["prepared_workspace_snapshot_locator"]
        != "prepared-workspace-components.json"
    ):
        raise ContinuationCanonicalJsonError(
            "prepared_workspace_snapshot_locator is invalid"
        )
    _require_timestamp(record["published_at"], label="transaction package published_at")
    if record["package_digest"] != transaction_package_digest(record):
        raise ContinuationCanonicalJsonError(
            "transaction package package_digest does not match content"
        )
    return dict(record)


def _effect_detached_copy(value: Mapping[str, Any]) -> dict[str, Any]:
    return json.loads(canonical_json_bytes(value).decode("utf-8"))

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
    return _effect_detached_copy(entry)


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
    return _effect_detached_copy(record)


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
    return _effect_detached_copy(record)

def workspace_content_digest(content: bytes) -> str:
    """Hash exact workspace bytes using the frozen Protocol v2 file-content domain."""

    if not isinstance(content, bytes):
        raise ContinuationCanonicalJsonError("workspace content digest requires exact bytes")
    return hashlib.sha256(
        WORKSPACE_CONTENT_DOMAIN.encode("ascii") + b"\x00" + content
    ).hexdigest()


__all__ = [
    "CLEANUP_INTENT_SOURCE_FIELDS",
    "EFFECT_JOURNAL_SCHEMA_VERSION",
    "EFFECT_JOURNAL_DOMAIN",
    "EFFECT_SNAPSHOT_SCHEMA_VERSION",
    "EFFECT_SNAPSHOT_DOMAIN",
    "EFFECT_CONTRACT_SCHEMA_VERSION",
    "EFFECT_CONTRACT_DOMAIN",
    "EFFECT_JOURNAL_FIELDS",
    "EFFECT_JOURNAL_ENTRY_FIELDS",
    "EFFECT_SNAPSHOT_FIELDS",
    "EFFECT_CONTRACT_FIELDS",
    "EFFECT_STATUSES",
    "EFFECT_RESPONSIBILITIES",
    "EFFECT_TERMINALITIES",
    "build_effect_journal_projection",
    "validate_effect_journal_projection",
    "effect_journal_digest",
    "effect_contract_digest",
    "validate_effect_contract",
    "effect_snapshot_digest",
    "build_effect_snapshot",
    "validate_effect_snapshot",
    "ContinuationCanonicalJsonError",
    "ContinuationCasConflict",
    "ContinuationIdempotencyConflict",
    "ContinuationImmutableConflict",
    "ContinuationLookupIncomplete",
    "ContinuationRequestInvalid",
    "ContinuationTargetBeforeImageDrift",
    "TRANSACTION_DURABILITY_LEVELS",
    "TRANSACTION_PACKAGE_DOMAIN",
    "TRANSACTION_PACKAGE_FIELDS",
    "TRANSACTION_PACKAGE_SCHEMA_VERSION",
    "TRANSACTION_TARGET_FIELDS",
    "TRANSACTION_TARGET_LAYOUT",
    "WORKSPACE_CONTENT_DOMAIN",
    "_EXPECTED_HEAD_RE",
    "_WINDOWS_RESERVED_BASENAMES",
    "_canonical_string",
    "_canonical_text",
    "_require_digest",
    "_require_exact_fields",
    "_require_identity",
    "_require_non_negative_integer",
    "_require_safe_identity",
    "_require_safe_locator",
    "_require_timestamp",
    "_validate_guard_cancellation_pointer",
    "_validate_cleanup_intent_source",
    "_validate_nullable_digest",
    "_validate_nullable_safe_identity",
    "_validate_nullable_safe_locator",
    "_validate_transaction_target",
    "canonical_domain_digest",
    "canonical_excluding_digest",
    "canonical_json_bytes",
    "canonical_projection",
    "canonical_projection_digest",
    "transaction_package_digest",
    "validate_transaction_package",
    "workspace_content_digest",
]
