"""Pure fresh-capacity evidence composition across bounded namespaces.

The caller supplies typed evidence captured by the existing reservation,
candidate, guard, receipt, resolution, and audit foundations.  This leaf module
re-runs the public pure validators/builders and combines their bounded results
without performing I/O, acquiring a lock, publishing a measurement, replacing
a ledger, or granting any mutation authority.

Even ``classification == "complete"`` means only that the supplied bounded
evidence agrees.  Retained terminal-history completeness, runtime provider
truth, sample currentness, durable attempt identity, capacity admission, GC
eligibility, and write authority remain explicitly unproven.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ai_context_framework.continuation_receipt_index_candidate_assembly import (
    ActiveCandidatePackageAssembly,
    CandidatePackageRecordEvidence,
)
from ai_context_framework.continuation_receipt_index_candidate_enumeration import (
    ActiveCandidateMarkerEnumeration,
)
from ai_context_framework.continuation_reservation import (
    FreshReservationPairPublishingTransition,
    validate_reservation,
)
from ai_context_framework.continuation_reservation_artifact_binding import (
    BoundedReservationArtifactStateAssembly,
    ResolutionChainRecordEvidence,
    ResolutionReauthorizationAuditObservation,
    assemble_bounded_reservation_artifact_states,
)
from ai_context_framework.continuation_reservation_cross_namespace import (
    BoundedCrossNamespaceOperationSeedUnion,
    build_bounded_cross_namespace_operation_seed_union,
)
from ai_context_framework.continuation_reservation_cross_namespace_observation import (
    CrossNamespaceGuardReceiptObservation,
)
from ai_context_framework.continuation_reservation_enumeration import (
    FreshCapacityReservationNamespaceSnapshot,
    ReservationNamespaceInventory,
    validate_fresh_capacity_reservation_namespace_bindings,
    validate_reservation_namespace_ledger_coverage,
)
from ai_context_framework.continuation_reservation_storage import (
    FreshReservationPairPublicationObservation,
)
from ai_context_framework.continuation_transaction_contracts import (
    ContinuationCanonicalJsonError,
)


FRESH_CAPACITY_EVIDENCE_CLASSIFICATIONS = frozenset(
    {"complete", "partial", "unknown", "third"}
)
FRESH_CAPACITY_DESIRED_OPERATION_SEED_STATES = frozenset(
    {"accounting_only", "present", "absent"}
)

_CLASSIFICATION_RANK = {
    "complete": 0,
    "partial": 1,
    "unknown": 2,
    "third": 3,
}
_KNOWN_LOCAL_PREFIXES = frozenset(
    {"expected", "measurement_published", "published"}
)


@dataclass(frozen=True, slots=True)
class FreshCapacityBoundedArtifactEvidenceSnapshot:
    """Canonical bounded composition with every runtime authority closed."""

    task_instance_id: str
    reservation_id: str
    desired_operation_id: str | None
    desired_operation_seed_state: str
    local_namespace_snapshot: FreshCapacityReservationNamespaceSnapshot
    operation_seed_union: BoundedCrossNamespaceOperationSeedUnion
    artifact_state_assembly: BoundedReservationArtifactStateAssembly
    clean_authority_epoch: int
    clean_authority_revision: int
    clean_authority_snapshot_digest: str
    operation_count: int
    operation_ids: tuple[str, ...]
    prefix_state: str
    local_classification: str
    artifact_classification: str
    classification: str
    reason_codes: tuple[str, ...]
    state_lock_proven: bool = field(default=False, init=False)
    volume_identity_proven: bool = field(default=False, init=False)
    filesystem_proven: bool = field(default=False, init=False)
    path_protection_proven: bool = field(default=False, init=False)
    same_volume_proven: bool = field(default=False, init=False)
    measurement_publication_proven: bool = field(default=False, init=False)
    sample_currentness_proven: bool = field(default=False, init=False)
    terminal_history_completeness_proven: bool = field(default=False, init=False)
    namespace_completeness_proven: bool = field(default=False, init=False)
    attempt_identity_proven: bool = field(default=False, init=False)
    measurement_publication_authority_granted: bool = field(
        default=False,
        init=False,
    )
    fresh_capacity_admission_granted: bool = field(default=False, init=False)
    capacity_cas_authority_granted: bool = field(default=False, init=False)
    gc_eligibility_proven: bool = field(default=False, init=False)
    business_write_count: int = field(default=0, init=False)
    write_authority_granted: bool = field(default=False, init=False)


def _combine_classification(current: str, candidate: str) -> str:
    if current not in _CLASSIFICATION_RANK or candidate not in _CLASSIFICATION_RANK:
        raise ContinuationCanonicalJsonError(
            "fresh-capacity evidence classification escaped the frozen domain"
        )
    if _CLASSIFICATION_RANK[candidate] > _CLASSIFICATION_RANK[current]:
        return candidate
    return current


def _canonical_reasons(reasons: list[str]) -> tuple[str, ...]:
    return tuple(sorted(set(reasons)))


def _local_prefix_classification(prefix_state: str) -> tuple[str, tuple[str, ...]]:
    if prefix_state in _KNOWN_LOCAL_PREFIXES:
        return "complete", ()
    if prefix_state == "unknown":
        return "unknown", ("fresh_capacity_publication_prefix_unknown",)
    if prefix_state == "third":
        return "third", ("fresh_capacity_publication_prefix_third",)
    raise ContinuationCanonicalJsonError(
        "fresh-capacity local prefix escaped the frozen domain"
    )


def _validate_internal_zero_authority(
    local_snapshot: FreshCapacityReservationNamespaceSnapshot,
    operation_seed_union: BoundedCrossNamespaceOperationSeedUnion,
    artifact_assembly: BoundedReservationArtifactStateAssembly,
) -> None:
    for field_name in (
        "state_lock_proven",
        "volume_identity_proven",
        "filesystem_proven",
        "path_protection_proven",
        "same_volume_proven",
        "measurement_publication_proven",
        "sample_currentness_proven",
        "namespace_completeness_proven",
        "attempt_identity_proven",
        "measurement_publication_authority_granted",
        "fresh_capacity_admission_granted",
        "capacity_cas_authority_granted",
        "write_authority_granted",
    ):
        if getattr(local_snapshot, field_name) is not False:
            raise ContinuationCanonicalJsonError(
                f"fresh-capacity local snapshot authority field is invalid: {field_name}"
            )
    if (
        type(local_snapshot.business_write_count) is not int
        or local_snapshot.business_write_count != 0
    ):
        raise ContinuationCanonicalJsonError(
            "fresh-capacity local snapshot business_write_count must be zero"
        )
    if (
        operation_seed_union.namespace_completeness_proven is not False
        or operation_seed_union.fresh_capacity_admission_granted is not False
        or type(operation_seed_union.business_write_count) is not int
        or operation_seed_union.business_write_count != 0
        or operation_seed_union.write_authority_granted is not False
    ):
        raise ContinuationCanonicalJsonError(
            "fresh-capacity operation union cannot carry authority"
        )
    if (
        artifact_assembly.namespace_completeness_proven is not False
        or artifact_assembly.gc_eligibility_proven is not False
        or artifact_assembly.fresh_capacity_admission_granted is not False
        or type(artifact_assembly.business_write_count) is not int
        or artifact_assembly.business_write_count != 0
        or artifact_assembly.write_authority_granted is not False
    ):
        raise ContinuationCanonicalJsonError(
            "fresh-capacity artifact assembly cannot carry authority"
        )


def assemble_fresh_capacity_bounded_artifact_evidence(
    *,
    transition: FreshReservationPairPublishingTransition,
    publication_observation: FreshReservationPairPublicationObservation,
    reservation_inventory: ReservationNamespaceInventory,
    candidate_enumeration: ActiveCandidateMarkerEnumeration,
    candidate_package_assembly: ActiveCandidatePackageAssembly,
    candidate_package_evidence: tuple[CandidatePackageRecordEvidence, ...],
    guard_receipt_observation: CrossNamespaceGuardReceiptObservation,
    resolution_chain_evidence: tuple[ResolutionChainRecordEvidence, ...] = (),
    resolution_reauthorization_audit_observations: tuple[
        ResolutionReauthorizationAuditObservation, ...
    ] = (),
) -> FreshCapacityBoundedArtifactEvidenceSnapshot:
    """Rebuild and combine bounded fresh-capacity structural evidence.

    No precomputed operation union or artifact assembly is accepted.  The
    function re-runs the Generation 199 local binding, reconstructs clean
    accounting and the canonical operation union, then invokes the existing
    public artifact assembler over the original typed inputs.
    """

    local_snapshot = validate_fresh_capacity_reservation_namespace_bindings(
        transition,
        publication_observation,
        reservation_inventory,
    )
    accounting_snapshot = validate_reservation_namespace_ledger_coverage(
        reservation_inventory,
        transition.clean_ledger_record,
    )
    if (
        accounting_snapshot.task_instance_id != local_snapshot.task_instance_id
        or accounting_snapshot.ledger_revision
        != local_snapshot.clean_ledger_revision
        or accounting_snapshot.ledger_digest != local_snapshot.clean_ledger_digest
        or accounting_snapshot.reservation_count != local_snapshot.reservation_count
        or accounting_snapshot.chargeable_reservation_ids
        != local_snapshot.chargeable_reservation_ids
        or accounting_snapshot.released_reservation_ids
        != local_snapshot.released_reservation_ids
        or accounting_snapshot.ledger_reservation_ids
        != local_snapshot.ledger_reservation_ids
    ):
        raise ContinuationCanonicalJsonError(
            "fresh-capacity local snapshot conflicts with recomputed accounting"
        )

    operation_seed_union = build_bounded_cross_namespace_operation_seed_union(
        expected_task_instance_id=local_snapshot.task_instance_id,
        reservation_inventory=reservation_inventory,
        reservation_accounting_snapshot=accounting_snapshot,
        candidate_enumeration=candidate_enumeration,
    )
    artifact_assembly = assemble_bounded_reservation_artifact_states(
        expected_task_instance_id=local_snapshot.task_instance_id,
        reservation_inventory=reservation_inventory,
        reservation_accounting_snapshot=accounting_snapshot,
        candidate_enumeration=candidate_enumeration,
        candidate_package_assembly=candidate_package_assembly,
        candidate_package_evidence=candidate_package_evidence,
        guard_receipt_observation=guard_receipt_observation,
        resolution_chain_evidence=resolution_chain_evidence,
        resolution_reauthorization_audit_observations=(
            resolution_reauthorization_audit_observations
        ),
    )
    if (
        operation_seed_union.task_instance_id != local_snapshot.task_instance_id
        or artifact_assembly.task_instance_id != local_snapshot.task_instance_id
        or operation_seed_union.reservation_accounting_snapshot
        != accounting_snapshot
        or artifact_assembly.operation_count != operation_seed_union.operation_count
        or artifact_assembly.operation_ids != operation_seed_union.operation_ids
        or artifact_assembly.accounting_only_reservation_ids
        != operation_seed_union.accounting_only_reservation_ids
    ):
        raise ContinuationCanonicalJsonError(
            "fresh-capacity bounded artifact evidence identity or ordering conflicts"
        )
    _validate_internal_zero_authority(
        local_snapshot,
        operation_seed_union,
        artifact_assembly,
    )

    pending = transition.publishing_ledger_record["pending_transition"]
    if pending is None:
        raise ContinuationCanonicalJsonError(
            "fresh-capacity transition lacks a pending desired reservation"
        )
    desired = validate_reservation(pending["desired_reservation"])
    desired_operation_id = desired["operation_id"]
    if desired_operation_id is None:
        desired_operation_seed_state = "accounting_only"
    elif desired_operation_id in operation_seed_union.operation_ids:
        desired_operation_seed_state = "present"
    else:
        desired_operation_seed_state = "absent"
    if desired_operation_seed_state not in FRESH_CAPACITY_DESIRED_OPERATION_SEED_STATES:
        raise AssertionError("desired operation seed state escaped frozen domain")

    local_classification, local_reasons = _local_prefix_classification(
        local_snapshot.prefix_state
    )
    artifact_classification = artifact_assembly.classification
    classification = _combine_classification(
        local_classification,
        artifact_classification,
    )
    if classification not in FRESH_CAPACITY_EVIDENCE_CLASSIFICATIONS:
        raise AssertionError("fresh-capacity aggregate classification escaped domain")
    reason_codes = _canonical_reasons(
        [*local_reasons, *artifact_assembly.reason_codes]
    )
    clean_authority = operation_seed_union.clean_authority_snapshot

    return FreshCapacityBoundedArtifactEvidenceSnapshot(
        task_instance_id=local_snapshot.task_instance_id,
        reservation_id=local_snapshot.reservation_id,
        desired_operation_id=desired_operation_id,
        desired_operation_seed_state=desired_operation_seed_state,
        local_namespace_snapshot=local_snapshot,
        operation_seed_union=operation_seed_union,
        artifact_state_assembly=artifact_assembly,
        clean_authority_epoch=clean_authority.authority_epoch,
        clean_authority_revision=clean_authority.authority_revision,
        clean_authority_snapshot_digest=clean_authority.snapshot_digest,
        operation_count=operation_seed_union.operation_count,
        operation_ids=operation_seed_union.operation_ids,
        prefix_state=local_snapshot.prefix_state,
        local_classification=local_classification,
        artifact_classification=artifact_classification,
        classification=classification,
        reason_codes=reason_codes,
    )


__all__ = [
    "FRESH_CAPACITY_DESIRED_OPERATION_SEED_STATES",
    "FRESH_CAPACITY_EVIDENCE_CLASSIFICATIONS",
    "FreshCapacityBoundedArtifactEvidenceSnapshot",
    "assemble_fresh_capacity_bounded_artifact_evidence",
]
