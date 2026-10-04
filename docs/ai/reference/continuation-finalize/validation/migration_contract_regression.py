"""Migration contract oracle for durable v1 snapshot/config mapping and M1-M3 recovery.

This is a bounded static contract model, not a Schema engine or Phase B migration
implementation. --baseline-ref reads only fixed Git objects with git show.
"""
import argparse
import copy
import hashlib
import json
from pathlib import Path
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[5]
BASE = "docs/ai/reference/continuation-finalize/"
BASELINE = None
EARLY = ["intent_published", "task_identity_published", "protocol_dirs_published",
         "source_snapshot_published", "config_staged", "control_staged", "receipt_staged"]
CONFIG_FIELDS = ["task_id", "title", "objective", "workspace_root", "expected_branch", "bootstrap_head",
    "workstream_id", "work_selection_mode", "timing_profile", "interval_minutes", "lease_ttl_minutes",
    "renew_interval_minutes", "heartbeat_interval_minutes", "stale_after_minutes", "history_policy",
    "created_at", "updated_at"]
MAPPING_FIELDS = ["schema_version", "mapping_version", "source_schema_version", "target_schema_version",
    "field_mappings", "runtime_field_mappings", "default_rules", "bound_fields", "target_constants", "excluded_source_fields"]
RECEIPT_FIELDS = ["schema_version", "migration_id", "task_instance_id", "source_control_digest",
    "source_control_schema_version", "source_config_projection_digest", "mapping_version", "mapping_digest",
    "source_snapshot_digest", "source_snapshot_locator", "target_config_digest", "target_config_locator",
    "target_protocol_version", "staged_control_digest", "legacy_writer_matrix_digest",
    "legacy_binary_manifest_digest"]
MAPPED_FIELDS = [{"source": field, "target": field} for field in CONFIG_FIELDS]
BOUND_FIELDS = ["migration_id", "task_instance_id", "source_snapshot_digest", "source_snapshot_locator",
    "source_control_digest", "source_config_projection_digest", "mapping_version", "mapping_digest"]
RUNTIME_FIELD_MAPPINGS = [{"source": "generation", "target": "preserved_generation", "default_if_absent": 0}]
DEFAULT_RULES = {
    "work_selection_mode_if_absent": "mission_wide",
    "heartbeat_interval_minutes_if_absent": "min(10,max(1,renew_interval_minutes//2))",
    "stale_after_minutes_if_absent": "renew_interval_minutes",
    "timing_profile_nonblank": {
        "normalization": "strip_surrounding_whitespace",
        "accepted": ["standard", "long-running", "custom", "legacy"],
        "unknown": "reject",
    },
    "timing_profile_if_absent_null_or_blank": {
        "standard": {"interval_minutes": 60, "lease_ttl_minutes": 120, "renew_interval_minutes": 30,
                     "heartbeat_interval_minutes": 10, "stale_after_minutes": 30},
        "long-running": {"interval_minutes": 60, "lease_ttl_minutes": 180, "renew_interval_minutes": 45,
                         "heartbeat_interval_minutes": 10, "stale_after_minutes": 25},
        "fallback": "legacy",
    },
}
SPECS = {
    "source_control_digest": {
        "domain": "acf.finalize.migration-source-control.v1",
        "fields": ["source_control"],
        "excluded": ["schema_version", "migration_id", "task_instance_id", "source_control_schema_version",
                     "source_snapshot_locator", "source_control_digest", "source_snapshot_digest"]},
    "source_snapshot_digest": {
        "domain": "acf.finalize.migration-source-snapshot.v1",
        "fields": ["schema_version", "migration_id", "task_instance_id", "source_control_schema_version",
                   "source_snapshot_locator", "source_control_digest", "source_control"],
        "excluded": ["source_snapshot_digest"]},
    "source_config_projection_digest": {
        "domain": "acf.finalize.migration-config-content.v1", "fields": CONFIG_FIELDS,
        "source_record": "effective control-v1 projection after mapping-v1 default_rules",
        "source_excluded": ["schema_version"]},
    "mapping_digest": {
        "domain": "acf.finalize.migration-mapping.v1", "fields": MAPPING_FIELDS, "excluded": []},
    "target_config_digest": {
        "domain": "acf.finalize.migration-config-content.v1", "fields": CONFIG_FIELDS,
        "target_record": "migration-config-v2.schema.json",
        "target_excluded": ["schema_version", "migration_id", "task_instance_id", "source_snapshot_digest",
            "source_snapshot_locator", "source_control_digest", "source_config_projection_digest", "mapping_version",
            "mapping_digest", "config_state", "revision", "config_locator", "target_config_digest", "record_digest"]},
    "staged_control_digest": {
        "domain": "acf.finalize.migration-staged-control.v1",
        "fields": ["schema_version", "protocol_version", "task_instance_id", "migration_id", "preserved_generation",
                   "source_snapshot_digest", "source_snapshot_locator", "target_config_digest", "target_config_locator"],
        "excluded": ["migration_state", "migration_receipt_digest", "revision", "record_digest", "updated_at"]},
    "staged_receipt_digest": {
        "domain": "acf.finalize.migration-staged-receipt.v1", "fields": RECEIPT_FIELDS,
        "excluded": ["staged_receipt_digest", "published_at"]},
    "receipt_digest": {
        "domain": "acf.finalize.migration-receipt.v1", "fields": RECEIPT_FIELDS + ["staged_receipt_digest"],
        "excluded": ["receipt_digest", "published_at"]},
    "control_record_digest": {
        "domain": "acf.finalize.control-v2.v1",
        "fields": ["schema_version", "protocol_version", "task_instance_id", "migration_state", "migration_id",
                   "preserved_generation", "source_snapshot_digest", "source_snapshot_locator", "target_config_digest", "target_config_locator",
                   "migration_receipt_digest", "revision"],
        "excluded": ["record_digest", "updated_at"]},
    "config_record_digest": {
        "domain": "acf.finalize.config-v2.v1",
        "fields": ["schema_version", "migration_id", "task_instance_id", "source_snapshot_digest",
            "source_snapshot_locator", "source_control_digest", "source_config_projection_digest", "mapping_version",
            "mapping_digest", "config_state", "revision", "config_locator", "target_config_digest"] + CONFIG_FIELDS,
        "excluded": ["record_digest"]},
    "migration_record_digest": {
        "domain": "acf.finalize.migration.v1",
        "fields": ["schema_version", "migration_id", "task_instance_id", "source_control_digest",
            "source_control_schema_version", "source_config_projection_digest", "mapping_version", "mapping_digest",
            "target_protocol_version", "source_snapshot_digest", "source_snapshot_locator", "target_config_digest",
            "target_config_locator", "revision", "state", "staging_prefix", "staged_control_digest",
            "staged_receipt_digest", "legacy_writer_matrix_digest", "legacy_binary_manifest_digest",
            "legacy_binary_manifest_locator", "receipt_digest"],
        "excluded": ["record_digest", "updated_at"]},
}
CAS_FIELDS = {
    "control": ["schema_version", "protocol_version", "migration_id", "task_instance_id", "migration_state",
                "preserved_generation", "source_snapshot_digest", "source_snapshot_locator", "target_config_digest", "target_config_locator",
                "migration_receipt_digest", "revision", "record_digest"],
    "intent (migration)": ["schema_version", "migration_id", "task_instance_id", "source_control_digest",
        "source_config_projection_digest", "mapping_version", "mapping_digest", "source_snapshot_digest",
        "source_snapshot_locator", "target_config_digest", "target_config_locator", "state", "staging_prefix",
        "staged_control_digest", "staged_receipt_digest", "receipt_digest", "revision", "record_digest"],
    "config": ["schema_version", "migration_id", "task_instance_id", "source_snapshot_digest",
        "source_snapshot_locator", "source_control_digest", "source_config_projection_digest", "mapping_version",
        "mapping_digest", "config_state", "revision", "config_locator", "target_config_digest", "record_digest"] + CONFIG_FIELDS,
    "source snapshot": ["schema_version", "migration_id", "task_instance_id", "source_control_schema_version",
        "source_snapshot_locator", "source_control_digest", "source_snapshot_digest"],
}


def read(relative, current=False):
    if BASELINE and not current:
        result = subprocess.run(["git.exe", "show", f"{BASELINE}:{relative}"], cwd=ROOT, capture_output=True)
        assert result.returncode == 0, f"missing contract artifact at baseline: {relative}"
        return result.stdout.decode("utf-8")
    return (ROOT / relative).read_text(encoding="utf-8")


def schema(name):
    return json.loads(read(BASE + "schemas/" + name + ".schema.json"))


def protocol():
    return read(BASE + "Protocol_State_Machine.md").split("## 9. Migration v1→v2", 1)[1].split("## 10.", 1)[0]


def documented_specs(text):
    assert "<!-- MIGRATION:DIGEST-PROJECTIONS:START -->" in text, "exact migration projections missing"
    block = text.split("<!-- MIGRATION:DIGEST-PROJECTIONS:START -->", 1)[1]
    return json.loads(block.split("```json", 1)[1].split("```", 1)[0])


def table_rows(text, header):
    assert header in text, f"migration protocol table missing: {header}"
    lines = text.split(header, 1)[1].strip().splitlines()[1:]
    rows = []
    for line in lines:
        if not line.startswith("|"):
            break
        rows.append([cell.strip() for cell in line.strip("|").split("|")])
    return rows


def canonical(value):
    if value is None:
        return "null"
    if type(value) is bool:
        return "true" if value else "false"
    if type(value) is int:
        return str(value)
    if isinstance(value, str):
        out = []
        for char in value:
            assert not 0xD800 <= ord(char) <= 0xDFFF
            out.append('\\"' if char == '"' else "\\\\" if char == "\\" else f"\\u{ord(char):04x}" if ord(char) < 32 else char)
        return '"' + "".join(out) + '"'
    if isinstance(value, list):
        return "[" + ",".join(canonical(item) for item in value) + "]"
    assert isinstance(value, dict) and all(isinstance(key, str) for key in value)
    return "{" + ",".join(canonical(key) + ":" + canonical(value[key]) for key in sorted(value)) + "}"


def canonical_flat(payload):
    return canonical(payload).encode("utf-8")


def digest(kind, record):
    spec = SPECS[kind]
    payload = {field: record[field] for field in spec["fields"]}
    return hashlib.sha256(spec["domain"].encode("ascii") + b"\0" + canonical_flat(payload)).hexdigest()


def mapping_descriptor():
    return {
        "schema_version": "acf.continuation.migration-mapping.v1",
        "mapping_version": 1,
        "source_schema_version": "acf.continuation.control.v1",
        "target_schema_version": "acf.continuation.config.v2",
        "field_mappings": copy.deepcopy(MAPPED_FIELDS),
        "runtime_field_mappings": copy.deepcopy(RUNTIME_FIELD_MAPPINGS),
        "default_rules": copy.deepcopy(DEFAULT_RULES),
        "bound_fields": list(BOUND_FIELDS),
        "target_constants": {"config_locator": "config-v2.json", "config_state": "staged", "revision": 1},
        "excluded_source_fields": ["schema_version"],
    }


def sample_source():
    return {
        "schema_version": "acf.continuation.control.v1",
        "task_id": "task-custom",
        "title": "Custom timing configuration",
        "objective": "Preserve non-default settings across migration",
        "workspace_root": "D:/tasks/custom-workspace",
        "expected_branch": "feature/custom-config",
        "bootstrap_head": "0123456789abcdef0123456789abcdef01234567",
        "workstream_id": "ws-custom",
        "work_selection_mode": "authority_cursor_locked",
        "timing_profile": "custom",
        "interval_minutes": 17,
        "lease_ttl_minutes": 97,
        "renew_interval_minutes": 29,
        "heartbeat_interval_minutes": 11,
        "stale_after_minutes": 41,
        "history_policy": "local_first",
        "created_at": "2026-10-02T08:00:00Z",
        "updated_at": "2026-10-03T09:00:00Z",
        "generation": 7,
    }


def make_snapshot(source=None, migration_id="m-1", task_instance_id="t-1"):
    source = copy.deepcopy(source or sample_source())
    snapshot = {
        "schema_version": "acf.continuation.migration-source-control.v1",
        "migration_id": migration_id,
        "task_instance_id": task_instance_id,
        "source_control_schema_version": "acf.continuation.control.v1",
        "source_snapshot_locator": "migration/source-control.json",
        "source_control_digest": digest("source_control_digest", {"source_control": source}),
        "source_control": source,
    }
    snapshot["source_snapshot_digest"] = digest("source_snapshot_digest", snapshot)
    return snapshot


def effective_config(source, descriptor=None):
    descriptor = descriptor or mapping_descriptor()
    assert descriptor == mapping_descriptor()
    allowed = set(CONFIG_FIELDS) | {"schema_version", "generation"}
    required = allowed - {"generation", "work_selection_mode", "heartbeat_interval_minutes", "stale_after_minutes", "timing_profile"}
    assert set(source) <= allowed and required <= set(source)
    result = {field: source[field] for field in CONFIG_FIELDS if field in source}
    result.setdefault("work_selection_mode", "mission_wide")
    result.setdefault("heartbeat_interval_minutes", min(10, max(1, source["renew_interval_minutes"] // 2)))
    result.setdefault("stale_after_minutes", source["renew_interval_minutes"])
    profile = str(source.get("timing_profile") or "").strip()
    if profile == "":
        timing = {field: result[field] for field in ("interval_minutes", "lease_ttl_minutes", "renew_interval_minutes",
                                                     "heartbeat_interval_minutes", "stale_after_minutes")}
        profiles = descriptor["default_rules"]["timing_profile_if_absent_null_or_blank"]
        profile = next((name for name in ("standard", "long-running") if timing == profiles[name]), profiles["fallback"])
    else:
        assert profile in descriptor["default_rules"]["timing_profile_nonblank"]["accepted"]
    result["timing_profile"] = profile
    assert set(result) == set(CONFIG_FIELDS)
    return result


def mapped_values(source, descriptor=None):
    descriptor = descriptor or mapping_descriptor()
    assert descriptor == mapping_descriptor()
    effective = effective_config(source, descriptor)
    result = {}
    for pair in descriptor["field_mappings"]:
        assert pair["source"] in effective and pair["target"] not in result
        result[pair["target"]] = effective[pair["source"]]
    assert set(result) == set(CONFIG_FIELDS)
    return result


def mapped_runtime_values(source, descriptor=None):
    descriptor = descriptor or mapping_descriptor()
    assert descriptor == mapping_descriptor()
    generation = source.get("generation", 0)
    assert type(generation) is int and generation >= 0
    return {"preserved_generation": generation}


def make_config(snapshot, state="staged", revision=1):
    descriptor = mapping_descriptor()
    values = mapped_values(snapshot["source_control"], descriptor)
    config = {
        "schema_version": "acf.continuation.config.v2",
        "migration_id": snapshot["migration_id"],
        "task_instance_id": snapshot["task_instance_id"],
        "source_snapshot_digest": snapshot["source_snapshot_digest"],
        "source_snapshot_locator": snapshot["source_snapshot_locator"],
        "source_control_digest": snapshot["source_control_digest"],
        "source_config_projection_digest": digest("source_config_projection_digest", effective_config(snapshot["source_control"], descriptor)),
        "mapping_version": 1,
        "mapping_digest": digest("mapping_digest", descriptor),
        "config_state": state,
        "revision": revision,
        "config_locator": "config-v2.json",
        "target_config_digest": digest("target_config_digest", values),
        "record_digest": "0" * 64,
        **values,
    }
    config["record_digest"] = digest("config_record_digest", config)
    return config


def make_control(snapshot, config, state="activating", revision=1, receipt_digest=None):
    control = {
        "schema_version": "acf.continuation.control.v2",
        "protocol_version": 2,
        "task_instance_id": snapshot["task_instance_id"],
        "migration_state": state,
        "migration_id": snapshot["migration_id"],
        **mapped_runtime_values(snapshot["source_control"]),
        "source_snapshot_digest": snapshot["source_snapshot_digest"],
        "source_snapshot_locator": snapshot["source_snapshot_locator"],
        "target_config_digest": config["target_config_digest"],
        "target_config_locator": config["config_locator"],
        "migration_receipt_digest": receipt_digest,
        "revision": revision,
        "record_digest": "0" * 64,
        "updated_at": "2026-10-03T09:00:00Z",
    }
    control["record_digest"] = digest("control_record_digest", control)
    return control


def make_staged_receipt(snapshot, config, control):
    record = {
        "schema_version": "acf.continuation.migration-staged-receipt.v1",
        "migration_id": snapshot["migration_id"],
        "task_instance_id": snapshot["task_instance_id"],
        "source_control_digest": snapshot["source_control_digest"],
        "source_control_schema_version": "acf.continuation.control.v1",
        "source_config_projection_digest": config["source_config_projection_digest"],
        "mapping_version": 1,
        "mapping_digest": config["mapping_digest"],
        "source_snapshot_digest": snapshot["source_snapshot_digest"],
        "source_snapshot_locator": snapshot["source_snapshot_locator"],
        "target_config_digest": config["target_config_digest"],
        "target_config_locator": config["config_locator"],
        "target_protocol_version": 2,
        "staged_control_digest": digest("staged_control_digest", control),
        "legacy_writer_matrix_digest": "4" * 64,
        "legacy_binary_manifest_digest": "5" * 64,
    }
    record["staged_receipt_digest"] = digest("staged_receipt_digest", record)
    return record


def make_final_receipt(staged):
    record = dict(staged, schema_version="acf.continuation.migration-receipt.v1")
    record["staged_receipt_digest"] = staged["staged_receipt_digest"]
    record["receipt_digest"] = digest("receipt_digest", record)
    record["published_at"] = "2026-10-03T09:00:00Z"
    return record


def make_intent(staged, state="prepared", revision=7, receipt_digest=None):
    intent = {key: value for key, value in staged.items() if key != "staged_receipt_digest"}
    intent.update({
        "schema_version": "acf.continuation.migration.v1",
        "target_protocol_version": 2,
        "source_snapshot_locator": "migration/source-control.json",
        "target_config_locator": "config-v2.json",
        "revision": revision,
        "state": state,
        "staging_prefix": "prepared",
        "staged_receipt_digest": staged["staged_receipt_digest"],
        "legacy_binary_manifest_locator": "migration/legacy-writers.json",
        "receipt_digest": receipt_digest,
        "updated_at": "2026-10-03T09:00:00Z",
        "record_digest": "0" * 64,
    })
    intent["record_digest"] = digest("migration_record_digest", intent)
    return intent


def verify_artifact_chain(snapshot, config):
    assert isinstance(snapshot, dict) and isinstance(config, dict)
    assert snapshot["schema_version"] == "acf.continuation.migration-source-control.v1"
    assert snapshot["source_control_schema_version"] == "acf.continuation.control.v1"
    assert snapshot["source_snapshot_locator"] == "migration/source-control.json"
    assert snapshot["source_control_digest"] == digest("source_control_digest", snapshot)
    assert snapshot["source_snapshot_digest"] == digest("source_snapshot_digest", snapshot)
    source = snapshot["source_control"]
    assert source["schema_version"] == "acf.continuation.control.v1"
    allowed = set(CONFIG_FIELDS) | {"schema_version", "generation"}
    required = allowed - {"generation", "work_selection_mode", "heartbeat_interval_minutes", "stale_after_minutes", "timing_profile"}
    assert set(source) <= allowed and required <= set(source)
    descriptor = mapping_descriptor()
    assert config["mapping_version"] == descriptor["mapping_version"]
    assert config["mapping_digest"] == digest("mapping_digest", descriptor)
    expected_values = mapped_values(source, descriptor)
    actual_values = {field: config[field] for field in CONFIG_FIELDS}
    assert actual_values == expected_values
    assert config["migration_id"] == snapshot["migration_id"]
    assert config["task_instance_id"] == snapshot["task_instance_id"]
    assert config["source_snapshot_digest"] == snapshot["source_snapshot_digest"]
    assert config["source_snapshot_locator"] == snapshot["source_snapshot_locator"]
    assert config["source_control_digest"] == snapshot["source_control_digest"]
    source_projection = digest("source_config_projection_digest", effective_config(source, descriptor))
    target_projection = digest("target_config_digest", actual_values)
    assert config["source_config_projection_digest"] == source_projection
    assert config["target_config_digest"] == target_projection == source_projection
    assert config["config_locator"] == "config-v2.json"
    assert (config["config_state"], config["revision"]) in (("staged", 1), ("enabled", 2))
    assert config["record_digest"] == digest("config_record_digest", config)
    return expected_values


def verify_generation_mapping(snapshot, control):
    assert control["preserved_generation"] == mapped_runtime_values(snapshot["source_control"])["preserved_generation"]
    assert control["record_digest"] == digest("control_record_digest", control)


def immutable_create_if_absent(existing, proposed, digest_kind, identity_fields):
    """Model exclusive create followed by exact durable reread or read-only reuse."""
    digest_field = "record_digest" if digest_kind.endswith("_record_digest") else digest_kind
    assert proposed[digest_field] == digest(digest_kind, proposed)
    if existing is None:
        return "create_new_verified", copy.deepcopy(proposed)
    assert all(existing[field] == proposed[field] for field in identity_fields)
    assert existing[digest_field] == digest(digest_kind, existing)
    assert canonical(existing) == canonical(proposed)
    return "reuse_original_bytes", existing


def records_for_vectors():
    snapshot = make_snapshot()
    config = make_config(snapshot)
    control = make_control(snapshot, config)
    staged = make_staged_receipt(snapshot, config, control)
    final = make_final_receipt(staged)
    intent = make_intent(staged)
    return {
        "source_control_digest": snapshot,
        "source_snapshot_digest": snapshot,
        "source_config_projection_digest": effective_config(snapshot["source_control"]),
        "mapping_digest": mapping_descriptor(),
        "target_config_digest": config,
        "staged_control_digest": control,
        "staged_receipt_digest": staged,
        "receipt_digest": final,
        "control_record_digest": control,
        "config_record_digest": config,
        "migration_record_digest": intent,
    }


def vectors():
    records = records_for_vectors()
    return {
        kind: {
            "domain": SPECS[kind]["domain"],
            "payload": {field: record[field] for field in SPECS[kind]["fields"]},
            "canonical_utf8": canonical({field: record[field] for field in SPECS[kind]["fields"]}),
            "sha256": digest(kind, record),
        }
        for kind, record in records.items()
    }


def assert_no_cycle(specs):
    aliases = {"migration_receipt_digest": "receipt_digest"}
    graph = {name: [aliases.get(field, field) for field in spec["fields"]
                    if aliases.get(field, field) in specs] for name, spec in specs.items()}

    def walk(name, trail):
        assert name not in trail, f"migration digest cycle: {trail + [name]}"
        for child in graph[name]:
            walk(child, trail + [name])
    for name in graph:
        walk(name, [])


def assert_prefix(prefix, state, snapshot_digest, config_digest, control_digest, staged_digest, final_digest):
    assert prefix in EARLY + ["prepared"]
    assert final_digest is None
    index = EARLY.index(prefix) if prefix in EARLY else len(EARLY)
    assert state in (("needs_recovery", "needs_review") if prefix in EARLY else ("prepared", "needs_review"))
    assert bool(snapshot_digest) == (index >= 3)
    assert bool(config_digest) == (index >= 4)
    assert bool(control_digest) == (index >= 5)
    assert bool(staged_digest) == (index >= 6)


def snapshot(control, intent, config, source_snapshot, receipt):
    return {
        "control": {key: control[key] for key in CAS_FIELDS["control"]},
        "intent (migration)": {key: intent[key] for key in CAS_FIELDS["intent (migration)"]},
        "config": {key: config[key] for key in CAS_FIELDS["config"]},
        "source snapshot": {key: source_snapshot[key] for key in CAS_FIELDS["source snapshot"]},
        "receipt": None if receipt is None else {key: receipt[key] for key in
            ["schema_version", "migration_id", "task_instance_id", "receipt_digest"]},
    }


def assert_m3_expected(expected, control, intent, config, source_snapshot, receipt):
    assert snapshot(control, intent, config, source_snapshot, receipt) == expected
    assert control["record_digest"] == digest("control_record_digest", control)
    assert intent["record_digest"] == digest("migration_record_digest", intent)
    assert control["migration_id"] == intent["migration_id"] == config["migration_id"] == source_snapshot["migration_id"]
    assert control["task_instance_id"] == intent["task_instance_id"] == config["task_instance_id"] == source_snapshot["task_instance_id"]
    assert intent["staging_prefix"] == "prepared"
    mapped = verify_artifact_chain(source_snapshot, config)
    assert control["source_snapshot_digest"] == intent["source_snapshot_digest"] == config["source_snapshot_digest"] == source_snapshot["source_snapshot_digest"]
    assert control["source_snapshot_locator"] == intent["source_snapshot_locator"] == config["source_snapshot_locator"] == source_snapshot["source_snapshot_locator"]
    verify_generation_mapping(source_snapshot, control)
    assert control["target_config_digest"] == intent["target_config_digest"] == config["target_config_digest"]
    assert control["target_config_locator"] == intent["target_config_locator"] == config["config_locator"]
    assert intent["source_control_digest"] == config["source_control_digest"] == source_snapshot["source_control_digest"]
    assert intent["source_config_projection_digest"] == config["source_config_projection_digest"] == digest("source_config_projection_digest", effective_config(source_snapshot["source_control"]))
    assert intent["mapping_version"] == config["mapping_version"] == 1
    assert intent["mapping_digest"] == config["mapping_digest"] == digest("mapping_digest", mapping_descriptor())
    assert mapped == {field: config[field] for field in CONFIG_FIELDS}
    if control["migration_state"] == "activating":
        assert intent["state"] in ("prepared", "activating")
        assert control["migration_receipt_digest"] is None
        if intent["state"] == "prepared":
            assert intent["receipt_digest"] is None
            assert config["config_state"] == "staged" and config["revision"] == 1
            assert receipt is None
        if intent["receipt_digest"] is not None:
            assert receipt is not None and intent["receipt_digest"] == receipt["receipt_digest"]
    else:
        assert control["migration_state"] == "enabled" and intent["state"] in ("activating", "enabled")
        assert config["config_state"] == "enabled" and config["revision"] == 2
        assert receipt is not None
        assert control["migration_receipt_digest"] == intent["receipt_digest"] == receipt["receipt_digest"]
    if config["config_state"] == "enabled":
        assert intent["receipt_digest"] is not None and receipt is not None
        assert intent["receipt_digest"] == receipt["receipt_digest"]
    if receipt is not None:
        assert receipt["migration_id"] == intent["migration_id"]
        assert receipt["task_instance_id"] == intent["task_instance_id"]
        assert receipt["source_snapshot_digest"] == source_snapshot["source_snapshot_digest"]
        assert receipt["source_snapshot_locator"] == source_snapshot["source_snapshot_locator"]
        assert receipt["target_config_digest"] == config["target_config_digest"]
        assert receipt["target_config_locator"] == config["config_locator"]
        assert receipt["source_control_digest"] == source_snapshot["source_control_digest"]
        assert receipt["mapping_digest"] == config["mapping_digest"]
        assert receipt["receipt_digest"] == digest("receipt_digest", receipt)


def m3_complete_from_authorities(control, intent, config, source_snapshot, receipt=None):
    """Pure recovery oracle: deliberately accepts no live-v1 control input."""
    verify_artifact_chain(source_snapshot, config)
    assert intent["staging_prefix"] == "prepared"
    if intent["state"] == "prepared":
        assert control["migration_state"] == "activating" and config["config_state"] == "staged"
        intent.update(state="activating", revision=intent["revision"] + 1)
        intent["record_digest"] = digest("migration_record_digest", intent)
    if receipt is None:
        staged = make_staged_receipt(source_snapshot, config, control)
        receipt = make_final_receipt(staged)
    else:
        assert receipt["receipt_digest"] == digest("receipt_digest", receipt)
    if intent["receipt_digest"] is None:
        intent.update(receipt_digest=receipt["receipt_digest"], revision=intent["revision"] + 1)
        intent["record_digest"] = digest("migration_record_digest", intent)
    else:
        assert intent["receipt_digest"] == receipt["receipt_digest"]
    if config["config_state"] == "staged":
        config.update(config_state="enabled", revision=2)
        config["record_digest"] = digest("config_record_digest", config)
    if control["migration_state"] == "activating":
        control.update(migration_state="enabled", migration_receipt_digest=receipt["receipt_digest"], revision=2)
        control["record_digest"] = digest("control_record_digest", control)
    if intent["state"] == "activating":
        intent.update(state="enabled", revision=intent["revision"] + 1)
        intent["record_digest"] = digest("migration_record_digest", intent)
    assert_m3_expected(snapshot(control, intent, config, source_snapshot, receipt), control, intent, config, source_snapshot, receipt)
    return control, intent, config, source_snapshot, receipt


def completion_fixture():
    source_snapshot = make_snapshot()
    config = make_config(source_snapshot)
    control = make_control(source_snapshot, config)
    staged = make_staged_receipt(source_snapshot, config, control)
    receipt = make_final_receipt(staged)
    intent = make_intent(staged)
    return control, intent, config, source_snapshot, receipt


def m2_replace(current_v1, source_snapshot, config, prepared_intent):
    verify_artifact_chain(source_snapshot, config)
    assert prepared_intent["state"] == "prepared" and prepared_intent["staging_prefix"] == "prepared"
    assert canonical(current_v1) == canonical(source_snapshot["source_control"])
    control = make_control(source_snapshot, config, state="activating", revision=1, receipt_digest=None)
    return control  # Simulated kill before intent prepared→activating CAS; no runtime write is performed.


def baseline_negative_controls(ref):
    global BASELINE
    BASELINE = ref
    catalog = read(BASE + "Schema_Catalog.md")
    old_formula = "canonical({task_instance_id,lease_id,generation})"
    assert old_formula in catalog and "kind=\"finalize-handoff\"" not in catalog.split("| finalize_scope_id |", 1)[1].splitlines()[0]
    migration = schema("migration")
    control = schema("control-v2")
    staged_receipt = schema("migration-staged-receipt")
    final_receipt = schema("migration-receipt")
    protocol_text = protocol()
    assert "source_snapshot_digest" not in migration["properties"]
    assert "target_config_digest" not in control["properties"]
    assert "source_snapshot_digest" not in staged_receipt["properties"]
    assert "target_config_digest" not in final_receipt["properties"]
    assert "source_snapshot_published" not in protocol_text and "config_staged" not in protocol_text
    print("DETECTED baseline scope projection omits fixed kind=finalize-handoff")
    print("DETECTED baseline migration/control/receipt schemas omit snapshot and v2 config bindings")
    print("DETECTED baseline M1/M2 protocol publishes control before durable source snapshot/config")


class MigrationContractRegression(unittest.TestCase):
    def test_h1_protocol_every_normal_early_prefix(self):
        text = protocol()
        header = "| staging_prefix | 正常 migration.state | source_snapshot_digest | target_config_digest | staged_control_digest | staged_receipt_digest | receipt_digest / authority |"
        rows = table_rows(text, header)
        expected = []
        for i, prefix in enumerate(EARLY):
            expected.append([prefix, "needs_recovery", "verified digest" if i >= 3 else "null",
                "verified digest" if i >= 4 else "null", "verified digest" if i >= 5 else "null",
                "verified digest" if i >= 6 else "null", "null；v1"])
        expected.append(["prepared", "prepared", "verified digest", "verified digest", "verified digest", "verified digest", "null；v1"])
        self.assertEqual(rows, expected)
        for clause in (
            "exclusive create 写入完整 canonical bytes",
            "durable flush 后重读并校验 schema/identity/locator/projection/self-digest",
            "只读复用原 bytes",
            "immutable artifact 都进入 needs_review，零覆盖",
            "零覆盖、零 prefix 推进",
            "config 已 enabled/revision≠1",
        ):
            self.assertIn(clause, text)
        truth_rows = table_rows(text, "| durable observation | required interpretation / action |")
        self.assertIn(["v1 control；source snapshot/config 缺失，当前 v1 digest 仍匹配 intent",
                       "needs_recovery；同 identity create-if-absent 确定性重建 missing artifact 并重读验证；不匹配或无法证明则 needs_review、零 M2"], truth_rows)
        self.assertIn(["v1 control；prepared intent；任一已存在的 immutable staged artifact corrupt 或 digest mismatch",
                       "needs_review；零覆盖、零 M2；不得按 missing artifact 重建或生成新 identity"], truth_rows)
        contract = read(BASE + "Test_Contract.md")
        self.assertIn("v1 + prepared + staged immutable artifact already corrupt or digest-mismatched: needs_review", contract)
        self.assertNotIn("v1 + prepared + staged corrupt：needs_recovery", contract)

    def test_h1_schema_prefix_constraints_and_recovery_states(self):
        migration = schema("migration")
        p = lambda **fields: {"properties": fields}
        digest_ref = {"$ref": "common.schema.json#/$defs/digest"}
        null_schema = {"type": "null"}
        early_clause = next(c for c in migration["allOf"] if c["if"].get("properties", {}).get("staging_prefix", {}).get("enum") == EARLY)
        self.assertEqual(early_clause["then"]["properties"]["state"], {"enum": ["needs_recovery", "needs_review"]})
        self.assertEqual(early_clause["then"]["properties"]["receipt_digest"], {"type": "null"})
        for prefix, expected in (
            ("intent_published", (null_schema, null_schema, null_schema, null_schema)),
            ("task_identity_published", (null_schema, null_schema, null_schema, null_schema)),
            ("protocol_dirs_published", (null_schema, null_schema, null_schema, null_schema)),
            ("source_snapshot_published", (digest_ref, null_schema, null_schema, null_schema)),
            ("config_staged", (digest_ref, digest_ref, null_schema, null_schema)),
            ("control_staged", (digest_ref, digest_ref, digest_ref, null_schema)),
            ("receipt_staged", (digest_ref, digest_ref, digest_ref, digest_ref)),
            ("prepared", (digest_ref, digest_ref, digest_ref, digest_ref)),
        ):
            if prefix in EARLY[:3]:
                clause = next(c for c in migration["allOf"]
                              if c["if"].get("properties", {}).get("staging_prefix", {}).get("enum") == EARLY[:3])
            elif prefix in ("receipt_staged", "prepared"):
                clause = next(c for c in migration["allOf"]
                              if c["if"].get("properties", {}).get("staging_prefix", {}).get("enum") == ["receipt_staged", "prepared"])
            else:
                clause = next(c for c in migration["allOf"]
                              if c["if"].get("properties", {}).get("staging_prefix", {}).get("const") == prefix)
            actual = clause["then"]["properties"]
            for field, value in zip(("source_snapshot_digest", "target_config_digest", "staged_control_digest", "staged_receipt_digest"), expected):
                self.assertEqual(actual[field], value, (prefix, field))
        prepared_clause = next(c for c in migration["allOf"] if c["if"].get("properties", {}).get("state", {}).get("enum") == ["prepared", "activating", "enabled"])
        self.assertEqual(prepared_clause["then"]["properties"]["staging_prefix"], {"const": "prepared"})
        self.assertEqual(migration["properties"]["source_snapshot_locator"], {"const": "migration/source-control.json"})
        self.assertEqual(migration["properties"]["target_config_locator"], {"const": "config-v2.json"})
        for i, prefix in enumerate(EARLY):
            snapshot_digest = "a" * 64 if i >= 3 else None
            config_digest = "b" * 64 if i >= 4 else None
            control_digest = "c" * 64 if i >= 5 else None
            staged_digest = "d" * 64 if i >= 6 else None
            assert_prefix(prefix, "needs_recovery", snapshot_digest, config_digest, control_digest, staged_digest, None)
            assert_prefix(prefix, "needs_review", snapshot_digest, config_digest, control_digest, staged_digest, None)
            for invalid_state in ("prepared", "activating", "enabled"):
                with self.subTest(prefix=prefix, state=invalid_state), self.assertRaises(AssertionError):
                    assert_prefix(prefix, invalid_state, snapshot_digest, config_digest, control_digest, staged_digest, None)
            with self.assertRaises(AssertionError):
                assert_prefix(prefix, "needs_recovery", snapshot_digest, config_digest, control_digest, staged_digest, "e" * 64)

    def test_h2_exact_catalog_projections_match_typed_schemas(self):
        catalog_specs = documented_specs(read(BASE + "Schema_Catalog.md"))
        self.assertEqual(catalog_specs, SPECS)
        full_records = {
            "source_control_digest": ("migration-source-control", "fields", "excluded"),
            "source_snapshot_digest": ("migration-source-control", "fields", "excluded"),
            "mapping_digest": ("migration-mapping", "fields", "excluded"),
            "staged_control_digest": ("control-v2", "fields", "excluded"),
            "staged_receipt_digest": ("migration-staged-receipt", "fields", "excluded"),
            "receipt_digest": ("migration-receipt", "fields", "excluded"),
            "control_record_digest": ("control-v2", "fields", "excluded"),
            "config_record_digest": ("migration-config-v2", "fields", "excluded"),
            "migration_record_digest": ("migration", "fields", "excluded"),
        }
        for kind, (name, fields_key, excluded_key) in full_records.items():
            with self.subTest(kind=kind):
                record = schema(name)
                expected_fields = SPECS[kind][fields_key] + SPECS[kind][excluded_key]
                self.assertEqual(set(expected_fields), set(record["properties"]))
                self.assertEqual(set(expected_fields), set(record["required"]))
                self.assertFalse(record["additionalProperties"])
                self.assertEqual(len(expected_fields), len(set(expected_fields)))
        source_control = schema("migration-source-control")["$defs"]["control_v1"]
        self.assertEqual(set(CONFIG_FIELDS + SPECS["source_config_projection_digest"]["source_excluded"] + ["generation"]), set(source_control["properties"]))
        for optional in ("generation", "work_selection_mode", "heartbeat_interval_minutes", "stale_after_minutes", "timing_profile"):
            self.assertNotIn(optional, source_control["required"])
        self.assertIn({"enum": ["standard", "long-running", "custom", "legacy"]}, source_control["properties"]["timing_profile"]["anyOf"])
        timing_any_of = source_control["properties"]["timing_profile"]["anyOf"]
        self.assertIn({"const": False}, timing_any_of)
        self.assertIn({"type": "integer", "const": 0}, timing_any_of)
        self.assertTrue(any(item.get("type") == "string" and "\\u001c" in item.get("pattern", "")
                            for item in timing_any_of))
        target_config = schema("migration-config-v2")
        target_spec = SPECS["target_config_digest"]
        self.assertEqual(set(target_spec["fields"] + target_spec["target_excluded"]), set(target_config["properties"]))
        self.assertEqual(set(target_spec["fields"] + target_spec["target_excluded"]), set(target_config["required"]))
        self.assertEqual(target_config["properties"]["timing_profile"]["enum"], ["standard", "long-running", "custom", "legacy"])
        self.assertEqual(schema("migration-config-v2")["properties"]["config_state"]["enum"], ["staged", "enabled"])
        self.assertEqual(schema("migration-config-v2")["allOf"], [
            {"if": {"properties": {"config_state": {"const": "staged"}}}, "then": {"properties": {"revision": {"const": 1}}}},
            {"if": {"properties": {"config_state": {"const": "enabled"}}}, "then": {"properties": {"revision": {"const": 2}}}},
        ])
        self.assertIn("preserved_generation", schema("control-v2")["required"])
        self.assertEqual(schema("control-v2")["properties"]["preserved_generation"], {"type": "integer", "minimum": 0})
        mapping_schema = schema("migration-mapping")["properties"]
        self.assertEqual(mapping_schema["runtime_field_mappings"]["const"], RUNTIME_FIELD_MAPPINGS)
        self.assertEqual(mapping_schema["default_rules"]["const"], DEFAULT_RULES)

    def test_h2_golden_canonical_bytes_hash_and_receipt_derivation(self):
        pinned = json.loads(read(BASE + "validation/migration_golden_vectors.json", current=True))
        self.assertEqual(pinned, vectors())
        for kind, vector in pinned.items():
            self.assertEqual(canonical({field: vector["payload"][field] for field in SPECS[kind]["fields"]}), vector["canonical_utf8"])
            actual = hashlib.sha256(vector["domain"].encode("ascii") + b"\0" + vector["canonical_utf8"].encode("utf-8")).hexdigest()
            self.assertEqual(actual, vector["sha256"])
        self.assertEqual(pinned["source_snapshot_digest"]["payload"]["source_control_digest"], pinned["source_control_digest"]["sha256"])
        self.assertEqual(pinned["mapping_digest"]["payload"], mapping_descriptor())
        self.assertEqual(pinned["source_config_projection_digest"]["sha256"], pinned["target_config_digest"]["sha256"])
        staged, final = pinned["staged_receipt_digest"], pinned["receipt_digest"]
        self.assertEqual(final["payload"]["staged_receipt_digest"], staged["sha256"])
        for field in RECEIPT_FIELDS[1:]:
            self.assertEqual(staged["payload"][field], final["payload"][field])
        self.assertNotEqual(staged["payload"]["schema_version"], final["payload"]["schema_version"])
        self.assertNotEqual(staged["sha256"], final["sha256"])

    def test_h2_digest_dag_acyclic_and_mutations_rejected(self):
        specs = documented_specs(read(BASE + "Schema_Catalog.md"))
        assert_no_cycle(specs)
        for kind, field in (("staged_receipt_digest", "staged_receipt_digest"), ("receipt_digest", "receipt_digest"),
                            ("staged_control_digest", "migration_receipt_digest"), ("source_snapshot_digest", "source_snapshot_digest")):
            broken = copy.deepcopy(specs)
            broken[kind]["fields"].append(field)
            with self.assertRaises(AssertionError):
                assert_no_cycle(broken)
        control, intent, config, source_snapshot, receipt = completion_fixture()
        original = digest("staged_control_digest", control)
        control.update(migration_receipt_digest=receipt["receipt_digest"], migration_state="enabled", revision=2)
        self.assertEqual(digest("staged_control_digest", control), original)
        self.assertNotEqual(digest("control_record_digest", control), control["record_digest"])
        changed_receipt = dict(receipt, published_at="2026-10-04T00:00:00Z")
        self.assertEqual(digest("receipt_digest", changed_receipt), receipt["receipt_digest"])
        changed_receipt["target_config_digest"] = "f" * 64
        self.assertNotEqual(digest("receipt_digest", changed_receipt), receipt["receipt_digest"])

    def test_h3_protocol_fresh_cas_create_if_absent_and_replay(self):
        text = protocol()
        rows = table_rows(text, "| expected record | 精确比较字段 |")
        self.assertEqual(rows[:3], [[key, ", ".join(CAS_FIELDS[key])] for key in ("control", "intent (migration)", "config")])
        self.assertEqual(rows[3], ["source snapshot", ", ".join(CAS_FIELDS["source snapshot"]) + " + verified exact typed source_control payload"])
        self.assertEqual(rows[4], ["receipt", "absent sentinel；或 schema_version, migration_id, task_instance_id, receipt_digest + verified canonical semantic payload"])
        for required in ("同一 state lock 内 fresh compare/CAS", "create-if-absent 发布 immutable migration receipt",
                         "先绑定 intent.receipt_digest=D，再 CAS config staged/revision=1→enabled/revision=2",
                         "然后 CAS control activating→enabled/revision=2，最后 CAS intent enabled",
                         "相同 ID 但异 digest/语义 payload", "零 enable 写", "只读复用原 receipt"):
            self.assertIn(required, text)
        recovery = table_rows(text, "| fresh control / intent / receipt | 同锁唯一动作 |")
        self.assertEqual(len(recovery), 8)
        self.assertIn(["任一 needs_review / 任意 / 任意，或任一 expected mismatch", "零 completion 写；禁止 stale enabled"], recovery)
        self.assertIn(["enabled / enabled / enabled rev2 / matching present", "digest/identity/protocol 全匹配且无 marker 时 already_enabled，零写"], recovery)
        self.assertIn("M3 只从 durable source snapshot/config 验证", text)

    def test_h3_stale_cas_review_identity_and_artifact_drift_rejection(self):
        control, intent, config, source_snapshot, receipt = completion_fixture()
        expected = snapshot(control, intent, config, source_snapshot, None)
        assert_m3_expected(expected, control, intent, config, source_snapshot, None)
        stale_mutations = (
            ("control", "migration_state", "needs_review"), ("intent (migration)", "state", "needs_review"),
            ("intent (migration)", "migration_id", "m-2"), ("config", "revision", 3),
            ("control", "preserved_generation", 42),
            ("intent (migration)", "source_config_projection_digest", "f" * 64),
        )
        for record_name, field, value in stale_mutations:
            c, i, cfg = copy.deepcopy(control), copy.deepcopy(intent), copy.deepcopy(config)
            record = c if record_name == "control" else i if record_name == "intent (migration)" else cfg
            record[field] = value
            record["revision"] += 1
            digest_name = {"control": "control_record_digest", "intent (migration)": "migration_record_digest", "config": "config_record_digest"}[record_name]
            record["record_digest"] = digest(digest_name, record)
            with self.subTest(field=field), self.assertRaises(AssertionError):
                assert_m3_expected(expected, c, i, cfg, source_snapshot, None)
            if value == "needs_review":
                with self.assertRaises(AssertionError):
                    assert_m3_expected(snapshot(c, i, cfg, source_snapshot, None), c, i, cfg, source_snapshot, None)
        corrupt = copy.deepcopy(source_snapshot)
        corrupt["source_control"]["heartbeat_interval_minutes"] += 1
        with self.assertRaises(AssertionError):
            assert_m3_expected(expected, control, intent, config, corrupt, None)
        with self.assertRaises(AssertionError):
            assert_m3_expected(snapshot(control, intent, config, source_snapshot, receipt), control, intent, config, source_snapshot, None)

    def test_h3_create_if_absent_replay_is_read_only_and_payload_exact(self):
        receipt = completion_fixture()[-1]

        def replay_action(existing, proposed):
            if existing is None:
                return "create_if_absent"
            assert existing["migration_id"] == proposed["migration_id"]
            assert existing["task_instance_id"] == proposed["task_instance_id"]
            assert existing["receipt_digest"] == digest("receipt_digest", existing)
            assert existing["receipt_digest"] == proposed["receipt_digest"]
            existing_payload = {field: existing[field] for field in SPECS["receipt_digest"]["fields"]}
            proposed_payload = {field: proposed[field] for field in SPECS["receipt_digest"]["fields"]}
            assert canonical(existing_payload) == canonical(proposed_payload)
            return "reuse_original_bytes"

        self.assertEqual(replay_action(None, receipt), "create_if_absent")
        before = copy.deepcopy(receipt)
        self.assertEqual(replay_action(receipt, dict(receipt, published_at="2026-10-04T00:00:00Z")), "reuse_original_bytes")
        self.assertEqual(receipt, before)
        for field, value in (("target_config_digest", "f" * 64), ("task_instance_id", "t-2"), ("migration_id", "m-2")):
            proposed = dict(receipt)
            proposed[field] = value
            proposed["receipt_digest"] = digest("receipt_digest", proposed)
            with self.subTest(field=field), self.assertRaises(AssertionError):
                replay_action(receipt, proposed)

    def test_h3_completion_prefixes_include_config_and_final_binding(self):
        control, intent, config, source_snapshot, receipt = completion_fixture()
        assert_m3_expected(snapshot(control, intent, config, source_snapshot, None), control, intent, config, source_snapshot, None)
        intent.update(state="activating", revision=intent["revision"] + 1)
        intent["record_digest"] = digest("migration_record_digest", intent)
        assert_m3_expected(snapshot(control, intent, config, source_snapshot, None), control, intent, config, source_snapshot, None)
        assert_m3_expected(snapshot(control, intent, config, source_snapshot, receipt), control, intent, config, source_snapshot, receipt)
        intent.update(receipt_digest=receipt["receipt_digest"], revision=intent["revision"] + 1)
        intent["record_digest"] = digest("migration_record_digest", intent)
        assert_m3_expected(snapshot(control, intent, config, source_snapshot, receipt), control, intent, config, source_snapshot, receipt)
        config.update(config_state="enabled", revision=2)
        config["record_digest"] = digest("config_record_digest", config)
        assert_m3_expected(snapshot(control, intent, config, source_snapshot, receipt), control, intent, config, source_snapshot, receipt)
        control.update(migration_state="enabled", migration_receipt_digest=receipt["receipt_digest"], revision=2)
        control["record_digest"] = digest("control_record_digest", control)
        assert_m3_expected(snapshot(control, intent, config, source_snapshot, receipt), control, intent, config, source_snapshot, receipt)
        intent.update(state="enabled", revision=intent["revision"] + 1)
        intent["record_digest"] = digest("migration_record_digest", intent)
        assert_m3_expected(snapshot(control, intent, config, source_snapshot, receipt), control, intent, config, source_snapshot, receipt)
        invalid = dict(control, migration_receipt_digest="f" * 64)
        invalid["record_digest"] = digest("control_record_digest", invalid)
        with self.assertRaises(AssertionError):
            assert_m3_expected(snapshot(invalid, intent, config, source_snapshot, receipt), invalid, intent, config, source_snapshot, receipt)

    def test_h4_nondefault_mapping_missing_corrupt_drift_omission_and_m2_interrupt(self):
        source = sample_source()
        source.update(workstream_id="WS-custom-41", work_selection_mode="authority_cursor_locked",
                      timing_profile="custom", interval_minutes=37, lease_ttl_minutes=211,
                      renew_interval_minutes=43, heartbeat_interval_minutes=13, stale_after_minutes=89,
                      generation=41)
        source_snapshot = make_snapshot(source, migration_id="mig-custom", task_instance_id="task-instance-custom")
        config = make_config(source_snapshot)
        mapped = verify_artifact_chain(source_snapshot, config)
        self.assertEqual(mapped, {field: source[field] for field in CONFIG_FIELDS})
        self.assertEqual((config["timing_profile"], config["interval_minutes"], config["heartbeat_interval_minutes"]), ("custom", 37, 13))
        control = make_control(source_snapshot, config)
        self.assertEqual(control["preserved_generation"], 41)
        verify_generation_mapping(source_snapshot, control)

        legacy = sample_source()
        legacy["timing_profile"] = "legacy"
        legacy.pop("generation")
        legacy_snapshot = make_snapshot(legacy, migration_id="mig-legacy", task_instance_id="task-legacy")
        legacy_config = make_config(legacy_snapshot)
        fixture_bundle = json.loads(read(BASE + "validation/schema-instances/migration-config-v2.cases.json", current=True))
        mapped_case = next(case for case in fixture_bundle["cases"] if case["name"] == "valid-legacy-timing-profile-mapped-from-v1")
        source_fixture, target_fixture = mapped_case["mapping_source_control"], mapped_case["instance"]
        self.assertEqual(source_fixture["timing_profile"], "legacy")
        self.assertEqual(mapped_values(source_fixture), {field: target_fixture[field] for field in CONFIG_FIELDS})
        self.assertEqual(target_fixture["timing_profile"], "legacy")
        self.assertEqual(digest("source_config_projection_digest", effective_config(source_fixture)), target_fixture["source_config_projection_digest"])
        self.assertEqual(digest("target_config_digest", {field: target_fixture[field] for field in CONFIG_FIELDS}), target_fixture["target_config_digest"])
        self.assertEqual(target_fixture["source_config_projection_digest"], target_fixture["target_config_digest"])
        legacy_control = make_control(legacy_snapshot, legacy_config)
        self.assertEqual(legacy_control["preserved_generation"], 0)
        self.assertNotIn("generation", legacy_snapshot["source_control"])
        verify_artifact_chain(legacy_snapshot, legacy_config)
        verify_generation_mapping(legacy_snapshot, legacy_control)
        for invalid in (-1, True, 1.5):
            invalid_source = dict(legacy, generation=invalid)
            with self.assertRaises(AssertionError):
                mapped_runtime_values(invalid_source)

        for artifact, digest_kind, identity_fields in (
            (source_snapshot, "source_snapshot_digest", ("migration_id", "task_instance_id", "source_snapshot_locator")),
            (config, "config_record_digest", ("migration_id", "task_instance_id", "config_locator")),
        ):
            self.assertEqual(immutable_create_if_absent(None, artifact, digest_kind, identity_fields)[0], "create_new_verified")
            self.assertEqual(immutable_create_if_absent(artifact, artifact, digest_kind, identity_fields)[0], "reuse_original_bytes")
            corrupt_existing = copy.deepcopy(artifact)
            digest_field = "record_digest" if digest_kind.endswith("_record_digest") else digest_kind
            corrupt_existing[digest_field] = "f" * 64
            with self.subTest(artifact=digest_kind, existing="corrupt"), self.assertRaises(AssertionError):
                immutable_create_if_absent(corrupt_existing, artifact, digest_kind, identity_fields)
            changed_existing = copy.deepcopy(artifact)
            if digest_kind == "source_snapshot_digest":
                changed_existing["source_control"]["title"] += " changed"
                changed_existing["source_control_digest"] = digest("source_control_digest", {"source_control": changed_existing["source_control"]})
            else:
                changed_existing["title"] += " changed"
                changed_existing["target_config_digest"] = digest("target_config_digest", {field: changed_existing[field] for field in CONFIG_FIELDS})
            digest_field = "record_digest" if digest_kind.endswith("_record_digest") else digest_kind
            changed_existing[digest_field] = digest(digest_kind, changed_existing)
            with self.subTest(artifact=digest_kind, existing="different-valid-bytes"), self.assertRaises(AssertionError):
                immutable_create_if_absent(changed_existing, artifact, digest_kind, identity_fields)
        prematurely_enabled = make_config(source_snapshot, state="enabled", revision=2)
        with self.assertRaises(AssertionError):
            immutable_create_if_absent(prematurely_enabled, config, "config_record_digest",
                                       ("migration_id", "task_instance_id", "config_locator"))

        defaulted = sample_source()
        for field in ("work_selection_mode", "heartbeat_interval_minutes", "stale_after_minutes", "timing_profile", "generation"):
            defaulted.pop(field, None)
        defaulted_snapshot = make_snapshot(defaulted, migration_id="mig-defaults", task_instance_id="task-defaults")
        defaulted_config = make_config(defaulted_snapshot)
        self.assertTrue(all(field not in defaulted_snapshot["source_control"] for field in
                            ("work_selection_mode", "heartbeat_interval_minutes", "stale_after_minutes", "timing_profile", "generation")))
        self.assertEqual(defaulted_config["work_selection_mode"], "mission_wide")
        self.assertEqual(defaulted_config["heartbeat_interval_minutes"], 10)
        self.assertEqual(defaulted_config["stale_after_minutes"], defaulted["renew_interval_minutes"])
        self.assertEqual(defaulted_config["timing_profile"], "legacy")
        self.assertEqual(make_control(defaulted_snapshot, defaulted_config)["preserved_generation"], 0)
        self.assertEqual(defaulted_config["source_config_projection_digest"],
                         digest("source_config_projection_digest", effective_config(defaulted)))
        self.assertEqual(defaulted_config["source_config_projection_digest"], defaulted_config["target_config_digest"])
        verify_artifact_chain(defaulted_snapshot, defaulted_config)

        standard = sample_source()
        standard.update(interval_minutes=60, lease_ttl_minutes=120, renew_interval_minutes=30)
        for field in ("heartbeat_interval_minutes", "stale_after_minutes", "timing_profile"):
            standard.pop(field, None)
        standard_config = make_config(make_snapshot(standard, migration_id="mig-standard", task_instance_id="task-standard"))
        self.assertEqual((standard_config["heartbeat_interval_minutes"], standard_config["stale_after_minutes"], standard_config["timing_profile"]),
                         (10, 30, "standard"))

        default_intent = make_intent(make_staged_receipt(defaulted_snapshot, defaulted_config,
                                                          make_control(defaulted_snapshot, defaulted_config)))
        after_m2 = m2_replace(defaulted, defaulted_snapshot, defaulted_config, default_intent)
        recovered_defaults = m3_complete_from_authorities(after_m2, default_intent, defaulted_config, defaulted_snapshot)
        self.assertEqual(recovered_defaults[2]["work_selection_mode"], "mission_wide")
        self.assertEqual(recovered_defaults[2]["timing_profile"], "legacy")
        omitted_mapping = mapping_descriptor()
        omitted_mapping["field_mappings"].pop()
        with self.assertRaises(AssertionError):
            mapped_values(source, omitted_mapping)
        corrupt = copy.deepcopy(source_snapshot)
        corrupt["source_control"]["interval_minutes"] += 1
        with self.assertRaises(AssertionError):
            verify_artifact_chain(corrupt, config)
        omitted_config = copy.deepcopy(config)
        del omitted_config["heartbeat_interval_minutes"]
        with self.assertRaises(KeyError):
            verify_artifact_chain(source_snapshot, omitted_config)

        staged = make_staged_receipt(source_snapshot, config, make_control(source_snapshot, config))
        prepared = make_intent(staged, state="prepared", revision=4)
        drifted_source = copy.deepcopy(source)
        drifted_source["heartbeat_interval_minutes"] += 1
        with self.assertRaises(AssertionError):
            m2_replace(drifted_source, source_snapshot, config, prepared)
        with self.assertRaises((AssertionError, TypeError)):
            verify_artifact_chain(None, config)
        with self.assertRaises(AssertionError):
            verify_artifact_chain(source_snapshot, None)

        # M2 interruption after control replacement: intent is still prepared,
        # config and immutable snapshot remain the only source for M3 recovery.
        control = m2_replace(source, source_snapshot, config, prepared)
        self.assertEqual((control["migration_state"], prepared["state"], config["config_state"]),
                         ("activating", "prepared", "staged"))
        self.assertNotIn("source_control", control)
        assert_m3_expected(snapshot(control, prepared, config, source_snapshot, None), control, prepared, config, source_snapshot, None)
        drifted_config = copy.deepcopy(config)
        drifted_config["heartbeat_interval_minutes"] += 1
        drifted_config["target_config_digest"] = digest("target_config_digest", {field: drifted_config[field] for field in CONFIG_FIELDS})
        drifted_config["record_digest"] = digest("config_record_digest", drifted_config)
        with self.assertRaises(AssertionError):
            assert_m3_expected(snapshot(control, prepared, config, source_snapshot, None), control, prepared, drifted_config, source_snapshot, None)
        # The M3 recovery model accepts no live-v1 argument: it finishes from the
        # durable snapshot/config after M2 replaced control-v1.
        recovered = m3_complete_from_authorities(control, prepared, config, source_snapshot)
        self.assertEqual((recovered[0]["migration_state"], recovered[1]["state"], recovered[2]["config_state"]),
                         ("enabled", "enabled", "enabled"))
        self.assertEqual((recovered[0]["revision"], recovered[2]["revision"]), (2, 2))

        absent_snapshot = None
        with self.assertRaises((AssertionError, TypeError)):
            verify_artifact_chain(absent_snapshot, config)
        bad_after_m2 = copy.deepcopy(source_snapshot)
        bad_after_m2["source_snapshot_digest"] = "f" * 64
        with self.assertRaises(AssertionError):
            assert_m3_expected(snapshot(control, prepared, config, source_snapshot, None), control, prepared, config, bad_after_m2, None)

    def test_h4_padded_timing_profile_snapshot_and_mapping_parity(self):
        fixture_bundle = json.loads(read(BASE + "validation/schema-instances/migration-source-control.cases.json", current=True))
        fixture_cases = {case["name"]: case for case in fixture_bundle["cases"]}
        recognized_case = fixture_cases["valid-padded-recognized-timing-profile"]
        unknown_case = fixture_cases["invalid-padded-unknown-timing-profile"]
        self.assertTrue(recognized_case["expected_valid"])
        self.assertFalse(unknown_case["expected_valid"])
        self.assertEqual(recognized_case["instance"]["source_control"]["timing_profile"], "\x1cstandard\x1c")
        self.assertTrue(fixture_cases["valid-loader-false-timing-profile"]["expected_valid"])
        self.assertIs(fixture_cases["valid-loader-false-timing-profile"]["instance"]["source_control"]["timing_profile"], False)
        falsey_fixture_profiles = {
            "valid-loader-false-timing-profile": False,
            "valid-loader-zero-timing-profile": 0,
            "valid-loader-empty-array-timing-profile": [],
            "valid-loader-empty-object-timing-profile": {},
        }
        for case_name, raw_profile in falsey_fixture_profiles.items():
            with self.subTest(schema_fixture=case_name):
                fixture_case = fixture_cases[case_name]
                self.assertTrue(fixture_case["expected_valid"])
                fixture_source = fixture_case["instance"]["source_control"]
                self.assertEqual(fixture_source["timing_profile"], raw_profile)
                self.assertEqual(effective_config(fixture_source)["timing_profile"], "legacy")
        self.assertEqual(unknown_case["instance"]["source_control"]["timing_profile"], "  unsupported  ")

        source = sample_source()
        source["timing_profile"] = "  custom  "
        source_snapshot = make_snapshot(source, migration_id="mig-padded", task_instance_id="task-padded")
        self.assertEqual(source_snapshot["source_control"]["timing_profile"], "  custom  ")
        config = make_config(source_snapshot)
        self.assertEqual(config["timing_profile"], "custom")
        self.assertEqual(config["source_config_projection_digest"], config["target_config_digest"])
        verify_artifact_chain(source_snapshot, config)

        unknown_source = copy.deepcopy(source)
        unknown_source["timing_profile"] = "  unsupported  "
        unknown_snapshot = make_snapshot(unknown_source, migration_id="mig-unknown-profile", task_instance_id="task-unknown-profile")
        self.assertEqual(unknown_snapshot["source_control"]["timing_profile"], "  unsupported  ")
        with self.assertRaises(AssertionError):
            make_config(unknown_snapshot)

        python_ws_source = sample_source()
        python_ws_source["timing_profile"] = "\x1cstandard\x1c"
        python_ws_snapshot = make_snapshot(
            python_ws_source, migration_id="mig-python-ws", task_instance_id="task-python-ws"
        )
        self.assertEqual(python_ws_snapshot["source_control"]["timing_profile"], "\x1cstandard\x1c")
        self.assertEqual(make_config(python_ws_snapshot)["timing_profile"], "standard")

        for falsey_profile in (False, 0, [], {}):
            with self.subTest(falsey_profile=falsey_profile):
                falsey_source = sample_source()
                falsey_source["timing_profile"] = falsey_profile
                falsey_snapshot = make_snapshot(
                    falsey_source, migration_id="mig-falsey", task_instance_id="task-falsey"
                )
                self.assertEqual(falsey_snapshot["source_control"]["timing_profile"], falsey_profile)
                self.assertEqual(make_config(falsey_snapshot)["timing_profile"], "legacy")

    def test_controlled_baseline_mutations_expose_old_prefix_and_replay_gaps(self):
        text = protocol()
        broken = text.replace("| source_snapshot_published | needs_recovery |", "| source_snapshot_published | prepared |")
        self.assertNotEqual(table_rows(broken, "| staging_prefix | 正常 migration.state | source_snapshot_digest | target_config_digest | staged_control_digest | staged_receipt_digest | receipt_digest / authority |"),
                            table_rows(text, "| staging_prefix | 正常 migration.state | source_snapshot_digest | target_config_digest | staged_control_digest | staged_receipt_digest | receipt_digest / authority |"))
        schema_json = schema("operation-result")
        read_only_rules = [r for r in schema_json["allOf"]
                           if r.get("if", {}).get("properties", {}).get("call_disposition", {}).get("enum") == ["queried", "replayed"]
                           and r.get("then", {}).get("properties", {}).get("changed_files", {}).get("maxItems") == 0
                           and r.get("then", {}).get("properties", {}).get("runtime_changed_files", {}).get("maxItems") == 0]
        self.assertEqual(len(read_only_rules), 1)
        broken_schema = copy.deepcopy(schema_json)
        broken_schema["allOf"].remove(read_only_rules[0])
        self.assertFalse(any(r.get("then", {}).get("properties", {}).get("changed_files", {}).get("maxItems") == 0
                             and r.get("then", {}).get("properties", {}).get("runtime_changed_files", {}).get("maxItems") == 0
                             for r in broken_schema["allOf"]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-ref")
    parser.add_argument("--negative-controls", action="store_true", help="检测指定 Git 对象中的旧迁移合同特征")
    parser.add_argument("--print-vectors", action="store_true", help="只读打印固定 typed migration vectors")
    args = parser.parse_args()
    BASELINE = args.baseline_ref
    if args.negative_controls:
        if not args.baseline_ref:
            parser.error("--negative-controls requires --baseline-ref")
        baseline_negative_controls(args.baseline_ref)
        raise SystemExit(0)
    if args.print_vectors:
        print(json.dumps(vectors(), ensure_ascii=False, indent=2))
    else:
        print("Bounded static migration contract; NOT Draft 2020-12 instance validation / Phase B", flush=True)
        unittest.main(argv=[__file__], verbosity=2)
