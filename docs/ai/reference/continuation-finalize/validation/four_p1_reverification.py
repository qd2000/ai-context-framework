"""Reverify the four historical P1 findings against actual v1 source and contracts.

Only selected pure loader functions execute, with an in-memory _read_json stub.
No runtime modules, CLI mutation, production store, or new dependency is used.
"""
import ast
import copy
import json
from pathlib import Path
from types import SimpleNamespace
import unittest

import closure_contract_regression as closure
import migration_contract_regression as migration

ROOT = Path(__file__).resolve().parents[5]
BASE = Path(__file__).resolve().parent.parent
CHECKPOINT_FIELDS = (
    "status", "stage", "next_action", "completed", "constraints",
    "supersede_constraints", "evidence_refs", "open_questions",
    "resolve_open_questions", "plan_refs", "verification",
)


class LoaderError(ValueError):
    def __init__(self, message, **details):
        super().__init__(message)


def selected_source(relative, names):
    """Extract exact named definitions; never execute a module's imports/init."""
    source = (ROOT / relative).read_text(encoding="utf-8")
    tree = ast.parse(source)
    selected = {}
    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            name = node.name
        elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            name = node.target.id
        else:
            continue
        if name in names:
            selected[name] = ast.get_source_segment(source, node)
    assert set(selected) == set(names), "source baseline definitions changed"
    return "from __future__ import annotations\n" + "\n".join(selected.values())


def actual_v1_loader(raw):
    workspace_names = {
        "DEFAULT_INTERVAL_MINUTES", "DEFAULT_LEASE_TTL_MINUTES",
        "DEFAULT_RENEW_INTERVAL_MINUTES", "DEFAULT_HEARTBEAT_INTERVAL_MINUTES",
        "DEFAULT_STALE_AFTER_MINUTES", "LONG_RUNNING_LEASE_TTL_MINUTES",
        "LONG_RUNNING_RENEW_INTERVAL_MINUTES", "LONG_RUNNING_HEARTBEAT_INTERVAL_MINUTES",
        "LONG_RUNNING_STALE_AFTER_MINUTES", "MAX_LEASE_TTL_MINUTES",
        "TIMING_PROFILES", "validate_timing_values",
    }
    env = {"Path": Path, "ContinuationError": LoaderError,
           "_read_json": lambda *args, **kwargs: copy.deepcopy(raw),
           "_continuation": lambda: SimpleNamespace(ContinuationError=LoaderError)}
    exec(compile(selected_source("ai_context_framework/commands/continuation_workspace.py", workspace_names),
                 "actual-v1-timing", "exec"), env)
    env["continuation_workspace_commands"] = SimpleNamespace(validate_timing_values=env["validate_timing_values"])
    exec(compile(selected_source("ai_context_framework/continuation_inventory.py",
                                 {"DEFAULT_WORK_SELECTION_MODE", "WORK_SELECTION_MODES"}),
                 "actual-v1-work-selection", "exec"), env)
    exec(compile(selected_source("ai_context_framework/commands/continuation.py",
                                 {"CONTROL_SCHEMA", "MAX_TEXT_BYTES", "_validate_text",
                                  "_validate_work_selection_mode", "_load_control"}),
                 "actual-v1-loader", "exec"), env)
    return env["_load_control"]({"control": "in-memory-only"}, ROOT)


class FourP1Reverification(unittest.TestCase):
    def test_v1_loader_default_boundaries_and_raw_generation_preservation(self):
        profiles = migration.DEFAULT_RULES["timing_profile_if_absent_null_or_blank"]
        timing_cases = [profiles["standard"], profiles["long-running"]]
        timing_cases += [dict(interval_minutes=37, lease_ttl_minutes=211,
                              renew_interval_minutes=renew) for renew in (1, 2, 3, 19, 20, 21, 43)]
        for timing in timing_cases:
            for generation in (None, 0, 41):
                with self.subTest(timing=timing, generation=generation):
                    raw = migration.sample_source()
                    raw["workspace_root"] = str(ROOT)
                    for field in ("work_selection_mode", "heartbeat_interval_minutes",
                                  "stale_after_minutes", "timing_profile", "generation"):
                        raw.pop(field, None)
                    raw.update(timing)
                    if generation is not None:
                        raw["generation"] = generation
                    before = copy.deepcopy(raw)
                    loaded = actual_v1_loader(raw)
                    snap = migration.make_snapshot(raw)
                    config = migration.make_config(snap)
                    control = migration.make_control(snap, config)
                    self.assertEqual(raw, before)
                    self.assertEqual(snap["source_control"], before)
                    self.assertEqual({field: config[field] for field in migration.CONFIG_FIELDS},
                                     {field: loaded[field] for field in migration.CONFIG_FIELDS})
                    self.assertEqual(control["preserved_generation"], loaded.get("generation", 0))
                    migration.verify_generation_mapping(snap, control)
                    changed = copy.deepcopy(control)
                    changed["preserved_generation"] += 1
                    changed["record_digest"] = migration.digest("control_record_digest", changed)
                    with self.assertRaises(AssertionError):
                        migration.verify_generation_mapping(snap, changed)
        for invalid in (True, False, -1, "41", None):
            raw = migration.sample_source()
            raw.update(workspace_root=str(ROOT), generation=invalid)
            with self.subTest(invalid_generation=invalid), self.assertRaises(LoaderError):
                actual_v1_loader(raw)

    def test_complete_checkpoint_source_inventory_and_every_field_digest_binding(self):
        source = (ROOT / "ai_context_framework/commands/continuation.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        checkpoint = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                          and node.name == "continuation_checkpoint_command")
        updates = next(node.value for node in ast.walk(checkpoint) if isinstance(node, ast.Assign)
                       and any(isinstance(target, ast.Name) and target.id == "updates" for target in node.targets))
        fields = {key.value for key in updates.keys} | {
            "status", "stage", "next_action", "supersede_constraints", "resolve_open_questions"}
        self.assertEqual(fields, set(CHECKPOINT_FIELDS))
        payload = closure.fixture("request-payload")
        spec = closure.specs()["request_digest"]
        original = closure.digest(spec, payload)
        for field in CHECKPOINT_FIELDS:
            with self.subTest(field=field):
                changed = copy.deepcopy(payload)
                if field == "status":
                    changed["checkpoint"][field] = "reconciling"
                elif field in ("stage", "next_action"):
                    changed["checkpoint"][field] = "changed input"
                else:
                    changed["checkpoint"][field].append("new exact input")
                self.assertNotEqual(original, closure.digest(spec, changed))

    def test_abort_publication_proof_and_terminal_replay_are_separate(self):
        records = json.loads((BASE / "validation/schema-instances/guard-publication.cases.json").read_text(encoding="utf-8"))
        no_guard = next(case["instance"] for case in records["cases"] if case["name"] == "not-attempted-before-marker")
        args = dict(identity_matches=True, guard_present=False, receipt_present=False, all_before=True)
        self.assertEqual(closure.candidate_without_guard_decision(no_guard, **args), "abandoned_before_guard")
        for state, revision in (("publish_intent", 1), ("published", 2), ("cancelled", 2), ("not_attempted", 1)):
            self.assertEqual(closure.candidate_without_guard_decision(dict(no_guard, state=state, revision=revision), **args),
                             "needs_review")
        self.assertEqual(closure.candidate_without_guard_decision(no_guard, **dict(args, receipt_present=True)),
                         "recover_same_terminal_operation")
        owner = dict(guard_state="prepared", plan_kind="original", commit_started=False, commit_started_at=None,
                     capability_valid=True, all_before=True, publication_lineage_valid=True)
        self.assertTrue(closure.owner_abort_eligible(**owner))
        for changes in ({"guard_state": "needs_review"}, {"guard_state": "needs_recovery"},
                        {"commit_started_at": "2026-10-04T00:00:00Z"}, {"publication_lineage_valid": False}):
            self.assertFalse(closure.owner_abort_eligible(**dict(owner, **changes)))

    def test_legacy_force_orphan_v2_authority_refuses_with_absent_or_v1_control(self):
        cases = json.loads((BASE / "validation/legacy-init-force-counterexamples.json").read_text(encoding="utf-8"))
        orphan_cases = [case for case in cases["cases"] if case["precondition"].get("v2_authority_present")]
        self.assertEqual({case["artifact_family"] for case in orphan_cases},
                         {"migration", "guard-publication", "candidate", "guard", "receipt", "reservation"})
        for case in orphan_cases:
            with self.subTest(case=case["name"]):
                self.assertEqual(closure.legacy_init_force_decision(**case["precondition"]), "refuse_zero_namespace_writes")
                self.assertEqual(case["side_effects"], {"mkdir": 0, "write": 0, "replace": 0, "unlink": 0})


if __name__ == "__main__":
    unittest.main(verbosity=2)
