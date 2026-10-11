"""Dependency-light initial-guard recovery contracts and pure classifier.

This module owns the immutable value objects and pure durable-prefix classifier
shared by initial-guard recovery.  It intentionally performs no I/O and imports
no transaction facade or command module, so the compatibility facade can
re-export the exact same objects without an import cycle.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

from ai_context_framework.continuation_transaction_contracts import (
    ContinuationCanonicalJsonError,
    ContinuationCasConflict,
    ContinuationLookupIncomplete,
    ContinuationTargetBeforeImageDrift,
    _require_safe_identity,
    canonical_json_bytes,
    validate_transaction_package,
    workspace_content_digest,
)
from ai_context_framework.continuation_transaction_guard import (
    _require_transaction_guard_locator,
    _validate_lookup_pending,
    advance_guard_publication_to_published,
    advance_lookup_authority_to_publishing_create,
    build_initial_transaction_guard,
    candidate_marker_locator,
    complete_lookup_authority_publication,
    guard_history_locator,
    initial_guard_publication_digest,
    lookup_authority_record_digest,
    persist_guard_publication_cas,
    publish_live_guard_from_lookup_pending,
    transaction_guard_digest,
    validate_candidate_marker,
    validate_guard_publication_progress_record,
    validate_lookup_authority,
    validate_transaction_guard,
)
from ai_context_framework.continuation_transaction_storage import (
    _observe_optional_canonical_record,
    _read_canonical_record,
    _require_exact_artifact_bytes,
)


@dataclass(frozen=True)
class InitialGuardRecoveryPrefixDecision:
    """Pure classification of one already-durable initial-guard prefix.

    A decision never grants write authority.  The state-lock orchestrator must
    obtain the branch-specific fresh proofs before invoking any mutating helper.
    """

    kind: str
    reason: str


@dataclass(frozen=True)
class InitialGuardRecoverySnapshot:
    """Fresh durable inputs for Protocol §3.1 prefix classification.

    Required lineage artifacts are reopened from disk and validated before the
    snapshot is returned.  Optional live guard / terminal receipt observations
    preserve the distinction between verified absence and an unreadable or
    otherwise unknown state so recovery cannot turn I/O ambiguity into
    permission to write.
    """

    package: dict[str, Any]
    marker: dict[str, Any]
    publication: dict[str, Any]
    proposal: dict[str, Any]
    authority: dict[str, Any]
    proposal_locator: str
    live_guard_locator: str
    live_guard_observation: str
    live_guard: dict[str, Any] | None
    terminal_receipt_locator: str
    receipt_observation: str


ORIGINAL_GUARD_RECOVERY_STATES = frozenset(
    {"needs_recovery", "needs_workspace_review", "needs_review"}
)
ORIGINAL_GUARD_HISTORY_MAX_DEPTH = 256


def _read_required_original_lineage_record(
    path: Path,
    *,
    label: str,
    read_canonical_record: Callable[[Path], tuple[Mapping[str, Any], bytes]],
) -> tuple[Mapping[str, Any], bytes]:
    """Read one immutable lineage record without calling absence a CAS race."""

    try:
        return read_canonical_record(path)
    except ContinuationCasConflict as exc:
        try:
            exists = path.exists()
        except OSError as inspect_exc:
            raise ContinuationLookupIncomplete(
                f"{label} cannot be inspected",
                path=path,
            ) from inspect_exc
        if not exists:
            raise ContinuationCanonicalJsonError(f"{label} is missing") from exc
        raise ContinuationLookupIncomplete(
            f"{label} cannot be read",
            path=path,
        ) from exc


def _read_original_guard_history(
    operation_root: Path,
    live_guard: Mapping[str, Any],
    *,
    max_depth: int,
    resolve_runtime_locator: Callable[[Path, str], Path],
    read_canonical_record: Callable[[Path], tuple[Mapping[str, Any], bytes]],
    canonical_bytes: Callable[[Any], bytes],
) -> tuple[dict[str, Any], ...]:
    """Reopen only the reverse hash chain consumed by one live guard.

    The walk never enumerates ``guard-history``.  Every predecessor locator is
    derived from the current record's exact revision and
    ``previous_guard_digest``; missing, malformed, redirected or over-depth
    history therefore remains fail-closed.
    """

    if isinstance(max_depth, bool) or not isinstance(max_depth, int) or max_depth < 2:
        raise ContinuationCanonicalJsonError(
            "original guard history depth must be at least two"
        )
    operation_root = Path(operation_root)
    current = validate_transaction_guard(live_guard)
    descending: list[dict[str, Any]] = []
    seen: set[tuple[int, str]] = set()
    while True:
        if len(descending) >= max_depth:
            raise ContinuationLookupIncomplete(
                "original guard history exceeds the bounded traversal depth"
            )
        revision = current["guard_revision"]
        digest = current["guard_digest"]
        identity = (revision, digest)
        if identity in seen:
            raise ContinuationCanonicalJsonError(
                "original guard history repeats a consumed revision"
            )
        seen.add(identity)
        locator = f"guard-history/{revision}/{digest}.json"
        path = resolve_runtime_locator(operation_root, locator)
        record, raw = _read_required_original_lineage_record(
            path,
            label="original guard history record",
            read_canonical_record=read_canonical_record,
        )
        durable = validate_transaction_guard(record)
        if guard_history_locator(durable) != locator:
            raise ContinuationCanonicalJsonError(
                "original guard history locator does not match record content"
            )
        if canonical_bytes(durable) != raw:
            raise ContinuationCanonicalJsonError(
                "original guard history record is not canonical"
            )
        if canonical_bytes(durable) != canonical_bytes(current):
            raise ContinuationCanonicalJsonError(
                "original guard history does not match the consumed hash chain"
            )
        descending.append(durable)
        if revision == 1:
            if durable["previous_guard_digest"] is not None:
                raise ContinuationCanonicalJsonError(
                    "original initial guard cannot reference a predecessor"
                )
            break
        previous_digest = durable["previous_guard_digest"]
        if not isinstance(previous_digest, str):
            raise ContinuationCanonicalJsonError(
                "original guard history predecessor digest is missing"
            )
        predecessor_locator = f"guard-history/{revision - 1}/{previous_digest}.json"
        predecessor_path = resolve_runtime_locator(operation_root, predecessor_locator)
        predecessor_record, predecessor_raw = _read_required_original_lineage_record(
            predecessor_path,
            label="original guard predecessor",
            read_canonical_record=read_canonical_record,
        )
        predecessor = validate_transaction_guard(predecessor_record)
        if canonical_bytes(predecessor) != predecessor_raw:
            raise ContinuationCanonicalJsonError(
                "original guard predecessor is not canonical"
            )
        if (
            predecessor["guard_revision"] != revision - 1
            or predecessor["guard_digest"] != previous_digest
            or guard_history_locator(predecessor) != predecessor_locator
        ):
            raise ContinuationCanonicalJsonError(
                "original guard predecessor identity is inconsistent"
            )
        current = predecessor
    return tuple(reversed(descending))


def _validate_original_guard_history(
    package: Mapping[str, Any],
    publication: Mapping[str, Any],
    live_guard: Mapping[str, Any],
    history: tuple[Mapping[str, Any], ...],
    *,
    canonical_bytes: Callable[[Any], bytes],
) -> tuple[dict[str, Any], ...]:
    """Validate the complete consumed original-plan lineage through live guard."""

    package = validate_transaction_package(package)
    publication = validate_guard_publication_progress_record(publication)
    live_guard = validate_transaction_guard(live_guard)
    if not history:
        raise ContinuationLookupIncomplete("original guard history is empty")
    fixed = {
        "operation_id": package["operation_id"],
        "finalize_scope_id": package["finalize_scope_id"],
        "client_request_id": package["client_request_id"],
        "lease_id": package["lease_id"],
        "generation": package["generation"],
        "transaction_epoch": package["transaction_epoch"],
        "active_plan_kind": "original",
        "active_plan_digest": package["original_plan_digest"],
        "active_package_digest": package["package_digest"],
        "resolution_id": None,
        "consumed_reauthorization_digest": None,
    }
    allowed_edges = {
        "prepared": ORIGINAL_GUARD_RECOVERY_STATES,
        "needs_recovery": frozenset(
            {"prepared", "needs_workspace_review", "needs_review"}
        ),
        "needs_workspace_review": frozenset({"prepared", "needs_review"}),
        "needs_review": frozenset({"prepared"}),
    }
    validated: list[dict[str, Any]] = []
    previous: dict[str, Any] | None = None
    for expected_revision, raw_guard in enumerate(history, 1):
        guard = validate_transaction_guard(raw_guard)
        if guard["guard_revision"] != expected_revision:
            raise ContinuationCanonicalJsonError(
                "original guard history revisions are not continuous"
            )
        for field, expected in fixed.items():
            if guard[field] != expected:
                raise ContinuationCanonicalJsonError(
                    f"original guard history {field} changed"
                )
        if guard["commit_started"] or guard["commit_started_at"] is not None:
            raise ContinuationCanonicalJsonError(
                "original guard history consumed commit_started=true"
            )
        if guard["state"] not in {"prepared", *ORIGINAL_GUARD_RECOVERY_STATES}:
            raise ContinuationCanonicalJsonError(
                "original guard history contains an ineligible state"
            )
        if previous is None:
            if guard["state"] != "prepared" or guard["previous_guard_digest"] is not None:
                raise ContinuationCanonicalJsonError(
                    "original guard history does not begin at prepared revision 1"
                )
        else:
            if guard["previous_guard_digest"] != previous["guard_digest"]:
                raise ContinuationCanonicalJsonError(
                    "original guard history predecessor digest is broken"
                )
            if guard["state"] not in allowed_edges[previous["state"]]:
                raise ContinuationCanonicalJsonError(
                    "original guard history contains an illegal state transition"
                )
        if guard["guard_digest"] != transaction_guard_digest(guard):
            raise ContinuationCanonicalJsonError(
                "original guard history digest does not match content"
            )
        validated.append(guard)
        previous = guard
    first = validated[0]
    if (
        publication["state"] != "published"
        or publication["revision"] != 2
        or publication["operation_id"] != package["operation_id"]
        or publication["transaction_epoch"] != package["transaction_epoch"]
        or publication["package_digest"] != package["package_digest"]
        or publication["published_guard_revision"] != 1
        or publication["published_guard_digest"] != first["guard_digest"]
    ):
        raise ContinuationCanonicalJsonError(
            "original guard history is not bound to published initial lineage"
        )
    if canonical_bytes(validated[-1]) != canonical_bytes(live_guard):
        raise ContinuationCanonicalJsonError(
            "live guard does not equal the consumed history head"
        )
    return tuple(validated)


def _recover_original_guard_to_prepared(
    runtime_root: Path,
    operation_id_value: str,
    expected_guard: Mapping[str, Any],
    *,
    updated_at: str,
    transaction_guard_locator: str,
    history_max_depth: int,
    resolve_runtime_locator: Callable[[Path, str], Path],
    read_canonical_record: Callable[[Path], tuple[Mapping[str, Any], bytes]],
    observe_optional_record: Callable[..., tuple[str, dict[str, Any] | None]],
    terminal_receipt_locator: Callable[[str], str],
    validate_terminal_receipt_package_binding: Callable[..., dict[str, Any]],
    verify_cancellation_chain: Callable[[Path, Mapping[str, Any]], Any],
    verify_targets_all_before: Callable[[Path, Path, Mapping[str, Any]], tuple[str, ...]],
    publish_guard_proposal: Callable[..., tuple[str, str, dict[str, Any]]],
    persist_authority_cas: Callable[..., str],
    cas_replace_canonical_bytes: Callable[..., str],
    require_exact_artifact_bytes: Callable[[Path, bytes], None],
    canonical_bytes: Callable[[Any], bytes],
) -> dict[str, Any]:
    """Recover one consumed original-plan guard to prepared under a task lock.

    The caller must freshly prove the current original owner before invoking an
    eligible recovery state.  This function independently reopens the exact
    package, candidate/publication lineage, reverse consumed guard history,
    receipt absence, lookup authority and six business before-images.  It then
    performs only the response-loss-safe guard metadata update:

    immutable successor proposal → exact lookup guard/update pending → live
    guard CAS → lookup clean.  No business target or owner capability is ever
    modified.
    """

    runtime_root = Path(runtime_root)
    _require_safe_identity(operation_id_value, label="operation_id")
    _require_transaction_guard_locator(transaction_guard_locator)
    expected_guard = validate_transaction_guard(expected_guard)
    if expected_guard["operation_id"] != operation_id_value:
        raise ContinuationCanonicalJsonError(
            "original recovery expected guard operation conflicts"
        )
    operation_root = resolve_runtime_locator(
        runtime_root, f"transactions/{operation_id_value}"
    )
    package_record, _ = _read_required_original_lineage_record(
        resolve_runtime_locator(operation_root, "package.json"),
        label="original recovery package",
        read_canonical_record=read_canonical_record,
    )
    package = validate_transaction_package(package_record)
    if package["operation_id"] != operation_id_value:
        raise ContinuationCanonicalJsonError(
            "original recovery package operation conflicts"
        )
    marker_record, _ = _read_required_original_lineage_record(
        resolve_runtime_locator(runtime_root, candidate_marker_locator(operation_id_value)),
        label="original recovery candidate marker",
        read_canonical_record=read_canonical_record,
    )
    marker = validate_candidate_marker(marker_record)
    publication_record, _ = _read_required_original_lineage_record(
        resolve_runtime_locator(operation_root, package["guard_publication_locator"]),
        label="original recovery guard publication",
        read_canonical_record=read_canonical_record,
    )
    publication = validate_candidate_publication_lineage(
        package, marker, publication_record
    )
    receipt_path = resolve_runtime_locator(
        runtime_root, terminal_receipt_locator(operation_id_value)
    )
    receipt_observation, receipt = observe_optional_record(
        receipt_path,
        lambda record: validate_terminal_receipt_package_binding(record, package),
    )
    if receipt_observation == "unknown":
        raise ContinuationLookupIncomplete(
            "original recovery terminal receipt evidence is unreadable",
            path=receipt_path,
        )
    if receipt is not None:
        raise ContinuationCasConflict(receipt_path)

    guard_path = resolve_runtime_locator(runtime_root, transaction_guard_locator)
    guard_record, guard_bytes = read_canonical_record(guard_path)
    live_guard = validate_transaction_guard(guard_record)
    if canonical_bytes(live_guard) != canonical_bytes(expected_guard):
        raise ContinuationCasConflict(guard_path)
    history = _read_original_guard_history(
        operation_root,
        live_guard,
        max_depth=history_max_depth,
        resolve_runtime_locator=resolve_runtime_locator,
        read_canonical_record=read_canonical_record,
        canonical_bytes=canonical_bytes,
    )
    history = _validate_original_guard_history(
        package,
        publication,
        live_guard,
        history,
        canonical_bytes=canonical_bytes,
    )
    verify_targets_all_before(runtime_root, operation_root, package)

    authority_path = resolve_runtime_locator(runtime_root, "lookup-authority.json")
    try:
        authority_record, authority_bytes = read_canonical_record(authority_path)
    except ContinuationCasConflict as exc:
        raise ContinuationLookupIncomplete(
            "original recovery lookup authority is missing or unreadable",
            path=authority_path,
        ) from exc
    authority = validate_lookup_authority(authority_record)
    if authority["task_instance_id"] != package["task_instance_id"]:
        raise ContinuationCanonicalJsonError(
            "original recovery lookup authority task identity conflicts"
        )
    verify_cancellation_chain(runtime_root, authority)

    changed: list[str] = []
    current_state = live_guard["state"]
    if current_state == "prepared":
        if len(history) == 1:
            return {
                "status": "not_applicable",
                "guard": live_guard,
                "package": package,
                "history": history,
                "business_write_count": 0,
                "write_authority_granted": False,
                "runtime_changed_files": [],
                "transaction_integrity": "all_before",
            }
        predecessor = history[-2]
        if predecessor["state"] not in ORIGINAL_GUARD_RECOVERY_STATES:
            raise ContinuationCanonicalJsonError(
                "prepared recovery replay lacks an eligible predecessor"
            )
        pending = {
            "operation_id": operation_id_value,
            "namespace": "guard",
            "action": "update",
            "record_locator": transaction_guard_locator,
            "expected_record_digest": predecessor["guard_digest"],
            "new_record_digest": live_guard["guard_digest"],
            "staged_record_locator": (
                f"transactions/{operation_id_value}/{guard_history_locator(live_guard)}"
            ),
        }
        if authority["state"] == "clean" and authority["pending"] is None:
            status = "replayed"
        elif authority["state"] == "publishing" and authority["pending"] == pending:
            require_exact_artifact_bytes(guard_path, canonical_bytes(live_guard))
            require_exact_artifact_bytes(
                resolve_runtime_locator(
                    operation_root, guard_history_locator(live_guard)
                ),
                canonical_bytes(live_guard),
            )
            completed = complete_lookup_authority_publication(
                authority, updated_at=updated_at
            )
            result = persist_authority_cas(runtime_root, authority, completed)
            if result == "updated":
                changed.append("lookup-authority.json")
            authority = completed
            status = "resumed"
        else:
            raise ContinuationLookupIncomplete(
                "prepared recovery replay has unrelated lookup authority"
            )
        return {
            "status": status,
            "guard": live_guard,
            "package": package,
            "history": history,
            "business_write_count": 0,
            "write_authority_granted": False,
            "runtime_changed_files": changed,
            "transaction_integrity": "all_before",
        }

    if current_state not in ORIGINAL_GUARD_RECOVERY_STATES:
        return {
            "status": "not_applicable",
            "guard": live_guard,
            "package": package,
            "history": history,
            "business_write_count": 0,
            "write_authority_granted": False,
            "runtime_changed_files": [],
            "transaction_integrity": "all_before",
        }
    if (
        live_guard["active_plan_kind"] != "original"
        or live_guard["resolution_id"] is not None
        or live_guard["commit_started"]
        or live_guard["commit_started_at"] is not None
    ):
        raise ContinuationCanonicalJsonError(
            "original recovery guard is not eligible for prepared"
        )

    successor = {
        **live_guard,
        "guard_revision": live_guard["guard_revision"] + 1,
        "guard_digest": "0" * 64,
        "state": "prepared",
        "commit_started": False,
        "commit_started_at": None,
        "updated_at": updated_at,
        "previous_guard_digest": live_guard["guard_digest"],
    }
    successor["guard_digest"] = transaction_guard_digest(successor)
    successor = validate_transaction_guard(successor)
    successor_locator = guard_history_locator(successor)
    pending = {
        "operation_id": operation_id_value,
        "namespace": "guard",
        "action": "update",
        "record_locator": transaction_guard_locator,
        "expected_record_digest": live_guard["guard_digest"],
        "new_record_digest": successor["guard_digest"],
        "staged_record_locator": (
            f"transactions/{operation_id_value}/{successor_locator}"
        ),
    }
    if not (
        authority["state"] == "clean" and authority["pending"] is None
    ) and not (
        authority["state"] == "publishing" and authority["pending"] == pending
    ):
        raise ContinuationLookupIncomplete(
            "original recovery has unrelated lookup publication"
        )
    proposal_result, proposal_locator, durable_successor = publish_guard_proposal(
        operation_root, successor
    )
    if proposal_locator != successor_locator:
        raise ContinuationCanonicalJsonError(
            "original recovery proposal locator is inconsistent"
        )
    if proposal_result == "created":
        changed.append(
            f"transactions/{operation_id_value}/{proposal_locator}"
        )
    if authority["state"] == "clean" and authority["pending"] is None:
        fresh_authority_record, fresh_authority_bytes = read_canonical_record(
            authority_path
        )
        fresh_authority = validate_lookup_authority(fresh_authority_record)
        if fresh_authority_bytes != authority_bytes:
            raise ContinuationCasConflict(authority_path)
        publishing = {
            **authority,
            "authority_revision": authority["authority_revision"] + 1,
            "record_revision": authority["record_revision"] + 1,
            "state": "publishing",
            "pending": pending,
            "updated_at": updated_at,
        }
        publishing["record_digest"] = lookup_authority_record_digest(publishing)
        publishing = validate_lookup_authority(publishing)
        pending_result = persist_authority_cas(
            runtime_root, authority, publishing
        )
        if pending_result == "updated":
            changed.append("lookup-authority.json")
        authority = publishing
    else:
        assert authority["state"] == "publishing" and authority["pending"] == pending

    require_exact_artifact_bytes(authority_path, canonical_bytes(authority))
    require_exact_artifact_bytes(
        resolve_runtime_locator(operation_root, proposal_locator),
        canonical_bytes(durable_successor),
    )
    require_exact_artifact_bytes(guard_path, guard_bytes)
    live_result = cas_replace_canonical_bytes(
        guard_path,
        expected_bytes=guard_bytes,
        replacement_bytes=canonical_bytes(durable_successor),
    )
    if live_result == "updated":
        changed.append(transaction_guard_locator)
    completed = complete_lookup_authority_publication(
        authority, updated_at=updated_at
    )
    completion_result = persist_authority_cas(
        runtime_root, authority, completed
    )
    if completion_result == "updated" and "lookup-authority.json" not in changed:
        changed.append("lookup-authority.json")
    require_exact_artifact_bytes(
        guard_path, canonical_bytes(durable_successor)
    )
    require_exact_artifact_bytes(
        authority_path, canonical_bytes(completed)
    )
    final_history = _read_original_guard_history(
        operation_root,
        durable_successor,
        max_depth=history_max_depth,
        resolve_runtime_locator=resolve_runtime_locator,
        read_canonical_record=read_canonical_record,
        canonical_bytes=canonical_bytes,
    )
    final_history = _validate_original_guard_history(
        package,
        publication,
        durable_successor,
        final_history,
        canonical_bytes=canonical_bytes,
    )
    return {
        "status": "prepared",
        "guard": durable_successor,
        "package": package,
        "history": final_history,
        "business_write_count": 0,
        "write_authority_granted": False,
        "runtime_changed_files": changed,
        "transaction_integrity": "all_before",
    }


def validate_candidate_publication_lineage(
    package: Mapping[str, Any],
    marker: Mapping[str, Any],
    current_publication: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate candidate identity plus frozen and current publication lineage."""

    package = validate_transaction_package(package)
    marker = validate_candidate_marker(marker)
    publication = validate_guard_publication_progress_record(current_publication)
    for field in ("task_instance_id", "operation_id", "transaction_epoch", "package_digest"):
        if marker[field] != package[field]:
            raise ContinuationCanonicalJsonError(
                f"candidate marker {field} does not match transaction package"
            )
        if publication[field] != package[field]:
            raise ContinuationCanonicalJsonError(
                f"guard publication {field} does not match transaction package"
            )
    if marker["guard_publication_digest"] != initial_guard_publication_digest(publication):
        raise ContinuationCanonicalJsonError(
            "candidate marker guard_publication_digest does not match frozen initial publication"
        )
    return publication


def _validate_initial_guard_package_binding(
    package: Mapping[str, Any],
    guard: Mapping[str, Any],
) -> dict[str, Any]:
    package = validate_transaction_package(package)
    guard = validate_transaction_guard(guard)
    if guard["guard_revision"] != 1 or guard["state"] != "prepared":
        raise ContinuationCanonicalJsonError(
            "initial guard requires prepared guard revision 1"
        )
    expected_bindings = {
        "operation_id": package["operation_id"],
        "finalize_scope_id": package["finalize_scope_id"],
        "client_request_id": package["client_request_id"],
        "lease_id": package["lease_id"],
        "generation": package["generation"],
        "transaction_epoch": package["transaction_epoch"],
        "active_plan_digest": package["original_plan_digest"],
        "active_package_digest": package["package_digest"],
    }
    for field, expected in expected_bindings.items():
        if guard[field] != expected:
            raise ContinuationCanonicalJsonError(
                f"initial guard {field} does not match transaction package"
            )
    return guard


def build_initial_guard_lookup_pending(
    authority: Mapping[str, Any],
    package: Mapping[str, Any],
    marker: Mapping[str, Any],
    publication: Mapping[str, Any],
    guard: Mapping[str, Any],
    *,
    live_guard_locator: str,
    updated_at: str,
) -> dict[str, Any]:
    """Bind the exact initial guard proposal into lookup-authority guard/create pending."""

    live_guard_locator = _require_transaction_guard_locator(live_guard_locator)
    package = validate_transaction_package(package)
    marker = validate_candidate_marker(marker)
    publication = validate_candidate_publication_lineage(package, marker, publication)
    if publication["state"] != "publish_intent" or publication["revision"] != 1:
        raise ContinuationCanonicalJsonError(
            "initial guard lookup pending requires durable publish_intent revision 1"
        )
    guard = validate_transaction_guard(guard)
    if guard["guard_revision"] != 1 or guard["state"] != "prepared":
        raise ContinuationCanonicalJsonError(
            "initial guard lookup pending requires prepared guard revision 1"
        )
    _validate_initial_guard_package_binding(package, guard)
    authority = validate_lookup_authority(authority)
    if authority["task_instance_id"] != package["task_instance_id"]:
        raise ContinuationCanonicalJsonError(
            "lookup authority task_instance_id does not match transaction package"
        )
    return advance_lookup_authority_to_publishing_create(
        authority,
        operation_id=package["operation_id"],
        namespace="guard",
        record_locator=live_guard_locator,
        new_record_digest=guard["guard_digest"],
        staged_record_locator=guard_history_locator(guard),
        updated_at=updated_at,
    )


def _validate_existing_initial_guard_pending(
    authority: Mapping[str, Any],
    package: Mapping[str, Any],
    guard: Mapping[str, Any],
    *,
    live_guard_locator: str,
) -> dict[str, Any]:
    live_guard_locator = _require_transaction_guard_locator(live_guard_locator)
    authority = validate_lookup_authority(authority)
    package = validate_transaction_package(package)
    guard = _validate_initial_guard_package_binding(package, guard)
    if authority["task_instance_id"] != package["task_instance_id"]:
        raise ContinuationCanonicalJsonError(
            "lookup authority task_instance_id does not match transaction package"
        )
    if authority["state"] != "publishing" or authority["pending"] is None:
        raise ContinuationCanonicalJsonError(
            "initial guard recovery requires exact publishing guard/create pending"
        )
    pending = _validate_lookup_pending(authority["pending"])
    _require_transaction_guard_locator(pending["record_locator"])
    expected_pending = {
        "operation_id": package["operation_id"],
        "namespace": "guard",
        "action": "create",
        "record_locator": live_guard_locator,
        "expected_record_digest": None,
        "new_record_digest": guard["guard_digest"],
        "staged_record_locator": guard_history_locator(guard),
    }
    if pending != expected_pending:
        raise ContinuationCanonicalJsonError(
            "lookup authority pending does not match the initial guard proposal"
        )
    return authority


def _read_initial_guard_recovery_snapshot(
    runtime_root: Path,
    operation_root: Path,
    *,
    package_locator: str,
    candidate_marker_locator: str,
    live_guard_locator: str,
    resolve_runtime_locator: Callable[[Path, str], Path],
    terminal_receipt_locator: Callable[[str], str],
    validate_terminal_receipt: Callable[[Mapping[str, Any]], dict[str, Any]],
    validate_terminal_receipt_package_binding: Callable[
        [Mapping[str, Any], Mapping[str, Any]], dict[str, Any]
    ],
) -> InitialGuardRecoverySnapshot:
    """Reopen the durable Protocol §3.1 classification inputs from disk.

    The compatibility façade injects its current resolver and terminal-receipt
    contracts so existing path-safety, validation and package-binding seams
    remain dynamic while the durable reader stays in the recovery foundation.
    """

    runtime_root = Path(runtime_root)
    operation_root = Path(operation_root)
    live_guard_locator = _require_transaction_guard_locator(live_guard_locator)

    package_path = resolve_runtime_locator(operation_root, package_locator)
    package_record, _ = _read_canonical_record(package_path)
    package = validate_transaction_package(package_record)

    marker_path = resolve_runtime_locator(runtime_root, candidate_marker_locator)
    marker_record, _ = _read_canonical_record(marker_path)
    marker = validate_candidate_marker(marker_record)

    publication_path = resolve_runtime_locator(
        operation_root,
        package["guard_publication_locator"],
    )
    publication_record, _ = _read_canonical_record(publication_path)
    publication = validate_candidate_publication_lineage(
        package,
        marker,
        publication_record,
    )

    proposal_seed = build_initial_transaction_guard(
        package,
        updated_at=package["published_at"],
    )
    proposal_locator = guard_history_locator(proposal_seed)
    proposal_path = resolve_runtime_locator(operation_root, proposal_locator)
    proposal_record, _ = _read_canonical_record(proposal_path)
    proposal = _validate_initial_guard_package_binding(package, proposal_record)
    if proposal["guard_digest"] != proposal_seed["guard_digest"]:
        raise ContinuationCanonicalJsonError(
            "initial guard proposal digest does not match deterministic package binding"
        )

    lookup_path = resolve_runtime_locator(runtime_root, "lookup-authority.json")
    authority_record, _ = _read_canonical_record(lookup_path)
    authority = validate_lookup_authority(authority_record)
    if authority["task_instance_id"] != package["task_instance_id"]:
        raise ContinuationCanonicalJsonError(
            "lookup authority task_instance_id does not match transaction package"
        )

    live_path = resolve_runtime_locator(runtime_root, live_guard_locator)
    live_guard_observation, live_guard = _observe_optional_canonical_record(
        live_path,
        validate_transaction_guard,
    )

    terminal_locator = terminal_receipt_locator(package["operation_id"])
    receipt_path = resolve_runtime_locator(runtime_root, terminal_locator)
    receipt_observation, terminal_receipt = _observe_optional_canonical_record(
        receipt_path,
        validate_terminal_receipt,
    )
    if terminal_receipt is not None:
        try:
            validate_terminal_receipt_package_binding(terminal_receipt, package)
        except ContinuationCanonicalJsonError:
            receipt_observation = "unknown"

    return InitialGuardRecoverySnapshot(
        package=package,
        marker=marker,
        publication=publication,
        proposal=proposal,
        authority=authority,
        proposal_locator=proposal_locator,
        live_guard_locator=live_guard_locator,
        live_guard_observation=live_guard_observation,
        live_guard=live_guard,
        terminal_receipt_locator=terminal_locator,
        receipt_observation=receipt_observation,
    )


def _verify_initial_guard_publication_snapshot(
    runtime_root: Path,
    operation_root: Path,
    package: Mapping[str, Any],
    guard: Mapping[str, Any],
    authority: Mapping[str, Any],
    *,
    live_guard_locator: str,
    resolve_runtime_locator: Callable[[Path, str], Path],
    verify_cancellation_chain: Callable[
        [Path, Mapping[str, Any]], tuple[dict[str, Any], ...]
    ],
) -> dict[str, Any]:
    """Reopen the immutable initial guard and exact live/lookup snapshot.

    Published-revision replay is valid only while the current live guard still
    equals the immutable revision-1 proposal and lookup authority is the exact
    clean successor supplied by the caller.  The compatibility facade injects
    its current resolver and cancellation verifier so existing fault-injection
    seams remain dynamic.
    """

    live_guard_locator = _require_transaction_guard_locator(live_guard_locator)
    package = validate_transaction_package(package)
    guard = _validate_initial_guard_package_binding(package, guard)
    authority = validate_lookup_authority(authority)
    if authority["task_instance_id"] != package["task_instance_id"]:
        raise ContinuationCanonicalJsonError(
            "lookup authority task_instance_id does not match transaction package"
        )
    if authority["state"] != "clean" or authority["pending"] is not None:
        raise ContinuationCanonicalJsonError(
            "initial guard publication snapshot requires clean lookup authority"
        )
    verify_cancellation_chain(runtime_root, authority)

    guard_bytes = canonical_json_bytes(guard)
    proposal_path = resolve_runtime_locator(
        Path(operation_root),
        guard_history_locator(guard),
    )
    _require_exact_artifact_bytes(proposal_path, guard_bytes)
    live_path = resolve_runtime_locator(Path(runtime_root), live_guard_locator)
    _require_exact_artifact_bytes(live_path, guard_bytes)
    lookup_path = resolve_runtime_locator(Path(runtime_root), "lookup-authority.json")
    _require_exact_artifact_bytes(
        lookup_path,
        canonical_json_bytes(authority),
    )
    return authority


def _verify_transaction_targets_all_before(
    runtime_root: Path,
    operation_root: Path,
    package: Mapping[str, Any],
    *,
    resolve_runtime_locator: Callable[[Path, str], Path],
) -> tuple[str, ...]:
    """Reopen every canonical business target and prove the package before-image.

    Protocol v2 recovery must compare the current filesystem state with the
    immutable package witnesses; a cached ``all_before`` boolean is not
    sufficient.  Present before-images are verified against their immutable
    blob bytes and SHA-256 digest before those bytes are compared with the live
    target.  Absent before-images require the live target to remain absent.

    This helper is deliberately read-only.  It is suitable for use while the
    caller holds the task state lock, but it does not itself prove owner,
    workspace, Effect, receipt, or concurrent-writer conditions.  The
    compatibility facade injects its current resolver so path-safety and
    fault-injection seams remain dynamic.
    """

    package = validate_transaction_package(package)
    verified: list[str] = []
    drift_path: Path | None = None
    for target in package["targets"]:
        logical_target = str(target["logical_target"])
        live_path = resolve_runtime_locator(Path(runtime_root), logical_target)
        if target["before_state"] == "absent":
            try:
                live_path.stat()
            except FileNotFoundError:
                verified.append(logical_target)
            except OSError as exc:
                raise ContinuationCasConflict(live_path) from exc
            else:
                if drift_path is None:
                    drift_path = live_path
            continue

        blob_locator = target["before_blob_locator"]
        if not isinstance(blob_locator, str):
            raise ContinuationCanonicalJsonError(
                "present transaction before-image requires a blob locator"
            )
        blob_path = resolve_runtime_locator(Path(operation_root), blob_locator)
        try:
            expected_bytes = blob_path.read_bytes()
        except OSError as exc:
            raise ContinuationCasConflict(blob_path) from exc
        expected_digest = str(target["before_digest"])
        if workspace_content_digest(expected_bytes) != expected_digest:
            raise ContinuationCasConflict(blob_path)
        try:
            current_bytes = live_path.read_bytes()
        except FileNotFoundError:
            if drift_path is None:
                drift_path = live_path
            continue
        except OSError as exc:
            raise ContinuationCasConflict(live_path) from exc
        if current_bytes != expected_bytes:
            if drift_path is None:
                drift_path = live_path
        else:
            verified.append(logical_target)

    if drift_path is not None:
        raise ContinuationTargetBeforeImageDrift(drift_path)
    return tuple(verified)


def _persist_initial_guard_pending_after_fresh_gates(
    runtime_root: Path,
    operation_root: Path,
    package: Mapping[str, Any],
    marker: Mapping[str, Any],
    publication: Mapping[str, Any],
    guard: Mapping[str, Any],
    authority: Mapping[str, Any],
    publishing_authority: Mapping[str, Any],
    *,
    live_guard_locator: str,
    resolve_runtime_locator: Callable[[Path, str], Path],
    persist_lookup_authority_cas: Callable[
        [Path, Mapping[str, Any], Mapping[str, Any]], str
    ],
    verify_cancellation_chain: Callable[
        [Path, Mapping[str, Any]], tuple[dict[str, Any], ...]
    ],
    verify_targets_all_before: Callable[
        [Path, Path, Mapping[str, Any]], tuple[str, ...]
    ],
) -> str:
    """Persist branch-1 guard/create pending after the caller's fresh gates pass.

    The compatibility façade injects its current resolver, authority CAS,
    cancellation-chain verifier and target before-image verifier so existing
    fault-injection and self-patch seams remain dynamic while the durable
    branch-1 implementation stays in the recovery foundation.
    """

    package = validate_transaction_package(package)
    marker = validate_candidate_marker(marker)
    publication = validate_candidate_publication_lineage(package, marker, publication)
    if publication["state"] != "publish_intent" or publication["revision"] != 1:
        raise ContinuationCanonicalJsonError(
            "initial guard pending persistence requires publish_intent revision 1"
        )
    guard = _validate_initial_guard_package_binding(package, guard)
    authority = validate_lookup_authority(authority)
    if authority["state"] != "clean" or authority["pending"] is not None:
        raise ContinuationCanonicalJsonError(
            "initial guard pending persistence requires clean lookup authority"
        )
    verify_cancellation_chain(runtime_root, authority)
    successor = validate_lookup_authority(publishing_authority)
    expected_successor = build_initial_guard_lookup_pending(
        authority,
        package,
        marker,
        publication,
        guard,
        live_guard_locator=live_guard_locator,
        updated_at=successor["updated_at"],
    )
    if canonical_json_bytes(successor) != canonical_json_bytes(expected_successor):
        raise ContinuationCanonicalJsonError(
            "publishing lookup authority is not the exact initial guard successor"
        )

    publication_path = resolve_runtime_locator(
        Path(operation_root),
        package["guard_publication_locator"],
    )
    _require_exact_artifact_bytes(
        publication_path,
        canonical_json_bytes(publication),
    )
    proposal_path = resolve_runtime_locator(
        Path(operation_root),
        guard_history_locator(guard),
    )
    _require_exact_artifact_bytes(proposal_path, canonical_json_bytes(guard))
    live_path = resolve_runtime_locator(Path(runtime_root), live_guard_locator)
    try:
        live_path.stat()
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise ContinuationCasConflict(live_path) from exc
    else:
        raise ContinuationCasConflict(live_path)
    verify_targets_all_before(runtime_root, operation_root, package)
    return persist_lookup_authority_cas(
        runtime_root,
        authority,
        successor,
    )


def _resume_initial_guard_lookup_publication(
    runtime_root: Path,
    operation_root: Path,
    package: Mapping[str, Any],
    marker: Mapping[str, Any],
    publication: Mapping[str, Any],
    guard: Mapping[str, Any],
    authority: Mapping[str, Any],
    *,
    live_guard_locator: str,
    completed_at: str,
    resolve_runtime_locator: Callable[[Path, str], Path],
    persist_lookup_authority_cas: Callable[
        [Path, Mapping[str, Any], Mapping[str, Any]], str
    ],
    verify_cancellation_chain: Callable[
        [Path, Mapping[str, Any]], tuple[dict[str, Any], ...]
    ],
    verify_targets_all_before: Callable[
        [Path, Path, Mapping[str, Any]], tuple[str, ...]
    ],
) -> tuple[str, str, dict[str, Any]]:
    """Complete Protocol §3.1 branch 2 without changing guard bytes.

    The compatibility façade injects its current resolver, lookup-authority CAS,
    cancellation-chain verifier and target before-image verifier so response-loss
    replay and fault-injection seams remain dynamic while the branch-2 durable
    orchestration stays in the recovery foundation.
    """

    package = validate_transaction_package(package)
    marker = validate_candidate_marker(marker)
    publication = validate_candidate_publication_lineage(package, marker, publication)
    if publication["state"] != "publish_intent" or publication["revision"] != 1:
        raise ContinuationCanonicalJsonError(
            "initial guard lookup recovery requires publish_intent revision 1"
        )
    guard = _validate_initial_guard_package_binding(package, guard)
    authority = _validate_existing_initial_guard_pending(
        authority,
        package,
        guard,
        live_guard_locator=live_guard_locator,
    )
    # Branch 2 consumes an already-durable publishing authority.  A non-null
    # cancellation head is part of that authority's identity and must be
    # proven complete before either response-loss replay or live-guard write.
    verify_cancellation_chain(runtime_root, authority)
    publication_path = resolve_runtime_locator(
        Path(operation_root),
        package["guard_publication_locator"],
    )
    _require_exact_artifact_bytes(
        publication_path,
        canonical_json_bytes(publication),
    )
    proposal_path = resolve_runtime_locator(
        Path(operation_root),
        guard_history_locator(guard),
    )
    _require_exact_artifact_bytes(proposal_path, canonical_json_bytes(guard))
    verify_targets_all_before(runtime_root, operation_root, package)

    lookup_path = resolve_runtime_locator(Path(runtime_root), "lookup-authority.json")
    durable_authority_record, durable_authority_bytes = _read_canonical_record(lookup_path)
    try:
        durable_authority = validate_lookup_authority(durable_authority_record)
    except ContinuationCanonicalJsonError as exc:
        raise ContinuationCasConflict(lookup_path) from exc

    authority_bytes = canonical_json_bytes(authority)
    guard_bytes = canonical_json_bytes(guard)
    live_path = resolve_runtime_locator(Path(runtime_root), live_guard_locator)
    if durable_authority_bytes != authority_bytes:
        if durable_authority["state"] != "clean" or durable_authority["pending"] is not None:
            raise ContinuationCasConflict(lookup_path)
        expected_replayed_clean = complete_lookup_authority_publication(
            authority,
            updated_at=durable_authority["updated_at"],
        )
        if canonical_json_bytes(expected_replayed_clean) != durable_authority_bytes:
            raise ContinuationCasConflict(lookup_path)
        _require_exact_artifact_bytes(live_path, guard_bytes)
        return "replayed", "replayed", durable_authority

    live_result = publish_live_guard_from_lookup_pending(
        runtime_root,
        operation_root,
        authority,
        guard,
    )
    clean = complete_lookup_authority_publication(
        authority,
        updated_at=completed_at,
    )
    lookup_result = persist_lookup_authority_cas(
        runtime_root,
        authority,
        clean,
    )
    return live_result, lookup_result, clean


def _complete_initial_guard_publication_after_fresh_proof(
    runtime_root: Path,
    operation_root: Path,
    package: Mapping[str, Any],
    marker: Mapping[str, Any],
    publication: Mapping[str, Any],
    guard: Mapping[str, Any],
    authority: Mapping[str, Any],
    *,
    live_guard_locator: str,
    updated_at: str,
    resolve_runtime_locator: Callable[[Path, str], Path],
    verify_publication_snapshot: Callable[..., dict[str, Any]],
) -> tuple[str, dict[str, Any]]:
    """Perform only Protocol §3.1 branch-3 metadata completion.

    The compatibility façade injects its current resolver and exact publication
    snapshot verifier so path-safety, cancellation-proof and fault-injection
    seams remain dynamic while the branch-3 durable orchestration stays in the
    recovery foundation.
    """

    package = validate_transaction_package(package)
    marker = validate_candidate_marker(marker)
    publication = validate_candidate_publication_lineage(package, marker, publication)
    guard = _validate_initial_guard_package_binding(package, guard)
    live_guard_locator = _require_transaction_guard_locator(live_guard_locator)

    publication_path = resolve_runtime_locator(
        Path(operation_root),
        package["guard_publication_locator"],
    )
    durable_publication_record, durable_publication_bytes = _read_canonical_record(
        publication_path
    )
    try:
        durable_publication = validate_candidate_publication_lineage(
            package,
            marker,
            durable_publication_record,
        )
    except ContinuationCanonicalJsonError as exc:
        raise ContinuationCasConflict(publication_path) from exc

    if publication["state"] == "published" and publication["revision"] == 2:
        if (
            publication["published_guard_revision"] != 1
            or publication["published_guard_digest"] != guard["guard_digest"]
            or durable_publication_bytes != canonical_json_bytes(publication)
        ):
            raise ContinuationCasConflict(publication_path)
        verify_publication_snapshot(
            runtime_root,
            operation_root,
            package,
            guard,
            authority,
            live_guard_locator=live_guard_locator,
        )
        return "replayed", publication
    if publication["state"] != "publish_intent" or publication["revision"] != 1:
        raise ContinuationCanonicalJsonError(
            "initial guard metadata completion requires publish_intent revision 1 or exact published revision 2 replay"
        )

    intent_bytes = canonical_json_bytes(publication)
    if durable_publication_bytes != intent_bytes:
        if (
            durable_publication["state"] != "published"
            or durable_publication["revision"] != 2
            or durable_publication["published_guard_revision"] != 1
            or durable_publication["published_guard_digest"] != guard["guard_digest"]
        ):
            raise ContinuationCasConflict(publication_path)
        expected_replayed_publication = advance_guard_publication_to_published(
            publication,
            published_guard_digest=guard["guard_digest"],
            updated_at=durable_publication["updated_at"],
        )
        if canonical_json_bytes(expected_replayed_publication) != durable_publication_bytes:
            raise ContinuationCasConflict(publication_path)
        verify_publication_snapshot(
            runtime_root,
            operation_root,
            package,
            guard,
            authority,
            live_guard_locator=live_guard_locator,
        )
        return "replayed", durable_publication

    verify_publication_snapshot(
        runtime_root,
        operation_root,
        package,
        guard,
        authority,
        live_guard_locator=live_guard_locator,
    )

    published = advance_guard_publication_to_published(
        publication,
        published_guard_digest=guard["guard_digest"],
        updated_at=updated_at,
    )
    result = persist_guard_publication_cas(
        operation_root,
        publication,
        published,
    )
    return result, published


def _recover_terminal_own_guard(
    runtime_root: Path,
    operation_id_value: str,
    expected_guard: Mapping[str, Any],
    *,
    updated_at: str,
    cleanup_intent_fields: tuple[str, ...],
    transaction_guard_locator: str,
    require_safe_identity: Callable[..., str],
    resolve_runtime_locator: Callable[[Path, str], Path],
    read_canonical_record: Callable[[Path], tuple[Mapping[str, Any], bytes]],
    validate_package: Callable[[Mapping[str, Any]], dict[str, Any]],
    receipt_locator: Callable[[str], str],
    validate_receipt_package_binding: Callable[..., dict[str, Any]],
    validate_guard: Callable[[Mapping[str, Any]], dict[str, Any]],
    build_cleanup: Callable[..., dict[str, Any]],
    observe_optional_record: Callable[..., tuple[str, dict[str, Any] | None]],
    validate_cleanup: Callable[[Mapping[str, Any]], dict[str, Any]],
    validate_authority: Callable[[Mapping[str, Any]], dict[str, Any]],
    verify_cancellation_chain: Callable[[Path, Mapping[str, Any]], Any],
    require_exact_artifact_bytes: Callable[[Path, bytes], None],
    validate_reservation_responsibility: Callable[[Path, Mapping[str, Any]], None],
    publish_immutable_bytes: Callable[[Path, bytes], str],
    authority_record_digest: Callable[[Mapping[str, Any]], str],
    persist_authority_cas: Callable[..., str],
    complete_authority_publication: Callable[..., dict[str, Any]],
    history_locator: Callable[[Mapping[str, Any]], str],
    canonical_bytes: Callable[[Any], bytes],
) -> dict[str, Any]:
    """Recover receipt→responsibility→own guard delete under a held task lock.

    The compatibility façade injects its current storage, guard and operation
    seams so response-loss, CAS and immutable-publication fault injection stays
    dynamic while the durable recovery orchestration lives in this foundation.
    """

    runtime_root = Path(runtime_root)
    require_safe_identity(operation_id_value, label="operation_id")
    expected_guard = validate_guard(expected_guard)
    if expected_guard["operation_id"] != operation_id_value:
        raise ContinuationCanonicalJsonError(
            "terminal cleanup expected guard operation conflicts"
        )
    operation_root = resolve_runtime_locator(
        runtime_root, f"transactions/{operation_id_value}"
    )
    package_record, _ = read_canonical_record(
        resolve_runtime_locator(operation_root, "package.json")
    )
    package = validate_package(package_record)
    receipt_path = resolve_runtime_locator(
        runtime_root, receipt_locator(operation_id_value)
    )
    receipt_record, receipt_bytes = read_canonical_record(receipt_path)
    receipt = validate_receipt_package_binding(receipt_record, package)
    for field in (
        "operation_id",
        "finalize_scope_id",
        "client_request_id",
        "lease_id",
        "generation",
        "transaction_epoch",
    ):
        if expected_guard[field] != receipt[field]:
            raise ContinuationCanonicalJsonError(
                f"terminal cleanup guard {field} conflicts"
            )
    for guard_field, receipt_field in (
        ("active_plan_kind", "effective_plan_kind"),
        ("active_plan_digest", "effective_plan_digest"),
        ("resolution_id", "resolution_id"),
    ):
        if expected_guard[guard_field] != receipt[receipt_field]:
            raise ContinuationCanonicalJsonError(
                f"terminal cleanup guard {guard_field} conflicts"
            )
    expected_package_digest = (
        package["package_digest"]
        if receipt["effective_plan_kind"] == "original"
        else receipt["resolution_package_digest"]
    )
    if expected_guard["active_package_digest"] != expected_package_digest:
        raise ContinuationCanonicalJsonError("terminal cleanup active package conflicts")
    cleanup_seed = build_cleanup(package, receipt, updated_at=updated_at)
    cleanup_path = resolve_runtime_locator(operation_root, "cleanup.json")
    cleanup_observation, cleanup = observe_optional_record(
        cleanup_path, validate_cleanup
    )
    if cleanup_observation == "unknown":
        raise ContinuationLookupIncomplete(
            "terminal cleanup responsibility is unreadable/invalid",
            path=cleanup_path,
        )
    if cleanup is not None:
        for field in (
            *cleanup_intent_fields,
            "cleanup_intent_digest",
            "terminal_receipt_digest",
        ):
            if cleanup[field] != cleanup_seed[field]:
                raise ContinuationCanonicalJsonError(
                    f"terminal cleanup {field} conflicts"
                )
        if receipt["terminal_outcome"] == "aborted" and cleanup["state"] not in {
            "not_required",
            "completed",
            "warning",
        }:
            raise ContinuationCanonicalJsonError(
                "aborted cleanup responsibility is not terminal"
            )
    guard_path = resolve_runtime_locator(runtime_root, transaction_guard_locator)
    guard_observation, live_guard = observe_optional_record(guard_path, validate_guard)
    if guard_observation == "unknown":
        raise ContinuationLookupIncomplete(
            "terminal live guard is unreadable/invalid",
            path=guard_path,
        )
    result = {
        "terminal_receipt": receipt,
        "cleanup": cleanup,
        "business_write_count": 0,
        "write_authority_granted": False,
        "runtime_changed_files": [],
    }
    if live_guard is not None and live_guard["operation_id"] != operation_id_value:
        return {
            **result,
            "status": "successor_preserved",
            "requires_recovery": cleanup is None,
        }
    if live_guard is not None and canonical_bytes(live_guard) != canonical_bytes(
        expected_guard
    ):
        raise ContinuationCasConflict(guard_path)
    authority_path = resolve_runtime_locator(runtime_root, "lookup-authority.json")
    authority_record, _ = read_canonical_record(authority_path)
    authority = validate_authority(authority_record)
    if authority["task_instance_id"] != receipt["task_instance_id"]:
        raise ContinuationCanonicalJsonError(
            "terminal lookup authority task identity conflicts"
        )
    verify_cancellation_chain(runtime_root, authority)
    pending = {
        "operation_id": operation_id_value,
        "namespace": "guard",
        "action": "delete",
        "record_locator": transaction_guard_locator,
        "expected_record_digest": expected_guard["guard_digest"],
        "new_record_digest": None,
        "staged_record_locator": None,
    }
    if authority["state"] != "clean" and not (
        authority["state"] == "publishing" and authority["pending"] == pending
    ):
        raise ContinuationLookupIncomplete(
            "terminal guard cleanup has unrelated/incomplete lookup publication"
        )
    if live_guard is not None or authority["state"] == "publishing":
        require_exact_artifact_bytes(
            resolve_runtime_locator(operation_root, history_locator(expected_guard)),
            canonical_bytes(expected_guard),
        )
        validate_reservation_responsibility(runtime_root, package)
    if authority["state"] == "publishing" and cleanup is None:
        raise ContinuationLookupIncomplete(
            "guard/delete pending lacks durable responsibility"
        )
    changed: list[str] = []
    if cleanup is None:
        publish_immutable_bytes(cleanup_path, canonical_bytes(cleanup_seed))
        cleanup = cleanup_seed
        changed.append(
            str(cleanup_path.relative_to(runtime_root)).replace("\\", "/")
        )
    require_exact_artifact_bytes(cleanup_path, canonical_bytes(cleanup))
    if authority["state"] == "clean" and live_guard is None:
        return {
            **result,
            "cleanup": cleanup,
            "status": "own_guard_absent",
            "requires_recovery": False,
            "runtime_changed_files": changed,
        }
    if authority["state"] == "clean":
        publishing = {
            **authority,
            "state": "publishing",
            "pending": pending,
            "authority_revision": authority["authority_revision"] + 1,
            "record_revision": authority["record_revision"] + 1,
            "updated_at": updated_at,
        }
        publishing["record_digest"] = authority_record_digest(publishing)
        persist_authority_cas(runtime_root, authority, publishing)
        authority = publishing
        changed.append("lookup-authority.json")
    # Compare all guard bytes at the deletion boundary, under the same task
    # lock. Only an already-durable exact delete pending permits absent replay.
    require_exact_artifact_bytes(authority_path, canonical_bytes(authority))
    require_exact_artifact_bytes(receipt_path, receipt_bytes)
    require_exact_artifact_bytes(cleanup_path, canonical_bytes(cleanup))
    try:
        current_guard_bytes = guard_path.read_bytes()
    except FileNotFoundError:
        current_guard_bytes = None
    if current_guard_bytes is not None:
        if current_guard_bytes != canonical_bytes(expected_guard):
            raise ContinuationCasConflict(guard_path)
        guard_path.unlink()
        changed.append(transaction_guard_locator)
    try:
        guard_path.read_bytes()
    except FileNotFoundError:
        pass
    else:
        raise ContinuationCasConflict(guard_path)
    completed = complete_authority_publication(authority, updated_at=updated_at)
    persist_authority_cas(runtime_root, authority, completed)
    if "lookup-authority.json" not in changed:
        changed.append("lookup-authority.json")
    return {
        **result,
        "cleanup": cleanup,
        "status": "own_guard_cleared",
        "requires_recovery": False,
        "runtime_changed_files": changed,
    }


def classify_initial_guard_recovery_prefix(
    package: Mapping[str, Any],
    marker: Mapping[str, Any],
    publication: Mapping[str, Any],
    proposal: Mapping[str, Any],
    authority: Mapping[str, Any],
    *,
    live_guard_locator: str,
    live_guard_observation: str,
    live_guard: Mapping[str, Any] | None,
    receipt_observation: str,
) -> InitialGuardRecoveryPrefixDecision:
    """Classify Protocol §3.1 durable state without performing I/O or writes.

    ``verified_absent`` is intentionally distinct from ``unknown`` so callers
    cannot turn a read failure into absence.  The classifier validates the
    normal, non-cancelled publication lineage and exact initial proposal/live
    guard/pending bindings, but it does not prove owner, workspace, Effect,
    all-before, receipt contents, or concurrent-writer conditions.
    """

    live_guard_locator = _require_transaction_guard_locator(live_guard_locator)
    observations = {"present", "verified_absent", "unknown"}
    if live_guard_observation not in observations:
        raise ContinuationCanonicalJsonError("live guard observation is invalid")
    if receipt_observation not in observations:
        raise ContinuationCanonicalJsonError("terminal receipt observation is invalid")
    if live_guard_observation == "present" and live_guard is None:
        raise ContinuationCanonicalJsonError("present live guard observation requires a record")
    if live_guard_observation != "present" and live_guard is not None:
        raise ContinuationCanonicalJsonError("non-present live guard observation cannot carry a record")

    package = validate_transaction_package(package)
    marker = validate_candidate_marker(marker)
    if not isinstance(publication, Mapping):
        raise ContinuationCanonicalJsonError("guard publication must be an object")

    if receipt_observation == "present":
        return InitialGuardRecoveryPrefixDecision(
            "delegate_direct_lookup",
            "terminal receipt exists; initial publication recovery must not continue",
        )
    if receipt_observation == "unknown":
        return InitialGuardRecoveryPrefixDecision(
            "needs_review",
            "terminal receipt absence is not proven",
        )
    if live_guard_observation == "unknown":
        return InitialGuardRecoveryPrefixDecision(
            "needs_review",
            "live guard presence is not proven",
        )

    if publication.get("state") == "cancelled":
        return InitialGuardRecoveryPrefixDecision(
            "delegate_cancellation_lane",
            "cancelled state requires Protocol §3.2 typed cancellation validation",
        )

    publication = validate_candidate_publication_lineage(package, marker, publication)
    proposal = _validate_initial_guard_package_binding(package, proposal)
    authority = validate_lookup_authority(authority)
    if authority["task_instance_id"] != package["task_instance_id"]:
        raise ContinuationCanonicalJsonError(
            "lookup authority task_instance_id does not match transaction package"
        )

    exact_live_guard: dict[str, Any] | None = None
    current_live_guard: dict[str, Any] | None = None
    if live_guard_observation == "present":
        assert live_guard is not None
        current_live_guard = validate_transaction_guard(live_guard)
        if canonical_json_bytes(current_live_guard) == canonical_json_bytes(proposal):
            exact_live_guard = _validate_initial_guard_package_binding(package, current_live_guard)

    if publication["state"] == "not_attempted":
        if current_live_guard is not None:
            return InitialGuardRecoveryPrefixDecision(
                "needs_review",
                "live guard exists before durable publish_intent",
            )
        if authority["state"] != "clean" or authority["pending"] is not None:
            return InitialGuardRecoveryPrefixDecision(
                "needs_review",
                "lookup authority is not clean before durable publish_intent",
            )
        return InitialGuardRecoveryPrefixDecision(
            "outside_initial_recovery_lane",
            "initial guard publication has not reached publish_intent",
        )

    if publication["state"] == "publish_intent":
        if current_live_guard is not None and exact_live_guard is None:
            return InitialGuardRecoveryPrefixDecision(
                "needs_review",
                "non-initial live guard exists while publication remains publish_intent",
            )
        if authority["state"] == "publishing":
            _validate_existing_initial_guard_pending(
                authority,
                package,
                proposal,
                live_guard_locator=live_guard_locator,
            )
            return InitialGuardRecoveryPrefixDecision(
                "branch2_resume_pending",
                "exact guard/create pending is durable",
            )
        if authority["state"] != "clean" or authority["pending"] is not None:
            return InitialGuardRecoveryPrefixDecision(
                "needs_review",
                "lookup authority is neither exact initial pending nor clean",
            )
        if live_guard_observation == "verified_absent":
            return InitialGuardRecoveryPrefixDecision(
                "branch1_needs_fresh_gates",
                "publish_intent is durable while live guard is absent and lookup is clean",
            )
        return InitialGuardRecoveryPrefixDecision(
            "branch3_complete_metadata",
            "exact initial live guard is durable while publication remains publish_intent",
        )

    if publication["state"] == "published":
        if publication["published_guard_digest"] != proposal["guard_digest"]:
            raise ContinuationCanonicalJsonError(
                "published guard digest does not match immutable initial proposal"
            )
        if current_live_guard is not None and exact_live_guard is None:
            return InitialGuardRecoveryPrefixDecision(
                "delegate_direct_lookup",
                "live guard has advanced beyond the immutable initial proposal",
            )
        if authority["state"] != "clean" or authority["pending"] is not None:
            return InitialGuardRecoveryPrefixDecision(
                "needs_review",
                "published initial guard requires clean lookup authority",
            )
        if exact_live_guard is None:
            return InitialGuardRecoveryPrefixDecision(
                "needs_review",
                "published initial guard is missing from the live namespace",
            )
        return InitialGuardRecoveryPrefixDecision(
            "published_replay",
            "published/2 and exact initial live guard are already durable",
        )

    raise ContinuationCanonicalJsonError(
        "guard publication state is outside normal recovery progression"
    )


__all__ = [
    "InitialGuardRecoveryPrefixDecision",
    "InitialGuardRecoverySnapshot",
    "build_initial_guard_lookup_pending",
    "classify_initial_guard_recovery_prefix",
    "validate_candidate_publication_lineage",
]
