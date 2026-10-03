"""Release and graceful-handoff adapter for continuation owners."""

from __future__ import annotations

import argparse
from typing import Any

from ai_context_framework import (
    continuation_release_atomic,
    continuation_rounds,
    continuation_workspace,
)
from ai_context_framework.commands import continuation as core
from ai_context_framework.commands import continuation_coordination as continuation_coordination_commands
from ai_context_framework.commands import continuation_workspace as continuation_workspace_commands


def continuation_release_command(args: argparse.Namespace) -> int:
    def operation() -> dict[str, Any]:
        root = core._workspace_root(args.path)
        paths = core._paths(root, args.task_id)
        with core._state_lock(paths["lock"]):
            handoff = bool(getattr(args, "handoff", False))
            if handoff and args.final_status is not None:
                raise core.ContinuationError(
                    "--handoff is mutually exclusive with --final-status",
                    code="continuation_release_mode_conflict",
                )

            control = core._load_control(paths, root)
            snapshot = core._lease_snapshot(paths, control)
            lease, owner_context = continuation_workspace_commands.assert_owner_context(
                args,
                paths,
                root=root,
                control=control,
                snapshot=snapshot,
                record_activity=False,
            )
            generation = lease.get("generation")
            round_journal: dict[str, Any] | None = None
            if generation is not None:
                round_journal = core._load_round_journal(paths, control, require_existing=True)
            state = core._load_state(paths)
            git = core._git_identity(root)
            workspace_manifest = continuation_workspace_commands.load_workspace_manifest(paths, control)
            workspace_snapshot = continuation_workspace_commands.workspace_current_snapshot(root)
            workspace_summary: dict[str, Any] | None = None
            workspace_release_blocked = False
            workspace_block_reason: str | None = None
            if workspace_manifest is not None:
                try:
                    workspace_manifest = continuation_workspace.handoff_generation(
                        workspace_manifest,
                        task_id=str(control["task_id"]),
                        snapshot=workspace_snapshot,
                        now=core._iso(),
                    )
                except continuation_workspace.ContinuationWorkspaceError as exc:
                    raise continuation_workspace_commands.workspace_error(exc) from exc
                workspace_summary = continuation_workspace.summary(
                    workspace_manifest,
                    task_id=str(control["task_id"]),
                )
                workspace_release_blocked = bool(workspace_summary["has_conflicts"])
                if workspace_release_blocked:
                    workspace_block_reason = "workspace_conflict"
            elif workspace_snapshot["entries"]:
                workspace_release_blocked = True
                workspace_block_reason = "workspace_provenance_missing"

            pause = core._read_json(paths["pause"], label="pause") if paths["pause"].exists() else None
            outcome = "released"
            if pause is not None:
                state["status"] = "paused"
                state["next_action"] = "Wait for an explicit continuation resume action."
                outcome = "released_to_paused"
            elif workspace_release_blocked:
                state["status"] = "reconciling"
                state["next_action"] = "Reconcile ambiguous workspace ownership before another round."
                state["verification"] = core._append_unique(
                    state["verification"],
                    [f"Release failed closed because {workspace_block_reason or 'workspace ownership is ambiguous'}."],
                )
                outcome = "released_to_reconciling"
            else:
                if handoff:
                    if state["status"] != "running":
                        raise core.ContinuationError(
                            "--handoff requires the continuation state to remain running",
                            code="continuation_handoff_state_invalid",
                        )
                    outcome = "released_to_running_handoff"
                else:
                    final_status = args.final_status
                    if final_status is None:
                        final_status = "ready" if state["status"] == "running" else state["status"]
                    if final_status not in core.STATE_STATUSES - {"running"}:
                        raise core.ContinuationError("invalid final status", code="state_invalid")
                    state["status"] = final_status
                if args.stage:
                    state["stage"] = core._validate_public_input_text(args.stage, field="stage")
                if args.next_action:
                    state["next_action"] = core._validate_public_input_text(
                        args.next_action,
                        field="next_action",
                    )
                verification = [
                    core._validate_public_input_text(value, field="verification")
                    for value in (args.verification or [])
                ]
                state["verification"] = core._append_unique(state["verification"], verification)

            release_now = core._iso()
            finished_round: dict[str, Any] | None = None
            if round_journal is not None:
                try:
                    round_journal, finished_round = continuation_rounds.finish_round(
                        round_journal,
                        task_id=str(control["task_id"]),
                        generation=core._require_fenced_generation(lease),
                        lease_id=str(lease["lease_id"]),
                        reconciling=state["status"] == "reconciling",
                        milestone=outcome,
                        evidence_refs=[],
                        now=release_now,
                    )
                except continuation_rounds.ContinuationRoundError as exc:
                    raise core._round_error(exc) from exc
            state["updated_at"] = release_now
            state = core._validate_state(core._compact_state_lists(state))
            receipt = {
                "schema_version": core.RECEIPT_SCHEMA,
                "task_id": control["task_id"],
                "lease_id": lease["lease_id"],
                "runner_id": lease["runner_id"],
                "generation": lease.get("generation"),
                "workspace_root": str(root),
                "branch": git["branch"],
                "head_before": lease["head"],
                "head_after": git["head"],
                "started_at": lease["issued_at"],
                "released_at": release_now,
                "outcome": outcome,
                "state_status": state["status"],
                "state_stage": state["stage"],
                "dirty_entries": git["dirty_entries"],
            }
            coordination_after_image, coordination_resolution = (
                continuation_coordination_commands.plan_owner_release(
                    paths,
                    control,
                    lease,
                    now=release_now,
                )
            )
            mutations = continuation_release_atomic.ReleasePlanBuilder(paths).build(
                state=state,
                round_journal=round_journal,
                workspace_manifest=workspace_manifest,
                receipt=receipt,
                coordination_after_image=coordination_after_image,
            )
            try:
                continuation_release_atomic.ExceptionAtomicReleaseExecutor().execute(mutations)
            except continuation_release_atomic.ReleaseRollbackError as exc:
                rollback_failed = ", ".join(exc.failed_paths)
                raise core.ContinuationError(
                    (
                        "continuation release failed and rollback could not restore every canonical target. "
                        f"Failed path: {exc.path}. Rollback failed paths: {rollback_failed}. "
                        "Preserve the continuation state and audit the reported paths before retrying."
                    ),
                    code="continuation_release_rollback_failed",
                    exit_code=5,
                    details={
                        "failed_path": str(exc.path),
                        "rollback_failed_paths": list(exc.failed_paths),
                    },
                    next_actions=[
                        "Stop automatic business writes and preserve the continuation state.",
                        "Run a fresh audit of the reported paths before any retry.",
                    ],
                ) from exc
            except continuation_release_atomic.ReleaseCommitError as exc:
                raise core.ContinuationError(
                    "continuation release failed; canonical before-images were restored",
                    code="continuation_release_commit_failed",
                    exit_code=5,
                    details={
                        "failed_path": str(exc.path),
                        "rollback_succeeded": True,
                        "cause_type": type(exc.__cause__).__name__ if exc.__cause__ else None,
                    },
                ) from exc
            except continuation_release_atomic.ReleaseSnapshotError as exc:
                raise core.ContinuationError(
                    "continuation release could not snapshot its canonical write-set",
                    code="continuation_release_snapshot_failed",
                    exit_code=5,
                    details={"failed_path": str(exc.path)},
                ) from exc
            try:
                owner_context_revoked = continuation_workspace_commands.continuation_owner_context.revoke_owner_context(
                    owner_context,
                    paths["directory"],
                )
            except BaseException:
                owner_context_revoked = False
            result = {
                "ok": outcome in {"released", "released_to_running_handoff"},
                "status": outcome,
                "state": state,
                "receipt": receipt,
                "round": finished_round,
                "workspace": workspace_summary,
                "coordination_resolution": coordination_resolution,
                "owner_context_cleanup": {
                    "revoked": owner_context_revoked,
                    "authorization_already_invalidated": True,
                },
                "next_action": state["next_action"],
            }
            if not owner_context_revoked:
                cleanup_warning = (
                    "Owner context cleanup was incomplete after the lease was invalidated; "
                    "remove the local capability file as secret hygiene."
                )
                result["warnings"] = [cleanup_warning]
                result["message"] = cleanup_warning
            return result

    return core._guarded(args, "continuation release", operation)


def register_release_parser(subparsers, add_json_argument) -> None:
    parser = subparsers.add_parser(
        "release",
        help="finish a round, record a receipt, and release the active lease",
    )
    parser.add_argument("path", nargs="?", type=core.Path)
    parser.add_argument("--task-id", default=None)
    parser.add_argument("--owner-file", default=None)
    parser.add_argument(
        "--handoff",
        action="store_true",
        help=(
            "release the active owner for a graceful session handoff while preserving a running "
            "long-lived mission; mutually exclusive with --final-status"
        ),
    )
    parser.add_argument(
        "--final-status",
        choices=tuple(sorted(core.STATE_STATUSES - {"running"})),
        default=None,
    )
    parser.add_argument("--stage", default=None)
    parser.add_argument("--next-action", default=None)
    parser.add_argument("--verification", action="append", default=None)
    add_json_argument(parser)
    parser.set_defaults(func=continuation_release_command)


__all__ = ["continuation_release_command", "register_release_parser"]
