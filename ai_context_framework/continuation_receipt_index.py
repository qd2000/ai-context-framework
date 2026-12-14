"""Dependency-light Protocol v2 receipt-index contracts.

Receipt indexes are rebuildable lookup caches, never historical authority.
This module therefore owns only the frozen pure record shape, canonical
digests, virtual operation keys, and completeness verification against an
already-validated clean lookup-authority snapshot plus an already-verified
bounded authoritative entry set.  It performs no I/O, locking, scanning, or
repair and deliberately does not import the transaction facade or commands.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable, Mapping

from ai_context_framework.continuation_transaction_contracts import (
    ContinuationCanonicalJsonError,
    ContinuationLookupIncomplete,
    _require_digest,
    _require_exact_fields,
    _require_non_negative_integer,
    _require_safe_identity,
    _require_safe_locator,
    _require_timestamp,
    canonical_excluding_digest,
    canonical_projection_digest,
)


RECEIPT_INDEX_SCHEMA_VERSION = "acf.continuation.receipt-index.v1"
RECEIPT_INDEX_DOMAIN = "acf.finalize.receipt-index.v1"
RECEIPT_INDEX_COVERAGE_DOMAIN = "acf.finalize.coverage-snapshot.v1"
LOOKUP_AUTHORITY_SCHEMA_VERSION = "acf.continuation.lookup-authority.v1"
LOOKUP_AUTHORITY_SNAPSHOT_DOMAIN = "acf.finalize.authority-snapshot.v1"

RECEIPT_INDEX_ENTRY_FIELDS = (
    "entry_type",
    "operation_id",
    "client_request_id",
    "lease_id",
    "generation",
    "record_digest",
    "record_locator",
)
RECEIPT_INDEX_RECORD_FIELDS = (
    "schema_version",
    "shard",
    "covered_path_start",
    "covered_path_end",
    "last_rebuilt_revision",
    "authority_epoch",
    "coverage_through_authority_revision",
    "coverage_snapshot_digest",
    "completeness",
    "index_digest",
    "entries",
    "updated_at",
    "task_instance_id",
)
RECEIPT_INDEX_COVERAGE_FIELDS = (
    "schema_version",
    "task_instance_id",
    "shard",
    "covered_path_start",
    "covered_path_end",
    "authority_epoch",
    "coverage_through_authority_revision",
    "entries",
)
LOOKUP_AUTHORITY_SNAPSHOT_FIELDS = (
    "schema_version",
    "task_instance_id",
    "authority_epoch",
    "authority_revision",
)
RECEIPT_INDEX_ENTRY_TYPES = frozenset(
    {"terminal_receipt", "candidate_package", "transaction_guard"}
)
RECEIPT_INDEX_COMPLETENESS = frozenset({"complete", "partial", "unknown"})
VIRTUAL_OPERATION_KEY_PREFIX = "operations/"

_OPERATION_ID_RE = re.compile(r"^[0-9a-f]{64}$")
_VIRTUAL_OPERATION_KEY_RE = re.compile(r"^operations/[0-9a-f]{64}$")


@dataclass(frozen=True, slots=True)
class CleanLookupAuthoritySnapshot:
    """Pure projection of an independently validated clean authority record.

    ``from_verified_authority`` intentionally validates only the fields needed
    for this projection.  The caller must first run the authoritative lookup-
    authority validator, including its self digest and cancellation chain.
    """

    schema_version: str
    task_instance_id: str
    authority_epoch: int
    authority_revision: int
    snapshot_digest: str

    @classmethod
    def from_verified_authority(
        cls,
        authority: Mapping[str, Any],
    ) -> CleanLookupAuthoritySnapshot:
        if not isinstance(authority, Mapping):
            raise ContinuationCanonicalJsonError(
                "verified lookup authority must be an object"
            )
        if authority.get("schema_version") != LOOKUP_AUTHORITY_SCHEMA_VERSION:
            raise ContinuationCanonicalJsonError(
                "verified lookup authority schema_version is invalid"
            )
        if authority.get("state") != "clean" or authority.get("pending") is not None:
            raise ContinuationLookupIncomplete(
                "receipt-index coverage requires a clean lookup-authority snapshot"
            )
        task_instance_id = _require_safe_identity(
            authority.get("task_instance_id"),
            label="lookup authority task_instance_id",
        )
        authority_epoch = _require_non_negative_integer(
            authority.get("authority_epoch"),
            label="lookup authority authority_epoch",
        )
        if authority_epoch < 1:
            raise ContinuationCanonicalJsonError(
                "lookup authority authority_epoch must be at least 1"
            )
        authority_revision = _require_non_negative_integer(
            authority.get("authority_revision"),
            label="lookup authority authority_revision",
        )
        projection = {
            "schema_version": LOOKUP_AUTHORITY_SCHEMA_VERSION,
            "task_instance_id": task_instance_id,
            "authority_epoch": authority_epoch,
            "authority_revision": authority_revision,
        }
        return cls(
            **projection,
            snapshot_digest=lookup_authority_snapshot_digest(projection),
        )


def _require_operation_id(value: Any) -> str:
    if not isinstance(value, str) or _OPERATION_ID_RE.fullmatch(value) is None:
        raise ContinuationCanonicalJsonError(
            "receipt-index operation_id must be a lowercase 64-hex identity"
        )
    return value


def _require_virtual_operation_key(value: Any, *, label: str) -> str:
    if not isinstance(value, str) or _VIRTUAL_OPERATION_KEY_RE.fullmatch(value) is None:
        raise ContinuationCanonicalJsonError(
            f"{label} must match operations/<lowercase-64hex-operation-id>"
        )
    return value


def virtual_operation_key(operation_id: str) -> str:
    """Return the frozen ASCII virtual key for one deterministic operation."""

    return VIRTUAL_OPERATION_KEY_PREFIX + _require_operation_id(operation_id)


def receipt_index_digest(record: Mapping[str, Any]) -> str:
    """Hash every index field except the self digest and mutable timestamp."""

    return canonical_excluding_digest(
        RECEIPT_INDEX_DOMAIN,
        record,
        ("index_digest", "updated_at"),
    )


def coverage_snapshot_digest(record: Mapping[str, Any]) -> str:
    """Hash the bounded typed entry set and its authority watermark."""

    return canonical_projection_digest(
        RECEIPT_INDEX_COVERAGE_DOMAIN,
        record,
        RECEIPT_INDEX_COVERAGE_FIELDS,
    )


def lookup_authority_snapshot_digest(record: Mapping[str, Any]) -> str:
    """Hash the clean authority identity/epoch/revision projection."""

    return canonical_projection_digest(
        LOOKUP_AUTHORITY_SNAPSHOT_DOMAIN,
        record,
        LOOKUP_AUTHORITY_SNAPSHOT_FIELDS,
    )


def _entry_sort_key(entry: Mapping[str, Any]) -> tuple[str, str, str]:
    return (
        str(entry["record_locator"]),
        str(entry["entry_type"]),
        str(entry["operation_id"]),
    )


def validate_receipt_index_entry(record: Mapping[str, Any]) -> dict[str, Any]:
    """Validate one typed candidate/guard/receipt index projection."""

    if not isinstance(record, Mapping):
        raise ContinuationCanonicalJsonError("receipt-index entry must be an object")
    _require_exact_fields(
        record,
        RECEIPT_INDEX_ENTRY_FIELDS,
        label="receipt-index entry",
    )
    entry_type = record["entry_type"]
    if entry_type not in RECEIPT_INDEX_ENTRY_TYPES:
        raise ContinuationCanonicalJsonError("receipt-index entry_type is invalid")
    normalized = {
        "entry_type": str(entry_type),
        "operation_id": _require_operation_id(record["operation_id"]),
        "client_request_id": _require_safe_identity(
            record["client_request_id"],
            label="receipt-index client_request_id",
        ),
        "lease_id": _require_safe_identity(
            record["lease_id"],
            label="receipt-index lease_id",
        ),
        "generation": _require_non_negative_integer(
            record["generation"],
            label="receipt-index generation",
        ),
        "record_digest": _require_digest(
            record["record_digest"],
            label="receipt-index record_digest",
        ),
        "record_locator": _require_safe_locator(
            record["record_locator"],
            label="receipt-index record_locator",
        ),
    }
    return normalized


def _validate_entry_collection(
    entries: Any,
    *,
    require_sorted: bool,
) -> list[dict[str, Any]]:
    if not isinstance(entries, list):
        raise ContinuationCanonicalJsonError("receipt-index entries must be an array")
    normalized = [validate_receipt_index_entry(entry) for entry in entries]
    keys = [_entry_sort_key(entry) for entry in normalized]
    if require_sorted and keys != sorted(keys):
        raise ContinuationCanonicalJsonError(
            "receipt-index entries must be sorted by record_locator, entry_type, operation_id"
        )
    if len(keys) != len(set(keys)):
        raise ContinuationCanonicalJsonError("receipt-index entries must be unique")
    locators = [entry["record_locator"] for entry in normalized]
    if len(locators) != len(set(locators)):
        raise ContinuationCanonicalJsonError(
            "receipt-index record_locator values must be unique"
        )
    typed_operations = [
        (entry["entry_type"], entry["operation_id"])
        for entry in normalized
    ]
    if len(typed_operations) != len(set(typed_operations)):
        raise ContinuationCanonicalJsonError(
            "receipt-index cannot repeat an entry_type for one operation"
        )
    return normalized


def validate_receipt_index(record: Mapping[str, Any]) -> dict[str, Any]:
    """Validate the frozen receipt-index record and both canonical digests."""

    if not isinstance(record, Mapping):
        raise ContinuationCanonicalJsonError("receipt index must be an object")
    _require_exact_fields(
        record,
        RECEIPT_INDEX_RECORD_FIELDS,
        label="receipt index",
    )
    if record["schema_version"] != RECEIPT_INDEX_SCHEMA_VERSION:
        raise ContinuationCanonicalJsonError(
            "receipt index schema_version is invalid"
        )
    shard = record["shard"]
    if not isinstance(shard, str) or not shard:
        raise ContinuationCanonicalJsonError(
            "receipt index shard must be a non-empty string"
        )
    covered_start = _require_virtual_operation_key(
        record["covered_path_start"],
        label="receipt index covered_path_start",
    )
    covered_end = _require_virtual_operation_key(
        record["covered_path_end"],
        label="receipt index covered_path_end",
    )
    if covered_start > covered_end:
        raise ContinuationCanonicalJsonError(
            "receipt index covered path range must use ascending ASCII order"
        )
    last_rebuilt_revision = _require_non_negative_integer(
        record["last_rebuilt_revision"],
        label="receipt index last_rebuilt_revision",
    )
    authority_epoch = _require_non_negative_integer(
        record["authority_epoch"],
        label="receipt index authority_epoch",
    )
    if authority_epoch < 1:
        raise ContinuationCanonicalJsonError(
            "receipt index authority_epoch must be at least 1"
        )
    coverage_revision = _require_non_negative_integer(
        record["coverage_through_authority_revision"],
        label="receipt index coverage_through_authority_revision",
    )
    completeness = record["completeness"]
    if completeness not in RECEIPT_INDEX_COMPLETENESS:
        raise ContinuationCanonicalJsonError(
            "receipt index completeness is invalid"
        )
    entries = _validate_entry_collection(record["entries"], require_sorted=True)
    for entry in entries:
        key = virtual_operation_key(entry["operation_id"])
        if not covered_start <= key <= covered_end:
            raise ContinuationCanonicalJsonError(
                "receipt-index entry lies outside the covered virtual-key range"
            )
    normalized = {
        "schema_version": RECEIPT_INDEX_SCHEMA_VERSION,
        "shard": shard,
        "covered_path_start": covered_start,
        "covered_path_end": covered_end,
        "last_rebuilt_revision": last_rebuilt_revision,
        "authority_epoch": authority_epoch,
        "coverage_through_authority_revision": coverage_revision,
        "coverage_snapshot_digest": _require_digest(
            record["coverage_snapshot_digest"],
            label="receipt index coverage_snapshot_digest",
        ),
        "completeness": str(completeness),
        "index_digest": _require_digest(
            record["index_digest"],
            label="receipt index index_digest",
        ),
        "entries": entries,
        "updated_at": _require_timestamp(
            record["updated_at"],
            label="receipt index updated_at",
        ),
        "task_instance_id": _require_safe_identity(
            record["task_instance_id"],
            label="receipt index task_instance_id",
        ),
    }
    if normalized["coverage_snapshot_digest"] != coverage_snapshot_digest(normalized):
        raise ContinuationCanonicalJsonError(
            "receipt index coverage_snapshot_digest does not match content"
        )
    if normalized["index_digest"] != receipt_index_digest(normalized):
        raise ContinuationCanonicalJsonError(
            "receipt index index_digest does not match content"
        )
    return normalized


def verify_receipt_index_coverage(
    record: Mapping[str, Any],
    *,
    clean_authority_snapshot: CleanLookupAuthoritySnapshot,
    verified_entries: Iterable[Mapping[str, Any]],
    query_operation_id: str | None = None,
) -> dict[str, Any]:
    """Prove one bounded range complete for a fresh clean authority snapshot.

    ``verified_entries`` must be the complete authoritative candidate/guard/
    receipt projections in this shard range.  The function never scans or
    repairs storage; a mismatch is lookup incompleteness, not absence.
    """

    index = validate_receipt_index(record)
    if not isinstance(clean_authority_snapshot, CleanLookupAuthoritySnapshot):
        raise ContinuationCanonicalJsonError(
            "receipt-index coverage requires CleanLookupAuthoritySnapshot"
        )
    authority_projection = {
        "schema_version": clean_authority_snapshot.schema_version,
        "task_instance_id": clean_authority_snapshot.task_instance_id,
        "authority_epoch": clean_authority_snapshot.authority_epoch,
        "authority_revision": clean_authority_snapshot.authority_revision,
    }
    if (
        clean_authority_snapshot.schema_version != LOOKUP_AUTHORITY_SCHEMA_VERSION
        or clean_authority_snapshot.snapshot_digest
        != lookup_authority_snapshot_digest(authority_projection)
    ):
        raise ContinuationCanonicalJsonError(
            "clean lookup-authority snapshot digest is invalid"
        )
    if index["completeness"] != "complete":
        raise ContinuationLookupIncomplete(
            "receipt-index shard completeness is not complete"
        )
    if index["task_instance_id"] != clean_authority_snapshot.task_instance_id:
        raise ContinuationLookupIncomplete(
            "receipt-index task identity does not match the clean authority snapshot"
        )
    if index["authority_epoch"] != clean_authority_snapshot.authority_epoch:
        raise ContinuationLookupIncomplete(
            "receipt-index authority epoch is stale or from another namespace"
        )
    if (
        index["coverage_through_authority_revision"]
        != clean_authority_snapshot.authority_revision
    ):
        raise ContinuationLookupIncomplete(
            "receipt-index authority revision watermark is not fresh"
        )
    expected = _validate_entry_collection(list(verified_entries), require_sorted=False)
    expected.sort(key=_entry_sort_key)
    for entry in expected:
        key = virtual_operation_key(entry["operation_id"])
        if not index["covered_path_start"] <= key <= index["covered_path_end"]:
            raise ContinuationLookupIncomplete(
                "verified authoritative entry lies outside the receipt-index range"
            )
    if index["entries"] != expected:
        raise ContinuationLookupIncomplete(
            "receipt-index typed entry set does not cover the verified authoritative set"
        )
    if query_operation_id is not None:
        query_key = virtual_operation_key(query_operation_id)
        if not index["covered_path_start"] <= query_key <= index["covered_path_end"]:
            raise ContinuationLookupIncomplete(
                "query operation key is outside the receipt-index covered range"
            )
    return index


__all__ = [
    "CleanLookupAuthoritySnapshot",
    "LOOKUP_AUTHORITY_SCHEMA_VERSION",
    "LOOKUP_AUTHORITY_SNAPSHOT_DOMAIN",
    "LOOKUP_AUTHORITY_SNAPSHOT_FIELDS",
    "RECEIPT_INDEX_COMPLETENESS",
    "RECEIPT_INDEX_COVERAGE_DOMAIN",
    "RECEIPT_INDEX_COVERAGE_FIELDS",
    "RECEIPT_INDEX_DOMAIN",
    "RECEIPT_INDEX_ENTRY_FIELDS",
    "RECEIPT_INDEX_ENTRY_TYPES",
    "RECEIPT_INDEX_RECORD_FIELDS",
    "RECEIPT_INDEX_SCHEMA_VERSION",
    "VIRTUAL_OPERATION_KEY_PREFIX",
    "coverage_snapshot_digest",
    "lookup_authority_snapshot_digest",
    "receipt_index_digest",
    "validate_receipt_index",
    "validate_receipt_index_entry",
    "verify_receipt_index_coverage",
    "virtual_operation_key",
]
