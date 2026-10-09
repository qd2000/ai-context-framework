from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections.abc import Mapping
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


class RuntimeGitEnvironmentPreflightTests(unittest.TestCase):
    def test_runtime_git_capture_environment_override_precedes_job_and_popen(self) -> None:
        recovery = continuation_recovery_commands
        root = Path(".")

        for platform in ("nt", "posix"):
            with self.subTest(platform=platform):
                with (
                    patch.object(
                        recovery,
                        "os",
                        SimpleNamespace(name=platform, environ={"GIT_DIR": "forbidden"}),
                    ),
                    patch.object(recovery, "time", SimpleNamespace(monotonic=lambda: 100.0)),
                    patch.object(
                        recovery,
                        "_create_runtime_git_windows_job",
                        side_effect=AssertionError("unexpected Job creation"),
                    ) as create_job,
                    patch.object(
                        recovery.subprocess,
                        "Popen",
                        side_effect=AssertionError("unexpected Popen"),
                    ) as launch,
                ):
                    with self.assertRaises(
                        recovery.RuntimeWorkspaceObservationError
                    ) as captured:
                        recovery._run_runtime_git_bytes(
                            root,
                            ("status",),
                            deadline=101.0,
                        )

                self.assertEqual("git_environment_override", captured.exception.reason)
                self.assertIn("GIT_DIR", str(captured.exception))
                create_job.assert_not_called()
                launch.assert_not_called()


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

    @staticmethod
    def _protocol_v2_request_payload(*, expected_head: str) -> dict[str, object]:
        return {
            "schema_version": "acf.continuation.request-payload.v1",
            "task_instance_id": "task-instance-1",
            "task_id": "WS900",
            "client_request_id": "request-1",
            "lease_id": "lease-1",
            "generation": 7,
            "expected_head": expected_head,
            "mode": "handoff",
            "checkpoint": {
                "schema_version": "acf.continuation.checkpoint-payload.v1",
                "status": "running",
                "stage": "Phase B",
                "next_action": "continue durable finalize",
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

    @staticmethod
    def _bind_protocol_v2_package_to_request(
        package: dict[str, object],
        payload: dict[str, object],
        components: dict[str, object],
        fingerprint: dict[str, object],
    ) -> dict[str, object]:
        bound = json.loads(json.dumps(package))
        bound.update(
            {
                "operation_id": continuation_transaction.operation_id(
                    task_instance_id=str(payload["task_instance_id"]),
                    lease_id=str(payload["lease_id"]),
                    generation=int(payload["generation"]),
                    client_request_id=str(payload["client_request_id"]),
                ),
                "finalize_scope_id": continuation_transaction.finalize_scope_id(
                    task_instance_id=str(payload["task_instance_id"]),
                    lease_id=str(payload["lease_id"]),
                    generation=int(payload["generation"]),
                ),
                "task_instance_id": payload["task_instance_id"],
                "task_id": payload["task_id"],
                "client_request_id": payload["client_request_id"],
                "request_digest": continuation_transaction.request_payload_digest(payload),
                "lease_id": payload["lease_id"],
                "generation": payload["generation"],
                "expected_head": payload["expected_head"],
                "prepared_workspace_fingerprint": fingerprint["fingerprint_digest"],
                "prepared_workspace_snapshot_digest": (
                    continuation_transaction.prepared_workspace_snapshot_digest(components)
                ),
            }
        )
        bound["package_digest"] = continuation_transaction.transaction_package_digest(bound)
        return bound

    def _clean_protocol_v2_workspace_components(self) -> dict[str, object]:
        head = self._git("rev-parse", "HEAD").stdout.strip()
        return {
            "schema_version": "acf.continuation.workspace-components.v1",
            "snapshot_version": 1,
            "head": head,
            "index_stage": [],
            "tracked_dirty": [],
            "untracked": [],
            "rename_copy": [],
            "symlink": [],
            "stat_only": [],
            "submodule": [],
            "sampled_at": "2026-10-08T07:40:00Z",
        }

    @staticmethod
    def _protocol_v2_guard_cancellation(
        *,
        operation_id: str,
        authority_epoch: int,
        source_authority_revision: int,
        source_record_revision: int,
        previous_cancellation: dict[str, str] | None = None,
    ) -> dict[str, object]:
        package = ContinuationExecutionTests._protocol_v2_transaction_package(
            operation_id=operation_id,
        )
        expected_guard = continuation_transaction.build_initial_transaction_guard(
            package,
            updated_at="2026-10-05T18:00:00+09:00",
        )
        next_guard_digest = f"{source_authority_revision + 17:064x}"[-64:]
        pending = {
            "operation_id": operation_id,
            "namespace": "guard",
            "action": "update",
            "record_locator": continuation_transaction.TRANSACTION_GUARD_LOCATOR,
            "expected_record_digest": expected_guard["guard_digest"],
            "new_record_digest": next_guard_digest,
            "staged_record_locator": (
                f"transactions/{operation_id}/guard-history/2/{next_guard_digest}.json"
            ),
        }
        record: dict[str, object] = {
            "schema_version": continuation_transaction.GUARD_PROPOSAL_CANCELLATION_SCHEMA_VERSION,
            "task_instance_id": "task-instance-1",
            "operation_id": operation_id,
            "authority_epoch": authority_epoch,
            "source_authority_revision": source_authority_revision,
            "source_record_revision": source_record_revision,
            "source_authority_digest": "0" * 64,
            "pending": pending,
            "expected_guard": expected_guard,
            "reason": "authority_expired",
            "previous_cancellation": previous_cancellation,
            "published_at": "2026-10-05T18:01:00+09:00",
            "cancellation_digest": "0" * 64,
        }
        record["source_authority_digest"] = (
            continuation_transaction.guard_proposal_cancellation_source_authority_digest(
                record
            )
        )
        record["cancellation_digest"] = (
            continuation_transaction.guard_proposal_cancellation_digest(record)
        )
        return continuation_transaction.validate_guard_proposal_cancellation(record)

    @staticmethod
    def _protocol_v2_clean_lookup_authority(
        *,
        cancellation: dict[str, str] | None,
        authority_epoch: int,
        authority_revision: int,
        record_revision: int,
    ) -> dict[str, object]:
        record: dict[str, object] = {
            "schema_version": continuation_transaction.LOOKUP_AUTHORITY_SCHEMA_VERSION,
            "task_instance_id": "task-instance-1",
            "authority_epoch": authority_epoch,
            "authority_revision": authority_revision,
            "record_revision": record_revision,
            "state": "clean",
            "pending": None,
            "last_guard_cancellation": cancellation,
            "record_digest": "0" * 64,
            "updated_at": "2026-10-05T18:02:00+09:00",
        }
        record["record_digest"] = continuation_transaction.lookup_authority_record_digest(record)
        return continuation_transaction.validate_lookup_authority(record)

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

    def test_protocol_v2_lookup_authority_initialization_rejects_cancellation_history(
        self,
    ) -> None:
        authority = continuation_transaction.build_initial_lookup_authority(
            task_instance_id="task-instance-1",
            updated_at="2026-10-06T09:50:00+09:00",
        )
        forged = {
            **authority,
            "last_guard_cancellation": {
                "record_locator": (
                    "transactions/operation-old/guard-cancellations/"
                    f"{'a' * 64}.json"
                ),
                "record_digest": "b" * 64,
            },
        }
        forged["record_digest"] = continuation_transaction.lookup_authority_record_digest(
            forged
        )
        forged = continuation_transaction.validate_lookup_authority(forged)

        with tempfile.TemporaryDirectory() as directory:
            runtime_root = Path(directory)
            with self.assertRaisesRegex(
                continuation_transaction.ContinuationCanonicalJsonError,
                "initialization requires clean epoch-1 revision-0/record-1",
            ):
                continuation_transaction.initialize_lookup_authority_record(
                    runtime_root,
                    forged,
                )
            self.assertFalse((runtime_root / "lookup-authority.json").exists())

    def test_protocol_v2_normal_publication_requires_complete_cancellation_history(
        self,
    ) -> None:
        missing_pointer = {
            "record_locator": (
                "transactions/operation-old/guard-cancellations/"
                f"{'a' * 64}.json"
            ),
            "record_digest": "b" * 64,
        }
        authority = self._protocol_v2_clean_lookup_authority(
            cancellation=missing_pointer,
            authority_epoch=2,
            authority_revision=5,
            record_revision=9,
        )
        publishing = continuation_transaction.advance_lookup_authority_to_publishing_create(
            authority,
            operation_id="operation-new",
            namespace="candidate",
            record_locator="candidates/operation-new.json",
            new_record_digest="c" * 64,
            staged_record_locator="transactions/operation-new/candidate.json",
            updated_at="2026-10-06T09:51:00+09:00",
        )

        with tempfile.TemporaryDirectory() as directory:
            runtime_root = Path(directory)
            lookup_path = runtime_root / "lookup-authority.json"
            before_bytes = continuation_transaction.canonical_json_bytes(authority)
            lookup_path.write_bytes(before_bytes)

            with self.assertRaises(continuation_transaction.ContinuationLookupIncomplete):
                continuation_transaction.persist_lookup_authority_cas(
                    runtime_root,
                    authority,
                    publishing,
                )

            self.assertEqual(before_bytes, lookup_path.read_bytes())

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
            receipt_path.write_bytes(b"{}")
            snapshot = continuation_transaction.read_initial_guard_recovery_snapshot(
                runtime_root,
                operation_root,
                package_locator="package.json",
                candidate_marker_locator=candidate_locator,
            )
            self.assertEqual("unknown", snapshot.receipt_observation)

            receipt = continuation_transaction.build_terminal_receipt(
                package,
                terminal_outcome="committed",
                domain_outcome="released_to_running_handoff",
                published_at="2026-10-05T15:20:06+09:00",
            )
            receipt_path.write_bytes(continuation_transaction.canonical_json_bytes(receipt))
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
                    "clean_lookup_authority",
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
                    "clean_lookup_authority",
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

    def test_protocol_v2_locked_initial_guard_durable_proofs_are_bounded_and_fresh(self) -> None:
        runtime_root = self.root / ".acf-runtime" / "task-a"
        operation_id = "operation-abc123"
        operation_root = runtime_root / "transactions" / operation_id
        lock_path = runtime_root / "state.lock"
        decision = continuation_transaction.InitialGuardRecoveryPrefixDecision(
            "branch1_needs_fresh_gates",
            "fresh branch1 prefix",
        )
        package = {
            "operation_id": operation_id,
            "targets": [{"logical_target": "state.json"}, {"logical_target": "plan.json"}],
        }
        snapshot = SimpleNamespace(
            package=package,
            marker={"marker": True},
            publication={"publication": True},
            proposal={"proposal": True},
            authority={"state": "clean", "pending": None},
            live_guard_locator=continuation_transaction.TRANSACTION_GUARD_LOCATOR,
            live_guard_observation="verified_absent",
            live_guard=None,
            receipt_observation="verified_absent",
        )
        lock_held = False
        snapshot_reads = 0

        @contextmanager
        def fake_state_lock(path: Path, *, timeout_seconds: float = 10.0):
            nonlocal lock_held
            self.assertEqual(lock_path, path)
            self.assertEqual(5.0, timeout_seconds)
            lock_held = True
            try:
                yield
            finally:
                lock_held = False

        def fake_read_snapshot(*args, **kwargs):
            nonlocal snapshot_reads
            self.assertTrue(lock_held)
            snapshot_reads += 1
            return snapshot

        def fake_verify_targets(actual_runtime_root, actual_operation_root, actual_package):
            self.assertTrue(lock_held)
            self.assertEqual(runtime_root, actual_runtime_root)
            self.assertEqual(operation_root, actual_operation_root)
            self.assertIs(package, actual_package)
            return ("state.json", "plan.json")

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
            ),
            patch.object(
                continuation_transaction,
                "read_initial_guard_recovery_snapshot",
                side_effect=fake_read_snapshot,
            ),
            patch.object(
                continuation_transaction,
                "classify_initial_guard_recovery_prefix",
                return_value=decision,
            ),
            patch.object(
                continuation_transaction,
                "verify_lookup_guard_cancellation_chain",
                return_value=(),
            ) as verify_cancellations,
            patch.object(
                continuation_transaction,
                "verify_transaction_targets_all_before",
                side_effect=fake_verify_targets,
            ) as verify_targets,
        ):
            with continuation_recovery_commands.locked_initial_guard_recovery_context(
                self.root,
                "task-a",
                operation_id,
            ) as locked:
                fresh, proofs = (
                    continuation_recovery_commands.collect_locked_initial_guard_durable_proofs(
                        locked
                    )
                )
                self.assertTrue(lock_held)
                self.assertEqual("branch1_needs_fresh_gates", fresh.decision.kind)

        self.assertEqual(2, snapshot_reads)
        verify_cancellations.assert_called_once_with(runtime_root, snapshot.authority)
        verify_targets.assert_called_once()
        self.assertEqual(
            (
                "same_task_state_lock",
                "fresh_snapshot",
                "receipt_absence",
                "clean_lookup_authority",
                "six_targets_all_before",
            ),
            proofs.verified_proofs,
        )
        self.assertEqual(
            (
                "owner_capability_credential_lease_generation",
                "workspace_head_effect",
                "classification_storage_legacy",
                "concurrent_writer_excluded",
            ),
            proofs.remaining_proofs,
        )
        self.assertEqual(("state.json", "plan.json"), proofs.verified_targets)
        self.assertFalse(proofs.write_authority_granted)
        self.assertFalse(proofs.formal_operation_created)

    def test_protocol_v2_locked_initial_guard_durable_proofs_route_target_drift_to_review(self) -> None:
        runtime_root = self.root / ".acf-runtime" / "task-a"
        operation_id = "operation-abc123"
        operation_root = runtime_root / "transactions" / operation_id
        lock_path = runtime_root / "state.lock"
        decision = continuation_transaction.InitialGuardRecoveryPrefixDecision(
            "branch1_needs_fresh_gates",
            "fresh branch1 prefix",
        )
        snapshot = SimpleNamespace(
            package={"operation_id": operation_id, "targets": [{"logical_target": "state.json"}]},
            marker={"marker": True},
            publication={"publication": True},
            proposal={"proposal": True},
            authority={"state": "clean", "pending": None},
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
                return_value=operation_root,
            ),
            patch.object(
                continuation_transaction,
                "read_initial_guard_recovery_snapshot",
                return_value=snapshot,
            ),
            patch.object(
                continuation_transaction,
                "classify_initial_guard_recovery_prefix",
                return_value=decision,
            ),
            patch.object(
                continuation_transaction,
                "verify_lookup_guard_cancellation_chain",
                return_value=(),
            ),
            patch.object(
                continuation_transaction,
                "verify_transaction_targets_all_before",
                side_effect=continuation_transaction.ContinuationTargetBeforeImageDrift(
                    runtime_root / "state.json"
                ),
            ) as verify_targets,
        ):
            with continuation_recovery_commands.locked_initial_guard_recovery_context(
                self.root,
                "task-a",
                operation_id,
            ) as locked:
                fresh, proofs = (
                    continuation_recovery_commands.collect_locked_initial_guard_durable_proofs(
                        locked
                    )
                )
                self.assertEqual("needs_review", fresh.decision.kind)
                self.assertEqual("review", fresh.plan.action)
                self.assertIsNone(fresh.plan.allowed_write)
                self.assertTrue(fresh.plan.review_required)
                self.assertEqual("needs_review", proofs.prefix_kind)
                self.assertEqual(("fresh_snapshot",), proofs.verified_proofs)
                self.assertEqual((), proofs.remaining_proofs)
                self.assertEqual((), proofs.verified_targets)
                self.assertFalse(proofs.write_authority_granted)
                self.assertFalse(proofs.formal_operation_created)

                verify_targets.side_effect = continuation_transaction.ContinuationCasConflict(
                    operation_root / "blobs" / "before-state.json"
                )
                with self.assertRaises(continuation.ContinuationError) as corruption:
                    continuation_recovery_commands.collect_locked_initial_guard_durable_proofs(
                        locked
                    )

        self.assertEqual("transaction_corrupt", corruption.exception.code)
        self.assertEqual(5, corruption.exception.exit_code)

    def test_protocol_v2_guard_cancellation_chain_accepts_historical_two_node_lineage(
        self,
    ) -> None:
        runtime_root = self.root / ".acf-runtime" / "task-a"
        older = self._protocol_v2_guard_cancellation(
            operation_id="operation-old",
            authority_epoch=1,
            source_authority_revision=2,
            source_record_revision=4,
        )
        older_locator = continuation_transaction.guard_proposal_cancellation_locator(older)
        older_pointer = {
            "record_locator": older_locator,
            "record_digest": older["cancellation_digest"],
        }
        head = self._protocol_v2_guard_cancellation(
            operation_id="operation-new",
            authority_epoch=2,
            source_authority_revision=5,
            source_record_revision=11,
            previous_cancellation=older_pointer,
        )
        head_locator = continuation_transaction.guard_proposal_cancellation_locator(head)
        head_pointer = {
            "record_locator": head_locator,
            "record_digest": head["cancellation_digest"],
        }
        for locator, record in ((older_locator, older), (head_locator, head)):
            path = runtime_root.joinpath(*locator.split("/"))
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(continuation_transaction.canonical_json_bytes(record))
        authority = self._protocol_v2_clean_lookup_authority(
            cancellation=head_pointer,
            authority_epoch=2,
            authority_revision=5,
            record_revision=12,
        )

        verified = continuation_transaction.verify_lookup_guard_cancellation_chain(
            runtime_root,
            authority,
        )

        self.assertEqual(
            ("operation-new", "operation-old"),
            tuple(record["operation_id"] for record in verified),
        )
        self.assertEqual((2, 1), tuple(record["authority_epoch"] for record in verified))

    def test_protocol_v2_guard_cancellation_chain_missing_middle_is_lookup_incomplete(
        self,
    ) -> None:
        runtime_root = self.root / ".acf-runtime" / "task-a"
        missing_pointer = {
            "record_locator": (
                f"transactions/operation-old/guard-cancellations/{'a' * 64}.json"
            ),
            "record_digest": "b" * 64,
        }
        head = self._protocol_v2_guard_cancellation(
            operation_id="operation-new",
            authority_epoch=2,
            source_authority_revision=5,
            source_record_revision=8,
            previous_cancellation=missing_pointer,
        )
        head_locator = continuation_transaction.guard_proposal_cancellation_locator(head)
        head_path = runtime_root.joinpath(*head_locator.split("/"))
        head_path.parent.mkdir(parents=True, exist_ok=True)
        head_path.write_bytes(continuation_transaction.canonical_json_bytes(head))
        authority = self._protocol_v2_clean_lookup_authority(
            cancellation={
                "record_locator": head_locator,
                "record_digest": head["cancellation_digest"],
            },
            authority_epoch=2,
            authority_revision=5,
            record_revision=9,
        )

        with self.assertRaises(continuation_transaction.ContinuationLookupIncomplete):
            continuation_transaction.verify_lookup_guard_cancellation_chain(
                runtime_root,
                authority,
            )

    def test_protocol_v2_guard_cancellation_chain_digest_mismatch_is_corruption(
        self,
    ) -> None:
        runtime_root = self.root / ".acf-runtime" / "task-a"
        record = self._protocol_v2_guard_cancellation(
            operation_id="operation-new",
            authority_epoch=2,
            source_authority_revision=5,
            source_record_revision=8,
        )
        locator = continuation_transaction.guard_proposal_cancellation_locator(record)
        path = runtime_root.joinpath(*locator.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(continuation_transaction.canonical_json_bytes(record))
        authority = self._protocol_v2_clean_lookup_authority(
            cancellation={"record_locator": locator, "record_digest": "f" * 64},
            authority_epoch=2,
            authority_revision=5,
            record_revision=9,
        )

        with self.assertRaises(continuation_transaction.ContinuationCanonicalJsonError):
            continuation_transaction.verify_lookup_guard_cancellation_chain(
                runtime_root,
                authority,
            )

    def test_protocol_v2_guard_cancellation_chain_record_budget_is_lookup_incomplete(
        self,
    ) -> None:
        runtime_root = self.root / ".acf-runtime" / "task-a"
        record = self._protocol_v2_guard_cancellation(
            operation_id="operation-new",
            authority_epoch=2,
            source_authority_revision=5,
            source_record_revision=8,
        )
        locator = continuation_transaction.guard_proposal_cancellation_locator(record)
        path = runtime_root.joinpath(*locator.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(continuation_transaction.canonical_json_bytes(record))
        authority = self._protocol_v2_clean_lookup_authority(
            cancellation={
                "record_locator": locator,
                "record_digest": record["cancellation_digest"],
            },
            authority_epoch=2,
            authority_revision=5,
            record_revision=9,
        )

        with (
            patch.object(continuation_transaction, "GUARD_CANCELLATION_RECORD_MAX_BYTES", 1),
            self.assertRaises(continuation_transaction.ContinuationLookupIncomplete),
        ):
            continuation_transaction.verify_lookup_guard_cancellation_chain(
                runtime_root,
                authority,
            )

    def test_protocol_v2_guard_cancellation_chain_depth_budget_is_lookup_incomplete(
        self,
    ) -> None:
        runtime_root = self.root / ".acf-runtime" / "task-a"
        older = self._protocol_v2_guard_cancellation(
            operation_id="operation-old",
            authority_epoch=1,
            source_authority_revision=2,
            source_record_revision=4,
        )
        older_locator = continuation_transaction.guard_proposal_cancellation_locator(older)
        older_pointer = {
            "record_locator": older_locator,
            "record_digest": older["cancellation_digest"],
        }
        head = self._protocol_v2_guard_cancellation(
            operation_id="operation-new",
            authority_epoch=2,
            source_authority_revision=5,
            source_record_revision=8,
            previous_cancellation=older_pointer,
        )
        head_locator = continuation_transaction.guard_proposal_cancellation_locator(head)
        for locator, record in ((older_locator, older), (head_locator, head)):
            path = runtime_root.joinpath(*locator.split("/"))
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(continuation_transaction.canonical_json_bytes(record))
        authority = self._protocol_v2_clean_lookup_authority(
            cancellation={
                "record_locator": head_locator,
                "record_digest": head["cancellation_digest"],
            },
            authority_epoch=2,
            authority_revision=5,
            record_revision=9,
        )

        with (
            patch.object(continuation_transaction, "GUARD_CANCELLATION_CHAIN_MAX_DEPTH", 1),
            self.assertRaises(continuation_transaction.ContinuationLookupIncomplete),
        ):
            continuation_transaction.verify_lookup_guard_cancellation_chain(
                runtime_root,
                authority,
            )

    def test_protocol_v2_guard_cancellation_chain_aggregate_budget_is_lookup_incomplete(
        self,
    ) -> None:
        runtime_root = self.root / ".acf-runtime" / "task-a"
        older = self._protocol_v2_guard_cancellation(
            operation_id="operation-old",
            authority_epoch=1,
            source_authority_revision=2,
            source_record_revision=4,
        )
        older_locator = continuation_transaction.guard_proposal_cancellation_locator(older)
        older_pointer = {
            "record_locator": older_locator,
            "record_digest": older["cancellation_digest"],
        }
        head = self._protocol_v2_guard_cancellation(
            operation_id="operation-new",
            authority_epoch=2,
            source_authority_revision=5,
            source_record_revision=8,
            previous_cancellation=older_pointer,
        )
        head_locator = continuation_transaction.guard_proposal_cancellation_locator(head)
        older_bytes = continuation_transaction.canonical_json_bytes(older)
        head_bytes = continuation_transaction.canonical_json_bytes(head)
        for locator, content in ((older_locator, older_bytes), (head_locator, head_bytes)):
            path = runtime_root.joinpath(*locator.split("/"))
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        authority = self._protocol_v2_clean_lookup_authority(
            cancellation={
                "record_locator": head_locator,
                "record_digest": head["cancellation_digest"],
            },
            authority_epoch=2,
            authority_revision=5,
            record_revision=9,
        )

        with (
            patch.object(
                continuation_transaction,
                "GUARD_CANCELLATION_CHAIN_MAX_BYTES",
                len(head_bytes) + len(older_bytes) - 1,
            ),
            self.assertRaises(continuation_transaction.ContinuationLookupIncomplete),
        ):
            continuation_transaction.verify_lookup_guard_cancellation_chain(
                runtime_root,
                authority,
            )

    def test_protocol_v2_guard_cancellation_chain_future_epoch_is_corruption(
        self,
    ) -> None:
        runtime_root = self.root / ".acf-runtime" / "task-a"
        record = self._protocol_v2_guard_cancellation(
            operation_id="operation-new",
            authority_epoch=3,
            source_authority_revision=5,
            source_record_revision=8,
        )
        locator = continuation_transaction.guard_proposal_cancellation_locator(record)
        path = runtime_root.joinpath(*locator.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(continuation_transaction.canonical_json_bytes(record))
        authority = self._protocol_v2_clean_lookup_authority(
            cancellation={
                "record_locator": locator,
                "record_digest": record["cancellation_digest"],
            },
            authority_epoch=2,
            authority_revision=7,
            record_revision=9,
        )

        with self.assertRaises(continuation_transaction.ContinuationCanonicalJsonError):
            continuation_transaction.verify_lookup_guard_cancellation_chain(
                runtime_root,
                authority,
            )

    def test_protocol_v2_guard_cancellation_chain_non_monotone_history_is_corruption(
        self,
    ) -> None:
        runtime_root = self.root / ".acf-runtime" / "task-a"
        older = self._protocol_v2_guard_cancellation(
            operation_id="operation-old",
            authority_epoch=1,
            source_authority_revision=6,
            source_record_revision=4,
        )
        older_locator = continuation_transaction.guard_proposal_cancellation_locator(older)
        head = self._protocol_v2_guard_cancellation(
            operation_id="operation-new",
            authority_epoch=2,
            source_authority_revision=5,
            source_record_revision=8,
            previous_cancellation={
                "record_locator": older_locator,
                "record_digest": older["cancellation_digest"],
            },
        )
        head_locator = continuation_transaction.guard_proposal_cancellation_locator(head)
        for locator, record in ((older_locator, older), (head_locator, head)):
            path = runtime_root.joinpath(*locator.split("/"))
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(continuation_transaction.canonical_json_bytes(record))
        authority = self._protocol_v2_clean_lookup_authority(
            cancellation={
                "record_locator": head_locator,
                "record_digest": head["cancellation_digest"],
            },
            authority_epoch=2,
            authority_revision=7,
            record_revision=9,
        )

        with self.assertRaises(continuation_transaction.ContinuationCanonicalJsonError):
            continuation_transaction.verify_lookup_guard_cancellation_chain(
                runtime_root,
                authority,
            )

    def test_protocol_v2_guard_cancellation_chain_rejects_unreachable_same_epoch_counters(
        self,
    ) -> None:
        runtime_root = self.root / ".acf-runtime" / "task-a"
        record = self._protocol_v2_guard_cancellation(
            operation_id="operation-new",
            authority_epoch=1,
            source_authority_revision=2,
            source_record_revision=4,
        )
        locator = continuation_transaction.guard_proposal_cancellation_locator(record)
        path = runtime_root.joinpath(*locator.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(continuation_transaction.canonical_json_bytes(record))
        authority = self._protocol_v2_clean_lookup_authority(
            cancellation={
                "record_locator": locator,
                "record_digest": record["cancellation_digest"],
            },
            authority_epoch=1,
            authority_revision=3,
            record_revision=5,
        )

        with self.assertRaises(continuation_transaction.ContinuationCanonicalJsonError):
            continuation_transaction.verify_lookup_guard_cancellation_chain(
                runtime_root,
                authority,
            )

    def test_protocol_v2_guard_cancellation_chain_rejects_missing_cross_epoch_rotation_revision(
        self,
    ) -> None:
        runtime_root = self.root / ".acf-runtime" / "task-a"
        record = self._protocol_v2_guard_cancellation(
            operation_id="operation-old",
            authority_epoch=1,
            source_authority_revision=2,
            source_record_revision=4,
        )
        locator = continuation_transaction.guard_proposal_cancellation_locator(record)
        path = runtime_root.joinpath(*locator.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(continuation_transaction.canonical_json_bytes(record))
        pointer = {
            "record_locator": locator,
            "record_digest": record["cancellation_digest"],
        }

        unreachable = self._protocol_v2_clean_lookup_authority(
            cancellation=pointer,
            authority_epoch=2,
            authority_revision=2,
            record_revision=5,
        )
        with self.assertRaises(continuation_transaction.ContinuationCanonicalJsonError):
            continuation_transaction.verify_lookup_guard_cancellation_chain(
                runtime_root,
                unreachable,
            )

        reachable = self._protocol_v2_clean_lookup_authority(
            cancellation=pointer,
            authority_epoch=2,
            authority_revision=2,
            record_revision=6,
        )
        verified = continuation_transaction.verify_lookup_guard_cancellation_chain(
            runtime_root,
            reachable,
        )
        self.assertEqual(("operation-old",), tuple(item["operation_id"] for item in verified))

    def test_protocol_v2_guard_cancellation_chain_rejects_unreachable_cross_epoch_adjacent_source(
        self,
    ) -> None:
        runtime_root = self.root / ".acf-runtime" / "task-a"
        older = self._protocol_v2_guard_cancellation(
            operation_id="operation-old",
            authority_epoch=1,
            source_authority_revision=2,
            source_record_revision=4,
        )
        older_locator = continuation_transaction.guard_proposal_cancellation_locator(older)
        older_pointer = {
            "record_locator": older_locator,
            "record_digest": older["cancellation_digest"],
        }
        head = self._protocol_v2_guard_cancellation(
            operation_id="operation-new",
            authority_epoch=2,
            source_authority_revision=3,
            source_record_revision=6,
            previous_cancellation=older_pointer,
        )
        head_locator = continuation_transaction.guard_proposal_cancellation_locator(head)
        for locator, record in ((older_locator, older), (head_locator, head)):
            path = runtime_root.joinpath(*locator.split("/"))
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(continuation_transaction.canonical_json_bytes(record))

        authority = self._protocol_v2_clean_lookup_authority(
            cancellation={
                "record_locator": head_locator,
                "record_digest": head["cancellation_digest"],
            },
            authority_epoch=2,
            authority_revision=3,
            record_revision=7,
        )
        with self.assertRaises(continuation_transaction.ContinuationCanonicalJsonError):
            continuation_transaction.verify_lookup_guard_cancellation_chain(
                runtime_root,
                authority,
            )

    def test_protocol_v2_guard_cancellation_chain_locator_mismatch_is_corruption(
        self,
    ) -> None:
        runtime_root = self.root / ".acf-runtime" / "task-a"
        record = self._protocol_v2_guard_cancellation(
            operation_id="operation-new",
            authority_epoch=2,
            source_authority_revision=5,
            source_record_revision=8,
        )
        wrong_locator = (
            "transactions/operation-other/guard-cancellations/"
            f"{record['source_authority_digest']}.json"
        )
        path = runtime_root.joinpath(*wrong_locator.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(continuation_transaction.canonical_json_bytes(record))
        authority = self._protocol_v2_clean_lookup_authority(
            cancellation={
                "record_locator": wrong_locator,
                "record_digest": record["cancellation_digest"],
            },
            authority_epoch=2,
            authority_revision=5,
            record_revision=9,
        )

        with self.assertRaises(continuation_transaction.ContinuationCanonicalJsonError):
            continuation_transaction.verify_lookup_guard_cancellation_chain(
                runtime_root,
                authority,
            )

    def test_protocol_v2_locked_initial_guard_durable_proofs_verify_non_null_cancellation_chain(
        self,
    ) -> None:
        runtime_root = self.root / ".acf-runtime" / "task-a"
        operation_id = "operation-abc123"
        operation_root = runtime_root / "transactions" / operation_id
        lock_path = runtime_root / "state.lock"
        decision = continuation_transaction.InitialGuardRecoveryPrefixDecision(
            "branch3_complete_metadata",
            "exact initial live guard with clean lookup authority",
        )
        snapshot = SimpleNamespace(
            package={"operation_id": operation_id, "targets": [{"logical_target": "state.json"}]},
            marker={"marker": True},
            publication={"publication": True},
            proposal={"proposal": True},
            authority={
                "state": "clean",
                "pending": None,
                "last_guard_cancellation": {
                    "record_locator": (
                        f"transactions/{operation_id}/guard-cancellations/"
                        f"{'a' * 64}.json"
                    ),
                    "record_digest": "b" * 64,
                },
            },
            live_guard_locator=continuation_transaction.TRANSACTION_GUARD_LOCATOR,
            live_guard_observation="verified_present",
            live_guard={"guard": True},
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
                return_value=operation_root,
            ),
            patch.object(
                continuation_transaction,
                "read_initial_guard_recovery_snapshot",
                return_value=snapshot,
            ),
            patch.object(
                continuation_transaction,
                "classify_initial_guard_recovery_prefix",
                return_value=decision,
            ),
            patch.object(
                continuation_transaction,
                "verify_lookup_guard_cancellation_chain",
                return_value=({"operation_id": "historical-operation"},),
            ) as verify_chain,
            patch.object(
                continuation_transaction,
                "verify_transaction_targets_all_before",
                return_value=("state.json",),
            ) as verify_targets,
        ):
            with continuation_recovery_commands.locked_initial_guard_recovery_context(
                self.root,
                "task-a",
                operation_id,
            ) as locked:
                _, proofs = continuation_recovery_commands.collect_locked_initial_guard_durable_proofs(
                    locked
                )

        verify_chain.assert_called_once_with(runtime_root, snapshot.authority)
        verify_targets.assert_called_once()
        self.assertIn("clean_lookup_authority", proofs.verified_proofs)
        self.assertIn("six_targets_all_before", proofs.verified_proofs)
        self.assertEqual(("state.json",), proofs.verified_targets)
        self.assertFalse(proofs.write_authority_granted)
        self.assertFalse(proofs.formal_operation_created)

    def test_protocol_v2_locked_initial_guard_durable_proofs_map_missing_cancellation_chain_to_lookup_incomplete(
        self,
    ) -> None:
        runtime_root = self.root / ".acf-runtime" / "task-a"
        operation_id = "operation-abc123"
        operation_root = runtime_root / "transactions" / operation_id
        lock_path = runtime_root / "state.lock"
        decision = continuation_transaction.InitialGuardRecoveryPrefixDecision(
            "branch3_complete_metadata",
            "exact initial live guard with clean lookup authority",
        )
        snapshot = SimpleNamespace(
            package={"operation_id": operation_id, "targets": [{"logical_target": "state.json"}]},
            marker={"marker": True},
            publication={"publication": True},
            proposal={"proposal": True},
            authority={
                "state": "clean",
                "pending": None,
                "last_guard_cancellation": {
                    "record_locator": (
                        f"transactions/{operation_id}/guard-cancellations/{'a' * 64}.json"
                    ),
                    "record_digest": "b" * 64,
                },
            },
            live_guard_locator=continuation_transaction.TRANSACTION_GUARD_LOCATOR,
            live_guard_observation="verified_present",
            live_guard={"guard": True},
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
                return_value=operation_root,
            ),
            patch.object(
                continuation_transaction,
                "read_initial_guard_recovery_snapshot",
                return_value=snapshot,
            ),
            patch.object(
                continuation_transaction,
                "classify_initial_guard_recovery_prefix",
                return_value=decision,
            ),
            patch.object(
                continuation_transaction,
                "verify_lookup_guard_cancellation_chain",
                side_effect=continuation_transaction.ContinuationLookupIncomplete(
                    "guard cancellation audit is missing"
                ),
            ),
            patch.object(
                continuation_transaction,
                "verify_transaction_targets_all_before",
            ) as verify_targets,
        ):
            with continuation_recovery_commands.locked_initial_guard_recovery_context(
                self.root,
                "task-a",
                operation_id,
            ) as locked:
                with self.assertRaises(continuation.ContinuationError) as incomplete:
                    continuation_recovery_commands.collect_locked_initial_guard_durable_proofs(
                        locked
                    )

        self.assertEqual("operation_lookup_incomplete", incomplete.exception.code)
        self.assertEqual(4, incomplete.exception.exit_code)
        verify_targets.assert_not_called()

    def test_protocol_v2_published_replay_does_not_reopen_business_target_before_images(
        self,
    ) -> None:
        runtime_root = self.root / ".acf-runtime" / "task-a"
        operation_id = "operation-abc123"
        operation_root = runtime_root / "transactions" / operation_id
        lock_path = runtime_root / "state.lock"
        decision = continuation_transaction.InitialGuardRecoveryPrefixDecision(
            "published_replay",
            "published initial guard",
        )
        publication = {
            "phase": "published",
            "publication_revision": 2,
            "updated_at": "2026-10-05T20:00:00+09:00",
        }
        snapshot = SimpleNamespace(
            package={
                "operation_id": operation_id,
                "targets": [{"logical_target": "state.json", "before_state": "absent"}],
            },
            marker={"marker": True},
            publication=publication,
            proposal={"proposal": True},
            authority={"state": "clean", "pending": None},
            live_guard_locator=continuation_transaction.TRANSACTION_GUARD_LOCATOR,
            live_guard_observation="verified_present",
            live_guard={"guard": True},
            receipt_observation="verified_absent",
        )
        state_path = runtime_root / "state.json"
        state_path.parent.mkdir(parents=True)
        state_path.write_bytes(b"post-publication-state")
        before_state_bytes = state_path.read_bytes()
        before_publication = dict(publication)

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
                return_value=operation_root,
            ),
            patch.object(
                continuation_transaction,
                "read_initial_guard_recovery_snapshot",
                return_value=snapshot,
            ),
            patch.object(
                continuation_transaction,
                "classify_initial_guard_recovery_prefix",
                return_value=decision,
            ),
            patch.object(
                continuation_transaction,
                "verify_lookup_guard_cancellation_chain",
                return_value=(),
            ) as verify_cancellations,
            patch.object(
                continuation_transaction,
                "verify_transaction_targets_all_before",
            ) as verify_targets,
        ):
            with continuation_recovery_commands.locked_initial_guard_recovery_context(
                self.root,
                "task-a",
                operation_id,
            ) as locked:
                fresh, proofs = (
                    continuation_recovery_commands.collect_locked_initial_guard_durable_proofs(
                        locked
                    )
                )

        verify_targets.assert_not_called()
        verify_cancellations.assert_called_once_with(runtime_root, snapshot.authority)
        self.assertEqual("published_replay", fresh.decision.kind)
        self.assertEqual("published_replay", proofs.prefix_kind)
        self.assertEqual(
            (
                "same_task_state_lock",
                "fresh_snapshot",
                "published_lineage",
                "clean_lookup_authority",
            ),
            proofs.verified_proofs,
        )
        self.assertEqual(("fresh_workspace_effect_observation",), proofs.remaining_proofs)
        self.assertEqual((), proofs.verified_targets)
        self.assertFalse(proofs.write_authority_granted)
        self.assertFalse(proofs.formal_operation_created)
        self.assertEqual(before_state_bytes, state_path.read_bytes())
        self.assertEqual(before_publication, publication)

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

    def test_protocol_v2_initial_guard_branch2_fails_closed_when_inherited_cancellation_chain_is_missing(
        self,
    ) -> None:
        package = self._protocol_v2_transaction_package()
        initial_publication = continuation_transaction.build_initial_guard_publication(
            task_instance_id=package["task_instance_id"],
            operation_id=package["operation_id"],
            transaction_epoch=package["transaction_epoch"],
            package_digest=package["package_digest"],
            updated_at="2026-10-04T15:13:21+09:00",
        )
        marker = continuation_transaction.build_candidate_marker(
            package,
            initial_publication,
            published_at="2026-10-04T15:13:22+09:00",
        )
        intent = continuation_transaction.advance_guard_publication_to_publish_intent(
            initial_publication,
            updated_at="2026-10-04T15:13:23+09:00",
        )
        guard = continuation_transaction.build_initial_transaction_guard(
            package,
            updated_at="2026-10-04T15:13:24+09:00",
        )
        cancellation = self._protocol_v2_guard_cancellation(
            operation_id="operation-old",
            authority_epoch=1,
            source_authority_revision=2,
            source_record_revision=4,
        )
        cancellation_locator = continuation_transaction.guard_proposal_cancellation_locator(
            cancellation
        )
        cancellation_pointer = {
            "record_locator": cancellation_locator,
            "record_digest": cancellation["cancellation_digest"],
        }
        clean_authority = self._protocol_v2_clean_lookup_authority(
            cancellation=cancellation_pointer,
            authority_epoch=1,
            authority_revision=2,
            record_revision=5,
        )
        publishing_authority = continuation_transaction.build_initial_guard_lookup_pending(
            clean_authority,
            package,
            marker,
            intent,
            guard,
            live_guard_locator=continuation_transaction.TRANSACTION_GUARD_LOCATOR,
            updated_at="2026-10-04T15:13:25+09:00",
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
            cancellation_path = runtime_root.joinpath(*cancellation_locator.split("/"))
            cancellation_path.parent.mkdir(parents=True, exist_ok=True)
            cancellation_path.write_bytes(
                continuation_transaction.canonical_json_bytes(cancellation)
            )
            lookup_path = runtime_root / "lookup-authority.json"
            lookup_path.write_bytes(
                continuation_transaction.canonical_json_bytes(clean_authority)
            )
            continuation_transaction.publish_transaction_guard_proposal(
                operation_root,
                guard,
            )
            continuation_transaction.persist_lookup_authority_cas(
                runtime_root,
                clean_authority,
                publishing_authority,
            )
            before_lookup = lookup_path.read_bytes()
            cancellation_path.unlink()

            with self.assertRaises(continuation_transaction.ContinuationLookupIncomplete):
                continuation_transaction.resume_initial_guard_lookup_publication(
                    runtime_root,
                    operation_root,
                    package,
                    marker,
                    intent,
                    guard,
                    publishing_authority,
                    live_guard_locator=continuation_transaction.TRANSACTION_GUARD_LOCATOR,
                    completed_at="2026-10-04T15:13:26+09:00",
                )

            self.assertEqual(before_lookup, lookup_path.read_bytes())
            self.assertFalse(
                (runtime_root / continuation_transaction.TRANSACTION_GUARD_LOCATOR).exists()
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
            with self.assertRaises(
                continuation_transaction.ContinuationTargetBeforeImageDrift
            ) as drift:
                continuation_transaction.verify_transaction_targets_all_before(
                    runtime_root,
                    operation_root,
                    package,
                )
            self.assertEqual(runtime_root / "state.json", drift.exception.path)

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
            with self.assertRaises(
                continuation_transaction.ContinuationTargetBeforeImageDrift
            ) as changed:
                continuation_transaction.verify_transaction_targets_all_before(
                    runtime_root,
                    operation_root,
                    package,
                )
            self.assertEqual(runtime_root / "state.json", changed.exception.path)

            (runtime_root / "state.json").unlink()
            with self.assertRaises(
                continuation_transaction.ContinuationTargetBeforeImageDrift
            ) as missing:
                continuation_transaction.verify_transaction_targets_all_before(
                    runtime_root,
                    operation_root,
                    package,
                )
            self.assertEqual(runtime_root / "state.json", missing.exception.path)

            (runtime_root / "state.json").write_bytes(before_bytes)
            blob_path.write_bytes(b"corrupt")
            with self.assertRaises(continuation_transaction.ContinuationCasConflict) as corrupt:
                continuation_transaction.verify_transaction_targets_all_before(
                    runtime_root,
                    operation_root,
                    package,
                )
            self.assertNotIsInstance(
                corrupt.exception,
                continuation_transaction.ContinuationTargetBeforeImageDrift,
            )
            self.assertEqual(blob_path, corrupt.exception.path)

    def test_protocol_v2_all_before_verifier_prioritizes_witness_corruption_over_target_drift(
        self,
    ) -> None:
        package = self._protocol_v2_transaction_package()
        before_state = b'{"status":"running"}\n'
        before_rounds = b'{"rounds":[]}\n'
        targets = [dict(item) for item in package["targets"]]
        targets[0].update(
            {
                "before_state": "present",
                "before_digest": continuation_transaction.workspace_content_digest(before_state),
                "before_blob_locator": "blobs/before-state.json",
            }
        )
        targets[1].update(
            {
                "before_state": "present",
                "before_digest": continuation_transaction.workspace_content_digest(before_rounds),
                "before_blob_locator": "blobs/before-rounds.json",
            }
        )
        package["targets"] = targets
        package["package_digest"] = continuation_transaction.transaction_package_digest(package)

        with tempfile.TemporaryDirectory() as directory:
            runtime_root = Path(directory)
            operation_root = runtime_root / "transactions" / package["operation_id"]
            first_blob = operation_root / "blobs" / "before-state.json"
            second_blob = operation_root / "blobs" / "before-rounds.json"
            first_blob.parent.mkdir(parents=True)
            first_blob.write_bytes(before_state)
            second_blob.write_bytes(b"corrupt")
            (runtime_root / "state.json").write_bytes(b'{"status":"third"}\n')

            with self.assertRaises(continuation_transaction.ContinuationCasConflict) as conflict:
                continuation_transaction.verify_transaction_targets_all_before(
                    runtime_root,
                    operation_root,
                    package,
                )

            self.assertNotIsInstance(
                conflict.exception,
                continuation_transaction.ContinuationTargetBeforeImageDrift,
            )
            self.assertEqual(second_blob, conflict.exception.path)

    def test_protocol_v2_all_before_verifier_fails_closed_on_unknown_absence_io(
        self,
    ) -> None:
        package = self._protocol_v2_transaction_package()
        with tempfile.TemporaryDirectory() as directory:
            runtime_root = Path(directory)
            operation_root = runtime_root / "transactions" / package["operation_id"]
            operation_root.mkdir(parents=True)
            state_path = runtime_root / "state.json"
            path_type = type(state_path)
            original_stat = path_type.stat

            def guarded_stat(path: Path, *args, **kwargs):
                if path == state_path:
                    raise OSError(9, "bad file descriptor")
                return original_stat(path, *args, **kwargs)

            with (
                patch.object(
                    continuation_transaction,
                    "_resolve_runtime_locator",
                    side_effect=lambda root, locator: Path(root) / locator,
                ),
                patch.object(path_type, "stat", new=guarded_stat),
                self.assertRaises(continuation_transaction.ContinuationCasConflict) as conflict,
            ):
                continuation_transaction.verify_transaction_targets_all_before(
                    runtime_root,
                    operation_root,
                    package,
                )

            self.assertNotIsInstance(
                conflict.exception,
                continuation_transaction.ContinuationTargetBeforeImageDrift,
            )
            self.assertEqual(state_path, conflict.exception.path)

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

    def test_protocol_v2_terminal_receipt_schema_binds_terminal_domain_and_plan(self) -> None:
        package = self._protocol_v2_transaction_package()
        committed = continuation_transaction.build_terminal_receipt(
            package,
            terminal_outcome="committed",
            domain_outcome="released_to_running_handoff",
            published_at="2026-10-08T12:30:00Z",
        )
        self.assertTrue(committed["business_committed"])
        self.assertEqual("original", committed["effective_plan_kind"])
        self.assertEqual(
            package["original_plan_digest"], committed["effective_plan_digest"]
        )
        self.assertEqual(
            committed,
            continuation_transaction.validate_terminal_receipt_package_binding(
                committed,
                package,
            ),
        )
        self.assertEqual(
            committed["canonical_result_digest"],
            continuation_transaction.canonical_result_digest(
                {
                    **committed,
                    "canonical_result_digest": "0" * 64,
                    "receipt_digest": "1" * 64,
                    "published_at": "2026-10-08T12:31:00Z",
                }
            ),
        )

        aborted = continuation_transaction.build_terminal_receipt(
            package,
            terminal_outcome="aborted",
            domain_outcome="owner_authorized_abort",
            published_at="2026-10-08T12:32:00Z",
        )
        self.assertFalse(aborted["business_committed"])
        self.assertEqual("owner_authorized_abort", aborted["domain_outcome"])

        cancellation = {
            "record_locator": (
                "transactions/operation-1/guard-cancellations/" + "a" * 64 + ".json"
            ),
            "record_digest": "b" * 64,
        }
        externally_cancelled = continuation_transaction.build_terminal_receipt(
            package,
            terminal_outcome="aborted",
            domain_outcome="externally_cancelled_guard_publication",
            published_at="2026-10-08T12:33:00Z",
            initial_guard_cancellation=cancellation,
        )
        self.assertEqual(
            cancellation,
            externally_cancelled["initial_guard_cancellation"],
        )

        resolution_abort = continuation_transaction.build_terminal_receipt(
            package,
            terminal_outcome="aborted",
            domain_outcome="resolution_restored_original_before",
            published_at="2026-10-08T12:34:00Z",
            effective_plan_kind="resolution",
            effective_plan_digest="c" * 64,
            resolution_id="resolution-1",
            resolution_authority_digest="d" * 64,
            resolution_package_digest="e" * 64,
            effective_resolution_authority_digest="f" * 64,
            resolution_reauthorization_digests=("1" * 64,),
        )
        self.assertEqual("resolution", resolution_abort["effective_plan_kind"])

        with self.assertRaises(continuation_transaction.ContinuationCanonicalJsonError):
            continuation_transaction.build_terminal_receipt(
                package,
                terminal_outcome="committed",
                domain_outcome="owner_authorized_abort",
                published_at="2026-10-08T12:35:00Z",
            )
        with self.assertRaises(continuation_transaction.ContinuationCanonicalJsonError):
            continuation_transaction.build_terminal_receipt(
                package,
                terminal_outcome="aborted",
                domain_outcome="externally_cancelled_guard_publication",
                published_at="2026-10-08T12:36:00Z",
            )
        for field in ("terminal_outcome", "domain_outcome", "effective_plan_kind"):
            with self.subTest(non_string_enum=field):
                invalid = {**committed, field: []}
                with self.assertRaises(
                    continuation_transaction.ContinuationCanonicalJsonError
                ):
                    continuation_transaction.validate_terminal_receipt(invalid)

    def test_protocol_v2_terminal_receipt_publish_is_immutable_and_response_loss_safe(self) -> None:
        package = self._protocol_v2_transaction_package()
        with tempfile.TemporaryDirectory() as directory:
            runtime_root = Path(directory)
            first = continuation_transaction.build_terminal_receipt(
                package,
                terminal_outcome="committed",
                domain_outcome="released_to_running_handoff",
                published_at="2026-10-08T12:40:00Z",
            )
            status, locator, published = continuation_transaction.publish_terminal_receipt(
                runtime_root,
                first,
            )
            self.assertEqual("created", status)
            self.assertEqual(
                continuation_transaction.terminal_receipt_locator(package["operation_id"]),
                locator,
            )
            first_bytes = (runtime_root / locator).read_bytes()

            retry = continuation_transaction.build_terminal_receipt(
                package,
                terminal_outcome="committed",
                domain_outcome="released_to_running_handoff",
                published_at="2026-10-08T12:41:00Z",
            )
            status, replay_locator, replayed = (
                continuation_transaction.publish_terminal_receipt(runtime_root, retry)
            )
            self.assertEqual("replayed", status)
            self.assertEqual(locator, replay_locator)
            self.assertEqual(published, replayed)
            self.assertEqual(first_bytes, (runtime_root / locator).read_bytes())

            conflicting = continuation_transaction.build_terminal_receipt(
                package,
                terminal_outcome="committed",
                domain_outcome="released_to_reconciling",
                published_at="2026-10-08T12:42:00Z",
            )
            with self.assertRaises(continuation_transaction.ContinuationImmutableConflict):
                continuation_transaction.publish_terminal_receipt(
                    runtime_root,
                    conflicting,
                )
            self.assertEqual(first_bytes, (runtime_root / locator).read_bytes())

    def test_protocol_v2_terminal_response_loss_replay_is_read_only(self) -> None:
        components = self._clean_protocol_v2_workspace_components()
        fingerprint = continuation_transaction.build_workspace_fingerprint(components)
        payload = self._protocol_v2_request_payload(expected_head=str(components["head"]))
        package = self._bind_protocol_v2_package_to_request(
            self._protocol_v2_transaction_package(),
            payload,
            components,
            fingerprint,
        )
        with tempfile.TemporaryDirectory() as directory:
            runtime_root = Path(directory)
            lock_path = runtime_root / "state.lock"
            continuation_transaction.bind_caller_request_envelope(
                runtime_root, payload, persisted_at="2026-10-08T13:00:00Z"
            )
            receipt = continuation_transaction.build_terminal_receipt(
                package,
                terminal_outcome="committed",
                domain_outcome="released_to_running_handoff",
                published_at="2026-10-08T13:01:00Z",
            )
            continuation_transaction.publish_terminal_receipt(runtime_root, receipt)

            def snapshot() -> dict[str, bytes]:
                return {
                    str(path.relative_to(runtime_root)): path.read_bytes()
                    for path in runtime_root.rglob("*")
                    if path.is_file()
                }

            before = snapshot()

            @contextmanager
            def fake_state_lock(path: Path, *, timeout_seconds: float = 10.0):
                self.assertEqual(lock_path, path)
                yield

            with (
                patch.object(
                    continuation,
                    "_paths",
                    return_value={"directory": runtime_root, "lock": lock_path},
                ),
                patch.object(continuation, "_state_lock", side_effect=fake_state_lock),
                patch.object(
                    continuation_recovery_commands,
                    "sample_runtime_workspace_content_witnesses",
                    side_effect=AssertionError("terminal replay must not sample workspace"),
                ),
                patch.object(
                    continuation_recovery_commands,
                    "validate_runtime_prepared_workspace_binding",
                    side_effect=AssertionError("terminal replay must not revalidate workspace"),
                ),
            ):
                replayed = continuation_recovery_commands.prepare_runtime_transaction_guard(
                    self.root,
                    "WS900",
                    payload,
                    package,
                    components,
                    fingerprint,
                    prepared_at="2026-10-08T13:02:00Z",
                )
                modified_payload = json.loads(json.dumps(payload))
                modified_payload["checkpoint"]["next_action"] = "different intent"
                with self.assertRaises(
                    continuation_transaction.ContinuationIdempotencyConflict
                ):
                    continuation_recovery_commands.prepare_runtime_transaction_guard(
                        self.root,
                        "WS900",
                        modified_payload,
                        package,
                        components,
                        fingerprint,
                        prepared_at="2026-10-08T13:03:00Z",
                    )

            self.assertEqual("terminal_replayed", replayed["status"])
            self.assertEqual("replayed", replayed["call_disposition"])
            self.assertFalse(replayed["formal_operation_created"])
            self.assertFalse(replayed["write_authority_granted"])
            self.assertEqual(receipt, replayed["terminal_receipt"])
            self.assertEqual(before, snapshot())

            # Direct callers of the transaction primitive must also be
            # unable to revive a terminal operation or resample its checkout.
            direct = continuation_transaction.prepare_initial_transaction_guard(
                runtime_root,
                payload,
                package,
                components,
                fingerprint,
                content_witnesses=None,
                prepared_at="2026-10-08T13:04:00Z",
                refresh_prepared_workspace=lambda _: self.fail(
                    "terminal replay must not refresh prepared workspace"
                ),
            )
            self.assertEqual("terminal_replayed", direct["status"])
            self.assertEqual(before, snapshot())

        # A terminal receipt without its request envelope must not cause the
        # same operation to be prepared again as though it were new.
        with tempfile.TemporaryDirectory() as directory:
            orphan_root = Path(directory)
            continuation_transaction.publish_terminal_receipt(orphan_root, receipt)
            with self.assertRaises(
                continuation_transaction.ContinuationLookupIncomplete
            ):
                continuation_transaction.replay_terminal_preparation(
                    orphan_root, payload, package, prepared_at="2026-10-08T13:05:00Z"
                )

    def test_protocol_v2_aborted_terminal_response_loss_replay_is_read_only(self) -> None:
        components = self._clean_protocol_v2_workspace_components()
        fingerprint = continuation_transaction.build_workspace_fingerprint(components)
        payload = self._protocol_v2_request_payload(expected_head=str(components["head"]))
        package = self._bind_protocol_v2_package_to_request(
            self._protocol_v2_transaction_package(),
            payload,
            components,
            fingerprint,
        )
        with tempfile.TemporaryDirectory() as directory:
            runtime_root = Path(directory)
            continuation_transaction.bind_caller_request_envelope(
                runtime_root, payload, persisted_at="2026-10-08T13:06:00Z"
            )
            receipt = continuation_transaction.build_terminal_receipt(
                package,
                terminal_outcome="aborted",
                domain_outcome="owner_authorized_abort",
                published_at="2026-10-08T13:07:00Z",
            )
            continuation_transaction.publish_terminal_receipt(runtime_root, receipt)
            before = {
                str(path.relative_to(runtime_root)): path.read_bytes()
                for path in runtime_root.rglob("*")
                if path.is_file()
            }
            replayed = continuation_transaction.prepare_initial_transaction_guard(
                runtime_root,
                payload,
                package,
                components,
                fingerprint,
                content_witnesses=None,
                prepared_at="2026-10-08T13:08:00Z",
                refresh_prepared_workspace=lambda _: self.fail(
                    "an aborted terminal replay must not refresh workspace"
                ),
            )
            self.assertEqual("terminal_replayed", replayed["status"])
            self.assertFalse(replayed["formal_operation_created"])
            self.assertFalse(replayed["write_authority_granted"])
            self.assertEqual("aborted", replayed["terminal_receipt"]["terminal_outcome"])
            self.assertEqual(
                before,
                {
                    str(path.relative_to(runtime_root)): path.read_bytes()
                    for path in runtime_root.rglob("*")
                    if path.is_file()
                },
            )

    def test_protocol_v2_corrupt_caller_request_is_lookup_incomplete(self) -> None:
        payload = self._protocol_v2_request_payload(expected_head="a" * 40)
        components = self._clean_protocol_v2_workspace_components()
        fingerprint = continuation_transaction.build_workspace_fingerprint(components)
        package = self._bind_protocol_v2_package_to_request(
            self._protocol_v2_transaction_package(),
            payload,
            components,
            fingerprint,
        )
        envelope = continuation_transaction.build_caller_request_envelope(
            payload, persisted_at="2026-10-08T13:09:00Z"
        )
        with tempfile.TemporaryDirectory() as directory:
            runtime_root = Path(directory)
            request_path = runtime_root / envelope["request_file_locator"]
            request_path.parent.mkdir(parents=True)
            request_path.write_bytes(b"{invalid")
            with self.assertRaises(continuation_transaction.ContinuationLookupIncomplete):
                continuation_transaction.direct_lookup_request(
                    runtime_root, str(payload["client_request_id"])
                )

            receipt = continuation_transaction.build_terminal_receipt(
                package,
                terminal_outcome="committed",
                domain_outcome="released_to_running_handoff",
                published_at="2026-10-08T13:10:00Z",
            )
            continuation_transaction.publish_terminal_receipt(runtime_root, receipt)
            with self.assertRaises(continuation_transaction.ContinuationLookupIncomplete):
                continuation_transaction.replay_terminal_preparation(
                    runtime_root,
                    payload,
                    package,
                    prepared_at="2026-10-08T13:11:00Z",
                )

    def test_protocol_v2_direct_request_lookup_reaches_bound_candidate_and_receipt(self) -> None:
        components = self._clean_protocol_v2_workspace_components()
        fingerprint = continuation_transaction.build_workspace_fingerprint(components)
        payload = self._protocol_v2_request_payload(expected_head=str(components["head"]))
        package = self._bind_protocol_v2_package_to_request(
            self._protocol_v2_transaction_package(),
            payload,
            components,
            fingerprint,
        )
        with tempfile.TemporaryDirectory() as directory:
            runtime_root = Path(directory)
            absent = continuation_transaction.direct_lookup_request(
                runtime_root,
                str(payload["client_request_id"]),
            )
            self.assertEqual("absent", absent["status"])

            clean_authority = continuation_transaction.build_initial_lookup_authority(
                task_instance_id=str(payload["task_instance_id"]),
                updated_at="2026-10-08T12:44:00Z",
            )
            continuation_transaction.initialize_lookup_authority_record(
                runtime_root,
                clean_authority,
            )

            continuation_transaction.bind_caller_request_envelope(
                runtime_root,
                payload,
                persisted_at="2026-10-08T12:45:00Z",
            )
            request_bound = continuation_transaction.direct_lookup_request(
                runtime_root,
                str(payload["client_request_id"]),
            )
            self.assertEqual("request_bound", request_bound["status"])
            self.assertEqual(package["operation_id"], request_bound["operation_id"])

            publication = continuation_transaction.build_initial_guard_publication(
                task_instance_id=str(package["task_instance_id"]),
                operation_id=str(package["operation_id"]),
                transaction_epoch=str(package["transaction_epoch"]),
                package_digest=str(package["package_digest"]),
                updated_at="2026-10-08T12:46:00Z",
            )
            marker = continuation_transaction.build_candidate_marker(
                package,
                publication,
                published_at="2026-10-08T12:46:01Z",
            )
            continuation_transaction.publish_candidate_marker(runtime_root, marker)
            nonterminal = continuation_transaction.direct_lookup_request(
                runtime_root,
                str(payload["client_request_id"]),
            )
            self.assertEqual("nonterminal", nonterminal["status"])
            self.assertEqual(
                "nonterminal",
                continuation_transaction.direct_lookup_operation(
                    runtime_root,
                    str(package["operation_id"]),
                )["status"],
            )

            receipt = continuation_transaction.build_terminal_receipt(
                package,
                terminal_outcome="committed",
                domain_outcome="released_to_running_handoff",
                published_at="2026-10-08T12:47:00Z",
            )
            continuation_transaction.publish_terminal_receipt(runtime_root, receipt)
            terminal = continuation_transaction.direct_lookup_request(
                runtime_root,
                str(payload["client_request_id"]),
            )
            self.assertEqual("terminal", terminal["status"])
            self.assertEqual(
                receipt["receipt_digest"],
                terminal["operation_lookup"]["terminal_receipt"]["receipt_digest"],
            )
            self.assertEqual(
                "terminal",
                continuation_transaction.direct_lookup_operation(
                    runtime_root,
                    str(package["operation_id"]),
                )["status"],
            )

    def test_protocol_v2_direct_lookup_never_turns_corrupt_receipt_into_not_found(self) -> None:
        payload = self._protocol_v2_request_payload(expected_head="a" * 40)
        envelope = continuation_transaction.build_caller_request_envelope(
            payload,
            persisted_at="2026-10-08T12:50:00Z",
        )
        with tempfile.TemporaryDirectory() as directory:
            runtime_root = Path(directory)
            continuation_transaction.bind_caller_request_envelope(
                runtime_root,
                payload,
                persisted_at="2026-10-08T12:50:00Z",
            )
            receipt_path = runtime_root / continuation_transaction.terminal_receipt_locator(
                envelope["operation_id"]
            )
            receipt_path.parent.mkdir(parents=True)
            receipt_path.write_bytes(b"{}")

            with self.assertRaises(continuation_transaction.ContinuationLookupIncomplete):
                continuation_transaction.direct_lookup_operation(
                    runtime_root,
                    envelope["operation_id"],
                )
            with self.assertRaises(continuation_transaction.ContinuationLookupIncomplete):
                continuation_transaction.direct_lookup_request(
                    runtime_root,
                    str(payload["client_request_id"]),
                )

    def test_protocol_v2_direct_operation_absence_requires_complete_clean_authority(self) -> None:
        operation_id_value = "operation-lookup-1"
        with tempfile.TemporaryDirectory() as directory:
            runtime_root = Path(directory)
            with self.assertRaises(continuation_transaction.ContinuationLookupIncomplete):
                continuation_transaction.direct_lookup_operation(
                    runtime_root,
                    operation_id_value,
                )

            clean = continuation_transaction.build_initial_lookup_authority(
                task_instance_id="task-instance-1",
                updated_at="2026-10-08T12:55:00Z",
            )
            publishing = continuation_transaction.advance_lookup_authority_to_publishing_create(
                clean,
                operation_id=operation_id_value,
                namespace="candidate",
                record_locator=continuation_transaction.candidate_marker_locator(
                    operation_id_value
                ),
                new_record_digest="a" * 64,
                staged_record_locator=continuation_transaction.candidate_marker_staging_locator(),
                updated_at="2026-10-08T12:55:01Z",
            )
            authority_path = runtime_root / "lookup-authority.json"
            authority_path.write_bytes(
                continuation_transaction.canonical_json_bytes(publishing)
            )
            with self.assertRaises(continuation_transaction.ContinuationLookupIncomplete):
                continuation_transaction.direct_lookup_operation(
                    runtime_root,
                    operation_id_value,
                )

            authority_path.write_bytes(continuation_transaction.canonical_json_bytes(clean))
            absent = continuation_transaction.direct_lookup_operation(
                runtime_root,
                operation_id_value,
            )
            self.assertEqual("absent", absent["status"])

    def test_protocol_v2_direct_lookup_rejects_non_string_authority_enums(self) -> None:
        clean = continuation_transaction.build_initial_lookup_authority(
            task_instance_id="task-instance-1",
            updated_at="2026-10-08T12:55:00Z",
        )
        publishing = continuation_transaction.advance_lookup_authority_to_publishing_create(
            clean,
            operation_id="operation-lookup-1",
            namespace="candidate",
            record_locator="candidates/operation-lookup-1.json",
            new_record_digest="a" * 64,
            staged_record_locator="transactions/operation-lookup-1/candidate.json",
            updated_at="2026-10-08T12:55:01Z",
        )
        cases = (
            ("state", {**clean, "state": []}),
            ("namespace", {**publishing, "pending": {**publishing["pending"], "namespace": []}}),
            ("action", {**publishing, "pending": {**publishing["pending"], "action": {}}}),
        )
        with tempfile.TemporaryDirectory() as directory:
            runtime_root = Path(directory)
            authority_path = runtime_root / "lookup-authority.json"
            for label, malformed in cases:
                with self.subTest(field=label):
                    malformed["record_digest"] = continuation_transaction.lookup_authority_record_digest(
                        malformed
                    )
                    with self.assertRaises(
                        continuation_transaction.ContinuationCanonicalJsonError
                    ):
                        continuation_transaction.validate_lookup_authority(malformed)
                    authority_path.write_bytes(
                        continuation_transaction.canonical_json_bytes(malformed)
                    )
                    with self.assertRaises(
                        continuation_transaction.ContinuationLookupIncomplete
                    ):
                        continuation_transaction.direct_lookup_operation(
                            runtime_root, "operation-lookup-1"
                        )

    def test_protocol_v2_direct_lookup_maps_corrupt_cancellation_chain_to_incomplete(self) -> None:
        cancellation = self._protocol_v2_guard_cancellation(
            operation_id="operation-old",
            authority_epoch=2,
            source_authority_revision=5,
            source_record_revision=8,
        )
        locator = continuation_transaction.guard_proposal_cancellation_locator(cancellation)
        valid_pointer = {
            "record_locator": locator,
            "record_digest": cancellation["cancellation_digest"],
        }
        with tempfile.TemporaryDirectory() as directory:
            runtime_root = Path(directory)
            audit_path = runtime_root.joinpath(*locator.split("/"))
            audit_path.parent.mkdir(parents=True)
            valid_bytes = continuation_transaction.canonical_json_bytes(cancellation)
            audit_path.write_bytes(valid_bytes)
            authority_path = runtime_root / "lookup-authority.json"
            for label, pointer, audit_bytes in (
                ("valid", valid_pointer, valid_bytes),
                ("corrupt_audit", valid_pointer, b"{}"),
                ("wrong_pointer_digest", {**valid_pointer, "record_digest": "f" * 64}, valid_bytes),
            ):
                with self.subTest(case=label):
                    authority = self._protocol_v2_clean_lookup_authority(
                        cancellation=pointer,
                        authority_epoch=2,
                        authority_revision=5,
                        record_revision=9,
                    )
                    audit_path.write_bytes(audit_bytes)
                    authority_path.write_bytes(
                        continuation_transaction.canonical_json_bytes(authority)
                    )
                    if label == "valid":
                        self.assertEqual(
                            "absent",
                            continuation_transaction.direct_lookup_operation(
                                runtime_root, "operation-lookup-1"
                            )["status"],
                        )
                    else:
                        with self.assertRaises(
                            continuation_transaction.ContinuationCanonicalJsonError
                        ):
                            continuation_transaction.verify_lookup_guard_cancellation_chain(
                                runtime_root, authority
                            )
                        with self.assertRaises(
                            continuation_transaction.ContinuationLookupIncomplete
                        ) as captured:
                            continuation_transaction.direct_lookup_operation(
                                runtime_root, "operation-lookup-1"
                            )
                        self.assertIsInstance(
                            captured.exception.__cause__,
                            continuation_transaction.ContinuationCanonicalJsonError,
                        )
            with patch.object(
                continuation_transaction,
                "verify_lookup_guard_cancellation_chain",
                side_effect=continuation_transaction.ContinuationCasConflict("bad CAS"),
            ):
                with self.assertRaises(continuation_transaction.ContinuationLookupIncomplete):
                    continuation_transaction.direct_lookup_operation(
                        runtime_root, "operation-lookup-1"
                    )

    def test_protocol_v2_direct_request_converts_cross_bound_receipt_to_lookup_incomplete(
        self,
    ) -> None:
        components = self._clean_protocol_v2_workspace_components()
        fingerprint = continuation_transaction.build_workspace_fingerprint(components)
        payload = self._protocol_v2_request_payload(expected_head=str(components["head"]))
        package = self._bind_protocol_v2_package_to_request(
            self._protocol_v2_transaction_package(),
            payload,
            components,
            fingerprint,
        )
        with tempfile.TemporaryDirectory() as directory:
            runtime_root = Path(directory)
            continuation_transaction.bind_caller_request_envelope(
                runtime_root,
                payload,
                persisted_at="2026-10-08T12:56:00Z",
            )
            mismatched_package = {**package, "request_digest": "f" * 64}
            mismatched_package["package_digest"] = (
                continuation_transaction.transaction_package_digest(mismatched_package)
            )
            receipt = continuation_transaction.build_terminal_receipt(
                mismatched_package,
                terminal_outcome="committed",
                domain_outcome="released_to_running_handoff",
                published_at="2026-10-08T12:56:01Z",
            )
            continuation_transaction.publish_terminal_receipt(runtime_root, receipt)

            with self.assertRaises(continuation_transaction.ContinuationLookupIncomplete):
                continuation_transaction.direct_lookup_request(
                    runtime_root,
                    str(payload["client_request_id"]),
                )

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

    def test_protocol_v2_formal_prepare_guard_creates_and_replays_one_operation(self) -> None:
        components = self._clean_protocol_v2_workspace_components()
        fingerprint = continuation_transaction.build_workspace_fingerprint(components)
        payload = self._protocol_v2_request_payload(expected_head=str(components["head"]))
        package = self._bind_protocol_v2_package_to_request(
            self._protocol_v2_transaction_package(),
            payload,
            components,
            fingerprint,
        )
        runtime_root = Path(self._home.name) / "formal-prepare-replay"
        runtime_root.mkdir()
        lock_path = runtime_root / "state.lock"
        continuation_transaction.initialize_lookup_authority_record(
            runtime_root,
            continuation_transaction.build_initial_lookup_authority(
                task_instance_id=str(payload["task_instance_id"]),
                updated_at="2026-10-08T07:40:30Z",
            ),
        )
        evidence = continuation_recovery_commands.RuntimeWorkspaceContentEvidence(
            head=str(components["head"]),
            raw_index=b"",
            raw_status=b"",
            content_witnesses=(),
        )
        binding = continuation_transaction.validate_prepared_workspace_binding(
            package,
            components,
            fingerprint,
            content_witnesses={},
        )
        runtime_binding = {**binding, "content_witnesses": {}}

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
                continuation_recovery_commands,
                "sample_runtime_workspace_content_witnesses",
                return_value=evidence,
            ),
            patch.object(
                continuation_recovery_commands,
                "validate_runtime_prepared_workspace_binding",
                return_value=runtime_binding,
            ),
        ):
            prepared = continuation_recovery_commands.prepare_runtime_transaction_guard(
                self.root,
                "WS900",
                payload,
                package,
                components,
                fingerprint,
                prepared_at="2026-10-08T07:41:00Z",
            )
            later_package = json.loads(json.dumps(package))
            later_package["published_at"] = "2026-10-08T07:42:00Z"
            later_package["package_digest"] = (
                continuation_transaction.transaction_package_digest(later_package)
            )
            replayed = continuation_recovery_commands.prepare_runtime_transaction_guard(
                self.root,
                "WS900",
                payload,
                later_package,
                components,
                fingerprint,
                prepared_at="2026-10-08T07:42:00Z",
            )

        operation_id = str(package["operation_id"])
        operation_root = runtime_root / "transactions" / operation_id
        self.assertEqual("prepared", prepared["status"])
        self.assertEqual("replayed", replayed["status"])
        self.assertTrue(prepared["formal_operation_created"])
        self.assertFalse(replayed["formal_operation_created"])
        self.assertTrue(prepared["ordinary_write_authority_frozen"])
        self.assertFalse(prepared["write_authority_granted"])
        self.assertEqual("prepared", prepared["guard_state"])
        self.assertEqual("published", prepared["guard_publication_state"])
        self.assertEqual("clean", prepared["lookup_authority_state"])
        self.assertEqual("replayed", replayed["steps"]["request"])
        self.assertEqual("replayed", replayed["steps"]["package"])
        self.assertEqual(
            package["published_at"],
            replayed["package"]["published_at"],
        )
        self.assertTrue((operation_root / "package.json").is_file())
        self.assertTrue((operation_root / "prepared-workspace-components.json").is_file())
        self.assertTrue((operation_root / "guard-publication.json").is_file())
        self.assertTrue((runtime_root / "transaction-guard.json").is_file())
        self.assertTrue((runtime_root / "lookup-authority.json").is_file())
        self.assertEqual(
            [f"{operation_id}.json"],
            sorted(path.name for path in (runtime_root / "candidates").iterdir()),
        )

    def test_protocol_v2_formal_prepare_guard_recovers_pending_response_loss(self) -> None:
        components = self._clean_protocol_v2_workspace_components()
        fingerprint = continuation_transaction.build_workspace_fingerprint(components)
        payload = self._protocol_v2_request_payload(expected_head=str(components["head"]))
        package = self._bind_protocol_v2_package_to_request(
            self._protocol_v2_transaction_package(),
            payload,
            components,
            fingerprint,
        )
        runtime_root = Path(self._home.name) / "formal-prepare-response-loss"
        runtime_root.mkdir()
        lock_path = runtime_root / "state.lock"
        continuation_transaction.initialize_lookup_authority_record(
            runtime_root,
            continuation_transaction.build_initial_lookup_authority(
                task_instance_id=str(payload["task_instance_id"]),
                updated_at="2026-10-08T07:42:30Z",
            ),
        )
        evidence = continuation_recovery_commands.RuntimeWorkspaceContentEvidence(
            head=str(components["head"]),
            raw_index=b"",
            raw_status=b"",
            content_witnesses=(),
        )
        binding = continuation_transaction.validate_prepared_workspace_binding(
            package,
            components,
            fingerprint,
            content_witnesses={},
        )
        runtime_binding = {**binding, "content_witnesses": {}}

        @contextmanager
        def fake_state_lock(path: Path, *, timeout_seconds: float = 10.0):
            self.assertEqual(lock_path, path)
            self.assertEqual(5.0, timeout_seconds)
            yield

        common_patches = (
            patch.object(
                continuation,
                "_paths",
                return_value={"directory": runtime_root, "lock": lock_path},
            ),
            patch.object(continuation, "_state_lock", side_effect=fake_state_lock),
            patch.object(
                continuation_recovery_commands,
                "sample_runtime_workspace_content_witnesses",
                return_value=evidence,
            ),
            patch.object(
                continuation_recovery_commands,
                "validate_runtime_prepared_workspace_binding",
                return_value=runtime_binding,
            ),
        )
        with common_patches[0], common_patches[1], common_patches[2], common_patches[3]:
            with patch.object(
                continuation_transaction,
                "resume_initial_guard_lookup_publication",
                side_effect=RuntimeError("simulated response loss before live guard create"),
            ):
                with self.assertRaisesRegex(RuntimeError, "simulated response loss"):
                    continuation_recovery_commands.prepare_runtime_transaction_guard(
                        self.root,
                        "WS900",
                        payload,
                        package,
                        components,
                        fingerprint,
                        prepared_at="2026-10-08T07:43:00Z",
                    )

        lookup_after_loss = json.loads((runtime_root / "lookup-authority.json").read_text("utf-8"))
        publication_after_loss = json.loads(
            (
                runtime_root
                / "transactions"
                / str(package["operation_id"])
                / "guard-publication.json"
            ).read_text("utf-8")
        )
        self.assertEqual("publishing", lookup_after_loss["state"])
        self.assertEqual("publish_intent", publication_after_loss["state"])
        self.assertFalse((runtime_root / "transaction-guard.json").exists())

        with (
            patch.object(
                continuation,
                "_paths",
                return_value={"directory": runtime_root, "lock": lock_path},
            ),
            patch.object(continuation, "_state_lock", side_effect=fake_state_lock),
            patch.object(
                continuation_recovery_commands,
                "sample_runtime_workspace_content_witnesses",
                return_value=evidence,
            ),
            patch.object(
                continuation_recovery_commands,
                "validate_runtime_prepared_workspace_binding",
                return_value=runtime_binding,
            ),
        ):
            recovered = continuation_recovery_commands.prepare_runtime_transaction_guard(
                self.root,
                "WS900",
                payload,
                package,
                components,
                fingerprint,
                prepared_at="2026-10-08T07:44:00Z",
            )

        self.assertEqual("recovered", recovered["status"])
        self.assertFalse(recovered["formal_operation_created"])
        self.assertEqual("created", recovered["steps"]["live_guard"])
        self.assertEqual("updated", recovered["steps"]["lookup_completion"])
        self.assertEqual("updated", recovered["steps"]["guard_publication_completion"])
        self.assertEqual("prepared", recovered["guard_state"])
        self.assertEqual("published", recovered["guard_publication_state"])
        self.assertEqual("clean", recovered["lookup_authority_state"])

    def test_protocol_v2_formal_prepare_requires_migration_lookup_authority(self) -> None:
        components = self._clean_protocol_v2_workspace_components()
        fingerprint = continuation_transaction.build_workspace_fingerprint(components)
        payload = self._protocol_v2_request_payload(expected_head=str(components["head"]))
        package = self._bind_protocol_v2_package_to_request(
            self._protocol_v2_transaction_package(),
            payload,
            components,
            fingerprint,
        )
        runtime_root = Path(self._home.name) / "formal-prepare-missing-lookup"
        runtime_root.mkdir()
        lock_path = runtime_root / "state.lock"
        evidence = continuation_recovery_commands.RuntimeWorkspaceContentEvidence(
            head=str(components["head"]),
            raw_index=b"",
            raw_status=b"",
            content_witnesses=(),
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
                continuation_recovery_commands,
                "sample_runtime_workspace_content_witnesses",
                return_value=evidence,
            ),
        ):
            with self.assertRaisesRegex(
                continuation_transaction.ContinuationLookupIncomplete,
                "Protocol v2 migration completeness",
            ):
                continuation_recovery_commands.prepare_runtime_transaction_guard(
                    self.root,
                    "WS900",
                    payload,
                    package,
                    components,
                    fingerprint,
                    prepared_at="2026-10-08T07:45:00Z",
                )

        self.assertTrue(
            (runtime_root / "continuation" / "requests" / "request-1.json").is_file()
        )
        self.assertFalse((runtime_root / "transactions").exists())
        self.assertFalse((runtime_root / "candidates").exists())

    def test_protocol_v2_formal_prepare_rejects_target_drift_before_candidate_marker(self) -> None:
        components = self._clean_protocol_v2_workspace_components()
        fingerprint = continuation_transaction.build_workspace_fingerprint(components)
        payload = self._protocol_v2_request_payload(expected_head=str(components["head"]))
        package = self._bind_protocol_v2_package_to_request(
            self._protocol_v2_transaction_package(),
            payload,
            components,
            fingerprint,
        )
        runtime_root = Path(self._home.name) / "formal-prepare-target-drift"
        runtime_root.mkdir()
        lock_path = runtime_root / "state.lock"
        continuation_transaction.initialize_lookup_authority_record(
            runtime_root,
            continuation_transaction.build_initial_lookup_authority(
                task_instance_id=str(payload["task_instance_id"]),
                updated_at="2026-10-08T07:45:30Z",
            ),
        )
        # The package freezes every canonical target as absent.  A business
        # target appearing before the marker must prevent the formal operation
        # from being created, even though request/package staging may persist.
        (runtime_root / "state.json").write_text("drift\n", encoding="utf-8")
        evidence = continuation_recovery_commands.RuntimeWorkspaceContentEvidence(
            head=str(components["head"]),
            raw_index=b"",
            raw_status=b"",
            content_witnesses=(),
        )
        binding = continuation_transaction.validate_prepared_workspace_binding(
            package,
            components,
            fingerprint,
            content_witnesses={},
        )
        runtime_binding = {**binding, "content_witnesses": {}}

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
                continuation_recovery_commands,
                "sample_runtime_workspace_content_witnesses",
                return_value=evidence,
            ),
            patch.object(
                continuation_recovery_commands,
                "validate_runtime_prepared_workspace_binding",
                return_value=runtime_binding,
            ),
        ):
            with self.assertRaises(
                continuation_transaction.ContinuationTargetBeforeImageDrift
            ):
                continuation_recovery_commands.prepare_runtime_transaction_guard(
                    self.root,
                    "WS900",
                    payload,
                    package,
                    components,
                    fingerprint,
                    prepared_at="2026-10-08T07:46:00Z",
                )

        operation_root = runtime_root / "transactions" / str(package["operation_id"])
        self.assertTrue((operation_root / "package.json").is_file())
        self.assertTrue((operation_root / "guard-publication.json").is_file())
        self.assertFalse((runtime_root / "candidates").exists())
        self.assertFalse((runtime_root / "transaction-guard.json").exists())

    def test_protocol_v2_formal_prepare_persists_request_before_workspace_preflight(self) -> None:
        components = self._clean_protocol_v2_workspace_components()
        fingerprint = continuation_transaction.build_workspace_fingerprint(components)
        payload = self._protocol_v2_request_payload(expected_head=str(components["head"]))
        package = self._bind_protocol_v2_package_to_request(
            self._protocol_v2_transaction_package(),
            payload,
            components,
            fingerprint,
        )
        runtime_root = Path(self._home.name) / "formal-prepare-request-first"
        runtime_root.mkdir()
        lock_path = runtime_root / "state.lock"
        continuation_transaction.initialize_lookup_authority_record(
            runtime_root,
            continuation_transaction.build_initial_lookup_authority(
                task_instance_id=str(payload["task_instance_id"]),
                updated_at="2026-10-08T08:00:00Z",
            ),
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
                continuation_recovery_commands,
                "validate_runtime_prepared_workspace_binding",
                side_effect=continuation_recovery_commands.RuntimeWorkspaceObservationError(
                    "workspace_unstable",
                    "simulated blocking workspace preflight failure",
                ),
            ),
        ):
            with self.assertRaisesRegex(
                continuation_recovery_commands.RuntimeWorkspaceObservationError,
                "simulated blocking workspace preflight failure",
            ):
                continuation_recovery_commands.prepare_runtime_transaction_guard(
                    self.root,
                    "WS900",
                    payload,
                    package,
                    components,
                    fingerprint,
                    prepared_at="2026-10-08T08:01:00Z",
                )

        request_path = runtime_root / "continuation" / "requests" / "request-1.json"
        request_bytes = request_path.read_bytes()
        changed_payload = json.loads(json.dumps(payload))
        changed_payload["checkpoint"]["next_action"] = "different durable finalize request"
        changed_package = self._bind_protocol_v2_package_to_request(
            self._protocol_v2_transaction_package(),
            changed_payload,
            components,
            fingerprint,
        )
        with (
            patch.object(
                continuation,
                "_paths",
                return_value={"directory": runtime_root, "lock": lock_path},
            ),
            patch.object(continuation, "_state_lock", side_effect=fake_state_lock),
            patch.object(
                continuation_recovery_commands,
                "validate_runtime_prepared_workspace_binding",
                side_effect=AssertionError("conflicting request must fail before preflight"),
            ),
        ):
            with self.assertRaises(continuation_transaction.ContinuationIdempotencyConflict):
                continuation_recovery_commands.prepare_runtime_transaction_guard(
                    self.root,
                    "WS900",
                    changed_payload,
                    changed_package,
                    components,
                    fingerprint,
                    prepared_at="2026-10-08T08:02:00Z",
                )

        self.assertEqual(request_bytes, request_path.read_bytes())
        self.assertFalse((runtime_root / "transactions").exists())
        self.assertFalse((runtime_root / "candidates").exists())
        self.assertFalse((runtime_root / "state.json").exists())

    def test_protocol_v2_formal_prepare_recovers_candidate_publication_prefixes(self) -> None:
        components = self._clean_protocol_v2_workspace_components()
        fingerprint = continuation_transaction.build_workspace_fingerprint(components)
        payload = self._protocol_v2_request_payload(expected_head=str(components["head"]))
        package = self._bind_protocol_v2_package_to_request(
            self._protocol_v2_transaction_package(),
            payload,
            components,
            fingerprint,
        )
        binding = continuation_transaction.validate_prepared_workspace_binding(
            package,
            components,
            fingerprint,
            content_witnesses={},
        )
        runtime_binding = {**binding, "content_witnesses": {}}
        original_lookup_cas = continuation_transaction.persist_lookup_authority_cas

        for failure_point in ("after_pending", "after_marker"):
            with self.subTest(failure_point=failure_point):
                runtime_root = Path(self._home.name) / f"candidate-prefix-{failure_point}"
                runtime_root.mkdir()
                lock_path = runtime_root / "state.lock"
                continuation_transaction.initialize_lookup_authority_record(
                    runtime_root,
                    continuation_transaction.build_initial_lookup_authority(
                        task_instance_id=str(payload["task_instance_id"]),
                        updated_at="2026-10-08T08:10:00Z",
                    ),
                )

                @contextmanager
                def fake_state_lock(path: Path, *, timeout_seconds: float = 10.0):
                    self.assertEqual(lock_path, path)
                    self.assertEqual(5.0, timeout_seconds)
                    yield

                def interrupt_candidate_completion(
                    root: Path,
                    expected: Mapping[str, object],
                    replacement: Mapping[str, object],
                    **kwargs: object,
                ) -> str:
                    before = continuation_transaction.validate_lookup_authority(expected)
                    after = continuation_transaction.validate_lookup_authority(replacement)
                    pending = before.get("pending")
                    if (
                        before["state"] == "publishing"
                        and after["state"] == "clean"
                        and isinstance(pending, Mapping)
                        and pending.get("namespace") == "candidate"
                    ):
                        raise RuntimeError("simulated response loss after candidate marker")
                    return original_lookup_cas(root, expected, replacement, **kwargs)

                failure_patch = (
                    patch.object(
                        continuation_transaction,
                        "publish_candidate_marker_from_lookup_pending",
                        side_effect=RuntimeError(
                            "simulated interruption after candidate lookup pending"
                        ),
                    )
                    if failure_point == "after_pending"
                    else patch.object(
                        continuation_transaction,
                        "persist_lookup_authority_cas",
                        side_effect=interrupt_candidate_completion,
                    )
                )
                with (
                    patch.object(
                        continuation,
                        "_paths",
                        return_value={"directory": runtime_root, "lock": lock_path},
                    ),
                    patch.object(continuation, "_state_lock", side_effect=fake_state_lock),
                    patch.object(
                        continuation_recovery_commands,
                        "validate_runtime_prepared_workspace_binding",
                        return_value=runtime_binding,
                    ),
                    failure_patch,
                ):
                    with self.assertRaisesRegex(RuntimeError, "simulated"):
                        continuation_recovery_commands.prepare_runtime_transaction_guard(
                            self.root,
                            "WS900",
                            payload,
                            package,
                            components,
                            fingerprint,
                            prepared_at="2026-10-08T08:11:00Z",
                        )

                operation_id = str(package["operation_id"])
                operation_root = runtime_root / "transactions" / operation_id
                marker_path = runtime_root / "candidates" / f"{operation_id}.json"
                authority = json.loads(
                    (runtime_root / "lookup-authority.json").read_text("utf-8")
                )
                self.assertEqual("publishing", authority["state"])
                self.assertEqual("candidate", authority["pending"]["namespace"])
                self.assertEqual(1, authority["authority_revision"])
                self.assertTrue((operation_root / "candidate-marker.json").is_file())
                self.assertEqual(failure_point == "after_marker", marker_path.is_file())
                marker_bytes = marker_path.read_bytes() if marker_path.is_file() else None

                if failure_point == "after_pending":
                    authority_path = runtime_root / "lookup-authority.json"
                    original_authority_bytes = authority_path.read_bytes()
                    cancellation_locator = (
                        "transactions/historical-operation/guard-cancellations/"
                        f"{'a' * 64}.json"
                    )
                    cancellation_path = runtime_root.joinpath(
                        *cancellation_locator.split("/")
                    )
                    for cancellation_case in ("missing", "corrupt"):
                        with self.subTest(cancellation_case=cancellation_case):
                            bad_authority = json.loads(original_authority_bytes)
                            bad_authority["last_guard_cancellation"] = {
                                "record_locator": cancellation_locator,
                                "record_digest": "b" * 64,
                            }
                            bad_authority["record_digest"] = (
                                continuation_transaction.lookup_authority_record_digest(
                                    bad_authority
                                )
                            )
                            authority_path.write_bytes(
                                continuation_transaction.canonical_json_bytes(
                                    continuation_transaction.validate_lookup_authority(
                                        bad_authority
                                    )
                                )
                            )
                            if cancellation_case == "corrupt":
                                cancellation_path.parent.mkdir(parents=True, exist_ok=True)
                                cancellation_path.write_bytes(b"{}")
                            before_rejected_recovery = {
                                path.relative_to(runtime_root).as_posix(): path.read_bytes()
                                for path in runtime_root.rglob("*")
                                if path.is_file()
                            }
                            expected_error = (
                                continuation_transaction.ContinuationLookupIncomplete
                                if cancellation_case == "missing"
                                else continuation_transaction.ContinuationCanonicalJsonError
                            )
                            with (
                                patch.object(
                                    continuation,
                                    "_paths",
                                    return_value={
                                        "directory": runtime_root,
                                        "lock": lock_path,
                                    },
                                ),
                                patch.object(
                                    continuation,
                                    "_state_lock",
                                    side_effect=fake_state_lock,
                                ),
                                patch.object(
                                    continuation_recovery_commands,
                                    "validate_runtime_prepared_workspace_binding",
                                    return_value=runtime_binding,
                                ),
                            ):
                                with self.assertRaises(expected_error):
                                    continuation_recovery_commands.prepare_runtime_transaction_guard(
                                        self.root,
                                        "WS900",
                                        payload,
                                        package,
                                        components,
                                        fingerprint,
                                        prepared_at="2026-10-08T08:11:30Z",
                                    )
                            after_rejected_recovery = {
                                path.relative_to(runtime_root).as_posix(): path.read_bytes()
                                for path in runtime_root.rglob("*")
                                if path.is_file()
                            }
                            self.assertEqual(
                                before_rejected_recovery,
                                after_rejected_recovery,
                            )
                            self.assertFalse(marker_path.exists())
                            self.assertFalse(
                                (runtime_root / "transaction-guard.json").exists()
                            )
                            authority_path.write_bytes(original_authority_bytes)
                            cancellation_path.unlink(missing_ok=True)

                with (
                    patch.object(
                        continuation,
                        "_paths",
                        return_value={"directory": runtime_root, "lock": lock_path},
                    ),
                    patch.object(continuation, "_state_lock", side_effect=fake_state_lock),
                    patch.object(
                        continuation_recovery_commands,
                        "validate_runtime_prepared_workspace_binding",
                        return_value=runtime_binding,
                    ),
                ):
                    recovered = continuation_recovery_commands.prepare_runtime_transaction_guard(
                        self.root,
                        "WS900",
                        payload,
                        package,
                        components,
                        fingerprint,
                        prepared_at="2026-10-08T08:12:00Z",
                    )

                self.assertEqual(failure_point == "after_pending", recovered["formal_operation_created"])
                if failure_point == "after_marker":
                    self.assertEqual("replayed", recovered["steps"]["candidate_marker"])
                    self.assertEqual(marker_bytes, marker_path.read_bytes())
                self.assertEqual(
                    [f"{operation_id}.json"],
                    sorted(path.name for path in (runtime_root / "candidates").iterdir()),
                )
                final_authority = json.loads(
                    (runtime_root / "lookup-authority.json").read_text("utf-8")
                )
                self.assertEqual("clean", final_authority["state"])
                self.assertIsNone(final_authority["pending"])
                self.assertEqual(2, final_authority["authority_revision"])

    def test_protocol_v2_formal_prepare_completes_consumed_guard_after_workspace_drift(self) -> None:
        components = self._clean_protocol_v2_workspace_components()
        fingerprint = continuation_transaction.build_workspace_fingerprint(components)
        payload = self._protocol_v2_request_payload(expected_head=str(components["head"]))
        package = self._bind_protocol_v2_package_to_request(
            self._protocol_v2_transaction_package(),
            payload,
            components,
            fingerprint,
        )
        runtime_root = Path(self._home.name) / "formal-prepare-consumed-guard-drift"
        runtime_root.mkdir()
        lock_path = runtime_root / "state.lock"
        continuation_transaction.initialize_lookup_authority_record(
            runtime_root,
            continuation_transaction.build_initial_lookup_authority(
                task_instance_id=str(payload["task_instance_id"]),
                updated_at="2026-10-08T08:20:00Z",
            ),
        )
        binding = continuation_transaction.validate_prepared_workspace_binding(
            package,
            components,
            fingerprint,
            content_witnesses={},
        )
        runtime_binding = {**binding, "content_witnesses": {}}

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
                continuation_recovery_commands,
                "validate_runtime_prepared_workspace_binding",
                return_value=runtime_binding,
            ),
            patch.object(
                continuation_transaction,
                "complete_initial_guard_publication_after_fresh_proof",
                side_effect=RuntimeError(
                    "simulated response loss after live guard and lookup completion"
                ),
            ),
        ):
            with self.assertRaisesRegex(RuntimeError, "simulated response loss"):
                continuation_recovery_commands.prepare_runtime_transaction_guard(
                    self.root,
                    "WS900",
                    payload,
                    package,
                    components,
                    fingerprint,
                    prepared_at="2026-10-08T08:21:00Z",
                )

        operation_id = str(package["operation_id"])
        operation_root = runtime_root / "transactions" / operation_id
        candidate_path = runtime_root / "candidates" / f"{operation_id}.json"
        live_guard_path = runtime_root / "transaction-guard.json"
        publication_path = operation_root / "guard-publication.json"
        self.assertTrue(candidate_path.is_file())
        self.assertTrue(live_guard_path.is_file())
        self.assertEqual(
            "publish_intent",
            json.loads(publication_path.read_text("utf-8"))["state"],
        )
        self.assertEqual(
            "clean",
            json.loads((runtime_root / "lookup-authority.json").read_text("utf-8"))["state"],
        )
        candidate_bytes = candidate_path.read_bytes()
        live_guard_bytes = live_guard_path.read_bytes()
        publication_bytes = publication_path.read_bytes()
        authority_path = runtime_root / "lookup-authority.json"
        authority_bytes = authority_path.read_bytes()
        user_wip = self.root / "user-note-after-guard.txt"
        user_wip.write_text("preserve me\n", encoding="utf-8")
        real_lstat = continuation_recovery_commands.os.lstat

        def deny_user_wip_lstat(path: Path) -> os.stat_result:
            if Path(path) == user_wip:
                raise PermissionError("simulated current-workspace access denial")
            return real_lstat(path)

        for reason in (
            "workspace_content_over_budget",
            "workspace_path_unreadable",
            "changed_during_sample",
        ):
            with self.subTest(current_workspace_failure=reason):
                with (
                    patch.object(
                        continuation,
                        "_paths",
                        return_value={"directory": runtime_root, "lock": lock_path},
                    ),
                    patch.object(
                        continuation,
                        "_state_lock",
                        side_effect=fake_state_lock,
                    ),
                    patch.object(
                        continuation_recovery_commands,
                        "validate_runtime_prepared_workspace_binding",
                        side_effect=AssertionError(
                            "consumed guard completion must not require prepared equality"
                        ),
                    ),
                    patch.object(
                        continuation_recovery_commands,
                        "sample_current_runtime_workspace_evidence",
                        side_effect=(
                            continuation_recovery_commands.RuntimeWorkspaceObservationError(
                                reason,
                                "current workspace evidence is unavailable",
                            )
                        ),
                    ),
                ):
                    with self.assertRaises(
                        continuation_transaction.ContinuationLookupIncomplete
                    ):
                        continuation_recovery_commands.prepare_runtime_transaction_guard(
                            self.root,
                            "WS900",
                            payload,
                            package,
                            components,
                            fingerprint,
                            prepared_at="2026-10-08T08:21:30Z",
                        )
                self.assertEqual(publication_bytes, publication_path.read_bytes())
                self.assertEqual(authority_bytes, authority_path.read_bytes())
                self.assertEqual(candidate_bytes, candidate_path.read_bytes())
                self.assertEqual(live_guard_bytes, live_guard_path.read_bytes())

        before_permission_denial = {
            path.relative_to(runtime_root).as_posix(): path.read_bytes()
            for path in runtime_root.rglob("*")
            if path.is_file()
        }
        with (
            patch.object(
                continuation,
                "_paths",
                return_value={"directory": runtime_root, "lock": lock_path},
            ),
            patch.object(continuation, "_state_lock", side_effect=fake_state_lock),
            patch.object(
                continuation_recovery_commands,
                "validate_runtime_prepared_workspace_binding",
                side_effect=AssertionError(
                    "consumed guard completion must not require prepared equality"
                ),
            ),
            patch.object(
                continuation_recovery_commands.os,
                "lstat",
                side_effect=deny_user_wip_lstat,
            ),
        ):
            with self.assertRaises(continuation_transaction.ContinuationLookupIncomplete):
                continuation_recovery_commands.prepare_runtime_transaction_guard(
                    self.root,
                    "WS900",
                    payload,
                    package,
                    components,
                    fingerprint,
                    prepared_at="2026-10-08T08:21:45Z",
                )
        after_permission_denial = {
            path.relative_to(runtime_root).as_posix(): path.read_bytes()
            for path in runtime_root.rglob("*")
            if path.is_file()
        }
        self.assertEqual(before_permission_denial, after_permission_denial)
        self.assertEqual("preserve me\n", user_wip.read_text("utf-8"))

        strict_preflight = patch.object(
            continuation_recovery_commands,
            "validate_runtime_prepared_workspace_binding",
            side_effect=AssertionError(
                "consumed guard completion must not require prepared workspace equality"
            ),
        )
        with (
            patch.object(
                continuation,
                "_paths",
                return_value={"directory": runtime_root, "lock": lock_path},
            ),
            patch.object(continuation, "_state_lock", side_effect=fake_state_lock),
            strict_preflight,
        ):
            recovered = continuation_recovery_commands.prepare_runtime_transaction_guard(
                self.root,
                "WS900",
                payload,
                package,
                components,
                fingerprint,
                prepared_at="2026-10-08T08:22:00Z",
            )

        self.assertEqual("recovered", recovered["status"])
        self.assertFalse(recovered["formal_operation_created"])
        self.assertEqual("published", recovered["guard_publication_state"])
        self.assertEqual("consumed_guard_observation_only", recovered["prepared_workspace_revalidation"])
        self.assertTrue(recovered["current_workspace_observation"]["review_required"])
        self.assertGreaterEqual(
            recovered["current_workspace_observation"]["status_candidate_count"],
            1,
        )
        self.assertRegex(
            recovered["current_workspace_observation"]["current_workspace_fingerprint"],
            r"^[0-9a-f]{64}$",
        )
        self.assertRegex(
            recovered["current_workspace_observation"]["current_workspace_snapshot_digest"],
            r"^[0-9a-f]{64}$",
        )
        self.assertGreaterEqual(
            recovered["current_workspace_observation"]["content_witness_count"],
            1,
        )
        self.assertFalse(recovered["write_authority_granted"])
        self.assertEqual(candidate_bytes, candidate_path.read_bytes())
        self.assertEqual(live_guard_bytes, live_guard_path.read_bytes())
        self.assertEqual("preserve me\n", user_wip.read_text("utf-8"))

        before_replay = {
            path.relative_to(runtime_root).as_posix(): path.read_bytes()
            for path in runtime_root.rglob("*")
            if path.is_file()
        }
        with (
            patch.object(
                continuation,
                "_paths",
                return_value={"directory": runtime_root, "lock": lock_path},
            ),
            patch.object(continuation, "_state_lock", side_effect=fake_state_lock),
            patch.object(
                continuation_recovery_commands,
                "validate_runtime_prepared_workspace_binding",
                side_effect=AssertionError(
                    "published replay must not require prepared workspace equality"
                ),
            ),
            patch.object(
                continuation_recovery_commands.os,
                "lstat",
                side_effect=deny_user_wip_lstat,
            ),
        ):
            replayed = continuation_recovery_commands.prepare_runtime_transaction_guard(
                self.root,
                "WS900",
                payload,
                package,
                components,
                fingerprint,
                prepared_at="2026-10-08T08:23:00Z",
            )
        after_replay = {
            path.relative_to(runtime_root).as_posix(): path.read_bytes()
            for path in runtime_root.rglob("*")
            if path.is_file()
        }
        self.assertEqual("replayed", replayed["status"])
        self.assertFalse(replayed["formal_operation_created"])
        self.assertEqual(
            "consumed_guard_observation_unknown",
            replayed["prepared_workspace_revalidation"],
        )
        self.assertEqual("unknown", replayed["current_workspace_observation"]["status"])
        self.assertTrue(replayed["current_workspace_observation"]["review_required"])
        self.assertEqual(before_replay, after_replay)
        self.assertEqual("preserve me\n", user_wip.read_text("utf-8"))

    def test_protocol_v2_workspace_evidence_primitives_bind_exact_content(self) -> None:
        content = b"workspace evidence\n"
        content_digest = continuation_transaction.workspace_content_digest(content)
        components = {
            "schema_version": "acf.continuation.workspace-components.v1",
            "snapshot_version": 1,
            "head": "a" * 40,
            "index_stage": [
                {"path": "README.md", "mode": "100644", "oid": "b" * 40, "stage": 0}
            ],
            "tracked_dirty": [
                {
                    "path": "README.md",
                    "staged_state": "present",
                    "staged_digest": content_digest,
                    "unstaged_state": "absent",
                    "unstaged_digest": None,
                }
            ],
            "untracked": [],
            "rename_copy": [],
            "symlink": [],
            "stat_only": [],
            "submodule": [],
            "sampled_at": "2026-10-06T03:00:00Z",
        }
        witnesses = {("tracked_dirty", 0, "staged_digest"): content}
        before = json.loads(json.dumps(components))

        continuation_transaction.validate_workspace_components(
            components, content_witnesses=witnesses
        )
        digests = continuation_transaction.workspace_component_digests(components)
        fingerprint = continuation_transaction.build_workspace_fingerprint(components)
        snapshot_digest = continuation_transaction.prepared_workspace_snapshot_digest(components)

        self.assertEqual(before, components)
        self.assertEqual(
            {
                "index_stage_digest",
                "tracked_dirty_digest",
                "untracked_digest",
                "rename_copy_digest",
                "symlink_digest",
                "stat_only_digest",
                "submodule_digest",
            },
            set(digests),
        )
        self.assertEqual(
            fingerprint["fingerprint_digest"],
            continuation_transaction.workspace_fingerprint_digest(fingerprint),
        )
        self.assertRegex(snapshot_digest, r"^[0-9a-f]{64}$")

        package = self._protocol_v2_transaction_package()
        package["expected_head"] = components["head"]
        package["prepared_workspace_fingerprint"] = fingerprint["fingerprint_digest"]
        package["prepared_workspace_snapshot_digest"] = snapshot_digest
        package["package_digest"] = continuation_transaction.transaction_package_digest(package)
        binding = continuation_transaction.validate_prepared_workspace_binding(
            package,
            components,
            fingerprint,
            content_witnesses=witnesses,
        )
        self.assertEqual(snapshot_digest, binding["snapshot_digest"])
        self.assertEqual(fingerprint, binding["fingerprint"])

        mismatch_cases = (
            (
                "expected_head",
                "c" * 40,
                "prepared workspace head does not match package",
            ),
            (
                "prepared_workspace_fingerprint",
                "c" * 64,
                "prepared workspace fingerprint digest does not match package",
            ),
            (
                "prepared_workspace_snapshot_digest",
                "d" * 64,
                "prepared workspace snapshot digest does not match package",
            ),
        )
        for field, value, message in mismatch_cases:
            with self.subTest(field=field):
                mismatched_package = json.loads(json.dumps(package))
                mismatched_package[field] = value
                mismatched_package["package_digest"] = (
                    continuation_transaction.transaction_package_digest(mismatched_package)
                )
                with self.assertRaisesRegex(
                    continuation_transaction.ContinuationCanonicalJsonError,
                    message,
                ):
                    continuation_transaction.validate_prepared_workspace_binding(
                        mismatched_package,
                        components,
                        fingerprint,
                        content_witnesses=witnesses,
                    )

        corrupted_witnesses = dict(witnesses)
        corrupted_witnesses[("tracked_dirty", 0, "staged_digest")] = b"different\n"
        with self.assertRaises(continuation_transaction.ContinuationCanonicalJsonError):
            continuation_transaction.validate_prepared_workspace_binding(
                package,
                components,
                fingerprint,
                content_witnesses=corrupted_witnesses,
            )

        later = json.loads(json.dumps(components))
        later["sampled_at"] = "2026-10-06T03:00:01Z"
        later_fingerprint = continuation_transaction.build_workspace_fingerprint(later)
        self.assertEqual(fingerprint["fingerprint_digest"], later_fingerprint["fingerprint_digest"])
        self.assertEqual(
            snapshot_digest,
            continuation_transaction.prepared_workspace_snapshot_digest(later),
        )

        raw_sha = hashlib.sha256(content).hexdigest()
        corrupted = json.loads(json.dumps(components))
        corrupted["tracked_dirty"][0]["staged_digest"] = raw_sha
        with self.assertRaises(continuation_transaction.ContinuationCanonicalJsonError):
            continuation_transaction.validate_workspace_components(
                corrupted, content_witnesses=witnesses
            )

    def test_runtime_workspace_content_witnesses_bind_staged_unstaged_and_untracked_bytes(self) -> None:
        staged = b"staged workspace bytes\n"
        unstaged = b"unstaged workspace bytes\n"
        untracked = b"\x00new workspace bytes\r\n"
        (self.root / "README.md").write_bytes(staged)
        self._git("add", "README.md")
        (self.root / "README.md").write_bytes(unstaged)
        (self.root / "new.bin").write_bytes(untracked)

        observation = continuation_recovery_commands.sample_stable_git_head_index(self.root)
        components = {
            "schema_version": "acf.continuation.workspace-components.v1",
            "snapshot_version": 1,
            "head": observation.head,
            "index_stage": [
                {"path": entry.path, "mode": entry.mode, "oid": entry.oid, "stage": entry.stage}
                for entry in observation.index_stage
            ],
            "tracked_dirty": [
                {
                    "path": "README.md",
                    "staged_state": "present",
                    "staged_digest": continuation_transaction.workspace_content_digest(staged),
                    "unstaged_state": "present",
                    "unstaged_digest": continuation_transaction.workspace_content_digest(unstaged),
                }
            ],
            "untracked": [
                {
                    "path": "new.bin",
                    "kind": "file",
                    "content_digest": continuation_transaction.workspace_content_digest(untracked),
                    "symlink_target": None,
                }
            ],
            "rename_copy": [],
            "symlink": [],
            "stat_only": [],
            "submodule": [],
            "sampled_at": "2026-10-07T07:00:00Z",
        }
        fingerprint = continuation_transaction.build_workspace_fingerprint(components)
        package = self._protocol_v2_transaction_package()
        package["expected_head"] = components["head"]
        package["prepared_workspace_fingerprint"] = fingerprint["fingerprint_digest"]
        package["prepared_workspace_snapshot_digest"] = (
            continuation_transaction.prepared_workspace_snapshot_digest(components)
        )
        package["package_digest"] = continuation_transaction.transaction_package_digest(package)

        evidence = continuation_recovery_commands.sample_runtime_workspace_content_witnesses(
            self.root, components
        )
        self.assertEqual(
            {
                ("tracked_dirty", 0, "staged_digest"): staged,
                ("tracked_dirty", 0, "unstaged_digest"): unstaged,
                ("untracked", 0, "content_digest"): untracked,
            },
            evidence.witness_mapping(),
        )
        binding = continuation_recovery_commands.validate_runtime_prepared_workspace_binding(
            self.root, package, components, fingerprint
        )
        self.assertEqual(fingerprint, binding["fingerprint"])

        operation_root = Path(self._home.name) / "operation"
        operation_root.mkdir()
        published = continuation_recovery_commands.publish_runtime_prepared_workspace_binding(
            self.root, operation_root, package, components, fingerprint
        )
        self.assertEqual("created", published["publication"])
        prepared_path = operation_root / "prepared-workspace-components.json"
        self.assertEqual(
            continuation_transaction.canonical_json_bytes(components),
            prepared_path.read_bytes(),
        )
        replayed = continuation_recovery_commands.publish_runtime_prepared_workspace_binding(
            self.root, operation_root, package, components, fingerprint
        )
        self.assertEqual("replayed", replayed["publication"])
        prepared_path.write_bytes(b"{}")
        with self.assertRaises(continuation_transaction.ContinuationImmutableConflict):
            continuation_recovery_commands.publish_runtime_prepared_workspace_binding(
                self.root, operation_root, package, components, fingerprint
            )

        # Porcelain status remains the same for ordinary same-status content
        # drift, so the exact-byte witness must independently reject it.
        (self.root / "new.bin").write_bytes(b"different untracked bytes\n")
        with self.assertRaises(continuation_recovery_commands.RuntimeWorkspaceObservationError) as captured:
            continuation_recovery_commands.validate_runtime_prepared_workspace_binding(
                self.root, package, components, fingerprint
            )
        self.assertEqual("workspace_binding_mismatch", captured.exception.reason)

        (self.root / "new.bin").write_bytes(untracked)
        (self.root / "README.md").write_bytes(b"different unstaged bytes\n")
        with self.assertRaises(continuation_recovery_commands.RuntimeWorkspaceObservationError) as captured:
            continuation_recovery_commands.validate_runtime_prepared_workspace_binding(
                self.root, package, components, fingerprint
            )
        self.assertEqual("workspace_binding_mismatch", captured.exception.reason)

    def test_runtime_workspace_content_witnesses_fail_closed_on_untracked_budget(self) -> None:
        content = b"12345"
        (self.root / "new.bin").write_bytes(content)
        observation = continuation_recovery_commands.sample_stable_git_head_index(self.root)
        components = {
            "schema_version": "acf.continuation.workspace-components.v1",
            "snapshot_version": 1,
            "head": observation.head,
            "index_stage": [
                {"path": entry.path, "mode": entry.mode, "oid": entry.oid, "stage": entry.stage}
                for entry in observation.index_stage
            ],
            "tracked_dirty": [],
            "untracked": [
                {
                    "path": "new.bin",
                    "kind": "file",
                    "content_digest": continuation_transaction.workspace_content_digest(content),
                    "symlink_target": None,
                }
            ],
            "rename_copy": [],
            "symlink": [],
            "stat_only": [],
            "submodule": [],
            "sampled_at": "2026-10-07T07:00:00Z",
        }
        with patch.object(continuation_recovery_commands, "RUNTIME_WORKSPACE_CONTENT_MAX_BYTES", 4):
            with self.assertRaises(continuation_recovery_commands.RuntimeWorkspaceObservationError) as captured:
                continuation_recovery_commands.sample_runtime_workspace_content_witnesses(
                    self.root, components
                )
        self.assertEqual("workspace_content_over_budget", captured.exception.reason)

    def test_runtime_current_workspace_evidence_builds_independent_exact_snapshot(self) -> None:
        content = b"current untracked bytes\n"
        (self.root / "new.bin").write_bytes(content)

        evidence = continuation_recovery_commands.sample_current_runtime_workspace_evidence(
            self.root,
            sampled_at="2026-10-08T08:30:00Z",
        )

        self.assertEqual(self._git("rev-parse", "HEAD").stdout.strip(), evidence.head)
        self.assertEqual(1, evidence.status_candidate_count)
        self.assertEqual(1, evidence.content_witness_count)
        self.assertRegex(evidence.raw_index_digest, r"^[0-9a-f]{64}$")
        self.assertRegex(evidence.raw_flags_digest, r"^[0-9a-f]{64}$")
        self.assertRegex(evidence.raw_status_digest, r"^[0-9a-f]{64}$")
        self.assertRegex(evidence.workspace_fingerprint, r"^[0-9a-f]{64}$")
        self.assertRegex(evidence.workspace_snapshot_digest, r"^[0-9a-f]{64}$")

    def test_runtime_current_workspace_evidence_enforces_untracked_budget(self) -> None:
        (self.root / "new.bin").write_bytes(b"12345")

        with patch.object(
            continuation_recovery_commands,
            "RUNTIME_WORKSPACE_CONTENT_MAX_BYTES",
            4,
        ):
            with self.assertRaises(
                continuation_recovery_commands.RuntimeWorkspaceObservationError
            ) as captured:
                continuation_recovery_commands.sample_current_runtime_workspace_evidence(
                    self.root,
                    sampled_at="2026-10-08T08:31:00Z",
                )

        self.assertEqual("workspace_content_over_budget", captured.exception.reason)

    def test_runtime_current_workspace_evidence_rejects_same_status_content_instability(
        self,
    ) -> None:
        path = self.root / "new.bin"
        path.write_bytes(b"first")
        original_node = continuation_recovery_commands._runtime_workspace_node
        calls = 0

        def mutate_after_first_read(*args, **kwargs):
            nonlocal calls
            result = original_node(*args, **kwargs)
            if args[1] == "new.bin":
                calls += 1
                if calls == 1:
                    path.write_bytes(b"other")
            return result

        with patch.object(
            continuation_recovery_commands,
            "_runtime_workspace_node",
            side_effect=mutate_after_first_read,
        ):
            with self.assertRaises(
                continuation_recovery_commands.RuntimeWorkspaceObservationError
            ) as captured:
                continuation_recovery_commands.sample_current_runtime_workspace_evidence(
                    self.root,
                    sampled_at="2026-10-08T08:32:00Z",
                )

        self.assertEqual("changed_during_sample", captured.exception.reason)

    def test_runtime_workspace_node_rejects_symlink_that_returns_after_deadline(self) -> None:
        clock = [0.0]
        symlink_stat = SimpleNamespace(
            st_mode=stat.S_IFLNK | 0o777,
            st_dev=1,
            st_ino=2,
            st_size=6,
            st_mtime_ns=3,
        )

        def delayed_readlink(_path: Path) -> str:
            clock[0] = 11.0
            return "target"

        with (
            patch.object(
                continuation_recovery_commands.time,
                "monotonic",
                side_effect=lambda: clock[0],
            ),
            patch.object(
                continuation_recovery_commands.os,
                "lstat",
                return_value=symlink_stat,
            ),
            patch.object(
                continuation_recovery_commands.os,
                "readlink",
                side_effect=delayed_readlink,
            ),
        ):
            with self.assertRaises(
                continuation_recovery_commands.RuntimeWorkspaceObservationError
            ) as captured:
                continuation_recovery_commands._runtime_workspace_node(
                    Path("."), "link", deadline=10.0
                )

        self.assertEqual("workspace_content_timeout", captured.exception.reason)

    def test_runtime_workspace_content_witnesses_rejects_pass_completed_after_deadline(self) -> None:
        observation = continuation_recovery_commands.sample_stable_git_head_index(self.root)
        components = {
            "schema_version": "acf.continuation.workspace-components.v1",
            "snapshot_version": 1,
            "head": observation.head,
            "index_stage": [
                {"path": entry.path, "mode": entry.mode, "oid": entry.oid, "stage": entry.stage}
                for entry in observation.index_stage
            ],
            "tracked_dirty": [],
            "untracked": [],
            "rename_copy": [],
            "symlink": [],
            "stat_only": [],
            "submodule": [],
            "sampled_at": "2026-10-07T07:00:00Z",
        }
        clock = [0.0]

        def delayed_collection(*_args, **_kwargs):
            clock[0] = 11.0
            return {}, [], []

        with (
            patch.object(
                continuation_recovery_commands,
                "sample_stable_git_head_index",
                return_value=observation,
            ),
            patch.object(
                continuation_recovery_commands,
                "_collect_runtime_workspace_content_witnesses",
                side_effect=delayed_collection,
            ),
            patch.object(
                continuation_recovery_commands.time,
                "monotonic",
                side_effect=lambda: clock[0],
            ),
        ):
            with self.assertRaises(
                continuation_recovery_commands.RuntimeWorkspaceObservationError
            ) as captured:
                continuation_recovery_commands.sample_runtime_workspace_content_witnesses(
                    self.root, components
                )

        self.assertEqual("workspace_content_timeout", captured.exception.reason)

    def test_runtime_workspace_content_witnesses_enforces_two_pass_total_byte_budget(self) -> None:
        contents = {
            "one.bin": b"1111",
            "two.bin": b"2222",
            "three.bin": b"3333",
        }
        for path, content in contents.items():
            (self.root / path).write_bytes(content)
        observation = continuation_recovery_commands.sample_stable_git_head_index(self.root)
        components = {
            "schema_version": "acf.continuation.workspace-components.v1",
            "snapshot_version": 1,
            "head": observation.head,
            "index_stage": [
                {"path": entry.path, "mode": entry.mode, "oid": entry.oid, "stage": entry.stage}
                for entry in observation.index_stage
            ],
            "tracked_dirty": [],
            "untracked": [
                {
                    "path": path,
                    "kind": "file",
                    "content_digest": continuation_transaction.workspace_content_digest(content),
                    "symlink_target": None,
                }
                for path, content in sorted(contents.items())
            ],
            "rename_copy": [],
            "symlink": [],
            "stat_only": [],
            "submodule": [],
            "sampled_at": "2026-10-07T07:00:00Z",
        }
        with (
            patch.object(continuation_recovery_commands, "RUNTIME_WORKSPACE_CONTENT_MAX_BYTES", 4),
            patch.object(
                continuation_recovery_commands,
                "RUNTIME_WORKSPACE_CONTENT_MAX_TOTAL_BYTES",
                12,
            ),
        ):
            with self.assertRaises(
                continuation_recovery_commands.RuntimeWorkspaceObservationError
            ) as captured:
                continuation_recovery_commands.sample_runtime_workspace_content_witnesses(
                    self.root, components
                )

        self.assertEqual("workspace_content_over_budget", captured.exception.reason)

    def test_runtime_workspace_content_witnesses_enforces_two_pass_total_entry_budget(self) -> None:
        paths = ("empty-one.bin", "empty-two.bin")
        for path in paths:
            (self.root / path).write_bytes(b"")
        observation = continuation_recovery_commands.sample_stable_git_head_index(self.root)
        components = {
            "schema_version": "acf.continuation.workspace-components.v1",
            "snapshot_version": 1,
            "head": observation.head,
            "index_stage": [
                {"path": entry.path, "mode": entry.mode, "oid": entry.oid, "stage": entry.stage}
                for entry in observation.index_stage
            ],
            "tracked_dirty": [],
            "untracked": [
                {
                    "path": path,
                    "kind": "file",
                    "content_digest": continuation_transaction.workspace_content_digest(b""),
                    "symlink_target": None,
                }
                for path in paths
            ],
            "rename_copy": [],
            "symlink": [],
            "stat_only": [],
            "submodule": [],
            "sampled_at": "2026-10-07T07:00:00Z",
        }
        with patch.object(
            continuation_recovery_commands,
            "RUNTIME_WORKSPACE_CONTENT_MAX_TOTAL_ENTRIES",
            2,
        ):
            with self.assertRaises(
                continuation_recovery_commands.RuntimeWorkspaceObservationError
            ) as captured:
                continuation_recovery_commands.sample_runtime_workspace_content_witnesses(
                    self.root, components
                )

        self.assertEqual("workspace_content_over_budget", captured.exception.reason)

    def test_runtime_workspace_content_witnesses_preserve_cached_delete_plus_untracked_same_path(self) -> None:
        content = (self.root / "README.md").read_bytes()
        self._git("rm", "--cached", "--", "README.md")
        observation = continuation_recovery_commands.sample_stable_git_head_index(self.root)
        components = {
            "schema_version": "acf.continuation.workspace-components.v1",
            "snapshot_version": 1,
            "head": observation.head,
            "index_stage": [
                {"path": entry.path, "mode": entry.mode, "oid": entry.oid, "stage": entry.stage}
                for entry in observation.index_stage
            ],
            "tracked_dirty": [
                {
                    "path": "README.md",
                    "staged_state": "absent",
                    "staged_digest": None,
                    "unstaged_state": "absent",
                    "unstaged_digest": None,
                }
            ],
            "untracked": [
                {
                    "path": "README.md",
                    "kind": "file",
                    "content_digest": continuation_transaction.workspace_content_digest(content),
                    "symlink_target": None,
                }
            ],
            "rename_copy": [],
            "symlink": [],
            "stat_only": [],
            "submodule": [],
            "sampled_at": "2026-10-07T07:00:00Z",
        }
        evidence = continuation_recovery_commands.sample_runtime_workspace_content_witnesses(
            self.root, components
        )
        self.assertEqual(
            {("untracked", 0, "content_digest"): content},
            evidence.witness_mapping(),
        )

    def test_runtime_git_index_parser_preserves_binary_framed_unicode_path(self) -> None:
        raw_path = "目录 space/文件\t行\n😀.txt".encode("utf-8")
        raw = b"100644 " + (b"b" * 40) + b" 0\t" + raw_path + b"\x00"

        entries = continuation_transaction.parse_runtime_git_index_stage(
            raw, head="a" * 40
        )

        self.assertEqual(1, len(entries))
        self.assertEqual(raw_path, entries[0].raw_path)
        self.assertEqual(raw_path.decode("utf-8"), entries[0].path)
        with self.assertRaises(continuation_transaction.ContinuationCanonicalJsonError):
            continuation_transaction.parse_runtime_git_index_stage(raw[:-1], head="a" * 40)

    def test_runtime_git_head_tree_rejects_gitlink(self) -> None:
        tree = b"160000 commit " + (b"b" * 40) + b"\tnested\x00"
        with self.assertRaises(continuation_transaction.ContinuationCanonicalJsonError):
            continuation_transaction.validate_runtime_git_head_tree(tree, head="a" * 40)

    def test_stable_git_head_index_sampler_preserves_unicode_and_space_path(self) -> None:
        relative = "目录 space/文件 😀.txt"
        path = self.root / "目录 space" / "文件 😀.txt"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"sample\n")
        self._git("add", "--", relative)

        observation = continuation_recovery_commands.sample_stable_git_head_index(self.root)

        matches = [entry for entry in observation.index_stage if entry.path == relative]
        self.assertEqual(1, len(matches))
        self.assertEqual(relative.encode("utf-8"), matches[0].raw_path)
        self.assertEqual(self._git("rev-parse", "HEAD").stdout.strip(), observation.head)

    def test_stable_git_head_index_sampler_captures_stable_raw_status_candidates(self) -> None:
        tracked = self.root / "README.md"
        tracked.write_bytes(tracked.read_bytes() + b"working-tree-change\n")
        untracked = self.root / "untracked status.txt"
        untracked.write_bytes(b"new\n")

        observation = continuation_recovery_commands.sample_stable_git_head_index(self.root)

        self.assertIn(b"README.md\x00", observation.raw_status)
        self.assertIn(b"? untracked status.txt\x00", observation.raw_status)
        candidates = {candidate.path: candidate for candidate in observation.status_candidates}
        self.assertEqual("tracked", candidates["README.md"].kind)
        self.assertEqual("untracked", candidates["untracked status.txt"].kind)
        self.assertIsNone(candidates["untracked status.txt"].xy)

    def test_runtime_git_status_parser_preserves_binary_framed_candidates(self) -> None:
        head = "a" * 40
        raw_path = "目录 space/文件\t行\n😀.txt".encode("utf-8")
        raw = (
            b"1 MM N... 100644 100644 100644 "
            + (b"b" * 40)
            + b" "
            + (b"c" * 40)
            + b" "
            + raw_path
            + b"\x00"
            + b"u UU N... 100644 100644 100644 100644 "
            + (b"d" * 40)
            + b" "
            + (b"e" * 40)
            + b" "
            + (b"f" * 40)
            + b" conflict.txt\x00"
            + b"? untracked file.txt\x00"
        )

        candidates = continuation_recovery_commands.parse_runtime_git_status_candidates(
            raw, head=head
        )

        by_path = {candidate.path: candidate for candidate in candidates}
        self.assertEqual(raw_path, by_path[raw_path.decode("utf-8")].raw_path)
        self.assertEqual("tracked", by_path[raw_path.decode("utf-8")].kind)
        self.assertEqual("MM", by_path[raw_path.decode("utf-8")].xy)
        self.assertEqual(("100644", "100644", "100644"), by_path[raw_path.decode("utf-8")].modes)
        self.assertEqual("unmerged", by_path["conflict.txt"].kind)
        self.assertEqual("UU", by_path["conflict.txt"].xy)
        self.assertEqual("untracked", by_path["untracked file.txt"].kind)

    def test_runtime_git_status_parser_rejects_unexpected_or_ambiguous_records(self) -> None:
        head = "a" * 40
        with self.assertRaises(
            continuation_recovery_commands.RuntimeWorkspaceObservationError
        ) as renamed:
            continuation_recovery_commands.parse_runtime_git_status_candidates(
                b"2 R. N... ignored-by-parser\x00", head=head
            )
        self.assertEqual("git_output_invalid", renamed.exception.reason)

        with self.assertRaises(
            continuation_recovery_commands.RuntimeWorkspaceObservationError
        ) as submodule:
            continuation_recovery_commands.parse_runtime_git_status_candidates(
                b"1 M. S... 160000 160000 160000 "
                + (b"b" * 40)
                + b" "
                + (b"c" * 40)
                + b" vendor\x00",
                head=head,
            )
        self.assertEqual("git_output_invalid", submodule.exception.reason)

        with self.assertRaises(
            continuation_recovery_commands.RuntimeWorkspaceObservationError
        ) as aliases:
            continuation_recovery_commands.parse_runtime_git_status_candidates(
                b"? A.txt\x00? a.TXT\x00", head=head
            )
        self.assertEqual("git_output_invalid", aliases.exception.reason)

        zero_oid = b"0" * 40
        nonzero_oid = b"b" * 40
        with self.assertRaises(
            continuation_recovery_commands.RuntimeWorkspaceObservationError
        ) as zero_mode_nonzero_oid:
            continuation_recovery_commands.parse_runtime_git_status_candidates(
                b"1 M. N... 000000 100644 100644 "
                + nonzero_oid
                + b" "
                + nonzero_oid
                + b" impossible.txt\x00",
                head=head,
            )
        self.assertEqual("git_output_invalid", zero_mode_nonzero_oid.exception.reason)

        with self.assertRaises(
            continuation_recovery_commands.RuntimeWorkspaceObservationError
        ) as nonzero_mode_zero_oid:
            continuation_recovery_commands.parse_runtime_git_status_candidates(
                b"1 M. N... 100644 100644 100644 "
                + zero_oid
                + b" "
                + nonzero_oid
                + b" impossible.txt\x00",
                head=head,
            )
        self.assertEqual("git_output_invalid", nonzero_mode_zero_oid.exception.reason)

        with self.assertRaises(
            continuation_recovery_commands.RuntimeWorkspaceObservationError
        ) as unmerged_as_tracked:
            continuation_recovery_commands.parse_runtime_git_status_candidates(
                b"1 AA N... 100644 100644 100644 "
                + (b"b" * 40)
                + b" "
                + (b"c" * 40)
                + b" conflict.txt\x00",
                head=head,
            )
        self.assertEqual("git_output_invalid", unmerged_as_tracked.exception.reason)

        with self.assertRaises(
            continuation_recovery_commands.RuntimeWorkspaceObservationError
        ) as truncated:
            continuation_recovery_commands.parse_runtime_git_status_candidates(
                b"? truncated.txt", head=head
            )
        self.assertEqual("git_output_invalid", truncated.exception.reason)

    @contextmanager
    def _runtime_git_capture_child(self, code: str):
        """Use a real binary child, recording every bounded pipe read."""
        popen = subprocess.Popen
        run = subprocess.run
        children = []
        options = []
        pipes = []
        reads = {"stdout": [], "stderr": []}

        def launch(argv, **kwargs):
            options.append((argv, kwargs))
            child = popen([sys.executable, "-c", code], **kwargs)
            children.append(child)
            for name in reads:
                stream = getattr(child, name)
                pipes.append(stream)

                def read(size, *, stream=stream, name=name):
                    self.assertGreater(size, 0)
                    self.assertLessEqual(size, 64 * 1024)
                    data = stream.read(size)
                    reads[name].append((size, len(data)))
                    return data

                setattr(child, name, SimpleNamespace(read=read, close=stream.close))
            return child

        def bounded_run(argv, *args, **kwargs):
            if (
                os.name == "nt"
                and isinstance(argv, (list, tuple))
                and argv
                and Path(str(argv[0])).name.lower() == "taskkill.exe"
            ):
                with patch.object(subprocess, "Popen", popen):
                    return run(argv, *args, **kwargs)
            raise AssertionError("unbounded run capture")

        try:
            with patch.object(subprocess, "Popen", side_effect=launch), patch.object(
                subprocess, "run", side_effect=bounded_run
            ):
                yield children, options, pipes, reads
        finally:
            for child in children:
                if child.poll() is None:
                    child.kill()
                child.wait()
            for stream in pipes:
                stream.close()

    def _assert_runtime_git_capture_over_budget(self, name: str) -> None:
        budget = 2048
        fd = 1 if name == "stdout" else 2
        code = f"import os\nwhile True: os.write({fd}, b'x' * 4096)"
        with self._runtime_git_capture_child(code) as (children, _, pipes, reads), patch.object(
            continuation_recovery_commands, "RUNTIME_GIT_OBSERVATION_MAX_OUTPUT_BYTES", budget
        ):
            with self.assertRaises(
                continuation_recovery_commands.RuntimeWorkspaceObservationError
            ) as captured:
                continuation_recovery_commands._run_runtime_git_bytes(
                    self.root, ("status",), deadline=time.monotonic() + 5.0
                )
            self.assertEqual("git_output_over_budget", captured.exception.reason)
            self.assertIn(name, str(captured.exception))
            # The infinite writer cannot reach EOF. Capture must stop at the
            # first excess byte, kill/reap the child, and close both pipes.
            self.assertEqual(budget + 1, sum(count for _, count in reads[name]))
            self.assertIsNotNone(children[0].returncode)
            self.assertTrue(all(stream.closed for stream in pipes))

    def test_runtime_git_capture_bounds_stdout_before_buffering(self) -> None:
        self._assert_runtime_git_capture_over_budget("stdout")

    def test_runtime_git_capture_bounds_stderr_before_buffering(self) -> None:
        self._assert_runtime_git_capture_over_budget("stderr")

    def test_runtime_git_capture_success_at_both_stream_budgets(self) -> None:
        budget = 8192
        code = (
            "import sys; "
            "sys.stdout.buffer.write(b'\\x00\\xff' * 4096); sys.stdout.buffer.flush(); "
            "sys.stderr.buffer.write(b'e' * 8192); sys.stderr.buffer.flush()"
        )
        with self._runtime_git_capture_child(code) as (children, options, pipes, reads), patch.object(
            continuation_recovery_commands, "RUNTIME_GIT_OBSERVATION_MAX_OUTPUT_BYTES", budget
        ):
            result = continuation_recovery_commands._run_runtime_git_bytes(
                self.root, ("status",), deadline=time.monotonic() + 5.0
            )
            self.assertEqual(b"\x00\xff" * 4096, result)
            self.assertEqual(0, children[0].returncode)
            self.assertTrue(all(stream.closed for stream in pipes))
            for name in reads:
                self.assertEqual(budget, sum(count for _, count in reads[name]))
            argv, kwargs = options[0]
            self.assertEqual("git.exe" if os.name == "nt" else "git", argv[0])
            self.assertEqual(
                ["--no-optional-locks", "-c", "core.fsmonitor=false", "-C", str(self.root)],
                argv[1:6],
            )
            self.assertFalse(kwargs["shell"])
            self.assertFalse(kwargs["text"])
            self.assertEqual(0, kwargs["bufsize"])
            self.assertEqual(subprocess.DEVNULL, kwargs["stdin"])
            self.assertEqual(
                (
                    subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
                    | continuation_recovery_commands._WINDOWS_CREATE_SUSPENDED
                    if os.name == "nt"
                    else 0
                ),
                kwargs["creationflags"],
            )
            if os.name == "nt":
                self.assertNotIn("start_new_session", kwargs)
            else:
                self.assertTrue(kwargs["start_new_session"])
            self.assertEqual("0", kwargs["env"]["GIT_OPTIONAL_LOCKS"])
            self.assertEqual("1", kwargs["env"]["GIT_NO_LAZY_FETCH"])
            self.assertEqual("1", kwargs["env"]["GIT_NO_REPLACE_OBJECTS"])
            self.assertFalse(any(key.startswith("GIT_TRACE") for key in kwargs["env"]))

    def test_runtime_git_capture_timeout_reaps_child(self) -> None:
        for close_pipes in (False, True):
            with self.subTest(close_pipes=close_pipes):
                code = "import os, time; "
                if close_pipes:
                    code += "os.close(1); os.close(2); "
                code += "time.sleep(60)"
                with self._runtime_git_capture_child(code) as (children, _, pipes, _):
                    start = time.monotonic()
                    with self.assertRaises(
                        continuation_recovery_commands.RuntimeWorkspaceObservationError
                    ) as captured:
                        continuation_recovery_commands._run_runtime_git_bytes(
                            self.root, ("status",), deadline=start + 1.0
                        )
                    self.assertEqual("git_timeout", captured.exception.reason)
                    self.assertLess(time.monotonic() - start, 5.0)
                    self.assertIsNotNone(children[0].returncode)
                    self.assertTrue(all(stream.closed for stream in pipes))

    def test_runtime_git_capture_timeout_terminates_descendant_pipe_holder(self) -> None:
        code = (
            "import subprocess, sys, time; "
            "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
            "time.sleep(60)"
        )
        with self._runtime_git_capture_child(code) as (children, _, pipes, _):
            start = time.monotonic()
            with self.assertRaises(
                continuation_recovery_commands.RuntimeWorkspaceObservationError
            ) as captured:
                continuation_recovery_commands._run_runtime_git_bytes(
                    self.root, ("status",), deadline=start + 1.0
                )
            self.assertEqual("git_timeout", captured.exception.reason)
            self.assertLess(time.monotonic() - start, 5.0)
            self.assertIsNotNone(children[0].returncode)
            self.assertTrue(all(stream.closed for stream in pipes))

    def test_runtime_git_capture_timeout_kills_descendant_after_root_exits(self) -> None:
        sentinel = self.root / "runtime-git-descendant-survived.txt"
        descendant_code = (
            "import pathlib, time; "
            f"time.sleep(1.0); pathlib.Path({str(sentinel)!r}).write_text('alive', encoding='utf-8')"
        )
        code = (
            "import subprocess, sys, time; "
            f"subprocess.Popen([sys.executable, '-c', {descendant_code!r}]); "
            "time.sleep(0.05)"
        )
        with self._runtime_git_capture_child(code) as (children, _, pipes, _):
            start = time.monotonic()
            with self.assertRaises(
                continuation_recovery_commands.RuntimeWorkspaceObservationError
            ) as captured:
                continuation_recovery_commands._run_runtime_git_bytes(
                    self.root, ("status",), deadline=start + 0.3
                )
            self.assertEqual("git_timeout", captured.exception.reason)
            self.assertLess(time.monotonic() - start, 5.0)
            self.assertIsNotNone(children[0].returncode)
            self.assertTrue(all(stream.closed for stream in pipes))
            time.sleep(1.1)
            self.assertFalse(sentinel.exists())

    def test_runtime_git_capture_expired_deadline_does_not_start_child(self) -> None:
        with patch.object(subprocess, "Popen") as launch:
            with self.assertRaises(
                continuation_recovery_commands.RuntimeWorkspaceObservationError
            ) as captured:
                continuation_recovery_commands._run_runtime_git_bytes(
                    self.root, ("status",), deadline=time.monotonic() - 1.0
                )
        self.assertEqual("git_timeout", captured.exception.reason)
        launch.assert_not_called()

    def test_runtime_git_capture_nonzero_exit_preserves_bounded_diagnostic(self) -> None:
        code = "import sys; sys.stderr.buffer.write(b'\\xff' + b'e' * 6000); sys.exit(7)"
        with self._runtime_git_capture_child(code) as (children, _, pipes, _):
            with self.assertRaises(
                continuation_recovery_commands.RuntimeWorkspaceObservationError
            ) as captured:
                continuation_recovery_commands._run_runtime_git_bytes(
                    self.root, ("status",), deadline=time.monotonic() + 5.0
                )
            self.assertEqual("git_failed", captured.exception.reason)
            self.assertEqual(
                "runtime Git observation command failed with exit 7: " + "\\xff" + "e" * 4095,
                str(captured.exception),
            )
            self.assertEqual(7, children[0].returncode)
            self.assertTrue(all(stream.closed for stream in pipes))

    def test_stable_git_head_index_sampler_fails_closed_on_index_drift(self) -> None:
        head = ("a" * 40).encode("ascii") + b"\n"
        first_index = b""
        first_flags = b""
        first_status = b""
        second_index = b"100644 " + (b"b" * 40) + b" 0\tnew.txt\x00"
        second_flags = b"H new.txt\x00"
        second_status = b"? new.txt\x00"
        tree = b"100644 blob " + (b"c" * 40) + b"\tREADME.md\x00"
        observed = [
            b"\n",
            head,
            first_index,
            first_flags,
            first_status,
            head,
            tree,
            second_index,
            second_flags,
            second_status,
            head,
        ]
        with patch.object(
            continuation_recovery_commands,
            "_run_runtime_git_bytes",
            side_effect=observed,
        ):
            with self.assertRaises(
                continuation_recovery_commands.RuntimeWorkspaceObservationError
            ) as captured:
                continuation_recovery_commands.sample_stable_git_head_index(self.root)
        self.assertEqual("changed_during_sample", captured.exception.reason)

    def test_stable_git_head_index_sampler_preserves_cached_delete_plus_untracked_same_path(
        self,
    ) -> None:
        self._git("rm", "--cached", "--", "README.md")

        observation = continuation_recovery_commands.sample_stable_git_head_index(self.root)

        same_path = [
            candidate
            for candidate in observation.status_candidates
            if candidate.path == "README.md"
        ]
        self.assertEqual(2, len(same_path))
        self.assertEqual({"tracked", "untracked"}, {candidate.kind for candidate in same_path})
        tracked = next(candidate for candidate in same_path if candidate.kind == "tracked")
        self.assertEqual("D.", tracked.xy)
        self.assertIn(b"1 D. N... ", observation.raw_status)
        self.assertIn(b"? README.md\x00", observation.raw_status)

    def test_stable_git_head_index_sampler_fails_closed_on_status_only_drift(self) -> None:
        head = ("a" * 40).encode("ascii") + b"\n"
        stable_index = b""
        stable_flags = b""
        first_status = b""
        second_status = b"? new.txt\x00"
        tree = b"100644 blob " + (b"c" * 40) + b"\tREADME.md\x00"
        observed = [
            b"\n",
            head,
            stable_index,
            stable_flags,
            first_status,
            head,
            tree,
            stable_index,
            stable_flags,
            second_status,
            head,
        ]
        with patch.object(
            continuation_recovery_commands,
            "_run_runtime_git_bytes",
            side_effect=observed,
        ):
            with self.assertRaises(
                continuation_recovery_commands.RuntimeWorkspaceObservationError
            ) as captured:
                continuation_recovery_commands.sample_stable_git_head_index(self.root)
        self.assertEqual("changed_during_sample", captured.exception.reason)

    def test_stable_git_head_index_sampler_rejects_hidden_index_flags(self) -> None:
        for enabled in ("--assume-unchanged", "--skip-worktree"):
            with self.subTest(enabled=enabled):
                original = (self.root / "README.md").read_bytes()
                self._git("update-index", enabled, "--", "README.md")
                try:
                    (self.root / "README.md").write_bytes(b"hidden worktree drift\n")
                    with self.assertRaises(
                        continuation_recovery_commands.RuntimeWorkspaceObservationError
                    ) as captured:
                        continuation_recovery_commands.sample_stable_git_head_index(self.root)
                    self.assertEqual("git_index_flags_unsafe", captured.exception.reason)
                finally:
                    (self.root / "README.md").write_bytes(original)
                    disabled = "--no-assume-unchanged" if enabled == "--assume-unchanged" else "--no-skip-worktree"
                    self._git("update-index", disabled, "--", "README.md")

    def test_stable_git_head_index_sampler_rejects_clean_hidden_index_flag(self) -> None:
        self._git("update-index", "--skip-worktree", "--", "README.md")
        with self.assertRaises(
            continuation_recovery_commands.RuntimeWorkspaceObservationError
        ) as captured:
            continuation_recovery_commands.sample_stable_git_head_index(self.root)
        self.assertEqual("git_index_flags_unsafe", captured.exception.reason)

    def test_stable_git_head_index_sampler_rejects_combined_index_flags(self) -> None:
        self._git("update-index", "--assume-unchanged", "--", "README.md")
        self._git("update-index", "--skip-worktree", "--", "README.md")
        with self.assertRaises(
            continuation_recovery_commands.RuntimeWorkspaceObservationError
        ) as captured:
            continuation_recovery_commands.sample_stable_git_head_index(self.root)
        self.assertEqual("git_index_flags_unsafe", captured.exception.reason)

    def test_stable_git_head_index_sampler_detects_index_flag_drift(self) -> None:
        original_capture = continuation_recovery_commands._run_runtime_git_bytes
        captures = 0

        def capture(root, args, *, deadline):
            nonlocal captures
            raw = original_capture(root, args, deadline=deadline)
            if args[:2] == ("ls-files", "-v"):
                captures += 1
                if captures == 2:
                    return raw.replace(b"H README.md\x00", b"h README.md\x00")
            return raw

        with patch.object(
            continuation_recovery_commands, "_run_runtime_git_bytes", side_effect=capture
        ):
            with self.assertRaises(
                continuation_recovery_commands.RuntimeWorkspaceObservationError
            ) as captured:
                continuation_recovery_commands.sample_stable_git_head_index(self.root)
        self.assertEqual("changed_during_sample", captured.exception.reason)
        self.assertEqual(2, captures)

    def test_stable_git_head_index_sampler_rejects_incomplete_or_duplicate_flags(self) -> None:
        original_capture = continuation_recovery_commands._run_runtime_git_bytes
        for mutated in (b"", b"H README.md\x00H README.md\x00", b"H README.md"):
            with self.subTest(mutated=mutated):
                def capture(root, args, *, deadline):
                    if args[:2] == ("ls-files", "-v"):
                        return mutated
                    return original_capture(root, args, deadline=deadline)

                with patch.object(
                    continuation_recovery_commands, "_run_runtime_git_bytes", side_effect=capture
                ), patch.object(
                    continuation_recovery_commands, "RUNTIME_GIT_OBSERVATION_TIMEOUT_SECONDS", 15.0
                ):
                    with self.assertRaises(
                        continuation_recovery_commands.RuntimeWorkspaceObservationError
                    ) as captured:
                        continuation_recovery_commands.sample_stable_git_head_index(self.root)
                self.assertEqual("git_output_invalid", captured.exception.reason)

    def test_stable_git_head_index_sampler_rejects_subdirectory_hiding_gitlink(self) -> None:
        (self.root / "src").mkdir()
        head = self._git("rev-parse", "HEAD").stdout.strip()
        self._git(
            "update-index",
            "--add",
            "--cacheinfo",
            f"160000,{head},vendor",
        )

        with self.assertRaises(
            continuation_recovery_commands.RuntimeWorkspaceObservationError
        ) as captured:
            continuation_recovery_commands.sample_stable_git_head_index(self.root / "src")
        self.assertEqual("repository_not_toplevel", captured.exception.reason)

    def test_protocol_v2_workspace_projection_matches_closure_golden_vectors(self) -> None:
        record = {
            "schema_version": "acf.continuation.workspace-components.v1",
            "snapshot_version": 1,
            "head": "1" * 40,
            "index_stage": [
                {"path": "file.txt", "mode": "100644", "oid": "1" * 40, "stage": 0}
            ],
            "tracked_dirty": [
                {
                    "path": "file.txt",
                    "staged_state": "present",
                    "staged_digest": "a" * 64,
                    "unstaged_state": "present",
                    "unstaged_digest": "b" * 64,
                }
            ],
            "untracked": [
                {
                    "path": "new.txt",
                    "kind": "file",
                    "content_digest": "a" * 64,
                    "symlink_target": None,
                }
            ],
            "rename_copy": [
                {"kind": "rename", "source": "old.txt", "destination": "file.txt"}
            ],
            "symlink": [{"path": "link", "target": "file.txt"}],
            "stat_only": [{"path": "stat.txt"}],
            "submodule": [],
            "sampled_at": "2026-10-03T09:00:00Z",
        }
        digests = continuation_transaction.workspace_component_digests(record)
        self.assertEqual(
            "e9bd8d5f8ca73e4b923e9eb95e31afded4ba568d57a3d7f84a34d2520bf8d339",
            digests["index_stage_digest"],
        )
        self.assertEqual(
            "e0edd343d4a8a22245e76a42fa2a65c9ab68478f458439657ea6526759b316e8",
            digests["tracked_dirty_digest"],
        )
        self.assertEqual(
            "b86bf5f572a37c9095d4a8780e795c5219443392c98684aeac58fc6b42b2962a",
            digests["untracked_digest"],
        )
        self.assertEqual(
            "8c1302fe84fd0b31e46fcc250962a9d6e969a80faae3c7790ccb92d8d721a476",
            digests["rename_copy_digest"],
        )
        self.assertEqual(
            "6adf8fc01b6e856fce858e69709e4c059496afec8278020a9a0392adeb8e4ad9",
            digests["symlink_digest"],
        )
        self.assertEqual(
            "1f4be8a1336e6c079faec48783e44f9337bc16a43b87a673594ac50e9fc48ffd",
            digests["stat_only_digest"],
        )
        self.assertEqual(
            "77ec50e6004053747bacf00cc720a191af0cd2cd5f9d55f1370536c2948eecd5",
            digests["submodule_digest"],
        )
        self.assertEqual(
            "335321c98755f4c16e701902cbb66ed0bc330366c4f391ed026240b5f79a3441",
            continuation_transaction.prepared_workspace_snapshot_digest(record),
        )

    def test_protocol_v2_workspace_evidence_rejects_alias_and_submodule(self) -> None:
        content = b"x"
        components = {
            "schema_version": "acf.continuation.workspace-components.v1",
            "snapshot_version": 1,
            "head": "a" * 40,
            "index_stage": [
                {"path": "README.md", "mode": "100644", "oid": "b" * 40, "stage": 0}
            ],
            "tracked_dirty": [],
            "untracked": [
                {
                    "path": "readme.MD",
                    "kind": "file",
                    "content_digest": continuation_transaction.workspace_content_digest(content),
                    "symlink_target": None,
                }
            ],
            "rename_copy": [],
            "symlink": [],
            "stat_only": [],
            "submodule": [],
            "sampled_at": "2026-10-06T03:00:00Z",
        }
        with self.assertRaises(continuation_transaction.ContinuationCanonicalJsonError):
            continuation_transaction.validate_workspace_components(
                components,
                content_witnesses={("untracked", 0, "content_digest"): content},
            )

        components["untracked"] = []
        components["submodule"] = [
            {"path": "nested", "head": "c" * 40, "index_head": "c" * 40, "dirty": False}
        ]
        with self.assertRaises(continuation_transaction.ContinuationCanonicalJsonError):
            continuation_transaction.validate_workspace_components(
                components, content_witnesses={}
            )

    def test_protocol_v2_effect_snapshot_binds_complete_journal(self) -> None:
        contract = {
            "schema_version": "acf.continuation.effect-contract.v1",
            "effect_contract_id": "contract-1",
            "effect_kind": "external-job",
            "allowed_proposed_states": ["waiting_external", "reconciling"],
            "requires_external_identity": True,
            "contract_digest": "0" * 64,
        }
        contract["contract_digest"] = continuation_transaction.effect_contract_digest(contract)
        continuation_transaction.validate_effect_contract(contract)

        terminal = {
            "effect_id": "effect-a",
            "effect_contract_digest": contract["contract_digest"],
            "status": "acknowledged",
            "external_identity": "external-a",
            "responsibility": "external_system",
            "local_writer_live": False,
            "terminality": "terminal",
        }
        unresolved = {
            "effect_id": "effect-b",
            "effect_contract_digest": contract["contract_digest"],
            "status": "submitted",
            "external_identity": "external-b",
            "responsibility": "external_system",
            "local_writer_live": False,
            "terminality": "nonterminal",
        }
        journal = continuation_transaction.build_effect_journal_projection(7, [unresolved, terminal])
        self.assertEqual(
            ["effect-a", "effect-b"], [item["effect_id"] for item in journal["entries"]]
        )
        snapshot = continuation_transaction.build_effect_snapshot(
            journal, sampled_at="2026-10-06T03:00:00Z"
        )
        validated = continuation_transaction.validate_effect_snapshot(
            snapshot, journal_projection=journal
        )
        self.assertEqual(2, validated["effect_journal_entry_count"])
        self.assertEqual(1, validated["unresolved_effect_count"])
        self.assertEqual(["effect-b"], validated["covered_effect_ids"])
        self.assertEqual("effect-b", validated["effect_id"])

        drifted_terminal = dict(terminal)
        drifted_terminal["responsibility"] = "reconciler"
        drifted_journal = continuation_transaction.build_effect_journal_projection(
            7, [drifted_terminal, unresolved]
        )
        with self.assertRaises(continuation_transaction.ContinuationCanonicalJsonError):
            continuation_transaction.validate_effect_snapshot(
                snapshot, journal_projection=drifted_journal
            )

    def test_protocol_v2_effect_evidence_rejects_duplicate_overflow_and_two_unresolved(self) -> None:
        entry = {
            "effect_id": "effect-a",
            "effect_contract_digest": "a" * 64,
            "status": "submitted",
            "external_identity": "external-a",
            "responsibility": "external_system",
            "local_writer_live": False,
            "terminality": "nonterminal",
        }
        with self.assertRaises(continuation_transaction.ContinuationCanonicalJsonError):
            continuation_transaction.build_effect_journal_projection(1, [entry, dict(entry)])

        many = []
        for index in range(257):
            item = dict(entry)
            item["effect_id"] = f"effect-{index:03d}"
            many.append(item)
        with self.assertRaises(continuation_transaction.ContinuationCanonicalJsonError):
            continuation_transaction.build_effect_journal_projection(1, many)

        second = dict(entry)
        second["effect_id"] = "effect-b"
        journal = continuation_transaction.build_effect_journal_projection(1, [entry, second])
        with self.assertRaises(continuation_transaction.ContinuationCanonicalJsonError):
            continuation_transaction.build_effect_snapshot(
                journal, sampled_at="2026-10-06T03:00:00Z"
            )

    def test_protocol_v2_workspace_evidence_rejects_duplicate_logical_keys(self) -> None:
        base = {
            "schema_version": "acf.continuation.workspace-components.v1",
            "snapshot_version": 1,
            "head": "a" * 40,
            "index_stage": [],
            "tracked_dirty": [],
            "untracked": [],
            "rename_copy": [],
            "symlink": [],
            "stat_only": [],
            "submodule": [],
            "sampled_at": "2026-10-06T03:00:00Z",
        }

        duplicate_index = json.loads(json.dumps(base))
        duplicate_index["index_stage"] = [
            {"path": "same.txt", "mode": "100644", "oid": "b" * 40, "stage": 0},
            {"path": "same.txt", "mode": "100644", "oid": "c" * 40, "stage": 0},
        ]
        with self.assertRaises(continuation_transaction.ContinuationCanonicalJsonError):
            continuation_transaction.validate_workspace_components(
                duplicate_index, content_witnesses={}
            )

        legal_multistage = json.loads(json.dumps(base))
        legal_multistage["index_stage"] = [
            {"path": "same.txt", "mode": "100644", "oid": "b" * 40, "stage": 1},
            {"path": "same.txt", "mode": "100644", "oid": "c" * 40, "stage": 2},
        ]
        continuation_transaction.validate_workspace_components(
            legal_multistage, content_witnesses={}
        )

        for component, entries in (
            (
                "tracked_dirty",
                [
                    {
                        "path": "same.txt",
                        "staged_state": "absent",
                        "staged_digest": None,
                        "unstaged_state": "absent",
                        "unstaged_digest": None,
                    },
                    {
                        "path": "same.txt",
                        "staged_state": "present",
                        "staged_digest": "d" * 64,
                        "unstaged_state": "absent",
                        "unstaged_digest": None,
                    },
                ],
            ),
            (
                "untracked",
                [
                    {
                        "path": "same.txt",
                        "kind": "symlink",
                        "content_digest": None,
                        "symlink_target": "first",
                    },
                    {
                        "path": "same.txt",
                        "kind": "symlink",
                        "content_digest": None,
                        "symlink_target": "second",
                    },
                ],
            ),
            (
                "symlink",
                [
                    {"path": "same.txt", "target": "first"},
                    {"path": "same.txt", "target": "second"},
                ],
            ),
        ):
            record = json.loads(json.dumps(base))
            record[component] = entries
            witnesses = (
                {("tracked_dirty", 1, "staged_digest"): b"not-the-digest"}
                if component == "tracked_dirty"
                else {}
            )
            with self.assertRaises(continuation_transaction.ContinuationCanonicalJsonError):
                continuation_transaction.validate_workspace_components(
                    record, content_witnesses=witnesses
                )

    def test_protocol_v2_evidence_rejects_non_string_enums_canonically(self) -> None:
        entry = {
            "effect_id": "effect-a",
            "effect_contract_digest": "a" * 64,
            "status": [],
            "external_identity": None,
            "responsibility": "external_system",
            "local_writer_live": False,
            "terminality": "nonterminal",
        }
        with self.assertRaises(continuation_transaction.ContinuationCanonicalJsonError):
            continuation_transaction.build_effect_journal_projection(1, [entry])

        contract = {
            "schema_version": "acf.continuation.effect-contract.v1",
            "effect_contract_id": "contract-1",
            "effect_kind": "external-job",
            "allowed_proposed_states": [[]],
            "requires_external_identity": True,
            "contract_digest": "0" * 64,
        }
        with self.assertRaises(continuation_transaction.ContinuationCanonicalJsonError):
            continuation_transaction.effect_contract_digest(contract)

        components = {
            "schema_version": "acf.continuation.workspace-components.v1",
            "snapshot_version": 1,
            "head": "a" * 40,
            "index_stage": [],
            "tracked_dirty": [
                {
                    "path": "same.txt",
                    "staged_state": [],
                    "staged_digest": None,
                    "unstaged_state": "absent",
                    "unstaged_digest": None,
                }
            ],
            "untracked": [],
            "rename_copy": [],
            "symlink": [],
            "stat_only": [],
            "submodule": [],
            "sampled_at": "2026-10-06T03:00:00Z",
        }
        with self.assertRaises(continuation_transaction.ContinuationCanonicalJsonError):
            continuation_transaction.validate_workspace_components(
                components, content_witnesses={}
            )

    def test_protocol_v2_effect_builder_stops_at_bounded_entry_limit(self) -> None:
        consumed = 0

        def entries():
            nonlocal consumed
            for index in range(300):
                consumed += 1
                yield {
                    "effect_id": f"effect-{index:03d}",
                    "effect_contract_digest": "a" * 64,
                    "status": "acknowledged",
                    "external_identity": None,
                    "responsibility": "none",
                    "local_writer_live": False,
                    "terminality": "terminal",
                }

        with self.assertRaises(continuation_transaction.ContinuationCanonicalJsonError):
            continuation_transaction.build_effect_journal_projection(1, entries())
        self.assertEqual(257, consumed)


class TerminalOwnGuardCleanupTests(unittest.TestCase):
    """M2 terminal recovery against durable files and the real task lock."""

    timestamp = "2026-10-09T01:00:00Z"
    retry_timestamp = "2026-10-09T01:01:00Z"

    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(cleanup_temporary_directory, self.directory)
        self.runtime = Path(self.directory.name).resolve()
        self.operation_id = "a" * 64
        self.operation_root = self.runtime / "transactions" / self.operation_id
        self.cleanup_path = self.operation_root / "cleanup.json"
        self.guard_path = self.runtime / continuation_transaction.TRANSACTION_GUARD_LOCATOR
        self.authority_path = self.runtime / "lookup-authority.json"
        self.lock_path = self.runtime / "state.lock"
        self.lock_path.write_bytes(b"\0")

    def write(self, path: Path, record: Mapping) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(continuation_transaction.canonical_json_bytes(record))

    def snapshot(self) -> dict[str, bytes]:
        return {str(path.relative_to(self.runtime)): path.read_bytes()
                for path in self.runtime.rglob("*") if path.is_file() and path != self.lock_path}

    def prepare(self, *, aborted: bool = False, handoff: bool = False) -> None:
        self.operation_root.mkdir(parents=True, exist_ok=True)
        self.package = ContinuationExecutionTests._protocol_v2_transaction_package(operation_id=self.operation_id)
        source = self.package["cleanup_intent_source"]
        source.update(owner_context_id="old-context", owner_context_digest="c" * 64, runner_id="old-runner")
        if handoff:
            source.update(handoff_obligation_id="old-obligation", handoff_payload_digest="d" * 64,
                          handoff_payload_locator="handoffs/old-payload.json")
        projection = {field: self.package[field] for field in continuation_transaction.CLEANUP_INTENT_FIELDS[:5]}
        projection.update(source)
        # Independent frozen domain/flat projection oracle; no receipt or progress.
        projection.pop("cleanup_intent_digest")
        source["cleanup_intent_digest"] = hashlib.sha256(
            b"acf.finalize.cleanup-intent.v1\0" + json.dumps(
                projection, sort_keys=True, separators=(",", ":"), ensure_ascii=False
            ).encode("utf-8")
        ).hexdigest()
        self.package["package_digest"] = continuation_transaction.transaction_package_digest(self.package)
        continuation_transaction.publish_transaction_package(self.operation_root, self.package)
        self.guard = continuation_transaction.build_initial_transaction_guard(self.package, updated_at=self.timestamp)
        if not aborted:
            self.guard.update(state="committing", commit_started=True, commit_started_at=self.timestamp)
            self.guard["guard_digest"] = continuation_transaction.transaction_guard_digest(self.guard)
        continuation_transaction.publish_transaction_guard_proposal(self.operation_root, self.guard)
        self.write(self.guard_path, self.guard)
        self.receipt = continuation_transaction.build_terminal_receipt(
            self.package, terminal_outcome="aborted" if aborted else "committed",
            domain_outcome="owner_authorized_abort" if aborted else "released_to_reconciling" if handoff else "released_to_running_handoff",
            published_at=self.timestamp,
        )
        continuation_transaction.publish_terminal_receipt(self.runtime, self.receipt)
        authority = continuation_transaction.build_initial_lookup_authority(
            task_instance_id=self.package["task_instance_id"], updated_at=self.timestamp
        )
        continuation_transaction.initialize_lookup_authority_record(self.runtime, authority)
        # These exact old/successor records and all six business files must survive.
        for name in ("state.json", "rounds.json", "workspace.json", "last_run.json", "coordination.json", "lease.json"):
            (self.runtime / name).write_bytes(b"successor business bytes")
        self.write(self.runtime / "owners" / "old-context.json", {"owner": "old-context"})
        self.write(self.runtime / "owners" / "successor.json", {"owner": "successor"})
        self.reservation_pair()

    def recover(self, *, guard: Mapping | None = None) -> dict:
        with patch.object(continuation, "_paths", return_value={"directory": self.runtime, "lock": self.lock_path}):
            return continuation_recovery_commands.recover_runtime_terminal_own_guard(
                self.runtime, "WS900", self.operation_id, self.guard if guard is None else guard,
                updated_at=self.retry_timestamp,
            )

    def assert_only_metadata_changed(self, before: dict[str, bytes]) -> None:
        for path, content in before.items():
            if path not in {"lookup-authority.json", continuation_transaction.TRANSACTION_GUARD_LOCATOR}:
                self.assertEqual(content, (self.runtime / path).read_bytes(), path)

    def test_committed_cleanup_is_durable_before_exact_guard_delete_and_replay(self) -> None:
        self.prepare(handoff=True)
        before = self.snapshot()
        original_unlink = Path.unlink

        def verify_before_delete(path: Path, *args, **kwargs):
            if path == self.guard_path:
                cleanup = continuation_transaction.validate_terminal_cleanup(json.loads(self.cleanup_path.read_bytes()))
                self.assertEqual(self.package["cleanup_intent_source"]["cleanup_intent_digest"], cleanup["cleanup_intent_digest"])
                self.assertEqual(self.receipt["receipt_digest"], cleanup["terminal_receipt_digest"])
                self.assertEqual("old-context", cleanup["owner_context_id"])
                self.assertEqual("old-runner", cleanup["runner_id"])
                self.assertEqual("old-obligation", cleanup["handoff_obligation_id"])
                self.assertEqual("pending", cleanup["handoff_state"])
                self.assertEqual("delete", json.loads(self.authority_path.read_bytes())["pending"]["action"])
            return original_unlink(path, *args, **kwargs)

        with patch.object(Path, "unlink", new=verify_before_delete):
            result = self.recover()
        self.assertEqual("own_guard_cleared", result["status"])
        self.assertFalse(self.guard_path.exists())
        self.assertEqual(0, result["business_write_count"])
        self.assertFalse(result["write_authority_granted"])
        self.assert_only_metadata_changed(before)
        completed = self.snapshot()
        retried = self.recover()
        self.assertEqual("own_guard_absent", retried["status"])
        self.assertEqual([], retried["runtime_changed_files"])
        self.assertEqual(completed, self.snapshot())
        authority = json.loads(self.authority_path.read_bytes())
        self.assertEqual((1, 3, "clean", None), (authority["authority_revision"], authority["record_revision"], authority["state"], authority["pending"]))

    def test_aborted_cleanup_retains_owner_and_records_not_required(self) -> None:
        self.prepare(aborted=True, handoff=True)
        before = self.snapshot()
        result = self.recover()
        for field in ("state", "index_state", "handoff_state"):
            self.assertEqual("not_required", result["cleanup"][field])
        self.assertEqual("aborted", result["terminal_receipt"]["terminal_outcome"])
        self.assert_only_metadata_changed(before)
        terminal = self.snapshot()
        self.recover()
        self.assertEqual(terminal, self.snapshot())

    def test_delayed_old_cleanup_is_zero_write_with_successor_guard(self) -> None:
        self.prepare()
        for cleanup_present in (False, True):
            with self.subTest(cleanup_present=cleanup_present):
                if cleanup_present:
                    self.write(self.cleanup_path, continuation_transaction.build_terminal_cleanup(self.package, self.receipt, updated_at=self.timestamp))
                successor = dict(self.guard, operation_id="b" * 64, lease_id="successor-lease", generation=8)
                successor["guard_digest"] = continuation_transaction.transaction_guard_digest(successor)
                self.write(self.guard_path, successor)
                before = self.snapshot()
                result = self.recover()
                self.assertEqual("successor_preserved", result["status"])
                self.assertEqual([], result["runtime_changed_files"])
                self.assertEqual(not cleanup_present, result["requires_recovery"])
                self.assertEqual(before, self.snapshot())

    def test_full_guard_cas_rejects_revision_identity_and_timestamp_drift(self) -> None:
        self.prepare()
        for fields in ({"lease_id": "other-lease"}, {"generation": 8}, {"transaction_epoch": "other-epoch"},
                       {"guard_revision": 2, "previous_guard_digest": self.guard["guard_digest"]},
                       {"updated_at": self.retry_timestamp}):
            with self.subTest(fields=fields):
                changed = dict(self.guard, **fields)
                changed["guard_digest"] = continuation_transaction.transaction_guard_digest(changed)
                self.write(self.guard_path, changed)
                before = self.snapshot()
                with self.assertRaises(continuation_transaction.ContinuationCasConflict):
                    self.recover()
                self.assertEqual(before, self.snapshot())

    def test_guard_is_compared_again_at_delete_boundary(self) -> None:
        self.prepare()
        original_cas = continuation_transaction.persist_lookup_authority_cas
        successor = dict(self.guard, operation_id="b" * 64)
        successor["guard_digest"] = continuation_transaction.transaction_guard_digest(successor)

        def inject_after_pending(*args, **kwargs):
            result = original_cas(*args, **kwargs)
            if args[2]["state"] == "publishing":
                self.write(self.guard_path, successor)
            return result

        with patch.object(continuation_transaction, "persist_lookup_authority_cas", side_effect=inject_after_pending):
            with self.assertRaises(continuation_transaction.ContinuationCasConflict):
                self.recover()
        self.assertEqual(successor, json.loads(self.guard_path.read_bytes()))
        before = self.snapshot()
        self.assertEqual("successor_preserved", self.recover()["status"])
        self.assertEqual(before, self.snapshot())

    def test_missing_or_invalid_receipt_never_persists_responsibility_or_clears_guard(self) -> None:
        self.prepare()
        path = self.runtime / continuation_transaction.terminal_receipt_locator(self.operation_id)
        receipt_bytes = path.read_bytes()
        for invalid in (None, b"{invalid", b"{}"):
            with self.subTest(invalid=invalid):
                if invalid is None:
                    path.unlink()
                else:
                    path.write_bytes(invalid)
                before = self.snapshot()
                with self.assertRaises((continuation_transaction.ContinuationCasConflict, continuation_transaction.ContinuationCanonicalJsonError)):
                    self.recover()
                self.assertEqual(before, self.snapshot())
                path.write_bytes(receipt_bytes)

    def test_cleanup_failure_and_wrong_intent_leave_guard_unchanged(self) -> None:
        self.prepare()
        before = self.snapshot()
        with patch.object(continuation_transaction, "publish_immutable_bytes", side_effect=OSError("cleanup write failed")):
            with self.assertRaises(OSError):
                self.recover()
        self.assertEqual(before, self.snapshot())
        for change in ({"terminal_receipt_digest": "f" * 64}, {"owner_context_id": "successor"}, {"generation": 8}):
            with self.subTest(change=change):
                invalid = continuation_transaction.build_terminal_cleanup(self.package, self.receipt, updated_at=self.timestamp)
                invalid.update(change)
                invalid["cleanup_intent_digest"] = continuation_transaction.cleanup_intent_digest(invalid)
                self.write(self.cleanup_path, invalid)
                before = self.snapshot()
                with self.assertRaises(continuation_transaction.ContinuationCanonicalJsonError):
                    self.recover()
                self.assertEqual(before, self.snapshot())

    def test_completed_cleanup_is_not_regressed_on_response_loss(self) -> None:
        self.prepare()
        completed = continuation_transaction.build_terminal_cleanup(self.package, self.receipt, updated_at=self.timestamp)
        completed.update(state="completed", index_state="completed", cleanup_revision=3)
        self.write(self.cleanup_path, completed)
        self.recover()
        self.assertEqual(completed, json.loads(self.cleanup_path.read_bytes()))
        before = self.snapshot()
        self.recover()
        self.assertEqual(before, self.snapshot())

    def test_aborted_exact_terminal_responsibility_is_preserved(self) -> None:
        self.prepare(aborted=True)
        terminal = continuation_transaction.build_terminal_cleanup(self.package, self.receipt, updated_at=self.timestamp)
        terminal.update(state="completed", index_state="completed", cleanup_revision=2)
        self.write(self.cleanup_path, terminal)
        before = self.snapshot()
        self.assertEqual(terminal, self.recover()["cleanup"])
        self.assert_only_metadata_changed(before)

    def test_unlink_failure_retains_delete_pending_and_retries_same_prefix(self) -> None:
        self.prepare()
        original_unlink = Path.unlink

        def deny_unlink(path: Path, *args, **kwargs):
            if path == self.guard_path:
                raise PermissionError("own guard delete denied")
            return original_unlink(path, *args, **kwargs)

        with patch.object(Path, "unlink", new=deny_unlink):
            with self.assertRaises(PermissionError):
                self.recover()
        self.assertEqual(self.guard, json.loads(self.guard_path.read_bytes()))
        self.assertEqual("publishing", json.loads(self.authority_path.read_bytes())["state"])
        responsibility_bytes = self.cleanup_path.read_bytes()
        self.recover()
        self.assertEqual(responsibility_bytes, self.cleanup_path.read_bytes())
        self.assertEqual(1, json.loads(self.authority_path.read_bytes())["authority_revision"])

    def test_response_loss_after_clean_cas_is_read_only_on_retry(self) -> None:
        self.prepare()
        original_cas = continuation_transaction.persist_lookup_authority_cas

        def lose_response(*args, **kwargs):
            result = original_cas(*args, **kwargs)
            if args[2]["state"] == "clean":
                raise OSError("terminal cleanup response lost")
            return result

        with patch.object(continuation_transaction, "persist_lookup_authority_cas", side_effect=lose_response):
            with self.assertRaises(OSError):
                self.recover()
        before = self.snapshot()
        self.assertEqual([], self.recover()["runtime_changed_files"])
        self.assertEqual(before, self.snapshot())

    def test_pending_delete_without_responsibility_and_unrelated_pending_are_zero_write(self) -> None:
        self.prepare()
        before = json.loads(self.authority_path.read_bytes())
        pending = {"operation_id": self.operation_id, "namespace": "guard", "action": "delete",
                   "record_locator": continuation_transaction.TRANSACTION_GUARD_LOCATOR,
                   "expected_record_digest": self.guard["guard_digest"], "new_record_digest": None, "staged_record_locator": None}
        for change in ({}, {"operation_id": "b" * 64}, {"expected_record_digest": "f" * 64}):
            with self.subTest(change=change):
                authority = dict(before, state="publishing", authority_revision=1, record_revision=2, pending=dict(pending, **change))
                authority["record_digest"] = continuation_transaction.lookup_authority_record_digest(authority)
                self.write(self.authority_path, authority)
                snapshot = self.snapshot()
                with self.assertRaises(continuation_transaction.ContinuationLookupIncomplete):
                    self.recover()
                self.assertEqual(snapshot, self.snapshot())

    def test_process_kill_restart_at_responsibility_pending_and_guard_delete(self) -> None:
        child_code = '''
import os, sys
from pathlib import Path
from unittest.mock import patch
from ai_context_framework import continuation_transaction as t
from ai_context_framework.commands import continuation as c
from ai_context_framework.commands import continuation_recovery as r
runtime, operation, stop = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
import json
guard = json.loads((runtime / t.TRANSACTION_GUARD_LOCATOR).read_bytes())
publish, cas, unlink = t.publish_immutable_bytes, t.persist_lookup_authority_cas, Path.unlink
def killed_publish(path, content):
    result = publish(path, content)
    if stop == "responsibility" and path.name == "cleanup.json": os._exit(91)
    return result
def killed_cas(*args, **kwargs):
    result = cas(*args, **kwargs)
    if stop == "pending" and args[2]["state"] == "publishing": os._exit(91)
    return result
def killed_unlink(path, *args, **kwargs):
    result = unlink(path, *args, **kwargs)
    if stop == "delete" and path.name == t.TRANSACTION_GUARD_LOCATOR: os._exit(91)
    return result
with patch.object(t, "publish_immutable_bytes", side_effect=killed_publish), patch.object(t, "persist_lookup_authority_cas", side_effect=killed_cas), patch.object(Path, "unlink", new=killed_unlink):
    with r._initial_guard_recovery_state_lock(c, runtime / "state.lock"):
        t.recover_terminal_own_guard(runtime, operation, guard, updated_at="2026-10-09T01:00:00Z")
'''
        for stop in ("responsibility", "pending", "delete"):
            with self.subTest(stop=stop):
                self.prepare(aborted=True)
                # Reuse the bounded fixture namespace only after the prior round finished.
                self.cleanup_path.unlink(missing_ok=True)
                before = self.snapshot()
                process = subprocess.run([sys.executable, "-c", child_code, str(self.runtime), self.operation_id, stop],
                                         capture_output=True, text=True, timeout=20)
                self.assertEqual(91, process.returncode, process.stderr)
                cleanup_bytes = self.cleanup_path.read_bytes()
                authority = json.loads(self.authority_path.read_bytes())
                self.assertEqual("clean" if stop == "responsibility" else "publishing", authority["state"])
                self.assertEqual(stop != "delete", self.guard_path.exists())
                self.recover()
                self.assertEqual(cleanup_bytes, self.cleanup_path.read_bytes())
                self.assertFalse(self.guard_path.exists())
                self.assertEqual("clean", json.loads(self.authority_path.read_bytes())["state"])
                self.assert_only_metadata_changed(before)
                completed = self.snapshot()
                self.recover()
                self.assertEqual(completed, self.snapshot())
                # A new fixture uses the original lookup epoch/revision, not runtime recovery reset.
                self.authority_path.unlink()

    def reservation_pair(self) -> tuple[Path, dict, dict]:
        reservation = {
            "schema_version": "acf.continuation.reservation.v1",
            **{field: self.package[field] for field in ("reservation_id", "task_instance_id", "client_request_id", "operation_id", "lease_id", "generation")},
            "revision": 1, "state": "operation_owned",
            "reserved_bytes": self.package["storage_reservation_bytes"], "resolution_extra_bytes": 512,
            "created_at": self.timestamp, "updated_at": self.timestamp,
            "gc_state": "none", "gc_manifest": [], "gc_manifest_digest": None,
        }
        reservation["reservation_digest"] = continuation_transaction.canonical_excluding_digest(
            "acf.finalize.reservation.v1", reservation, ("updated_at", "reservation_digest")
        )
        entry = {field: reservation[field] for field in ("reservation_id", "state", "reserved_bytes", "resolution_extra_bytes", "reservation_digest", "operation_id", "client_request_id", "lease_id", "generation")}
        entry["reservation_revision"] = reservation["revision"]
        ledger = {
            "schema_version": "acf.continuation.reservation-ledger.v1",
            "task_instance_id": self.package["task_instance_id"], "ledger_revision": 2,
            "measured_free_bytes": 100000, "measurement_digest": "1" * 64,
            "held_total_bytes": 4608, "entries": [entry], "updated_at": self.timestamp,
            "accounting_state": "clean", "pending_transition": None,
            "measurement_locator": "storage-measurements/measurement-1.json",
        }
        ledger["ledger_digest"] = continuation_transaction.canonical_excluding_digest(
            "acf.finalize.reservation-ledger.v1", ledger, ("updated_at", "ledger_digest")
        )
        reservation_path = self.runtime / "reservations" / "reservation-1.json"
        self.write(reservation_path, reservation)
        self.write(self.runtime / "reservation-ledger.json", ledger)
        return reservation_path, reservation, ledger

    def test_terminal_owned_reservation_stays_fully_charged_after_guard_clear(self) -> None:
        self.prepare(aborted=True)
        reservation_path, reservation, ledger = self.reservation_pair()
        before = self.snapshot()
        self.recover()
        self.assert_only_metadata_changed(before)
        self.assertEqual(reservation, json.loads(reservation_path.read_bytes()))
        self.assertEqual(ledger, json.loads((self.runtime / "reservation-ledger.json").read_bytes()))
        self.assertEqual("operation_owned", reservation["state"])
        self.assertEqual(4608, ledger["held_total_bytes"])

    def test_invalid_future_gc_pair_is_zero_write(self) -> None:
        self.prepare(aborted=True)
        reservation_path, reservation, ledger = self.reservation_pair()
        ledger_path = self.runtime / "reservation-ledger.json"
        for name in ("missing_both", "missing_reservation", "missing_ledger", "undercharged", "wrong_entry_digest", "wrong_owner", "pending_ledger", "early_release"):
            with self.subTest(name=name):
                altered_reservation = json.loads(json.dumps(reservation))
                altered_ledger = json.loads(json.dumps(ledger))
                if name == "undercharged":
                    altered_ledger["held_total_bytes"] -= 1
                elif name == "wrong_entry_digest":
                    altered_ledger["entries"][0]["reservation_digest"] = "f" * 64
                elif name == "wrong_owner":
                    altered_reservation["generation"] = 8
                elif name == "pending_ledger":
                    altered_ledger["accounting_state"] = "publishing"
                elif name == "early_release":
                    altered_reservation["state"] = "released"
                    altered_reservation["gc_state"] = "complete"
                altered_reservation["reservation_digest"] = continuation_transaction.canonical_excluding_digest(
                    "acf.finalize.reservation.v1", altered_reservation, ("updated_at", "reservation_digest")
                )
                altered_ledger["ledger_digest"] = continuation_transaction.canonical_excluding_digest(
                    "acf.finalize.reservation-ledger.v1", altered_ledger, ("updated_at", "ledger_digest")
                )
                self.write(reservation_path, altered_reservation)
                self.write(ledger_path, altered_ledger)
                if name in {"missing_both", "missing_reservation"}:
                    reservation_path.unlink()
                if name in {"missing_both", "missing_ledger"}:
                    ledger_path.unlink()
                before = self.snapshot()
                with self.assertRaises((continuation_transaction.ContinuationLookupIncomplete, continuation_transaction.ContinuationCanonicalJsonError)):
                    self.recover()
                self.assertEqual(before, self.snapshot())

    def test_unreadable_guard_and_incomplete_authority_do_not_mean_absent(self) -> None:
        self.prepare()
        original_read = Path.read_bytes

        def deny_guard(path: Path):
            if path == self.guard_path:
                raise PermissionError("guard read denied")
            return original_read(path)

        before = self.snapshot()
        with patch.object(Path, "read_bytes", new=deny_guard):
            with self.assertRaises(continuation_transaction.ContinuationLookupIncomplete):
                self.recover()
        self.assertEqual(before, self.snapshot())
        self.authority_path.unlink()
        before = self.snapshot()
        with self.assertRaises(continuation_transaction.ContinuationCasConflict):
            self.recover()
        self.assertEqual(before, self.snapshot())

    def test_reconciling_receipt_requires_exact_handoff_identity_before_any_write(self) -> None:
        self.prepare()
        receipt_path = self.runtime / continuation_transaction.terminal_receipt_locator(self.operation_id)
        receipt = dict(self.receipt, domain_outcome="released_to_reconciling")
        receipt["canonical_result_digest"] = continuation_transaction.canonical_result_digest(receipt)
        receipt["receipt_digest"] = continuation_transaction.terminal_receipt_digest(receipt)
        self.write(receipt_path, receipt)
        before = self.snapshot()
        with self.assertRaises(continuation_transaction.ContinuationCanonicalJsonError):
            self.recover()
        self.assertEqual(before, self.snapshot())

    def test_task_lock_timeout_is_state_busy_and_zero_write(self) -> None:
        self.prepare()
        before = self.snapshot()
        @contextmanager
        def busy_lock(path: Path, *, timeout_seconds: float):
            self.assertEqual(self.lock_path, path)
            self.assertEqual(5.0, timeout_seconds)
            raise continuation.ContinuationBusy("held task lock")
            yield

        with patch.object(continuation, "_state_lock", side_effect=busy_lock):
            with self.assertRaises(continuation.ContinuationError) as captured:
                self.recover()
        self.assertEqual("state_busy", captured.exception.code)
        self.assertEqual(before, self.snapshot())

    def test_two_same_receipt_retries_are_serialized_by_one_real_task_lock(self) -> None:
        self.prepare()
        results = []
        failures = []
        barrier = threading.Barrier(2)

        def retry():
            try:
                barrier.wait(timeout=5)
                # The command adapter does exactly this same single lock.
                with continuation_recovery_commands._initial_guard_recovery_state_lock(continuation, self.lock_path):
                    results.append(continuation_transaction.recover_terminal_own_guard(
                        self.runtime, self.operation_id, self.guard, updated_at=self.retry_timestamp
                    ))
            except BaseException as exc:
                failures.append(exc)

        threads = [threading.Thread(target=retry) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertEqual([], failures)
        self.assertEqual(["own_guard_absent", "own_guard_cleared"], sorted(result["status"] for result in results))
        self.assertEqual(1, json.loads(self.authority_path.read_bytes())["authority_revision"])


if __name__ == "__main__":
    unittest.main()
