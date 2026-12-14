"""Exception-atomic helpers for bounded Continuation multi-file commits.

Continuation state is intentionally plain JSON rather than a database.  A
single owner transition can still touch several JSON files, so a Python-level
write failure must not leave a partially advanced generation behind.  This
module snapshots the exact pre-call bytes/existence of the bounded target set
and can restore them with independent low-level atomic writes.

This protects ordinary exceptions/fault injection.  It is not a claim of
cross-file crash atomicity across sudden process or machine loss; existing
reconcile/recovery evidence remains authoritative for abnormal termination.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from ai_context_framework.continuation_transaction_contracts import (
    CLEANUP_INTENT_SOURCE_FIELDS,
    EFFECT_JOURNAL_SCHEMA_VERSION,
    EFFECT_JOURNAL_DOMAIN,
    EFFECT_SNAPSHOT_SCHEMA_VERSION,
    EFFECT_SNAPSHOT_DOMAIN,
    EFFECT_CONTRACT_SCHEMA_VERSION,
    EFFECT_CONTRACT_DOMAIN,
    EFFECT_JOURNAL_FIELDS,
    EFFECT_JOURNAL_ENTRY_FIELDS,
    EFFECT_SNAPSHOT_FIELDS,
    EFFECT_CONTRACT_FIELDS,
    EFFECT_STATUSES,
    EFFECT_RESPONSIBILITIES,
    EFFECT_TERMINALITIES,
    build_effect_journal_projection,
    validate_effect_journal_projection,
    effect_journal_digest,
    effect_contract_digest,
    validate_effect_contract,
    effect_snapshot_digest,
    build_effect_snapshot,
    validate_effect_snapshot,
    ContinuationCanonicalJsonError,
    ContinuationCasConflict,
    ContinuationIdempotencyConflict,
    ContinuationImmutableConflict,
    ContinuationLookupIncomplete,
    ContinuationRequestInvalid,
    ContinuationTargetBeforeImageDrift,
    TRANSACTION_DURABILITY_LEVELS,
    TRANSACTION_PACKAGE_DOMAIN,
    TRANSACTION_PACKAGE_FIELDS,
    TRANSACTION_PACKAGE_SCHEMA_VERSION,
    TRANSACTION_TARGET_FIELDS,
    TRANSACTION_TARGET_LAYOUT,
    WORKSPACE_CONTENT_DOMAIN,
    _EXPECTED_HEAD_RE,
    _canonical_string,
    _canonical_text,
    _require_digest,
    _require_exact_fields,
    _require_identity,
    _require_non_negative_integer,
    _require_safe_identity,
    _require_safe_locator,
    _require_timestamp,
    _validate_guard_cancellation_pointer,
    _validate_cleanup_intent_source,
    _validate_nullable_digest,
    _validate_nullable_safe_identity,
    _validate_nullable_safe_locator,
    canonical_domain_digest,
    canonical_excluding_digest,
    canonical_json_bytes,
    canonical_projection,
    canonical_projection_digest,
    transaction_package_digest,
    validate_transaction_package,
    workspace_content_digest,
)
from ai_context_framework.continuation_migration_intent import (
    MIGRATION_RECORD_DOMAIN,
    MIGRATION_RECORD_FIELDS,
    migration_record_digest,
)
from ai_context_framework.continuation_operation import (
    CANONICAL_RESULT_DOMAIN,
    CALLER_REQUEST_ENVELOPE_FIELDS,
    CALLER_REQUEST_ENVELOPE_SCHEMA_VERSION,
    CHECKPOINT_PAYLOAD_FIELDS,
    CHECKPOINT_PAYLOAD_SCHEMA_VERSION,
    CHECKPOINT_TEXT_LIST_FIELDS,
    CLEANUP_INTENT_FIELDS,
    CLEANUP_RECORD_FIELDS,
    FINALIZE_OPERATION_DOMAIN,
    FINALIZE_REQUEST_DOMAIN,
    FINALIZE_SCOPE_DOMAIN,
    REQUEST_PAYLOAD_FIELDS,
    REQUEST_PAYLOAD_SCHEMA_VERSION,
    TERMINAL_RECEIPT_ABORTED_OUTCOMES,
    TERMINAL_RECEIPT_COMMITTED_OUTCOMES,
    TERMINAL_RECEIPT_DOMAIN,
    TERMINAL_RECEIPT_RECORD_FIELDS,
    TERMINAL_RECEIPT_RESULT_FIELDS,
    TERMINAL_RECEIPT_SCHEMA_VERSION,
    _CHECKPOINT_STATUSES,
    _SAFE_LOCATOR_IDENTITY_RE,
    _bind_caller_request_envelope as _bind_caller_request_envelope_impl,
    _decode_caller_request_envelope,
    _direct_lookup_operation as _direct_lookup_operation_impl,
    _direct_lookup_request as _direct_lookup_request_impl,
    _observe_terminal_reservation_responsibility as _observe_terminal_reservation_responsibility_impl,
    _publish_terminal_receipt as _publish_terminal_receipt_impl,
    _replay_terminal_preparation as _replay_terminal_preparation_impl,
    _validate_terminal_reservation_responsibility as _validate_terminal_reservation_responsibility_impl,
    _validate_checkpoint_payload,
    _validate_request_payload,
    build_terminal_cleanup,
    build_terminal_receipt,
    build_caller_request_envelope,
    caller_request_locator,
    canonical_result_digest,
    cleanup_intent_digest,
    finalize_scope_id,
    operation_id,
    request_payload_digest,
    terminal_receipt_digest,
    terminal_receipt_locator,
    validate_caller_request_envelope,
    validate_terminal_cleanup,
    validate_terminal_receipt,
    validate_terminal_receipt_package_binding,
    validate_terminal_receipt_request_binding,
)
from ai_context_framework.continuation_runtime_workspace import (
    PREPARED_WORKSPACE_SNAPSHOT_DOMAIN,
    RuntimeGitIndexStageEntry,
    WORKSPACE_COMPONENTS_FIELDS,
    WORKSPACE_COMPONENTS_SCHEMA_VERSION,
    WORKSPACE_COMPONENT_DOMAINS,
    WORKSPACE_COMPONENT_ENTRY_FIELDS,
    WORKSPACE_FINGERPRINT_DIGEST_FIELDS,
    WORKSPACE_FINGERPRINT_DOMAIN,
    WORKSPACE_FINGERPRINT_FIELDS,
    WORKSPACE_FINGERPRINT_SCHEMA_VERSION,
    _publish_prepared_workspace_components as _publish_prepared_workspace_components_impl,
    _require_workspace_path,
    _validate_workspace_components_structure,
    _verify_prepared_workspace_components as _verify_prepared_workspace_components_impl,
    _workspace_path_sort_key,
    build_workspace_fingerprint,
    parse_runtime_git_index_stage,
    prepared_workspace_snapshot_digest,
    validate_prepared_workspace_binding,
    validate_prepared_workspace_metadata_binding,
    validate_runtime_git_head_tree,
    validate_workspace_components,
    validate_workspace_fingerprint,
    workspace_component_digests,
    workspace_fingerprint_digest,
)
from ai_context_framework.continuation_transaction_guard import (
    CANDIDATE_MARKER_DOMAIN,
    CANDIDATE_MARKER_FIELDS,
    CANDIDATE_MARKER_RECORD_FIELDS,
    CANDIDATE_MARKER_SCHEMA_VERSION,
    GUARD_PUBLICATION_DIGEST_FIELDS,
    GUARD_PUBLICATION_DOMAIN,
    GUARD_PUBLICATION_RECORD_FIELDS,
    GUARD_PUBLICATION_SCHEMA_VERSION,
    GUARD_PROPOSAL_CANCELLATION_DIGEST_FIELDS,
    GUARD_PROPOSAL_CANCELLATION_DOMAIN,
    GUARD_PROPOSAL_CANCELLATION_REASONS,
    GUARD_PROPOSAL_CANCELLATION_RECORD_FIELDS,
    GUARD_PROPOSAL_CANCELLATION_SCHEMA_VERSION,
    LOOKUP_AUTHORITY_DIGEST_FIELDS,
    LOOKUP_AUTHORITY_DOMAIN,
    LOOKUP_AUTHORITY_RECORD_FIELDS,
    LOOKUP_AUTHORITY_SCHEMA_VERSION,
    LOOKUP_PENDING_FIELDS,
    TRANSACTION_GUARD_DOMAIN,
    TRANSACTION_GUARD_LOCATOR,
    TRANSACTION_GUARD_RECORD_FIELDS,
    TRANSACTION_GUARD_SCHEMA_VERSION,
    TRANSACTION_GUARD_STATES,
    _persist_lookup_authority_cas,
    _publish_candidate_marker_from_lookup_pending,
    _publish_transaction_guard_proposal,
    _require_transaction_guard_locator,
    _verify_lookup_guard_cancellation_chain,
    advance_guard_publication_to_publish_intent,
    advance_guard_publication_to_published,
    advance_lookup_authority_to_publishing_create,
    build_candidate_marker,
    build_candidate_lookup_pending,
    build_initial_transaction_guard,
    build_initial_lookup_authority,
    build_initial_guard_publication,
    candidate_marker_digest,
    candidate_marker_locator,
    candidate_marker_staging_locator,
    complete_lookup_authority_publication,
    guard_history_locator,
    guard_publication_digest,
    guard_proposal_cancellation_digest,
    guard_proposal_cancellation_locator,
    guard_proposal_cancellation_source_authority_digest,
    initialize_guard_publication_record,
    initialize_lookup_authority_record,
    initial_guard_publication_digest,
    lookup_authority_record_digest,
    persist_guard_publication_cas,
    publish_candidate_marker,
    publish_live_guard_from_lookup_pending,
    stage_candidate_marker,
    transaction_guard_digest,
    _validate_lookup_pending,
    validate_candidate_marker,
    validate_guard_publication_progress_record,
    validate_guard_proposal_cancellation,
    validate_initial_guard_publication,
    validate_lookup_authority,
    validate_transaction_guard,
)
from ai_context_framework.continuation_transaction_guard_recovery import (
    InitialGuardRecoveryPrefixDecision,
    InitialGuardRecoverySnapshot,
    _complete_initial_guard_publication_after_fresh_proof as _complete_initial_guard_publication_after_fresh_proof_impl,
    _persist_initial_guard_pending_after_fresh_gates as _persist_initial_guard_pending_after_fresh_gates_impl,
    _read_initial_guard_recovery_snapshot as _read_initial_guard_recovery_snapshot_impl,
    _recover_original_guard_to_prepared as _recover_original_guard_to_prepared_impl,
    _recover_terminal_own_guard as _recover_terminal_own_guard_impl,
    _resume_initial_guard_lookup_publication as _resume_initial_guard_lookup_publication_impl,
    _verify_initial_guard_publication_snapshot as _verify_initial_guard_publication_snapshot_impl,
    _verify_transaction_targets_all_before as _verify_transaction_targets_all_before_impl,
    _validate_existing_initial_guard_pending,
    _validate_initial_guard_package_binding,
    build_initial_guard_lookup_pending,
    classify_initial_guard_recovery_prefix,
    validate_candidate_publication_lineage,
)
from ai_context_framework.continuation_transaction_storage import (
    ContinuationTransactionError,
    FileSnapshot,
    _atomic_write_bytes,
    _cas_replace_canonical_bytes,
    _decode_canonical_record,
    _observe_optional_canonical_record,
    _read_canonical_record,
    _require_exact_artifact_bytes,
    _resolve_runtime_locator,
    _runtime_locator_component_redirects,
    _write_all,
    publish_immutable_bytes as _publish_immutable_bytes,
    restore_paths,
    snapshot_paths,
)


CONTROL_V2_RECORD_DOMAIN = "acf.finalize.control-v2.v1"
CONFIG_V2_RECORD_DOMAIN = "acf.finalize.config-v2.v1"
# Protocol requires a bounded cancellation walk but does not freeze a dedicated
# chain-count constant.  Keep the production reader deliberately conservative
# and fixed (not caller-expandable) until that value is separately frozen.
GUARD_CANCELLATION_CHAIN_MAX_DEPTH = 64
GUARD_CANCELLATION_RECORD_MAX_BYTES = 1024 * 1024
GUARD_CANCELLATION_CHAIN_MAX_BYTES = 8 * 1024 * 1024
CONTROL_V2_RECORD_FIELDS = (
    "schema_version",
    "protocol_version",
    "task_instance_id",
    "migration_state",
    "migration_id",
    "preserved_generation",
    "source_snapshot_digest",
    "source_snapshot_locator",
    "target_config_digest",
    "target_config_locator",
    "migration_receipt_digest",
    "revision",
)
CONFIG_V2_RECORD_FIELDS = (
    "schema_version",
    "migration_id",
    "task_instance_id",
    "source_snapshot_digest",
    "source_snapshot_locator",
    "source_control_digest",
    "source_config_projection_digest",
    "mapping_version",
    "mapping_digest",
    "config_state",
    "revision",
    "config_locator",
    "target_config_digest",
    "task_id",
    "title",
    "objective",
    "workspace_root",
    "expected_branch",
    "bootstrap_head",
    "workstream_id",
    "work_selection_mode",
    "timing_profile",
    "interval_minutes",
    "lease_ttl_minutes",
    "renew_interval_minutes",
    "heartbeat_interval_minutes",
    "stale_after_minutes",
    "history_policy",
    "created_at",
    "updated_at",
)
def verify_prepared_workspace_components(
    operation_root: Path,
    package: Mapping[str, Any],
    components: Mapping[str, Any],
    fingerprint: Mapping[str, Any],
) -> dict[str, Any]:
    """Compatibility adapter for immutable prepared-workspace exact reopen."""

    return _verify_prepared_workspace_components_impl(
        operation_root,
        package,
        components,
        fingerprint,
        resolve_runtime_locator=_resolve_runtime_locator,
        require_exact_artifact_bytes=_require_exact_artifact_bytes,
    )


def publish_prepared_workspace_components(
    operation_root: Path,
    package: Mapping[str, Any],
    components: Mapping[str, Any],
    fingerprint: Mapping[str, Any],
    *,
    content_witnesses: Mapping[tuple[str, int, str], bytes],
) -> dict[str, Any]:
    """Compatibility adapter for immutable prepared-workspace publication."""

    return _publish_prepared_workspace_components_impl(
        operation_root,
        package,
        components,
        fingerprint,
        content_witnesses=content_witnesses,
        resolve_runtime_locator=_resolve_runtime_locator,
        publish_immutable_bytes=publish_immutable_bytes,
    )




def validate_transaction_package_request_binding(
    package: Mapping[str, Any],
    envelope: Mapping[str, Any],
) -> dict[str, Any]:
    """Bind one immutable package to the exact durable caller request.

    The caller request is task-instance-wide idempotency authority.  A package
    must therefore inherit every request/scope/owner identity from the durable
    envelope instead of merely carrying a self-consistent package digest.
    """

    validated_package = validate_transaction_package(package)
    validated_envelope = validate_caller_request_envelope(envelope)
    payload = validated_envelope["payload"]
    expected = {
        "operation_id": validated_envelope["operation_id"],
        "finalize_scope_id": validated_envelope["finalize_scope_id"],
        "task_instance_id": payload["task_instance_id"],
        "task_id": payload["task_id"],
        "client_request_id": payload["client_request_id"],
        "request_digest": validated_envelope["request_digest"],
        "lease_id": payload["lease_id"],
        "generation": payload["generation"],
        "expected_head": payload["expected_head"],
    }
    for field, value in expected.items():
        if validated_package[field] != value:
            raise ContinuationCanonicalJsonError(
                f"transaction package {field} does not match caller request"
            )
    return validated_package


def publish_transaction_package(
    operation_root: Path,
    record: Mapping[str, Any],
    *,
    locator: str = "package.json",
) -> tuple[str, dict[str, Any]]:
    """Create or replay one immutable transaction package.

    Package identity excludes ``published_at``.  A retry with the same frozen
    semantic package therefore reopens and preserves the first durable
    timestamp instead of treating timestamp-only reconstruction as conflict.
    """

    package = validate_transaction_package(record)
    path = _resolve_runtime_locator(Path(operation_root), locator)
    package_bytes = canonical_json_bytes(package)

    def replay_existing() -> dict[str, Any]:
        try:
            existing_record, existing_bytes = _read_canonical_record(path)
            existing = validate_transaction_package(existing_record)
        except (ContinuationCasConflict, ContinuationCanonicalJsonError) as exc:
            raise ContinuationImmutableConflict(path) from exc
        expected_existing = dict(package)
        expected_existing["published_at"] = existing["published_at"]
        expected_existing["package_digest"] = transaction_package_digest(
            expected_existing
        )
        if canonical_json_bytes(expected_existing) != existing_bytes:
            raise ContinuationImmutableConflict(path)
        return existing

    try:
        path.read_bytes()
    except FileNotFoundError:
        try:
            publication = publish_immutable_bytes(path, package_bytes)
        except ContinuationImmutableConflict:
            return "replayed", replay_existing()
        if publication == "created":
            return "created", package
        return "replayed", replay_existing()
    except OSError as exc:
        raise ContinuationImmutableConflict(path) from exc
    return "replayed", replay_existing()


def publish_transaction_guard_proposal(
    runtime_root: Path,
    record: Mapping[str, Any],
) -> tuple[str, str, dict[str, Any]]:
    """Create-or-replay an immutable content-addressed guard-history proposal.

    guard_digest deliberately excludes updated_at. Therefore a retry may
    reconstruct the same proposal projection with a later timestamp while
    still addressing the same immutable locator. In that case the first
    durable proposal wins: reopen and validate it, preserve its exact bytes and
    timestamp, and report a replay rather than treating the timestamp-only
    difference as an immutable conflict.
    """

    return _publish_transaction_guard_proposal(
        runtime_root,
        record,
        resolve_runtime_locator=_resolve_runtime_locator,
        publish_bytes=publish_immutable_bytes,
    )


def verify_lookup_guard_cancellation_chain(
    runtime_root: Path,
    authority: Mapping[str, Any],
) -> tuple[dict[str, Any], ...]:
    """Verify the consumed guard-cancellation chain from the live authority head.

    The Protocol v2 authority pointer is the only traversal root.  The reader
    never enumerates cancellation directories and never treats a missing,
    unreadable or over-budget audit as proof of absence.  Those storage and
    completeness failures remain distinct from proven canonical or lineage
    corruption so callers can preserve the frozen lookup-incomplete contract.
    """

    return _verify_lookup_guard_cancellation_chain(
        runtime_root,
        authority,
        resolve_runtime_locator=_resolve_runtime_locator,
        chain_max_depth=GUARD_CANCELLATION_CHAIN_MAX_DEPTH,
        record_max_bytes=GUARD_CANCELLATION_RECORD_MAX_BYTES,
        chain_max_bytes=GUARD_CANCELLATION_CHAIN_MAX_BYTES,
    )


def publish_candidate_marker_from_lookup_pending(
    runtime_root: Path,
    operation_root: Path,
    authority: Mapping[str, Any],
    marker: Mapping[str, Any],
) -> tuple[str, str, dict[str, Any]]:
    """Consume exact candidate/create pending into the formal marker path."""

    return _publish_candidate_marker_from_lookup_pending(
        runtime_root,
        operation_root,
        authority,
        marker,
        resolve_runtime_locator=_resolve_runtime_locator,
        verify_cancellation_chain=verify_lookup_guard_cancellation_chain,
    )


def persist_lookup_authority_cas(
    runtime_root: Path,
    expected: Mapping[str, Any],
    replacement: Mapping[str, Any],
    *,
    locator: str = "lookup-authority.json",
) -> str:
    """Durably CAS one normal lookup-authority publish/complete transition."""

    return _persist_lookup_authority_cas(
        runtime_root,
        expected,
        replacement,
        locator=locator,
        resolve_runtime_locator=_resolve_runtime_locator,
        verify_cancellation_chain=verify_lookup_guard_cancellation_chain,
    )


def read_initial_guard_recovery_snapshot(
    runtime_root: Path,
    operation_root: Path,
    *,
    package_locator: str,
    candidate_marker_locator: str,
    live_guard_locator: str = TRANSACTION_GUARD_LOCATOR,
) -> InitialGuardRecoverySnapshot:
    """Reopen the durable Protocol §3.1 classification inputs from disk.

    ``package_locator`` is relative to ``operation_root``.  The candidate marker
    locator is relative to ``runtime_root`` so callers can keep the namespace
    layout outside the operation directory.  The stable terminal receipt
    locator is derived from the validated operation id.

    Package, marker, publication, proposal and lookup-authority are mandatory:
    missing, malformed or cross-bound records fail closed.  The live guard and
    terminal receipt are observations because verified absence is a legitimate
    recovery prefix while unreadable/corrupt state must remain ``unknown``.
    """

    return _read_initial_guard_recovery_snapshot_impl(
        runtime_root,
        operation_root,
        package_locator=package_locator,
        candidate_marker_locator=candidate_marker_locator,
        live_guard_locator=live_guard_locator,
        resolve_runtime_locator=_resolve_runtime_locator,
        terminal_receipt_locator=terminal_receipt_locator,
        validate_terminal_receipt=validate_terminal_receipt,
        validate_terminal_receipt_package_binding=(
            validate_terminal_receipt_package_binding
        ),
    )


def _verify_initial_guard_publication_snapshot(
    runtime_root: Path,
    operation_root: Path,
    package: Mapping[str, Any],
    guard: Mapping[str, Any],
    authority: Mapping[str, Any],
    *,
    live_guard_locator: str,
) -> dict[str, Any]:
    """Reopen the immutable initial guard and exact live/lookup snapshot.

    Published-revision replay is valid only while the current live guard still
    equals the immutable revision-1 proposal and lookup authority is the exact
    clean successor supplied by the caller.  An advanced guard, terminal
    receipt, successor or other lineage change must be routed through normal
    direct lookup instead of being misreported as initial-publication replay.
    """

    return _verify_initial_guard_publication_snapshot_impl(
        runtime_root,
        operation_root,
        package,
        guard,
        authority,
        live_guard_locator=live_guard_locator,
        resolve_runtime_locator=_resolve_runtime_locator,
        verify_cancellation_chain=verify_lookup_guard_cancellation_chain,
    )


def verify_transaction_targets_all_before(
    runtime_root: Path,
    operation_root: Path,
    package: Mapping[str, Any],
) -> tuple[str, ...]:
    """Reopen every canonical business target and prove the package before-image.

    Protocol v2 recovery must compare the current filesystem state with the
    immutable package witnesses; a cached ``all_before`` boolean is not
    sufficient.  Present before-images are verified against their immutable
    blob bytes and SHA-256 digest before those bytes are compared with the live
    target.  Absent before-images require the live target to remain absent.

    This helper is deliberately read-only.  It is suitable for use while the
    caller holds the task state lock, but it does not itself prove owner,
    workspace, Effect, receipt, or concurrent-writer conditions.
    """

    return _verify_transaction_targets_all_before_impl(
        runtime_root,
        operation_root,
        package,
        resolve_runtime_locator=_resolve_runtime_locator,
    )


def persist_initial_guard_pending_after_fresh_gates(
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
) -> str:
    """Persist branch-1 guard/create pending after the caller's fresh gates pass.

    This helper deliberately accepts no boolean "authorized" flag.  The caller
    must hold the task state lock and independently satisfy Protocol §3.1
    branch-1 owner/capability/workspace/effect/business-target gates before
    constructing the supplied publishing_authority successor.  This function
    only revalidates exact durable lineage and persists that exact successor.
    """

    return _persist_initial_guard_pending_after_fresh_gates_impl(
        runtime_root,
        operation_root,
        package,
        marker,
        publication,
        guard,
        authority,
        publishing_authority,
        live_guard_locator=live_guard_locator,
        resolve_runtime_locator=_resolve_runtime_locator,
        persist_lookup_authority_cas=persist_lookup_authority_cas,
        verify_cancellation_chain=verify_lookup_guard_cancellation_chain,
        verify_targets_all_before=verify_transaction_targets_all_before,
    )


def resume_initial_guard_lookup_publication(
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
) -> tuple[str, str, dict[str, Any]]:
    """Complete Protocol §3.1 branch 2 without changing guard bytes.

    The caller must hold the same task state lock.  Immediately before the live
    guard create/replay, this helper rechecks the exact durable publish-intent
    fence so a cancelled/stale publication cannot consume the staged guard.
    """

    return _resume_initial_guard_lookup_publication_impl(
        runtime_root,
        operation_root,
        package,
        marker,
        publication,
        guard,
        authority,
        live_guard_locator=live_guard_locator,
        completed_at=completed_at,
        resolve_runtime_locator=_resolve_runtime_locator,
        persist_lookup_authority_cas=persist_lookup_authority_cas,
        verify_cancellation_chain=verify_lookup_guard_cancellation_chain,
        verify_targets_all_before=verify_transaction_targets_all_before,
    )


def complete_initial_guard_publication_after_fresh_proof(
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
) -> tuple[str, dict[str, Any]]:
    """Perform only Protocol §3.1 branch-3 metadata completion.

    The caller must already hold the task state lock and complete the full
    branch-3 fresh proof: receipt absence, six all-before targets, current
    workspace/HEAD/effect evidence and concurrent-writer exclusion.  This
    helper accepts no synthetic proof flag; it verifies the durable lineage,
    exact proposal/live-guard bytes and clean lookup state, then performs only
    the publish_intent/1 -> published/2 CAS.  A response-loss replay preserves
    the first durable published bytes.
    """

    return _complete_initial_guard_publication_after_fresh_proof_impl(
        runtime_root,
        operation_root,
        package,
        marker,
        publication,
        guard,
        authority,
        live_guard_locator=live_guard_locator,
        updated_at=updated_at,
        resolve_runtime_locator=_resolve_runtime_locator,
        verify_publication_snapshot=_verify_initial_guard_publication_snapshot,
    )


def control_v2_record_digest(record: Mapping[str, Any]) -> str:
    return canonical_projection_digest(CONTROL_V2_RECORD_DOMAIN, record, CONTROL_V2_RECORD_FIELDS)


def config_v2_record_digest(record: Mapping[str, Any]) -> str:
    return canonical_projection_digest(CONFIG_V2_RECORD_DOMAIN, record, CONFIG_V2_RECORD_FIELDS)


def bind_caller_request_envelope(
    runtime_root: Path,
    payload: Mapping[str, Any],
    *,
    persisted_at: str,
) -> tuple[str, dict[str, Any]]:
    """Compatibility adapter for caller-request durable create/replay."""

    return _bind_caller_request_envelope_impl(
        runtime_root,
        payload,
        persisted_at=persisted_at,
        resolve_runtime_locator=_resolve_runtime_locator,
        publish_immutable_bytes=publish_immutable_bytes,
    )


def publish_terminal_receipt(
    runtime_root: Path,
    record: Mapping[str, Any],
) -> tuple[str, str, dict[str, Any]]:
    """Compatibility adapter for immutable terminal-receipt publication."""

    return _publish_terminal_receipt_impl(
        runtime_root,
        record,
        resolve_runtime_locator=_resolve_runtime_locator,
        read_canonical_record=_read_canonical_record,
        publish_immutable_bytes=publish_immutable_bytes,
    )


def observe_terminal_reservation_responsibility(
    runtime_root: Path, package: Mapping[str, Any]
) -> str:
    """Compatibility adapter for the exact terminal reservation observer."""

    return _observe_terminal_reservation_responsibility_impl(
        runtime_root,
        package,
        resolve_runtime_locator=_resolve_runtime_locator,
        decode_canonical_record=_decode_canonical_record,
    )


def _validate_terminal_reservation_responsibility(
    runtime_root: Path, package: Mapping[str, Any]
) -> None:
    """Compatibility adapter for the operation-owned responsibility check."""

    _validate_terminal_reservation_responsibility_impl(
        runtime_root,
        package,
        observe_terminal_reservation_responsibility=(
            observe_terminal_reservation_responsibility
        ),
    )


def recover_original_guard_to_prepared(
    runtime_root: Path,
    operation_id_value: str,
    expected_guard: Mapping[str, Any],
    *,
    updated_at: str,
) -> dict[str, Any]:
    """Compatibility adapter for original recovery/review → prepared."""

    return _recover_original_guard_to_prepared_impl(
        runtime_root,
        operation_id_value,
        expected_guard,
        updated_at=updated_at,
        transaction_guard_locator=TRANSACTION_GUARD_LOCATOR,
        history_max_depth=256,
        resolve_runtime_locator=_resolve_runtime_locator,
        read_canonical_record=_read_canonical_record,
        observe_optional_record=_observe_optional_canonical_record,
        terminal_receipt_locator=terminal_receipt_locator,
        validate_terminal_receipt_package_binding=(
            validate_terminal_receipt_package_binding
        ),
        verify_cancellation_chain=verify_lookup_guard_cancellation_chain,
        verify_targets_all_before=verify_transaction_targets_all_before,
        publish_guard_proposal=publish_transaction_guard_proposal,
        persist_authority_cas=persist_lookup_authority_cas,
        cas_replace_canonical_bytes=_cas_replace_canonical_bytes,
        require_exact_artifact_bytes=_require_exact_artifact_bytes,
        canonical_bytes=canonical_json_bytes,
    )


def recover_terminal_own_guard(
    runtime_root: Path,
    operation_id_value: str,
    expected_guard: Mapping[str, Any],
    *,
    updated_at: str,
) -> dict[str, Any]:
    """Compatibility adapter for terminal own-guard recovery orchestration."""

    return _recover_terminal_own_guard_impl(
        runtime_root,
        operation_id_value,
        expected_guard,
        updated_at=updated_at,
        cleanup_intent_fields=CLEANUP_INTENT_FIELDS,
        transaction_guard_locator=TRANSACTION_GUARD_LOCATOR,
        require_safe_identity=_require_safe_identity,
        resolve_runtime_locator=_resolve_runtime_locator,
        read_canonical_record=_read_canonical_record,
        validate_package=validate_transaction_package,
        receipt_locator=terminal_receipt_locator,
        validate_receipt_package_binding=validate_terminal_receipt_package_binding,
        validate_guard=validate_transaction_guard,
        build_cleanup=build_terminal_cleanup,
        observe_optional_record=_observe_optional_canonical_record,
        validate_cleanup=validate_terminal_cleanup,
        validate_authority=validate_lookup_authority,
        verify_cancellation_chain=verify_lookup_guard_cancellation_chain,
        require_exact_artifact_bytes=_require_exact_artifact_bytes,
        validate_reservation_responsibility=(
            _validate_terminal_reservation_responsibility
        ),
        publish_immutable_bytes=publish_immutable_bytes,
        authority_record_digest=lookup_authority_record_digest,
        persist_authority_cas=persist_lookup_authority_cas,
        complete_authority_publication=complete_lookup_authority_publication,
        history_locator=guard_history_locator,
        canonical_bytes=canonical_json_bytes,
    )


def direct_lookup_operation(
    runtime_root: Path,
    operation_id_value: str,
) -> dict[str, Any]:
    """Compatibility adapter for exact terminal/candidate operation lookup."""

    return _direct_lookup_operation_impl(
        runtime_root,
        operation_id_value,
        resolve_runtime_locator=_resolve_runtime_locator,
        observe_optional_canonical_record=_observe_optional_canonical_record,
        candidate_marker_locator=candidate_marker_locator,
        validate_candidate_marker=validate_candidate_marker,
        validate_lookup_authority=validate_lookup_authority,
        verify_lookup_guard_cancellation_chain=(
            verify_lookup_guard_cancellation_chain
        ),
    )


def direct_lookup_request(
    runtime_root: Path,
    client_request_id: str,
) -> dict[str, Any]:
    """Compatibility adapter for caller-request exact-path lookup."""

    return _direct_lookup_request_impl(
        runtime_root,
        client_request_id,
        resolve_runtime_locator=_resolve_runtime_locator,
        direct_lookup_operation=direct_lookup_operation,
    )


def replay_terminal_preparation(
    runtime_root: Path,
    request_payload: Mapping[str, Any],
    package: Mapping[str, Any],
    *,
    prepared_at: str,
) -> dict[str, Any] | None:
    """Compatibility adapter for read-only terminal response-loss replay."""

    return _replay_terminal_preparation_impl(
        runtime_root,
        request_payload,
        package,
        prepared_at=prepared_at,
        resolve_runtime_locator=_resolve_runtime_locator,
        observe_optional_canonical_record=_observe_optional_canonical_record,
        direct_lookup_request=direct_lookup_request,
        validate_transaction_package_request_binding=(
            validate_transaction_package_request_binding
        ),
    )


def publish_immutable_bytes(path: Path, content: bytes) -> str:
    """Compatibility adapter for the dependency-light storage implementation."""

    return _publish_immutable_bytes(path, content, write_all=_write_all)


def prepare_initial_transaction_guard(
    runtime_root: Path,
    request_payload: Mapping[str, Any],
    package: Mapping[str, Any],
    components: Mapping[str, Any],
    fingerprint: Mapping[str, Any],
    *,
    content_witnesses: Mapping[tuple[str, int, str], bytes] | None,
    prepared_at: str,
    refresh_prepared_workspace: Callable[[Mapping[str, Any]], Mapping[str, Any]],
    request_binding: tuple[str, Mapping[str, Any]] | None = None,
    observe_current_workspace: Callable[[], Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Durably prepare one formal transaction and publish its initial guard.

    The caller must hold the canonical task state lock and must already have
    established owner/capability, Effect, storage, path/ACL and exclusive
    writer gates.  This function does not accept synthetic authorization
    booleans.  Instead it binds the caller request, immutable package and exact
    workspace evidence, publishes the candidate marker (the formal-operation
    linearization point), and drives the existing response-loss-safe initial
    guard state machine to ``published/2``.

    ``refresh_prepared_workspace`` is invoked immediately before a new formal
    marker and before guard publication/recovery.  It must perform a fresh
    exact runtime observation and return the ordinary
    ``validate_prepared_workspace_binding`` result for the supplied durable
    package.  Any drift therefore fails before the next protocol write.
    """

    runtime_root = Path(runtime_root)
    _require_timestamp(prepared_at, label="transaction prepare timestamp")

    terminal_replay = replay_terminal_preparation(
        runtime_root, request_payload, package, prepared_at=prepared_at
    )
    if terminal_replay is not None:
        return terminal_replay

    if request_binding is None:
        request_publication, envelope = bind_caller_request_envelope(
            runtime_root,
            request_payload,
            persisted_at=prepared_at,
        )
    else:
        request_publication, raw_envelope = request_binding
        if request_publication not in {"created", "replayed"}:
            raise ContinuationCanonicalJsonError(
                "prebound caller-request publication state is invalid"
            )
        envelope = validate_caller_request_envelope(raw_envelope)
        incoming = build_caller_request_envelope(
            request_payload,
            persisted_at=prepared_at,
        )
        for field in (
            "request_digest",
            "canonical_request_bytes_b64",
            "finalize_scope_id",
            "operation_id",
            "request_file_locator",
        ):
            if envelope[field] != incoming[field]:
                path = _resolve_runtime_locator(
                    runtime_root,
                    incoming["request_file_locator"],
                )
                raise ContinuationIdempotencyConflict(path)
    validated_package = validate_transaction_package_request_binding(
        package,
        envelope,
    )
    frozen_binding = validate_prepared_workspace_metadata_binding(
        validated_package,
        components,
        fingerprint,
    )
    operation_id_value = validated_package["operation_id"]
    lookup_path = _resolve_runtime_locator(runtime_root, "lookup-authority.json")
    authority_observation, durable_authority = _observe_optional_canonical_record(
        lookup_path,
        validate_lookup_authority,
    )
    if authority_observation == "unknown":
        raise ContinuationCasConflict(lookup_path)
    if authority_observation == "verified_absent":
        raise ContinuationLookupIncomplete(
            "lookup authority is missing; Protocol v2 migration completeness must "
            "initialize it only after proving the namespace empty",
            path=lookup_path,
        )
    assert durable_authority is not None
    durable_authority = validate_lookup_authority(durable_authority)
    if durable_authority["task_instance_id"] != validated_package["task_instance_id"]:
        raise ContinuationCanonicalJsonError(
            "lookup authority task_instance_id does not match transaction package"
        )
    operation_root = _resolve_runtime_locator(
        runtime_root,
        f"transactions/{operation_id_value}",
    )

    marker_locator = candidate_marker_locator(operation_id_value)
    marker_path = _resolve_runtime_locator(runtime_root, marker_locator)
    marker_observation, durable_marker = _observe_optional_canonical_record(
        marker_path,
        validate_candidate_marker,
    )
    if marker_observation == "unknown":
        raise ContinuationImmutableConflict(marker_path)

    def validate_refreshed_workspace(
        package_record: Mapping[str, Any],
    ) -> dict[str, Any]:
        refreshed = refresh_prepared_workspace(package_record)
        if not isinstance(refreshed, Mapping):
            raise ContinuationCanonicalJsonError(
                "fresh prepared workspace binding must be an object"
            )
        witnesses = refreshed.get("content_witnesses", content_witnesses)
        if not isinstance(witnesses, Mapping):
            raise ContinuationCanonicalJsonError(
                "fresh prepared workspace binding must include exact content witnesses"
            )
        validated = validate_prepared_workspace_binding(
            package_record,
            refreshed.get("components"),
            refreshed.get("fingerprint"),
            content_witnesses=witnesses,
        )
        if validated["snapshot_digest"] != frozen_binding["snapshot_digest"]:
            raise ContinuationCanonicalJsonError(
                "fresh prepared workspace snapshot does not match frozen binding"
            )
        if canonical_json_bytes(validated["fingerprint"]) != canonical_json_bytes(
            frozen_binding["fingerprint"]
        ):
            raise ContinuationCanonicalJsonError(
                "fresh prepared workspace fingerprint does not match frozen binding"
            )
        if canonical_json_bytes(validated["components"]) != canonical_json_bytes(
            frozen_binding["components"]
        ):
            raise ContinuationCanonicalJsonError(
                "fresh prepared workspace components do not match frozen binding"
            )
        return {
            **validated,
            "content_witnesses": dict(witnesses),
        }

    # The caller request is already durable.  For a not-yet-formal operation,
    # finish the blocking exact workspace preflight before package or candidate
    # bytes are published.  A consumed candidate instead reopens its immutable
    # prepared evidence without requiring the current checkout to roll back.
    initial_strict_workspace: dict[str, Any] | None = None
    if marker_observation == "verified_absent":
        if content_witnesses is not None:
            direct_binding = validate_prepared_workspace_binding(
                validated_package,
                components,
                fingerprint,
                content_witnesses=content_witnesses,
            )
            initial_strict_workspace = {
                **direct_binding,
                "content_witnesses": dict(content_witnesses),
            }
        else:
            initial_strict_workspace = validate_refreshed_workspace(validated_package)

    try:
        operation_root.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ContinuationRequestInvalid(
            "transaction operation root cannot be created",
            path=operation_root,
        ) from exc
    operation_root = _resolve_runtime_locator(
        runtime_root,
        f"transactions/{operation_id_value}",
    )
    package_publication, durable_package = publish_transaction_package(
        operation_root,
        validated_package,
    )
    durable_package = validate_transaction_package_request_binding(
        durable_package,
        envelope,
    )

    prepared_binding = frozen_binding
    strict_workspace_verified = initial_strict_workspace is not None
    if initial_strict_workspace is not None:
        prepared_binding = {
            key: initial_strict_workspace[key]
            for key in ("components", "fingerprint", "snapshot_digest")
        }
        workspace_publication = publish_prepared_workspace_components(
            operation_root,
            durable_package,
            prepared_binding["components"],
            prepared_binding["fingerprint"],
            content_witnesses=initial_strict_workspace["content_witnesses"],
        )
    else:
        workspace_publication = verify_prepared_workspace_components(
            operation_root,
            durable_package,
            frozen_binding["components"],
            frozen_binding["fingerprint"],
        )

    initial_publication = build_initial_guard_publication(
        task_instance_id=durable_package["task_instance_id"],
        operation_id=operation_id_value,
        transaction_epoch=durable_package["transaction_epoch"],
        package_digest=durable_package["package_digest"],
        updated_at=durable_package["published_at"],
    )
    publication_path = _resolve_runtime_locator(
        operation_root,
        durable_package["guard_publication_locator"],
    )
    publication_observation, current_publication = _observe_optional_canonical_record(
        publication_path,
        validate_guard_publication_progress_record,
    )
    if publication_observation == "unknown":
        raise ContinuationCasConflict(publication_path)
    if publication_observation == "verified_absent":
        if marker_observation != "verified_absent":
            raise ContinuationImmutableConflict(publication_path)
        publication_initialization = initialize_guard_publication_record(
            operation_root,
            initial_publication,
            locator=durable_package["guard_publication_locator"],
        )
        current_publication = initial_publication
    else:
        publication_initialization = "replayed"
    assert current_publication is not None
    if (
        initial_guard_publication_digest(current_publication)
        != initial_publication["record_digest"]
    ):
        raise ContinuationCanonicalJsonError(
            "durable guard publication does not match transaction package lineage"
        )

    marker_seed = build_candidate_marker(
        durable_package,
        initial_publication,
        published_at=durable_package["published_at"],
    )

    guard_seed = build_initial_transaction_guard(
        durable_package,
        updated_at=durable_package["published_at"],
    )
    proposal_locator = guard_history_locator(guard_seed)
    proposal_path = _resolve_runtime_locator(operation_root, proposal_locator)
    proposal_observation, _ = _observe_optional_canonical_record(
        proposal_path,
        validate_transaction_guard,
    )
    if proposal_observation == "unknown":
        raise ContinuationImmutableConflict(proposal_path)

    live_guard_path = _resolve_runtime_locator(runtime_root, TRANSACTION_GUARD_LOCATOR)
    live_guard_observation, _ = _observe_optional_canonical_record(
        live_guard_path,
        validate_transaction_guard,
    )
    receipt_path = _resolve_runtime_locator(
        runtime_root,
        f"receipts/{operation_id_value}.json",
    )
    try:
        receipt_path.read_bytes()
    except FileNotFoundError:
        receipt_observation = "verified_absent"
    except OSError:
        receipt_observation = "unknown"
    else:
        receipt_observation = "present"

    authority_initialization = "existing"
    current_workspace_observation: dict[str, Any] | None = None

    def refresh_workspace() -> dict[str, Any]:
        return validate_refreshed_workspace(durable_package)

    def ensure_strict_prepared_workspace() -> None:
        nonlocal prepared_binding, workspace_publication, strict_workspace_verified
        refreshed = refresh_workspace()
        prepared_binding = {
            key: refreshed[key]
            for key in ("components", "fingerprint", "snapshot_digest")
        }
        workspace_publication = publish_prepared_workspace_components(
            operation_root,
            durable_package,
            prepared_binding["components"],
            prepared_binding["fingerprint"],
            content_witnesses=refreshed["content_witnesses"],
        )
        strict_workspace_verified = True

    def ensure_frozen_workspace_artifact() -> None:
        nonlocal workspace_publication
        workspace_publication = verify_prepared_workspace_components(
            operation_root,
            durable_package,
            frozen_binding["components"],
            frozen_binding["fingerprint"],
        )

    def observe_consumed_workspace(*, require_complete: bool) -> None:
        nonlocal current_workspace_observation
        if observe_current_workspace is None:
            current_workspace_observation = {"status": "not_observed"}
            if require_complete:
                raise ContinuationLookupIncomplete(
                    "complete current workspace evidence is unavailable before metadata publication"
                )
            return
        observed = observe_current_workspace()
        if not isinstance(observed, Mapping):
            raise ContinuationCanonicalJsonError(
                "current workspace observation must be an object"
            )
        current = dict(observed)
        status = current.get("status")
        if status not in {"observed", "unknown"}:
            raise ContinuationCanonicalJsonError(
                "current workspace observation status is invalid"
            )
        if type(current.get("review_required")) is not bool:
            raise ContinuationCanonicalJsonError(
                "current workspace observation review_required must be a boolean"
            )
        if current.get("write_authority_granted") is not False:
            raise ContinuationCanonicalJsonError(
                "current workspace observation cannot grant write authority"
            )
        if status == "observed":
            head = current.get("head")
            if not isinstance(head, str) or _EXPECTED_HEAD_RE.fullmatch(head) is None:
                raise ContinuationCanonicalJsonError(
                    "current workspace observation head is invalid"
                )
            for field in (
                "raw_index_digest",
                "raw_flags_digest",
                "raw_status_digest",
                "current_workspace_fingerprint",
                "current_workspace_snapshot_digest",
            ):
                _require_digest(current.get(field), label=field)
            for field in ("status_candidate_count", "content_witness_count"):
                _require_non_negative_integer(current.get(field), label=field)
        elif require_complete:
            reason = current.get("error_code")
            detail = f": {reason}" if isinstance(reason, str) and reason else ""
            current_workspace_observation = current
            raise ContinuationLookupIncomplete(
                "complete current workspace evidence is unavailable before metadata publication"
                + detail
            )
        current_workspace_observation = current

    marker_publication = "replayed"
    candidate_staging_publication = "not_needed"
    candidate_lookup_pending = "not_needed"
    candidate_lookup_completion = "not_needed"
    formal_operation_created = False

    if marker_observation == "verified_absent":
        if (
            current_publication["state"] != "not_attempted"
            or proposal_observation != "verified_absent"
            or live_guard_observation != "verified_absent"
            or receipt_observation != "verified_absent"
        ):
            raise ContinuationImmutableConflict(marker_path)
        if durable_authority["state"] == "publishing":
            pending = _validate_lookup_pending(durable_authority["pending"])
            expected_pending = {
                "operation_id": operation_id_value,
                "namespace": "candidate",
                "action": "create",
                "record_locator": marker_locator,
                "expected_record_digest": None,
                "new_record_digest": marker_seed["marker_digest"],
                "staged_record_locator": candidate_marker_staging_locator(),
            }
            if pending != expected_pending:
                raise ContinuationLookupIncomplete(
                    "lookup authority carries another pending publication before candidate marker"
                )
            ensure_strict_prepared_workspace()
            verify_transaction_targets_all_before(
                runtime_root,
                operation_root,
                durable_package,
            )
            marker_publication, marker_locator, durable_marker = (
                publish_candidate_marker_from_lookup_pending(
                    runtime_root,
                    operation_root,
                    durable_authority,
                    marker_seed,
                )
            )
            formal_operation_created = marker_publication == "created"
            clean_authority = complete_lookup_authority_publication(
                durable_authority,
                updated_at=prepared_at,
            )
            candidate_lookup_completion = persist_lookup_authority_cas(
                runtime_root,
                durable_authority,
                clean_authority,
            )
            durable_authority = clean_authority
        elif durable_authority["state"] == "clean" and durable_authority["pending"] is None:
            ensure_strict_prepared_workspace()
            # The candidate marker is the formal-operation linearization point.
            # Revalidate the complete business write-set immediately before the
            # authority intent and final marker publication.
            verify_transaction_targets_all_before(
                runtime_root,
                operation_root,
                durable_package,
            )
            (
                candidate_staging_publication,
                staged_marker_locator,
                staged_marker,
            ) = stage_candidate_marker(operation_root, marker_seed)
            publishing_authority = build_candidate_lookup_pending(
                durable_authority,
                durable_package,
                staged_marker,
                staged_record_locator=staged_marker_locator,
                updated_at=prepared_at,
            )
            candidate_lookup_pending = persist_lookup_authority_cas(
                runtime_root,
                durable_authority,
                publishing_authority,
            )
            marker_publication, marker_locator, durable_marker = (
                publish_candidate_marker_from_lookup_pending(
                    runtime_root,
                    operation_root,
                    publishing_authority,
                    staged_marker,
                )
            )
            formal_operation_created = marker_publication == "created"
            clean_authority = complete_lookup_authority_publication(
                publishing_authority,
                updated_at=prepared_at,
            )
            candidate_lookup_completion = persist_lookup_authority_cas(
                runtime_root,
                publishing_authority,
                clean_authority,
            )
            durable_authority = clean_authority
        else:
            raise ContinuationLookupIncomplete(
                "lookup authority is not eligible for candidate publication"
            )
    else:
        ensure_frozen_workspace_artifact()
        if durable_authority["state"] == "publishing":
            pending = _validate_lookup_pending(durable_authority["pending"])
            if pending["namespace"] == "candidate":
                marker_publication, marker_locator, durable_marker = (
                    publish_candidate_marker_from_lookup_pending(
                        runtime_root,
                        operation_root,
                        durable_authority,
                        marker_seed,
                    )
                )
                clean_authority = complete_lookup_authority_publication(
                    durable_authority,
                    updated_at=prepared_at,
                )
                candidate_lookup_completion = persist_lookup_authority_cas(
                    runtime_root,
                    durable_authority,
                    clean_authority,
                )
                durable_authority = clean_authority
            elif pending["namespace"] != "guard":
                raise ContinuationLookupIncomplete(
                    "candidate marker exists while another namespace publication is pending"
                )
        elif durable_authority["state"] == "clean":
            if durable_authority["authority_revision"] < 1:
                raise ContinuationLookupIncomplete(
                    "candidate marker exists without lookup-authority publication history"
                )
        else:
            raise ContinuationLookupIncomplete(
                "candidate marker cannot proceed while lookup authority needs review"
            )
    assert durable_marker is not None
    validate_candidate_publication_lineage(
        durable_package,
        durable_marker,
        current_publication,
    )

    if proposal_observation == "verified_absent" and current_publication["state"] != "not_attempted":
        raise ContinuationImmutableConflict(proposal_path)
    proposal_publication, proposal_locator, durable_guard = publish_transaction_guard_proposal(
        operation_root,
        guard_seed,
    )

    snapshot = read_initial_guard_recovery_snapshot(
        runtime_root,
        operation_root,
        package_locator="package.json",
        candidate_marker_locator=marker_locator,
        live_guard_locator=TRANSACTION_GUARD_LOCATOR,
    )
    decision = classify_initial_guard_recovery_prefix(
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
    assert workspace_publication is not None
    steps = {
        "request": request_publication,
        "package": package_publication,
        "prepared_workspace": workspace_publication["publication"],
        "guard_publication_initialization": publication_initialization,
        "lookup_authority_initialization": authority_initialization,
        "candidate_staging": candidate_staging_publication,
        "candidate_lookup_pending": candidate_lookup_pending,
        "candidate_marker": marker_publication,
        "candidate_lookup_completion": candidate_lookup_completion,
        "guard_proposal": proposal_publication,
        "guard_publication_intent": "not_needed",
        "lookup_pending": "not_needed",
        "live_guard": "not_needed",
        "lookup_completion": "not_needed",
        "guard_publication_completion": "not_needed",
    }
    initial_decision = decision.kind

    def persist_pending(
        publication: Mapping[str, Any],
        authority: Mapping[str, Any],
        *,
        advance_intent: bool,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        ensure_strict_prepared_workspace()
        active_publication = dict(publication)
        if advance_intent:
            intent = advance_guard_publication_to_publish_intent(
                active_publication,
                updated_at=prepared_at,
            )
            steps["guard_publication_intent"] = persist_guard_publication_cas(
                operation_root,
                active_publication,
                intent,
            )
            active_publication = intent
        publishing_authority = build_initial_guard_lookup_pending(
            authority,
            snapshot.package,
            snapshot.marker,
            active_publication,
            durable_guard,
            live_guard_locator=TRANSACTION_GUARD_LOCATOR,
            updated_at=prepared_at,
        )
        steps["lookup_pending"] = persist_initial_guard_pending_after_fresh_gates(
            runtime_root,
            operation_root,
            snapshot.package,
            snapshot.marker,
            active_publication,
            durable_guard,
            authority,
            publishing_authority,
            live_guard_locator=TRANSACTION_GUARD_LOCATOR,
        )
        return active_publication, publishing_authority

    def resume_pending(
        publication: Mapping[str, Any],
        publishing_authority: Mapping[str, Any],
    ) -> None:
        if snapshot.live_guard_observation == "verified_absent":
            ensure_strict_prepared_workspace()
        else:
            observe_consumed_workspace(require_complete=True)
        live_result, lookup_result, clean_authority = resume_initial_guard_lookup_publication(
            runtime_root,
            operation_root,
            snapshot.package,
            snapshot.marker,
            publication,
            durable_guard,
            publishing_authority,
            live_guard_locator=TRANSACTION_GUARD_LOCATOR,
            completed_at=prepared_at,
        )
        steps["live_guard"] = live_result
        steps["lookup_completion"] = lookup_result
        completion_result, _ = complete_initial_guard_publication_after_fresh_proof(
            runtime_root,
            operation_root,
            snapshot.package,
            snapshot.marker,
            publication,
            durable_guard,
            clean_authority,
            live_guard_locator=TRANSACTION_GUARD_LOCATOR,
            updated_at=prepared_at,
        )
        steps["guard_publication_completion"] = completion_result

    if decision.kind == "outside_initial_recovery_lane":
        active_publication, publishing_authority = persist_pending(
            snapshot.publication,
            snapshot.authority,
            advance_intent=True,
        )
        resume_pending(active_publication, publishing_authority)
    elif decision.kind == "branch1_needs_fresh_gates":
        active_publication, publishing_authority = persist_pending(
            snapshot.publication,
            snapshot.authority,
            advance_intent=False,
        )
        resume_pending(active_publication, publishing_authority)
    elif decision.kind == "branch2_resume_pending":
        resume_pending(
            snapshot.publication,
            snapshot.authority,
        )
    elif decision.kind == "branch3_complete_metadata":
        observe_consumed_workspace(require_complete=True)
        completion_result, _ = complete_initial_guard_publication_after_fresh_proof(
            runtime_root,
            operation_root,
            snapshot.package,
            snapshot.marker,
            snapshot.publication,
            durable_guard,
            snapshot.authority,
            live_guard_locator=TRANSACTION_GUARD_LOCATOR,
            updated_at=prepared_at,
        )
        steps["guard_publication_completion"] = completion_result
    elif decision.kind == "published_replay":
        observe_consumed_workspace(require_complete=False)
    else:
        raise ContinuationLookupIncomplete(
            f"initial transaction prepare requires another recovery lane: "
            f"{decision.kind}: {decision.reason}"
        )

    final_snapshot = read_initial_guard_recovery_snapshot(
        runtime_root,
        operation_root,
        package_locator="package.json",
        candidate_marker_locator=marker_locator,
        live_guard_locator=TRANSACTION_GUARD_LOCATOR,
    )
    final_decision = classify_initial_guard_recovery_prefix(
        final_snapshot.package,
        final_snapshot.marker,
        final_snapshot.publication,
        final_snapshot.proposal,
        final_snapshot.authority,
        live_guard_locator=final_snapshot.live_guard_locator,
        live_guard_observation=final_snapshot.live_guard_observation,
        live_guard=final_snapshot.live_guard,
        receipt_observation=final_snapshot.receipt_observation,
    )
    if final_decision.kind != "published_replay" or final_snapshot.live_guard is None:
        raise ContinuationLookupIncomplete(
            "initial transaction prepare did not reach the durable prepared guard state"
        )
    if current_workspace_observation is None:
        if strict_workspace_verified:
            current_workspace_observation = {
                "status": "matches_prepared",
                "review_required": False,
                "prepared_snapshot_digest": prepared_binding["snapshot_digest"],
            }
        else:
            observe_consumed_workspace(require_complete=False)
    status = (
        "replayed"
        if initial_decision == "published_replay"
        else "prepared"
        if formal_operation_created
        else "recovered"
        if initial_decision.startswith("branch")
        or marker_observation == "present"
        or candidate_lookup_completion != "not_needed"
        else "prepared"
    )
    return {
        "status": status,
        "operation_id": operation_id_value,
        "formal_operation_created": formal_operation_created,
        "write_authority_granted": False,
        "ordinary_write_authority_frozen": True,
        "operation_root": str(operation_root),
        "candidate_marker_locator": marker_locator,
        "package_digest": final_snapshot.package["package_digest"],
        "prepared_workspace_snapshot_digest": prepared_binding["snapshot_digest"],
        "guard_digest": final_snapshot.live_guard["guard_digest"],
        "guard_state": final_snapshot.live_guard["state"],
        "guard_publication_state": final_snapshot.publication["state"],
        "lookup_authority_state": final_snapshot.authority["state"],
        "prepared_workspace_revalidation": (
            "exact_match"
            if strict_workspace_verified
            else "consumed_guard_observation_only"
            if current_workspace_observation.get("status") == "observed"
            else "consumed_guard_observation_unknown"
        ),
        "current_workspace_observation": current_workspace_observation,
        "steps": steps,
        "package": final_snapshot.package,
        "marker": final_snapshot.marker,
        "guard": final_snapshot.live_guard,
        "guard_publication": final_snapshot.publication,
        "lookup_authority": final_snapshot.authority,
    }


__all__ = [
    "CALLER_REQUEST_ENVELOPE_FIELDS",
    "CALLER_REQUEST_ENVELOPE_SCHEMA_VERSION",
    "CANDIDATE_MARKER_DOMAIN",
    "CANDIDATE_MARKER_FIELDS",
    "CANDIDATE_MARKER_RECORD_FIELDS",
    "CANDIDATE_MARKER_SCHEMA_VERSION",
    "CANONICAL_RESULT_DOMAIN",
    "CONFIG_V2_RECORD_DOMAIN",
    "CONFIG_V2_RECORD_FIELDS",
    "CONTROL_V2_RECORD_DOMAIN",
    "CONTROL_V2_RECORD_FIELDS",
    "ContinuationCanonicalJsonError",
    "ContinuationCasConflict",
    "ContinuationLookupIncomplete",
    "ContinuationIdempotencyConflict",
    "ContinuationImmutableConflict",
    "ContinuationRequestInvalid",
    "ContinuationTransactionError",
    "advance_guard_publication_to_publish_intent",
    "advance_guard_publication_to_published",
    "bind_caller_request_envelope",
    "build_caller_request_envelope",
    "initialize_guard_publication_record",
    "initialize_lookup_authority_record",
    "FINALIZE_OPERATION_DOMAIN",
    "FINALIZE_REQUEST_DOMAIN",
    "FINALIZE_SCOPE_DOMAIN",
    "FileSnapshot",
    "InitialGuardRecoverySnapshot",
    "InitialGuardRecoveryPrefixDecision",
    "GUARD_PUBLICATION_DIGEST_FIELDS",
    "GUARD_PUBLICATION_DOMAIN",
    "GUARD_PUBLICATION_RECORD_FIELDS",
    "GUARD_PUBLICATION_SCHEMA_VERSION",
    "LOOKUP_AUTHORITY_DIGEST_FIELDS",
    "LOOKUP_AUTHORITY_DOMAIN",
    "LOOKUP_AUTHORITY_RECORD_FIELDS",
    "LOOKUP_AUTHORITY_SCHEMA_VERSION",
    "LOOKUP_PENDING_FIELDS",
    "MIGRATION_RECORD_DOMAIN",
    "MIGRATION_RECORD_FIELDS",
    "WORKSPACE_CONTENT_DOMAIN",
    "WORKSPACE_COMPONENTS_SCHEMA_VERSION",
    "WORKSPACE_FINGERPRINT_SCHEMA_VERSION",
    "WORKSPACE_FINGERPRINT_DOMAIN",
    "PREPARED_WORKSPACE_SNAPSHOT_DOMAIN",
    "EFFECT_JOURNAL_SCHEMA_VERSION",
    "EFFECT_JOURNAL_DOMAIN",
    "EFFECT_SNAPSHOT_SCHEMA_VERSION",
    "EFFECT_SNAPSHOT_DOMAIN",
    "EFFECT_CONTRACT_SCHEMA_VERSION",
    "EFFECT_CONTRACT_DOMAIN",
    "REQUEST_PAYLOAD_FIELDS",
    "TERMINAL_RECEIPT_DOMAIN",
    "TERMINAL_RECEIPT_RECORD_FIELDS",
    "TERMINAL_RECEIPT_RESULT_FIELDS",
    "TERMINAL_RECEIPT_SCHEMA_VERSION",
    "TRANSACTION_GUARD_DOMAIN",
    "TRANSACTION_GUARD_LOCATOR",
    "TRANSACTION_GUARD_RECORD_FIELDS",
    "TRANSACTION_GUARD_SCHEMA_VERSION",
    "TRANSACTION_GUARD_STATES",
    "TRANSACTION_PACKAGE_DOMAIN",
    "TRANSACTION_PACKAGE_FIELDS",
    "TRANSACTION_PACKAGE_SCHEMA_VERSION",
    "build_candidate_marker",
    "build_initial_guard_lookup_pending",
    "build_initial_guard_publication",
    "build_initial_lookup_authority",
    "build_initial_transaction_guard",
    "candidate_marker_digest",
    "candidate_marker_locator",
    "caller_request_locator",
    "canonical_result_digest",
    "canonical_domain_digest",
    "canonical_excluding_digest",
    "canonical_json_bytes",
    "cleanup_intent_digest",
    "build_terminal_cleanup",
    "canonical_projection",
    "canonical_projection_digest",
    "classify_initial_guard_recovery_prefix",
    "complete_initial_guard_publication_after_fresh_proof",
    "config_v2_record_digest",
    "control_v2_record_digest",
    "finalize_scope_id",
    "guard_publication_digest",
    "guard_proposal_cancellation_digest",
    "guard_proposal_cancellation_locator",
    "guard_proposal_cancellation_source_authority_digest",
    "guard_history_locator",
    "initial_guard_publication_digest",
    "migration_record_digest",
    "lookup_authority_record_digest",
    "persist_guard_publication_cas",
    "persist_initial_guard_pending_after_fresh_gates",
    "persist_lookup_authority_cas",
    "publish_live_guard_from_lookup_pending",
    "operation_id",
    "observe_terminal_reservation_responsibility",
    "direct_lookup_operation",
    "direct_lookup_request",
    "prepare_initial_transaction_guard",
    "publish_candidate_marker",
    "publish_immutable_bytes",
    "publish_prepared_workspace_components",
    "publish_terminal_receipt",
    "publish_transaction_package",
    "publish_transaction_guard_proposal",
    "read_initial_guard_recovery_snapshot",
    "recover_terminal_own_guard",
    "request_payload_digest",
    "resume_initial_guard_lookup_publication",
    "restore_paths",
    "snapshot_paths",
    "terminal_receipt_digest",
    "terminal_receipt_locator",
    "transaction_guard_digest",
    "transaction_package_digest",
    "advance_lookup_authority_to_publishing_create",
    "complete_lookup_authority_publication",
    "validate_transaction_package",
    "validate_transaction_package_request_binding",
    "validate_terminal_receipt",
    "validate_terminal_cleanup",
    "validate_terminal_receipt_package_binding",
    "validate_terminal_receipt_request_binding",
    "validate_candidate_marker",
    "validate_candidate_publication_lineage",
    "validate_caller_request_envelope",
    "validate_guard_publication_progress_record",
    "validate_guard_proposal_cancellation",
    "validate_initial_guard_publication",
    "validate_lookup_authority",
    "validate_transaction_guard",
    "verify_transaction_targets_all_before",
    "verify_lookup_guard_cancellation_chain",
    "workspace_content_digest",
    "validate_workspace_components",
    "workspace_component_digests",
    "workspace_fingerprint_digest",
    "build_workspace_fingerprint",
    "validate_workspace_fingerprint",
    "prepared_workspace_snapshot_digest",
    "validate_prepared_workspace_binding",
    "build_effect_journal_projection",
    "validate_effect_journal_projection",
    "effect_journal_digest",
    "effect_contract_digest",
    "validate_effect_contract",
    "effect_snapshot_digest",
    "build_effect_snapshot",
    "validate_effect_snapshot",
]
