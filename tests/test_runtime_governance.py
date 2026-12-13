"""Deterministic local-only runtime and history regression fixtures."""

import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from argparse import Namespace
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import acf
from ai_context_framework import observability as logs
from ai_context_framework.commands.log import quiet_success
from ai_context_framework.commands.log_gc import remove_candidate


class RuntimeGovernanceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        old = os.environ.get("ACF_HOME")
        if old is None:
            self.addCleanup(os.environ.pop, "ACF_HOME", None)
        else:
            self.addCleanup(os.environ.__setitem__, "ACF_HOME", old)
        self.home = self.base / "home"
        os.environ["ACF_HOME"] = str(self.home)
        self.root = self.base / "example"
        self.ctx = self.root / "docs/ai"

    def cli(self, *args, code=0):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            result = acf.main([*map(str, args), "--json"])
        self.assertEqual(result, code, err.getvalue() or out.getvalue()[:400])
        return json.loads(out.getvalue())

    def init(self):
        self.cli("init", self.ctx, "--profile", "minimal")

    def test_rotation_bounds_and_all_readers(self):
        self.init()
        self.cli("log", "prune", self.root, "--days", 0)
        path = logs.usage_log_path(self.root)
        self.assertEqual(logs.ROTATE_BYTES, 2 * 1024 * 1024)
        for i in range(6):
            event = {"command": f"event-{i}", "ok": True, "timestamp": f"2020-02-0{i+1}T00:00:00Z"}
            logs.append_usage_event(self.root, dict(event, padding="x" * 1_100_000))
        self.assertEqual({p.name for p in path.parent.iterdir()}, set(logs.LOG_NAMES))
        self.assertTrue(all(p.stat().st_size <= logs.ROTATE_BYTES for p in logs.usage_volumes(path)))
        expected = ["event-3", "event-4", "event-5"]
        self.assertEqual([e["command"] for e in self.cli("log", "tail", self.root, "--all")["events"]], expected)
        self.assertEqual(self.cli("log", "summarize", self.root)["event_count"], 3)
        self.assertEqual(self.cli("log", "status", self.root)["event_count"], 3)
        self.assertEqual(self.cli("log", "projects")["raw_event_count"], 3)
        self.assertEqual(self.cli("log", "prune", self.root, "--days", 0)["removed_count"], 3)
        self.assertEqual(logs.read_usage_events(self.root), [])
        for i in range(2):
            logs.append_usage_event(self.root, {"timestamp": "2010-01-01T00:00:00Z", "command": "write"})
            path.replace(path.with_name(f"usage.jsonl.{i+1}"))
        shutil.rmtree(self.root)
        self.assertEqual(self.cli("log", "projects", "--include-unresolved")["raw_event_count"], 2)
        self.assertEqual(self.cli("log", "gc", "--include-log-only-orphans")["candidates"][0]["event_count"], 2)

    def test_repo_group_does_not_reassign_state_or_legacy_events(self):
        self.init()
        def git(*args):
            subprocess.run(["git", "-C", str(self.root), *args], check=True, capture_output=True)
        git("init", "-b", "main")
        git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "--allow-empty", "-m", "fixture")
        other = self.base / "linked"
        git("worktree", "add", "--detach", str(other))
        for root in (self.root, other):
            logs.append_usage_event(root, {"command": "test", "ok": True})
        self.assertNotEqual(logs.usage_project_dir(self.root), logs.usage_project_dir(other))
        self.assertIsNone(logs.repository_id(self.base))
        repo_id = logs.repository_id(self.root)
        self.assertTrue(repo_id)
        self.assertEqual(repo_id, logs.repository_id(other))
        legacy = logs.usage_log_path(self.base / "legacy")
        legacy.parent.mkdir(parents=True)
        legacy.write_bytes(b'{"command":"old"}\n')
        groups = self.cli("log", "projects", "--by-repo")["projects"]
        self.assertEqual(sum(g["event_count"] for g in groups), 4)
        item = next(g for g in groups if g["repo_id"] == repo_id)
        self.assertEqual((item["project_count"], item["event_count"]), (2, 2))
        self.assertEqual(self.cli("log", "summarize", "--repo-id", repo_id)["event_count"], 2)
        self.assertEqual(legacy.read_bytes(), b'{"command":"old"}\n')

    def test_noise_policy_and_full_opt_in(self):
        self.init()
        for args in [("status", self.root), ("check", self.ctx), ("next", self.ctx), ("archive", "list", self.ctx)]:
            self.cli(*args)
        self.assertEqual([e["command"] for e in logs.read_usage_events(self.root)], ["init"])
        self.cli("workstream", "authorization", "list", self.ctx)
        self.cli("next", self.ctx, "--workstream", "WS999", code=2)
        self.cli("new", "worklog", self.ctx, "--summary", "one", "--date", "2026-01-01")
        self.cli("new", "worklog", self.ctx, "--summary", "two", "--date", "2026-01-01", code=3)
        events = logs.read_usage_events(self.root)
        self.assertEqual([e["exit_code"] for e in events], [0, 0, 2, 0, 3])
        self.assertEqual(events[-1]["error_code"], "TARGET_EXISTS_APPEND_REQUIRED")
        self.assertEqual(events[1]["command"], "workstream authorization")
        self.cli("log", "enable", self.ctx, "--full")
        self.cli("status", self.root)
        self.assertEqual(logs.read_usage_events(self.root)[-1]["command"], "status")
        self.cli("log", "enable", self.ctx)
        self.cli("check", self.ctx)
        self.assertEqual(logs.read_usage_events(self.root)[-1]["command"], "status")
        args = Namespace(command="continuation", continuation_command="status")
        self.assertTrue(quiet_success(args, 0))
        self.assertFalse(quiet_success(args, 3))
        execution = Namespace(command="continuation", continuation_command="execution",
                              _acf_result_payload={"command": {"kind": "child"}})
        self.assertFalse(quiet_success(execution, 0))
        for name in ("heartbeat", "release", "claim", "checkpoint", "recover"):
            args.continuation_command = name
            self.assertFalse(quiet_success(args, 0))

    def orphan(self, name):
        root = self.base / name
        logs.append_usage_event(root, {"timestamp": "2010-01-01T00:00:00Z", "command": "write"})
        return logs.usage_project_dir(root)

    def test_orphans_preflight_and_locked_recheck(self):
        valid = self.orphan("ordinary")
        retired = self.orphan("retired")
        (retired / "observer").mkdir()
        (retired / "observer/observer_status.json").write_text(json.dumps({
            "project_id": retired.name, "schema_version": "acf.observer.status.v1"}), encoding="utf-8")
        protected = []
        for name in ("continuation", "closeout", "other", "observer"):
            entry = self.orphan(name)
            (entry / name).mkdir()
            protected.append(entry)
        for name in ("usage.lock", "unknown", "logs/usage.jsonl.3", "logs/write.lock"):
            entry = self.orphan(name.replace("/", "-"))
            (entry / name).write_text("keep", encoding="utf-8")
            protected.append(entry)
        protected.append(self.orphan("recent"))
        logs.append_usage_event(self.base / "recent", {"timestamp": logs.utc_now_iso()})
        protected.append(self.orphan("present"))
        (self.base / "present").mkdir()
        protected.append(self.orphan("malformed"))
        with (protected[-1] / "logs/usage.jsonl").open("ab") as handle:
            handle.write(b"invalid\n")
        args = ("log", "gc", "--include-log-only-orphans")
        self.assertEqual(self.cli("log", "gc")["candidate_count"], 0)
        with patch("ai_context_framework.commands.gc_namespace.anchor_available", return_value=False):
            blocked = self.cli(*args, "--dry-run")
            self.assertEqual(blocked["candidate_count"], 0)
            self.assertGreaterEqual(blocked["blocker_counts"]["anchor_unavailable"], 2)
        plan = self.cli(*args, "--dry-run")
        self.assertEqual({r["project_id"] for r in plan["candidates"]}, {valid.name, retired.name})
        self.assertTrue(valid.exists())
        (valid / "closeout").mkdir()
        with self.assertRaises(SystemExit):
            remove_candidate(valid, 30, datetime.now(timezone.utc), True)
        self.assertTrue((valid / "logs/usage.jsonl").exists())
        result = self.cli(*args, "--apply")
        self.assertEqual(result["removed_project_ids"], [retired.name])
        self.assertTrue(all(p.exists() for p in [valid, *protected]))

    def test_archival_cycles_and_history_windows(self):
        self.init()
        baseline = self.cli("next", self.root)["global_context_files"]
        # A copied CRLF template may be reset with native LF on Linux.
        original = {rel: (self.ctx / rel).read_text(encoding="utf-8") for rel in baseline}
        sizes = set()
        with patch.object(logs, "ROTATE_BYTES", 4096):
            for i in range(1, 24):
                task = f"T{i:03}"
                current = self.ctx / "active/Current_Task.md"
                current.write_text(f"## 当前任务状态\n\nDone\n\n## 任务名称\n\nCycle {i}\n\n## 子任务 ID\n\n{task}\n",
                                   encoding="utf-8")
                self.cli("archive", "current-task", self.ctx, "--reason", "completed")
                self.cli("new", "worklog", self.ctx, "--date", f"2026-02-{i:02}", "--summary", task)
                sizes.add(sum((self.ctx / rel).stat().st_size for rel in baseline))
            self.assertLessEqual(sum(p.stat().st_size for p in logs.usage_volumes(logs.usage_log_path(self.root))), 3 * 4096)
        self.assertEqual(len(sizes), 1)
        self.assertLessEqual(max(sizes), 6 * 1024)
        self.assertEqual({rel: (self.ctx / rel).read_text(encoding="utf-8") for rel in baseline}, original)
        self.assertEqual(self.cli("check", self.ctx, "--strict", "--budget")["context_warnings"], [])
        for group, key, kind in (("archive", "archives", "Task"), ("worklog", "worklogs", "Worklog")):
            args = (group, "list", self.ctx)
            page = self.cli(*args)
            self.assertEqual(page["returned_count"], 20)
            self.assertEqual(page["next_offset"], 20)
            self.assertEqual(len(self.cli(*args, "--all")[key]), 23)
            self.assertEqual(self.cli(*args, "--type", kind, "--task-id", "T003")["total_count"], 1)
        self.assertEqual(self.cli("worklog", "list", self.ctx)["worklogs"][0]["日期"], "2026-02-23")
        self.assertEqual(self.cli("worklog", "list", self.ctx, "--date", "2026-02-02")["total_count"], 1)

    def test_retention_warnings_are_advisory(self):
        self.init()
        feedback = self.ctx / "active/Feedback_Inbox.md"
        with feedback.open("a", encoding="utf-8") as f:
            f.write("| F001 | Done | Bug | Resolved | test | fixed |\n")
        rules = self.ctx / "rules/Always_Active.md"
        with rules.open("a", encoding="utf-8") as f:
            f.write("x" * 17000)
        before = rules.read_bytes()
        plan = self.ctx / "active/Task_Plan.md"
        plan.write_text(plan.read_text(encoding="utf-8").replace("Empty", "Done"), encoding="utf-8")
        codes = {"active_file_growth", "closed_feedback_retained", "task_plan_terminal_retained"}
        audit = self.cli("audit", "context", self.ctx)
        self.assertTrue(codes <= {item["kind"] for item in audit["candidates"]})
        doctor = self.cli("doctor", self.ctx)
        self.assertTrue(codes <= {item["code"] for item in doctor["findings"]})
        self.assertEqual(rules.read_bytes(), before)
