"""Read-only Continuation operation query command implementation.

The recovery command module remains the compatibility facade and injects its
current exact-record reader on every invocation.  This preserves existing
fault-injection seams without importing that facade back into this module.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any, Callable, Mapping

from ai_context_framework import continuation_transaction
from ai_context_framework.json_contract import json_enabled, print_json, set_result_payload
from ai_context_framework.sensitive_data import sanitize_public_payload


ContinuationFactory = Callable[[], Any]
QueryRecord = Callable[..., dict[str, Any] | None]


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
        print(f"{result['operation_existence']}: {result['operation']['operation_state']} ({result['routing']})")
        if result["error_code"]:
            print(result["error_code"])
        for action in result["next_actions"]:
            print(f"next_action: {action}")
    return result["exit_code"]


__all__ = []
