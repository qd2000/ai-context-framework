from __future__ import annotations

import io
import hashlib
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Mapping
from unittest.mock import patch

import acf
from ai_context_framework import (
    continuation_directive_archive,
    continuation_directives,
    continuation_inventory,
    continuation_legacy_writer,
    continuation_rounds,
    continuation_transaction,
    continuation_workspace,
)
from ai_context_framework.commands import continuation, continuation_workspace as continuation_workspace_command
from ai_context_framework.observability import usage_log_path
from ai_context_framework.runtime_parts.archive_workstream import render_workstream_index


class ContinuationCliTests(unittest.TestCase):
    def setUp(self) -> None:
        self._home = tempfile.TemporaryDirectory()
        self._repo = tempfile.TemporaryDirectory()
        self.previous_home = os.environ.get("ACF_HOME")
        os.environ["ACF_HOME"] = self._home.name
        self.root = Path(self._repo.name).resolve()
        self._git("init", "-b", "main")
        self._git("config", "user.name", "ACF Continuation Test")
        self._git("config", "user.email", "acf-continuation@example.invalid")
        (self.root / "README.md").write_text("continuation\n", encoding="utf-8")
        self._git("add", "README.md")
        self._git("commit", "-m", "test: init")

    def tearDown(self) -> None:
        if self.previous_home is None:
            os.environ.pop("ACF_HOME", None)
        else:
            os.environ["ACF_HOME"] = self.previous_home
        self._repo.cleanup()
        self._home.cleanup()

    def _git(self, *args: str) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(
            ["git", *args],
            cwd=self.root,
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if result.returncode != 0:
            self.fail(result.stderr or result.stdout)
        return result

    @staticmethod
    def _handle_only_args(args: list[str]) -> list[str]:
        """Adapt older behavior fixtures to the current owner-file-only CLI."""

        if "--owner-file" not in args:
            return list(args)
        normalized: list[str] = []
        index = 0
        while index < len(args):
            if args[index] in {"--lease-id", "--generation"} and index + 1 < len(args):
                index += 2
                continue
            normalized.append(args[index])
            index += 1
        return normalized

    def run_raw_json(self, args: list[str]) -> tuple[int, dict[str, object], str]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = acf.main([*args, "--json"])
        raw = stdout.getvalue().strip()
        self.assertTrue(raw, stderr.getvalue())
        return code, json.loads(raw), stderr.getvalue()

    def run_json(self, args: list[str]) -> tuple[int, dict[str, object], str]:
        return self.run_raw_json(self._handle_only_args(args))

    def init_task(self, task_id: str = "WS900") -> dict[str, object]:
        code, payload, stderr = self.run_json(
            [
                "continuation",
                "init",
                str(self.root),
                "--task-id",
                task_id,
                "--title",
                "Continuation test",
                "--objective",
                "Validate model-agnostic bounded continuation.",
                "--next-action",
                "Run gate one.",
                "--plan-ref",
                "docs/ai/active/Task_Plan.md",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{payload}")
        self.assertTrue(payload["ok"])
        return payload

    def owner_flags(self, claim: dict[str, object]) -> list[str]:
        owner_context = claim["owner_context"]
        self.assertIsInstance(owner_context, dict)
        return [
            "--owner-file",
            str(owner_context["handle"]),
        ]

    @staticmethod
    def _rewrite_owner_context(handle: Path, payload: dict[str, object]) -> None:
        """Tamper with a capability without introducing a POSIX-only mode failure."""

        mode = None
        if os.name != "nt":
            mode = handle.stat().st_mode & 0o777
        continuation._write_json(handle, payload)
        if mode is not None:
            os.chmod(handle, mode)

    @staticmethod
    def _file_snapshot(paths: list[Path]) -> dict[Path, bytes | None]:
        return {path: path.read_bytes() if path.exists() else None for path in paths}

    def _assert_file_snapshot(self, expected: dict[Path, bytes | None]) -> None:
        for path, content in expected.items():
            with self.subTest(path=str(path)):
                if content is None:
                    self.assertFalse(path.exists())
                else:
                    self.assertTrue(path.is_file())
                    self.assertEqual(content, path.read_bytes())

    def _prepare_recoverable_effect_task(
        self,
        task_id: str,
    ) -> tuple[Path, dict[str, object], dict[str, object]]:
        init = self.init_task(task_id)
        state_dir = Path(str(init["state_dir"]))
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                task_id,
                "--runner-id",
                "runner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        code, prepared, stderr = self.run_json(
            [
                "continuation",
                "effect",
                "prepare",
                str(self.root),
                "--task-id",
                task_id,
                *self.owner_flags(claim),
                "--key",
                "rollback-effect",
                "--kind",
                "external-job",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{prepared}")

        lease_path = state_dir / "lease.json"
        lease = json.loads(lease_path.read_text(encoding="utf-8"))
        lease["issued_at"] = continuation._iso(continuation._now() - timedelta(minutes=60))
        lease["last_heartbeat_at"] = continuation._iso(
            continuation._now() - timedelta(minutes=31)
        )
        continuation._write_json(lease_path, lease)

        code, attempt, stderr = self.run_json(
            [
                "continuation",
                "coordination",
                "attempt",
                str(self.root),
                "--task-id",
                task_id,
                "--runner-id",
                "runner-b",
                "--objective-summary",
                "Recover the reviewed interrupted owner.",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{attempt}")
        self.assertIsNotNone(attempt["challenge"])
        coordination_path = state_dir / "coordination.json"
        coordination_state = json.loads(coordination_path.read_text(encoding="utf-8"))
        for challenge in coordination_state["challenges"]:
            challenge["opened_at"] = continuation._iso(
                continuation._now() - timedelta(minutes=2)
            )
            challenge["deadline_at"] = continuation._iso(
                continuation._now() - timedelta(minutes=1)
            )
        continuation._write_json(coordination_path, coordination_state)
        code, coordination_status, stderr = self.run_json(
            [
                "continuation",
                "coordination",
                "status",
                str(self.root),
                "--task-id",
                task_id,
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{coordination_status}")
        self.assertTrue(coordination_status["timed_out_challenge_ids"])

        code, reconciled, stderr = self.run_json(
            [
                "continuation",
                "reconcile",
                str(self.root),
                "--task-id",
                task_id,
                "--owner-ended",
                "--evidence-ref",
                "scheduler:runner-a-ended",
                "--effect-key",
                "rollback-effect",
                "--effect-terminal-status",
                "failed",
                "--effect-not-started",
                "--effect-evidence-ref",
                "scheduler:submit-never-started",
                "--reason",
                "Scheduler proved the old owner ended and submit never started.",
                "--record",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{reconciled}")
        self.assertTrue(reconciled["eligible_for_recover"], reconciled)
        return state_dir, claim, reconciled

    def open_challenge(
        self,
        attempt: dict[str, object],
        *,
        task_id: str = "WS908",
    ) -> dict[str, object]:
        attempt_payload = attempt["attempt"]
        self.assertIsInstance(attempt_payload, dict)
        code, challenge, stderr = self.run_json(
            [
                "continuation",
                "coordination",
                "challenge",
                str(self.root),
                "--task-id",
                task_id,
                "--attempt-id",
                str(attempt_payload["attempt_id"]),
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{challenge}")
        return challenge

    def test_init_and_doctor_use_user_global_state_without_dirtying_repo(self) -> None:
        init = self.init_task()
        state_dir = Path(str(init["state_dir"]))
        self.assertTrue((state_dir / "control.json").is_file())
        self.assertTrue((state_dir / "state.json").is_file())
        self.assertFalse((state_dir / "rounds.json").exists())
        self.assertFalse((state_dir / "effects.json").exists())
        self.assertEqual("", self._git("status", "--porcelain").stdout)

        code, doctor, stderr = self.run_json(
            ["continuation", "doctor", str(self.root), "--task-id", "WS900"]
        )
        self.assertEqual(0, code, f"{stderr}\n{doctor}")
        self.assertTrue(doctor["ok"])
        self.assertTrue(doctor["can_claim"])
        self.assertEqual("ready", doctor["state"]["status"])
        self.assertEqual("local_first", doctor["control"]["history_policy"])
        self.assertEqual("mission_wide", doctor["control"]["work_selection_mode"])

        events = [
            json.loads(line)
            for line in usage_log_path(self.root).read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        self.assertTrue(any(event.get("command") == "continuation init" for event in events))
        self.assertTrue(any(event.get("command") == "continuation doctor" for event in events))

    def test_list_reports_acf_home_identity_schema_and_timing_contract(self) -> None:
        init = self.init_task()
        code, payload, stderr = self.run_json(
            ["continuation", "list", str(self.root), "--task-id", "WS900"]
        )
        self.assertEqual(0, code, f"{stderr}\n{payload}")
        self.assertEqual("current_project", payload["scope"])
        self.assertEqual(str(Path(self._home.name).resolve()), payload["acf_home"])
        self.assertEqual(1, payload["task_count"])
        task = payload["tasks"][0]
        self.assertEqual("WS900", task["task_id"])
        self.assertIsNone(task["workstream_id"])
        self.assertEqual(str(self.root), task["workspace_root"])
        self.assertEqual("standard", task["timing_profile"])
        self.assertEqual("mission_wide", task["work_selection_mode"])
        self.assertEqual("current", task["compatibility"])
        self.assertFalse(task["migration_required"])
        self.assertEqual(
            continuation_workspace.WORKSPACE_SCHEMA,
            task["schemas"]["workspace.json"]["schema_version"],
        )
        self.assertEqual(
            [continuation_workspace.WORKSPACE_SCHEMA],
            payload["schema_contract"]["workspace.json"]["current"],
        )
        self.assertEqual(
            ["acf.continuation.directive-journal.v1"],
            payload["schema_contract"]["directives.json"]["current"],
        )

        code, doctor, stderr = self.run_json(
            ["continuation", "doctor", str(self.root), "--task-id", "WS900"]
        )
        self.assertEqual(0, code, f"{stderr}\n{doctor}")
        self.assertEqual("current", doctor["state_compatibility"]["compatibility"])
        self.assertFalse(doctor["state_compatibility"]["migration_required"])
        self.assertEqual(str(init["state_dir"]), str(task["state_dir"]))

    def test_work_selection_mode_round_trips_through_init_configure_list_and_doctor(self) -> None:
        code, initialized, stderr = self.run_json(
            [
                "continuation",
                "init",
                str(self.root),
                "--task-id",
                "WS901",
                "--title",
                "Continuation mode test",
                "--objective",
                "Validate stable work-selection configuration.",
                "--work-selection-mode",
                "authority_cursor_locked",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{initialized}")
        self.assertEqual("authority_cursor_locked", initialized["work_selection_mode"])
        state_dir = Path(str(initialized["state_dir"]))
        control = json.loads((state_dir / "control.json").read_text(encoding="utf-8"))
        self.assertEqual("authority_cursor_locked", control["work_selection_mode"])

        code, listed, stderr = self.run_json(
            ["continuation", "list", str(self.root), "--task-id", "WS901"]
        )
        self.assertEqual(0, code, f"{stderr}\n{listed}")
        self.assertEqual("authority_cursor_locked", listed["tasks"][0]["work_selection_mode"])

        code, configured, stderr = self.run_json(
            [
                "continuation",
                "configure",
                str(self.root),
                "--task-id",
                "WS901",
                "--work-selection-mode",
                "mission_wide",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{configured}")
        self.assertEqual("authority_cursor_locked", configured["previous"]["work_selection_mode"])
        self.assertEqual("mission_wide", configured["work_selection_mode"])
        self.assertEqual("mission_wide", configured["control"]["work_selection_mode"])

        code, doctor, stderr = self.run_json(
            ["continuation", "doctor", str(self.root), "--task-id", "WS901"]
        )
        self.assertEqual(0, code, f"{stderr}\n{doctor}")
        self.assertEqual("mission_wide", doctor["control"]["work_selection_mode"])

    def test_legacy_control_without_work_selection_mode_reads_as_mission_wide(self) -> None:
        initialized = self.init_task("WS902")
        state_dir = Path(str(initialized["state_dir"]))
        control_path = state_dir / "control.json"
        control = json.loads(control_path.read_text(encoding="utf-8"))
        control.pop("work_selection_mode")
        control_path.write_text(
            json.dumps(control, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

        code, doctor, stderr = self.run_json(
            ["continuation", "doctor", str(self.root), "--task-id", "WS902"]
        )
        self.assertEqual(0, code, f"{stderr}\n{doctor}")
        self.assertEqual("mission_wide", doctor["control"]["work_selection_mode"])
        self.assertNotIn("work_selection_mode", json.loads(control_path.read_text(encoding="utf-8")))

        code, listed, stderr = self.run_json(
            ["continuation", "list", str(self.root), "--task-id", "WS902"]
        )
        self.assertEqual(0, code, f"{stderr}\n{listed}")
        self.assertEqual("mission_wide", listed["tasks"][0]["work_selection_mode"])

    def test_invalid_work_selection_mode_fails_closed(self) -> None:
        initialized = self.init_task("WS903")
        state_dir = Path(str(initialized["state_dir"]))
        control_path = state_dir / "control.json"
        control = json.loads(control_path.read_text(encoding="utf-8"))
        control["work_selection_mode"] = "not-a-mode"
        control_path.write_text(
            json.dumps(control, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

        code, doctor, _ = self.run_json(
            ["continuation", "doctor", str(self.root), "--task-id", "WS903"]
        )
        self.assertEqual(2, code)
        self.assertEqual("control_invalid", doctor["error_code"])

        code, listed, stderr = self.run_json(
            ["continuation", "list", str(self.root), "--task-id", "WS903"]
        )
        self.assertEqual(0, code, f"{stderr}\n{listed}")
        self.assertEqual("blocked", listed["tasks"][0]["compatibility"])
        self.assertIn("control.json", listed["tasks"][0]["blocked_files"])
        self.assertIsNone(listed["tasks"][0]["work_selection_mode"])

    def test_work_selection_mode_configure_refuses_active_lease(self) -> None:
        initialized = self.init_task("WS904")
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS904",
                "--runner-id",
                "mode-owner",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")

        code, refused, stderr = self.run_json(
            [
                "continuation",
                "configure",
                str(self.root),
                "--task-id",
                "WS904",
                "--work-selection-mode",
                "authority_cursor_locked",
            ]
        )
        self.assertEqual(3, code, f"{stderr}\n{refused}")
        self.assertEqual("continuation_busy", refused["error_code"])
        state_dir = Path(str(initialized["state_dir"]))
        control = json.loads((state_dir / "control.json").read_text(encoding="utf-8"))
        self.assertEqual("mission_wide", control["work_selection_mode"])

    def test_directive_inbox_is_user_level_append_only_and_lifecycle_is_auditable(self) -> None:
        init = self.init_task()
        baseline = self._git("status", "--porcelain").stdout

        code, added, stderr = self.run_json(
            [
                "continuation",
                "directive",
                "add",
                str(self.root),
                "--task-id",
                "WS900",
                "--kind",
                "requirement",
                "--priority",
                "80",
                "--text",
                "Add a durable project narrative to the dashboard.",
                "--evidence-ref",
                "plan:WS012.4",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{added}")
        directive = added["directive"]
        directive_id = str(directive["id"])
        self.assertEqual("pending", directive["status"])
        self.assertEqual(1, added["directive_context"]["pending_count"])
        journal_path = Path(str(added["journal_path"]))
        self.assertEqual(Path(str(init["state_dir"])) / "directives.json", journal_path)
        self.assertTrue(journal_path.is_file())
        self.assertEqual(baseline, self._git("status", "--porcelain").stdout)

        code, listed, stderr = self.run_json(
            [
                "continuation",
                "directive",
                "list",
                str(self.root),
                "--task-id",
                "WS900",
                "--status",
                "pending",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{listed}")
        self.assertEqual([directive_id], [item["id"] for item in listed["directives"]])

        code, adopted, stderr = self.run_json(
            [
                "continuation",
                "directive",
                "adopt",
                str(self.root),
                "--task-id",
                "WS900",
                "--directive-id",
                directive_id,
                "--evidence-ref",
                "docs/ai/active/Task_Plan.md",
                "--note",
                "Synchronized into project authority.",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{adopted}")
        self.assertEqual("adopted", adopted["directive"]["status"])
        self.assertEqual(0, adopted["directive_context"]["pending_count"])

        code, resolved, stderr = self.run_json(
            [
                "continuation",
                "directive",
                "resolve",
                str(self.root),
                "--task-id",
                "WS900",
                "--directive-id",
                directive_id,
                "--evidence-ref",
                "commit:abc123",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{resolved}")
        self.assertEqual("resolved", resolved["directive"]["status"])
        journal = json.loads(journal_path.read_text(encoding="utf-8"))
        self.assertEqual(3, journal["revision"])
        self.assertEqual(["added", "adopted", "resolved"], [event["event_kind"] for event in journal["events"]])
        self.assertEqual(
            "Add a durable project narrative to the dashboard.",
            journal["events"][0]["text"],
        )

    def test_directive_supersede_creates_replacement_without_rewriting_original(self) -> None:
        self.init_task()
        code, added, stderr = self.run_json(
            [
                "continuation",
                "directive",
                "add",
                str(self.root),
                "--task-id",
                "WS900",
                "--kind",
                "priority_change",
                "--priority",
                "60",
                "--text",
                "Prefer the old maintenance order.",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{added}")
        old_id = str(added["directive"]["id"])
        code, superseded, stderr = self.run_json(
            [
                "continuation",
                "directive",
                "supersede",
                str(self.root),
                "--task-id",
                "WS900",
                "--directive-id",
                old_id,
                "--kind",
                "priority_change",
                "--priority",
                "95",
                "--text",
                "Implement live steering before passive acceptance.",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{superseded}")
        replacement = superseded["replacement"]
        self.assertEqual("superseded", superseded["superseded"]["status"])
        self.assertEqual(replacement["id"], superseded["superseded"]["superseded_by"])
        self.assertEqual("pending", replacement["status"])
        self.assertEqual([old_id], replacement["supersedes"])
        self.assertEqual(1, superseded["directive_context"]["pending_count"])

        code, shown, stderr = self.run_json(
            [
                "continuation",
                "directive",
                "show",
                str(self.root),
                "--task-id",
                "WS900",
                "--directive-id",
                old_id,
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{shown}")
        self.assertEqual("Prefer the old maintenance order.", shown["directive"]["text"])

    def test_directive_active_inbox_capacity_fails_closed_without_mutating_journal(self) -> None:
        journal = continuation_directives.empty_journal("WS900")
        for index in range(continuation_directives.MAX_ACTIVE_DIRECTIVES):
            journal, _ = continuation_directives.add_directive(
                journal,
                kind="requirement",
                priority=50,
                text=f"Bounded directive {index}",
                created_at="2026-08-25T03:00:00Z",
                actor="user",
            )

        revision = journal["revision"]
        with self.assertRaisesRegex(
            continuation_directives.DirectiveError,
            "active directive inbox exceeds",
        ) as raised:
            continuation_directives.add_directive(
                journal,
                kind="requirement",
                priority=50,
                text="This directive must fail closed at capacity.",
                created_at="2026-08-25T03:00:00Z",
                actor="user",
            )
        self.assertEqual("directive_capacity_exceeded", raised.exception.code)
        self.assertEqual(revision, journal["revision"])
        self.assertEqual(
            continuation_directives.MAX_ACTIVE_DIRECTIVES,
            len(continuation_directives.project_directives(journal)),
        )

    def test_directive_supersede_replaces_at_full_active_capacity(self) -> None:
        journal = continuation_directives.empty_journal("WS900")
        directive_ids: list[str] = []
        for index in range(continuation_directives.MAX_ACTIVE_DIRECTIVES):
            journal, directive = continuation_directives.add_directive(
                journal,
                kind="requirement",
                priority=50,
                text=f"Bounded directive {index}",
                created_at="2026-08-25T03:00:00Z",
                actor="user",
            )
            directive_ids.append(str(directive["id"]))

        journal, superseded, replacement = continuation_directives.supersede_directive(
            journal,
            directive_id=directive_ids[0],
            kind="priority_change",
            priority=90,
            text="Replacement remains possible when the active inbox is full.",
            occurred_at="2026-08-25T03:01:00Z",
            actor="user",
        )

        projected = continuation_directives.project_directives(journal)
        active = [item for item in projected if item["status"] in {"pending", "adopted"}]
        self.assertEqual(continuation_directives.MAX_ACTIVE_DIRECTIVES, len(active))
        self.assertEqual("superseded", superseded["status"])
        self.assertEqual(replacement["id"], superseded["superseded_by"])
        self.assertEqual("pending", replacement["status"])
        self.assertEqual([directive_ids[0]], replacement["supersedes"])

    def test_pending_directive_surfaces_in_prompt_and_heartbeat_change_signal(self) -> None:
        self.init_task()
        code, claim, stderr = self.run_json(
            ["continuation", "claim", str(self.root), "--task-id", "WS900", "--runner-id", "runner-a"]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        self.assertEqual(0, claim["directive_context"]["revision"])

        code, added, stderr = self.run_json(
            [
                "continuation",
                "directive",
                "add",
                str(self.root),
                "--task-id",
                "WS900",
                "--kind",
                "constraint",
                "--priority",
                "90",
                "--text",
                "Do not refresh production runtime state from maintenance wakes.",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{added}")
        directive_id = str(added["directive"]["id"])

        owner = [
            "--lease-id",
            str(claim["lease"]["lease_id"]),
            *self.owner_flags(claim),
        ]
        code, heartbeat, stderr = self.run_json(
            ["continuation", "heartbeat", str(self.root), "--task-id", "WS900", *owner]
        )
        self.assertEqual(0, code, f"{stderr}\n{heartbeat}")
        signal = heartbeat["directive_signal"]
        self.assertTrue(signal["changed_since_last_observation"])
        self.assertTrue(signal["authority_refresh_required"])
        self.assertEqual(1, signal["pending_count"])
        self.assertEqual(directive_id, signal["latest_directive_id"])

        code, heartbeat2, stderr = self.run_json(
            ["continuation", "heartbeat", str(self.root), "--task-id", "WS900", *owner]
        )
        self.assertEqual(0, code, f"{stderr}\n{heartbeat2}")
        self.assertFalse(heartbeat2["directive_signal"]["changed_since_last_observation"])

        code, added2, stderr = self.run_json(
            [
                "continuation",
                "directive",
                "add",
                str(self.root),
                "--task-id",
                "WS900",
                "--kind",
                "priority_change",
                "--priority",
                "95",
                "--text",
                "Prioritize live steering before the old persisted next action.",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{added2}")
        code, renewed, stderr = self.run_json(
            ["continuation", "renew", str(self.root), "--task-id", "WS900", *owner]
        )
        self.assertEqual(0, code, f"{stderr}\n{renewed}")
        self.assertTrue(renewed["directive_signal"]["changed_since_last_observation"])
        self.assertEqual(2, renewed["directive_signal"]["pending_count"])

        code, prompt, stderr = self.run_json(
            [
                "continuation",
                "prompt",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "runner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{prompt}")
        self.assertEqual(2, prompt["directive_context"]["pending_count"])
        self.assertEqual(added2["directive"]["id"], prompt["directive_context"]["latest_directive"]["id"])
        self.assertIn("Pending directives are new user-authority signals", prompt["prompt"])
        self.assertIn("Do not refresh production runtime state from maintenance wakes.", prompt["prompt"])
        self.assertTrue(
            prompt["execution_policy"]["pending_user_directive_supersedes_persisted_next_action"]
        )

    def test_external_directive_injection_and_supersede_do_not_take_writer_ownership(self) -> None:
        self.init_task()
        code, claim, stderr = self.run_json(
            ["continuation", "claim", str(self.root), "--task-id", "WS900", "--runner-id", "writer-a"]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        owner = ["--lease-id", str(claim["lease"]["lease_id"]), *self.owner_flags(claim)]

        code, added, stderr = self.run_json(
            [
                "continuation", "directive", "add", str(self.root), "--task-id", "WS900",
                "--kind", "priority_change", "--priority", "90", "--lifetime", "durable",
                "--text", "External user authority changes the next safe control-point priority.",
                "--actor", "external-steering-agent",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{added}")
        old_id = str(added["directive"]["id"])
        code, heartbeat, stderr = self.run_json(
            ["continuation", "heartbeat", str(self.root), "--task-id", "WS900", *owner]
        )
        self.assertEqual(0, code, f"{stderr}\n{heartbeat}")
        self.assertTrue(heartbeat["directive_signal"]["changed_since_last_observation"])
        self.assertEqual(str(claim["lease"]["lease_id"]), heartbeat["lease"]["lease_id"])
        self.assertEqual("writer-a", heartbeat["lease"]["runner_id"])

        code, superseded, stderr = self.run_json(
            [
                "continuation", "directive", "supersede", str(self.root), "--task-id", "WS900",
                "--directive-id", old_id, "--kind", "priority_change", "--priority", "100",
                "--text", "External user authority replaces the prior active priority version.",
                "--actor", "external-steering-agent",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{superseded}")
        code, renewed, stderr = self.run_json(
            ["continuation", "renew", str(self.root), "--task-id", "WS900", *owner]
        )
        self.assertEqual(0, code, f"{stderr}\n{renewed}")
        self.assertTrue(renewed["directive_signal"]["changed_since_last_observation"])
        self.assertEqual(str(claim["lease"]["lease_id"]), renewed["lease"]["lease_id"])
        self.assertEqual("writer-a", renewed["lease"]["runner_id"])
        self.assertEqual("superseded", superseded["superseded"]["status"])
        self.assertEqual("pending", superseded["replacement"]["status"])

    def test_directive_cli_list_and_show_include_terminal_archive_history(self) -> None:
        init = self.init_task()
        code, added, stderr = self.run_json(
            [
                "continuation", "directive", "add", str(self.root), "--task-id", "WS900",
                "--kind", "requirement", "--lifetime", "transient",
                "--text", "One-shot directive that should roll into archive.",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{added}")
        directive_id = str(added["directive"]["id"])
        with (
            patch.object(continuation_directive_archive, "ROLLOVER_EVENT_RATIO", 0.0),
            patch.object(continuation_directive_archive, "ROLLOVER_BYTE_RATIO", 2.0),
        ):
            code, resolved, stderr = self.run_json(
                [
                    "continuation", "directive", "resolve", str(self.root), "--task-id", "WS900",
                    "--directive-id", directive_id, "--evidence-ref", "result:one-shot-complete",
                ]
            )
        self.assertEqual(0, code, f"{stderr}\n{resolved}")
        self.assertTrue(resolved["rollover"]["rolled_over"])
        state_dir = Path(str(init["state_dir"]))
        self.assertTrue(list(state_dir.glob("directives.archive.*.json")))

        code, shown, stderr = self.run_json(
            [
                "continuation", "directive", "show", str(self.root), "--task-id", "WS900",
                "--directive-id", directive_id,
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{shown}")
        self.assertEqual("resolved", shown["directive"]["status"])
        self.assertGreaterEqual(shown["history_audit"]["archive_count"], 1)

        code, listed, stderr = self.run_json(
            [
                "continuation", "directive", "list", str(self.root), "--task-id", "WS900",
                "--status", "resolved",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{listed}")
        self.assertEqual([directive_id], [item["id"] for item in listed["directives"]])

    def test_directive_legacy_v1_journal_without_lifetime_remains_compatible(self) -> None:
        journal = continuation_directives.empty_journal("WS900")
        journal, directive = continuation_directives.add_directive(
            journal,
            kind="requirement",
            priority=50,
            text="Legacy-compatible directive.",
            created_at="2026-08-25T00:00:00Z",
            actor="user",
        )
        legacy = json.loads(json.dumps(journal))
        legacy["events"][0].pop("lifetime", None)
        loaded = continuation_directives.validate_journal(legacy, task_id="WS900")
        projected = continuation_directives.project_directives(loaded)
        self.assertEqual(directive["id"], projected[0]["id"])
        self.assertEqual("unspecified", projected[0]["lifetime"])

    def test_directive_refuses_credential_like_text(self) -> None:
        self.init_task()
        code, payload, _ = self.run_json(
            [
                "continuation",
                "directive",
                "add",
                str(self.root),
                "--task-id",
                "WS900",
                "--kind",
                "requirement",
                "--text",
                "Use api_key=super-secret-value for the integration.",
            ]
        )
        self.assertNotEqual(0, code)
        self.assertEqual("directive_sensitive_value_refused", payload["error_code"])

    def test_directive_lifetime_withdraw_and_evidence_backed_adoption(self) -> None:
        self.init_task()
        code, added, stderr = self.run_json(
            [
                "continuation", "directive", "add", str(self.root), "--task-id", "WS900",
                "--kind", "plan_change", "--lifetime", "durable", "--priority", "100",
                "--text", "Persist this lifecycle plan in project authority before adoption.",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{added}")
        directive_id = str(added["directive"]["id"])
        self.assertEqual("durable", added["directive"]["lifetime"])

        code, refused, _ = self.run_json(
            [
                "continuation", "directive", "adopt", str(self.root), "--task-id", "WS900",
                "--directive-id", directive_id,
            ]
        )
        self.assertNotEqual(0, code)
        self.assertEqual("directive_adoption_evidence_required", refused["error_code"])

        code, adopted, stderr = self.run_json(
            [
                "continuation", "directive", "adopt", str(self.root), "--task-id", "WS900",
                "--directive-id", directive_id, "--evidence-ref", "commit:authority-sync",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{adopted}")
        self.assertEqual("adopted", adopted["directive"]["status"])
        self.assertEqual(["commit:authority-sync"], adopted["directive"]["adoption_evidence_refs"])

        code, refused_withdraw, _ = self.run_json(
            [
                "continuation", "directive", "withdraw", str(self.root), "--task-id", "WS900",
                "--directive-id", directive_id,
            ]
        )
        self.assertNotEqual(0, code)
        self.assertEqual("directive_withdrawal_evidence_required", refused_withdraw["error_code"])

        code, withdrawn, stderr = self.run_json(
            [
                "continuation", "directive", "withdraw", str(self.root), "--task-id", "WS900",
                "--directive-id", directive_id, "--evidence-ref", "user:cancelled",
                "--note", "User cancelled this durable plan change.",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{withdrawn}")
        self.assertEqual("withdrawn", withdrawn["directive"]["status"])

        code, invalid_resolve, _ = self.run_json(
            [
                "continuation", "directive", "resolve", str(self.root), "--task-id", "WS900",
                "--directive-id", directive_id, "--evidence-ref", "commit:later",
            ]
        )
        self.assertNotEqual(0, code)
        self.assertEqual("directive_transition_invalid", invalid_resolve["error_code"])

        code, transient, stderr = self.run_json(
            [
                "continuation", "directive", "add", str(self.root), "--task-id", "WS900",
                "--kind", "requirement", "--lifetime", "transient",
                "--text", "Run one bounded diagnostic once.",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{transient}")
        code, resolved, stderr = self.run_json(
            [
                "continuation", "directive", "resolve", str(self.root), "--task-id", "WS900",
                "--directive-id", str(transient["directive"]["id"]), "--evidence-ref", "result:diagnostic",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{resolved}")
        self.assertEqual("resolved", resolved["directive"]["status"])

    def test_directive_terminal_rollover_keeps_active_authority_and_archived_history_queryable(self) -> None:
        task_id = "WS900"
        journal = continuation_directives.empty_journal(task_id)
        journal, terminal = continuation_directives.add_directive(
            journal,
            kind="requirement",
            priority=70,
            text="Terminal directive that is safe to archive.",
            created_at="2026-08-26T00:00:00Z",
            actor="user",
            lifetime="transient",
        )
        journal, _, _ = continuation_directives.resolve_directive(
            journal,
            directive_id=str(terminal["id"]),
            occurred_at="2026-08-26T00:01:00Z",
            actor="agent",
            evidence_refs=["result:complete"],
        )
        journal, active = continuation_directives.add_directive(
            journal,
            kind="constraint",
            priority=90,
            text="Active authority must remain in the current journal.",
            created_at="2026-08-26T00:02:00Z",
            actor="user",
            lifetime="durable",
        )
        current_path = Path(self._home.name) / "directives-rollover.json"
        with (
            patch.object(continuation_directive_archive, "ROLLOVER_EVENT_RATIO", 0.0),
            patch.object(continuation_directive_archive, "ROLLOVER_BYTE_RATIO", 2.0),
        ):
            current, rollover = continuation_directive_archive.store_with_rollover(
                current_path, journal, task_id=task_id
            )
        self.assertTrue(rollover["rolled_over"])
        self.assertEqual(3, current["revision"])
        self.assertEqual([3], [event["revision"] for event in current["events"]])
        self.assertEqual([active["id"]], [item["id"] for item in continuation_directives.project_directives(current)])
        history, audit = continuation_directive_archive.history_directives(
            current_path, current, task_id=task_id
        )
        self.assertEqual(3, audit["history_event_count"])
        self.assertEqual({terminal["id"], active["id"]}, {item["id"] for item in history})
        shown, _ = continuation_directive_archive.show_history_directive(
            current_path, current, task_id=task_id, directive_id=str(terminal["id"])
        )
        self.assertEqual("resolved", shown["status"])

        # A crash after archive-first but before current replacement leaves exact
        # duplicates. History loading must deduplicate them without losing audit continuity.
        archive_path = Path(str(rollover["archive_file_created"]))
        archived_payload = json.loads(archive_path.read_text(encoding="utf-8"))
        duplicate_current = continuation_directives.validate_journal(journal, task_id=task_id)
        _, duplicate_audit = continuation_directive_archive.history_journal(
            current_path, duplicate_current, task_id=task_id
        )
        self.assertEqual(3, duplicate_audit["history_event_count"])
        self.assertEqual(archived_payload["event_digest"], continuation_directive_archive._event_digest(archived_payload["events"]))

    def test_directive_rollover_never_archives_pending_or_adopted_prefix(self) -> None:
        task_id = "WS900"
        journal = continuation_directives.empty_journal(task_id)
        journal, pending = continuation_directives.add_directive(
            journal,
            kind="constraint",
            priority=95,
            text="Keep this pending authority current.",
            created_at="2026-08-26T00:00:00Z",
            actor="user",
            lifetime="durable",
        )
        current_path = Path(self._home.name) / "directives-active.json"
        current, rollover = continuation_directive_archive.store_with_rollover(
            current_path, journal, task_id=task_id, force=True
        )
        self.assertFalse(rollover["rolled_over"])
        self.assertTrue(rollover["blocked_by_active_authority"])
        self.assertEqual(pending["id"], continuation_directives.project_directives(current)[0]["id"])
        self.assertEqual([], continuation_directive_archive.archive_paths(current_path))

    def test_directive_rollover_archives_terminal_chains_after_older_active_authority(self) -> None:
        task_id = "WS900"
        journal = continuation_directives.empty_journal(task_id)
        journal, active = continuation_directives.add_directive(
            journal,
            kind="constraint",
            priority=95,
            text="Older active authority must not block later terminal history rollover.",
            created_at="2026-08-26T00:00:00Z",
            actor="user",
            lifetime="durable",
        )
        journal, terminal = continuation_directives.add_directive(
            journal,
            kind="requirement",
            priority=60,
            text="Later one-shot work becomes terminal.",
            created_at="2026-08-26T00:01:00Z",
            actor="user",
            lifetime="transient",
        )
        journal, _, _ = continuation_directives.resolve_directive(
            journal,
            directive_id=str(terminal["id"]),
            occurred_at="2026-08-26T00:02:00Z",
            actor="agent",
            evidence_refs=["result:terminal"],
        )
        current_path = Path(self._home.name) / "directives-interleaved.json"
        current, rollover = continuation_directive_archive.store_with_rollover(
            current_path, journal, task_id=task_id, force=True
        )
        self.assertTrue(rollover["rolled_over"])
        self.assertEqual(3, current["revision"])
        self.assertEqual([1], [event["revision"] for event in current["events"]])
        self.assertEqual([active["id"]], [item["id"] for item in continuation_directives.project_directives(current)])
        history, audit = continuation_directive_archive.history_directives(
            current_path, current, task_id=task_id
        )
        self.assertEqual(3, audit["history_event_count"])
        by_id = {item["id"]: item for item in history}
        self.assertEqual("pending", by_id[active["id"]]["status"])
        self.assertEqual("resolved", by_id[terminal["id"]]["status"])

    def test_doctor_reports_directive_hygiene_without_semantic_auto_resolution(self) -> None:
        init = self.init_task()
        journal = continuation_directives.empty_journal("WS900")
        journal, pending = continuation_directives.add_directive(
            journal,
            kind="requirement",
            priority=95,
            text="Old high-priority pending directive.",
            created_at="2020-01-01T00:00:00Z",
            actor="user",
        )
        Path(str(init["state_dir"]), "directives.json").write_text(
            json.dumps(journal), encoding="utf-8"
        )
        code, doctor, stderr = self.run_json(
            ["continuation", "doctor", str(self.root), "--task-id", "WS900"]
        )
        self.assertEqual(0, code, f"{stderr}\n{doctor}")
        hygiene = doctor["directive_hygiene"]
        self.assertFalse(hygiene["auto_resolve"])
        self.assertFalse(hygiene["semantic_completion_inferred"])
        self.assertTrue(
            any(
                item["code"] == "stale_high_priority_pending" and item["directive_id"] == pending["id"]
                for item in hygiene["findings"]
            )
        )

    def test_list_all_projects_discovers_namespaced_tasks(self) -> None:
        self.init_task("WS900")
        with tempfile.TemporaryDirectory() as tmp:
            second = Path(tmp).resolve()
            for args in (
                ("init", "-b", "main"),
                ("config", "user.name", "ACF Continuation Test"),
                ("config", "user.email", "acf-continuation@example.invalid"),
            ):
                completed = subprocess.run(
                    ["git", *args],
                    cwd=second,
                    check=False,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                )
                self.assertEqual(0, completed.returncode, completed.stderr)
            (second / "README.md").write_text("second\n", encoding="utf-8")
            subprocess.run(["git", "add", "README.md"], cwd=second, check=True)
            subprocess.run(["git", "commit", "-m", "test: init"], cwd=second, check=True)
            code, init, stderr = self.run_json(
                [
                    "continuation",
                    "init",
                    str(second),
                    "--task-id",
                    "TASK-B",
                    "--title",
                    "Second continuation",
                    "--objective",
                    "Inventory namespace coverage.",
                ]
            )
            self.assertEqual(0, code, f"{stderr}\n{init}")

            code, payload, stderr = self.run_json(["continuation", "list", "--all-projects"])
            self.assertEqual(0, code, f"{stderr}\n{payload}")
            identities = {
                (item["task_id"], item["workspace_root"])
                for item in payload["tasks"]
            }
            self.assertIn(("WS900", str(self.root)), identities)
            self.assertIn(("TASK-B", str(second)), identities)
            self.assertGreaterEqual(payload["project_count"], 2)

    def test_migrate_upgrades_legacy_workspace_with_receipt_and_preserves_history(self) -> None:
        init = self.init_task()
        code, claim, stderr = self.run_json(
            ["continuation", "claim", str(self.root), "--task-id", "WS900", "--runner-id", "runner-a"]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        code, released, stderr = self.run_json(
            [
                "continuation",
                "release",
                str(self.root),
                "--task-id",
                "WS900",
                "--lease-id",
                str(claim["lease"]["lease_id"]),
                *self.owner_flags(claim),
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{released}")
        state_dir = Path(str(init["state_dir"]))
        workspace_path = state_dir / "workspace.json"
        workspace = json.loads(workspace_path.read_text(encoding="utf-8"))
        workspace["schema_version"] = continuation_workspace.LEGACY_WORKSPACE_SCHEMA_V2
        workspace.pop("adoption_receipt", None)
        workspace_path.write_text(
            json.dumps(workspace, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        preserved_names = ["control.json", "state.json", "rounds.json", "last_run.json"]
        preserved_before = {
            name: (state_dir / name).read_bytes()
            for name in preserved_names
            if (state_dir / name).exists()
        }

        code, listed, stderr = self.run_json(
            ["continuation", "list", str(self.root), "--task-id", "WS900"]
        )
        self.assertEqual(0, code, f"{stderr}\n{listed}")
        task = listed["tasks"][0]
        self.assertEqual("migration_available", task["compatibility"])
        self.assertEqual(["workspace.json"], task["migration_files"])

        workspace_before = workspace_path.read_bytes()
        code, planned, stderr = self.run_json(
            ["continuation", "migrate", str(self.root), "--task-id", "WS900", "--dry-run"]
        )
        self.assertEqual(0, code, f"{stderr}\n{planned}")
        self.assertEqual("migration_planned", planned["status"])
        self.assertFalse(planned["applied"])
        self.assertEqual(workspace_before, workspace_path.read_bytes())

        migration_receipt = state_dir / "last_migration.json"
        self.assertFalse(migration_receipt.exists())
        code, refused, _ = self.run_json(
            [
                "continuation",
                "migrate",
                str(self.root),
                "--task-id",
                "WS900",
                "--apply",
                "--reason",
                "api_key=migration-blocked-value",
            ]
        )
        self.assertEqual(3, code)
        self.assertEqual("sensitive_value_refused", refused["error_code"])
        self.assertEqual(workspace_before, workspace_path.read_bytes())
        self.assertFalse(migration_receipt.exists())

        code, migrated, stderr = self.run_json(
            [
                "continuation",
                "migrate",
                str(self.root),
                "--task-id",
                "WS900",
                "--apply",
                "--reason",
                "test supported legacy migration",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{migrated}")
        self.assertTrue(migrated["applied"])
        current = json.loads(workspace_path.read_text(encoding="utf-8"))
        self.assertEqual(continuation_workspace.WORKSPACE_SCHEMA, current["schema_version"])
        receipt_path = Path(str(migrated["receipt_path"]))
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        self.assertEqual(continuation_inventory.MIGRATION_RECEIPT_SCHEMA, receipt["schema_version"])
        self.assertEqual(continuation_workspace.LEGACY_WORKSPACE_SCHEMA_V2, receipt["changes"][0]["from_schema"])
        self.assertEqual(continuation_workspace.WORKSPACE_SCHEMA, receipt["changes"][0]["to_schema"])
        for name, before in preserved_before.items():
            self.assertEqual(before, (state_dir / name).read_bytes(), name)

        code, doctor, stderr = self.run_json(
            ["continuation", "doctor", str(self.root), "--task-id", "WS900"]
        )
        self.assertEqual(0, code, f"{stderr}\n{doctor}")
        self.assertEqual("current", doctor["state_compatibility"]["compatibility"])

    def test_migrate_refuses_active_owner_and_list_blocks_unknown_schema(self) -> None:
        init = self.init_task()
        state_dir = Path(str(init["state_dir"]))
        workspace_path = state_dir / "workspace.json"
        workspace = json.loads(workspace_path.read_text(encoding="utf-8"))
        workspace["schema_version"] = continuation_workspace.LEGACY_WORKSPACE_SCHEMA_V2
        workspace.pop("adoption_receipt", None)
        workspace_path.write_text(
            json.dumps(workspace, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        code, claim, stderr = self.run_json(
            ["continuation", "claim", str(self.root), "--task-id", "WS900", "--runner-id", "runner-a"]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        code, blocked, _ = self.run_json(
            [
                "continuation",
                "migrate",
                str(self.root),
                "--task-id",
                "WS900",
                "--apply",
                "--reason",
                "must be rejected while owned",
            ]
        )
        self.assertEqual(3, code)
        self.assertEqual("continuation_migration_active_owner", blocked["error_code"])

        code, released, stderr = self.run_json(
            [
                "continuation",
                "release",
                str(self.root),
                "--task-id",
                "WS900",
                "--lease-id",
                str(claim["lease"]["lease_id"]),
                *self.owner_flags(claim),
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{released}")
        workspace = json.loads(workspace_path.read_text(encoding="utf-8"))
        workspace["schema_version"] = "acf.continuation.workspace.v999"
        workspace_path.write_text(
            json.dumps(workspace, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        code, listed, stderr = self.run_json(
            ["continuation", "list", str(self.root), "--task-id", "WS900"]
        )
        self.assertEqual(0, code, f"{stderr}\n{listed}")
        self.assertEqual("blocked", listed["tasks"][0]["compatibility"])
        self.assertIn("workspace.json", listed["tasks"][0]["blocked_files"])
        code, blocked, _ = self.run_json(
            ["continuation", "migrate", str(self.root), "--task-id", "WS900", "--dry-run"]
        )
        self.assertEqual(3, code)
        self.assertEqual("continuation_migration_blocked", blocked["error_code"])

    def test_wrong_task_id_reports_available_continuation_tasks(self) -> None:
        self.init_task()
        code, payload, _ = self.run_json(
            ["continuation", "doctor", str(self.root), "--task-id", "WS999"]
        )
        self.assertEqual(2, code)
        self.assertEqual("continuation_task_not_found", payload["error_code"])
        self.assertEqual("WS999", payload["details"]["requested_task_id"])
        self.assertEqual(["WS900"], payload["details"]["available_tasks"])
        self.assertTrue(payload["next_actions"])

    def test_issue_events_are_structured_and_aggregated_across_projects(self) -> None:
        self.init_task()
        for evidence in ("git:abc", "git:def"):
            code, payload, stderr = self.run_json(
                [
                    "continuation",
                    "issue",
                    str(self.root),
                    "--task-id",
                    "WS900",
                    "--category",
                    "recovery",
                    "--severity",
                    "high",
                    "--text",
                    "Expired round recovery needs explicit operator evidence.",
                    "--evidence-ref",
                    evidence,
                    "--related-command",
                    "continuation claim",
                    "--runner-id",
                    "scheduled-test",
                ]
            )
            self.assertEqual(0, code, f"{stderr}\n{payload}")
            self.assertEqual("issue_recorded", payload["status"])

        code, issues, stderr = self.run_json(
            ["log", "issues", "--all-projects", "--limit", "20"]
        )
        self.assertEqual(0, code, f"{stderr}\n{issues}")
        self.assertEqual(1, issues["issue_count"])
        self.assertEqual(2, issues["occurrence_count"])
        row = issues["issues"][0]
        self.assertEqual(2, row["count"])
        self.assertEqual("open", row["status"])
        self.assertEqual("high", row["severity"])
        self.assertEqual("recovery", row["category"])
        self.assertEqual(["WS900"], row["tasks"])
        self.assertEqual(["git:abc", "git:def"], row["evidence_refs"])

        code, resolved, stderr = self.run_json(
            [
                "continuation",
                "issue",
                str(self.root),
                "--task-id",
                "WS900",
                "--text",
                "Fixed by the validated recovery protocol.",
                "--resolve-fingerprint",
                str(row["fingerprint"]),
                "--evidence-ref",
                "git:fix",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{resolved}")
        self.assertEqual("issue_resolved", resolved["status"])

        code, issues, stderr = self.run_json(["log", "issues", "--all-projects", "--limit", "20"])
        self.assertEqual(0, code, f"{stderr}\n{issues}")
        row = issues["issues"][0]
        self.assertEqual("resolved", row["status"])
        self.assertEqual("Fixed by the validated recovery protocol.", row["resolution_text"])
        self.assertEqual(["git:fix"], row["resolution_evidence_refs"])
        code, open_only, stderr = self.run_json(
            ["log", "issues", "--all-projects", "--open-only", "--limit", "20"]
        )
        self.assertEqual(0, code, f"{stderr}\n{open_only}")
        self.assertEqual(0, open_only["issue_count"])

        code, reopened, stderr = self.run_json(
            [
                "continuation",
                "issue",
                str(self.root),
                "--task-id",
                "WS900",
                "--category",
                "recovery",
                "--severity",
                "high",
                "--text",
                "Expired round recovery needs explicit operator evidence.",
                "--evidence-ref",
                "git:ghi",
                "--related-command",
                "continuation claim",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{reopened}")
        code, issues, stderr = self.run_json(["log", "issues", "--all-projects", "--limit", "20"])
        self.assertEqual(0, code, f"{stderr}\n{issues}")
        row = issues["issues"][0]
        self.assertEqual("open", row["status"])
        self.assertEqual(3, row["count"])
        self.assertTrue(row["reopened_at"])

        code, prompt, stderr = self.run_json(
            ["continuation", "prompt", str(self.root), "--task-id", "WS900"]
        )
        self.assertEqual(0, code, f"{stderr}\n{prompt}")
        self.assertIn("acf continuation issue", prompt["prompt"])
        self.assertIn("Do not record normal active-lease no-ops", prompt["prompt"])

    def test_claim_renew_checkpoint_release_and_collision(self) -> None:
        self.init_task()
        code, first, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "runner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{first}")
        lease_id = str(first["lease"]["lease_id"])

        code, busy, _ = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "runner-b",
            ]
        )
        self.assertEqual(3, code)
        self.assertEqual("continuation_busy", busy["error_code"])

        code, renewed, stderr = self.run_json(
            [
                "continuation",
                "renew",
                str(self.root),
                "--task-id",
                "WS900",
                "--lease-id",
                lease_id,
                *self.owner_flags(first),
            ]
        )
        self.assertEqual(0, code, stderr)
        self.assertEqual("renewed", renewed["status"])

        code, checkpoint, stderr = self.run_json(
            [
                "continuation",
                "checkpoint",
                str(self.root),
                "--task-id",
                "WS900",
                "--lease-id",
                lease_id,
                *self.owner_flags(first),
                "--stage",
                "gate-1",
                "--next-action",
                "Run gate two.",
                "--completed",
                "Gate one completed.",
                "--verification",
                "Unit test passed.",
            ]
        )
        self.assertEqual(0, code, stderr)
        self.assertEqual("gate-1", checkpoint["state"]["stage"])

        code, released, stderr = self.run_json(
            [
                "continuation",
                "release",
                str(self.root),
                "--task-id",
                "WS900",
                "--lease-id",
                lease_id,
                *self.owner_flags(first),
                "--next-action",
                "Run gate two.",
            ]
        )
        self.assertEqual(0, code, stderr)
        self.assertEqual("released", released["status"])

        code, doctor, _ = self.run_json(
            ["continuation", "doctor", str(self.root), "--task-id", "WS900"]
        )
        self.assertEqual(0, code, doctor)
        self.assertTrue(doctor["can_claim"])
        self.assertEqual("absent", doctor["lease"]["state"])

    def test_release_handoff_preserves_running_mission_and_clears_owner(self) -> None:
        self.init_task()
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "runner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        lease_id = str(claim["lease"]["lease_id"])

        code, intent, stderr = self.run_json(
            [
                "continuation",
                "workspace",
                "intent",
                str(self.root),
                "--task-id",
                "WS900",
                "--lease-id",
                lease_id,
                *self.owner_flags(claim),
                "--path",
                "handoff.txt",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{intent}")
        (self.root / "handoff.txt").write_text("owned handoff WIP\n", encoding="utf-8")

        code, checkpoint, stderr = self.run_json(
            [
                "continuation",
                "checkpoint",
                str(self.root),
                "--task-id",
                "WS900",
                "--lease-id",
                lease_id,
                *self.owner_flags(claim),
                "--stage",
                "maintenance-next",
                "--next-action",
                "Resume the next safe maintenance action.",
                "--verification",
                "Current safe increment persisted before handoff.",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{checkpoint}")
        self.assertEqual("running", checkpoint["state"]["status"])

        code, released, stderr = self.run_json(
            [
                "continuation",
                "release",
                str(self.root),
                "--task-id",
                "WS900",
                "--lease-id",
                lease_id,
                *self.owner_flags(claim),
                "--handoff",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{released}")
        self.assertEqual("released_to_running_handoff", released["status"])
        self.assertEqual("running", released["state"]["status"])
        self.assertEqual("maintenance-next", released["state"]["stage"])
        self.assertEqual(["handoff.txt"], released["workspace"]["task_owned_paths"])
        self.assertEqual(
            "Resume the next safe maintenance action.",
            released["state"]["next_action"],
        )
        self.assertEqual("released_to_running_handoff", released["round"]["milestone"])

        code, doctor, stderr = self.run_json(
            ["continuation", "doctor", str(self.root), "--task-id", "WS900"]
        )
        self.assertEqual(0, code, f"{stderr}\n{doctor}")
        self.assertTrue(doctor["can_claim"])
        self.assertEqual("absent", doctor["lease"]["state"])
        self.assertEqual("running", doctor["state"]["status"])

        code, next_claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "runner-b",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{next_claim}")
        self.assertGreater(int(next_claim["generation"]), int(claim["generation"]))
        self.assertEqual(["handoff.txt"], next_claim["workspace"]["task_owned_paths"])

    def test_release_handoff_rejects_explicit_terminal_status(self) -> None:
        self.init_task()
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "runner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        code, payload, _ = self.run_json(
            [
                "continuation",
                "release",
                str(self.root),
                "--task-id",
                "WS900",
                "--lease-id",
                str(claim["lease"]["lease_id"]),
                *self.owner_flags(claim),
                "--handoff",
                "--final-status",
                "ready",
            ]
        )
        self.assertEqual(2, code)
        self.assertEqual("continuation_release_mode_conflict", payload["error_code"])

    def test_ownerless_handoff_cleanup_can_be_explicitly_reconciled_and_claimed(self) -> None:
        self.init_task("WS900")
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "runner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        lease_id = str(claim["lease"]["lease_id"])
        code, intent, stderr = self.run_json(
            [
                "continuation",
                "workspace",
                "intent",
                str(self.root),
                "--task-id",
                "WS900",
                "--lease-id",
                lease_id,
                *self.owner_flags(claim),
                "--path",
                "handoff-cleanup.txt",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{intent}")
        handoff_path = self.root / "handoff-cleanup.txt"
        handoff_path.write_text("temporary task WIP\n", encoding="utf-8")
        code, checkpoint, stderr = self.run_json(
            [
                "continuation",
                "checkpoint",
                str(self.root),
                "--task-id",
                "WS900",
                "--lease-id",
                lease_id,
                *self.owner_flags(claim),
                "--stage",
                "handoff-cleanup",
                "--next-action",
                "Continue after reviewed closeout cleanup.",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{checkpoint}")
        code, released, stderr = self.run_json(
            [
                "continuation",
                "release",
                str(self.root),
                "--task-id",
                "WS900",
                "--lease-id",
                lease_id,
                *self.owner_flags(claim),
                "--handoff",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{released}")
        self.assertEqual(["handoff-cleanup.txt"], released["workspace"]["task_owned_paths"])

        # A reviewed release/closeout action makes the previously task-owned
        # WIP semantic-clean after the owner has already handed off.
        handoff_path.unlink()
        code, doctor, stderr = self.run_json(
            ["continuation", "doctor", str(self.root), "--task-id", "WS900"]
        )
        self.assertEqual(0, code, f"{stderr}\n{doctor}")
        self.assertFalse(doctor["can_claim"])
        self.assertIn("workspace_conflict", doctor["blocked_reasons"])
        self.assertEqual(
            "task_owned_handoff_drift",
            doctor["workspace"]["conflicts"][0]["reason"],
        )

        code, reconciled, stderr = self.run_json(
            [
                "continuation",
                "workspace",
                "reconcile-handoff",
                str(self.root),
                "--task-id",
                "WS900",
                "--cleanup",
                "handoff-cleanup.txt",
                "--evidence-ref",
                "commit:reviewed-closeout",
                "--reason",
                "The reviewed closeout intentionally removed the temporary task-owned WIP after graceful handoff.",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{reconciled}")
        self.assertEqual("workspace_handoff_reconciled", reconciled["status"])
        self.assertTrue(reconciled["can_claim"])
        self.assertEqual([], reconciled["blocked_reasons"])
        self.assertEqual([], reconciled["workspace"]["task_owned_paths"])
        self.assertEqual([], reconciled["workspace"]["write_intent_paths"])
        self.assertEqual(
            "acf.continuation.workspace-handoff-reconcile.v1",
            reconciled["receipt"]["schema_version"],
        )
        self.assertEqual("semantic_clean", reconciled["receipt"]["entries"][0]["outcome"])

        # The command itself returns the durable receipt; doctor must also be
        # immediately claimable without force-init or manual state edits.
        code, next_claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "runner-b",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{next_claim}")
        self.assertGreater(int(next_claim["generation"]), int(claim["generation"]))

    def test_ownerless_handoff_reconcile_refuses_dirty_changed_bytes(self) -> None:
        self.init_task("WS900")
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "runner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        lease_id = str(claim["lease"]["lease_id"])
        code, intent, stderr = self.run_json(
            [
                "continuation",
                "workspace",
                "intent",
                str(self.root),
                "--task-id",
                "WS900",
                "--lease-id",
                lease_id,
                *self.owner_flags(claim),
                "--path",
                "handoff-dirty.txt",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{intent}")
        dirty_path = self.root / "handoff-dirty.txt"
        dirty_path.write_text("owned v1\n", encoding="utf-8")
        code, checkpoint, stderr = self.run_json(
            [
                "continuation",
                "checkpoint",
                str(self.root),
                "--task-id",
                "WS900",
                "--lease-id",
                lease_id,
                *self.owner_flags(claim),
                "--stage",
                "handoff-dirty",
                "--next-action",
                "Keep ownerless WIP protected.",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{checkpoint}")
        code, released, stderr = self.run_json(
            [
                "continuation",
                "release",
                str(self.root),
                "--task-id",
                "WS900",
                "--lease-id",
                lease_id,
                *self.owner_flags(claim),
                "--handoff",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{released}")
        dirty_path.write_text("unknown owner edit\n", encoding="utf-8")

        code, rejected, _ = self.run_json(
            [
                "continuation",
                "workspace",
                "reconcile-handoff",
                str(self.root),
                "--task-id",
                "WS900",
                "--cleanup",
                "handoff-dirty.txt",
                "--evidence-ref",
                "review:insufficient",
                "--reason",
                "The path changed but was not made semantic-clean.",
            ]
        )
        self.assertEqual(3, code)
        self.assertEqual("workspace_handoff_reconcile_not_clean", rejected["error_code"])
        code, doctor, stderr = self.run_json(
            ["continuation", "doctor", str(self.root), "--task-id", "WS900"]
        )
        self.assertEqual(0, code, f"{stderr}\n{doctor}")
        self.assertFalse(doctor["can_claim"])
        self.assertIn("workspace_conflict", doctor["blocked_reasons"])

    def test_handoff_reconcile_refuses_active_owner_and_non_handoff_release(self) -> None:
        self.init_task("WS900")
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "runner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        lease_id = str(claim["lease"]["lease_id"])
        code, rejected, _ = self.run_json(
            [
                "continuation",
                "workspace",
                "reconcile-handoff",
                str(self.root),
                "--task-id",
                "WS900",
                "--cleanup",
                "unused.txt",
                "--evidence-ref",
                "review:active-owner",
                "--reason",
                "An active owner must use the fenced workspace flow.",
            ]
        )
        self.assertEqual(3, code)
        self.assertEqual("workspace_handoff_reconcile_owner_present", rejected["error_code"])

        code, intent, stderr = self.run_json(
            [
                "continuation",
                "workspace",
                "intent",
                str(self.root),
                "--task-id",
                "WS900",
                "--lease-id",
                lease_id,
                *self.owner_flags(claim),
                "--path",
                "normal-release.txt",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{intent}")
        normal_path = self.root / "normal-release.txt"
        normal_path.write_text("task WIP\n", encoding="utf-8")
        code, released, stderr = self.run_json(
            [
                "continuation",
                "release",
                str(self.root),
                "--task-id",
                "WS900",
                "--lease-id",
                lease_id,
                *self.owner_flags(claim),
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{released}")
        normal_path.unlink()
        code, rejected, _ = self.run_json(
            [
                "continuation",
                "workspace",
                "reconcile-handoff",
                str(self.root),
                "--task-id",
                "WS900",
                "--cleanup",
                "normal-release.txt",
                "--evidence-ref",
                "review:normal-release",
                "--reason",
                "A normal release is not the graceful-running-handoff lifecycle.",
            ]
        )
        self.assertEqual(3, code)
        self.assertEqual("workspace_handoff_reconcile_not_handoff", rejected["error_code"])

    def test_handoff_reconcile_requires_explicit_acceptance_for_head_drift(self) -> None:
        init = self.init_task("WS900")
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "runner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        lease_id = str(claim["lease"]["lease_id"])
        code, intent, stderr = self.run_json(
            [
                "continuation",
                "workspace",
                "intent",
                str(self.root),
                "--task-id",
                "WS900",
                "--lease-id",
                lease_id,
                *self.owner_flags(claim),
                "--path",
                "head-cleanup.txt",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{intent}")
        cleanup_path = self.root / "head-cleanup.txt"
        cleanup_path.write_text("temporary handoff WIP\n", encoding="utf-8")
        code, checkpoint, stderr = self.run_json(
            [
                "continuation",
                "checkpoint",
                str(self.root),
                "--task-id",
                "WS900",
                "--lease-id",
                lease_id,
                *self.owner_flags(claim),
                "--stage",
                "head-drift-handoff",
                "--next-action",
                "Resume after reviewed closeout commit.",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{checkpoint}")
        code, released, stderr = self.run_json(
            [
                "continuation",
                "release",
                str(self.root),
                "--task-id",
                "WS900",
                "--lease-id",
                lease_id,
                *self.owner_flags(claim),
                "--handoff",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{released}")

        cleanup_path.unlink()
        (self.root / "closeout-marker.txt").write_text("reviewed closeout\n", encoding="utf-8")
        self._git("add", "closeout-marker.txt")
        self._git("commit", "-m", "test: reviewed ownerless closeout")
        current_head = self._git("rev-parse", "HEAD").stdout.strip()

        base_args = [
            "continuation",
            "workspace",
            "reconcile-handoff",
            str(self.root),
            "--task-id",
            "WS900",
            "--cleanup",
            "head-cleanup.txt",
            "--evidence-ref",
            "commit:reviewed-ownerless-closeout",
            "--reason",
            "The reviewed ownerless closeout removed task WIP and advanced Git HEAD.",
        ]
        code, rejected, _ = self.run_json(base_args)
        self.assertEqual(3, code)
        self.assertEqual("workspace_handoff_reconcile_head_unaccepted", rejected["error_code"])

        state_dir = Path(str(init["state_dir"]))
        workspace_path = state_dir / "workspace.json"
        receipt_path = state_dir / "last_workspace_reconcile.json"
        workspace_before = workspace_path.read_bytes()
        self.assertFalse(receipt_path.exists())
        code, refused, _ = self.run_json(
            [*base_args, "--accept-head", "api_key=not-a-reviewed-head"]
        )
        self.assertEqual(3, code)
        self.assertEqual("sensitive_value_refused", refused["error_code"])
        self.assertEqual(workspace_before, workspace_path.read_bytes())
        self.assertFalse(receipt_path.exists())

        code, mismatched, _ = self.run_json([*base_args, "--accept-head", "deadbeef"])
        self.assertEqual(3, code)
        self.assertEqual("workspace_handoff_reconcile_head_unaccepted", mismatched["error_code"])

        code, reconciled, stderr = self.run_json(
            [*base_args, "--accept-head", current_head]
        )
        self.assertEqual(0, code, f"{stderr}\n{reconciled}")
        self.assertTrue(reconciled["can_claim"])
        self.assertEqual(current_head, reconciled["receipt"]["accepted_head"])
        self.assertEqual(current_head, reconciled["workspace"]["baseline_head"])

    def test_checkpoint_rolls_bounded_state_lists_instead_of_invalidating_state(self) -> None:
        self.init_task()
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "runner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        lease_id = str(claim["lease"]["lease_id"])
        additions: list[str] = []
        for index in range(70):
            additions.extend(["--evidence-ref", f"evidence:{index}"])
            additions.extend(["--verification", f"verification:{index}"])

        code, checkpoint, stderr = self.run_json(
            [
                "continuation",
                "checkpoint",
                str(self.root),
                "--task-id",
                "WS900",
                "--lease-id",
                lease_id,
                *self.owner_flags(claim),
                *additions,
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{checkpoint}")
        state = checkpoint["state"]
        self.assertEqual(continuation.MAX_LIST_ITEMS, len(state["evidence_refs"]))
        self.assertEqual(continuation.MAX_LIST_ITEMS, len(state["verification"]))
        self.assertEqual("evidence:6", state["evidence_refs"][0])
        self.assertEqual("evidence:69", state["evidence_refs"][-1])
        self.assertEqual("verification:6", state["verification"][0])
        self.assertEqual("verification:69", state["verification"][-1])

        code, prompt, stderr = self.run_json(
            ["continuation", "prompt", str(self.root), "--task-id", "WS900"]
        )
        self.assertEqual(0, code, f"{stderr}\n{prompt}")
        self.assertEqual("rendered", prompt["status"])

    def test_checkpoint_retires_superseded_constraints_and_resolved_questions(self) -> None:
        self.init_task()
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "runner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        lease_id = str(claim["lease"]["lease_id"])

        code, seeded, stderr = self.run_json(
            [
                "continuation",
                "checkpoint",
                str(self.root),
                "--task-id",
                "WS900",
                "--lease-id",
                lease_id,
                *self.owner_flags(claim),
                "--constraint",
                "Old runtime host is mandatory.",
                "--open-question",
                "Is the old runtime host still available?",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{seeded}")

        code, missing_evidence, _ = self.run_json(
            [
                "continuation",
                "checkpoint",
                str(self.root),
                "--task-id",
                "WS900",
                "--lease-id",
                lease_id,
                *self.owner_flags(claim),
                "--supersede-constraint",
                "Old runtime host is mandatory.",
            ]
        )
        self.assertEqual(2, code)
        self.assertEqual("state_authority_evidence_required", missing_evidence["error_code"])

        code, retired, stderr = self.run_json(
            [
                "continuation",
                "checkpoint",
                str(self.root),
                "--task-id",
                "WS900",
                "--lease-id",
                lease_id,
                *self.owner_flags(claim),
                "--supersede-constraint",
                "Old runtime host is mandatory.",
                "--resolve-open-question",
                "Is the old runtime host still available?",
                "--constraint",
                "Use the current runtime host inventory.",
                "--evidence-ref",
                "directive:dir-current-authority",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{retired}")
        self.assertIn("Use the current runtime host inventory.", retired["state"]["constraints"])
        self.assertNotIn("Old runtime host is mandatory.", retired["state"]["constraints"])
        self.assertEqual([], retired["state"]["open_questions"])
        self.assertEqual(
            ["Old runtime host is mandatory."],
            retired["retired_state_items"]["constraints"],
        )
        self.assertEqual(
            ["Is the old runtime host still available?"],
            retired["retired_state_items"]["open_questions"],
        )
        self.assertIn("directive:dir-current-authority", retired["state"]["evidence_refs"])

        code, prompt, stderr = self.run_json(
            ["continuation", "prompt", str(self.root), "--task-id", "WS900"]
        )
        self.assertEqual(0, code, f"{stderr}\n{prompt}")
        self.assertIn("Use the current runtime host inventory.", prompt["prompt"])
        self.assertNotIn("Old runtime host is mandatory.", prompt["prompt"])
        self.assertIn("--supersede-constraint", prompt["prompt"])
        self.assertIn("--resolve-open-question", prompt["prompt"])

    def test_checkpoint_rejects_retiring_noncurrent_state_item(self) -> None:
        self.init_task()
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "runner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        lease_id = str(claim["lease"]["lease_id"])
        code, payload, _ = self.run_json(
            [
                "continuation",
                "checkpoint",
                str(self.root),
                "--task-id",
                "WS900",
                "--lease-id",
                lease_id,
                *self.owner_flags(claim),
                "--supersede-constraint",
                "Not a current constraint.",
                "--evidence-ref",
                "authority:test",
            ]
        )
        self.assertEqual(2, code)
        self.assertEqual("state_item_not_found", payload["error_code"])

    def test_doctor_and_claim_compact_preexisting_state_list_overflow(self) -> None:
        init = self.init_task()
        state_path = Path(str(init["state_dir"])) / "state.json"
        state = json.loads(state_path.read_text(encoding="utf-8"))
        state["evidence_refs"] = [f"legacy-evidence:{index}" for index in range(70)]
        state["verification"] = [f"legacy-verification:{index}" for index in range(70)]
        state_path.write_text(
            json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

        code, doctor, stderr = self.run_json(
            ["continuation", "doctor", str(self.root), "--task-id", "WS900"]
        )
        self.assertEqual(0, code, f"{stderr}\n{doctor}")
        self.assertTrue(doctor["can_claim"])
        self.assertEqual(continuation.MAX_LIST_ITEMS, len(doctor["state"]["evidence_refs"]))
        self.assertEqual("legacy-evidence:6", doctor["state"]["evidence_refs"][0])

        code, prompt, stderr = self.run_json(
            ["continuation", "prompt", str(self.root), "--task-id", "WS900"]
        )
        self.assertEqual(0, code, f"{stderr}\n{prompt}")
        self.assertEqual("rendered", prompt["status"])

        persisted_before_claim = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertEqual(70, len(persisted_before_claim["evidence_refs"]))
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "runner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        persisted_after_claim = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertEqual(continuation.MAX_LIST_ITEMS, len(persisted_after_claim["evidence_refs"]))
        self.assertEqual(continuation.MAX_LIST_ITEMS, len(persisted_after_claim["verification"]))
        self.assertEqual("legacy-evidence:6", persisted_after_claim["evidence_refs"][0])
        self.assertEqual("legacy-verification:6", persisted_after_claim["verification"][0])

    def test_legacy_state_overflow_does_not_trim_away_forbidden_history(self) -> None:
        init = self.init_task()
        state_path = Path(str(init["state_dir"])) / "state.json"
        state = json.loads(state_path.read_text(encoding="utf-8"))
        state["evidence_refs"] = [
            {"raw_output": "must remain invalid"},
            *[f"legacy-evidence:{index}" for index in range(70)],
        ]
        state_path.write_text(
            json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

        code, doctor, _ = self.run_json(
            ["continuation", "doctor", str(self.root), "--task-id", "WS900"]
        )
        self.assertEqual(2, code)
        self.assertEqual("state_invalid", doctor["error_code"])
        self.assertIn("forbidden raw-history field", doctor["message"])

    def test_legacy_semantic_state_list_overflow_still_fails_closed(self) -> None:
        init = self.init_task()
        state_path = Path(str(init["state_dir"])) / "state.json"
        state = json.loads(state_path.read_text(encoding="utf-8"))
        state["constraints"] = [f"constraint:{index}" for index in range(70)]
        state_path.write_text(
            json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

        code, doctor, _ = self.run_json(
            ["continuation", "doctor", str(self.root), "--task-id", "WS900"]
        )
        self.assertEqual(2, code)
        self.assertEqual("state_invalid", doctor["error_code"])
        self.assertEqual("constraints must be a bounded list", doctor["message"])

    def test_claim_creates_fenced_owner_and_heartbeat_refreshes_liveness(self) -> None:
        init = self.init_task()
        state_dir = Path(str(init["state_dir"]))
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "runner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        self.assertEqual(1, claim["generation"])
        self.assertNotIn("fence_token", claim)
        owner_context = claim["owner_context"]
        self.assertIsInstance(owner_context, dict)
        owner_file = Path(str(owner_context["handle"]))
        self.assertEqual(state_dir / "owner_contexts", owner_file.parent)
        capability = json.loads(owner_file.read_text(encoding="utf-8"))
        credential = str(capability["credential"])
        self.assertRegex(credential, r"^[0-9a-f]{64}$")
        self.assertNotIn(credential, json.dumps(claim, ensure_ascii=False))
        lease_id = str(claim["lease"]["lease_id"])

        persisted = json.loads((state_dir / "lease.json").read_text(encoding="utf-8"))
        self.assertEqual(1, persisted["generation"])
        self.assertIn("fence_token_hash", persisted)
        self.assertNotIn("fence_token", persisted)
        self.assertNotIn("fence_token_hash", claim["lease"])
        self.assertNotIn(credential, json.dumps(persisted, ensure_ascii=False))
        expires_before_heartbeat = persisted["expires_at"]

        code, doctor, stderr = self.run_json(
            ["continuation", "doctor", str(self.root), "--task-id", "WS900"]
        )
        self.assertEqual(0, code, f"{stderr}\n{doctor}")
        self.assertEqual("fresh", doctor["lease"]["liveness"])
        self.assertFalse(doctor["orphan_candidate"])

        code, owner_without_assertions, stderr = self.run_json(
            [
                "continuation",
                "assert-owner",
                str(self.root),
                "--task-id",
                "WS900",
                "--owner-file",
                str(owner_file),
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{owner_without_assertions}")
        self.assertEqual("owner_confirmed", owner_without_assertions["status"])

        code, wrong_lease, wrong_lease_stderr = self.run_raw_json(
            [
                "continuation",
                "assert-owner",
                str(self.root),
                "--task-id",
                "WS900",
                "--lease-id",
                "wrong-lease-id",
                "--owner-file",
                str(owner_file),
            ]
        )
        self.assertEqual(3, code)
        self.assertEqual("legacy_owner_assertion_refused", wrong_lease["error_code"])
        self.assertNotIn("wrong-lease-id", json.dumps(wrong_lease, ensure_ascii=False))
        self.assertNotIn("wrong-lease-id", wrong_lease_stderr)

        code, wrong_generation, _ = self.run_raw_json(
            [
                "continuation",
                "assert-owner",
                str(self.root),
                "--task-id",
                "WS900",
                "--lease-id",
                lease_id,
                "--generation",
                "2",
                "--owner-file",
                str(owner_file),
            ]
        )
        self.assertEqual(3, code)
        self.assertEqual("legacy_owner_assertion_refused", wrong_generation["error_code"])

        capability["credential"] = "0" * 64 if credential != "0" * 64 else "1" * 64
        self._rewrite_owner_context(owner_file, capability)
        code, rejected, _ = self.run_json(
            [
                "continuation",
                "assert-owner",
                str(self.root),
                "--task-id",
                "WS900",
                "--owner-file",
                str(owner_file),
            ]
        )
        self.assertEqual(3, code)
        self.assertEqual("owner_context_binding_mismatch", rejected["error_code"])
        capability["credential"] = credential
        self._rewrite_owner_context(owner_file, capability)

        code, owner, stderr = self.run_json(
            [
                "continuation",
                "assert-owner",
                str(self.root),
                "--task-id",
                "WS900",
                "--lease-id",
                lease_id,
                *self.owner_flags(claim),
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{owner}")
        self.assertEqual("owner_confirmed", owner["status"])

        code, heartbeat, stderr = self.run_json(
            [
                "continuation",
                "heartbeat",
                str(self.root),
                "--task-id",
                "WS900",
                "--lease-id",
                lease_id,
                *self.owner_flags(claim),
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{heartbeat}")
        self.assertEqual("heartbeat_recorded", heartbeat["status"])
        persisted_after_heartbeat = json.loads(
            (state_dir / "lease.json").read_text(encoding="utf-8")
        )
        self.assertEqual(expires_before_heartbeat, persisted_after_heartbeat["expires_at"])

    def test_owner_context_handle_avoids_raw_credential_handoff(self) -> None:
        init = self.init_task()
        state_dir = Path(str(init["state_dir"]))
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "runner-owner-context",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        owner_context = claim["owner_context"]
        self.assertIsInstance(owner_context, dict)
        owner_file = Path(str(owner_context["handle"]))
        capability = json.loads(owner_file.read_text(encoding="utf-8"))
        credential = str(capability["credential"])
        self.assertRegex(credential, r"^[0-9a-f]{64}$")
        self.assertNotIn(credential, json.dumps(claim, ensure_ascii=False))
        self.assertNotIn(credential, (state_dir / "lease.json").read_text(encoding="utf-8"))

        code, prompt, stderr = self.run_json(
            [
                "continuation",
                "prompt",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "runner-owner-context",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{prompt}")
        self.assertIn("owner_context.handle", str(prompt["prompt"]))
        self.assertNotIn(credential, json.dumps(prompt, ensure_ascii=False))

        owner_base = [
            str(self.root),
            "--task-id",
            "WS900",
            "--owner-file",
            str(owner_file),
        ]

        code, owner, stderr = self.run_json(
            ["continuation", "assert-owner", *owner_base]
        )
        self.assertEqual(0, code, f"{stderr}\n{owner}")
        self.assertEqual("owner_confirmed", owner["status"])

        code, heartbeat, stderr = self.run_json(
            ["continuation", "heartbeat", *owner_base]
        )
        self.assertEqual(0, code, f"{stderr}\n{heartbeat}")
        self.assertEqual("heartbeat_recorded", heartbeat["status"])

        code, intent, stderr = self.run_json(
            [
                "continuation",
                "workspace",
                "intent",
                *owner_base,
                "--path",
                "README.md",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{intent}")
        self.assertEqual("workspace_intent_recorded", intent["status"])

        code, progress, stderr = self.run_json(
            [
                "continuation",
                "progress",
                *owner_base,
                "--phase",
                "executing",
                "--milestone",
                "owner-context-transport",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{progress}")
        self.assertEqual("progress_recorded", progress["status"])

        code, checkpoint, stderr = self.run_json(
            [
                "continuation",
                "checkpoint",
                *owner_base,
                "--stage",
                "owner-context-dogfood",
                "--next-action",
                "Release the test owner.",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{checkpoint}")
        self.assertEqual("checkpointed", checkpoint["status"])

        code, release, stderr = self.run_json(
            [
                "continuation",
                "release",
                *owner_base,
                "--final-status",
                "ready",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{release}")
        self.assertEqual("released", release["status"])
        self.assertFalse(owner_file.exists())

    def test_owner_context_fails_closed_when_handle_is_missing(self) -> None:
        self.init_task()
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "runner-missing-file-transport",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        owner_context = claim["owner_context"]
        self.assertIsInstance(owner_context, dict)
        missing_file = Path(str(owner_context["handle"]))
        credential = json.loads(missing_file.read_text(encoding="utf-8"))["credential"]
        missing_file.unlink()
        code, payload, _ = self.run_json(
            [
                "continuation",
                "assert-owner",
                str(self.root),
                "--task-id",
                "WS900",
                "--owner-file",
                str(missing_file),
            ]
        )
        self.assertEqual(3, code)
        self.assertEqual("owner_context_unavailable", payload["error_code"])
        self.assertNotIn(str(credential), json.dumps(payload, ensure_ascii=False))

    def test_owner_context_schema_and_identity_bindings_fail_closed(self) -> None:
        self.init_task()
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "runner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        owner_context = claim["owner_context"]
        self.assertIsInstance(owner_context, dict)
        owner_file = Path(str(owner_context["handle"]))
        original = json.loads(owner_file.read_text(encoding="utf-8"))

        for field, value in (
            ("workspace_root", str(self.root.parent)),
            ("task_id", "WS901"),
            ("runner_id", "runner-b"),
        ):
            with self.subTest(field=field):
                tampered = dict(original)
                tampered[field] = value
                self._rewrite_owner_context(owner_file, tampered)
                code, denied, _ = self.run_json(
                    [
                        "continuation",
                        "assert-owner",
                        str(self.root),
                        "--task-id",
                        "WS900",
                        "--owner-file",
                        str(owner_file),
                    ]
                )
                self.assertEqual(3, code)
                self.assertEqual("owner_context_binding_mismatch", denied["error_code"])

        invalid_schema = dict(original)
        invalid_schema["schema_version"] = "acf.continuation.owner-context.future"
        self._rewrite_owner_context(owner_file, invalid_schema)
        code, denied, _ = self.run_json(
            [
                "continuation",
                "assert-owner",
                str(self.root),
                "--task-id",
                "WS900",
                "--owner-file",
                str(owner_file),
            ]
        )
        self.assertEqual(3, code)
        self.assertEqual("owner_context_binding_mismatch", denied["error_code"])
        self._rewrite_owner_context(owner_file, original)

    def test_release_invalidates_owner_context_even_when_cleanup_fails(self) -> None:
        self.init_task()
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "runner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        owner_context = claim["owner_context"]
        self.assertIsInstance(owner_context, dict)
        owner_file = Path(str(owner_context["handle"]))
        with patch.object(
            continuation_workspace_command.continuation_owner_context,
            "revoke_owner_context",
            side_effect=OSError("simulated cleanup failure"),
        ):
            code, released, stderr = self.run_json(
                [
                    "continuation",
                    "release",
                    str(self.root),
                    "--task-id",
                    "WS900",
                    *self.owner_flags(claim),
                    "--final-status",
                    "ready",
                ]
            )
        self.assertEqual(0, code, f"{stderr}\n{released}")
        self.assertTrue(owner_file.exists())
        self.assertFalse(released["owner_context_cleanup"]["revoked"])
        self.assertTrue(released["owner_context_cleanup"]["authorization_already_invalidated"])
        self.assertTrue(released["warnings"])

        code, denied, _ = self.run_json(
            [
                "continuation",
                "assert-owner",
                str(self.root),
                "--task-id",
                "WS900",
                "--owner-file",
                str(owner_file),
            ]
        )
        self.assertEqual(3, code)
        self.assertEqual("lease_not_active", denied["error_code"])

    def test_claim_owner_context_delivery_failure_does_not_commit_fresh_owner(self) -> None:
        init = self.init_task()
        state_dir = Path(str(init["state_dir"]))
        with patch.object(
            continuation_workspace_command.continuation_owner_context,
            "create_owner_context",
            side_effect=continuation_workspace_command.continuation_owner_context.OwnerContextError(
                "owner context could not be created",
                code="owner_context_unavailable",
            ),
        ):
            code, payload, _ = self.run_json(
                [
                    "continuation",
                    "claim",
                    str(self.root),
                    "--task-id",
                    "WS900",
                    "--runner-id",
                    "runner-undeliverable-file-transport",
                ]
            )
        self.assertEqual(3, code)
        self.assertEqual("owner_context_unavailable", payload["error_code"])
        self.assertFalse((state_dir / "lease.json").exists())
        control = json.loads((state_dir / "control.json").read_text(encoding="utf-8"))
        self.assertEqual(0, int(control.get("generation", 0)))
        code, doctor, stderr = self.run_json(
            ["continuation", "doctor", str(self.root), "--task-id", "WS900"]
        )
        self.assertEqual(0, code, f"{stderr}\n{doctor}")
        self.assertTrue(doctor["can_claim"])
        self.assertEqual("absent", doctor["lease"]["state"])

    def test_claim_owner_commit_faults_restore_all_pre_call_files(self) -> None:
        for failure_position, task_id in ((2, "WS941"), (3, "WS942"), (4, "WS943")):
            with self.subTest(failure_position=failure_position):
                init = self.init_task(task_id)
                state_dir = Path(str(init["state_dir"]))
                targets = [
                    state_dir / "control.json",
                    state_dir / "lease.json",
                    state_dir / "rounds.json",
                    state_dir / "workspace.json",
                    state_dir / "state.json",
                ]
                before = self._file_snapshot(targets)
                owner_dir = state_dir / "owner_contexts"
                original_write = continuation._write_json
                counter = {"value": 0}

                def fail_selected_write(path: Path, payload: dict[str, object]) -> None:
                    if path in targets:
                        counter["value"] += 1
                        if counter["value"] == failure_position:
                            raise OSError(f"injected owner commit failure {failure_position}")
                    original_write(path, payload)

                with patch.object(continuation, "_write_json", side_effect=fail_selected_write):
                    code, failed, _ = self.run_json(
                        [
                            "continuation",
                            "claim",
                            str(self.root),
                            "--task-id",
                            task_id,
                            "--runner-id",
                            "runner-fault-injection",
                        ]
                    )
                self.assertEqual(3, code)
                self.assertEqual("continuation_owner_commit_failed", failed["error_code"])
                self._assert_file_snapshot(before)
                self.assertEqual([], list(owner_dir.glob("ctx-*.json")) if owner_dir.exists() else [])

    def test_recover_owner_commit_faults_restore_full_recovery_state(self) -> None:
        for failure_position, task_id in (
            (2, "WS944"),
            (3, "WS945"),
            (4, "WS946"),
            (6, "WS947"),
            (7, "WS948"),
            (8, "WS949"),
        ):
            with self.subTest(failure_position=failure_position):
                state_dir, claim, reconciled = self._prepare_recoverable_effect_task(task_id)
                targets = [
                    state_dir / "control.json",
                    state_dir / "lease.json",
                    state_dir / "rounds.json",
                    state_dir / "effects.json",
                    state_dir / "workspace.json",
                    state_dir / "state.json",
                    state_dir / "coordination.json",
                    state_dir / "last_recovery.json",
                ]
                before = self._file_snapshot(targets)
                owner_dir = state_dir / "owner_contexts"
                owner_files_before = {
                    path.name: path.read_bytes() for path in owner_dir.glob("ctx-*.json")
                }
                original_write = continuation._write_json
                counter = {"value": 0}

                def fail_selected_write(path: Path, payload: dict[str, object]) -> None:
                    if path in targets:
                        counter["value"] += 1
                        if counter["value"] == failure_position:
                            raise OSError(f"injected recovery commit failure {failure_position}")
                    original_write(path, payload)

                with patch.object(continuation, "_write_json", side_effect=fail_selected_write):
                    code, failed, _ = self.run_json(
                        [
                            "continuation",
                            "recover",
                            str(self.root),
                            "--task-id",
                            task_id,
                            "--reconcile-id",
                            str(reconciled["receipt"]["receipt_id"]),
                            "--runner-id",
                            "runner-b",
                        ]
                    )
                self.assertEqual(3, code)
                self.assertEqual("continuation_owner_commit_failed", failed["error_code"])
                self._assert_file_snapshot(before)
                owner_files_after = {
                    path.name: path.read_bytes() for path in owner_dir.glob("ctx-*.json")
                }
                self.assertEqual(owner_files_before, owner_files_after)
                persisted_lease = json.loads((state_dir / "lease.json").read_text(encoding="utf-8"))
                self.assertEqual(claim["lease"]["lease_id"], persisted_lease["lease_id"])

    def test_recover_owner_context_delivery_failure_does_not_advance_generation(self) -> None:
        init = self.init_task()
        state_dir = Path(str(init["state_dir"]))
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "runner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        old_owner = claim["owner_context"]
        self.assertIsInstance(old_owner, dict)
        old_owner_file = Path(str(old_owner["handle"]))
        lease_path = state_dir / "lease.json"
        lease = json.loads(lease_path.read_text(encoding="utf-8"))
        lease["issued_at"] = continuation._iso(
            continuation._now() - timedelta(minutes=60)
        )
        lease["last_heartbeat_at"] = continuation._iso(
            continuation._now() - timedelta(minutes=31)
        )
        continuation._write_json(lease_path, lease)

        code, reconciled, stderr = self.run_json(
            [
                "continuation",
                "reconcile",
                str(self.root),
                "--task-id",
                "WS900",
                "--owner-ended",
                "--evidence-ref",
                "scheduler:runner-a-ended",
                "--reason",
                "Scheduler confirmed that the stale owner ended.",
                "--record",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{reconciled}")
        self.assertTrue(reconciled["eligible_for_recover"], reconciled)

        with patch.object(
            continuation_workspace_command.continuation_owner_context,
            "create_owner_context",
            side_effect=continuation_workspace_command.continuation_owner_context.OwnerContextError(
                "owner context could not be created",
                code="owner_context_unavailable",
            ),
        ):
            code, failed, _ = self.run_json(
                [
                    "continuation",
                    "recover",
                    str(self.root),
                    "--task-id",
                    "WS900",
                    "--reconcile-id",
                    str(reconciled["receipt"]["receipt_id"]),
                    "--runner-id",
                    "runner-b",
                ]
            )
        self.assertEqual(3, code)
        self.assertEqual("owner_context_unavailable", failed["error_code"])
        control = json.loads((state_dir / "control.json").read_text(encoding="utf-8"))
        persisted_lease = json.loads(lease_path.read_text(encoding="utf-8"))
        self.assertEqual(1, control["generation"])
        self.assertEqual(claim["lease"]["lease_id"], persisted_lease["lease_id"])
        self.assertTrue(old_owner_file.exists())

    def test_post_commit_stale_owner_cleanup_is_best_effort_for_claim_and_recover(self) -> None:
        self.init_task("WS951")
        code, first_claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS951",
                "--runner-id",
                "runner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{first_claim}")
        first_owner_file = Path(str(first_claim["owner_context"]["handle"]))
        with patch.object(
            continuation_workspace_command.continuation_owner_context,
            "revoke_owner_context",
            return_value=False,
        ):
            code, released, stderr = self.run_json(
                [
                    "continuation",
                    "release",
                    str(self.root),
                    "--task-id",
                    "WS951",
                    *self.owner_flags(first_claim),
                    "--final-status",
                    "ready",
                ]
            )
        self.assertEqual(0, code, f"{stderr}\n{released}")
        self.assertTrue(first_owner_file.exists())

        with patch.object(
            continuation_workspace_command.continuation_owner_context,
            "revoke_other_owner_contexts",
            side_effect=OSError("simulated stale cleanup failure"),
        ):
            code, second_claim, stderr = self.run_json(
                [
                    "continuation",
                    "claim",
                    str(self.root),
                    "--task-id",
                    "WS951",
                    "--runner-id",
                    "runner-b",
                ]
            )
        self.assertEqual(0, code, f"{stderr}\n{second_claim}")
        self.assertEqual(2, second_claim["generation"])
        self.assertTrue(Path(str(second_claim["owner_context"]["handle"])).is_file())
        self.assertTrue(first_owner_file.exists())

        state_dir, _old_claim, reconciled = self._prepare_recoverable_effect_task("WS952")
        owner_files_before = set((state_dir / "owner_contexts").glob("ctx-*.json"))
        with patch.object(
            continuation_workspace_command.continuation_owner_context,
            "revoke_other_owner_contexts",
            side_effect=OSError("simulated recovery stale cleanup failure"),
        ):
            code, recovered, stderr = self.run_json(
                [
                    "continuation",
                    "recover",
                    str(self.root),
                    "--task-id",
                    "WS952",
                    "--reconcile-id",
                    str(reconciled["receipt"]["receipt_id"]),
                    "--runner-id",
                    "runner-recovery",
                ]
            )
        self.assertEqual(0, code, f"{stderr}\n{recovered}")
        recovered_file = Path(str(recovered["owner_context"]["handle"]))
        self.assertTrue(recovered_file.is_file())
        self.assertTrue(owner_files_before.issubset(set((state_dir / "owner_contexts").glob("ctx-*.json"))))

    def test_missing_and_retired_owner_transports_are_safe(self) -> None:
        init = self.init_task()
        state_dir = Path(str(init["state_dir"]))
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "runner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")

        code, missing, _ = self.run_json(
            [
                "continuation",
                "assert-owner",
                str(self.root),
                "--task-id",
                "WS900",
            ]
        )
        self.assertEqual(3, code)
        self.assertEqual("owner_context_required", missing["error_code"])

        legacy_secret = "legacy-owner-secret-must-not-be-reflected"
        code, raw_legacy, raw_legacy_stderr = self.run_raw_json(
            [
                "continuation",
                "assert-owner",
                str(self.root),
                "--task-id",
                "WS900",
                "--fence-token",
                legacy_secret,
            ]
        )
        self.assertEqual(3, code)
        self.assertEqual("legacy_owner_transport_refused", raw_legacy["error_code"])
        self.assertNotIn(legacy_secret, json.dumps(raw_legacy, ensure_ascii=False))
        self.assertNotIn(legacy_secret, raw_legacy_stderr)

        code, released, stderr = self.run_json(
            [
                "continuation",
                "release",
                str(self.root),
                "--task-id",
                "WS900",
                *self.owner_flags(claim),
                "--final-status",
                "ready",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{released}")

        with patch.dict(os.environ, {"ACF_CONTINUATION_FENCE_TOKEN_FILE": "retired-owner-file"}, clear=False):
            code, second_claim, stderr = self.run_json(
                [
                    "continuation",
                    "claim",
                    str(self.root),
                    "--task-id",
                    "WS900",
                    "--runner-id",
                    "runner-b",
                ]
            )
        self.assertEqual(0, code, f"{stderr}\n{second_claim}")
        self.assertEqual("claimed", second_claim["status"])
        self.assertTrue((state_dir / "lease.json").exists())

    def test_owner_protected_parser_schema_is_handle_only(self) -> None:
        commands = (
            ["continuation", "assert-owner"],
            ["continuation", "heartbeat"],
            ["continuation", "renew"],
            ["continuation", "checkpoint"],
            ["continuation", "progress"],
            ["continuation", "effect", "prepare"],
            ["continuation", "effect", "update"],
            ["continuation", "workspace", "intent"],
            ["continuation", "workspace", "reclassify"],
            ["continuation", "workspace", "refresh"],
            ["continuation", "execution", "run"],
            ["continuation", "release"],
        )
        for command in commands:
            with self.subTest(command=command):
                stdout = io.StringIO()
                stderr = io.StringIO()
                with redirect_stdout(stdout), redirect_stderr(stderr):
                    code = acf.main([*command, "--help"])
                self.assertEqual(0, code, stderr.getvalue())
                help_text = stdout.getvalue()
                self.assertIn("--owner-file", help_text)
                self.assertNotIn("--fence-token", help_text)
                self.assertNotIn("--lease-id", help_text)
                self.assertNotIn("--generation", help_text)

        for retired_option, retired_value in (
            ("--lease-id", "lease-should-not-be-public"),
            ("--generation", "17"),
        ):
            code, refused, refused_stderr = self.run_raw_json(
                [
                    "continuation",
                    "assert-owner",
                    str(self.root),
                    "--task-id",
                    "WS900",
                    retired_option,
                    retired_value,
                ]
            )
            self.assertEqual(3, code)
            self.assertEqual("legacy_owner_assertion_refused", refused["error_code"])
            self.assertNotIn(retired_value, json.dumps(refused, ensure_ascii=False))
            self.assertNotIn(retired_value, refused_stderr)

    def test_active_lease_without_current_owner_context_projects_migration_hold(self) -> None:
        self.init_task("WS950")
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS950",
                "--runner-id",
                "runner-pre-upgrade",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        owner_context = claim["owner_context"]
        self.assertIsInstance(owner_context, dict)
        Path(str(owner_context["handle"])).unlink()

        code, doctor, stderr = self.run_json(
            ["continuation", "doctor", str(self.root), "--task-id", "WS950"]
        )
        self.assertEqual(0, code, f"{stderr}\n{doctor}")
        self.assertTrue(doctor["owner_context_transport"]["migration_required"])
        self.assertIn("owner_context_migration_required", doctor["blocked_reasons"])
        self.assertTrue(any("reconcile/recover" in action for action in doctor["next_actions"]))

        code, prompt, stderr = self.run_json(
            [
                "continuation",
                "prompt",
                str(self.root),
                "--task-id",
                "WS950",
                "--runner-id",
                "runner-pre-upgrade",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{prompt}")
        self.assertEqual(
            "legacy_owner_context_migration_required",
            prompt["owner_context"]["disposition"],
        )
        self.assertIn("Do not perform .90 owner-protected writes", prompt["prompt"])
        self.assertNotIn("Continue under the current local owner-context capability", prompt["prompt"])

    def test_active_legacy_token_file_migrates_locally_without_owner_identity_change(self) -> None:
        init = self.init_task("WS953")
        state_dir = Path(str(init["state_dir"]))
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS953",
                "--runner-id",
                "runner-pre-90",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        owner_file = Path(str(claim["owner_context"]["handle"]))
        credential = json.loads(owner_file.read_text(encoding="utf-8"))["credential"]
        owner_file.unlink()
        legacy_file = Path(self._home.name) / "pre-90-owner.token"
        legacy_file.write_text(str(credential) + "\n", encoding="utf-8")
        if os.name != "nt":
            os.chmod(legacy_file, 0o600)

        code, doctor, stderr = self.run_json(
            ["continuation", "doctor", str(self.root), "--task-id", "WS953"]
        )
        self.assertEqual(0, code, f"{stderr}\n{doctor}")
        self.assertTrue(doctor["owner_context_transport"]["migration_required"])

        code, migrated, stderr = self.run_json(
            [
                "continuation",
                "owner",
                "migrate-legacy-token-file",
                str(self.root),
                "--task-id",
                "WS953",
                "--legacy-token-file",
                str(legacy_file),
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{migrated}")
        self.assertEqual("owner_context_migrated", migrated["status"])
        self.assertEqual(claim["generation"], migrated["generation"])
        self.assertEqual(claim["lease"]["lease_id"], migrated["lease"]["lease_id"])
        self.assertFalse(legacy_file.exists())
        self.assertNotIn(str(credential), json.dumps(migrated, ensure_ascii=False))
        self.assertNotIn(str(credential), stderr)

        code, heartbeat, stderr = self.run_json(
            [
                "continuation",
                "heartbeat",
                str(self.root),
                "--task-id",
                "WS953",
                "--owner-file",
                str(migrated["owner_context"]["handle"]),
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{heartbeat}")
        self.assertEqual("heartbeat_recorded", heartbeat["status"])
        persisted = json.loads((state_dir / "lease.json").read_text(encoding="utf-8"))
        self.assertEqual(claim["generation"], persisted["generation"])
        self.assertEqual(claim["lease"]["lease_id"], persisted["lease_id"])

    def test_active_legacy_token_file_migration_mismatch_fails_closed(self) -> None:
        init = self.init_task("WS954")
        state_dir = Path(str(init["state_dir"]))
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS954",
                "--runner-id",
                "runner-pre-90",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        owner_file = Path(str(claim["owner_context"]["handle"]))
        owner_file.unlink()
        legacy_file = Path(self._home.name) / "wrong-pre-90-owner.token"
        legacy_file.write_text("0" * 64 + "\n", encoding="utf-8")
        if os.name != "nt":
            os.chmod(legacy_file, 0o600)

        code, refused, stderr = self.run_json(
            [
                "continuation",
                "owner",
                "migrate-legacy-token-file",
                str(self.root),
                "--task-id",
                "WS954",
                "--legacy-token-file",
                str(legacy_file),
            ]
        )
        self.assertEqual(3, code)
        self.assertEqual("legacy_owner_transport_mismatch", refused["error_code"])
        self.assertTrue(legacy_file.exists())
        self.assertEqual([], list((state_dir / "owner_contexts").glob("ctx-*.json")))
        self.assertNotIn("0" * 64, json.dumps(refused, ensure_ascii=False))
        self.assertNotIn("0" * 64, stderr)

    def test_owner_protected_public_fields_refuse_credentials_but_allow_digests(self) -> None:
        init = self.init_task()
        state_dir = Path(str(init["state_dir"]))
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "runner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        owner = self.owner_flags(claim)

        rejected_commands = (
            ["progress", "--milestone", "api_key=progress-secret"],
            [
                "effect",
                "prepare",
                "--key",
                "password=effect-secret",
                "--kind",
                "external-write",
            ],
            ["checkpoint", "--stage", "Authorization: Bearer checkpoint-secret"],
        )
        for command in rejected_commands:
            with self.subTest(command=command):
                code, rejected, _ = self.run_json(
                    [
                        "continuation",
                        *command[:1],
                        *(command[1:2] if command[0] == "effect" else []),
                        str(self.root),
                        "--task-id",
                        "WS900",
                        *owner,
                        *(command[2:] if command[0] == "effect" else command[1:]),
                    ]
                )
                self.assertEqual(3, code)
                self.assertEqual("sensitive_value_refused", rejected["error_code"])

        digest = "d" * 64
        code, prepared, stderr = self.run_json(
            [
                "continuation",
                "effect",
                "prepare",
                str(self.root),
                "--task-id",
                "WS900",
                *owner,
                "--key",
                digest,
                "--kind",
                "external-write",
                "--external-id",
                "runtime-job-123",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{prepared}")
        self.assertEqual(digest, prepared["effect"]["logical_key"])
        self.assertEqual("runtime-job-123", prepared["effect"]["external_id"])

        canonical_text = "\n".join(
            path.read_text(encoding="utf-8")
            for path in state_dir.glob("*.json")
        )
        for secret in ("progress-secret", "effect-secret", "checkpoint-secret"):
            self.assertNotIn(secret, canonical_text)

    def test_clean_release_preserves_checkpointed_waiting_external_status(self) -> None:
        """WS079 regression: release must not silently convert an external wait to ready."""
        self.init_task()
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "runner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        lease_id = str(claim["lease"]["lease_id"])

        code, checkpoint, stderr = self.run_json(
            [
                "continuation",
                "checkpoint",
                str(self.root),
                "--task-id",
                "WS900",
                "--lease-id",
                lease_id,
                *self.owner_flags(claim),
                "--status",
                "waiting_external",
                "--next-action",
                "Wait for the existing external job identity.",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{checkpoint}")
        self.assertEqual("waiting_external", checkpoint["state"]["status"])

        code, released, stderr = self.run_json(
            [
                "continuation",
                "release",
                str(self.root),
                "--task-id",
                "WS900",
                "--lease-id",
                lease_id,
                *self.owner_flags(claim),
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{released}")
        self.assertEqual("waiting_external", released["state"]["status"])
        self.assertEqual(
            "Wait for the existing external job identity.",
            released["state"]["next_action"],
        )

    def test_task_owned_wip_release_succeeds_without_git_commit(self) -> None:
        self.init_task()
        code, claim, _ = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "runner-a",
            ]
        )
        self.assertEqual(0, code, claim)
        lease_id = str(claim["lease"]["lease_id"])
        code, intent, stderr = self.run_json(
            [
                "continuation",
                "workspace",
                "intent",
                str(self.root),
                "--task-id",
                "WS900",
                "--lease-id",
                lease_id,
                *self.owner_flags(claim),
                "--path",
                "dirty.txt",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{intent}")
        (self.root / "dirty.txt").write_text("dirty\n", encoding="utf-8")

        code, release, _ = self.run_json(
            [
                "continuation",
                "release",
                str(self.root),
                "--task-id",
                "WS900",
                "--lease-id",
                lease_id,
                *self.owner_flags(claim),
            ]
        )
        self.assertEqual(0, code, release)
        self.assertEqual("released", release["status"])
        self.assertEqual("ready", release["state"]["status"])
        self.assertEqual(["dirty.txt"], release["workspace"]["task_owned_paths"])
        self.assertEqual(["dirty.txt"], release["workspace"]["write_intent_paths"])
        self.assertTrue((self.root / "dirty.txt").exists())

        code, doctor, stderr = self.run_json(
            ["continuation", "doctor", str(self.root), "--task-id", "WS900"]
        )
        self.assertEqual(0, code, f"{stderr}\n{doctor}")
        self.assertTrue(doctor["can_claim"], doctor)
        self.assertNotIn("worktree_dirty", doctor["blocked_reasons"])
        self.assertEqual(["dirty.txt"], doctor["workspace"]["task_owned_paths"])

        code, inherited, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "runner-b",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{inherited}")
        self.assertGreater(int(inherited["generation"]), int(claim["generation"]))
        self.assertEqual(["dirty.txt"], inherited["workspace"]["task_owned_paths"])
        self.assertEqual(["dirty.txt"], inherited["workspace"]["write_intent_paths"])

    def test_tracked_unstaged_task_owned_wip_release_does_not_false_drift(self) -> None:
        self.init_task("WS908")
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS908",
                "--runner-id",
                "runner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        code, intent, stderr = self.run_json(
            [
                "continuation",
                "workspace",
                "intent",
                str(self.root),
                "--task-id",
                "WS908",
                "--lease-id",
                str(claim["lease"]["lease_id"]),
                *self.owner_flags(claim),
                "--path",
                "README.md",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{intent}")
        (self.root / "README.md").write_text("continuation updated\n", encoding="utf-8")

        code, released, stderr = self.run_json(
            [
                "continuation",
                "release",
                str(self.root),
                "--task-id",
                "WS908",
                "--lease-id",
                str(claim["lease"]["lease_id"]),
                *self.owner_flags(claim),
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{released}")
        self.assertEqual(["README.md"], released["workspace"]["task_owned_paths"])

        code, doctor, stderr = self.run_json(
            ["continuation", "doctor", str(self.root), "--task-id", "WS908"]
        )
        self.assertEqual(0, code, f"{stderr}\n{doctor}")
        self.assertTrue(doctor["can_claim"], doctor)
        self.assertNotIn("workspace_conflict", doctor["blocked_reasons"])
        self.assertEqual([], doctor["workspace"]["conflicts"])
        self.assertEqual(["README.md"], doctor["workspace"]["task_owned_paths"])

    def test_legacy_raw_porcelain_digest_is_healed_without_accepting_content_drift(self) -> None:
        init = self.init_task("WS908")
        state_dir = Path(str(init["state_dir"]))
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS908",
                "--runner-id",
                "runner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        code, intent, stderr = self.run_json(
            [
                "continuation",
                "workspace",
                "intent",
                str(self.root),
                "--task-id",
                "WS908",
                "--lease-id",
                str(claim["lease"]["lease_id"]),
                *self.owner_flags(claim),
                "--path",
                "README.md",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{intent}")
        (self.root / "README.md").write_text("legacy handoff\n", encoding="utf-8")
        code, released, stderr = self.run_json(
            [
                "continuation",
                "release",
                str(self.root),
                "--task-id",
                "WS908",
                "--lease-id",
                str(claim["lease"]["lease_id"]),
                *self.owner_flags(claim),
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{released}")

        workspace_path = state_dir / "workspace.json"
        workspace = json.loads(workspace_path.read_text(encoding="utf-8"))
        self.assertEqual("M", workspace["task_owned"][0]["status"])
        workspace["task_owned"][0]["digest"] = continuation_workspace._entry_digest(
            self.root, "README.md", " M"
        )
        workspace_path.write_text(
            json.dumps(workspace, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

        code, doctor, stderr = self.run_json(
            ["continuation", "doctor", str(self.root), "--task-id", "WS908"]
        )
        self.assertEqual(0, code, f"{stderr}\n{doctor}")
        self.assertTrue(doctor["can_claim"], doctor)
        self.assertEqual([], doctor["workspace"]["conflicts"])

        code, inherited, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS908",
                "--runner-id",
                "runner-b",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{inherited}")
        healed = json.loads(workspace_path.read_text(encoding="utf-8"))
        live = continuation_workspace.git_snapshot(self.root)["entries"][0]
        self.assertEqual(live["digest"], healed["task_owned"][0]["digest"])

    def test_task_owned_wip_can_cross_multiple_generations_without_commit(self) -> None:
        self.init_task("WS908")
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS908",
                "--runner-id",
                "runner-1",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        code, intent, stderr = self.run_json(
            [
                "continuation",
                "workspace",
                "intent",
                str(self.root),
                "--task-id",
                "WS908",
                "--lease-id",
                str(claim["lease"]["lease_id"]),
                *self.owner_flags(claim),
                "--path",
                "feature.txt",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{intent}")
        (self.root / "feature.txt").write_text("generation 1\n", encoding="utf-8")

        current = claim
        for generation_number in (2, 3):
            code, released, stderr = self.run_json(
                [
                    "continuation",
                    "release",
                    str(self.root),
                    "--task-id",
                    "WS908",
                    "--lease-id",
                    str(current["lease"]["lease_id"]),
                    *self.owner_flags(current),
                ]
            )
            self.assertEqual(0, code, f"{stderr}\n{released}")
            self.assertEqual(["feature.txt"], released["workspace"]["task_owned_paths"])
            code, current, stderr = self.run_json(
                [
                    "continuation",
                    "claim",
                    str(self.root),
                    "--task-id",
                    "WS908",
                    "--runner-id",
                    f"runner-{generation_number}",
                ]
            )
            self.assertEqual(0, code, f"{stderr}\n{current}")
            self.assertEqual(["feature.txt"], current["workspace"]["task_owned_paths"])
            (self.root / "feature.txt").write_text(
                f"generation {generation_number}\n", encoding="utf-8"
            )

    def test_ownerless_task_owned_drift_blocks_next_claim_by_provenance(self) -> None:
        self.init_task("WS908")
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS908",
                "--runner-id",
                "runner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        code, intent, stderr = self.run_json(
            [
                "continuation",
                "workspace",
                "intent",
                str(self.root),
                "--task-id",
                "WS908",
                "--lease-id",
                str(claim["lease"]["lease_id"]),
                *self.owner_flags(claim),
                "--path",
                "handoff.txt",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{intent}")
        (self.root / "handoff.txt").write_text("owned v1\n", encoding="utf-8")
        code, released, stderr = self.run_json(
            [
                "continuation",
                "release",
                str(self.root),
                "--task-id",
                "WS908",
                "--lease-id",
                str(claim["lease"]["lease_id"]),
                *self.owner_flags(claim),
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{released}")

        (self.root / "handoff.txt").write_text("unknown owner edit\n", encoding="utf-8")
        code, doctor, stderr = self.run_json(
            ["continuation", "doctor", str(self.root), "--task-id", "WS908"]
        )
        self.assertEqual(0, code, f"{stderr}\n{doctor}")
        self.assertFalse(doctor["can_claim"])
        self.assertIn("workspace_conflict", doctor["blocked_reasons"])
        self.assertNotIn("worktree_dirty", doctor["blocked_reasons"])
        self.assertEqual(
            "task_owned_handoff_drift",
            doctor["workspace"]["conflicts"][0]["reason"],
        )

    def test_legacy_changed_paths_report_provenance_missing_not_worktree_dirty(self) -> None:
        init = self.init_task("WS908")
        state_dir = Path(str(init["state_dir"]))
        (state_dir / "workspace.json").unlink()
        (self.root / "unknown.txt").write_text("unknown provenance\n", encoding="utf-8")

        code, doctor, stderr = self.run_json(
            ["continuation", "doctor", str(self.root), "--task-id", "WS908"]
        )
        self.assertEqual(0, code, f"{stderr}\n{doctor}")
        self.assertFalse(doctor["can_claim"])
        self.assertIn("workspace_provenance_missing", doctor["blocked_reasons"])
        self.assertNotIn("worktree_dirty", doctor["blocked_reasons"])
        self.assertEqual(["unknown.txt"], doctor["workspace"]["unclassified_paths"])

    def test_ws009_legacy_no_manifest_reviewed_wip_stays_blocked_without_adoption_receipt(
        self,
    ) -> None:
        """Freeze the .63 legacy handoff gap before adding an explicit adoption path."""
        init = self.init_task("WS909")
        state_dir = Path(str(init["state_dir"]))
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS909",
                "--runner-id",
                "legacy-owner",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        lease_id = str(claim["lease"]["lease_id"])
        code, intent, stderr = self.run_json(
            [
                "continuation",
                "workspace",
                "intent",
                str(self.root),
                "--task-id",
                "WS909",
                "--lease-id",
                lease_id,
                *self.owner_flags(claim),
                "--path",
                "reviewed-wip.txt",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{intent}")
        (self.root / "reviewed-wip.txt").write_text("reviewed task WIP\n", encoding="utf-8")

        # Simulate an upgrade from a pre-workspace-manifest continuation while
        # preserving the old lease and round history.
        (state_dir / "workspace.json").unlink()
        lease_path = state_dir / "lease.json"
        lease = json.loads(lease_path.read_text(encoding="utf-8"))
        lease["issued_at"] = continuation._iso(continuation._now() - timedelta(minutes=60))
        lease["last_heartbeat_at"] = continuation._iso(
            continuation._now() - timedelta(minutes=31)
        )
        continuation._write_json(lease_path, lease)

        code, reconciled, stderr = self.run_json(
            [
                "continuation",
                "reconcile",
                str(self.root),
                "--task-id",
                "WS909",
                "--owner-ended",
                "--evidence-ref",
                "review:reviewed-wip.txt",
                "--reason",
                "The old owner ended and the task WIP was reviewed, but no adoption receipt exists.",
                "--record",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{reconciled}")
        self.assertEqual("blocked", reconciled["decision"])
        self.assertFalse(reconciled["eligible_for_recover"])
        self.assertIn("workspace_provenance_missing", reconciled["reasons"])
        self.assertEqual("absent", reconciled["observation"]["workspace_state"])
        self.assertEqual(
            ["reviewed-wip.txt"],
            reconciled["observation"]["workspace_unclassified_paths"],
        )
        self.assertEqual(
            claim["lease"]["generation"],
            reconciled["observation"]["latest_round"]["generation"],
        )

        code, denied, _ = self.run_json(
            [
                "continuation",
                "recover",
                str(self.root),
                "--task-id",
                "WS909",
                "--reconcile-id",
                str(reconciled["receipt"]["receipt_id"]),
                "--runner-id",
                "new-owner",
            ]
        )
        self.assertEqual(3, code)
        self.assertEqual("recovery_not_authorized", denied["error_code"])

    def test_ws009_legacy_no_manifest_reviewed_wip_can_be_adopted_without_resetting_history(
        self,
    ) -> None:
        init = self.init_task("WS909")
        state_dir = Path(str(init["state_dir"]))
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS909",
                "--runner-id",
                "legacy-owner",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        code, intent, stderr = self.run_json(
            [
                "continuation",
                "workspace",
                "intent",
                str(self.root),
                "--task-id",
                "WS909",
                "--lease-id",
                str(claim["lease"]["lease_id"]),
                *self.owner_flags(claim),
                "--path",
                "reviewed-wip.txt",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{intent}")
        (self.root / "reviewed-wip.txt").write_text("reviewed task WIP\n", encoding="utf-8")
        (self.root / "external-note.txt").write_text("reviewed external WIP\n", encoding="utf-8")

        (state_dir / "workspace.json").unlink()
        lease_path = state_dir / "lease.json"
        lease = json.loads(lease_path.read_text(encoding="utf-8"))
        lease["issued_at"] = continuation._iso(continuation._now() - timedelta(minutes=60))
        lease["last_heartbeat_at"] = continuation._iso(
            continuation._now() - timedelta(minutes=31)
        )
        lease["expires_at"] = continuation._iso(continuation._now() - timedelta(minutes=1))
        continuation._write_json(lease_path, lease)
        preserved = {
            name: (state_dir / name).read_bytes()
            for name in ("control.json", "state.json", "rounds.json", "lease.json")
        }

        code, doctor, stderr = self.run_json(
            ["continuation", "doctor", str(self.root), "--task-id", "WS909"]
        )
        self.assertEqual(0, code, f"{stderr}\n{doctor}")
        self.assertIn("workspace_provenance_missing", doctor["blocked_reasons"])
        self.assertTrue(any("workspace adopt" in action for action in doctor["next_actions"]))

        code, incomplete, _ = self.run_json(
            [
                "continuation",
                "workspace",
                "adopt",
                str(self.root),
                "--task-id",
                "WS909",
                "--task-owned",
                "reviewed-wip.txt",
                "--evidence-ref",
                "review:reviewed-wip.txt",
                "--reason",
                "Reviewed legacy handoff WIP.",
            ]
        )
        self.assertEqual(3, code)
        self.assertEqual("workspace_adoption_incomplete", incomplete["error_code"])

        code, adopted, stderr = self.run_json(
            [
                "continuation",
                "workspace",
                "adopt",
                str(self.root),
                "--task-id",
                "WS909",
                "--task-owned",
                "reviewed-wip.txt",
                "--baseline-external",
                "external-note.txt",
                "--evidence-ref",
                "review:reviewed-wip.txt",
                "--evidence-ref",
                "review:external-note.txt",
                "--reason",
                "Reviewed legacy handoff WIP and external baseline.",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{adopted}")
        self.assertEqual("workspace_adopted", adopted["status"])
        self.assertEqual(int(claim["generation"]), adopted["adoption"]["prior_generation"])
        self.assertEqual(["reviewed-wip.txt"], adopted["workspace"]["task_owned_paths"])
        self.assertEqual(["external-note.txt"], adopted["workspace"]["baseline_external_paths"])
        self.assertEqual(
            {"baseline_external", "task_owned"},
            {entry["classification"] for entry in adopted["adoption"]["entries"]},
        )
        for entry in adopted["adoption"]["entries"]:
            self.assertTrue(entry["evidence_refs"])
            self.assertEqual(64, len(entry["digest"]))
        for name, before in preserved.items():
            self.assertEqual(before, (state_dir / name).read_bytes(), name)

        code, reconciled, stderr = self.run_json(
            [
                "continuation",
                "reconcile",
                str(self.root),
                "--task-id",
                "WS909",
                "--owner-ended",
                "--evidence-ref",
                "review:legacy-owner-ended",
                "--reason",
                "The old owner ended and adopted WIP remained unchanged.",
                "--record",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{reconciled}")
        self.assertEqual("eligible", reconciled["decision"])
        self.assertNotIn("workspace_provenance_missing", reconciled["reasons"])
        code, recovered, stderr = self.run_json(
            [
                "continuation",
                "recover",
                str(self.root),
                "--task-id",
                "WS909",
                "--reconcile-id",
                str(reconciled["receipt"]["receipt_id"]),
                "--runner-id",
                "new-owner",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{recovered}")
        self.assertEqual(["reviewed-wip.txt"], recovered["workspace"]["task_owned_paths"])
        self.assertEqual(["external-note.txt"], recovered["workspace"]["baseline_external_paths"])

    def test_ws009_legacy_workspace_adoption_fails_closed_on_active_owner_or_head_drift(
        self,
    ) -> None:
        init = self.init_task("WS909")
        state_dir = Path(str(init["state_dir"]))
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS909",
                "--runner-id",
                "legacy-owner",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        (self.root / "reviewed-wip.txt").write_text("reviewed task WIP\n", encoding="utf-8")
        (state_dir / "workspace.json").unlink()

        adopt_args = [
            "continuation",
            "workspace",
            "adopt",
            str(self.root),
            "--task-id",
            "WS909",
            "--task-owned",
            "reviewed-wip.txt",
            "--evidence-ref",
            "review:reviewed-wip.txt",
            "--reason",
            "Reviewed legacy task WIP.",
        ]
        code, active, _ = self.run_json(adopt_args)
        self.assertEqual(3, code)
        self.assertEqual("workspace_adoption_owner_active", active["error_code"])

        lease_path = state_dir / "lease.json"
        lease = json.loads(lease_path.read_text(encoding="utf-8"))
        lease["issued_at"] = continuation._iso(continuation._now() - timedelta(minutes=60))
        lease["last_heartbeat_at"] = continuation._iso(
            continuation._now() - timedelta(minutes=31)
        )
        lease["expires_at"] = continuation._iso(continuation._now() - timedelta(minutes=1))
        continuation._write_json(lease_path, lease)
        self._git("add", "reviewed-wip.txt")
        self._git("commit", "-m", "advance head after legacy owner")
        (self.root / "reviewed-wip.txt").write_text("reviewed task WIP after head drift\n", encoding="utf-8")

        code, drifted, _ = self.run_json(adopt_args)
        self.assertEqual(3, code)
        self.assertEqual("workspace_adoption_head_mismatch", drifted["error_code"])

    def test_ws009_legacy_workspace_adoption_enforces_task_owned_scope(self) -> None:
        snapshot = {
            "head": "a" * 40,
            "entries": [
                {
                    "schema_version": continuation_workspace.ENTRY_SCHEMA,
                    "path": "docs/outside.md",
                    "status": "??",
                    "digest": "b" * 64,
                }
            ],
        }
        with self.assertRaises(continuation_workspace.ContinuationWorkspaceError) as raised:
            continuation_workspace.adopt_legacy_manifest(
                task_id="WS909",
                prior_generation=3,
                snapshot=snapshot,
                task_owned_paths=["docs/outside.md"],
                baseline_external_paths=[],
                allowed_scopes=["src/**"],
                candidate_paths={"docs/outside.md": ["docs/outside.md"]},
                evidence_refs=["review:outside"],
                reason="Reviewed path outside the bound Workstream scope.",
                receipt_id="receipt-1",
                now=continuation._iso(),
            )
        self.assertEqual("workspace_adoption_out_of_scope", raised.exception.code)

    def test_ws008_preexisting_unrelated_dirty_is_baseline_not_global_blocker(self) -> None:
        """WS008 target: pre-claim external dirty is preserved as baseline metadata."""
        (self.root / "manual-note.txt").write_text("manual external change\n", encoding="utf-8")
        code, payload, stderr = self.run_json(
            [
                "continuation",
                "init",
                str(self.root),
                "--task-id",
                "WS908",
                "--title",
                "Dirty baseline test",
                "--objective",
                "Preserve non-overlapping external dirty state.",
                "--next-action",
                "Modify only task-owned paths.",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{payload}")
        self.assertEqual("initialized", payload["status"])
        self.assertEqual(["manual-note.txt"], payload["workspace"]["baseline_external_paths"])

    def test_ws008_unrelated_post_claim_dirty_does_not_create_false_parallel_block(self) -> None:
        """WS008 target: disjoint external dirty is observable but not a worktree-wide stop."""
        self.init_task("WS908")
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS908",
                "--runner-id",
                "ws008-test-owner",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        (self.root / "unrelated-user-note.txt").write_text("external\n", encoding="utf-8")
        code, doctor, stderr = self.run_json(
            ["continuation", "doctor", str(self.root), "--task-id", "WS908"]
        )
        self.assertEqual(0, code, f"{stderr}\n{doctor}")
        self.assertNotIn("worktree_dirty", doctor["blocked_reasons"])
        self.assertEqual(
            ["unrelated-user-note.txt"],
            doctor["workspace"]["unexpected_nonoverlap_paths"],
        )

    def test_ws008_stale_owner_reconcile_can_preserve_attributable_dirty_wip(self) -> None:
        """WS008 target: dirty orphan WIP is not rejected solely because Git is dirty."""
        init = self.init_task("WS908")
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS908",
                "--runner-id",
                "ws008-old-owner",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        code, intent, stderr = self.run_json(
            [
                "continuation",
                "workspace",
                "intent",
                str(self.root),
                "--task-id",
                "WS908",
                "--lease-id",
                str(claim["lease"]["lease_id"]),
                *self.owner_flags(claim),
                "--path",
                "runner-owned.txt",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{intent}")
        (self.root / "runner-owned.txt").write_text("recover me\n", encoding="utf-8")
        (self.root / "external-note.txt").write_text("preserve me\n", encoding="utf-8")

        state_dir = Path(str(init["state_dir"]))
        lease_path = state_dir / "lease.json"
        lease = json.loads(lease_path.read_text(encoding="utf-8"))
        lease["issued_at"] = continuation._iso(continuation._now() - timedelta(minutes=60))
        stale = continuation._now() - timedelta(minutes=31)
        lease["last_heartbeat_at"] = continuation._iso(stale)
        lease_path.write_text(json.dumps(lease, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        code, reconciled, stderr = self.run_json(
            [
                "continuation",
                "reconcile",
                str(self.root),
                "--task-id",
                "WS908",
                "--owner-ended",
                "--evidence-ref",
                "test:owner-ended",
                "--reason",
                "Old owner ended; dirty WIP is attributable to that round.",
                "--record",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{reconciled}")
        self.assertTrue(reconciled["eligible_for_recover"], reconciled)
        self.assertNotIn("worktree_dirty", reconciled["reasons"])
        self.assertEqual(["runner-owned.txt"], reconciled["observation"]["workspace_runner_owned_paths"])
        self.assertEqual(
            ["external-note.txt"],
            reconciled["observation"]["workspace_unexpected_nonoverlap_paths"],
        )

        code, recovered, stderr = self.run_json(
            [
                "continuation",
                "recover",
                str(self.root),
                "--task-id",
                "WS908",
                "--reconcile-id",
                str(reconciled["receipt"]["receipt_id"]),
                "--runner-id",
                "ws008-new-owner",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{recovered}")
        self.assertGreater(int(recovered["generation"]), int(claim["generation"]))
        self.assertEqual(["runner-owned.txt"], recovered["workspace"]["runner_owned_paths"])
        self.assertEqual(["runner-owned.txt"], recovered["workspace"]["write_intent_paths"])
        self.assertEqual(["external-note.txt"], recovered["workspace"]["unexpected_nonoverlap_paths"])
        self.assertTrue((self.root / "runner-owned.txt").exists())
        self.assertTrue((self.root / "external-note.txt").exists())

        code, stale_owner, _ = self.run_json(
            [
                "continuation",
                "heartbeat",
                str(self.root),
                "--task-id",
                "WS908",
                "--lease-id",
                str(claim["lease"]["lease_id"]),
                *self.owner_flags(claim),
            ]
        )
        self.assertEqual(3, code)
        self.assertEqual("owner_context_unavailable", stale_owner["error_code"])

        code, refreshed, stderr = self.run_json(
            [
                "continuation",
                "workspace",
                "refresh",
                str(self.root),
                "--task-id",
                "WS908",
                "--lease-id",
                str(recovered["lease"]["lease_id"]),
                *self.owner_flags(recovered),
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{refreshed}")
        self.assertEqual(["runner-owned.txt"], refreshed["workspace"]["runner_owned_paths"])
        self.assertEqual(["external-note.txt"], refreshed["workspace"]["unexpected_nonoverlap_paths"])

    def test_ws008_dirty_recovery_receipt_stales_when_workspace_digest_changes(self) -> None:
        init = self.init_task("WS908")
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS908",
                "--runner-id",
                "ws008-old-owner",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        code, _, stderr = self.run_json(
            [
                "continuation",
                "workspace",
                "intent",
                str(self.root),
                "--task-id",
                "WS908",
                "--lease-id",
                str(claim["lease"]["lease_id"]),
                *self.owner_flags(claim),
                "--path",
                "runner-owned.txt",
            ]
        )
        self.assertEqual(0, code, stderr)
        (self.root / "runner-owned.txt").write_text("version one\n", encoding="utf-8")

        state_dir = Path(str(init["state_dir"]))
        lease_path = state_dir / "lease.json"
        lease = json.loads(lease_path.read_text(encoding="utf-8"))
        lease["issued_at"] = continuation._iso(continuation._now() - timedelta(minutes=60))
        lease["last_heartbeat_at"] = continuation._iso(continuation._now() - timedelta(minutes=31))
        lease_path.write_text(json.dumps(lease, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        code, reconciled, stderr = self.run_json(
            [
                "continuation",
                "reconcile",
                str(self.root),
                "--task-id",
                "WS908",
                "--owner-ended",
                "--evidence-ref",
                "test:owner-ended",
                "--reason",
                "Old owner ended.",
                "--record",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{reconciled}")
        recorded_digest = reconciled["observation"]["workspace_manifest_digest"]

        (self.root / "runner-owned.txt").write_text("version two\n", encoding="utf-8")
        code, stale, _ = self.run_json(
            [
                "continuation",
                "recover",
                str(self.root),
                "--task-id",
                "WS908",
                "--reconcile-id",
                str(reconciled["receipt"]["receipt_id"]),
                "--runner-id",
                "ws008-new-owner",
            ]
        )
        self.assertEqual(3, code)
        self.assertEqual("reconciliation_stale", stale["error_code"], stale)
        self.assertNotEqual(recorded_digest, stale["details"]["current"]["workspace_manifest_digest"])

    def test_ws008_stale_threshold_is_independent_from_renew_interval(self) -> None:
        """WS008 target: liveness cadence is independently configured from lease renewal."""
        init = self.init_task("WS908")
        state_dir = Path(str(init["state_dir"]))
        code, configured, stderr = self.run_json(
            [
                "continuation",
                "configure",
                str(self.root),
                "--task-id",
                "WS908",
                "--lease-ttl-minutes",
                "180",
                "--renew-interval-minutes",
                "45",
                "--heartbeat-interval-minutes",
                "10",
                "--stale-after-minutes",
                "25",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{configured}")
        self.assertEqual("long-running", configured["control"]["timing_profile"])
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS908",
                "--runner-id",
                "ws008-long-run-owner",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        lease_path = state_dir / "lease.json"
        lease = json.loads(lease_path.read_text(encoding="utf-8"))
        lease["issued_at"] = continuation._iso(continuation._now() - timedelta(minutes=60))
        lease["last_heartbeat_at"] = continuation._iso(continuation._now() - timedelta(minutes=30))
        lease_path.write_text(json.dumps(lease, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        code, doctor, stderr = self.run_json(
            ["continuation", "doctor", str(self.root), "--task-id", "WS908"]
        )
        self.assertEqual(0, code, f"{stderr}\n{doctor}")
        self.assertEqual("stale", doctor["lease"]["liveness"])
        self.assertEqual(1500, doctor["lease"]["stale_after_seconds"])

    def test_ws008_long_running_round_survives_two_hour_simulated_heartbeat_renew_cycles(self) -> None:
        """WS008.5 failure injection: a 2h+ Gate remains one fenced generation."""
        init = self.init_task("WS918")
        state_dir = Path(str(init["state_dir"]))
        code, configured, stderr = self.run_json(
            [
                "continuation",
                "configure",
                str(self.root),
                "--task-id",
                "WS918",
                "--profile",
                "long-running",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{configured}")
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS918",
                "--runner-id",
                "ws008-two-hour-owner",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        lease_id = str(claim["lease"]["lease_id"])
        generation = int(claim["generation"])
        lease_path = state_dir / "lease.json"

        for elapsed_minutes in (55, 110, 125):
            with self.subTest(elapsed_minutes=elapsed_minutes):
                lease = json.loads(lease_path.read_text(encoding="utf-8"))
                now = continuation._now()
                lease["issued_at"] = continuation._iso(now - timedelta(minutes=elapsed_minutes))
                lease["last_heartbeat_at"] = continuation._iso(now - timedelta(minutes=9))
                lease["last_renew_at"] = continuation._iso(now - timedelta(minutes=44))
                lease["expires_at"] = continuation._iso(now + timedelta(minutes=136))
                continuation._write_json(lease_path, lease)
                expires_before_heartbeat = lease["expires_at"]

                code, heartbeat, stderr = self.run_json(
                    [
                        "continuation",
                        "heartbeat",
                        str(self.root),
                        "--task-id",
                        "WS918",
                        "--lease-id",
                        lease_id,
                        *self.owner_flags(claim),
                    ]
                )
                self.assertEqual(0, code, f"{stderr}\n{heartbeat}")
                after_heartbeat = json.loads(lease_path.read_text(encoding="utf-8"))
                self.assertEqual(expires_before_heartbeat, after_heartbeat["expires_at"])

                code, renewed, stderr = self.run_json(
                    [
                        "continuation",
                        "renew",
                        str(self.root),
                        "--task-id",
                        "WS918",
                        "--lease-id",
                        lease_id,
                        *self.owner_flags(claim),
                    ]
                )
                self.assertEqual(0, code, f"{stderr}\n{renewed}")
                self.assertEqual("renewed", renewed["status"])
                persisted = json.loads(lease_path.read_text(encoding="utf-8"))
                self.assertEqual(generation, int(persisted["generation"]))
                self.assertGreater(
                    continuation._parse_iso(str(persisted["expires_at"]), field="expires_at"),
                    continuation._now() + timedelta(minutes=170),
                )

        code, doctor, stderr = self.run_json(
            ["continuation", "doctor", str(self.root), "--task-id", "WS918"]
        )
        self.assertEqual(0, code, f"{stderr}\n{doctor}")
        self.assertEqual("fresh", doctor["lease"]["liveness"])
        self.assertEqual(generation, int(doctor["lease"]["lease"]["generation"]))
        self.assertFalse(doctor["can_claim"])
        self.assertEqual("running", doctor["state"]["status"])

    def test_ws008_long_running_profile_configures_existing_task_and_generated_prompt(self) -> None:
        init = self.init_task("WS908")
        state_dir = Path(str(init["state_dir"]))
        state_before = json.loads((state_dir / "state.json").read_text(encoding="utf-8"))

        code, configured, stderr = self.run_json(
            [
                "continuation",
                "configure",
                str(self.root),
                "--task-id",
                "WS908",
                "--profile",
                "long-running",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{configured}")
        self.assertEqual(
            {
                "work_selection_mode": "mission_wide",
                "timing_profile": "long-running",
                "interval_minutes": 60,
                "lease_ttl_minutes": 180,
                "renew_interval_minutes": 45,
                "heartbeat_interval_minutes": 10,
                "stale_after_minutes": 25,
            },
            configured["control"],
        )
        state_after = json.loads((state_dir / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(state_before, state_after)

        code, doctor, stderr = self.run_json(
            ["continuation", "doctor", str(self.root), "--task-id", "WS908"]
        )
        self.assertEqual(0, code, f"{stderr}\n{doctor}")
        self.assertEqual("long-running", doctor["control"]["timing_profile"])
        self.assertEqual(10, doctor["control"]["heartbeat_interval_minutes"])
        self.assertEqual(25, doctor["control"]["stale_after_minutes"])

        code, prompt, stderr = self.run_json(
            ["continuation", "prompt", str(self.root), "--task-id", "WS908"]
        )
        self.assertEqual(0, code, f"{stderr}\n{prompt}")
        prompt_text = str(prompt["prompt"])
        self.assertIn("profile=long-running", prompt_text)
        self.assertIn("heartbeat=10m", prompt_text)
        self.assertIn("stale=25m", prompt_text)
        self.assertIn("renew=45m", prompt_text)
        self.assertIn("scheduler wake only resumes one continuous task", prompt_text)
        self.assertIn("not a work round, reporting interval, quota, or expected stopping point", prompt_text)
        self.assertIn("These numbers are not execution-duration targets or stop signals", prompt_text)

    def test_ws008_configure_refuses_active_owner(self) -> None:
        self.init_task("WS908")
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS908",
                "--runner-id",
                "ws008-owner",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        code, configured, _ = self.run_json(
            [
                "continuation",
                "configure",
                str(self.root),
                "--task-id",
                "WS908",
                "--profile",
                "long-running",
            ]
        )
        self.assertEqual(3, code)
        self.assertEqual("continuation_busy", configured["error_code"])

    def test_ws008_write_intent_rejects_protected_external_dirty_overlap(self) -> None:
        (self.root / "manual-note.txt").write_text("manual external change\n", encoding="utf-8")
        self.init_task("WS908")
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS908",
                "--runner-id",
                "ws008-owner",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        code, intent, _ = self.run_json(
            [
                "continuation",
                "workspace",
                "intent",
                str(self.root),
                "--task-id",
                "WS908",
                "--lease-id",
                str(claim["lease"]["lease_id"]),
                *self.owner_flags(claim),
                "--path",
                "manual-note.txt",
            ]
        )
        self.assertEqual(2, code)
        self.assertEqual("workspace_intent_conflict", intent["error_code"])

    def test_ws008_release_preserves_unrelated_external_dirty_without_reconciling(self) -> None:
        self.init_task("WS908")
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS908",
                "--runner-id",
                "ws008-owner",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        (self.root / "external-note.txt").write_text("manual\n", encoding="utf-8")
        code, release, stderr = self.run_json(
            [
                "continuation",
                "release",
                str(self.root),
                "--task-id",
                "WS908",
                "--lease-id",
                str(claim["lease"]["lease_id"]),
                *self.owner_flags(claim),
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{release}")
        self.assertEqual("released", release["status"])
        self.assertEqual("ready", release["state"]["status"])
        self.assertEqual(["external-note.txt"], release["workspace"]["baseline_external_paths"])
        self.assertEqual([], release["workspace"]["unexpected_nonoverlap_paths"])
        self.assertTrue((self.root / "external-note.txt").exists())

    def test_ws008_preexisting_external_dirty_may_change_without_false_conflict(self) -> None:
        (self.root / "manual-note.txt").write_text("manual v1\n", encoding="utf-8")
        self.init_task("WS908")
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS908",
                "--runner-id",
                "ws008-owner",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        (self.root / "manual-note.txt").write_text("manual v2\n", encoding="utf-8")
        code, doctor, stderr = self.run_json(
            ["continuation", "doctor", str(self.root), "--task-id", "WS908"]
        )
        self.assertEqual(0, code, f"{stderr}\n{doctor}")
        self.assertNotIn("workspace_conflict", doctor["blocked_reasons"])
        self.assertNotIn("worktree_dirty", doctor["blocked_reasons"])
        self.assertEqual(["manual-note.txt"], doctor["workspace"]["baseline_external_paths"])

    def test_ws008_preexisting_external_dirty_drops_from_baseline_when_path_becomes_clean(self) -> None:
        (self.root / "manual-note.txt").write_text("manual\n", encoding="utf-8")
        self.init_task("WS908")
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS908",
                "--runner-id",
                "ws008-owner",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        (self.root / "manual-note.txt").unlink()
        code, refreshed, stderr = self.run_json(
            [
                "continuation",
                "workspace",
                "refresh",
                str(self.root),
                "--task-id",
                "WS908",
                "--lease-id",
                str(claim["lease"]["lease_id"]),
                *self.owner_flags(claim),
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{refreshed}")
        self.assertEqual([], refreshed["workspace"]["baseline_external_paths"])
        self.assertEqual([], refreshed["workspace"]["task_owned_paths"])
        self.assertEqual([], refreshed["workspace"]["unexpected_nonoverlap_paths"])

    def test_ws008_workspace_intent_scope_filter_is_path_specific(self) -> None:
        manifest = continuation_workspace.new_manifest(
            task_id="WS908",
            snapshot={"head": "a" * 40, "entries": []},
            now=continuation._iso(),
        )
        manifest = continuation_workspace.add_intents(
            manifest,
            task_id="WS908",
            paths=["src/allowed.py"],
            allowed_scopes=["src/**"],
            candidate_paths={"src/allowed.py": ["src/allowed.py"]},
            snapshot={"head": "a" * 40, "entries": []},
            now=continuation._iso(),
        )
        self.assertEqual(["src/allowed.py"], manifest["write_intents"])
        with self.assertRaises(continuation_workspace.ContinuationWorkspaceError) as raised:
            continuation_workspace.add_intents(
                manifest,
                task_id="WS908",
                paths=["docs/outside.md"],
                allowed_scopes=["src/**"],
                candidate_paths={"docs/outside.md": ["docs/outside.md"]},
                snapshot={"head": "a" * 40, "entries": []},
                now=continuation._iso(),
            )
        self.assertEqual("workspace_intent_out_of_scope", raised.exception.code)

    def test_ws009_reviewed_unexpected_writer_output_can_be_reclassified_task_owned(self) -> None:
        manifest = continuation_workspace.new_manifest(
            task_id="WS908",
            snapshot={"head": "a" * 40, "entries": []},
            now=continuation._iso(),
        )
        manifest = continuation_workspace.begin_generation(
            manifest,
            task_id="WS908",
            generation=1,
            snapshot={"head": "a" * 40, "entries": []},
            now=continuation._iso(),
        )
        writer_entry = {
            "schema_version": continuation_workspace.ENTRY_SCHEMA,
            "path": "release-metadata.txt",
            "status": " M",
            "digest": "b" * 64,
        }
        manifest = continuation_workspace.classify(
            manifest,
            task_id="WS908",
            snapshot={"head": "a" * 40, "entries": [writer_entry]},
            now=continuation._iso(),
        )
        self.assertEqual(
            ["release-metadata.txt"],
            continuation_workspace.summary(manifest, task_id="WS908")["unexpected_nonoverlap_paths"],
        )

        reclassified, review = continuation_workspace.reclassify_unexpected(
            manifest,
            task_id="WS908",
            snapshot={"head": "a" * 40, "entries": [writer_entry]},
            task_owned_paths=["release-metadata.txt"],
            baseline_external_paths=[],
            allowed_scopes=["release-metadata.txt"],
            candidate_paths={"release-metadata.txt": ["release-metadata.txt"]},
            evidence_refs=["effect:release-job:terminal"],
            reason="Reviewed output from the terminal durable release writer.",
            now=continuation._iso(),
        )
        summary = continuation_workspace.summary(reclassified, task_id="WS908")
        self.assertEqual(["release-metadata.txt"], summary["task_owned_paths"])
        self.assertEqual(["release-metadata.txt"], summary["write_intent_paths"])
        self.assertEqual([], summary["unexpected_nonoverlap_paths"])
        self.assertEqual("task_owned", review["entries"][0]["classification"])
        self.assertEqual(["effect:release-job:terminal"], review["evidence_refs"])

        externalized, external_review = continuation_workspace.reclassify_unexpected(
            manifest,
            task_id="WS908",
            snapshot={"head": "a" * 40, "entries": [writer_entry]},
            task_owned_paths=[],
            baseline_external_paths=["release-metadata.txt"],
            allowed_scopes=[],
            candidate_paths={},
            evidence_refs=["review:confirmed-external"],
            reason="Reviewed writer output belongs outside this task.",
            now=continuation._iso(),
        )
        external_summary = continuation_workspace.summary(externalized, task_id="WS908")
        self.assertEqual(["release-metadata.txt"], external_summary["baseline_external_paths"])
        self.assertEqual([], external_summary["task_owned_paths"])
        self.assertEqual([], external_summary["write_intent_paths"])
        self.assertEqual("baseline_external", external_review["entries"][0]["classification"])

        with self.assertRaises(continuation_workspace.ContinuationWorkspaceError) as raised:
            continuation_workspace.reclassify_unexpected(
                manifest,
                task_id="WS908",
                snapshot={"head": "a" * 40, "entries": [writer_entry]},
                task_owned_paths=["release-metadata.txt"],
                baseline_external_paths=[],
                allowed_scopes=["src/**"],
                candidate_paths={"release-metadata.txt": ["release-metadata.txt"]},
                evidence_refs=["effect:release-job:terminal"],
                reason="Reviewed output outside the allowed scope.",
                now=continuation._iso(),
            )
        self.assertEqual("workspace_reclassification_out_of_scope", raised.exception.code)

    def test_ws009_reviewed_baseline_external_recovery_wip_can_be_reclassified_task_owned(self) -> None:
        recovery_entry = {
            "schema_version": continuation_workspace.ENTRY_SCHEMA,
            "path": "release-metadata.txt",
            "status": " M",
            "digest": "c" * 64,
        }
        manifest = continuation_workspace.new_manifest(
            task_id="WS908",
            snapshot={"head": "a" * 40, "entries": [recovery_entry]},
            now=continuation._iso(),
        )
        manifest = continuation_workspace.begin_generation(
            manifest,
            task_id="WS908",
            generation=1,
            snapshot={"head": "a" * 40, "entries": [recovery_entry]},
            now=continuation._iso(),
        )
        self.assertEqual(
            ["release-metadata.txt"],
            continuation_workspace.summary(manifest, task_id="WS908")["baseline_external_paths"],
        )

        reclassified, review = continuation_workspace.reclassify_unexpected(
            manifest,
            task_id="WS908",
            snapshot={"head": "a" * 40, "entries": [recovery_entry]},
            task_owned_paths=["release-metadata.txt"],
            baseline_external_paths=[],
            allowed_scopes=["release-metadata.txt"],
            candidate_paths={"release-metadata.txt": ["release-metadata.txt"]},
            evidence_refs=["plan:durable-recovery-wip"],
            reason="Durable authority proves this pre-init dirty path is surviving task WIP.",
            now=continuation._iso(),
        )
        summary = continuation_workspace.summary(reclassified, task_id="WS908")
        self.assertEqual([], summary["baseline_external_paths"])
        self.assertEqual(["release-metadata.txt"], summary["task_owned_paths"])
        self.assertEqual(["release-metadata.txt"], summary["write_intent_paths"])
        self.assertEqual("task_owned", review["entries"][0]["classification"])
        self.assertEqual(["plan:durable-recovery-wip"], review["evidence_refs"])

    def test_ws009_cli_reclassifies_preinit_baseline_external_recovery_wip(self) -> None:
        output = self.root / "release-metadata.txt"
        output.write_text("surviving recovery wip\n", encoding="utf-8")
        self.init_task("WS908")
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS908",
                "--runner-id",
                "state-loss-recovery-owner",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        code, doctor, stderr = self.run_json(
            ["continuation", "doctor", str(self.root), "--task-id", "WS908"]
        )
        self.assertEqual(0, code, f"{stderr}\n{doctor}")
        self.assertEqual(
            ["release-metadata.txt"],
            doctor["workspace"]["baseline_external_paths"],
        )

        code, reclassified, stderr = self.run_json(
            [
                "continuation",
                "workspace",
                "reclassify",
                str(self.root),
                "--task-id",
                "WS908",
                "--lease-id",
                str(claim["lease"]["lease_id"]),
                *self.owner_flags(claim),
                "--task-owned",
                "release-metadata.txt",
                "--evidence-ref",
                "plan:durable-recovery-wip",
                "--reason",
                "Durable authority proves this pre-init dirty path is surviving task WIP.",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{reclassified}")
        self.assertEqual([], reclassified["workspace"]["baseline_external_paths"])
        self.assertEqual(
            ["release-metadata.txt"],
            reclassified["workspace"]["task_owned_paths"],
        )
        self.assertEqual(
            ["release-metadata.txt"],
            reclassified["workspace"]["write_intent_paths"],
        )

    def test_ws009_fenced_owner_reclassifies_reviewed_unexpected_writer_output(self) -> None:
        self.init_task("WS908")
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS908",
                "--runner-id",
                "writer-recovery-owner",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        output = self.root / "release-metadata.txt"
        output.write_text("generated v1\n", encoding="utf-8")

        code, doctor, stderr = self.run_json(
            ["continuation", "doctor", str(self.root), "--task-id", "WS908"]
        )
        self.assertEqual(0, code, f"{stderr}\n{doctor}")
        self.assertEqual(
            ["release-metadata.txt"],
            doctor["workspace"]["unexpected_nonoverlap_paths"],
        )
        code, blocked, _ = self.run_json(
            [
                "continuation",
                "workspace",
                "intent",
                str(self.root),
                "--task-id",
                "WS908",
                "--lease-id",
                str(claim["lease"]["lease_id"]),
                *self.owner_flags(claim),
                "--path",
                "release-metadata.txt",
            ]
        )
        self.assertEqual(2, code)
        self.assertEqual("workspace_intent_conflict", blocked["error_code"])

        code, reclassified, stderr = self.run_json(
            [
                "continuation",
                "workspace",
                "reclassify",
                str(self.root),
                "--task-id",
                "WS908",
                "--lease-id",
                str(claim["lease"]["lease_id"]),
                *self.owner_flags(claim),
                "--task-owned",
                "release-metadata.txt",
                "--evidence-ref",
                "effect:release-job:terminal",
                "--reason",
                "Reviewed output from the terminal durable release writer.",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{reclassified}")
        self.assertEqual("workspace_reclassified", reclassified["status"])
        self.assertEqual(
            ["release-metadata.txt"],
            reclassified["workspace"]["task_owned_paths"],
        )
        self.assertEqual(
            ["release-metadata.txt"],
            reclassified["workspace"]["write_intent_paths"],
        )
        self.assertEqual([], reclassified["workspace"]["unexpected_nonoverlap_paths"])
        self.assertEqual(
            ["effect:release-job:terminal"],
            reclassified["review"]["evidence_refs"],
        )

        output.write_text("generated v2\n", encoding="utf-8")
        code, refreshed, stderr = self.run_json(
            [
                "continuation",
                "workspace",
                "refresh",
                str(self.root),
                "--task-id",
                "WS908",
                "--lease-id",
                str(claim["lease"]["lease_id"]),
                *self.owner_flags(claim),
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{refreshed}")
        self.assertEqual(["release-metadata.txt"], refreshed["workspace"]["task_owned_paths"])
        self.assertEqual([], refreshed["workspace"]["conflicts"])

    def test_archived_bound_workstream_keeps_exact_lifecycle_recovery_scopes(self) -> None:
        context_root = self.root / "docs" / "ai"
        (context_root / "active").mkdir(parents=True)
        (context_root / "rules").mkdir(parents=True)
        (context_root / "archive" / "workstreams").mkdir(parents=True)
        (context_root / "AGENTS.md").write_text("# test\n", encoding="utf-8")
        (context_root / "active" / "Context.md").write_text("# test\n", encoding="utf-8")
        (context_root / "rules" / "Always_Active.md").write_text("# test\n", encoding="utf-8")
        (context_root / "active" / "Workstreams.md").write_text(
            render_workstream_index(), encoding="utf-8"
        )
        (context_root / "archive" / "workstreams" / "WS908.md").write_text(
            """---
id: WS908
type: Task
status: Done
attention: Now
owner: ChatGPT
title: Archived recovery test
depends_on: []
read_scope:
  - AGENTS.md
write_scope:
  - assigned: src/**
merge_targets:
  - main
coordination: serial
merge_resolution: merged
---
# WS908
""",
            encoding="utf-8",
        )

        scopes, discovered_context = continuation_workspace_command.workstream_direct_write_scopes(
            self.root, "WS908"
        )

        self.assertEqual(context_root.resolve(), discovered_context)
        self.assertIn("src/**", scopes)
        self.assertIn("active/Workstreams.md", scopes)
        self.assertIn("active/workstreams/WS908.md", scopes)
        self.assertIn("archive/Archive_Index.md", scopes)
        self.assertIn("archive/workstreams/WS908.md", scopes)

    def test_ws008_coordination_attempt_without_owner_is_only_claim_candidate(self) -> None:
        init = self.init_task("WS908")
        state_dir = Path(str(init["state_dir"]))
        code, before, stderr = self.run_json(
            ["continuation", "coordination", "status", str(self.root), "--task-id", "WS908"]
        )
        self.assertEqual(0, code, f"{stderr}\n{before}")
        self.assertEqual("absent", before["state"])

        code, attempt, stderr = self.run_json(
            [
                "continuation",
                "coordination",
                "attempt",
                str(self.root),
                "--task-id",
                "WS908",
                "--runner-id",
                "contender-a",
                "--objective-summary",
                "Continue the next bounded gate.",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{attempt}")
        self.assertEqual("claim_candidate_registered", attempt["status"])
        self.assertEqual("claim_candidate", attempt["attempt"]["status"])
        self.assertIsNone(attempt["attempt"]["observed_owner_generation"])
        self.assertTrue((state_dir / "coordination.json").is_file())
        self.assertEqual("", self._git("status", "--porcelain").stdout)

    def test_ws008_coordination_contenders_join_one_challenge_per_owner_generation(self) -> None:
        self.init_task("WS908")
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS908",
                "--runner-id",
                "owner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        generation = int(claim["generation"])

        attempt_ids: list[str] = []
        challenge_ids: list[str] = []
        for runner_id in ("contender-a", "contender-b"):
            code, attempt, stderr = self.run_json(
                [
                    "continuation",
                    "coordination",
                    "attempt",
                    str(self.root),
                    "--task-id",
                    "WS908",
                    "--runner-id",
                    runner_id,
                    "--objective-summary",
                    "Continue the same WS008 gate.",
                ]
            )
            self.assertEqual(0, code, f"{stderr}\n{attempt}")
            self.assertEqual("live_owner_observed", attempt["status"])
            self.assertFalse(attempt["challenge_created"])
            self.assertFalse(attempt["challenge_required"])
            self.assertTrue(attempt["duplicate_wake_safe_to_yield"])
            self.assertEqual(generation, attempt["attempt"]["observed_owner_generation"])
            attempt_id = str(attempt["attempt"]["attempt_id"])
            attempt_ids.append(attempt_id)

            code, challenge, stderr = self.run_json(
                [
                    "continuation",
                    "coordination",
                    "challenge",
                    str(self.root),
                    "--task-id",
                    "WS908",
                    "--attempt-id",
                    attempt_id,
                ]
            )
            self.assertEqual(0, code, f"{stderr}\n{challenge}")
            challenge_ids.append(str(challenge["challenge"]["challenge_id"]))

        self.assertEqual(challenge_ids[0], challenge_ids[1])
        code, status, stderr = self.run_json(
            ["continuation", "coordination", "status", str(self.root), "--task-id", "WS908"]
        )
        self.assertEqual(0, code, f"{stderr}\n{status}")
        self.assertEqual(2, status["coordination"]["contender_count"])
        self.assertEqual(1, status["coordination"]["challenge_count"])
        active = status["coordination"]["nonterminal_challenges"]
        self.assertEqual(1, len(active))
        self.assertEqual(generation, active[0]["owner_generation"])
        self.assertEqual(attempt_ids, active[0]["contender_attempt_ids"])
        self.assertFalse(active[0]["deadline_passed"])

    def test_ws008_coordination_old_attempt_cannot_challenge_new_owner_generation(self) -> None:
        self.init_task("WS908")
        code, first_claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS908",
                "--runner-id",
                "owner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{first_claim}")
        code, attempt, stderr = self.run_json(
            [
                "continuation",
                "coordination",
                "attempt",
                str(self.root),
                "--task-id",
                "WS908",
                "--runner-id",
                "contender-a",
                "--objective-summary",
                "Continue after the current owner.",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{attempt}")
        attempt_id = str(attempt["attempt"]["attempt_id"])

        code, released, stderr = self.run_json(
            [
                "continuation",
                "release",
                str(self.root),
                "--task-id",
                "WS908",
                "--lease-id",
                str(first_claim["lease"]["lease_id"]),
                *self.owner_flags(first_claim),
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{released}")
        code, second_claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS908",
                "--runner-id",
                "owner-b",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{second_claim}")
        self.assertGreater(int(second_claim["generation"]), int(first_claim["generation"]))

        code, challenged, _ = self.run_json(
            [
                "continuation",
                "coordination",
                "challenge",
                str(self.root),
                "--task-id",
                "WS908",
                "--attempt-id",
                attempt_id,
            ]
        )
        self.assertEqual(3, code)
        self.assertEqual("coordination_owner_changed", challenged["error_code"])

    def test_ws008_coordination_rejects_oversized_objective_summary(self) -> None:
        self.init_task("WS908")
        code, attempt, _ = self.run_json(
            [
                "continuation",
                "coordination",
                "attempt",
                str(self.root),
                "--task-id",
                "WS908",
                "--runner-id",
                "contender-a",
                "--objective-summary",
                "x" * 1025,
            ]
        )
        self.assertEqual(3, code)
        self.assertEqual("coordination_text_too_large", attempt["error_code"])

    def test_ws008_coordination_attempt_keeps_fresh_owner_uncontested(self) -> None:
        self.init_task("WS908")
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS908",
                "--runner-id",
                "owner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")

        code, attempt, stderr = self.run_json(
            [
                "continuation",
                "coordination",
                "attempt",
                str(self.root),
                "--task-id",
                "WS908",
                "--runner-id",
                "contender-a",
                "--objective-summary",
                "Continue the current project goal.",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{attempt}")
        self.assertEqual("live_owner_observed", attempt["status"])
        self.assertEqual("verified_live", attempt["owner_disposition"])
        self.assertFalse(attempt["challenge_created"])
        self.assertFalse(attempt["challenge_required"])
        self.assertIsNone(attempt["challenge"])
        self.assertTrue(attempt["duplicate_wake_safe_to_yield"])
        self.assertEqual([], attempt["coordination"]["nonterminal_challenges"])
        self.assertEqual(int(claim["generation"]), attempt["attempt"]["observed_owner_generation"])

    def test_ws008_coordination_attempt_auto_challenges_stale_owner(self) -> None:
        init = self.init_task("WS908")
        state_dir = Path(str(init["state_dir"]))
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS908",
                "--runner-id",
                "owner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        lease_path = state_dir / "lease.json"
        lease = continuation._read_json(lease_path, label="lease")
        now = continuation._now()
        lease["issued_at"] = continuation._iso(now - timedelta(minutes=60))
        lease["last_renew_at"] = continuation._iso(now - timedelta(minutes=30))
        lease["last_heartbeat_at"] = continuation._iso(now - timedelta(minutes=31))
        lease["expires_at"] = continuation._iso(now + timedelta(minutes=90))
        continuation._write_json(lease_path, lease)

        code, attempt, stderr = self.run_json(
            [
                "continuation",
                "coordination",
                "attempt",
                str(self.root),
                "--task-id",
                "WS908",
                "--runner-id",
                "contender-a",
                "--objective-summary",
                "Recover the current project goal only if the old owner is no longer live.",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{attempt}")
        self.assertEqual("contender_registered", attempt["status"])
        self.assertEqual("stale_or_unverified", attempt["owner_disposition"])
        self.assertTrue(attempt["challenge_created"])
        self.assertTrue(attempt["challenge_required"])
        self.assertFalse(attempt["duplicate_wake_safe_to_yield"])
        self.assertEqual("open", attempt["challenge"]["status"])
        self.assertEqual(int(claim["generation"]), attempt["challenge"]["owner_generation"])
        self.assertEqual(1, len(attempt["coordination"]["nonterminal_challenges"]))

    def test_reconcile_invalid_public_inputs_do_not_refresh_expired_challenge_before_failure(self) -> None:
        init = self.init_task("WS928")
        state_dir = Path(str(init["state_dir"]))
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS928",
                "--runner-id",
                "owner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")

        lease_path = state_dir / "lease.json"
        lease = continuation._read_json(lease_path, label="lease")
        now = continuation._now()
        lease["issued_at"] = continuation._iso(now - timedelta(minutes=60))
        lease["last_renew_at"] = continuation._iso(now - timedelta(minutes=30))
        lease["last_heartbeat_at"] = continuation._iso(now - timedelta(minutes=31))
        lease["expires_at"] = continuation._iso(now + timedelta(minutes=90))
        continuation._write_json(lease_path, lease)

        code, attempt, stderr = self.run_json(
            [
                "continuation",
                "coordination",
                "attempt",
                str(self.root),
                "--task-id",
                "WS928",
                "--runner-id",
                "contender-a",
                "--objective-summary",
                "Recover only after formal reconciliation proves safety.",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{attempt}")
        self.assertTrue(attempt["challenge_created"])
        coordination_path = state_dir / "coordination.json"
        coordination = continuation._read_json(coordination_path, label="coordination")
        challenge = coordination["challenges"][0]
        challenge["opened_at"] = continuation._iso(now - timedelta(minutes=2))
        challenge["deadline_at"] = continuation._iso(now - timedelta(minutes=1))
        self.assertEqual("open", challenge["status"])
        continuation._write_json(coordination_path, coordination)

        paths = continuation._paths(self.root, "WS928")
        observed_paths = [
            paths[name]
            for name in (
                "control",
                "lease",
                "rounds",
                "workspace",
                "effects",
                "coordination",
                "recovery",
                "reconcile",
                "state",
                "lock",
            )
        ]
        before = self._file_snapshot(observed_paths)

        code, invalid_head, _ = self.run_json(
            [
                "continuation",
                "reconcile",
                str(self.root),
                "--task-id",
                "WS928",
                "--accept-head",
                "not-a-full-git-object-id",
            ]
        )
        self.assertEqual(3, code)
        self.assertEqual("reconcile_accepted_head_invalid", invalid_head["error_code"])
        self._assert_file_snapshot(before)

        code, invalid_reason, _ = self.run_json(
            [
                "continuation",
                "reconcile",
                str(self.root),
                "--task-id",
                "WS928",
                "--owner-ended",
                "--evidence-ref",
                "scheduler:owner-ended",
                "--record",
                "--reason",
                "client_secret=reason-secret-sentinel",
            ]
        )
        self.assertEqual(3, code)
        self.assertEqual("sensitive_value_refused", invalid_reason["error_code"])
        self._assert_file_snapshot(before)

        code, reconciled, stderr = self.run_json(
            [
                "continuation",
                "reconcile",
                str(self.root),
                "--task-id",
                "WS928",
                "--owner-ended",
                "--evidence-ref",
                "scheduler:owner-ended",
                "--record",
                "--reason",
                "Scheduler confirmed the stale owner ended after the challenge deadline.",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{reconciled}")
        self.assertTrue(reconciled["recorded"])
        self.assertTrue(reconciled["eligible_for_recover"], reconciled)
        refreshed = continuation._read_json(coordination_path, label="coordination")
        refreshed_challenge = refreshed["challenges"][0]
        self.assertEqual("timed_out", refreshed_challenge["status"])
        self.assertTrue(paths["reconcile"].is_file())

    def test_ws008_generic_project_command_probes_pending_challenge_without_ack(self) -> None:
        code, initialized, stderr = self.run_json(["init", str(self.root / "docs" / "ai")])
        self.assertEqual(0, code, f"{stderr}\n{initialized}")
        self.init_task("WS908")
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS908",
                "--runner-id",
                "owner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        code, attempt, stderr = self.run_json(
            [
                "continuation",
                "coordination",
                "attempt",
                str(self.root),
                "--task-id",
                "WS908",
                "--runner-id",
                "contender-a",
                "--objective-summary",
                "Surface the challenge through ordinary project commands.",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{attempt}")
        challenge = self.open_challenge(attempt)
        challenge_id = str(challenge["challenge"]["challenge_id"])

        code, project_status, stderr = self.run_json(["status", str(self.root)])
        self.assertEqual(0, code, f"{stderr}\n{project_status}")
        self.assertIn("ACF continuation challenge pending", stderr)
        self.assertIn("task=WS908", stderr)
        self.assertIn("does not ACK the challenge or grant ownership", stderr)

        code, coordination_status, stderr = self.run_json(
            ["continuation", "coordination", "status", str(self.root), "--task-id", "WS908"]
        )
        self.assertEqual(0, code, f"{stderr}\n{coordination_status}")
        current = next(
            item
            for item in coordination_status["coordination"]["challenges"]
            if item["challenge_id"] == challenge_id
        )
        self.assertEqual("open", current["status"])
        self.assertIsNone(current["acknowledged_at"])

    def test_ws008_generic_probe_ignores_challenge_for_noncurrent_generation(self) -> None:
        code, initialized, stderr = self.run_json(["init", str(self.root / "docs" / "ai")])
        self.assertEqual(0, code, f"{stderr}\n{initialized}")
        init = self.init_task("WS908")
        state_dir = Path(str(init["state_dir"]))
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS908",
                "--runner-id",
                "owner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        code, attempt, stderr = self.run_json(
            [
                "continuation",
                "coordination",
                "attempt",
                str(self.root),
                "--task-id",
                "WS908",
                "--runner-id",
                "contender-a",
                "--objective-summary",
                "Create a challenge that will be made historically stale.",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{attempt}")
        self.open_challenge(attempt)
        coordination_path = state_dir / "coordination.json"
        coordination = continuation._read_json(coordination_path, label="coordination")
        coordination["challenges"][0]["owner_generation"] = int(claim["generation"]) + 100
        continuation._write_json(coordination_path, coordination)

        code, project_status, stderr = self.run_json(["status", str(self.root)])
        self.assertEqual(0, code, f"{stderr}\n{project_status}")
        self.assertNotIn("ACF continuation challenge pending", stderr)

    def test_ws008_owner_authenticated_activity_acknowledges_pending_challenge(self) -> None:
        self.init_task("WS908")
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS908",
                "--runner-id",
                "owner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        code, attempt, stderr = self.run_json(
            [
                "continuation",
                "coordination",
                "attempt",
                str(self.root),
                "--task-id",
                "WS908",
                "--runner-id",
                "contender-a",
                "--objective-summary",
                "Continue after the current owner.",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{attempt}")
        challenge = self.open_challenge(attempt)
        challenge_id = str(challenge["challenge"]["challenge_id"])

        claim_owner = claim["owner_context"]
        self.assertIsInstance(claim_owner, dict)
        claim_owner_file = Path(str(claim_owner["handle"]))
        claim_capability = json.loads(claim_owner_file.read_text(encoding="utf-8"))
        original_credential = claim_capability["credential"]
        claim_capability["credential"] = (
            "0" * 64 if original_credential != "0" * 64 else "1" * 64
        )
        self._rewrite_owner_context(claim_owner_file, claim_capability)
        code, denied, _ = self.run_json(
            [
                "continuation",
                "assert-owner",
                str(self.root),
                "--task-id",
                "WS908",
                "--lease-id",
                str(claim["lease"]["lease_id"]),
                "--owner-file",
                str(claim_owner_file),
            ]
        )
        self.assertEqual(3, code)
        self.assertEqual("owner_context_binding_mismatch", denied["error_code"])
        claim_capability["credential"] = original_credential
        self._rewrite_owner_context(claim_owner_file, claim_capability)
        code, before, stderr = self.run_json(
            ["continuation", "coordination", "status", str(self.root), "--task-id", "WS908"]
        )
        self.assertEqual(0, code, f"{stderr}\n{before}")
        current = next(item for item in before["coordination"]["challenges"] if item["challenge_id"] == challenge_id)
        self.assertEqual("open", current["status"])

        code, confirmed, stderr = self.run_json(
            [
                "continuation",
                "assert-owner",
                str(self.root),
                "--task-id",
                "WS908",
                "--lease-id",
                str(claim["lease"]["lease_id"]),
                *self.owner_flags(claim),
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{confirmed}")
        code, after, stderr = self.run_json(
            ["continuation", "coordination", "status", str(self.root), "--task-id", "WS908"]
        )
        self.assertEqual(0, code, f"{stderr}\n{after}")
        current = next(item for item in after["coordination"]["challenges"] if item["challenge_id"] == challenge_id)
        self.assertEqual("acknowledged", current["status"])
        self.assertEqual("owner_active", current["resolution"])
        self.assertEqual(str(claim["lease"]["lease_id"]), current["acknowledged_lease_id"])
        self.assertEqual("owner-a", current["acknowledged_runner_id"])
        self.assertEqual([], after["coordination"]["nonterminal_challenges"])

    def test_ws008_coordination_timeout_is_only_ownership_forfeiture_candidate(self) -> None:
        init = self.init_task("WS908")
        state_dir = Path(str(init["state_dir"]))
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS908",
                "--runner-id",
                "owner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        code, attempt, stderr = self.run_json(
            [
                "continuation",
                "coordination",
                "attempt",
                str(self.root),
                "--task-id",
                "WS908",
                "--runner-id",
                "contender-a",
                "--objective-summary",
                "Continue after timeout if formal recovery proves safety.",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{attempt}")
        challenge_payload = self.open_challenge(attempt)
        challenge_id = str(challenge_payload["challenge"]["challenge_id"])
        coordination_path = state_dir / "coordination.json"
        coordination = continuation._read_json(coordination_path, label="coordination")
        challenge = coordination["challenges"][0]
        challenge["opened_at"] = continuation._iso(continuation._now() - timedelta(minutes=2))
        challenge["deadline_at"] = continuation._iso(continuation._now() - timedelta(minutes=1))
        continuation._write_json(coordination_path, coordination)

        code, status, stderr = self.run_json(
            ["continuation", "coordination", "status", str(self.root), "--task-id", "WS908"]
        )
        self.assertEqual(0, code, f"{stderr}\n{status}")
        self.assertEqual([challenge_id], status["timed_out_challenge_ids"])
        current = next(item for item in status["coordination"]["challenges"] if item["challenge_id"] == challenge_id)
        self.assertEqual("timed_out", current["status"])
        self.assertTrue(current["ownership_forfeiture_candidate"])
        self.assertEqual(1, status["coordination"]["ownership_forfeiture_candidate_count"])

        code, busy, _ = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS908",
                "--runner-id",
                "contender-a",
            ]
        )
        self.assertEqual(3, code)
        self.assertEqual("continuation_busy", busy["error_code"])

        code, heartbeat, stderr = self.run_json(
            [
                "continuation",
                "heartbeat",
                str(self.root),
                "--task-id",
                "WS908",
                "--lease-id",
                str(claim["lease"]["lease_id"]),
                *self.owner_flags(claim),
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{heartbeat}")
        code, acknowledged, stderr = self.run_json(
            ["continuation", "coordination", "status", str(self.root), "--task-id", "WS908"]
        )
        self.assertEqual(0, code, f"{stderr}\n{acknowledged}")
        current = next(
            item
            for item in acknowledged["coordination"]["challenges"]
            if item["challenge_id"] == challenge_id
        )
        self.assertEqual("acknowledged", current["status"])
        self.assertEqual("owner_active", current["resolution"])
        self.assertIsNotNone(current["timed_out_at"])
        self.assertFalse(current["ownership_forfeiture_candidate"])
        self.assertEqual(0, acknowledged["coordination"]["ownership_forfeiture_candidate_count"])

    def test_ws008_owner_release_resolves_pending_challenge_without_preemption(self) -> None:
        self.init_task("WS908")
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS908",
                "--runner-id",
                "owner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        code, attempt, stderr = self.run_json(
            [
                "continuation",
                "coordination",
                "attempt",
                str(self.root),
                "--task-id",
                "WS908",
                "--runner-id",
                "contender-a",
                "--objective-summary",
                "Continue after owner release.",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{attempt}")
        challenge = self.open_challenge(attempt)
        challenge_id = str(challenge["challenge"]["challenge_id"])

        code, released, stderr = self.run_json(
            [
                "continuation",
                "release",
                str(self.root),
                "--task-id",
                "WS908",
                "--lease-id",
                str(claim["lease"]["lease_id"]),
                *self.owner_flags(claim),
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{released}")
        self.assertEqual("owner_released", released["coordination_resolution"]["resolution"])
        code, status, stderr = self.run_json(
            ["continuation", "coordination", "status", str(self.root), "--task-id", "WS908"]
        )
        self.assertEqual(0, code, f"{stderr}\n{status}")
        current = next(item for item in status["coordination"]["challenges"] if item["challenge_id"] == challenge_id)
        self.assertEqual("resolved", current["status"])
        self.assertEqual("owner_released", current["resolution"])
        self.assertEqual([], status["coordination"]["nonterminal_challenges"])

        code, next_claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS908",
                "--runner-id",
                "contender-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{next_claim}")
        self.assertGreater(int(next_claim["generation"]), int(claim["generation"]))

    def test_ws008_coordination_wait_returns_authenticated_owner_activity_without_ownership(self) -> None:
        self.init_task("WS909")
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS909",
                "--runner-id",
                "owner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        code, attempt, stderr = self.run_json(
            [
                "continuation",
                "coordination",
                "attempt",
                str(self.root),
                "--task-id",
                "WS909",
                "--runner-id",
                "contender-a",
                "--objective-summary",
                "Wait for authenticated owner activity.",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{attempt}")
        challenge = self.open_challenge(attempt, task_id="WS909")
        challenge_id = str(challenge["challenge"]["challenge_id"])

        code, heartbeat, stderr = self.run_json(
            [
                "continuation",
                "heartbeat",
                str(self.root),
                "--task-id",
                "WS909",
                "--lease-id",
                str(claim["lease"]["lease_id"]),
                *self.owner_flags(claim),
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{heartbeat}")
        code, waited, stderr = self.run_json(
            [
                "continuation",
                "coordination",
                "wait",
                str(self.root),
                "--task-id",
                "WS909",
                "--challenge-id",
                challenge_id,
                "--attempt-id",
                str(attempt["attempt"]["attempt_id"]),
                "--poll-seconds",
                "0.05",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{waited}")
        self.assertEqual("owner_active", waited["result"])
        self.assertFalse(waited["ownership_granted"])
        self.assertEqual(int(claim["generation"]), waited["owner"]["generation"])

    def test_ws008_coordination_wait_returns_owner_release_and_does_not_claim(self) -> None:
        self.init_task("WS910")
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS910",
                "--runner-id",
                "owner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        code, attempt, stderr = self.run_json(
            [
                "continuation",
                "coordination",
                "attempt",
                str(self.root),
                "--task-id",
                "WS910",
                "--runner-id",
                "contender-a",
                "--objective-summary",
                "Wait for graceful owner release.",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{attempt}")
        challenge = self.open_challenge(attempt, task_id="WS910")
        challenge_id = str(challenge["challenge"]["challenge_id"])
        code, released, stderr = self.run_json(
            [
                "continuation",
                "release",
                str(self.root),
                "--task-id",
                "WS910",
                "--lease-id",
                str(claim["lease"]["lease_id"]),
                *self.owner_flags(claim),
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{released}")
        code, waited, stderr = self.run_json(
            [
                "continuation",
                "coordination",
                "wait",
                str(self.root),
                "--task-id",
                "WS910",
                "--challenge-id",
                challenge_id,
                "--attempt-id",
                str(attempt["attempt"]["attempt_id"]),
                "--poll-seconds",
                "0.05",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{waited}")
        self.assertEqual("owner_released", waited["result"])
        self.assertFalse(waited["ownership_granted"])
        self.assertEqual("absent", waited["owner"]["state"])

    def test_ws008_coordination_await_uses_persisted_deadline_and_timeout_is_not_ownership(self) -> None:
        init = self.init_task("WS911")
        state_dir = Path(str(init["state_dir"]))
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS911",
                "--runner-id",
                "owner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        code, attempt, stderr = self.run_json(
            [
                "continuation",
                "coordination",
                "attempt",
                str(self.root),
                "--task-id",
                "WS911",
                "--runner-id",
                "contender-a",
                "--objective-summary",
                "Wait through the persisted challenge deadline, then refresh evidence.",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{attempt}")
        challenge = self.open_challenge(attempt, task_id="WS911")
        challenge_id = str(challenge["challenge"]["challenge_id"])
        coordination_path = state_dir / "coordination.json"
        coordination = continuation._read_json(coordination_path, label="coordination")
        current = next(item for item in coordination["challenges"] if item["challenge_id"] == challenge_id)
        current["opened_at"] = continuation._iso(continuation._now() - timedelta(minutes=2))
        current["deadline_at"] = continuation._iso(continuation._now() - timedelta(minutes=1))
        continuation._write_json(coordination_path, coordination)

        code, waited, stderr = self.run_json(
            [
                "continuation",
                "coordination",
                "await",
                str(self.root),
                "--task-id",
                "WS911",
                "--challenge-id",
                challenge_id,
                "--attempt-id",
                str(attempt["attempt"]["attempt_id"]),
                "--poll-seconds",
                "0.05",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{waited}")
        self.assertEqual("timeout", waited["result"])
        self.assertEqual("timed_out", waited["challenge"]["status"])
        self.assertTrue(waited["challenge"]["ownership_forfeiture_candidate"])
        self.assertFalse(waited["ownership_granted"])

        code, still_busy, _ = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS911",
                "--runner-id",
                "contender-a",
            ]
        )
        self.assertEqual(3, code)
        self.assertEqual("continuation_busy", still_busy["error_code"])

    def test_ws008_timed_out_challenge_can_authorize_fenced_recovery_without_death_claim(self) -> None:
        init = self.init_task("WS908")
        state_dir = Path(str(init["state_dir"]))
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS908",
                "--runner-id",
                "owner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        state_path = state_dir / "state.json"
        state = json.loads(state_path.read_text(encoding="utf-8"))
        state["verification"] = [f"pre-recovery-verification:{index}" for index in range(64)]
        continuation._write_json(state_path, state)
        code, attempt, stderr = self.run_json(
            [
                "continuation",
                "coordination",
                "attempt",
                str(self.root),
                "--task-id",
                "WS908",
                "--runner-id",
                "contender-a",
                "--objective-summary",
                "Take ownership only after challenge-backed formal recovery.",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{attempt}")
        challenge_payload = self.open_challenge(attempt)
        challenge_id = str(challenge_payload["challenge"]["challenge_id"])
        coordination_path = state_dir / "coordination.json"
        coordination = continuation._read_json(coordination_path, label="coordination")
        challenge = coordination["challenges"][0]
        challenge["opened_at"] = continuation._iso(continuation._now() - timedelta(minutes=2))
        challenge["deadline_at"] = continuation._iso(continuation._now() - timedelta(minutes=1))
        continuation._write_json(coordination_path, coordination)

        code, status, stderr = self.run_json(
            ["continuation", "coordination", "status", str(self.root), "--task-id", "WS908"]
        )
        self.assertEqual(0, code, f"{stderr}\n{status}")
        self.assertEqual([challenge_id], status["timed_out_challenge_ids"])
        self.assertEqual("fresh", status["owner"]["liveness"])

        code, reconciled, stderr = self.run_json(
            [
                "continuation",
                "reconcile",
                str(self.root),
                "--task-id",
                "WS908",
                "--record",
                "--reason",
                "The owner did not answer the bounded challenge; formal state evidence is otherwise safe.",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{reconciled}")
        self.assertTrue(reconciled["eligible_for_recover"], reconciled)
        self.assertFalse(reconciled["assertions"]["owner_ended"])
        self.assertEqual([], reconciled["evidence_refs"])
        candidates = reconciled["observation"]["ownership_forfeiture_candidates"]
        self.assertEqual([challenge_id], [item["challenge_id"] for item in candidates])
        self.assertTrue(reconciled["observation"]["coordination_digest"])

        # A later scheduler wake is allowed to register another contender
        # before consuming the already-eligible receipt.  This append-only
        # coordination bookkeeping must not invalidate the recovery evidence.
        code, later_attempt, stderr = self.run_json(
            [
                "continuation",
                "coordination",
                "attempt",
                str(self.root),
                "--task-id",
                "WS908",
                "--runner-id",
                "contender-b",
                "--objective-summary",
                "Resume the same recovery using the existing eligible receipt.",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{later_attempt}")
        self.assertEqual("contender", later_attempt["attempt"]["status"])
        later_challenge = self.open_challenge(later_attempt)
        self.assertEqual(challenge_id, later_challenge["challenge"]["challenge_id"])

        code, recovered, stderr = self.run_json(
            [
                "continuation",
                "recover",
                str(self.root),
                "--task-id",
                "WS908",
                "--reconcile-id",
                str(reconciled["receipt"]["receipt_id"]),
                "--runner-id",
                "contender-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{recovered}")
        recovered_owner = recovered["owner_context"]
        self.assertIsInstance(recovered_owner, dict)
        recovered_owner_file = Path(str(recovered_owner["handle"]))
        recovered_credential = json.loads(
            recovered_owner_file.read_text(encoding="utf-8")
        )["credential"]
        self.assertNotIn(recovered_credential, json.dumps(recovered, ensure_ascii=False))
        code, recovered_heartbeat, stderr = self.run_json(
            [
                "continuation",
                "heartbeat",
                str(self.root),
                "--task-id",
                "WS908",
                "--lease-id",
                str(recovered["lease"]["lease_id"]),
                *self.owner_flags(recovered),
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{recovered_heartbeat}")
        self.assertEqual("heartbeat_recorded", recovered_heartbeat["status"])
        self.assertEqual(0, code, f"{stderr}\n{recovered}")
        self.assertEqual(int(claim["generation"]) + 1, recovered["generation"])
        persisted_state = continuation._read_json(state_path, label="state")
        self.assertEqual(continuation.MAX_LIST_ITEMS, len(persisted_state["verification"]))
        self.assertEqual(
            f"pre-recovery-verification:{1}",
            persisted_state["verification"][0],
        )
        self.assertIn("Recovered continuation ownership via reconcile receipt", persisted_state["verification"][-1])
        resolution = recovered["recovery"]["challenge_resolution"]
        self.assertEqual(challenge_id, resolution["challenge_id"])
        self.assertEqual("ownership_recovered", resolution["resolution"])
        self.assertEqual(recovered["generation"], resolution["recovery_generation"])

        code, coordination_after, stderr = self.run_json(
            ["continuation", "coordination", "status", str(self.root), "--task-id", "WS908"]
        )
        self.assertEqual(0, code, f"{stderr}\n{coordination_after}")
        current = next(
            item
            for item in coordination_after["coordination"]["challenges"]
            if item["challenge_id"] == challenge_id
        )
        self.assertEqual("resolved", current["status"])
        self.assertEqual("ownership_recovered", current["resolution"])
        self.assertEqual(0, coordination_after["coordination"]["ownership_forfeiture_candidate_count"])

        code, fenced, _ = self.run_json(
            [
                "continuation",
                "heartbeat",
                str(self.root),
                "--task-id",
                "WS908",
                "--lease-id",
                str(claim["lease"]["lease_id"]),
                *self.owner_flags(claim),
            ]
        )
        self.assertEqual(3, code)
        self.assertEqual("owner_context_unavailable", fenced["error_code"])

    def test_ws008_owner_ack_after_reconcile_stales_challenge_backed_recovery(self) -> None:
        init = self.init_task("WS908")
        state_dir = Path(str(init["state_dir"]))
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS908",
                "--runner-id",
                "owner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        code, attempt, stderr = self.run_json(
            [
                "continuation",
                "coordination",
                "attempt",
                str(self.root),
                "--task-id",
                "WS908",
                "--runner-id",
                "contender-a",
                "--objective-summary",
                "Race owner acknowledgement against recovery safely.",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{attempt}")
        self.open_challenge(attempt)
        coordination_path = state_dir / "coordination.json"
        coordination = continuation._read_json(coordination_path, label="coordination")
        challenge = coordination["challenges"][0]
        challenge["opened_at"] = continuation._iso(continuation._now() - timedelta(minutes=2))
        challenge["deadline_at"] = continuation._iso(continuation._now() - timedelta(minutes=1))
        continuation._write_json(coordination_path, coordination)

        code, reconciled, stderr = self.run_json(
            [
                "continuation",
                "reconcile",
                str(self.root),
                "--task-id",
                "WS908",
                "--record",
                "--reason",
                "Challenge timed out before the old owner responded.",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{reconciled}")
        self.assertTrue(reconciled["eligible_for_recover"], reconciled)

        code, heartbeat, stderr = self.run_json(
            [
                "continuation",
                "heartbeat",
                str(self.root),
                "--task-id",
                "WS908",
                "--lease-id",
                str(claim["lease"]["lease_id"]),
                *self.owner_flags(claim),
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{heartbeat}")

        code, denied, _ = self.run_json(
            [
                "continuation",
                "recover",
                str(self.root),
                "--task-id",
                "WS908",
                "--reconcile-id",
                str(reconciled["receipt"]["receipt_id"]),
                "--runner-id",
                "contender-a",
            ]
        )
        self.assertEqual(3, code)
        self.assertEqual("reconciliation_stale", denied["error_code"])
        self.assertNotEqual(
            reconciled["observation"]["coordination_digest"],
            denied["details"]["current"]["coordination_digest"],
        )

        code, doctor, stderr = self.run_json(
            ["continuation", "doctor", str(self.root), "--task-id", "WS908"]
        )
        self.assertEqual(0, code, f"{stderr}\n{doctor}")
        self.assertEqual(str(claim["lease"]["lease_id"]), doctor["lease"]["lease"]["lease_id"])
        self.assertEqual(int(claim["generation"]), doctor["lease"]["lease"]["generation"])

    def test_pause_during_active_round_blocks_renew_and_release_finishes_paused(self) -> None:
        self.init_task()
        code, claim, _ = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "runner-a",
            ]
        )
        self.assertEqual(0, code, claim)
        lease_id = str(claim["lease"]["lease_id"])
        code, pause, _ = self.run_json(
            [
                "continuation",
                "pause",
                str(self.root),
                "--task-id",
                "WS900",
                "--reason",
                "Human review",
            ]
        )
        self.assertEqual(0, code)
        self.assertEqual("pause_requested", pause["status"])

        code, renew, _ = self.run_json(
            [
                "continuation",
                "renew",
                str(self.root),
                "--task-id",
                "WS900",
                "--lease-id",
                lease_id,
                *self.owner_flags(claim),
            ]
        )
        self.assertEqual(3, code)
        self.assertEqual("continuation_paused", renew["error_code"])

        code, release, _ = self.run_json(
            [
                "continuation",
                "release",
                str(self.root),
                "--task-id",
                "WS900",
                "--lease-id",
                lease_id,
                *self.owner_flags(claim),
            ]
        )
        self.assertEqual(2, code)
        self.assertEqual("released_to_paused", release["status"])

        code, resume, stderr = self.run_json(
            [
                "continuation",
                "resume",
                str(self.root),
                "--task-id",
                "WS900",
                "--next-action",
                "Continue approved gate.",
            ]
        )
        self.assertEqual(0, code, stderr)
        self.assertEqual("ready", resume["status"])

    def test_expired_running_lease_can_be_recovered_from_clean_checkpoint(self) -> None:
        init = self.init_task()
        state_dir = Path(str(init["state_dir"]))
        code, claim, _ = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "runner-a",
            ]
        )
        self.assertEqual(0, code)
        lease_path = state_dir / "lease.json"
        lease = json.loads(lease_path.read_text(encoding="utf-8"))
        lease["issued_at"] = continuation._iso(continuation._now() - timedelta(minutes=20))
        lease["expires_at"] = continuation._iso(continuation._now() - timedelta(minutes=1))
        continuation._write_json(lease_path, lease)

        code, doctor, _ = self.run_json(
            ["continuation", "doctor", str(self.root), "--task-id", "WS900"]
        )
        self.assertEqual(0, code)
        self.assertTrue(doctor["recoverable_expired_round"])
        self.assertTrue(doctor["can_claim"])

        code, recovered, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "runner-b",
            ]
        )
        self.assertEqual(0, code, stderr)
        self.assertNotEqual(claim["lease"]["lease_id"], recovered["lease"]["lease_id"])
        self.assertEqual(int(claim["generation"]) + 1, recovered["generation"])

        for command in ("assert-owner", "heartbeat", "renew", "checkpoint", "release"):
            with self.subTest(command=command):
                code, fenced, _ = self.run_json(
                    [
                        "continuation",
                        command,
                        str(self.root),
                        "--task-id",
                        "WS900",
                        "--lease-id",
                        str(claim["lease"]["lease_id"]),
                        *self.owner_flags(claim),
                    ]
                )
                self.assertEqual(3, code)
                self.assertEqual("owner_context_unavailable", fenced["error_code"])

        code, doctor_after_fenced_calls, stderr = self.run_json(
            ["continuation", "doctor", str(self.root), "--task-id", "WS900"]
        )
        self.assertEqual(0, code, f"{stderr}\n{doctor_after_fenced_calls}")
        self.assertEqual("active", doctor_after_fenced_calls["lease"]["state"])
        self.assertEqual(
            recovered["lease"]["lease_id"],
            doctor_after_fenced_calls["lease"]["lease"]["lease_id"],
        )

        code, fenced_progress, _ = self.run_json(
            [
                "continuation",
                "progress",
                str(self.root),
                "--task-id",
                "WS900",
                "--lease-id",
                str(claim["lease"]["lease_id"]),
                *self.owner_flags(claim),
                "--phase",
                "executing",
            ]
        )
        self.assertEqual(3, code)
        self.assertEqual("owner_context_unavailable", fenced_progress["error_code"])

        code, fenced_effect, _ = self.run_json(
            [
                "continuation",
                "effect",
                "update",
                str(self.root),
                "--task-id",
                "WS900",
                "--lease-id",
                str(claim["lease"]["lease_id"]),
                *self.owner_flags(claim),
                "--key",
                "job-a",
                "--status",
                "active",
            ]
        )
        self.assertEqual(3, code)
        self.assertEqual("owner_context_unavailable", fenced_effect["error_code"])

    def test_round_progress_and_effect_journal_are_bounded_write_ahead_records(self) -> None:
        init = self.init_task()
        state_dir = Path(str(init["state_dir"]))
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "runner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        self.assertEqual("claimed", claim["round"]["phase"])
        self.assertTrue((state_dir / "rounds.json").is_file())
        self.assertFalse((state_dir / "effects.json").exists())

        owner = [
            "--lease-id",
            str(claim["lease"]["lease_id"]),
            *self.owner_flags(claim),
        ]
        code, progress, stderr = self.run_json(
            [
                "continuation",
                "progress",
                str(self.root),
                "--task-id",
                "WS900",
                *owner,
                "--phase",
                "executing",
                "--milestone",
                "wave-1",
                "--evidence-ref",
                "artifact:wave-plan.json",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{progress}")
        self.assertEqual("executing", progress["round"]["phase"])
        self.assertEqual("wave-1", progress["round"]["milestone"])

        code, prepared, stderr = self.run_json(
            [
                "continuation",
                "effect",
                "prepare",
                str(self.root),
                "--task-id",
                "WS900",
                *owner,
                "--key",
                "campaign:wave-1",
                "--kind",
                "external-job",
                "--evidence-ref",
                "plan:campaign-wave-1",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{prepared}")
        self.assertTrue(prepared["created"])
        self.assertEqual("prepared", prepared["effect"]["status"])
        first_effect_id = prepared["effect"]["effect_id"]
        self.assertEqual(64, len(str(first_effect_id)))

        code, duplicate, stderr = self.run_json(
            [
                "continuation",
                "effect",
                "prepare",
                str(self.root),
                "--task-id",
                "WS900",
                *owner,
                "--key",
                "campaign:wave-1",
                "--kind",
                "external-job",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{duplicate}")
        self.assertFalse(duplicate["created"])
        self.assertEqual(first_effect_id, duplicate["effect"]["effect_id"])

        code, active, stderr = self.run_json(
            [
                "continuation",
                "effect",
                "update",
                str(self.root),
                "--task-id",
                "WS900",
                *owner,
                "--key",
                "campaign:wave-1",
                "--status",
                "active",
                "--external-id",
                "runtime-job-123",
                "--milestone",
                "submitted",
                "--evidence-ref",
                "authority:runtime-job-123",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{active}")
        self.assertEqual("runtime-job-123", active["effect"]["external_id"])
        self.assertEqual("active", active["effect"]["status"])

        code, completed, stderr = self.run_json(
            [
                "continuation",
                "effect",
                "update",
                str(self.root),
                "--task-id",
                "WS900",
                *owner,
                "--key",
                "campaign:wave-1",
                "--status",
                "completed",
                "--milestone",
                "collected",
                "--evidence-ref",
                "artifact:wave-1-result.json",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{completed}")
        self.assertEqual("completed", completed["effect"]["status"])

        code, listed, stderr = self.run_json(
            ["continuation", "effect", "list", str(self.root), "--task-id", "WS900"]
        )
        self.assertEqual(0, code, f"{stderr}\n{listed}")
        self.assertEqual(1, listed["summary"]["total"])
        self.assertEqual(["campaign:wave-1"], listed["summary"]["terminal"])
        self.assertEqual([], listed["summary"]["unresolved"])

        persisted = (state_dir / "effects.json").read_text(encoding="utf-8")
        owner_context = claim["owner_context"]
        self.assertIsInstance(owner_context, dict)
        credential = json.loads(
            Path(str(owner_context["handle"])).read_text(encoding="utf-8")
        )["credential"]
        self.assertNotIn(str(credential), persisted)
        self.assertNotIn("raw_output", persisted)
        self.assertNotIn("transcript", persisted)

        code, released, stderr = self.run_json(
            [
                "continuation",
                "release",
                str(self.root),
                "--task-id",
                "WS900",
                *owner,
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{released}")
        self.assertEqual("released", released["round"]["phase"])
        rounds = json.loads((state_dir / "rounds.json").read_text(encoding="utf-8"))
        self.assertEqual("released", rounds["rounds"][-1]["phase"])

    def test_ws009_effect_journal_accepts_more_than_64_terminal_identities(self) -> None:
        task_id = "WS900"
        journal = continuation_rounds.empty_effect_journal(task_id)
        now = continuation._iso()
        for index in range(64):
            logical_key = f"terminal-{index}"
            journal, _, created = continuation_rounds.prepare_effect(
                journal,
                task_id=task_id,
                generation=1,
                logical_key=logical_key,
                kind="test-effect",
                external_id=None,
                milestone=None,
                evidence_refs=[],
                now=now,
            )
            self.assertTrue(created)
            journal, _ = continuation_rounds.update_effect(
                journal,
                task_id=task_id,
                generation=1,
                logical_key=logical_key,
                status="completed",
                external_id=None,
                milestone="terminal",
                evidence_refs=[],
                now=now,
            )

        journal, effect, created = continuation_rounds.prepare_effect(
            journal,
            task_id=task_id,
            generation=2,
            logical_key="terminal-64",
            kind="test-effect",
            external_id=None,
            milestone=None,
            evidence_refs=[],
            now=now,
        )
        self.assertTrue(created)
        self.assertEqual("terminal-64", effect["logical_key"])
        self.assertEqual(65, len(journal["effects"]))

        journal, first_effect, created = continuation_rounds.prepare_effect(
            journal,
            task_id=task_id,
            generation=2,
            logical_key="terminal-0",
            kind="test-effect",
            external_id=None,
            milestone=None,
            evidence_refs=[],
            now=now,
        )
        self.assertFalse(created)
        self.assertEqual("completed", first_effect["status"])
        self.assertEqual(65, len(journal["effects"]))

    def test_effect_prepare_rolls_terminal_history_without_losing_replay_identity(self) -> None:
        init = self.init_task()
        state_dir = Path(str(init["state_dir"]))
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "runner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        journal = continuation_rounds.empty_effect_journal("WS900")
        now = continuation._iso()
        for index in range(continuation_rounds.MAX_EFFECTS):
            key = f"terminal-{index}"
            journal, _, _ = continuation_rounds.prepare_effect(
                journal,
                task_id="WS900",
                generation=1,
                logical_key=key,
                kind="test-effect",
                external_id=None,
                milestone=None,
                evidence_refs=[],
                now=now,
            )
            journal, _ = continuation_rounds.update_effect(
                journal,
                task_id="WS900",
                generation=1,
                logical_key=key,
                status="completed",
                external_id=None,
                milestone="terminal",
                evidence_refs=[],
                now=now,
            )
        continuation._write_json(state_dir / "effects.json", journal)

        owner = [
            "--lease-id",
            str(claim["lease"]["lease_id"]),
            *self.owner_flags(claim),
        ]
        code, prepared, stderr = self.run_json(
            [
                "continuation",
                "effect",
                "prepare",
                str(self.root),
                "--task-id",
                "WS900",
                *owner,
                "--key",
                "next-effect",
                "--kind",
                "test-effect",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{prepared}")
        self.assertTrue(prepared["created"])
        self.assertTrue(prepared["rollover"]["rolled_over"])
        self.assertEqual(continuation_rounds.MAX_EFFECTS, prepared["rollover"]["archived_terminal_count"])
        current = json.loads((state_dir / "effects.json").read_text(encoding="utf-8"))
        self.assertEqual(["next-effect"], [item["logical_key"] for item in current["effects"]])
        archives = sorted(state_dir.glob("effects.archive.*.json"))
        self.assertEqual(1, len(archives))
        archived = json.loads(archives[0].read_text(encoding="utf-8"))
        self.assertEqual(continuation_rounds.MAX_EFFECTS, len(archived["effects"]))
        self.assertTrue(
            all(
                item["status"] in continuation_rounds.TERMINAL_EFFECT_STATUSES
                for item in archived["effects"]
            )
        )

        code, duplicate, stderr = self.run_json(
            [
                "continuation",
                "effect",
                "prepare",
                str(self.root),
                "--task-id",
                "WS900",
                *owner,
                "--key",
                "terminal-0",
                "--kind",
                "test-effect",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{duplicate}")
        self.assertFalse(duplicate["created"])
        self.assertEqual("completed", duplicate["effect"]["status"])
        self.assertEqual(257, duplicate["summary"]["total"])

        code, listed, stderr = self.run_json(
            ["continuation", "effect", "list", str(self.root), "--task-id", "WS900"]
        )
        self.assertEqual(0, code, f"{stderr}\n{listed}")
        self.assertEqual(257, listed["summary"]["total"])
        self.assertIn("terminal-0", listed["summary"]["terminal"])
        self.assertEqual(["next-effect"], listed["summary"]["unresolved"])

    def test_effect_rollover_never_archives_unresolved_records(self) -> None:
        init = self.init_task()
        state_dir = Path(str(init["state_dir"]))
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "runner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        journal = continuation_rounds.empty_effect_journal("WS900")
        now = continuation._iso()
        for index in range(continuation_rounds.MAX_EFFECTS):
            key = f"effect-{index}"
            journal, _, _ = continuation_rounds.prepare_effect(
                journal,
                task_id="WS900",
                generation=1,
                logical_key=key,
                kind="test-effect",
                external_id=None,
                milestone=None,
                evidence_refs=[],
                now=now,
            )
            if index < continuation_rounds.MAX_EFFECTS - 1:
                journal, _ = continuation_rounds.update_effect(
                    journal,
                    task_id="WS900",
                    generation=1,
                    logical_key=key,
                    status="completed",
                    external_id=None,
                    milestone="terminal",
                    evidence_refs=[],
                    now=now,
                )
        continuation._write_json(state_dir / "effects.json", journal)
        owner = [
            "--lease-id",
            str(claim["lease"]["lease_id"]),
            *self.owner_flags(claim),
        ]
        code, prepared, stderr = self.run_json(
            [
                "continuation",
                "effect",
                "prepare",
                str(self.root),
                "--task-id",
                "WS900",
                *owner,
                "--key",
                "next-effect",
                "--kind",
                "test-effect",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{prepared}")
        current = json.loads((state_dir / "effects.json").read_text(encoding="utf-8"))
        self.assertEqual(
            ["effect-255", "next-effect"],
            [item["logical_key"] for item in current["effects"]],
        )
        archived = json.loads(
            next(state_dir.glob("effects.archive.*.json")).read_text(encoding="utf-8")
        )
        self.assertNotIn("effect-255", [item["logical_key"] for item in archived["effects"]])

    def test_doctor_fails_closed_when_effect_archive_contains_unresolved_record(self) -> None:
        init = self.init_task()
        state_dir = Path(str(init["state_dir"]))
        journal = continuation_rounds.empty_effect_journal("WS900")
        journal, _, created = continuation_rounds.prepare_effect(
            journal,
            task_id="WS900",
            generation=1,
            logical_key="archived-unresolved",
            kind="test-effect",
            external_id=None,
            milestone=None,
            evidence_refs=[],
            now=continuation._iso(),
        )
        self.assertTrue(created)
        continuation._write_json(state_dir / "effects.archive.000001.json", journal)

        code, doctor, stderr = self.run_json(
            ["continuation", "doctor", str(self.root), "--task-id", "WS900"]
        )
        self.assertEqual(2, code, f"{stderr}\n{doctor}")
        self.assertFalse(doctor["ok"])
        self.assertEqual("invalid", doctor["effect_journal"]["state"])
        self.assertFalse(doctor["can_claim"])

    def test_continuation_migration_history_digests_include_effect_and_directive_archives(self) -> None:
        init = self.init_task()
        state_dir = Path(str(init["state_dir"]))
        archive = continuation_rounds.empty_effect_journal("WS900")
        archive, _, _ = continuation_rounds.prepare_effect(
            archive,
            task_id="WS900",
            generation=1,
            logical_key="archived-terminal",
            kind="test-effect",
            external_id=None,
            milestone=None,
            evidence_refs=[],
            now=continuation._iso(),
        )
        archive, _ = continuation_rounds.update_effect(
            archive,
            task_id="WS900",
            generation=1,
            logical_key="archived-terminal",
            status="completed",
            external_id=None,
            milestone="terminal",
            evidence_refs=[],
            now=continuation._iso(),
        )
        continuation._write_json(state_dir / "effects.archive.000001.json", archive)

        directive_journal = continuation_directives.empty_journal("WS900")
        directive_journal, directive = continuation_directives.add_directive(
            directive_journal,
            kind="requirement",
            priority=50,
            text="Archive this terminal directive for migration digest coverage.",
            created_at=continuation._iso(),
            actor="user",
            lifetime="transient",
        )
        directive_journal, _, _ = continuation_directives.resolve_directive(
            directive_journal,
            directive_id=str(directive["id"]),
            occurred_at=continuation._iso(),
            actor="agent",
            evidence_refs=["result:terminal"],
        )
        continuation_directive_archive.store_with_rollover(
            state_dir / "directives.json",
            directive_journal,
            task_id="WS900",
            force=True,
        )
        digests = continuation_inventory.preserved_history_digests(state_dir)
        self.assertIn("effects.archive.000001.json", digests)
        self.assertEqual(64, len(digests["effects.archive.000001.json"]))
        directive_archive_name = next(path.name for path in state_dir.glob("directives.archive.*.json"))
        self.assertIn(directive_archive_name, digests)
        self.assertEqual(64, len(digests[directive_archive_name]))

    def test_expired_running_round_with_effects_requires_reconciliation_before_reclaim(self) -> None:
        init = self.init_task()
        state_dir = Path(str(init["state_dir"]))
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "runner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        code, prepared, stderr = self.run_json(
            [
                "continuation",
                "effect",
                "prepare",
                str(self.root),
                "--task-id",
                "WS900",
                "--lease-id",
                str(claim["lease"]["lease_id"]),
                *self.owner_flags(claim),
                "--key",
                "deployment:prod",
                "--kind",
                "external-write",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{prepared}")

        lease_path = state_dir / "lease.json"
        lease = json.loads(lease_path.read_text(encoding="utf-8"))
        lease["issued_at"] = continuation._iso(continuation._now() - timedelta(minutes=20))
        lease["expires_at"] = continuation._iso(continuation._now() - timedelta(minutes=1))
        continuation._write_json(lease_path, lease)

        code, doctor, stderr = self.run_json(
            ["continuation", "doctor", str(self.root), "--task-id", "WS900"]
        )
        self.assertEqual(0, code, f"{stderr}\n{doctor}")
        self.assertFalse(doctor["can_claim"])
        self.assertFalse(doctor["recoverable_expired_round"])
        self.assertTrue(doctor["effect_reconciliation_required"])
        self.assertIn("effect_reconciliation_required", doctor["blocked_reasons"])
        self.assertEqual(1, doctor["effect_journal"]["summary"]["total"])

        code, blocked, _ = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "runner-b",
            ]
        )
        self.assertEqual(3, code)
        self.assertEqual("continuation_reconciliation_required", blocked["error_code"])
        self.assertEqual(1, blocked["details"]["effect_summary"]["total"])

    def test_malformed_effect_journal_fails_doctor_closed(self) -> None:
        init = self.init_task()
        state_dir = Path(str(init["state_dir"]))
        (state_dir / "effects.json").write_text(
            json.dumps(
                {
                    "schema_version": "acf.continuation.effect-journal.v1",
                    "task_id": "WS900",
                    "effects": [],
                    "raw_output": "forbidden",
                }
            ),
            encoding="utf-8",
        )
        code, doctor, stderr = self.run_json(
            ["continuation", "doctor", str(self.root), "--task-id", "WS900"]
        )
        self.assertEqual(2, code, f"{stderr}\n{doctor}")
        self.assertFalse(doctor["ok"])
        self.assertFalse(doctor["can_claim"])
        self.assertEqual("invalid", doctor["effect_journal"]["state"])
        self.assertIn("effect journal is malformed or identity-mismatched", doctor["blocked_reasons"])

    def test_reconcile_never_steals_a_fresh_active_owner(self) -> None:
        init = self.init_task()
        state_dir = Path(str(init["state_dir"]))
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "runner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")

        code, reconciled, stderr = self.run_json(
            [
                "continuation",
                "reconcile",
                str(self.root),
                "--task-id",
                "WS900",
                "--owner-ended",
                "--evidence-ref",
                "scheduler:runner-a-ended",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{reconciled}")
        self.assertFalse(reconciled["eligible_for_recover"])
        self.assertEqual("blocked", reconciled["decision"])
        self.assertIn("active_owner_live", reconciled["reasons"])

        receipt_path = state_dir / "reconcile.json"
        self.assertFalse(receipt_path.exists())
        workspace_path = state_dir / "workspace.json"
        workspace_before = workspace_path.read_bytes()
        code, refused, _ = self.run_json(
            [
                "continuation",
                "reconcile",
                str(self.root),
                "--task-id",
                "WS900",
                "--owner-ended",
                "--evidence-ref",
                "scheduler:runner-a-ended",
                "--accept-head",
                "api_key=not-a-git-head",
                "--reason",
                "Record a blocked reconciliation only if the inputs are safe.",
                "--record",
            ]
        )
        self.assertEqual(3, code)
        self.assertEqual("sensitive_value_refused", refused["error_code"])
        self.assertEqual(workspace_before, workspace_path.read_bytes())
        self.assertFalse(receipt_path.exists())

    def test_stale_fenced_owner_reconcile_recover_fences_resurrection(self) -> None:
        init = self.init_task()
        state_dir = Path(str(init["state_dir"]))
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "runner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        lease_id = str(claim["lease"]["lease_id"])

        code, prepared, stderr = self.run_json(
            [
                "continuation",
                "effect",
                "prepare",
                str(self.root),
                "--task-id",
                "WS900",
                "--lease-id",
                lease_id,
                *self.owner_flags(claim),
                "--key",
                "campaign-wave-a",
                "--kind",
                "campaign",
                "--external-id",
                "campaign-001",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{prepared}")
        code, completed, stderr = self.run_json(
            [
                "continuation",
                "effect",
                "update",
                str(self.root),
                "--task-id",
                "WS900",
                "--lease-id",
                lease_id,
                *self.owner_flags(claim),
                "--key",
                "campaign-wave-a",
                "--status",
                "completed",
                "--milestone",
                "aggregated",
                "--evidence-ref",
                "artifact:aggregate.json",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{completed}")

        lease_path = state_dir / "lease.json"
        lease = json.loads(lease_path.read_text(encoding="utf-8"))
        lease["issued_at"] = continuation._iso(
            continuation._now() - timedelta(minutes=60)
        )
        lease["last_heartbeat_at"] = continuation._iso(
            continuation._now() - timedelta(minutes=31)
        )
        continuation._write_json(lease_path, lease)

        code, blocked, stderr = self.run_json(
            ["continuation", "reconcile", str(self.root), "--task-id", "WS900"]
        )
        self.assertEqual(0, code, f"{stderr}\n{blocked}")
        self.assertIn("owner_end_not_proven", blocked["reasons"])

        reconcile_args = [
            "continuation",
            "reconcile",
            str(self.root),
            "--task-id",
            "WS900",
            "--owner-ended",
            "--evidence-ref",
            "scheduler:runner-a-ended",
            "--reason",
            "Scheduler reports the stale runner has ended and the recorded effect is terminal.",
            "--record",
        ]
        code, reconciled, stderr = self.run_json(reconcile_args)
        self.assertEqual(0, code, f"{stderr}\n{reconciled}")
        self.assertTrue(reconciled["eligible_for_recover"])
        reconcile_id = str(reconciled["receipt"]["receipt_id"])

        # A resurrected old owner invalidates the previously recorded observation.
        code, heartbeat, stderr = self.run_json(
            [
                "continuation",
                "heartbeat",
                str(self.root),
                "--task-id",
                "WS900",
                "--lease-id",
                lease_id,
                *self.owner_flags(claim),
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{heartbeat}")
        code, stale_receipt, _ = self.run_json(
            [
                "continuation",
                "recover",
                str(self.root),
                "--task-id",
                "WS900",
                "--reconcile-id",
                reconcile_id,
                "--runner-id",
                "runner-b",
            ]
        )
        self.assertEqual(3, code)
        self.assertEqual("reconciliation_stale", stale_receipt["error_code"])

        lease = json.loads(lease_path.read_text(encoding="utf-8"))
        lease["last_heartbeat_at"] = continuation._iso(
            continuation._now() - timedelta(minutes=31)
        )
        continuation._write_json(lease_path, lease)
        code, reconciled, stderr = self.run_json(reconcile_args)
        self.assertEqual(0, code, f"{stderr}\n{reconciled}")
        reconcile_id = str(reconciled["receipt"]["receipt_id"])

        code, recovered, stderr = self.run_json(
            [
                "continuation",
                "recover",
                str(self.root),
                "--task-id",
                "WS900",
                "--reconcile-id",
                reconcile_id,
                "--runner-id",
                "runner-b",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{recovered}")
        self.assertEqual(2, recovered["generation"])
        self.assertNotEqual(lease_id, recovered["lease"]["lease_id"])

        for command in ("assert-owner", "heartbeat", "renew", "checkpoint", "release"):
            with self.subTest(command=command):
                code, fenced, _ = self.run_json(
                    [
                        "continuation",
                        command,
                        str(self.root),
                        "--task-id",
                        "WS900",
                        "--lease-id",
                        lease_id,
                        *self.owner_flags(claim),
                    ]
                )
                self.assertEqual(3, code)
                self.assertEqual("owner_context_unavailable", fenced["error_code"])

        code, effects, stderr = self.run_json(
            ["continuation", "effect", "list", str(self.root), "--task-id", "WS900"]
        )
        self.assertEqual(0, code, f"{stderr}\n{effects}")
        self.assertEqual("completed", effects["effects"][0]["status"])
        self.assertEqual(["campaign-wave-a"], effects["summary"]["terminal"])

    def test_crash_point_failure_matrix_classifies_wait_reconcile_and_recover(self) -> None:
        """Frozen WS007 crash matrix: every durable boundary has an explicit recovery class."""

        def init_claim(task_id: str) -> tuple[Path, dict[str, object], str]:
            init = self.init_task(task_id)
            code, claim, stderr = self.run_json(
                [
                    "continuation",
                    "claim",
                    str(self.root),
                    "--task-id",
                    task_id,
                    "--runner-id",
                    f"runner-{task_id.lower()}",
                ]
            )
            self.assertEqual(0, code, f"{stderr}\n{claim}")
            return Path(str(init["state_dir"])), claim, str(claim["lease"]["lease_id"])

        def make_stale(state_dir: Path) -> None:
            lease_path = state_dir / "lease.json"
            lease = json.loads(lease_path.read_text(encoding="utf-8"))
            lease["issued_at"] = continuation._iso(
                continuation._now() - timedelta(minutes=60)
            )
            lease["last_heartbeat_at"] = continuation._iso(
                continuation._now() - timedelta(minutes=31)
            )
            continuation._write_json(lease_path, lease)

        def owner_ended_reconcile(task_id: str, *extra: str) -> dict[str, object]:
            code, payload, stderr = self.run_json(
                [
                    "continuation",
                    "reconcile",
                    str(self.root),
                    "--task-id",
                    task_id,
                    "--owner-ended",
                    "--evidence-ref",
                    f"scheduler:{task_id}-owner-ended",
                    *extra,
                ]
            )
            self.assertEqual(0, code, f"{stderr}\n{payload}")
            return payload

        # Crash after claim while heartbeat is fresh -> wait for the live owner.
        _, fresh_claim, fresh_lease_id = init_claim("WS901")
        code, fresh, stderr = self.run_json(
            [
                "continuation",
                "reconcile",
                str(self.root),
                "--task-id",
                "WS901",
                "--owner-ended",
                "--evidence-ref",
                "scheduler:untrusted-early-end-signal",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{fresh}")
        self.assertEqual("blocked", fresh["decision"])
        self.assertIn("active_owner_live", fresh["reasons"])
        self.assertEqual(fresh_lease_id, fresh["observation"]["lease_id"])
        self.assertEqual("fresh", fresh["observation"]["liveness"])

        # Crash after effect prepare -> identity exists but outcome is unresolved: reconcile only.
        state_dir, prepared_claim, prepared_lease_id = init_claim("WS902")
        code, prepared, stderr = self.run_json(
            [
                "continuation",
                "effect",
                "prepare",
                str(self.root),
                "--task-id",
                "WS902",
                "--lease-id",
                prepared_lease_id,
                *self.owner_flags(prepared_claim),
                "--key",
                "effect-prepare",
                "--kind",
                "external-job",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{prepared}")
        make_stale(state_dir)
        reconciled = owner_ended_reconcile("WS902")
        self.assertEqual("blocked", reconciled["decision"])
        self.assertIn("unresolved_effects", reconciled["reasons"])
        self.assertEqual(["effect-prepare"], reconciled["observation"]["effect_summary"]["unresolved"])

        # Crash after external submit acknowledgement -> active external identity remains unresolved.
        state_dir, ack_claim, ack_lease_id = init_claim("WS903")
        code, _, stderr = self.run_json(
            [
                "continuation",
                "effect",
                "prepare",
                str(self.root),
                "--task-id",
                "WS903",
                "--lease-id",
                ack_lease_id,
                *self.owner_flags(ack_claim),
                "--key",
                "external-ack",
                "--kind",
                "campaign",
            ]
        )
        self.assertEqual(0, code, stderr)
        code, ack, stderr = self.run_json(
            [
                "continuation",
                "effect",
                "update",
                str(self.root),
                "--task-id",
                "WS903",
                "--lease-id",
                ack_lease_id,
                *self.owner_flags(ack_claim),
                "--key",
                "external-ack",
                "--status",
                "active",
                "--external-id",
                "campaign-ack-001",
                "--milestone",
                "submitted",
                "--evidence-ref",
                "authority:campaign-ack-001",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{ack}")
        make_stale(state_dir)
        reconciled = owner_ended_reconcile("WS903")
        self.assertEqual("blocked", reconciled["decision"])
        self.assertIn("unresolved_effects", reconciled["reasons"])

        # Crash after terminal/collect/aggregate evidence -> completed identities are reusable.
        for task_id, key, milestone in (
            ("WS904", "terminal-effect", "terminal"),
            ("WS905", "collected-effect", "collected"),
            ("WS906", "aggregate-effect", "aggregated"),
        ):
            with self.subTest(crash_point=milestone):
                state_dir, claim, lease_id = init_claim(task_id)
                code, _, stderr = self.run_json(
                    [
                        "continuation",
                        "effect",
                        "prepare",
                        str(self.root),
                        "--task-id",
                        task_id,
                        "--lease-id",
                        lease_id,
                        *self.owner_flags(claim),
                        "--key",
                        key,
                        "--kind",
                        "external-job",
                    ]
                )
                self.assertEqual(0, code, stderr)
                code, updated, stderr = self.run_json(
                    [
                        "continuation",
                        "effect",
                        "update",
                        str(self.root),
                        "--task-id",
                        task_id,
                        "--lease-id",
                        lease_id,
                        *self.owner_flags(claim),
                        "--key",
                        key,
                        "--status",
                        "completed",
                        "--milestone",
                        milestone,
                        "--evidence-ref",
                        f"artifact:{milestone}.json",
                    ]
                )
                self.assertEqual(0, code, f"{stderr}\n{updated}")
                make_stale(state_dir)
                reconciled = owner_ended_reconcile(task_id)
                self.assertEqual("eligible", reconciled["decision"])
                self.assertEqual([], reconciled["reasons"])
                self.assertEqual([key], reconciled["observation"]["effect_summary"]["terminal"])

        # Crash after Git commit -> advanced HEAD must be explicitly reconciled, never inferred.
        state_dir, _, _ = init_claim("WS907")
        (self.root / "crash-after-commit.txt").write_text("durable commit\n", encoding="utf-8")
        self._git("add", "crash-after-commit.txt")
        self._git("commit", "-m", "test: crash after commit")
        current_head = self._git("rev-parse", "HEAD").stdout.strip()
        make_stale(state_dir)
        reconciled = owner_ended_reconcile("WS907")
        self.assertEqual("blocked", reconciled["decision"])
        self.assertIn("head_change_unaccepted", reconciled["reasons"])
        reconciled = owner_ended_reconcile("WS907", "--accept-head", current_head)
        self.assertEqual("eligible", reconciled["decision"])

        # Crash after continuation checkpoint -> explicit waiting state survives and is recoverable.
        state_dir, checkpoint_claim, checkpoint_lease_id = init_claim("WS908")
        code, checkpointed, stderr = self.run_json(
            [
                "continuation",
                "checkpoint",
                str(self.root),
                "--task-id",
                "WS908",
                "--lease-id",
                checkpoint_lease_id,
                *self.owner_flags(checkpoint_claim),
                "--status",
                "waiting_external",
                "--next-action",
                "Reuse the existing completed external identity.",
                "--evidence-ref",
                "artifact:checkpoint.json",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{checkpointed}")
        make_stale(state_dir)
        reconciled = owner_ended_reconcile("WS908")
        self.assertEqual("eligible", reconciled["decision"])
        self.assertEqual("waiting_external", reconciled["observation"]["state_status"])

        # Crash immediately before release -> finalizing round is recoverable from the durable milestone.
        state_dir, final_claim, final_lease_id = init_claim("WS909")
        code, progress, stderr = self.run_json(
            [
                "continuation",
                "progress",
                str(self.root),
                "--task-id",
                "WS909",
                "--lease-id",
                final_lease_id,
                *self.owner_flags(final_claim),
                "--phase",
                "finalizing",
                "--milestone",
                "pre-release",
                "--evidence-ref",
                "git:clean-checkpoint",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{progress}")
        make_stale(state_dir)
        reconciled = owner_ended_reconcile("WS909")
        self.assertEqual("eligible", reconciled["decision"])
        self.assertEqual("finalizing", reconciled["observation"]["latest_round"]["phase"])
        self.assertEqual("pre-release", reconciled["observation"]["latest_round"]["milestone"])

    def test_reconcile_blocks_unresolved_effects_and_blocked_receipt_cannot_recover(self) -> None:
        init = self.init_task()
        state_dir = Path(str(init["state_dir"]))
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "runner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        lease_id = str(claim["lease"]["lease_id"])
        code, prepared, stderr = self.run_json(
            [
                "continuation",
                "effect",
                "prepare",
                str(self.root),
                "--task-id",
                "WS900",
                "--lease-id",
                lease_id,
                *self.owner_flags(claim),
                "--key",
                "external-write",
                "--kind",
                "deployment",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{prepared}")
        lease_path = state_dir / "lease.json"
        lease = json.loads(lease_path.read_text(encoding="utf-8"))
        lease["issued_at"] = continuation._iso(
            continuation._now() - timedelta(minutes=60)
        )
        lease["last_heartbeat_at"] = continuation._iso(
            continuation._now() - timedelta(minutes=31)
        )
        continuation._write_json(lease_path, lease)

        code, reconciled, stderr = self.run_json(
            [
                "continuation",
                "reconcile",
                str(self.root),
                "--task-id",
                "WS900",
                "--owner-ended",
                "--evidence-ref",
                "scheduler:runner-a-ended",
                "--reason",
                "Runner ended but external effect outcome is unresolved.",
                "--record",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{reconciled}")
        self.assertFalse(reconciled["eligible_for_recover"])
        self.assertIn("unresolved_effects", reconciled["reasons"])

        code, denied, _ = self.run_json(
            [
                "continuation",
                "recover",
                str(self.root),
                "--task-id",
                "WS900",
                "--reconcile-id",
                str(reconciled["receipt"]["receipt_id"]),
                "--runner-id",
                "runner-b",
            ]
        )
        self.assertEqual(3, code)
        self.assertEqual("recovery_not_authorized", denied["error_code"])

    def test_ws009_ownerless_terminal_evidence_cannot_close_prepared_effect_without_old_fence(
        self,
    ) -> None:
        """Freeze the WS086-class externally proven effect reconciliation deadlock."""
        init = self.init_task("WS910")
        state_dir = Path(str(init["state_dir"]))
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS910",
                "--runner-id",
                "expired-effect-owner",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        lease_id = str(claim["lease"]["lease_id"])
        code, prepared, stderr = self.run_json(
            [
                "continuation",
                "effect",
                "prepare",
                str(self.root),
                "--task-id",
                "WS910",
                "--lease-id",
                lease_id,
                *self.owner_flags(claim),
                "--key",
                "campaign-q03",
                "--kind",
                "runtime-campaign",
                "--external-id",
                "runtime-job-q03-v11",
                "--evidence-ref",
                "runtime:submission-q03-v11",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{prepared}")
        self.assertEqual("prepared", prepared["effect"]["status"])

        lease_path = state_dir / "lease.json"
        lease = json.loads(lease_path.read_text(encoding="utf-8"))
        now = continuation._now()
        lease["issued_at"] = continuation._iso(now - timedelta(minutes=240))
        lease["last_renew_at"] = continuation._iso(now - timedelta(minutes=240))
        lease["last_heartbeat_at"] = continuation._iso(now - timedelta(minutes=60))
        lease["expires_at"] = continuation._iso(now - timedelta(minutes=1))
        continuation._write_json(lease_path, lease)

        code, rejected_update, _ = self.run_json(
            [
                "continuation",
                "effect",
                "update",
                str(self.root),
                "--task-id",
                "WS910",
                "--lease-id",
                lease_id,
                *self.owner_flags(claim),
                "--key",
                "campaign-q03",
                "--status",
                "completed",
                "--milestone",
                "collected",
                "--evidence-ref",
                "runtime:60-of-60-collected",
            ]
        )
        self.assertEqual(3, code)
        self.assertEqual("lease_not_active", rejected_update["error_code"])

        code, reconciled, stderr = self.run_json(
            [
                "continuation",
                "reconcile",
                str(self.root),
                "--task-id",
                "WS910",
                "--owner-ended",
                "--evidence-ref",
                "runtime:60-of-60-collected",
                "--reason",
                "Runtime authority proves the deterministic job completed and was collected.",
                "--record",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{reconciled}")
        self.assertEqual("blocked", reconciled["decision"])
        self.assertFalse(reconciled["eligible_for_recover"])
        self.assertIn("unresolved_effects", reconciled["reasons"])
        self.assertEqual("expired", reconciled["observation"]["lease_state"])
        self.assertEqual(
            ["campaign-q03"],
            reconciled["observation"]["effect_summary"]["unresolved"],
        )
        self.assertEqual(
            ["runtime:60-of-60-collected"],
            reconciled["evidence_refs"],
        )

        code, denied, _ = self.run_json(
            [
                "continuation",
                "recover",
                str(self.root),
                "--task-id",
                "WS910",
                "--reconcile-id",
                str(reconciled["receipt"]["receipt_id"]),
                "--runner-id",
                "new-effect-owner",
            ]
        )
        self.assertEqual(3, code)
        self.assertEqual("recovery_not_authorized", denied["error_code"])

    def test_ws009_ownerless_terminal_effect_reconciliation_allows_recovery_without_replay(
        self,
    ) -> None:
        """An expired owner may reconcile one existing effect from authoritative terminal evidence."""
        init = self.init_task("WS914")
        state_dir = Path(str(init["state_dir"]))
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS914",
                "--runner-id",
                "expired-effect-owner",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        lease_id = str(claim["lease"]["lease_id"])
        owner = ["--lease-id", lease_id, *self.owner_flags(claim)]
        code, prepared, stderr = self.run_json(
            [
                "continuation",
                "effect",
                "prepare",
                str(self.root),
                "--task-id",
                "WS914",
                *owner,
                "--key",
                "campaign-q03",
                "--kind",
                "runtime-campaign",
                "--external-id",
                "runtime-job-q03-v11",
                "--evidence-ref",
                "runtime:submission-q03-v11",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{prepared}")

        lease_path = state_dir / "lease.json"
        lease = json.loads(lease_path.read_text(encoding="utf-8"))
        now = continuation._now()
        lease["issued_at"] = continuation._iso(now - timedelta(minutes=240))
        lease["last_renew_at"] = continuation._iso(now - timedelta(minutes=240))
        lease["last_heartbeat_at"] = continuation._iso(now - timedelta(minutes=60))
        lease["expires_at"] = continuation._iso(now - timedelta(minutes=1))
        continuation._write_json(lease_path, lease)

        code, reconciled, stderr = self.run_json(
            [
                "continuation",
                "reconcile",
                str(self.root),
                "--task-id",
                "WS914",
                "--owner-ended",
                "--evidence-ref",
                "scheduler:expired-effect-owner-ended",
                "--effect-key",
                "campaign-q03",
                "--effect-terminal-status",
                "completed",
                "--effect-external-id",
                "runtime-job-q03-v11",
                "--effect-milestone",
                "collected",
                "--effect-evidence-ref",
                "runtime:60-of-60-collected",
                "--reason",
                "Runtime authority proves the existing deterministic job completed and was collected.",
                "--record",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{reconciled}")
        self.assertEqual("eligible", reconciled["decision"])
        self.assertTrue(reconciled["eligible_for_recover"])
        self.assertEqual(
            ["campaign-q03"],
            reconciled["observation"]["effect_summary"]["unresolved"],
        )
        self.assertEqual(1, len(reconciled["effect_reconciliations"]))
        effect_assertion = reconciled["effect_reconciliations"][0]
        self.assertEqual("prepared", effect_assertion["observed_status"])
        self.assertEqual("completed", effect_assertion["terminal_status"])
        self.assertEqual("runtime-job-q03-v11", effect_assertion["external_id"])

        code, before_recover, stderr = self.run_json(
            [
                "continuation",
                "effect",
                "list",
                str(self.root),
                "--task-id",
                "WS914",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{before_recover}")
        self.assertEqual("prepared", before_recover["effects"][0]["status"])

        code, recovered, stderr = self.run_json(
            [
                "continuation",
                "recover",
                str(self.root),
                "--task-id",
                "WS914",
                "--reconcile-id",
                str(reconciled["receipt"]["receipt_id"]),
                "--runner-id",
                "new-effect-owner",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{recovered}")
        self.assertEqual(["campaign-q03"], recovered["recovery"]["effect_reconciliations"])

        code, after_recover, stderr = self.run_json(
            [
                "continuation",
                "effect",
                "list",
                str(self.root),
                "--task-id",
                "WS914",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{after_recover}")
        effect = after_recover["effects"][0]
        self.assertEqual("completed", effect["status"])
        self.assertEqual("collected", effect["milestone"])
        self.assertIn("runtime:60-of-60-collected", effect["evidence_refs"])
        self.assertIn(
            f"reconcile:{reconciled['receipt']['receipt_id']}",
            effect["evidence_refs"],
        )
        self.assertEqual([], after_recover["summary"]["unresolved"])

    def test_ws009_ownerless_reconcile_accepts_multiple_terminal_effects_in_one_receipt(
        self,
    ) -> None:
        """One stale generation may reconcile every externally terminal effect atomically."""
        init = self.init_task("WS924")
        state_dir = Path(str(init["state_dir"]))
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS924",
                "--runner-id",
                "multi-effect-owner",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        owner = ["--lease-id", str(claim["lease"]["lease_id"]), *self.owner_flags(claim)]
        for key, external_id in (("local-release", "job:release-924"), ("pr-ci", "job:ci-924")):
            code, prepared, stderr = self.run_json(
                [
                    "continuation",
                    "effect",
                    "prepare",
                    str(self.root),
                    "--task-id",
                    "WS924",
                    *owner,
                    "--key",
                    key,
                    "--kind",
                    "external-job",
                    "--external-id",
                    external_id,
                ]
            )
            self.assertEqual(0, code, f"{stderr}\n{prepared}")

        lease_path = state_dir / "lease.json"
        lease = json.loads(lease_path.read_text(encoding="utf-8"))
        now = continuation._now()
        lease["issued_at"] = continuation._iso(now - timedelta(minutes=240))
        lease["last_renew_at"] = continuation._iso(now - timedelta(minutes=240))
        lease["last_heartbeat_at"] = continuation._iso(now - timedelta(minutes=60))
        lease["expires_at"] = continuation._iso(now - timedelta(minutes=1))
        continuation._write_json(lease_path, lease)

        code, reconciled, stderr = self.run_json(
            [
                "continuation",
                "reconcile",
                str(self.root),
                "--task-id",
                "WS924",
                "--owner-ended",
                "--evidence-ref",
                "scheduler:multi-effect-owner-ended",
                "--effect-key",
                "local-release",
                "--effect-terminal-status",
                "failed",
                "--effect-external-id",
                "job:release-924",
                "--effect-milestone",
                "process-ended",
                "--effect-key",
                "pr-ci",
                "--effect-terminal-status",
                "failed",
                "--effect-external-id",
                "job:ci-924",
                "--effect-milestone",
                "ci-failed",
                "--effect-evidence-ref",
                "authority:both-jobs-terminal",
                "--reason",
                "Both durable jobs are externally proven terminal.",
                "--record",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{reconciled}")
        self.assertTrue(reconciled["eligible_for_recover"])
        self.assertEqual(
            ["local-release", "pr-ci"],
            [item["logical_key"] for item in reconciled["effect_reconciliations"]],
        )

        code, recovered, stderr = self.run_json(
            [
                "continuation",
                "recover",
                str(self.root),
                "--task-id",
                "WS924",
                "--reconcile-id",
                str(reconciled["receipt"]["receipt_id"]),
                "--runner-id",
                "multi-effect-replacement",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{recovered}")
        self.assertEqual(
            ["local-release", "pr-ci"],
            recovered["recovery"]["effect_reconciliations"],
        )

    def test_ws009_ownerless_effect_reconciliation_accepts_matching_forfeiture_challenge(
        self,
    ) -> None:
        """A timed-out generation-bound challenge can replace an explicit owner-ended assertion."""
        init = self.init_task("WS917")
        state_dir = Path(str(init["state_dir"]))
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS917",
                "--runner-id",
                "effect-owner",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        owner = ["--lease-id", str(claim["lease"]["lease_id"]), *self.owner_flags(claim)]
        code, prepared, stderr = self.run_json(
            [
                "continuation",
                "effect",
                "prepare",
                str(self.root),
                "--task-id",
                "WS917",
                *owner,
                "--key",
                "campaign-q03",
                "--kind",
                "runtime-campaign",
                "--external-id",
                "runtime-job-q03-v11",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{prepared}")
        code, attempt, stderr = self.run_json(
            [
                "continuation",
                "coordination",
                "attempt",
                str(self.root),
                "--task-id",
                "WS917",
                "--runner-id",
                "effect-contender",
                "--objective-summary",
                "Recover the existing terminal external effect without replay.",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{attempt}")
        challenge_payload = self.open_challenge(attempt, task_id="WS917")
        challenge_id = str(challenge_payload["challenge"]["challenge_id"])
        coordination_path = state_dir / "coordination.json"
        coordination = continuation._read_json(coordination_path, label="coordination")
        coordination["challenges"][0]["opened_at"] = continuation._iso(
            continuation._now() - timedelta(minutes=2)
        )
        coordination["challenges"][0]["deadline_at"] = continuation._iso(
            continuation._now() - timedelta(minutes=1)
        )
        continuation._write_json(coordination_path, coordination)
        code, status, stderr = self.run_json(
            ["continuation", "coordination", "status", str(self.root), "--task-id", "WS917"]
        )
        self.assertEqual(0, code, f"{stderr}\n{status}")
        self.assertEqual([challenge_id], status["timed_out_challenge_ids"])

        code, reconciled, stderr = self.run_json(
            [
                "continuation",
                "reconcile",
                str(self.root),
                "--task-id",
                "WS917",
                "--effect-key",
                "campaign-q03",
                "--effect-terminal-status",
                "completed",
                "--effect-external-id",
                "runtime-job-q03-v11",
                "--effect-evidence-ref",
                "runtime:60-of-60-collected",
                "--reason",
                "The matching timed-out challenge forfeits old ownership; external authority proves terminal state.",
                "--record",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{reconciled}")
        self.assertTrue(reconciled["eligible_for_recover"])
        self.assertFalse(reconciled["assertions"]["owner_ended"])
        candidates = reconciled["observation"]["ownership_forfeiture_candidates"]
        self.assertEqual([challenge_id], [item["challenge_id"] for item in candidates])
        self.assertEqual("campaign-q03", reconciled["effect_reconciliations"][0]["logical_key"])

    def test_ws009_ownerless_prepared_effect_can_fail_when_submit_is_proven_not_started(
        self,
    ) -> None:
        """A write-ahead prepare may be abandoned only with explicit no-start evidence."""
        init = self.init_task("WS919")
        state_dir = Path(str(init["state_dir"]))
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS919",
                "--runner-id",
                "expired-prepare-owner",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        owner = ["--lease-id", str(claim["lease"]["lease_id"]), *self.owner_flags(claim)]
        code, prepared, stderr = self.run_json(
            [
                "continuation",
                "effect",
                "prepare",
                str(self.root),
                "--task-id",
                "WS919",
                *owner,
                "--key",
                "github-pr-validation",
                "--kind",
                "github-pr-validation",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{prepared}")
        self.assertIsNone(prepared["effect"]["external_id"])

        lease_path = state_dir / "lease.json"
        lease = json.loads(lease_path.read_text(encoding="utf-8"))
        now = continuation._now()
        lease["issued_at"] = continuation._iso(now - timedelta(minutes=240))
        lease["last_renew_at"] = continuation._iso(now - timedelta(minutes=240))
        lease["last_heartbeat_at"] = continuation._iso(now - timedelta(minutes=60))
        lease["expires_at"] = continuation._iso(now - timedelta(minutes=1))
        continuation._write_json(lease_path, lease)

        code, reconciled, stderr = self.run_json(
            [
                "continuation",
                "reconcile",
                str(self.root),
                "--task-id",
                "WS919",
                "--owner-ended",
                "--evidence-ref",
                "scheduler:expired-owner-ended",
                "--effect-key",
                "github-pr-validation",
                "--effect-terminal-status",
                "failed",
                "--effect-not-started",
                "--effect-milestone",
                "submit-not-started",
                "--effect-evidence-ref",
                "github:remote-pr-ref-absent",
                "--reason",
                "Remote authority proves the prepared PR submission never acquired an external identity.",
                "--record",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{reconciled}")
        self.assertTrue(reconciled["eligible_for_recover"])
        assertion = reconciled["effect_reconciliations"][0]
        self.assertTrue(assertion["not_started"])
        self.assertIsNone(assertion["external_id"])
        self.assertEqual("prepared", assertion["observed_status"])
        self.assertEqual("failed", assertion["terminal_status"])

        code, recovered, stderr = self.run_json(
            [
                "continuation",
                "recover",
                str(self.root),
                "--task-id",
                "WS919",
                "--reconcile-id",
                str(reconciled["receipt"]["receipt_id"]),
                "--runner-id",
                "replacement-owner",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{recovered}")
        code, effects, stderr = self.run_json(
            ["continuation", "effect", "list", str(self.root), "--task-id", "WS919"]
        )
        self.assertEqual(0, code, f"{stderr}\n{effects}")
        effect = effects["effects"][0]
        self.assertEqual("failed", effect["status"])
        self.assertIsNone(effect["external_id"])
        self.assertEqual("submit-not-started", effect["milestone"])
        self.assertIn("github:remote-pr-ref-absent", effect["evidence_refs"])

    def test_ownerless_prepared_local_effects_can_reconcile_terminal_without_external_ids(
        self,
    ) -> None:
        """Durable local artifact evidence may close legacy prepared effects that never stored external ids."""
        init = self.init_task("WS925")
        state_dir = Path(str(init["state_dir"]))
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS925",
                "--runner-id",
                "legacy-local-owner",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        owner = ["--lease-id", str(claim["lease"]["lease_id"]), *self.owner_flags(claim)]
        for key in ("installed-writer-dogfood", "final-writer-semantic"):
            code, prepared, stderr = self.run_json(
                [
                    "continuation",
                    "effect",
                    "prepare",
                    str(self.root),
                    "--task-id",
                    "WS925",
                    *owner,
                    "--key",
                    key,
                    "--kind",
                    "local-writer-dogfood",
                ]
            )
            self.assertEqual(0, code, f"{stderr}\n{prepared}")
            self.assertIsNone(prepared["effect"]["external_id"])

        lease_path = state_dir / "lease.json"
        lease = json.loads(lease_path.read_text(encoding="utf-8"))
        now = continuation._now()
        lease["issued_at"] = continuation._iso(now - timedelta(minutes=240))
        lease["last_renew_at"] = continuation._iso(now - timedelta(minutes=240))
        lease["last_heartbeat_at"] = continuation._iso(now - timedelta(minutes=60))
        lease["expires_at"] = continuation._iso(now - timedelta(minutes=1))
        continuation._write_json(lease_path, lease)

        code, reconciled, stderr = self.run_json(
            [
                "continuation",
                "reconcile",
                str(self.root),
                "--task-id",
                "WS925",
                "--owner-ended",
                "--evidence-ref",
                "scheduler:legacy-owner-ended",
                "--effect-key",
                "installed-writer-dogfood",
                "--effect-terminal-status",
                "completed",
                "--effect-key",
                "final-writer-semantic",
                "--effect-terminal-status",
                "completed",
                "--effect-local-terminal",
                "--effect-milestone",
                "installed-contract-verified",
                "--effect-milestone",
                "final-semantic-verified",
                "--effect-evidence-ref",
                "artifact:installed-vs-dev-automation-contract",
                "--effect-evidence-ref",
                "artifact:final-installed-semantic",
                "--reason",
                "Durable local artifacts prove both legacy prepared effects completed even though the old runner never stored external ids.",
                "--record",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{reconciled}")
        self.assertTrue(reconciled["eligible_for_recover"], reconciled)
        self.assertEqual(2, len(reconciled["effect_reconciliations"]))
        for assertion in reconciled["effect_reconciliations"]:
            self.assertTrue(assertion["local_terminal"])
            self.assertIsNone(assertion["external_id"])
            self.assertEqual("prepared", assertion["observed_status"])
            self.assertEqual("completed", assertion["terminal_status"])

        code, recovered, stderr = self.run_json(
            [
                "continuation",
                "recover",
                str(self.root),
                "--task-id",
                "WS925",
                "--reconcile-id",
                str(reconciled["receipt"]["receipt_id"]),
                "--runner-id",
                "replacement-owner",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{recovered}")
        code, effects, stderr = self.run_json(
            ["continuation", "effect", "list", str(self.root), "--task-id", "WS925"]
        )
        self.assertEqual(0, code, f"{stderr}\n{effects}")
        self.assertEqual([], effects["summary"]["unresolved"])
        self.assertEqual(
            {"installed-writer-dogfood", "final-writer-semantic"},
            {effect["logical_key"] for effect in effects["effects"] if effect["status"] == "completed"},
        )
        self.assertTrue(all(effect["external_id"] is None for effect in effects["effects"]))

    def test_local_terminal_reconciliation_remains_narrow_and_fail_closed(self) -> None:
        for task_id, external_id, current_status, expected_error in (
            ("WS926", "job-926", None, "effect_identity_conflict"),
            ("WS927", None, "unknown", "effect_local_terminal_status_invalid"),
        ):
            with self.subTest(task_id=task_id):
                init = self.init_task(task_id)
                state_dir = Path(str(init["state_dir"]))
                code, claim, stderr = self.run_json(
                    [
                        "continuation",
                        "claim",
                        str(self.root),
                        "--task-id",
                        task_id,
                        "--runner-id",
                        "legacy-local-owner",
                    ]
                )
                self.assertEqual(0, code, f"{stderr}\n{claim}")
                owner = ["--lease-id", str(claim["lease"]["lease_id"]), *self.owner_flags(claim)]
                prepare_args = [
                    "continuation",
                    "effect",
                    "prepare",
                    str(self.root),
                    "--task-id",
                    task_id,
                    *owner,
                    "--key",
                    "effect-under-test",
                    "--kind",
                    "local-writer-dogfood",
                ]
                if external_id is not None:
                    prepare_args.extend(["--external-id", external_id])
                code, prepared, stderr = self.run_json(prepare_args)
                self.assertEqual(0, code, f"{stderr}\n{prepared}")
                if current_status is not None:
                    code, updated, stderr = self.run_json(
                        [
                            "continuation",
                            "effect",
                            "update",
                            str(self.root),
                            "--task-id",
                            task_id,
                            *owner,
                            "--key",
                            "effect-under-test",
                            "--status",
                            current_status,
                        ]
                    )
                    self.assertEqual(0, code, f"{stderr}\n{updated}")

                lease_path = state_dir / "lease.json"
                lease = json.loads(lease_path.read_text(encoding="utf-8"))
                now = continuation._now()
                lease["issued_at"] = continuation._iso(now - timedelta(minutes=240))
                lease["last_renew_at"] = continuation._iso(now - timedelta(minutes=240))
                lease["last_heartbeat_at"] = continuation._iso(now - timedelta(minutes=60))
                lease["expires_at"] = continuation._iso(now - timedelta(minutes=1))
                continuation._write_json(lease_path, lease)

                code, rejected, _ = self.run_json(
                    [
                        "continuation",
                        "reconcile",
                        str(self.root),
                        "--task-id",
                        task_id,
                        "--owner-ended",
                        "--evidence-ref",
                        "scheduler:owner-ended",
                        "--effect-key",
                        "effect-under-test",
                        "--effect-terminal-status",
                        "completed",
                        "--effect-local-terminal",
                        "--effect-evidence-ref",
                        "artifact:durable-local-output",
                    ]
                )
                self.assertEqual(2, code)
                self.assertEqual(expected_error, rejected["error_code"])

        init = self.init_task("WS929")
        state_dir = Path(str(init["state_dir"]))
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS929",
                "--runner-id",
                "active-local-owner",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        owner = ["--lease-id", str(claim["lease"]["lease_id"]), *self.owner_flags(claim)]
        code, prepared, stderr = self.run_json(
            [
                "continuation",
                "effect",
                "prepare",
                str(self.root),
                "--task-id",
                "WS929",
                *owner,
                "--key",
                "active-local-effect",
                "--kind",
                "writer-dogfood",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{prepared}")
        code, updated, stderr = self.run_json(
            [
                "continuation",
                "effect",
                "update",
                str(self.root),
                "--task-id",
                "WS929",
                *owner,
                "--key",
                "active-local-effect",
                "--status",
                "active",
                "--milestone",
                "local-output-written",
                "--evidence-ref",
                "writer:revision-929",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{updated}")

        lease_path = state_dir / "lease.json"
        lease = json.loads(lease_path.read_text(encoding="utf-8"))
        now = continuation._now()
        lease["issued_at"] = continuation._iso(now - timedelta(minutes=240))
        lease["last_renew_at"] = continuation._iso(now - timedelta(minutes=240))
        lease["last_heartbeat_at"] = continuation._iso(now - timedelta(minutes=60))
        lease["expires_at"] = continuation._iso(now - timedelta(minutes=1))
        continuation._write_json(lease_path, lease)

        code, reconciled, stderr = self.run_json(
            [
                "continuation",
                "reconcile",
                str(self.root),
                "--task-id",
                "WS929",
                "--owner-ended",
                "--evidence-ref",
                "scheduler:owner-ended",
                "--effect-key",
                "active-local-effect",
                "--effect-terminal-status",
                "completed",
                "--effect-local-terminal",
                "--effect-milestone",
                "durable-local-output-verified",
                "--effect-evidence-ref",
                "writer:revision-929",
                "--reason",
                "The interrupted active effect is local deterministic work and durable runtime state proves completion.",
                "--record",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{reconciled}")
        self.assertTrue(reconciled["eligible_for_recover"], reconciled)
        self.assertEqual("active", reconciled["effect_reconciliations"][0]["observed_status"])
        self.assertTrue(reconciled["effect_reconciliations"][0]["local_terminal"])

        code, recovered, stderr = self.run_json(
            [
                "continuation",
                "recover",
                str(self.root),
                "--task-id",
                "WS929",
                "--reconcile-id",
                str(reconciled["receipt"]["receipt_id"]),
                "--runner-id",
                "replacement-owner",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{recovered}")
        code, effects, stderr = self.run_json(
            ["continuation", "effect", "list", str(self.root), "--task-id", "WS929"]
        )
        self.assertEqual(0, code, f"{stderr}\n{effects}")
        self.assertEqual([], effects["summary"]["unresolved"])
        completed = next(
            effect for effect in effects["effects"] if effect["logical_key"] == "active-local-effect"
        )
        self.assertEqual("completed", completed["status"])
        self.assertIsNone(completed["external_id"])

        self.init_task("WS928")
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS928",
                "--runner-id",
                "mode-conflict-owner",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        owner = ["--lease-id", str(claim["lease"]["lease_id"]), *self.owner_flags(claim)]
        code, prepared, stderr = self.run_json(
            [
                "continuation",
                "effect",
                "prepare",
                str(self.root),
                "--task-id",
                "WS928",
                *owner,
                "--key",
                "effect-under-test",
                "--kind",
                "local-writer-dogfood",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{prepared}")
        code, rejected, _ = self.run_json(
            [
                "continuation",
                "reconcile",
                str(self.root),
                "--task-id",
                "WS928",
                "--owner-ended",
                "--effect-key",
                "effect-under-test",
                "--effect-terminal-status",
                "failed",
                "--effect-not-started",
                "--effect-local-terminal",
                "--effect-evidence-ref",
                "artifact:conflicting-assertion",
            ]
        )
        self.assertEqual(2, code)
        self.assertEqual("effect_identity_conflict", rejected["error_code"])

    def test_ws009_effect_not_started_keeps_identity_and_terminal_claims_fail_closed(
        self,
    ) -> None:
        for task_id, external_id, current_status, terminal_status, expected_error in (
            ("WS920", "job-920", None, "failed", "effect_identity_conflict"),
            ("WS921", None, None, "completed", "effect_not_started_status_invalid"),
            ("WS922", None, "active", "failed", "effect_not_started_status_invalid"),
        ):
            with self.subTest(task_id=task_id):
                init = self.init_task(task_id)
                state_dir = Path(str(init["state_dir"]))
                code, claim, stderr = self.run_json(
                    [
                        "continuation",
                        "claim",
                        str(self.root),
                        "--task-id",
                        task_id,
                        "--runner-id",
                        "expired-prepare-owner",
                    ]
                )
                self.assertEqual(0, code, f"{stderr}\n{claim}")
                owner = ["--lease-id", str(claim["lease"]["lease_id"]), *self.owner_flags(claim)]
                prepare_args = [
                    "continuation",
                    "effect",
                    "prepare",
                    str(self.root),
                    "--task-id",
                    task_id,
                    *owner,
                    "--key",
                    "effect-under-test",
                    "--kind",
                    "external-job",
                ]
                if external_id is not None:
                    prepare_args.extend(["--external-id", external_id])
                code, prepared, stderr = self.run_json(prepare_args)
                self.assertEqual(0, code, f"{stderr}\n{prepared}")
                if current_status is not None:
                    code, updated, stderr = self.run_json(
                        [
                            "continuation",
                            "effect",
                            "update",
                            str(self.root),
                            "--task-id",
                            task_id,
                            *owner,
                            "--key",
                            "effect-under-test",
                            "--status",
                            current_status,
                        ]
                    )
                    self.assertEqual(0, code, f"{stderr}\n{updated}")

                lease_path = state_dir / "lease.json"
                lease = json.loads(lease_path.read_text(encoding="utf-8"))
                now = continuation._now()
                lease["issued_at"] = continuation._iso(now - timedelta(minutes=240))
                lease["last_renew_at"] = continuation._iso(now - timedelta(minutes=240))
                lease["last_heartbeat_at"] = continuation._iso(now - timedelta(minutes=60))
                lease["expires_at"] = continuation._iso(now - timedelta(minutes=1))
                continuation._write_json(lease_path, lease)

                code, rejected, _ = self.run_json(
                    [
                        "continuation",
                        "reconcile",
                        str(self.root),
                        "--task-id",
                        task_id,
                        "--owner-ended",
                        "--evidence-ref",
                        "scheduler:owner-ended",
                        "--effect-key",
                        "effect-under-test",
                        "--effect-terminal-status",
                        terminal_status,
                        "--effect-not-started",
                        "--effect-evidence-ref",
                        "authority:submit-not-started",
                    ]
                )
                self.assertEqual(2, code)
                self.assertEqual(expected_error, rejected["error_code"])

    def test_ws009_ownerless_effect_reconciliation_rejects_external_identity_mismatch(
        self,
    ) -> None:
        init = self.init_task("WS915")
        state_dir = Path(str(init["state_dir"]))
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS915",
                "--runner-id",
                "expired-effect-owner",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        owner = ["--lease-id", str(claim["lease"]["lease_id"]), *self.owner_flags(claim)]
        code, prepared, stderr = self.run_json(
            [
                "continuation",
                "effect",
                "prepare",
                str(self.root),
                "--task-id",
                "WS915",
                *owner,
                "--key",
                "campaign-q03",
                "--kind",
                "runtime-campaign",
                "--external-id",
                "runtime-job-q03-v11",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{prepared}")
        lease_path = state_dir / "lease.json"
        lease = json.loads(lease_path.read_text(encoding="utf-8"))
        now = continuation._now()
        lease["issued_at"] = continuation._iso(now - timedelta(minutes=240))
        lease["last_renew_at"] = continuation._iso(now - timedelta(minutes=240))
        lease["last_heartbeat_at"] = continuation._iso(now - timedelta(minutes=60))
        lease["expires_at"] = continuation._iso(now - timedelta(minutes=1))
        continuation._write_json(lease_path, lease)

        code, rejected, _ = self.run_json(
            [
                "continuation",
                "reconcile",
                str(self.root),
                "--task-id",
                "WS915",
                "--owner-ended",
                "--evidence-ref",
                "scheduler:expired-effect-owner-ended",
                "--effect-key",
                "campaign-q03",
                "--effect-terminal-status",
                "completed",
                "--effect-external-id",
                "runtime-job-q03-v12",
                "--effect-evidence-ref",
                "runtime:60-of-60-collected",
                "--reason",
                "Mismatched runtime identity must not be accepted.",
                "--record",
            ]
        )
        self.assertEqual(2, code)
        self.assertEqual("effect_identity_conflict", rejected["error_code"])

    def test_ws009_ownerless_effect_reconciliation_receipt_fails_closed_on_effect_drift(
        self,
    ) -> None:
        init = self.init_task("WS916")
        state_dir = Path(str(init["state_dir"]))
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS916",
                "--runner-id",
                "expired-effect-owner",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        owner = ["--lease-id", str(claim["lease"]["lease_id"]), *self.owner_flags(claim)]
        code, prepared, stderr = self.run_json(
            [
                "continuation",
                "effect",
                "prepare",
                str(self.root),
                "--task-id",
                "WS916",
                *owner,
                "--key",
                "campaign-q03",
                "--kind",
                "runtime-campaign",
                "--external-id",
                "runtime-job-q03-v11",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{prepared}")
        lease_path = state_dir / "lease.json"
        lease = json.loads(lease_path.read_text(encoding="utf-8"))
        now = continuation._now()
        lease["issued_at"] = continuation._iso(now - timedelta(minutes=240))
        lease["last_renew_at"] = continuation._iso(now - timedelta(minutes=240))
        lease["last_heartbeat_at"] = continuation._iso(now - timedelta(minutes=60))
        lease["expires_at"] = continuation._iso(now - timedelta(minutes=1))
        continuation._write_json(lease_path, lease)

        code, reconciled, stderr = self.run_json(
            [
                "continuation",
                "reconcile",
                str(self.root),
                "--task-id",
                "WS916",
                "--owner-ended",
                "--evidence-ref",
                "scheduler:expired-effect-owner-ended",
                "--effect-key",
                "campaign-q03",
                "--effect-terminal-status",
                "completed",
                "--effect-external-id",
                "runtime-job-q03-v11",
                "--effect-evidence-ref",
                "runtime:60-of-60-collected",
                "--reason",
                "Record a terminal observation that must stay bound to the observed effect digest.",
                "--record",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{reconciled}")
        effects_path = state_dir / "effects.json"
        effects = json.loads(effects_path.read_text(encoding="utf-8"))
        effects["effects"][0]["milestone"] = "observation-drifted"
        continuation._write_json(effects_path, effects)

        code, denied, _ = self.run_json(
            [
                "continuation",
                "recover",
                str(self.root),
                "--task-id",
                "WS916",
                "--reconcile-id",
                str(reconciled["receipt"]["receipt_id"]),
                "--runner-id",
                "new-effect-owner",
            ]
        )
        self.assertEqual(3, code)
        self.assertEqual("reconciliation_stale", denied["error_code"])

    def test_ws009_unresolved_durable_physical_writer_identity_blocks_recovery(self) -> None:
        """A known long-lived writer identity must stay unresolved until authority proves terminal."""
        init = self.init_task("WS911")
        state_dir = Path(str(init["state_dir"]))
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS911",
                "--runner-id",
                "physical-writer-owner",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        lease_id = str(claim["lease"]["lease_id"])
        owner = ["--lease-id", lease_id, *self.owner_flags(claim)]

        code, intent, stderr = self.run_json(
            [
                "continuation",
                "workspace",
                "intent",
                str(self.root),
                "--task-id",
                "WS911",
                *owner,
                "--path",
                "writer-output.txt",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{intent}")
        code, prepared, stderr = self.run_json(
            [
                "continuation",
                "effect",
                "prepare",
                str(self.root),
                "--task-id",
                "WS911",
                *owner,
                "--key",
                "physical-writer:job-001",
                "--kind",
                "long-lived-local-writer",
                "--external-id",
                "job-001",
                "--evidence-ref",
                "writer:job-001-started",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{prepared}")
        code, active, stderr = self.run_json(
            [
                "continuation",
                "effect",
                "update",
                str(self.root),
                "--task-id",
                "WS911",
                *owner,
                "--key",
                "physical-writer:job-001",
                "--status",
                "active",
                "--milestone",
                "writing",
                "--evidence-ref",
                "writer:job-001-running",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{active}")
        (self.root / "writer-output.txt").write_text("writer still active\n", encoding="utf-8")

        lease_path = state_dir / "lease.json"
        lease = json.loads(lease_path.read_text(encoding="utf-8"))
        now = continuation._now()
        lease["issued_at"] = continuation._iso(now - timedelta(minutes=240))
        lease["last_renew_at"] = continuation._iso(now - timedelta(minutes=240))
        lease["last_heartbeat_at"] = continuation._iso(now - timedelta(minutes=60))
        lease["expires_at"] = continuation._iso(now - timedelta(minutes=1))
        continuation._write_json(lease_path, lease)

        code, reconciled, stderr = self.run_json(
            [
                "continuation",
                "reconcile",
                str(self.root),
                "--task-id",
                "WS911",
                "--owner-ended",
                "--evidence-ref",
                "scheduler:old-owner-ended",
                "--reason",
                "The logical owner ended, but the durable physical-writer identity is not terminal.",
                "--record",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{reconciled}")
        self.assertEqual("blocked", reconciled["decision"])
        self.assertFalse(reconciled["eligible_for_recover"])
        self.assertIn("unresolved_effects", reconciled["reasons"])
        self.assertEqual(
            ["physical-writer:job-001"],
            reconciled["observation"]["effect_summary"]["unresolved"],
        )

        code, denied, _ = self.run_json(
            [
                "continuation",
                "recover",
                str(self.root),
                "--task-id",
                "WS911",
                "--reconcile-id",
                str(reconciled["receipt"]["receipt_id"]),
                "--runner-id",
                "physical-writer-new-owner",
            ]
        )
        self.assertEqual(3, code)
        self.assertEqual("recovery_not_authorized", denied["error_code"])

    def test_ws009_terminal_durable_physical_writer_identity_permits_recovery(self) -> None:
        """A terminal durable writer identity may hand attributable output to the next generation."""
        init = self.init_task("WS912")
        state_dir = Path(str(init["state_dir"]))
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS912",
                "--runner-id",
                "physical-writer-owner",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        lease_id = str(claim["lease"]["lease_id"])
        owner = ["--lease-id", lease_id, *self.owner_flags(claim)]

        code, intent, stderr = self.run_json(
            [
                "continuation",
                "workspace",
                "intent",
                str(self.root),
                "--task-id",
                "WS912",
                *owner,
                "--path",
                "writer-output.txt",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{intent}")
        code, prepared, stderr = self.run_json(
            [
                "continuation",
                "effect",
                "prepare",
                str(self.root),
                "--task-id",
                "WS912",
                *owner,
                "--key",
                "physical-writer:job-002",
                "--kind",
                "long-lived-local-writer",
                "--external-id",
                "job-002",
                "--evidence-ref",
                "writer:job-002-started",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{prepared}")
        (self.root / "writer-output.txt").write_text("final writer output\n", encoding="utf-8")
        code, completed, stderr = self.run_json(
            [
                "continuation",
                "effect",
                "update",
                str(self.root),
                "--task-id",
                "WS912",
                *owner,
                "--key",
                "physical-writer:job-002",
                "--status",
                "completed",
                "--milestone",
                "writer-terminal",
                "--evidence-ref",
                "writer:job-002-terminal",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{completed}")

        lease_path = state_dir / "lease.json"
        lease = json.loads(lease_path.read_text(encoding="utf-8"))
        now = continuation._now()
        lease["issued_at"] = continuation._iso(now - timedelta(minutes=240))
        lease["last_renew_at"] = continuation._iso(now - timedelta(minutes=240))
        lease["last_heartbeat_at"] = continuation._iso(now - timedelta(minutes=60))
        lease["expires_at"] = continuation._iso(now - timedelta(minutes=1))
        continuation._write_json(lease_path, lease)

        code, reconciled, stderr = self.run_json(
            [
                "continuation",
                "reconcile",
                str(self.root),
                "--task-id",
                "WS912",
                "--owner-ended",
                "--evidence-ref",
                "writer:job-002-terminal",
                "--reason",
                "The old owner ended and the durable physical writer is authoritatively terminal.",
                "--record",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{reconciled}")
        self.assertEqual("eligible", reconciled["decision"])
        self.assertTrue(reconciled["eligible_for_recover"])
        self.assertEqual(
            ["physical-writer:job-002"],
            reconciled["observation"]["effect_summary"]["terminal"],
        )

        code, recovered, stderr = self.run_json(
            [
                "continuation",
                "recover",
                str(self.root),
                "--task-id",
                "WS912",
                "--reconcile-id",
                str(reconciled["receipt"]["receipt_id"]),
                "--runner-id",
                "physical-writer-new-owner",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{recovered}")
        self.assertGreater(int(recovered["generation"]), int(claim["generation"]))
        self.assertEqual(["writer-output.txt"], recovered["workspace"]["task_owned_paths"])
        self.assertFalse(recovered["workspace"]["has_conflicts"])

    def test_ws009_characterizes_unidentified_old_writer_as_indistinguishable_after_recovery(
        self,
    ) -> None:
        """Freeze P0-A: a writer bypassing durable identity can still mutate inherited intent after recovery."""
        init = self.init_task("WS913")
        state_dir = Path(str(init["state_dir"]))
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS913",
                "--runner-id",
                "old-logical-owner",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        lease_id = str(claim["lease"]["lease_id"])
        code, intent, stderr = self.run_json(
            [
                "continuation",
                "workspace",
                "intent",
                str(self.root),
                "--task-id",
                "WS913",
                "--lease-id",
                lease_id,
                *self.owner_flags(claim),
                "--path",
                "writer-output.txt",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{intent}")
        (self.root / "writer-output.txt").write_text("old generation initial output\n", encoding="utf-8")

        lease_path = state_dir / "lease.json"
        lease = json.loads(lease_path.read_text(encoding="utf-8"))
        now = continuation._now()
        lease["issued_at"] = continuation._iso(now - timedelta(minutes=240))
        lease["last_renew_at"] = continuation._iso(now - timedelta(minutes=240))
        lease["last_heartbeat_at"] = continuation._iso(now - timedelta(minutes=60))
        lease["expires_at"] = continuation._iso(now - timedelta(minutes=1))
        continuation._write_json(lease_path, lease)

        code, reconciled, stderr = self.run_json(
            [
                "continuation",
                "reconcile",
                str(self.root),
                "--task-id",
                "WS913",
                "--owner-ended",
                "--evidence-ref",
                "scheduler:old-logical-owner-ended",
                "--reason",
                "The logical owner ended; no durable physical-writer identity was registered.",
                "--record",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{reconciled}")
        self.assertTrue(reconciled["eligible_for_recover"], reconciled)
        self.assertEqual([], reconciled["observation"]["effect_summary"]["unresolved"])

        code, recovered, stderr = self.run_json(
            [
                "continuation",
                "recover",
                str(self.root),
                "--task-id",
                "WS913",
                "--reconcile-id",
                str(reconciled["receipt"]["receipt_id"]),
                "--runner-id",
                "new-logical-owner",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{recovered}")

        # Failure injection: an old detached physical writer bypasses ACF after
        # generation N+1 owns the same logical path.  The current workspace
        # classifier only sees the inherited write intent and therefore cannot
        # attribute these bytes to generation N versus N+1.
        (self.root / "writer-output.txt").write_text(
            "late write from old detached physical writer\n",
            encoding="utf-8",
        )
        code, refreshed, stderr = self.run_json(
            [
                "continuation",
                "workspace",
                "refresh",
                str(self.root),
                "--task-id",
                "WS913",
                "--lease-id",
                str(recovered["lease"]["lease_id"]),
                *self.owner_flags(recovered),
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{refreshed}")
        self.assertFalse(refreshed["workspace"]["has_conflicts"])
        self.assertEqual(["writer-output.txt"], refreshed["workspace"]["task_owned_paths"])
        self.assertEqual(["writer-output.txt"], refreshed["workspace"]["write_intent_paths"])

    def test_legacy_unknown_owner_with_advanced_head_requires_explicit_head_acceptance(self) -> None:
        init = self.init_task()
        state_dir = Path(str(init["state_dir"]))
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "legacy-runner",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")

        control_path = state_dir / "control.json"
        control = json.loads(control_path.read_text(encoding="utf-8"))
        control.pop("generation", None)
        continuation._write_json(control_path, control)
        lease_path = state_dir / "lease.json"
        lease = json.loads(lease_path.read_text(encoding="utf-8"))
        for field in ("generation", "fence_token_hash", "last_heartbeat_at", "last_renew_at"):
            lease.pop(field, None)
        continuation._write_json(lease_path, lease)
        (state_dir / "rounds.json").unlink(missing_ok=True)
        (state_dir / "effects.json").unlink(missing_ok=True)

        (self.root / "recovered-work.txt").write_text("durable work before crash\n", encoding="utf-8")
        self._git("add", "recovered-work.txt")
        self._git("commit", "-m", "test: durable work before crash")
        current_head = self._git("rev-parse", "HEAD").stdout.strip()

        base_reconcile = [
            "continuation",
            "reconcile",
            str(self.root),
            "--task-id",
            "WS900",
            "--owner-ended",
            "--evidence-ref",
            "scheduler:legacy-runner-ended",
        ]
        code, blocked, stderr = self.run_json(base_reconcile)
        self.assertEqual(0, code, f"{stderr}\n{blocked}")
        self.assertIn("head_change_unaccepted", blocked["reasons"])

        code, reconciled, stderr = self.run_json(
            [
                *base_reconcile,
                "--accept-head",
                current_head,
                "--reason",
                "Operator verified the old runner ended and the advanced HEAD is the recovered durable checkpoint.",
                "--record",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{reconciled}")
        self.assertTrue(reconciled["eligible_for_recover"])
        self.assertEqual("legacy_unknown", reconciled["observation"]["liveness"])

        code, recovered, stderr = self.run_json(
            [
                "continuation",
                "recover",
                str(self.root),
                "--task-id",
                "WS900",
                "--reconcile-id",
                str(reconciled["receipt"]["receipt_id"]),
                "--runner-id",
                "runner-b",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{recovered}")
        self.assertEqual(1, recovered["generation"])
        self.assertEqual(current_head, recovered["lease"]["head"])
        self.assertEqual(lease["lease_id"], recovered["recovery"]["previous_lease_id"])
        self.assertIsNone(recovered["recovery"]["previous_generation"])

    def test_legacy_active_lease_without_fencing_metadata_remains_readable(self) -> None:
        init = self.init_task()
        state_dir = Path(str(init["state_dir"]))
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "legacy-runner",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")

        control_path = state_dir / "control.json"
        control = json.loads(control_path.read_text(encoding="utf-8"))
        control.pop("generation", None)
        continuation._write_json(control_path, control)

        lease_path = state_dir / "lease.json"
        lease = json.loads(lease_path.read_text(encoding="utf-8"))
        for field in ("generation", "fence_token_hash", "last_heartbeat_at", "last_renew_at"):
            lease.pop(field, None)
        continuation._write_json(lease_path, lease)
        (state_dir / "rounds.json").unlink(missing_ok=True)
        (state_dir / "effects.json").unlink(missing_ok=True)

        code, doctor, stderr = self.run_json(
            ["continuation", "doctor", str(self.root), "--task-id", "WS900"]
        )
        self.assertEqual(0, code, f"{stderr}\n{doctor}")
        self.assertEqual("legacy_unknown", doctor["lease"]["liveness"])
        self.assertEqual("absent", doctor["round_journal"]["state"])
        self.assertEqual("absent", doctor["effect_journal"]["state"])
        self.assertFalse(doctor["orphan_candidate"])
        self.assertFalse(doctor["can_claim"])

        code, renewed, stderr = self.run_json(
            [
                "continuation",
                "renew",
                str(self.root),
                "--task-id",
                "WS900",
                "--lease-id",
                str(lease["lease_id"]),
                *self.owner_flags(claim),
            ]
        )
        self.assertEqual(3, code, f"{stderr}\n{renewed}")
        self.assertEqual("fence_generation_mismatch", renewed["error_code"])

        code, doctor_after_renew, stderr = self.run_json(
            ["continuation", "doctor", str(self.root), "--task-id", "WS900"]
        )
        self.assertEqual(0, code, f"{stderr}\n{doctor_after_renew}")
        self.assertEqual("legacy_unknown", doctor_after_renew["lease"]["liveness"])

    def test_active_lease_with_stale_heartbeat_is_exposed_as_orphan_candidate(self) -> None:
        """WS086 regression: TTL-active must not be treated as proof of runner liveness."""
        init = self.init_task()
        state_dir = Path(str(init["state_dir"]))
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "runner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        lease_path = state_dir / "lease.json"
        lease = json.loads(lease_path.read_text(encoding="utf-8"))
        lease["generation"] = 1
        lease["last_heartbeat_at"] = continuation._iso(
            continuation._now() - timedelta(minutes=31)
        )
        lease["issued_at"] = continuation._iso(
            continuation._now() - timedelta(minutes=60)
        )
        lease["expires_at"] = continuation._iso(
            continuation._now() + timedelta(minutes=60)
        )
        continuation._write_json(lease_path, lease)

        code, doctor, stderr = self.run_json(
            ["continuation", "doctor", str(self.root), "--task-id", "WS900"]
        )
        self.assertEqual(0, code, f"{stderr}\n{doctor}")
        self.assertFalse(doctor["can_claim"])
        self.assertTrue(doctor["orphan_candidate"])
        self.assertEqual("stale", doctor["lease"]["liveness"])
        self.assertIn("orphan_candidate", doctor["blocked_reasons"])

    def test_expired_running_lease_with_advanced_head_requires_reconciliation(self) -> None:
        init = self.init_task()
        state_dir = Path(str(init["state_dir"]))
        code, claim, _ = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "runner-a",
            ]
        )
        self.assertEqual(0, code, claim)
        lease_path = state_dir / "lease.json"
        lease = json.loads(lease_path.read_text(encoding="utf-8"))

        (self.root / "completed.txt").write_text("completed before crash\n", encoding="utf-8")
        self._git("add", "completed.txt")
        self._git("commit", "-m", "test: completed before crash")

        lease["issued_at"] = continuation._iso(continuation._now() - timedelta(minutes=20))
        lease["expires_at"] = continuation._iso(continuation._now() - timedelta(minutes=1))
        continuation._write_json(lease_path, lease)

        code, doctor, _ = self.run_json(
            ["continuation", "doctor", str(self.root), "--task-id", "WS900"]
        )
        self.assertEqual(0, code)
        self.assertFalse(doctor["recoverable_expired_round"])
        self.assertTrue(doctor["expired_round_head_changed"])
        self.assertFalse(doctor["can_claim"])
        self.assertIn("expired_round_head_changed", doctor["blocked_reasons"])

        code, blocked, _ = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "runner-b",
            ]
        )
        self.assertEqual(3, code)
        self.assertEqual("continuation_reconciliation_required", blocked["error_code"])
        self.assertEqual(lease["head"], blocked["details"]["lease_head"])
        self.assertEqual(self._git("rev-parse", "HEAD").stdout.strip(), blocked["details"]["current_head"])

    def test_prompt_is_local_first_and_state_conditioned(self) -> None:
        self.init_task()
        code, payload, stderr = self.run_json(
            [
                "continuation",
                "prompt",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "runner-b",
            ]
        )
        self.assertEqual(0, code, stderr)
        prompt = str(payload["prompt"])
        identity = payload["identity"]
        self.assertEqual("WS900", identity["task_id"])
        self.assertEqual(str(self.root), identity["workspace_root"])
        self.assertEqual("main", identity["branch"])
        self.assertIsNone(identity["workstream_id"])

        wrapper = payload["scheduler_wrapper_contract"]
        self.assertEqual("acf.continuation.scheduler_wrapper.v1", wrapper["schema_version"])
        self.assertEqual("acf continuation prompt", wrapper["generic_protocol_source"])
        self.assertTrue(wrapper["refresh_prompt_each_run"])
        self.assertEqual("sufficient_high_salience", wrapper["bootstrap_policy"])
        self.assertFalse(wrapper["copy_generic_state_machine"])
        self.assertEqual("writer", wrapper["wrapper_family"])
        self.assertEqual("maintenance_writer", wrapper["role"])
        self.assertEqual("execution_policy", wrapper["runtime_execution_policy_source"])
        self.assertEqual(
            "project_task_specific_constraints",
            wrapper["named_extension_slot"]["name"],
        )
        self.assertIn("write_scope_and_effect_safety", wrapper["p15_required_bootstrap_topics"])
        self.assertIn("semantic_stage", wrapper["execution_evidence_fields"])
        self.assertIn("problem", wrapper["execution_evidence_fields"])
        self.assertIn("plan_impact", wrapper["execution_evidence_fields"])
        self.assertIn("next_logic", wrapper["execution_evidence_fields"])
        self.assertIn("generation", wrapper["volatile_fields_not_static"])
        self.assertFalse(wrapper["checkpoint_commit_gate_are_stop"])
        self.assertEqual(
            [
                "exact_existing_workspace",
                "project_access_tool_mode",
                "stable_acf_upgrade_adaptation",
                "authority_refresh",
                "execute_generated_plan",
                "owner_liveness_disclosure",
                "project_constraints",
                "final_response_contract",
            ],
            wrapper["required_bootstrap_topics"],
        )

        automation_contract = payload["automation_prompt_execution_contract"]
        self.assertEqual("acf.automation.prompt-execution.v2", automation_contract["schema_version"])
        self.assertTrue(automation_contract["separation_required"])
        self.assertEqual(
            "writer_runtime_generated",
            automation_contract["writer_runtime_generated"]["role"],
        )
        self.assertEqual(
            ["writer_scheduler_wrapper", "writer_runtime_generated"],
            automation_contract["roles"],
        )
        self.assertNotIn("production_observer_scheduler_wrapper", automation_contract)
        self.assertNotIn("observer_semantic_review", automation_contract)
        self.assertNotIn("presentation_maintenance", automation_contract)
        dogfood = automation_contract["dogfood_acceptance"]
        self.assertNotIn("acf_observer", dogfood["task_families"])
        self.assertNotIn("presentation_lifecycle_cases", dogfood)
        self.assertNotIn("agent_first_cases", dogfood)

        policy = payload["execution_policy"]
        self.assertEqual("acf.continuation.execution_policy.v1", policy["schema_version"])
        self.assertEqual("goal_directed_continuous", policy["mode"])
        self.assertEqual("ownership_write_and_effect_risk_only", policy["bounded_scope"])
        self.assertTrue(policy["scheduler_wake_is_resume_only"])
        self.assertFalse(policy["protocol_is_sequential_checklist"])
        self.assertTrue(policy["agent_selects_work_scope"])
        self.assertTrue(policy["continue_while_safe_useful"])
        self.assertTrue(policy["mission_open_requires_active_alternative_search"])
        self.assertTrue(policy["blocked_lane_should_switch_to_safe_alternative"])
        self.assertEqual("unchanged_failed_action_only", policy["anti_busywork_scope"])
        self.assertTrue(policy["no_useful_work_end_requires_alternative_audit"])
        self.assertTrue(policy["prefer_mission_stage_over_microtask_fragmentation"])
        self.assertTrue(policy["checkpoint_requires_authority_refresh_and_continue"])
        self.assertTrue(policy["next_action_is_default_execution_plan"])
        self.assertFalse(policy["next_action_is_work_quota"])
        self.assertTrue(policy["next_action_requires_authority_refresh"])
        self.assertTrue(policy["next_action_may_be_superseded_by_newer_authority"])
        self.assertFalse(policy["checkpoint_is_stop"])
        self.assertFalse(policy["commit_is_stop"])
        self.assertFalse(policy["gate_completion_is_stop"])
        self.assertTrue(policy["final_response_is_terminal"])
        self.assertTrue(policy["final_response_requires_session_end_reason"])
        self.assertTrue(policy["session_end_requires_no_safe_useful_work"])
        self.assertTrue(policy["claim_requires_present_safe_useful_work"])
        self.assertFalse(policy["control_plane_activity_satisfies_wait_condition"])
        self.assertTrue(policy["no_useful_work_may_end_wake_without_claim"])
        self.assertFalse(policy["progress_report_is_session_end_reason"])
        self.assertFalse(policy["elapsed_time_is_session_end_reason"])
        self.assertFalse(policy["startup_probe_is_session_end_reason"])
        self.assertFalse(policy["active_owner_is_session_end_reason"])
        self.assertTrue(policy["active_lease_requires_liveness_verification"])
        self.assertFalse(policy["active_lease_is_session_end_reason"])
        self.assertTrue(policy["verified_duplicate_owner_may_end_duplicate_wake"])
        self.assertFalse(policy["duplicate_wake_exit_is_task_stop"])
        self.assertTrue(policy["stale_owner_requires_recovery"])
        self.assertTrue(policy["stale_owner_wait_is_tool_backed"])
        self.assertEqual("persisted_challenge_deadline", policy["stale_owner_wait_bound_source"])
        self.assertFalse(policy["challenge_pending_is_session_end_reason"])
        self.assertFalse(policy["pure_idle_wait_required"])
        self.assertFalse(policy["coordination_wait_grants_ownership"])
        self.assertTrue(policy["same_activation_recovery_after_timeout"])
        self.assertTrue(policy["same_activation_recovery_continues_project_work"])
        self.assertTrue(policy["contender_continues_safe_read_only_when_available"])
        self.assertFalse(policy["contender_must_create_busywork"])
        self.assertFalse(policy["resume_hint_is_live_authority"])
        self.assertTrue(policy["resume_hint_requires_authority_refresh"])
        self.assertFalse(policy["timing_is_execution_duration_target"])
        self.assertTrue(policy["platform_boundary_requires_explicit_signal"])
        self.assertFalse(policy["release_is_default_end_step"])
        self.assertTrue(policy["control_plane_checks_proportional_to_evidence_backed_risk"])
        self.assertTrue(policy["prefer_cheapest_deterministic_safe_continuation"])
        self.assertEqual("fail_closed", policy["genuine_ambiguity_behavior"])
        self.assertTrue(policy["safe_session_end_requires_graceful_handoff"])
        self.assertFalse(policy["ghost_running_owner_allowed_at_safe_end"])
        self.assertTrue(policy["verified_live_physical_execution_must_not_duplicate"])
        self.assertIn("active_lease", policy["non_stop_signals"])
        self.assertIn("single_blocked_lane", policy["non_stop_signals"])
        self.assertTrue(policy["timing_policy"]["liveness_timing_configurable"])
        self.assertTrue(policy["timing_policy"]["elapsed_time_diagnostic_only"])
        self.assertFalse(policy["timing_policy"]["fixed_execution_budget_semantic_policy_allowed"])
        self.assertFalse(policy["unchanged_failed_action_may_repeat"])
        self.assertEqual(
            [
                "objective_completed",
                "user_paused",
                "human_input_required",
                "project_access_unavailable",
            ],
            [item["id"] for item in policy["hard_stop_conditions"]],
        )

        self.assertEqual("bootstrap", payload["current"]["stage"])
        self.assertEqual("ready", payload["current"]["status"])
        self.assertEqual("Run gate one.", payload["current"]["next_action"])
        owner_context = payload["owner_context"]
        self.assertEqual("no_active_owner", owner_context["disposition"])
        self.assertEqual("runner-b", owner_context["caller_runner_id"])
        self.assertIsNone(owner_context["owner_runner_id"])
        self.assertEqual("absent", owner_context["liveness"])
        self.assertTrue(owner_context["can_claim"])
        self.assertFalse(owner_context["duplicate_wake_candidate"])

        project_context = payload["project_context"]
        self.assertEqual(["docs/ai/active/Task_Plan.md"], project_context["plan_refs"])
        self.assertTrue(project_context["wrapper_constraint_slot"]["required"])
        self.assertIn("sufficient high-salience bootstrap contract", project_context["wrapper_constraint_slot"]["rule"])

        resume_context = payload["resume_context"]
        self.assertEqual("persisted_state", resume_context["source"])
        self.assertEqual("recovery_hint_only", resume_context["authority"])
        self.assertTrue(resume_context["requires_local_authority_refresh"])
        self.assertEqual("absent", resume_context["round_journal"]["state"])
        self.assertEqual("absent", resume_context["effect_journal"]["state"])
        observability = payload["execution_observability"]
        self.assertEqual("acf.continuation.execution-observability.v1", observability["schema_version"])
        self.assertTrue(observability["timing_values_are_diagnostic_only"])
        self.assertFalse(observability["fixed_timing_budget_allowed"])
        self.assertEqual("no_active_owner", observability["bootstrap_control_plane"]["owner_disposition"])
        self.assertEqual("bootstrap", observability["project_work"]["stage"])
        self.assertTrue(observability["project_work"]["git_clean"])
        self.assertTrue(observability["physical_execution"]["tracked_effects_only"])
        self.assertTrue(observability["graceful_handoff"]["explicit_safe_control_point_required"])
        self.assertFalse(observability["abnormal_incomplete_termination"]["orphan_candidate"])
        self.assertTrue(observability["recovery_overhead"]["diagnostic_counters_only"])

        self.assertIn("Overall objective", prompt)
        self.assertIn("Default execution plan (persisted): Run gate one.", prompt)
        self.assertIn("execute it as the next plan instead of merely reading, explaining, or reporting it", prompt)
        self.assertIn("Completing the default plan is not a work quota or stopping boundary", prompt)
        self.assertIn("Continuous execution contract", prompt)
        self.assertIn("scheduler wake only resumes one continuous task", prompt)
        self.assertIn("It does not bound the amount of useful project work", prompt)
        self.assertIn("Control-plane checks are risk-proportional", prompt)
        self.assertIn("prefer the cheapest deterministic safe path", prompt)
        self.assertIn("search safe alternatives before no-work", prompt)
        self.assertIn("diagnosis, adjacent gap, validation, contract, dogfood, release prep", prompt)
        self.assertIn("Anti-busywork blocks only unchanged failure", prompt)
        self.assertIn("prefer mission/PLAN stage", prompt)
        self.assertIn("checkpoint => refresh and continue", prompt)
        self.assertIn("are not stop signals", prompt)
        self.assertIn("verified-live physical execution must never be duplicated", prompt)
        self.assertIn("authenticated graceful handoff", prompt)
        self.assertIn("Timing/overhead telemetry is diagnostic only", prompt)
        self.assertIn("A final assistant response ends the current execution session", prompt)
        self.assertIn("Task-level hard-stop conditions are exactly", prompt)
        self.assertIn("--objective-summary <current-goal-summary>", prompt)
        self.assertIn("The coordination attempt is a compact intent record, not a bounded work quota", prompt)
        self.assertIn("do not claim merely to manufacture a continuation lifecycle change", prompt)
        self.assertIn("scheduler wake, coordination attempt, and claim are control-plane activity", prompt)
        self.assertIn("If useful work is executable now, claim with `acf continuation claim", prompt)
        self.assertIn("then re-render `acf continuation prompt", prompt)
        self.assertIn("with the same runner id before project writes", prompt)
        self.assertIn("ending this wake without claim leaves the mission running", prompt)
        self.assertIn("Scheduler/coordination/claim activity is not project progress", prompt)
        self.assertIn("The wrapper must be sufficient, not artificially thin", prompt)
        self.assertIn("Invoke `acf continuation prompt` again on every scheduler wake", prompt)
        self.assertNotIn("<bounded-objective>", prompt)
        self.assertNotIn("acf continuation coordination status", prompt)
        self.assertNotIn("ownership_forfeiture_candidate", prompt)
        self.assertNotIn("acf continuation reconcile", prompt)
        self.assertNotIn("acf continuation recover", prompt)
        self.assertNotIn("acf continuation effect prepare", prompt)
        self.assertNotIn("acf continuation effect update", prompt)
        self.assertLess(len(prompt), 9000)
        self.assertLess(prompt.count("acf continuation"), 10)
        self.assertEqual(payload["next_actions"][0].split()[0:4], ["acf", "continuation", "coordination", "attempt"])

    def test_prompt_exposes_mission_wide_cursor_without_changing_selection_contract(self) -> None:
        self.init_task()
        code, payload, stderr = self.run_json(
            ["continuation", "prompt", str(self.root), "--task-id", "WS900"]
        )
        self.assertEqual(0, code, f"{stderr}\n{payload}")

        self.assertEqual("mission_wide", payload["work_selection_mode"])
        policy = payload["execution_policy"]
        self.assertEqual("mission_wide", policy["work_selection_mode"])
        self.assertTrue(policy["agent_selects_work_scope"])
        self.assertTrue(policy["mission_open_requires_active_alternative_search"])
        self.assertTrue(policy["blocked_lane_should_switch_to_safe_alternative"])
        self.assertFalse(policy["next_action_is_work_quota"])

        cursor = payload["authority_cursor"]
        self.assertEqual("Validate model-agnostic bounded continuation.", cursor["objective"])
        self.assertEqual(payload["current"]["stage"], cursor["stage"])
        self.assertEqual(payload["current"]["next_action"], cursor["next_action"])
        self.assertEqual(payload["project_context"]["constraints"], cursor["constraints"])
        self.assertEqual(payload["project_context"]["plan_refs"], cursor["plan_refs"])
        self.assertFalse(cursor["authority_refresh_required"])

        prompt = str(payload["prompt"])
        self.assertIn("The Agent chooses work scope, order, implementation strategy, and validation depth", prompt)
        self.assertIn("Mission open => search safe alternatives before no-work", prompt)
        self.assertNotIn("authority_cursor_locked", prompt)
        self.assertNotIn("current_cursor_and_direct_dependencies", prompt)

    def test_prompt_locked_mode_scopes_policy_and_prompt_to_authority_cursor(self) -> None:
        self.init_task()
        code, configured, stderr = self.run_json(
            [
                "continuation",
                "configure",
                str(self.root),
                "--task-id",
                "WS900",
                "--work-selection-mode",
                "authority_cursor_locked",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{configured}")

        code, payload, stderr = self.run_json(
            ["continuation", "prompt", str(self.root), "--task-id", "WS900"]
        )
        self.assertEqual(0, code, f"{stderr}\n{payload}")
        self.assertEqual("authority_cursor_locked", payload["work_selection_mode"])

        policy = payload["execution_policy"]
        self.assertEqual("authority_cursor_locked", policy["work_selection_mode"])
        expected_cursor_policy = {
            "next_action_is_scope_cursor": True,
            "next_action_is_work_quota": False,
            "agent_selects_implementation_order_within_cursor": True,
            "agent_selects_cross_cursor_scope": False,
            "safe_useful_scope": "current_cursor_and_direct_dependencies",
            "alternative_search_scope": "current_cursor_and_direct_dependencies",
            "supporting_work_requires_causal_link": True,
            "cross_cursor_switch_requires_authority_refresh": True,
            "no_executable_action_behavior": "checkpoint_refresh_or_handoff",
        }
        self.assertEqual(
            expected_cursor_policy,
            {key: policy[key] for key in expected_cursor_policy},
        )
        self.assertFalse(policy["agent_selects_work_scope"])
        self.assertFalse(policy["mission_open_requires_active_alternative_search"])
        self.assertFalse(policy["blocked_lane_should_switch_to_safe_alternative"])

        cursor = payload["authority_cursor"]
        self.assertEqual(payload["current"]["stage"], cursor["stage"])
        self.assertEqual(payload["current"]["next_action"], cursor["next_action"])
        self.assertFalse(cursor["authority_refresh_required"])

        prompt = str(payload["prompt"])
        self.assertIn("authority_cursor_locked", prompt)
        self.assertIn("diagnose failures", prompt)
        self.assertIn("change implementation order", prompt)
        self.assertIn("fix direct dependencies", prompt)
        self.assertIn("root causes", prompt)
        self.assertIn("add necessary tests", prompt)
        self.assertIn("limited refactoring", prompt)
        self.assertIn("validate results", prompt)
        self.assertIn("persist the blocker, evidence, and new authority before switching", prompt)
        self.assertIn("persisted authority refresh", prompt)
        self.assertIn("Continue with safe useful work within the current cursor", prompt)
        self.assertIn("Do not manufacture busywork", prompt)
        self.assertIn("checkpoint, refresh authority, or gracefully hand off", prompt)
        self.assertNotIn("The Agent chooses work scope, order, implementation strategy, and validation depth", prompt)
        self.assertNotIn("Mission open => search safe alternatives before no-work", prompt)
        self.assertNotIn("diagnosis, adjacent gap, validation, contract, dogfood, release prep, diagnostics", prompt)

    def test_prompt_authority_cursor_marks_pending_directive_refresh(self) -> None:
        self.init_task()
        code, added, stderr = self.run_json(
            [
                "continuation",
                "directive",
                "add",
                str(self.root),
                "--task-id",
                "WS900",
                "--kind",
                "constraint",
                "--priority",
                "90",
                "--text",
                "Keep the current authority cursor until refreshed.",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{added}")

        code, payload, stderr = self.run_json(
            ["continuation", "prompt", str(self.root), "--task-id", "WS900"]
        )
        self.assertEqual(0, code, f"{stderr}\n{payload}")
        self.assertTrue(payload["directive_context"]["authority_refresh_required"])
        self.assertTrue(payload["authority_cursor"]["authority_refresh_required"])

        code, adopted, stderr = self.run_json(
            [
                "continuation",
                "directive",
                "adopt",
                str(self.root),
                "--task-id",
                "WS900",
                "--directive-id",
                str(added["directive"]["id"]),
                "--evidence-ref",
                "docs/ai/active/Task_Plan.md",
                "--note",
                "Refreshed authority consumes this directive.",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{adopted}")

        code, refreshed, stderr = self.run_json(
            ["continuation", "prompt", str(self.root), "--task-id", "WS900"]
        )
        self.assertEqual(0, code, f"{stderr}\n{refreshed}")
        self.assertEqual(0, refreshed["directive_context"]["pending_count"])
        self.assertEqual(1, refreshed["directive_context"]["active_count"])
        self.assertFalse(refreshed["authority_cursor"]["authority_refresh_required"])

    def test_prompt_matching_runner_renders_current_owner_safety(self) -> None:
        self.init_task()
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "runner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        code, payload, stderr = self.run_json(
            [
                "continuation",
                "prompt",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "runner-a",
            ]
        )
        self.assertEqual(0, code, stderr)
        owner_context = payload["owner_context"]
        self.assertEqual("current_owner", owner_context["disposition"])
        self.assertEqual("runner-a", owner_context["owner_runner_id"])
        self.assertTrue(owner_context["verified_live"])
        prompt = str(payload["prompt"])
        self.assertIn("Current writer safety", prompt)
        self.assertIn("deterministic effect identity", prompt)
        self.assertIn("Narrow ACF control-plane lifecycle exception", prompt)
        self.assertIn("scope-add|merge-request|ready|merge-start|done", prompt)
        self.assertIn("dedicated control-plane checkpoint", prompt)
        self.assertIn("authenticated graceful handoff release mode", prompt)
        self.assertIn("do not hand off while safe useful work remains", prompt)
        self.assertNotIn("Stale or unverified owner recovery", prompt)

    def test_prompt_fresh_other_runner_renders_duplicate_wake_without_recovery_busywork(self) -> None:
        self.init_task()
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "runner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        code, payload, stderr = self.run_json(
            [
                "continuation",
                "prompt",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "runner-b",
            ]
        )
        self.assertEqual(0, code, stderr)
        owner_context = payload["owner_context"]
        self.assertEqual("verified_live_other_owner", owner_context["disposition"])
        self.assertTrue(owner_context["duplicate_wake_candidate"])
        self.assertEqual("fresh", owner_context["liveness"])
        prompt = str(payload["prompt"])
        self.assertIn("Verified live other owner", prompt)
        self.assertIn("Do not auto-challenge it", prompt)
        self.assertIn("Ending only this duplicate wake is not a task stop", prompt)
        self.assertIn("optional, not mandatory busywork", prompt)
        self.assertNotIn("Stale or unverified owner recovery", prompt)
        self.assertNotIn("acf continuation reconcile", prompt)
        self.assertNotIn("acf continuation recover", prompt)
        self.assertTrue(any("Do not challenge" in action for action in payload["next_actions"]))

    def test_prompt_stale_other_runner_renders_recovery_branch(self) -> None:
        init = self.init_task()
        state_dir = Path(str(init["state_dir"]))
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "runner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        lease_path = state_dir / "lease.json"
        lease = continuation._read_json(lease_path, label="lease")
        now = continuation._now()
        lease["issued_at"] = continuation._iso(now - timedelta(minutes=60))
        lease["last_renew_at"] = continuation._iso(now - timedelta(minutes=30))
        lease["last_heartbeat_at"] = continuation._iso(now - timedelta(minutes=31))
        lease["expires_at"] = continuation._iso(now + timedelta(minutes=90))
        continuation._write_json(lease_path, lease)
        code, payload, stderr = self.run_json(
            [
                "continuation",
                "prompt",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "runner-b",
            ]
        )
        self.assertEqual(0, code, stderr)
        owner_context = payload["owner_context"]
        self.assertEqual("stale_or_unverified_owner", owner_context["disposition"])
        self.assertEqual("stale", owner_context["liveness"])
        self.assertFalse(owner_context["duplicate_wake_candidate"])
        prompt = str(payload["prompt"])
        self.assertIn("Stale or unverified owner recovery", prompt)
        self.assertIn("An active lease is not proof that another agent is still working", prompt)
        self.assertIn("challenge-backed verification", prompt)
        self.assertIn("formal reconcile/recover", prompt)
        self.assertIn("coordination wait", prompt)
        self.assertIn("persisted deadline", prompt)
        self.assertIn("pending challenge is not a session-end signal", prompt)
        self.assertIn("does not require pure model idle waiting", prompt)
        self.assertIn("`owner_active`", prompt)
        self.assertIn("`owner_released`", prompt)
        self.assertIn("`timeout`", prompt)
        self.assertIn("same activation", prompt)
        self.assertIn("wait never grant ownership", prompt)
        self.assertTrue(any("coordination wait" in action for action in payload["next_actions"]))

    def test_prompt_surfaces_compact_effect_authority_summary_without_copying_effect_history(self) -> None:
        self.init_task()
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "runner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")
        owner = [
            "--lease-id",
            str(claim["lease"]["lease_id"]),
            *self.owner_flags(claim),
        ]
        code, prepared, stderr = self.run_json(
            [
                "continuation",
                "effect",
                "prepare",
                str(self.root),
                "--task-id",
                "WS900",
                *owner,
                "--key",
                "campaign:newer-than-resume-hint",
                "--kind",
                "external-job",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{prepared}")
        code, prompt_payload, stderr = self.run_json(
            ["continuation", "prompt", str(self.root), "--task-id", "WS900"]
        )
        self.assertEqual(0, code, stderr)
        resume_context = prompt_payload["resume_context"]
        self.assertEqual("valid", resume_context["round_journal"]["state"])
        self.assertEqual(1, resume_context["round_journal"]["count"])
        self.assertEqual("valid", resume_context["effect_journal"]["state"])
        self.assertEqual(1, resume_context["effect_journal"]["total"])
        self.assertEqual(1, resume_context["effect_journal"]["unresolved_count"])
        self.assertEqual(1, resume_context["effect_journal"]["by_status"]["prepared"])
        prompt = str(prompt_payload["prompt"])
        self.assertIn("effects=1", prompt)
        self.assertIn("unresolved_effects=1", prompt)
        self.assertIn("--effect-local-terminal", prompt)
        self.assertIn("still prepared or active", prompt)
        self.assertIn("unknown effects and external jobs remain fail-closed", prompt)
        self.assertNotIn("active/unknown effects and external jobs remain fail-closed", prompt)
        self.assertNotIn("campaign:newer-than-resume-hint", prompt)

    def test_prompt_renders_project_constraints_and_additional_plan_refs(self) -> None:
        self.init_task()
        code, claim, stderr = self.run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS900",
                "--runner-id",
                "runner-a",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{claim}")

        code, checkpoint, stderr = self.run_json(
            [
                "continuation",
                "checkpoint",
                str(self.root),
                "--task-id",
                "WS900",
                "--lease-id",
                str(claim["lease"]["lease_id"]),
                *self.owner_flags(claim),
                "--constraint",
                "Use only approved Runtime nodes VM3 and VM4.",
                "--constraint",
                "Record reusable ACF defects with continuation issue.",
                "--plan-ref",
                "docs/ai/reference/Runtime_Rules.md",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{checkpoint}")

        code, payload, stderr = self.run_json(
            ["continuation", "prompt", str(self.root), "--task-id", "WS900"]
        )
        self.assertEqual(0, code, f"{stderr}\n{payload}")
        project_context = payload["project_context"]
        self.assertEqual(
            [
                "docs/ai/active/Task_Plan.md",
                "docs/ai/reference/Runtime_Rules.md",
            ],
            project_context["plan_refs"],
        )
        self.assertEqual(
            [
                "Use the configured fixed Git worktree and branch.",
                "Treat local project state as authoritative; do not reconstruct state from chat history by default.",
                "Do not repeat an uncertain non-idempotent operation.",
                "Finish runner-owned writes with the project-required checkpoint; preserve unrelated external dirty state.",
                "Use only approved Runtime nodes VM3 and VM4.",
                "Record reusable ACF defects with continuation issue.",
            ],
            project_context["constraints"],
        )
        prompt = str(payload["prompt"])
        self.assertIn("docs/ai/reference/Runtime_Rules.md", prompt)
        self.assertIn("Use only approved Runtime nodes VM3 and VM4.", prompt)
        self.assertIn("Record reusable ACF defects with continuation issue.", prompt)

        code, released, stderr = self.run_json(
            [
                "continuation",
                "release",
                str(self.root),
                "--task-id",
                "WS900",
                "--lease-id",
                str(claim["lease"]["lease_id"]),
                *self.owner_flags(claim),
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{released}")

    def test_state_rejects_raw_history_fields(self) -> None:
        payload = {
            "schema_version": continuation.STATE_SCHEMA,
            "task_id": "WS900",
            "objective": "test",
            "status": "ready",
            "stage": "gate",
            "next_action": "next",
            "updated_at": continuation._iso(),
            "completed": [],
            "constraints": [],
            "evidence_refs": [],
            "open_questions": [],
            "plan_refs": [],
            "verification": [],
            "transcript": "must not persist",
        }
        with self.assertRaises(continuation.ContinuationError):
            continuation._validate_state(payload)

        nested = dict(payload)
        nested.pop("transcript")
        nested["evidence_refs"] = [{"path": "result.json", "tool_output": "raw"}]
        with self.assertRaises(continuation.ContinuationError):
            continuation._validate_state(nested)

    def test_round_journal_prunes_terminal_recovery_rounds_at_capacity(self) -> None:
        journal = continuation_rounds.empty_round_journal("WS900")
        for generation in range(1, continuation_rounds.MAX_ROUNDS + 1):
            lease_id = f"lease-{generation}"
            journal, _ = continuation_rounds.begin_round(
                journal,
                task_id="WS900",
                generation=generation,
                lease_id=lease_id,
                runner_id=f"runner-{generation}",
                now=f"2026-08-19T{generation % 24:02d}:00:00Z",
            )
            journal, _ = continuation_rounds.finish_round(
                journal,
                task_id="WS900",
                generation=generation,
                lease_id=lease_id,
                reconciling=True,
                milestone="superseded_by_recovery",
                evidence_refs=[f"reconcile:{generation}"],
                now=f"2026-08-19T{generation % 24:02d}:01:00Z",
            )

        journal, record = continuation_rounds.begin_round(
            journal,
            task_id="WS900",
            generation=continuation_rounds.MAX_ROUNDS + 1,
            lease_id="lease-next",
            runner_id="runner-next",
            now="2026-08-20T00:00:00Z",
        )

        self.assertEqual(continuation_rounds.MAX_ROUNDS, len(journal["rounds"]))
        self.assertEqual(2, journal["rounds"][0]["generation"])
        self.assertEqual(continuation_rounds.MAX_ROUNDS + 1, record["generation"])


class ContinuationOperationQueryCliTests(unittest.TestCase):
    """M3.1 exact durable queries, including failure-path zero mutation."""

    setUp = ContinuationCliTests.setUp
    tearDown = ContinuationCliTests.tearDown
    _git = ContinuationCliTests._git
    _rewrite_owner_context = staticmethod(
        ContinuationCliTests._rewrite_owner_context
    )
    run_raw_json = ContinuationCliTests.run_raw_json
    timestamp = "2026-10-09T02:00:00Z"
    _RUNTIME_TREE_MAX_DEPTH = 5
    _RUNTIME_TREE_MAX_ENTRIES = 64

    def runtime(self) -> Path:
        directory = continuation._task_parent(self.root) / "WS900"
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "control.json").write_text("{}", encoding="utf-8")
        paths = continuation._paths(self.root, "WS900")
        paths["lock"].write_bytes(b"\x00")
        return directory

    @classmethod
    def runtime_tree_entries(cls, directory: Path) -> tuple[Path, ...]:
        """Enumerate the bounded query fixture tree without recursive globbing."""

        if not directory.exists():
            return ()
        if not directory.is_dir():
            raise AssertionError(f"operation query fixture root is not a directory: {directory}")
        pending = [directory]
        entries: list[Path] = []
        while pending:
            current = pending.pop()
            for path in sorted(current.iterdir(), key=lambda item: item.name):
                relative = path.relative_to(directory)
                if len(relative.parts) > cls._RUNTIME_TREE_MAX_DEPTH:
                    raise AssertionError(
                        f"operation query fixture exceeds depth {cls._RUNTIME_TREE_MAX_DEPTH}: {relative}"
                    )
                entries.append(path)
                if len(entries) > cls._RUNTIME_TREE_MAX_ENTRIES:
                    raise AssertionError(
                        "operation query fixture exceeds "
                        f"{cls._RUNTIME_TREE_MAX_ENTRIES} entries"
                    )
                if path.is_dir():
                    pending.append(path)
        return tuple(
            sorted(entries, key=lambda item: item.relative_to(directory).as_posix())
        )

    @classmethod
    def snapshot(cls, directory: Path) -> dict[str, bytes | None]:
        return {str(path.relative_to(directory)): path.read_bytes() if path.is_file() else None
                for path in cls.runtime_tree_entries(directory)}

    def write_reservation_pair(
        self,
        runtime: Path,
        package: dict,
        *,
        state: str = "operation_owned",
        gc_state: str | None = None,
    ) -> tuple[dict, dict]:
        transaction = continuation_transaction
        if gc_state is None:
            gc_state = {
                "operation_owned": "none",
                "reclaimable": "deleting",
                "released": "complete",
            }[state]
        manifest = [] if gc_state == "none" else [
            f"transactions/{package['operation_id']}/prepared-workspace-components.json"
        ]
        reservation = {
            "schema_version": "acf.continuation.reservation.v1",
            "reservation_id": package["reservation_id"],
            "task_instance_id": package["task_instance_id"],
            "client_request_id": package["client_request_id"],
            "operation_id": package["operation_id"],
            "lease_id": package["lease_id"],
            "generation": package["generation"],
            "revision": 1,
            "state": state,
            "reserved_bytes": package["storage_reservation_bytes"],
            "resolution_extra_bytes": 0,
            "created_at": self.timestamp,
            "updated_at": self.timestamp,
            "reservation_digest": "0" * 64,
            "gc_state": gc_state,
            "gc_manifest": manifest,
            "gc_manifest_digest": None,
        }
        if gc_state != "none":
            reservation["gc_manifest_digest"] = transaction.canonical_projection_digest(
                "acf.finalize.gc-manifest.v1",
                reservation,
                ("schema_version", "task_instance_id", "operation_id", "reservation_id", "gc_manifest"),
            )
        reservation_fields = (
            "schema_version", "reservation_id", "task_instance_id", "client_request_id",
            "operation_id", "lease_id", "generation", "revision", "state", "reserved_bytes",
            "resolution_extra_bytes", "created_at", "gc_state", "gc_manifest", "gc_manifest_digest",
        )
        reservation["reservation_digest"] = transaction.canonical_projection_digest(
            "acf.finalize.reservation.v1", reservation, reservation_fields
        )
        entry_fields = (
            "reservation_id", "reservation_revision", "state", "reserved_bytes",
            "resolution_extra_bytes", "reservation_digest", "operation_id",
            "client_request_id", "lease_id", "generation",
        )
        entry = {
            field: reservation["revision" if field == "reservation_revision" else field]
            for field in entry_fields
        }
        entries = [] if state == "released" else [entry]
        ledger = {
            "schema_version": "acf.continuation.reservation-ledger.v1",
            "task_instance_id": package["task_instance_id"],
            "ledger_revision": 1,
            "measured_free_bytes": 2**30,
            "measurement_digest": "a" * 64,
            "held_total_bytes": 0 if state == "released" else (
                reservation["reserved_bytes"] + reservation["resolution_extra_bytes"]
            ),
            "entries": entries,
            "accounting_state": "clean",
            "pending_transition": None,
            "measurement_locator": "storage-measurements/query-fixture.json",
            "ledger_digest": "0" * 64,
            "updated_at": self.timestamp,
        }
        ledger_fields = (
            "schema_version", "task_instance_id", "ledger_revision", "measured_free_bytes",
            "measurement_digest", "held_total_bytes", "entries", "accounting_state",
            "pending_transition", "measurement_locator",
        )
        ledger["ledger_digest"] = transaction.canonical_projection_digest(
            "acf.finalize.reservation-ledger.v1", ledger, ledger_fields
        )
        reservation_path = runtime / "reservations" / f"{package['reservation_id']}.json"
        reservation_path.parent.mkdir(parents=True, exist_ok=True)
        reservation_path.write_bytes(transaction.canonical_json_bytes(reservation))
        (runtime / "reservation-ledger.json").write_bytes(
            transaction.canonical_json_bytes(ledger)
        )
        return reservation, ledger

    def query(self, name: str, *identity: str) -> tuple[int, dict[str, object]]:
        runtime = continuation._task_parent(self.root) / "WS900"
        before = self.snapshot(runtime)
        log_path = usage_log_path(self.root)
        usage_before = log_path.read_bytes() if log_path.exists() else None
        code, result, stderr = self.run_raw_json([
            "continuation", "operation", name, str(self.root), "--task-id", "WS900", *identity,
        ])
        self.assertEqual("", stderr)
        self.assertEqual(before, self.snapshot(runtime))
        usage_after = log_path.read_bytes() if log_path.exists() else None
        self.assertEqual(usage_before, usage_after)
        self.assertEqual(code, result["exit_code"])
        self.assertEqual(code == 0, result["ok"])
        self.assertEqual("queried", result["call_disposition"])
        self.assertIs(False, result["formal_operation_created"])
        self.assertIs(False, result["authorization"]["write_authority_granted"])
        for field in ("changed_files", "runtime_changed_files", "planned_runtime_changes"):
            self.assertEqual([], result[field])
        for field in ("warnings", "next_actions"):
            for value in result[field]:
                self.assertRegex(value, r"\A[A-Za-z0-9_.:-]{1,128}\Z")
        if result["error_code"] == "operation_lookup_incomplete":
            self.assertEqual("unknown", result["operation_existence"])
            self.assertEqual("none", result["operation"]["operation_state"])
            self.assertIsNone(result["historical_result"]["terminal_outcome"])
            self.assertIsNone(result["historical_result"]["receipt_digest"])
        if result["historical_result"]["terminal_outcome"] is not None:
            self.assertEqual("present", result["operation_existence"])
        schema = json.loads((Path(__file__).resolve().parents[1] / "docs/ai/reference/continuation-finalize/schemas/operation-result.schema.json").read_text(encoding="utf-8"))
        self.assertEqual(schema["properties"]["schema_version"]["const"], result["schema_version"])
        self.assertTrue(set(schema["required"]).issubset(result))
        self.assertTrue(set(result).issubset(schema["properties"]))
        return code, result

    def fixture(self, *, terminal: str | None = None, guard: bool = False, cleanup: bool = True) -> tuple[Path, dict, dict | None]:
        # Reuse the existing validated package fixture; publish real durable bytes.
        from tests.test_continuation_execution import ContinuationExecutionTests

        transaction = continuation_transaction
        runtime = self.runtime()
        payload = ContinuationExecutionTests._protocol_v2_request_payload(expected_head="a" * 40)
        _, envelope = transaction.bind_caller_request_envelope(runtime, payload, persisted_at=self.timestamp)
        package = ContinuationExecutionTests._protocol_v2_transaction_package(operation_id=envelope["operation_id"])
        package.update(finalize_scope_id=envelope["finalize_scope_id"], request_digest=envelope["request_digest"])
        projection = {field: package[field] for field in transaction.CLEANUP_INTENT_FIELDS[:5]}
        projection.update(package["cleanup_intent_source"])
        package["cleanup_intent_source"]["cleanup_intent_digest"] = transaction.cleanup_intent_digest(projection)
        package["package_digest"] = transaction.transaction_package_digest(package)
        operation_root = runtime / "transactions" / package["operation_id"]
        operation_root.mkdir(parents=True, exist_ok=True)
        transaction.publish_transaction_package(operation_root, package)
        self.write_reservation_pair(runtime, package)
        transaction.initialize_lookup_authority_record(
            runtime,
            transaction.build_initial_lookup_authority(
                task_instance_id=package["task_instance_id"],
                updated_at=self.timestamp,
            ),
        )
        publication = transaction.build_initial_guard_publication(
            task_instance_id=package["task_instance_id"], operation_id=package["operation_id"],
            transaction_epoch=package["transaction_epoch"], package_digest=package["package_digest"], updated_at=self.timestamp,
        )
        marker = transaction.build_candidate_marker(package, publication, published_at=self.timestamp)
        transaction.publish_candidate_marker(runtime, marker)
        if guard:
            record = transaction.build_initial_transaction_guard(package, updated_at=self.timestamp)
            (runtime / transaction.TRANSACTION_GUARD_LOCATOR).write_bytes(transaction.canonical_json_bytes(record))
        receipt = None
        if terminal:
            receipt = transaction.build_terminal_receipt(
                package, terminal_outcome=terminal,
                domain_outcome="owner_authorized_abort" if terminal == "aborted" else "released_to_running_handoff",
                published_at=self.timestamp,
            )
            transaction.publish_terminal_receipt(runtime, receipt)
            if cleanup:
                record = transaction.build_terminal_cleanup(package, receipt, updated_at=self.timestamp)
                if terminal == "committed":
                    record.update(state="completed", index_state="completed")
                (operation_root / "cleanup.json").write_bytes(transaction.canonical_json_bytes(record))
        return runtime, package, receipt

    def terminal_recover_fixture(
        self,
        terminal: str,
    ) -> tuple[Path, dict, dict, dict]:
        """Publish a terminal receipt with its exact durable own guard/history."""

        transaction = continuation_transaction
        runtime, package, receipt = self.fixture(
            terminal=terminal,
            cleanup=False,
        )
        assert receipt is not None
        guard = transaction.build_initial_transaction_guard(
            package,
            updated_at=self.timestamp,
        )
        if terminal == "committed":
            guard.update(
                state="committing",
                commit_started=True,
                commit_started_at=self.timestamp,
            )
            guard["guard_digest"] = transaction.transaction_guard_digest(guard)
        operation_root = runtime / "transactions" / package["operation_id"]
        transaction.publish_transaction_guard_proposal(operation_root, guard)
        (runtime / transaction.TRANSACTION_GUARD_LOCATOR).write_bytes(
            transaction.canonical_json_bytes(guard)
        )
        return runtime, package, receipt, guard

    def initial_guard_recovery_fixture(
        self,
        prefix: str,
    ) -> tuple[Path, dict, dict, dict, dict]:
        """Publish one exact Protocol §3.1 branch prefix on real durable files."""

        transaction = continuation_transaction
        runtime, package, _ = self.fixture()
        operation_root = runtime / "transactions" / package["operation_id"]
        initial = transaction.build_initial_guard_publication(
            task_instance_id=package["task_instance_id"],
            operation_id=package["operation_id"],
            transaction_epoch=package["transaction_epoch"],
            package_digest=package["package_digest"],
            updated_at=self.timestamp,
        )
        transaction.initialize_guard_publication_record(
            operation_root,
            initial,
        )
        intent = transaction.advance_guard_publication_to_publish_intent(
            initial,
            updated_at="2026-10-09T02:00:01Z",
        )
        transaction.persist_guard_publication_cas(
            operation_root,
            initial,
            intent,
        )
        marker = transaction.build_candidate_marker(
            package,
            initial,
            published_at=self.timestamp,
        )
        guard = transaction.build_initial_transaction_guard(
            package,
            updated_at="2026-10-09T02:00:02Z",
        )
        transaction.publish_transaction_guard_proposal(
            operation_root,
            guard,
        )
        authority = transaction.validate_lookup_authority(
            json.loads((runtime / "lookup-authority.json").read_bytes())
        )
        if prefix in {"branch2", "branch3", "published"}:
            pending = transaction.build_initial_guard_lookup_pending(
                authority,
                package,
                marker,
                intent,
                guard,
                live_guard_locator=transaction.TRANSACTION_GUARD_LOCATOR,
                updated_at="2026-10-09T02:00:03Z",
            )
            transaction.persist_lookup_authority_cas(
                runtime,
                authority,
                pending,
            )
            authority = pending
        if prefix in {"branch3", "published"}:
            _, _, authority = transaction.resume_initial_guard_lookup_publication(
                runtime,
                operation_root,
                package,
                marker,
                intent,
                guard,
                authority,
                live_guard_locator=transaction.TRANSACTION_GUARD_LOCATOR,
                completed_at="2026-10-09T02:00:04Z",
            )
        if prefix == "published":
            transaction.complete_initial_guard_publication_after_fresh_proof(
                runtime,
                operation_root,
                package,
                marker,
                intent,
                guard,
                authority,
                live_guard_locator=transaction.TRANSACTION_GUARD_LOCATOR,
                updated_at="2026-10-09T02:00:05Z",
            )
        return runtime, package, marker, intent, guard

    def original_guard_recovery_fixture(
        self,
        state: str,
        *,
        commit_started: bool = False,
        active_resolution: bool = False,
    ) -> tuple[Path, dict, dict, dict]:
        """Publish a consumed original recovery/review guard revision 2."""

        transaction = continuation_transaction
        runtime, package, _, _, initial = self.initial_guard_recovery_fixture(
            "published"
        )
        operation_root = runtime / "transactions" / package["operation_id"]
        current = {
            **initial,
            "guard_revision": 2,
            "state": state,
            "commit_started": commit_started,
            "commit_started_at": (
                "2026-10-09T02:01:00Z" if commit_started else None
            ),
            "updated_at": "2026-10-09T02:01:01Z",
            "previous_guard_digest": initial["guard_digest"],
        }
        if active_resolution:
            current.update(
                active_plan_kind="resolution",
                active_plan_digest="c" * 64,
                active_package_digest="d" * 64,
                resolution_id="resolution-1",
                consumed_reauthorization_digest="e" * 64,
            )
        current["guard_digest"] = transaction.transaction_guard_digest(current)
        current = transaction.validate_transaction_guard(current)
        transaction.publish_transaction_guard_proposal(operation_root, current)
        (runtime / transaction.TRANSACTION_GUARD_LOCATOR).write_bytes(
            transaction.canonical_json_bytes(current)
        )
        return runtime, package, initial, current

    def stage_original_recovery_pending(
        self,
        runtime: Path,
        package: dict,
        current: dict,
        *,
        publish_live: bool,
    ) -> tuple[dict, dict]:
        """Persist the exact guard/update pending, optionally after live CAS."""

        transaction = continuation_transaction
        operation_root = runtime / "transactions" / package["operation_id"]
        successor = {
            **current,
            "guard_revision": current["guard_revision"] + 1,
            "guard_digest": "0" * 64,
            "state": "prepared",
            "commit_started": False,
            "commit_started_at": None,
            "updated_at": "2026-10-09T02:03:00Z",
            "previous_guard_digest": current["guard_digest"],
        }
        successor["guard_digest"] = transaction.transaction_guard_digest(successor)
        successor = transaction.validate_transaction_guard(successor)
        _, locator, durable = transaction.publish_transaction_guard_proposal(
            operation_root, successor
        )
        authority = transaction.validate_lookup_authority(
            json.loads((runtime / "lookup-authority.json").read_bytes())
        )
        pending = {
            "operation_id": package["operation_id"],
            "namespace": "guard",
            "action": "update",
            "record_locator": transaction.TRANSACTION_GUARD_LOCATOR,
            "expected_record_digest": current["guard_digest"],
            "new_record_digest": durable["guard_digest"],
            "staged_record_locator": (
                f"transactions/{package['operation_id']}/{locator}"
            ),
        }
        publishing = {
            **authority,
            "authority_revision": authority["authority_revision"] + 1,
            "record_revision": authority["record_revision"] + 1,
            "state": "publishing",
            "pending": pending,
            "updated_at": "2026-10-09T02:03:01Z",
        }
        publishing["record_digest"] = transaction.lookup_authority_record_digest(
            publishing
        )
        publishing = transaction.validate_lookup_authority(publishing)
        transaction.persist_lookup_authority_cas(runtime, authority, publishing)
        if publish_live:
            (runtime / transaction.TRANSACTION_GUARD_LOCATOR).write_bytes(
                transaction.canonical_json_bytes(durable)
            )
        return durable, publishing

    def initial_guard_runtime_evidence(
        self,
        package: Mapping,
        *,
        owner_status: str = "valid",
        observation_status: str = "clean",
    ):
        """Return one schema-valid fresh observation for command orchestration."""

        from ai_context_framework.commands import continuation_operation as operation_commands

        projection = continuation_transaction.build_effect_journal_projection(0, [])
        effect = continuation_transaction.build_effect_snapshot(
            projection,
            sampled_at="2026-10-09T02:00:06Z",
        )
        current_fingerprint = (
            package["prepared_workspace_fingerprint"]
            if observation_status == "clean"
            else "b" * 64
        )
        verified = [
            "workspace_head_effect",
            "fresh_workspace_effect_observation",
            "classification_storage_legacy",
            "concurrent_writer_excluded",
        ]
        if owner_status == "valid":
            verified.append("owner_capability_credential_lease_generation")
        if owner_status in {"valid", "invalid"}:
            verified.append("current_owner_capability_credential_status")
        if observation_status == "unknown":
            verified = [
                proof
                for proof in verified
                if proof
                not in {
                    "workspace_head_effect",
                    "fresh_workspace_effect_observation",
                    "concurrent_writer_excluded",
                }
            ]
        return operation_commands._InitialGuardRuntimeEvidence(
            owner_status=owner_status,
            observation_status=observation_status,
            verified_proofs=tuple(verified),
            workspace_observation={
                "stability": (
                    "unavailable"
                    if observation_status == "unknown"
                    else "stable"
                ),
                "prepared_fingerprint": package["prepared_workspace_fingerprint"],
                "current_fingerprint": (
                    None
                    if observation_status == "unknown"
                    else current_fingerprint
                ),
                "review_required": observation_status != "clean",
            },
            effect_observation=(
                None if observation_status == "unknown" else effect
            ),
            current_generation=package["generation"],
            lease_state=(
                "active"
                if owner_status == "valid"
                else "absent"
                if owner_status == "invalid"
                else "unknown"
            ),
            credential_authenticated=owner_status == "valid",
            reservation_state="operation_owned",
            warnings=(
                ("workspace_observation_unavailable",)
                if observation_status == "unknown"
                else ()
            ),
        )

    def owner_abort_fixture(self) -> tuple[Path, dict, dict, Path]:
        """Publish one real prepared operation bound to a live owner context."""

        from tests.test_continuation_execution import ContinuationExecutionTests

        init_code, init_payload, init_stderr = self.run_raw_json([
            "continuation",
            "init",
            str(self.root),
            "--task-id",
            "WS900",
            "--title",
            "Owner abort test",
            "--objective",
            "Validate owner-authenticated abort.",
            "--next-action",
            "Abort the prepared operation.",
            "--plan-ref",
            "docs/ai/active/Task_Plan.md",
        ])
        self.assertEqual((0, ""), (init_code, init_stderr), init_payload)
        claim_code, claim, claim_stderr = self.run_raw_json([
            "continuation",
            "claim",
            str(self.root),
            "--task-id",
            "WS900",
            "--runner-id",
            "owner-abort-test",
        ])
        self.assertEqual((0, ""), (claim_code, claim_stderr), claim)
        owner_file = Path(str(claim["owner_context"]["handle"]))
        runtime = continuation._task_parent(self.root) / "WS900"
        lease = json.loads((runtime / "lease.json").read_bytes())
        head = self._git("rev-parse", "HEAD").stdout.strip()
        payload = ContinuationExecutionTests._protocol_v2_request_payload(
            expected_head=head
        )
        _, envelope = continuation_transaction.bind_caller_request_envelope(
            runtime,
            payload,
            persisted_at=self.timestamp,
        )
        package = ContinuationExecutionTests._protocol_v2_transaction_package(
            operation_id=envelope["operation_id"]
        )
        package.update({
            "task_id": "WS900",
            "finalize_scope_id": envelope["finalize_scope_id"],
            "request_digest": envelope["request_digest"],
            "lease_id": lease["lease_id"],
            "generation": lease["generation"],
            "expected_head": head,
            "credential_verifier_digest": lease["fence_token_hash"],
        })
        source = package["cleanup_intent_source"]
        source.update({
            "owner_context_id": claim["owner_context"]["context_id"],
            "owner_context_digest": hashlib.sha256(owner_file.read_bytes()).hexdigest(),
            "runner_id": lease["runner_id"],
        })
        operation_root = runtime / "transactions" / package["operation_id"]
        operation_root.mkdir(parents=True, exist_ok=True)
        targets = []
        for target in package["targets"]:
            current = dict(target)
            live_path = runtime / current["logical_target"]
            if live_path.exists():
                raw = live_path.read_bytes()
                locator = f"blobs/before-{current['ordinal']}.json"
                blob_path = operation_root / locator
                blob_path.parent.mkdir(parents=True, exist_ok=True)
                blob_path.write_bytes(raw)
                current.update({
                    "before_state": "present",
                    "before_digest": (
                        continuation_transaction.workspace_content_digest(raw)
                    ),
                    "before_blob_locator": locator,
                })
            else:
                current.update({
                    "before_state": "absent",
                    "before_digest": None,
                    "before_blob_locator": None,
                })
            targets.append(current)
        package["targets"] = targets
        projection = {
            field: package[field]
            for field in continuation_transaction.CLEANUP_INTENT_FIELDS[:5]
        }
        projection.update(source)
        source["cleanup_intent_digest"] = (
            continuation_transaction.cleanup_intent_digest(projection)
        )
        package["package_digest"] = (
            continuation_transaction.transaction_package_digest(package)
        )
        continuation_transaction.publish_transaction_package(operation_root, package)
        self.write_reservation_pair(runtime, package)
        authority = continuation_transaction.build_initial_lookup_authority(
            task_instance_id=package["task_instance_id"],
            updated_at=self.timestamp,
        )
        continuation_transaction.initialize_lookup_authority_record(runtime, authority)
        publication = continuation_transaction.build_initial_guard_publication(
            task_instance_id=package["task_instance_id"],
            operation_id=package["operation_id"],
            transaction_epoch=package["transaction_epoch"],
            package_digest=package["package_digest"],
            updated_at=self.timestamp,
        )
        continuation_transaction.initialize_guard_publication_record(
            operation_root,
            publication,
        )
        marker = continuation_transaction.build_candidate_marker(
            package,
            publication,
            published_at=self.timestamp,
        )
        continuation_transaction.publish_candidate_marker(runtime, marker)
        guard = continuation_transaction.build_initial_transaction_guard(
            package,
            updated_at="2026-10-09T02:00:01Z",
        )
        continuation_transaction.publish_transaction_guard_proposal(
            operation_root,
            guard,
        )
        intent = continuation_transaction.advance_guard_publication_to_publish_intent(
            publication,
            updated_at="2026-10-09T02:00:02Z",
        )
        continuation_transaction.persist_guard_publication_cas(
            operation_root,
            publication,
            intent,
        )
        pending = continuation_transaction.build_initial_guard_lookup_pending(
            authority,
            package,
            marker,
            intent,
            guard,
            live_guard_locator=continuation_transaction.TRANSACTION_GUARD_LOCATOR,
            updated_at="2026-10-09T02:00:03Z",
        )
        continuation_transaction.persist_lookup_authority_cas(
            runtime,
            authority,
            pending,
        )
        _, _, clean = continuation_transaction.resume_initial_guard_lookup_publication(
            runtime,
            operation_root,
            package,
            marker,
            intent,
            guard,
            pending,
            live_guard_locator=continuation_transaction.TRANSACTION_GUARD_LOCATOR,
            completed_at="2026-10-09T02:00:04Z",
        )
        continuation_transaction.complete_initial_guard_publication_after_fresh_proof(
            runtime,
            operation_root,
            package,
            marker,
            intent,
            guard,
            clean,
            live_guard_locator=continuation_transaction.TRANSACTION_GUARD_LOCATOR,
            updated_at="2026-10-09T02:00:05Z",
        )
        return runtime, package, guard, owner_file

    def abort(
        self,
        operation_id: str | None,
        owner_file: Path | None,
    ) -> tuple[int, dict[str, object], dict[str, bytes | None], dict[str, bytes | None]]:
        """Run the bounded owner abort command and validate its envelope."""

        runtime = continuation._task_parent(self.root) / "WS900"
        before = self.snapshot(runtime)
        log_path = usage_log_path(self.root)
        usage_before = log_path.read_bytes() if log_path.exists() else None
        args = [
            "continuation",
            "operation",
            "abort",
            str(self.root),
            "--task-id",
            "WS900",
        ]
        if operation_id is not None:
            args.extend(("--operation-id", operation_id))
        if owner_file is not None:
            args.extend(("--owner-file", str(owner_file)))
        code, result, stderr = self.run_raw_json(args)
        self.assertEqual("", stderr)
        usage_after = log_path.read_bytes() if log_path.exists() else None
        self.assertEqual(usage_before, usage_after)
        self.assertEqual(code, result["exit_code"])
        self.assertEqual(code == 0, result["ok"])
        self.assertEqual("continuation operation abort", result["command"])
        if result["call_disposition"] == "indeterminate":
            self.assertIsNone(result["formal_operation_created"])
        else:
            self.assertIs(False, result["formal_operation_created"])
        self.assertIs(False, result["authorization"]["write_authority_granted"])
        self.assertEqual([], result["changed_files"])
        self.assertEqual([], result["planned_runtime_changes"])
        schema = json.loads((
            Path(__file__).resolve().parents[1]
            / "docs/ai/reference/continuation-finalize/schemas/operation-result.schema.json"
        ).read_text(encoding="utf-8"))
        self.assertTrue(set(schema["required"]).issubset(result))
        self.assertTrue(set(result).issubset(schema["properties"]))
        return code, result, before, self.snapshot(runtime)

    def recover(
        self,
        operation_id: str | None,
    ) -> tuple[int, dict[str, object], dict[str, bytes | None], dict[str, bytes | None]]:
        """Run the bounded terminal recover command and validate its envelope."""

        runtime = continuation._task_parent(self.root) / "WS900"
        before = self.snapshot(runtime)
        log_path = usage_log_path(self.root)
        usage_before = log_path.read_bytes() if log_path.exists() else None
        args = [
            "continuation",
            "operation",
            "recover",
            str(self.root),
            "--task-id",
            "WS900",
        ]
        if operation_id is not None:
            args.extend(("--operation-id", operation_id))
        code, result, stderr = self.run_raw_json(args)
        self.assertEqual("", stderr)
        usage_after = log_path.read_bytes() if log_path.exists() else None
        self.assertEqual(usage_before, usage_after)
        self.assertEqual(code, result["exit_code"])
        self.assertEqual(code == 0, result["ok"])
        self.assertEqual("continuation operation recover", result["command"])
        self.assertIs(False, result["formal_operation_created"])
        self.assertIs(False, result["authorization"]["write_authority_granted"])
        self.assertEqual([], result["changed_files"])
        self.assertEqual([], result["planned_runtime_changes"])
        for field in ("warnings", "next_actions"):
            for value in result[field]:
                self.assertRegex(value, r"\A[A-Za-z0-9_.:-]{1,128}\Z")
        schema = json.loads((
            Path(__file__).resolve().parents[1]
            / "docs/ai/reference/continuation-finalize/schemas/operation-result.schema.json"
        ).read_text(encoding="utf-8"))
        self.assertEqual(
            schema["properties"]["schema_version"]["const"],
            result["schema_version"],
        )
        self.assertTrue(set(schema["required"]).issubset(result))
        self.assertTrue(set(result).issubset(schema["properties"]))
        return code, result, before, self.snapshot(runtime)

    def test_live_guard_prevents_false_not_found_and_preserves_unrelated_restriction(self) -> None:
        transaction = continuation_transaction
        runtime, package, _ = self.fixture(guard=True)
        (runtime / transaction.candidate_marker_locator(package["operation_id"])).unlink()

        code, result = self.query(
            "status", "--operation-id", package["operation_id"]
        )
        self.assertEqual(5, code)
        self.assertEqual("transaction_corrupt", result["error_code"])
        self.assertEqual("present", result["operation_existence"])
        self.assertEqual(package["operation_id"], result["transaction"]["guard_operation_id"])

        code, result = self.query(
            "status", "--operation-id", "different-operation"
        )
        self.assertEqual(2, code)
        self.assertEqual("operation_not_found", result["error_code"])
        self.assertEqual("absent", result["operation_existence"])
        self.assertEqual("fail_closed", result["routing"])
        self.assertTrue(result["review_required"])
        self.assertEqual(package["operation_id"], result["transaction"]["guard_operation_id"])

    def test_request_query_rejects_candidate_package_bound_to_another_request(self) -> None:
        transaction = continuation_transaction
        runtime, package, _ = self.fixture()
        operation_root = runtime / "transactions" / package["operation_id"]
        altered = dict(package)
        altered.update(client_request_id="different-request", request_digest="f" * 64)
        altered["package_digest"] = transaction.transaction_package_digest(altered)
        (operation_root / "package.json").write_bytes(
            transaction.canonical_json_bytes(altered)
        )
        publication = transaction.build_initial_guard_publication(
            task_instance_id=altered["task_instance_id"],
            operation_id=altered["operation_id"],
            transaction_epoch=altered["transaction_epoch"],
            package_digest=altered["package_digest"],
            updated_at=self.timestamp,
        )
        marker = transaction.build_candidate_marker(
            altered, publication, published_at=self.timestamp
        )
        (runtime / transaction.candidate_marker_locator(altered["operation_id"])).write_bytes(
            transaction.canonical_json_bytes(marker)
        )

        code, result = self.query(
            "find", "--request-id", package["client_request_id"]
        )
        self.assertEqual(5, code)
        self.assertEqual("transaction_corrupt", result["error_code"])
        self.assertEqual("present", result["operation_existence"])
        self.assertEqual(package["client_request_id"], result["operation"]["client_request_id"])

    def test_terminal_history_marks_missing_lookup_authority_for_review(self) -> None:
        runtime, package, receipt = self.fixture(terminal="committed")
        (runtime / "lookup-authority.json").unlink()
        code, result = self.query(
            "status", "--operation-id", package["operation_id"]
        )
        self.assertEqual(0, code)
        self.assertEqual("present", result["operation_existence"])
        self.assertEqual(receipt["receipt_digest"], result["historical_result"]["receipt_digest"])
        self.assertTrue(result["review_required"])
        self.assertEqual("review", result["routing"])
        self.assertIn("lookup_authority_missing", result["warnings"])

    def test_terminal_reservation_pair_is_required_and_reports_gc_state(self) -> None:
        runtime, package, receipt = self.fixture(terminal="committed")
        (runtime / "reservations" / f"{package['reservation_id']}.json").unlink()
        (runtime / "reservation-ledger.json").unlink()
        code, result = self.query(
            "status", "--operation-id", package["operation_id"]
        )
        self.assertEqual(5, code)
        self.assertEqual("transaction_corrupt", result["error_code"])
        self.assertEqual(receipt["receipt_digest"], result["historical_result"]["receipt_digest"])

        for state in ("reclaimable", "released"):
            with self.subTest(state=state):
                self.write_reservation_pair(runtime, package, state=state)
                code, result = self.query(
                    "status", "--operation-id", package["operation_id"]
                )
                self.assertEqual(0, code)
                self.assertEqual(state, result["cleanup"]["reservation_state"])

    def test_operation_query_help_and_parser_surface(self) -> None:
        for suffix in (
            [],
            ["find"],
            ["status"],
            ["diagnose"],
            ["recover"],
            ["abort"],
        ):
            with self.subTest(command=suffix), redirect_stdout(io.StringIO()) as stdout, redirect_stderr(io.StringIO()):
                self.assertEqual(0, acf.main(["continuation", "operation", *suffix, "--help"]))
                help_text = stdout.getvalue()
                if suffix == ["recover"]:
                    self.assertIn("--operation-id", help_text)
                    self.assertNotIn("--request-id", help_text)
                    self.assertNotIn("--owner-file", help_text)
                elif suffix == ["abort"]:
                    self.assertIn("--operation-id", help_text)
                    self.assertIn("--owner-file", help_text)
                    self.assertNotIn("--request-id", help_text)
                elif suffix:
                    self.assertIn("--operation-id", help_text)
                    self.assertIn("--request-id", help_text)
                else:
                    self.assertIn(
                        "{find,status,diagnose,recover,abort}",
                        help_text,
                    )
                    for excluded in ("list", "index", "resolve"):
                        self.assertNotIn(excluded, help_text)

    def test_request_lookup_terminal_real_disk_preserves_both_outcomes(self) -> None:
        for terminal in ("committed", "aborted"):
            with self.subTest(terminal=terminal):
                runtime, package, receipt = self.fixture(terminal=terminal)
                for command in ("find", "status", "diagnose"):
                    code, result = self.query(command, "--request-id", package["client_request_id"])
                    self.assertEqual(0, code)
                    self.assertEqual("present", result["operation_existence"])
                    self.assertEqual("no_action", result["routing"])
                    self.assertEqual(terminal, result["operation"]["operation_state"])
                    for field in result["historical_result"]:
                        self.assertEqual(receipt[field], result["historical_result"][field])
                # The next subcase uses the same deterministic identity with fresh bytes.
                for path in sorted(
                    self.runtime_tree_entries(runtime),
                    key=lambda item: (
                        len(item.relative_to(runtime).parts),
                        item.relative_to(runtime).as_posix(),
                    ),
                    reverse=True,
                ):
                    if path.is_file():
                        path.unlink()
                    else:
                        path.rmdir()

    def test_operation_lookup_nonterminal_real_disk(self) -> None:
        _, package, _ = self.fixture(guard=True)
        for command in ("find", "status", "diagnose"):
            code, result = self.query(command, "--operation-id", package["operation_id"])
            self.assertEqual(0, code)
            self.assertEqual("present", result["operation_existence"])
            self.assertEqual("prepared", result["operation"]["operation_state"])
            self.assertEqual(package["original_plan_digest"], result["operation"]["active_plan_digest"])
            self.assertTrue(result["transaction"]["requires_recovery"])
            self.assertTrue(result["review_required"])
            self.assertEqual("review", result["routing"])
            self.assertFalse(result["historical_result"]["business_committed"])

    def test_candidate_without_guard_reports_review_without_inventing_guard(self) -> None:
        _, package, _ = self.fixture()
        code, result = self.query("find", "--operation-id", package["operation_id"])
        self.assertEqual(0, code)
        self.assertEqual("candidate_published", result["operation"]["operation_state"])
        self.assertEqual("none", result["transaction"]["guard_state"])
        self.assertFalse(result["transaction"]["requires_recovery"])
        self.assertEqual("review", result["routing"])

    def test_exact_authoritative_not_found_exit_2(self) -> None:
        transaction = continuation_transaction
        runtime = self.runtime()
        transaction.initialize_lookup_authority_record(runtime, transaction.build_initial_lookup_authority(
            task_instance_id="task-instance-1", updated_at=self.timestamp,
        ))
        for name in ("find", "status", "diagnose"):
            for identity in ("--operation-id", "--request-id"):
                with self.subTest(command=name, identity=identity):
                    code, result = self.query(name, identity, "missing")
                    self.assertEqual(2, code)
                    self.assertEqual("operation_not_found", result["error_code"])
                    self.assertEqual("absent", result["operation_existence"])
                    self.assertEqual("none", result["operation"]["operation_state"])
                    self.assertEqual("no_action", result["routing"])

    def test_missing_request_requires_clean_lookup_authority_for_absence(self) -> None:
        transaction = continuation_transaction
        runtime = self.runtime()
        code, result = self.query("find", "--request-id", "missing")
        self.assertEqual(4, code)
        self.assertEqual("operation_lookup_incomplete", result["error_code"])
        self.assertEqual("unknown", result["operation_existence"])

        transaction.initialize_lookup_authority_record(
            runtime,
            transaction.build_initial_lookup_authority(
                task_instance_id="task-instance-1",
                updated_at=self.timestamp,
            ),
        )
        code, result = self.query("find", "--request-id", "missing")
        self.assertEqual(2, code)
        self.assertEqual("operation_not_found", result["error_code"])
        self.assertEqual("absent", result["operation_existence"])

    def test_query_observation_is_inside_one_task_state_lock(self) -> None:
        transaction = continuation_transaction
        self.runtime()
        lock_active = False

        @contextmanager
        def observed_lock(_path, *, timeout_seconds=10.0):
            nonlocal lock_active
            self.assertEqual(
                continuation_recovery_commands.INITIAL_GUARD_RECOVERY_LOCK_TIMEOUT_SECONDS,
                timeout_seconds,
            )
            self.assertFalse(lock_active)
            lock_active = True
            try:
                yield
            finally:
                lock_active = False

        def lookup(_runtime_root, operation_id):
            self.assertTrue(lock_active)
            return {
                "status": "absent",
                "operation_id": operation_id,
                "candidate_marker_locator": transaction.candidate_marker_locator(operation_id),
                "terminal_receipt_locator": transaction.terminal_receipt_locator(operation_id),
                "candidate_marker": None,
                "terminal_receipt": None,
            }

        from ai_context_framework.commands import continuation_recovery as continuation_recovery_commands
        with patch.object(continuation, "_state_lock", side_effect=observed_lock), patch.object(
            transaction,
            "direct_lookup_operation",
            side_effect=lookup,
        ):
            code, result = self.query("status", "--operation-id", "missing")
        self.assertEqual(2, code)
        self.assertEqual("operation_not_found", result["error_code"])
        self.assertFalse(lock_active)

    def test_query_state_busy_is_bounded_read_only_retry(self) -> None:
        transaction = continuation_transaction
        self.runtime()

        def busy_lock(_path, *, timeout_seconds=10.0):
            raise continuation.ContinuationBusy("query state lock is busy")

        with patch.object(continuation, "_state_lock", side_effect=busy_lock), patch.object(
            transaction,
            "direct_lookup_operation",
        ) as lookup:
            code, result = self.query("status", "--operation-id", "missing")
        lookup.assert_not_called()
        self.assertEqual(3, code)
        self.assertEqual("state_busy", result["error_code"])
        self.assertEqual("retry_same_request", result["routing"])
        self.assertEqual("unknown", result["operation_existence"])
        self.assertEqual("none", result["operation"]["operation_state"])
        self.assertFalse(result["review_required"])

    def test_missing_task_lock_is_lookup_incomplete(self) -> None:
        runtime = self.runtime()
        paths = continuation._paths(self.root, "WS900")
        paths["lock"].unlink()
        code, result = self.query("status", "--operation-id", "missing")
        self.assertEqual(4, code)
        self.assertEqual("operation_lookup_incomplete", result["error_code"])
        self.assertEqual("unknown", result["operation_existence"])

    def test_real_corrupt_or_missing_lookup_never_becomes_not_found(self) -> None:
        transaction = continuation_transaction
        runtime = self.runtime()
        for locator in (None, transaction.terminal_receipt_locator("missing"), "lookup-authority.json"):
            if locator:
                path = runtime / locator
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"{corrupt")
            for name in ("find", "status", "diagnose"):
                code, result = self.query(name, "--operation-id", "missing")
                self.assertEqual(4, code)
                self.assertEqual("operation_lookup_incomplete", result["error_code"])
                self.assertEqual("unknown", result["operation_existence"])
                self.assertEqual("none", result["operation"]["operation_state"])
                self.assertEqual("review", result["routing"])
                self.assertTrue(result["review_required"])
                self.assertTrue(result["next_actions"])
            if locator:
                path.unlink()
        path = runtime / transaction.caller_request_locator("missing")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"[]")
        code, result = self.query("find", "--request-id", "missing")
        self.assertEqual(4, code)
        self.assertEqual("operation_lookup_incomplete", result["error_code"])

    def test_diagnose_suggestions_are_read_only(self) -> None:
        _, package, _ = self.fixture(terminal="committed", cleanup=False)
        code, result = self.query("diagnose", "--operation-id", package["operation_id"])
        self.assertEqual(0, code)
        self.assertTrue(result["historical_result"]["business_committed"])
        self.assertEqual("review", result["routing"])
        self.assertTrue(result["next_actions"])
        self.assertIn("preserve_evidence_before_repair", result["next_actions"])

    def test_none_both_and_invalid_identifiers_return_formal_input_error(self) -> None:
        for name in ("find", "status", "diagnose"):
            for flags in ([], ["--operation-id", "one", "--request-id", "two"],
                          *[[flag, identity] for flag in ("--operation-id", "--request-id")
                            for identity in ("", "../escape", "a/b", "a:b", "CON", "trailing.", "x" * 257)]):
                with self.subTest(command=name, flags=flags):
                    with patch.object(continuation_transaction, "direct_lookup_operation") as operation_lookup, patch.object(continuation_transaction, "direct_lookup_request") as request_lookup:
                        code, result = self.query(name, *flags)
                    self.assertEqual(2, code)
                    self.assertEqual("input_invalid", result["error_code"])
                    self.assertEqual("fail_closed", result["routing"])
                    operation_lookup.assert_not_called()
                    request_lookup.assert_not_called()

    def test_lookup_exceptions_are_deliberate_and_zero_creation(self) -> None:
        transaction = continuation_transaction
        self.runtime()
        for exception, code, error in (
            (transaction.ContinuationLookupIncomplete("partial"), 4, "operation_lookup_incomplete"),
            (transaction.ContinuationCasConflict(Path("record")), 4, "operation_lookup_incomplete"),
            (transaction.ContinuationImmutableConflict(Path("record")), 4, "operation_lookup_incomplete"),
            (transaction.ContinuationCanonicalJsonError("corrupt"), 4, "operation_lookup_incomplete"),
            (transaction.ContinuationRequestInvalid("corrupt"), 4, "operation_lookup_incomplete"),
            (transaction.ContinuationIdempotencyConflict(Path("record")), 2, "idempotency_conflict"),
            (TypeError("must not escape"), 70, "internal_error"),
            (RuntimeError("unexpected"), 70, "internal_error"),
        ):
            with self.subTest(exception=type(exception).__name__):
                with patch.object(transaction, "direct_lookup_operation", side_effect=exception):
                    actual, result = self.query("status", "--operation-id", "missing")
                self.assertEqual(code, actual)
                self.assertEqual(error, result["error_code"])
                self.assertNotIn("Traceback", json.dumps(result))
                self.assertNotIn("TypeError", json.dumps(result))

    def test_terminal_own_guard_is_observed_without_cleanup(self) -> None:
        runtime, package, receipt = self.fixture(terminal="aborted", guard=True)
        code, result = self.query("status", "--operation-id", package["operation_id"])
        self.assertEqual(0, code)
        self.assertEqual("aborted", result["operation"]["operation_state"])
        self.assertEqual("recover", result["routing"])
        self.assertTrue(result["transaction"]["requires_recovery"])
        cleanup_path = runtime / "transactions" / package["operation_id"] / "cleanup.json"
        cleanup_path.write_bytes(b"{corrupt")
        code, result = self.query("diagnose", "--operation-id", package["operation_id"])
        self.assertEqual(5, code)
        self.assertEqual("transaction_corrupt", result["error_code"])
        self.assertEqual(receipt["receipt_digest"], result["historical_result"]["receipt_digest"])
        self.assertEqual("present", result["operation_existence"])

    def test_terminal_recover_clears_exact_aborted_guard_and_replays(self) -> None:
        runtime, package, receipt, _ = self.terminal_recover_fixture("aborted")
        original = continuation_transaction.recover_terminal_own_guard
        with patch.object(
            continuation_transaction,
            "recover_terminal_own_guard",
            wraps=original,
        ) as recover_terminal:
            code, result, _, after = self.recover(package["operation_id"])
        self.assertEqual(0, code)
        recover_terminal.assert_called_once()
        self.assertEqual("resumed", result["call_disposition"])
        self.assertEqual("aborted", result["operation"]["operation_state"])
        self.assertEqual(
            receipt["receipt_digest"],
            result["historical_result"]["receipt_digest"],
        )
        self.assertEqual("not_required", result["cleanup"]["state"])
        self.assertEqual("operation_owned", result["cleanup"]["reservation_state"])
        self.assertEqual("no_action", result["routing"])
        self.assertEqual(
            {
                f"transactions/{package['operation_id']}/cleanup.json",
                "lookup-authority.json",
                continuation_transaction.TRANSACTION_GUARD_LOCATOR,
            },
            set(result["runtime_changed_files"]),
        )
        self.assertFalse(
            (runtime / continuation_transaction.TRANSACTION_GUARD_LOCATOR).exists()
        )

        code, replay, before_replay, after_replay = self.recover(
            package["operation_id"]
        )
        self.assertEqual(0, code)
        self.assertEqual("replayed", replay["call_disposition"])
        self.assertEqual([], replay["runtime_changed_files"])
        self.assertEqual(after, before_replay)
        self.assertEqual(before_replay, after_replay)

    def test_terminal_recover_committed_guard_records_pending_cleanup(self) -> None:
        runtime, package, receipt, _ = self.terminal_recover_fixture("committed")
        code, result, _, _ = self.recover(package["operation_id"])
        self.assertEqual(0, code)
        self.assertEqual("resumed", result["call_disposition"])
        self.assertEqual("committed", result["operation"]["operation_state"])
        self.assertIs(True, result["historical_result"]["business_committed"])
        self.assertEqual(
            receipt["receipt_digest"],
            result["historical_result"]["receipt_digest"],
        )
        self.assertEqual("pending", result["cleanup"]["state"])
        self.assertTrue(result["review_required"])
        self.assertEqual("review", result["routing"])
        self.assertFalse(
            (runtime / continuation_transaction.TRANSACTION_GUARD_LOCATOR).exists()
        )

    def test_terminal_recover_preserves_successor_guard_without_calling_repair(self) -> None:
        runtime, package, receipt, guard = self.terminal_recover_fixture("aborted")
        successor = dict(
            guard,
            operation_id="b" * 64,
            client_request_id="successor-request",
            lease_id="successor-lease",
            generation=guard["generation"] + 1,
        )
        successor["guard_digest"] = continuation_transaction.transaction_guard_digest(
            successor
        )
        guard_path = runtime / continuation_transaction.TRANSACTION_GUARD_LOCATOR
        guard_path.write_bytes(continuation_transaction.canonical_json_bytes(successor))
        with patch.object(
            continuation_transaction,
            "recover_terminal_own_guard",
        ) as recover_terminal:
            code, result, before, after = self.recover(package["operation_id"])
        self.assertEqual(4, code)
        recover_terminal.assert_not_called()
        self.assertEqual(before, after)
        self.assertEqual("transaction_restricted", result["error_code"])
        self.assertEqual("conflict", result["call_disposition"])
        self.assertEqual("review", result["routing"])
        self.assertEqual(
            successor["operation_id"],
            result["transaction"]["guard_operation_id"],
        )
        self.assertEqual(
            receipt["receipt_digest"],
            result["historical_result"]["receipt_digest"],
        )
        self.assertEqual([], result["runtime_changed_files"])
        self.assertEqual(
            successor,
            json.loads(guard_path.read_bytes()),
        )

    def test_terminal_recover_rejects_nonterminal_candidate_without_mutation(self) -> None:
        _, package, _ = self.fixture(guard=True)
        code, result, before, after = self.recover(package["operation_id"])
        self.assertEqual(5, code)
        self.assertEqual(before, after)
        self.assertEqual("transaction_corrupt", result["error_code"])
        self.assertEqual("conflict", result["call_disposition"])
        self.assertEqual("present", result["operation_existence"])
        self.assertEqual("prepared", result["operation"]["operation_state"])
        self.assertEqual([], result["runtime_changed_files"])

    def test_initial_guard_recover_drives_branch1_branch2_branch3_under_one_lock(self) -> None:
        from ai_context_framework.commands import continuation_operation as operation_commands

        runtime, package, _, _, guard = self.initial_guard_recovery_fixture("branch1")
        evidence = self.initial_guard_runtime_evidence(package)
        with patch.object(
            operation_commands,
            "_collect_initial_guard_runtime_evidence",
            return_value=evidence,
        ) as collect_runtime:
            code, result, before, after = self.recover(package["operation_id"])
        self.assertEqual(0, code)
        self.assertNotEqual(before, after)
        self.assertGreaterEqual(collect_runtime.call_count, 3)
        self.assertEqual("resumed", result["call_disposition"])
        self.assertEqual("no_action", result["routing"])
        self.assertFalse(result["review_required"])
        self.assertFalse(result["transaction"]["requires_recovery"])
        self.assertEqual("all_before", result["transaction"]["transaction_integrity"])
        self.assertEqual("operation_owned", result["cleanup"]["reservation_state"])
        self.assertEqual(
            {
                "lookup-authority.json",
                continuation_transaction.TRANSACTION_GUARD_LOCATOR,
                f"transactions/{package['operation_id']}/guard-publication.json",
            },
            set(result["runtime_changed_files"]),
        )
        publication = continuation_transaction.validate_guard_publication_progress_record(
            json.loads(
                (
                    runtime
                    / "transactions"
                    / package["operation_id"]
                    / "guard-publication.json"
                ).read_bytes()
            )
        )
        self.assertEqual("published", publication["state"])
        live_guard = continuation_transaction.validate_transaction_guard(
            json.loads(
                (runtime / continuation_transaction.TRANSACTION_GUARD_LOCATOR).read_bytes()
            )
        )
        self.assertEqual(guard["guard_digest"], live_guard["guard_digest"])
        authority = continuation_transaction.validate_lookup_authority(
            json.loads((runtime / "lookup-authority.json").read_bytes())
        )
        self.assertEqual(("clean", None), (authority["state"], authority["pending"]))

    def test_initial_guard_recover_resumes_exact_branch2_response_loss(self) -> None:
        from ai_context_framework.commands import continuation_operation as operation_commands

        runtime, package, _, _, _ = self.initial_guard_recovery_fixture("branch2")
        evidence = self.initial_guard_runtime_evidence(package)
        with patch.object(
            operation_commands,
            "_collect_initial_guard_runtime_evidence",
            return_value=evidence,
        ):
            code, result, before, after = self.recover(package["operation_id"])
        self.assertEqual(0, code)
        self.assertNotEqual(before, after)
        self.assertEqual("resumed", result["call_disposition"])
        self.assertEqual(
            {
                continuation_transaction.TRANSACTION_GUARD_LOCATOR,
                "lookup-authority.json",
                f"transactions/{package['operation_id']}/guard-publication.json",
            },
            set(result["runtime_changed_files"]),
        )
        publication = json.loads(
            (
                runtime
                / "transactions"
                / package["operation_id"]
                / "guard-publication.json"
            ).read_bytes()
        )
        self.assertEqual("published", publication["state"])

    def test_initial_guard_branch3_completes_with_known_review_only_drift(self) -> None:
        from ai_context_framework.commands import continuation_operation as operation_commands

        runtime, package, _, _, _ = self.initial_guard_recovery_fixture("branch3")
        evidence = self.initial_guard_runtime_evidence(
            package,
            owner_status="invalid",
            observation_status="review",
        )
        with patch.object(
            operation_commands,
            "_collect_initial_guard_runtime_evidence",
            return_value=evidence,
        ):
            code, result, before, after = self.recover(package["operation_id"])
        self.assertEqual(0, code)
        self.assertNotEqual(before, after)
        self.assertEqual("resumed", result["call_disposition"])
        self.assertEqual("review", result["routing"])
        self.assertTrue(result["review_required"])
        self.assertTrue(result["transaction"]["requires_recovery"])
        self.assertFalse(result["authorization"]["credential_authenticated"])
        self.assertIn("effect_observation", result)
        self.assertEqual(
            [f"transactions/{package['operation_id']}/guard-publication.json"],
            result["runtime_changed_files"],
        )
        publication = json.loads(
            (
                runtime
                / "transactions"
                / package["operation_id"]
                / "guard-publication.json"
            ).read_bytes()
        )
        self.assertEqual("published", publication["state"])

    def test_initial_guard_published_replay_is_zero_write(self) -> None:
        from ai_context_framework.commands import continuation_operation as operation_commands

        _, package, _, _, _ = self.initial_guard_recovery_fixture("published")
        evidence = self.initial_guard_runtime_evidence(package)
        with patch.object(
            operation_commands,
            "_collect_initial_guard_runtime_evidence",
            return_value=evidence,
        ):
            code, result, before, after = self.recover(package["operation_id"])
        self.assertEqual(0, code)
        self.assertEqual(before, after)
        self.assertEqual("replayed", result["call_disposition"])
        self.assertEqual("no_action", result["routing"])
        self.assertEqual([], result["runtime_changed_files"])

    def test_initial_guard_unknown_fresh_evidence_is_zero_write(self) -> None:
        from ai_context_framework.commands import continuation_operation as operation_commands

        runtime, package, _, _, _ = self.initial_guard_recovery_fixture("branch3")
        evidence = self.initial_guard_runtime_evidence(
            package,
            owner_status="unknown",
            observation_status="unknown",
        )
        with patch.object(
            operation_commands,
            "_collect_initial_guard_runtime_evidence",
            return_value=evidence,
        ):
            code, result, before, after = self.recover(package["operation_id"])
        self.assertEqual(4, code)
        self.assertEqual(before, after)
        self.assertEqual("operation_lookup_incomplete", result["error_code"])
        self.assertEqual("indeterminate", result["call_disposition"])
        self.assertEqual([], result["runtime_changed_files"])
        publication = json.loads(
            (
                runtime
                / "transactions"
                / package["operation_id"]
                / "guard-publication.json"
            ).read_bytes()
        )
        self.assertEqual("publish_intent", publication["state"])

    def test_initial_guard_branch2_reports_known_writes_before_unknown_branch3(self) -> None:
        from ai_context_framework.commands import continuation_operation as operation_commands

        runtime, package, _, _, _ = self.initial_guard_recovery_fixture("branch2")
        evidence = self.initial_guard_runtime_evidence(
            package,
            owner_status="unknown",
            observation_status="unknown",
        )
        with patch.object(
            operation_commands,
            "_collect_initial_guard_runtime_evidence",
            return_value=evidence,
        ):
            code, result, before, after = self.recover(package["operation_id"])
        self.assertEqual(4, code)
        self.assertNotEqual(before, after)
        self.assertEqual("operation_lookup_incomplete", result["error_code"])
        self.assertEqual("indeterminate", result["call_disposition"])
        self.assertEqual(
            {
                continuation_transaction.TRANSACTION_GUARD_LOCATOR,
                "lookup-authority.json",
            },
            set(result["runtime_changed_files"]),
        )
        self.assertEqual("all_before", result["transaction"]["transaction_integrity"])
        self.assertTrue(
            (runtime / continuation_transaction.TRANSACTION_GUARD_LOCATOR).exists()
        )
        publication = json.loads(
            (
                runtime
                / "transactions"
                / package["operation_id"]
                / "guard-publication.json"
            ).read_bytes()
        )
        self.assertEqual("publish_intent", publication["state"])

    def test_initial_guard_branch1_invalid_owner_is_zero_write(self) -> None:
        from ai_context_framework.commands import continuation_operation as operation_commands

        runtime, package, _, _, _ = self.initial_guard_recovery_fixture("branch1")
        evidence = self.initial_guard_runtime_evidence(
            package,
            owner_status="invalid",
        )
        with patch.object(
            operation_commands,
            "_collect_initial_guard_runtime_evidence",
            return_value=evidence,
        ):
            code, result, before, after = self.recover(package["operation_id"])
        self.assertEqual(3, code)
        self.assertEqual(before, after)
        self.assertEqual("authorization_required", result["error_code"])
        self.assertEqual("preflight_rejected", result["call_disposition"])
        self.assertFalse(
            (runtime / continuation_transaction.TRANSACTION_GUARD_LOCATOR).exists()
        )
        authority = json.loads((runtime / "lookup-authority.json").read_bytes())
        self.assertEqual(("clean", None), (authority["state"], authority["pending"]))

    def test_initial_guard_runtime_collector_requires_fresh_legacy_admission(self) -> None:
        from ai_context_framework.commands import continuation_operation as operation_commands
        from ai_context_framework import continuation_recovery
        from tests.test_continuation_execution import ContinuationExecutionTests

        init_code, init_payload, init_stderr = self.run_raw_json([
            "continuation",
            "init",
            str(self.root),
            "--task-id",
            "WS900",
            "--title",
            "Continuation test",
            "--objective",
            "Validate model-agnostic bounded continuation.",
            "--next-action",
            "Run gate one.",
            "--plan-ref",
            "docs/ai/active/Task_Plan.md",
        ])
        self.assertEqual((0, ""), (init_code, init_stderr), init_payload)
        code, claim, stderr = self.run_raw_json([
            "continuation",
            "claim",
            str(self.root),
            "--task-id",
            "WS900",
            "--runner-id",
            "collector-test",
        ])
        self.assertEqual((0, ""), (code, stderr))
        runtime = continuation._task_parent(self.root) / "WS900"
        lease = json.loads((runtime / "lease.json").read_bytes())
        head = self._git("rev-parse", "HEAD").stdout.strip()
        effect_projection = continuation_transaction.build_effect_journal_projection(
            0,
            [],
        )
        effect_snapshot = continuation_transaction.build_effect_snapshot(
            effect_projection,
            sampled_at="2026-10-09T02:00:06Z",
        )
        package = ContinuationExecutionTests._protocol_v2_transaction_package()
        package.update({
            "task_id": "WS900",
            "lease_id": lease["lease_id"],
            "generation": lease["generation"],
            "expected_head": head,
            "credential_verifier_digest": lease["fence_token_hash"],
            "effect_snapshot_digest": effect_snapshot["snapshot_digest"],
            "durability_level": "P",
        })
        package["package_digest"] = continuation_transaction.transaction_package_digest(
            package
        )
        self.write_reservation_pair(runtime, package)
        plan = continuation_recovery.build_initial_guard_recovery_plan(
            continuation_transaction.InitialGuardRecoveryPrefixDecision(
                "branch1_needs_fresh_gates",
                "test",
            )
        )
        locked = SimpleNamespace(
            root=self.root,
            runtime_root=runtime,
            snapshot=SimpleNamespace(package=package),
            plan=plan,
        )

        def sample_workspace(root: Path, *, sampled_at: str):
            self.assertEqual(self.root, root)
            self.assertTrue(sampled_at)
            return SimpleNamespace(
                head=head,
                workspace_fingerprint=package["prepared_workspace_fingerprint"],
                workspace_snapshot_digest=(
                    package["prepared_workspace_snapshot_digest"]
                ),
            )

        denied_admission = continuation_legacy_writer.LegacyWriterAdmission(
            admitted=False,
            verified_proofs=(),
            warnings=("legacy_writer_not_isolated",),
            references=(),
            probes=(),
        )
        evidence = operation_commands._collect_initial_guard_runtime_evidence(
            continuation,
            locked,
            sample_current_workspace=sample_workspace,
            verify_legacy_writer_admission=lambda _root, _runtime: denied_admission,
        )
        self.assertEqual("valid", evidence.owner_status)
        self.assertEqual("unknown", evidence.observation_status)
        self.assertEqual("active", evidence.lease_state)
        self.assertTrue(evidence.credential_authenticated)
        self.assertEqual("operation_owned", evidence.reservation_state)
        self.assertEqual(0, evidence.effect_observation["unresolved_effect_count"])
        self.assertEqual(
            {
                "owner_capability_credential_lease_generation",
                "current_owner_capability_credential_status",
                "workspace_head_effect",
                "fresh_workspace_effect_observation",
                "concurrent_writer_excluded",
            },
            set(evidence.verified_proofs),
        )
        self.assertEqual(("legacy_writer_not_isolated",), evidence.warnings)

        admitted = continuation_legacy_writer.LegacyWriterAdmission(
            admitted=True,
            verified_proofs=("classification_storage_legacy",),
            warnings=(),
            references=(),
            probes=(),
        )
        admitted_evidence = operation_commands._collect_initial_guard_runtime_evidence(
            continuation,
            locked,
            sample_current_workspace=sample_workspace,
            verify_legacy_writer_admission=lambda _root, _runtime: admitted,
        )
        self.assertEqual("clean", admitted_evidence.observation_status)
        self.assertIn(
            "classification_storage_legacy",
            admitted_evidence.verified_proofs,
        )
        self.assertEqual((), admitted_evidence.warnings)

    def test_original_recovery_states_reach_prepared_and_replay(self) -> None:
        from ai_context_framework.commands import continuation_operation as operation_commands

        for state in ("needs_recovery", "needs_workspace_review", "needs_review"):
            with self.subTest(state=state):
                runtime, package, _, current = self.original_guard_recovery_fixture(
                    state
                )
                control = {
                    "task_id": package["task_id"],
                    "generation": package["generation"],
                }
                owner = (
                    "valid",
                    package["generation"],
                    "active",
                    True,
                    (),
                )
                with (
                    patch.object(continuation, "_load_control", return_value=control),
                    patch.object(
                        operation_commands,
                        "_observe_initial_guard_owner",
                        return_value=owner,
                    ),
                ):
                    code, result, before, after = self.recover(
                        package["operation_id"]
                    )
                self.assertEqual(0, code)
                self.assertNotEqual(before, after)
                self.assertEqual("resumed", result["call_disposition"])
                self.assertEqual("prepared", result["operation"]["operation_state"])
                self.assertEqual("no_action", result["routing"])
                self.assertFalse(result["review_required"])
                self.assertFalse(result["transaction"]["requires_recovery"])
                self.assertEqual(
                    "all_before", result["transaction"]["transaction_integrity"]
                )
                final_guard = continuation_transaction.validate_transaction_guard(
                    json.loads(
                        (
                            runtime
                            / continuation_transaction.TRANSACTION_GUARD_LOCATOR
                        ).read_bytes()
                    )
                )
                self.assertEqual(3, final_guard["guard_revision"])
                self.assertEqual("prepared", final_guard["state"])
                self.assertEqual(
                    current["guard_digest"], final_guard["previous_guard_digest"]
                )
                expected_changes = {
                    continuation_transaction.TRANSACTION_GUARD_LOCATOR,
                    "lookup-authority.json",
                    (
                        f"transactions/{package['operation_id']}/guard-history/"
                        f"3/{final_guard['guard_digest']}.json"
                    ),
                }
                self.assertEqual(
                    expected_changes, set(result["runtime_changed_files"])
                )
                replay_owner = (
                    "invalid",
                    package["generation"],
                    "absent",
                    False,
                    (),
                )
                with (
                    patch.object(continuation, "_load_control", return_value=control),
                    patch.object(
                        operation_commands,
                        "_observe_initial_guard_owner",
                        return_value=replay_owner,
                    ),
                ):
                    replay_code, replay, replay_before, replay_after = self.recover(
                        package["operation_id"]
                    )
                self.assertEqual(0, replay_code)
                self.assertEqual("replayed", replay["call_disposition"])
                self.assertEqual([], replay["runtime_changed_files"])
                self.assertEqual(after, replay_before)
                self.assertEqual(replay_before, replay_after)
                for path in sorted(
                    self.runtime_tree_entries(runtime),
                    key=lambda item: (
                        len(item.relative_to(runtime).parts),
                        item.relative_to(runtime).as_posix(),
                    ),
                    reverse=True,
                ):
                    if path.is_file():
                        path.unlink()
                    else:
                        path.rmdir()

    def test_original_recovery_invalid_owner_is_zero_write(self) -> None:
        from ai_context_framework.commands import continuation_operation as operation_commands

        _, package, _, _ = self.original_guard_recovery_fixture("needs_recovery")
        control = {
            "task_id": package["task_id"],
            "generation": package["generation"],
        }
        with (
            patch.object(continuation, "_load_control", return_value=control),
            patch.object(
                operation_commands,
                "_observe_initial_guard_owner",
                return_value=(
                    "invalid",
                    package["generation"],
                    "absent",
                    False,
                    (),
                ),
            ),
        ):
            code, result, before, after = self.recover(package["operation_id"])
        self.assertEqual(3, code)
        self.assertEqual(before, after)
        self.assertEqual("authorization_required", result["error_code"])
        self.assertEqual("refresh_authority", result["routing"])
        self.assertEqual("preflight_rejected", result["call_disposition"])

    def test_original_recovery_resumes_exact_guard_update_pending(self) -> None:
        from ai_context_framework.commands import continuation_operation as operation_commands

        runtime, package, _, current = self.original_guard_recovery_fixture(
            "needs_recovery"
        )
        successor, _ = self.stage_original_recovery_pending(
            runtime,
            package,
            current,
            publish_live=False,
        )
        control = {
            "task_id": package["task_id"],
            "generation": package["generation"],
        }
        with (
            patch.object(continuation, "_load_control", return_value=control),
            patch.object(
                operation_commands,
                "_observe_initial_guard_owner",
                return_value=(
                    "valid",
                    package["generation"],
                    "active",
                    True,
                    (),
                ),
            ),
        ):
            code, result, before, after = self.recover(package["operation_id"])
        self.assertEqual(0, code)
        self.assertNotEqual(before, after)
        self.assertEqual("resumed", result["call_disposition"])
        self.assertEqual(
            {
                continuation_transaction.TRANSACTION_GUARD_LOCATOR,
                "lookup-authority.json",
            },
            set(result["runtime_changed_files"]),
        )
        live = continuation_transaction.validate_transaction_guard(
            json.loads(
                (
                    runtime / continuation_transaction.TRANSACTION_GUARD_LOCATOR
                ).read_bytes()
            )
        )
        self.assertEqual(successor["guard_digest"], live["guard_digest"])
        authority = continuation_transaction.validate_lookup_authority(
            json.loads((runtime / "lookup-authority.json").read_bytes())
        )
        self.assertEqual(("clean", None), (authority["state"], authority["pending"]))

    def test_original_recovery_replays_preexisting_successor_proposal(self) -> None:
        from ai_context_framework.commands import continuation_operation as operation_commands

        runtime, package, _, current = self.original_guard_recovery_fixture(
            "needs_recovery"
        )
        operation_root = runtime / "transactions" / package["operation_id"]
        successor = {
            **current,
            "guard_revision": current["guard_revision"] + 1,
            "guard_digest": "0" * 64,
            "state": "prepared",
            "commit_started": False,
            "commit_started_at": None,
            "updated_at": "2026-10-09T02:02:30Z",
            "previous_guard_digest": current["guard_digest"],
        }
        successor["guard_digest"] = continuation_transaction.transaction_guard_digest(
            successor
        )
        _, locator, durable = continuation_transaction.publish_transaction_guard_proposal(
            operation_root, successor
        )
        proposal_path = operation_root / locator
        proposal_bytes = proposal_path.read_bytes()
        control = {
            "task_id": package["task_id"],
            "generation": package["generation"],
        }
        with (
            patch.object(continuation, "_load_control", return_value=control),
            patch.object(
                operation_commands,
                "_observe_initial_guard_owner",
                return_value=(
                    "valid",
                    package["generation"],
                    "active",
                    True,
                    (),
                ),
            ),
        ):
            code, result, _, _ = self.recover(package["operation_id"])
        self.assertEqual(0, code)
        self.assertEqual("resumed", result["call_disposition"])
        self.assertNotIn(
            f"transactions/{package['operation_id']}/{locator}",
            result["runtime_changed_files"],
        )
        self.assertEqual(proposal_bytes, proposal_path.read_bytes())
        live = continuation_transaction.validate_transaction_guard(
            json.loads(
                (
                    runtime / continuation_transaction.TRANSACTION_GUARD_LOCATOR
                ).read_bytes()
            )
        )
        self.assertEqual(durable, live)

    def test_original_recovery_pending_still_requires_current_owner(self) -> None:
        from ai_context_framework.commands import continuation_operation as operation_commands

        runtime, package, _, current = self.original_guard_recovery_fixture(
            "needs_review"
        )
        self.stage_original_recovery_pending(
            runtime,
            package,
            current,
            publish_live=False,
        )
        control = {
            "task_id": package["task_id"],
            "generation": package["generation"],
        }
        with (
            patch.object(continuation, "_load_control", return_value=control),
            patch.object(
                operation_commands,
                "_observe_initial_guard_owner",
                return_value=(
                    "invalid",
                    package["generation"],
                    "absent",
                    False,
                    (),
                ),
            ),
        ):
            code, result, before, after = self.recover(package["operation_id"])
        self.assertEqual(3, code)
        self.assertEqual(before, after)
        self.assertEqual("authorization_required", result["error_code"])
        authority = continuation_transaction.validate_lookup_authority(
            json.loads((runtime / "lookup-authority.json").read_bytes())
        )
        self.assertEqual("publishing", authority["state"])
        self.assertEqual("update", authority["pending"]["action"])

    def test_original_recovery_completes_lookup_after_live_cas_response_loss(self) -> None:
        from ai_context_framework.commands import continuation_operation as operation_commands

        runtime, package, _, current = self.original_guard_recovery_fixture(
            "needs_review"
        )
        successor, _ = self.stage_original_recovery_pending(
            runtime,
            package,
            current,
            publish_live=True,
        )
        control = {
            "task_id": package["task_id"],
            "generation": package["generation"],
        }
        with (
            patch.object(continuation, "_load_control", return_value=control),
            patch.object(
                operation_commands,
                "_observe_initial_guard_owner",
                return_value=(
                    "invalid",
                    package["generation"],
                    "absent",
                    False,
                    (),
                ),
            ),
        ):
            code, result, before, after = self.recover(package["operation_id"])
        self.assertEqual(0, code)
        self.assertNotEqual(before, after)
        self.assertEqual("resumed", result["call_disposition"])
        self.assertEqual(["lookup-authority.json"], result["runtime_changed_files"])
        live = continuation_transaction.validate_transaction_guard(
            json.loads(
                (
                    runtime / continuation_transaction.TRANSACTION_GUARD_LOCATOR
                ).read_bytes()
            )
        )
        self.assertEqual(successor["guard_digest"], live["guard_digest"])
        authority = continuation_transaction.validate_lookup_authority(
            json.loads((runtime / "lookup-authority.json").read_bytes())
        )
        self.assertEqual(("clean", None), (authority["state"], authority["pending"]))

    def test_original_recovery_active_resolution_is_zero_write(self) -> None:
        _, package, _, _ = self.original_guard_recovery_fixture(
            "needs_review",
            active_resolution=True,
        )
        code, result, before, after = self.recover(package["operation_id"])
        self.assertEqual(4, code)
        self.assertEqual(before, after)
        self.assertEqual("transaction_restricted", result["error_code"])
        self.assertEqual("preflight_rejected", result["call_disposition"])

    def test_original_recovery_target_third_state_is_zero_write(self) -> None:
        from ai_context_framework.commands import continuation_operation as operation_commands

        runtime, package, _, _ = self.original_guard_recovery_fixture(
            "needs_workspace_review"
        )
        (runtime / "state.json").write_bytes(b"third-state")
        control = {
            "task_id": package["task_id"],
            "generation": package["generation"],
        }
        with (
            patch.object(continuation, "_load_control", return_value=control),
            patch.object(
                operation_commands,
                "_observe_initial_guard_owner",
                return_value=(
                    "valid",
                    package["generation"],
                    "active",
                    True,
                    (),
                ),
            ),
        ):
            code, result, before, after = self.recover(package["operation_id"])
        self.assertEqual(4, code)
        self.assertEqual(before, after)
        self.assertEqual("transaction_restricted", result["error_code"])
        self.assertIn("review_target_before_images", result["next_actions"])

    def test_original_recovery_unrelated_lookup_pending_is_zero_write(self) -> None:
        from ai_context_framework.commands import continuation_operation as operation_commands

        runtime, package, _, current = self.original_guard_recovery_fixture(
            "needs_recovery"
        )
        authority = continuation_transaction.validate_lookup_authority(
            json.loads((runtime / "lookup-authority.json").read_bytes())
        )
        unrelated = continuation_transaction.advance_lookup_authority_to_publishing_create(
            authority,
            operation_id="other-operation",
            namespace="candidate",
            record_locator="candidate-markers/other-operation.json",
            new_record_digest="f" * 64,
            staged_record_locator="transactions/other-operation/candidate.json",
            updated_at="2026-10-09T02:04:00Z",
        )
        continuation_transaction.persist_lookup_authority_cas(
            runtime, authority, unrelated
        )
        control = {
            "task_id": package["task_id"],
            "generation": package["generation"],
        }
        with (
            patch.object(continuation, "_load_control", return_value=control),
            patch.object(
                operation_commands,
                "_observe_initial_guard_owner",
                return_value=(
                    "valid",
                    package["generation"],
                    "active",
                    True,
                    (),
                ),
            ),
        ):
            code, result, before, after = self.recover(package["operation_id"])
        self.assertEqual(4, code)
        self.assertEqual(before, after)
        self.assertEqual("operation_lookup_incomplete", result["error_code"])
        successor_dir = (
            runtime
            / "transactions"
            / package["operation_id"]
            / "guard-history"
            / str(current["guard_revision"] + 1)
        )
        self.assertFalse(successor_dir.exists())

    def test_original_recovery_invalid_publication_lineage_is_zero_write(self) -> None:
        from ai_context_framework.commands import continuation_operation as operation_commands

        runtime, package, initial, _ = self.original_guard_recovery_fixture(
            "needs_review"
        )
        publication_path = (
            runtime
            / "transactions"
            / package["operation_id"]
            / "guard-publication.json"
        )
        publication = continuation_transaction.validate_guard_publication_progress_record(
            json.loads(publication_path.read_bytes())
        )
        publication["published_guard_digest"] = "f" * 64
        publication["record_digest"] = continuation_transaction.guard_publication_digest(
            publication
        )
        publication = continuation_transaction.validate_guard_publication_progress_record(
            publication
        )
        publication_path.write_bytes(
            continuation_transaction.canonical_json_bytes(publication)
        )
        self.assertNotEqual(
            initial["guard_digest"], publication["published_guard_digest"]
        )
        control = {
            "task_id": package["task_id"],
            "generation": package["generation"],
        }
        with (
            patch.object(continuation, "_load_control", return_value=control),
            patch.object(
                operation_commands,
                "_observe_initial_guard_owner",
                return_value=(
                    "valid",
                    package["generation"],
                    "active",
                    True,
                    (),
                ),
            ),
        ):
            code, result, before, after = self.recover(package["operation_id"])
        self.assertEqual(5, code)
        self.assertEqual(before, after)
        self.assertEqual("transaction_corrupt", result["error_code"])

    def test_original_recovery_missing_consumed_history_is_zero_write(self) -> None:
        from ai_context_framework.commands import continuation_operation as operation_commands

        runtime, package, initial, _ = self.original_guard_recovery_fixture(
            "needs_recovery"
        )
        history_path = (
            runtime
            / "transactions"
            / package["operation_id"]
            / "guard-history"
            / "1"
            / f"{initial['guard_digest']}.json"
        )
        history_path.unlink()
        control = {
            "task_id": package["task_id"],
            "generation": package["generation"],
        }
        with (
            patch.object(continuation, "_load_control", return_value=control),
            patch.object(
                operation_commands,
                "_observe_initial_guard_owner",
                return_value=(
                    "valid",
                    package["generation"],
                    "active",
                    True,
                    (),
                ),
            ),
        ):
            code, result, before, after = self.recover(package["operation_id"])
        self.assertEqual(5, code)
        self.assertEqual(before, after)
        self.assertEqual("transaction_corrupt", result["error_code"])

    def test_original_recovery_rejects_historical_commit_started(self) -> None:
        from ai_context_framework.commands import continuation_operation as operation_commands

        runtime, package, _, committed = self.original_guard_recovery_fixture(
            "needs_recovery",
            commit_started=True,
        )
        operation_root = runtime / "transactions" / package["operation_id"]
        current = {
            **committed,
            "guard_revision": 3,
            "state": "needs_workspace_review",
            "commit_started": False,
            "commit_started_at": None,
            "updated_at": "2026-10-09T02:02:00Z",
            "previous_guard_digest": committed["guard_digest"],
        }
        current["guard_digest"] = continuation_transaction.transaction_guard_digest(
            current
        )
        current = continuation_transaction.validate_transaction_guard(current)
        continuation_transaction.publish_transaction_guard_proposal(
            operation_root, current
        )
        (runtime / continuation_transaction.TRANSACTION_GUARD_LOCATOR).write_bytes(
            continuation_transaction.canonical_json_bytes(current)
        )
        control = {
            "task_id": package["task_id"],
            "generation": package["generation"],
        }
        with (
            patch.object(continuation, "_load_control", return_value=control),
            patch.object(
                operation_commands,
                "_observe_initial_guard_owner",
                return_value=(
                    "valid",
                    package["generation"],
                    "active",
                    True,
                    (),
                ),
            ),
        ):
            code, result, before, after = self.recover(package["operation_id"])
        self.assertEqual(5, code)
        self.assertEqual(before, after)
        self.assertEqual("transaction_corrupt", result["error_code"])

    def test_original_recovery_dynamic_cas_seam_maps_guard_change(self) -> None:
        from ai_context_framework.commands import continuation_operation as operation_commands

        runtime, package, _, _ = self.original_guard_recovery_fixture(
            "needs_review"
        )
        control = {
            "task_id": package["task_id"],
            "generation": package["generation"],
        }
        with (
            patch.object(continuation, "_load_control", return_value=control),
            patch.object(
                operation_commands,
                "_observe_initial_guard_owner",
                return_value=(
                    "valid",
                    package["generation"],
                    "active",
                    True,
                    (),
                ),
            ),
            patch.object(
                continuation_transaction,
                "recover_original_guard_to_prepared",
                side_effect=continuation_transaction.ContinuationCasConflict(
                    runtime / continuation_transaction.TRANSACTION_GUARD_LOCATOR
                ),
            ),
        ):
            code, result, before, after = self.recover(package["operation_id"])
        self.assertEqual(3, code)
        self.assertEqual(before, after)
        self.assertEqual("transaction_guard_changed", result["error_code"])
        self.assertEqual("conflict", result["call_disposition"])

    def test_owner_abort_publishes_receipt_responsibility_and_replays(self) -> None:
        runtime, package, _, owner_file = self.owner_abort_fixture()
        code, result, before, after = self.abort(
            package["operation_id"],
            owner_file,
        )
        self.assertEqual(0, code)
        self.assertNotEqual(before, after)
        self.assertEqual("resumed", result["call_disposition"])
        self.assertEqual("aborted", result["operation"]["operation_state"])
        self.assertEqual(
            "owner_authorized_abort",
            result["historical_result"]["domain_outcome"],
        )
        self.assertFalse(result["historical_result"]["business_committed"])
        self.assertEqual("not_required", result["cleanup"]["state"])
        self.assertEqual("not_required", result["cleanup"]["index_state"])
        self.assertEqual("not_required", result["cleanup"]["handoff_state"])
        self.assertEqual("operation_owned", result["cleanup"]["reservation_state"])
        self.assertEqual("all_before", result["transaction"]["transaction_integrity"])
        self.assertFalse(
            (runtime / continuation_transaction.TRANSACTION_GUARD_LOCATOR).exists()
        )
        self.assertTrue(owner_file.exists())
        self.assertIn(
            continuation_transaction.terminal_receipt_locator(package["operation_id"]),
            result["runtime_changed_files"],
        )
        self.assertIn(
            f"transactions/{package['operation_id']}/cleanup.json",
            result["runtime_changed_files"],
        )

        code, replay, before_replay, after_replay = self.abort(
            package["operation_id"],
            None,
        )
        self.assertEqual(0, code)
        self.assertEqual("replayed", replay["call_disposition"])
        self.assertEqual([], replay["runtime_changed_files"])
        self.assertEqual(after, before_replay)
        self.assertEqual(before_replay, after_replay)

    def test_owner_abort_invalid_context_is_zero_write(self) -> None:
        runtime, package, _, owner_file = self.owner_abort_fixture()
        payload = json.loads(owner_file.read_text(encoding="utf-8"))
        payload["credential"] = "0" * 64
        self._rewrite_owner_context(owner_file, payload)
        code, result, before, after = self.abort(
            package["operation_id"],
            owner_file,
        )
        self.assertEqual(3, code)
        self.assertEqual(before, after)
        self.assertEqual("authorization_required", result["error_code"])
        self.assertEqual("fail_closed", result["routing"])
        self.assertEqual("queried", result["call_disposition"])
        self.assertFalse(result["review_required"])
        self.assertIn(
            "review_existing_transaction_before_retry_or_refresh",
            result["next_actions"],
        )
        self.assertFalse(
            (
                runtime
                / continuation_transaction.terminal_receipt_locator(
                    package["operation_id"]
                )
            ).exists()
        )

    def test_owner_abort_rejects_commit_started_without_mutation(self) -> None:
        runtime, package, guard, owner_file = self.owner_abort_fixture()
        committing = {
            **guard,
            "state": "committing",
            "commit_started": True,
            "commit_started_at": "2026-10-09T02:01:00Z",
        }
        committing["guard_digest"] = (
            continuation_transaction.transaction_guard_digest(committing)
        )
        (runtime / continuation_transaction.TRANSACTION_GUARD_LOCATOR).write_bytes(
            continuation_transaction.canonical_json_bytes(committing)
        )
        code, result, before, after = self.abort(
            package["operation_id"],
            owner_file,
        )
        self.assertEqual(4, code)
        self.assertEqual(before, after)
        self.assertEqual("transaction_restricted", result["error_code"])
        self.assertEqual("queried", result["call_disposition"])

    def test_owner_abort_target_third_state_is_zero_write(self) -> None:
        runtime, package, _, owner_file = self.owner_abort_fixture()
        (runtime / "coordination.json").write_bytes(b"{}")
        code, result, before, after = self.abort(
            package["operation_id"],
            owner_file,
        )
        self.assertEqual(4, code)
        self.assertEqual(before, after)
        self.assertEqual("transaction_restricted", result["error_code"])
        self.assertEqual("review", result["routing"])
        self.assertEqual("queried", result["call_disposition"])
        self.assertFalse(
            (
                runtime
                / continuation_transaction.terminal_receipt_locator(
                    package["operation_id"]
                )
            ).exists()
        )

    def test_owner_abort_receipt_response_loss_resumes_without_owner(self) -> None:
        runtime, package, _, owner_file = self.owner_abort_fixture()
        with patch.object(
            continuation_transaction,
            "recover_terminal_own_guard",
            side_effect=RuntimeError("simulated response loss after receipt"),
        ):
            code, result, _, _ = self.abort(package["operation_id"], owner_file)
        self.assertEqual(70, code)
        self.assertEqual("internal_error", result["error_code"])
        self.assertEqual("indeterminate", result["call_disposition"])
        self.assertIsNone(result["formal_operation_created"])
        receipt_path = (
            runtime
            / continuation_transaction.terminal_receipt_locator(
                package["operation_id"]
            )
        )
        self.assertTrue(receipt_path.exists())
        self.assertTrue(
            (runtime / continuation_transaction.TRANSACTION_GUARD_LOCATOR).exists()
        )

        code, resumed, _, _ = self.abort(package["operation_id"], None)
        self.assertEqual(0, code)
        self.assertEqual("resumed", resumed["call_disposition"])
        self.assertEqual(
            "owner_authorized_abort",
            resumed["historical_result"]["domain_outcome"],
        )
        self.assertFalse(
            (runtime / continuation_transaction.TRANSACTION_GUARD_LOCATOR).exists()
        )

    def test_terminal_recover_requires_exact_operation_identity(self) -> None:
        code, result, before, after = self.recover(None)
        self.assertEqual(2, code)
        self.assertEqual(before, after)
        self.assertEqual("input_invalid", result["error_code"])
        self.assertEqual("preflight_rejected", result["call_disposition"])
        self.assertEqual("fail_closed", result["routing"])

    def test_terminal_recover_busy_lock_is_zero_write_and_retryable(self) -> None:
        _, package, _, _ = self.terminal_recover_fixture("aborted")
        from ai_context_framework.commands import continuation_recovery as recovery_commands

        @contextmanager
        def busy_lock(core, lock_path):
            raise core.ContinuationError(
                "held task lock",
                code="state_busy",
                exit_code=3,
            )
            yield

        with patch.object(
            recovery_commands,
            "_initial_guard_recovery_state_lock",
            new=busy_lock,
        ):
            code, result, before, after = self.recover(package["operation_id"])
        self.assertEqual(3, code)
        self.assertEqual(before, after)
        self.assertEqual("state_busy", result["error_code"])
        self.assertEqual("conflict", result["call_disposition"])
        self.assertEqual("retry_same_request", result["routing"])
        self.assertFalse(result["review_required"])

    def test_terminal_recover_guard_cas_drift_preserves_terminal_history(self) -> None:
        _, package, receipt, _ = self.terminal_recover_fixture("aborted")
        with patch.object(
            continuation_transaction,
            "recover_terminal_own_guard",
            side_effect=continuation_transaction.ContinuationCasConflict(
                Path("transaction_guard.json")
            ),
        ):
            code, result, before, after = self.recover(package["operation_id"])
        self.assertEqual(3, code)
        self.assertEqual(before, after)
        self.assertEqual("transaction_guard_changed", result["error_code"])
        self.assertEqual("conflict", result["call_disposition"])
        self.assertEqual(
            receipt["receipt_digest"],
            result["historical_result"]["receipt_digest"],
        )
        self.assertEqual("present", result["operation_existence"])

    def test_terminal_recover_corrupt_reservation_is_zero_write(self) -> None:
        runtime, package, receipt, _ = self.terminal_recover_fixture("aborted")
        (runtime / "reservation-ledger.json").unlink()
        code, result, before, after = self.recover(package["operation_id"])
        self.assertEqual(5, code)
        self.assertEqual(before, after)
        self.assertEqual("transaction_corrupt", result["error_code"])
        self.assertEqual(
            receipt["receipt_digest"],
            result["historical_result"]["receipt_digest"],
        )
        self.assertEqual("present", result["operation_existence"])

    def test_successor_review_and_unexpected_observation_preserve_history(self) -> None:
        runtime, package, receipt = self.fixture(terminal="committed")
        transaction = continuation_transaction
        guard = transaction.build_initial_transaction_guard(package, updated_at=self.timestamp)
        guard.update(operation_id="successor-operation", state="needs_review")
        guard["guard_digest"] = transaction.transaction_guard_digest(guard)
        (runtime / transaction.TRANSACTION_GUARD_LOCATOR).write_bytes(transaction.canonical_json_bytes(guard))
        code, result = self.query("status", "--operation-id", package["operation_id"])
        self.assertEqual(0, code)
        self.assertEqual("committed", result["operation"]["operation_state"])
        self.assertEqual("successor-operation", result["transaction"]["guard_operation_id"])
        self.assertEqual("review", result["routing"])
        self.assertFalse(result["transaction"]["requires_recovery"])
        from ai_context_framework.commands import continuation_recovery as recovery_commands
        original = recovery_commands._query_record

        def fail_cleanup(root, locator, validator):
            if locator.endswith("/cleanup.json"):
                raise TypeError("unexpected observer failure")
            return original(root, locator, validator)

        with patch.object(recovery_commands, "_query_record", side_effect=fail_cleanup):
            code, result = self.query("status", "--operation-id", package["operation_id"])
        self.assertEqual(70, code)
        self.assertEqual("internal_error", result["error_code"])
        self.assertEqual(receipt["receipt_digest"], result["historical_result"]["receipt_digest"])
        self.assertEqual("present", result["operation_existence"])
        self.assertEqual("fail_closed", result["routing"])
        self.assertIn("review_existing_transaction_before_retry_or_refresh", result["next_actions"])

    def test_request_bound_without_candidate_is_exact_absence(self) -> None:
        runtime, package, _ = self.fixture()
        (runtime / continuation_transaction.candidate_marker_locator(package["operation_id"])).unlink()
        continuation_transaction.initialize_lookup_authority_record(runtime, continuation_transaction.build_initial_lookup_authority(
            task_instance_id=package["task_instance_id"], updated_at=self.timestamp,
        ))
        code, result = self.query("find", "--request-id", package["client_request_id"])
        self.assertEqual(2, code)
        self.assertEqual("operation_not_found", result["error_code"])
        self.assertEqual("absent", result["operation_existence"])
        self.assertEqual(package["operation_id"], result["operation"]["operation_id"])

    def test_terminal_incomplete_reservation_pair_preserves_history(self) -> None:
        runtime, package, receipt = self.fixture(terminal="committed")
        # A ledger without the exact reservation is incomplete, not not_required.
        (runtime / "reservation-ledger.json").write_bytes(b"{}")
        code, result = self.query("diagnose", "--operation-id", package["operation_id"])
        self.assertEqual(5, code)
        self.assertEqual("transaction_corrupt", result["error_code"])
        self.assertEqual(receipt["receipt_digest"], result["historical_result"]["receipt_digest"])
        self.assertEqual("present", result["operation_existence"])
        self.assertEqual("fail_closed", result["routing"])

    def test_terminal_pending_lookup_publication_keeps_review_responsibility(self) -> None:
        runtime, package, receipt = self.fixture(terminal="committed")
        transaction = continuation_transaction
        guard = transaction.build_initial_transaction_guard(package, updated_at=self.timestamp)
        authority = transaction.build_initial_lookup_authority(task_instance_id=package["task_instance_id"], updated_at=self.timestamp)
        authority.update(state="publishing", pending={
            "operation_id": package["operation_id"], "namespace": "guard", "action": "delete",
            "record_locator": transaction.TRANSACTION_GUARD_LOCATOR,
            "expected_record_digest": guard["guard_digest"], "new_record_digest": None,
            "staged_record_locator": None,
        })
        authority["record_revision"] += 1
        authority["authority_revision"] += 1
        authority["record_digest"] = transaction.lookup_authority_record_digest(authority)
        transaction.validate_lookup_authority(authority)
        (runtime / "lookup-authority.json").write_bytes(transaction.canonical_json_bytes(authority))
        code, result = self.query("status", "--operation-id", package["operation_id"])
        self.assertEqual(0, code)
        self.assertEqual("committed", result["operation"]["operation_state"])
        self.assertEqual(receipt["receipt_digest"], result["historical_result"]["receipt_digest"])
        self.assertEqual("review", result["routing"])
        self.assertTrue(result["transaction"]["requires_recovery"])


if __name__ == "__main__":
    unittest.main()
