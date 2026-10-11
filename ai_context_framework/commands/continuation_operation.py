"""Continuation operation query and bounded terminal-recovery commands.

The recovery command module remains the compatibility facade and injects its
current exact-record reader, lock and recovery seams on every invocation.
This preserves existing fault-injection seams without importing that facade
back into this module.
"""

from __future__ import annotations

import argparse
import hmac
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

from ai_context_framework import (
    continuation_execution,
    continuation_legacy_writer,
    continuation_owner_context,
    continuation_recovery,
    continuation_transaction,
)
from ai_context_framework.json_contract import json_enabled, print_json, set_result_payload
from ai_context_framework.sensitive_data import sanitize_public_payload


ContinuationFactory = Callable[[], Any]
QueryRecord = Callable[..., dict[str, Any] | None]
TaskLock = Callable[[Any, Path], Any]
DirectLookupOperation = Callable[[Path, str], dict[str, Any]]
RecoverTerminalOwnGuard = Callable[..., dict[str, Any]]
RecoverOriginalGuardToPrepared = Callable[..., dict[str, Any]]
LockedInitialGuardRecoveryContext = Callable[..., Any]
CollectInitialGuardDurableProofs = Callable[[Any], tuple[Any, Any]]
SampleCurrentWorkspace = Callable[..., Any]
VerifyLegacyWriterAdmission = Callable[[Path, Path], Any]


@dataclass(frozen=True)
class _InitialGuardRuntimeEvidence:
    """Fresh non-durable facts used by one same-lock Protocol §3.1 decision."""

    owner_status: str
    observation_status: str
    verified_proofs: tuple[str, ...]
    workspace_observation: dict[str, Any]
    effect_observation: dict[str, Any] | None
    current_generation: int | None
    lease_state: str
    credential_authenticated: bool
    reservation_state: str
    warnings: tuple[str, ...]


def _operation_query_result(command: str) -> dict[str, Any]:
    """Build the frozen public envelope before doing any fallible lookup."""
    return {
        "schema_version": "acf.continuation.operation-result.v1",
        "command": command, "ok": True, "error_code": None, "exit_code": 0,
        "call_disposition": "queried", "formal_operation_created": False,
        "operation_existence": "unknown", "routing": "no_action",
        "review_required": False,
        "operation": {
            "operation_id": None, "client_request_id": None, "request_digest": None,
            "operation_state": "none", "active_plan_kind": None,
            "active_plan_digest": None, "resolution_id": None,
        },
        "historical_result": {
            "terminal_outcome": None, "business_committed": False,
            "domain_outcome": None, "receipt_digest": None,
        },
        "transaction": {
            "guard_state": "none", "requires_recovery": False,
            "guard_operation_id": None, "guard_revision": None,
            "transaction_integrity": "not_applicable",
        },
        "workspace_observation": {
            "stability": "unavailable", "prepared_fingerprint": None,
            "current_fingerprint": None, "review_required": False,
        },
        "cleanup": {
            "state": "not_required", "revision": 0, "warning": None,
            "index_state": "not_required", "handoff_state": "not_required",
            "reservation_state": "not_required",
        },
        "current_observation": {"generation": None, "lease_state": "unknown"},
        "authorization": {
            "state": "unavailable", "credential_authenticated": False,
            "write_authority_granted": False,
        },
        "changed_files": [], "runtime_changed_files": [],
        "planned_runtime_changes": [], "warnings": [], "next_actions": [],
    }


def _project_initial_guard_effect_observation(
    core,
    paths: Mapping[str, Path],
    control: Mapping[str, Any],
    package: Mapping[str, Any],
    *,
    sampled_at: str,
    physical_execution: Mapping[str, Any],
) -> tuple[dict[str, Any], bool, bool, tuple[str, ...]]:
    """Translate the bounded current ACF journal into the frozen v2 projection.

    The projection is deliberately conservative.  A local active effect that
    lacks an exact physical-process observation remains unsafe, while an
    external effect must retain its durable external identity.  The package's
    frozen contract digest is used for this operation-wide observation; the
    command never invents a replacement contract or grants Effect authority.
    """

    journal = core._load_effect_journal(paths, control)
    effects = journal["effects"]
    probes = {
        probe.get("effect_id"): probe
        for probe in physical_execution.get("probes", [])
        if isinstance(probe, Mapping) and isinstance(probe.get("effect_id"), str)
    }
    status_map = {
        "prepared": "prepared",
        "active": "submitted",
        "completed": "acknowledged",
        "failed": "failed",
        "unknown": "unknown",
    }
    entries: list[dict[str, Any]] = []
    incomplete = physical_execution.get("state") == "invalid"
    warnings: list[str] = []
    if incomplete:
        warnings.append("physical_execution_evidence_invalid")
    for effect in effects:
        status = status_map[str(effect["status"])]
        external_identity = effect["external_id"]
        terminal = effect["status"] in {"completed", "failed"}
        if terminal:
            responsibility = "none"
            local_writer_live = False
            terminality = "terminal"
        elif effect["status"] == "unknown":
            responsibility = "unknown"
            local_writer_live = False
            terminality = "unknown"
            incomplete = True
            warnings.append("effect_observation_unknown")
        elif effect["kind"] == continuation_execution.PHYSICAL_EXECUTION_EFFECT_KIND:
            responsibility = "current_owner"
            terminality = "nonterminal"
            probe = probes.get(effect["effect_id"])
            if not isinstance(probe, Mapping):
                local_writer_live = False
                incomplete = True
                warnings.append("physical_execution_evidence_missing")
            else:
                local_writer_live = probe.get("live") is True
                if probe.get("status") in {"invalid", "unverifiable"}:
                    incomplete = True
                    warnings.append("physical_execution_evidence_unknown")
        elif external_identity is not None:
            responsibility = "external_system"
            local_writer_live = False
            terminality = "nonterminal"
        else:
            responsibility = "current_owner"
            terminality = "nonterminal"
            # Prepared means the external/local submission boundary has not
            # been crossed.  An active local effect without a durable process
            # identity cannot prove writer exclusion.
            local_writer_live = effect["status"] == "active"
            if local_writer_live:
                warnings.append("local_effect_writer_unresolved")
        entries.append({
            "effect_id": effect["effect_id"],
            "effect_contract_digest": package["effect_contract_digest"],
            "status": status,
            "external_identity": external_identity,
            "responsibility": responsibility,
            "local_writer_live": local_writer_live,
            "terminality": terminality,
        })

    revision = max(
        (
            int(effect["last_generation"])
            for effect in effects
            if isinstance(effect.get("last_generation"), int)
            and not isinstance(effect.get("last_generation"), bool)
        ),
        default=0,
    )
    projection = continuation_transaction.build_effect_journal_projection(
        revision,
        entries,
    )
    snapshot = continuation_transaction.build_effect_snapshot(
        projection,
        sampled_at=sampled_at,
    )
    continuation_transaction.validate_effect_snapshot(
        snapshot,
        journal_projection=projection,
    )
    if (
        snapshot["status"] == "unknown"
        or snapshot["responsibility"] == "unknown"
        or snapshot["terminality"] == "unknown"
        or snapshot["local_writer_live"] is True
        or (
            snapshot["responsibility"] == "external_system"
            and snapshot["external_identity"] is None
        )
    ):
        incomplete = True
    review_required = (
        snapshot["snapshot_digest"] != package["effect_snapshot_digest"]
        or snapshot["local_writer_live"] is True
        or (
            snapshot["unresolved_effect_count"] > 0
            and snapshot["external_identity"] is None
        )
    )
    return snapshot, not incomplete, review_required, tuple(dict.fromkeys(warnings))


def _observe_initial_guard_owner(
    core,
    paths: Mapping[str, Path],
    control: Mapping[str, Any],
    package: Mapping[str, Any],
    *,
    root: Path,
) -> tuple[str, int | None, str, bool, tuple[str, ...]]:
    """Classify the original owner as fresh-valid, known-invalid, or unknown."""

    snapshot = core._lease_snapshot(paths, control)
    state = snapshot.get("state")
    raw_lease = snapshot.get("lease")
    current_generation = control.get("generation")
    if isinstance(raw_lease, Mapping) and isinstance(raw_lease.get("generation"), int):
        current_generation = int(raw_lease["generation"])
    if not isinstance(current_generation, int) or isinstance(current_generation, bool):
        current_generation = None
    lease_state = (
        "stale"
        if state == "active" and snapshot.get("liveness") == "stale"
        else "active"
        if state == "active"
        else "absent"
        if state in {"absent", "expired"}
        else "unknown"
    )
    warnings: list[str] = []
    package_generation = package["generation"]
    if control.get("task_id") != package["task_id"]:
        return "unknown", current_generation, lease_state, False, (
            "owner_task_identity_drift",
        )
    control_generation = control.get("generation")
    if (
        isinstance(control_generation, bool)
        or not isinstance(control_generation, int)
        or control_generation < package_generation
    ):
        return "unknown", current_generation, lease_state, False, (
            "owner_generation_drift",
        )
    if state == "invalid":
        return "unknown", current_generation, "unknown", False, (
            "owner_lease_evidence_invalid",
        )
    if state in {"absent", "expired"}:
        return "invalid", current_generation, "absent", False, ()
    if not isinstance(raw_lease, Mapping):
        return "unknown", current_generation, lease_state, False, (
            "owner_lease_evidence_missing",
        )
    exact_identity = (
        raw_lease.get("lease_id") == package["lease_id"]
        and raw_lease.get("generation") == package_generation
    )
    if not exact_identity:
        return "unknown", current_generation, lease_state, False, (
            "owner_lease_identity_drift",
        )
    if control_generation != package_generation:
        return "unknown", current_generation, lease_state, False, (
            "owner_generation_drift",
        )
    if state == "expired" or snapshot.get("liveness") == "stale":
        return "invalid", current_generation, "absent" if state == "expired" else "stale", False, ()
    if snapshot.get("liveness") == "legacy_unknown":
        return "unknown", current_generation, lease_state, False, (
            "owner_liveness_unknown",
        )
    verifier = raw_lease.get("fence_token_hash")
    if not isinstance(verifier, str):
        return "unknown", current_generation, lease_state, False, (
            "owner_credential_verifier_missing",
        )
    if not hmac.compare_digest(verifier, package["credential_verifier_digest"]):
        return "invalid", current_generation, lease_state, False, (
            "owner_credential_rotated",
        )
    cleanup_source = package["cleanup_intent_source"]
    expected_runner = cleanup_source.get("runner_id")
    if expected_runner is not None and raw_lease.get("runner_id") != expected_runner:
        return "unknown", current_generation, lease_state, False, (
            "owner_runner_identity_drift",
        )
    transport = continuation_owner_context.inspect_owner_context_transport(
        Path(paths["directory"]),
        workspace_root=root,
        task_id=str(package["task_id"]),
        lease_id=str(package["lease_id"]),
        generation=int(package_generation),
        runner_id=str(raw_lease["runner_id"]),
        credential_verifier=verifier,
    )
    if transport.get("state") != "current":
        warnings.append("owner_capability_invalid")
        return "invalid", current_generation, lease_state, False, tuple(warnings)
    expected_context = cleanup_source.get("owner_context_id")
    if expected_context is not None and transport.get("context_id") != expected_context:
        return "unknown", current_generation, lease_state, False, (
            "owner_context_identity_drift",
        )
    return "valid", current_generation, lease_state, True, ()


def _collect_initial_guard_runtime_evidence(
    core,
    locked,
    *,
    sample_current_workspace: SampleCurrentWorkspace,
    verify_legacy_writer_admission: VerifyLegacyWriterAdmission,
) -> _InitialGuardRuntimeEvidence:
    """Collect the fresh outer proofs that the durable-prefix helper omits."""

    package = continuation_transaction.validate_transaction_package(
        locked.snapshot.package
    )
    paths = core._paths(locked.root, package["task_id"])
    runtime_root = Path(paths["directory"])
    prepared = package["prepared_workspace_fingerprint"]
    workspace_observation = {
        "stability": "unavailable",
        "prepared_fingerprint": prepared,
        "current_fingerprint": None,
        "review_required": True,
    }
    warnings: list[str] = []
    verified: list[str] = []
    owner_status = "unknown"
    current_generation: int | None = None
    lease_state = "unknown"
    credential_authenticated = False
    reservation_state = "not_required"
    effect_observation: dict[str, Any] | None = None
    observation_status = "unknown"
    try:
        if runtime_root.resolve() != locked.runtime_root.resolve():
            raise continuation_transaction.ContinuationCanonicalJsonError(
                "runtime root changed during initial guard recovery"
            )
        control = core._load_control(paths, Path(locked.root))
        (
            owner_status,
            current_generation,
            lease_state,
            credential_authenticated,
            owner_warnings,
        ) = _observe_initial_guard_owner(
            core,
            paths,
            control,
            package,
            root=Path(locked.root),
        )
        warnings.extend(owner_warnings)
        physical_execution = core._physical_execution_snapshot(
            paths,
            control,
            generation=package["generation"],
        )
        probes = physical_execution.get("probes", [])
        writer_excluded = (
            physical_execution.get("state") != "invalid"
            and physical_execution.get("live") is False
            and all(
                isinstance(probe, Mapping)
                and probe.get("status") not in {"invalid", "unverifiable"}
                for probe in probes
            )
        )
        sampled_at = core._iso()
        workspace_known = False
        workspace_review = True
        try:
            workspace = sample_current_workspace(
                Path(locked.root),
                sampled_at=sampled_at,
            )
            current_fingerprint = workspace.workspace_fingerprint
            workspace_review = (
                workspace.head != package["expected_head"]
                or current_fingerprint != prepared
                or workspace.workspace_snapshot_digest
                != package["prepared_workspace_snapshot_digest"]
            )
            workspace_observation = {
                "stability": "stable",
                "prepared_fingerprint": prepared,
                "current_fingerprint": current_fingerprint,
                "review_required": workspace_review,
            }
            workspace_known = True
        except Exception as exc:
            reason = getattr(exc, "reason", None)
            workspace_observation["stability"] = (
                "changed_during_sample"
                if reason == "changed_during_sample"
                else "unavailable"
            )
            warnings.append("workspace_observation_unavailable")

        effect_known = False
        effect_review = True
        try:
            (
                effect_observation,
                effect_known,
                effect_review,
                effect_warnings,
            ) = _project_initial_guard_effect_observation(
                core,
                paths,
                control,
                package,
                sampled_at=sampled_at,
                physical_execution=physical_execution,
            )
            warnings.extend(effect_warnings)
            if effect_observation["local_writer_live"] is True:
                writer_excluded = False
        except Exception:
            warnings.append("effect_observation_unavailable")

        if writer_excluded:
            verified.append("concurrent_writer_excluded")
        else:
            warnings.append("concurrent_writer_not_excluded")

        if workspace_known and effect_known:
            verified.extend((
                "workspace_head_effect",
                "fresh_workspace_effect_observation",
            ))
            observation_status = (
                "review" if workspace_review or effect_review else "clean"
            )
        if owner_status == "valid":
            verified.append("owner_capability_credential_lease_generation")
        if owner_status in {"valid", "invalid"}:
            verified.append("current_owner_capability_credential_status")

        try:
            reservation_state = (
                continuation_transaction.observe_terminal_reservation_responsibility(
                    runtime_root,
                    package,
                )
            )
        except Exception:
            warnings.append("storage_reservation_evidence_unavailable")
        targets_safe = all(
            target["classification"] == "canonical_state"
            and target["path_safety"] == "allowlisted"
            for target in package["targets"]
        )
        storage_and_classification_known = (
            reservation_state == "operation_owned"
            and targets_safe
            and package["durability_level"] in {"P", "R"}
        )
        if locked.plan.prefix_kind == "branch1_needs_fresh_gates":
            if storage_and_classification_known:
                legacy_admission = verify_legacy_writer_admission(
                    Path(locked.root),
                    runtime_root,
                )
                warnings.extend(legacy_admission.warnings)
                if legacy_admission.admitted:
                    verified.extend(legacy_admission.verified_proofs)
                else:
                    observation_status = "unknown"
            else:
                observation_status = "unknown"
                warnings.append("classification_storage_legacy_unproven")
        if not writer_excluded:
            observation_status = "unknown"
    except Exception:
        warnings.append("initial_guard_runtime_evidence_incomplete")

    return _InitialGuardRuntimeEvidence(
        owner_status=owner_status,
        observation_status=observation_status,
        verified_proofs=tuple(dict.fromkeys(verified)),
        workspace_observation=workspace_observation,
        effect_observation=effect_observation,
        current_generation=current_generation,
        lease_state=lease_state,
        credential_authenticated=credential_authenticated,
        reservation_state=reservation_state,
        warnings=tuple(dict.fromkeys(warnings)),
    )


def _apply_initial_guard_runtime_evidence(
    result: dict[str, Any],
    evidence: _InitialGuardRuntimeEvidence,
) -> None:
    result["workspace_observation"] = dict(evidence.workspace_observation)
    if evidence.effect_observation is not None:
        result["effect_observation"] = dict(evidence.effect_observation)
    else:
        result.pop("effect_observation", None)
    result["current_observation"] = {
        "generation": evidence.current_generation,
        "lease_state": evidence.lease_state,
    }
    result["authorization"] = {
        "state": "transaction_restricted",
        "credential_authenticated": evidence.credential_authenticated,
        "write_authority_granted": False,
    }
    result["cleanup"]["reservation_state"] = evidence.reservation_state
    for warning in evidence.warnings:
        if warning not in result["warnings"]:
            result["warnings"].append(warning)


def _emit_operation_result(args: argparse.Namespace, result: dict[str, Any]) -> int:
    """Emit one schema-shaped operation result without exposing credentials."""

    # The legacy emitter redacts the entire "authorization" object by key.
    # This typed object contains only enums/booleans, never a credential.
    authorization = result.pop("authorization")
    result = sanitize_public_payload(result)
    assert isinstance(result, dict)
    result["authorization"] = authorization
    set_result_payload(args, result)
    if json_enabled(args):
        print_json(result)
    else:
        print(
            f"{result['operation_existence']}: "
            f"{result['operation']['operation_state']} ({result['routing']})"
        )
        if result["error_code"]:
            print(result["error_code"])
        for action in result["next_actions"]:
            print(f"next_action: {action}")
    return result["exit_code"]

class _OperationQueryCorrupt(RuntimeError):
    """Known operation history exists, but its bound responsibility is corrupt."""

def _reset_operation_query_to_unknown(result: dict[str, Any]) -> None:
    """Remove partially observed history before reporting lookup incompleteness."""

    result["operation_existence"] = "unknown"
    result["operation"].update({
        "request_digest": None,
        "operation_state": "none",
        "active_plan_kind": None,
        "active_plan_digest": None,
        "resolution_id": None,
    })
    result["historical_result"] = {
        "terminal_outcome": None,
        "business_committed": False,
        "domain_outcome": None,
        "receipt_digest": None,
    }
    result["transaction"] = {
        "guard_state": "none",
        "requires_recovery": False,
        "guard_operation_id": None,
        "guard_revision": None,
        "transaction_integrity": "not_applicable",
    }
    result["workspace_observation"] = {
        "stability": "unavailable",
        "prepared_fingerprint": None,
        "current_fingerprint": None,
        "review_required": False,
    }
    result["cleanup"] = {
        "state": "not_required",
        "revision": 0,
        "warning": None,
        "index_state": "not_required",
        "handoff_state": "not_required",
        "reservation_state": "not_required",
    }
    result["authorization"] = {
        "state": "unavailable",
        "credential_authenticated": False,
        "write_authority_granted": False,
    }

def _query_bound_record(
    runtime_root: Path,
    locator: str,
    validator,
    *,
    query_record: QueryRecord,
    corruption_code: str,
) -> dict[str, Any] | None:
    """Read evidence after exact operation identity is already authoritative."""

    transaction = continuation_transaction
    try:
        return query_record(runtime_root, locator, validator)
    except (
        transaction.ContinuationLookupIncomplete,
        transaction.ContinuationCasConflict,
        transaction.ContinuationImmutableConflict,
        transaction.ContinuationCanonicalJsonError,
        transaction.ContinuationRequestInvalid,
    ) as exc:
        raise _OperationQueryCorrupt(corruption_code) from exc

def _validate_query_mapping(record: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(record, Mapping):
        raise continuation_transaction.ContinuationCanonicalJsonError(
            "query evidence must be an object"
        )
    return dict(record)

def _require_clean_query_lookup_authority(
    runtime_root: Path,
    *,
    query_record: QueryRecord,
) -> dict[str, Any]:
    """Prove exact absence from one clean authority snapshot under the task lock."""

    transaction = continuation_transaction
    authority_path = transaction._resolve_runtime_locator(
        runtime_root,
        "lookup-authority.json",
    )
    authority = query_record(
        runtime_root,
        "lookup-authority.json",
        transaction.validate_lookup_authority,
    )
    if authority is None:
        raise transaction.ContinuationLookupIncomplete(
            "lookup authority is missing",
            path=authority_path,
        )
    if authority["state"] != "clean" or authority["pending"] is not None:
        raise transaction.ContinuationLookupIncomplete(
            "lookup authority has an incomplete publication",
            path=authority_path,
        )
    try:
        transaction.verify_lookup_guard_cancellation_chain(runtime_root, authority)
    except (
        transaction.ContinuationLookupIncomplete,
        transaction.ContinuationCasConflict,
        transaction.ContinuationCanonicalJsonError,
    ) as exc:
        raise transaction.ContinuationLookupIncomplete(
            "lookup authority guard cancellation evidence is corrupt",
            path=authority_path,
        ) from exc
    return authority

def _apply_query_guard_observation(
    result: dict[str, Any], guard: Mapping[str, Any]
) -> None:
    result["transaction"].update({
        "guard_state": guard["state"],
        "guard_operation_id": guard["operation_id"],
        "guard_revision": guard["guard_revision"],
    })
    if guard["state"] in {
        "needs_workspace_review",
        "needs_review",
        "resolution_candidate",
        "resolution_prepared",
        "resolution_committing",
    }:
        result["review_required"] = True
    elif guard["state"] == "needs_recovery":
        result["transaction"]["requires_recovery"] = True

def _observe_operation_query(
    runtime_root: Path,
    lookup: Mapping[str, Any],
    result: dict[str, Any],
    *,
    query_record: QueryRecord,
    request_envelope: Mapping[str, Any] | None = None,
) -> None:
    """Keep historical authority separate from bounded current responsibility."""
    transaction = continuation_transaction
    operation = result["operation"]
    operation_id = lookup["operation_id"]
    receipt = lookup["terminal_receipt"]
    marker = lookup["candidate_marker"]
    result["operation_existence"] = "present"
    operation["operation_id"] = operation_id
    if receipt is not None:
        result["historical_result"] = {
            field: receipt[field] for field in result["historical_result"]
        }
        operation.update({
            "client_request_id": receipt["client_request_id"],
            "request_digest": receipt["request_digest"],
            "operation_state": receipt["terminal_outcome"],
            "active_plan_kind": receipt["effective_plan_kind"],
            "active_plan_digest": receipt["effective_plan_digest"],
            "resolution_id": receipt["resolution_id"],
        })
        result["authorization"]["state"] = "historical_only"
    else:
        # A marker proves existence, but never proves a live guard or authority.
        operation["operation_state"] = "candidate_published"
        package = _query_bound_record(
            runtime_root,
            f"transactions/{operation_id}/package.json",
            transaction.validate_transaction_package,
            query_record=query_record,
            corruption_code="candidate_package_evidence_corrupt",
        )
        if package is None or any(package[field] != marker[field] for field in (
            "operation_id", "task_instance_id", "transaction_epoch", "package_digest"
        )):
            raise _OperationQueryCorrupt("candidate_package_missing_or_inconsistent")
        if request_envelope is not None:
            try:
                transaction.validate_transaction_package_request_binding(
                    package, request_envelope
                )
            except (
                transaction.ContinuationCanonicalJsonError,
                transaction.ContinuationRequestInvalid,
            ) as exc:
                raise _OperationQueryCorrupt(
                    "candidate_request_binding_conflict"
                ) from exc
        operation.update({
            "client_request_id": package["client_request_id"],
            "request_digest": package["request_digest"],
            "active_plan_kind": "original", "active_plan_digest": package["original_plan_digest"],
        })
        result["workspace_observation"]["prepared_fingerprint"] = package["prepared_workspace_fingerprint"]
        result["review_required"] = True
        result["authorization"]["state"] = "transaction_restricted"
        result["next_actions"].append("review_existing_candidate")

    guard = _query_bound_record(
        runtime_root,
        transaction.TRANSACTION_GUARD_LOCATOR,
        transaction.validate_transaction_guard,
        query_record=query_record,
        corruption_code="live_guard_evidence_corrupt",
    )
    if guard is not None:
        _apply_query_guard_observation(result, guard)
        own_guard = guard["operation_id"] == operation_id
        if own_guard:
            source = receipt if receipt is not None else package
            for field in ("operation_id", "finalize_scope_id", "client_request_id", "lease_id", "generation", "transaction_epoch"):
                if guard[field] != source[field]:
                    raise _OperationQueryCorrupt("live_guard_identity_conflict")
            if receipt is not None:
                for guard_field, receipt_field in (
                    ("active_plan_kind", "effective_plan_kind"),
                    ("active_plan_digest", "effective_plan_digest"), ("resolution_id", "resolution_id"),
                ):
                    if guard[guard_field] != receipt[receipt_field]:
                        raise _OperationQueryCorrupt("live_guard_terminal_plan_conflict")
            else:
                if guard["active_plan_kind"] == "original" and (
                    guard["active_plan_digest"] != package["original_plan_digest"]
                    or guard["active_package_digest"] != package["package_digest"]
                ):
                    raise _OperationQueryCorrupt("live_guard_candidate_plan_conflict")
                operation.update({
                    "operation_state": guard["state"], "active_plan_kind": guard["active_plan_kind"],
                    "active_plan_digest": guard["active_plan_digest"], "resolution_id": guard["resolution_id"],
                })
            result["transaction"]["requires_recovery"] = True

    if receipt is not None:
        package = _query_bound_record(
            runtime_root,
            f"transactions/{operation_id}/package.json",
            transaction.validate_transaction_package,
            query_record=query_record,
            corruption_code="terminal_package_evidence_corrupt",
        )
        if package is None:
            raise _OperationQueryCorrupt("terminal_package_missing")
        try:
            transaction.validate_terminal_receipt_package_binding(receipt, package)
        except transaction.ContinuationCanonicalJsonError as exc:
            raise _OperationQueryCorrupt("terminal_package_binding_conflict") from exc
        if request_envelope is not None:
            try:
                transaction.validate_transaction_package_request_binding(
                    package, request_envelope
                )
            except (
                transaction.ContinuationCanonicalJsonError,
                transaction.ContinuationRequestInvalid,
            ) as exc:
                raise _OperationQueryCorrupt(
                    "terminal_request_binding_conflict"
                ) from exc
        try:
            result["cleanup"]["reservation_state"] = (
                transaction.observe_terminal_reservation_responsibility(
                    runtime_root, package
                )
            )
        except (
            transaction.ContinuationLookupIncomplete,
            transaction.ContinuationCasConflict,
            transaction.ContinuationCanonicalJsonError,
        ) as exc:
            raise _OperationQueryCorrupt(
                "terminal_reservation_responsibility_corrupt"
            ) from exc
        cleanup = _query_bound_record(
            runtime_root,
            f"transactions/{operation_id}/cleanup.json",
            transaction.validate_terminal_cleanup,
            query_record=query_record,
            corruption_code="terminal_cleanup_evidence_corrupt",
        )
        if cleanup is None:
            # Receipt proves history, not completion of post-terminal hygiene.
            result["review_required"] = True
            result["warnings"].append("terminal_cleanup_not_observed")
            result["cleanup"].update({"state": "not_started", "index_state": "not_started", "handoff_state": "not_started"})
        else:
            for field in ("operation_id", "task_instance_id", "lease_id", "generation", "transaction_epoch", "cleanup_intent_digest"):
                if cleanup[field] != receipt[field]:
                    raise _OperationQueryCorrupt("terminal_cleanup_identity_conflict")
            if cleanup["terminal_receipt_digest"] != receipt["receipt_digest"]:
                raise _OperationQueryCorrupt("terminal_cleanup_receipt_conflict")
            result["cleanup"].update({
                "state": cleanup["state"], "revision": cleanup["cleanup_revision"],
                "warning": cleanup["warning"], "index_state": cleanup["index_state"],
                "handoff_state": cleanup["handoff_state"],
            })
            if cleanup["state"] in {"not_started", "pending"}:
                result["review_required"] = True
            if cleanup["warning"] is not None:
                result["warnings"].append(cleanup["warning"])
        if receipt["domain_outcome"] == "released_to_reconciling":
            result.update({"exit_code": 4, "ok": False, "routing": "reconcile", "review_required": True})
            result["next_actions"].append("review_reconciling_handoff")

    authority = _query_bound_record(
        runtime_root,
        "lookup-authority.json",
        transaction.validate_lookup_authority,
        query_record=query_record,
        corruption_code="lookup_authority_evidence_corrupt",
    )
    if authority is None:
        # Exact receipt/candidate history remains authoritative, but namespace
        # completeness and future absence cannot be proven without authority.
        result["review_required"] = True
        result["warnings"].append("lookup_authority_missing")
        result["next_actions"].append("review_lookup_completeness")
    else:
        source = receipt if receipt is not None else package
        if authority["task_instance_id"] != source["task_instance_id"]:
            raise _OperationQueryCorrupt("lookup_authority_task_identity_conflict")
        try:
            transaction.verify_lookup_guard_cancellation_chain(runtime_root, authority)
        except (
            transaction.ContinuationLookupIncomplete,
            transaction.ContinuationCasConflict,
            transaction.ContinuationCanonicalJsonError,
        ) as exc:
            raise _OperationQueryCorrupt("lookup_authority_cancellation_chain_corrupt") from exc
        if authority["state"] != "clean":
            result["review_required"] = True
            pending = authority["pending"]
            if pending is not None and pending["operation_id"] == operation_id:
                result["transaction"]["requires_recovery"] = True
            result["next_actions"].append("review_incomplete_lookup_publication")

    if result["routing"] != "reconcile":
        result["routing"] = "review" if result["review_required"] else (
            "recover" if result["transaction"]["requires_recovery"] else "no_action"
        )
    if result["review_required"] or result["transaction"]["requires_recovery"]:
        action = (
            "recover_existing_transaction"
            if result["transaction"]["requires_recovery"]
            else "review_existing_transaction"
        )
        if action not in result["next_actions"]:
            result["next_actions"].append(action)

def _continuation_operation_query_command(
    args: argparse.Namespace,
    *,
    continuation_factory: ContinuationFactory,
    query_record: QueryRecord,
    lock_timeout_seconds: float,
) -> int:
    """Formal find/status/diagnose: all paths are provably zero-creation."""
    core = continuation_factory()
    command = f"continuation operation {args.operation_query}"
    result = _operation_query_result(command)
    transaction = continuation_transaction
    try:
        if (args.operation_id is None) == (args.request_id is None):
            raise core.ContinuationError("Pass exactly one of --operation-id or --request-id.", code="input_invalid")
        identifier = args.operation_id if args.operation_id is not None else args.request_id
        # Use the transaction locator validators, including Windows reserved names.
        try:
            if args.operation_id is not None:
                transaction.candidate_marker_locator(identifier)
            transaction.caller_request_locator(identifier)
        except transaction.ContinuationCanonicalJsonError as exc:
            raise core.ContinuationError("The query identity is invalid.", code="input_invalid") from exc
        result["operation"]["operation_id"] = args.operation_id
        result["operation"]["client_request_id"] = args.request_id
        root = core._workspace_root(args.path)
        paths = core._paths(root, args.task_id)
        runtime_root = Path(paths["directory"])
        # The frozen query contract requires one task-lock snapshot.  Exact
        # receipt/candidate, live guard, cleanup and lookup-authority reads must
        # not be assembled from different publication revisions.
        with core._state_lock(
            paths["lock"],
            timeout_seconds=lock_timeout_seconds,
        ):
            request_envelope = None
            if args.operation_id is not None:
                lookup = transaction.direct_lookup_operation(runtime_root, args.operation_id)
            else:
                request_lookup = transaction.direct_lookup_request(runtime_root, args.request_id)
                lookup = request_lookup["operation_lookup"]
                request_envelope = request_lookup["caller_request_envelope"]
                result["operation"]["operation_id"] = request_lookup["operation_id"]
                if lookup is None:
                    # Missing caller-request bytes alone do not prove that no
                    # formal operation exists while namespace publication is
                    # incomplete or its authority is unavailable.
                    _require_clean_query_lookup_authority(
                        runtime_root, query_record=query_record
                    )
            if lookup is None or lookup["status"] == "absent":
                guard = _query_bound_record(
                    runtime_root,
                    transaction.TRANSACTION_GUARD_LOCATOR,
                    transaction.validate_transaction_guard,
                    query_record=query_record,
                    corruption_code="live_guard_evidence_corrupt",
                )
                if guard is not None:
                    _apply_query_guard_observation(result, guard)
                    result["authorization"]["state"] = "transaction_restricted"
                    related_guard = (
                        args.operation_id is not None
                        and guard["operation_id"] == args.operation_id
                    ) or (
                        args.request_id is not None
                        and guard["client_request_id"] == args.request_id
                    )
                    if related_guard:
                        result["operation_existence"] = "present"
                        result["operation"].update({
                            "operation_id": guard["operation_id"],
                            "client_request_id": guard["client_request_id"],
                            "request_digest": (
                                request_envelope["request_digest"]
                                if request_envelope is not None
                                else None
                            ),
                            "operation_state": guard["state"],
                            "active_plan_kind": guard["active_plan_kind"],
                            "active_plan_digest": guard["active_plan_digest"],
                            "resolution_id": guard["resolution_id"],
                        })
                        result["review_required"] = True
                        raise _OperationQueryCorrupt(
                            "live_guard_without_candidate_or_receipt"
                        )
                    result["review_required"] = True
                    result["warnings"].append("unrelated_live_guard_present")
                    result["next_actions"].append("review_existing_transaction")
                result.update({"operation_existence": "absent", "error_code": "operation_not_found", "exit_code": 2, "ok": False})
                result["next_actions"].append("start_fresh_preflight")
            else:
                _observe_operation_query(
                    runtime_root,
                    lookup,
                    result,
                    query_record=query_record,
                    request_envelope=request_envelope,
                )
        if args.operation_query == "diagnose":
            result["next_actions"].append("preserve_evidence_before_repair")
    except core.ContinuationBusy:
        _reset_operation_query_to_unknown(result)
        result.update({
            "error_code": "state_busy",
            "exit_code": 3,
            "ok": False,
            "routing": "retry_same_request",
            "operation_existence": "unknown",
            "review_required": False,
        })
        result["warnings"].append("state_busy")
        result["next_actions"].append("retry_same_query")
    except _OperationQueryCorrupt as exc:
        result.update({
            "error_code": "transaction_corrupt",
            "exit_code": 5,
            "ok": False,
            "routing": "fail_closed",
            "review_required": True,
        })
        result["warnings"].append(str(exc))
        result["next_actions"].append("review_corrupt_transaction_evidence")
    except (transaction.ContinuationLookupIncomplete, transaction.ContinuationCasConflict, transaction.ContinuationImmutableConflict,
            transaction.ContinuationCanonicalJsonError, transaction.ContinuationRequestInvalid) as exc:
        _reset_operation_query_to_unknown(result)
        result.update({"error_code": "operation_lookup_incomplete", "exit_code": 4, "ok": False,
                       "routing": "review", "operation_existence": "unknown", "review_required": True})
        result["warnings"].append("operation_lookup_evidence_incomplete")
        result["next_actions"].append("review_lookup_completeness")
    except core.ContinuationError as exc:
        lookup_state_errors = {
            "control_invalid",
            "control_missing",
            "lock_unavailable",
            "state_invalid",
        }
        code = (
            "operation_lookup_incomplete"
            if exc.code.startswith("continuation_") or exc.code in lookup_state_errors
            else "input_invalid"
        )
        if code == "operation_lookup_incomplete":
            _reset_operation_query_to_unknown(result)
        result.update({"error_code": code, "exit_code": 4 if code == "operation_lookup_incomplete" else 2,
                       "ok": False, "routing": "review" if code == "operation_lookup_incomplete" else "fail_closed",
                       "review_required": code == "operation_lookup_incomplete"})
        result["warnings"].append(code)
        result["next_actions"].append(
            "review_lookup_completeness"
            if code == "operation_lookup_incomplete"
            else "verify_query_identity"
        )
    except transaction.ContinuationIdempotencyConflict:
        result.update({"error_code": "idempotency_conflict", "exit_code": 2, "ok": False, "routing": "fail_closed"})
        result["next_actions"].append("preserve_original_request_binding")
    except Exception:
        result.update({"error_code": "internal_error", "exit_code": 70, "ok": False, "routing": "fail_closed"})
        result["next_actions"].append("investigate_read_only_query_failure")
    if result["exit_code"] not in {0, 4} and (
        result["review_required"] or result["transaction"]["requires_recovery"]
    ):
        result["routing"] = "fail_closed"
        result["next_actions"].append("review_existing_transaction_before_retry_or_refresh")
    return _emit_operation_result(args, result)


def _observe_initial_guard_operation(
    runtime_root: Path,
    operation_id: str,
    *,
    query_record: QueryRecord,
    direct_lookup_operation: DirectLookupOperation,
) -> dict[str, Any]:
    result = _operation_query_result("continuation operation recover")
    result["operation"]["operation_id"] = operation_id
    lookup = direct_lookup_operation(runtime_root, operation_id)
    if lookup["status"] == "absent":
        result.update({
            "operation_existence": "absent",
            "error_code": "operation_not_found",
            "exit_code": 2,
            "ok": False,
            "routing": "fail_closed",
            "call_disposition": "preflight_rejected",
        })
        result["next_actions"].append("verify_operation_identity")
        return result
    _observe_operation_query(
        runtime_root,
        lookup,
        result,
        query_record=query_record,
    )
    return result


def _initial_guard_blocked_result(
    runtime_root: Path,
    operation_id: str,
    *,
    query_record: QueryRecord,
    direct_lookup_operation: DirectLookupOperation,
    runtime_evidence: _InitialGuardRuntimeEvidence | None,
    code: str,
    exit_code: int,
    action: str,
    disposition: str,
    routing: str = "review",
    runtime_changed_files: list[str] | None = None,
    all_before_verified: bool = False,
) -> dict[str, Any]:
    result = _observe_initial_guard_operation(
        runtime_root,
        operation_id,
        query_record=query_record,
        direct_lookup_operation=direct_lookup_operation,
    )
    if runtime_evidence is not None:
        _apply_initial_guard_runtime_evidence(result, runtime_evidence)
    result.update({
        "error_code": code,
        "exit_code": exit_code,
        "ok": False,
        "routing": routing,
        "review_required": True,
        "call_disposition": disposition,
        "runtime_changed_files": list(runtime_changed_files or []),
    })
    result["transaction"]["requires_recovery"] = True
    if all_before_verified:
        result["transaction"]["transaction_integrity"] = "all_before"
    for token in (code,):
        if token not in result["warnings"]:
            result["warnings"].append(token)
    if action not in result["next_actions"]:
        result["next_actions"].append(action)
    return result


def _recover_initial_guard_publication(
    core,
    root: Path,
    task_id: str | None,
    operation_id: str,
    *,
    query_record: QueryRecord,
    direct_lookup_operation: DirectLookupOperation,
    locked_initial_guard_recovery_context: LockedInitialGuardRecoveryContext,
    collect_initial_guard_durable_proofs: CollectInitialGuardDurableProofs,
    sample_current_workspace: SampleCurrentWorkspace,
    verify_legacy_writer_admission: VerifyLegacyWriterAdmission,
) -> dict[str, Any]:
    """Drive only Protocol §3.1 branches 1/2/3 under one task-lock session."""

    transaction = continuation_transaction
    runtime_changed: list[str] = []
    publication_effect = "none"
    all_before_verified = False

    def changed(path: str, status: str) -> None:
        if status in {"created", "updated"} and path not in runtime_changed:
            runtime_changed.append(path)

    with locked_initial_guard_recovery_context(
        root,
        task_id,
        operation_id,
    ) as initial:
        current = initial
        for _step in range(8):
            current, durable = collect_initial_guard_durable_proofs(current)
            plan = current.plan
            kind = plan.prefix_kind
            if "six_targets_all_before" in durable.verified_proofs:
                all_before_verified = True

            runtime_evidence: _InitialGuardRuntimeEvidence | None = None
            if kind in {
                "branch1_needs_fresh_gates",
                "branch3_complete_metadata",
                "published_replay",
            }:
                runtime_evidence = _collect_initial_guard_runtime_evidence(
                    core,
                    current,
                    sample_current_workspace=sample_current_workspace,
                    verify_legacy_writer_admission=verify_legacy_writer_admission,
                )
            verified = set(durable.verified_proofs)
            if runtime_evidence is not None:
                verified.update(runtime_evidence.verified_proofs)
            missing = tuple(
                proof for proof in plan.required_proofs if proof not in verified
            )

            if kind == "branch1_needs_fresh_gates":
                assert runtime_evidence is not None
                decision = continuation_recovery.build_initial_guard_recovery_result_decision(
                    plan,
                    publication_effect="none",
                    owner_status=runtime_evidence.owner_status,
                    observation_status=runtime_evidence.observation_status,
                )
                if missing or decision.outcome != "continue":
                    code = (
                        "authorization_required"
                        if runtime_evidence.owner_status == "invalid"
                        else "transaction_restricted"
                        if decision.outcome == "review"
                        else "operation_lookup_incomplete"
                    )
                    return _initial_guard_blocked_result(
                        current.runtime_root,
                        operation_id,
                        query_record=query_record,
                        direct_lookup_operation=direct_lookup_operation,
                        runtime_evidence=runtime_evidence,
                        code=code,
                        exit_code=3 if code == "authorization_required" else 4,
                        action=(
                            "refresh_original_owner_authority"
                            if code == "authorization_required"
                            else "review_initial_guard_recovery_evidence"
                        ),
                        disposition=(
                            "preflight_rejected"
                            if code != "operation_lookup_incomplete"
                            else "indeterminate"
                        ),
                        runtime_changed_files=runtime_changed,
                        all_before_verified=all_before_verified,
                    )
                updated_at = core._iso()
                publishing = transaction.build_initial_guard_lookup_pending(
                    current.snapshot.authority,
                    current.snapshot.package,
                    current.snapshot.marker,
                    current.snapshot.publication,
                    current.snapshot.proposal,
                    live_guard_locator=current.snapshot.live_guard_locator,
                    updated_at=updated_at,
                )
                status = transaction.persist_initial_guard_pending_after_fresh_gates(
                    current.runtime_root,
                    current.operation_root,
                    current.snapshot.package,
                    current.snapshot.marker,
                    current.snapshot.publication,
                    current.snapshot.proposal,
                    current.snapshot.authority,
                    publishing,
                    live_guard_locator=current.snapshot.live_guard_locator,
                )
                changed("lookup-authority.json", status)
                continue

            if kind == "branch2_resume_pending":
                if missing:
                    return _initial_guard_blocked_result(
                        current.runtime_root,
                        operation_id,
                        query_record=query_record,
                        direct_lookup_operation=direct_lookup_operation,
                        runtime_evidence=None,
                        code="operation_lookup_incomplete",
                        exit_code=4,
                        action="review_initial_guard_pending_evidence",
                        disposition="indeterminate",
                        runtime_changed_files=runtime_changed,
                        all_before_verified=all_before_verified,
                    )
                live_status, lookup_status, _clean = (
                    transaction.resume_initial_guard_lookup_publication(
                        current.runtime_root,
                        current.operation_root,
                        current.snapshot.package,
                        current.snapshot.marker,
                        current.snapshot.publication,
                        current.snapshot.proposal,
                        current.snapshot.authority,
                        live_guard_locator=current.snapshot.live_guard_locator,
                        completed_at=core._iso(),
                    )
                )
                changed(current.snapshot.live_guard_locator, live_status)
                changed("lookup-authority.json", lookup_status)
                continue

            if kind == "branch3_complete_metadata":
                assert runtime_evidence is not None
                decision = continuation_recovery.build_initial_guard_recovery_result_decision(
                    plan,
                    publication_effect="none",
                    owner_status=runtime_evidence.owner_status,
                    observation_status=runtime_evidence.observation_status,
                )
                if missing or decision.outcome != "continue":
                    return _initial_guard_blocked_result(
                        current.runtime_root,
                        operation_id,
                        query_record=query_record,
                        direct_lookup_operation=direct_lookup_operation,
                        runtime_evidence=runtime_evidence,
                        code="operation_lookup_incomplete",
                        exit_code=4,
                        action="review_initial_guard_completion_evidence",
                        disposition="indeterminate",
                        runtime_changed_files=runtime_changed,
                        all_before_verified=all_before_verified,
                    )
                completion_status, _publication = (
                    transaction.complete_initial_guard_publication_after_fresh_proof(
                        current.runtime_root,
                        current.operation_root,
                        current.snapshot.package,
                        current.snapshot.marker,
                        current.snapshot.publication,
                        current.snapshot.proposal,
                        current.snapshot.authority,
                        live_guard_locator=current.snapshot.live_guard_locator,
                        updated_at=core._iso(),
                    )
                )
                changed(
                    (
                        f"transactions/{operation_id}/"
                        f"{current.snapshot.package['guard_publication_locator']}"
                    ),
                    completion_status,
                )
                publication_effect = (
                    "completed" if completion_status == "updated" else "replayed"
                )
                continue

            if kind == "published_replay":
                assert runtime_evidence is not None
                effect = (
                    publication_effect
                    if publication_effect in {"completed", "replayed"}
                    else "replayed"
                )
                decision = continuation_recovery.build_initial_guard_recovery_result_decision(
                    plan,
                    publication_effect=effect,
                    owner_status=runtime_evidence.owner_status,
                    observation_status=runtime_evidence.observation_status,
                )
                if missing or decision.outcome == "fail_closed":
                    return _initial_guard_blocked_result(
                        current.runtime_root,
                        operation_id,
                        query_record=query_record,
                        direct_lookup_operation=direct_lookup_operation,
                        runtime_evidence=runtime_evidence,
                        code="operation_lookup_incomplete",
                        exit_code=4,
                        action="review_current_initial_guard_observation",
                        disposition="indeterminate",
                        runtime_changed_files=runtime_changed,
                        all_before_verified=all_before_verified,
                    )
                result = _observe_initial_guard_operation(
                    current.runtime_root,
                    operation_id,
                    query_record=query_record,
                    direct_lookup_operation=direct_lookup_operation,
                )
                _apply_initial_guard_runtime_evidence(result, runtime_evidence)
                result.update({
                    "error_code": None,
                    "exit_code": 0,
                    "ok": True,
                    "call_disposition": decision.outcome,
                    "routing": decision.routing or "no_action",
                    "review_required": decision.review_required,
                    "runtime_changed_files": runtime_changed,
                })
                result["transaction"]["requires_recovery"] = (
                    decision.requires_recovery
                )
                result["transaction"]["transaction_integrity"] = (
                    "all_before" if all_before_verified else "not_applicable"
                )
                result["next_actions"] = [
                    action
                    for action in result["next_actions"]
                    if action
                    not in {
                        "review_existing_candidate",
                        "recover_existing_transaction",
                        "review_existing_transaction",
                    }
                ]
                if decision.review_required:
                    result["next_actions"].append("review_existing_transaction")
                elif decision.requires_recovery:
                    result["next_actions"].append("recover_existing_transaction")
                return result

            decision = continuation_recovery.build_initial_guard_recovery_result_decision(
                plan,
                publication_effect="none",
                owner_status="unknown",
                observation_status="unknown",
            )
            return _initial_guard_blocked_result(
                current.runtime_root,
                operation_id,
                query_record=query_record,
                direct_lookup_operation=direct_lookup_operation,
                runtime_evidence=None,
                code=(
                    "authorization_required"
                    if decision.delegate == "initial_guard_cancellation"
                    else "transaction_restricted"
                ),
                exit_code=3 if decision.delegate == "initial_guard_cancellation" else 4,
                action=(
                    "provide_initial_guard_cancellation_authority"
                    if decision.delegate == "initial_guard_cancellation"
                    else "review_initial_guard_recovery_lane"
                ),
                disposition="preflight_rejected",
                runtime_changed_files=runtime_changed,
                all_before_verified=all_before_verified,
            )
    raise continuation_transaction.ContinuationLookupIncomplete(
        "initial guard recovery did not converge within the bounded branch count"
    )


def _continuation_operation_recover_command(
    args: argparse.Namespace,
    *,
    continuation_factory: ContinuationFactory,
    query_record: QueryRecord,
    task_lock: TaskLock,
    direct_lookup_operation: DirectLookupOperation,
    recover_terminal_own_guard: RecoverTerminalOwnGuard,
    recover_original_guard_to_prepared: RecoverOriginalGuardToPrepared,
    locked_initial_guard_recovery_context: LockedInitialGuardRecoveryContext,
    collect_initial_guard_durable_proofs: CollectInitialGuardDurableProofs,
    sample_current_workspace: SampleCurrentWorkspace,
    verify_legacy_writer_admission: VerifyLegacyWriterAdmission,
) -> int:
    """Recover terminal responsibility or Protocol §3.1 publication metadata."""

    core = continuation_factory()
    transaction = continuation_transaction
    result = _operation_query_result("continuation operation recover")
    initial_candidate = False

    def mark_error(
        *,
        code: str,
        exit_code: int,
        routing: str,
        action: str,
        disposition: str | None = None,
        review_required: bool = True,
    ) -> None:
        result.update({
            "error_code": code,
            "exit_code": exit_code,
            "ok": False,
            "routing": routing,
            "review_required": review_required,
        })
        if disposition is not None:
            result["call_disposition"] = disposition
        if code not in result["warnings"]:
            result["warnings"].append(code)
        if action not in result["next_actions"]:
            result["next_actions"].append(action)

    try:
        operation_id = args.operation_id
        if operation_id is None:
            raise core.ContinuationError(
                "Pass --operation-id for terminal operation recovery.",
                code="input_invalid",
                exit_code=2,
            )
        try:
            transaction.candidate_marker_locator(operation_id)
        except transaction.ContinuationCanonicalJsonError as exc:
            raise core.ContinuationError(
                "The recovery operation identity is invalid.",
                code="input_invalid",
                exit_code=2,
            ) from exc

        result["operation"]["operation_id"] = operation_id
        root = core._workspace_root(args.path)
        paths = core._paths(root, args.task_id)
        runtime_root = Path(paths["directory"])
        with task_lock(core, paths["lock"]):
            lookup = direct_lookup_operation(runtime_root, operation_id)
            if lookup["status"] == "absent":
                result.update({
                    "operation_existence": "absent",
                    "error_code": "operation_not_found",
                    "exit_code": 2,
                    "ok": False,
                    "routing": "fail_closed",
                    "call_disposition": "preflight_rejected",
                })
                result["next_actions"].append("verify_operation_identity")
            elif lookup["status"] == "terminal":
                _observe_operation_query(
                    runtime_root,
                    lookup,
                    result,
                    query_record=query_record,
                )
                guard = query_record(
                    runtime_root,
                    transaction.TRANSACTION_GUARD_LOCATOR,
                    transaction.validate_transaction_guard,
                )
                if guard is None:
                    result["call_disposition"] = "replayed"
                    if (
                        result["transaction"]["requires_recovery"]
                        or result["cleanup"]["state"] == "not_started"
                    ):
                        mark_error(
                            code="transaction_restricted",
                            exit_code=4,
                            routing="review",
                            action="review_terminal_recovery_prefix",
                            disposition="replayed",
                        )
                elif guard["operation_id"] != operation_id:
                    mark_error(
                        code="transaction_restricted",
                        exit_code=4,
                        routing="review",
                        action="preserve_successor_guard",
                        disposition="conflict",
                    )
                else:
                    recovered = recover_terminal_own_guard(
                        runtime_root,
                        operation_id,
                        guard,
                        updated_at=core._iso(),
                    )
                    post_lookup = direct_lookup_operation(
                        runtime_root,
                        operation_id,
                    )
                    if post_lookup["status"] != "terminal":
                        raise transaction.ContinuationLookupIncomplete(
                            "terminal receipt disappeared during recovery"
                        )
                    post_result = _operation_query_result(
                        "continuation operation recover"
                    )
                    status = recovered["status"]
                    if status not in {
                        "own_guard_cleared",
                        "own_guard_absent",
                        "successor_preserved",
                    }:
                        raise transaction.ContinuationCanonicalJsonError(
                            "terminal recovery returned an unsupported status"
                        )
                    post_result["call_disposition"] = (
                        "resumed"
                        if status == "own_guard_cleared"
                        else "conflict"
                        if status == "successor_preserved"
                        else "replayed"
                    )
                    _observe_operation_query(
                        runtime_root,
                        post_lookup,
                        post_result,
                        query_record=query_record,
                    )
                    post_result["runtime_changed_files"] = list(
                        recovered["runtime_changed_files"]
                    )
                    if status == "successor_preserved":
                        post_result.update({
                            "error_code": "transaction_restricted",
                            "exit_code": 4,
                            "ok": False,
                            "routing": "review",
                            "review_required": True,
                        })
                        post_result["warnings"].append(
                            "transaction_restricted"
                        )
                        post_result["next_actions"].append(
                            "preserve_successor_guard"
                        )
                    result = post_result
            else:
                _observe_operation_query(
                    runtime_root,
                    lookup,
                    result,
                    query_record=query_record,
                )
                guard = query_record(
                    runtime_root,
                    transaction.TRANSACTION_GUARD_LOCATOR,
                    transaction.validate_transaction_guard,
                )
                recovery_states = {
                    "needs_recovery",
                    "needs_workspace_review",
                    "needs_review",
                }
                original_recovery = (
                    guard is not None
                    and guard["operation_id"] == operation_id
                    and (
                        guard["state"] in recovery_states
                        or (
                            guard["state"] == "prepared"
                            and guard["guard_revision"] > 1
                        )
                    )
                )
                if not original_recovery:
                    initial_candidate = True
                elif guard["state"] in recovery_states and (
                    guard["active_plan_kind"] != "original"
                    or guard["resolution_id"] is not None
                    or guard["commit_started"]
                    or guard["commit_started_at"] is not None
                ):
                    mark_error(
                        code="transaction_restricted",
                        exit_code=4,
                        routing="review",
                        action="review_ineligible_original_recovery",
                        disposition="preflight_rejected",
                    )
                else:
                    package = _query_bound_record(
                        runtime_root,
                        f"transactions/{operation_id}/package.json",
                        transaction.validate_transaction_package,
                        query_record=query_record,
                        corruption_code="candidate_package_evidence_corrupt",
                    )
                    if package is None:
                        raise _OperationQueryCorrupt("candidate_package_missing")
                    control = core._load_control(paths, root)
                    (
                        owner_status,
                        current_generation,
                        lease_state,
                        credential_authenticated,
                        owner_warnings,
                    ) = _observe_initial_guard_owner(
                        core,
                        paths,
                        control,
                        package,
                        root=root,
                    )
                    result["current_observation"] = {
                        "generation": current_generation,
                        "lease_state": lease_state,
                    }
                    result["authorization"] = {
                        "state": "transaction_restricted",
                        "credential_authenticated": credential_authenticated,
                        "write_authority_granted": False,
                    }
                    for warning in owner_warnings:
                        if warning not in result["warnings"]:
                            result["warnings"].append(warning)
                    if guard["state"] in recovery_states and owner_status != "valid":
                        mark_error(
                            code=(
                                "authorization_required"
                                if owner_status == "invalid"
                                else "operation_lookup_incomplete"
                            ),
                            exit_code=3 if owner_status == "invalid" else 4,
                            routing=(
                                "refresh_authority"
                                if owner_status == "invalid"
                                else "review"
                            ),
                            action=(
                                "refresh_original_owner_authority"
                                if owner_status == "invalid"
                                else "review_original_owner_evidence"
                            ),
                            disposition=(
                                "preflight_rejected"
                                if owner_status == "invalid"
                                else "indeterminate"
                            ),
                        )
                    else:
                        recovered = recover_original_guard_to_prepared(
                            runtime_root,
                            operation_id,
                            guard,
                            updated_at=core._iso(),
                        )
                        if recovered["status"] == "not_applicable":
                            initial_candidate = True
                        else:
                            post_lookup = direct_lookup_operation(
                                runtime_root, operation_id
                            )
                            if post_lookup["status"] != "nonterminal":
                                raise transaction.ContinuationCasConflict(
                                    transaction._resolve_runtime_locator(
                                        runtime_root,
                                        transaction.TRANSACTION_GUARD_LOCATOR,
                                    )
                                )
                            post_result = _operation_query_result(
                                "continuation operation recover"
                            )
                            _observe_operation_query(
                                runtime_root,
                                post_lookup,
                                post_result,
                                query_record=query_record,
                            )
                            post_result.update({
                                "call_disposition": (
                                    "replayed"
                                    if recovered["status"] == "replayed"
                                    else "resumed"
                                ),
                                "routing": "no_action",
                                "review_required": False,
                                "runtime_changed_files": list(
                                    recovered["runtime_changed_files"]
                                ),
                            })
                            post_result["transaction"].update({
                                "requires_recovery": False,
                                "transaction_integrity": "all_before",
                            })
                            post_result["current_observation"] = {
                                "generation": current_generation,
                                "lease_state": lease_state,
                            }
                            post_result["authorization"] = {
                                "state": "transaction_restricted",
                                "credential_authenticated": (
                                    credential_authenticated
                                ),
                                "write_authority_granted": False,
                            }
                            post_result["next_actions"] = [
                                action
                                for action in post_result["next_actions"]
                                if action
                                not in {
                                    "review_existing_candidate",
                                    "recover_existing_transaction",
                                    "review_existing_transaction",
                                }
                            ]
                            result = post_result
        if initial_candidate:
            result = _observe_initial_guard_operation(
                runtime_root,
                operation_id,
                query_record=query_record,
                direct_lookup_operation=direct_lookup_operation,
            )
            result = _recover_initial_guard_publication(
                core,
                root,
                args.task_id,
                operation_id,
                query_record=query_record,
                direct_lookup_operation=direct_lookup_operation,
                locked_initial_guard_recovery_context=(
                    locked_initial_guard_recovery_context
                ),
                collect_initial_guard_durable_proofs=(
                    collect_initial_guard_durable_proofs
                ),
                sample_current_workspace=sample_current_workspace,
                verify_legacy_writer_admission=verify_legacy_writer_admission,
            )
    except core.ContinuationBusy:
        _reset_operation_query_to_unknown(result)
        mark_error(
            code="state_busy",
            exit_code=3,
            routing="retry_same_request",
            action="retry_same_recovery",
            disposition="conflict",
            review_required=False,
        )
    except core.ContinuationError as exc:
        if exc.code == "state_busy":
            _reset_operation_query_to_unknown(result)
            mark_error(
                code="state_busy",
                exit_code=3,
                routing="retry_same_request",
                action="retry_same_recovery",
                disposition="conflict",
                review_required=False,
            )
        elif initial_candidate and exc.code in {
            "request_invalid",
            "identity_conflict",
            "transaction_corrupt",
        }:
            mark_error(
                code="transaction_corrupt",
                exit_code=5,
                routing="fail_closed",
                action="review_corrupt_transaction_evidence",
                disposition="conflict",
            )
        else:
            lookup_state_errors = {
                "control_invalid",
                "control_missing",
                "lock_unavailable",
                "state_invalid",
            }
            lookup_incomplete = (
                exc.code.startswith("continuation_")
                or exc.code in lookup_state_errors
            )
            if lookup_incomplete and result["operation_existence"] != "present":
                _reset_operation_query_to_unknown(result)
            mark_error(
                code=(
                    "operation_lookup_incomplete"
                    if lookup_incomplete
                    else "input_invalid"
                ),
                exit_code=4 if lookup_incomplete else 2,
                routing="review" if lookup_incomplete else "fail_closed",
                action=(
                    "review_lookup_completeness"
                    if lookup_incomplete
                    else "verify_recovery_identity"
                ),
                disposition=(
                    "indeterminate"
                    if lookup_incomplete
                    else "preflight_rejected"
                ),
                review_required=lookup_incomplete,
            )
    except _OperationQueryCorrupt as exc:
        mark_error(
            code="transaction_corrupt",
            exit_code=5,
            routing="fail_closed",
            action="review_corrupt_transaction_evidence",
            disposition="conflict",
        )
        if str(exc) not in result["warnings"]:
            result["warnings"].append(str(exc))
    except transaction.ContinuationTargetBeforeImageDrift:
        mark_error(
            code="transaction_restricted",
            exit_code=4,
            routing="review",
            action="review_target_before_images",
            disposition="preflight_rejected",
        )
    except transaction.ContinuationCasConflict:
        mark_error(
            code="transaction_guard_changed",
            exit_code=3,
            routing="review",
            action="refresh_terminal_recovery_evidence",
            disposition="conflict",
        )
    except transaction.ContinuationLookupIncomplete:
        if result["operation_existence"] != "present":
            _reset_operation_query_to_unknown(result)
        mark_error(
            code="operation_lookup_incomplete",
            exit_code=4,
            routing="review",
            action="review_lookup_completeness",
            disposition="indeterminate",
        )
    except (
        transaction.ContinuationImmutableConflict,
        transaction.ContinuationCanonicalJsonError,
        transaction.ContinuationRequestInvalid,
    ):
        mark_error(
            code="transaction_corrupt",
            exit_code=5,
            routing="fail_closed",
            action="review_corrupt_transaction_evidence",
            disposition="conflict",
        )
    except transaction.ContinuationIdempotencyConflict:
        mark_error(
            code="idempotency_conflict",
            exit_code=2,
            routing="fail_closed",
            action="preserve_original_request_binding",
            disposition="conflict",
        )
    except Exception:
        mark_error(
            code="internal_error",
            exit_code=70,
            routing="fail_closed",
            action="investigate_terminal_recovery_failure",
            disposition="indeterminate",
        )
    return _emit_operation_result(args, result)


__all__ = []
