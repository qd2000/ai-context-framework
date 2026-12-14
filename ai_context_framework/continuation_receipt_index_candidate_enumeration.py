"""Bounded marker-only enumeration for active Protocol v2 candidates.

The caller must already hold the task state lock and provide a verified clean
lookup-authority snapshot from that same lock session. This module enumerates
only the exact ``candidates/`` namespace, validates formal candidate markers,
and stops at the frozen 64-entry budget. It never dereferences transaction
packages, scans terminal history, acquires locks, writes files, or imports the
transaction compatibility facade or command modules.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ai_context_framework.continuation_receipt_index import (
    CleanLookupAuthoritySnapshot,
    LOOKUP_AUTHORITY_SCHEMA_VERSION,
    lookup_authority_snapshot_digest,
)
from ai_context_framework.continuation_transaction_contracts import (
    ContinuationCanonicalJsonError,
    ContinuationCasConflict,
    ContinuationLookupIncomplete,
    ContinuationRequestInvalid,
    _require_digest,
    _require_non_negative_integer,
    _require_safe_identity,
)
from ai_context_framework.continuation_transaction_guard import (
    candidate_marker_locator,
    validate_candidate_marker,
)
from ai_context_framework.continuation_transaction_storage import (
    _read_canonical_record,
    _resolve_runtime_locator,
)


CANDIDATE_NAMESPACE_LOCATOR = "candidates"
ACTIVE_CANDIDATE_SCAN_LIMIT = 64

_CANDIDATE_FILENAME_RE = re.compile(r"^([0-9a-f]{64})\.json$")

ResolveRuntimeLocator = Callable[[Path, str], Path]
ReadCanonicalRecord = Callable[[Path], tuple[dict[str, Any], bytes]]
ScanDirectory = Callable[[Path], Any]


class CandidateScanLimitExceeded(ContinuationLookupIncomplete):
    """The bounded active-candidate namespace contains a 65th marker."""

    error_code = "candidate_scan_limit_exceeded"

    def __init__(
        self,
        *,
        path: Path,
        limit: int = ACTIVE_CANDIDATE_SCAN_LIMIT,
        observed_count: int = ACTIVE_CANDIDATE_SCAN_LIMIT + 1,
    ) -> None:
        super().__init__(
            "active candidate scan exceeds the frozen bounded limit",
            path=path,
        )
        self.limit = limit
        self.observed_count = observed_count


@dataclass(frozen=True, slots=True)
class ActiveCandidateMarkerEnumeration:
    """Canonical marker inventory for one clean authority snapshot."""

    clean_authority_snapshot: CleanLookupAuthoritySnapshot
    candidate_count: int
    operation_ids: tuple[str, ...]
    marker_locators: tuple[str, ...]
    markers: tuple[dict[str, Any], ...]


def _validate_clean_authority_snapshot(
    snapshot: Any,
    *,
    expected_task_instance_id: str,
) -> CleanLookupAuthoritySnapshot:
    if not isinstance(snapshot, CleanLookupAuthoritySnapshot):
        raise ContinuationCanonicalJsonError(
            "active candidate enumeration requires CleanLookupAuthoritySnapshot"
        )
    expected_task_instance_id = _require_safe_identity(
        expected_task_instance_id,
        label="expected active-candidate task_instance_id",
    )
    if snapshot.schema_version != LOOKUP_AUTHORITY_SCHEMA_VERSION:
        raise ContinuationCanonicalJsonError(
            "active candidate authority snapshot schema_version is invalid"
        )
    task_instance_id = _require_safe_identity(
        snapshot.task_instance_id,
        label="active candidate authority task_instance_id",
    )
    if task_instance_id != expected_task_instance_id:
        raise ContinuationCanonicalJsonError(
            "active candidate authority snapshot task_instance_id does not match the expected task"
        )
    authority_epoch = _require_non_negative_integer(
        snapshot.authority_epoch,
        label="active candidate authority_epoch",
    )
    if authority_epoch < 1:
        raise ContinuationCanonicalJsonError(
            "active candidate authority_epoch must be at least 1"
        )
    authority_revision = _require_non_negative_integer(
        snapshot.authority_revision,
        label="active candidate authority_revision",
    )
    snapshot_digest = _require_digest(
        snapshot.snapshot_digest,
        label="active candidate authority snapshot_digest",
    )
    projection = {
        "schema_version": snapshot.schema_version,
        "task_instance_id": task_instance_id,
        "authority_epoch": authority_epoch,
        "authority_revision": authority_revision,
    }
    if snapshot_digest != lookup_authority_snapshot_digest(projection):
        raise ContinuationCanonicalJsonError(
            "active candidate authority snapshot_digest does not match content"
        )
    return snapshot


def _empty_enumeration(
    snapshot: CleanLookupAuthoritySnapshot,
) -> ActiveCandidateMarkerEnumeration:
    return ActiveCandidateMarkerEnumeration(
        clean_authority_snapshot=snapshot,
        candidate_count=0,
        operation_ids=(),
        marker_locators=(),
        markers=(),
    )


def _candidate_operation_id_from_name(name: Any, *, path: Path) -> str:
    if not isinstance(name, str):
        raise ContinuationLookupIncomplete(
            "candidate namespace entry name is not text",
            path=path,
        )
    match = _CANDIDATE_FILENAME_RE.fullmatch(name)
    if match is None:
        raise ContinuationLookupIncomplete(
            "candidate namespace contains an unexpected entry name",
            path=path,
        )
    return match.group(1)


def enumerate_active_candidate_markers_under_state_lock(
    runtime_root: Path,
    *,
    clean_authority_snapshot: CleanLookupAuthoritySnapshot,
    expected_task_instance_id: str,
    resolve_runtime_locator: ResolveRuntimeLocator | None = None,
    read_canonical_record: ReadCanonicalRecord | None = None,
    scandir: ScanDirectory | None = None,
) -> ActiveCandidateMarkerEnumeration:
    """Enumerate at most 64 formal candidate markers under the caller's lock.

    The 65th valid-shaped regular-file entry raises
    :class:`CandidateScanLimitExceeded` before its marker bytes are read.
    Every other namespace anomaly is durable lookup-incomplete evidence; no
    entry is skipped and no terminal/archive fallback scan is attempted.
    """

    snapshot = _validate_clean_authority_snapshot(
        clean_authority_snapshot,
        expected_task_instance_id=expected_task_instance_id,
    )
    runtime_root = Path(runtime_root)
    resolver = resolve_runtime_locator or _resolve_runtime_locator
    reader = read_canonical_record or _read_canonical_record
    scan = scandir or os.scandir

    try:
        candidates_directory = resolver(runtime_root, CANDIDATE_NAMESPACE_LOCATOR)
    except (ContinuationRequestInvalid, OSError) as exc:
        raise ContinuationLookupIncomplete(
            "candidate namespace cannot be resolved safely",
            path=runtime_root / CANDIDATE_NAMESPACE_LOCATOR,
        ) from exc

    try:
        scan_context = scan(candidates_directory)
    except FileNotFoundError:
        return _empty_enumeration(snapshot)
    except OSError as exc:
        raise ContinuationLookupIncomplete(
            "candidate namespace cannot be enumerated",
            path=candidates_directory,
        ) from exc

    collected: list[tuple[str, str, dict[str, Any]]] = []
    seen_operation_ids: set[str] = set()
    seen_locators: set[str] = set()
    try:
        with scan_context as entries:
            for entry in entries:
                entry_path = candidates_directory / str(getattr(entry, "name", ""))
                try:
                    is_regular_file = entry.is_file(follow_symlinks=False)
                except OSError as exc:
                    raise ContinuationLookupIncomplete(
                        "candidate namespace entry type cannot be inspected",
                        path=entry_path,
                    ) from exc
                if not is_regular_file:
                    raise ContinuationLookupIncomplete(
                        "candidate namespace contains a non-regular entry",
                        path=entry_path,
                    )

                operation_id = _candidate_operation_id_from_name(
                    entry.name,
                    path=entry_path,
                )
                locator = candidate_marker_locator(operation_id)
                if operation_id in seen_operation_ids or locator in seen_locators:
                    raise ContinuationLookupIncomplete(
                        "candidate namespace contains a duplicate operation identity",
                        path=entry_path,
                    )
                seen_operation_ids.add(operation_id)
                seen_locators.add(locator)

                observed_count = len(seen_operation_ids)
                if observed_count > ACTIVE_CANDIDATE_SCAN_LIMIT:
                    raise CandidateScanLimitExceeded(
                        path=candidates_directory,
                        observed_count=observed_count,
                    )

                try:
                    marker_path = resolver(runtime_root, locator)
                    marker_record, _ = reader(marker_path)
                    marker = validate_candidate_marker(marker_record)
                except (
                    ContinuationRequestInvalid,
                    ContinuationCasConflict,
                    ContinuationCanonicalJsonError,
                    OSError,
                ) as exc:
                    raise ContinuationLookupIncomplete(
                        "candidate marker is unreadable, noncanonical, or invalid",
                        path=runtime_root / locator,
                    ) from exc
                if marker["operation_id"] != operation_id:
                    raise ContinuationLookupIncomplete(
                        "candidate marker operation_id does not match its filename",
                        path=marker_path,
                    )
                if marker["task_instance_id"] != expected_task_instance_id:
                    raise ContinuationLookupIncomplete(
                        "candidate marker task_instance_id does not match the expected task",
                        path=marker_path,
                    )
                collected.append((operation_id, locator, dict(marker)))
    except CandidateScanLimitExceeded:
        raise
    except ContinuationLookupIncomplete:
        raise
    except OSError as exc:
        raise ContinuationLookupIncomplete(
            "candidate namespace enumeration failed",
            path=candidates_directory,
        ) from exc

    collected.sort(key=lambda item: item[0])
    return ActiveCandidateMarkerEnumeration(
        clean_authority_snapshot=snapshot,
        candidate_count=len(collected),
        operation_ids=tuple(item[0] for item in collected),
        marker_locators=tuple(item[1] for item in collected),
        markers=tuple(item[2] for item in collected),
    )


__all__ = [
    "ACTIVE_CANDIDATE_SCAN_LIMIT",
    "CANDIDATE_NAMESPACE_LOCATOR",
    "ActiveCandidateMarkerEnumeration",
    "CandidateScanLimitExceeded",
    "enumerate_active_candidate_markers_under_state_lock",
]
