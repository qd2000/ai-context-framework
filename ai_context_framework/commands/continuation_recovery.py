"""Formal continuation reconciliation command orchestration.

This adapter keeps bounded coordination evidence and reconcile receipt
construction out of the main continuation controller.  Recovery itself stays
in the controller because it owns the lease/workspace/round state transition.
"""

from __future__ import annotations

import argparse
import re
import sys
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator, Mapping

from ai_context_framework import (
    continuation_coordination,
    continuation_recovery,
    continuation_rounds,
    continuation_transaction,
)
from ai_context_framework.commands import continuation_coordination as coordination_commands


_FULL_GIT_OBJECT_ID_RE = re.compile(r"(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})\Z")
_OPERATION_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,119}\Z")
INITIAL_GUARD_RECOVERY_LOCK_TIMEOUT_SECONDS = 5.0


def _continuation():
    # Lazy import avoids a module cycle because the main continuation module
    # imports this adapter for its public command alias.
    from ai_context_framework.commands import continuation

    return continuation


@dataclass(frozen=True)
class InitialGuardRecoveryLockedContext:
    """Fresh Protocol §3.1 prefix held under the canonical task state lock.

    The object is intentionally valid only while the surrounding context
    manager is active.  It binds the caller-supplied operation id to the
    canonical task runtime layout and gives later branch-specific proof
    collectors one place to continue without releasing/reacquiring the lock.
    It grants no write authority by itself.
    """

    root: Path
    runtime_root: Path
    operation_root: Path
    operation_id: str
    package_locator: str
    candidate_marker_locator: str
    snapshot: continuation_transaction.InitialGuardRecoverySnapshot
    decision: continuation_transaction.InitialGuardRecoveryPrefixDecision
    plan: continuation_recovery.InitialGuardRecoveryPlan
    _lock_session: "_InitialGuardRecoveryLockSession"


@dataclass
class _InitialGuardRecoveryLockSession:
    """Mutable lifetime marker shared by contexts produced under one task lock."""

    active: bool = True


def _validate_operation_id(value: Any, core) -> str:
    operation_id = core._validate_public_input_text(value, field="operation_id")
    if not _OPERATION_ID_RE.fullmatch(operation_id):
        raise core.ContinuationError(
            "operation_id contains unsupported path or identity characters",
            code="input_invalid",
            exit_code=2,
        )
    return operation_id


@contextmanager
def _initial_guard_recovery_state_lock(core, lock_path: Path) -> Iterator[None]:
    """Acquire the Protocol v2 lock while preserving v2 public error codes."""

    lock_context = core._state_lock(
        lock_path,
        timeout_seconds=INITIAL_GUARD_RECOVERY_LOCK_TIMEOUT_SECONDS,
    )
    try:
        lock_context.__enter__()
    except core.ContinuationBusy as exc:
        raise core.ContinuationError(
            str(exc),
            code="state_busy",
            exit_code=3,
        ) from exc
    try:
        yield
    except BaseException:
        if not lock_context.__exit__(*sys.exc_info()):
            raise
    else:
        lock_context.__exit__(None, None, None)


@contextmanager
def locked_initial_guard_recovery_context(
    root: Path,
    task_id: str | None,
    operation_id: str,
) -> Iterator[InitialGuardRecoveryLockedContext]:
    """Open and classify one initial-guard recovery prefix under one 5s lock.

    This is the command-layer foundation for ``continuation operation
    recover``.  It does not perform branch mutations yet; later orchestration
    must continue inside this same context so branch1/2/3 writes and mandatory
    reopen/reclassification never cross a task-lock release boundary.
    """

    core = _continuation()
    canonical_operation_id = _validate_operation_id(operation_id, core)
    paths = core._paths(root, task_id)
    runtime_root = Path(paths["directory"])
    package_locator = "package.json"
    candidate_marker_locator = f"candidates/{canonical_operation_id}.json"

    with _initial_guard_recovery_state_lock(core, paths["lock"]):
        lock_session = _InitialGuardRecoveryLockSession()
        try:
            operation_root = continuation_transaction._resolve_runtime_locator(
                runtime_root,
                f"transactions/{canonical_operation_id}",
            )
            snapshot = continuation_transaction.read_initial_guard_recovery_snapshot(
                runtime_root,
                operation_root,
                package_locator=package_locator,
                candidate_marker_locator=candidate_marker_locator,
                live_guard_locator=continuation_transaction.TRANSACTION_GUARD_LOCATOR,
            )
            if snapshot.package["operation_id"] != canonical_operation_id:
                raise core.ContinuationError(
                    "operation_id does not match the durable transaction package",
                    code="identity_conflict",
                    exit_code=2,
                )
            decision = continuation_transaction.classify_initial_guard_recovery_prefix(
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
            plan = continuation_recovery.build_initial_guard_recovery_plan(decision)
        except core.ContinuationError:
            raise
        except continuation_transaction.ContinuationRequestInvalid as exc:
            raise core.ContinuationError(
                str(exc),
                code="request_invalid",
                exit_code=2,
            ) from exc
        except (
            continuation_transaction.ContinuationCasConflict,
            continuation_transaction.ContinuationCanonicalJsonError,
            continuation_recovery.ContinuationRecoveryError,
        ) as exc:
            raise core.ContinuationError(
                str(exc),
                code="transaction_corrupt",
                exit_code=5,
            ) from exc

        try:
            yield InitialGuardRecoveryLockedContext(
                root=Path(root),
                runtime_root=runtime_root,
                operation_root=operation_root,
                operation_id=canonical_operation_id,
                package_locator=package_locator,
                candidate_marker_locator=candidate_marker_locator,
                snapshot=snapshot,
                decision=decision,
                plan=plan,
                _lock_session=lock_session,
            )
        finally:
            lock_session.active = False


def refresh_locked_initial_guard_recovery_context(
    locked: InitialGuardRecoveryLockedContext,
) -> InitialGuardRecoveryLockedContext:
    """Reopen and reclassify one §3.1 prefix without reacquiring the task lock.

    Callers may use this only while the surrounding
    :func:`locked_initial_guard_recovery_context` is still active.  Branch
    mutations deliberately do not receive a helper that releases/reacquires
    the task lock: after branch1/2/3 changes, the coordinator must reopen the
    durable prefix under the same lock and make its next decision from those
    fresh bytes.

    Runtime-path safety is revalidated on every refresh so a filesystem alias
    introduced between prefix reads cannot silently redirect the transaction
    root.  The returned value is a new immutable context; the previous
    snapshot/decision/plan remains historical evidence only.
    """

    core = _continuation()
    if not isinstance(locked, InitialGuardRecoveryLockedContext):
        raise core.ContinuationError(
            "initial guard recovery context is invalid",
            code="input_invalid",
            exit_code=2,
        )
    if not locked._lock_session.active:
        raise core.ContinuationError(
            "initial guard recovery task lock is no longer active",
            code="input_invalid",
            exit_code=2,
        )
    try:
        operation_root = continuation_transaction._resolve_runtime_locator(
            locked.runtime_root,
            f"transactions/{locked.operation_id}",
        )
        if operation_root != locked.operation_root:
            raise core.ContinuationError(
                "operation root changed during initial guard recovery",
                code="identity_conflict",
                exit_code=2,
            )
        snapshot = continuation_transaction.read_initial_guard_recovery_snapshot(
            locked.runtime_root,
            operation_root,
            package_locator=locked.package_locator,
            candidate_marker_locator=locked.candidate_marker_locator,
            live_guard_locator=continuation_transaction.TRANSACTION_GUARD_LOCATOR,
        )
        if snapshot.package["operation_id"] != locked.operation_id:
            raise core.ContinuationError(
                "operation_id does not match the durable transaction package",
                code="identity_conflict",
                exit_code=2,
            )
        decision = continuation_transaction.classify_initial_guard_recovery_prefix(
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
        plan = continuation_recovery.build_initial_guard_recovery_plan(decision)
    except core.ContinuationError:
        raise
    except continuation_transaction.ContinuationRequestInvalid as exc:
        raise core.ContinuationError(
            str(exc),
            code="request_invalid",
            exit_code=2,
        ) from exc
    except (
        continuation_transaction.ContinuationCasConflict,
        continuation_transaction.ContinuationCanonicalJsonError,
        continuation_recovery.ContinuationRecoveryError,
    ) as exc:
        raise core.ContinuationError(
            str(exc),
            code="transaction_corrupt",
            exit_code=5,
        ) from exc

    return InitialGuardRecoveryLockedContext(
        root=locked.root,
        runtime_root=locked.runtime_root,
        operation_root=operation_root,
        operation_id=locked.operation_id,
        package_locator=locked.package_locator,
        candidate_marker_locator=locked.candidate_marker_locator,
        snapshot=snapshot,
        decision=decision,
        plan=plan,
        _lock_session=locked._lock_session,
    )


def reconcile_observation(
    root: Path,
    task_id: str | None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    core = _continuation()
    status = core._status(root, task_id)
    paths = core._paths(root, task_id)
    control = status["control"]
    rounds = core._load_round_journal(paths, control)
    effects = core._load_effect_journal(paths, control)
    now = core._iso()
    if paths["coordination"].exists():
        coordination_state, _ = coordination_commands.refresh_coordination_timeouts(
            paths,
            control,
            now=now,
        )
        try:
            coordination_summary = continuation_coordination.summary(
                coordination_state,
                task_id=str(control["task_id"]),
                now=now,
            )
        except continuation_coordination.ContinuationCoordinationError as exc:
            raise coordination_commands.coordination_error(exc) from exc
        coordination_observation: Mapping[str, Any] = coordination_state
    else:
        # A synthesized empty coordination state has a moving updated_at and
        # would make a no-contention receipt stale on every subsequent read.
        coordination_observation = {
            "state": "absent",
            "task_id": str(control["task_id"]),
        }
        coordination_summary = {"challenges": []}
    observation = continuation_recovery.build_observation(
        status,
        rounds=rounds,
        effects=effects,
        coordination=coordination_observation,
        coordination_summary=coordination_summary,
        task_id=str(control["task_id"]),
    )
    return status, observation


def validate_recovery_effect_reconciliations(
    effect_journal: Mapping[str, Any],
    observation: Mapping[str, Any],
    *,
    task_id: str,
    receipt: Mapping[str, Any],
) -> list[dict[str, Any]]:
    core = _continuation()
    try:
        return continuation_recovery.validate_effect_reconciliations(
            effect_journal,
            observation,
            task_id=task_id,
            reconciliations=receipt.get("effect_reconciliations", []),
            owner_ended=receipt["assertions"].get("owner_ended") is True,
        )
    except continuation_recovery.ContinuationRecoveryError as exc:
        raise core.ContinuationError(str(exc), code=exc.code, exit_code=3) from exc


def apply_recovery_effect_reconciliations(
    effect_journal: Mapping[str, Any],
    *,
    task_id: str,
    generation: int,
    reconciliations: list[dict[str, Any]],
    reconcile_id: str,
    now: str,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    core = _continuation()
    try:
        return continuation_recovery.apply_effect_reconciliations(
            effect_journal,
            task_id=task_id,
            generation=generation,
            reconciliations=reconciliations,
            reconcile_id=reconcile_id,
            now=now,
        )
    except continuation_rounds.ContinuationRoundError as exc:
        raise core._round_error(exc) from exc


def validate_recovery_inputs(
    root: Path,
    paths: Mapping[str, Path],
    control: Mapping[str, Any],
    *,
    task_id: str | None,
    reconcile_id: str,
) -> tuple[
    dict[str, Any],
    dict[str, Any],
    dict[str, Any],
    dict[str, Any],
    list[dict[str, Any]],
]:
    core = _continuation()
    try:
        receipt = continuation_recovery.validate_reconcile_receipt(
            core._read_json(paths["reconcile"], label="reconcile")
        )
    except continuation_recovery.ContinuationRecoveryError as exc:
        raise core.ContinuationError(str(exc), code=exc.code) from exc
    if receipt["task_id"] != control["task_id"]:
        raise core.ContinuationError("reconcile receipt task mismatch", code="reconcile_invalid")
    if receipt["receipt_id"] != reconcile_id:
        raise core.ContinuationError(
            "reconcile receipt id does not match",
            code="reconcile_mismatch",
            exit_code=3,
        )
    if receipt["decision"] != "eligible":
        raise core.ContinuationError(
            "reconcile receipt does not authorize recovery",
            code="recovery_not_authorized",
            exit_code=3,
            details={"reasons": receipt["reasons"]},
        )
    status, observation = reconcile_observation(root, task_id)
    if dict(receipt["observation"]) != observation:
        raise core.ContinuationError(
            "continuation state changed after reconciliation",
            code="reconciliation_stale",
            exit_code=3,
            details={"recorded": receipt["observation"], "current": observation},
            next_actions=["Run `acf continuation reconcile` again against the current state."],
        )
    effect_journal = core._load_effect_journal(paths, control)
    effect_reconciliations = validate_recovery_effect_reconciliations(
        effect_journal,
        observation,
        task_id=str(control["task_id"]),
        receipt=receipt,
    )
    return receipt, status, observation, effect_journal, effect_reconciliations


def _bounded_unique_public_values(
    values: list[str] | None,
    *,
    field: str,
    core,
) -> list[str]:
    unique = list(dict.fromkeys(values or []))
    if len(unique) > core.MAX_LIST_ITEMS:
        raise core.ContinuationError(
            f"{field} exceeds the bounded continuation list limit",
            code="state_invalid",
        )
    return [core._validate_public_input_text(value, field=field) for value in unique]


def _bounded_public_values(
    values: list[str] | None,
    *,
    field: str,
    core,
) -> list[str]:
    items = list(values or [])
    if len(items) > core.MAX_LIST_ITEMS:
        raise core.ContinuationError(
            f"{field} exceeds the bounded continuation list limit",
            code="state_invalid",
        )
    return [core._validate_public_input_text(value, field=field) for value in items]


def _validate_reconcile_public_inputs(args: argparse.Namespace, core) -> dict[str, Any]:
    """Validate all reconcile arguments that do not require continuation state."""

    evidence_refs = _bounded_unique_public_values(
        args.evidence_ref,
        field="evidence_ref",
        core=core,
    )
    effect_keys = _bounded_public_values(args.effect_key, field="effect_key", core=core)
    effect_terminal_statuses = list(args.effect_terminal_status or [])
    effect_external_ids = _bounded_public_values(
        args.effect_external_id,
        field="effect_external_id",
        core=core,
    )
    effect_milestones = _bounded_public_values(
        args.effect_milestone,
        field="effect_milestone",
        core=core,
    )
    effect_evidence_refs = _bounded_unique_public_values(
        args.effect_evidence_ref,
        field="effect_evidence_ref",
        core=core,
    )
    if len(effect_terminal_statuses) > core.MAX_LIST_ITEMS:
        raise core.ContinuationError(
            "effect_terminal_status exceeds the bounded continuation list limit",
            code="state_invalid",
        )

    effect_requested = any(
        (effect_keys, effect_terminal_statuses, effect_external_ids, effect_milestones)
    ) or bool(args.effect_not_started) or bool(args.effect_local_terminal) or bool(effect_evidence_refs)
    if effect_requested:
        if not effect_keys or len(effect_keys) != len(effect_terminal_statuses):
            raise core.ContinuationError(
                "ownerless effect reconciliation requires one terminal status for each effect key",
                code="effect_reconcile_incomplete",
            )
        if args.effect_not_started and (len(effect_keys) != 1 or effect_external_ids):
            raise core.ContinuationError(
                "effect-not-started accepts exactly one effect key and cannot be combined with an external id",
                code="effect_identity_conflict",
            )
        if args.effect_not_started and args.effect_local_terminal:
            raise core.ContinuationError(
                "effect-not-started and effect-local-terminal are mutually exclusive",
                code="effect_identity_conflict",
            )
        if args.effect_local_terminal and effect_external_ids:
            raise core.ContinuationError(
                "effect-local-terminal cannot be combined with an external id",
                code="effect_identity_conflict",
            )
        if not args.effect_not_started and not args.effect_local_terminal and len(effect_external_ids) != len(effect_keys):
            raise core.ContinuationError(
                "ownerless effect reconciliation requires one external id for each effect key unless effect-not-started or effect-local-terminal is asserted",
                code="effect_reconcile_incomplete",
            )
        if effect_milestones and len(effect_milestones) != len(effect_keys):
            raise core.ContinuationError(
                "ownerless effect reconciliation requires either no milestones or one milestone for each effect key",
                code="effect_reconcile_incomplete",
            )

    accepted_head = (
        core._validate_public_input_text(args.accept_head, field="accepted_head")
        if args.accept_head is not None
        else None
    )
    if accepted_head is not None and not _FULL_GIT_OBJECT_ID_RE.fullmatch(accepted_head):
        raise core.ContinuationError(
            "accepted_head must be a full Git object id",
            code="reconcile_accepted_head_invalid",
            exit_code=3,
        )
    reason = (
        core._validate_public_input_text(args.reason, field="reason")
        if args.reason is not None
        else None
    )
    if args.record and reason is None:
        raise core.ContinuationError(
            "reason must be provided when recording reconciliation",
            code="state_invalid",
        )
    return {
        "evidence_refs": evidence_refs,
        "effect_keys": effect_keys,
        "effect_terminal_statuses": effect_terminal_statuses,
        "effect_external_ids": effect_external_ids,
        "effect_milestones": effect_milestones,
        "effect_evidence_refs": effect_evidence_refs,
        "effect_requested": effect_requested,
        "accepted_head": accepted_head,
        "reason": reason,
    }


def continuation_reconcile_command(args: argparse.Namespace) -> int:
    core = _continuation()

    def operation() -> dict[str, Any]:
        validated = _validate_reconcile_public_inputs(args, core)
        root = core._workspace_root(args.path)
        paths = core._paths(root, args.task_id)
        with core._state_lock(paths["lock"]):
            status, observation = reconcile_observation(root, args.task_id)
            evidence_refs = validated["evidence_refs"]
            effect_keys = validated["effect_keys"]
            effect_terminal_statuses = validated["effect_terminal_statuses"]
            effect_external_ids = validated["effect_external_ids"]
            effect_milestones = validated["effect_milestones"]
            effect_evidence_refs = validated["effect_evidence_refs"]
            effect_requested = bool(validated["effect_requested"])
            effect_reconciliations: list[dict[str, Any]] = []
            if effect_requested:
                effects = core._load_effect_journal(paths, status["control"], require_existing=True)
                try:
                    for index, effect_key in enumerate(effect_keys):
                        effect_reconciliations.append(
                            continuation_recovery.build_effect_reconciliation(
                                effects,
                                observation,
                                task_id=str(status["control"]["task_id"]),
                                logical_key=effect_key,
                                external_id=(
                                    None
                                    if args.effect_not_started or args.effect_local_terminal
                                    else effect_external_ids[index]
                                ),
                                terminal_status=str(effect_terminal_statuses[index]),
                                milestone=(
                                    effect_milestones[index]
                                    if effect_milestones
                                    else None
                                ),
                                evidence_refs=effect_evidence_refs,
                                owner_ended=bool(args.owner_ended),
                                not_started=bool(args.effect_not_started),
                                local_terminal=bool(args.effect_local_terminal),
                            )
                        )
                except continuation_recovery.ContinuationRecoveryError as exc:
                    raise core.ContinuationError(str(exc), code=exc.code) from exc
            accepted_head = validated["accepted_head"]
            decision, reasons = continuation_recovery.reconcile_decision(
                status,
                observation,
                owner_ended=bool(args.owner_ended),
                accepted_head=accepted_head,
                evidence_refs=evidence_refs,
                effect_reconciliations=effect_reconciliations,
            )
            result: dict[str, Any] = {
                "status": "reconciled",
                "decision": decision,
                "eligible_for_recover": decision == "eligible",
                "reasons": reasons,
                "observation": observation,
                "assertions": {
                    "owner_ended": bool(args.owner_ended),
                    "accepted_head": accepted_head,
                },
                "evidence_refs": evidence_refs,
                "effect_reconciliations": effect_reconciliations,
                "recorded": False,
            }
            if args.record:
                reason = validated["reason"]
                receipt = {
                    "schema_version": continuation_recovery.RECONCILE_SCHEMA,
                    "receipt_id": str(uuid.uuid4()),
                    "task_id": status["control"]["task_id"],
                    "created_at": core._iso(),
                    "decision": decision,
                    "reasons": reasons,
                    "reason": reason,
                    "evidence_refs": evidence_refs,
                    "assertions": result["assertions"],
                    "observation": observation,
                }
                if effect_reconciliations:
                    receipt["effect_reconciliations"] = effect_reconciliations
                core._write_json(paths["reconcile"], receipt)
                result["recorded"] = True
                result["receipt"] = receipt
            return result

    return core._guarded(args, "continuation reconcile", operation)


def register_recovery_parsers(subparsers, add_json_argument) -> None:
    reconcile = subparsers.add_parser(
        "reconcile",
        help="classify an interrupted round, including bounded dirty ownership, and optionally record an auditable recovery decision",
        description="Classify an interrupted round using lease/effect/workspace ownership evidence and optionally record an auditable recovery decision.",
    )
    reconcile.add_argument("path", nargs="?", type=Path)
    reconcile.add_argument("--task-id", default=None)
    reconcile.add_argument("--owner-ended", action="store_true")
    reconcile.add_argument("--accept-head", default=None)
    reconcile.add_argument("--evidence-ref", action="append", default=None)
    reconcile.add_argument(
        "--effect-key",
        action="append",
        default=None,
        help="existing deterministic effect key to reconcile from external terminal evidence; repeat with the matching terminal-status/external-id to reconcile multiple effects atomically",
    )
    reconcile.add_argument(
        "--effect-terminal-status",
        action="append",
        choices=tuple(sorted(continuation_rounds.TERMINAL_EFFECT_STATUSES)),
        default=None,
        help="authoritatively observed terminal status for an effect; repeat in the same order as --effect-key",
    )
    reconcile.add_argument(
        "--effect-external-id",
        action="append",
        default=None,
        help="existing durable external identity; repeat in the same order as --effect-key and each value must exactly match the prepared effect",
    )
    reconcile.add_argument(
        "--effect-not-started",
        action="store_true",
        help="assert that a still-prepared effect never crossed the external submission boundary; requires failed status, no external id, and external authority evidence",
    )
    reconcile.add_argument(
        "--effect-local-terminal",
        action="store_true",
        help=(
            "assert that one or more prepared/active effects with no external id are local deterministic actions "
            "whose durable local authority evidence proves terminal completion/failure; unknown effects remain rejected"
        ),
    )
    reconcile.add_argument(
        "--effect-milestone",
        action="append",
        default=None,
        help="compact terminal milestone to record if recovery succeeds; when repeated effect keys are used, provide one milestone per key or omit milestones",
    )
    reconcile.add_argument(
        "--effect-evidence-ref",
        action="append",
        default=None,
        help="external authority evidence for the terminal effect observation; can be repeated",
    )
    reconcile.add_argument("--reason", default=None)
    reconcile.add_argument("--record", action="store_true")
    add_json_argument(reconcile)
    reconcile.set_defaults(func=continuation_reconcile_command)

    recover = subparsers.add_parser(
        "recover",
        help="fence an interrupted owner and transfer evidence-backed WIP using one eligible reconcile receipt",
        description="Fence an interrupted owner and transfer evidence-backed write intent/WIP ownership using one eligible reconcile receipt.",
    )
    recover.add_argument("path", nargs="?", type=Path)
    recover.add_argument("--task-id", default=None)
    recover.add_argument("--reconcile-id", required=True)
    recover.add_argument("--runner-id", required=True)
    recover.add_argument("--ttl-minutes", type=int, default=None)
    add_json_argument(recover)
    recover.set_defaults(func=_continuation().continuation_recover_command)


__all__ = [
    "INITIAL_GUARD_RECOVERY_LOCK_TIMEOUT_SECONDS",
    "InitialGuardRecoveryLockedContext",
    "continuation_reconcile_command",
    "locked_initial_guard_recovery_context",
    "refresh_locked_initial_guard_recovery_context",
    "reconcile_observation",
    "register_recovery_parsers",
]
