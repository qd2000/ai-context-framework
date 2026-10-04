"""Whole-Gate findings 1-7 的固定合同回归；stdlib，无 runtime/Schema engine。

--baseline-ref 用 git show 读取历史合同；vectors 始终是当前固定证据。
Canonical helper 仅服务这里的 typed fixtures，不是 Phase B 实现。
"""
import argparse
import base64
import copy
import hashlib
import json
from pathlib import Path
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[5]
BASE = "docs/ai/reference/continuation-finalize/"
BASELINE = None
ROLES = ["state.json", "rounds.json", "workspace.json", "last_run.json", "coordination.json", "lease.json"]
MODES = {
    "preserve_current_workspace_and_release_to_reconciling": ("committed", "released_to_reconciling"),
    "restore_original_before": ("aborted", "resolution_restored_original_before"),
    "apply_explicit_resolution_after": ("committed", "released_to_reconciling"),
}


def read(path, current=False):
    if BASELINE and not current:
        r = subprocess.run(["git.exe", "show", f"{BASELINE}:{path}"], cwd=ROOT, capture_output=True)
        assert r.returncode == 0, f"missing contract: {path}"
        return r.stdout.decode("utf-8")
    return (ROOT / path).read_text(encoding="utf-8")


def schema(name):
    return json.loads(read(BASE + "schemas/" + name + ".schema.json"))


def fixture(name):
    return json.loads(read(BASE + "validation/schema-instances/" + name + ".cases.json", True))["cases"][0]["instance"]


def specs():
    text = read(BASE + "Schema_Catalog.md")
    assert "<!-- CLOSURE:PROJECTIONS:START -->" in text, "exact projections missing"
    return json.loads(text.split("<!-- CLOSURE:PROJECTIONS:START -->", 1)[1].split("```json", 1)[1].split("```", 1)[0])


def canonical(value):
    # Literal six JSON types; no float/coercion/normalization/surrogate support.
    if value is None:
        return "null"
    if type(value) is bool:
        return "true" if value else "false"
    if type(value) is int:
        return str(value)
    if isinstance(value, str):
        out = []
        for c in value:
            assert not 0xD800 <= ord(c) <= 0xDFFF
            out.append('\\"' if c == '"' else '\\\\' if c == '\\' else f"\\u{ord(c):04x}" if ord(c) < 32 else c)
        return '"' + ''.join(out) + '"'
    if isinstance(value, list):
        return '[' + ','.join(canonical(v) for v in value) + ']'
    assert isinstance(value, dict) and all(isinstance(k, str) for k in value)
    return '{' + ','.join(canonical(k) + ':' + canonical(value[k]) for k in sorted(value)) + '}'


def projection(spec, record):
    if "entries_from" in spec:
        return {"schema_version": record["schema_version"], "snapshot_version": record["snapshot_version"], "entries": record[spec["entries_from"]]}
    return {field: record[field] for field in spec["fields"]}


def wire(spec, record):
    return spec["domain"].encode("ascii") + b"\0" + canonical(projection(spec, record)).encode("utf-8")


def digest(spec, record):
    return hashlib.sha256(wire(spec, record)).hexdigest()


def content_digest(data):
    # File leaves use exact bytes, not canonical JSON or a Git object hash.
    return hashlib.sha256(b"acf.finalize.workspace-content.v1\0" + data).hexdigest()


def six_targets(targets):
    assert len(targets) == 6
    assert [(t["ordinal"], t["logical_target"]) for t in targets] == list(enumerate(ROLES))


def canonical_target(target):
    if target["disposition"] == "preserve_current":
        assert (target["before_state"], target["before_digest"]) == (target["after_state"], target["after_digest"])
        assert target["after_blob_locator"] is None
    elif target["disposition"] == "write_after":
        assert target["after_state"] == "present" and target["after_digest"] and target["after_blob_locator"]
    else:
        assert target["disposition"] == "delete_after"
        assert (target["after_state"], target["after_digest"], target["after_blob_locator"]) == ("absent", None, None)


def resolution_after(target):
    if target["disposition"] == "preserve_current":
        assert target["resolution_state"] == "preserve"
        return target["resolution_current_state"], target["resolution_current_digest"]
    if target["disposition"] == "restore_before":
        assert (target["resolution_state"], target["resolution_digest"]) == (target["original_before_state"], target["original_before_digest"])
    else:
        assert target["disposition"] == "apply_resolution_after"
    return target["resolution_state"], target["resolution_digest"]


def resolution_release(targets, facts):
    six_targets(targets)
    assert resolution_after(targets[5])[0] == "absent"
    assert facts["state_status"] == "reconciling"
    assert facts["last_run_outcome"] == "released_to_reconciling"
    assert facts["project_fingerprint_before"] == facts["project_fingerprint_after"]
    assert facts["round_finished"] and facts["coordination_owner_released"]


def request_envelope(value, request_spec):
    payload = value["payload"]
    assert payload["mode"] == "handoff"
    assert "target_disposition" not in payload
    assert set(payload) == set(request_spec["fields"])
    assert base64.b64decode(value["canonical_request_bytes_b64"], validate=True) == canonical(payload).encode("utf-8")
    assert value["request_digest"] == digest(request_spec, payload)
    scope = {k: payload[k] for k in ("task_instance_id", "lease_id", "generation")}
    scope["kind"] = "finalize-handoff"
    operation = {k: payload[k] for k in ("task_instance_id", "lease_id", "generation", "client_request_id")}
    assert value["finalize_scope_id"] == hashlib.sha256(b"acf.finalize.scope.v1\0" + canonical(scope).encode()).hexdigest()
    assert value["operation_id"] == hashlib.sha256(b"acf.finalize.operation.v1\0" + canonical(operation).encode()).hexdigest()


def candidate_without_guard_decision(publication, *, identity_matches, guard_present, receipt_present, all_before):
    """Contract oracle: absence proves abandon only with the complete never-published record."""
    if receipt_present:
        return "recover_same_terminal_operation"
    if (not guard_present and identity_matches and all_before
            and publication["state"] == "not_attempted" and publication["revision"] == 0):
        return "abandoned_before_guard"
    return "needs_review"


def owner_abort_eligible(*, guard_state, plan_kind, commit_started, commit_started_at,
                         capability_valid, all_before, publication_lineage_valid):
    return (guard_state == "prepared" and plan_kind == "original" and not commit_started
            and commit_started_at is None and capability_valid and all_before
            and publication_lineage_valid)


def checkpoint_retirements_valid(checkpoint, *, current_constraints, current_questions):
    retired = checkpoint["supersede_constraints"]
    resolved = checkpoint["resolve_open_questions"]
    return (set(retired) <= set(current_constraints) and set(resolved) <= set(current_questions)
            and (not retired and not resolved or bool(checkpoint["evidence_refs"])))


def legacy_init_force_decision(*, control_version, lookup_complete, artifacts_known, active_transaction, lock_acquired,
                              active_lease=False, unresolved_effect=False, v2_authority_present=False):
    if (control_version not in ("v1", "absent") or not lookup_complete or not artifacts_known
            or active_transaction or active_lease or unresolved_effect or v2_authority_present or not lock_acquired):
        return "refuse_zero_namespace_writes"
    return "legacy_reset_allowed"


def acyclic_resolution_specs(ss):
    nodes = {"resolution_manifest_digest", "resolution_intent_digest", "signature_payload",
             "authority_digest", "resolution_plan_digest", "resolution_package_digest"}
    edges = {n: set(ss[n]["fields"]) & nodes for n in nodes}
    edges["authority_digest"].add("signature_payload")
    active, done = set(), set()
    def visit(n):
        assert n not in active, "resolution digest cycle"
        if n in done:
            return
        active.add(n)
        for child in edges[n]:
            visit(child)
        active.remove(n)
        done.add(n)
    for n in nodes:
        visit(n)


class ClosureRegression(unittest.TestCase):
    def test_19_four_historical_p1_against_actual_v1_source(self):
        if BASELINE:
            self.skipTest("Current-v1 source parity is not a historical-object oracle")
        import four_p1_reverification as p1
        for name in unittest.defaultTestLoader.getTestCaseNames(p1.FourP1Reverification):
            with self.subTest(case=name):
                getattr(p1.FourP1Reverification(name), name)()

    maxDiff = 500
    def test_18_exact_p1_original_abort_and_resolution_reauthorization(self):
        import p1_contract_regression as p1
        previous = p1.c.BASELINE
        p1.c.BASELINE = BASELINE
        try:
            for name in unittest.defaultTestLoader.getTestCaseNames(p1.P1Regression):
                with self.subTest(case=name):
                    getattr(p1.P1Regression(name), name)()
        finally:
            p1.c.BASELINE = previous

    def test_1_unsigned_authority_chain_and_signature_projection(self):
        auth = schema("resolution-authority")
        self.assertNotIn("resolution_plan_digest", auth["properties"], "H1: reverse plan binding creates cycle")
        self.assertIn("resolution_intent_digest", auth["required"])
        ss = specs()
        self.assertNotIn("authority_digest", ss["resolution_intent_digest"]["fields"])
        self.assertNotIn("signature_b64", ss["signature_payload"]["fields"])
        self.assertNotIn("authority_digest", ss["signature_payload"]["fields"])
        self.assertIn("signature_b64", ss["authority_digest"]["fields"])
        self.assertIn("authority_digest", ss["resolution_plan_digest"]["fields"])
        self.assertIn("resolution_plan_digest", ss["resolution_package_digest"]["fields"])
        self.assertIn("active_package_digest", schema("transaction-guard")["required"])
        intent = fixture("resolution-intent")
        authority = fixture("resolution-authority")
        modified = dict(authority, signature_b64="changed", authority_digest="changed")
        self.assertEqual(wire(ss["signature_payload"], authority), wire(ss["signature_payload"], modified))
        modified["resolution_intent_digest"] = "b" * 64
        self.assertNotEqual(wire(ss["signature_payload"], authority), wire(ss["signature_payload"], modified))
        for field in ("authority_digest", "resolution_plan_digest"):
            self.assertNotIn(field, intent)

    def test_2_mixed_resolution_current_images_and_terminal_mapping(self):
        plan_schema = schema("resolution-plan")
        target = plan_schema.get("$defs", {}).get("target", plan_schema["properties"]["targets"].get("items", {}))
        self.assertIn("resolution_current_digest", target.get("required", []), "H2: recovery current-before undefined")
        default = [c for c in plan_schema["allOf"] if c["if"]["properties"]["mode"].get("const") == next(iter(MODES))]
        self.assertEqual(default, [], "default must allow mixed dispositions")
        plan = fixture("resolution-plan")
        six_targets(plan["targets"])
        self.assertGreater(len({t["disposition"] for t in plan["targets"]}), 1)
        after = [resolution_after(t) for t in plan["targets"]]
        self.assertEqual(after[5][0], "absent")
        facts = {"state_status": "reconciling", "last_run_outcome": "released_to_reconciling",
                 "project_fingerprint_before": "wip-digest", "project_fingerprint_after": "wip-digest",
                 "round_finished": True, "coordination_owner_released": True}
        resolution_release(plan["targets"], facts)
        all_preserve = [dict(t, disposition="preserve_current", resolution_state="preserve") for t in plan["targets"]]
        with self.assertRaises(AssertionError):
            resolution_release(all_preserve, facts)
        with self.assertRaises(AssertionError):
            resolution_release(plan["targets"], dict(facts, project_fingerprint_after="overwritten-wip"))
        preserve = copy.deepcopy(plan["targets"][1])
        self.assertEqual(resolution_after(preserve), (preserve["resolution_current_state"], preserve["resolution_current_digest"]))
        bad = dict(preserve, disposition="restore_before", resolution_state="present", resolution_digest="x")
        with self.assertRaises(AssertionError):
            resolution_after(bad)
        target = plan["targets"][0]
        allowed = {(target["resolution_current_state"], target["resolution_current_digest"]), resolution_after(target)}
        self.assertIn((target["resolution_current_state"], target["resolution_current_digest"]), allowed)
        self.assertNotIn(("present", "c" * 64), allowed, "third state must go to review")
        text = read(BASE + "Protocol_State_Machine.md")
        for mode, (terminal, domain) in MODES.items():
            line = next(l for l in text.splitlines() if l.startswith('| ' + mode + ' |'))
            self.assertIn('| ' + terminal + ' | ' + domain + ' |', line)
        for requirement in ("state.status=reconciling", "lease.json absent", "resolution-current before-image", "project WIP 不变"):
            self.assertIn(requirement, text)

    def test_3_exact_business_targets_and_actual_phase_a_mapping(self):
        self.assertEqual(schema("common")["$defs"]["logical_target"].get("enum", []), ROLES, "H3: actual release targets missing")
        source = read("ai_context_framework/commands/continuation.py")
        builder = read("ai_context_framework/continuation_release_atomic.py")
        for key, name in zip(("state", "rounds", "workspace", "receipt", "coordination", "lease"), ROLES):
            self.assertIn(f'"{key}": directory / "{name}"', source)
            self.assertIn(f'"{key}"', builder)
            self.assertIn(f'| {name} | {key} | R/{name} |', read(BASE + "Schema_Catalog.md"))
        targets = fixture("original-plan")["targets"]
        six_targets(targets)
        for invalid in (targets[:-1], [dict(t, logical_target="control.json") if i == 0 else t for i, t in enumerate(targets)], targets + [targets[0]]):
            with self.assertRaises(AssertionError):
                six_targets(invalid)
        self.assertIn("preserve_current", schema("original-plan")["$defs"]["target"]["properties"]["disposition"]["enum"])
        noop = dict(targets[1], before_state="present", after_state="present",
                    before_digest="a" * 64, after_digest="a" * 64,
                    before_blob_locator="transactions/op-1/blobs/before-1")
        for t in targets + [noop]:
            canonical_target(t)
        with self.assertRaises(AssertionError):
            canonical_target(dict(noop, after_digest="b" * 64))

    def test_4_payload_projections_and_workspace_vectors(self):
        self.assertIn("payload", schema("caller-request")["required"], "H4: typed payload/envelope still conflated")
        payload = schema("request-payload")
        self.assertEqual(payload["properties"]["mode"], {"const": "handoff"})
        self.assertNotIn("target_disposition", payload["properties"])
        wire_request = schema("finalize-request-wire")
        self.assertEqual(wire_request["properties"]["mode"], {"const": "handoff"})
        self.assertNotIn("target_disposition", wire_request["properties"])
        checkpoint = schema("checkpoint-payload")
        checkpoint_fields = ["schema_version", "status", "stage", "next_action", "completed", "constraints",
                             "supersede_constraints", "evidence_refs", "open_questions", "resolve_open_questions",
                             "plan_refs", "verification"]
        self.assertEqual(checkpoint["required"], checkpoint_fields)
        self.assertEqual(payload["properties"]["checkpoint"], {"$ref": "checkpoint-payload.schema.json"})
        self.assertEqual(checkpoint["properties"]["status"]["anyOf"][0]["enum"],
                         ["running", "waiting_external", "reconciling"])
        self.assertEqual(checkpoint["properties"]["status"]["anyOf"][1], {"type": "null"})
        self.assertEqual(checkpoint["properties"]["stage"]["anyOf"][1], {"type": "null"})
        self.assertTrue(checkpoint["properties"]["completed"]["$ref"].endswith("#/$defs/text_list"))
        ss = specs()
        self.assertEqual(set(ss["request_digest"]["fields"]), set(payload["required"]))
        self.assertIn("checkpoint", ss["request_digest"]["fields"])
        req = fixture("request-payload")
        wire_req = fixture("finalize-request-wire")
        self.assertNotIn("schema_version", wire_req["checkpoint"])
        normalized_checkpoint = dict(wire_req["checkpoint"])
        normalized_checkpoint["schema_version"] = checkpoint["properties"]["schema_version"]["const"]
        normalized = {
            "schema_version": "acf.continuation.request-payload.v1",
            "task_instance_id": "task-1",
            "task_id": "task-1",
            "client_request_id": wire_req["client_request_id"],
            "lease_id": wire_req["expected_lease_id"],
            "generation": wire_req["expected_generation"],
            "expected_head": wire_req["expected_head"],
            "mode": wire_req["mode"],
            "checkpoint": normalized_checkpoint,
        }
        self.assertEqual(normalized, req)
        envelope = fixture("caller-request")
        request_envelope(envelope, ss["request_digest"])
        request_envelope(dict(envelope, persisted_at="different", request_file_locator="continuation/other.json"), ss["request_digest"])
        with self.assertRaises(AssertionError):
            request_envelope(dict(envelope, canonical_request_bytes_b64="e30="), ss["request_digest"])
        bad = copy.deepcopy(req)
        bad["checkpoint"]["verification"].append("different")
        self.assertNotEqual(digest(ss["request_digest"], req), digest(ss["request_digest"], bad))
        bad = copy.deepcopy(req)
        bad["checkpoint"]["supersede_constraints"].append("retired constraint")
        self.assertNotEqual(digest(ss["request_digest"], req), digest(ss["request_digest"], bad))
        checkpoint_cases = json.loads(read(BASE + "validation/schema-instances/checkpoint-payload.cases.json", True))["cases"]
        self.assertTrue(next(c for c in checkpoint_cases if c["name"] == "valid-complete-checkpoint")["expected_valid"])
        self.assertFalse(next(c for c in checkpoint_cases if c["name"] == "duplicate-list-item")["expected_valid"])
        self.assertTrue(checkpoint_retirements_valid(req["checkpoint"],
                                                     current_constraints=["preserve unrelated work", "old deadline"],
                                                     current_questions=["which runner owns the task?"]))
        self.assertFalse(checkpoint_retirements_valid(req["checkpoint"],
                                                      current_constraints=["preserve unrelated work"],
                                                      current_questions=[]))
        no_evidence = copy.deepcopy(req["checkpoint"])
        no_evidence["evidence_refs"] = []
        self.assertFalse(checkpoint_retirements_valid(no_evidence,
                                                      current_constraints=["preserve unrelated work", "old deadline"],
                                                      current_questions=["which runner owns the task?"]))
        for component in ("index_stage", "tracked_dirty", "untracked", "rename_copy", "symlink", "stat_only", "submodule"):
            s = ss[component + "_digest"]
            self.assertEqual(s["entries_from"], component)
            self.assertEqual(set(s["entry_fields"]), set(schema("workspace-components")["properties"][component]["items"]["required"]))
            good = fixture("workspace-components")
            self.assertEqual(digest(s, good), digest(s, dict(good, sampled_at="changed")))
            changed = copy.deepcopy(good)
            if component == "submodule":
                self.assertEqual(good[component], [])
                self.assertEqual(schema("workspace-components")["properties"][component]["maxItems"], 0)
                # A nonempty legacy observation is digestible, never admissible.
                changed[component].append(dict(path="module", head="1" * 40, index_head="1" * 40, dirty=True))
                self.assertNotEqual(digest(s, good), digest(s, changed))
                continue
            key = next(iter(changed[component][0]))
            changed[component][0][key] = "different"
            self.assertNotEqual(digest(s, good), digest(s, changed))

    def test_5_durable_lookup_authority_and_absence_fail_closed(self):
        text = read(BASE + "Protocol_State_Machine.md")
        self.assertTrue("lookup-authority.schema.json" in text, "H5: snapshot authority undefined")
        record = schema("lookup-authority")
        self.assertTrue({"authority_revision", "record_revision", "pending", "record_digest"} <= set(record["required"]))
        self.assertEqual(record["properties"]["state"]["enum"], ["clean", "publishing", "needs_review"])
        for phrase in ("authority_revision 精确+1", "record_revision+1", "不得重置为零", "state/index lock", "status/find/diagnose 不恢复"):
            self.assertIn(phrase, text)
        def complete(authority, index, records, key):
            assert authority["state"] == "clean" and authority["pending"] is None
            assert index["task_instance_id"] == authority["task_instance_id"]
            assert index["authority_epoch"] == authority["authority_epoch"]
            assert index["coverage_through_authority_revision"] == authority["authority_revision"]
            assert index["completeness"] == "complete"
            assert index["covered_path_start"] <= key <= index["covered_path_end"]
            assert index["entries"] == records
            assert index["coverage_snapshot_digest"] == digest(specs()["coverage_snapshot_digest"], index)
        a = fixture("lookup-authority")
        i = dict(fixture("receipt-index"), coverage_through_authority_revision=0, entries=[])
        i["coverage_snapshot_digest"] = digest(specs()["coverage_snapshot_digest"], i)
        query_key = "operations/" + "4" * 64
        complete(a, i, [], query_key)
        for aa, ii in ((dict(a, state="publishing"), i), (a, dict(i, coverage_through_authority_revision=1)), (a, dict(i, authority_epoch=2)), (a, dict(i, completeness="partial"))):
            with self.assertRaises(AssertionError):
                complete(aa, ii, [], query_key)
        records = [dict(fixture("receipt-index")["entries"][0], entry_type=kind,
                        record_locator="transactions/" + "4" * 64 + "/" + kind + ".json")
                   for kind in ("candidate_package", "transaction_guard")]
        index = dict(i, entries=records)
        index["coverage_snapshot_digest"] = digest(specs()["coverage_snapshot_digest"], index)
        complete(a, index, records, query_key)
        omitted = dict(index, entries=records[1:])
        omitted["coverage_snapshot_digest"] = digest(specs()["coverage_snapshot_digest"], omitted)
        with self.assertRaises(AssertionError):
            complete(a, omitted, records, query_key)

    def test_6_reservation_terminal_gc_crash_prefix_and_accounting(self):
        text = read(BASE + "Protocol_State_Machine.md")
        self.assertTrue("operation_owned→reclaimable" in text, "H6: terminal owned release missing")
        self.assertIn("desired_reservation", schema("reservation-ledger")["properties"]["pending_transition"]["anyOf"][0]["required"])
        for phrase in ("marker 前 durable", "partial blob deletion", "费用才归零", "禁止分配", "仍全额计费", "ledger publishing 的 recovery", "零 business writes", "durable future-GC responsibility record"):
            self.assertIn(phrase, text)

        reservation_schema = schema("reservation")
        ledger_schema = schema("reservation-ledger")
        self.assertIn("operation_owned", reservation_schema["properties"]["state"]["enum"])
        self.assertIn("none", reservation_schema["properties"]["gc_state"]["enum"])
        self.assertIn("reservation_digest", ledger_schema["properties"]["entries"]["items"]["required"])
        reservation = {
            "reservation_id": "reservation-1", "task_instance_id": "task-1", "client_request_id": "request-1",
            "operation_id": "operation-1", "lease_id": "lease-1", "generation": 7, "revision": 3,
            "state": "operation_owned", "reserved_bytes": 100, "resolution_extra_bytes": 25,
            "gc_state": "none", "reservation_digest": "r" * 64,
        }
        package = {key: reservation[key] for key in
                   ("reservation_id", "task_instance_id", "client_request_id", "operation_id", "lease_id", "generation")}
        package["transaction_epoch"] = "epoch-1"
        entry = {
            "reservation_id": reservation["reservation_id"], "reservation_revision": reservation["revision"],
            "state": reservation["state"], "reserved_bytes": reservation["reserved_bytes"],
            "resolution_extra_bytes": reservation["resolution_extra_bytes"],
            "reservation_digest": reservation["reservation_digest"], "operation_id": reservation["operation_id"],
            "client_request_id": reservation["client_request_id"], "lease_id": reservation["lease_id"],
            "generation": reservation["generation"],
        }
        ledger = {"task_instance_id": "task-1", "accounting_state": "clean", "pending_transition": None,
                  "entries": [entry], "held_total_bytes": 125}

        def has_future_gc_responsibility(receipt, package_record, reservation_record, ledger_record):
            entry_record = next(e for e in ledger_record["entries"] if e["reservation_id"] == reservation_record["reservation_id"])
            for key in ("task_instance_id", "client_request_id", "operation_id", "lease_id", "generation"):
                assert receipt[key] == package_record[key] == reservation_record[key]
                if key == "task_instance_id":
                    assert ledger_record[key] == reservation_record[key]
                else:
                    assert entry_record[key] == reservation_record[key]
            assert package_record["reservation_id"] == reservation_record["reservation_id"] == entry_record["reservation_id"]
            assert ledger_record["accounting_state"] == "clean" and ledger_record["pending_transition"] is None
            assert entry_record["reservation_revision"] == reservation_record["revision"]
            assert entry_record["reservation_digest"] == reservation_record["reservation_digest"]
            assert entry_record["state"] == reservation_record["state"] == "operation_owned"
            assert reservation_record["gc_state"] == "none"
            assert ledger_record["held_total_bytes"] == sum(
                e["reserved_bytes"] + e["resolution_extra_bytes"] for e in ledger_record["entries"]
                if e["state"] in ("held", "operation_owned", "reclaimable"))
            return True

        def clear_exact_own_guard(guard, receipt, package_record, reservation_record, ledger_record,
                                  other_responsibilities_durable):
            assert other_responsibilities_durable
            for key in ("task_instance_id", "operation_id", "transaction_epoch"):
                assert guard[key] == receipt[key] == package_record[key]
            assert has_future_gc_responsibility(receipt, package_record, reservation_record, ledger_record)

        for domain_outcome in ("owner_authorized_abort", "resolution_restored_original_before"):
            receipt = {**package, "terminal_outcome": "aborted", "domain_outcome": domain_outcome}
            guard = {"task_instance_id": "task-1", "operation_id": "operation-1", "transaction_epoch": "epoch-1"}
            clear_exact_own_guard(guard, receipt, package, reservation, ledger, True)
            with self.assertRaises(AssertionError):
                clear_exact_own_guard({**guard, "operation_id": "successor-2"}, receipt, package, reservation, ledger, True)
            with self.assertRaises(AssertionError):
                clear_exact_own_guard(guard, receipt, package, reservation, ledger, False)
        abandoned = {**package, "terminal_outcome": "aborted", "domain_outcome": "abandoned_before_guard"}
        self.assertTrue(has_future_gc_responsibility(abandoned, package, reservation, ledger))
        self.assertEqual((reservation["state"], reservation["gc_state"], ledger["held_total_bytes"]),
                         ("operation_owned", "none", 125))

        def can_gc(evidence):
            assert all(evidence[k] for k in ("receipt", "own_guard_absent", "cleanup_terminal", "index_terminal", "handoff_terminal", "retention_elapsed", "summaries_sufficient"))
        evidence = dict.fromkeys(("receipt", "own_guard_absent", "cleanup_terminal", "index_terminal", "handoff_terminal", "retention_elapsed", "summaries_sufficient"), True)
        can_gc(evidence)
        for key in evidence:
            with self.assertRaises(AssertionError):
                can_gc(dict(evidence, **{key: False}))
        entries = [{"state": state, "reserved_bytes": 100, "resolution_extra_bytes": 20} for state in ("held", "operation_owned", "reclaimable")]
        self.assertEqual(sum(e["reserved_bytes"] + e["resolution_extra_bytes"] for e in entries), 360)
        self.assertNotEqual(sum(e["reserved_bytes"] for e in entries if e["state"] != "reclaimable"), 360)

    def test_7_public_guard_and_normal_cleanup_structural_contract(self):
        s = schema("operation-result")
        self.assertEqual(s["properties"]["transaction"]["properties"]["guard_state"]["anyOf"][0], {"$ref": "common.schema.json#/$defs/guard_state"}, "H7: terminal guard accepted")
        normal = next(c["then"]["properties"] for c in s["allOf"] if c["if"].get("properties", {}).get("routing", {}).get("const") == "normal_handoff")
        self.assertNotIn("pending", normal["cleanup"]["properties"]["state"]["enum"])
        self.assertNotIn("pending", normal["cleanup"]["properties"]["handoff_state"]["enum"])
        self.assertNotIn("held", normal["cleanup"]["properties"]["reservation_state"]["enum"])

    def test_8_package_disposition_pairing_and_tuple_evaluation(self):
        s = schema("transaction-package")
        target = s.get("$defs", {}).get("target", s["properties"]["targets"].get("items", {}))
        delete = [c for c in target.get("allOf", []) if c["if"]["properties"].get("disposition", {}).get("const") == "delete_after"]
        self.assertEqual(len(delete), 1, "audit: disposition/after pairing missing")
        self.assertEqual(delete[0]["then"]["properties"]["after_state"], {"const": "absent"})
        arr = s["properties"]["targets"]
        self.assertIs(arr["items"], False)
        for prefix in arr["prefixItems"]:
            self.assertIn({"$ref": "#/$defs/target"}, prefix["allOf"])
        present = next(c for c in target["allOf"] if c["if"]["properties"].get("after_state", {}).get("const") == "present")
        self.assertEqual(present["if"]["properties"]["disposition"], {"not": {"const": "preserve_current"}})

    def test_10_guard_activation_state_constraints(self):
        guard = schema("transaction-guard")
        condition = {"properties": {"state": {"enum": ["prepared", "committing", "resolution_candidate"]}}}
        rule = next((r for r in guard["allOf"] if r["if"] == condition), None)
        self.assertIsNotNone(rule, "review: original-state guard permits early resolution activation")
        self.assertEqual(rule["then"], {"properties": {"active_plan_kind": {"const": "original"}, "resolution_id": {"type": "null"}}})
        resolution = next(r for r in guard["allOf"] if r["if"] == {"properties": {"state": {"enum": ["resolution_prepared", "resolution_committing"]}}})
        self.assertEqual(resolution["then"]["properties"]["active_plan_kind"], {"const": "resolution"})
        guard_cases = json.loads(read(BASE + "validation/schema-instances/transaction-guard.cases.json", True))["cases"]
        candidate = next(c for c in guard_cases if c["name"] == "resolution_candidate-original")
        self.assertTrue(candidate["expected_valid"])
        self.assertEqual((candidate["instance"]["active_plan_kind"], candidate["instance"]["resolution_id"]), ("original", None))
        rejected_candidate = next(c for c in guard_cases if c["name"] == "resolution_candidate-resolution-rejected")
        self.assertFalse(rejected_candidate["expected_valid"])
        self.assertEqual(rejected_candidate["instance"]["active_plan_kind"], "resolution")
        self.assertIsNotNone(rejected_candidate["instance"]["resolution_id"])
        query = next((r for r in schema("operation-result")["allOf"]
                      if r["if"] == {"properties": {"call_disposition": {"enum": ["queried", "replayed"]}}, "required": ["call_disposition"]}), None)
        self.assertIsNotNone(query, "review: queried or replayed accepts writes")
        self.assertEqual(query["then"], {"properties": {"changed_files": {"maxItems": 0}, "runtime_changed_files": {"maxItems": 0}, "planned_runtime_changes": {"maxItems": 0}}})
        result_cases = json.loads(read(BASE + "validation/schema-instances/operation-result.cases.json", True))["cases"]
        case_map = {c["name"]: c for c in result_cases}
        for name, disposition in (("valid", "queried"), ("valid-replayed-read-only", "replayed")):
            self.assertTrue(case_map[name]["expected_valid"])
            self.assertEqual(case_map[name]["instance"]["call_disposition"], disposition)
            self.assertEqual(case_map[name]["instance"]["changed_files"], [])
            self.assertEqual(case_map[name]["instance"]["runtime_changed_files"], [])
            self.assertEqual(case_map[name]["instance"]["planned_runtime_changes"], [])
        for name, disposition, field in (
            ("queried-with-changed-file-rejected", "queried", "changed_files"),
            ("queried-with-runtime-change-rejected", "queried", "runtime_changed_files"),
            ("replayed-with-changed-file-rejected", "replayed", "changed_files"),
            ("replayed-with-runtime-change-rejected", "replayed", "runtime_changed_files"),
        ):
            self.assertFalse(case_map[name]["expected_valid"])
            self.assertEqual(case_map[name]["instance"]["call_disposition"], disposition)
            self.assertTrue(case_map[name]["instance"][field])

    def test_13_finalize_scope_fixed_kind_projection(self):
        catalog = read(BASE + "Schema_Catalog.md")
        self.assertIn('canonical({task_instance_id,lease_id,generation,kind="finalize-handoff"})', catalog)
        self.assertNotIn('canonical({task_instance_id,lease_id,generation}))', catalog)
        envelope = fixture("caller-request")
        request_envelope(envelope, specs()["request_digest"])
        golden = json.loads(read(BASE + "validation/closure_golden_vectors.json", True))
        self.assertEqual(golden["canonical_result_digest"]["record"]["finalize_scope_id"], envelope["finalize_scope_id"])

    def test_14_guard_publication_proof_abort_classes_and_recovery_order(self):
        pub_schema = schema("guard-publication")
        spec = specs()["guard_publication_digest"]
        self.assertEqual(spec["domain"], "acf.finalize.guard-publication.v1")
        self.assertEqual(set(spec["fields"] + spec["excluded"]), set(pub_schema["properties"]))
        self.assertEqual(set(spec["fields"]), set(pub_schema["required"]) - {"record_digest", "updated_at"})
        cases = json.loads(read(BASE + "validation/schema-instances/guard-publication.cases.json", True))["cases"]
        records = {case["name"]: case["instance"] for case in cases}
        for name in ("not-attempted-before-marker", "publish-intent-before-guard", "published-guard-bound"):
            record = records[name]
            self.assertEqual(record["record_digest"], digest(spec, record))
        golden = json.loads(read(BASE + "validation/closure_golden_vectors.json", True))["guard_publication_digest"]
        self.assertEqual(golden["record"], records["not-attempted-before-marker"])
        self.assertEqual(golden["canonical_utf8"], canonical(projection(spec, records["not-attempted-before-marker"])))
        self.assertEqual(golden["sha256"], digest(spec, records["not-attempted-before-marker"]))
        self.assertEqual(pub_schema["properties"]["state"]["enum"], ["not_attempted", "publish_intent", "published", "cancelled"])
        self.assertEqual(pub_schema['allOf'][3]['then']['properties']['initial_guard_cancellation'], {'type':'object'})
        self.assertEqual(pub_schema["allOf"][0]["then"]["properties"]["revision"], {"const": 0})
        self.assertEqual(pub_schema["allOf"][1]["then"]["properties"]["revision"], {"const": 1})
        self.assertEqual(pub_schema["allOf"][2]["then"]["properties"]["revision"], {"const": 2})
        package_schema = schema("transaction-package")
        self.assertIn("guard_publication_locator", package_schema["required"])
        self.assertEqual(package_schema["properties"]["guard_publication_locator"], {"const": "guard-publication.json"})
        package_cases = json.loads(read(BASE + "validation/schema-instances/transaction-package.cases.json", True))["cases"]
        self.assertFalse(next(c for c in package_cases if c["name"] == "missing-guard-publication-locator")["expected_valid"])

        no_guard = records["not-attempted-before-marker"]
        self.assertEqual(candidate_without_guard_decision(no_guard, identity_matches=True, guard_present=False,
                                                          receipt_present=False, all_before=True), "abandoned_before_guard")
        for changes in (
            {"identity_matches": False}, {"guard_present": True}, {"all_before": False},
        ):
            args = dict(identity_matches=True, guard_present=False, receipt_present=False, all_before=True)
            args.update(changes)
            self.assertEqual(candidate_without_guard_decision(no_guard, **args), "needs_review")
        for name in ("publish-intent-before-guard", "published-guard-bound"):
            self.assertEqual(candidate_without_guard_decision(records[name], identity_matches=True, guard_present=False,
                                                              receipt_present=False, all_before=True), "needs_review")
        self.assertEqual(candidate_without_guard_decision(no_guard, identity_matches=False, guard_present=False,
                                                          receipt_present=True, all_before=False), "recover_same_terminal_operation")
        self.assertEqual(owner_abort_eligible(guard_state="prepared", plan_kind="original", commit_started=False,
                                              commit_started_at=None, capability_valid=True, all_before=True,
                                              publication_lineage_valid=True), True)
        for changes in ({"commit_started": True}, {"plan_kind": "resolution"}, {"capability_valid": False},
                        {"all_before": False}, {"publication_lineage_valid": False}):
            args = dict(guard_state="prepared", plan_kind="original", commit_started=False, commit_started_at=None,
                        capability_valid=True, all_before=True, publication_lineage_valid=True)
            args.update(changes)
            self.assertFalse(owner_abort_eligible(**args))
        corrupt = dict(records["not-attempted-before-marker"], record_digest="f" * 64)
        self.assertNotEqual(corrupt["record_digest"], digest(spec, corrupt))

        receipt_cases = json.loads(read(BASE + "validation/schema-instances/terminal-receipt.cases.json", True))["cases"]
        receipt_map = {case["name"]: case for case in receipt_cases}
        self.assertEqual(receipt_map["owner-aborted"]["instance"]["domain_outcome"], "owner_authorized_abort")
        resolution_abort = receipt_map["resolution-aborted"]["instance"]
        self.assertEqual((resolution_abort["terminal_outcome"], resolution_abort["domain_outcome"],
                          resolution_abort["effective_plan_kind"]),
                         ("aborted", "resolution_restored_original_before", "resolution"))
        self.assertNotEqual(receipt_map["abandoned-before-guard"]["instance"]["domain_outcome"],
                            resolution_abort["domain_outcome"])
        protocol_text = read(BASE + "Protocol_State_Machine.md")
        ordered = ("create-if-absent durable receipt", "durable cleanup observation", "CAS 清除 exact own guard")
        positions = [protocol_text.index(item) for item in ordered]
        self.assertEqual(positions, sorted(positions))
        self.assertIn("not_attempted` 配现存 guard", protocol_text)
        self.assertIn("published` 配无 guard", protocol_text)

    def test_15_legacy_init_force_fenced_before_namespace_mutation(self):
        protocol_text = read(BASE + "Protocol_State_Machine.md")
        legacy_matrix = read(BASE + "Legacy_Writer_Matrix.md")
        matrix_row = next(line for line in protocol_text.splitlines()
                          if line.startswith("| `init` /") and "continuation init --force" in line)
        for required in ("task-state lock", "未持锁前不得 mkdir", "incomplete lookup", "unknown/corrupt artifact",
                         "active lease", "unresolved external effect", "零 namespace 写拒绝", "`--force` 不能绕过"):
            self.assertIn(required, matrix_row)
        self.assertIn("旧 `init --force` binary", protocol_text)
        self.assertIn("若不能在 activation barrier 前证明从该 task store 隔离，则 activation 必须失败", protocol_text)
        self.assertIn("continuation init --force", read("docs/ai/decisions/ADR-0008.md", True))
        candidate_row = next(line for line in legacy_matrix.splitlines() if line.startswith("| ws027-contract-candidate |"))
        self.assertIn("012317ef36dd2d0eb0f7b088ea9b323cb46dcf01", candidate_row)
        force_row = next(line for line in legacy_matrix.splitlines()
                         if line.startswith("| continuation init --force") and "init/create/reset" in line)
        for required in ("task-state lock", "force 重建销毁", "持续持锁", "guard-publication", "reservation",
                         "mkdir=write=replace=unlink=0", "active transaction/lease", "unresolved effect",
                         "incomplete lookup", "unknown/corrupt artifact", "`--force` 不得绕过", "禁止 activation"):
            self.assertIn(required, force_row)
        allowed = dict(control_version="v1", lookup_complete=True, artifacts_known=True,
                       active_transaction=False, lock_acquired=True)
        self.assertEqual(legacy_init_force_decision(**allowed), "legacy_reset_allowed")
        for changes in (
            {"control_version": "v2"}, {"control_version": "unknown"}, {"lookup_complete": False},
            {"artifacts_known": False}, {"active_transaction": True}, {"active_lease": True},
            {"unresolved_effect": True},
        ):
            args = dict(allowed)
            args.update(changes)
            self.assertEqual(legacy_init_force_decision(**args), "refuse_zero_namespace_writes")
        force_effects = json.loads(read(BASE + "validation/legacy-init-force-counterexamples.json", True))
        self.assertEqual(force_effects["command"], "acf continuation init --force")
        self.assertEqual(force_effects["refusal_side_effects"], {"mkdir": 0, "write": 0, "replace": 0, "unlink": 0})
        for case in force_effects["cases"]:
            actual = legacy_init_force_decision(**case["precondition"])
            self.assertEqual(actual, case["expected_decision"], case["name"])
            if actual == "refuse_zero_namespace_writes":
                self.assertEqual(case["side_effects"], force_effects["refusal_side_effects"], case["name"])

    def test_11_exact_cleanup_seed_projection_and_golden_consistency(self):
        ss = specs()
        self.assertIn("cleanup_intent_digest", ss, "review: cleanup intent has no exact canonical projection")
        spec = ss["cleanup_intent_digest"]
        fields = ["task_instance_id", "operation_id", "lease_id", "generation", "transaction_epoch",
                  "owner_context_id", "owner_context_digest", "runner_id", "handoff_obligation_id",
                  "handoff_payload_digest", "handoff_payload_locator"]
        self.assertEqual(spec["domain"], "acf.finalize.cleanup-intent.v1")
        self.assertEqual(spec["fields"], fields)
        self.assertIn("schema_version", spec["excluded"])
        self.assertIn("terminal_receipt_digest", spec["excluded"])
        self.assertIn("cleanup_intent_digest", spec["excluded"])
        golden = json.loads(read(BASE + "validation/cleanup_seed_golden.json", True))
        pkg, receipt, cleanup = (golden[k] for k in ("package", "receipt", "cleanup"))
        seed = {k: pkg[k] for k in fields[:5]}
        seed.update({k: pkg["cleanup_intent_source"][k] for k in fields[5:]})
        self.assertEqual(seed, projection(spec, cleanup))
        self.assertEqual(wire(spec, seed).hex(), golden["intent_wire_hex"])
        self.assertEqual(digest(spec, seed), golden["intent_sha256"])
        for actual in (pkg["cleanup_intent_source"]["cleanup_intent_digest"], receipt["cleanup_intent_digest"], cleanup["cleanup_intent_digest"]):
            self.assertEqual(actual, golden["intent_sha256"])
        for field in fields:
            changed = dict(seed, **{field: 8 if field == "generation" else "changed"})
            self.assertNotEqual(digest(spec, changed), golden["intent_sha256"], field)
            self.assertNotEqual(projection(spec, changed), projection(spec, cleanup), field)
        for field in spec["excluded"]:
            self.assertEqual(digest(spec, dict(cleanup, **{field: "changed"})), golden["intent_sha256"], field)
        self.assertEqual(receipt["canonical_result_digest"], digest(ss["canonical_result_digest"], receipt))
        receipt_spec = dict(domain="acf.finalize.receipt.v1", fields=[k for k in receipt if k not in ("receipt_digest", "published_at")])
        self.assertEqual(receipt["receipt_digest"], digest(receipt_spec, receipt))
        self.assertEqual(cleanup["terminal_receipt_digest"], receipt["receipt_digest"])
        package_spec = dict(domain="acf.finalize.package.v1", fields=[k for k in pkg if k not in ("package_digest", "published_at")])
        self.assertEqual(pkg["package_digest"], digest(package_spec, pkg))
        self.assertNotEqual(digest(receipt_spec, dict(receipt, cleanup_intent_digest="0" * 64)), receipt["receipt_digest"])
        def consistent(p, r, observation):
            source = {k: p[k] for k in fields[:5]}
            source.update({k: p["cleanup_intent_source"][k] for k in fields[5:]})
            assert source == projection(spec, observation)
            assert digest(spec, source) == p["cleanup_intent_source"]["cleanup_intent_digest"] == r["cleanup_intent_digest"] == observation["cleanup_intent_digest"]
            assert observation["terminal_receipt_digest"] == r["receipt_digest"] == digest(receipt_spec, r)
        consistent(pkg, receipt, cleanup)
        for field, value in (("generation", 8), ("cleanup_intent_digest", "0" * 64), ("terminal_receipt_digest", "0" * 64)):
            with self.assertRaises(AssertionError):
                consistent(pkg, receipt, dict(cleanup, **{field: value}))

    def test_16_ordinary_abort_transition_edges(self):
        text = read(BASE + "Protocol_State_Machine.md")
        matrix = text.split("### 1.1 Frozen transition table", 1)[1].split("## 2. Guard CAS", 1)[0]
        transitions = {}
        for line in matrix.splitlines():
            if not line.startswith("| ") or line.startswith("| from") or line.startswith("|---"):
                continue
            state, allowed = [cell.strip() for cell in line.strip("|").split("|", 1)]
            transitions[state] = [item.strip() for item in allowed.split("、")]
        self.assertIn("aborted*", transitions["prepared"])
        self.assertIn("aborted*", transitions["candidate_published"])
        self.assertIn("aborted**", transitions["resolution_committing"])
        self.assertNotIn("aborted*", transitions["needs_recovery"], "P1: recovery state exposes ordinary abort")
        self.assertNotIn("aborted*", transitions["needs_review"], "P1: review state exposes ordinary abort")

    def test_17_wire_normalization_and_frozen_marker_publication_binding(self):
        wire_schema = schema("finalize-request-wire")
        checkpoint_wire = wire_schema["$defs"]["checkpoint_wire"]
        self.assertNotIn("schema_version", checkpoint_wire["properties"])
        self.assertNotIn("schema_version", checkpoint_wire["required"])
        wire_cases = json.loads(read(BASE + "validation/schema-instances/finalize-request-wire.cases.json", True))["cases"]
        raw = next(c for c in wire_cases if c["name"] == "authority-plan-v1")
        self.assertTrue(raw["expected_valid"])
        self.assertNotIn("schema_version", raw["instance"]["checkpoint"])
        preversioned = next(c for c in wire_cases if c["name"] == "caller-cannot-pre-normalize-checkpoint-version")
        self.assertFalse(preversioned["expected_valid"])
        normalized_checkpoint = dict(raw["instance"]["checkpoint"], schema_version="acf.continuation.checkpoint-payload.v1")
        self.assertEqual(set(normalized_checkpoint), set(schema("checkpoint-payload")["required"]))

        marker = fixture("candidate-marker")
        publication_cases = json.loads(read(BASE + "validation/schema-instances/guard-publication.cases.json", True))["cases"]
        records = {c["name"]: c["instance"] for c in publication_cases}
        spec = specs()["guard_publication_digest"]
        initial = records["not-attempted-before-marker"]
        self.assertEqual(marker["guard_publication_digest"], digest(spec, initial))
        for name in ("publish-intent-before-guard", "published-guard-bound"):
            current = records[name]
            self.assertNotEqual(digest(spec, current), marker["guard_publication_digest"])
            rebuilt_initial = dict(initial,
                                   task_instance_id=current["task_instance_id"],
                                   operation_id=current["operation_id"],
                                   transaction_epoch=current["transaction_epoch"],
                                   package_digest=current["package_digest"])
            self.assertEqual(digest(spec, rebuilt_initial), marker["guard_publication_digest"])
        bad_marker = dict(marker, guard_publication_digest="0" * 64)
        self.assertNotEqual(bad_marker["guard_publication_digest"], digest(spec, initial))
        protocol = read(BASE + "Protocol_State_Machine.md")
        self.assertIn("永久冻结为这一初始 not_attempted/revision=0 record_digest", protocol)
        self.assertIn("不得重新发布 marker，也不得增加 formal_operation_count", protocol)

    def test_12_activated_resolution_review_recovery_reachability(self):
        text = read(BASE + "Protocol_State_Machine.md")
        review_row = next(line for line in text.splitlines() if line.startswith("| needs_review |"))
        for state in ("resolution_candidate", "resolution_prepared", "resolution_committing"):
            self.assertIn(state, review_row)
        self.assertNotIn("aborted*", review_row)
        self.assertIn('aborted[I]', review_row)
        self.assertIn('不授予任何有 guard 的 review 状态 ordinary abort', text)
        required = (
            "active_plan_kind=resolution 时禁止进入 `resolution_candidate`",
            "`commit_started=false` 时可 `needs_review→resolution_prepared`",
            "`commit_started=true` 时可 `needs_review→resolution_committing`",
            "operation_id、transaction_epoch、guard_revision、resolution_id、active_plan_digest、active_package_digest",
            "immutable resolution-intent→authority→plan→package 链",
            "`resolution-current before-image` 或 `approved resolution-after`",
            "保持 `needs_review`、零 business write",
            "不得回退 original、生成替代 resolution",
        )
        for clause in required:
            self.assertIn(clause, text)

        def review_exit(commit_started, *, identity=True, chain=True, authority=True,
                        workspace=True, effect=True, targets=True):
            if not all((identity, chain, authority, workspace, effect, targets)):
                return "needs_review"
            return "resolution_committing" if commit_started else "resolution_prepared"

        self.assertEqual(review_exit(False), "resolution_prepared")
        self.assertEqual(review_exit(True), "resolution_committing")
        for key in ("identity", "chain", "authority", "workspace", "effect", "targets"):
            self.assertEqual(review_exit(True, **{key: False}), "needs_review", key)

    def test_9_golden_bytes_hashes_partition_and_cycle_rejection(self):
        ss = specs()
        vectors = json.loads(read(BASE + "validation/closure_golden_vectors.json", True))
        self.assertEqual(set(vectors), set(ss))
        for name, s in ss.items():
            v = vectors[name]
            self.assertEqual(wire(s, v["record"]).hex(), v["wire_hex"], name)
            self.assertEqual(digest(s, v["record"]), v["sha256"], name)
            if "entries_from" not in s:
                self.assertEqual(set(s["fields"]) | set(s["excluded"]), set(schema(s["source"].removesuffix(".schema.json"))["properties"]))
                self.assertFalse(set(s["fields"]) & set(s["excluded"]))
            tampered = dict(v, sha256="0" * 64)
            self.assertNotEqual(digest(s, tampered["record"]), tampered["sha256"])
        self.assertEqual(vectors["authority_digest"]["record"]["resolution_intent_digest"], vectors["resolution_intent_digest"]["sha256"])
        self.assertEqual(vectors["resolution_plan_digest"]["record"]["authority_digest"], vectors["authority_digest"]["sha256"])
        self.assertEqual(vectors["resolution_package_digest"]["record"]["resolution_plan_digest"], vectors["resolution_plan_digest"]["sha256"])
        # Adding a forbidden reverse edge is rejected by the independent H1 rule.
        broken = copy.deepcopy(ss)
        broken["resolution_intent_digest"]["fields"].append("authority_digest")
        acyclic_resolution_specs(ss)
        with self.assertRaises(AssertionError):
            acyclic_resolution_specs(broken)
        self.assertEqual(canonical({"text": "é\n"}).encode(), b'{"text":"\xc3\xa9\\u000a"}')
        with self.assertRaises(AssertionError):
            canonical({"float": 1.0})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-ref")
    parser.add_argument("--negative-controls", action="store_true", help="验证指定 Git 对象仍含已修复旧合同；只读 git show")
    parser.add_argument("--followup-only", action="store_true", help="只运行 guard/cleanup 后续审查断言，适合 eca72cab 负控")
    args = parser.parse_args()
    BASELINE = args.baseline_ref
    print("Fixed contract closure evidence; NOT runtime/Schema validator/signature verification", flush=True)
    if args.negative_controls:
        if not args.baseline_ref:
            parser.error("--negative-controls requires --baseline-ref")
        catalog = read(BASE + "Schema_Catalog.md")
        old_scope = '| finalize_scope_id | SHA-256(acf.finalize.scope.v1 NUL canonical({task_instance_id,lease_id,generation}))'
        assert old_scope in catalog, "baseline no longer contains the targeted old finalize_scope_id formula"
        operation = schema("operation-result")
        old_query = {"if": {"properties": {"call_disposition": {"const": "queried"}}},
                     "then": {"properties": {"changed_files": {"maxItems": 0}, "runtime_changed_files": {"maxItems": 0}}}}
        assert old_query in operation.get("allOf", []), "baseline lacks the targeted legacy queried-only no-write clause"
        assert not any(r.get("if", {}).get("properties", {}).get("call_disposition", {}).get("enum") == ["queried", "replayed"]
                       and r.get("then", {}).get("properties", {}).get("changed_files", {}).get("maxItems") == 0
                       and r.get("then", {}).get("properties", {}).get("runtime_changed_files", {}).get("maxItems") == 0
                       for r in operation.get("allOf", [])), "baseline unexpectedly covers queried/replayed no-write"
        print("DETECTED legacy finalize_scope_id projection without fixed kind")
        print("DETECTED legacy queried-only no-write schema clause; replay was uncovered")
        raise SystemExit(0)
    suite = (unittest.TestSuite(ClosureRegression(name) for name in
             ("test_10_guard_activation_state_constraints", "test_11_exact_cleanup_seed_projection_and_golden_consistency",
              "test_12_activated_resolution_review_recovery_reachability"))
             if args.followup_only else unittest.defaultTestLoader.loadTestsFromTestCase(ClosureRegression))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    raise SystemExit(0 if result.wasSuccessful() else 1)
