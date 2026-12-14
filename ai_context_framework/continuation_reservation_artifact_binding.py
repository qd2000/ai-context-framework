"""Pure bounded reservation/candidate/guard/receipt artifact-state binding.

The caller supplies already captured reservation inventory/accounting,
candidate marker/package, and bounded guard/terminal-receipt evidence.  This
module strictly revalidates those frozen values, binds complete immutable
packages to exactly one reservation, and classifies each bounded operation as
``complete``, ``partial``, ``unknown``, or ``third``.

It performs no I/O, locking, directory enumeration, publication, cleanup,
capacity admission, authenticity verification, or compatibility-facade import.
Even a ``complete`` result is deliberately not global namespace completeness,
GC eligibility, fresh capacity authority, or write authority.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from ai_context_framework.continuation_operation import (
    validate_terminal_receipt,
    validate_terminal_receipt_package_binding,
)
from ai_context_framework.continuation_receipt_index import (
    validate_receipt_index_entry,
    virtual_operation_key,
)
from ai_context_framework.continuation_receipt_index_candidate_assembly import (
    CANDIDATE_PACKAGE_ASSEMBLY_COMPLETENESS,
    CANDIDATE_PACKAGE_ISSUE_COMPLETENESS,
    ActiveCandidatePackageAssembly,
    CandidatePackageRecordEvidence,
    CandidatePackageAssemblyIssue,
)
from ai_context_framework.continuation_receipt_index_candidate_enumeration import (
    ActiveCandidateMarkerEnumeration,
    _validate_clean_authority_snapshot,
)
from ai_context_framework.continuation_receipt_index_projection import (
    build_candidate_package_index_entry,
    build_terminal_receipt_index_entry,
    build_transaction_guard_index_entry,
)
from ai_context_framework.continuation_reservation_cross_namespace import (
    BoundedCrossNamespaceOperationSeedUnion,
    build_bounded_cross_namespace_operation_seed_union,
)
from ai_context_framework.continuation_reservation_cross_namespace_observation import (
    CROSS_NAMESPACE_ARTIFACT_OBSERVATION_STATES,
    CROSS_NAMESPACE_BOUNDED_OBSERVATION_STATES,
    CrossNamespaceGuardReceiptObservation,
    CrossNamespaceLiveGuardObservation,
    CrossNamespaceTerminalReceiptObservation,
)
from ai_context_framework.continuation_reservation_enumeration import (
    ReservationNamespaceAccountingSnapshot,
    ReservationNamespaceInventory,
    _validate_reservation_namespace_inventory,
)
from ai_context_framework.continuation_resolution_authority import (
    validate_resolution_authority_intent_binding,
)
from ai_context_framework.continuation_resolution_intent import (
    validate_resolution_intent,
)
from ai_context_framework.continuation_resolution_package import (
    validate_resolution_package_bindings,
)
from ai_context_framework.continuation_resolution_plan import (
    validate_resolution_plan_bindings,
)
from ai_context_framework.continuation_resolution_reauthorization import (
    ResolutionReauthorizationAuditEntry,
    ResolutionTerminalReceiptReauthorizationAuditSnapshot,
)
from ai_context_framework.continuation_transaction_contracts import (
    ContinuationCanonicalJsonError,
    _require_digest,
    _require_non_negative_integer,
    _require_safe_identity,
    canonical_json_bytes,
    validate_transaction_package,
)
from ai_context_framework.continuation_transaction_guard import (
    validate_candidate_marker,
    validate_transaction_guard,
)


RESERVATION_ARTIFACT_CLASSIFICATIONS = frozenset(
    {"complete", "partial", "unknown", "third"}
)
RESERVATION_ARTIFACT_PACKAGE_STATES = frozenset(
    {"not_applicable", "present", "partial", "unknown"}
)
RESERVATION_ARTIFACT_RESOLUTION_CHAIN_STATES = frozenset(
    {"not_applicable", "present", "partial"}
)
RESERVATION_ARTIFACT_REAUTHORIZATION_AUDIT_STATES = frozenset(
    {"not_applicable", "present", "partial", "unknown"}
)

_CLASSIFICATION_RANK = {
    "complete": 0,
    "partial": 1,
    "unknown": 2,
    "third": 3,
}
_PACKAGE_ISSUE_REASONS = frozenset(
    {
        "candidate_package_missing",
        "candidate_package_unknown",
        "candidate_package_invalid",
    }
)


@dataclass(frozen=True, slots=True)
class ResolutionChainRecordEvidence:
    """Caller-supplied exact records for one immutable resolution chain.

    The records intentionally carry no physical locator or durability claim.
    Exact canonical bytes are supplied separately so metadata excluded from
    the record digests, such as ``published_at``, cannot drift unnoticed.
    """

    operation_id: str
    intent_record: dict[str, Any]
    intent_record_bytes: bytes
    authority_record: dict[str, Any]
    authority_record_bytes: bytes
    plan_record: dict[str, Any]
    plan_record_bytes: bytes
    package_record: dict[str, Any]
    package_record_bytes: bytes


@dataclass(frozen=True, slots=True)
class ValidatedResolutionChainEvidence:
    """Pure normalized resolution-chain evidence bound to an original package."""

    operation_id: str
    resolution_id: str
    intent_record: dict[str, Any]
    intent_record_bytes: bytes
    authority_record: dict[str, Any]
    authority_record_bytes: bytes
    plan_record: dict[str, Any]
    plan_record_bytes: bytes
    package_record: dict[str, Any]
    package_record_bytes: bytes


@dataclass(frozen=True, slots=True)
class ResolutionReauthorizationAuditObservation:
    """One optional per-operation terminal reauthorization audit observation."""

    operation_id: str
    state: str
    snapshot: ResolutionTerminalReceiptReauthorizationAuditSnapshot | None
    reason_codes: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class BoundedReservationOperationArtifactState:
    """One canonical bounded operation and its structural artifact state."""

    operation_id: str
    reservation_ids: tuple[str, ...]
    reservation_states: tuple[str, ...]
    candidate_marker_present: bool
    candidate_package_state: str
    candidate_package_digest: str | None
    live_guard_state: str
    live_guard_digest: str | None
    terminal_receipt_state: str
    terminal_receipt_digest: str | None
    resolution_chain_state: str
    resolution_id: str | None
    resolution_intent_digest: str | None
    resolution_authority_digest: str | None
    resolution_plan_digest: str | None
    resolution_package_digest: str | None
    resolution_reauthorization_audit_state: str
    resolution_reauthorization_digests: tuple[str, ...] | None
    effective_resolution_authority_digest: str | None
    classification: str
    reason_codes: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class BoundedReservationArtifactStateAssembly:
    """Pure bounded artifact-state assembly with every authority flag closed."""

    task_instance_id: str
    operation_count: int
    operation_ids: tuple[str, ...]
    operations: tuple[BoundedReservationOperationArtifactState, ...]
    accounting_only_reservation_ids: tuple[str, ...]
    classification: str
    reason_codes: tuple[str, ...]
    namespace_completeness_proven: bool = field(default=False, init=False)
    gc_eligibility_proven: bool = field(default=False, init=False)
    fresh_capacity_admission_granted: bool = field(default=False, init=False)
    business_write_count: int = field(default=0, init=False)
    write_authority_granted: bool = field(default=False, init=False)


def _combine_classification(current: str, candidate: str) -> str:
    if current not in _CLASSIFICATION_RANK or candidate not in _CLASSIFICATION_RANK:
        raise AssertionError("artifact classification escaped the frozen domain")
    if _CLASSIFICATION_RANK[candidate] > _CLASSIFICATION_RANK[current]:
        return candidate
    return current


def _canonical_reasons(reasons: list[str]) -> tuple[str, ...]:
    return tuple(sorted(set(reasons)))


def _validate_zero_authority_fields(value: Any, *, label: str) -> None:
    if (
        value.namespace_completeness_proven is not False
        or value.fresh_capacity_admission_granted is not False
        or type(value.business_write_count) is not int
        or value.business_write_count != 0
        or value.write_authority_granted is not False
    ):
        raise ContinuationCanonicalJsonError(
            f"{label} cannot carry completeness, business-write, or write authority"
        )


def _candidate_markers_by_operation(
    candidate_enumeration: ActiveCandidateMarkerEnumeration,
    *,
    expected_task_instance_id: str,
) -> dict[str, dict[str, Any]]:
    if not isinstance(candidate_enumeration, ActiveCandidateMarkerEnumeration):
        raise ContinuationCanonicalJsonError(
            "artifact binding requires ActiveCandidateMarkerEnumeration"
        )
    if not isinstance(candidate_enumeration.operation_ids, tuple) or not isinstance(
        candidate_enumeration.markers, tuple
    ):
        raise ContinuationCanonicalJsonError(
            "candidate marker enumeration collections must be tuples"
        )
    if len(candidate_enumeration.operation_ids) != len(candidate_enumeration.markers):
        raise ContinuationCanonicalJsonError(
            "candidate marker enumeration operation and marker counts conflict"
        )
    markers: dict[str, dict[str, Any]] = {}
    for operation_id_value, raw_marker in zip(
        candidate_enumeration.operation_ids,
        candidate_enumeration.markers,
        strict=True,
    ):
        operation_id = virtual_operation_key(operation_id_value).removeprefix(
            "operations/"
        )
        marker = validate_candidate_marker(raw_marker)
        if marker["task_instance_id"] != expected_task_instance_id:
            raise ContinuationCanonicalJsonError(
                "candidate marker task identity conflicts during artifact binding"
            )
        if marker["operation_id"] != operation_id:
            raise ContinuationCanonicalJsonError(
                "candidate marker operation identity conflicts during artifact binding"
            )
        if operation_id in markers:
            raise ContinuationCanonicalJsonError(
                "candidate marker enumeration repeats an operation"
            )
        markers[operation_id] = marker
    return markers


def _validate_candidate_package_assembly(
    assembly: Any,
    *,
    operation_seed_union: BoundedCrossNamespaceOperationSeedUnion,
) -> tuple[
    ActiveCandidatePackageAssembly,
    dict[str, dict[str, Any]],
    dict[str, CandidatePackageAssemblyIssue],
]:
    if not isinstance(assembly, ActiveCandidatePackageAssembly):
        raise ContinuationCanonicalJsonError(
            "artifact binding requires ActiveCandidatePackageAssembly"
        )
    clean_snapshot = _validate_clean_authority_snapshot(
        assembly.clean_authority_snapshot,
        expected_task_instance_id=operation_seed_union.task_instance_id,
    )
    if clean_snapshot != operation_seed_union.clean_authority_snapshot:
        raise ContinuationCanonicalJsonError(
            "candidate package assembly authority snapshot conflicts with operation union"
        )
    candidate_count = _require_non_negative_integer(
        assembly.candidate_count,
        label="candidate package assembly candidate_count",
    )
    if candidate_count != operation_seed_union.candidate_count:
        raise ContinuationCanonicalJsonError(
            "candidate package assembly count conflicts with operation union"
        )
    if assembly.completeness not in CANDIDATE_PACKAGE_ASSEMBLY_COMPLETENESS:
        raise ContinuationCanonicalJsonError(
            "candidate package assembly completeness is invalid"
        )
    if not isinstance(assembly.entries, tuple) or not isinstance(assembly.issues, tuple):
        raise ContinuationCanonicalJsonError(
            "candidate package assembly entries and issues must be tuples"
        )

    candidate_operations = set(operation_seed_union.candidate_operation_ids)
    entries_by_operation: dict[str, dict[str, Any]] = {}
    entry_order: list[str] = []
    for raw_entry in assembly.entries:
        entry = validate_receipt_index_entry(raw_entry)
        operation_id = str(entry["operation_id"])
        expected_locator = f"transactions/{operation_id}/package.json"
        if (
            entry["entry_type"] != "candidate_package"
            or entry["record_locator"] != expected_locator
            or operation_id not in candidate_operations
        ):
            raise ContinuationCanonicalJsonError(
                "candidate package assembly entry is not an exact candidate package"
            )
        if operation_id in entries_by_operation:
            raise ContinuationCanonicalJsonError(
                "candidate package assembly repeats an operation entry"
            )
        entries_by_operation[operation_id] = entry
        entry_order.append(operation_id)
    if entry_order != sorted(entry_order):
        raise ContinuationCanonicalJsonError(
            "candidate package assembly entries are not canonically ordered"
        )

    issues_by_operation: dict[str, CandidatePackageAssemblyIssue] = {}
    expected_issue_order: list[tuple[str, str, str]] = []
    for issue in assembly.issues:
        if not isinstance(issue, CandidatePackageAssemblyIssue):
            raise ContinuationCanonicalJsonError(
                "candidate package assembly issue type is invalid"
            )
        operation_id = virtual_operation_key(issue.operation_id).removeprefix(
            "operations/"
        )
        if (
            issue.completeness not in CANDIDATE_PACKAGE_ISSUE_COMPLETENESS
            or issue.reason_code not in _PACKAGE_ISSUE_REASONS
            or operation_id not in candidate_operations
        ):
            raise ContinuationCanonicalJsonError(
                "candidate package assembly issue is invalid"
            )
        if operation_id in issues_by_operation or operation_id in entries_by_operation:
            raise ContinuationCanonicalJsonError(
                "candidate package assembly repeats or overlaps an operation"
            )
        issues_by_operation[operation_id] = issue
        expected_issue_order.append(
            (operation_id, issue.completeness, issue.reason_code)
        )
    if expected_issue_order != sorted(expected_issue_order):
        raise ContinuationCanonicalJsonError(
            "candidate package assembly issues are not canonically ordered"
        )
    if set(entries_by_operation) | set(issues_by_operation) != candidate_operations:
        raise ContinuationCanonicalJsonError(
            "candidate package assembly does not cover every retained candidate"
        )

    recomputed_completeness = "complete"
    for issue in issues_by_operation.values():
        recomputed_completeness = _combine_classification(
            recomputed_completeness,
            issue.completeness,
        )
    if assembly.completeness != recomputed_completeness:
        raise ContinuationCanonicalJsonError(
            "candidate package assembly completeness conflicts with its issues"
        )
    normalized = ActiveCandidatePackageAssembly(
        clean_authority_snapshot=clean_snapshot,
        candidate_count=candidate_count,
        completeness=recomputed_completeness,
        entries=tuple(entries_by_operation[operation_id] for operation_id in entry_order),
        issues=tuple(issues_by_operation[operation_id] for operation_id in sorted(issues_by_operation)),
    )
    return normalized, entries_by_operation, issues_by_operation


def _validate_package_evidence(
    package_evidence: Any,
    *,
    entries_by_operation: Mapping[str, Mapping[str, Any]],
    markers_by_operation: Mapping[str, Mapping[str, Any]],
    expected_task_instance_id: str,
) -> dict[str, dict[str, Any]]:
    if not isinstance(package_evidence, tuple):
        raise ContinuationCanonicalJsonError(
            "candidate package record evidence must be a tuple"
        )
    packages: dict[str, dict[str, Any]] = {}
    previous_operation_id: str | None = None
    for evidence in package_evidence:
        if not isinstance(evidence, CandidatePackageRecordEvidence):
            raise ContinuationCanonicalJsonError(
                "candidate package record evidence type is invalid"
            )
        operation_id = virtual_operation_key(evidence.operation_id).removeprefix(
            "operations/"
        )
        if previous_operation_id is not None and operation_id <= previous_operation_id:
            raise ContinuationCanonicalJsonError(
                "candidate package record evidence is duplicate or unsorted"
            )
        previous_operation_id = operation_id
        if not isinstance(evidence.package_record, Mapping) or not isinstance(
            evidence.package_record_bytes, bytes
        ):
            raise ContinuationCanonicalJsonError(
                "candidate package record evidence record or bytes type is invalid"
            )
        package = validate_transaction_package(evidence.package_record)
        if package["operation_id"] != operation_id:
            raise ContinuationCanonicalJsonError(
                "candidate package evidence operation identity conflicts"
            )
        if canonical_json_bytes(package) != evidence.package_record_bytes:
            raise ContinuationCanonicalJsonError(
                "candidate package evidence does not match exact canonical bytes"
            )
        marker = markers_by_operation.get(operation_id)
        expected_entry = entries_by_operation.get(operation_id)
        if marker is None or expected_entry is None:
            raise ContinuationCanonicalJsonError(
                "candidate package evidence does not back a complete candidate entry"
            )
        canonical_entry = build_candidate_package_index_entry(
            marker,
            package,
            expected_task_instance_id=expected_task_instance_id,
        )
        supplied_entry = validate_receipt_index_entry(evidence.index_entry)
        if supplied_entry != canonical_entry or dict(expected_entry) != canonical_entry:
            raise ContinuationCanonicalJsonError(
                "candidate package evidence entry conflicts with canonical projection"
            )
        packages[operation_id] = package

    if set(packages) != set(entries_by_operation):
        raise ContinuationCanonicalJsonError(
            "candidate package evidence does not exactly cover complete assembly entries"
        )
    return packages


def _require_exact_resolution_record_bytes(
    record: Mapping[str, Any],
    record_bytes: Any,
    *,
    label: str,
) -> bytes:
    if not isinstance(record_bytes, bytes):
        raise ContinuationCanonicalJsonError(
            f"{label} exact canonical bytes must be bytes"
        )
    if canonical_json_bytes(record) != record_bytes:
        raise ContinuationCanonicalJsonError(
            f"{label} does not match exact canonical bytes"
        )
    return record_bytes


def _validate_one_resolution_chain_evidence(
    evidence: ResolutionChainRecordEvidence,
    *,
    original_package: Mapping[str, Any],
) -> ValidatedResolutionChainEvidence:
    operation_id = virtual_operation_key(evidence.operation_id).removeprefix(
        "operations/"
    )
    if operation_id != original_package["operation_id"]:
        raise ContinuationCanonicalJsonError(
            "resolution chain evidence operation conflicts with original package"
        )
    for label, raw_record in (
        ("resolution intent", evidence.intent_record),
        ("resolution authority", evidence.authority_record),
        ("resolution plan", evidence.plan_record),
        ("resolution package", evidence.package_record),
    ):
        if not isinstance(raw_record, Mapping):
            raise ContinuationCanonicalJsonError(f"{label} evidence must be an object")

    intent = validate_resolution_intent(evidence.intent_record)
    _require_exact_resolution_record_bytes(
        intent,
        evidence.intent_record_bytes,
        label="resolution intent evidence",
    )
    authority = validate_resolution_authority_intent_binding(
        evidence.authority_record,
        intent,
    )
    _require_exact_resolution_record_bytes(
        authority,
        evidence.authority_record_bytes,
        label="resolution authority evidence",
    )
    plan = validate_resolution_plan_bindings(
        evidence.plan_record,
        intent,
        authority,
    )
    _require_exact_resolution_record_bytes(
        plan,
        evidence.plan_record_bytes,
        label="resolution plan evidence",
    )
    resolution_package = validate_resolution_package_bindings(
        evidence.package_record,
        intent,
        authority,
        plan,
        task_instance_id=str(original_package["task_instance_id"]),
        operation_id=str(original_package["operation_id"]),
        lease_id=str(original_package["lease_id"]),
        generation=int(original_package["generation"]),
        transaction_epoch=str(original_package["transaction_epoch"]),
        prepared_workspace_fingerprint=str(
            original_package["prepared_workspace_fingerprint"]
        ),
        effect_snapshot_digest=str(original_package["effect_snapshot_digest"]),
        reservation_id=str(original_package["reservation_id"]),
    )
    _require_exact_resolution_record_bytes(
        resolution_package,
        evidence.package_record_bytes,
        label="resolution package evidence",
    )

    expected_original_bindings = {
        "operation_id": original_package["operation_id"],
        "original_plan_digest": original_package["original_plan_digest"],
    }
    for field, expected in expected_original_bindings.items():
        if intent[field] != expected:
            raise ContinuationCanonicalJsonError(
                f"resolution intent does not match original package field: {field}"
            )
    authority_bindings = {
        "original_request_digest": original_package["request_digest"],
        "original_plan_digest": original_package["original_plan_digest"],
        "active_plan_digest": original_package["original_plan_digest"],
    }
    for field, expected in authority_bindings.items():
        if authority[field] != expected:
            raise ContinuationCanonicalJsonError(
                f"resolution authority does not match original package field: {field}"
            )

    return ValidatedResolutionChainEvidence(
        operation_id=operation_id,
        resolution_id=str(intent["resolution_id"]),
        intent_record=intent,
        intent_record_bytes=evidence.intent_record_bytes,
        authority_record=authority,
        authority_record_bytes=evidence.authority_record_bytes,
        plan_record=plan,
        plan_record_bytes=evidence.plan_record_bytes,
        package_record=resolution_package,
        package_record_bytes=evidence.package_record_bytes,
    )


def _validate_resolution_chain_evidence(
    resolution_chain_evidence: Any,
    *,
    packages_by_operation: Mapping[str, Mapping[str, Any]],
) -> dict[str, ValidatedResolutionChainEvidence]:
    if not isinstance(resolution_chain_evidence, tuple):
        raise ContinuationCanonicalJsonError(
            "resolution chain record evidence must be a tuple"
        )
    validated: dict[str, ValidatedResolutionChainEvidence] = {}
    previous_operation_id: str | None = None
    for evidence in resolution_chain_evidence:
        if not isinstance(evidence, ResolutionChainRecordEvidence):
            raise ContinuationCanonicalJsonError(
                "resolution chain record evidence type is invalid"
            )
        operation_id = virtual_operation_key(evidence.operation_id).removeprefix(
            "operations/"
        )
        if previous_operation_id is not None and operation_id <= previous_operation_id:
            raise ContinuationCanonicalJsonError(
                "resolution chain record evidence is duplicate or unsorted"
            )
        previous_operation_id = operation_id
        original_package = packages_by_operation.get(operation_id)
        if original_package is None:
            raise ContinuationCanonicalJsonError(
                "resolution chain evidence lacks an exact original package"
            )
        validated[operation_id] = _validate_one_resolution_chain_evidence(
            evidence,
            original_package=original_package,
        )
    return validated


def _validate_live_guard_observation(
    value: Any,
    *,
    operation_seed_union: BoundedCrossNamespaceOperationSeedUnion,
    markers_by_operation: Mapping[str, Mapping[str, Any]],
) -> CrossNamespaceLiveGuardObservation:
    if not isinstance(value, CrossNamespaceLiveGuardObservation):
        raise ContinuationCanonicalJsonError(
            "artifact binding requires CrossNamespaceLiveGuardObservation"
        )
    if value.state not in CROSS_NAMESPACE_ARTIFACT_OBSERVATION_STATES:
        raise ContinuationCanonicalJsonError("live guard observation state is invalid")
    if not isinstance(value.reason_codes, tuple):
        raise ContinuationCanonicalJsonError(
            "live guard observation reason_codes must be a tuple"
        )
    if value.state == "verified_absent":
        expected = CrossNamespaceLiveGuardObservation(
            state="verified_absent",
            operation_id=None,
            record=None,
            index_entry=None,
            reason_codes=(),
        )
        if value != expected:
            raise ContinuationCanonicalJsonError(
                "verified-absent live guard observation shape is invalid"
            )
        return expected
    if value.state == "unknown":
        expected = CrossNamespaceLiveGuardObservation(
            state="unknown",
            operation_id=None,
            record=None,
            index_entry=None,
            reason_codes=("transaction_guard_unknown",),
        )
        if value != expected:
            raise ContinuationCanonicalJsonError(
                "unknown live guard observation shape is invalid"
            )
        return expected
    if not isinstance(value.record, Mapping) or value.operation_id is None:
        raise ContinuationCanonicalJsonError(
            "present/third live guard observation requires a record and operation"
        )
    guard = validate_transaction_guard(value.record)
    operation_id = _require_safe_identity(
        value.operation_id,
        label="live guard observation operation_id",
    )
    if guard["operation_id"] != operation_id:
        raise ContinuationCanonicalJsonError(
            "live guard observation operation conflicts with record"
        )

    try:
        canonical_entry = build_transaction_guard_index_entry(
            guard,
            expected_task_instance_id=operation_seed_union.task_instance_id,
        )
    except ContinuationCanonicalJsonError:
        expected_state = "third"
        expected_entry = None
        expected_reasons = ("transaction_guard_identity_third",)
    else:
        if operation_id not in operation_seed_union.operation_ids:
            expected_state = "third"
            expected_entry = canonical_entry
            expected_reasons = ("transaction_guard_operation_unseeded",)
        elif operation_id not in operation_seed_union.candidate_operation_ids:
            expected_state = "third"
            expected_entry = canonical_entry
            expected_reasons = ("transaction_guard_candidate_missing",)
        elif guard["transaction_epoch"] != markers_by_operation[operation_id][
            "transaction_epoch"
        ]:
            expected_state = "third"
            expected_entry = canonical_entry
            expected_reasons = ("transaction_guard_epoch_mismatch",)
        else:
            expected_state = "present"
            expected_entry = canonical_entry
            expected_reasons = ()
    supplied_entry = (
        None
        if value.index_entry is None
        else validate_receipt_index_entry(value.index_entry)
    )
    if (
        value.state != expected_state
        or supplied_entry != expected_entry
        or value.reason_codes != expected_reasons
    ):
        raise ContinuationCanonicalJsonError(
            "live guard observation conflicts with canonical evidence"
        )
    return CrossNamespaceLiveGuardObservation(
        state=expected_state,
        operation_id=operation_id,
        record=guard,
        index_entry=expected_entry,
        reason_codes=expected_reasons,
    )


def _validate_terminal_receipt_observation(
    value: Any,
    *,
    expected_operation_id: str,
    operation_seed_union: BoundedCrossNamespaceOperationSeedUnion,
) -> CrossNamespaceTerminalReceiptObservation:
    if not isinstance(value, CrossNamespaceTerminalReceiptObservation):
        raise ContinuationCanonicalJsonError(
            "artifact binding requires CrossNamespaceTerminalReceiptObservation"
        )
    operation_id = virtual_operation_key(value.operation_id).removeprefix(
        "operations/"
    )
    if operation_id != expected_operation_id:
        raise ContinuationCanonicalJsonError(
            "terminal receipt observation order conflicts with operation union"
        )
    expected_locator = f"receipts/{operation_id}.json"
    if value.locator != expected_locator:
        raise ContinuationCanonicalJsonError(
            "terminal receipt observation locator conflicts with operation"
        )
    if value.state not in CROSS_NAMESPACE_ARTIFACT_OBSERVATION_STATES:
        raise ContinuationCanonicalJsonError(
            "terminal receipt observation state is invalid"
        )
    if not isinstance(value.reason_codes, tuple):
        raise ContinuationCanonicalJsonError(
            "terminal receipt observation reason_codes must be a tuple"
        )
    if value.state == "verified_absent":
        expected = CrossNamespaceTerminalReceiptObservation(
            operation_id=operation_id,
            locator=expected_locator,
            state="verified_absent",
            record=None,
            index_entry=None,
            reason_codes=(),
        )
        if value != expected:
            raise ContinuationCanonicalJsonError(
                "verified-absent terminal receipt observation shape is invalid"
            )
        return expected
    if value.state == "unknown":
        expected = CrossNamespaceTerminalReceiptObservation(
            operation_id=operation_id,
            locator=expected_locator,
            state="unknown",
            record=None,
            index_entry=None,
            reason_codes=("terminal_receipt_unknown",),
        )
        if value != expected:
            raise ContinuationCanonicalJsonError(
                "unknown terminal receipt observation shape is invalid"
            )
        return expected
    if not isinstance(value.record, Mapping):
        raise ContinuationCanonicalJsonError(
            "present/third terminal receipt observation requires a record"
        )
    receipt = validate_terminal_receipt(value.record)
    try:
        canonical_entry = build_terminal_receipt_index_entry(
            receipt,
            expected_task_instance_id=operation_seed_union.task_instance_id,
        )
    except ContinuationCanonicalJsonError:
        expected_state = "third"
        expected_entry = None
        expected_reasons = ("terminal_receipt_identity_third",)
        normalized_record = receipt
    else:
        normalized_record = receipt
        if canonical_entry["operation_id"] != operation_id:
            expected_state = "third"
            expected_entry = canonical_entry
            expected_reasons = ("terminal_receipt_operation_mismatch",)
        elif operation_id not in operation_seed_union.candidate_operation_ids:
            expected_state = "third"
            expected_entry = canonical_entry
            expected_reasons = ("terminal_receipt_candidate_missing",)
        else:
            expected_state = "present"
            expected_entry = canonical_entry
            expected_reasons = ()
    supplied_entry = (
        None
        if value.index_entry is None
        else validate_receipt_index_entry(value.index_entry)
    )
    if (
        value.state != expected_state
        or supplied_entry != expected_entry
        or value.reason_codes != expected_reasons
    ):
        raise ContinuationCanonicalJsonError(
            "terminal receipt observation conflicts with canonical evidence"
        )
    return CrossNamespaceTerminalReceiptObservation(
        operation_id=operation_id,
        locator=expected_locator,
        state=expected_state,
        record=normalized_record,
        index_entry=expected_entry,
        reason_codes=expected_reasons,
    )


def _validate_guard_receipt_observation(
    observation: Any,
    *,
    operation_seed_union: BoundedCrossNamespaceOperationSeedUnion,
    markers_by_operation: Mapping[str, Mapping[str, Any]],
) -> CrossNamespaceGuardReceiptObservation:
    if not isinstance(observation, CrossNamespaceGuardReceiptObservation):
        raise ContinuationCanonicalJsonError(
            "artifact binding requires CrossNamespaceGuardReceiptObservation"
        )
    _validate_zero_authority_fields(
        observation,
        label="cross-namespace guard/receipt observation",
    )
    if observation.operation_seed_union != operation_seed_union:
        raise ContinuationCanonicalJsonError(
            "cross-namespace observation union conflicts with rebuilt canonical union"
        )
    receipt_count = _require_non_negative_integer(
        observation.receipt_observation_count,
        label="cross-namespace receipt_observation_count",
    )
    if not isinstance(observation.receipts, tuple):
        raise ContinuationCanonicalJsonError(
            "cross-namespace receipt observations must be a tuple"
        )
    if (
        receipt_count != len(observation.receipts)
        or receipt_count != operation_seed_union.operation_count
    ):
        raise ContinuationCanonicalJsonError(
            "cross-namespace receipt observation count conflicts with operation union"
        )
    live_guard = _validate_live_guard_observation(
        observation.live_guard,
        operation_seed_union=operation_seed_union,
        markers_by_operation=markers_by_operation,
    )
    receipts = tuple(
        _validate_terminal_receipt_observation(
            raw_receipt,
            expected_operation_id=operation_id,
            operation_seed_union=operation_seed_union,
        )
        for operation_id, raw_receipt in zip(
            operation_seed_union.operation_ids,
            observation.receipts,
            strict=True,
        )
    )
    states = [live_guard.state, *(receipt.state for receipt in receipts)]
    if "third" in states:
        expected_state = "third"
    elif "unknown" in states:
        expected_state = "unknown"
    else:
        expected_state = "complete"
    if expected_state not in CROSS_NAMESPACE_BOUNDED_OBSERVATION_STATES:
        raise AssertionError("bounded observation state escaped the frozen domain")
    reasons: list[str] = [*live_guard.reason_codes]
    for receipt in receipts:
        reasons.extend(receipt.reason_codes)
    expected_reasons: list[str] = []
    for reason in reasons:
        if reason not in expected_reasons:
            expected_reasons.append(reason)
    if (
        observation.observation_state != expected_state
        or observation.reason_codes != tuple(expected_reasons)
    ):
        raise ContinuationCanonicalJsonError(
            "cross-namespace observation aggregate conflicts with child evidence"
        )
    return CrossNamespaceGuardReceiptObservation(
        operation_seed_union=operation_seed_union,
        live_guard=live_guard,
        receipt_observation_count=receipt_count,
        receipts=receipts,
        observation_state=expected_state,
        reason_codes=tuple(expected_reasons),
    )


def _guard_state_for_operation(
    live_guard: CrossNamespaceLiveGuardObservation,
    operation_id: str,
) -> tuple[str, str | None, tuple[str, ...]]:
    if live_guard.state == "present":
        if live_guard.operation_id == operation_id:
            assert live_guard.record is not None
            return "present", str(live_guard.record["guard_digest"]), ()
        return "verified_absent", None, ()
    if live_guard.state == "verified_absent":
        return "verified_absent", None, ()
    if live_guard.state == "unknown":
        return "unknown", None, live_guard.reason_codes
    return "third", None, live_guard.reason_codes


def _add_reason(
    classification: str,
    reasons: list[str],
    target: str,
    reason: str,
) -> str:
    reasons.append(reason)
    return _combine_classification(classification, target)


def _bind_package_to_reservation(
    package: Mapping[str, Any],
    reservation: Mapping[str, Any],
) -> tuple[str, ...]:
    reasons: list[str] = []
    if package["reservation_id"] != reservation["reservation_id"]:
        reasons.append("candidate_package_reservation_mismatch")
    for field in (
        "task_instance_id",
        "client_request_id",
        "operation_id",
        "lease_id",
        "generation",
    ):
        if package[field] != reservation[field]:
            reasons.append(f"candidate_package_reservation_{field}_mismatch")
    if package["storage_reservation_bytes"] != reservation["reserved_bytes"]:
        reasons.append("candidate_package_reservation_charge_mismatch")
    return _canonical_reasons(reasons)


def _bind_guard_to_package(
    guard: Mapping[str, Any],
    package: Mapping[str, Any],
) -> tuple[str, ...]:
    reasons: list[str] = []
    for field in (
        "operation_id",
        "finalize_scope_id",
        "client_request_id",
        "lease_id",
        "generation",
        "transaction_epoch",
    ):
        if guard[field] != package[field]:
            reasons.append(f"transaction_guard_package_{field}_mismatch")
    if guard["active_plan_kind"] == "original":
        if guard["active_plan_digest"] != package["original_plan_digest"]:
            reasons.append("transaction_guard_original_plan_mismatch")
        if guard["active_package_digest"] != package["package_digest"]:
            reasons.append("transaction_guard_original_package_mismatch")
    return _canonical_reasons(reasons)


def _bind_guard_to_resolution_chain(
    guard: Mapping[str, Any],
    chain: ValidatedResolutionChainEvidence,
) -> tuple[str, ...]:
    reasons: list[str] = []
    expected = {
        "resolution_id": chain.resolution_id,
        "active_plan_digest": chain.plan_record["resolution_plan_digest"],
        "active_package_digest": chain.package_record["package_digest"],
    }
    reason_by_field = {
        "resolution_id": "transaction_guard_resolution_id_mismatch",
        "active_plan_digest": "transaction_guard_resolution_plan_mismatch",
        "active_package_digest": "transaction_guard_resolution_package_mismatch",
    }
    for field, expected_value in expected.items():
        if guard[field] != expected_value:
            reasons.append(reason_by_field[field])
    return _canonical_reasons(reasons)


def _bind_terminal_receipt_to_resolution_chain(
    receipt: Mapping[str, Any],
    chain: ValidatedResolutionChainEvidence,
) -> tuple[str, ...]:
    reasons: list[str] = []
    expected = {
        "resolution_id": chain.resolution_id,
        "effective_plan_digest": chain.plan_record["resolution_plan_digest"],
        "resolution_authority_digest": chain.authority_record["authority_digest"],
        "resolution_package_digest": chain.package_record["package_digest"],
    }
    reason_by_field = {
        "resolution_id": "terminal_receipt_resolution_id_mismatch",
        "effective_plan_digest": "terminal_receipt_resolution_plan_mismatch",
        "resolution_authority_digest": (
            "terminal_receipt_resolution_authority_mismatch"
        ),
        "resolution_package_digest": "terminal_receipt_resolution_package_mismatch",
    }
    for field, expected_value in expected.items():
        if receipt[field] != expected_value:
            reasons.append(reason_by_field[field])
    if (
        not receipt["resolution_reauthorization_digests"]
        and receipt["effective_resolution_authority_digest"]
        != chain.authority_record["authority_digest"]
    ):
        reasons.append(
            "terminal_receipt_effective_resolution_authority_mismatch"
        )
    return _canonical_reasons(reasons)


def _required_resolution_chain_operations(
    observation: CrossNamespaceGuardReceiptObservation,
) -> set[str]:
    required: set[str] = set()
    live_guard = observation.live_guard
    if (
        live_guard.state == "present"
        and live_guard.operation_id is not None
        and live_guard.record is not None
        and live_guard.record["active_plan_kind"] == "resolution"
    ):
        required.add(str(live_guard.operation_id))
    for receipt in observation.receipts:
        if (
            receipt.state == "present"
            and receipt.record is not None
            and receipt.record["effective_plan_kind"] == "resolution"
        ):
            required.add(receipt.operation_id)
    return required


def _validate_reauthorization_audit_snapshot_shape(
    snapshot: Any,
) -> ResolutionTerminalReceiptReauthorizationAuditSnapshot:
    """Revalidate the frozen shape of one Generation 189 audit snapshot."""

    if not isinstance(
        snapshot,
        ResolutionTerminalReceiptReauthorizationAuditSnapshot,
    ):
        raise ContinuationCanonicalJsonError(
            "resolution reauthorization audit snapshot type is invalid"
        )
    _require_safe_identity(
        snapshot.operation_id,
        label="resolution reauthorization audit operation_id",
    )
    _require_safe_identity(
        snapshot.resolution_id,
        label="resolution reauthorization audit resolution_id",
    )
    for label, digest in (
        ("original_authority_digest", snapshot.original_authority_digest),
        ("resolution_plan_digest", snapshot.resolution_plan_digest),
        ("resolution_package_digest", snapshot.resolution_package_digest),
        (
            "effective_resolution_authority_digest",
            snapshot.effective_resolution_authority_digest,
        ),
        ("terminal_receipt_digest", snapshot.terminal_receipt_digest),
        ("live_guard_digest", snapshot.live_guard_digest),
    ):
        _require_digest(
            digest,
            label=f"resolution reauthorization audit {label}",
        )

    revisions = snapshot.guard_history_revisions
    digests = snapshot.guard_history_digests
    if (
        not isinstance(revisions, tuple)
        or not isinstance(digests, tuple)
        or not revisions
        or len(revisions) != len(digests)
    ):
        raise ContinuationCanonicalJsonError(
            "resolution reauthorization audit guard history shape is invalid"
        )
    checked_revisions: list[int] = []
    checked_digests: list[str] = []
    for index, (revision, digest) in enumerate(
        zip(revisions, digests, strict=True),
        1,
    ):
        checked_revision = _require_non_negative_integer(
            revision,
            label=f"resolution reauthorization audit guard revision[{index - 1}]",
        )
        if checked_revision != index:
            raise ContinuationCanonicalJsonError(
                "resolution reauthorization audit guard revisions are not continuous"
            )
        checked_revisions.append(checked_revision)
        checked_digests.append(
            _require_digest(
                digest,
                label=f"resolution reauthorization audit guard digest[{index - 1}]",
            )
        )
    live_revision = _require_non_negative_integer(
        snapshot.live_guard_revision,
        label="resolution reauthorization audit live_guard_revision",
    )
    if live_revision != checked_revisions[-1]:
        raise ContinuationCanonicalJsonError(
            "resolution reauthorization audit live revision conflicts with history"
        )
    if snapshot.live_guard_digest != checked_digests[-1]:
        raise ContinuationCanonicalJsonError(
            "resolution reauthorization audit live digest conflicts with history"
        )

    entries = snapshot.consumed_reauthorizations
    consumed_digests = snapshot.consumed_reauthorization_digests
    if (
        not isinstance(entries, tuple)
        or not isinstance(consumed_digests, tuple)
        or len(entries) != len(consumed_digests)
    ):
        raise ContinuationCanonicalJsonError(
            "resolution reauthorization audit consumed evidence shape is invalid"
        )
    previous_digest: str | None = None
    previous_predecessor_revision = 0
    seen_ids: set[str] = set()
    seen_digests: set[str] = set()
    for index, (entry, consumed_digest) in enumerate(
        zip(entries, consumed_digests, strict=True)
    ):
        if not isinstance(entry, ResolutionReauthorizationAuditEntry):
            raise ContinuationCanonicalJsonError(
                f"resolution reauthorization audit entry[{index}] type is invalid"
            )
        reauthorization_id = _require_safe_identity(
            entry.reauthorization_id,
            label=f"resolution reauthorization audit entry[{index}] id",
        )
        reauthorization_digest = _require_digest(
            entry.reauthorization_digest,
            label=f"resolution reauthorization audit entry[{index}] digest",
        )
        if reauthorization_id in seen_ids or reauthorization_digest in seen_digests:
            raise ContinuationCanonicalJsonError(
                "resolution reauthorization audit entries are duplicate"
            )
        seen_ids.add(reauthorization_id)
        seen_digests.add(reauthorization_digest)
        if consumed_digest != reauthorization_digest:
            raise ContinuationCanonicalJsonError(
                "resolution reauthorization audit digest order conflicts with entries"
            )
        if entry.previous_reauthorization_digest is not None:
            _require_digest(
                entry.previous_reauthorization_digest,
                label=(
                    f"resolution reauthorization audit entry[{index}] previous digest"
                ),
            )
        if entry.previous_reauthorization_digest != previous_digest:
            raise ContinuationCanonicalJsonError(
                "resolution reauthorization audit previous pointer chain is broken"
            )
        _require_digest(
            entry.fresh_authority_digest,
            label=f"resolution reauthorization audit entry[{index}] fresh authority",
        )
        predecessor_revision = _require_non_negative_integer(
            entry.predecessor_guard_revision,
            label=(
                f"resolution reauthorization audit entry[{index}] predecessor revision"
            ),
        )
        successor_revision = _require_non_negative_integer(
            entry.successor_guard_revision,
            label=(
                f"resolution reauthorization audit entry[{index}] successor revision"
            ),
        )
        if (
            predecessor_revision < 1
            or successor_revision != predecessor_revision + 1
            or predecessor_revision <= previous_predecessor_revision
            or successor_revision > len(checked_revisions)
        ):
            raise ContinuationCanonicalJsonError(
                "resolution reauthorization audit entry revisions are invalid"
            )
        predecessor_digest = _require_digest(
            entry.predecessor_guard_digest,
            label=(
                f"resolution reauthorization audit entry[{index}] predecessor digest"
            ),
        )
        successor_digest = _require_digest(
            entry.successor_guard_digest,
            label=(
                f"resolution reauthorization audit entry[{index}] successor digest"
            ),
        )
        if (
            predecessor_digest != checked_digests[predecessor_revision - 1]
            or successor_digest != checked_digests[successor_revision - 1]
        ):
            raise ContinuationCanonicalJsonError(
                "resolution reauthorization audit entry guard digests conflict with history"
            )
        previous_digest = reauthorization_digest
        previous_predecessor_revision = predecessor_revision

    expected_effective_authority = (
        entries[-1].fresh_authority_digest
        if entries
        else snapshot.original_authority_digest
    )
    if snapshot.effective_resolution_authority_digest != expected_effective_authority:
        raise ContinuationCanonicalJsonError(
            "resolution reauthorization audit effective authority conflicts with entries"
        )
    if (
        snapshot.live_head_currentness_proven is not False
        or snapshot.namespace_completeness_proven is not False
        or snapshot.external_authenticity_verified is not False
        or snapshot.terminal_publication_authority_granted is not False
        or type(snapshot.business_write_count) is not int
        or snapshot.business_write_count != 0
        or snapshot.write_authority_granted is not False
    ):
        raise ContinuationCanonicalJsonError(
            "resolution reauthorization audit snapshot cannot carry authority"
        )
    return snapshot


def _validate_reauthorization_audit_observations(
    observations: Any,
) -> dict[str, ResolutionReauthorizationAuditObservation]:
    if not isinstance(observations, tuple):
        raise ContinuationCanonicalJsonError(
            "resolution reauthorization audit observations must be a tuple"
        )
    validated: dict[str, ResolutionReauthorizationAuditObservation] = {}
    previous_operation_id: str | None = None
    for observation in observations:
        if not isinstance(observation, ResolutionReauthorizationAuditObservation):
            raise ContinuationCanonicalJsonError(
                "resolution reauthorization audit observation type is invalid"
            )
        operation_id = virtual_operation_key(
            observation.operation_id
        ).removeprefix("operations/")
        if previous_operation_id is not None and operation_id <= previous_operation_id:
            raise ContinuationCanonicalJsonError(
                "resolution reauthorization audit observations are duplicate or unsorted"
            )
        previous_operation_id = operation_id
        if not isinstance(observation.reason_codes, tuple):
            raise ContinuationCanonicalJsonError(
                "resolution reauthorization audit reason_codes must be a tuple"
            )
        if observation.state == "present":
            snapshot = _validate_reauthorization_audit_snapshot_shape(
                observation.snapshot
            )
            if observation.reason_codes:
                raise ContinuationCanonicalJsonError(
                    "present resolution reauthorization audit cannot carry reasons"
                )
        elif observation.state == "unknown":
            snapshot = None
            if observation.snapshot is not None or observation.reason_codes != (
                "resolution_reauthorization_audit_unknown",
            ):
                raise ContinuationCanonicalJsonError(
                    "unknown resolution reauthorization audit shape is invalid"
                )
        else:
            raise ContinuationCanonicalJsonError(
                "resolution reauthorization audit observation state is invalid"
            )
        validated[operation_id] = ResolutionReauthorizationAuditObservation(
            operation_id=operation_id,
            state=observation.state,
            snapshot=snapshot,
            reason_codes=observation.reason_codes,
        )
    return validated


def _validate_reauthorization_audit_applicability(
    observations: Mapping[str, ResolutionReauthorizationAuditObservation],
    receipt_observation: CrossNamespaceGuardReceiptObservation,
) -> None:
    receipts = {receipt.operation_id: receipt for receipt in receipt_observation.receipts}
    for operation_id, observation in observations.items():
        receipt = receipts.get(operation_id)
        if (
            receipt is None
            or receipt.state != "present"
            or receipt.record is None
            or receipt.record["effective_plan_kind"] != "resolution"
        ):
            raise ContinuationCanonicalJsonError(
                "resolution reauthorization audit observation is not applicable"
            )
        if (
            not receipt.record["resolution_reauthorization_digests"]
            and observation.state == "unknown"
        ):
            raise ContinuationCanonicalJsonError(
                "optional empty resolution reauthorization audit cannot be unknown"
            )


def _bind_reauthorization_audit_snapshot(
    snapshot: ResolutionTerminalReceiptReauthorizationAuditSnapshot,
    *,
    operation_id: str,
    receipt: Mapping[str, Any],
    resolution_chain: ValidatedResolutionChainEvidence | None,
    live_guard: Mapping[str, Any] | None,
) -> tuple[str, ...]:
    reasons: list[str] = []
    if snapshot.operation_id != operation_id:
        reasons.append("resolution_reauthorization_audit_operation_mismatch")
    if snapshot.resolution_id != receipt["resolution_id"] or (
        resolution_chain is not None
        and snapshot.resolution_id != resolution_chain.resolution_id
    ):
        reasons.append("resolution_reauthorization_audit_resolution_id_mismatch")
    if snapshot.original_authority_digest != receipt[
        "resolution_authority_digest"
    ] or (
        resolution_chain is not None
        and snapshot.original_authority_digest
        != resolution_chain.authority_record["authority_digest"]
    ):
        reasons.append("resolution_reauthorization_audit_original_authority_mismatch")
    if snapshot.resolution_plan_digest != receipt["effective_plan_digest"] or (
        resolution_chain is not None
        and snapshot.resolution_plan_digest
        != resolution_chain.plan_record["resolution_plan_digest"]
    ):
        reasons.append("resolution_reauthorization_audit_plan_mismatch")
    if snapshot.resolution_package_digest != receipt[
        "resolution_package_digest"
    ] or (
        resolution_chain is not None
        and snapshot.resolution_package_digest
        != resolution_chain.package_record["package_digest"]
    ):
        reasons.append("resolution_reauthorization_audit_package_mismatch")
    if snapshot.terminal_receipt_digest != receipt["receipt_digest"]:
        reasons.append("resolution_reauthorization_audit_receipt_mismatch")
    if snapshot.consumed_reauthorization_digests != tuple(
        receipt["resolution_reauthorization_digests"]
    ):
        reasons.append("resolution_reauthorization_audit_digests_mismatch")
    if snapshot.effective_resolution_authority_digest != receipt[
        "effective_resolution_authority_digest"
    ]:
        reasons.append("resolution_reauthorization_audit_effective_authority_mismatch")
    if live_guard is not None:
        if snapshot.live_guard_revision != live_guard["guard_revision"]:
            reasons.append(
                "resolution_reauthorization_audit_live_guard_revision_mismatch"
            )
        if snapshot.live_guard_digest != live_guard["guard_digest"]:
            reasons.append(
                "resolution_reauthorization_audit_live_guard_digest_mismatch"
            )
        expected_pointer = (
            snapshot.consumed_reauthorization_digests[-1]
            if snapshot.consumed_reauthorization_digests
            else None
        )
        if live_guard["consumed_reauthorization_digest"] != expected_pointer:
            reasons.append(
                "resolution_reauthorization_audit_live_guard_pointer_mismatch"
            )
    return _canonical_reasons(reasons)


def _assemble_operation_state(
    *,
    operation_id: str,
    operation_seed_union: BoundedCrossNamespaceOperationSeedUnion,
    records_by_id: Mapping[str, Mapping[str, Any]],
    entries_by_operation: Mapping[str, Mapping[str, Any]],
    issues_by_operation: Mapping[str, CandidatePackageAssemblyIssue],
    packages_by_operation: Mapping[str, Mapping[str, Any]],
    guard_receipt_observation: CrossNamespaceGuardReceiptObservation,
    resolution_chains_by_operation: Mapping[
        str, ValidatedResolutionChainEvidence
    ],
    reauthorization_audits_by_operation: Mapping[
        str, ResolutionReauthorizationAuditObservation
    ],
) -> BoundedReservationOperationArtifactState:
    seed = next(
        seed
        for seed in operation_seed_union.seeds
        if seed.operation_id == operation_id
    )
    classification = "complete"
    reasons: list[str] = []

    if seed.candidate_marker_present:
        if operation_id in entries_by_operation:
            package_state = "present"
            package = packages_by_operation[operation_id]
            package_digest = str(package["package_digest"])
        else:
            issue = issues_by_operation[operation_id]
            package_state = issue.completeness
            package = None
            package_digest = None
            classification = _add_reason(
                classification,
                reasons,
                issue.completeness,
                issue.reason_code,
            )
    else:
        package_state = "not_applicable"
        package = None
        package_digest = None
    if package_state not in RESERVATION_ARTIFACT_PACKAGE_STATES:
        raise AssertionError("candidate package state escaped the frozen domain")

    live_guard_state, live_guard_digest, live_guard_reasons = (
        _guard_state_for_operation(
            guard_receipt_observation.live_guard,
            operation_id,
        )
    )
    if live_guard_state in {"unknown", "third"}:
        classification = _combine_classification(classification, live_guard_state)
        reasons.extend(live_guard_reasons)

    receipt = next(
        receipt
        for receipt in guard_receipt_observation.receipts
        if receipt.operation_id == operation_id
    )
    receipt_state = receipt.state
    receipt_digest = (
        None
        if receipt.record is None
        else str(receipt.record.get("receipt_digest"))
    )
    if receipt_state in {"unknown", "third"}:
        classification = _combine_classification(classification, receipt_state)
        reasons.extend(receipt.reason_codes)

    guard_record = (
        guard_receipt_observation.live_guard.record
        if live_guard_state == "present"
        else None
    )
    receipt_record = receipt.record if receipt_state == "present" else None
    guard_uses_resolution = bool(
        guard_record is not None
        and guard_record["active_plan_kind"] == "resolution"
    )
    receipt_uses_resolution = bool(
        receipt_record is not None
        and receipt_record["effective_plan_kind"] == "resolution"
    )
    resolution_required = guard_uses_resolution or receipt_uses_resolution
    resolution_chain = resolution_chains_by_operation.get(operation_id)
    if resolution_chain is None:
        if resolution_required:
            resolution_chain_state = "partial"
            classification = _add_reason(
                classification,
                reasons,
                "partial",
                "resolution_package_evidence_missing",
            )
        else:
            resolution_chain_state = "not_applicable"
    else:
        resolution_chain_state = "present"
    if resolution_chain_state not in RESERVATION_ARTIFACT_RESOLUTION_CHAIN_STATES:
        raise AssertionError("resolution chain state escaped the frozen domain")

    audit_observation = reauthorization_audits_by_operation.get(operation_id)
    audit_state = "not_applicable"
    audit_digests: tuple[str, ...] | None = None
    audit_effective_authority: str | None = None
    if receipt_uses_resolution:
        assert receipt_record is not None
        receipt_audit_digests = tuple(
            receipt_record["resolution_reauthorization_digests"]
        )
        if audit_observation is None:
            if receipt_audit_digests:
                audit_state = "partial"
                classification = _add_reason(
                    classification,
                    reasons,
                    "partial",
                    "resolution_reauthorization_evidence_missing",
                )
        elif audit_observation.state == "unknown":
            audit_state = "unknown"
            classification = _combine_classification(classification, "unknown")
            reasons.extend(audit_observation.reason_codes)
        else:
            audit_state = "present"
            assert audit_observation.snapshot is not None
            audit_digests = (
                audit_observation.snapshot.consumed_reauthorization_digests
            )
            audit_effective_authority = (
                audit_observation.snapshot.effective_resolution_authority_digest
            )
            for reason in _bind_reauthorization_audit_snapshot(
                audit_observation.snapshot,
                operation_id=operation_id,
                receipt=receipt_record,
                resolution_chain=resolution_chain,
                live_guard=guard_record,
            ):
                classification = _add_reason(
                    classification,
                    reasons,
                    "third",
                    reason,
                )
    elif audit_observation is not None:
        raise AssertionError("non-resolution receipt escaped audit applicability")
    if audit_state not in RESERVATION_ARTIFACT_REAUTHORIZATION_AUDIT_STATES:
        raise AssertionError("reauthorization audit state escaped frozen domain")

    reservation_ids = seed.reservation_ids
    reservation_states = seed.reservation_states
    if len(reservation_ids) > 1:
        classification = _add_reason(
            classification,
            reasons,
            "third",
            "operation_reservation_cardinality_third",
        )
    if seed.candidate_marker_present and not reservation_ids:
        classification = _add_reason(
            classification,
            reasons,
            "third",
            "formal_operation_reservation_missing",
        )

    reservation = (
        None
        if len(reservation_ids) != 1
        else records_by_id[reservation_ids[0]]
    )
    if package is not None:
        package_reservation = records_by_id.get(str(package["reservation_id"]))
        if package_reservation is None:
            classification = _add_reason(
                classification,
                reasons,
                "third",
                "candidate_package_reservation_missing",
            )
        else:
            for reason in _bind_package_to_reservation(package, package_reservation):
                classification = _add_reason(
                    classification,
                    reasons,
                    "third",
                    reason,
                )
        if reservation is not None and package["reservation_id"] != reservation[
            "reservation_id"
        ]:
            classification = _add_reason(
                classification,
                reasons,
                "third",
                "candidate_package_operation_reservation_mismatch",
            )

    if live_guard_state == "present" and package is not None:
        assert guard_receipt_observation.live_guard.record is not None
        guard = guard_receipt_observation.live_guard.record
        for reason in _bind_guard_to_package(guard, package):
            classification = _add_reason(
                classification,
                reasons,
                "third",
                reason,
            )
        if guard["active_plan_kind"] == "resolution" and resolution_chain is not None:
            for reason in _bind_guard_to_resolution_chain(
                guard,
                resolution_chain,
            ):
                classification = _add_reason(
                    classification,
                    reasons,
                    "third",
                    reason,
                )

    if receipt_state == "present" and package is not None:
        assert receipt.record is not None
        try:
            validate_terminal_receipt_package_binding(receipt.record, package)
        except ContinuationCanonicalJsonError:
            classification = _add_reason(
                classification,
                reasons,
                "third",
                "terminal_receipt_package_binding_mismatch",
            )
        if receipt.record["effective_plan_kind"] == "resolution":
            if resolution_chain is not None:
                for reason in _bind_terminal_receipt_to_resolution_chain(
                    receipt.record,
                    resolution_chain,
                ):
                    classification = _add_reason(
                        classification,
                        reasons,
                        "third",
                        reason,
                    )
    if guard_record is not None and receipt_record is not None:
        if guard_record["active_plan_kind"] != receipt_record["effective_plan_kind"]:
            classification = _add_reason(
                classification,
                reasons,
                "third",
                "transaction_guard_terminal_receipt_plan_kind_mismatch",
            )

    if reservation is not None:
        reservation_state = str(reservation["state"])
        if reservation_state == "held":
            if seed.candidate_marker_present:
                classification = _add_reason(
                    classification,
                    reasons,
                    "third",
                    "held_reservation_has_candidate",
                )
            if live_guard_state == "present":
                classification = _add_reason(
                    classification,
                    reasons,
                    "third",
                    "held_reservation_has_live_guard",
                )
            if receipt_state == "present":
                classification = _add_reason(
                    classification,
                    reasons,
                    "third",
                    "held_reservation_has_terminal_receipt",
                )
        elif reservation_state == "operation_owned":
            if not seed.candidate_marker_present:
                if live_guard_state == "present":
                    classification = _add_reason(
                        classification,
                        reasons,
                        "third",
                        "preformal_operation_owned_has_live_guard",
                    )
                if receipt_state == "present":
                    classification = _add_reason(
                        classification,
                        reasons,
                        "third",
                        "preformal_operation_owned_has_terminal_receipt",
                    )
        elif reservation_state in {"reclaimable", "released"}:
            if seed.candidate_marker_present:
                if live_guard_state == "present":
                    classification = _add_reason(
                        classification,
                        reasons,
                        "third",
                        "terminal_gc_reservation_has_live_guard",
                    )
                if receipt_state == "verified_absent":
                    classification = _add_reason(
                        classification,
                        reasons,
                        "third",
                        "terminal_gc_reservation_receipt_missing",
                    )
            else:
                if live_guard_state == "present":
                    classification = _add_reason(
                        classification,
                        reasons,
                        "third",
                        "preformal_gc_reservation_has_live_guard",
                    )
                if receipt_state == "present":
                    classification = _add_reason(
                        classification,
                        reasons,
                        "third",
                        "preformal_gc_reservation_has_terminal_receipt",
                    )

    if classification not in RESERVATION_ARTIFACT_CLASSIFICATIONS:
        raise AssertionError("operation artifact classification escaped frozen domain")
    return BoundedReservationOperationArtifactState(
        operation_id=operation_id,
        reservation_ids=reservation_ids,
        reservation_states=reservation_states,
        candidate_marker_present=seed.candidate_marker_present,
        candidate_package_state=package_state,
        candidate_package_digest=package_digest,
        live_guard_state=live_guard_state,
        live_guard_digest=live_guard_digest,
        terminal_receipt_state=receipt_state,
        terminal_receipt_digest=receipt_digest,
        resolution_chain_state=resolution_chain_state,
        resolution_id=(
            None if resolution_chain is None else resolution_chain.resolution_id
        ),
        resolution_intent_digest=(
            None
            if resolution_chain is None
            else str(
                resolution_chain.intent_record["resolution_intent_digest"]
            )
        ),
        resolution_authority_digest=(
            None
            if resolution_chain is None
            else str(resolution_chain.authority_record["authority_digest"])
        ),
        resolution_plan_digest=(
            None
            if resolution_chain is None
            else str(resolution_chain.plan_record["resolution_plan_digest"])
        ),
        resolution_package_digest=(
            None
            if resolution_chain is None
            else str(resolution_chain.package_record["package_digest"])
        ),
        resolution_reauthorization_audit_state=audit_state,
        resolution_reauthorization_digests=audit_digests,
        effective_resolution_authority_digest=audit_effective_authority,
        classification=classification,
        reason_codes=_canonical_reasons(reasons),
    )


def assemble_bounded_reservation_artifact_states(
    *,
    expected_task_instance_id: str,
    reservation_inventory: ReservationNamespaceInventory,
    reservation_accounting_snapshot: ReservationNamespaceAccountingSnapshot,
    candidate_enumeration: ActiveCandidateMarkerEnumeration,
    candidate_package_assembly: ActiveCandidatePackageAssembly,
    candidate_package_evidence: tuple[CandidatePackageRecordEvidence, ...],
    guard_receipt_observation: CrossNamespaceGuardReceiptObservation,
    resolution_chain_evidence: tuple[ResolutionChainRecordEvidence, ...] = (),
    resolution_reauthorization_audit_observations: tuple[
        ResolutionReauthorizationAuditObservation, ...
    ] = (),
) -> BoundedReservationArtifactStateAssembly:
    """Assemble bounded structural artifact states without performing I/O.

    ``complete`` means only that every supplied bounded typed record agrees
    within this function's input domain.  Terminal-history enumeration,
    cleanup/index/handoff terminality, GC retention/deletion, measurement
    freshness, external authenticity, and write authority remain unproven.
    """

    task_instance_id = _require_safe_identity(
        expected_task_instance_id,
        label="expected artifact-binding task_instance_id",
    )
    checked_inventory = _validate_reservation_namespace_inventory(
        reservation_inventory
    )
    if checked_inventory.task_instance_id != task_instance_id:
        raise ContinuationCanonicalJsonError(
            "reservation inventory task identity conflicts with expected task"
        )
    operation_seed_union = build_bounded_cross_namespace_operation_seed_union(
        expected_task_instance_id=task_instance_id,
        reservation_inventory=checked_inventory,
        reservation_accounting_snapshot=reservation_accounting_snapshot,
        candidate_enumeration=candidate_enumeration,
    )
    markers_by_operation = _candidate_markers_by_operation(
        candidate_enumeration,
        expected_task_instance_id=task_instance_id,
    )
    _, entries_by_operation, issues_by_operation = (
        _validate_candidate_package_assembly(
            candidate_package_assembly,
            operation_seed_union=operation_seed_union,
        )
    )
    packages_by_operation = _validate_package_evidence(
        candidate_package_evidence,
        entries_by_operation=entries_by_operation,
        markers_by_operation=markers_by_operation,
        expected_task_instance_id=task_instance_id,
    )
    checked_observation = _validate_guard_receipt_observation(
        guard_receipt_observation,
        operation_seed_union=operation_seed_union,
        markers_by_operation=markers_by_operation,
    )
    resolution_chains_by_operation = _validate_resolution_chain_evidence(
        resolution_chain_evidence,
        packages_by_operation=packages_by_operation,
    )
    required_resolution_operations = _required_resolution_chain_operations(
        checked_observation
    )
    extra_resolution_operations = (
        set(resolution_chains_by_operation) - required_resolution_operations
    )
    if extra_resolution_operations:
        raise ContinuationCanonicalJsonError(
            "resolution chain evidence is not applicable to an original-only operation"
        )
    reauthorization_audits_by_operation = (
        _validate_reauthorization_audit_observations(
            resolution_reauthorization_audit_observations
        )
    )
    _validate_reauthorization_audit_applicability(
        reauthorization_audits_by_operation,
        checked_observation,
    )
    records_by_id = dict(
        zip(
            checked_inventory.reservation_ids,
            checked_inventory.reservation_records,
            strict=True,
        )
    )
    operations = tuple(
        _assemble_operation_state(
            operation_id=operation_id,
            operation_seed_union=operation_seed_union,
            records_by_id=records_by_id,
            entries_by_operation=entries_by_operation,
            issues_by_operation=issues_by_operation,
            packages_by_operation=packages_by_operation,
            guard_receipt_observation=checked_observation,
            resolution_chains_by_operation=resolution_chains_by_operation,
            reauthorization_audits_by_operation=(
                reauthorization_audits_by_operation
            ),
        )
        for operation_id in operation_seed_union.operation_ids
    )

    overall = "complete"
    reasons: list[str] = []
    if checked_observation.observation_state in {"unknown", "third"}:
        overall = _combine_classification(
            overall,
            checked_observation.observation_state,
        )
        reasons.extend(checked_observation.reason_codes)
    for operation in operations:
        overall = _combine_classification(overall, operation.classification)
        reasons.extend(operation.reason_codes)
    if overall not in RESERVATION_ARTIFACT_CLASSIFICATIONS:
        raise AssertionError("overall artifact classification escaped frozen domain")
    return BoundedReservationArtifactStateAssembly(
        task_instance_id=task_instance_id,
        operation_count=operation_seed_union.operation_count,
        operation_ids=operation_seed_union.operation_ids,
        operations=operations,
        accounting_only_reservation_ids=(
            operation_seed_union.accounting_only_reservation_ids
        ),
        classification=overall,
        reason_codes=_canonical_reasons(reasons),
    )


__all__ = [
    "RESERVATION_ARTIFACT_CLASSIFICATIONS",
    "RESERVATION_ARTIFACT_PACKAGE_STATES",
    "RESERVATION_ARTIFACT_REAUTHORIZATION_AUDIT_STATES",
    "RESERVATION_ARTIFACT_RESOLUTION_CHAIN_STATES",
    "BoundedReservationArtifactStateAssembly",
    "BoundedReservationOperationArtifactState",
    "CandidatePackageRecordEvidence",
    "ResolutionChainRecordEvidence",
    "ResolutionReauthorizationAuditObservation",
    "ValidatedResolutionChainEvidence",
    "assemble_bounded_reservation_artifact_states",
]
