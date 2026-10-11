"""Owner-authenticated operation abort command and operation parser wiring.

The durable transaction primitives remain in the continuation transaction
facade/foundations.  This module owns only the bounded CLI orchestration and
keeps the already-near-limit query/recovery command modules below the package
size gate.
"""

from __future__ import annotations

import argparse
import hmac
from pathlib import Path
from typing import Any, Mapping

from ai_context_framework import continuation_transaction
from ai_context_framework.commands import continuation_workspace as workspace_commands
from ai_context_framework.commands.continuation_operation import (
    _OperationQueryCorrupt,
    _emit_operation_result,
    _observe_operation_query,
    _operation_query_result,
    _reset_operation_query_to_unknown,
)


def _query_record(runtime_root: Path, locator: str, validator) -> dict[str, Any] | None:
    """Read one optional canonical record without collapsing unknown to absent."""

    transaction = continuation_transaction
    path = transaction._resolve_runtime_locator(Path(runtime_root), locator)
    observation, record = transaction._observe_optional_canonical_record(
        path,
        validator,
    )
    if observation == "unknown":
        raise transaction.ContinuationLookupIncomplete(
            "owner abort evidence is unreadable or invalid",
            path=path,
        )
    return record


def _authorization_error(core, message: str):
    return core.ContinuationError(
        message,
        code="authorization_required",
        exit_code=3,
    )


def _assert_owner_matches_package(
    args: argparse.Namespace,
    core,
    root: Path,
    paths: Mapping[str, Path],
    package: Mapping[str, Any],
    guard: Mapping[str, Any],
) -> None:
    """Authenticate the supplied current owner and bind it to package/guard."""

    control = core._load_control(paths, root)
    snapshot = core._lease_snapshot(paths, control)
    lease, context = workspace_commands.assert_owner_context(
        args,
        paths,
        root=root,
        control=control,
        snapshot=snapshot,
        record_activity=False,
    )
    if (
        lease.get("lease_id") != package["lease_id"]
        or lease.get("generation") != package["generation"]
        or guard["lease_id"] != package["lease_id"]
        or guard["generation"] != package["generation"]
    ):
        raise _authorization_error(
            core,
            "current owner does not match the immutable transaction identity",
        )
    verifier = lease.get("fence_token_hash")
    if not isinstance(verifier, str) or not hmac.compare_digest(
        verifier,
        package["credential_verifier_digest"],
    ):
        raise _authorization_error(
            core,
            "current owner credential does not match the transaction package",
        )
    source = package["cleanup_intent_source"]
    expected_runner = source.get("runner_id")
    if expected_runner is not None and context.runner_id != expected_runner:
        raise _authorization_error(
            core,
            "current owner runner does not match the transaction package",
        )
    expected_context_id = source.get("owner_context_id")
    if expected_context_id is not None and context.context_id != expected_context_id:
        raise _authorization_error(
            core,
            "current owner context does not match the transaction package",
        )


def _dedupe_paths(*groups) -> list[str]:
    ordered: list[str] = []
    for group in groups:
        for value in group:
            if value not in ordered:
                ordered.append(value)
    return ordered


def continuation_operation_abort_command(args: argparse.Namespace) -> int:
    """Owner-authenticated prepared/original abort with durable recovery."""

    core = workspace_commands._continuation()
    transaction = continuation_transaction
    result = _operation_query_result("continuation operation abort")

    def mark_error(
        *,
        code: str,
        exit_code: int,
        routing: str,
        action: str,
        disposition: str,
        review_required: bool = True,
    ) -> None:
        result.update({
            "error_code": code,
            "exit_code": exit_code,
            "ok": False,
            "routing": routing,
            "review_required": review_required,
            "call_disposition": disposition,
        })
        if code not in result["warnings"]:
            result["warnings"].append(code)
        if action not in result["next_actions"]:
            result["next_actions"].append(action)

    try:
        operation_id = args.operation_id
        if operation_id is None:
            raise core.ContinuationError(
                "Pass --operation-id for owner-authenticated abort.",
                code="input_invalid",
                exit_code=2,
            )
        try:
            transaction.candidate_marker_locator(operation_id)
        except transaction.ContinuationCanonicalJsonError as exc:
            raise core.ContinuationError(
                "The abort operation identity is invalid.",
                code="input_invalid",
                exit_code=2,
            ) from exc

        result["operation"]["operation_id"] = operation_id
        root = core._workspace_root(args.path)
        paths = core._paths(root, args.task_id)
        runtime_root = Path(paths["directory"])
        with core._state_lock(paths["lock"]):
            lookup = transaction.direct_lookup_operation(runtime_root, operation_id)
            if lookup["status"] == "absent":
                result.update({
                    "operation_existence": "absent",
                    "error_code": "operation_not_found",
                    "exit_code": 2,
                    "ok": False,
                    "routing": "fail_closed",
                    "call_disposition": "queried",
                })
                result["next_actions"].append("verify_operation_identity")
            elif lookup["status"] == "terminal":
                _observe_operation_query(
                    runtime_root,
                    lookup,
                    result,
                    query_record=_query_record,
                )
                receipt = lookup["terminal_receipt"]
                assert receipt is not None
                if (
                    receipt["terminal_outcome"] != "aborted"
                    or receipt["domain_outcome"] != "owner_authorized_abort"
                ):
                    mark_error(
                        code="transaction_restricted",
                        exit_code=4,
                        routing="review",
                        action="preserve_existing_terminal_result",
                        disposition="replayed",
                    )
                else:
                    guard = _query_record(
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
                                action="review_terminal_abort_prefix",
                                disposition="replayed",
                            )
                    elif guard["operation_id"] != operation_id:
                        mark_error(
                            code="transaction_restricted",
                            exit_code=4,
                            routing="review",
                            action="preserve_successor_guard",
                            disposition="replayed",
                        )
                    else:
                        recovered = transaction.recover_terminal_own_guard(
                            runtime_root,
                            operation_id,
                            guard,
                            updated_at=core._iso(),
                        )
                        post_lookup = transaction.direct_lookup_operation(
                            runtime_root,
                            operation_id,
                        )
                        post = _operation_query_result(
                            "continuation operation abort"
                        )
                        _observe_operation_query(
                            runtime_root,
                            post_lookup,
                            post,
                            query_record=_query_record,
                        )
                        post["runtime_changed_files"] = list(
                            recovered["runtime_changed_files"]
                        )
                        status = recovered["status"]
                        post["call_disposition"] = (
                            "resumed"
                            if status == "own_guard_cleared"
                            else "replayed"
                            if status == "successor_preserved"
                            else "replayed"
                        )
                        if status == "successor_preserved":
                            post.update({
                                "error_code": "transaction_restricted",
                                "exit_code": 4,
                                "ok": False,
                                "routing": "review",
                                "review_required": True,
                            })
                            post["warnings"].append("transaction_restricted")
                            post["next_actions"].append(
                                "preserve_successor_guard"
                            )
                        result = post
            else:
                _observe_operation_query(
                    runtime_root,
                    lookup,
                    result,
                    query_record=_query_record,
                )
                package = _query_record(
                    runtime_root,
                    f"transactions/{operation_id}/package.json",
                    transaction.validate_transaction_package,
                )
                guard = _query_record(
                    runtime_root,
                    transaction.TRANSACTION_GUARD_LOCATOR,
                    transaction.validate_transaction_guard,
                )
                if package is None or guard is None:
                    raise transaction.ContinuationLookupIncomplete(
                        "owner abort package or live guard is missing"
                    )
                if guard["operation_id"] != operation_id:
                    mark_error(
                        code="transaction_restricted",
                        exit_code=4,
                        routing="review",
                        action="preserve_successor_guard",
                        disposition="queried",
                    )
                elif not (
                    guard["state"] == "prepared"
                    and guard["active_plan_kind"] == "original"
                    and guard["resolution_id"] is None
                    and guard["commit_started"] is False
                    and guard["commit_started_at"] is None
                ):
                    mark_error(
                        code="transaction_restricted",
                        exit_code=4,
                        routing="review",
                        action="recover_exact_prepared_original_before_abort",
                        disposition="queried",
                    )
                else:
                    _assert_owner_matches_package(
                        args,
                        core,
                        root,
                        paths,
                        package,
                        guard,
                    )
                    first = transaction.recover_original_guard_to_prepared(
                        runtime_root,
                        operation_id,
                        guard,
                        updated_at=core._iso(),
                    )
                    prepared = first["guard"]
                    _assert_owner_matches_package(
                        args,
                        core,
                        root,
                        paths,
                        package,
                        prepared,
                    )
                    fresh = transaction.recover_original_guard_to_prepared(
                        runtime_root,
                        operation_id,
                        prepared,
                        updated_at=core._iso(),
                    )
                    prepared = fresh["guard"]
                    if not (
                        prepared["state"] == "prepared"
                        and prepared["active_plan_kind"] == "original"
                        and prepared["resolution_id"] is None
                        and prepared["commit_started"] is False
                        and prepared["commit_started_at"] is None
                    ):
                        raise transaction.ContinuationCanonicalJsonError(
                            "owner abort fresh prepared guard is ineligible"
                        )
                    authority = _query_record(
                        runtime_root,
                        "lookup-authority.json",
                        transaction.validate_lookup_authority,
                    )
                    if (
                        authority is None
                        or authority["state"] != "clean"
                        or authority["pending"] is not None
                    ):
                        raise transaction.ContinuationLookupIncomplete(
                            "owner abort requires clean lookup authority"
                        )
                    transaction.verify_lookup_guard_cancellation_chain(
                        runtime_root,
                        authority,
                    )
                    _assert_owner_matches_package(
                        args,
                        core,
                        root,
                        paths,
                        package,
                        prepared,
                    )
                    live = _query_record(
                        runtime_root,
                        transaction.TRANSACTION_GUARD_LOCATOR,
                        transaction.validate_transaction_guard,
                    )
                    if (
                        live is None
                        or transaction.canonical_json_bytes(live)
                        != transaction.canonical_json_bytes(prepared)
                    ):
                        raise transaction.ContinuationCasConflict(
                            transaction._resolve_runtime_locator(
                                runtime_root,
                                transaction.TRANSACTION_GUARD_LOCATOR,
                            )
                        )
                    current_authority = _query_record(
                        runtime_root,
                        "lookup-authority.json",
                        transaction.validate_lookup_authority,
                    )
                    if (
                        current_authority is None
                        or transaction.canonical_json_bytes(current_authority)
                        != transaction.canonical_json_bytes(authority)
                    ):
                        raise transaction.ContinuationCasConflict(
                            transaction._resolve_runtime_locator(
                                runtime_root,
                                "lookup-authority.json",
                            )
                        )
                    published_at = core._iso()
                    receipt_seed = transaction.build_terminal_receipt(
                        package,
                        terminal_outcome="aborted",
                        domain_outcome="owner_authorized_abort",
                        published_at=published_at,
                    )
                    receipt_result, receipt_locator, _receipt = (
                        transaction.publish_terminal_receipt(
                            runtime_root,
                            receipt_seed,
                        )
                    )
                    terminal = transaction.recover_terminal_own_guard(
                        runtime_root,
                        operation_id,
                        prepared,
                        updated_at=published_at,
                    )
                    post_lookup = transaction.direct_lookup_operation(
                        runtime_root,
                        operation_id,
                    )
                    if post_lookup["status"] != "terminal":
                        raise transaction.ContinuationLookupIncomplete(
                            "owner abort terminal receipt disappeared"
                        )
                    post = _operation_query_result(
                        "continuation operation abort"
                    )
                    _observe_operation_query(
                        runtime_root,
                        post_lookup,
                        post,
                        query_record=_query_record,
                    )
                    receipt_changes = (
                        [receipt_locator]
                        if receipt_result == "created"
                        else []
                    )
                    post["runtime_changed_files"] = _dedupe_paths(
                        first["runtime_changed_files"],
                        fresh["runtime_changed_files"],
                        receipt_changes,
                        terminal["runtime_changed_files"],
                    )
                    post["transaction"]["transaction_integrity"] = "all_before"
                    post["call_disposition"] = (
                        "resumed"
                        if post["runtime_changed_files"]
                        else "replayed"
                    )
                    if terminal["status"] == "successor_preserved":
                        post.update({
                            "error_code": "transaction_restricted",
                            "exit_code": 4,
                            "ok": False,
                            "routing": "review",
                            "review_required": True,
                        })
                        post["warnings"].append("transaction_restricted")
                        post["next_actions"].append("preserve_successor_guard")
                    result = post
    except core.ContinuationBusy:
        _reset_operation_query_to_unknown(result)
        mark_error(
            code="state_busy",
            exit_code=3,
            routing="retry_same_request",
            action="retry_same_abort",
            disposition="queried",
            review_required=False,
        )
    except core.ContinuationError as exc:
        if exc.code == "state_busy":
            _reset_operation_query_to_unknown(result)
            mark_error(
                code="state_busy",
                exit_code=3,
                routing="retry_same_request",
                action="retry_same_abort",
                disposition="queried",
                review_required=False,
            )
        elif exc.code in {
            "authorization_required",
            "owner_context_required",
            "owner_context_unavailable",
            "owner_context_binding_mismatch",
            "lease_not_active",
            "lease_expired",
            "lease_generation_mismatch",
            "fence_token_mismatch",
        }:
            mark_error(
                code="authorization_required",
                exit_code=3,
                routing="fail_closed",
                action="review_existing_transaction_before_retry_or_refresh",
                disposition="queried",
                review_required=False,
            )
        else:
            mark_error(
                code="input_invalid",
                exit_code=2,
                routing="fail_closed",
                action="verify_abort_identity",
                disposition="queried",
                review_required=False,
            )
    except _OperationQueryCorrupt as exc:
        mark_error(
            code="transaction_corrupt",
            exit_code=5,
            routing="fail_closed",
            action="review_corrupt_transaction_evidence",
            disposition="queried",
        )
        review_action = "review_existing_transaction_before_retry_or_refresh"
        if (
            result["operation_existence"] == "present"
            and review_action not in result["next_actions"]
        ):
            result["next_actions"].append(review_action)
        if str(exc) not in result["warnings"]:
            result["warnings"].append(str(exc))
    except transaction.ContinuationTargetBeforeImageDrift:
        mark_error(
            code="transaction_restricted",
            exit_code=4,
            routing="review",
            action="review_target_before_images",
            disposition="queried",
        )
    except transaction.ContinuationCasConflict:
        mark_error(
            code="transaction_guard_changed",
            exit_code=3,
            routing="fail_closed",
            action="review_existing_transaction_before_retry_or_refresh",
            disposition="queried",
            review_required=False,
        )
    except transaction.ContinuationLookupIncomplete:
        _reset_operation_query_to_unknown(result)
        mark_error(
            code="operation_lookup_incomplete",
            exit_code=4,
            routing="review",
            action="review_lookup_completeness",
            disposition="queried",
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
            disposition="queried",
        )
        review_action = "review_existing_transaction_before_retry_or_refresh"
        if (
            result["operation_existence"] == "present"
            and review_action not in result["next_actions"]
        ):
            result["next_actions"].append(review_action)
    except transaction.ContinuationIdempotencyConflict:
        mark_error(
            code="idempotency_conflict",
            exit_code=2,
            routing="fail_closed",
            action="preserve_existing_terminal_result",
            disposition="conflict",
        )
    except Exception:
        result["formal_operation_created"] = None
        mark_error(
            code="internal_error",
            exit_code=70,
            routing="fail_closed",
            action="investigate_owner_abort_failure",
            disposition="indeterminate",
        )
        review_action = "review_existing_transaction_before_retry_or_refresh"
        if (
            result["operation_existence"] == "present"
            and review_action not in result["next_actions"]
        ):
            result["next_actions"].append(review_action)
    return _emit_operation_result(args, result)


def register_operation_parsers(
    subparsers,
    add_json_argument,
    *,
    query_handler,
    recover_handler,
) -> None:
    """Register exact operation query, recovery and owner-abort commands."""

    operation = subparsers.add_parser(
        "operation",
        help="exact durable operation queries and bounded recovery",
    )
    commands = operation.add_subparsers(dest="operation_query", required=True)
    for name in ("find", "status", "diagnose"):
        query = commands.add_parser(
            name,
            help=f"read-only {name} by exactly one operation or request identity",
        )
        query.add_argument("path", nargs="?", type=Path)
        query.add_argument("--task-id", default=None)
        query.add_argument("--operation-id", default=None)
        query.add_argument("--request-id", default=None)
        add_json_argument(query)
        query.set_defaults(func=query_handler, suppress_usage_log=True)

    recover = commands.add_parser(
        "recover",
        help=(
            "repair terminal responsibility or Protocol 3.1 initial guard "
            "publication metadata"
        ),
    )
    recover.add_argument("path", nargs="?", type=Path)
    recover.add_argument("--task-id", default=None)
    recover.add_argument("--operation-id", default=None)
    add_json_argument(recover)
    recover.set_defaults(func=recover_handler, suppress_usage_log=True)

    abort = commands.add_parser(
        "abort",
        help="abort one exact prepared/original operation as its current owner",
    )
    abort.add_argument("path", nargs="?", type=Path)
    abort.add_argument("--task-id", default=None)
    abort.add_argument("--operation-id", default=None)
    abort.add_argument("--owner-file", default=None)
    add_json_argument(abort)
    abort.set_defaults(
        func=continuation_operation_abort_command,
        suppress_usage_log=True,
    )


__all__ = [
    "continuation_operation_abort_command",
    "register_operation_parsers",
]
