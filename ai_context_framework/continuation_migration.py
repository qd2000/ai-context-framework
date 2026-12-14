"""Pure Protocol v2 migration staging contracts.

This dependency-light foundation preserves the exact raw control-v1 record,
reproduces the frozen mapping-v1 default rules, and closes source, snapshot,
mapping, staged config-v2, and activating control-v2 structural digests without
creating migration or task identities and without performing I/O, locking,
publication, legacy-writer discovery, activation, or any business write.

The result is structural evidence only.  It deliberately grants no identity
derivation, durability, legacy-writer, activation, or write authority.
"""

from __future__ import annotations

import re
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any, Mapping

from ai_context_framework.continuation_transaction_contracts import (
    ContinuationCanonicalJsonError,
    _require_digest,
    _require_exact_fields,
    _require_safe_identity,
    _require_timestamp,
    canonical_domain_digest,
    canonical_json_bytes,
    canonical_projection,
    canonical_projection_digest,
)


MIGRATION_SOURCE_CONTROL_SCHEMA_VERSION = "acf.continuation.control.v1"
MIGRATION_SOURCE_SNAPSHOT_SCHEMA_VERSION = (
    "acf.continuation.migration-source-control.v1"
)
MIGRATION_MAPPING_SCHEMA_VERSION = "acf.continuation.migration-mapping.v1"
MIGRATION_TARGET_CONFIG_SCHEMA_VERSION = "acf.continuation.config.v2"
MIGRATION_CONTROL_SCHEMA_VERSION = "acf.continuation.control.v2"
MIGRATION_STAGED_RECEIPT_SCHEMA_VERSION = (
    "acf.continuation.migration-staged-receipt.v1"
)

MIGRATION_SOURCE_CONTROL_DOMAIN = "acf.finalize.migration-source-control.v1"
MIGRATION_SOURCE_SNAPSHOT_DOMAIN = "acf.finalize.migration-source-snapshot.v1"
MIGRATION_CONFIG_CONTENT_DOMAIN = "acf.finalize.migration-config-content.v1"
MIGRATION_MAPPING_DOMAIN = "acf.finalize.migration-mapping.v1"
MIGRATION_CONFIG_RECORD_DOMAIN = "acf.finalize.config-v2.v1"
MIGRATION_STAGED_CONTROL_DOMAIN = "acf.finalize.migration-staged-control.v1"
MIGRATION_CONTROL_RECORD_DOMAIN = "acf.finalize.control-v2.v1"
MIGRATION_STAGED_RECEIPT_DOMAIN = "acf.finalize.migration-staged-receipt.v1"

MIGRATION_SOURCE_SNAPSHOT_LOCATOR = "migration/source-control.json"
MIGRATION_TARGET_CONFIG_LOCATOR = "config-v2.json"
MIGRATION_MAPPING_VERSION = 1

MIGRATION_CONFIG_FIELDS = (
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
MIGRATION_SOURCE_CONTROL_REQUIRED_FIELDS = (
    "schema_version",
    "task_id",
    "title",
    "objective",
    "workspace_root",
    "expected_branch",
    "bootstrap_head",
    "workstream_id",
    "interval_minutes",
    "lease_ttl_minutes",
    "renew_interval_minutes",
    "history_policy",
    "created_at",
    "updated_at",
)
MIGRATION_SOURCE_CONTROL_OPTIONAL_FIELDS = (
    "work_selection_mode",
    "timing_profile",
    "heartbeat_interval_minutes",
    "stale_after_minutes",
    "generation",
)
MIGRATION_SOURCE_SNAPSHOT_FIELDS = (
    "schema_version",
    "migration_id",
    "task_instance_id",
    "source_control_schema_version",
    "source_snapshot_locator",
    "source_control_digest",
    "source_control",
    "source_snapshot_digest",
)
MIGRATION_SOURCE_SNAPSHOT_DIGEST_FIELDS = (
    "schema_version",
    "migration_id",
    "task_instance_id",
    "source_control_schema_version",
    "source_snapshot_locator",
    "source_control_digest",
    "source_control",
)
MIGRATION_MAPPING_FIELDS = (
    "schema_version",
    "mapping_version",
    "source_schema_version",
    "target_schema_version",
    "field_mappings",
    "runtime_field_mappings",
    "default_rules",
    "bound_fields",
    "target_constants",
    "excluded_source_fields",
)
MIGRATION_MAPPING_BOUND_FIELDS = (
    "migration_id",
    "task_instance_id",
    "source_snapshot_digest",
    "source_snapshot_locator",
    "source_control_digest",
    "source_config_projection_digest",
    "mapping_version",
    "mapping_digest",
)
MIGRATION_CONFIG_RECORD_FIELDS = (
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
    *MIGRATION_CONFIG_FIELDS,
)
MIGRATION_CONFIG_RECORD_EXACT_FIELDS = (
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
    "record_digest",
    *MIGRATION_CONFIG_FIELDS,
)
MIGRATION_STAGED_CONTROL_FIELDS = (
    "schema_version",
    "protocol_version",
    "task_instance_id",
    "migration_id",
    "preserved_generation",
    "source_snapshot_digest",
    "source_snapshot_locator",
    "target_config_digest",
    "target_config_locator",
)
MIGRATION_CONTROL_RECORD_FIELDS = (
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
MIGRATION_CONTROL_RECORD_EXACT_FIELDS = (
    *MIGRATION_CONTROL_RECORD_FIELDS,
    "record_digest",
    "updated_at",
)
MIGRATION_STAGED_RECEIPT_FIELDS = (
    "schema_version",
    "migration_id",
    "task_instance_id",
    "source_control_digest",
    "source_control_schema_version",
    "source_config_projection_digest",
    "mapping_version",
    "mapping_digest",
    "source_snapshot_digest",
    "source_snapshot_locator",
    "target_config_digest",
    "target_config_locator",
    "target_protocol_version",
    "staged_control_digest",
    "legacy_writer_matrix_digest",
    "legacy_binary_manifest_digest",
)
MIGRATION_STAGED_RECEIPT_EXACT_FIELDS = (
    *MIGRATION_STAGED_RECEIPT_FIELDS,
    "staged_receipt_digest",
    "published_at",
)
MIGRATION_TIMING_PROFILES = frozenset(
    {"standard", "long-running", "custom", "legacy"}
)
MIGRATION_WORK_SELECTION_MODES = frozenset(
    {"mission_wide", "authority_cursor_locked"}
)
MIGRATION_STANDARD_TIMING = {
    "interval_minutes": 60,
    "lease_ttl_minutes": 120,
    "renew_interval_minutes": 30,
    "heartbeat_interval_minutes": 10,
    "stale_after_minutes": 30,
}
MIGRATION_LONG_RUNNING_TIMING = {
    "interval_minutes": 60,
    "lease_ttl_minutes": 180,
    "renew_interval_minutes": 45,
    "heartbeat_interval_minutes": 10,
    "stale_after_minutes": 25,
}

_BOOTSTRAP_HEAD_RE = re.compile(r"^[0-9a-f]{40,64}$")
_PROFILE_STRIP_CHARACTERS = "".join(
    chr(codepoint)
    for codepoint in (
        *range(0x0009, 0x000E),
        *range(0x001C, 0x0021),
        0x0085,
        0x00A0,
        0x1680,
        *range(0x2000, 0x200B),
        0x2028,
        0x2029,
        0x202F,
        0x205F,
        0x3000,
    )
)


@dataclass(frozen=True, slots=True)
class MigrationSourceSnapshotMapping:
    """Canonical raw-source/mapping closure with all runtime authority closed."""

    migration_id: str
    task_instance_id: str
    source_control: dict[str, Any]
    source_control_projection_bytes: bytes
    source_control_digest: str
    source_snapshot_record: dict[str, Any]
    source_snapshot_projection_bytes: bytes
    source_snapshot_record_bytes: bytes
    source_snapshot_digest: str
    mapping_descriptor: dict[str, Any]
    mapping_descriptor_bytes: bytes
    mapping_digest: str
    effective_config_projection: dict[str, Any]
    effective_config_projection_bytes: bytes
    source_config_projection_digest: str
    target_config_projection: dict[str, Any]
    target_config_projection_bytes: bytes
    target_config_digest: str
    preserved_generation: int
    identity_derivation_proven: bool = field(default=False, init=False)
    durable_publication_proven: bool = field(default=False, init=False)
    legacy_writer_gate_proven: bool = field(default=False, init=False)
    migration_activation_authority_granted: bool = field(
        default=False,
        init=False,
    )
    business_write_count: int = field(default=0, init=False)
    write_authority_granted: bool = field(default=False, init=False)


@dataclass(frozen=True, slots=True)
class MigrationStagedConfig:
    """Canonical staged config-v2 record with all runtime authority closed."""

    migration_id: str
    task_instance_id: str
    source_snapshot_digest: str
    source_snapshot_locator: str
    source_control_digest: str
    source_config_projection_digest: str
    mapping_version: int
    mapping_digest: str
    target_config_digest: str
    preserved_generation: int
    config_record: dict[str, Any]
    config_record_projection_bytes: bytes
    config_record_bytes: bytes
    config_record_digest: str
    identity_derivation_proven: bool = field(default=False, init=False)
    durable_publication_proven: bool = field(default=False, init=False)
    legacy_writer_gate_proven: bool = field(default=False, init=False)
    migration_activation_authority_granted: bool = field(
        default=False,
        init=False,
    )
    business_write_count: int = field(default=0, init=False)
    write_authority_granted: bool = field(default=False, init=False)


@dataclass(frozen=True, slots=True)
class MigrationActivatingControl:
    """Canonical activating control-v2 record with all runtime authority closed."""

    migration_id: str
    task_instance_id: str
    preserved_generation: int
    source_snapshot_digest: str
    source_snapshot_locator: str
    target_config_digest: str
    target_config_locator: str
    staged_control_digest: str
    staged_control_projection_bytes: bytes
    control_record: dict[str, Any]
    control_record_projection_bytes: bytes
    control_record_bytes: bytes
    control_record_digest: str
    identity_derivation_proven: bool = field(default=False, init=False)
    durable_publication_proven: bool = field(default=False, init=False)
    legacy_writer_gate_proven: bool = field(default=False, init=False)
    migration_activation_authority_granted: bool = field(
        default=False,
        init=False,
    )
    business_write_count: int = field(default=0, init=False)
    write_authority_granted: bool = field(default=False, init=False)


@dataclass(frozen=True, slots=True)
class MigrationStagedReceiptCandidate:
    """Canonical staged receipt structure without legacy or prepare authority."""

    migration_id: str
    task_instance_id: str
    source_control_digest: str
    source_config_projection_digest: str
    mapping_version: int
    mapping_digest: str
    source_snapshot_digest: str
    source_snapshot_locator: str
    target_config_digest: str
    target_config_locator: str
    target_protocol_version: int
    staged_control_digest: str
    legacy_writer_matrix_digest: str
    legacy_binary_manifest_digest: str
    staged_receipt_record: dict[str, Any]
    staged_receipt_projection_bytes: bytes
    staged_receipt_record_bytes: bytes
    staged_receipt_digest: str
    legacy_writer_matrix_verified: bool = field(default=False, init=False)
    legacy_binary_manifest_verified: bool = field(default=False, init=False)
    legacy_evidence_completeness_proven: bool = field(default=False, init=False)
    durable_publication_proven: bool = field(default=False, init=False)
    migration_prepare_authority_granted: bool = field(default=False, init=False)
    business_write_count: int = field(default=0, init=False)
    write_authority_granted: bool = field(default=False, init=False)


def _require_text(
    value: Any,
    *,
    label: str,
    maximum: int,
) -> str:
    if not isinstance(value, str) or not value or len(value) > maximum:
        raise ContinuationCanonicalJsonError(
            f"{label} must be a non-empty string up to {maximum} characters"
        )
    return value


def _require_positive_integer(
    value: Any,
    *,
    label: str,
    maximum: int | None = None,
) -> int:
    if type(value) is not int or value < 1:
        raise ContinuationCanonicalJsonError(f"{label} must be a positive integer")
    if maximum is not None and value > maximum:
        raise ContinuationCanonicalJsonError(
            f"{label} must be no greater than {maximum}"
        )
    return value


def _require_non_negative_integer(value: Any, *, label: str) -> int:
    if type(value) is not int or value < 0:
        raise ContinuationCanonicalJsonError(
            f"{label} must be a non-negative integer"
        )
    return value


def _require_bootstrap_head(value: Any, *, label: str) -> str:
    if not isinstance(value, str) or _BOOTSTRAP_HEAD_RE.fullmatch(value) is None:
        raise ContinuationCanonicalJsonError(
            f"{label} must be a lowercase 40-64 hex Git object id"
        )
    return value


def _require_source_control_fields(record: Mapping[str, Any]) -> None:
    required = set(MIGRATION_SOURCE_CONTROL_REQUIRED_FIELDS)
    allowed = required | set(MIGRATION_SOURCE_CONTROL_OPTIONAL_FIELDS)
    missing = [
        field
        for field in MIGRATION_SOURCE_CONTROL_REQUIRED_FIELDS
        if field not in record
    ]
    unexpected = [str(field) for field in record if field not in allowed]
    if not missing and not unexpected:
        return
    details: list[str] = []
    if missing:
        details.append("missing: " + ", ".join(missing))
    if unexpected:
        details.append("unexpected: " + ", ".join(sorted(unexpected)))
    raise ContinuationCanonicalJsonError(
        "migration source control fields are invalid (" + "; ".join(details) + ")"
    )


def _normalized_timing_profile(value: Any) -> str:
    if isinstance(value, str):
        return value.strip(_PROFILE_STRIP_CHARACTERS)
    if value is None or value is False:
        return ""
    if type(value) is int and value == 0:
        return ""
    if isinstance(value, list) and not value:
        return ""
    if isinstance(value, Mapping) and not value:
        return ""
    raise ContinuationCanonicalJsonError(
        "migration source timing_profile must reproduce the frozen v1 loader shape"
    )


def validate_migration_source_control(
    record: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate one exact raw control-v1 record without filling optional fields."""

    if not isinstance(record, Mapping):
        raise ContinuationCanonicalJsonError(
            "migration source control must be an object"
        )
    _require_source_control_fields(record)
    if record["schema_version"] != MIGRATION_SOURCE_CONTROL_SCHEMA_VERSION:
        raise ContinuationCanonicalJsonError(
            "migration source control schema_version is invalid"
        )
    _require_safe_identity(record["task_id"], label="migration source task_id")
    _require_text(record["title"], label="migration source title", maximum=4096)
    _require_text(
        record["objective"],
        label="migration source objective",
        maximum=4096,
    )
    _require_text(
        record["workspace_root"],
        label="migration source workspace_root",
        maximum=4096,
    )
    _require_text(
        record["expected_branch"],
        label="migration source expected_branch",
        maximum=1024,
    )
    _require_bootstrap_head(
        record["bootstrap_head"],
        label="migration source bootstrap_head",
    )
    workstream_id = record["workstream_id"]
    if workstream_id is not None:
        _require_safe_identity(
            workstream_id,
            label="migration source workstream_id",
        )
    if "work_selection_mode" in record:
        mode = record["work_selection_mode"]
        if not isinstance(mode, str) or mode not in MIGRATION_WORK_SELECTION_MODES:
            raise ContinuationCanonicalJsonError(
                "migration source work_selection_mode is invalid"
            )
    if "timing_profile" in record:
        normalized_profile = _normalized_timing_profile(record["timing_profile"])
        if normalized_profile and normalized_profile not in MIGRATION_TIMING_PROFILES:
            raise ContinuationCanonicalJsonError(
                "migration source timing_profile is unknown"
            )
    _require_positive_integer(
        record["interval_minutes"],
        label="migration source interval_minutes",
    )
    _require_positive_integer(
        record["lease_ttl_minutes"],
        label="migration source lease_ttl_minutes",
        maximum=1440,
    )
    _require_positive_integer(
        record["renew_interval_minutes"],
        label="migration source renew_interval_minutes",
    )
    if "heartbeat_interval_minutes" in record:
        _require_positive_integer(
            record["heartbeat_interval_minutes"],
            label="migration source heartbeat_interval_minutes",
        )
    if "stale_after_minutes" in record:
        _require_positive_integer(
            record["stale_after_minutes"],
            label="migration source stale_after_minutes",
        )
    if record["history_policy"] != "local_first":
        raise ContinuationCanonicalJsonError(
            "migration source history_policy must be local_first"
        )
    _require_timestamp(
        record["created_at"],
        label="migration source created_at",
    )
    _require_timestamp(
        record["updated_at"],
        label="migration source updated_at",
    )
    if "generation" in record:
        _require_non_negative_integer(
            record["generation"],
            label="migration source generation",
        )

    normalized = deepcopy(dict(record))
    canonical_json_bytes(normalized)
    return normalized


def migration_mapping_descriptor() -> dict[str, Any]:
    """Return a detached copy of the frozen mapping-v1 descriptor."""

    return {
        "schema_version": MIGRATION_MAPPING_SCHEMA_VERSION,
        "mapping_version": MIGRATION_MAPPING_VERSION,
        "source_schema_version": MIGRATION_SOURCE_CONTROL_SCHEMA_VERSION,
        "target_schema_version": MIGRATION_TARGET_CONFIG_SCHEMA_VERSION,
        "field_mappings": [
            {"source": field, "target": field}
            for field in MIGRATION_CONFIG_FIELDS
        ],
        "runtime_field_mappings": [
            {
                "source": "generation",
                "target": "preserved_generation",
                "default_if_absent": 0,
            }
        ],
        "default_rules": {
            "work_selection_mode_if_absent": "mission_wide",
            "heartbeat_interval_minutes_if_absent": (
                "min(10,max(1,renew_interval_minutes//2))"
            ),
            "stale_after_minutes_if_absent": "renew_interval_minutes",
            "timing_profile_nonblank": {
                "normalization": "strip_surrounding_whitespace",
                "accepted": [
                    "standard",
                    "long-running",
                    "custom",
                    "legacy",
                ],
                "unknown": "reject",
            },
            "timing_profile_if_absent_null_or_blank": {
                "standard": dict(MIGRATION_STANDARD_TIMING),
                "long-running": dict(MIGRATION_LONG_RUNNING_TIMING),
                "fallback": "legacy",
            },
        },
        "bound_fields": list(MIGRATION_MAPPING_BOUND_FIELDS),
        "target_constants": {
            "config_locator": MIGRATION_TARGET_CONFIG_LOCATOR,
            "config_state": "staged",
            "revision": 1,
        },
        "excluded_source_fields": ["schema_version"],
    }


def validate_migration_mapping_descriptor(
    record: Mapping[str, Any],
) -> dict[str, Any]:
    """Reject any drift from the versioned mapping-v1 descriptor."""

    if not isinstance(record, Mapping):
        raise ContinuationCanonicalJsonError(
            "migration mapping descriptor must be an object"
        )
    _require_exact_fields(
        record,
        MIGRATION_MAPPING_FIELDS,
        label="migration mapping descriptor",
    )
    expected = migration_mapping_descriptor()
    if dict(record) != expected:
        raise ContinuationCanonicalJsonError(
            "migration mapping descriptor does not match mapping version 1"
        )
    return expected


def validate_migration_config_projection(
    record: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate the normalized 17-field config content projection."""

    if not isinstance(record, Mapping):
        raise ContinuationCanonicalJsonError(
            "migration config projection must be an object"
        )
    _require_exact_fields(
        record,
        MIGRATION_CONFIG_FIELDS,
        label="migration config projection",
    )
    _require_safe_identity(record["task_id"], label="migration config task_id")
    _require_text(record["title"], label="migration config title", maximum=4096)
    _require_text(
        record["objective"],
        label="migration config objective",
        maximum=4096,
    )
    _require_text(
        record["workspace_root"],
        label="migration config workspace_root",
        maximum=4096,
    )
    _require_text(
        record["expected_branch"],
        label="migration config expected_branch",
        maximum=1024,
    )
    _require_bootstrap_head(
        record["bootstrap_head"],
        label="migration config bootstrap_head",
    )
    workstream_id = record["workstream_id"]
    if workstream_id is not None:
        _require_safe_identity(
            workstream_id,
            label="migration config workstream_id",
        )
    mode = record["work_selection_mode"]
    if not isinstance(mode, str) or mode not in MIGRATION_WORK_SELECTION_MODES:
        raise ContinuationCanonicalJsonError(
            "migration config work_selection_mode is invalid"
        )
    profile = record["timing_profile"]
    if not isinstance(profile, str) or profile not in MIGRATION_TIMING_PROFILES:
        raise ContinuationCanonicalJsonError(
            "migration config timing_profile is invalid"
        )
    _require_positive_integer(
        record["interval_minutes"],
        label="migration config interval_minutes",
    )
    _require_positive_integer(
        record["lease_ttl_minutes"],
        label="migration config lease_ttl_minutes",
        maximum=1440,
    )
    _require_positive_integer(
        record["renew_interval_minutes"],
        label="migration config renew_interval_minutes",
    )
    _require_positive_integer(
        record["heartbeat_interval_minutes"],
        label="migration config heartbeat_interval_minutes",
    )
    _require_positive_integer(
        record["stale_after_minutes"],
        label="migration config stale_after_minutes",
    )
    if record["history_policy"] != "local_first":
        raise ContinuationCanonicalJsonError(
            "migration config history_policy must be local_first"
        )
    _require_timestamp(record["created_at"], label="migration config created_at")
    _require_timestamp(record["updated_at"], label="migration config updated_at")
    normalized = deepcopy(dict(record))
    canonical_json_bytes(normalized)
    return normalized


def effective_migration_config_projection(
    source_control: Mapping[str, Any],
) -> dict[str, Any]:
    """Reproduce the frozen v1 loader defaults without mutating raw source."""

    source = validate_migration_source_control(source_control)
    result = {
        field: deepcopy(source[field])
        for field in MIGRATION_CONFIG_FIELDS
        if field in source
    }
    result.setdefault("work_selection_mode", "mission_wide")
    result.setdefault(
        "heartbeat_interval_minutes",
        min(10, max(1, int(source["renew_interval_minutes"]) // 2)),
    )
    result.setdefault("stale_after_minutes", source["renew_interval_minutes"])

    normalized_profile = _normalized_timing_profile(source.get("timing_profile"))
    if normalized_profile:
        if normalized_profile not in MIGRATION_TIMING_PROFILES:
            raise ContinuationCanonicalJsonError(
                "migration source timing_profile is unknown"
            )
        timing_profile = normalized_profile
    else:
        timing = {
            field: result[field]
            for field in (
                "interval_minutes",
                "lease_ttl_minutes",
                "renew_interval_minutes",
                "heartbeat_interval_minutes",
                "stale_after_minutes",
            )
        }
        if timing == MIGRATION_STANDARD_TIMING:
            timing_profile = "standard"
        elif timing == MIGRATION_LONG_RUNNING_TIMING:
            timing_profile = "long-running"
        else:
            timing_profile = "legacy"
    result["timing_profile"] = timing_profile
    return validate_migration_config_projection(result)


def migration_source_control_digest(source_control: Mapping[str, Any]) -> str:
    checked = validate_migration_source_control(source_control)
    return canonical_domain_digest(
        MIGRATION_SOURCE_CONTROL_DOMAIN,
        {"source_control": checked},
    )


def migration_source_snapshot_digest(record: Mapping[str, Any]) -> str:
    return canonical_projection_digest(
        MIGRATION_SOURCE_SNAPSHOT_DOMAIN,
        record,
        MIGRATION_SOURCE_SNAPSHOT_DIGEST_FIELDS,
    )


def migration_source_config_projection_digest(
    config_projection: Mapping[str, Any],
) -> str:
    checked = validate_migration_config_projection(config_projection)
    return canonical_domain_digest(MIGRATION_CONFIG_CONTENT_DOMAIN, checked)


def migration_mapping_digest(mapping: Mapping[str, Any]) -> str:
    checked = validate_migration_mapping_descriptor(mapping)
    return canonical_domain_digest(MIGRATION_MAPPING_DOMAIN, checked)


def migration_target_config_digest(
    config_projection: Mapping[str, Any],
) -> str:
    checked = validate_migration_config_projection(config_projection)
    return canonical_domain_digest(MIGRATION_CONFIG_CONTENT_DOMAIN, checked)


def migration_config_record_digest(record: Mapping[str, Any]) -> str:
    """Hash the frozen mutable config-v2 projection without its self digest."""

    return canonical_projection_digest(
        MIGRATION_CONFIG_RECORD_DOMAIN,
        record,
        MIGRATION_CONFIG_RECORD_FIELDS,
    )


def migration_staged_control_digest(record: Mapping[str, Any]) -> str:
    """Hash the immutable staged-control identity projection."""

    return canonical_projection_digest(
        MIGRATION_STAGED_CONTROL_DOMAIN,
        record,
        MIGRATION_STAGED_CONTROL_FIELDS,
    )


def migration_control_record_digest(record: Mapping[str, Any]) -> str:
    """Hash the frozen mutable control-v2 projection without metadata fields."""

    return canonical_projection_digest(
        MIGRATION_CONTROL_RECORD_DOMAIN,
        record,
        MIGRATION_CONTROL_RECORD_FIELDS,
    )


def migration_staged_receipt_digest(record: Mapping[str, Any]) -> str:
    """Hash the immutable staged-receipt semantic projection."""

    return canonical_projection_digest(
        MIGRATION_STAGED_RECEIPT_DOMAIN,
        record,
        MIGRATION_STAGED_RECEIPT_FIELDS,
    )


def validate_migration_source_snapshot(
    record: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate the immutable typed raw source snapshot and both digests."""

    if not isinstance(record, Mapping):
        raise ContinuationCanonicalJsonError(
            "migration source snapshot must be an object"
        )
    _require_exact_fields(
        record,
        MIGRATION_SOURCE_SNAPSHOT_FIELDS,
        label="migration source snapshot",
    )
    if record["schema_version"] != MIGRATION_SOURCE_SNAPSHOT_SCHEMA_VERSION:
        raise ContinuationCanonicalJsonError(
            "migration source snapshot schema_version is invalid"
        )
    migration_id = _require_safe_identity(
        record["migration_id"],
        label="migration source snapshot migration_id",
    )
    task_instance_id = _require_safe_identity(
        record["task_instance_id"],
        label="migration source snapshot task_instance_id",
    )
    if (
        record["source_control_schema_version"]
        != MIGRATION_SOURCE_CONTROL_SCHEMA_VERSION
    ):
        raise ContinuationCanonicalJsonError(
            "migration source snapshot source control schema is invalid"
        )
    if record["source_snapshot_locator"] != MIGRATION_SOURCE_SNAPSHOT_LOCATOR:
        raise ContinuationCanonicalJsonError(
            "migration source snapshot locator is invalid"
        )
    source = validate_migration_source_control(record["source_control"])
    source_digest = record["source_control_digest"]
    if source_digest != migration_source_control_digest(source):
        raise ContinuationCanonicalJsonError(
            "migration source_control_digest does not match raw control-v1"
        )
    normalized: dict[str, Any] = {
        "schema_version": MIGRATION_SOURCE_SNAPSHOT_SCHEMA_VERSION,
        "migration_id": migration_id,
        "task_instance_id": task_instance_id,
        "source_control_schema_version": MIGRATION_SOURCE_CONTROL_SCHEMA_VERSION,
        "source_snapshot_locator": MIGRATION_SOURCE_SNAPSHOT_LOCATOR,
        "source_control_digest": source_digest,
        "source_control": source,
        "source_snapshot_digest": record["source_snapshot_digest"],
    }
    if normalized["source_snapshot_digest"] != migration_source_snapshot_digest(
        normalized
    ):
        raise ContinuationCanonicalJsonError(
            "migration source_snapshot_digest does not match the typed snapshot"
        )
    canonical_json_bytes(normalized)
    return normalized


def build_migration_source_snapshot_mapping(
    *,
    migration_id: str,
    task_instance_id: str,
    source_control: Mapping[str, Any],
) -> MigrationSourceSnapshotMapping:
    """Build the pure raw-source/mapping closure from caller-supplied identity."""

    checked_migration_id = _require_safe_identity(
        migration_id,
        label="migration_id",
    )
    checked_task_instance_id = _require_safe_identity(
        task_instance_id,
        label="task_instance_id",
    )
    checked_source = validate_migration_source_control(source_control)
    source_projection = {"source_control": deepcopy(checked_source)}
    source_projection_bytes = canonical_json_bytes(source_projection)
    source_digest = canonical_domain_digest(
        MIGRATION_SOURCE_CONTROL_DOMAIN,
        source_projection,
    )

    snapshot: dict[str, Any] = {
        "schema_version": MIGRATION_SOURCE_SNAPSHOT_SCHEMA_VERSION,
        "migration_id": checked_migration_id,
        "task_instance_id": checked_task_instance_id,
        "source_control_schema_version": MIGRATION_SOURCE_CONTROL_SCHEMA_VERSION,
        "source_snapshot_locator": MIGRATION_SOURCE_SNAPSHOT_LOCATOR,
        "source_control_digest": source_digest,
        "source_control": deepcopy(checked_source),
        "source_snapshot_digest": "0" * 64,
    }
    snapshot["source_snapshot_digest"] = migration_source_snapshot_digest(snapshot)
    checked_snapshot = validate_migration_source_snapshot(snapshot)
    snapshot_projection_bytes = canonical_json_bytes(
        canonical_projection(
            checked_snapshot,
            MIGRATION_SOURCE_SNAPSHOT_DIGEST_FIELDS,
        )
    )
    snapshot_record_bytes = canonical_json_bytes(checked_snapshot)

    descriptor = validate_migration_mapping_descriptor(
        migration_mapping_descriptor()
    )
    descriptor_bytes = canonical_json_bytes(descriptor)
    descriptor_digest = canonical_domain_digest(
        MIGRATION_MAPPING_DOMAIN,
        descriptor,
    )

    effective = effective_migration_config_projection(checked_source)
    effective_bytes = canonical_json_bytes(effective)
    source_config_digest = canonical_domain_digest(
        MIGRATION_CONFIG_CONTENT_DOMAIN,
        effective,
    )
    target_projection = deepcopy(effective)
    target_bytes = canonical_json_bytes(target_projection)
    target_digest = canonical_domain_digest(
        MIGRATION_CONFIG_CONTENT_DOMAIN,
        target_projection,
    )
    preserved_generation = _require_non_negative_integer(
        checked_source.get("generation", 0),
        label="migration preserved_generation",
    )

    return MigrationSourceSnapshotMapping(
        migration_id=checked_migration_id,
        task_instance_id=checked_task_instance_id,
        source_control=deepcopy(checked_source),
        source_control_projection_bytes=source_projection_bytes,
        source_control_digest=source_digest,
        source_snapshot_record=deepcopy(checked_snapshot),
        source_snapshot_projection_bytes=snapshot_projection_bytes,
        source_snapshot_record_bytes=snapshot_record_bytes,
        source_snapshot_digest=str(checked_snapshot["source_snapshot_digest"]),
        mapping_descriptor=deepcopy(descriptor),
        mapping_descriptor_bytes=descriptor_bytes,
        mapping_digest=descriptor_digest,
        effective_config_projection=deepcopy(effective),
        effective_config_projection_bytes=effective_bytes,
        source_config_projection_digest=source_config_digest,
        target_config_projection=deepcopy(target_projection),
        target_config_projection_bytes=target_bytes,
        target_config_digest=target_digest,
        preserved_generation=preserved_generation,
    )


def _validate_source_snapshot_mapping(
    source_mapping: MigrationSourceSnapshotMapping,
) -> MigrationSourceSnapshotMapping:
    if not isinstance(source_mapping, MigrationSourceSnapshotMapping):
        raise ContinuationCanonicalJsonError(
            "migration staged config requires a source-snapshot mapping"
        )
    expected = build_migration_source_snapshot_mapping(
        migration_id=source_mapping.migration_id,
        task_instance_id=source_mapping.task_instance_id,
        source_control=deepcopy(source_mapping.source_control),
    )
    if source_mapping != expected:
        raise ContinuationCanonicalJsonError(
            "migration source-snapshot mapping is internally inconsistent"
        )
    return expected


def validate_migration_staged_config_record(
    record: Mapping[str, Any],
    *,
    source_mapping: MigrationSourceSnapshotMapping,
) -> dict[str, Any]:
    """Validate one staged/revision-1 config-v2 record and all source bindings."""

    mapping = _validate_source_snapshot_mapping(source_mapping)
    if not isinstance(record, Mapping):
        raise ContinuationCanonicalJsonError(
            "migration staged config must be an object"
        )
    _require_exact_fields(
        record,
        MIGRATION_CONFIG_RECORD_EXACT_FIELDS,
        label="migration staged config",
    )
    if record["schema_version"] != MIGRATION_TARGET_CONFIG_SCHEMA_VERSION:
        raise ContinuationCanonicalJsonError(
            "migration staged config schema_version is invalid"
        )
    migration_id = _require_safe_identity(
        record["migration_id"],
        label="migration staged config migration_id",
    )
    task_instance_id = _require_safe_identity(
        record["task_instance_id"],
        label="migration staged config task_instance_id",
    )
    source_snapshot_digest = _require_digest(
        record["source_snapshot_digest"],
        label="migration staged config source_snapshot_digest",
    )
    if record["source_snapshot_locator"] != MIGRATION_SOURCE_SNAPSHOT_LOCATOR:
        raise ContinuationCanonicalJsonError(
            "migration staged config source_snapshot_locator is invalid"
        )
    source_control_digest = _require_digest(
        record["source_control_digest"],
        label="migration staged config source_control_digest",
    )
    source_config_projection_digest = _require_digest(
        record["source_config_projection_digest"],
        label="migration staged config source_config_projection_digest",
    )
    if type(record["mapping_version"]) is not int or record["mapping_version"] != 1:
        raise ContinuationCanonicalJsonError(
            "migration staged config mapping_version must be 1"
        )
    mapping_digest = _require_digest(
        record["mapping_digest"],
        label="migration staged config mapping_digest",
    )
    if record["config_state"] != "staged":
        raise ContinuationCanonicalJsonError(
            "migration staged config config_state must be staged"
        )
    if type(record["revision"]) is not int or record["revision"] != 1:
        raise ContinuationCanonicalJsonError(
            "migration staged config revision must be 1"
        )
    if record["config_locator"] != MIGRATION_TARGET_CONFIG_LOCATOR:
        raise ContinuationCanonicalJsonError(
            "migration staged config locator is invalid"
        )
    target_config_digest = _require_digest(
        record["target_config_digest"],
        label="migration staged config target_config_digest",
    )
    config_projection = validate_migration_config_projection(
        {field: deepcopy(record[field]) for field in MIGRATION_CONFIG_FIELDS}
    )
    record_digest = _require_digest(
        record["record_digest"],
        label="migration staged config record_digest",
    )

    expected_bindings = {
        "migration_id": mapping.migration_id,
        "task_instance_id": mapping.task_instance_id,
        "source_snapshot_digest": mapping.source_snapshot_digest,
        "source_control_digest": mapping.source_control_digest,
        "source_config_projection_digest": mapping.source_config_projection_digest,
        "mapping_digest": mapping.mapping_digest,
        "target_config_digest": mapping.target_config_digest,
    }
    actual_bindings = {
        "migration_id": migration_id,
        "task_instance_id": task_instance_id,
        "source_snapshot_digest": source_snapshot_digest,
        "source_control_digest": source_control_digest,
        "source_config_projection_digest": source_config_projection_digest,
        "mapping_digest": mapping_digest,
        "target_config_digest": target_config_digest,
    }
    if actual_bindings != expected_bindings:
        raise ContinuationCanonicalJsonError(
            "migration staged config does not match the source-snapshot mapping"
        )
    if config_projection != mapping.target_config_projection:
        raise ContinuationCanonicalJsonError(
            "migration staged config content does not match the mapped target projection"
        )
    if target_config_digest != migration_target_config_digest(config_projection):
        raise ContinuationCanonicalJsonError(
            "migration staged config target_config_digest does not match content"
        )

    normalized: dict[str, Any] = {
        "schema_version": MIGRATION_TARGET_CONFIG_SCHEMA_VERSION,
        "migration_id": migration_id,
        "task_instance_id": task_instance_id,
        "source_snapshot_digest": source_snapshot_digest,
        "source_snapshot_locator": MIGRATION_SOURCE_SNAPSHOT_LOCATOR,
        "source_control_digest": source_control_digest,
        "source_config_projection_digest": source_config_projection_digest,
        "mapping_version": MIGRATION_MAPPING_VERSION,
        "mapping_digest": mapping_digest,
        "config_state": "staged",
        "revision": 1,
        "config_locator": MIGRATION_TARGET_CONFIG_LOCATOR,
        "target_config_digest": target_config_digest,
        "record_digest": record_digest,
        **deepcopy(config_projection),
    }
    if record_digest != migration_config_record_digest(normalized):
        raise ContinuationCanonicalJsonError(
            "migration staged config record_digest does not match the record"
        )
    canonical_json_bytes(normalized)
    return normalized


def build_migration_staged_config(
    *,
    source_mapping: MigrationSourceSnapshotMapping,
) -> MigrationStagedConfig:
    """Build a pure staged config-v2 record from a validated mapping closure."""

    mapping = _validate_source_snapshot_mapping(source_mapping)
    record: dict[str, Any] = {
        "schema_version": MIGRATION_TARGET_CONFIG_SCHEMA_VERSION,
        "migration_id": mapping.migration_id,
        "task_instance_id": mapping.task_instance_id,
        "source_snapshot_digest": mapping.source_snapshot_digest,
        "source_snapshot_locator": MIGRATION_SOURCE_SNAPSHOT_LOCATOR,
        "source_control_digest": mapping.source_control_digest,
        "source_config_projection_digest": mapping.source_config_projection_digest,
        "mapping_version": MIGRATION_MAPPING_VERSION,
        "mapping_digest": mapping.mapping_digest,
        "config_state": "staged",
        "revision": 1,
        "config_locator": MIGRATION_TARGET_CONFIG_LOCATOR,
        "target_config_digest": mapping.target_config_digest,
        "record_digest": "0" * 64,
        **deepcopy(mapping.target_config_projection),
    }
    record["record_digest"] = migration_config_record_digest(record)
    checked = validate_migration_staged_config_record(
        record,
        source_mapping=mapping,
    )
    projection_bytes = canonical_json_bytes(
        canonical_projection(checked, MIGRATION_CONFIG_RECORD_FIELDS)
    )
    record_bytes = canonical_json_bytes(checked)
    return MigrationStagedConfig(
        migration_id=mapping.migration_id,
        task_instance_id=mapping.task_instance_id,
        source_snapshot_digest=mapping.source_snapshot_digest,
        source_snapshot_locator=MIGRATION_SOURCE_SNAPSHOT_LOCATOR,
        source_control_digest=mapping.source_control_digest,
        source_config_projection_digest=mapping.source_config_projection_digest,
        mapping_version=MIGRATION_MAPPING_VERSION,
        mapping_digest=mapping.mapping_digest,
        target_config_digest=mapping.target_config_digest,
        preserved_generation=mapping.preserved_generation,
        config_record=deepcopy(checked),
        config_record_projection_bytes=projection_bytes,
        config_record_bytes=record_bytes,
        config_record_digest=str(checked["record_digest"]),
    )


def _validate_staged_config(
    staged_config: MigrationStagedConfig,
    *,
    source_mapping: MigrationSourceSnapshotMapping,
) -> MigrationStagedConfig:
    mapping = _validate_source_snapshot_mapping(source_mapping)
    if not isinstance(staged_config, MigrationStagedConfig):
        raise ContinuationCanonicalJsonError(
            "migration activating control requires a staged config-v2 record"
        )
    expected = build_migration_staged_config(source_mapping=mapping)
    if staged_config != expected:
        raise ContinuationCanonicalJsonError(
            "migration staged config is internally inconsistent"
        )
    return expected


def validate_migration_activating_control_record(
    record: Mapping[str, Any],
    *,
    source_mapping: MigrationSourceSnapshotMapping,
    staged_config: MigrationStagedConfig,
) -> dict[str, Any]:
    """Validate activating/revision-1 control-v2 and all staged bindings."""

    mapping = _validate_source_snapshot_mapping(source_mapping)
    config = _validate_staged_config(
        staged_config,
        source_mapping=mapping,
    )
    if not isinstance(record, Mapping):
        raise ContinuationCanonicalJsonError(
            "migration activating control must be an object"
        )
    _require_exact_fields(
        record,
        MIGRATION_CONTROL_RECORD_EXACT_FIELDS,
        label="migration activating control",
    )
    if record["schema_version"] != MIGRATION_CONTROL_SCHEMA_VERSION:
        raise ContinuationCanonicalJsonError(
            "migration activating control schema_version is invalid"
        )
    if type(record["protocol_version"]) is not int or record["protocol_version"] != 2:
        raise ContinuationCanonicalJsonError(
            "migration activating control protocol_version must be 2"
        )
    task_instance_id = _require_safe_identity(
        record["task_instance_id"],
        label="migration activating control task_instance_id",
    )
    if record["migration_state"] != "activating":
        raise ContinuationCanonicalJsonError(
            "migration activating control state must be activating"
        )
    migration_id = _require_safe_identity(
        record["migration_id"],
        label="migration activating control migration_id",
    )
    preserved_generation = _require_non_negative_integer(
        record["preserved_generation"],
        label="migration activating control preserved_generation",
    )
    source_snapshot_digest = _require_digest(
        record["source_snapshot_digest"],
        label="migration activating control source_snapshot_digest",
    )
    if record["source_snapshot_locator"] != MIGRATION_SOURCE_SNAPSHOT_LOCATOR:
        raise ContinuationCanonicalJsonError(
            "migration activating control source_snapshot_locator is invalid"
        )
    target_config_digest = _require_digest(
        record["target_config_digest"],
        label="migration activating control target_config_digest",
    )
    if record["target_config_locator"] != MIGRATION_TARGET_CONFIG_LOCATOR:
        raise ContinuationCanonicalJsonError(
            "migration activating control target_config_locator is invalid"
        )
    if record["migration_receipt_digest"] is not None:
        raise ContinuationCanonicalJsonError(
            "migration activating control receipt digest must be null"
        )
    if type(record["revision"]) is not int or record["revision"] != 1:
        raise ContinuationCanonicalJsonError(
            "migration activating control revision must be 1"
        )
    record_digest = _require_digest(
        record["record_digest"],
        label="migration activating control record_digest",
    )
    updated_at = _require_timestamp(
        record["updated_at"],
        label="migration activating control updated_at",
    )

    expected_bindings = {
        "migration_id": mapping.migration_id,
        "task_instance_id": mapping.task_instance_id,
        "preserved_generation": mapping.preserved_generation,
        "source_snapshot_digest": mapping.source_snapshot_digest,
        "target_config_digest": mapping.target_config_digest,
    }
    actual_bindings = {
        "migration_id": migration_id,
        "task_instance_id": task_instance_id,
        "preserved_generation": preserved_generation,
        "source_snapshot_digest": source_snapshot_digest,
        "target_config_digest": target_config_digest,
    }
    if actual_bindings != expected_bindings:
        raise ContinuationCanonicalJsonError(
            "migration activating control does not match the source-snapshot mapping"
        )
    if (
        config.migration_id != migration_id
        or config.task_instance_id != task_instance_id
        or config.preserved_generation != preserved_generation
        or config.source_snapshot_digest != source_snapshot_digest
        or config.target_config_digest != target_config_digest
    ):
        raise ContinuationCanonicalJsonError(
            "migration activating control does not match the staged config"
        )

    normalized: dict[str, Any] = {
        "schema_version": MIGRATION_CONTROL_SCHEMA_VERSION,
        "protocol_version": 2,
        "task_instance_id": task_instance_id,
        "migration_state": "activating",
        "migration_id": migration_id,
        "preserved_generation": preserved_generation,
        "source_snapshot_digest": source_snapshot_digest,
        "source_snapshot_locator": MIGRATION_SOURCE_SNAPSHOT_LOCATOR,
        "target_config_digest": target_config_digest,
        "target_config_locator": MIGRATION_TARGET_CONFIG_LOCATOR,
        "migration_receipt_digest": None,
        "revision": 1,
        "record_digest": record_digest,
        "updated_at": updated_at,
    }
    if record_digest != migration_control_record_digest(normalized):
        raise ContinuationCanonicalJsonError(
            "migration activating control record_digest does not match the record"
        )
    canonical_json_bytes(normalized)
    return normalized


def build_migration_activating_control(
    *,
    source_mapping: MigrationSourceSnapshotMapping,
    staged_config: MigrationStagedConfig,
    updated_at: str,
) -> MigrationActivatingControl:
    """Build a pure activating control-v2 record from validated staged inputs."""

    mapping = _validate_source_snapshot_mapping(source_mapping)
    config = _validate_staged_config(
        staged_config,
        source_mapping=mapping,
    )
    record: dict[str, Any] = {
        "schema_version": MIGRATION_CONTROL_SCHEMA_VERSION,
        "protocol_version": 2,
        "task_instance_id": mapping.task_instance_id,
        "migration_state": "activating",
        "migration_id": mapping.migration_id,
        "preserved_generation": mapping.preserved_generation,
        "source_snapshot_digest": mapping.source_snapshot_digest,
        "source_snapshot_locator": MIGRATION_SOURCE_SNAPSHOT_LOCATOR,
        "target_config_digest": config.target_config_digest,
        "target_config_locator": MIGRATION_TARGET_CONFIG_LOCATOR,
        "migration_receipt_digest": None,
        "revision": 1,
        "record_digest": "0" * 64,
        "updated_at": updated_at,
    }
    record["record_digest"] = migration_control_record_digest(record)
    checked = validate_migration_activating_control_record(
        record,
        source_mapping=mapping,
        staged_config=config,
    )
    staged_projection_bytes = canonical_json_bytes(
        canonical_projection(checked, MIGRATION_STAGED_CONTROL_FIELDS)
    )
    record_projection_bytes = canonical_json_bytes(
        canonical_projection(checked, MIGRATION_CONTROL_RECORD_FIELDS)
    )
    record_bytes = canonical_json_bytes(checked)
    return MigrationActivatingControl(
        migration_id=mapping.migration_id,
        task_instance_id=mapping.task_instance_id,
        preserved_generation=mapping.preserved_generation,
        source_snapshot_digest=mapping.source_snapshot_digest,
        source_snapshot_locator=MIGRATION_SOURCE_SNAPSHOT_LOCATOR,
        target_config_digest=config.target_config_digest,
        target_config_locator=MIGRATION_TARGET_CONFIG_LOCATOR,
        staged_control_digest=migration_staged_control_digest(checked),
        staged_control_projection_bytes=staged_projection_bytes,
        control_record=deepcopy(checked),
        control_record_projection_bytes=record_projection_bytes,
        control_record_bytes=record_bytes,
        control_record_digest=str(checked["record_digest"]),
    )


def _validate_activating_control(
    activating_control: MigrationActivatingControl,
    *,
    source_mapping: MigrationSourceSnapshotMapping,
    staged_config: MigrationStagedConfig,
) -> MigrationActivatingControl:
    mapping = _validate_source_snapshot_mapping(source_mapping)
    config = _validate_staged_config(
        staged_config,
        source_mapping=mapping,
    )
    if not isinstance(activating_control, MigrationActivatingControl):
        raise ContinuationCanonicalJsonError(
            "migration staged receipt requires an activating control-v2 record"
        )
    if not isinstance(activating_control.control_record, Mapping):
        raise ContinuationCanonicalJsonError(
            "migration activating control is internally inconsistent"
        )
    updated_at = _require_timestamp(
        activating_control.control_record.get("updated_at"),
        label="migration activating control updated_at",
    )
    expected = build_migration_activating_control(
        source_mapping=mapping,
        staged_config=config,
        updated_at=updated_at,
    )
    if activating_control != expected:
        raise ContinuationCanonicalJsonError(
            "migration activating control is internally inconsistent"
        )
    return expected


def validate_migration_staged_receipt_record(
    record: Mapping[str, Any],
    *,
    source_mapping: MigrationSourceSnapshotMapping,
    staged_config: MigrationStagedConfig,
    activating_control: MigrationActivatingControl,
) -> dict[str, Any]:
    """Validate one structural staged receipt without granting legacy authority."""

    mapping = _validate_source_snapshot_mapping(source_mapping)
    config = _validate_staged_config(
        staged_config,
        source_mapping=mapping,
    )
    control = _validate_activating_control(
        activating_control,
        source_mapping=mapping,
        staged_config=config,
    )
    if not isinstance(record, Mapping):
        raise ContinuationCanonicalJsonError(
            "migration staged receipt must be an object"
        )
    _require_exact_fields(
        record,
        MIGRATION_STAGED_RECEIPT_EXACT_FIELDS,
        label="migration staged receipt",
    )
    if record["schema_version"] != MIGRATION_STAGED_RECEIPT_SCHEMA_VERSION:
        raise ContinuationCanonicalJsonError(
            "migration staged receipt schema_version is invalid"
        )
    migration_id = _require_safe_identity(
        record["migration_id"],
        label="migration staged receipt migration_id",
    )
    task_instance_id = _require_safe_identity(
        record["task_instance_id"],
        label="migration staged receipt task_instance_id",
    )
    source_control_digest = _require_digest(
        record["source_control_digest"],
        label="migration staged receipt source_control_digest",
    )
    if (
        record["source_control_schema_version"]
        != MIGRATION_SOURCE_CONTROL_SCHEMA_VERSION
    ):
        raise ContinuationCanonicalJsonError(
            "migration staged receipt source control schema is invalid"
        )
    source_config_projection_digest = _require_digest(
        record["source_config_projection_digest"],
        label="migration staged receipt source_config_projection_digest",
    )
    if type(record["mapping_version"]) is not int or record["mapping_version"] != 1:
        raise ContinuationCanonicalJsonError(
            "migration staged receipt mapping_version must be 1"
        )
    mapping_digest = _require_digest(
        record["mapping_digest"],
        label="migration staged receipt mapping_digest",
    )
    source_snapshot_digest = _require_digest(
        record["source_snapshot_digest"],
        label="migration staged receipt source_snapshot_digest",
    )
    if record["source_snapshot_locator"] != MIGRATION_SOURCE_SNAPSHOT_LOCATOR:
        raise ContinuationCanonicalJsonError(
            "migration staged receipt source_snapshot_locator is invalid"
        )
    target_config_digest = _require_digest(
        record["target_config_digest"],
        label="migration staged receipt target_config_digest",
    )
    if record["target_config_locator"] != MIGRATION_TARGET_CONFIG_LOCATOR:
        raise ContinuationCanonicalJsonError(
            "migration staged receipt target_config_locator is invalid"
        )
    if (
        type(record["target_protocol_version"]) is not int
        or record["target_protocol_version"] != 2
    ):
        raise ContinuationCanonicalJsonError(
            "migration staged receipt target_protocol_version must be 2"
        )
    staged_control_digest = _require_digest(
        record["staged_control_digest"],
        label="migration staged receipt staged_control_digest",
    )
    legacy_writer_matrix_digest = _require_digest(
        record["legacy_writer_matrix_digest"],
        label="migration staged receipt legacy_writer_matrix_digest",
    )
    legacy_binary_manifest_digest = _require_digest(
        record["legacy_binary_manifest_digest"],
        label="migration staged receipt legacy_binary_manifest_digest",
    )
    staged_receipt_digest = _require_digest(
        record["staged_receipt_digest"],
        label="migration staged receipt staged_receipt_digest",
    )
    published_at = _require_timestamp(
        record["published_at"],
        label="migration staged receipt published_at",
    )

    expected_bindings = {
        "migration_id": mapping.migration_id,
        "task_instance_id": mapping.task_instance_id,
        "source_control_digest": mapping.source_control_digest,
        "source_config_projection_digest": mapping.source_config_projection_digest,
        "mapping_digest": mapping.mapping_digest,
        "source_snapshot_digest": mapping.source_snapshot_digest,
        "target_config_digest": mapping.target_config_digest,
        "staged_control_digest": control.staged_control_digest,
    }
    actual_bindings = {
        "migration_id": migration_id,
        "task_instance_id": task_instance_id,
        "source_control_digest": source_control_digest,
        "source_config_projection_digest": source_config_projection_digest,
        "mapping_digest": mapping_digest,
        "source_snapshot_digest": source_snapshot_digest,
        "target_config_digest": target_config_digest,
        "staged_control_digest": staged_control_digest,
    }
    if actual_bindings != expected_bindings:
        raise ContinuationCanonicalJsonError(
            "migration staged receipt does not match the staged migration chain"
        )
    if (
        config.migration_id != migration_id
        or config.task_instance_id != task_instance_id
        or config.source_control_digest != source_control_digest
        or config.source_config_projection_digest
        != source_config_projection_digest
        or config.mapping_version != MIGRATION_MAPPING_VERSION
        or config.mapping_digest != mapping_digest
        or config.source_snapshot_digest != source_snapshot_digest
        or config.target_config_digest != target_config_digest
        or control.migration_id != migration_id
        or control.task_instance_id != task_instance_id
        or control.source_snapshot_digest != source_snapshot_digest
        or control.target_config_digest != target_config_digest
    ):
        raise ContinuationCanonicalJsonError(
            "migration staged receipt inputs are internally inconsistent"
        )

    normalized: dict[str, Any] = {
        "schema_version": MIGRATION_STAGED_RECEIPT_SCHEMA_VERSION,
        "migration_id": migration_id,
        "task_instance_id": task_instance_id,
        "source_control_digest": source_control_digest,
        "source_control_schema_version": MIGRATION_SOURCE_CONTROL_SCHEMA_VERSION,
        "source_config_projection_digest": source_config_projection_digest,
        "mapping_version": MIGRATION_MAPPING_VERSION,
        "mapping_digest": mapping_digest,
        "source_snapshot_digest": source_snapshot_digest,
        "source_snapshot_locator": MIGRATION_SOURCE_SNAPSHOT_LOCATOR,
        "target_config_digest": target_config_digest,
        "target_config_locator": MIGRATION_TARGET_CONFIG_LOCATOR,
        "target_protocol_version": 2,
        "staged_control_digest": staged_control_digest,
        "legacy_writer_matrix_digest": legacy_writer_matrix_digest,
        "legacy_binary_manifest_digest": legacy_binary_manifest_digest,
        "staged_receipt_digest": staged_receipt_digest,
        "published_at": published_at,
    }
    if staged_receipt_digest != migration_staged_receipt_digest(normalized):
        raise ContinuationCanonicalJsonError(
            "migration staged receipt digest does not match the record"
        )
    canonical_json_bytes(normalized)
    return normalized


def build_migration_staged_receipt_candidate(
    *,
    source_mapping: MigrationSourceSnapshotMapping,
    staged_config: MigrationStagedConfig,
    activating_control: MigrationActivatingControl,
    legacy_writer_matrix_digest: str,
    legacy_binary_manifest_digest: str,
    published_at: str,
) -> MigrationStagedReceiptCandidate:
    """Build a zero-authority staged receipt from structural staged inputs."""

    mapping = _validate_source_snapshot_mapping(source_mapping)
    config = _validate_staged_config(
        staged_config,
        source_mapping=mapping,
    )
    control = _validate_activating_control(
        activating_control,
        source_mapping=mapping,
        staged_config=config,
    )
    matrix_digest = _require_digest(
        legacy_writer_matrix_digest,
        label="migration staged receipt legacy_writer_matrix_digest",
    )
    manifest_digest = _require_digest(
        legacy_binary_manifest_digest,
        label="migration staged receipt legacy_binary_manifest_digest",
    )
    checked_published_at = _require_timestamp(
        published_at,
        label="migration staged receipt published_at",
    )
    record: dict[str, Any] = {
        "schema_version": MIGRATION_STAGED_RECEIPT_SCHEMA_VERSION,
        "migration_id": mapping.migration_id,
        "task_instance_id": mapping.task_instance_id,
        "source_control_digest": mapping.source_control_digest,
        "source_control_schema_version": MIGRATION_SOURCE_CONTROL_SCHEMA_VERSION,
        "source_config_projection_digest": mapping.source_config_projection_digest,
        "mapping_version": MIGRATION_MAPPING_VERSION,
        "mapping_digest": mapping.mapping_digest,
        "source_snapshot_digest": mapping.source_snapshot_digest,
        "source_snapshot_locator": MIGRATION_SOURCE_SNAPSHOT_LOCATOR,
        "target_config_digest": config.target_config_digest,
        "target_config_locator": MIGRATION_TARGET_CONFIG_LOCATOR,
        "target_protocol_version": 2,
        "staged_control_digest": control.staged_control_digest,
        "legacy_writer_matrix_digest": matrix_digest,
        "legacy_binary_manifest_digest": manifest_digest,
        "staged_receipt_digest": "0" * 64,
        "published_at": checked_published_at,
    }
    record["staged_receipt_digest"] = migration_staged_receipt_digest(record)
    checked = validate_migration_staged_receipt_record(
        record,
        source_mapping=mapping,
        staged_config=config,
        activating_control=control,
    )
    projection_bytes = canonical_json_bytes(
        canonical_projection(checked, MIGRATION_STAGED_RECEIPT_FIELDS)
    )
    record_bytes = canonical_json_bytes(checked)
    return MigrationStagedReceiptCandidate(
        migration_id=mapping.migration_id,
        task_instance_id=mapping.task_instance_id,
        source_control_digest=mapping.source_control_digest,
        source_config_projection_digest=mapping.source_config_projection_digest,
        mapping_version=MIGRATION_MAPPING_VERSION,
        mapping_digest=mapping.mapping_digest,
        source_snapshot_digest=mapping.source_snapshot_digest,
        source_snapshot_locator=MIGRATION_SOURCE_SNAPSHOT_LOCATOR,
        target_config_digest=config.target_config_digest,
        target_config_locator=MIGRATION_TARGET_CONFIG_LOCATOR,
        target_protocol_version=2,
        staged_control_digest=control.staged_control_digest,
        legacy_writer_matrix_digest=matrix_digest,
        legacy_binary_manifest_digest=manifest_digest,
        staged_receipt_record=deepcopy(checked),
        staged_receipt_projection_bytes=projection_bytes,
        staged_receipt_record_bytes=record_bytes,
        staged_receipt_digest=str(checked["staged_receipt_digest"]),
    )


__all__ = [
    "MIGRATION_CONFIG_CONTENT_DOMAIN",
    "MIGRATION_CONFIG_FIELDS",
    "MIGRATION_CONFIG_RECORD_DOMAIN",
    "MIGRATION_CONFIG_RECORD_EXACT_FIELDS",
    "MIGRATION_CONFIG_RECORD_FIELDS",
    "MIGRATION_CONTROL_RECORD_DOMAIN",
    "MIGRATION_CONTROL_RECORD_EXACT_FIELDS",
    "MIGRATION_CONTROL_RECORD_FIELDS",
    "MIGRATION_CONTROL_SCHEMA_VERSION",
    "MIGRATION_LONG_RUNNING_TIMING",
    "MIGRATION_MAPPING_BOUND_FIELDS",
    "MIGRATION_MAPPING_DOMAIN",
    "MIGRATION_MAPPING_FIELDS",
    "MIGRATION_MAPPING_SCHEMA_VERSION",
    "MIGRATION_MAPPING_VERSION",
    "MIGRATION_SOURCE_CONTROL_DOMAIN",
    "MIGRATION_SOURCE_CONTROL_OPTIONAL_FIELDS",
    "MIGRATION_SOURCE_CONTROL_REQUIRED_FIELDS",
    "MIGRATION_SOURCE_CONTROL_SCHEMA_VERSION",
    "MIGRATION_SOURCE_SNAPSHOT_DIGEST_FIELDS",
    "MIGRATION_SOURCE_SNAPSHOT_DOMAIN",
    "MIGRATION_SOURCE_SNAPSHOT_FIELDS",
    "MIGRATION_SOURCE_SNAPSHOT_LOCATOR",
    "MIGRATION_SOURCE_SNAPSHOT_SCHEMA_VERSION",
    "MIGRATION_STANDARD_TIMING",
    "MIGRATION_STAGED_CONTROL_DOMAIN",
    "MIGRATION_STAGED_CONTROL_FIELDS",
    "MIGRATION_STAGED_RECEIPT_DOMAIN",
    "MIGRATION_STAGED_RECEIPT_EXACT_FIELDS",
    "MIGRATION_STAGED_RECEIPT_FIELDS",
    "MIGRATION_STAGED_RECEIPT_SCHEMA_VERSION",
    "MIGRATION_TARGET_CONFIG_LOCATOR",
    "MIGRATION_TARGET_CONFIG_SCHEMA_VERSION",
    "MIGRATION_TIMING_PROFILES",
    "MIGRATION_WORK_SELECTION_MODES",
    "MigrationActivatingControl",
    "MigrationSourceSnapshotMapping",
    "MigrationStagedConfig",
    "MigrationStagedReceiptCandidate",
    "build_migration_activating_control",
    "build_migration_source_snapshot_mapping",
    "build_migration_staged_config",
    "build_migration_staged_receipt_candidate",
    "effective_migration_config_projection",
    "migration_mapping_descriptor",
    "migration_mapping_digest",
    "migration_control_record_digest",
    "migration_config_record_digest",
    "migration_source_config_projection_digest",
    "migration_source_control_digest",
    "migration_source_snapshot_digest",
    "migration_staged_control_digest",
    "migration_staged_receipt_digest",
    "migration_target_config_digest",
    "validate_migration_activating_control_record",
    "validate_migration_config_projection",
    "validate_migration_mapping_descriptor",
    "validate_migration_source_control",
    "validate_migration_source_snapshot",
    "validate_migration_staged_config_record",
    "validate_migration_staged_receipt_record",
]
