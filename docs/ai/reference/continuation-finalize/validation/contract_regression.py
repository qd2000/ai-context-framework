"""有界公共合同回归；stdlib-only，非通用 Schema validator / Phase B 实现。

只读工作树；--baseline-ref 用 git show 读取历史合同，不切换或修改 Git。
语义例子是固定公共结果投影的规范 oracle，不测试尚未实现的 CLI/wrapper。
"""

import argparse
import ast
import copy
import json
from pathlib import Path
import re
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[5]
BASE = "docs/ai/reference/continuation-finalize/"
BASELINE = None

# 独立预期，用于捕获文档/schema 的共同漂移（特别是旧 2/3 反转）。
EXPECTED = {
    "check_failed": (1, ("fail_closed",)),
    "input_invalid": (2, ("fail_closed",)),
    "request_invalid": (2, ("fail_closed",)),
    "operation_not_found": (2, ("no_action", "fail_closed")),
    "identity_conflict": (2, ("refresh_authority", "fail_closed")),
    "idempotency_conflict": (2, ("fail_closed",)),
    "resolution_plan_incomplete": (2, ("fail_closed",)),
    "preflight_rejected": (3, ("no_action", "fail_closed")),
    "state_busy": (3, ("retry_same_request", "fail_closed")),
    "authorization_required": (3, ("refresh_authority", "fail_closed")),
    "transaction_guard_changed": (3, ("refresh_authority", "fail_closed")),
    "authority_evidence_invalid": (3, ("fail_closed",)),
    "capability_store_unprotected": (3, ("fail_closed",)),
    "storage_capacity_unknown": (3, ("fail_closed",)),
    "operation_lookup_incomplete": (4, ("review",)),
    "candidate_scan_limit_exceeded": (4, ("review",)),
    "blocked_by_effect": (4, ("review",)),
    "blocked_by_workspace": (4, ("review",)),
    "transaction_restricted": (4, ("recover", "review")),
    "durability_unsupported": (5, ("fail_closed",)),
    "package_invalid": (5, ("fail_closed",)),
    "transaction_corrupt": (5, ("fail_closed",)),
    "internal_error": (70, ("fail_closed",)),
}
REVIEW_STATES = ["needs_recovery", "needs_workspace_review", "needs_review",
                 "resolution_candidate", "resolution_prepared", "resolution_committing"]
NO_AUTH_ROUTES = ["retry_same_request", "refresh_authority", "recover", "review",
                  "reconcile", "fail_closed", "no_action"]
RESTRICTED_ACTION = "review_existing_transaction_before_retry_or_refresh"
RESTRICTED_REF = {"$ref": "#/$defs/restricted_observation"}
P = lambda **fields: {"properties": fields}
RESTRICTED_CONDITION = {"anyOf": [P(review_required={"const": True}),
    P(workspace_observation=P(review_required={"const": True})),
    P(transaction=P(requires_recovery={"const": True})),
    P(operation=P(operation_state={"enum": REVIEW_STATES})),
    P(transaction=P(guard_state={"enum": REVIEW_STATES}))]}
PRIORITY_IF = {"allOf": [RESTRICTED_REF, P(error_code={"not": {"type": "null"}}, exit_code={"not": {"const": 4}})]}
PRIORITY_THEN = P(routing={"const": "fail_closed"}, next_actions={"contains": {"const": RESTRICTED_ACTION}})


def read(relative):
    if BASELINE:
        result = subprocess.run(["git.exe", "show", f"{BASELINE}:{relative}"],
                                cwd=ROOT, capture_output=True, check=True)
        return result.stdout.decode("utf-8")
    return (ROOT / relative).read_text(encoding="utf-8")


def result_schema():
    return json.loads(read(BASE + "schemas/operation-result.schema.json"))


def schema_error_map(schema):
    """只提取已知 error_code 条件的 exit/routing，不执行 Schema。"""
    found = {}
    for clause in schema["allOf"]:
        codes = clause.get("if", {}).get("properties", {}).get("error_code", {}).get("enum")
        output = clause.get("then", {}).get("properties", {})
        if not codes or "exit_code" not in output:
            continue
        routes = output.get("routing", {})
        routes = tuple(routes.get("enum", [routes["const"]] if "const" in routes else []))
        for code in codes:
            if code in found:
                raise AssertionError(f"duplicate mapping: {code}")
            found[code] = (output["exit_code"]["const"], routes)
    return found


def protocol_error_map(text):
    found = {}
    for line in text.split("## 12. Public Result / Exit Contract", 1)[1].split("### 12.1", 1)[0].splitlines():
        match = re.fullmatch(r"\| ([a-z_]+) \| (\d+) \| ([a-z_ /]+) \| .+ \|", line)
        if match:
            code, exit_code, routes = match.groups()
            if code in found:
                raise AssertionError(f"duplicate document mapping: {code}")
            found[code] = (int(exit_code), tuple(routes.split(" / ")))
    return found


def fixture(code=None):
    """固定语义投影，不是完整 operation-result 实例。"""
    exit_code, routes = EXPECTED[code] if code else (0, ("no_action",))
    return {
        "error_code": code, "exit_code": exit_code, "ok": exit_code == 0,
        "routing": routes[0], "call_disposition": "queried",
        "formal_operation_created": False,
        "operation_existence": "absent" if code == "operation_not_found" else "unknown",
        "operation": {"operation_id": "deterministic-locator", "operation_state": "none",
                      "active_plan_kind": None, "active_plan_digest": None, "resolution_id": None},
        "historical_result": {"terminal_outcome": None, "business_committed": False,
                              "domain_outcome": None, "receipt_digest": None},
        "review_required": exit_code == 4,
        "workspace_observation": {"review_required": False},
        "transaction": {"requires_recovery": False, "guard_state": "none"},
        "authorization": {"state": "unavailable", "credential_authenticated": False,
                          "write_authority_granted": False},
        "changed_files": [], "runtime_changed_files": [], "planned_runtime_changes": [],
        "cleanup": {"state": "not_required", "revision": 0, "warning": None, "index_state": "not_required", "handoff_state": "not_required", "reservation_state": "not_required"},
        "next_actions": [],
    }


def assert_projection(value):
    """仅断言 topic 7 明确列出的语义，不接受任意 Schema 或 Schema keyword。"""
    code, exit_code, route = value["error_code"], value["exit_code"], value["routing"]
    assert exit_code in (0, 1, 2, 3, 4, 5, 70)
    assert value["ok"] == (exit_code == 0)
    review = (value["review_required"] or value["workspace_observation"]["review_required"]
              or value["transaction"]["requires_recovery"] or value["operation"]["operation_state"] in REVIEW_STATES
              or value["transaction"]["guard_state"] in REVIEW_STATES)
    if code is None:
        assert exit_code in (0, 4)
    else:
        expected_exit, routes = EXPECTED[code]
        assert exit_code == expected_exit
        if review and exit_code != 4:
            assert route == "fail_closed" and RESTRICTED_ACTION in value["next_actions"]
        else:
            assert route in (routes if exit_code == 4 else routes[:1])
    call, existence = value["call_disposition"], value["operation_existence"]
    op, history = value["operation"], value["historical_result"]
    assert call in ("started", "resumed", "replayed", "queried", "preflight_rejected", "conflict", "indeterminate")
    if call in ("queried", "replayed"):
        assert value["changed_files"] == [] and value["runtime_changed_files"] == []
        assert value["planned_runtime_changes"] == []
    if call == "indeterminate":
        assert value["formal_operation_created"] is None
        assert code == "internal_error" and exit_code == 70 and route == "fail_closed"
        assert existence in ("unknown", "present")
    else:
        assert value["formal_operation_created"] is (call == "started")
    assert existence in ("present", "absent", "unknown")
    if call in ("started", "resumed", "replayed"):
        assert existence == "present"
    if existence == "present":
        assert op["operation_id"] and op["operation_state"] != "none"
        assert op["active_plan_kind"] in ("original", "resolution") and op["active_plan_digest"]
        if op["operation_state"] == "resolution_candidate":
            assert op["active_plan_kind"] == "original" and op["resolution_id"] is None
        if value["transaction"]["guard_state"] == "resolution_candidate":
            assert op["active_plan_kind"] == "original" and op["resolution_id"] is None
    else:
        assert op["operation_state"] == "none"
        assert all(op[k] is None for k in ("active_plan_kind", "active_plan_digest", "resolution_id"))
    if code == "operation_not_found":
        assert call == "queried" and existence == "absent"
    if code == "operation_lookup_incomplete":
        assert call == "queried" and existence == "unknown"
    terminal = history["terminal_outcome"]
    assert terminal in (None, "committed", "aborted")
    assert history["business_committed"] == (terminal == "committed")
    if terminal:
        assert existence == "present" and history["receipt_digest"]
    else:
        assert history["receipt_digest"] is None and history["domain_outcome"] is None
    if exit_code == 4:
        assert value["review_required"] or value["transaction"]["requires_recovery"]
        assert route in ("recover", "review", "reconcile")
    if review:
        assert route in ("recover", "review", "reconcile", "fail_closed")
    auth = value["authorization"]
    if (review or exit_code != 0 or call in ("queried", "replayed")
            or route in NO_AUTH_ROUTES or value["transaction"]["guard_state"] != "none"):
        assert not auth["write_authority_granted"]
    if auth["write_authority_granted"]:
        assert auth["state"] == "normal" and auth["credential_authenticated"]
    if call in ("queried", "replayed") and exit_code == 0 and not review:
        assert route == "no_action"
    if route == "retry_same_request":
        assert code == "state_busy" and not value["formal_operation_created"]
    if history["domain_outcome"] == "released_to_reconciling" and code is None:
        assert exit_code == 4 and route == "reconcile" and value["review_required"]
    if route == "normal_handoff":
        assert call in ("started", "resumed") and exit_code == 0 and not review
        assert history["terminal_outcome"] == "committed"
        assert history["domain_outcome"] == "released_to_running_handoff"
        assert value["transaction"]["guard_state"] == "none"
        cleanup = value["cleanup"]
        assert cleanup["state"] in ("completed", "warning", "not_required")
        assert cleanup["index_state"] in ("completed", "warning", "not_required")
        assert cleanup["handoff_state"] in ("acknowledged", "warning", "not_required")
        assert cleanup["reservation_state"] != "held"


def historical(terminal="committed", call="queried"):
    value = fixture()
    value.update(call_disposition=call, operation_existence="present")
    value["operation"].update(operation_state=terminal, active_plan_kind="original",
                              active_plan_digest="a" * 64)
    value["historical_result"].update(terminal_outcome=terminal,
        business_committed=terminal == "committed", receipt_digest="b" * 64,
        domain_outcome="released_to_running_handoff" if terminal == "committed" else "owner_authorized_abort")
    return value


def complete_evidence(value):
    """补齐固定完整场景；仍非全 Schema instance validator。"""
    value = copy.deepcopy(value)
    value.update(schema_version="acf.continuation.operation-result.v1", command="continuation finalize-handoff",
                 cleanup={"state": "not_required", "revision": 0, "warning": None, "index_state": "not_required", "handoff_state": "not_required", "reservation_state": "not_required"},
                 current_observation={"generation": 7, "lease_state": "active"},
                 changed_files=[], runtime_changed_files=[], planned_runtime_changes=[], warnings=[])
    value["operation"].update(client_request_id="req-1", request_digest="c" * 64)
    value["workspace_observation"].update(stability="stable", prepared_fingerprint="d" * 64, current_fingerprint="d" * 64)
    guard = value["transaction"]["guard_state"] != "none"
    value["transaction"].update(guard_operation_id="deterministic-locator" if guard else None,
                               guard_revision=4 if guard else None, transaction_integrity="all_before" if guard else "not_applicable")
    return value


def mapping_intersection(schema, code, restricted):
    """仅取已命名 error routing、restriction、priority 条款的交集；不执行任意 Schema。"""
    mappings = [c["then"] for c in schema["allOf"] if code in c.get("if", {}).get("properties", {}).get("error_code", {}).get("enum", [])
                and "exit_code" in c.get("then", {}).get("properties", {})]
    assert len(mappings) == 1
    mapping = mappings[0]
    route = mapping["properties"]["routing"]
    allowed = set(route.get("enum", [route["const"]] if "const" in route else []))
    if not restricted:
        for conditional in mapping.get("allOf", []):
            assert conditional["if"] == {"not": RESTRICTED_REF}
            allowed &= {conditional["then"]["properties"]["routing"]["const"]}
    else:
        old_condition = {"anyOf": RESTRICTED_CONDITION["anyOf"][:-1]}
        gates = [c["then"] for c in schema["allOf"] if c["if"] in (RESTRICTED_REF, RESTRICTED_CONDITION, old_condition)]
        assert len(gates) == 1
        allowed &= set(gates[0]["properties"]["routing"]["enum"])
        if mapping["properties"]["exit_code"]["const"] != 4:
            priorities = [c["then"] for c in schema["allOf"] if c["if"] == PRIORITY_IF]
            if priorities:
                assert priorities == [PRIORITY_THEN]
                allowed &= {priorities[0]["properties"]["routing"]["const"]}
    return allowed


class ContractRegression(unittest.TestCase):
    def test_actual_legacy_constants_and_exception_defaults(self):
        tree = ast.parse(read("ai_context_framework/constants.py"))
        constants = {node.targets[0].id: ast.literal_eval(node.value)
                     for node in tree.body if isinstance(node, ast.Assign)
                     and isinstance(node.targets[0], ast.Name) and node.targets[0].id.startswith("EXIT_")}
        self.assertEqual(constants, {"EXIT_CHECK_FAILED": 1, "EXIT_INPUT_ERROR": 2,
                                     "EXIT_SAFETY_REFUSED": 3, "EXIT_RUNTIME_ERROR": 70})
        classes = {node.name: node for node in ast.parse(read("ai_context_framework/commands/continuation.py")).body
                   if isinstance(node, ast.ClassDef)}
        init = next(n for n in classes["ContinuationError"].body if isinstance(n, ast.FunctionDef) and n.name == "__init__")
        defaults = dict(zip((a.arg for a in init.args.kwonlyargs), init.args.kw_defaults))
        self.assertEqual(ast.literal_eval(defaults["exit_code"]), 2)
        busy_call = next(n for n in ast.walk(classes["ContinuationBusy"])
                         if isinstance(n, ast.Call) and any(k.arg == "exit_code" for k in n.keywords))
        self.assertEqual(ast.literal_eval(next(k.value for k in busy_call.keywords if k.arg == "exit_code")), 3)

    def test_complete_error_exit_routing_mapping(self):
        self.assertEqual(schema_error_map(result_schema()), EXPECTED)
        self.assertEqual(protocol_error_map(read(BASE + "Protocol_State_Machine.md")), EXPECTED)
        codes = json.loads(read(BASE + "schemas/common.schema.json"))["$defs"]["error_code"]["enum"]
        self.assertEqual(len(codes), len(set(codes)))
        self.assertEqual(set(codes), set(EXPECTED))

    def test_input_and_busy_preserve_two_three_compatibility(self):
        mapping = schema_error_map(result_schema())
        # 历史负控必须在具体旧错误上失败，不能只因新枚举/字段缺失失败。
        with self.subTest(error="state_busy"):
            self.assertEqual(mapping["state_busy"][0], 3)
        with self.subTest(error="resolution_plan_incomplete"):
            self.assertEqual(mapping["resolution_plan_incomplete"][0], 2)
        with self.subTest(error="internal_error"):
            self.assertEqual(mapping["internal_error"][0], 70)

    def test_adr_compatibility_and_single_authority(self):
        adr = read("docs/ai/decisions/ADR-0008.md")
        section = adr.split("### 10.", 1)[1].split("## 单一事实源", 1)[0]
        rows = dict((int(k), v) for k, v in re.findall(r"\| (\d+) \| (.+) \|", section))
        self.assertEqual(set(rows), {0, 1, 2, 3, 4, 5, 70})
        self.assertIn("input", rows[2])
        self.assertIn("state_busy", rows[3])
        self.assertIn("unexpected", rows[70])
        self.assertIn("Protocol_State_Machine.md#12-public-result--exit-contract", section)
        self.assertNotIn("| error_code |", adr)
        protocol = read(BASE + "Protocol_State_Machine.md")
        self.assertEqual(protocol.count("| error_code | exit | routing |"), 1)
        self.assertNotIn("| error/result class |", protocol)
        self.assertIn("状态：Proposed", adr)

    def test_schema_structure_and_offline_references(self):
        schemas = {p.name: json.loads(read(BASE + "schemas/" + p.name))
                   for p in (ROOT / BASE / "schemas").glob("*.schema.json")}
        def visit(node):
            if isinstance(node, dict):
                if "$ref" in node:
                    filename, _, pointer = node["$ref"].partition("#")
                    self.assertNotIn("://", filename)
                    target = schemas[filename] if filename else current
                    for part in pointer.lstrip("/").split("/") if pointer else []:
                        target = target[part.replace("~1", "/").replace("~0", "~")]
                if "required" in node:
                    self.assertEqual(len(node["required"]), len(set(node["required"])))
                    if "properties" in node:
                        self.assertTrue(set(node["required"]) <= set(node["properties"]))
                if "enum" in node:
                    values = [json.dumps(v, sort_keys=True) for v in node["enum"]]
                    self.assertEqual(len(values), len(set(values)))
                for child in node.values():
                    visit(child)
            elif isinstance(node, list):
                for child in node:
                    visit(child)
        for name, current in schemas.items():
            with self.subTest(schema=name):
                self.assertEqual(current["$id"], name)
                self.assertEqual(current["$schema"], "https://json-schema.org/draft/2020-12/schema")
                visit(current)
        schema = result_schema()
        self.assertEqual(schema["properties"]["exit_code"]["enum"], [0, 1, 2, 3, 4, 5, 70])
        self.assertIn("operation_existence", schema["required"])
        self.assertEqual(schema["properties"]["operation_existence"]["enum"], ["present", "absent", "unknown"])
        self.assertFalse(schema["additionalProperties"])

    def test_schema_critical_clauses(self):
        clauses = result_schema()["allOf"]
        # 检查固定关键断言的实际 Schema 结构，不解释 arbitrary keywords。
        def output(condition):
            matches = [c["then"] for c in clauses if c["if"] == condition]
            self.assertEqual(len(matches), 1, condition)
            return matches[0]
        p = lambda **fields: {"properties": fields}
        self.assertEqual(output(p(operation_existence={"enum": ["absent", "unknown"]}))["properties"]["operation"]["properties"]["operation_state"], {"const": "none"})
        self.assertNotIn("operation_id", output(p(operation_existence={"enum": ["absent", "unknown"]}))["properties"]["operation"]["properties"])
        self.assertFalse(any(c["if"] == p(formal_operation_created={"const": False}) for c in clauses))
        self.assertEqual(output(p(call_disposition={"const": "started"})), p(formal_operation_created={"const": True}, operation_existence={"const": "present"}))
        self.assertEqual(output(p(call_disposition={"enum": ["resumed", "replayed", "queried", "preflight_rejected", "conflict"]})), p(formal_operation_created={"const": False}))
        preflight = output({"properties": {"call_disposition": {"const": "preflight_rejected"}}, "required": ["call_disposition"]})["properties"]
        self.assertEqual(preflight["error_code"], {"const": "preflight_rejected"})
        self.assertEqual(preflight["exit_code"], {"const": 3})
        self.assertEqual(preflight["ok"], {"const": False})
        conflict = output({"properties": {"call_disposition": {"const": "conflict"}}, "required": ["call_disposition"]})["properties"]
        self.assertEqual(conflict["error_code"], {"enum": ["identity_conflict", "idempotency_conflict"]})
        self.assertEqual(conflict["exit_code"], {"const": 2})
        self.assertEqual(conflict["ok"], {"const": False})
        self.assertEqual(output(p(error_code={"enum": ["operation_not_found"]}))["properties"]["operation_existence"], {"const": "absent"})
        self.assertEqual(output(p(error_code={"enum": ["operation_lookup_incomplete"]})), p(operation_existence={"const": "unknown"}, call_disposition={"const": "queried"}))
        self.assertEqual(output(p(error_code={"type": "null"})), p(exit_code={"enum": [0, 4]}))
        deny_condition = {"anyOf": [
            p(exit_code={"enum": [1, 2, 3, 4, 5, 70]}),
            p(call_disposition={"enum": ["queried", "replayed"]}),
            p(routing={"enum": NO_AUTH_ROUTES}),
            p(transaction=p(guard_state={"not": {"const": "none"}}))]}
        self.assertEqual(output(deny_condition), p(authorization=p(write_authority_granted={"const": False})))
        self.assertIn("$defs", result_schema())
        self.assertEqual(result_schema()["$defs"]["restricted_observation"], RESTRICTED_CONDITION)
        self.assertEqual(output(RESTRICTED_REF), p(routing={"enum": ["recover", "review", "reconcile", "fail_closed"]}, authorization=p(write_authority_granted={"const": False})))
        committed = output(p(historical_result=p(terminal_outcome={"const": "committed"})))
        self.assertEqual(committed["properties"]["historical_result"]["properties"]["business_committed"], {"const": True})
        query_condition = p(call_disposition={"enum": ["queried", "replayed"]}, exit_code={"const": 0}, review_required={"const": False}, transaction=p(requires_recovery={"const": False}), workspace_observation=p(review_required={"const": False}), operation=p(operation_state={"enum": ["none", "candidate_published", "prepared", "committing", "committed", "aborted"]}))
        query_condition["allOf"] = [{"not": RESTRICTED_REF}]
        self.assertEqual(output(query_condition), p(routing={"const": "no_action"}))
        reconcile = output(p(error_code={"type": "null"}, historical_result=p(domain_outcome={"const": "released_to_reconciling"})))
        self.assertEqual(reconcile, p(exit_code={"const": 4}, ok={"const": False}, routing={"const": "reconcile"}, review_required={"const": True}))
        normal = output(p(routing={"const": "normal_handoff"}))["properties"]
        self.assertEqual(normal["call_disposition"], {"enum": ["started", "resumed"]})
        self.assertEqual(normal["transaction"]["properties"]["guard_state"], {"const": "none"})
        present = output(p(operation_existence={"const": "present"}))["properties"]["operation"]["properties"]
        self.assertEqual(present["operation_id"], {"$ref": "common.schema.json#/$defs/safe_identity"})
        self.assertEqual(output(p(historical_result=p(terminal_outcome={"enum": ["committed", "aborted"]}))), p(operation_existence={"const": "present"}))
        nonzero = output(p(exit_code={"enum": [1, 2, 3, 4, 5, 70]}))
        self.assertEqual(nonzero, p(ok={"const": False}))
        self.assertEqual(output(p(exit_code={"const": 4}))["properties"]["routing"], {"enum": ["recover", "review", "reconcile"]})
        self.assertEqual(output(p(routing={"const": "retry_same_request"})), p(error_code={"const": "state_busy"}, formal_operation_created={"const": False}))

    def test_terminal_receipt_domains_exclude_blockers(self):
        common = json.loads(read(BASE + "schemas/common.schema.json"))
        terminal = common["$defs"]["terminal_domain_outcome"]["enum"]
        self.assertEqual(terminal, ["released_to_running_handoff", "released_to_reconciling",
                                    "owner_authorized_abort", "abandoned_before_guard",
                                    "resolution_restored_original_before", "externally_cancelled_guard_publication"])
        self.assertTrue({"blocked_by_effect", "blocked_by_workspace", "identity_drift"} <= set(common["$defs"]["domain_outcome"]["enum"]))
        self.assertTrue(set(terminal).isdisjoint({"blocked_by_effect", "blocked_by_workspace", "identity_drift"}))
        receipt = json.loads(read(BASE + "schemas/terminal-receipt.schema.json"))
        result = result_schema()
        self.assertEqual(receipt["properties"]["domain_outcome"], {"$ref": "common.schema.json#/$defs/terminal_domain_outcome"})
        history_domain = result["properties"]["historical_result"]["properties"]["domain_outcome"]["anyOf"]
        self.assertIn({"$ref": "common.schema.json#/$defs/terminal_domain_outcome"}, history_domain)
        self.assertNotIn({"$ref": "common.schema.json#/$defs/domain_outcome"}, history_domain)

    def test_positive_and_negative_error_routing(self):
        for code, (exit_code, routes) in EXPECTED.items():
            for route in routes:
                value = fixture(code)
                value["routing"] = route
                if route == "fail_closed" and routes[0] != "fail_closed":
                    value["review_required"] = True
                    value["next_actions"] = [RESTRICTED_ACTION]
                with self.subTest(code=code, route=route):
                    assert_projection(json.loads(json.dumps(value)))  # 非零 JSON 可解析
                    for bad_exit in set((0, 1, 2, 3, 4, 5, 70)) - {exit_code}:
                        invalid = copy.deepcopy(value)
                        invalid["exit_code"] = bad_exit
                        invalid["ok"] = bad_exit == 0
                        with self.assertRaises(AssertionError):
                            assert_projection(invalid)
                    invalid = copy.deepcopy(value)
                    invalid["routing"] = "normal_handoff"
                    with self.assertRaises(AssertionError):
                        assert_projection(invalid)

    def test_query_replay_history_and_invocation_creation(self):
        for terminal in ("committed", "aborted"):
            for call in ("queried", "replayed"):
                value = historical(terminal, call)
                assert_projection(value)
                for field, bad in (("formal_operation_created", True), ("routing", "retry_same_request"), ("operation_existence", "absent")):
                    invalid = copy.deepcopy(value)
                    invalid[field] = bad
                    with self.assertRaises(AssertionError):
                        assert_projection(invalid)
        value = historical()
        value.update(error_code="idempotency_conflict", exit_code=2, ok=False,
                     routing="fail_closed", call_disposition="conflict")
        assert_projection(value)  # 本轮零新建 + 既有 committed operation
        value = fixture("operation_not_found")
        value["routing"] = "retry_same_request"
        with self.assertRaises(AssertionError):
            assert_projection(value)
        value = fixture("operation_lookup_incomplete")
        value["operation_existence"] = "absent"
        with self.assertRaises(AssertionError):
            assert_projection(value)

    def test_review_and_recovery_deny_authority_even_exit_zero(self):
        cases = []
        for flag in ("review_required", "workspace", "transaction"):
            value = fixture()
            value["routing"] = "review"
            if flag == "review_required":
                value[flag] = True
            elif flag == "workspace":
                value["workspace_observation"]["review_required"] = True
            else:
                value["transaction"]["requires_recovery"] = True
            cases.append(value)
        for state in REVIEW_STATES:
            value = fixture()
            value["operation_existence"] = "present"
            value["operation"].update(active_plan_kind="original", active_plan_digest="a" * 64)
            value["operation"]["operation_state"] = state
            if state.startswith("resolution_") and state != "resolution_candidate":
                value["operation"].update(active_plan_kind="resolution", resolution_id="resolution-1")
            value["routing"] = "recover"
            cases.append(value)
        for value in cases:
            assert_projection(value)
            invalid = copy.deepcopy(value)
            invalid["authorization"].update(state="normal", credential_authenticated=True, write_authority_granted=True)
            with self.assertRaises(AssertionError):
                assert_projection(invalid)
            invalid = copy.deepcopy(value)
            invalid["routing"] = "normal_handoff"
            with self.assertRaises(AssertionError):
                assert_projection(invalid)

    def test_normal_handoff_reconciling_and_unexpected(self):
        value = historical(call="resumed")
        value["routing"] = "normal_handoff"
        assert_projection(value)
        value["historical_result"]["domain_outcome"] = "released_to_reconciling"
        value.update(exit_code=4, ok=False, routing="reconcile", review_required=True)
        assert_projection(value)
        invalid = copy.deepcopy(value)
        invalid.update(exit_code=0, ok=True, routing="normal_handoff", review_required=False)
        with self.assertRaises(AssertionError):
            assert_projection(invalid)
        value.update(error_code="internal_error", exit_code=70, routing="fail_closed")
        value["next_actions"] = [RESTRICTED_ACTION]
        assert_projection(value)  # unexpected 可与已证明历史提交并存，不回滚
        invalid = copy.deepcopy(value)
        invalid["exit_code"] = 5
        with self.assertRaises(AssertionError):
            assert_projection(invalid)

    def test_regression_detects_old_two_three_inversion(self):
        broken = copy.deepcopy(result_schema())
        for clause in broken["allOf"]:
            codes = clause.get("if", {}).get("properties", {}).get("error_code", {}).get("enum", [])
            if "state_busy" in codes:
                clause["then"]["properties"]["exit_code"] = {"const": 2}
            if "input_invalid" in codes:
                clause["then"]["properties"]["exit_code"] = {"const": 3}
        with self.assertRaises(AssertionError):
            self.assertEqual(schema_error_map(broken), EXPECTED)

    def test_restricted_error_actual_schema_intersections(self):
        schema = result_schema()
        self.assertIn({"if": PRIORITY_IF, "then": PRIORITY_THEN}, schema["allOf"])
        self.assertEqual(schema["$defs"]["restricted_observation"], RESTRICTED_CONDITION)
        for code, (exit_code, routes) in EXPECTED.items():
            with self.subTest(code=code, restricted=True):
                self.assertEqual(mapping_intersection(schema, code, True),
                                 {"fail_closed"} if exit_code != 4 else set(routes))
            with self.subTest(code=code, restricted=False):
                self.assertEqual(mapping_intersection(schema, code, False),
                                 set(routes) if exit_code == 4 else {routes[0]})
        # 不清证据，实际旧 schema 的 authorization/recovery 交集为空。
        broken = copy.deepcopy(schema)
        clause = next(c for c in broken["allOf"] if "authorization_required" in
                      c.get("if", {}).get("properties", {}).get("error_code", {}).get("enum", []))
        clause["then"]["properties"]["routing"] = {"const": "refresh_authority"}
        self.assertEqual(mapping_intersection(broken, "authorization_required", True), set())

    def test_guard_observation_and_normal_handoff_cleanup(self):
        schema = result_schema()
        self.assertEqual(schema["properties"]["transaction"]["properties"]["guard_state"],
                         {"anyOf": [{"$ref": "common.schema.json#/$defs/guard_state"}, {"const": "none"}]})
        normal = next(c["then"]["properties"] for c in schema["allOf"]
                      if c["if"] == P(routing={"const": "normal_handoff"}))
        self.assertEqual(normal["cleanup"], P(
            state={"enum": ["completed", "warning", "not_required"]},
            index_state={"enum": ["completed", "warning", "not_required"]},
            handoff_state={"enum": ["acknowledged", "warning", "not_required"]},
            reservation_state={"enum": ["operation_owned", "reclaimable", "released", "not_required"]}))
        value = historical(call="resumed")
        value["routing"] = "normal_handoff"
        assert_projection(value)
        for field, bad in (("state", "pending"), ("index_state", "pending"),
                           ("handoff_state", "pending"), ("reservation_state", "held")):
            invalid = copy.deepcopy(value)
            invalid["cleanup"][field] = bad
            with self.assertRaises(AssertionError):
                assert_projection(invalid)

    def test_exit_four_recovery_choice_protocol_qualification(self):
        value = fixture("transaction_restricted")
        value.update(operation_existence="present", routing="recover")
        value["operation"].update(operation_state="needs_recovery", active_plan_kind="original", active_plan_digest="a" * 64)
        value["transaction"].update(guard_state="needs_recovery", requires_recovery=True)
        value = complete_evidence(value)
        assert_projection(value)
        self.assertEqual(mapping_intersection(result_schema(), value["error_code"], True), {"recover", "review"})
        self.assertIn(
            "表内 exit != 4 的双 routing 行不是可任选：前者仅无 restricted observation 时使用，后者仅 restricted observation 时使用；exit=4 的 transaction_restricted 仍可按恢复证据选择 recover 或 review。",
            next(line for line in read(BASE + "Protocol_State_Machine.md").splitlines() if line.startswith("1. error_code 非空")),
        )

    def test_complete_recovery_error_examples(self):
        schema = result_schema()
        for code in ("authorization_required", "transaction_guard_changed", "identity_conflict", "state_busy", "preflight_rejected"):
            for evidence in ("needs_recovery", "needs_review", "workspace_review", "guard_only"):
                value = fixture(code)
                value.update(operation_existence="present", routing="fail_closed", next_actions=[RESTRICTED_ACTION])
                value["operation"].update(operation_state="prepared", active_plan_kind="original", active_plan_digest="a" * 64)
                value["transaction"]["guard_state"] = "prepared"
                if evidence in ("needs_recovery", "needs_review"):
                    value["operation"]["operation_state"] = evidence
                    value["transaction"].update(guard_state=evidence, requires_recovery=True)
                elif evidence == "workspace_review":
                    value["workspace_observation"]["review_required"] = True
                else:
                    value["transaction"]["guard_state"] = "needs_review"
                value = complete_evidence(value)
                with self.subTest(code=code, evidence=evidence):
                    self.assertEqual(set(value), set(schema["required"]))
                    for part in ("operation", "historical_result", "transaction", "workspace_observation", "cleanup", "current_observation", "authorization"):
                        self.assertEqual(set(value[part]), set(schema["properties"][part]["required"]))
                    assert_projection(value)
                    self.assertIn(value["routing"], mapping_intersection(schema, code, True))
                    frozen_evidence = copy.deepcopy((value["operation"], value["transaction"], value["workspace_observation"]))
                    for bad_route in (EXPECTED[code][1][0], "retry_same_request", "normal_handoff"):
                        invalid = copy.deepcopy(value)
                        invalid["routing"] = bad_route
                        with self.assertRaises(AssertionError):
                            assert_projection(invalid)
                        self.assertNotIn(bad_route, mapping_intersection(schema, code, True))
                    invalid = copy.deepcopy(value)
                    invalid["next_actions"] = []
                    with self.assertRaises(AssertionError):
                        assert_projection(invalid)
                    self.assertEqual((value["operation"], value["transaction"], value["workspace_observation"]), frozen_evidence)
        busy = fixture("state_busy")
        assert_projection(busy)
        self.assertEqual(mapping_intersection(schema, "state_busy", False), {"retry_same_request"})

    def test_query_and_replay_are_strictly_read_only(self):
        condition = {"properties": {"call_disposition": {"enum": ["queried", "replayed"]}},
                     "required": ["call_disposition"]}
        clauses = [c["then"] for c in result_schema()["allOf"] if c["if"] == condition]
        self.assertEqual(clauses, [{"properties": {field: {"maxItems": 0} for field in
            ("changed_files", "runtime_changed_files", "planned_runtime_changes")}}])
        for call in ("queried", "replayed"):
            for code in (None, "internal_error"):
                value = complete_evidence(historical(terminal="committed", call=call))
                if code:
                    value.update(error_code=code, exit_code=70, ok=False, routing="fail_closed")
                assert_projection(value)
                for field in ("changed_files", "runtime_changed_files", "planned_runtime_changes"):
                    invalid = copy.deepcopy(value)
                    invalid[field] = ["state.json"]
                    with self.subTest(call=call, error=code, field=field), self.assertRaises(AssertionError):
                        assert_projection(invalid)

    def test_resolution_candidate_oracle_keeps_original_pointer(self):
        value = fixture()
        value.update(call_disposition="queried", operation_existence="present", exit_code=4, ok=False,
                     review_required=True, routing="review")
        value["operation"].update(operation_id="op-1", operation_state="resolution_candidate",
                                   active_plan_kind="original", active_plan_digest="a" * 64, resolution_id=None)
        value["transaction"].update(guard_state="resolution_candidate", requires_recovery=True,
                                     guard_operation_id="op-1", guard_revision=1)
        value = complete_evidence(value)
        assert_projection(value)
        invalid = copy.deepcopy(value)
        invalid["operation"].update(active_plan_kind="resolution", resolution_id="resolution-1")
        with self.assertRaises(AssertionError):
            assert_projection(invalid)

    def test_indeterminate_unknown_publish_schema_and_examples(self):
        schema = result_schema()
        self.assertEqual(schema["properties"]["formal_operation_created"], {"type": ["boolean", "null"]})
        self.assertEqual(schema["properties"]["call_disposition"], {"$ref": "common.schema.json#/$defs/call_disposition"})
        common = json.loads(read(BASE + "schemas/common.schema.json"))
        self.assertEqual(common["$defs"]["call_disposition"]["enum"],
                         ["started", "resumed", "replayed", "queried", "preflight_rejected", "conflict", "indeterminate"])
        expected = P(formal_operation_created={"type": "null"}, error_code={"const": "internal_error"},
            exit_code={"const": 70}, routing={"const": "fail_closed"}, operation_existence={"enum": ["unknown", "present"]},
            authorization=P(write_authority_granted={"const": False}))
        self.assertIn({"if": P(call_disposition={"const": "indeterminate"}), "then": expected}, schema["allOf"])
        self.assertIn({"if": P(formal_operation_created={"type": "null"}), "then": P(call_disposition={"const": "indeterminate"})}, schema["allOf"])
        for preserve_history in (False, True):
            value = historical() if preserve_history else fixture("internal_error")
            value.update(error_code="internal_error", exit_code=70, ok=False, routing="fail_closed",
                         call_disposition="indeterminate", formal_operation_created=None)
            value = complete_evidence(value)
            assert_projection(value)
            self.assertEqual(set(value), set(schema["required"]))
            self.assertEqual(value["historical_result"]["business_committed"], preserve_history)
            for field, bad in (("formal_operation_created", False), ("formal_operation_created", True),
                               ("call_disposition", "queried"), ("operation_existence", "absent"),
                               ("error_code", "authorization_required"), ("exit_code", 5), ("routing", "retry_same_request")):
                invalid = copy.deepcopy(value)
                invalid[field] = bad
                with self.subTest(history=preserve_history, field=field), self.assertRaises(AssertionError):
                    assert_projection(invalid)
            invalid = copy.deepcopy(value)
            invalid["authorization"].update(state="normal", credential_authenticated=True, write_authority_granted=True)
            with self.assertRaises(AssertionError):
                assert_projection(invalid)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-ref", help="只读 git show；历史缺陷预期 exit=1")
    args = parser.parse_args()
    BASELINE = args.baseline_ref
    print("Bounded contract regression; NOT full Draft 2020-12 instance validation / Phase B", flush=True)
    unittest.main(argv=[__file__], verbosity=2)
