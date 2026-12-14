"""Pure identity bindings for the first resolution activation CAS.

This module validates the immutable original-package/current-guard/intent/
authority/plan/resolution-package chain and freezes the exact guard tuple that
a later caller-held-state-lock runtime must compare before activation.  It
does not prove external authority authenticity or any fresh target,
workspace, effect, storage, reservation, or ledger observation.

No function here performs I/O, acquires a lock, publishes an artifact,
constructs or consumes a guard proposal, mutates a reservation, executes a
CAS, or authorizes business writes.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

from ai_context_framework.continuation_operation import (
    finalize_scope_id as deterministic_finalize_scope_id,
    operation_id as deterministic_operation_id,
)
from ai_context_framework.continuation_reservation import (
    CHARGEABLE_RESERVATION_STATES,
    CleanReservationLedgerAccountingSnapshot,
    ReservationAccountingEntrySnapshot,
)
from ai_context_framework.continuation_resolution_authority import (
    validate_resolution_authority_intent_binding,
)
from ai_context_framework.continuation_resolution_intent import (
    RESOLUTION_TARGET_LAYOUT,
    validate_resolution_intent,
)
from ai_context_framework.continuation_resolution_package import (
    validate_resolution_package_bindings,
)
from ai_context_framework.continuation_resolution_plan import (
    validate_resolution_plan_bindings,
)
from ai_context_framework.continuation_runtime_workspace import (
    build_workspace_fingerprint,
    validate_workspace_components,
    validate_workspace_fingerprint,
)
from ai_context_framework.continuation_transaction_contracts import (
    ContinuationCanonicalJsonError,
    _require_digest,
    _require_exact_fields,
    validate_effect_snapshot,
    validate_transaction_package,
)
from ai_context_framework.continuation_transaction_guard import (
    validate_transaction_guard,
)


@dataclass(frozen=True, slots=True)
class ResolutionActivationExpectedGuardCas:
    """The complete Protocol v2 guard tuple consumed by activation."""

    operation_id: str
    transaction_epoch: str
    guard_revision: int
    state: str
    active_plan_kind: str
    active_plan_digest: str
    active_package_digest: str
    resolution_id: str | None
    consumed_reauthorization_digest: str | None
    guard_digest: str


@dataclass(frozen=True, slots=True)
class ResolutionActivationSuccessorPointers:
    """Pointer values a later runtime may use to build the successor guard.

    This is deliberately not a transaction-guard record: no ``updated_at`` or
    successor ``guard_digest`` exists until the caller has separately passed
    authenticity and every fresh runtime gate.
    """

    guard_revision: int
    state: str
    active_plan_kind: str
    active_plan_digest: str
    active_package_digest: str
    resolution_id: str
    consumed_reauthorization_digest: str | None
    previous_guard_digest: str
    commit_started: bool
    commit_started_at: str | None


@dataclass(frozen=True, slots=True)
class ResolutionActivationIdentitySnapshot:
    """Normalized immutable identities for a not-yet-authorized activation."""

    task_instance_id: str
    operation_id: str
    finalize_scope_id: str
    client_request_id: str
    request_digest: str
    lease_id: str
    generation: int
    transaction_epoch: str
    original_plan_digest: str
    original_package_digest: str
    resolution_id: str
    resolution_manifest_digest: str
    resolution_intent_digest: str
    authority_digest: str
    resolution_plan_digest: str
    resolution_package_digest: str
    prepared_workspace_fingerprint: str
    effect_snapshot_digest: str
    reservation_id: str
    expected_guard_cas: ResolutionActivationExpectedGuardCas
    successor_pointers: ResolutionActivationSuccessorPointers
    business_write_count: int
    write_authority_granted: bool


RESOLUTION_ACTIVATION_CURRENT_TARGET_FIELDS = (
    "ordinal",
    "logical_target",
    "state",
    "digest",
)


@dataclass(frozen=True, slots=True)
class ResolutionActivationCurrentTargetObservation:
    """One already-sampled canonical target before resolution activation."""

    ordinal: int
    logical_target: str
    state: str
    digest: str | None


@dataclass(frozen=True, slots=True)
class ResolutionActivationCurrentTargetsSnapshot:
    """Pure proof that all six targets still equal the approved current-before.

    The result binds observations to one validated intent only.  It performs
    no sampling and grants neither guard activation nor business-write
    authority.
    """

    operation_id: str
    resolution_id: str
    resolution_manifest_digest: str
    resolution_intent_digest: str
    targets: tuple[ResolutionActivationCurrentTargetObservation, ...]
    business_write_count: int
    write_authority_granted: bool


@dataclass(frozen=True, slots=True)
class ResolutionActivationWorkspaceEffectSnapshot:
    """Validated caller-supplied workspace/effect evidence for activation.

    The caller remains responsible for obtaining both observations under the
    required state-lock and freshness contract.  This pure result proves only
    typed workspace/fingerprint consistency, complete-journal effect coverage,
    and equality with the immutable activation identity.  It does not evaluate
    the semantic Effect Gate or grant activation/business-write authority.
    """

    operation_id: str
    resolution_id: str
    workspace_head: str
    workspace_fingerprint_digest: str
    workspace_sampled_at: str
    effect_snapshot_digest: str
    effect_journal_revision: int
    effect_journal_digest: str
    effect_journal_entry_count: int
    unresolved_effect_count: int
    covered_effect_ids: tuple[str, ...]
    effect_id: str | None
    effect_contract_digest: str | None
    status: str
    external_identity: str | None
    responsibility: str
    local_writer_live: bool
    terminality: str
    effect_sampled_at: str
    semantic_effect_gate_granted: bool
    business_write_count: int
    write_authority_granted: bool


@dataclass(frozen=True, slots=True)
class ResolutionActivationReservationAccountingSnapshot:
    """Validated structural reservation accounting for one activation.

    The source accounting snapshot has already paired every supplied ledger
    entry with its typed reservation record.  This result binds the exact
    operation-owned entry to the original transaction package and activation
    identity without upgrading that structural evidence into namespace
    completeness, fresh capacity admission, guard activation, or write
    authority.
    """

    task_instance_id: str
    operation_id: str
    resolution_id: str
    reservation_id: str
    reservation_revision: int
    reservation_state: str
    reservation_digest: str
    reserved_bytes: int
    resolution_extra_bytes: int
    ledger_revision: int
    ledger_digest: str
    measurement_id: str
    measurement_digest: str
    measurement_locator: str
    source_ledger_revision: int
    measured_free_bytes: int
    held_total_bytes: int
    namespace_completeness_proven: bool = field(default=False, init=False)
    fresh_capacity_admission_granted: bool = field(default=False, init=False)
    business_write_count: int = field(default=0, init=False)
    write_authority_granted: bool = field(default=False, init=False)


def _require_equal(
    actual: Any,
    expected: Any,
    *,
    label: str,
) -> None:
    if actual != expected:
        raise ContinuationCanonicalJsonError(
            f"resolution activation identity mismatch: {label}"
        )


def _validate_current_target_observation(
    observation: Any,
    *,
    ordinal: int,
    logical_target: str,
) -> ResolutionActivationCurrentTargetObservation:
    label = f"resolution activation current target {ordinal}"
    if not isinstance(observation, Mapping):
        raise ContinuationCanonicalJsonError(f"{label} must be an object")
    _require_exact_fields(
        observation,
        RESOLUTION_ACTIVATION_CURRENT_TARGET_FIELDS,
        label=label,
    )
    if type(observation["ordinal"]) is not int or observation["ordinal"] != ordinal:
        raise ContinuationCanonicalJsonError(f"{label} ordinal is invalid")
    if observation["logical_target"] != logical_target:
        raise ContinuationCanonicalJsonError(f"{label} logical_target is invalid")

    state = observation["state"]
    if not isinstance(state, str) or state not in {"present", "absent"}:
        raise ContinuationCanonicalJsonError(
            f"{label} state must be present or absent"
        )
    if state == "present":
        digest = _require_digest(observation["digest"], label=f"{label} digest")
    else:
        if observation["digest"] is not None:
            raise ContinuationCanonicalJsonError(
                f"{label} absent state requires a null digest"
            )
        digest = None

    return ResolutionActivationCurrentTargetObservation(
        ordinal=ordinal,
        logical_target=logical_target,
        state=state,
        digest=digest,
    )


def validate_resolution_activation_current_target_bindings(
    intent: Mapping[str, Any],
    current_targets: Any,
) -> ResolutionActivationCurrentTargetsSnapshot:
    """Bind six caller-sampled target states to the approved current-before.

    The caller is responsible for obtaining these observations under the
    required state-lock and path-safety contract.  This pure layer only
    validates the exact ordinal/logical-target/state/digest shape and requires
    every observation to equal the intent's frozen ``resolution_current_*``
    image.  Approved resolution-after images are not accepted before the
    activation CAS, and any third state fails closed.
    """

    checked_intent = validate_resolution_intent(intent)
    if not isinstance(current_targets, (list, tuple)) or len(current_targets) != len(
        RESOLUTION_TARGET_LAYOUT
    ):
        raise ContinuationCanonicalJsonError(
            "resolution activation current targets must contain exactly six items"
        )

    normalized: list[ResolutionActivationCurrentTargetObservation] = []
    for ordinal, logical_target in enumerate(RESOLUTION_TARGET_LAYOUT):
        observation = _validate_current_target_observation(
            current_targets[ordinal],
            ordinal=ordinal,
            logical_target=logical_target,
        )
        approved = checked_intent["targets"][ordinal]
        _require_equal(
            observation.state,
            approved["resolution_current_state"],
            label=f"current target {ordinal} state vs approved current-before",
        )
        _require_equal(
            observation.digest,
            approved["resolution_current_digest"],
            label=f"current target {ordinal} digest vs approved current-before",
        )
        normalized.append(observation)

    return ResolutionActivationCurrentTargetsSnapshot(
        operation_id=checked_intent["operation_id"],
        resolution_id=checked_intent["resolution_id"],
        resolution_manifest_digest=checked_intent["resolution_manifest_digest"],
        resolution_intent_digest=checked_intent["resolution_intent_digest"],
        targets=tuple(normalized),
        business_write_count=0,
        write_authority_granted=False,
    )


def validate_resolution_activation_workspace_effect_bindings(
    identity_snapshot: ResolutionActivationIdentitySnapshot,
    workspace_components: Mapping[str, Any],
    workspace_fingerprint: Mapping[str, Any],
    effect_snapshot: Mapping[str, Any],
    *,
    workspace_content_witnesses: Mapping[tuple[str, int, str], bytes],
    effect_journal_projection: Mapping[str, Any],
) -> ResolutionActivationWorkspaceEffectSnapshot:
    """Bind typed workspace/effect evidence to one activation identity.

    ``workspace_components`` and ``effect_journal_projection`` must already be
    complete caller-sampled observations.  This function performs no sampling,
    locking, semantic Effect Gate decision, reservation/ledger verification,
    publication, CAS, or business write.
    """

    if not isinstance(identity_snapshot, ResolutionActivationIdentitySnapshot):
        raise ContinuationCanonicalJsonError(
            "resolution activation identity snapshot is invalid"
        )
    if (
        identity_snapshot.business_write_count != 0
        or identity_snapshot.write_authority_granted is not False
    ):
        raise ContinuationCanonicalJsonError(
            "resolution activation identity snapshot cannot carry write authority"
        )
    _require_digest(
        identity_snapshot.prepared_workspace_fingerprint,
        label="resolution activation identity prepared_workspace_fingerprint",
    )
    _require_digest(
        identity_snapshot.effect_snapshot_digest,
        label="resolution activation identity effect_snapshot_digest",
    )

    checked_components = validate_workspace_components(
        workspace_components,
        content_witnesses=workspace_content_witnesses,
    )
    checked_fingerprint = validate_workspace_fingerprint(workspace_fingerprint)
    expected_fingerprint = build_workspace_fingerprint(checked_components)
    if checked_fingerprint != expected_fingerprint:
        raise ContinuationCanonicalJsonError(
            "resolution activation workspace fingerprint does not match validated components"
        )
    _require_equal(
        checked_fingerprint["fingerprint_digest"],
        identity_snapshot.prepared_workspace_fingerprint,
        label="workspace fingerprint vs activation identity",
    )

    checked_effect = validate_effect_snapshot(
        effect_snapshot,
        journal_projection=effect_journal_projection,
    )
    _require_equal(
        checked_effect["snapshot_digest"],
        identity_snapshot.effect_snapshot_digest,
        label="effect snapshot vs activation identity",
    )

    return ResolutionActivationWorkspaceEffectSnapshot(
        operation_id=identity_snapshot.operation_id,
        resolution_id=identity_snapshot.resolution_id,
        workspace_head=checked_fingerprint["head"],
        workspace_fingerprint_digest=checked_fingerprint["fingerprint_digest"],
        workspace_sampled_at=checked_fingerprint["sampled_at"],
        effect_snapshot_digest=checked_effect["snapshot_digest"],
        effect_journal_revision=checked_effect["effect_journal_revision"],
        effect_journal_digest=checked_effect["effect_journal_digest"],
        effect_journal_entry_count=checked_effect["effect_journal_entry_count"],
        unresolved_effect_count=checked_effect["unresolved_effect_count"],
        covered_effect_ids=tuple(checked_effect["covered_effect_ids"]),
        effect_id=checked_effect["effect_id"],
        effect_contract_digest=checked_effect["effect_contract_digest"],
        status=checked_effect["status"],
        external_identity=checked_effect["external_identity"],
        responsibility=checked_effect["responsibility"],
        local_writer_live=checked_effect["local_writer_live"],
        terminality=checked_effect["terminality"],
        effect_sampled_at=checked_effect["sampled_at"],
        semantic_effect_gate_granted=False,
        business_write_count=0,
        write_authority_granted=False,
    )


def validate_resolution_activation_reservation_accounting_bindings(
    identity_snapshot: ResolutionActivationIdentitySnapshot,
    original_package: Mapping[str, Any],
    accounting_snapshot: CleanReservationLedgerAccountingSnapshot,
) -> ResolutionActivationReservationAccountingSnapshot:
    """Bind clean supplied-record accounting to one activation identity.

    ``accounting_snapshot`` must come from
    :func:`validate_clean_reservation_ledger_accounting`.  This pure layer
    rechecks the frozen snapshot shape and exact operation-owned reservation
    identity, including the original package's storage charge.  It performs no
    sampling, namespace scan, path resolution, locking, I/O, capacity
    admission, publication, CAS, authenticity decision, or business write.
    """

    if not isinstance(identity_snapshot, ResolutionActivationIdentitySnapshot):
        raise ContinuationCanonicalJsonError(
            "resolution activation identity snapshot is invalid"
        )
    if (
        identity_snapshot.business_write_count != 0
        or identity_snapshot.write_authority_granted is not False
    ):
        raise ContinuationCanonicalJsonError(
            "resolution activation identity snapshot cannot carry write authority"
        )
    if not isinstance(accounting_snapshot, CleanReservationLedgerAccountingSnapshot):
        raise ContinuationCanonicalJsonError(
            "resolution activation reservation accounting snapshot is invalid"
        )
    if (
        accounting_snapshot.namespace_completeness_proven is not False
        or accounting_snapshot.fresh_capacity_admission_granted is not False
        or accounting_snapshot.write_authority_granted is not False
    ):
        raise ContinuationCanonicalJsonError(
            "resolution activation reservation accounting cannot carry authority"
        )

    checked_original = validate_transaction_package(original_package)
    original_identity_bindings = {
        "task_instance_id": identity_snapshot.task_instance_id,
        "operation_id": identity_snapshot.operation_id,
        "finalize_scope_id": identity_snapshot.finalize_scope_id,
        "client_request_id": identity_snapshot.client_request_id,
        "request_digest": identity_snapshot.request_digest,
        "lease_id": identity_snapshot.lease_id,
        "generation": identity_snapshot.generation,
        "transaction_epoch": identity_snapshot.transaction_epoch,
        "original_plan_digest": identity_snapshot.original_plan_digest,
        "package_digest": identity_snapshot.original_package_digest,
        "reservation_id": identity_snapshot.reservation_id,
    }
    for field_name, expected in original_identity_bindings.items():
        _require_equal(
            checked_original[field_name],
            expected,
            label=f"original package {field_name} vs activation identity",
        )

    _require_equal(
        accounting_snapshot.task_instance_id,
        identity_snapshot.task_instance_id,
        label="reservation accounting task_instance_id",
    )
    if type(accounting_snapshot.ledger_revision) is not int or accounting_snapshot.ledger_revision < 1:
        raise ContinuationCanonicalJsonError(
            "resolution activation reservation ledger_revision is invalid"
        )
    if (
        type(accounting_snapshot.source_ledger_revision) is not int
        or accounting_snapshot.source_ledger_revision < 0
        or accounting_snapshot.source_ledger_revision
        >= accounting_snapshot.ledger_revision
    ):
        raise ContinuationCanonicalJsonError(
            "resolution activation reservation source ledger revision is invalid"
        )
    for label, value in (
        ("ledger_digest", accounting_snapshot.ledger_digest),
        ("measurement_digest", accounting_snapshot.measurement_digest),
    ):
        _require_digest(value, label=f"resolution activation reservation {label}")
    for label, value in (
        ("measured_free_bytes", accounting_snapshot.measured_free_bytes),
        ("held_total_bytes", accounting_snapshot.held_total_bytes),
    ):
        if type(value) is not int or value < 0:
            raise ContinuationCanonicalJsonError(
                f"resolution activation reservation {label} is invalid"
            )
    expected_measurement_locator = (
        f"storage-measurements/{accounting_snapshot.measurement_id}.json"
    )
    _require_equal(
        accounting_snapshot.measurement_locator,
        expected_measurement_locator,
        label="reservation accounting measurement locator",
    )

    if not isinstance(accounting_snapshot.entries, tuple):
        raise ContinuationCanonicalJsonError(
            "resolution activation reservation entries must be a tuple"
        )
    seen: set[str] = set()
    own_entries: list[ReservationAccountingEntrySnapshot] = []
    calculated_total = 0
    for entry in accounting_snapshot.entries:
        if not isinstance(entry, ReservationAccountingEntrySnapshot):
            raise ContinuationCanonicalJsonError(
                "resolution activation reservation entry is invalid"
            )
        if entry.reservation_id in seen:
            raise ContinuationCanonicalJsonError(
                "resolution activation reservation entries repeat an identity"
            )
        seen.add(entry.reservation_id)
        if entry.state not in CHARGEABLE_RESERVATION_STATES:
            raise ContinuationCanonicalJsonError(
                "resolution activation reservation entry state is invalid"
            )
        if type(entry.reservation_revision) is not int or entry.reservation_revision < 1:
            raise ContinuationCanonicalJsonError(
                "resolution activation reservation revision is invalid"
            )
        _require_digest(
            entry.reservation_digest,
            label="resolution activation reservation digest",
        )
        for label, value in (
            ("reserved_bytes", entry.reserved_bytes),
            ("resolution_extra_bytes", entry.resolution_extra_bytes),
            ("generation", entry.generation),
        ):
            if type(value) is not int or value < 0:
                raise ContinuationCanonicalJsonError(
                    f"resolution activation reservation {label} is invalid"
                )
        calculated_total += entry.reserved_bytes + entry.resolution_extra_bytes
        if entry.reservation_id == identity_snapshot.reservation_id:
            own_entries.append(entry)

    if calculated_total != accounting_snapshot.held_total_bytes:
        raise ContinuationCanonicalJsonError(
            "resolution activation reservation held total is inconsistent"
        )
    if len(own_entries) != 1:
        raise ContinuationCanonicalJsonError(
            "resolution activation requires exactly one own reservation entry"
        )
    own_entry = own_entries[0]
    if own_entry.state != "operation_owned":
        raise ContinuationCanonicalJsonError(
            "resolution activation requires an operation-owned reservation"
        )
    own_identity_bindings = {
        "reservation_id": identity_snapshot.reservation_id,
        "operation_id": identity_snapshot.operation_id,
        "client_request_id": identity_snapshot.client_request_id,
        "lease_id": identity_snapshot.lease_id,
        "generation": identity_snapshot.generation,
    }
    for field_name, expected in own_identity_bindings.items():
        _require_equal(
            getattr(own_entry, field_name),
            expected,
            label=f"own reservation {field_name}",
        )
    _require_equal(
        own_entry.reserved_bytes,
        checked_original["storage_reservation_bytes"],
        label="own reservation reserved_bytes vs original package",
    )

    return ResolutionActivationReservationAccountingSnapshot(
        task_instance_id=identity_snapshot.task_instance_id,
        operation_id=identity_snapshot.operation_id,
        resolution_id=identity_snapshot.resolution_id,
        reservation_id=own_entry.reservation_id,
        reservation_revision=own_entry.reservation_revision,
        reservation_state=own_entry.state,
        reservation_digest=own_entry.reservation_digest,
        reserved_bytes=own_entry.reserved_bytes,
        resolution_extra_bytes=own_entry.resolution_extra_bytes,
        ledger_revision=accounting_snapshot.ledger_revision,
        ledger_digest=accounting_snapshot.ledger_digest,
        measurement_id=accounting_snapshot.measurement_id,
        measurement_digest=accounting_snapshot.measurement_digest,
        measurement_locator=accounting_snapshot.measurement_locator,
        source_ledger_revision=accounting_snapshot.source_ledger_revision,
        measured_free_bytes=accounting_snapshot.measured_free_bytes,
        held_total_bytes=accounting_snapshot.held_total_bytes,
    )


def validate_resolution_activation_identity_bindings(
    original_package: Mapping[str, Any],
    current_guard: Mapping[str, Any],
    intent: Mapping[str, Any],
    authority: Mapping[str, Any],
    plan: Mapping[str, Any],
    resolution_package: Mapping[str, Any],
) -> ResolutionActivationIdentitySnapshot:
    """Validate the immutable identity layer for first resolution activation.

    A successful return proves only structural/canonical equality and freezes
    the guard compare/successor pointer values.  It never means the authority
    is authentic, the evidence is fresh, a candidate was published, or a
    caller may activate the guard or write business targets.
    """

    checked_original = validate_transaction_package(original_package)

    expected_operation_id = deterministic_operation_id(
        task_instance_id=checked_original["task_instance_id"],
        lease_id=checked_original["lease_id"],
        generation=checked_original["generation"],
        client_request_id=checked_original["client_request_id"],
    )
    _require_equal(
        checked_original["operation_id"],
        expected_operation_id,
        label="original package deterministic operation_id",
    )
    expected_finalize_scope_id = deterministic_finalize_scope_id(
        task_instance_id=checked_original["task_instance_id"],
        lease_id=checked_original["lease_id"],
        generation=checked_original["generation"],
    )
    _require_equal(
        checked_original["finalize_scope_id"],
        expected_finalize_scope_id,
        label="original package deterministic finalize_scope_id",
    )

    checked_guard = validate_transaction_guard(current_guard)
    if checked_guard["state"] != "resolution_candidate":
        raise ContinuationCanonicalJsonError(
            "resolution activation requires a resolution_candidate guard"
        )
    if (
        checked_guard["active_plan_kind"] != "original"
        or checked_guard["resolution_id"] is not None
        or checked_guard["consumed_reauthorization_digest"] is not None
    ):
        raise ContinuationCanonicalJsonError(
            "resolution candidate must preserve the unactivated original pointer"
        )

    original_guard_bindings = {
        "operation_id": checked_original["operation_id"],
        "finalize_scope_id": checked_original["finalize_scope_id"],
        "client_request_id": checked_original["client_request_id"],
        "lease_id": checked_original["lease_id"],
        "generation": checked_original["generation"],
        "transaction_epoch": checked_original["transaction_epoch"],
        "active_plan_digest": checked_original["original_plan_digest"],
        "active_package_digest": checked_original["package_digest"],
    }
    for field, expected in original_guard_bindings.items():
        _require_equal(
            checked_guard[field],
            expected,
            label=f"current guard {field} vs original package",
        )

    checked_intent = validate_resolution_intent(intent)
    checked_authority = validate_resolution_authority_intent_binding(
        authority,
        checked_intent,
    )
    checked_plan = validate_resolution_plan_bindings(
        plan,
        checked_intent,
        checked_authority,
    )
    checked_resolution_package = validate_resolution_package_bindings(
        resolution_package,
        checked_intent,
        checked_authority,
        checked_plan,
        task_instance_id=checked_original["task_instance_id"],
        operation_id=checked_original["operation_id"],
        lease_id=checked_original["lease_id"],
        generation=checked_original["generation"],
        transaction_epoch=checked_original["transaction_epoch"],
        prepared_workspace_fingerprint=checked_authority[
            "workspace_fingerprint"
        ],
        effect_snapshot_digest=checked_authority["effect_snapshot_digest"],
        reservation_id=checked_original["reservation_id"],
    )

    authority_bindings = {
        "task_instance_id": checked_original["task_instance_id"],
        "operation_id": checked_original["operation_id"],
        "lease_id": checked_original["lease_id"],
        "generation": checked_original["generation"],
        "transaction_epoch": checked_original["transaction_epoch"],
        "original_request_digest": checked_original["request_digest"],
        "original_plan_digest": checked_original["original_plan_digest"],
        "active_plan_digest": checked_guard["active_plan_digest"],
        "guard_revision": checked_guard["guard_revision"],
    }
    for field, expected in authority_bindings.items():
        _require_equal(
            checked_authority[field],
            expected,
            label=f"structural authority {field}",
        )

    expected_guard_cas = ResolutionActivationExpectedGuardCas(
        operation_id=checked_guard["operation_id"],
        transaction_epoch=checked_guard["transaction_epoch"],
        guard_revision=checked_guard["guard_revision"],
        state=checked_guard["state"],
        active_plan_kind=checked_guard["active_plan_kind"],
        active_plan_digest=checked_guard["active_plan_digest"],
        active_package_digest=checked_guard["active_package_digest"],
        resolution_id=checked_guard["resolution_id"],
        consumed_reauthorization_digest=checked_guard[
            "consumed_reauthorization_digest"
        ],
        guard_digest=checked_guard["guard_digest"],
    )
    successor_pointers = ResolutionActivationSuccessorPointers(
        guard_revision=checked_guard["guard_revision"] + 1,
        state="resolution_prepared",
        active_plan_kind="resolution",
        active_plan_digest=checked_plan["resolution_plan_digest"],
        active_package_digest=checked_resolution_package["package_digest"],
        resolution_id=checked_intent["resolution_id"],
        consumed_reauthorization_digest=None,
        previous_guard_digest=checked_guard["guard_digest"],
        commit_started=checked_guard["commit_started"],
        commit_started_at=checked_guard["commit_started_at"],
    )

    return ResolutionActivationIdentitySnapshot(
        task_instance_id=checked_original["task_instance_id"],
        operation_id=checked_original["operation_id"],
        finalize_scope_id=checked_original["finalize_scope_id"],
        client_request_id=checked_original["client_request_id"],
        request_digest=checked_original["request_digest"],
        lease_id=checked_original["lease_id"],
        generation=checked_original["generation"],
        transaction_epoch=checked_original["transaction_epoch"],
        original_plan_digest=checked_original["original_plan_digest"],
        original_package_digest=checked_original["package_digest"],
        resolution_id=checked_intent["resolution_id"],
        resolution_manifest_digest=checked_intent[
            "resolution_manifest_digest"
        ],
        resolution_intent_digest=checked_intent["resolution_intent_digest"],
        authority_digest=checked_authority["authority_digest"],
        resolution_plan_digest=checked_plan["resolution_plan_digest"],
        resolution_package_digest=checked_resolution_package["package_digest"],
        prepared_workspace_fingerprint=checked_resolution_package[
            "prepared_workspace_fingerprint"
        ],
        effect_snapshot_digest=checked_resolution_package[
            "effect_snapshot_digest"
        ],
        reservation_id=checked_resolution_package["reservation_id"],
        expected_guard_cas=expected_guard_cas,
        successor_pointers=successor_pointers,
        business_write_count=0,
        write_authority_granted=False,
    )


__all__ = [
    "RESOLUTION_ACTIVATION_CURRENT_TARGET_FIELDS",
    "ResolutionActivationCurrentTargetObservation",
    "ResolutionActivationCurrentTargetsSnapshot",
    "ResolutionActivationExpectedGuardCas",
    "ResolutionActivationIdentitySnapshot",
    "ResolutionActivationReservationAccountingSnapshot",
    "ResolutionActivationSuccessorPointers",
    "ResolutionActivationWorkspaceEffectSnapshot",
    "validate_resolution_activation_current_target_bindings",
    "validate_resolution_activation_identity_bindings",
    "validate_resolution_activation_reservation_accounting_bindings",
    "validate_resolution_activation_workspace_effect_bindings",
]

