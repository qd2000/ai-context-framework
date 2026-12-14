"""Bounded candidate-package assembly for Protocol v2 receipt indexes.

The caller must already hold the task state lock and provide both a fresh
clean lookup-authority snapshot and the marker enumeration captured under the
same lock.  This module validates that frozen enumeration before performing at
most 64 exact package observations.  It never scans transaction, receipt, or
archive namespaces, acquires locks, writes files, publishes indexes, or imports
the transaction compatibility facade or command modules.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ai_context_framework.continuation_receipt_index import (
    CleanLookupAuthoritySnapshot,
    validate_receipt_index_entry,
    virtual_operation_key,
)
from ai_context_framework.continuation_receipt_index_candidate_enumeration import (
    ACTIVE_CANDIDATE_SCAN_LIMIT,
    ActiveCandidateMarkerEnumeration,
    _validate_clean_authority_snapshot,
)
from ai_context_framework.continuation_receipt_index_projection import (
    build_candidate_package_index_entry,
)
from ai_context_framework.continuation_transaction_contracts import (
    ContinuationCanonicalJsonError,
    ContinuationCasConflict,
    ContinuationImmutableConflict,
    ContinuationLookupIncomplete,
    ContinuationRequestInvalid,
    _require_non_negative_integer,
    _require_safe_identity,
    canonical_json_bytes,
    validate_transaction_package,
)
from ai_context_framework.continuation_transaction_guard import (
    candidate_marker_locator,
    validate_candidate_marker,
)
from ai_context_framework.continuation_transaction_storage import (
    _decode_canonical_record,
    _observe_optional_canonical_record,
    _resolve_runtime_locator,
)


CANDIDATE_PACKAGE_ASSEMBLY_COMPLETENESS = frozenset(
    {"complete", "partial", "unknown"}
)
CANDIDATE_PACKAGE_ISSUE_COMPLETENESS = frozenset({"partial", "unknown"})

_COMPLETENESS_RANK = {"complete": 0, "partial": 1, "unknown": 2}
_PACKAGE_OBSERVATION_STATES = frozenset(
    {"present", "verified_absent", "unknown"}
)

ResolveRuntimeLocator = Callable[[Path, str], Path]
ObserveOptionalRecord = Callable[
    [Path, Callable[[Mapping[str, Any]], dict[str, Any]]],
    tuple[str, dict[str, Any] | None],
]
ObserveOptionalCanonicalRecordWithBytes = Callable[
    [Path, Callable[[Mapping[str, Any]], dict[str, Any]]],
    tuple[str, dict[str, Any] | None, bytes | None],
]
BuildCandidateEntry = Callable[..., dict[str, Any]]

_DURABLE_PACKAGE_OBSERVATION_ERRORS = (
    ContinuationLookupIncomplete,
    ContinuationCasConflict,
    ContinuationImmutableConflict,
    ContinuationCanonicalJsonError,
    ContinuationRequestInvalid,
    OSError,
)


@dataclass(frozen=True, slots=True)
class CandidatePackageAssemblyIssue:
    """One bounded marker-to-package completeness failure."""

    operation_id: str
    completeness: str
    reason_code: str


@dataclass(frozen=True, slots=True)
class ActiveCandidatePackageAssembly:
    """Candidate-package entries proven under one clean authority snapshot.

    ``complete`` applies only to the enumerated active candidate namespace. It
    does not prove terminal history, the global live guard, a virtual-key range,
    or any receipt-index shard complete.
    """

    clean_authority_snapshot: CleanLookupAuthoritySnapshot
    candidate_count: int
    completeness: str
    entries: tuple[dict[str, Any], ...]
    issues: tuple[CandidatePackageAssemblyIssue, ...]


@dataclass(frozen=True, slots=True)
class CandidatePackageRecordEvidence:
    """One exact immutable package backing a complete assembly entry."""

    operation_id: str
    package_record: dict[str, Any]
    package_record_bytes: bytes
    index_entry: dict[str, Any]


@dataclass(frozen=True, slots=True)
class ActiveCandidatePackageEvidenceAssembly:
    """Candidate-package assembly plus exact same-read package evidence.

    The result covers only the already bounded active-candidate enumeration.
    It does not prove any other namespace complete or grant write authority.
    """

    package_assembly: ActiveCandidatePackageAssembly
    package_evidence: tuple[CandidatePackageRecordEvidence, ...]
    namespace_completeness_proven: bool = field(default=False, init=False)
    fresh_capacity_admission_granted: bool = field(default=False, init=False)
    business_write_count: int = field(default=0, init=False)
    write_authority_granted: bool = field(default=False, init=False)


def _package_locator(operation_id: str) -> str:
    virtual_operation_key(operation_id)
    return f"transactions/{operation_id}/package.json"


def _validate_enumeration(
    enumeration: Any,
    *,
    clean_authority_snapshot: CleanLookupAuthoritySnapshot,
    expected_task_instance_id: str,
) -> tuple[tuple[str, dict[str, Any]], ...]:
    snapshot = _validate_clean_authority_snapshot(
        clean_authority_snapshot,
        expected_task_instance_id=expected_task_instance_id,
    )
    if not isinstance(enumeration, ActiveCandidateMarkerEnumeration):
        raise ContinuationCanonicalJsonError(
            "candidate package assembly requires ActiveCandidateMarkerEnumeration"
        )
    enumeration_snapshot = _validate_clean_authority_snapshot(
        enumeration.clean_authority_snapshot,
        expected_task_instance_id=expected_task_instance_id,
    )
    if enumeration_snapshot != snapshot:
        raise ContinuationCanonicalJsonError(
            "candidate marker enumeration does not match the clean authority snapshot"
        )

    candidate_count = _require_non_negative_integer(
        enumeration.candidate_count,
        label="candidate marker enumeration candidate_count",
    )
    if candidate_count > ACTIVE_CANDIDATE_SCAN_LIMIT:
        raise ContinuationCanonicalJsonError(
            "candidate marker enumeration exceeds the frozen bounded limit"
        )
    if not isinstance(enumeration.operation_ids, tuple):
        raise ContinuationCanonicalJsonError(
            "candidate marker enumeration operation_ids must be a tuple"
        )
    if not isinstance(enumeration.marker_locators, tuple):
        raise ContinuationCanonicalJsonError(
            "candidate marker enumeration marker_locators must be a tuple"
        )
    if not isinstance(enumeration.markers, tuple):
        raise ContinuationCanonicalJsonError(
            "candidate marker enumeration markers must be a tuple"
        )
    if not (
        len(enumeration.operation_ids)
        == len(enumeration.marker_locators)
        == len(enumeration.markers)
        == candidate_count
    ):
        raise ContinuationCanonicalJsonError(
            "candidate marker enumeration arrays do not match candidate_count"
        )

    validated: list[tuple[str, dict[str, Any]]] = []
    previous_operation_id: str | None = None
    for operation_id, locator, marker_record in zip(
        enumeration.operation_ids,
        enumeration.marker_locators,
        enumeration.markers,
        strict=True,
    ):
        virtual_operation_key(operation_id)
        if previous_operation_id is not None and operation_id <= previous_operation_id:
            raise ContinuationCanonicalJsonError(
                "candidate marker enumeration operation_ids are not strictly ordered"
            )
        expected_locator = candidate_marker_locator(operation_id)
        if locator != expected_locator:
            raise ContinuationCanonicalJsonError(
                "candidate marker enumeration locator does not match operation_id"
            )
        marker = validate_candidate_marker(marker_record)
        if marker["task_instance_id"] != expected_task_instance_id:
            raise ContinuationCanonicalJsonError(
                "candidate marker enumeration task_instance_id does not match the expected task"
            )
        if marker["operation_id"] != operation_id:
            raise ContinuationCanonicalJsonError(
                "candidate marker enumeration marker does not match operation_id"
            )
        validated.append((operation_id, marker))
        previous_operation_id = operation_id
    return tuple(validated)


def _normalize_package_observation(
    observation: Any,
) -> tuple[str, Mapping[str, Any] | None]:
    if not isinstance(observation, tuple) or len(observation) != 2:
        raise ContinuationCanonicalJsonError(
            "candidate package observation must be a (state, record) tuple"
        )
    state, record = observation
    if state not in _PACKAGE_OBSERVATION_STATES:
        raise ContinuationCanonicalJsonError(
            "candidate package observation state is invalid"
        )
    if state == "present":
        if not isinstance(record, Mapping):
            raise ContinuationCanonicalJsonError(
                "present candidate package observation requires a record"
            )
    elif record is not None:
        raise ContinuationCanonicalJsonError(
            "non-present candidate package observation cannot carry a record"
        )
    return str(state), record


def _normalize_exact_package_observation(
    observation: Any,
) -> tuple[str, Mapping[str, Any] | None, bytes | None]:
    if not isinstance(observation, tuple) or len(observation) != 3:
        raise ContinuationCanonicalJsonError(
            "exact candidate package observation must be a (state, record, bytes) tuple"
        )
    state, record, content = observation
    if state not in _PACKAGE_OBSERVATION_STATES:
        raise ContinuationCanonicalJsonError(
            "exact candidate package observation state is invalid"
        )
    if state == "present":
        if not isinstance(record, Mapping) or not isinstance(content, bytes):
            raise ContinuationCanonicalJsonError(
                "present exact candidate package observation requires a record and bytes"
            )
    elif record is not None or content is not None:
        raise ContinuationCanonicalJsonError(
            "non-present exact candidate package observation cannot carry payload"
        )
    return str(state), record, content


def _observe_optional_candidate_package_with_bytes(
    path: Path,
    validator: Callable[[Mapping[str, Any]], dict[str, Any]],
) -> tuple[str, dict[str, Any] | None, bytes | None]:
    """Read one optional package once while preserving its canonical bytes."""

    try:
        content = path.read_bytes()
    except FileNotFoundError:
        return "verified_absent", None, None
    except OSError:
        return "unknown", None, None
    try:
        record, _ = _decode_canonical_record(path, content)
        validated = validator(record)
        if canonical_json_bytes(validated) != content:
            raise ContinuationCanonicalJsonError(
                "candidate package validator changed the durable canonical record"
            )
    except (ContinuationCasConflict, ContinuationCanonicalJsonError):
        return "unknown", None, None
    return "present", validated, content


def _entry_sort_key(entry: Mapping[str, Any]) -> tuple[str, str, str]:
    return (
        str(entry["record_locator"]),
        str(entry["entry_type"]),
        str(entry["operation_id"]),
    )


def _finalize_entries(entries: list[Mapping[str, Any]]) -> tuple[dict[str, Any], ...]:
    normalized = [validate_receipt_index_entry(entry) for entry in entries]
    normalized.sort(key=_entry_sort_key)
    locators = [entry["record_locator"] for entry in normalized]
    if len(locators) != len(set(locators)):
        raise ContinuationCanonicalJsonError(
            "candidate package assembly contains duplicate record locators"
        )
    typed_operations = [
        (entry["entry_type"], entry["operation_id"]) for entry in normalized
    ]
    if len(typed_operations) != len(set(typed_operations)):
        raise ContinuationCanonicalJsonError(
            "candidate package assembly repeats an entry type for one operation"
        )
    return tuple(normalized)


def _assemble_candidate_packages_under_state_lock(
    runtime_root: Path,
    *,
    clean_authority_snapshot: CleanLookupAuthoritySnapshot,
    enumeration: ActiveCandidateMarkerEnumeration,
    expected_task_instance_id: str,
    resolve_runtime_locator: ResolveRuntimeLocator,
    observe_package: Callable[
        [Path, Callable[[Mapping[str, Any]], dict[str, Any]]], Any
    ],
    build_candidate_entry: BuildCandidateEntry,
    retain_exact_bytes: bool,
) -> tuple[
    ActiveCandidatePackageAssembly,
    tuple[CandidatePackageRecordEvidence, ...],
]:
    expected_task_instance_id = _require_safe_identity(
        expected_task_instance_id,
        label="expected candidate package task_instance_id",
    )
    validated_markers = _validate_enumeration(
        enumeration,
        clean_authority_snapshot=clean_authority_snapshot,
        expected_task_instance_id=expected_task_instance_id,
    )
    runtime_root = Path(runtime_root)

    completeness = "complete"
    entries: list[Mapping[str, Any]] = []
    issues: list[CandidatePackageAssemblyIssue] = []
    evidence_by_operation: dict[str, CandidatePackageRecordEvidence] = {}

    def add_issue(operation_id: str, target: str, reason_code: str) -> None:
        nonlocal completeness
        if target not in CANDIDATE_PACKAGE_ISSUE_COMPLETENESS:
            raise AssertionError("candidate package issue escaped frozen domain")
        if _COMPLETENESS_RANK[target] > _COMPLETENESS_RANK[completeness]:
            completeness = target
        issues.append(
            CandidatePackageAssemblyIssue(
                operation_id=operation_id,
                completeness=target,
                reason_code=reason_code,
            )
        )

    for operation_id, marker in validated_markers:
        locator = _package_locator(operation_id)
        try:
            package_path = resolve_runtime_locator(runtime_root, locator)
            package_observation = observe_package(
                package_path,
                validate_transaction_package,
            )
        except _DURABLE_PACKAGE_OBSERVATION_ERRORS:
            add_issue(operation_id, "unknown", "candidate_package_unknown")
            continue

        if retain_exact_bytes:
            package_state, package, package_bytes = (
                _normalize_exact_package_observation(package_observation)
            )
        else:
            package_state, package = _normalize_package_observation(
                package_observation
            )
            package_bytes = None
        if package_state == "verified_absent":
            add_issue(operation_id, "partial", "candidate_package_missing")
            continue
        if package_state == "unknown":
            add_issue(operation_id, "unknown", "candidate_package_unknown")
            continue

        assert package is not None
        try:
            checked_package = validate_transaction_package(package)
            if retain_exact_bytes:
                assert package_bytes is not None
                if canonical_json_bytes(checked_package) != package_bytes:
                    raise ContinuationCanonicalJsonError(
                        "candidate package evidence does not match exact canonical bytes"
                    )
            entry = validate_receipt_index_entry(
                build_candidate_entry(
                    marker,
                    checked_package,
                    expected_task_instance_id=expected_task_instance_id,
                )
            )
        except ContinuationCanonicalJsonError:
            add_issue(operation_id, "unknown", "candidate_package_invalid")
            continue
        if (
            entry["entry_type"] != "candidate_package"
            or entry["operation_id"] != operation_id
            or entry["record_locator"] != locator
        ):
            add_issue(operation_id, "unknown", "candidate_package_invalid")
            continue
        entries.append(entry)
        if retain_exact_bytes:
            assert package_bytes is not None
            evidence_by_operation[operation_id] = CandidatePackageRecordEvidence(
                operation_id=operation_id,
                package_record=dict(checked_package),
                package_record_bytes=package_bytes,
                index_entry=dict(entry),
            )

    if completeness not in CANDIDATE_PACKAGE_ASSEMBLY_COMPLETENESS:
        raise AssertionError("candidate package completeness escaped frozen domain")
    finalized_issues = tuple(
        sorted(
            issues,
            key=lambda issue: (
                issue.operation_id,
                issue.completeness,
                issue.reason_code,
            ),
        )
    )
    issue_operations = [issue.operation_id for issue in finalized_issues]
    if len(issue_operations) != len(set(issue_operations)):
        raise ContinuationCanonicalJsonError(
            "candidate package assembly contains duplicate operation issues"
        )
    finalized_entries = _finalize_entries(entries)
    package_assembly = ActiveCandidatePackageAssembly(
        clean_authority_snapshot=clean_authority_snapshot,
        candidate_count=enumeration.candidate_count,
        completeness=completeness,
        entries=finalized_entries,
        issues=finalized_issues,
    )
    if retain_exact_bytes:
        package_evidence = tuple(
            evidence_by_operation[str(entry["operation_id"])]
            for entry in finalized_entries
        )
        if len(package_evidence) != len(finalized_entries):
            raise ContinuationCanonicalJsonError(
                "candidate package evidence does not exactly cover complete entries"
            )
    else:
        package_evidence = ()
    return package_assembly, package_evidence


def assemble_active_candidate_packages_under_state_lock(
    runtime_root: Path,
    *,
    clean_authority_snapshot: CleanLookupAuthoritySnapshot,
    enumeration: ActiveCandidateMarkerEnumeration,
    expected_task_instance_id: str,
    resolve_runtime_locator: ResolveRuntimeLocator | None = None,
    observe_optional_canonical_record: ObserveOptionalRecord | None = None,
    build_candidate_entry: BuildCandidateEntry | None = None,
) -> ActiveCandidatePackageAssembly:
    """Read typed packages for one already-bounded candidate enumeration."""

    package_assembly, _ = _assemble_candidate_packages_under_state_lock(
        runtime_root,
        clean_authority_snapshot=clean_authority_snapshot,
        enumeration=enumeration,
        expected_task_instance_id=expected_task_instance_id,
        resolve_runtime_locator=(
            resolve_runtime_locator or _resolve_runtime_locator
        ),
        observe_package=(
            observe_optional_canonical_record
            or _observe_optional_canonical_record
        ),
        build_candidate_entry=(
            build_candidate_entry or build_candidate_package_index_entry
        ),
        retain_exact_bytes=False,
    )
    return package_assembly


def assemble_active_candidate_package_evidence_under_state_lock(
    runtime_root: Path,
    *,
    clean_authority_snapshot: CleanLookupAuthoritySnapshot,
    enumeration: ActiveCandidateMarkerEnumeration,
    expected_task_instance_id: str,
    resolve_runtime_locator: ResolveRuntimeLocator | None = None,
    observe_optional_canonical_record_with_bytes: (
        ObserveOptionalCanonicalRecordWithBytes | None
    ) = None,
    build_candidate_entry: BuildCandidateEntry | None = None,
) -> ActiveCandidatePackageEvidenceAssembly:
    """Read each bounded package once and retain its exact canonical bytes."""

    package_assembly, package_evidence = (
        _assemble_candidate_packages_under_state_lock(
            runtime_root,
            clean_authority_snapshot=clean_authority_snapshot,
            enumeration=enumeration,
            expected_task_instance_id=expected_task_instance_id,
            resolve_runtime_locator=(
                resolve_runtime_locator or _resolve_runtime_locator
            ),
            observe_package=(
                observe_optional_canonical_record_with_bytes
                or _observe_optional_candidate_package_with_bytes
            ),
            build_candidate_entry=(
                build_candidate_entry or build_candidate_package_index_entry
            ),
            retain_exact_bytes=True,
        )
    )
    return ActiveCandidatePackageEvidenceAssembly(
        package_assembly=package_assembly,
        package_evidence=package_evidence,
    )


__all__ = [
    "CANDIDATE_PACKAGE_ASSEMBLY_COMPLETENESS",
    "CANDIDATE_PACKAGE_ISSUE_COMPLETENESS",
    "ActiveCandidatePackageAssembly",
    "ActiveCandidatePackageEvidenceAssembly",
    "CandidatePackageRecordEvidence",
    "CandidatePackageAssemblyIssue",
    "assemble_active_candidate_package_evidence_under_state_lock",
    "assemble_active_candidate_packages_under_state_lock",
]
