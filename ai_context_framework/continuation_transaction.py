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

import hashlib
import os
import re
import time
from dataclasses import dataclass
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


@dataclass(frozen=True)
class FileSnapshot:
    path: Path
    existed: bool
    content: bytes | None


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
CANDIDATE_MARKER_FIELDS = (
    "schema_version",
    "task_instance_id",
    "operation_id",
    "transaction_epoch",
    "package_digest",
    "guard_publication_digest",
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
_SAFE_IDENTITY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,255}$")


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


def request_payload_digest(payload: Mapping[str, Any]) -> str:
    return canonical_projection_digest(FINALIZE_REQUEST_DOMAIN, payload, REQUEST_PAYLOAD_FIELDS)


def candidate_marker_digest(record: Mapping[str, Any]) -> str:
    return canonical_projection_digest(
        CANDIDATE_MARKER_DOMAIN,
        record,
        CANDIDATE_MARKER_FIELDS,
    )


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
    if _SAFE_IDENTITY_RE.fullmatch(client_request_id) is None:
        raise ContinuationCanonicalJsonError("client_request_id is not a safe identity")
    return f"continuation/requests/{client_request_id}.json"


def _write_all(fd: int, content: bytes) -> None:
    view = memoryview(content)
    while view:
        written = os.write(fd, view)
        if written <= 0:  # pragma: no cover - defensive OS boundary
            raise OSError("continuation write made no progress")
        view = view[written:]


def publish_immutable_bytes(path: Path, content: bytes) -> str:
    """Create one immutable artifact and verify exact-byte replay.

    The final locator is created with O_EXCL. A crash may leave an incomplete
    first publication, but recovery then fails closed on a byte mismatch
    instead of replacing it. Higher-level Windows durability remains subject
    to the dedicated Phase B/C hard-kill harness.
    """

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags, 0o600)
    except FileExistsError:
        try:
            existing = path.read_bytes()
        except OSError as exc:
            raise ContinuationImmutableConflict(path) from exc
        if existing != content:
            raise ContinuationImmutableConflict(path)
        return "replayed"
    try:
        _write_all(fd, content)
        os.fsync(fd)
    finally:
        os.close(fd)
    try:
        reopened = path.read_bytes()
    except OSError as exc:
        raise ContinuationImmutableConflict(path) from exc
    if reopened != content:
        raise ContinuationImmutableConflict(path)
    return "created"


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
    "CANDIDATE_MARKER_DOMAIN",
    "CANDIDATE_MARKER_FIELDS",
    "CONFIG_V2_RECORD_DOMAIN",
    "CONFIG_V2_RECORD_FIELDS",
    "CONTROL_V2_RECORD_DOMAIN",
    "CONTROL_V2_RECORD_FIELDS",
    "ContinuationCanonicalJsonError",
    "ContinuationImmutableConflict",
    "ContinuationTransactionError",
    "FINALIZE_OPERATION_DOMAIN",
    "FINALIZE_REQUEST_DOMAIN",
    "FINALIZE_SCOPE_DOMAIN",
    "FileSnapshot",
    "MIGRATION_RECORD_DOMAIN",
    "MIGRATION_RECORD_FIELDS",
    "REQUEST_PAYLOAD_FIELDS",
    "TERMINAL_RECEIPT_DOMAIN",
    "TRANSACTION_GUARD_DOMAIN",
    "TRANSACTION_PACKAGE_DOMAIN",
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
    "migration_record_digest",
    "operation_id",
    "publish_immutable_bytes",
    "request_payload_digest",
    "restore_paths",
    "snapshot_paths",
    "terminal_receipt_digest",
    "transaction_guard_digest",
    "transaction_package_digest",
]
