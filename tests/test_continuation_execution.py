from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import acf
from ai_context_framework import continuation_execution, continuation_recovery, continuation_transaction
from ai_context_framework.commands import continuation
from ai_context_framework.commands import continuation_execution as continuation_execution_commands
from ai_context_framework.commands import continuation_recovery as continuation_recovery_commands
from ai_context_framework.commands import continuation_workspace as continuation_workspace_commands
from tests.windows_teardown import cleanup_temporary_directory, terminate_and_wait


class ContinuationExecutionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._home = tempfile.TemporaryDirectory()
        self._repo = tempfile.TemporaryDirectory()
        self.previous_home = os.environ.get("ACF_HOME")
        os.environ["ACF_HOME"] = self._home.name
        self.root = Path(self._repo.name).resolve()
        self._git("init", "-b", "main")
        self._git("config", "user.name", "ACF Execution Test")
        self._git("config", "user.email", "acf-execution@example.invalid")
        (self.root / "README.md").write_text("continuation execution\n", encoding="utf-8")
        self._git("add", "README.md")
        self._git("commit", "-m", "test: init")

    def tearDown(self) -> None:
        if self.previous_home is None:
            os.environ.pop("ACF_HOME", None)
        else:
            os.environ["ACF_HOME"] = self.previous_home
        cleanup_temporary_directory(self._repo)
        cleanup_temporary_directory(self._home)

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

    @staticmethod
    def _protocol_v2_transaction_package(
        *,
        operation_id: str = "operation-1",
        transaction_epoch: str = "epoch-3",
    ) -> dict[str, object]:
        target_contracts = (
            ("state.json", "write_after"),
            ("rounds.json", "preserve_current"),
            ("workspace.json", "preserve_current"),
            ("last_run.json", "write_after"),
            ("coordination.json", "preserve_current"),
            ("lease.json", "delete_after"),
        )
        targets: list[dict[str, object]] = []
        for ordinal, (logical_target, disposition) in enumerate(target_contracts):
            writes_after = disposition == "write_after"
            targets.append(
                {
                    "logical_target": logical_target,
                    "classification": "canonical_state",
                    "path_safety": "allowlisted",
                    "ordinal": ordinal,
                    "disposition": disposition,
                    "before_state": "absent",
                    "before_digest": None,
                    "before_blob_locator": None,
                    "after_state": "present" if writes_after else "absent",
                    "after_digest": (f"{ordinal + 1:x}" * 64) if writes_after else None,
                    "after_blob_locator": (
                        f"blobs/after-{logical_target}" if writes_after else None
                    ),
                }
            )
        package: dict[str, object] = {
            "schema_version": "acf.continuation.transaction-package.v1",
            "operation_id": operation_id,
            "finalize_scope_id": "finalize-scope-1",
            "task_instance_id": "task-instance-1",
            "task_id": "WS900",
            "client_request_id": "request-1",
            "request_digest": "1" * 64,
            "lease_id": "lease-1",
            "generation": 7,
            "expected_head": "a" * 40,
            "transaction_epoch": transaction_epoch,
            "package_digest": "0" * 64,
            "credential_verifier_digest": "2" * 64,
            "effect_contract_digest": "3" * 64,
            "effect_snapshot_digest": "4" * 64,
            "effect_snapshot_locator": "evidence/effect-snapshot.json",
            "original_plan_digest": "5" * 64,
            "original_plan_locator": "evidence/original-plan.json",
            "target_manifest_digest": "6" * 64,
            "targets": targets,
            "prepared_workspace_fingerprint": "7" * 64,
            "prepared_workspace_snapshot_digest": "8" * 64,
            "reservation_id": "reservation-1",
            "durability_level": "E",
            "storage_reservation_bytes": 4096,
            "cleanup_intent_source": {
                "owner_context_id": None,
                "owner_context_digest": None,
                "runner_id": None,
                "handoff_obligation_id": None,
                "handoff_payload_digest": None,
                "handoff_payload_locator": None,
                "cleanup_intent_digest": "9" * 64,
            },
            "guard_publication_locator": "guard-publication.json",
            "published_at": "2026-10-04T15:00:00+09:00",
            "prepared_workspace_snapshot_locator": "prepared-workspace-components.json",
        }
        package["package_digest"] = continuation_transaction.transaction_package_digest(package)
        return package

    def run_raw_json(self, args: list[str], *, already_json: bool = False) -> tuple[int, dict[str, object], str]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = acf.main(args if already_json else [*args, "--json"])
        raw = stdout.getvalue().strip()
        self.assertTrue(raw, stderr.getvalue())
        return code, json.loads(raw), stderr.getvalue()

    def run_json(self, args: list[str], *, already_json: bool = False) -> tuple[int, dict[str, object], str]:
        effective = self._handle_only_args(args)
        return self.run_raw_json(effective, already_json=already_json)

    def init_and_claim(self) -> tuple[dict[str, object], dict[str, object]]:
        code, initialized, stderr = self.run_json(
            [
                "continuation",
                "init",
                str(self.root),
                "--task-id",
                "WS900",
                "--title",
                "Physical execution test",
                "--objective",
                "Protect a long local process from false stale-owner recovery.",
                "--next-action",
                "Run the supervised process.",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{initialized}")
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
        return initialized, claim

    def owner_flags(self, claim: dict[str, object]) -> list[str]:
        owner_context = claim["owner_context"]
        self.assertIsInstance(owner_context, dict)
        return [
            "--owner-file",
            str(owner_context["handle"]),
        ]

    def test_command_summary_does_not_echo_child_argv_and_allows_public_digests(self) -> None:
        public_digest = "d" * 64
        args = SimpleNamespace(
            child_argv=[
                "worker.exe",
                "--job-id",
                public_digest,
                "--token",
                "page-2",
                "--license",
                "MIT",
                "--paginationToken",
                "next-page-marker",
                "--token=page-3",
                "--license=Apache-2.0",
            ]
        )
        argv = continuation_execution_commands._command_argv(args)
        self.assertEqual(args.child_argv, argv)
        summary = continuation_execution_commands._command_summary(argv)
        self.assertEqual("worker.exe", summary["executable"])
        self.assertEqual(10, summary["argument_count"])
        self.assertFalse(summary["argv_persisted"])
        self.assertNotIn(public_digest, json.dumps(summary, sort_keys=True))

    def test_plain_positional_credential_words_are_not_misclassified_as_credential_options(self) -> None:
        values = ["worker.exe", "password", "authorization", "credential", "token", "license"]
        args = SimpleNamespace(child_argv=values)
        self.assertEqual(values, continuation_execution_commands._command_argv(args))

    def test_bounded_output_capture_discards_oversized_raw_output(self) -> None:
        capture = continuation_execution_commands._BoundedOutputCapture()
        capture.feed(b"x" * (continuation_execution_commands.MAX_CAPTURE_BYTES + 1))
        self.assertTrue(capture.truncated)
        self.assertEqual(
            continuation_execution_commands.TRUNCATED_OUTPUT_REDACTED,
            capture.render_public(),
        )

    def test_execution_refuses_credential_argv_and_redacts_child_output(self) -> None:
        for child_argv in (
            ["worker.exe", "--api-key=flag-secret-sentinel"],
            ["worker.exe", "--password", "space-secret-sentinel"],
            ["worker.exe", "--clientSecret", "do-not-pass-this"],
            ["worker.exe", "--apiSecret", "do-not-pass-this"],
            ["worker.exe", "--bearerToken", "do-not-pass-this"],
            ["worker.exe", "--x-api-key", "do-not-pass-this"],
            ["worker.exe", "--AUTH_TOKEN", "do-not-pass-this"],
            ["worker.exe", "--ID_TOKEN", "do-not-pass-this"],
            ["worker.exe", "--SERVICE_ACCOUNT_TOKEN", "do-not-pass-this"],
            ["worker.exe", "--CI_JOB_TOKEN", "do-not-pass-this"],
            ["worker.exe", "--GH_TOKEN", "do-not-pass-this"],
            ["worker.exe", "--NODE_AUTH_TOKEN", "do-not-pass-this"],
            ["worker.exe", "--github-token", "do-not-pass-this"],
            ["worker.exe", "--npm-token", "do-not-pass-this"],
            ["worker.exe", "--aws-session-token", "do-not-pass-this"],
            ["worker.exe", "--vault-token", "do-not-pass-this"],
        ):
            with self.subTest(child_argv=child_argv):
                with self.assertRaises(continuation.ContinuationError) as raised:
                    continuation_execution_commands._command_argv(
                        SimpleNamespace(child_argv=child_argv)
                    )
                self.assertEqual(
                    "physical_execution_sensitive_argv_refused",
                    raised.exception.code,
                )

        child_script = Path(self._home.name) / "credential-output-child.py"
        child_script.write_text(
            (
                "import json, sys\n"
                "print(json.dumps({'clientSecret': 'child-json-client-sentinel', "
                "'OPENAI_API_KEY': 'child-json-api-sentinel', 'token': 'page-2', "
                "'paginationToken': 'next-page-marker'}))\n"
                "print(\"DATABASE_PASSWORD=child-env-password-sentinel \" "
                "+ \"X-API-Key=child-header-api-sentinel license=MIT\", file=sys.stderr)\n"
                "print('ok')\n"
            ),
            encoding="utf-8",
        )
        _, claim = self.init_and_claim()
        code, result, stderr = self.run_json(
            [
                "continuation",
                "execution",
                "run",
                str(self.root),
                "--task-id",
                "WS900",
                *self.owner_flags(claim),
                "--key",
                "credential-output-redaction-001",
                "--json",
                "--",
                sys.executable,
                str(child_script),
            ],
            already_json=True,
        )
        self.assertEqual(0, code, f"{stderr}\n{result}")
        serialized = json.dumps(result, ensure_ascii=False)
        for sentinel in (
            "child-json-client-sentinel",
            "child-json-api-sentinel",
            "child-env-password-sentinel",
            "child-header-api-sentinel",
        ):
            self.assertNotIn(sentinel, serialized)
        self.assertIn("redacted credential-like value", serialized)
        self.assertIn("page-2", result["child_stdout"])
        self.assertIn("next-page-marker", result["child_stdout"])
        self.assertIn("ok\n", result["child_stdout"])
        self.assertIn("MIT", result["child_stderr"])
        self.assertNotIn("command_argv", result)

    def test_process_identity_rejects_pid_reuse(self) -> None:
        with patch.object(
            continuation_execution,
            "process_start_marker",
            return_value=("live", "marker-a", "process_identity_verified"),
        ):
            identity = continuation_execution.capture_process_identity(321)
        with patch.object(
            continuation_execution,
            "process_start_marker",
            return_value=("live", "marker-b", "process_identity_verified"),
        ):
            probe = continuation_execution.probe_process_identity(identity)
        self.assertFalse(probe["live"])
        self.assertEqual("terminal", probe["status"])
        self.assertEqual("pid_reused_or_process_replaced", probe["reason"])

    @unittest.skipUnless(os.name == "nt", "Windows taskkill /T integration")
    def test_tree_cleanup_terminates_supervised_descendants(self) -> None:
        pid_path = self.root / "grandchild.pid"
        parent = subprocess.Popen(
            [
                sys.executable,
                "-c",
                (
                    "import pathlib, subprocess, sys, time; "
                    "p=subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
                    f"pathlib.Path({str(pid_path)!r}).write_text(str(p.pid), encoding='utf-8'); "
                    "time.sleep(60)"
                ),
            ],
            cwd=self.root,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        )
        grandchild_pid: int | None = None
        try:
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and not pid_path.exists():
                time.sleep(0.02)
            self.assertTrue(pid_path.exists(), "parent did not report descendant PID")
            grandchild_pid = int(pid_path.read_text(encoding="utf-8"))
            self.assertEqual("live", continuation_execution.process_start_marker(grandchild_pid)[0])

            continuation_execution.terminate_process_tree(parent)
            self.assertIsNotNone(parent.poll())
            deadline = time.monotonic() + 5.0
            status = "live"
            while time.monotonic() < deadline:
                status = continuation_execution.process_start_marker(grandchild_pid)[0]
                if status == "terminal":
                    break
                time.sleep(0.02)
            self.assertEqual("terminal", status)
        finally:
            if parent.poll() is None:
                continuation_execution.terminate_process_tree(parent)
            terminate_and_wait(parent)
            if grandchild_pid is not None:
                status = continuation_execution.process_start_marker(grandchild_pid)[0]
                if status == "live":
                    subprocess.run(
                        ["taskkill.exe", "/PID", str(grandchild_pid), "/T", "/F"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        check=False,
                        timeout=5,
                    )

    def test_proc_zombie_identity_is_terminal(self) -> None:
        with patch.object(Path, "read_text", return_value="321 (python) Z"):
            probe = continuation_execution._proc_process_marker(321)
        self.assertEqual(("terminal", None, "process_exited"), probe)

    def test_ps_zombie_identity_is_terminal(self) -> None:
        result = subprocess.CompletedProcess(
            args=["ps"],
            returncode=0,
            stdout="Z+   Sun Sep  6 00:00:00 2026\n",
            stderr="",
        )
        with patch.object(subprocess, "run", return_value=result):
            probe = continuation_execution._ps_process_marker(321)
        self.assertEqual(("terminal", None, "process_exited"), probe)

    def test_supervised_execution_keeps_machine_output_json_and_terminalizes_effect(self) -> None:
        _, claim = self.init_and_claim()
        lease = claim["lease"]
        self.assertIsInstance(lease, dict)
        args = [
            "continuation",
            "execution",
            "run",
            str(self.root),
            "--task-id",
            "WS900",
            "--lease-id",
            str(lease["lease_id"]),
            *self.owner_flags(claim),
            "--key",
            "validation-gate-001",
            "--json",
            "--",
            sys.executable,
            "-c",
            "print('supervised-output')",
        ]
        code, result, stderr = self.run_json(args, already_json=True)
        self.assertEqual(0, code, f"{stderr}\n{result}")
        self.assertTrue(result["ok"])
        self.assertEqual("physical_execution_completed", result["status"])
        self.assertEqual(0, result["returncode"])
        self.assertEqual("supervised-output\n", result["child_stdout"])
        effect = result["effect"]
        self.assertIsInstance(effect, dict)
        self.assertEqual("completed", effect["status"])
        self.assertEqual(
            continuation_execution.PHYSICAL_EXECUTION_EFFECT_KIND,
            effect["kind"],
        )

        code, replay, _ = self.run_json(args, already_json=True)
        self.assertEqual(3, code)
        self.assertFalse(replay["ok"])
        self.assertEqual("physical_execution_identity_exists", replay["error_code"])

    def test_supervised_child_failure_is_terminal_and_not_replayable(self) -> None:
        _, claim = self.init_and_claim()
        lease = claim["lease"]
        self.assertIsInstance(lease, dict)
        args = [
            "continuation",
            "execution",
            "run",
            str(self.root),
            "--task-id",
            "WS900",
            "--lease-id",
            str(lease["lease_id"]),
            *self.owner_flags(claim),
            "--key",
            "failing-gate-001",
            "--json",
            "--",
            sys.executable,
            "-c",
            "import sys; print('expected-failure', file=sys.stderr); raise SystemExit(7)",
        ]
        code, result, stderr = self.run_json(args, already_json=True)
        self.assertEqual(2, code, f"{stderr}\n{result}")
        self.assertFalse(result["ok"])
        self.assertEqual("physical_execution_child_failed", result["error_code"])
        self.assertEqual("physical_execution_failed", result["status"])
        self.assertEqual(7, result["returncode"])
        self.assertEqual("failed", result["effect"]["status"])
        self.assertIn("expected-failure", result["child_stderr"])

        code, replay, _ = self.run_json(args, already_json=True)
        self.assertEqual(3, code)
        self.assertFalse(replay["ok"])
        self.assertEqual("physical_execution_identity_exists", replay["error_code"])

    def test_supervisor_refreshes_owner_while_child_is_running(self) -> None:
        _, claim = self.init_and_claim()
        lease = claim["lease"]
        self.assertIsInstance(lease, dict)
        args = [
            "continuation",
            "execution",
            "run",
            str(self.root),
            "--task-id",
            "WS900",
            "--lease-id",
            str(lease["lease_id"]),
            *self.owner_flags(claim),
            "--key",
            "keepalive-proof-001",
            "--json",
            "--",
            sys.executable,
            "-c",
            "import time; time.sleep(0.25)",
        ]
        with (
            patch.object(continuation_execution_commands, "_keepalive_seconds", return_value=0.03),
            patch.object(continuation_execution_commands, "_poll_seconds", return_value=0.01),
            patch.object(
                continuation_execution_commands,
                "_record_keepalive",
                wraps=continuation_execution_commands._record_keepalive,
            ) as keepalive,
        ):
            code, result, stderr = self.run_json(args, already_json=True)
        self.assertEqual(0, code, f"{stderr}\n{result}")
        self.assertEqual("physical_execution_completed", result["status"])
        # The supervisor records one keepalive immediately after durable
        # process identity plus the terminal keepalive.  Longer children may
        # add periodic keepalives between them.
        self.assertGreaterEqual(keepalive.call_count, 2)

    def test_supervisor_does_not_delegate_parent_owner_file_environment(self) -> None:
        _, claim = self.init_and_claim()
        lease = claim["lease"]
        owner_context = claim["owner_context"]
        self.assertIsInstance(lease, dict)
        self.assertIsInstance(owner_context, dict)
        owner_file = Path(str(owner_context["handle"]))
        owner_before = owner_file.read_bytes()
        owner_env = "ACF_CONTINUATION_OWNER_FILE"
        with patch.dict(
            os.environ,
            {owner_env: str(owner_file)},
            clear=False,
        ):
            args = [
                "continuation",
                "execution",
                "run",
                str(self.root),
                "--task-id",
                "WS900",
                "--lease-id",
                str(lease["lease_id"]),
                *self.owner_flags(claim),
                "--key",
                "credential-env-scrub-001",
                "--json",
                "--",
                sys.executable,
                "-c",
                (
                    "import os; "
                    f"print(os.environ.get({owner_env!r}, 'ABSENT'))"
                ),
            ]
            code, result, stderr = self.run_json(args, already_json=True)

            self.assertEqual(0, code, f"{stderr}\n{result}")
            self.assertEqual("physical_execution_completed", result["status"])
            self.assertEqual("ABSENT\n", result["child_stdout"])
            self.assertEqual(owner_before, owner_file.read_bytes())

    def test_child_environment_scrubs_explicit_credentials_and_preserves_public_metadata(self) -> None:
        digest = "d" * 64
        with patch.dict(
            os.environ,
            {
                "DATABASE_PASSWORD": "child-env-password-sentinel",
                "GITHUB_TOKEN": "child-env-provider-sentinel",
                "ACF_FENCE_TOKEN_HASH": "synthetic-verifier-sentinel",
                "ACF_CONTINUATION_FENCE_TOKEN_FILE": "legacy-owner-token-path",
                "TOKEN": "page-2",
                "LICENSE": "MIT",
                "PUBLIC_DIGEST": digest,
            },
            clear=True,
        ):
            child_env = continuation_execution_commands._child_environment()

        self.assertNotIn("DATABASE_PASSWORD", child_env)
        self.assertNotIn("GITHUB_TOKEN", child_env)
        self.assertNotIn("ACF_FENCE_TOKEN_HASH", child_env)
        self.assertNotIn("ACF_CONTINUATION_FENCE_TOKEN_FILE", child_env)
        self.assertEqual("page-2", child_env["TOKEN"])
        self.assertEqual("MIT", child_env["LICENSE"])
        self.assertEqual(digest, child_env["PUBLIC_DIGEST"])

    def test_supervised_execution_uses_null_stdin_without_raw_output_tempfiles(self) -> None:
        _, claim = self.init_and_claim()
        args = [
            "continuation",
            "execution",
            "run",
            str(self.root),
            "--task-id",
            "WS900",
            *self.owner_flags(claim),
            "--key",
            "null-stdin-memory-output-001",
            "--json",
            "--",
            sys.executable,
            "-c",
            "import sys; print('STDIN_EMPTY' if sys.stdin.read() == '' else 'STDIN_NONEMPTY')",
        ]
        with patch("tempfile.TemporaryFile", side_effect=AssertionError("raw tempfile capture used")):
            code, result, stderr = self.run_json(args, already_json=True)
        self.assertEqual(0, code, f"{stderr}\n{result}")
        self.assertEqual("STDIN_EMPTY\n", result["child_stdout"])

    def test_pause_during_supervised_execution_waits_for_terminal_and_requests_release(self) -> None:
        initialized, claim = self.init_and_claim()
        state_dir = Path(str(initialized["state_dir"]))
        pause_path = state_dir / "pause.json"
        pause_payload = json.dumps(
            {
                "schema_version": continuation.PAUSE_SCHEMA,
                "task_id": "WS900",
                "reason": "test pause while child is live",
                "requested_by": "test",
                "created_at": continuation._iso(),
            },
            sort_keys=True,
        )
        lease = claim["lease"]
        self.assertIsInstance(lease, dict)
        args = [
            "continuation",
            "execution",
            "run",
            str(self.root),
            "--task-id",
            "WS900",
            "--lease-id",
            str(lease["lease_id"]),
            *self.owner_flags(claim),
            "--key",
            "pause-after-spawn-001",
            "--json",
            "--",
            sys.executable,
            "-c",
            (
                "import pathlib; "
                f"pathlib.Path({str(pause_path)!r}).write_text({pause_payload!r}, encoding='utf-8'); "
                "print('terminal-after-pause')"
            ),
        ]
        with (
            patch.object(continuation_execution_commands, "_keepalive_seconds", return_value=0.03),
            patch.object(continuation_execution_commands, "_poll_seconds", return_value=0.01),
        ):
            code, result, stderr = self.run_json(args, already_json=True)

        self.assertEqual(0, code, f"{stderr}\n{result}")
        self.assertEqual("physical_execution_completed", result["status"])
        self.assertEqual("completed", result["effect"]["status"])
        self.assertEqual("terminal-after-pause\n", result["child_stdout"])
        self.assertTrue(result["pause_pending"])
        self.assertTrue(pause_path.exists())
        self.assertTrue(any("Release the current round" in action for action in result["next_actions"]))

    def test_fast_terminal_child_does_not_become_unknown_effect(self) -> None:
        _, claim = self.init_and_claim()
        lease = claim["lease"]
        self.assertIsInstance(lease, dict)
        args = [
            "continuation",
            "execution",
            "run",
            str(self.root),
            "--task-id",
            "WS900",
            "--lease-id",
            str(lease["lease_id"]),
            *self.owner_flags(claim),
            "--key",
            "fast-terminal-001",
            "--json",
            "--",
            sys.executable,
            "-c",
            "print('fast')",
        ]

        def fail_after_child_exit(pid: int) -> str:
            deadline = time.monotonic() + 10.0
            while True:
                status, _marker, reason = continuation_execution.process_start_marker(pid)
                if status == "terminal":
                    raise continuation_execution.ProcessIdentityError("already terminal")
                if time.monotonic() >= deadline:
                    self.fail(
                        f"fast child {pid} did not reach a terminal state: "
                        f"status={status}, reason={reason}"
                    )
                time.sleep(0.01)

        with patch.object(
            continuation_execution,
            "capture_process_identity",
            side_effect=fail_after_child_exit,
        ):
            code, result, stderr = self.run_json(args, already_json=True)
        self.assertEqual(0, code, f"{stderr}\n{result}")
        self.assertEqual("physical_execution_completed", result["status"])
        self.assertEqual("completed", result["effect"]["status"])
        self.assertIsNone(result["process_identity"])

    def test_verified_live_process_prevents_stale_challenge_but_terminal_process_does_not(self) -> None:
        initialized, claim = self.init_and_claim()
        state_dir = Path(str(initialized["state_dir"]))
        lease = claim["lease"]
        self.assertIsInstance(lease, dict)
        sleeper = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            cwd=self.root,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            process_identity = continuation_execution.capture_process_identity(sleeper.pid)
            owner = ["--lease-id", str(lease["lease_id"]), *self.owner_flags(claim)]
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
                    "physical-process-live",
                    "--kind",
                    continuation_execution.PHYSICAL_EXECUTION_EFFECT_KIND,
                    "--external-id",
                    process_identity,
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
                    "WS900",
                    *owner,
                    "--key",
                    "physical-process-live",
                    "--status",
                    "active",
                    "--milestone",
                    "process-running",
                ]
            )
            self.assertEqual(0, code, f"{stderr}\n{active}")

            lease_path = state_dir / "lease.json"
            lease_payload = json.loads(lease_path.read_text(encoding="utf-8"))
            now = continuation._now()
            lease_payload["issued_at"] = continuation._iso(now - timedelta(minutes=60))
            lease_payload["last_renew_at"] = continuation._iso(now - timedelta(minutes=60))
            lease_payload["last_heartbeat_at"] = continuation._iso(now - timedelta(minutes=31))
            lease_payload["expires_at"] = continuation._iso(now + timedelta(minutes=60))
            continuation._write_json(lease_path, lease_payload)

            code, doctor, stderr = self.run_json(
                ["continuation", "doctor", str(self.root), "--task-id", "WS900"]
            )
            self.assertEqual(0, code, f"{stderr}\n{doctor}")
            self.assertEqual("fresh", doctor["lease"]["liveness"])
            self.assertEqual("physical_execution", doctor["lease"]["liveness_source"])
            self.assertFalse(doctor["orphan_candidate"])
            self.assertTrue(doctor["lease"]["physical_execution"]["live"])

            code, contender, stderr = self.run_json(
                [
                    "continuation",
                    "coordination",
                    "attempt",
                    str(self.root),
                    "--task-id",
                    "WS900",
                    "--runner-id",
                    "runner-b",
                    "--objective-summary",
                    "Verify that a live physical process prevents false recovery.",
                ]
            )
            self.assertEqual(0, code, f"{stderr}\n{contender}")
            self.assertEqual("live_owner_observed", contender["status"])
            self.assertFalse(contender["challenge_required"])

            sleeper.terminate()
            sleeper.wait(timeout=5)
            code, terminal_doctor, stderr = self.run_json(
                ["continuation", "doctor", str(self.root), "--task-id", "WS900"]
            )
            self.assertEqual(0, code, f"{stderr}\n{terminal_doctor}")
            self.assertEqual("stale", terminal_doctor["lease"]["liveness"])
            self.assertEqual("heartbeat", terminal_doctor["lease"]["liveness_source"])
            self.assertTrue(terminal_doctor["orphan_candidate"])
            probes = terminal_doctor["lease"]["physical_execution"]["probes"]
            self.assertEqual("terminal", probes[0]["status"])
        finally:
            if sleeper.poll() is None:
                sleeper.terminate()
                sleeper.wait(timeout=5)

    def test_unverifiable_or_expired_physical_execution_never_resurrects_owner(self) -> None:
        initialized, claim = self.init_and_claim()
        state_dir = Path(str(initialized["state_dir"]))
        lease = claim["lease"]
        self.assertIsInstance(lease, dict)
        owner = ["--lease-id", str(lease["lease_id"]), *self.owner_flags(claim)]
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
                "physical-process-unverifiable",
                "--kind",
                continuation_execution.PHYSICAL_EXECUTION_EFFECT_KIND,
                "--external-id",
                "local-process-v1:321:" + ("a" * 43),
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
                "WS900",
                *owner,
                "--key",
                "physical-process-unverifiable",
                "--status",
                "active",
                "--milestone",
                "process-running",
            ]
        )
        self.assertEqual(0, code, f"{stderr}\n{active}")

        lease_path = state_dir / "lease.json"
        lease_payload = json.loads(lease_path.read_text(encoding="utf-8"))
        now = continuation._now()
        lease_payload["issued_at"] = continuation._iso(now - timedelta(minutes=60))
        lease_payload["last_renew_at"] = continuation._iso(now - timedelta(minutes=60))
        lease_payload["last_heartbeat_at"] = continuation._iso(now - timedelta(minutes=31))
        lease_payload["expires_at"] = continuation._iso(now + timedelta(minutes=60))
        continuation._write_json(lease_path, lease_payload)
        with patch.object(
            continuation_execution,
            "process_start_marker",
            return_value=("unverifiable", None, "process_access_denied"),
        ):
            code, doctor, stderr = self.run_json(
                ["continuation", "doctor", str(self.root), "--task-id", "WS900"]
            )
        self.assertEqual(0, code, f"{stderr}\n{doctor}")
        self.assertEqual("stale", doctor["lease"]["liveness"])
        self.assertEqual("heartbeat", doctor["lease"]["liveness_source"])
        self.assertTrue(doctor["orphan_candidate"])
        self.assertFalse(doctor["lease"]["physical_execution"]["live"])
        self.assertEqual(
            "unverifiable",
            doctor["lease"]["physical_execution"]["probes"][0]["status"],
        )

        lease_payload = json.loads(lease_path.read_text(encoding="utf-8"))
        lease_payload["expires_at"] = continuation._iso(now - timedelta(seconds=1))
        continuation._write_json(lease_path, lease_payload)
        with patch.object(
            continuation_execution,
            "process_start_marker",
            return_value=("live", "marker-a", "process_identity_verified"),
        ):
            code, expired_doctor, stderr = self.run_json(
                ["continuation", "doctor", str(self.root), "--task-id", "WS900"]
            )
        self.assertEqual(0, code, f"{stderr}\n{expired_doctor}")
        self.assertEqual("expired", expired_doctor["lease"]["liveness"])
        self.assertEqual("lease_expiry", expired_doctor["lease"]["liveness_source"])
        self.assertFalse(expired_doctor["orphan_candidate"])

    def test_protocol_v2_canonical_identity_golden_vectors(self) -> None:
        scope_payload = {
            "generation": 7,
            "kind": "finalize-handoff",
            "lease_id": "lease-1",
            "task_instance_id": "task-1",
        }
        self.assertEqual(
            b'{"generation":7,"kind":"finalize-handoff","lease_id":"lease-1","task_instance_id":"task-1"}',
            continuation_transaction.canonical_json_bytes(scope_payload),
        )
        self.assertEqual(
            "b3fa02bf4026db28aa38729e1b1fac7d5a145114c68e17d01f96b557fcadc48c",
            continuation_transaction.finalize_scope_id(
                task_instance_id="task-1",
                lease_id="lease-1",
                generation=7,
            ),
        )
        self.assertEqual(
            "41c7275e1c173d6bf11d36821a94912e740ba855395ab1acb0ab6dec2b851e5a",
            continuation_transaction.operation_id(
                task_instance_id="task-1",
                lease_id="lease-1",
                generation=7,
                client_request_id="req-1",
            ),
        )
        self.assertEqual(
            b'{"text":"caf\xc3\xa9\\u000a"}',
            continuation_transaction.canonical_json_bytes({"text": "caf\u00e9\n"}),
        )

    def test_protocol_v2_canonical_json_rejects_non_contract_values(self) -> None:
        with self.assertRaises(continuation_transaction.ContinuationCanonicalJsonError):
            continuation_transaction.canonical_json_bytes({"value": 1.5})
        with self.assertRaises(continuation_transaction.ContinuationCanonicalJsonError):
            continuation_transaction.canonical_json_bytes({1: "not-a-string-key"})
        with self.assertRaises(continuation_transaction.ContinuationCanonicalJsonError):
            continuation_transaction.canonical_json_bytes({"value": "\ud800"})

    def test_protocol_v2_mutable_record_digest_uses_frozen_projection(self) -> None:
        control = {
            "schema_version": "acf.continuation.control-v2.v1",
            "protocol_version": 2,
            "task_instance_id": "task-instance-1",
            "migration_state": "activating",
            "migration_id": "migration-1",
            "preserved_generation": 7,
            "source_snapshot_digest": "source-snapshot",
            "source_snapshot_locator": "migration/source-control.json",
            "target_config_digest": "target-config",
            "target_config_locator": "config-v2.json",
            "migration_receipt_digest": None,
            "revision": 1,
            "record_digest": "ignored-self-digest",
            "updated_at": "2026-10-04 15:00",
        }
        original = continuation_transaction.control_v2_record_digest(control)
        self.assertEqual(
            original,
            continuation_transaction.control_v2_record_digest(
                {**control, "record_digest": "different", "updated_at": "2026-10-04 15:01"}
            ),
        )
        self.assertNotEqual(
            original,
            continuation_transaction.control_v2_record_digest({**control, "revision": 2}),
        )
        self.assertNotEqual(
            original,
            continuation_transaction.control_v2_record_digest(
                {**control, "migration_state": "enabled"}
            ),
        )

    def test_protocol_v2_mutable_record_digest_rejects_missing_projection_field(self) -> None:
        control = {
            field: f"value-{index}"
            for index, field in enumerate(continuation_transaction.CONTROL_V2_RECORD_FIELDS)
        }
        control["protocol_version"] = 2
        control["preserved_generation"] = 0
        control["revision"] = 1
        control["migration_receipt_digest"] = None
        del control["task_instance_id"]
        with self.assertRaisesRegex(
            continuation_transaction.ContinuationCanonicalJsonError,
            "task_instance_id",
        ):
            continuation_transaction.control_v2_record_digest(control)

    def test_protocol_v2_request_and_candidate_digests_use_frozen_fields(self) -> None:
        payload = {
            "schema_version": "acf.continuation.request-payload.v1",
            "task_instance_id": "task-instance-1",
            "task_id": "WS900",
            "client_request_id": "req-1",
            "lease_id": "lease-1",
            "generation": 7,
            "expected_head": "a" * 40,
            "mode": "handoff",
            "checkpoint": {
                "status": "running",
                "stage": "phase-b",
                "next_action": "continue",
                "completed": [],
                "constraints": [],
                "supersede_constraints": [],
                "evidence_refs": [],
                "open_questions": [],
                "resolve_open_questions": [],
                "plan_refs": [],
                "verification": [],
            },
        }
        self.assertEqual(
            continuation_transaction.canonical_domain_digest(
                continuation_transaction.FINALIZE_REQUEST_DOMAIN,
                payload,
            ),
            continuation_transaction.request_payload_digest(payload),
        )
        with self.assertRaisesRegex(
            continuation_transaction.ContinuationCanonicalJsonError,
            "checkpoint",
        ):
            continuation_transaction.request_payload_digest(
                {key: value for key, value in payload.items() if key != "checkpoint"}
            )
        with self.assertRaisesRegex(
            continuation_transaction.ContinuationCanonicalJsonError,
            "unexpected",
        ):
            continuation_transaction.request_payload_digest({**payload, "unexpected": "field"})

        marker = {
            "schema_version": "acf.continuation.candidate-marker.v1",
            "task_instance_id": "task-instance-1",
            "operation_id": "operation-1",
            "transaction_epoch": "epoch-3",
            "package_digest": "package-1",
            "guard_publication_digest": "guard-publication-1",
            "marker_digest": "ignored-self",
            "published_at": "2026-10-04T15:00:00+09:00",
        }
        original = continuation_transaction.candidate_marker_digest(marker)
        self.assertEqual(
            original,
            continuation_transaction.candidate_marker_digest(
                {**marker, "marker_digest": "different", "published_at": "later"}
            ),
        )
        self.assertNotEqual(
            original,
            continuation_transaction.candidate_marker_digest(
                {**marker, "transaction_epoch": "epoch-4"}
            ),
        )

    def test_protocol_v2_package_guard_and_receipt_digests_exclude_only_record_metadata(self) -> None:
        package = {
            "schema_version": "acf.continuation.transaction-package.v1",
            "operation_id": "operation-1",
            "targets": [],
            "package_digest": "ignored-self",
            "published_at": "2026-10-04T15:00:00+09:00",
        }
        package_digest = continuation_transaction.transaction_package_digest(package)
        self.assertEqual(
            package_digest,
            continuation_transaction.transaction_package_digest(
                {**package, "package_digest": "different", "published_at": "later"}
            ),
        )
        self.assertNotEqual(
            package_digest,
            continuation_transaction.transaction_package_digest(
                {**package, "targets": [{"logical_target": "state"}]}
            ),
        )

        guard = {
            "schema_version": "acf.continuation.transaction-guard.v1",
            "operation_id": "operation-1",
            "guard_revision": 0,
            "state": "prepared",
            "guard_digest": "ignored-self",
            "updated_at": "2026-10-04T15:00:00+09:00",
        }
        guard_digest = continuation_transaction.transaction_guard_digest(guard)
        self.assertEqual(
            guard_digest,
            continuation_transaction.transaction_guard_digest(
                {**guard, "guard_digest": "different", "updated_at": "later"}
            ),
        )
        self.assertNotEqual(
            guard_digest,
            continuation_transaction.transaction_guard_digest(
                {**guard, "guard_revision": 1}
            ),
        )

        receipt = {
            "schema_version": "acf.continuation.terminal-receipt.v1",
            "operation_id": "operation-1",
            "domain_outcome": "owner_authorized_abort",
            "receipt_digest": "ignored-self",
            "published_at": "2026-10-04T15:00:00+09:00",
        }
        receipt_digest = continuation_transaction.terminal_receipt_digest(receipt)
        self.assertEqual(
            receipt_digest,
            continuation_transaction.terminal_receipt_digest(
                {**receipt, "receipt_digest": "different", "published_at": "later"}
            ),
        )
        self.assertNotEqual(
            receipt_digest,
            continuation_transaction.terminal_receipt_digest(
                {**receipt, "domain_outcome": "abandoned_before_guard"}
            ),
        )

    def test_protocol_v2_candidate_marker_binds_initial_guard_publication_lineage(self) -> None:
        package = self._protocol_v2_transaction_package()
        self.assertEqual(package, continuation_transaction.validate_transaction_package(package))
        publication = continuation_transaction.build_initial_guard_publication(
            task_instance_id="task-instance-1",
            operation_id="operation-1",
            transaction_epoch="epoch-3",
            package_digest=package["package_digest"],
            updated_at="2026-10-04T15:00:01+09:00",
        )
        marker = continuation_transaction.build_candidate_marker(
            package,
            publication,
            published_at="2026-10-04T15:00:02+09:00",
        )

        self.assertEqual("not_attempted", publication["state"])
        self.assertEqual(0, publication["revision"])
        self.assertEqual(publication["record_digest"], marker["guard_publication_digest"])
        self.assertEqual(
            marker,
            continuation_transaction.validate_candidate_marker(marker),
        )

        later_publication = {
            **publication,
            "state": "published",
            "revision": 2,
            "published_guard_revision": 1,
            "published_guard_digest": "a" * 64,
            "updated_at": "2026-10-04T15:05:00+09:00",
        }
        later_publication["record_digest"] = continuation_transaction.guard_publication_digest(
            later_publication
        )
        self.assertNotEqual(
            publication["record_digest"],
            later_publication["record_digest"],
        )
        self.assertEqual(publication["record_digest"], marker["guard_publication_digest"])

    def test_protocol_v2_candidate_marker_rejects_noninitial_or_mismatched_lineage(self) -> None:
        package = self._protocol_v2_transaction_package()
        publication = continuation_transaction.build_initial_guard_publication(
            task_instance_id="task-instance-1",
            operation_id="operation-1",
            transaction_epoch="epoch-3",
            package_digest=package["package_digest"],
            updated_at="2026-10-04T15:00:01+09:00",
        )

        noninitial = {**publication, "state": "publish_intent", "revision": 1}
        noninitial["record_digest"] = continuation_transaction.guard_publication_digest(noninitial)
        with self.assertRaisesRegex(
            continuation_transaction.ContinuationCanonicalJsonError,
            "revision-0",
        ):
            continuation_transaction.build_candidate_marker(
                package,
                noninitial,
                published_at="2026-10-04T15:00:02+09:00",
            )

        mismatched = continuation_transaction.build_initial_guard_publication(
            task_instance_id="task-instance-1",
            operation_id="operation-2",
            transaction_epoch="epoch-3",
            package_digest=package["package_digest"],
            updated_at="2026-10-04T15:00:01+09:00",
        )
        with self.assertRaisesRegex(
            continuation_transaction.ContinuationCanonicalJsonError,
            "operation_id does not match",
        ):
            continuation_transaction.build_candidate_marker(
                package,
                mismatched,
                published_at="2026-10-04T15:00:02+09:00",
            )

        bad_package = {**package, "transaction_epoch": "epoch-4"}
        with self.assertRaisesRegex(
            continuation_transaction.ContinuationCanonicalJsonError,
            "package_digest does not match",
        ):
            continuation_transaction.build_candidate_marker(
                bad_package,
                publication,
                published_at="2026-10-04T15:00:02+09:00",
            )

    def test_protocol_v2_candidate_marker_rejects_invalid_package_contract(self) -> None:
        package = self._protocol_v2_transaction_package()
        publication = continuation_transaction.build_initial_guard_publication(
            task_instance_id="task-instance-1",
            operation_id="operation-1",
            transaction_epoch="epoch-3",
            package_digest=package["package_digest"],
            updated_at="2026-10-04T15:00:01+09:00",
        )

        incomplete_package = {
            key: value
            for key, value in package.items()
            if key != "prepared_workspace_snapshot_locator"
        }
        with self.assertRaisesRegex(
            continuation_transaction.ContinuationCanonicalJsonError,
            "transaction package fields are invalid",
        ):
            continuation_transaction.build_candidate_marker(
                incomplete_package,
                publication,
                published_at="2026-10-04T15:00:02+09:00",
            )

        wrong_version = {**package, "schema_version": "acf.continuation.transaction-package.v0"}
        wrong_version["package_digest"] = continuation_transaction.transaction_package_digest(
            wrong_version
        )
        with self.assertRaisesRegex(
            continuation_transaction.ContinuationCanonicalJsonError,
            "schema_version is invalid",
        ):
            continuation_transaction.build_candidate_marker(
                wrong_version,
                publication,
                published_at="2026-10-04T15:00:02+09:00",
            )

        integer_epoch = {**package, "transaction_epoch": 3}
        integer_epoch["package_digest"] = continuation_transaction.transaction_package_digest(
            integer_epoch
        )
        with self.assertRaisesRegex(
            continuation_transaction.ContinuationCanonicalJsonError,
            "transaction_epoch must match safe_identity",
        ):
            continuation_transaction.build_candidate_marker(
                integer_epoch,
                publication,
                published_at="2026-10-04T15:00:02+09:00",
            )

    def test_protocol_v2_initial_guard_publication_rejects_boolean_revision(self) -> None:
        package = self._protocol_v2_transaction_package()
        publication = continuation_transaction.build_initial_guard_publication(
            task_instance_id="task-instance-1",
            operation_id="operation-1",
            transaction_epoch="epoch-3",
            package_digest=package["package_digest"],
            updated_at="2026-10-04T15:00:01+09:00",
        )
        boolean_revision = {**publication, "revision": False}
        boolean_revision["record_digest"] = continuation_transaction.guard_publication_digest(
            boolean_revision
        )
        with self.assertRaisesRegex(
            continuation_transaction.ContinuationCanonicalJsonError,
            "revision-0",
        ):
            continuation_transaction.validate_initial_guard_publication(boolean_revision)

    def test_protocol_v2_guard_publication_progression_preserves_frozen_marker_lineage(self) -> None:
        package = self._protocol_v2_transaction_package()
        initial = continuation_transaction.build_initial_guard_publication(
            task_instance_id="task-instance-1",
            operation_id="operation-1",
            transaction_epoch="epoch-3",
            package_digest=package["package_digest"],
            updated_at="2026-10-04T15:00:01+09:00",
        )
        marker = continuation_transaction.build_candidate_marker(
            package,
            initial,
            published_at="2026-10-04T15:00:02+09:00",
        )
        intent = continuation_transaction.advance_guard_publication_to_publish_intent(
            initial,
            updated_at="2026-10-04T15:00:03+09:00",
        )
        published = continuation_transaction.advance_guard_publication_to_published(
            intent,
            published_guard_digest="a" * 64,
            updated_at="2026-10-04T15:00:04+09:00",
        )

        self.assertEqual(("not_attempted", 0), (initial["state"], initial["revision"]))
        self.assertEqual(("publish_intent", 1), (intent["state"], intent["revision"]))
        self.assertEqual(("published", 2), (published["state"], published["revision"]))
        self.assertEqual(1, published["published_guard_revision"])
        self.assertEqual("a" * 64, published["published_guard_digest"])
        self.assertNotEqual(initial["record_digest"], intent["record_digest"])
        self.assertNotEqual(intent["record_digest"], published["record_digest"])
        for record in (initial, intent, published):
            self.assertEqual(
                initial["record_digest"],
                continuation_transaction.initial_guard_publication_digest(record),
            )
            self.assertEqual(
                record,
                continuation_transaction.validate_candidate_publication_lineage(
                    package,
                    marker,
                    record,
                ),
            )

    def test_protocol_v2_guard_publication_progression_rejects_skips_and_boolean_revisions(self) -> None:
        package = self._protocol_v2_transaction_package()
        initial = continuation_transaction.build_initial_guard_publication(
            task_instance_id="task-instance-1",
            operation_id="operation-1",
            transaction_epoch="epoch-3",
            package_digest=package["package_digest"],
            updated_at="2026-10-04T15:00:01+09:00",
        )
        with self.assertRaisesRegex(
            continuation_transaction.ContinuationCanonicalJsonError,
            "only from publish_intent revision 1",
        ):
            continuation_transaction.advance_guard_publication_to_published(
                initial,
                published_guard_digest="a" * 64,
                updated_at="2026-10-04T15:00:02+09:00",
            )

        intent = continuation_transaction.advance_guard_publication_to_publish_intent(
            initial,
            updated_at="2026-10-04T15:00:02+09:00",
        )
        boolean_revision = {**intent, "revision": True}
        boolean_revision["record_digest"] = continuation_transaction.guard_publication_digest(
            boolean_revision
        )
        with self.assertRaisesRegex(
            continuation_transaction.ContinuationCanonicalJsonError,
            "non-negative integer",
        ):
            continuation_transaction.validate_guard_publication_progress_record(boolean_revision)

        published = continuation_transaction.advance_guard_publication_to_published(
            intent,
            published_guard_digest="a" * 64,
            updated_at="2026-10-04T15:00:03+09:00",
        )
        boolean_guard_revision = {**published, "published_guard_revision": True}
        boolean_guard_revision["record_digest"] = continuation_transaction.guard_publication_digest(
            boolean_guard_revision
        )
        with self.assertRaisesRegex(
            continuation_transaction.ContinuationCanonicalJsonError,
            "bind guard revision 1",
        ):
            continuation_transaction.validate_guard_publication_progress_record(
                boolean_guard_revision
            )

    def test_protocol_v2_candidate_publication_lineage_rejects_identity_and_frozen_digest_drift(self) -> None:
        package = self._protocol_v2_transaction_package()
        initial = continuation_transaction.build_initial_guard_publication(
            task_instance_id="task-instance-1",
            operation_id="operation-1",
            transaction_epoch="epoch-3",
            package_digest=package["package_digest"],
            updated_at="2026-10-04T15:00:01+09:00",
        )
        marker = continuation_transaction.build_candidate_marker(
            package,
            initial,
            published_at="2026-10-04T15:00:02+09:00",
        )
        intent = continuation_transaction.advance_guard_publication_to_publish_intent(
            initial,
            updated_at="2026-10-04T15:00:03+09:00",
        )

        drifted_publication = {**intent, "package_digest": "b" * 64}
        drifted_publication["record_digest"] = continuation_transaction.guard_publication_digest(
            drifted_publication
        )
        with self.assertRaisesRegex(
            continuation_transaction.ContinuationCanonicalJsonError,
            "guard publication package_digest does not match",
        ):
            continuation_transaction.validate_candidate_publication_lineage(
                package,
                marker,
                drifted_publication,
            )

        drifted_marker = {**marker, "guard_publication_digest": "c" * 64}
        drifted_marker["marker_digest"] = continuation_transaction.candidate_marker_digest(
            drifted_marker
        )
        with self.assertRaisesRegex(
            continuation_transaction.ContinuationCanonicalJsonError,
            "frozen initial publication",
        ):
            continuation_transaction.validate_candidate_publication_lineage(
                package,
                drifted_marker,
                intent,
            )

    def test_protocol_v2_initial_guard_proposal_is_content_addressed_and_replayable(self) -> None:
        package = self._protocol_v2_transaction_package()
        guard = continuation_transaction.build_initial_transaction_guard(
            package,
            updated_at="2026-10-04T15:01:00+09:00",
        )
        self.assertEqual("prepared", guard["state"])
        self.assertEqual("original", guard["active_plan_kind"])
        self.assertEqual(1, guard["guard_revision"])
        self.assertFalse(guard["commit_started"])
        self.assertIsNone(guard["previous_guard_digest"])
        self.assertEqual(package["original_plan_digest"], guard["active_plan_digest"])
        self.assertEqual(package["package_digest"], guard["active_package_digest"])
        locator = continuation_transaction.guard_history_locator(guard)
        self.assertEqual(
            f"guard-history/1/{guard['guard_digest']}.json",
            locator,
        )

        with tempfile.TemporaryDirectory() as directory:
            runtime_root = Path(directory)
            created, published_locator, replay_guard = (
                continuation_transaction.publish_transaction_guard_proposal(
                    runtime_root,
                    guard,
                )
            )
            self.assertEqual("created", created)
            self.assertEqual(locator, published_locator)
            self.assertEqual(guard, replay_guard)
            path = runtime_root / locator
            self.assertEqual(
                continuation_transaction.canonical_json_bytes(guard),
                path.read_bytes(),
            )
            replayed, replay_locator, replay_guard = (
                continuation_transaction.publish_transaction_guard_proposal(
                    runtime_root,
                    guard,
                )
            )
            self.assertEqual("replayed", replayed)
            self.assertEqual(locator, replay_locator)
            self.assertEqual(guard, replay_guard)

            later_retry = {
                **guard,
                "updated_at": "2026-10-04T15:01:30+09:00",
            }
            later_retry["guard_digest"] = (
                continuation_transaction.transaction_guard_digest(later_retry)
            )
            self.assertEqual(guard["guard_digest"], later_retry["guard_digest"])
            replayed, replay_locator, durable_guard = (
                continuation_transaction.publish_transaction_guard_proposal(
                    runtime_root,
                    later_retry,
                )
            )
            self.assertEqual("replayed", replayed)
            self.assertEqual(locator, replay_locator)
            self.assertEqual(guard, durable_guard)
            self.assertEqual(
                continuation_transaction.canonical_json_bytes(guard),
                path.read_bytes(),
            )

            for field, malformed in (("state", []), ("active_plan_kind", {})):
                corrupt = {**guard, field: malformed}
                corrupt["guard_digest"] = continuation_transaction.transaction_guard_digest(
                    corrupt
                )
                corrupt_bytes = continuation_transaction.canonical_json_bytes(corrupt)
                path.write_bytes(corrupt_bytes)
                try:
                    with self.assertRaises(
                        continuation_transaction.ContinuationImmutableConflict
                    ):
                        continuation_transaction.publish_transaction_guard_proposal(
                            runtime_root,
                            later_retry,
                        )
                    self.assertEqual(corrupt_bytes, path.read_bytes())
                finally:
                    path.write_bytes(
                        continuation_transaction.canonical_json_bytes(guard)
                    )

        with tempfile.TemporaryDirectory() as directory:
            runtime_root = Path(directory)
            race_path = runtime_root / locator

            def publish_winner_then_conflict(path: Path, content: bytes) -> str:
                self.assertEqual(race_path, path)
                self.assertEqual(
                    continuation_transaction.canonical_json_bytes(later_retry),
                    content,
                )
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(continuation_transaction.canonical_json_bytes(guard))
                raise continuation_transaction.ContinuationImmutableConflict(path)

            with patch.object(
                continuation_transaction,
                "publish_immutable_bytes",
                side_effect=publish_winner_then_conflict,
            ):
                replayed, replay_locator, durable_guard = (
                    continuation_transaction.publish_transaction_guard_proposal(
                        runtime_root,
                        later_retry,
                    )
                )
            self.assertEqual("replayed", replayed)
            self.assertEqual(locator, replay_locator)
            self.assertEqual(guard, durable_guard)
            self.assertEqual(
                continuation_transaction.canonical_json_bytes(guard),
                race_path.read_bytes(),
            )

    def test_protocol_v2_initial_guard_rejects_invalid_revision_predecessor_and_commit_state(self) -> None:
        package = self._protocol_v2_transaction_package()
        guard = continuation_transaction.build_initial_transaction_guard(
            package,
            updated_at="2026-10-04T15:01:00+09:00",
        )

        bad_previous = {**guard, "previous_guard_digest": "a" * 64}
        bad_previous["guard_digest"] = continuation_transaction.transaction_guard_digest(
            bad_previous
        )
        with self.assertRaisesRegex(
            continuation_transaction.ContinuationCanonicalJsonError,
            "revision 1 cannot have previous_guard_digest",
        ):
            continuation_transaction.validate_transaction_guard(bad_previous)

        bad_commit = {
            **guard,
            "commit_started": True,
            "commit_started_at": "2026-10-04T15:01:01+09:00",
        }
        bad_commit["guard_digest"] = continuation_transaction.transaction_guard_digest(
            bad_commit
        )
        with self.assertRaisesRegex(
            continuation_transaction.ContinuationCanonicalJsonError,
            "prepared guard must use original plan before commit starts",
        ):
            continuation_transaction.validate_transaction_guard(bad_commit)

        boolean_revision = {**guard, "guard_revision": True}
        boolean_revision["guard_digest"] = continuation_transaction.transaction_guard_digest(
            boolean_revision
        )
        with self.assertRaisesRegex(
            continuation_transaction.ContinuationCanonicalJsonError,
            "non-negative integer",
        ):
            continuation_transaction.validate_transaction_guard(boolean_revision)

        bad_resolution_candidate = {
            **guard,
            "state": "resolution_candidate",
            "active_plan_kind": "resolution",
            "resolution_id": "resolution-1",
        }
        bad_resolution_candidate["guard_digest"] = (
            continuation_transaction.transaction_guard_digest(
                bad_resolution_candidate
            )
        )
        with self.assertRaisesRegex(
            continuation_transaction.ContinuationCanonicalJsonError,
            "resolution_candidate guard must use original plan",
        ):
            continuation_transaction.validate_transaction_guard(
                bad_resolution_candidate
            )

        bad_resolution_committing = {
            **guard,
            "state": "resolution_committing",
            "active_plan_kind": "resolution",
            "resolution_id": "resolution-1",
            "commit_started": False,
            "commit_started_at": None,
        }
        bad_resolution_committing["guard_digest"] = (
            continuation_transaction.transaction_guard_digest(
                bad_resolution_committing
            )
        )
        with self.assertRaisesRegex(
            continuation_transaction.ContinuationCanonicalJsonError,
            "resolution_committing guard requires commit_started true",
        ):
            continuation_transaction.validate_transaction_guard(
                bad_resolution_committing
            )

    def test_protocol_v2_lookup_authority_guard_create_progression_is_monotonic(self) -> None:
        package = self._protocol_v2_transaction_package()
        initial_publication = continuation_transaction.build_initial_guard_publication(
            task_instance_id=package["task_instance_id"],
            operation_id=package["operation_id"],
            transaction_epoch=package["transaction_epoch"],
            package_digest=package["package_digest"],
            updated_at="2026-10-04T15:00:01+09:00",
        )
        marker = continuation_transaction.build_candidate_marker(
            package,
            initial_publication,
            published_at="2026-10-04T15:00:02+09:00",
        )
        intent = continuation_transaction.advance_guard_publication_to_publish_intent(
            initial_publication,
            updated_at="2026-10-04T15:00:03+09:00",
        )
        guard = continuation_transaction.build_initial_transaction_guard(
            package,
            updated_at="2026-10-04T15:00:04+09:00",
        )
        authority = continuation_transaction.build_initial_lookup_authority(
            task_instance_id=package["task_instance_id"],
            updated_at="2026-10-04T15:00:05+09:00",
        )
        publishing = continuation_transaction.build_initial_guard_lookup_pending(
            authority,
            package,
            marker,
            intent,
            guard,
            live_guard_locator=continuation_transaction.TRANSACTION_GUARD_LOCATOR,
            updated_at="2026-10-04T15:00:06+09:00",
        )
        self.assertEqual("publishing", publishing["state"])
        self.assertEqual(1, publishing["authority_revision"])
        self.assertEqual(2, publishing["record_revision"])
        self.assertEqual(
            {
                "operation_id": package["operation_id"],
                "namespace": "guard",
                "action": "create",
                "record_locator": continuation_transaction.TRANSACTION_GUARD_LOCATOR,
                "expected_record_digest": None,
                "new_record_digest": guard["guard_digest"],
                "staged_record_locator": continuation_transaction.guard_history_locator(guard),
            },
            publishing["pending"],
        )

        completed = continuation_transaction.complete_lookup_authority_publication(
            publishing,
            updated_at="2026-10-04T15:00:07+09:00",
        )
        self.assertEqual("clean", completed["state"])
        self.assertIsNone(completed["pending"])
        self.assertEqual(1, completed["authority_revision"])
        self.assertEqual(3, completed["record_revision"])
        self.assertNotEqual(authority["record_digest"], publishing["record_digest"])
        self.assertNotEqual(publishing["record_digest"], completed["record_digest"])

    def test_protocol_v2_initial_guard_requires_canonical_live_guard_locator(self) -> None:
        package = self._protocol_v2_transaction_package()
        initial_publication = continuation_transaction.build_initial_guard_publication(
            task_instance_id=package["task_instance_id"],
            operation_id=package["operation_id"],
            transaction_epoch=package["transaction_epoch"],
            package_digest=package["package_digest"],
            updated_at="2026-10-04T15:00:01+09:00",
        )
        marker = continuation_transaction.build_candidate_marker(
            package,
            initial_publication,
            published_at="2026-10-04T15:00:02+09:00",
        )
        intent = continuation_transaction.advance_guard_publication_to_publish_intent(
            initial_publication,
            updated_at="2026-10-04T15:00:03+09:00",
        )
        guard = continuation_transaction.build_initial_transaction_guard(
            package,
            updated_at="2026-10-04T15:00:04+09:00",
        )
        authority = continuation_transaction.build_initial_lookup_authority(
            task_instance_id=package["task_instance_id"],
            updated_at="2026-10-04T15:00:05+09:00",
        )

        with self.assertRaisesRegex(
            continuation_transaction.ContinuationCanonicalJsonError,
            "transaction guard locator must be transaction-guard.json",
        ):
            continuation_transaction.build_initial_guard_lookup_pending(
                authority,
                package,
                marker,
                intent,
                guard,
                live_guard_locator="state.json",
                updated_at="2026-10-04T15:00:06+09:00",
            )

        publishing = continuation_transaction.build_initial_guard_lookup_pending(
            authority,
            package,
            marker,
            intent,
            guard,
            live_guard_locator=continuation_transaction.TRANSACTION_GUARD_LOCATOR,
            updated_at="2026-10-04T15:00:06+09:00",
        )
        malicious = {
            **publishing,
            "pending": {
                **publishing["pending"],
                "record_locator": "state.json",
            },
        }
        malicious["record_digest"] = (
            continuation_transaction.lookup_authority_record_digest(malicious)
        )

        with tempfile.TemporaryDirectory() as directory:
            runtime_root = Path(directory)
            operation_root = runtime_root / "transactions" / package["operation_id"]
            operation_root.mkdir(parents=True)
            continuation_transaction.publish_transaction_guard_proposal(
                operation_root,
                guard,
            )
            business_path = runtime_root / "state.json"
            business_path.write_bytes(b"business-state")
            with self.assertRaisesRegex(
                continuation_transaction.ContinuationCanonicalJsonError,
                "transaction guard locator must be transaction-guard.json",
            ):
                continuation_transaction.publish_live_guard_from_lookup_pending(
                    runtime_root,
                    operation_root,
                    malicious,
                    guard,
                )
            self.assertEqual(b"business-state", business_path.read_bytes())
            self.assertFalse(
                (
                    runtime_root
                    / continuation_transaction.TRANSACTION_GUARD_LOCATOR
                ).exists()
            )

    def test_protocol_v2_initial_guard_lookup_pending_requires_publish_intent_and_exact_lineage(self) -> None:
        package = self._protocol_v2_transaction_package()
        initial_publication = continuation_transaction.build_initial_guard_publication(
            task_instance_id=package["task_instance_id"],
            operation_id=package["operation_id"],
            transaction_epoch=package["transaction_epoch"],
            package_digest=package["package_digest"],
            updated_at="2026-10-04T15:00:01+09:00",
        )
        marker = continuation_transaction.build_candidate_marker(
            package,
            initial_publication,
            published_at="2026-10-04T15:00:02+09:00",
        )
        guard = continuation_transaction.build_initial_transaction_guard(
            package,
            updated_at="2026-10-04T15:00:03+09:00",
        )
        authority = continuation_transaction.build_initial_lookup_authority(
            task_instance_id=package["task_instance_id"],
            updated_at="2026-10-04T15:00:04+09:00",
        )
        with self.assertRaisesRegex(
            continuation_transaction.ContinuationCanonicalJsonError,
            "publish_intent revision 1",
        ):
            continuation_transaction.build_initial_guard_lookup_pending(
                authority,
                package,
                marker,
                initial_publication,
                guard,
                live_guard_locator=continuation_transaction.TRANSACTION_GUARD_LOCATOR,
                updated_at="2026-10-04T15:00:05+09:00",
            )

        intent = continuation_transaction.advance_guard_publication_to_publish_intent(
            initial_publication,
            updated_at="2026-10-04T15:00:05+09:00",
        )
        wrong_guard = {**guard, "active_plan_digest": "a" * 64}
        wrong_guard["guard_digest"] = continuation_transaction.transaction_guard_digest(
            wrong_guard
        )
        with self.assertRaisesRegex(
            continuation_transaction.ContinuationCanonicalJsonError,
            "active_plan_digest does not match",
        ):
            continuation_transaction.build_initial_guard_lookup_pending(
                authority,
                package,
                marker,
                intent,
                wrong_guard,
                live_guard_locator=continuation_transaction.TRANSACTION_GUARD_LOCATOR,
                updated_at="2026-10-04T15:00:06+09:00",
            )

    def test_protocol_v2_initial_guard_publication_durable_sequence_is_replay_safe(self) -> None:
        package = self._protocol_v2_transaction_package()
        initial_publication = continuation_transaction.build_initial_guard_publication(
            task_instance_id=package["task_instance_id"],
            operation_id=package["operation_id"],
            transaction_epoch=package["transaction_epoch"],
            package_digest=package["package_digest"],
            updated_at="2026-10-04T15:10:01+09:00",
        )
        marker = continuation_transaction.build_candidate_marker(
            package,
            initial_publication,
            published_at="2026-10-04T15:10:02+09:00",
        )
        guard = continuation_transaction.build_initial_transaction_guard(
            package,
            updated_at="2026-10-04T15:10:03+09:00",
        )
        initial_authority = continuation_transaction.build_initial_lookup_authority(
            task_instance_id=package["task_instance_id"],
            updated_at="2026-10-04T15:10:04+09:00",
        )

        with tempfile.TemporaryDirectory() as directory:
            runtime_root = Path(directory)
            operation_root = runtime_root / "transactions" / package["operation_id"]
            operation_root.mkdir(parents=True)
            self.assertEqual(
                "created",
                continuation_transaction.initialize_guard_publication_record(
                    operation_root,
                    initial_publication,
                ),
            )
            self.assertEqual(
                "created",
                continuation_transaction.initialize_lookup_authority_record(
                    runtime_root,
                    initial_authority,
                ),
            )
            proposal_state, proposal_locator, _ = (
                continuation_transaction.publish_transaction_guard_proposal(
                    operation_root,
                    guard,
                )
            )
            self.assertEqual("created", proposal_state)
            self.assertEqual(
                continuation_transaction.guard_history_locator(guard),
                proposal_locator,
            )

            intent = continuation_transaction.advance_guard_publication_to_publish_intent(
                initial_publication,
                updated_at="2026-10-04T15:10:05+09:00",
            )
            self.assertEqual(
                "updated",
                continuation_transaction.persist_guard_publication_cas(
                    operation_root,
                    initial_publication,
                    intent,
                ),
            )
            publishing_authority = continuation_transaction.build_initial_guard_lookup_pending(
                initial_authority,
                package,
                marker,
                intent,
                guard,
                live_guard_locator=continuation_transaction.TRANSACTION_GUARD_LOCATOR,
                updated_at="2026-10-04T15:10:06+09:00",
            )
            self.assertEqual(
                "updated",
                continuation_transaction.persist_lookup_authority_cas(
                    runtime_root,
                    initial_authority,
                    publishing_authority,
                ),
            )
            self.assertEqual(
                "created",
                continuation_transaction.publish_live_guard_from_lookup_pending(
                    runtime_root,
                    operation_root,
                    publishing_authority,
                    guard,
                ),
            )
            self.assertEqual(
                continuation_transaction.canonical_json_bytes(guard),
                (runtime_root / continuation_transaction.TRANSACTION_GUARD_LOCATOR).read_bytes(),
            )

            clean_authority = continuation_transaction.complete_lookup_authority_publication(
                publishing_authority,
                updated_at="2026-10-04T15:10:07+09:00",
            )
            self.assertEqual(
                "updated",
                continuation_transaction.persist_lookup_authority_cas(
                    runtime_root,
                    publishing_authority,
                    clean_authority,
                ),
            )
            published = continuation_transaction.advance_guard_publication_to_published(
                intent,
                published_guard_digest=guard["guard_digest"],
                updated_at="2026-10-04T15:10:08+09:00",
            )
            self.assertEqual(
                "updated",
                continuation_transaction.persist_guard_publication_cas(
                    operation_root,
                    intent,
                    published,
                ),
            )

            self.assertEqual(
                continuation_transaction.canonical_json_bytes(clean_authority),
                (runtime_root / "lookup-authority.json").read_bytes(),
            )
            self.assertEqual(
                continuation_transaction.canonical_json_bytes(published),
                (operation_root / "guard-publication.json").read_bytes(),
            )
            self.assertEqual(
                "replayed",
                continuation_transaction.persist_guard_publication_cas(
                    operation_root,
                    intent,
                    published,
                ),
            )
            self.assertEqual(
                "replayed",
                continuation_transaction.publish_live_guard_from_lookup_pending(
                    runtime_root,
                    operation_root,
                    publishing_authority,
                    guard,
                ),
            )

    def test_protocol_v2_live_guard_publish_requires_exact_staged_proposal_and_cas_predecessor(self) -> None:
        package = self._protocol_v2_transaction_package()
        initial_publication = continuation_transaction.build_initial_guard_publication(
            task_instance_id=package["task_instance_id"],
            operation_id=package["operation_id"],
            transaction_epoch=package["transaction_epoch"],
            package_digest=package["package_digest"],
            updated_at="2026-10-04T15:11:01+09:00",
        )
        marker = continuation_transaction.build_candidate_marker(
            package,
            initial_publication,
            published_at="2026-10-04T15:11:02+09:00",
        )
        intent = continuation_transaction.advance_guard_publication_to_publish_intent(
            initial_publication,
            updated_at="2026-10-04T15:11:03+09:00",
        )
        guard = continuation_transaction.build_initial_transaction_guard(
            package,
            updated_at="2026-10-04T15:11:04+09:00",
        )
        initial_authority = continuation_transaction.build_initial_lookup_authority(
            task_instance_id=package["task_instance_id"],
            updated_at="2026-10-04T15:11:05+09:00",
        )
        publishing_authority = continuation_transaction.build_initial_guard_lookup_pending(
            initial_authority,
            package,
            marker,
            intent,
            guard,
            live_guard_locator=continuation_transaction.TRANSACTION_GUARD_LOCATOR,
            updated_at="2026-10-04T15:11:06+09:00",
        )

        with tempfile.TemporaryDirectory() as directory:
            runtime_root = Path(directory)
            operation_root = runtime_root / "transactions" / package["operation_id"]
            operation_root.mkdir(parents=True)
            continuation_transaction.initialize_lookup_authority_record(
                runtime_root,
                initial_authority,
            )
            continuation_transaction.persist_lookup_authority_cas(
                runtime_root,
                initial_authority,
                publishing_authority,
            )
            with self.assertRaises(continuation_transaction.ContinuationCasConflict):
                continuation_transaction.publish_live_guard_from_lookup_pending(
                    runtime_root,
                    operation_root,
                    publishing_authority,
                    guard,
                )
            self.assertFalse((runtime_root / continuation_transaction.TRANSACTION_GUARD_LOCATOR).exists())

            continuation_transaction.publish_transaction_guard_proposal(
                operation_root,
                guard,
            )
            clean_authority = continuation_transaction.complete_lookup_authority_publication(
                publishing_authority,
                updated_at="2026-10-04T15:11:07+09:00",
            )
            continuation_transaction.persist_lookup_authority_cas(
                runtime_root,
                publishing_authority,
                clean_authority,
            )
            with self.assertRaises(continuation_transaction.ContinuationCasConflict):
                continuation_transaction.persist_lookup_authority_cas(
                    runtime_root,
                    initial_authority,
                    publishing_authority,
                )

    def test_protocol_v2_initial_guard_branch1_persists_only_exact_gated_pending(self) -> None:
        package = self._protocol_v2_transaction_package()
        initial_publication = continuation_transaction.build_initial_guard_publication(
            task_instance_id=package["task_instance_id"],
            operation_id=package["operation_id"],
            transaction_epoch=package["transaction_epoch"],
            package_digest=package["package_digest"],
            updated_at="2026-10-04T15:12:01+09:00",
        )
        marker = continuation_transaction.build_candidate_marker(
            package,
            initial_publication,
            published_at="2026-10-04T15:12:02+09:00",
        )
        intent = continuation_transaction.advance_guard_publication_to_publish_intent(
            initial_publication,
            updated_at="2026-10-04T15:12:03+09:00",
        )
        guard = continuation_transaction.build_initial_transaction_guard(
            package,
            updated_at="2026-10-04T15:12:04+09:00",
        )
        initial_authority = continuation_transaction.build_initial_lookup_authority(
            task_instance_id=package["task_instance_id"],
            updated_at="2026-10-04T15:12:05+09:00",
        )
        publishing_authority = continuation_transaction.build_initial_guard_lookup_pending(
            initial_authority,
            package,
            marker,
            intent,
            guard,
            live_guard_locator=continuation_transaction.TRANSACTION_GUARD_LOCATOR,
            updated_at="2026-10-04T15:12:06+09:00",
        )

        with tempfile.TemporaryDirectory() as directory:
            runtime_root = Path(directory)
            operation_root = runtime_root / "transactions" / package["operation_id"]
            operation_root.mkdir(parents=True)
            continuation_transaction.initialize_guard_publication_record(
                operation_root,
                initial_publication,
            )
            continuation_transaction.persist_guard_publication_cas(
                operation_root,
                initial_publication,
                intent,
            )
            continuation_transaction.initialize_lookup_authority_record(
                runtime_root,
                initial_authority,
            )
            continuation_transaction.publish_transaction_guard_proposal(
                operation_root,
                guard,
            )
            self.assertEqual(
                "updated",
                continuation_transaction.persist_initial_guard_pending_after_fresh_gates(
                    runtime_root,
                    operation_root,
                    package,
                    marker,
                    intent,
                    guard,
                    initial_authority,
                    publishing_authority,
                    live_guard_locator=continuation_transaction.TRANSACTION_GUARD_LOCATOR,
                ),
            )
            self.assertEqual(
                "replayed",
                continuation_transaction.persist_initial_guard_pending_after_fresh_gates(
                    runtime_root,
                    operation_root,
                    package,
                    marker,
                    intent,
                    guard,
                    initial_authority,
                    publishing_authority,
                    live_guard_locator=continuation_transaction.TRANSACTION_GUARD_LOCATOR,
                ),
            )

            (runtime_root / "state.json").write_bytes(b"third-state")
            with self.assertRaises(continuation_transaction.ContinuationCasConflict):
                continuation_transaction.persist_initial_guard_pending_after_fresh_gates(
                    runtime_root,
                    operation_root,
                    package,
                    marker,
                    intent,
                    guard,
                    initial_authority,
                    publishing_authority,
                    live_guard_locator=continuation_transaction.TRANSACTION_GUARD_LOCATOR,
                )
            (runtime_root / "state.json").unlink()

            wrong_successor = {
                **publishing_authority,
                "pending": {
                    **publishing_authority["pending"],
                    "new_record_digest": "f" * 64,
                },
            }
            wrong_successor["record_digest"] = (
                continuation_transaction.lookup_authority_record_digest(wrong_successor)
            )
            with self.assertRaisesRegex(
                continuation_transaction.ContinuationCanonicalJsonError,
                "exact initial guard successor",
            ):
                continuation_transaction.persist_initial_guard_pending_after_fresh_gates(
                    runtime_root,
                    operation_root,
                    package,
                    marker,
                    intent,
                    guard,
                    initial_authority,
                    wrong_successor,
                    live_guard_locator=continuation_transaction.TRANSACTION_GUARD_LOCATOR,
                )

    def test_protocol_v2_initial_guard_prefix_classifier_is_pure_and_fail_closed(self) -> None:
        package = self._protocol_v2_transaction_package()
        initial_publication = continuation_transaction.build_initial_guard_publication(
            task_instance_id=package["task_instance_id"],
            operation_id=package["operation_id"],
            transaction_epoch=package["transaction_epoch"],
            package_digest=package["package_digest"],
            updated_at="2026-10-05T09:51:01+09:00",
        )
        marker = continuation_transaction.build_candidate_marker(
            package,
            initial_publication,
            published_at="2026-10-05T09:51:02+09:00",
        )
        intent = continuation_transaction.advance_guard_publication_to_publish_intent(
            initial_publication,
            updated_at="2026-10-05T09:51:03+09:00",
        )
        proposal = continuation_transaction.build_initial_transaction_guard(
            package,
            updated_at="2026-10-05T09:51:04+09:00",
        )
        clean = continuation_transaction.build_initial_lookup_authority(
            task_instance_id=package["task_instance_id"],
            updated_at="2026-10-05T09:51:05+09:00",
        )
        pending = continuation_transaction.build_initial_guard_lookup_pending(
            clean,
            package,
            marker,
            intent,
            proposal,
            live_guard_locator=continuation_transaction.TRANSACTION_GUARD_LOCATOR,
            updated_at="2026-10-05T09:51:06+09:00",
        )
        published = continuation_transaction.advance_guard_publication_to_published(
            intent,
            published_guard_digest=proposal["guard_digest"],
            updated_at="2026-10-05T09:51:07+09:00",
        )
        cancelled = {**intent, "state": "cancelled"}
        successor = {
            **proposal,
            "guard_revision": 2,
            "state": "committing",
            "commit_started": True,
            "commit_started_at": "2026-10-05T09:51:08+09:00",
            "previous_guard_digest": proposal["guard_digest"],
            "updated_at": "2026-10-05T09:51:09+09:00",
        }
        successor["guard_digest"] = continuation_transaction.transaction_guard_digest(successor)
        continuation_transaction.validate_transaction_guard(successor)

        cases = (
            (initial_publication, clean, "verified_absent", None, "verified_absent", "outside_initial_recovery_lane"),
            (initial_publication, clean, "present", proposal, "verified_absent", "needs_review"),
            (initial_publication, clean, "present", successor, "verified_absent", "needs_review"),
            (intent, clean, "verified_absent", None, "verified_absent", "branch1_needs_fresh_gates"),
            (intent, pending, "verified_absent", None, "verified_absent", "branch2_resume_pending"),
            (intent, pending, "present", proposal, "verified_absent", "branch2_resume_pending"),
            (intent, clean, "present", proposal, "verified_absent", "branch3_complete_metadata"),
            (published, clean, "present", proposal, "verified_absent", "published_replay"),
            (published, clean, "present", successor, "verified_absent", "delegate_direct_lookup"),
            (intent, clean, "unknown", None, "verified_absent", "needs_review"),
            (intent, clean, "verified_absent", None, "unknown", "needs_review"),
            (intent, clean, "verified_absent", None, "present", "delegate_direct_lookup"),
            (cancelled, clean, "verified_absent", None, "verified_absent", "delegate_cancellation_lane"),
            (cancelled, clean, "verified_absent", None, "unknown", "needs_review"),
            (cancelled, clean, "verified_absent", None, "present", "delegate_direct_lookup"),
        )
        before = tuple(
            continuation_transaction.canonical_json_bytes(record)
            for record in (
                package,
                marker,
                initial_publication,
                intent,
                proposal,
                clean,
                pending,
                published,
                cancelled,
                successor,
            )
        )
        for publication, authority, guard_observation, live_guard, receipt_observation, expected in cases:
            with self.subTest(expected=expected):
                decision = continuation_transaction.classify_initial_guard_recovery_prefix(
                    package,
                    marker,
                    publication,
                    proposal,
                    authority,
                    live_guard_locator=continuation_transaction.TRANSACTION_GUARD_LOCATOR,
                    live_guard_observation=guard_observation,
                    live_guard=live_guard,
                    receipt_observation=receipt_observation,
                )
                self.assertEqual(expected, decision.kind)

        third_pending = {
            **pending,
            "pending": {**pending["pending"], "new_record_digest": "f" * 64},
        }
        third_pending["record_digest"] = continuation_transaction.lookup_authority_record_digest(
            third_pending
        )
        with self.assertRaisesRegex(
            continuation_transaction.ContinuationCanonicalJsonError,
            "does not match the initial guard proposal",
        ):
            continuation_transaction.classify_initial_guard_recovery_prefix(
                package,
                marker,
                intent,
                proposal,
                third_pending,
                live_guard_locator=continuation_transaction.TRANSACTION_GUARD_LOCATOR,
                live_guard_observation="verified_absent",
                live_guard=None,
                receipt_observation="verified_absent",
            )
        with self.assertRaisesRegex(
            continuation_transaction.ContinuationCanonicalJsonError,
            "guard publication must be an object",
        ):
            continuation_transaction.classify_initial_guard_recovery_prefix(
                package,
                marker,
                "cancelled",  # type: ignore[arg-type]
                proposal,
                clean,
                live_guard_locator=continuation_transaction.TRANSACTION_GUARD_LOCATOR,
                live_guard_observation="verified_absent",
                live_guard=None,
                receipt_observation="verified_absent",
            )
        with self.assertRaisesRegex(
            continuation_transaction.ContinuationCanonicalJsonError,
            "transaction guard locator",
        ):
            continuation_transaction.classify_initial_guard_recovery_prefix(
                package,
                marker,
                intent,
                proposal,
                clean,
                live_guard_locator="transactions/other/guard.json",
                live_guard_observation="verified_absent",
                live_guard=None,
                receipt_observation="verified_absent",
            )
        after = tuple(
            continuation_transaction.canonical_json_bytes(record)
            for record in (
                package,
                marker,
                initial_publication,
                intent,
                proposal,
                clean,
                pending,
                published,
                cancelled,
                successor,
            )
        )
        self.assertEqual(before, after)

    def test_protocol_v2_initial_guard_snapshot_reader_reopens_durable_lineage_and_preserves_unknown(self) -> None:
        package = self._protocol_v2_transaction_package()
        initial_publication = continuation_transaction.build_initial_guard_publication(
            task_instance_id=package["task_instance_id"],
            operation_id=package["operation_id"],
            transaction_epoch=package["transaction_epoch"],
            package_digest=package["package_digest"],
            updated_at="2026-10-05T15:20:01+09:00",
        )
        marker = continuation_transaction.build_candidate_marker(
            package,
            initial_publication,
            published_at="2026-10-05T15:20:02+09:00",
        )
        intent = continuation_transaction.advance_guard_publication_to_publish_intent(
            initial_publication,
            updated_at="2026-10-05T15:20:03+09:00",
        )
        proposal = continuation_transaction.build_initial_transaction_guard(
            package,
            updated_at="2026-10-05T15:20:04+09:00",
        )
        authority = continuation_transaction.build_initial_lookup_authority(
            task_instance_id=package["task_instance_id"],
            updated_at="2026-10-05T15:20:05+09:00",
        )

        with tempfile.TemporaryDirectory() as directory:
            runtime_root = Path(directory)
            operation_root = runtime_root / "transactions" / package["operation_id"]
            operation_root.mkdir(parents=True)
            candidate_locator = f"candidates/{package['operation_id']}.json"
            continuation_transaction.publish_immutable_bytes(
                operation_root / "package.json",
                continuation_transaction.canonical_json_bytes(package),
            )
            continuation_transaction.publish_immutable_bytes(
                runtime_root / candidate_locator,
                continuation_transaction.canonical_json_bytes(marker),
            )
            continuation_transaction.initialize_guard_publication_record(
                operation_root,
                initial_publication,
            )
            continuation_transaction.persist_guard_publication_cas(
                operation_root,
                initial_publication,
                intent,
            )
            continuation_transaction.publish_transaction_guard_proposal(
                operation_root,
                proposal,
            )
            continuation_transaction.initialize_lookup_authority_record(
                runtime_root,
                authority,
            )

            snapshot = continuation_transaction.read_initial_guard_recovery_snapshot(
                runtime_root,
                operation_root,
                package_locator="package.json",
                candidate_marker_locator=candidate_locator,
            )
            self.assertEqual(package, snapshot.package)
            self.assertEqual(marker, snapshot.marker)
            self.assertEqual(intent, snapshot.publication)
            self.assertEqual(proposal, snapshot.proposal)
            self.assertEqual(authority, snapshot.authority)
            self.assertEqual(
                continuation_transaction.guard_history_locator(proposal),
                snapshot.proposal_locator,
            )
            self.assertEqual("verified_absent", snapshot.live_guard_observation)
            self.assertIsNone(snapshot.live_guard)
            self.assertEqual("verified_absent", snapshot.receipt_observation)
            self.assertEqual(
                f"receipts/{package['operation_id']}.json",
                snapshot.terminal_receipt_locator,
            )

            (runtime_root / continuation_transaction.TRANSACTION_GUARD_LOCATOR).write_bytes(b"{}")
            snapshot = continuation_transaction.read_initial_guard_recovery_snapshot(
                runtime_root,
                operation_root,
                package_locator="package.json",
                candidate_marker_locator=candidate_locator,
            )
            self.assertEqual("unknown", snapshot.live_guard_observation)
            self.assertIsNone(snapshot.live_guard)

            receipt_path = runtime_root / snapshot.terminal_receipt_locator
            receipt_path.parent.mkdir(parents=True, exist_ok=True)
            receipt_path.write_bytes(b"present-but-not-read-by-this-slice")
            snapshot = continuation_transaction.read_initial_guard_recovery_snapshot(
                runtime_root,
                operation_root,
                package_locator="package.json",
                candidate_marker_locator=candidate_locator,
            )
            self.assertEqual("present", snapshot.receipt_observation)

            (operation_root / "guard-publication.json").write_bytes(b"{}")
            with self.assertRaises(
                continuation_transaction.ContinuationCanonicalJsonError,
            ):
                continuation_transaction.read_initial_guard_recovery_snapshot(
                    runtime_root,
                    operation_root,
                    package_locator="package.json",
                    candidate_marker_locator=candidate_locator,
                )

    def test_protocol_v2_initial_guard_recovery_plan_preserves_branch_proof_boundaries(self) -> None:
        cases = {
            "branch1_needs_fresh_gates": (
                "persist_initial_guard_pending",
                (
                    "same_task_state_lock",
                    "fresh_snapshot",
                    "receipt_absence",
                    "owner_capability_credential_lease_generation",
                    "workspace_head_effect",
                    "classification_storage_legacy",
                    "six_targets_all_before",
                    "concurrent_writer_excluded",
                ),
                "lookup_guard_create_pending",
                True,
                False,
                None,
            ),
            "branch2_resume_pending": (
                "resume_initial_guard_lookup_publication",
                (
                    "same_task_state_lock",
                    "fresh_snapshot",
                    "receipt_absence",
                    "exact_guard_create_pending",
                    "six_targets_all_before",
                ),
                "exact_pending_live_guard_and_lookup_clean",
                True,
                False,
                None,
            ),
            "branch3_complete_metadata": (
                "complete_initial_guard_publication",
                (
                    "same_task_state_lock",
                    "fresh_snapshot",
                    "receipt_absence",
                    "exact_initial_live_guard",
                    "clean_lookup_authority",
                    "six_targets_all_before",
                    "workspace_head_effect",
                    "current_owner_capability_credential_status",
                    "concurrent_writer_excluded",
                ),
                "guard_publication_metadata",
                True,
                False,
                None,
            ),
            "published_replay": (
                "replay_published_initial_guard",
                (
                    "same_task_state_lock",
                    "fresh_snapshot",
                    "published_lineage",
                    "fresh_workspace_effect_observation",
                ),
                None,
                False,
                False,
                None,
            ),
            "needs_review": ("review", ("fresh_snapshot",), None, False, True, None),
            "delegate_direct_lookup": (
                "delegate_direct_lookup",
                ("fresh_direct_lookup",),
                None,
                False,
                False,
                "direct_lookup",
            ),
            "delegate_cancellation_lane": (
                "delegate_cancellation_lane",
                ("same_task_state_lock", "fresh_snapshot", "external_cancellation_authority"),
                None,
                False,
                True,
                "initial_guard_cancellation",
            ),
            "outside_initial_recovery_lane": ("not_applicable", (), None, False, False, None),
        }
        for kind, expected in cases.items():
            with self.subTest(kind=kind):
                plan = continuation_recovery.build_initial_guard_recovery_plan(
                    continuation_transaction.InitialGuardRecoveryPrefixDecision(kind, "test")
                )
                self.assertEqual(kind, plan.prefix_kind)
                self.assertEqual(expected[0], plan.action)
                self.assertEqual(expected[1], plan.required_proofs)
                self.assertEqual(expected[2], plan.allowed_write)
                self.assertEqual(expected[3], plan.reclassify_after_write)
                self.assertEqual(expected[4], plan.review_required)
                self.assertEqual(expected[5], plan.delegate)

        with self.assertRaises(continuation_recovery.ContinuationRecoveryError) as invalid_context:
            continuation_recovery.build_initial_guard_recovery_plan(object())  # type: ignore[arg-type]
        self.assertEqual("transaction_corrupt", invalid_context.exception.code)

        with self.assertRaises(continuation_recovery.ContinuationRecoveryError) as unsupported_context:
            continuation_recovery.build_initial_guard_recovery_plan(
                continuation_transaction.InitialGuardRecoveryPrefixDecision("future_prefix", "test")
            )
        self.assertEqual("transaction_corrupt", unsupported_context.exception.code)
        self.assertIn("unsupported", str(unsupported_context.exception))

    def test_protocol_v2_initial_guard_recovery_result_decision_preserves_routing_boundaries(self) -> None:
        def result(
            kind: str,
            *,
            publication_effect: str = "none",
            owner: str = "valid",
            observation: str = "clean",
        ):
            plan = continuation_recovery.build_initial_guard_recovery_plan(
                continuation_transaction.InitialGuardRecoveryPrefixDecision(kind, "test")
            )
            return continuation_recovery.build_initial_guard_recovery_result_decision(
                plan,
                publication_effect=publication_effect,
                owner_status=owner,
                observation_status=observation,
            )

        branch1 = result("branch1_needs_fresh_gates")
        self.assertEqual("continue", branch1.outcome)
        self.assertEqual("recover", branch1.routing)
        self.assertTrue(branch1.requires_recovery)
        self.assertTrue(branch1.reclassify_required)
        self.assertFalse(branch1.review_required)
        self.assertFalse(branch1.write_authority_granted)
        self.assertFalse(branch1.formal_operation_created)

        branch1_invalid = result("branch1_needs_fresh_gates", owner="invalid")
        self.assertEqual(("review", "review", True), (
            branch1_invalid.outcome,
            branch1_invalid.routing,
            branch1_invalid.review_required,
        ))
        branch1_unknown = result("branch1_needs_fresh_gates", owner="unknown")
        self.assertEqual(("fail_closed", "review"), (branch1_unknown.outcome, branch1_unknown.routing))

        branch2_invalid_owner = result("branch2_resume_pending", owner="invalid", observation="review")
        self.assertEqual("continue", branch2_invalid_owner.outcome)
        self.assertEqual("recover", branch2_invalid_owner.routing)
        self.assertTrue(branch2_invalid_owner.reclassify_required)
        self.assertTrue(branch2_invalid_owner.review_required)
        self.assertFalse(branch2_invalid_owner.write_authority_granted)

        branch3 = result("branch3_complete_metadata")
        self.assertEqual(("continue", "recover", False, True), (
            branch3.outcome,
            branch3.routing,
            branch3.review_required,
            branch3.requires_recovery,
        ))
        self.assertTrue(branch3.reclassify_required)
        self.assertFalse(branch3.write_authority_granted)
        self.assertFalse(branch3.formal_operation_created)

        branch3_review = result("branch3_complete_metadata", observation="review")
        self.assertEqual(("continue", "recover", True), (
            branch3_review.outcome,
            branch3_review.routing,
            branch3_review.review_required,
        ))

        resumed = result("published_replay", publication_effect="completed")
        self.assertEqual(("resumed", "no_action"), (resumed.outcome, resumed.routing))
        self.assertFalse(resumed.reclassify_required)
        resumed_invalid_owner = result("published_replay", publication_effect="completed", owner="invalid")
        self.assertEqual(("resumed", "recover"), (resumed_invalid_owner.outcome, resumed_invalid_owner.routing))
        resumed_review = result("published_replay", publication_effect="completed", observation="review")
        self.assertEqual(("resumed", "review", True), (
            resumed_review.outcome,
            resumed_review.routing,
            resumed_review.review_required,
        ))

        replay = result("published_replay", publication_effect="replayed")
        self.assertEqual(("replayed", "no_action"), (replay.outcome, replay.routing))
        self.assertFalse(replay.reclassify_required)
        replay_invalid_owner = result("published_replay", publication_effect="replayed", owner="invalid")
        self.assertEqual(("replayed", "recover"), (replay_invalid_owner.outcome, replay_invalid_owner.routing))
        replay_review = result("published_replay", publication_effect="replayed", observation="review")
        self.assertEqual(("replayed", "review", True), (
            replay_review.outcome,
            replay_review.routing,
            replay_review.review_required,
        ))

        needs_review = result("needs_review", owner="unknown", observation="unknown")
        self.assertEqual(("review", "review", True), (
            needs_review.outcome,
            needs_review.routing,
            needs_review.review_required,
        ))
        direct_lookup = result("delegate_direct_lookup", owner="unknown", observation="unknown")
        self.assertEqual(("delegated", None, "direct_lookup"), (
            direct_lookup.outcome,
            direct_lookup.routing,
            direct_lookup.delegate,
        ))
        cancellation = result("delegate_cancellation_lane", owner="invalid", observation="review")
        self.assertEqual(("delegated", None, "initial_guard_cancellation", True), (
            cancellation.outcome,
            cancellation.routing,
            cancellation.delegate,
            cancellation.review_required,
        ))
        outside = result("outside_initial_recovery_lane", owner="unknown", observation="unknown")
        self.assertEqual(("not_applicable", None), (outside.outcome, outside.routing))

    def test_protocol_v2_initial_guard_recovery_result_decision_never_downgrades_unknown_to_no_action(self) -> None:
        for kind in (
            "branch1_needs_fresh_gates",
            "branch2_resume_pending",
            "branch3_complete_metadata",
            "published_replay",
        ):
            with self.subTest(kind=kind):
                plan = continuation_recovery.build_initial_guard_recovery_plan(
                    continuation_transaction.InitialGuardRecoveryPrefixDecision(kind, "test")
                )
                decision = continuation_recovery.build_initial_guard_recovery_result_decision(
                    plan,
                    publication_effect="replayed" if kind == "published_replay" else "none",
                    owner_status="valid",
                    observation_status="unknown",
                )
                self.assertEqual("fail_closed", decision.outcome)
                self.assertEqual("review", decision.routing)
                self.assertTrue(decision.review_required)
                self.assertTrue(decision.requires_recovery)
                self.assertFalse(decision.write_authority_granted)
                self.assertFalse(decision.formal_operation_created)

        replay_plan = continuation_recovery.build_initial_guard_recovery_plan(
            continuation_transaction.InitialGuardRecoveryPrefixDecision("published_replay", "test")
        )
        owner_unknown = continuation_recovery.build_initial_guard_recovery_result_decision(
            replay_plan,
            publication_effect="replayed",
            owner_status="unknown",
            observation_status="clean",
        )
        self.assertEqual(("fail_closed", "review"), (owner_unknown.outcome, owner_unknown.routing))

        with self.assertRaises(continuation_recovery.ContinuationRecoveryError) as bad_owner:
            continuation_recovery.build_initial_guard_recovery_result_decision(
                replay_plan,
                publication_effect="replayed",
                owner_status="stale",
                observation_status="clean",
            )
        self.assertEqual("transaction_corrupt", bad_owner.exception.code)

        with self.assertRaises(continuation_recovery.ContinuationRecoveryError) as bad_observation:
            continuation_recovery.build_initial_guard_recovery_result_decision(
                replay_plan,
                publication_effect="replayed",
                owner_status="valid",
                observation_status="partial",
            )
        self.assertEqual("transaction_corrupt", bad_observation.exception.code)

        with self.assertRaises(continuation_recovery.ContinuationRecoveryError) as missing_effect:
            continuation_recovery.build_initial_guard_recovery_result_decision(
                replay_plan,
                publication_effect="none",
                owner_status="valid",
                observation_status="clean",
            )
        self.assertEqual("transaction_corrupt", missing_effect.exception.code)

        branch3_plan = continuation_recovery.build_initial_guard_recovery_plan(
            continuation_transaction.InitialGuardRecoveryPrefixDecision("branch3_complete_metadata", "test")
        )
        with self.assertRaises(continuation_recovery.ContinuationRecoveryError) as skipped_reopen:
            continuation_recovery.build_initial_guard_recovery_result_decision(
                branch3_plan,
                publication_effect="completed",
                owner_status="valid",
                observation_status="clean",
            )
        self.assertEqual("transaction_corrupt", skipped_reopen.exception.code)

    def test_protocol_v2_locked_initial_guard_recovery_context_binds_canonical_paths_and_five_second_lock(self) -> None:
        runtime_root = self.root / ".acf-runtime" / "task-a"
        lock_path = runtime_root / "state.lock"
        operation_id = "operation-abc123"
        operation_root = runtime_root / "transactions" / operation_id
        prefix = continuation_transaction.InitialGuardRecoveryPrefixDecision(
            "branch1_needs_fresh_gates",
            "test",
        )
        snapshot = SimpleNamespace(
            package={"operation_id": operation_id},
            marker={"marker": True},
            publication={"publication": True},
            proposal={"proposal": True},
            authority={"authority": True},
            live_guard_locator=continuation_transaction.TRANSACTION_GUARD_LOCATOR,
            live_guard_observation="verified_absent",
            live_guard=None,
            receipt_observation="verified_absent",
        )
        lock_calls: list[tuple[Path, float]] = []
        lock_held = False

        @contextmanager
        def fake_state_lock(path: Path, *, timeout_seconds: float = 10.0):
            nonlocal lock_held
            lock_calls.append((path, timeout_seconds))
            lock_held = True
            try:
                yield
            finally:
                lock_held = False

        def fake_read_snapshot(*args, **kwargs):
            self.assertTrue(lock_held)
            return snapshot

        def fake_classify_prefix(*args, **kwargs):
            self.assertTrue(lock_held)
            return prefix

        def fake_build_plan(decision):
            self.assertTrue(lock_held)
            self.assertIs(prefix, decision)
            return SimpleNamespace(action="persist_initial_guard_pending")

        with (
            patch.object(
                continuation,
                "_paths",
                return_value={"directory": runtime_root, "lock": lock_path},
            ),
            patch.object(continuation, "_state_lock", side_effect=fake_state_lock),
            patch.object(
                continuation_transaction,
                "_resolve_runtime_locator",
                return_value=operation_root,
            ) as resolve_operation_root,
            patch.object(
                continuation_transaction,
                "read_initial_guard_recovery_snapshot",
                side_effect=fake_read_snapshot,
            ) as read_snapshot,
            patch.object(
                continuation_transaction,
                "classify_initial_guard_recovery_prefix",
                side_effect=fake_classify_prefix,
            ) as classify_prefix,
            patch.object(
                continuation_recovery,
                "build_initial_guard_recovery_plan",
                side_effect=fake_build_plan,
            ),
        ):
            with continuation_recovery_commands.locked_initial_guard_recovery_context(
                self.root,
                "task-a",
                operation_id,
            ) as context:
                self.assertTrue(lock_held)
                self.assertEqual(runtime_root, context.runtime_root)
                self.assertEqual(operation_root, context.operation_root)
                self.assertEqual("package.json", context.package_locator)
                self.assertEqual(
                    f"candidates/{operation_id}.json",
                    context.candidate_marker_locator,
                )
                self.assertEqual("branch1_needs_fresh_gates", context.decision.kind)
                self.assertEqual("persist_initial_guard_pending", context.plan.action)
        self.assertFalse(lock_held)

        self.assertEqual(
            [(lock_path, continuation_recovery_commands.INITIAL_GUARD_RECOVERY_LOCK_TIMEOUT_SECONDS)],
            lock_calls,
        )
        resolve_operation_root.assert_called_once_with(
            runtime_root,
            f"transactions/{operation_id}",
        )
        read_snapshot.assert_called_once_with(
            runtime_root,
            operation_root,
            package_locator="package.json",
            candidate_marker_locator=f"candidates/{operation_id}.json",
            live_guard_locator=continuation_transaction.TRANSACTION_GUARD_LOCATOR,
        )
        classify_prefix.assert_called_once()

    def test_protocol_v2_locked_initial_guard_recovery_context_fails_closed_on_operation_identity_mismatch(self) -> None:
        runtime_root = self.root / ".acf-runtime" / "task-a"
        lock_path = runtime_root / "state.lock"
        snapshot = SimpleNamespace(package={"operation_id": "different-operation"})

        @contextmanager
        def fake_state_lock(path: Path, *, timeout_seconds: float = 10.0):
            self.assertEqual(lock_path, path)
            self.assertEqual(5.0, timeout_seconds)
            yield

        with (
            patch.object(
                continuation,
                "_paths",
                return_value={"directory": runtime_root, "lock": lock_path},
            ),
            patch.object(continuation, "_state_lock", side_effect=fake_state_lock),
            patch.object(
                continuation_transaction,
                "_resolve_runtime_locator",
                return_value=runtime_root / "transactions" / "operation-abc123",
            ),
            patch.object(
                continuation_transaction,
                "read_initial_guard_recovery_snapshot",
                return_value=snapshot,
            ),
            self.assertRaises(continuation.ContinuationError) as mismatch,
        ):
            with continuation_recovery_commands.locked_initial_guard_recovery_context(
                self.root,
                "task-a",
                "operation-abc123",
            ):
                self.fail("operation identity mismatch must fail before yielding")
        self.assertEqual("identity_conflict", mismatch.exception.code)
        self.assertEqual(2, mismatch.exception.exit_code)

        with self.assertRaises(continuation.ContinuationError) as unsafe_operation_id:
            with continuation_recovery_commands.locked_initial_guard_recovery_context(
                self.root,
                "task-a",
                "../escape",
            ):
                self.fail("unsafe operation id must never acquire the state lock")
        self.assertEqual("input_invalid", unsafe_operation_id.exception.code)
        self.assertEqual(2, unsafe_operation_id.exception.exit_code)

    def test_protocol_v2_locked_initial_guard_recovery_context_maps_known_path_and_busy_failures(self) -> None:
        runtime_root = self.root / ".acf-runtime" / "task-a"
        lock_path = runtime_root / "state.lock"
        lock_released = False

        @contextmanager
        def fake_state_lock(path: Path, *, timeout_seconds: float = 10.0):
            nonlocal lock_released
            self.assertEqual(lock_path, path)
            self.assertEqual(5.0, timeout_seconds)
            try:
                yield
            finally:
                lock_released = True

        with (
            patch.object(
                continuation,
                "_paths",
                return_value={"directory": runtime_root, "lock": lock_path},
            ),
            patch.object(continuation, "_state_lock", side_effect=fake_state_lock),
            patch.object(
                continuation_transaction,
                "_resolve_runtime_locator",
                side_effect=continuation_transaction.ContinuationRequestInvalid("redirected path"),
            ),
            self.assertRaises(continuation.ContinuationError) as redirected,
        ):
            with continuation_recovery_commands.locked_initial_guard_recovery_context(
                self.root,
                "task-a",
                "operation-abc123",
            ):
                self.fail("known path failure must fail before yielding")
        self.assertTrue(lock_released)
        self.assertEqual("request_invalid", redirected.exception.code)
        self.assertEqual(2, redirected.exception.exit_code)

        @contextmanager
        def busy_state_lock(path: Path, *, timeout_seconds: float = 10.0):
            raise continuation.ContinuationBusy("busy")
            yield  # pragma: no cover

        with (
            patch.object(
                continuation,
                "_paths",
                return_value={"directory": runtime_root, "lock": lock_path},
            ),
            patch.object(continuation, "_state_lock", side_effect=busy_state_lock),
            self.assertRaises(continuation.ContinuationError) as busy,
        ):
            with continuation_recovery_commands.locked_initial_guard_recovery_context(
                self.root,
                "task-a",
                "operation-abc123",
            ):
                self.fail("busy lock must fail before yielding")
        self.assertEqual("state_busy", busy.exception.code)
        self.assertEqual(3, busy.exception.exit_code)

    @unittest.skipUnless(os.name == "nt", "Windows junction semantics")
    def test_protocol_v2_locked_initial_guard_recovery_context_rejects_redirected_transactions_parent(self) -> None:
        with tempfile.TemporaryDirectory() as runtime_directory, tempfile.TemporaryDirectory() as outside:
            runtime_root = Path(runtime_directory)
            transactions_dir = runtime_root / "transactions"
            outside_dir = Path(outside)
            completed = subprocess.run(
                ["cmd.exe", "/d", "/c", "mklink", "/J", str(transactions_dir), str(outside_dir)],
                capture_output=True,
                text=True,
                check=False,
            )
            if completed.returncode != 0:
                self.skipTest(
                    f"junction creation unavailable: {completed.stderr or completed.stdout}"
                )

            @contextmanager
            def fake_state_lock(path: Path, *, timeout_seconds: float = 10.0):
                self.assertEqual(runtime_root / "state.lock", path)
                self.assertEqual(5.0, timeout_seconds)
                yield

            try:
                with (
                    patch.object(
                        continuation,
                        "_paths",
                        return_value={"directory": runtime_root, "lock": runtime_root / "state.lock"},
                    ),
                    patch.object(continuation, "_state_lock", side_effect=fake_state_lock),
                    patch.object(
                        continuation_transaction,
                        "read_initial_guard_recovery_snapshot",
                    ) as read_snapshot,
                    self.assertRaises(continuation.ContinuationError) as redirected,
                ):
                    with continuation_recovery_commands.locked_initial_guard_recovery_context(
                        self.root,
                        "task-a",
                        "operation-abc123",
                    ):
                        self.fail("redirected transactions parent must never yield")
                self.assertEqual("request_invalid", redirected.exception.code)
                self.assertEqual(2, redirected.exception.exit_code)
                read_snapshot.assert_not_called()
            finally:
                if transactions_dir.exists():
                    transactions_dir.rmdir()

    def test_state_lock_does_not_acquire_after_monotonic_deadline(self) -> None:
        lock_path = self.root / "state.lock"
        lock_path.write_bytes(b"0")
        locking_calls: list[int] = []

        def fake_locking(_fileno: int, mode: int, _count: int) -> None:
            locking_calls.append(mode)
            if len(locking_calls) == 1:
                raise OSError("busy before deadline")

        fake_msvcrt = SimpleNamespace(LK_NBLCK=1, LK_UNLCK=2, locking=fake_locking)
        with (
            patch.object(continuation, "msvcrt", fake_msvcrt),
            patch.object(continuation, "fcntl", None),
            patch.object(continuation.time, "monotonic", side_effect=[0.0, 0.01, 5.01]),
            patch.object(continuation.time, "sleep") as sleep,
            self.assertRaises(continuation.ContinuationBusy),
        ):
            with continuation._state_lock(lock_path, timeout_seconds=5.0):
                self.fail("lock acquired after the monotonic deadline")
        self.assertEqual([fake_msvcrt.LK_NBLCK], locking_calls)
        sleep.assert_called_once_with(0.05)

    def test_protocol_v2_locked_initial_guard_recovery_refresh_stays_under_same_lock(self) -> None:
        runtime_root = self.root / ".acf-runtime" / "task-a"
        operation_id = "operation-abc123"
        operation_root = runtime_root / "transactions" / operation_id
        lock_path = runtime_root / "state.lock"
        branch1 = continuation_transaction.InitialGuardRecoveryPrefixDecision(
            "branch1_needs_fresh_gates",
            "before branch1 mutation",
        )
        branch2 = continuation_transaction.InitialGuardRecoveryPrefixDecision(
            "branch2_resume_pending",
            "branch1 pending is now durable",
        )
        snapshot1 = SimpleNamespace(
            package={"operation_id": operation_id},
            marker={"marker": 1},
            publication={"publication": 1},
            proposal={"proposal": 1},
            authority={"authority": 1},
            live_guard_locator=continuation_transaction.TRANSACTION_GUARD_LOCATOR,
            live_guard_observation="verified_absent",
            live_guard=None,
            receipt_observation="verified_absent",
        )
        snapshot2 = SimpleNamespace(
            package={"operation_id": operation_id},
            marker={"marker": 2},
            publication={"publication": 2},
            proposal={"proposal": 2},
            authority={"authority": 2},
            live_guard_locator=continuation_transaction.TRANSACTION_GUARD_LOCATOR,
            live_guard_observation="verified_absent",
            live_guard=None,
            receipt_observation="verified_absent",
        )
        lock_held = False
        lock_entries = 0
        snapshot_reads = 0
        classifications = 0
        build_plan = continuation_recovery.build_initial_guard_recovery_plan

        @contextmanager
        def fake_state_lock(path: Path, *, timeout_seconds: float = 10.0):
            nonlocal lock_held, lock_entries
            self.assertEqual(lock_path, path)
            self.assertEqual(5.0, timeout_seconds)
            lock_entries += 1
            lock_held = True
            try:
                yield
            finally:
                lock_held = False

        def fake_read_snapshot(*args, **kwargs):
            nonlocal snapshot_reads
            self.assertTrue(lock_held)
            snapshot_reads += 1
            return snapshot1 if snapshot_reads == 1 else snapshot2

        def fake_classify(*args, **kwargs):
            nonlocal classifications
            self.assertTrue(lock_held)
            classifications += 1
            return branch1 if classifications == 1 else branch2

        def fake_build_plan(decision):
            self.assertTrue(lock_held)
            return build_plan(decision)

        with (
            patch.object(
                continuation,
                "_paths",
                return_value={"directory": runtime_root, "lock": lock_path},
            ),
            patch.object(continuation, "_state_lock", side_effect=fake_state_lock),
            patch.object(
                continuation_transaction,
                "_resolve_runtime_locator",
                return_value=operation_root,
            ) as resolve_runtime_locator,
            patch.object(
                continuation_transaction,
                "read_initial_guard_recovery_snapshot",
                side_effect=fake_read_snapshot,
            ),
            patch.object(
                continuation_transaction,
                "classify_initial_guard_recovery_prefix",
                side_effect=fake_classify,
            ),
            patch.object(
                continuation_recovery,
                "build_initial_guard_recovery_plan",
                side_effect=fake_build_plan,
            ),
        ):
            with continuation_recovery_commands.locked_initial_guard_recovery_context(
                self.root,
                "task-a",
                operation_id,
            ) as locked:
                self.assertEqual("branch1_needs_fresh_gates", locked.decision.kind)
                refreshed = continuation_recovery_commands.refresh_locked_initial_guard_recovery_context(
                    locked
                )
                self.assertTrue(lock_held)
                self.assertEqual("branch2_resume_pending", refreshed.decision.kind)
                self.assertIs(snapshot2, refreshed.snapshot)
                self.assertEqual(operation_root, refreshed.operation_root)

        self.assertFalse(lock_held)
        with self.assertRaises(continuation.ContinuationError) as stale_context:
            continuation_recovery_commands.refresh_locked_initial_guard_recovery_context(
                locked
            )
        self.assertEqual("input_invalid", stale_context.exception.code)
        self.assertEqual(2, stale_context.exception.exit_code)
        self.assertEqual(1, lock_entries)
        self.assertEqual(2, snapshot_reads)
        self.assertEqual(2, classifications)
        self.assertEqual(2, resolve_runtime_locator.call_count)

    def test_protocol_v2_locked_initial_guard_recovery_refresh_revalidates_runtime_path(self) -> None:
        runtime_root = self.root / ".acf-runtime" / "task-a"
        operation_id = "operation-abc123"
        operation_root = runtime_root / "transactions" / operation_id
        lock_path = runtime_root / "state.lock"
        prefix = continuation_transaction.InitialGuardRecoveryPrefixDecision(
            "branch1_needs_fresh_gates",
            "test",
        )
        snapshot = SimpleNamespace(
            package={"operation_id": operation_id},
            marker={"marker": True},
            publication={"publication": True},
            proposal={"proposal": True},
            authority={"authority": True},
            live_guard_locator=continuation_transaction.TRANSACTION_GUARD_LOCATOR,
            live_guard_observation="verified_absent",
            live_guard=None,
            receipt_observation="verified_absent",
        )

        @contextmanager
        def fake_state_lock(path: Path, *, timeout_seconds: float = 10.0):
            self.assertEqual(lock_path, path)
            self.assertEqual(5.0, timeout_seconds)
            yield

        with (
            patch.object(
                continuation,
                "_paths",
                return_value={"directory": runtime_root, "lock": lock_path},
            ),
            patch.object(continuation, "_state_lock", side_effect=fake_state_lock),
            patch.object(
                continuation_transaction,
                "_resolve_runtime_locator",
                side_effect=[
                    operation_root,
                    continuation_transaction.ContinuationRequestInvalid(
                        "transaction path was redirected"
                    ),
                ],
            ),
            patch.object(
                continuation_transaction,
                "read_initial_guard_recovery_snapshot",
                return_value=snapshot,
            ),
            patch.object(
                continuation_transaction,
                "classify_initial_guard_recovery_prefix",
                return_value=prefix,
            ),
        ):
            with continuation_recovery_commands.locked_initial_guard_recovery_context(
                self.root,
                "task-a",
                operation_id,
            ) as locked:
                with self.assertRaises(continuation.ContinuationError) as redirected:
                    continuation_recovery_commands.refresh_locked_initial_guard_recovery_context(
                        locked
                    )

        self.assertEqual("request_invalid", redirected.exception.code)
        self.assertEqual(2, redirected.exception.exit_code)

    def test_protocol_v2_initial_guard_branch2_and_branch3_are_response_loss_safe(self) -> None:
        package = self._protocol_v2_transaction_package()
        initial_publication = continuation_transaction.build_initial_guard_publication(
            task_instance_id=package["task_instance_id"],
            operation_id=package["operation_id"],
            transaction_epoch=package["transaction_epoch"],
            package_digest=package["package_digest"],
            updated_at="2026-10-04T15:13:01+09:00",
        )
        marker = continuation_transaction.build_candidate_marker(
            package,
            initial_publication,
            published_at="2026-10-04T15:13:02+09:00",
        )
        intent = continuation_transaction.advance_guard_publication_to_publish_intent(
            initial_publication,
            updated_at="2026-10-04T15:13:03+09:00",
        )
        guard = continuation_transaction.build_initial_transaction_guard(
            package,
            updated_at="2026-10-04T15:13:04+09:00",
        )
        initial_authority = continuation_transaction.build_initial_lookup_authority(
            task_instance_id=package["task_instance_id"],
            updated_at="2026-10-04T15:13:05+09:00",
        )
        publishing_authority = continuation_transaction.build_initial_guard_lookup_pending(
            initial_authority,
            package,
            marker,
            intent,
            guard,
            live_guard_locator=continuation_transaction.TRANSACTION_GUARD_LOCATOR,
            updated_at="2026-10-04T15:13:06+09:00",
        )

        with tempfile.TemporaryDirectory() as directory:
            runtime_root = Path(directory)
            operation_root = runtime_root / "transactions" / package["operation_id"]
            operation_root.mkdir(parents=True)
            continuation_transaction.initialize_guard_publication_record(
                operation_root,
                initial_publication,
            )
            continuation_transaction.persist_guard_publication_cas(
                operation_root,
                initial_publication,
                intent,
            )
            continuation_transaction.initialize_lookup_authority_record(
                runtime_root,
                initial_authority,
            )
            continuation_transaction.publish_transaction_guard_proposal(
                operation_root,
                guard,
            )
            continuation_transaction.persist_lookup_authority_cas(
                runtime_root,
                initial_authority,
                publishing_authority,
            )

            live_result, lookup_result, clean_authority = (
                continuation_transaction.resume_initial_guard_lookup_publication(
                    runtime_root,
                    operation_root,
                    package,
                    marker,
                    intent,
                    guard,
                    publishing_authority,
                    live_guard_locator=continuation_transaction.TRANSACTION_GUARD_LOCATOR,
                    completed_at="2026-10-04T15:13:07+09:00",
                )
            )
            self.assertEqual(("created", "updated"), (live_result, lookup_result))
            replay_live, replay_lookup, replay_clean = (
                continuation_transaction.resume_initial_guard_lookup_publication(
                    runtime_root,
                    operation_root,
                    package,
                    marker,
                    intent,
                    guard,
                    publishing_authority,
                    live_guard_locator=continuation_transaction.TRANSACTION_GUARD_LOCATOR,
                    completed_at="2026-10-04T15:13:09+09:00",
                )
            )
            self.assertEqual(("replayed", "replayed"), (replay_live, replay_lookup))
            self.assertEqual(clean_authority, replay_clean)
            self.assertEqual("2026-10-04T15:13:07+09:00", replay_clean["updated_at"])

            proposal_path = (
                operation_root / continuation_transaction.guard_history_locator(guard)
            )
            proposal_bytes = proposal_path.read_bytes()
            proposal_path.write_bytes(b"corrupt-initial-guard-proposal")
            try:
                with self.assertRaises(
                    continuation_transaction.ContinuationCasConflict
                ):
                    continuation_transaction.resume_initial_guard_lookup_publication(
                        runtime_root,
                        operation_root,
                        package,
                        marker,
                        intent,
                        guard,
                        publishing_authority,
                        live_guard_locator=continuation_transaction.TRANSACTION_GUARD_LOCATOR,
                        completed_at="2026-10-04T15:13:09+09:00",
                    )
            finally:
                proposal_path.write_bytes(proposal_bytes)

            publication_result, published = (
                continuation_transaction.complete_initial_guard_publication_after_fresh_proof(
                    runtime_root,
                    operation_root,
                    package,
                    marker,
                    intent,
                    guard,
                    clean_authority,
                    live_guard_locator=continuation_transaction.TRANSACTION_GUARD_LOCATOR,
                    updated_at="2026-10-04T15:13:08+09:00",
                )
            )
            self.assertEqual("updated", publication_result)
            replay_result, replay_published = (
                continuation_transaction.complete_initial_guard_publication_after_fresh_proof(
                    runtime_root,
                    operation_root,
                    package,
                    marker,
                    intent,
                    guard,
                    clean_authority,
                    live_guard_locator=continuation_transaction.TRANSACTION_GUARD_LOCATOR,
                    updated_at="2026-10-04T15:13:10+09:00",
                )
            )
            self.assertEqual("replayed", replay_result)
            self.assertEqual(published, replay_published)
            self.assertEqual("2026-10-04T15:13:08+09:00", replay_published["updated_at"])

            fresh_replay_result, fresh_replay_published = (
                continuation_transaction.complete_initial_guard_publication_after_fresh_proof(
                    runtime_root,
                    operation_root,
                    package,
                    marker,
                    published,
                    guard,
                    clean_authority,
                    live_guard_locator=continuation_transaction.TRANSACTION_GUARD_LOCATOR,
                    updated_at="2026-10-04T15:13:11+09:00",
                )
            )
            self.assertEqual("replayed", fresh_replay_result)
            self.assertEqual(published, fresh_replay_published)

            snapshot_paths = (
                operation_root / continuation_transaction.guard_history_locator(guard),
                runtime_root / continuation_transaction.TRANSACTION_GUARD_LOCATOR,
                runtime_root / "lookup-authority.json",
            )
            for publication_input in (intent, published):
                for snapshot_path in snapshot_paths:
                    with self.subTest(
                        publication_state=publication_input["state"],
                        snapshot=snapshot_path.name,
                    ):
                        original_bytes = snapshot_path.read_bytes()
                        snapshot_path.write_bytes(b"corrupt-snapshot")
                        try:
                            with self.assertRaises(
                                continuation_transaction.ContinuationCasConflict
                            ):
                                continuation_transaction.complete_initial_guard_publication_after_fresh_proof(
                                    runtime_root,
                                    operation_root,
                                    package,
                                    marker,
                                    publication_input,
                                    guard,
                                    clean_authority,
                                    live_guard_locator=continuation_transaction.TRANSACTION_GUARD_LOCATOR,
                                    updated_at="2026-10-04T15:13:12+09:00",
                                )
                        finally:
                            snapshot_path.write_bytes(original_bytes)

            drifted_guard = {
                **guard,
                "updated_at": "2026-10-04T15:13:13+09:00",
            }
            self.assertEqual(
                guard["guard_digest"],
                continuation_transaction.transaction_guard_digest(drifted_guard),
            )
            for publication_input in (intent, published):
                with self.subTest(
                    publication_state=publication_input["state"],
                    drift="initial_guard_updated_at",
                ):
                    with self.assertRaises(
                        continuation_transaction.ContinuationCasConflict
                    ):
                        continuation_transaction.complete_initial_guard_publication_after_fresh_proof(
                            runtime_root,
                            operation_root,
                            package,
                            marker,
                            publication_input,
                            drifted_guard,
                            clean_authority,
                            live_guard_locator=continuation_transaction.TRANSACTION_GUARD_LOCATOR,
                            updated_at="2026-10-04T15:13:14+09:00",
                        )

    def test_protocol_v2_initial_guard_branch2_rechecks_publication_fence_before_live_write(self) -> None:
        package = self._protocol_v2_transaction_package()
        initial_publication = continuation_transaction.build_initial_guard_publication(
            task_instance_id=package["task_instance_id"],
            operation_id=package["operation_id"],
            transaction_epoch=package["transaction_epoch"],
            package_digest=package["package_digest"],
            updated_at="2026-10-04T15:14:01+09:00",
        )
        marker = continuation_transaction.build_candidate_marker(
            package,
            initial_publication,
            published_at="2026-10-04T15:14:02+09:00",
        )
        intent = continuation_transaction.advance_guard_publication_to_publish_intent(
            initial_publication,
            updated_at="2026-10-04T15:14:03+09:00",
        )
        guard = continuation_transaction.build_initial_transaction_guard(
            package,
            updated_at="2026-10-04T15:14:04+09:00",
        )
        initial_authority = continuation_transaction.build_initial_lookup_authority(
            task_instance_id=package["task_instance_id"],
            updated_at="2026-10-04T15:14:05+09:00",
        )
        publishing_authority = continuation_transaction.build_initial_guard_lookup_pending(
            initial_authority,
            package,
            marker,
            intent,
            guard,
            live_guard_locator=continuation_transaction.TRANSACTION_GUARD_LOCATOR,
            updated_at="2026-10-04T15:14:06+09:00",
        )

        with tempfile.TemporaryDirectory() as directory:
            runtime_root = Path(directory)
            operation_root = runtime_root / "transactions" / package["operation_id"]
            operation_root.mkdir(parents=True)
            continuation_transaction.initialize_guard_publication_record(
                operation_root,
                initial_publication,
            )
            continuation_transaction.persist_guard_publication_cas(
                operation_root,
                initial_publication,
                intent,
            )
            continuation_transaction.initialize_lookup_authority_record(
                runtime_root,
                initial_authority,
            )
            continuation_transaction.publish_transaction_guard_proposal(
                operation_root,
                guard,
            )
            continuation_transaction.persist_lookup_authority_cas(
                runtime_root,
                initial_authority,
                publishing_authority,
            )

            stale_successor = continuation_transaction.advance_guard_publication_to_published(
                intent,
                published_guard_digest=guard["guard_digest"],
                updated_at="2026-10-04T15:14:07+09:00",
            )
            continuation_transaction.persist_guard_publication_cas(
                operation_root,
                intent,
                stale_successor,
            )
            with self.assertRaises(continuation_transaction.ContinuationCasConflict):
                continuation_transaction.resume_initial_guard_lookup_publication(
                    runtime_root,
                    operation_root,
                    package,
                    marker,
                    intent,
                    guard,
                    publishing_authority,
                    live_guard_locator=continuation_transaction.TRANSACTION_GUARD_LOCATOR,
                    completed_at="2026-10-04T15:14:08+09:00",
                )
            self.assertFalse((runtime_root / continuation_transaction.TRANSACTION_GUARD_LOCATOR).exists())

    def test_protocol_v2_initial_guard_branch2_rechecks_lookup_authority_before_live_write(self) -> None:
        package = self._protocol_v2_transaction_package()
        initial_publication = continuation_transaction.build_initial_guard_publication(
            task_instance_id=package["task_instance_id"],
            operation_id=package["operation_id"],
            transaction_epoch=package["transaction_epoch"],
            package_digest=package["package_digest"],
            updated_at="2026-10-04T15:15:01+09:00",
        )
        marker = continuation_transaction.build_candidate_marker(
            package,
            initial_publication,
            published_at="2026-10-04T15:15:02+09:00",
        )
        intent = continuation_transaction.advance_guard_publication_to_publish_intent(
            initial_publication,
            updated_at="2026-10-04T15:15:03+09:00",
        )
        guard = continuation_transaction.build_initial_transaction_guard(
            package,
            updated_at="2026-10-04T15:15:04+09:00",
        )
        initial_authority = continuation_transaction.build_initial_lookup_authority(
            task_instance_id=package["task_instance_id"],
            updated_at="2026-10-04T15:15:05+09:00",
        )
        publishing_authority = continuation_transaction.build_initial_guard_lookup_pending(
            initial_authority,
            package,
            marker,
            intent,
            guard,
            live_guard_locator=continuation_transaction.TRANSACTION_GUARD_LOCATOR,
            updated_at="2026-10-04T15:15:06+09:00",
        )
        stale_clean = continuation_transaction.complete_lookup_authority_publication(
            publishing_authority,
            updated_at="2026-10-04T15:15:07+09:00",
        )

        with tempfile.TemporaryDirectory() as directory:
            runtime_root = Path(directory)
            operation_root = runtime_root / "transactions" / package["operation_id"]
            operation_root.mkdir(parents=True)
            continuation_transaction.initialize_guard_publication_record(
                operation_root,
                initial_publication,
            )
            continuation_transaction.persist_guard_publication_cas(
                operation_root,
                initial_publication,
                intent,
            )
            continuation_transaction.initialize_lookup_authority_record(
                runtime_root,
                initial_authority,
            )
            continuation_transaction.publish_transaction_guard_proposal(
                operation_root,
                guard,
            )
            continuation_transaction.persist_lookup_authority_cas(
                runtime_root,
                initial_authority,
                publishing_authority,
            )
            continuation_transaction.persist_lookup_authority_cas(
                runtime_root,
                publishing_authority,
                stale_clean,
            )

            with self.assertRaises(continuation_transaction.ContinuationCasConflict):
                continuation_transaction.resume_initial_guard_lookup_publication(
                    runtime_root,
                    operation_root,
                    package,
                    marker,
                    intent,
                    guard,
                    publishing_authority,
                    live_guard_locator=continuation_transaction.TRANSACTION_GUARD_LOCATOR,
                    completed_at="2026-10-04T15:15:08+09:00",
                )
            self.assertFalse((runtime_root / continuation_transaction.TRANSACTION_GUARD_LOCATOR).exists())

    def test_protocol_v2_all_before_verifier_reopens_all_six_targets(self) -> None:
        package = self._protocol_v2_transaction_package()
        with tempfile.TemporaryDirectory() as directory:
            runtime_root = Path(directory)
            operation_root = runtime_root / "transactions" / package["operation_id"]
            operation_root.mkdir(parents=True)

            self.assertEqual(
                (
                    "state.json",
                    "rounds.json",
                    "workspace.json",
                    "last_run.json",
                    "coordination.json",
                    "lease.json",
                ),
                continuation_transaction.verify_transaction_targets_all_before(
                    runtime_root,
                    operation_root,
                    package,
                ),
            )

            (runtime_root / "state.json").write_bytes(b"third-state")
            with self.assertRaises(continuation_transaction.ContinuationCasConflict):
                continuation_transaction.verify_transaction_targets_all_before(
                    runtime_root,
                    operation_root,
                    package,
                )

    def test_protocol_v2_all_before_verifier_requires_exact_immutable_before_blob(self) -> None:
        package = self._protocol_v2_transaction_package()
        before_bytes = b'{"status":"running"}\n'
        target = dict(package["targets"][0])
        target.update(
            {
                "before_state": "present",
                "before_digest": continuation_transaction.workspace_content_digest(
                    before_bytes
                ),
                "before_blob_locator": "blobs/before-state.json",
            }
        )
        package["targets"] = [target, *package["targets"][1:]]
        package["package_digest"] = continuation_transaction.transaction_package_digest(package)

        with tempfile.TemporaryDirectory() as directory:
            runtime_root = Path(directory)
            operation_root = runtime_root / "transactions" / package["operation_id"]
            blob_path = operation_root / "blobs" / "before-state.json"
            blob_path.parent.mkdir(parents=True)
            blob_path.write_bytes(before_bytes)
            (runtime_root / "state.json").write_bytes(before_bytes)

            verified = continuation_transaction.verify_transaction_targets_all_before(
                runtime_root,
                operation_root,
                package,
            )
            self.assertEqual("state.json", verified[0])

            raw_target = {
                **target,
                "before_digest": hashlib.sha256(before_bytes).hexdigest(),
            }
            raw_package = {
                **package,
                "targets": [raw_target, *package["targets"][1:]],
            }
            raw_package["package_digest"] = (
                continuation_transaction.transaction_package_digest(raw_package)
            )
            with self.assertRaises(continuation_transaction.ContinuationCasConflict):
                continuation_transaction.verify_transaction_targets_all_before(
                    runtime_root,
                    operation_root,
                    raw_package,
                )

            (runtime_root / "state.json").write_bytes(b'{"status":"third"}\n')
            with self.assertRaises(continuation_transaction.ContinuationCasConflict):
                continuation_transaction.verify_transaction_targets_all_before(
                    runtime_root,
                    operation_root,
                    package,
                )

            (runtime_root / "state.json").write_bytes(before_bytes)
            blob_path.write_bytes(b"corrupt")
            with self.assertRaises(continuation_transaction.ContinuationCasConflict):
                continuation_transaction.verify_transaction_targets_all_before(
                    runtime_root,
                    operation_root,
                    package,
                )

    def test_protocol_v2_caller_request_locator_is_task_instance_wide(self) -> None:
        self.assertEqual(
            "continuation/requests/req-1.json",
            continuation_transaction.caller_request_locator("req-1"),
        )
        with self.assertRaises(continuation_transaction.ContinuationCanonicalJsonError):
            continuation_transaction.caller_request_locator("../req")
        with self.assertRaises(continuation_transaction.ContinuationCanonicalJsonError):
            continuation_transaction.caller_request_locator("req:ads")
        with self.assertRaises(continuation_transaction.ContinuationCanonicalJsonError):
            continuation_transaction.caller_request_locator("NUL")
        with self.assertRaises(continuation_transaction.ContinuationCanonicalJsonError):
            continuation_transaction.caller_request_locator("request.")

    def test_protocol_v2_caller_request_envelope_binds_request_id_across_scope_changes(self) -> None:
        payload = {
            "schema_version": "acf.continuation.request-payload.v1",
            "task_instance_id": "task-instance-1",
            "task_id": "WS900",
            "client_request_id": "req-1",
            "lease_id": "lease-1",
            "generation": 7,
            "expected_head": "a" * 40,
            "mode": "handoff",
            "checkpoint": {
                "schema_version": "acf.continuation.checkpoint-payload.v1",
                "status": "running",
                "stage": "phase-b",
                "next_action": "continue",
                "completed": [],
                "constraints": [],
                "supersede_constraints": [],
                "evidence_refs": [],
                "open_questions": [],
                "resolve_open_questions": [],
                "plan_refs": [],
                "verification": [],
            },
        }
        with tempfile.TemporaryDirectory() as directory:
            runtime_root = Path(directory)
            publication, first = continuation_transaction.bind_caller_request_envelope(
                runtime_root,
                payload,
                persisted_at="2026-10-04T16:45:00+09:00",
            )
            self.assertEqual("created", publication)
            self.assertEqual(
                continuation_transaction.CALLER_REQUEST_ENVELOPE_SCHEMA_VERSION,
                first["schema_version"],
            )
            self.assertEqual(
                continuation_transaction.canonical_json_bytes(payload),
                base64.b64decode(first["canonical_request_bytes_b64"]),
            )
            locator = continuation_transaction.caller_request_locator("req-1")
            path = runtime_root / locator
            original_bytes = path.read_bytes()

            replay, existing = continuation_transaction.bind_caller_request_envelope(
                runtime_root,
                payload,
                persisted_at="2026-10-04T16:46:00+09:00",
            )
            self.assertEqual("replayed", replay)
            self.assertEqual("2026-10-04T16:45:00+09:00", existing["persisted_at"])
            self.assertEqual(original_bytes, path.read_bytes())

            with self.assertRaises(continuation_transaction.ContinuationIdempotencyConflict):
                continuation_transaction.bind_caller_request_envelope(
                    runtime_root,
                    {**payload, "generation": 8},
                    persisted_at="2026-10-04T16:47:00+09:00",
                )
            self.assertEqual(original_bytes, path.read_bytes())

    def test_protocol_v2_caller_request_corruption_fails_closed_before_replay(self) -> None:
        payload = {
            "schema_version": "acf.continuation.request-payload.v1",
            "task_instance_id": "task-instance-1",
            "task_id": "WS900",
            "client_request_id": "req-corrupt",
            "lease_id": "lease-1",
            "generation": 7,
            "expected_head": "a" * 40,
            "mode": "handoff",
            "checkpoint": {
                "schema_version": "acf.continuation.checkpoint-payload.v1",
                "status": "running",
                "stage": None,
                "next_action": None,
                "completed": [],
                "constraints": [],
                "supersede_constraints": [],
                "evidence_refs": [],
                "open_questions": [],
                "resolve_open_questions": [],
                "plan_refs": [],
                "verification": [],
            },
        }
        with tempfile.TemporaryDirectory() as directory:
            runtime_root = Path(directory)
            envelope = continuation_transaction.build_caller_request_envelope(
                payload,
                persisted_at="2026-10-04T16:45:00+09:00",
            )
            envelope["request_digest"] = "0" * 64
            path = runtime_root / continuation_transaction.caller_request_locator("req-corrupt")
            path.parent.mkdir(parents=True)
            path.write_bytes(continuation_transaction.canonical_json_bytes(envelope))

            with self.assertRaises(continuation_transaction.ContinuationRequestInvalid):
                continuation_transaction.bind_caller_request_envelope(
                    runtime_root,
                    payload,
                    persisted_at="2026-10-04T16:46:00+09:00",
                )

    def test_protocol_v2_existing_caller_request_requires_full_typed_schema(self) -> None:
        payload = {
            "schema_version": "acf.continuation.request-payload.v1",
            "task_instance_id": "task-instance-1",
            "task_id": "WS900",
            "client_request_id": "req-typed",
            "lease_id": "lease-1",
            "generation": 7,
            "expected_head": "a" * 40,
            "mode": "handoff",
            "checkpoint": {
                "schema_version": "acf.continuation.checkpoint-payload.v1",
                "status": "running",
                "stage": "phase-b",
                "next_action": "continue",
                "completed": [],
                "constraints": [],
                "supersede_constraints": [],
                "evidence_refs": [],
                "open_questions": [],
                "resolve_open_questions": [],
                "plan_refs": [],
                "verification": [],
            },
        }
        with tempfile.TemporaryDirectory() as directory:
            runtime_root = Path(directory)
            envelope = continuation_transaction.build_caller_request_envelope(
                payload,
                persisted_at="2026-10-04T16:45:00+09:00",
            )
            invalid_payload = {
                **payload,
                "checkpoint": {**payload["checkpoint"], "status": "done"},
            }
            envelope["payload"] = invalid_payload
            envelope["request_digest"] = continuation_transaction.request_payload_digest(
                invalid_payload
            )
            envelope["canonical_request_bytes_b64"] = base64.b64encode(
                continuation_transaction.canonical_json_bytes(invalid_payload)
            ).decode("ascii")
            path = runtime_root / continuation_transaction.caller_request_locator("req-typed")
            path.parent.mkdir(parents=True)
            path.write_bytes(continuation_transaction.canonical_json_bytes(envelope))

            with self.assertRaisesRegex(
                continuation_transaction.ContinuationRequestInvalid,
                "checkpoint status",
            ):
                continuation_transaction.bind_caller_request_envelope(
                    runtime_root,
                    payload,
                    persisted_at="2026-10-04T16:46:00+09:00",
                )

            envelope = continuation_transaction.build_caller_request_envelope(
                payload,
                persisted_at="2026-10-04T16:45:00+09:00",
            )
            envelope["persisted_at"] = "garbage"
            path.write_bytes(continuation_transaction.canonical_json_bytes(envelope))
            with self.assertRaisesRegex(
                continuation_transaction.ContinuationRequestInvalid,
                "RFC3339",
            ):
                continuation_transaction.bind_caller_request_envelope(
                    runtime_root,
                    payload,
                    persisted_at="2026-10-04T16:46:00+09:00",
                )

    def test_protocol_v2_misplaced_caller_request_is_request_invalid(self) -> None:
        payload = {
            "schema_version": "acf.continuation.request-payload.v1",
            "task_instance_id": "task-instance-1",
            "task_id": "WS900",
            "client_request_id": "req-a",
            "lease_id": "lease-1",
            "generation": 7,
            "expected_head": "a" * 40,
            "mode": "handoff",
            "checkpoint": {
                "schema_version": "acf.continuation.checkpoint-payload.v1",
                "status": "running",
                "stage": "phase-b",
                "next_action": "continue",
                "completed": [],
                "constraints": [],
                "supersede_constraints": [],
                "evidence_refs": [],
                "open_questions": [],
                "resolve_open_questions": [],
                "plan_refs": [],
                "verification": [],
            },
        }
        with tempfile.TemporaryDirectory() as directory:
            runtime_root = Path(directory)
            envelope = continuation_transaction.build_caller_request_envelope(
                payload,
                persisted_at="2026-10-04T16:45:00+09:00",
            )
            wrong_path = runtime_root / continuation_transaction.caller_request_locator("req-b")
            wrong_path.parent.mkdir(parents=True)
            wrong_path.write_bytes(continuation_transaction.canonical_json_bytes(envelope))

            with self.assertRaisesRegex(
                continuation_transaction.ContinuationRequestInvalid,
                "locator identity",
            ):
                continuation_transaction.bind_caller_request_envelope(
                    runtime_root,
                    {**payload, "client_request_id": "req-b"},
                    persisted_at="2026-10-04T16:46:00+09:00",
                )

    @unittest.skipUnless(os.name == "nt", "Windows junction semantics")
    def test_protocol_v2_caller_request_rejects_junction_before_read_or_write(self) -> None:
        payload = {
            "schema_version": "acf.continuation.request-payload.v1",
            "task_instance_id": "task-instance-1",
            "task_id": "WS900",
            "client_request_id": "req-junction",
            "lease_id": "lease-1",
            "generation": 7,
            "expected_head": "a" * 40,
            "mode": "handoff",
            "checkpoint": {
                "schema_version": "acf.continuation.checkpoint-payload.v1",
                "status": "running",
                "stage": "phase-b",
                "next_action": "continue",
                "completed": [],
                "constraints": [],
                "supersede_constraints": [],
                "evidence_refs": [],
                "open_questions": [],
                "resolve_open_questions": [],
                "plan_refs": [],
                "verification": [],
            },
        }
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as outside:
            runtime_root = Path(directory)
            continuation_dir = runtime_root / "continuation"
            continuation_dir.mkdir()
            requests_dir = continuation_dir / "requests"
            outside_dir = Path(outside)
            completed = subprocess.run(
                ["cmd.exe", "/d", "/c", "mklink", "/J", str(requests_dir), str(outside_dir)],
                capture_output=True,
                text=True,
                check=False,
            )
            if completed.returncode != 0:
                self.skipTest(
                    f"junction creation unavailable: {completed.stderr or completed.stdout}"
                )
            try:
                with self.assertRaises(continuation_transaction.ContinuationRequestInvalid):
                    continuation_transaction.bind_caller_request_envelope(
                        runtime_root,
                        payload,
                        persisted_at="2026-10-04T16:46:00+09:00",
                    )
                self.assertFalse((outside_dir / "req-junction.json").exists())
            finally:
                if requests_dir.exists():
                    requests_dir.rmdir()

    def test_protocol_v2_immutable_publication_replays_and_rejects_conflict(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "transactions" / "op-1" / "package.json"
            first = b'{"schema_version":"acf.finalize.package.v1"}'
            self.assertEqual(
                "created",
                continuation_transaction.publish_immutable_bytes(path, first),
            )
            self.assertEqual(
                "replayed",
                continuation_transaction.publish_immutable_bytes(path, first),
            )
            with self.assertRaises(continuation_transaction.ContinuationImmutableConflict):
                continuation_transaction.publish_immutable_bytes(path, b"{}")
            self.assertEqual(first, path.read_bytes())

    def test_protocol_v2_immutable_publication_never_exposes_partial_final(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "transactions" / "op-1" / "package.json"
            content = b'{"schema_version":"acf.finalize.package.v1","complete":true}'

            def fail_after_prefix(fd: int, _: bytes) -> None:
                os.write(fd, b'{"schema_version":"partial')
                raise OSError("simulated crash-prefix write failure")

            with patch.object(
                continuation_transaction,
                "_write_all",
                side_effect=fail_after_prefix,
            ):
                with self.assertRaisesRegex(OSError, "simulated crash-prefix"):
                    continuation_transaction.publish_immutable_bytes(path, content)

            self.assertFalse(path.exists())
            self.assertEqual(
                "created",
                continuation_transaction.publish_immutable_bytes(path, content),
            )
            self.assertEqual(content, path.read_bytes())

    def test_protocol_v2_immutable_publication_race_preserves_first_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "transactions" / "op-1" / "package.json"
            first = b'{"schema_version":"acf.finalize.package.v1","winner":1}'

            def concurrent_publish(
                _src: str | os.PathLike[str],
                dst: str | os.PathLike[str],
            ) -> None:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(first)
                raise FileExistsError(str(dst))

            with patch.object(os, "link", side_effect=concurrent_publish):
                self.assertEqual(
                    "replayed",
                    continuation_transaction.publish_immutable_bytes(path, first),
                )
            self.assertEqual(first, path.read_bytes())

            conflict_path = Path(directory) / "transactions" / "op-2" / "package.json"

            def conflicting_publish(
                _src: str | os.PathLike[str],
                dst: str | os.PathLike[str],
            ) -> None:
                conflict_path.parent.mkdir(parents=True, exist_ok=True)
                conflict_path.write_bytes(b"different")
                raise FileExistsError(str(dst))

            with patch.object(os, "link", side_effect=conflicting_publish):
                with self.assertRaises(continuation_transaction.ContinuationImmutableConflict):
                    continuation_transaction.publish_immutable_bytes(conflict_path, first)
            self.assertEqual(b"different", conflict_path.read_bytes())


if __name__ == "__main__":
    unittest.main()
