"""H1-H3 有界 stdlib 合同断言；不是 Schema 引擎或 Phase B migration 实现。

--baseline-ref 只读 git show；固定 fixture/oracle 不写运行态或执行 migration。
canonical helper 仅适用于本脚本的 flat ASCII string/integer/null 向量。
"""
import argparse
import copy
import hashlib
import json
from pathlib import Path
import re
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[5]
BASE = "docs/ai/reference/continuation-finalize/"
BASELINE = None
EARLY = ["intent_published", "task_identity_published", "protocol_dirs_published",
         "control_staged", "receipt_staged"]
RECEIPT_FIELDS = ["schema_version", "migration_id", "task_instance_id", "source_control_digest",
    "source_control_schema_version", "source_config_projection_digest", "mapping_version",
    "mapping_digest", "target_protocol_version", "staged_control_digest",
    "legacy_writer_matrix_digest", "legacy_binary_manifest_digest"]
SPECS = {
    "staged_control_digest": {
        "domain": "acf.finalize.migration-staged-control.v1",
        "fields": ["schema_version", "protocol_version", "task_instance_id", "migration_id"],
        "excluded": ["migration_state", "migration_receipt_digest", "revision", "record_digest", "updated_at"]},
    "staged_receipt_digest": {
        "domain": "acf.finalize.migration-staged-receipt.v1", "fields": RECEIPT_FIELDS,
        "excluded": ["staged_receipt_digest", "published_at"]},
    "receipt_digest": {
        "domain": "acf.finalize.migration-receipt.v1", "fields": RECEIPT_FIELDS + ["staged_receipt_digest"],
        "excluded": ["receipt_digest", "published_at"]},
    "control_record_digest": {
        "domain": "acf.finalize.control-v2.v1",
        "fields": ["schema_version", "protocol_version", "task_instance_id", "migration_state",
                   "migration_id", "migration_receipt_digest", "revision"],
        "excluded": ["record_digest", "updated_at"]},
    "migration_record_digest": {
        "domain": "acf.finalize.migration.v1",
        "fields": ["schema_version", "migration_id", "task_instance_id", "source_control_digest",
            "source_control_schema_version", "source_config_projection_digest", "mapping_version",
            "mapping_digest", "target_protocol_version", "revision", "state", "staging_prefix",
            "staged_control_digest", "staged_receipt_digest", "legacy_writer_matrix_digest",
            "legacy_binary_manifest_digest", "legacy_binary_manifest_locator", "receipt_digest"],
        "excluded": ["record_digest", "updated_at"]},
}
CAS_FIELDS = {
    "control": ["schema_version", "protocol_version", "migration_id", "task_instance_id",
                "migration_state", "migration_receipt_digest", "revision", "record_digest"],
    "intent (migration)": ["schema_version", "migration_id", "task_instance_id", "state",
                           "staging_prefix", "receipt_digest", "revision", "record_digest"],
}


def read(relative, current=False):
    if BASELINE and not current:
        result = subprocess.run(["git.exe", "show", f"{BASELINE}:{relative}"], cwd=ROOT,
                                capture_output=True)
        assert result.returncode == 0, f"missing contract artifact at baseline: {relative}"
        return result.stdout.decode("utf-8")
    return (ROOT / relative).read_text(encoding="utf-8")


def schema(name):
    return json.loads(read(BASE + "schemas/" + name + ".schema.json"))


def protocol():
    return read(BASE + "Protocol_State_Machine.md").split("## 9. Migration v1→v2", 1)[1].split("## 10.", 1)[0]


def documented_specs(text):
    assert "<!-- MIGRATION:DIGEST-PROJECTIONS:START -->" in text, "H2: exact migration projections missing"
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


def canonical_flat(payload):
    for value in payload.values():
        assert value is None or type(value) is int or isinstance(value, str)
        if isinstance(value, str):
            assert value.isascii() and all(32 <= ord(c) <= 126 for c in value)
    return json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def digest(kind, record):
    spec = SPECS[kind]
    payload = {field: record[field] for field in spec["fields"]}
    return hashlib.sha256(spec["domain"].encode("ascii") + b"\0" + canonical_flat(payload)).hexdigest()


def vectors():
    control = {"schema_version": "acf.continuation.control.v2", "protocol_version": 2,
               "migration_id": "m-1", "task_instance_id": "t-1"}
    staged = {"schema_version": "acf.continuation.migration-staged-receipt.v1",
        "migration_id": "m-1", "task_instance_id": "t-1", "source_control_digest": "1" * 64,
        "source_control_schema_version": "acf.continuation.control.v1",
        "source_config_projection_digest": "2" * 64, "mapping_version": 1,
        "mapping_digest": "3" * 64, "target_protocol_version": 2,
        "staged_control_digest": digest("staged_control_digest", control),
        "legacy_writer_matrix_digest": "4" * 64, "legacy_binary_manifest_digest": "5" * 64}
    final = dict(staged, schema_version="acf.continuation.migration-receipt.v1",
                 staged_receipt_digest=digest("staged_receipt_digest", staged))
    return {kind: {"domain": SPECS[kind]["domain"], "payload": record,
                   "canonical_utf8": canonical_flat(record).decode("utf-8"), "sha256": digest(kind, record)}
            for kind, record in (("staged_control_digest", control), ("staged_receipt_digest", staged),
                                 ("receipt_digest", final))}


def assert_no_cycle(specs):
    # 只检查五个已命名 migration digest 的依赖，不是通用 validator。
    aliases = {"migration_receipt_digest": "receipt_digest"}
    graph = {name: [aliases.get(field, field) for field in spec["fields"]
                   if aliases.get(field, field) in specs] for name, spec in specs.items()}
    def walk(name, trail):
        assert name not in trail, f"migration digest cycle: {trail + [name]}"
        for child in graph[name]:
            walk(child, trail + [name])
    for name in graph:
        walk(name, [])


def assert_prefix(prefix, state, control_digest, staged_digest, final_digest, authority="v1"):
    assert prefix in EARLY + ["prepared"]
    assert authority == "v1" and final_digest is None
    assert state in (("needs_recovery", "needs_review") if prefix in EARLY else ("prepared", "needs_review"))
    assert bool(control_digest) == (prefix in ("control_staged", "receipt_staged", "prepared"))
    assert bool(staged_digest) == (prefix in ("receipt_staged", "prepared"))


def replay_action(existing, proposed):
    if existing is None:
        return "create_new"
    assert existing["migration_id"] == proposed["migration_id"]
    assert existing["task_instance_id"] == proposed["task_instance_id"]
    assert existing["receipt_digest"] == digest("receipt_digest", existing)
    assert existing["receipt_digest"] == proposed["receipt_digest"]
    assert all(existing[key] == proposed[key] for key in SPECS["receipt_digest"]["fields"])
    return "reuse_original_bytes"  # timestamp 不重新写；这里只断言规范，不执行 publish


def snapshot(control, intent, receipt):
    return {
        "control": {key: control[key] for key in CAS_FIELDS["control"]},
        "intent (migration)": {key: intent[key] for key in CAS_FIELDS["intent (migration)"]},
        "receipt": None if receipt is None else {key: receipt[key] for key in
            ["schema_version", "migration_id", "task_instance_id", "receipt_digest"]},
    }


def assert_m3_expected(expected, control, intent, receipt):
    assert snapshot(control, intent, receipt) == expected
    assert control["record_digest"] == digest("control_record_digest", control)
    assert intent["record_digest"] == digest("migration_record_digest", intent)
    assert control["migration_id"] == intent["migration_id"]
    assert control["task_instance_id"] == intent["task_instance_id"]
    assert intent["staging_prefix"] == "prepared"
    if control["migration_state"] == "activating":
        assert intent["state"] in ("prepared", "activating")
        assert control["migration_receipt_digest"] is None
        if intent["state"] == "prepared":
            assert intent["receipt_digest"] is None
        if intent["receipt_digest"] is not None:
            assert receipt is not None and intent["receipt_digest"] == receipt["receipt_digest"]
    else:
        assert control["migration_state"] == "enabled" and intent["state"] in ("activating", "enabled")
        assert receipt is not None
        assert control["migration_receipt_digest"] == intent["receipt_digest"] == receipt["receipt_digest"]
    if receipt is not None:
        assert receipt["migration_id"] == intent["migration_id"]
        assert receipt["task_instance_id"] == intent["task_instance_id"]
        assert receipt["receipt_digest"] == digest("receipt_digest", receipt)


def completion_fixture():
    golden = vectors()
    control = dict(golden["staged_control_digest"]["payload"], migration_state="activating",
                   migration_receipt_digest=None, revision=1, updated_at="2026-10-03T00:00:00Z")
    intent = {key: value for key, value in golden["staged_receipt_digest"]["payload"].items()}
    intent.update(schema_version="acf.continuation.migration.v1", revision=7, state="activating",
        staging_prefix="prepared", staged_receipt_digest=golden["staged_receipt_digest"]["sha256"],
        legacy_binary_manifest_locator="migration/m-1/legacy.json", receipt_digest=None,
        updated_at="2026-10-03T00:00:00Z")
    control["record_digest"] = digest("control_record_digest", control)
    intent["record_digest"] = digest("migration_record_digest", intent)
    receipt = dict(golden["receipt_digest"]["payload"], receipt_digest=golden["receipt_digest"]["sha256"],
                   published_at="2026-10-03T00:00:00Z")
    return control, intent, receipt


class MigrationContractRegression(unittest.TestCase):
    def test_h1_protocol_every_normal_early_prefix(self):
        rows = table_rows(protocol(), "| staging_prefix | 正常 migration.state | staged_control_digest | staged_receipt_digest | receipt_digest / authority |")
        self.assertEqual(rows, [[prefix, "needs_recovery", "verified digest" if i >= 3 else "null",
                               "verified digest" if i >= 4 else "null", "null；v1"]
                               for i, prefix in enumerate(EARLY)] +
                         [["prepared", "prepared", "verified digest", "verified digest", "null；v1"]])

    def test_h1_schema_clause_and_prefix_positive_negative(self):
        clause = {"if": {"properties": {"staging_prefix": {"enum": EARLY}}},
                  "then": {"properties": {"state": {"enum": ["needs_recovery", "needs_review"]}, "receipt_digest": {"type": "null"}}}}
        self.assertIn(clause, schema("migration")["allOf"])
        p = lambda **fields: {"properties": fields}
        digest_ref = {"$ref": "common.schema.json#/$defs/digest"}
        for condition, output in (
            (p(staging_prefix={"enum": EARLY[:3]}), p(staged_control_digest={"type": "null"}, staged_receipt_digest={"type": "null"})),
            (p(staging_prefix={"const": "control_staged"}), p(staged_control_digest=digest_ref, staged_receipt_digest={"type": "null"})),
            (p(staging_prefix={"enum": ["receipt_staged", "prepared"]}), p(staged_control_digest=digest_ref, staged_receipt_digest=digest_ref)),
            (p(state={"enum": ["prepared", "activating", "enabled"]}), p(staging_prefix={"const": "prepared"})),
            (p(state={"const": "prepared"}), p(receipt_digest={"type": "null"})),
            (p(state={"const": "enabled"}), p(receipt_digest=digest_ref)),
        ):
            self.assertIn({"if": condition, "then": output}, schema("migration")["allOf"])
        self.assertIn({"if": p(migration_state={"const": "activating"}), "then": p(migration_receipt_digest={"type": "null"})}, schema("control-v2")["allOf"])
        self.assertIn({"if": p(migration_state={"const": "enabled"}), "then": p(migration_receipt_digest=digest_ref)}, schema("control-v2")["allOf"])
        for i, prefix in enumerate(EARLY):
            control, staged = ("a" * 64 if i >= 3 else None), ("b" * 64 if i >= 4 else None)
            assert_prefix(prefix, "needs_recovery", control, staged, None)
            assert_prefix(prefix, "needs_review", control, staged, None)
            for invalid_state in ("prepared", "activating", "enabled"):
                with self.subTest(prefix=prefix, state=invalid_state), self.assertRaises(AssertionError):
                    assert_prefix(prefix, invalid_state, control, staged, None)
            with self.assertRaises(AssertionError):
                assert_prefix(prefix, "needs_recovery", control, staged, "c" * 64)
            with self.assertRaises(AssertionError):
                assert_prefix(prefix, "needs_recovery", control, staged, None, "v2")
            with self.assertRaises(AssertionError):
                assert_prefix(prefix, "needs_recovery", None if control else "a" * 64, staged, None)

    def test_h2_precise_catalog_projections_and_typed_schemas(self):
        self.assertEqual(documented_specs(read(BASE + "Schema_Catalog.md")), SPECS)
        names = {"staged_control_digest": "control-v2", "staged_receipt_digest": "migration-staged-receipt",
                 "receipt_digest": "migration-receipt", "control_record_digest": "control-v2",
                 "migration_record_digest": "migration"}
        for kind, name in names.items():
            with self.subTest(kind=kind):
                record = schema(name)
                fields = SPECS[kind]["fields"] + SPECS[kind]["excluded"]
                self.assertEqual(set(fields), set(record["required"]))
                self.assertEqual(set(fields), set(record["properties"]))
                self.assertEqual(len(fields), len(set(fields)))
                self.assertFalse(record["additionalProperties"])
        for name in ("control-v2", "migration"):
            self.assertEqual(schema(name)["properties"]["revision"], {"type": "integer", "minimum": 1})
            self.assertEqual(schema(name)["properties"]["record_digest"], {"$ref": "common.schema.json#/$defs/digest"})

    def test_h2_golden_canonical_bytes_hash_and_stage_to_final(self):
        pinned = json.loads(read(BASE + "validation/migration_golden_vectors.json", current=True))
        self.assertEqual(pinned, vectors())
        for kind, vector in pinned.items():
            self.assertEqual(canonical_flat(vector["payload"]), vector["canonical_utf8"].encode("utf-8"))
            actual = hashlib.sha256(vector["domain"].encode("ascii") + b"\0" + vector["canonical_utf8"].encode("utf-8")).hexdigest()
            self.assertEqual(actual, vector["sha256"])
        staged, final = pinned["staged_receipt_digest"], pinned["receipt_digest"]
        self.assertEqual(final["payload"]["staged_receipt_digest"], staged["sha256"])
        for field in RECEIPT_FIELDS[1:]:
            self.assertEqual(staged["payload"][field], final["payload"][field])
        self.assertNotEqual(staged["payload"]["schema_version"], final["payload"]["schema_version"])
        self.assertNotEqual(staged["sha256"], final["sha256"])

    def test_h2_no_self_or_reverse_cycle_and_exclusion(self):
        specs = documented_specs(read(BASE + "Schema_Catalog.md"))
        assert_no_cycle(specs)
        for kind, field in (("staged_receipt_digest", "staged_receipt_digest"),
                            ("receipt_digest", "receipt_digest"),
                            ("staged_control_digest", "migration_receipt_digest")):
            broken = copy.deepcopy(specs)
            broken[kind]["fields"].append(field)
            with self.assertRaises(AssertionError):
                assert_no_cycle(broken)
        control, intent, receipt = completion_fixture()
        original = digest("staged_control_digest", control)
        control.update(migration_receipt_digest=receipt["receipt_digest"], migration_state="enabled", revision=2)
        self.assertEqual(digest("staged_control_digest", control), original)
        self.assertNotEqual(digest("control_record_digest", control), control["record_digest"])
        changed = dict(receipt, published_at="2026-10-04T00:00:00Z")
        self.assertEqual(digest("receipt_digest", changed), receipt["receipt_digest"])
        changed["mapping_digest"] = "f" * 64
        self.assertNotEqual(digest("receipt_digest", changed), receipt["receipt_digest"])

    def test_h3_protocol_fresh_expected_and_publication_contract(self):
        text = protocol()
        rows = table_rows(text, "| expected record | 精确比较字段 |")
        self.assertEqual(rows[:2], [[key, ", ".join(fields)] for key, fields in CAS_FIELDS.items()])
        self.assertEqual(rows[2], ["receipt", "absent sentinel；或 schema_version, migration_id, task_instance_id, receipt_digest + verified canonical semantic payload"])
        for required in ("同一 state lock 内 fresh compare/CAS", "receipt create-if-absent",
                         "先绑定 intent.receipt_digest，再 CAS control enabled，最后 CAS intent enabled",
                         "相同 ID 但异 digest/语义 payload", "stale M3 都不得 enabled",
                         "成功 revision 精确 +1", "只读 replay/reuse 原 record"):
            self.assertIn(required, text)
        recovery = table_rows(text, "| fresh control / intent / receipt | 同锁唯一动作 |")
        self.assertEqual(len(recovery), 7)
        self.assertIn(["任一 needs_review / 任意 / 任意，或任一 expected mismatch", "零 completion 写；禁止 stale enabled"], recovery)
        self.assertIn(["activating或enabled / 任意 / 同 ID 异 digest或payload", "fail closed；零 enable 写，保留 immutable receipt"], recovery)
        self.assertEqual(text.count("| control-v2 activating；matching immutable receipt present |"), 1)

    def test_h3_stale_m3_needs_review_identity_and_aba_rejection(self):
        control, intent, receipt = completion_fixture()
        expected = snapshot(control, intent, None)
        assert_m3_expected(expected, control, intent, None)
        for record_name, field, value in (("control", "migration_state", "needs_review"),
            ("intent", "state", "needs_review"), ("intent", "migration_id", "m-2"),
            ("control", "revision", 3), ("intent", "source_config_projection_digest", "f" * 64)):
            c, i = copy.deepcopy(control), copy.deepcopy(intent)
            record = c if record_name == "control" else i
            record[field] = value
            record["revision"] += 1
            record["record_digest"] = digest("control_record_digest" if record_name == "control" else "migration_record_digest", record)
            with self.subTest(field=field), self.assertRaises(AssertionError):
                assert_m3_expected(expected, c, i, None)
            if value == "needs_review":  # 即使刷新 expected，仍不能自动完成 review
                with self.assertRaises(AssertionError):
                    assert_m3_expected(snapshot(c, i, None), c, i, None)
        with self.assertRaises(AssertionError):
            assert_m3_expected(expected, control, intent, receipt)  # receipt absence snapshot 漂移
        for record_name in ("control", "intent"):
            c, i = copy.deepcopy(control), copy.deepcopy(intent)
            expected_with_receipt = snapshot(c, i, receipt)
            record = c if record_name == "control" else i
            record["migration_state" if record_name == "control" else "state"] = "needs_review"
            record["revision"] += 1
            record["record_digest"] = digest("control_record_digest" if record_name == "control" else "migration_record_digest", record)
            with self.assertRaises(AssertionError):
                assert_m3_expected(expected_with_receipt, c, i, receipt)
            with self.assertRaises(AssertionError):
                assert_m3_expected(snapshot(c, i, receipt), c, i, receipt)

    def test_h3_receipt_replay_and_same_id_different_payload_rejection(self):
        _, _, receipt = completion_fixture()
        self.assertEqual(replay_action(None, receipt), "create_new")
        before = copy.deepcopy(receipt)
        self.assertEqual(replay_action(receipt, dict(receipt, published_at="2026-10-04T00:00:00Z")), "reuse_original_bytes")
        self.assertEqual(receipt, before)
        for field, value in (("mapping_digest", "f" * 64), ("task_instance_id", "t-2"), ("migration_id", "m-2")):
            proposed = dict(receipt)
            proposed[field] = value
            proposed["receipt_digest"] = digest("receipt_digest", proposed)
            with self.subTest(field=field), self.assertRaises(AssertionError):
                replay_action(receipt, proposed)
        forged = dict(receipt, mapping_digest="f" * 64)
        with self.assertRaises(AssertionError):
            replay_action(forged, receipt)

    def test_h3_completion_prefixes_and_three_digest_binding(self):
        control, intent, receipt = completion_fixture()
        for state in ("prepared", "activating"):
            i = dict(intent, state=state)
            i["record_digest"] = digest("migration_record_digest", i)
            assert_m3_expected(snapshot(control, i, receipt), control, i, receipt)
        intent["receipt_digest"] = receipt["receipt_digest"]
        intent["revision"] += 1
        intent["record_digest"] = digest("migration_record_digest", intent)
        control.update(migration_state="enabled", migration_receipt_digest=receipt["receipt_digest"], revision=2)
        control["record_digest"] = digest("control_record_digest", control)
        assert_m3_expected(snapshot(control, intent, receipt), control, intent, receipt)
        intent.update(state="enabled", revision=intent["revision"] + 1)
        intent["record_digest"] = digest("migration_record_digest", intent)
        assert_m3_expected(snapshot(control, intent, receipt), control, intent, receipt)
        invalid = dict(control, migration_receipt_digest="f" * 64)
        invalid["record_digest"] = digest("control_record_digest", invalid)
        with self.assertRaises(AssertionError):
            assert_m3_expected(snapshot(invalid, intent, receipt), invalid, intent, receipt)
        control, intent, receipt = completion_fixture()
        intent["receipt_digest"] = "f" * 64
        intent["record_digest"] = digest("migration_record_digest", intent)
        with self.assertRaises(AssertionError):
            assert_m3_expected(snapshot(control, intent, receipt), control, intent, receipt)

    def test_controlled_mutations_detect_h1_and_h3(self):
        text = protocol()
        broken = text.replace("| intent_published | needs_recovery |", "| intent_published | prepared |")
        self.assertNotEqual(table_rows(broken, "| staging_prefix | 正常 migration.state | staged_control_digest | staged_receipt_digest | receipt_digest / authority |"),
                            table_rows(text, "| staging_prefix | 正常 migration.state | staged_control_digest | staged_receipt_digest | receipt_digest / authority |"))
        broken = text.replace("零 completion 写；禁止 stale enabled", "直接写 enabled")
        self.assertNotIn(["任一 needs_review / 任意 / 任意，或任一 expected mismatch", "零 completion 写；禁止 stale enabled"],
                         table_rows(broken, "| fresh control / intent / receipt | 同锁唯一动作 |"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-ref")
    parser.add_argument("--print-vectors", action="store_true", help="只读输出 fixture vectors；交付 JSON 固定为独立预期")
    args = parser.parse_args()
    BASELINE = args.baseline_ref
    if args.print_vectors:
        print(json.dumps(vectors(), ensure_ascii=False, indent=2))
    else:
        print("Bounded static migration contract; NOT Draft 2020-12 instance validation / Phase B", flush=True)
        unittest.main(argv=[__file__], verbosity=2)
