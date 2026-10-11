"""Dependency-light Protocol v2 guard and candidate-marker contracts.

This module owns the pure revision-0 -> publish-intent -> published state
contract, the immutable candidate-marker shape, the live transaction-guard
schema/digest validation contract, and the lookup-authority record and generic
state-transition contracts.  It intentionally performs no I/O and imports only
shared contract primitives, so the compatibility facade can re-export the same
objects without creating a facade/implementation cycle.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Mapping

from ai_context_framework.continuation_transaction_contracts import (
    ContinuationCanonicalJsonError,
    ContinuationCasConflict,
    ContinuationImmutableConflict,
    ContinuationLookupIncomplete,
    ContinuationRequestInvalid,
    _require_digest,
    _require_exact_fields,
    _require_identity,
    _require_non_negative_integer,
    _require_safe_identity,
    _require_safe_locator,
    _require_timestamp,
    _validate_guard_cancellation_pointer,
    canonical_json_bytes,
    canonical_excluding_digest,
    canonical_projection_digest,
    validate_transaction_package,
)
from ai_context_framework.continuation_transaction_storage import (
    _cas_replace_canonical_bytes,
    _decode_canonical_record,
    _read_canonical_record,
    _require_exact_artifact_bytes,
    _resolve_runtime_locator,
    publish_immutable_bytes,
)


CANDIDATE_MARKER_DOMAIN = "acf.finalize.candidate-marker.v1"
CANDIDATE_MARKER_FIELDS = (
    "schema_version",
    "task_instance_id",
    "operation_id",
    "transaction_epoch",
    "package_digest",
    "guard_publication_digest",
)
CANDIDATE_MARKER_SCHEMA_VERSION = "acf.continuation.candidate-marker.v1"
CANDIDATE_MARKER_RECORD_FIELDS = CANDIDATE_MARKER_FIELDS + (
    "marker_digest",
    "published_at",
)
GUARD_PUBLICATION_SCHEMA_VERSION = "acf.continuation.guard-publication.v1"
GUARD_PUBLICATION_DOMAIN = "acf.finalize.guard-publication.v1"
GUARD_PUBLICATION_DIGEST_FIELDS = (
    "schema_version",
    "task_instance_id",
    "operation_id",
    "transaction_epoch",
    "package_digest",
    "state",
    "revision",
    "published_guard_revision",
    "published_guard_digest",
    "initial_guard_cancellation",
)
GUARD_PUBLICATION_RECORD_FIELDS = GUARD_PUBLICATION_DIGEST_FIELDS + (
    "record_digest",
    "updated_at",
)
TRANSACTION_GUARD_DOMAIN = "acf.finalize.guard.v1"
TRANSACTION_GUARD_SCHEMA_VERSION = "acf.continuation.transaction-guard.v1"
TRANSACTION_GUARD_LOCATOR = "transaction-guard.json"
TRANSACTION_GUARD_RECORD_FIELDS = (
    "schema_version",
    "operation_id",
    "finalize_scope_id",
    "client_request_id",
    "lease_id",
    "generation",
    "transaction_epoch",
    "guard_revision",
    "guard_digest",
    "state",
    "active_plan_kind",
    "active_plan_digest",
    "resolution_id",
    "commit_started",
    "commit_started_at",
    "updated_at",
    "active_package_digest",
    "consumed_reauthorization_digest",
    "previous_guard_digest",
)
TRANSACTION_GUARD_STATES = frozenset(
    {
        "prepared",
        "committing",
        "needs_recovery",
        "needs_workspace_review",
        "resolution_candidate",
        "resolution_prepared",
        "resolution_committing",
        "needs_review",
    }
)


def _require_transaction_guard_locator(value: Any) -> str:
    locator = _require_safe_locator(value, label="transaction guard locator")
    if locator != TRANSACTION_GUARD_LOCATOR:
        raise ContinuationCanonicalJsonError(
            f"transaction guard locator must be {TRANSACTION_GUARD_LOCATOR}"
        )
    return locator
LOOKUP_AUTHORITY_SCHEMA_VERSION = "acf.continuation.lookup-authority.v1"
LOOKUP_AUTHORITY_DOMAIN = "acf.finalize.lookup-authority.v1"
LOOKUP_AUTHORITY_DIGEST_FIELDS = (
    "schema_version",
    "task_instance_id",
    "authority_epoch",
    "authority_revision",
    "record_revision",
    "state",
    "pending",
    "last_guard_cancellation",
)
LOOKUP_AUTHORITY_RECORD_FIELDS = LOOKUP_AUTHORITY_DIGEST_FIELDS + (
    "record_digest",
    "updated_at",
)
LOOKUP_PENDING_FIELDS = (
    "operation_id",
    "namespace",
    "action",
    "record_locator",
    "expected_record_digest",
    "new_record_digest",
    "staged_record_locator",
)
GUARD_PROPOSAL_CANCELLATION_SCHEMA_VERSION = (
    "acf.continuation.guard-proposal-cancellation.v1"
)
GUARD_PROPOSAL_CANCELLATION_DOMAIN = "acf.finalize.guard-proposal-cancellation.v1"
GUARD_PROPOSAL_CANCELLATION_DIGEST_FIELDS = (
    "schema_version",
    "task_instance_id",
    "operation_id",
    "authority_epoch",
    "source_authority_revision",
    "source_record_revision",
    "source_authority_digest",
    "pending",
    "expected_guard",
    "reason",
    "previous_cancellation",
    "published_at",
)
GUARD_PROPOSAL_CANCELLATION_RECORD_FIELDS = (
    *GUARD_PROPOSAL_CANCELLATION_DIGEST_FIELDS,
    "cancellation_digest",
)
GUARD_PROPOSAL_CANCELLATION_REASONS = frozenset(
    {"authority_expired", "authority_revoked", "credential_epoch_changed"}
)


def candidate_marker_digest(record: Mapping[str, Any]) -> str:
    return canonical_projection_digest(
        CANDIDATE_MARKER_DOMAIN,
        record,
        CANDIDATE_MARKER_FIELDS,
    )


def guard_publication_digest(record: Mapping[str, Any]) -> str:
    return canonical_projection_digest(
        GUARD_PUBLICATION_DOMAIN,
        record,
        GUARD_PUBLICATION_DIGEST_FIELDS,
    )


def transaction_guard_digest(record: Mapping[str, Any]) -> str:
    return canonical_excluding_digest(
        TRANSACTION_GUARD_DOMAIN,
        record,
        ("guard_digest", "updated_at"),
    )


def lookup_authority_record_digest(record: Mapping[str, Any]) -> str:
    return canonical_projection_digest(
        LOOKUP_AUTHORITY_DOMAIN,
        record,
        LOOKUP_AUTHORITY_DIGEST_FIELDS,
    )


def build_initial_guard_publication(
    *,
    task_instance_id: str,
    operation_id: str,
    transaction_epoch: str,
    package_digest: str,
    updated_at: str,
) -> dict[str, Any]:
    """Build the frozen revision-0 proof that no live guard was published yet."""

    _require_safe_identity(task_instance_id, label="task_instance_id")
    _require_safe_identity(operation_id, label="operation_id")
    _require_safe_identity(transaction_epoch, label="transaction_epoch")
    _require_digest(package_digest, label="package_digest")
    _require_timestamp(updated_at, label="guard publication updated_at")
    record: dict[str, Any] = {
        "schema_version": GUARD_PUBLICATION_SCHEMA_VERSION,
        "task_instance_id": task_instance_id,
        "operation_id": operation_id,
        "transaction_epoch": transaction_epoch,
        "package_digest": package_digest,
        "state": "not_attempted",
        "revision": 0,
        "published_guard_revision": None,
        "published_guard_digest": None,
        "initial_guard_cancellation": None,
    }
    record["record_digest"] = guard_publication_digest(record)
    record["updated_at"] = updated_at
    return record


def validate_guard_publication_progress_record(
    record: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate the normal non-cancelled guard-publication progression."""

    if not isinstance(record, Mapping):
        raise ContinuationCanonicalJsonError("guard publication must be an object")
    _require_exact_fields(record, GUARD_PUBLICATION_RECORD_FIELDS, label="guard publication")
    if record["schema_version"] != GUARD_PUBLICATION_SCHEMA_VERSION:
        raise ContinuationCanonicalJsonError("guard publication schema_version is invalid")
    _require_safe_identity(record["task_instance_id"], label="task_instance_id")
    _require_safe_identity(record["operation_id"], label="operation_id")
    _require_safe_identity(record["transaction_epoch"], label="transaction_epoch")
    _require_digest(record["package_digest"], label="package_digest")
    revision = _require_non_negative_integer(
        record["revision"], label="guard publication revision"
    )
    state = record["state"]
    if state == "not_attempted":
        if revision != 0:
            raise ContinuationCanonicalJsonError(
                "not_attempted guard publication must have revision 0"
            )
        if (
            record["published_guard_revision"] is not None
            or record["published_guard_digest"] is not None
        ):
            raise ContinuationCanonicalJsonError(
                "not_attempted guard publication cannot already bind a guard"
            )
    elif state == "publish_intent":
        if revision != 1:
            raise ContinuationCanonicalJsonError(
                "publish_intent guard publication must have revision 1"
            )
        if (
            record["published_guard_revision"] is not None
            or record["published_guard_digest"] is not None
        ):
            raise ContinuationCanonicalJsonError(
                "publish_intent guard publication cannot already bind a guard"
            )
    elif state == "published":
        if revision != 2:
            raise ContinuationCanonicalJsonError(
                "published guard publication must have revision 2"
            )
        if (
            type(record["published_guard_revision"]) is not int
            or record["published_guard_revision"] != 1
        ):
            raise ContinuationCanonicalJsonError(
                "published guard publication must bind guard revision 1"
            )
        _require_digest(
            record["published_guard_digest"], label="published_guard_digest"
        )
    elif state == "cancelled":
        raise ContinuationCanonicalJsonError(
            "cancelled guard publication requires the external cancellation contract"
        )
    else:
        raise ContinuationCanonicalJsonError("guard publication state is invalid")
    if record["initial_guard_cancellation"] is not None:
        raise ContinuationCanonicalJsonError(
            "non-cancelled guard publication cannot carry initial_guard_cancellation"
        )
    _require_digest(
        record["record_digest"], label="guard publication record_digest"
    )
    _require_timestamp(record["updated_at"], label="guard publication updated_at")
    if record["record_digest"] != guard_publication_digest(record):
        raise ContinuationCanonicalJsonError(
            "guard publication record_digest does not match content"
        )
    return dict(record)


def validate_initial_guard_publication(record: Mapping[str, Any]) -> dict[str, Any]:
    """Validate the exact revision-0 publication proof bound into a candidate marker."""

    if (
        isinstance(record, Mapping)
        and (
            record.get("state") != "not_attempted"
            or type(record.get("revision")) is not int
            or record.get("revision") != 0
        )
    ):
        raise ContinuationCanonicalJsonError(
            "candidate marker requires the initial not_attempted revision-0 publication proof"
        )
    return validate_guard_publication_progress_record(record)


def initialize_guard_publication_record(
    operation_root: Path,
    record: Mapping[str, Any],
    *,
    locator: str = "guard-publication.json",
) -> str:
    """Create-or-replay the durable revision-0 guard-publication record."""

    publication = validate_initial_guard_publication(record)
    path = _resolve_runtime_locator(Path(operation_root), locator)
    return publish_immutable_bytes(path, canonical_json_bytes(publication))


def advance_guard_publication_to_publish_intent(
    record: Mapping[str, Any],
    *,
    updated_at: str,
) -> dict[str, Any]:
    """Advance revision 0 to the durable first-guard publication intent."""

    current = validate_initial_guard_publication(record)
    _require_timestamp(updated_at, label="guard publication updated_at")
    advanced = {
        **current,
        "state": "publish_intent",
        "revision": 1,
        "published_guard_revision": None,
        "published_guard_digest": None,
        "initial_guard_cancellation": None,
        "updated_at": updated_at,
    }
    advanced["record_digest"] = guard_publication_digest(advanced)
    return validate_guard_publication_progress_record(advanced)


def advance_guard_publication_to_published(
    record: Mapping[str, Any],
    *,
    published_guard_digest: str,
    updated_at: str,
) -> dict[str, Any]:
    """Bind the first durable live guard after publish-intent is durable."""

    current = validate_guard_publication_progress_record(record)
    if current["state"] != "publish_intent" or current["revision"] != 1:
        raise ContinuationCanonicalJsonError(
            "guard publication can become published only from publish_intent revision 1"
        )
    _require_digest(published_guard_digest, label="published_guard_digest")
    _require_timestamp(updated_at, label="guard publication updated_at")
    advanced = {
        **current,
        "state": "published",
        "revision": 2,
        "published_guard_revision": 1,
        "published_guard_digest": published_guard_digest,
        "initial_guard_cancellation": None,
        "updated_at": updated_at,
    }
    advanced["record_digest"] = guard_publication_digest(advanced)
    return validate_guard_publication_progress_record(advanced)


def persist_guard_publication_cas(
    operation_root: Path,
    expected: Mapping[str, Any],
    replacement: Mapping[str, Any],
    *,
    locator: str = "guard-publication.json",
) -> str:
    """Durably CAS the normal guard-publication 0→1→2 progression."""

    before = validate_guard_publication_progress_record(expected)
    after = validate_guard_publication_progress_record(replacement)
    for field in ("task_instance_id", "operation_id", "transaction_epoch", "package_digest"):
        if before[field] != after[field]:
            raise ContinuationCanonicalJsonError(
                f"guard-publication CAS cannot change {field}"
            )
    transition = (
        before["state"],
        before["revision"],
        after["state"],
        after["revision"],
    )
    if transition not in {
        ("not_attempted", 0, "publish_intent", 1),
        ("publish_intent", 1, "published", 2),
    }:
        raise ContinuationCanonicalJsonError(
            "guard-publication CAS transition is not permitted"
        )
    path = _resolve_runtime_locator(Path(operation_root), locator)
    return _cas_replace_canonical_bytes(
        path,
        expected_bytes=canonical_json_bytes(before),
        replacement_bytes=canonical_json_bytes(after),
    )


def initial_guard_publication_digest(record: Mapping[str, Any]) -> str:
    """Reconstruct the frozen revision-0 digest from a later publication state."""

    current = validate_guard_publication_progress_record(record)
    return guard_publication_digest(
        {
            "schema_version": current["schema_version"],
            "task_instance_id": current["task_instance_id"],
            "operation_id": current["operation_id"],
            "transaction_epoch": current["transaction_epoch"],
            "package_digest": current["package_digest"],
            "state": "not_attempted",
            "revision": 0,
            "published_guard_revision": None,
            "published_guard_digest": None,
            "initial_guard_cancellation": None,
        }
    )


def candidate_marker_locator(operation_id: str) -> str:
    """Return the stable task-runtime locator for one formal candidate marker."""

    _require_safe_identity(operation_id, label="operation_id")
    return f"candidates/{operation_id}.json"


def candidate_marker_staging_locator() -> str:
    """Return the operation-local immutable staging locator for a candidate."""

    return "candidate-marker.json"


def validate_candidate_marker(record: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(record, Mapping):
        raise ContinuationCanonicalJsonError("candidate marker must be an object")
    _require_exact_fields(record, CANDIDATE_MARKER_RECORD_FIELDS, label="candidate marker")
    if record["schema_version"] != CANDIDATE_MARKER_SCHEMA_VERSION:
        raise ContinuationCanonicalJsonError("candidate marker schema_version is invalid")
    _require_safe_identity(record["task_instance_id"], label="task_instance_id")
    _require_safe_identity(record["operation_id"], label="operation_id")
    _require_safe_identity(record["transaction_epoch"], label="transaction_epoch")
    _require_digest(record["package_digest"], label="package_digest")
    _require_digest(record["guard_publication_digest"], label="guard_publication_digest")
    _require_digest(record["marker_digest"], label="marker_digest")
    _require_timestamp(record["published_at"], label="candidate marker published_at")
    if record["marker_digest"] != candidate_marker_digest(record):
        raise ContinuationCanonicalJsonError(
            "candidate marker marker_digest does not match content"
        )
    return dict(record)


def build_candidate_marker(
    package: Mapping[str, Any],
    initial_guard_publication: Mapping[str, Any],
    *,
    published_at: str,
) -> dict[str, Any]:
    """Build the immutable formal-operation marker from package and revision-0 lineage."""

    package = validate_transaction_package(package)
    publication = validate_initial_guard_publication(initial_guard_publication)
    for field in ("task_instance_id", "operation_id", "transaction_epoch", "package_digest"):
        if publication[field] != package[field]:
            raise ContinuationCanonicalJsonError(
                f"guard publication {field} does not match transaction package"
            )
    _require_timestamp(published_at, label="candidate marker published_at")
    marker: dict[str, Any] = {
        "schema_version": CANDIDATE_MARKER_SCHEMA_VERSION,
        "task_instance_id": package["task_instance_id"],
        "operation_id": package["operation_id"],
        "transaction_epoch": package["transaction_epoch"],
        "package_digest": package["package_digest"],
        "guard_publication_digest": publication["record_digest"],
    }
    marker["marker_digest"] = candidate_marker_digest(marker)
    marker["published_at"] = published_at
    return marker


def publish_candidate_marker(
    runtime_root: Path,
    record: Mapping[str, Any],
) -> tuple[str, str, dict[str, Any]]:
    """Create or replay the formal-operation publication marker.

    ``published_at`` is deliberately outside the marker digest.  A retry may
    therefore reconstruct the same semantic marker at a later time; the first
    durable canonical bytes remain authoritative and are returned unchanged.
    """

    marker = validate_candidate_marker(record)
    locator = candidate_marker_locator(marker["operation_id"])
    path = _resolve_runtime_locator(Path(runtime_root), locator)
    marker_bytes = canonical_json_bytes(marker)

    def replay_existing() -> dict[str, Any]:
        try:
            existing_record, existing_bytes = _read_canonical_record(path)
            existing = validate_candidate_marker(existing_record)
        except (ContinuationCasConflict, ContinuationCanonicalJsonError) as exc:
            raise ContinuationImmutableConflict(path) from exc
        expected_existing = dict(marker)
        expected_existing["published_at"] = existing["published_at"]
        expected_existing["marker_digest"] = candidate_marker_digest(expected_existing)
        if canonical_json_bytes(expected_existing) != existing_bytes:
            raise ContinuationImmutableConflict(path)
        return existing

    try:
        path.read_bytes()
    except FileNotFoundError:
        try:
            publication = publish_immutable_bytes(path, marker_bytes)
        except ContinuationImmutableConflict:
            return "replayed", locator, replay_existing()
        if publication == "created":
            return "created", locator, marker
        return "replayed", locator, replay_existing()
    except OSError as exc:
        raise ContinuationImmutableConflict(path) from exc
    return "replayed", locator, replay_existing()


def stage_candidate_marker(
    operation_root: Path,
    record: Mapping[str, Any],
) -> tuple[str, str, dict[str, Any]]:
    """Create or replay exact candidate bytes before lookup pending is durable."""

    marker = validate_candidate_marker(record)
    locator = candidate_marker_staging_locator()
    path = _resolve_runtime_locator(Path(operation_root), locator)
    marker_bytes = canonical_json_bytes(marker)
    publication = publish_immutable_bytes(path, marker_bytes)
    try:
        reopened_record, reopened_bytes = _read_canonical_record(path)
        reopened = validate_candidate_marker(reopened_record)
    except (ContinuationCasConflict, ContinuationCanonicalJsonError) as exc:
        raise ContinuationImmutableConflict(path) from exc
    if reopened_bytes != marker_bytes:
        raise ContinuationImmutableConflict(path)
    return publication, locator, reopened


def validate_transaction_guard(record: Mapping[str, Any]) -> dict[str, Any]:
    """Validate the frozen transaction-guard schema and digest invariants."""

    if not isinstance(record, Mapping):
        raise ContinuationCanonicalJsonError("transaction guard must be an object")
    _require_exact_fields(record, TRANSACTION_GUARD_RECORD_FIELDS, label="transaction guard")
    if record["schema_version"] != TRANSACTION_GUARD_SCHEMA_VERSION:
        raise ContinuationCanonicalJsonError("transaction guard schema_version is invalid")
    for field in (
        "operation_id",
        "finalize_scope_id",
        "client_request_id",
        "lease_id",
        "transaction_epoch",
    ):
        _require_safe_identity(record[field], label=field)
    _require_non_negative_integer(record["generation"], label="generation")
    revision = _require_non_negative_integer(record["guard_revision"], label="guard_revision")
    if revision < 1:
        raise ContinuationCanonicalJsonError("guard_revision must be at least 1")
    _require_digest(record["guard_digest"], label="guard_digest")
    state = record["state"]
    if not isinstance(state, str) or state not in TRANSACTION_GUARD_STATES:
        raise ContinuationCanonicalJsonError("transaction guard state is invalid")
    active_plan_kind = record["active_plan_kind"]
    if not isinstance(active_plan_kind, str) or active_plan_kind not in {
        "original",
        "resolution",
    }:
        raise ContinuationCanonicalJsonError(
            "transaction guard active_plan_kind is invalid"
        )
    _require_digest(record["active_plan_digest"], label="active_plan_digest")
    _require_digest(record["active_package_digest"], label="active_package_digest")
    resolution_id = record["resolution_id"]
    if active_plan_kind == "original":
        if resolution_id is not None:
            raise ContinuationCanonicalJsonError(
                "original transaction guard cannot carry resolution_id"
            )
        if record["consumed_reauthorization_digest"] is not None:
            raise ContinuationCanonicalJsonError(
                "original transaction guard cannot carry consumed_reauthorization_digest"
            )
    else:
        _require_identity(resolution_id, label="resolution_id")
        if record["consumed_reauthorization_digest"] is not None:
            _require_digest(
                record["consumed_reauthorization_digest"],
                label="consumed_reauthorization_digest",
            )
    commit_started = record["commit_started"]
    if type(commit_started) is not bool:
        raise ContinuationCanonicalJsonError("commit_started must be boolean")
    if commit_started:
        _require_timestamp(record["commit_started_at"], label="commit_started_at")
    elif record["commit_started_at"] is not None:
        raise ContinuationCanonicalJsonError(
            "commit_started_at must be null while commit_started is false"
        )
    if state in {"prepared", "committing", "resolution_candidate"}:
        if active_plan_kind != "original" or resolution_id is not None:
            raise ContinuationCanonicalJsonError(
                f"{state} guard must use original plan before resolution activation"
            )
    if state == "prepared" and commit_started:
        raise ContinuationCanonicalJsonError(
            "prepared guard must use original plan before commit starts"
        )
    if state in {"committing", "resolution_committing"} and not commit_started:
        raise ContinuationCanonicalJsonError(
            f"{state} guard requires commit_started true"
        )
    if state == "committing" and active_plan_kind != "original":
        raise ContinuationCanonicalJsonError(
            "committing guard must use original plan with commit started"
        )
    if state in {"resolution_prepared", "resolution_committing"}:
        if active_plan_kind != "resolution" or resolution_id is None:
            raise ContinuationCanonicalJsonError(
                "resolution guard state requires an active resolution plan"
            )
    previous_guard_digest = record["previous_guard_digest"]
    if revision == 1:
        if previous_guard_digest is not None:
            raise ContinuationCanonicalJsonError(
                "guard revision 1 cannot have previous_guard_digest"
            )
    else:
        _require_digest(previous_guard_digest, label="previous_guard_digest")
    _require_timestamp(record["updated_at"], label="transaction guard updated_at")
    if record["guard_digest"] != transaction_guard_digest(record):
        raise ContinuationCanonicalJsonError(
            "transaction guard guard_digest does not match content"
        )
    return dict(record)


def build_initial_transaction_guard(
    package: Mapping[str, Any],
    *,
    updated_at: str,
) -> dict[str, Any]:
    """Build the unique revision-1 prepared/original guard proposal for a package."""

    package = validate_transaction_package(package)
    _require_timestamp(updated_at, label="transaction guard updated_at")
    guard: dict[str, Any] = {
        "schema_version": TRANSACTION_GUARD_SCHEMA_VERSION,
        "operation_id": package["operation_id"],
        "finalize_scope_id": package["finalize_scope_id"],
        "client_request_id": package["client_request_id"],
        "lease_id": package["lease_id"],
        "generation": package["generation"],
        "transaction_epoch": package["transaction_epoch"],
        "guard_revision": 1,
        "guard_digest": "0" * 64,
        "state": "prepared",
        "active_plan_kind": "original",
        "active_plan_digest": package["original_plan_digest"],
        "resolution_id": None,
        "commit_started": False,
        "commit_started_at": None,
        "updated_at": updated_at,
        "active_package_digest": package["package_digest"],
        "consumed_reauthorization_digest": None,
        "previous_guard_digest": None,
    }
    guard["guard_digest"] = transaction_guard_digest(guard)
    return validate_transaction_guard(guard)


def guard_history_locator(record: Mapping[str, Any]) -> str:
    """Return the content-addressed immutable proposal locator for one guard revision."""

    guard = validate_transaction_guard(record)
    return f"guard-history/{guard['guard_revision']}/{guard['guard_digest']}.json"


def _validate_lookup_pending(pending: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(pending, Mapping):
        raise ContinuationCanonicalJsonError("lookup-authority pending must be an object")
    _require_exact_fields(
        pending,
        LOOKUP_PENDING_FIELDS,
        label="lookup-authority pending",
    )
    _require_safe_identity(
        pending["operation_id"],
        label="lookup pending operation_id",
    )
    namespace = pending["namespace"]
    if not isinstance(namespace, str) or namespace not in {
        "candidate",
        "guard",
        "receipt",
    }:
        raise ContinuationCanonicalJsonError("lookup pending namespace is invalid")
    action = pending["action"]
    if not isinstance(action, str) or action not in {"create", "update", "delete"}:
        raise ContinuationCanonicalJsonError("lookup pending action is invalid")
    _require_safe_locator(
        pending["record_locator"],
        label="lookup pending record_locator",
    )
    expected = pending["expected_record_digest"]
    new_digest = pending["new_record_digest"]
    staged = pending["staged_record_locator"]
    if action == "create":
        if expected is not None:
            raise ContinuationCanonicalJsonError(
                "lookup create pending requires null expected_record_digest"
            )
        _require_digest(new_digest, label="lookup pending new_record_digest")
        _require_safe_locator(staged, label="lookup pending staged_record_locator")
    elif action == "update":
        _require_digest(expected, label="lookup pending expected_record_digest")
        _require_digest(new_digest, label="lookup pending new_record_digest")
        _require_safe_locator(staged, label="lookup pending staged_record_locator")
    else:
        _require_digest(expected, label="lookup pending expected_record_digest")
        if new_digest is not None or staged is not None:
            raise ContinuationCanonicalJsonError(
                "lookup delete pending requires null new digest and staged locator"
            )
    return dict(pending)


def validate_lookup_authority(record: Mapping[str, Any]) -> dict[str, Any]:
    """Validate lookup-authority schema, monotonic counters and self digest."""

    if not isinstance(record, Mapping):
        raise ContinuationCanonicalJsonError("lookup authority must be an object")
    _require_exact_fields(
        record,
        LOOKUP_AUTHORITY_RECORD_FIELDS,
        label="lookup authority",
    )
    if record["schema_version"] != LOOKUP_AUTHORITY_SCHEMA_VERSION:
        raise ContinuationCanonicalJsonError(
            "lookup authority schema_version is invalid"
        )
    _require_safe_identity(record["task_instance_id"], label="task_instance_id")
    authority_epoch = _require_non_negative_integer(
        record["authority_epoch"],
        label="authority_epoch",
    )
    if authority_epoch < 1:
        raise ContinuationCanonicalJsonError("authority_epoch must be at least 1")
    _require_non_negative_integer(
        record["authority_revision"],
        label="authority_revision",
    )
    record_revision = _require_non_negative_integer(
        record["record_revision"],
        label="record_revision",
    )
    if record_revision < 1:
        raise ContinuationCanonicalJsonError("record_revision must be at least 1")
    state = record["state"]
    if not isinstance(state, str) or state not in {
        "clean",
        "publishing",
        "needs_review",
    }:
        raise ContinuationCanonicalJsonError("lookup authority state is invalid")
    pending = record["pending"]
    if state == "clean":
        if pending is not None:
            raise ContinuationCanonicalJsonError(
                "clean lookup authority cannot carry pending"
            )
    elif state == "publishing":
        _validate_lookup_pending(pending)
    elif pending is not None:
        _validate_lookup_pending(pending)
    cancellation = record["last_guard_cancellation"]
    if cancellation is not None:
        if not isinstance(cancellation, Mapping):
            raise ContinuationCanonicalJsonError(
                "last_guard_cancellation must be an object or null"
            )
        _require_exact_fields(
            cancellation,
            ("record_locator", "record_digest"),
            label="last_guard_cancellation",
        )
        _require_safe_locator(
            cancellation["record_locator"],
            label="last_guard_cancellation record_locator",
        )
        _require_digest(
            cancellation["record_digest"],
            label="last_guard_cancellation record_digest",
        )
    _require_digest(
        record["record_digest"],
        label="lookup authority record_digest",
    )
    _require_timestamp(record["updated_at"], label="lookup authority updated_at")
    if record["record_digest"] != lookup_authority_record_digest(record):
        raise ContinuationCanonicalJsonError(
            "lookup authority record_digest does not match content"
        )
    return dict(record)


def build_initial_lookup_authority(
    *,
    task_instance_id: str,
    updated_at: str,
) -> dict[str, Any]:
    """Build the clean epoch-1/revision-0 namespace publication authority."""

    _require_safe_identity(task_instance_id, label="task_instance_id")
    _require_timestamp(updated_at, label="lookup authority updated_at")
    record: dict[str, Any] = {
        "schema_version": LOOKUP_AUTHORITY_SCHEMA_VERSION,
        "task_instance_id": task_instance_id,
        "authority_epoch": 1,
        "authority_revision": 0,
        "record_revision": 1,
        "state": "clean",
        "pending": None,
        "last_guard_cancellation": None,
        "record_digest": "0" * 64,
        "updated_at": updated_at,
    }
    record["record_digest"] = lookup_authority_record_digest(record)
    return validate_lookup_authority(record)


def initialize_lookup_authority_record(
    runtime_root: Path,
    record: Mapping[str, Any],
    *,
    locator: str = "lookup-authority.json",
) -> str:
    """Create-or-replay the initial clean lookup-authority record.

    The caller remains responsible for the frozen Protocol v2 prerequisite
    that the v2 namespace has been independently proven empty before first
    initialization.
    """

    authority = validate_lookup_authority(record)
    if (
        authority["authority_epoch"] != 1
        or authority["authority_revision"] != 0
        or authority["record_revision"] != 1
        or authority["state"] != "clean"
        or authority["pending"] is not None
        or authority["last_guard_cancellation"] is not None
    ):
        raise ContinuationCanonicalJsonError(
            "lookup-authority initialization requires clean epoch-1 revision-0/record-1"
        )
    path = _resolve_runtime_locator(Path(runtime_root), locator)
    return publish_immutable_bytes(path, canonical_json_bytes(authority))


def advance_lookup_authority_to_publishing_create(
    record: Mapping[str, Any],
    *,
    operation_id: str,
    namespace: str,
    record_locator: str,
    new_record_digest: str,
    staged_record_locator: str,
    updated_at: str,
) -> dict[str, Any]:
    """CAS-shape transition from clean to one create publication intent."""

    current = validate_lookup_authority(record)
    if current["state"] != "clean":
        raise ContinuationCanonicalJsonError(
            "lookup authority can begin publication only from clean"
        )
    pending = _validate_lookup_pending(
        {
            "operation_id": operation_id,
            "namespace": namespace,
            "action": "create",
            "record_locator": record_locator,
            "expected_record_digest": None,
            "new_record_digest": new_record_digest,
            "staged_record_locator": staged_record_locator,
        }
    )
    _require_timestamp(updated_at, label="lookup authority updated_at")
    advanced = {
        **current,
        "authority_revision": current["authority_revision"] + 1,
        "record_revision": current["record_revision"] + 1,
        "state": "publishing",
        "pending": pending,
        "updated_at": updated_at,
    }
    advanced["record_digest"] = lookup_authority_record_digest(advanced)
    return validate_lookup_authority(advanced)


def build_candidate_lookup_pending(
    authority: Mapping[str, Any],
    package: Mapping[str, Any],
    marker: Mapping[str, Any],
    *,
    staged_record_locator: str,
    updated_at: str,
) -> dict[str, Any]:
    """Bind one candidate/create publication into durable lookup authority."""

    package = validate_transaction_package(package)
    marker = validate_candidate_marker(marker)
    for field in ("task_instance_id", "operation_id", "transaction_epoch", "package_digest"):
        if marker[field] != package[field]:
            raise ContinuationCanonicalJsonError(
                f"candidate marker {field} does not match transaction package"
            )
    if staged_record_locator != candidate_marker_staging_locator():
        raise ContinuationCanonicalJsonError(
            "candidate staged_record_locator is not the canonical operation-local locator"
        )
    authority = validate_lookup_authority(authority)
    if authority["task_instance_id"] != package["task_instance_id"]:
        raise ContinuationCanonicalJsonError(
            "lookup authority task_instance_id does not match transaction package"
        )
    return advance_lookup_authority_to_publishing_create(
        authority,
        operation_id=package["operation_id"],
        namespace="candidate",
        record_locator=candidate_marker_locator(package["operation_id"]),
        new_record_digest=marker["marker_digest"],
        staged_record_locator=staged_record_locator,
        updated_at=updated_at,
    )


def publish_live_guard_from_lookup_pending(
    runtime_root: Path,
    operation_root: Path,
    authority: Mapping[str, Any],
    guard: Mapping[str, Any],
) -> str:
    """Consume an exact durable guard/create pending into the live guard file.

    Only the authoritative artifact publication is performed here.  The
    caller must persist the publishing lookup-authority before this call and
    persist the deterministic clean successor afterwards while holding the
    same task state lock.
    """

    authority = validate_lookup_authority(authority)
    if authority["state"] != "publishing" or authority["pending"] is None:
        raise ContinuationCanonicalJsonError(
            "live guard publication requires publishing lookup authority"
        )
    pending = _validate_lookup_pending(authority["pending"])
    if pending["namespace"] != "guard" or pending["action"] != "create":
        raise ContinuationCanonicalJsonError(
            "live guard publication requires guard/create pending"
        )
    _require_transaction_guard_locator(pending["record_locator"])
    if pending["expected_record_digest"] is not None:
        raise ContinuationCanonicalJsonError(
            "initial live guard create requires null expected digest"
        )
    guard = validate_transaction_guard(guard)
    if pending["operation_id"] != guard["operation_id"]:
        raise ContinuationCanonicalJsonError(
            "lookup pending operation_id does not match guard"
        )
    if pending["new_record_digest"] != guard["guard_digest"]:
        raise ContinuationCanonicalJsonError(
            "lookup pending new_record_digest does not match guard"
        )
    expected_staged = guard_history_locator(guard)
    if pending["staged_record_locator"] != expected_staged:
        raise ContinuationCanonicalJsonError(
            "lookup pending staged_record_locator does not match guard proposal"
        )
    guard_bytes = canonical_json_bytes(guard)
    staged_path = _resolve_runtime_locator(Path(operation_root), expected_staged)
    try:
        staged_bytes = staged_path.read_bytes()
    except OSError as exc:
        raise ContinuationCasConflict(staged_path) from exc
    if staged_bytes != guard_bytes:
        raise ContinuationCasConflict(staged_path)
    live_path = _resolve_runtime_locator(Path(runtime_root), pending["record_locator"])
    return publish_immutable_bytes(live_path, guard_bytes)


def _publish_transaction_guard_proposal(
    runtime_root: Path,
    record: Mapping[str, Any],
    *,
    resolve_runtime_locator: Callable[[Path, str], Path],
    publish_bytes: Callable[[Path, bytes], str],
) -> tuple[str, str, dict[str, Any]]:
    """Create or replay one immutable content-addressed guard proposal.

    The compatibility facade injects its current path-resolution and immutable
    publication callables so existing fault-injection seams remain dynamic.
    """

    guard = validate_transaction_guard(record)
    locator = guard_history_locator(guard)
    path = resolve_runtime_locator(Path(runtime_root), locator)
    guard_bytes = canonical_json_bytes(guard)

    def replay_existing() -> dict[str, Any]:
        try:
            existing_record, existing_bytes = _read_canonical_record(path)
            existing = validate_transaction_guard(existing_record)
        except (ContinuationCasConflict, ContinuationCanonicalJsonError) as exc:
            raise ContinuationImmutableConflict(path) from exc
        if guard_history_locator(existing) != locator:
            raise ContinuationImmutableConflict(path)
        expected_existing = dict(guard)
        expected_existing["updated_at"] = existing["updated_at"]
        expected_existing["guard_digest"] = transaction_guard_digest(expected_existing)
        if canonical_json_bytes(expected_existing) != existing_bytes:
            raise ContinuationImmutableConflict(path)
        return existing

    try:
        path.read_bytes()
    except FileNotFoundError:
        try:
            publication = publish_bytes(path, guard_bytes)
        except ContinuationImmutableConflict:
            return "replayed", locator, replay_existing()
        if publication == "created":
            return "created", locator, guard
        return "replayed", locator, replay_existing()
    except OSError as exc:
        raise ContinuationImmutableConflict(path) from exc
    return "replayed", locator, replay_existing()


def complete_lookup_authority_publication(
    record: Mapping[str, Any],
    *,
    updated_at: str,
) -> dict[str, Any]:
    """Complete one durable publication intent without advancing authority twice."""

    current = validate_lookup_authority(record)
    if current["state"] != "publishing" or current["pending"] is None:
        raise ContinuationCanonicalJsonError(
            "lookup authority completion requires a publishing pending record"
        )
    _require_timestamp(updated_at, label="lookup authority updated_at")
    completed = {
        **current,
        "record_revision": current["record_revision"] + 1,
        "state": "clean",
        "pending": None,
        "updated_at": updated_at,
    }
    completed["record_digest"] = lookup_authority_record_digest(completed)
    return validate_lookup_authority(completed)


def guard_proposal_cancellation_digest(record: Mapping[str, Any]) -> str:
    """Return the frozen digest for one immutable guard-cancellation audit."""

    return canonical_projection_digest(
        GUARD_PROPOSAL_CANCELLATION_DOMAIN,
        record,
        GUARD_PROPOSAL_CANCELLATION_DIGEST_FIELDS,
    )


def guard_proposal_cancellation_source_authority_digest(
    record: Mapping[str, Any],
) -> str:
    """Reconstruct the exact publishing lookup-authority digest bound by an audit."""

    source_projection = {
        "schema_version": LOOKUP_AUTHORITY_SCHEMA_VERSION,
        "task_instance_id": record["task_instance_id"],
        "authority_epoch": record["authority_epoch"],
        "authority_revision": record["source_authority_revision"],
        "record_revision": record["source_record_revision"],
        "state": "publishing",
        "pending": record["pending"],
        "last_guard_cancellation": record["previous_cancellation"],
    }
    return lookup_authority_record_digest(source_projection)


def guard_proposal_cancellation_locator(record: Mapping[str, Any]) -> str:
    """Return the frozen runtime-relative locator for one cancellation audit."""

    return (
        f"transactions/{record['operation_id']}/guard-cancellations/"
        f"{record['source_authority_digest']}.json"
    )


def validate_guard_proposal_cancellation(record: Mapping[str, Any]) -> dict[str, Any]:
    """Validate one immutable Protocol §6.1.1 cancellation audit and source binding."""

    if not isinstance(record, Mapping):
        raise ContinuationCanonicalJsonError("guard cancellation audit must be an object")
    _require_exact_fields(
        record,
        GUARD_PROPOSAL_CANCELLATION_RECORD_FIELDS,
        label="guard cancellation audit",
    )
    if record["schema_version"] != GUARD_PROPOSAL_CANCELLATION_SCHEMA_VERSION:
        raise ContinuationCanonicalJsonError("guard cancellation schema_version is invalid")
    _require_safe_identity(record["task_instance_id"], label="task_instance_id")
    _require_safe_identity(record["operation_id"], label="operation_id")
    authority_epoch = _require_non_negative_integer(
        record["authority_epoch"], label="authority_epoch"
    )
    source_authority_revision = _require_non_negative_integer(
        record["source_authority_revision"], label="source_authority_revision"
    )
    source_record_revision = _require_non_negative_integer(
        record["source_record_revision"], label="source_record_revision"
    )
    if authority_epoch < 1:
        raise ContinuationCanonicalJsonError("guard cancellation authority_epoch must be at least 1")
    if source_authority_revision < 1:
        raise ContinuationCanonicalJsonError(
            "guard cancellation source_authority_revision must be at least 1"
        )
    if source_record_revision < 2:
        raise ContinuationCanonicalJsonError(
            "guard cancellation source_record_revision must be at least 2"
        )
    _require_digest(record["source_authority_digest"], label="source_authority_digest")
    pending = _validate_lookup_pending(record["pending"])
    if pending["namespace"] != "guard" or pending["action"] != "update":
        raise ContinuationCanonicalJsonError(
            "guard cancellation requires guard/update lookup pending"
        )
    if pending["record_locator"] != TRANSACTION_GUARD_LOCATOR:
        raise ContinuationCanonicalJsonError(
            "guard cancellation pending record_locator must be transaction-guard.json"
        )
    expected_guard = validate_transaction_guard(record["expected_guard"])
    if not (
        pending["operation_id"]
        == record["operation_id"]
        == expected_guard["operation_id"]
    ):
        raise ContinuationCanonicalJsonError(
            "guard cancellation operation identity is inconsistent"
        )
    if pending["expected_record_digest"] != expected_guard["guard_digest"]:
        raise ContinuationCanonicalJsonError(
            "guard cancellation expected digest does not match predecessor guard"
        )
    expected_staged_locator = (
        f"transactions/{record['operation_id']}/guard-history/"
        f"{expected_guard['guard_revision'] + 1}/{pending['new_record_digest']}.json"
    )
    if pending["staged_record_locator"] != expected_staged_locator:
        raise ContinuationCanonicalJsonError(
            "guard cancellation staged proposal locator is inconsistent"
        )
    if record["reason"] not in GUARD_PROPOSAL_CANCELLATION_REASONS:
        raise ContinuationCanonicalJsonError("guard cancellation reason is invalid")
    previous_cancellation = _validate_guard_cancellation_pointer(
        record["previous_cancellation"], label="previous_cancellation"
    )
    _require_timestamp(record["published_at"], label="guard cancellation published_at")
    _require_digest(record["cancellation_digest"], label="cancellation_digest")

    validated = dict(record)
    validated["pending"] = pending
    validated["expected_guard"] = expected_guard
    validated["previous_cancellation"] = previous_cancellation
    if guard_proposal_cancellation_digest(validated) != validated["cancellation_digest"]:
        raise ContinuationCanonicalJsonError(
            "guard cancellation digest does not match content"
        )
    if (
        guard_proposal_cancellation_source_authority_digest(validated)
        != validated["source_authority_digest"]
    ):
        raise ContinuationCanonicalJsonError(
            "guard cancellation source authority digest does not match reconstructed publishing record"
        )
    return validated


def _verify_lookup_guard_cancellation_chain(
    runtime_root: Path,
    authority: Mapping[str, Any],
    *,
    resolve_runtime_locator: Callable[[Path, str], Path],
    chain_max_depth: int,
    record_max_bytes: int,
    chain_max_bytes: int,
) -> tuple[dict[str, Any], ...]:
    """Verify the consumed guard-cancellation chain from the live authority head.

    The compatibility facade injects its current path resolver and bounded
    traversal limits so existing fault-injection seams remain dynamic.
    """

    current = validate_lookup_authority(authority)
    pointer = _validate_guard_cancellation_pointer(
        current["last_guard_cancellation"],
        label="last_guard_cancellation",
    )
    if pointer is None:
        return ()

    runtime_root = Path(runtime_root)
    records: list[dict[str, Any]] = []
    seen_locators: set[str] = set()
    seen_digests: set[str] = set()
    seen_source_digests: set[str] = set()
    total_bytes = 0
    previous_epoch: int | None = None
    previous_authority_revision: int | None = None
    previous_record_revision: int | None = None

    while pointer is not None:
        if len(records) >= chain_max_depth:
            raise ContinuationLookupIncomplete(
                "guard cancellation chain exceeds the bounded traversal depth"
            )
        locator = pointer["record_locator"]
        pointer_digest = pointer["record_digest"]
        if locator in seen_locators or pointer_digest in seen_digests:
            raise ContinuationCanonicalJsonError(
                "guard cancellation chain contains a repeated pointer"
            )
        seen_locators.add(locator)
        seen_digests.add(pointer_digest)

        try:
            path = resolve_runtime_locator(runtime_root, locator)
        except ContinuationRequestInvalid as exc:
            raise ContinuationCanonicalJsonError(
                "guard cancellation pointer locator cannot be resolved safely"
            ) from exc

        try:
            size = path.stat().st_size
        except FileNotFoundError as exc:
            raise ContinuationLookupIncomplete(
                "guard cancellation audit is missing",
                path=path,
            ) from exc
        except OSError as exc:
            raise ContinuationLookupIncomplete(
                "guard cancellation audit cannot be inspected",
                path=path,
            ) from exc
        if size > record_max_bytes:
            raise ContinuationLookupIncomplete(
                "guard cancellation audit exceeds the bounded record budget",
                path=path,
            )
        try:
            content = path.read_bytes()
        except OSError as exc:
            raise ContinuationLookupIncomplete(
                "guard cancellation audit cannot be read",
                path=path,
            ) from exc
        if len(content) > record_max_bytes:
            raise ContinuationLookupIncomplete(
                "guard cancellation audit exceeds the bounded record budget",
                path=path,
            )
        total_bytes += len(content)
        if total_bytes > chain_max_bytes:
            raise ContinuationLookupIncomplete(
                "guard cancellation chain exceeds the bounded aggregate budget",
                path=path,
            )

        record, _ = _decode_canonical_record(path, content)
        validated = validate_guard_proposal_cancellation(record)
        if pointer_digest != validated["cancellation_digest"]:
            raise ContinuationCanonicalJsonError(
                "guard cancellation pointer digest does not match the audit"
            )
        if locator != guard_proposal_cancellation_locator(validated):
            raise ContinuationCanonicalJsonError(
                "guard cancellation pointer locator does not match the audit source"
            )
        if validated["task_instance_id"] != current["task_instance_id"]:
            raise ContinuationCanonicalJsonError(
                "guard cancellation task instance does not match lookup authority"
            )

        source_digest = validated["source_authority_digest"]
        if source_digest in seen_source_digests:
            raise ContinuationCanonicalJsonError(
                "guard cancellation chain repeats a source authority"
            )
        seen_source_digests.add(source_digest)

        epoch = validated["authority_epoch"]
        authority_revision = validated["source_authority_revision"]
        record_revision = validated["source_record_revision"]
        if epoch > current["authority_epoch"]:
            raise ContinuationCanonicalJsonError(
                "guard cancellation chain contains a future authority epoch"
            )
        if authority_revision > current["authority_revision"]:
            raise ContinuationCanonicalJsonError(
                "guard cancellation chain contains a future authority revision"
            )
        if record_revision >= current["record_revision"]:
            raise ContinuationCanonicalJsonError(
                "guard cancellation chain contains a non-historical record revision"
            )
        if not records:
            epoch_delta = current["authority_epoch"] - epoch
            authority_delta = current["authority_revision"] - authority_revision
            if current["state"] == "clean":
                expected_record_delta = 1 + epoch_delta + (2 * authority_delta)
            elif current["state"] == "publishing":
                if authority_delta < 1:
                    raise ContinuationCanonicalJsonError(
                        "publishing lookup authority is not reachable after the cancellation head"
                    )
                expected_record_delta = epoch_delta + (2 * authority_delta)
            else:
                expected_record_delta = None
            if (
                expected_record_delta is not None
                and current["record_revision"] - record_revision != expected_record_delta
            ):
                raise ContinuationCanonicalJsonError(
                    "lookup authority revisions are not reachable from the cancellation head"
                )
        if previous_epoch is not None and epoch > previous_epoch:
            raise ContinuationCanonicalJsonError(
                "guard cancellation authority epochs advance while walking history"
            )
        if (
            previous_authority_revision is not None
            and authority_revision >= previous_authority_revision
        ):
            raise ContinuationCanonicalJsonError(
                "guard cancellation authority revisions do not move backward"
            )
        if previous_record_revision is not None and record_revision >= previous_record_revision:
            raise ContinuationCanonicalJsonError(
                "guard cancellation record revisions do not move backward"
            )
        if (
            previous_epoch is not None
            and previous_authority_revision is not None
            and previous_record_revision is not None
        ):
            epoch_delta = previous_epoch - epoch
            authority_delta = previous_authority_revision - authority_revision
            if authority_delta < 1 or (
                previous_record_revision - record_revision
                != epoch_delta + (2 * authority_delta)
            ):
                raise ContinuationCanonicalJsonError(
                    "guard cancellation source revisions are not reachable across authority history"
                )

        records.append(validated)
        previous_epoch = epoch
        previous_authority_revision = authority_revision
        previous_record_revision = record_revision
        pointer = validated["previous_cancellation"]

    return tuple(records)


def _publish_candidate_marker_from_lookup_pending(
    runtime_root: Path,
    operation_root: Path,
    authority: Mapping[str, Any],
    marker: Mapping[str, Any],
    *,
    resolve_runtime_locator: Callable[[Path, str], Path],
    verify_cancellation_chain: Callable[
        [Path, Mapping[str, Any]], tuple[dict[str, Any], ...]
    ],
) -> tuple[str, str, dict[str, Any]]:
    """Consume exact candidate/create pending into the formal marker path.

    The compatibility facade injects its current resolver and cancellation
    verifier so existing path-safety and historical-proof seams remain dynamic.
    """

    authority = validate_lookup_authority(authority)
    if authority["state"] != "publishing" or authority["pending"] is None:
        raise ContinuationCanonicalJsonError(
            "candidate publication requires publishing lookup authority"
        )
    pending = _validate_lookup_pending(authority["pending"])
    marker = validate_candidate_marker(marker)
    expected_pending = {
        "operation_id": marker["operation_id"],
        "namespace": "candidate",
        "action": "create",
        "record_locator": candidate_marker_locator(marker["operation_id"]),
        "expected_record_digest": None,
        "new_record_digest": marker["marker_digest"],
        "staged_record_locator": candidate_marker_staging_locator(),
    }
    if pending != expected_pending:
        raise ContinuationCanonicalJsonError(
            "lookup authority pending does not match the candidate marker"
        )
    # Candidate publication is the formal-operation linearization point.  A
    # non-null cancellation head is therefore authority input, not optional
    # historical decoration: prove the complete bounded chain before either a
    # create or response-loss replay can make the marker authoritative.
    verify_cancellation_chain(runtime_root, authority)
    staged_path = resolve_runtime_locator(
        Path(operation_root),
        pending["staged_record_locator"],
    )
    expected_bytes = canonical_json_bytes(marker)
    _require_exact_artifact_bytes(staged_path, expected_bytes)
    return publish_candidate_marker(runtime_root, marker)


def _persist_lookup_authority_cas(
    runtime_root: Path,
    expected: Mapping[str, Any],
    replacement: Mapping[str, Any],
    *,
    locator: str = "lookup-authority.json",
    resolve_runtime_locator: Callable[[Path, str], Path],
    verify_cancellation_chain: Callable[
        [Path, Mapping[str, Any]], tuple[dict[str, Any], ...]
    ],
) -> str:
    """Durably CAS one normal lookup-authority publish/complete transition.

    The compatibility facade injects its current resolver and cancellation
    verifier so existing path-safety and historical-proof seams remain dynamic.
    """

    before = validate_lookup_authority(expected)
    after = validate_lookup_authority(replacement)
    if before["task_instance_id"] != after["task_instance_id"]:
        raise ContinuationCanonicalJsonError(
            "lookup-authority CAS cannot change task_instance_id"
        )
    if before["authority_epoch"] != after["authority_epoch"]:
        raise ContinuationCanonicalJsonError(
            "lookup-authority CAS cannot change authority_epoch"
        )
    if before["last_guard_cancellation"] != after["last_guard_cancellation"]:
        raise ContinuationCanonicalJsonError(
            "normal lookup-authority publication cannot change cancellation head"
        )
    if before["state"] == "clean" and after["state"] == "publishing":
        if (
            after["authority_revision"] != before["authority_revision"] + 1
            or after["record_revision"] != before["record_revision"] + 1
            or after["pending"] is None
        ):
            raise ContinuationCanonicalJsonError(
                "lookup-authority publish CAS counters are invalid"
            )
        verify_cancellation_chain(runtime_root, before)
    elif before["state"] == "publishing" and after["state"] == "clean":
        if (
            after["authority_revision"] != before["authority_revision"]
            or after["record_revision"] != before["record_revision"] + 1
            or after["pending"] is not None
        ):
            raise ContinuationCanonicalJsonError(
                "lookup-authority completion CAS counters are invalid"
            )
        verify_cancellation_chain(runtime_root, before)
    else:
        raise ContinuationCanonicalJsonError(
            "lookup-authority CAS transition is not permitted"
        )
    path = resolve_runtime_locator(Path(runtime_root), locator)
    return _cas_replace_canonical_bytes(
        path,
        expected_bytes=canonical_json_bytes(before),
        replacement_bytes=canonical_json_bytes(after),
    )


__all__ = [
    "CANDIDATE_MARKER_DOMAIN",
    "CANDIDATE_MARKER_FIELDS",
    "CANDIDATE_MARKER_RECORD_FIELDS",
    "CANDIDATE_MARKER_SCHEMA_VERSION",
    "GUARD_PUBLICATION_DIGEST_FIELDS",
    "GUARD_PUBLICATION_DOMAIN",
    "GUARD_PUBLICATION_RECORD_FIELDS",
    "GUARD_PUBLICATION_SCHEMA_VERSION",
    "GUARD_PROPOSAL_CANCELLATION_DIGEST_FIELDS",
    "GUARD_PROPOSAL_CANCELLATION_DOMAIN",
    "GUARD_PROPOSAL_CANCELLATION_REASONS",
    "GUARD_PROPOSAL_CANCELLATION_RECORD_FIELDS",
    "GUARD_PROPOSAL_CANCELLATION_SCHEMA_VERSION",
    "LOOKUP_AUTHORITY_DIGEST_FIELDS",
    "LOOKUP_AUTHORITY_DOMAIN",
    "LOOKUP_AUTHORITY_RECORD_FIELDS",
    "LOOKUP_AUTHORITY_SCHEMA_VERSION",
    "LOOKUP_PENDING_FIELDS",
    "TRANSACTION_GUARD_DOMAIN",
    "TRANSACTION_GUARD_LOCATOR",
    "TRANSACTION_GUARD_RECORD_FIELDS",
    "TRANSACTION_GUARD_SCHEMA_VERSION",
    "TRANSACTION_GUARD_STATES",
    "_persist_lookup_authority_cas",
    "_publish_candidate_marker_from_lookup_pending",
    "_publish_transaction_guard_proposal",
    "_require_transaction_guard_locator",
    "_validate_guard_cancellation_pointer",
    "_verify_lookup_guard_cancellation_chain",
    "advance_guard_publication_to_publish_intent",
    "advance_guard_publication_to_published",
    "advance_lookup_authority_to_publishing_create",
    "build_candidate_marker",
    "build_candidate_lookup_pending",
    "build_initial_transaction_guard",
    "build_initial_guard_publication",
    "build_initial_lookup_authority",
    "candidate_marker_digest",
    "candidate_marker_locator",
    "candidate_marker_staging_locator",
    "complete_lookup_authority_publication",
    "guard_history_locator",
    "guard_publication_digest",
    "guard_proposal_cancellation_digest",
    "guard_proposal_cancellation_locator",
    "guard_proposal_cancellation_source_authority_digest",
    "initialize_guard_publication_record",
    "initialize_lookup_authority_record",
    "initial_guard_publication_digest",
    "lookup_authority_record_digest",
    "persist_guard_publication_cas",
    "publish_candidate_marker",
    "publish_live_guard_from_lookup_pending",
    "stage_candidate_marker",
    "transaction_guard_digest",
    "validate_guard_publication_progress_record",
    "validate_guard_proposal_cancellation",
    "validate_candidate_marker",
    "validate_initial_guard_publication",
    "validate_lookup_authority",
    "validate_transaction_guard",
]
