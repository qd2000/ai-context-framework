from __future__ import annotations

import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

import acf
from ai_context_framework import continuation_coordination, continuation_release_atomic, continuation_rounds
from ai_context_framework.commands import continuation as core
from ai_context_framework.commands import continuation_coordination as coordination_commands
from ai_context_framework.commands import continuation_workspace as workspace_commands


class ExceptionAtomicReleaseExecutorTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.root = Path(self._temporary.name)

    def tearDown(self) -> None:
        self._temporary.cleanup()

    def test_builder_prepares_ordered_after_images_without_writing(self) -> None:
        names = ("state", "rounds", "workspace", "receipt", "coordination", "lease")
        paths = {name: self.root / f"{name}.json" for name in names}
        payload = {"value": "before"}
        plan = continuation_release_atomic.ReleasePlanBuilder(paths).build(
            state=payload,
            round_journal={"round": 1},
            workspace_manifest={"workspace": 1},
            receipt={"receipt": 1},
            coordination_after_image={"coordination": 1},
        )
        payload["value"] = "later"
        self.assertEqual([paths[name] for name in names], [mutation.path for mutation in plan])
        self.assertEqual("before", json.loads(plan[0].after_image)["value"])
        self.assertIsNone(plan[-1].after_image)
        self.assertTrue(all(not path.exists() for path in paths.values()))

    def test_builder_rejects_invalid_late_image_and_aliased_target_before_any_write(self) -> None:
        names = ("state", "rounds", "workspace", "receipt", "coordination", "lease")
        paths = {name: self.root / f"{name}.json" for name in names}
        builder = continuation_release_atomic.ReleasePlanBuilder(paths)
        with self.assertRaises(TypeError):
            builder.build(state={"valid": True}, receipt={"invalid": object()})
        paths["lease"] = paths["receipt"]
        with self.assertRaises(ValueError):
            continuation_release_atomic.ReleasePlanBuilder(paths).build(
                state={"valid": True}, receipt={"valid": True}
            )
        self.assertFalse(any(self.root.iterdir()))

    def test_commit_failure_restores_exact_before_images_for_all_attempted_targets(self) -> None:
        names = (
            "state.json",
            "rounds.json",
            "workspace.json",
            "last_run.json",
            "coordination.json",
            "lease.json",
        )
        for failed_name in names:
            with self.subTest(target=failed_name):
                target_root = self.root / failed_name
                target_root.mkdir()
                paths = {name: target_root / name for name in names}
                paths["state.json"].write_bytes(b"state before\r\n")
                paths["workspace.json"].write_bytes(b"workspace before\x00")
                paths["coordination.json"].write_bytes(b"coordination before\n")
                paths["lease.json"].write_bytes(b"lease before\n")
                before = {
                    name: path.read_bytes() if path.exists() else None
                    for name, path in paths.items()
                }
                failed = False

                def write_bytes(path: Path, content: bytes) -> None:
                    nonlocal failed
                    continuation_release_atomic._atomic_write_bytes(path, content)
                    if path == paths[failed_name] and not failed:
                        failed = True
                        raise OSError("injected release write failure")

                def unlink_path(path: Path, *, missing_ok: bool) -> None:
                    nonlocal failed
                    continuation_release_atomic._unlink_path(path, missing_ok=missing_ok)
                    if path == paths[failed_name] and not failed:
                        failed = True
                        raise OSError("injected release delete failure")

                mutations = [
                    continuation_release_atomic.json_mutation(paths[name], {"after": name})
                    for name in names[:-1]
                ]
                mutations.append(continuation_release_atomic.delete_mutation(paths["lease.json"]))
                executor = continuation_release_atomic.ExceptionAtomicReleaseExecutor(
                    write_bytes=write_bytes,
                    unlink_path=unlink_path,
                )
                with self.assertRaises(continuation_release_atomic.ReleaseCommitError):
                    executor.execute(mutations)

                self.assertTrue(failed, f"failure injection did not reach {failed_name}")
                self.assertEqual(
                    before,
                    {
                        name: path.read_bytes() if path.exists() else None
                        for name, path in paths.items()
                    },
                )

    def test_rollback_failure_reports_exact_path_and_continues_restoring_other_targets(self) -> None:
        first = self.root / "state.json"
        second = self.root / "rounds.json"
        first.write_bytes(b"before state")
        second.write_bytes(b"before rounds")

        def write_bytes(path: Path, content: bytes) -> None:
            if path == second and content == b"before rounds":
                raise OSError("injected rollback failure")
            continuation_release_atomic._atomic_write_bytes(path, content)
            if path == second and content == b"after rounds":
                raise OSError("injected commit failure")

        executor = continuation_release_atomic.ExceptionAtomicReleaseExecutor(write_bytes=write_bytes)
        mutations = [
            continuation_release_atomic.ReleaseMutation(first, b"after state"),
            continuation_release_atomic.ReleaseMutation(second, b"after rounds"),
        ]
        with self.assertRaises(continuation_release_atomic.ReleaseRollbackError) as caught:
            executor.execute(mutations)

        self.assertEqual((str(second),), caught.exception.failed_paths)
        self.assertEqual(b"before state", first.read_bytes())
        self.assertEqual(b"after rounds", second.read_bytes())

    def test_each_canonical_rollback_point_reports_failure_and_restores_the_rest(self) -> None:
        names = (
            "state.json",
            "rounds.json",
            "workspace.json",
            "last_run.json",
            "coordination.json",
            "lease.json",
        )
        before_images = {
            "state.json": b"state before\r\n",
            "rounds.json": b"rounds before\n",
            "workspace.json": None,
            "last_run.json": None,
            "coordination.json": b"coordination before\n",
            "lease.json": b"lease before\n",
        }

        for rollback_name in names:
            with self.subTest(target=rollback_name):
                target_root = self.root / f"rollback-{rollback_name}"
                target_root.mkdir()
                paths = {name: target_root / name for name in names}
                for name, content in before_images.items():
                    if content is not None:
                        paths[name].write_bytes(content)

                commit_failed = False

                def write_bytes(path: Path, content: bytes) -> None:
                    if commit_failed and path == paths[rollback_name]:
                        raise OSError("injected rollback write failure")
                    continuation_release_atomic._atomic_write_bytes(path, content)

                def unlink_path(path: Path, *, missing_ok: bool) -> None:
                    nonlocal commit_failed
                    if commit_failed and missing_ok and path == paths[rollback_name]:
                        raise OSError("injected rollback unlink failure")
                    continuation_release_atomic._unlink_path(path, missing_ok=missing_ok)
                    if path == paths["lease.json"] and not missing_ok and not commit_failed:
                        commit_failed = True
                        raise OSError("injected final commit failure")

                mutations = [
                    continuation_release_atomic.json_mutation(paths[name], {"after": name})
                    for name in names[:-1]
                ]
                mutations.append(continuation_release_atomic.delete_mutation(paths["lease.json"]))
                executor = continuation_release_atomic.ExceptionAtomicReleaseExecutor(
                    write_bytes=write_bytes,
                    unlink_path=unlink_path,
                )

                with self.assertRaises(continuation_release_atomic.ReleaseRollbackError) as caught:
                    executor.execute(mutations)

                self.assertEqual((str(paths[rollback_name]),), caught.exception.failed_paths)
                for name, path in paths.items():
                    actual = path.read_bytes() if path.exists() else None
                    if name == rollback_name:
                        self.assertNotEqual(before_images[name], actual)
                    else:
                        self.assertEqual(before_images[name], actual)

    def test_snapshot_failure_performs_no_mutation(self) -> None:
        first = self.root / "state.json"
        invalid_target = self.root / "rounds.json"
        first.write_bytes(b"before")
        invalid_target.mkdir()
        writes: list[Path] = []

        def write_bytes(path: Path, content: bytes) -> None:
            writes.append(path)
            continuation_release_atomic._atomic_write_bytes(path, content)

        executor = continuation_release_atomic.ExceptionAtomicReleaseExecutor(write_bytes=write_bytes)
        with self.assertRaises(continuation_release_atomic.ReleaseSnapshotError) as caught:
            executor.execute(
                [
                    continuation_release_atomic.ReleaseMutation(first, b"after"),
                    continuation_release_atomic.ReleaseMutation(invalid_target, b"after"),
                ]
            )

        self.assertEqual(invalid_target, caught.exception.path)
        self.assertEqual([], writes)
        self.assertEqual(b"before", first.read_bytes())

    def test_snapshot_rejects_symlink_target_before_any_mutation(self) -> None:
        first = self.root / "state.json"
        linked = self.root / "rounds.json"
        first.write_bytes(b"before state")
        linked.write_bytes(b"before linked")
        writes: list[Path] = []

        def write_bytes(path: Path, content: bytes) -> None:
            writes.append(path)
            continuation_release_atomic._atomic_write_bytes(path, content)

        path_type = type(first)
        real_is_symlink = path_type.is_symlink

        def is_symlink(path: Path) -> bool:
            if path == linked:
                return True
            return real_is_symlink(path)

        executor = continuation_release_atomic.ExceptionAtomicReleaseExecutor(write_bytes=write_bytes)
        with patch.object(path_type, "is_symlink", autospec=True, side_effect=is_symlink):
            with self.assertRaises(continuation_release_atomic.ReleaseSnapshotError) as caught:
                executor.execute(
                    [
                        continuation_release_atomic.ReleaseMutation(first, b"after state"),
                        continuation_release_atomic.ReleaseMutation(linked, b"after linked"),
                    ]
                )

        self.assertEqual(linked, caught.exception.path)
        self.assertEqual([], writes)
        self.assertEqual(b"before state", first.read_bytes())
        self.assertEqual(b"before linked", linked.read_bytes())

    def test_snapshot_rejects_broken_symlink_before_read(self) -> None:
        broken = self.root / "lease.json"
        reads: list[Path] = []

        def read_bytes(path: Path) -> bytes:
            reads.append(path)
            return path.read_bytes()

        path_type = type(broken)
        with patch.object(path_type, "is_symlink", autospec=True, return_value=True):
            executor = continuation_release_atomic.ExceptionAtomicReleaseExecutor(read_bytes=read_bytes)
            with self.assertRaises(continuation_release_atomic.ReleaseSnapshotError) as caught:
                executor.execute([continuation_release_atomic.delete_mutation(broken)])

        self.assertEqual(broken, caught.exception.path)
        self.assertEqual([], reads)

    def test_snapshot_rejects_real_symlink_ancestor_before_any_mutation(self) -> None:
        safe = self.root / "state.json"
        real_dir = self.root / "real"
        linked_dir = self.root / "linked"
        redirected = real_dir / "rounds.json"
        safe.write_bytes(b"before state")
        real_dir.mkdir()
        redirected.write_bytes(b"before redirected")
        try:
            linked_dir.symlink_to(real_dir, target_is_directory=True)
        except OSError as exc:
            self.skipTest(f"directory symlink unavailable: {exc}")

        writes: list[Path] = []

        def write_bytes(path: Path, content: bytes) -> None:
            writes.append(path)
            continuation_release_atomic._atomic_write_bytes(path, content)

        executor = continuation_release_atomic.ExceptionAtomicReleaseExecutor(write_bytes=write_bytes)
        with self.assertRaises(continuation_release_atomic.ReleaseSnapshotError) as caught:
            executor.execute(
                [
                    continuation_release_atomic.ReleaseMutation(safe, b"after state"),
                    continuation_release_atomic.ReleaseMutation(linked_dir / "rounds.json", b"after redirected"),
                ]
            )

        self.assertEqual(linked_dir / "rounds.json", caught.exception.path)
        self.assertEqual([], writes)
        self.assertEqual(b"before state", safe.read_bytes())
        self.assertEqual(b"before redirected", redirected.read_bytes())

    @unittest.skipUnless(os.name == "nt", "Windows junction semantics")
    def test_snapshot_rejects_windows_junction_ancestor_before_any_mutation(self) -> None:
        safe = self.root / "state.json"
        real_dir = self.root / "junction-target"
        junction_dir = self.root / "junction"
        redirected = real_dir / "rounds.json"
        safe.write_bytes(b"before state")
        real_dir.mkdir()
        redirected.write_bytes(b"before redirected")
        completed = subprocess.run(
            ["cmd.exe", "/d", "/c", "mklink", "/J", str(junction_dir), str(real_dir)],
            capture_output=True,
            text=True,
            check=False,
        )
        if completed.returncode != 0:
            self.skipTest(f"junction creation unavailable: {completed.stderr or completed.stdout}")

        try:
            writes: list[Path] = []

            def write_bytes(path: Path, content: bytes) -> None:
                writes.append(path)
                continuation_release_atomic._atomic_write_bytes(path, content)

            executor = continuation_release_atomic.ExceptionAtomicReleaseExecutor(write_bytes=write_bytes)
            with self.assertRaises(continuation_release_atomic.ReleaseSnapshotError) as caught:
                executor.execute(
                    [
                        continuation_release_atomic.ReleaseMutation(safe, b"after state"),
                        continuation_release_atomic.ReleaseMutation(
                            junction_dir / "rounds.json", b"after redirected"
                        ),
                    ]
                )

            self.assertEqual(junction_dir / "rounds.json", caught.exception.path)
            self.assertEqual([], writes)
            self.assertEqual(b"before state", safe.read_bytes())
            self.assertEqual(b"before redirected", redirected.read_bytes())
        finally:
            if junction_dir.exists():
                junction_dir.rmdir()

    def test_commit_readback_failures_restore_before_images(self) -> None:
        for fault in ("wrong_write", "silent_delete", "write_read_error", "delete_read_error"):
            with self.subTest(fault=fault):
                first = self.root / "state.json"
                lease = self.root / "lease.json"
                first.write_bytes(b"before state")
                lease.write_bytes(b"before lease")
                fired = False

                def write_bytes(path: Path, content: bytes) -> None:
                    nonlocal fired
                    if fault == "wrong_write" and not fired:
                        fired = True
                        content = b"silently wrong"
                    continuation_release_atomic._atomic_write_bytes(path, content)

                def unlink_path(path: Path, *, missing_ok: bool) -> None:
                    nonlocal fired
                    if fault == "silent_delete" and not missing_ok:
                        fired = True
                        return
                    continuation_release_atomic._unlink_path(path, missing_ok=missing_ok)

                def read_bytes(path: Path) -> bytes:
                    nonlocal fired
                    if not fired and (
                        (fault == "write_read_error" and path == first and path.read_bytes() == b"after state")
                        or (fault == "delete_read_error" and path == lease and not path.exists())
                    ):
                        fired = True
                        raise PermissionError("injected commit readback failure")
                    return path.read_bytes()

                executor = continuation_release_atomic.ExceptionAtomicReleaseExecutor(
                    write_bytes=write_bytes, unlink_path=unlink_path, read_bytes=read_bytes,
                )
                with self.assertRaises(continuation_release_atomic.ReleaseCommitError) as caught:
                    executor.execute([
                        continuation_release_atomic.ReleaseMutation(first, b"after state"),
                        continuation_release_atomic.delete_mutation(lease),
                    ])
                self.assertTrue(fired)
                self.assertEqual(lease if "delete" in fault else first, caught.exception.path)
                self.assertEqual(b"before state", first.read_bytes())
                self.assertEqual(b"before lease", lease.read_bytes())

    def test_rollback_readback_failures_report_all_paths_and_restore_other_targets(self) -> None:
        for fault in ("wrong_write", "silent_delete", "read_error", "delete_read_error", "multiple"):
            with self.subTest(fault=fault):
                first = self.root / "state.json"
                created = self.root / "last_run.json"
                lease = self.root / "lease.json"
                first.write_bytes(b"before state")
                created.unlink(missing_ok=True)
                lease.write_bytes(b"before lease")
                rolling_back = False

                def write_bytes(path: Path, content: bytes) -> None:
                    if rolling_back and path == lease and fault in {"wrong_write", "multiple"}:
                        content = b"wrong restored lease"
                    continuation_release_atomic._atomic_write_bytes(path, content)

                def unlink_path(path: Path, *, missing_ok: bool) -> None:
                    nonlocal rolling_back
                    if rolling_back and path == created and fault in {"silent_delete", "multiple"}:
                        return
                    continuation_release_atomic._unlink_path(path, missing_ok=missing_ok)
                    if path == lease and not missing_ok:
                        rolling_back = True
                        raise OSError("injected failure after lease deletion")

                def read_bytes(path: Path) -> bytes:
                    if rolling_back and path == lease and fault == "read_error":
                        raise PermissionError("injected rollback readback failure")
                    if rolling_back and path == created and fault == "delete_read_error":
                        raise PermissionError("injected rollback deletion readback failure")
                    return path.read_bytes()

                executor = continuation_release_atomic.ExceptionAtomicReleaseExecutor(
                    write_bytes=write_bytes, unlink_path=unlink_path, read_bytes=read_bytes,
                )
                with self.assertRaises(continuation_release_atomic.ReleaseRollbackError) as caught:
                    executor.execute([
                        continuation_release_atomic.ReleaseMutation(first, b"after state"),
                        continuation_release_atomic.ReleaseMutation(created, b"new receipt"),
                        continuation_release_atomic.delete_mutation(lease),
                    ])
                expected = [created] if fault in {"silent_delete", "delete_read_error"} else [lease]
                if fault == "multiple":
                    expected.append(created)
                self.assertEqual(lease, caught.exception.path)
                self.assertEqual(tuple(map(str, expected)), caught.exception.failed_paths)
                self.assertEqual(b"before state", first.read_bytes())
                self.assertEqual(fault in {"silent_delete", "multiple"}, created.exists())
                if fault in {"silent_delete", "read_error", "delete_read_error"}:
                    self.assertEqual(b"before lease", lease.read_bytes())

    def test_release_coordination_plan_returns_after_image_without_persisting_it(self) -> None:
        task_id = "WS-atomic"
        base = datetime(2026, 9, 30, 10, 0, tzinfo=timezone.utc)
        opened_at = base.isoformat()
        release_at = (base + timedelta(minutes=2)).isoformat()
        path = self.root / "coordination.json"
        state = continuation_coordination.new_state(task_id=task_id, now=opened_at)
        state, attempt = continuation_coordination.register_attempt(
            state,
            task_id=task_id,
            runner_id="contender",
            objective_summary="Wait for the current owner.",
            observed_owner_generation=4,
            now=opened_at,
        )
        state, _, _ = continuation_coordination.open_or_join_challenge(
            state,
            task_id=task_id,
            attempt_id=attempt["attempt_id"],
            owner_generation=4,
            deadline_at=(base + timedelta(minutes=1)).isoformat(),
            now=opened_at,
        )
        path.write_bytes(continuation_release_atomic.json_after_image(state))
        before = path.read_bytes()
        paths = {"coordination": path}

        after, resolution = coordination_commands.plan_owner_release(
            paths,
            {"task_id": task_id},
            {
                "generation": 4,
                "lease_id": "10000000-0000-4000-8000-000000000004",
                "runner_id": "owner",
            },
            now=release_at,
        )

        self.assertIsNotNone(after)
        self.assertEqual("resolved", after["challenges"][0]["status"])
        self.assertEqual("owner_released", resolution["resolution"])
        self.assertEqual(before, path.read_bytes())

        persisted_resolution = coordination_commands.record_owner_release(
            paths,
            {"task_id": task_id},
            {"generation": 4, "lease_id": "10000000-0000-4000-8000-000000000004", "runner_id": "owner"},
            now=release_at,
        )
        self.assertEqual(resolution, persisted_resolution)
        self.assertEqual(after, json.loads(path.read_text(encoding="utf-8")))
        self.assertIn("record_owner_release", coordination_commands.__all__)

    def test_coordination_legacy_and_no_change_release_do_not_create_a_file(self) -> None:
        path = self.root / "coordination.json"
        for generation in (None, True, 0, -1, "4", 4):
            with self.subTest(generation=generation):
                lease = {"generation": generation, "lease_id": "10000000-0000-4000-8000-000000000004", "runner_id": "owner"}
                args = ({"coordination": path}, {"task_id": "WS-atomic"}, lease)
                self.assertEqual((None, None), coordination_commands.plan_owner_release(
                    *args, now="2026-09-30T10:00:00Z",
                ))
                self.assertIsNone(coordination_commands.record_owner_release(
                    *args, now="2026-09-30T10:00:00Z",
                ))
                self.assertFalse(path.exists())

    def test_coordination_timeout_only_plan_is_pure_and_legacy_wrapper_persists(self) -> None:
        task_id = "WS-atomic"
        now = "2026-09-30T10:00:00Z"
        state = continuation_coordination.new_state(task_id=task_id, now=now)
        state, attempt = continuation_coordination.register_attempt(
            state, task_id=task_id, runner_id="contender", objective_summary="Wait.",
            observed_owner_generation=4, now=now,
        )
        state, _, _ = continuation_coordination.open_or_join_challenge(
            state, task_id=task_id, attempt_id=attempt["attempt_id"], owner_generation=4,
            deadline_at="2026-09-30T10:01:00Z", now=now,
        )
        path = self.root / "coordination.json"
        path.write_bytes(continuation_release_atomic.json_after_image(state))
        before = path.read_bytes()
        args = (
            {"coordination": path}, {"task_id": task_id},
            {"generation": 5, "lease_id": "10000000-0000-4000-8000-000000000005", "runner_id": "owner"},
        )
        after, resolved = coordination_commands.plan_owner_release(*args, now="2026-09-30T10:02:00Z")
        self.assertIsNone(resolved)
        self.assertEqual("timed_out", after["challenges"][0]["status"])
        self.assertEqual(before, path.read_bytes())
        self.assertIsNone(coordination_commands.record_owner_release(*args, now="2026-09-30T10:02:00Z"))
        self.assertEqual(after, json.loads(path.read_text(encoding="utf-8")))

        # The compatibility wrapper historically persists timeouts even when
        # the subsequent resolution fails; pure planning must never do that.
        path.write_bytes(before)
        error = continuation_coordination.ContinuationCoordinationError("injected resolution failure")
        with patch.object(continuation_coordination, "resolve_owner_release", side_effect=error):
            with self.assertRaises(core.ContinuationError):
                coordination_commands.plan_owner_release(*args, now="2026-09-30T10:02:00Z")
            self.assertEqual(before, path.read_bytes())
            with self.assertRaises(core.ContinuationError):
                coordination_commands.record_owner_release(*args, now="2026-09-30T10:02:00Z")
            self.assertEqual(after, json.loads(path.read_text(encoding="utf-8")))


class ContinuationReleaseFaultInjectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._home = tempfile.TemporaryDirectory()
        self._repo = tempfile.TemporaryDirectory()
        self.previous_home = os.environ.get("ACF_HOME")
        os.environ["ACF_HOME"] = self._home.name
        self.root = Path(self._repo.name).resolve()
        self._git("init", "-b", "main")
        self._git("config", "user.name", "ACF Release Test")
        self._git("config", "user.email", "acf-release@example.invalid")
        (self.root / "README.md").write_text("release test\n", encoding="utf-8")
        self._git("add", "README.md")
        self._git("commit", "-m", "test: initialize release fixture")
        _, initialized, _ = self._run_json(
            [
                "continuation",
                "init",
                str(self.root),
                "--task-id",
                "WS901",
                "--title",
                "Atomic release test",
                "--objective",
                "Test exception-atomic release writes.",
                "--next-action",
                "Release the current round.",
                "--plan-ref",
                "README.md",
            ]
        )
        self.state_dir = Path(str(initialized["state_dir"]))
        _, self.claim, _ = self._run_json(
            [
                "continuation",
                "claim",
                str(self.root),
                "--task-id",
                "WS901",
                "--runner-id",
                "runner-owner",
            ]
        )
        _, attempt, _ = self._run_json(
            [
                "continuation",
                "coordination",
                "attempt",
                str(self.root),
                "--task-id",
                "WS901",
                "--runner-id",
                "runner-contender",
                "--objective-summary",
                "Wait for the owner release.",
                "--deadline-minutes",
                "1",
            ]
        )
        _, challenge, _ = self._run_json(
            [
                "continuation",
                "coordination",
                "challenge",
                str(self.root),
                "--task-id",
                "WS901",
                "--attempt-id",
                str(attempt["attempt"]["attempt_id"]),
                "--deadline-minutes",
                "1",
            ]
        )
        self.assertEqual("challenge_opened", challenge["status"])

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

    def _run_json(self, args: list[str]) -> tuple[int, dict[str, object], str]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = acf.main([*args, "--json"])
        raw = stdout.getvalue().strip()
        self.assertTrue(raw, stderr.getvalue())
        return code, json.loads(raw), stderr.getvalue()

    def _run_text(self, args: list[str]) -> tuple[int, str, str]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = acf.main(args)
        return code, stdout.getvalue(), stderr.getvalue()

    def _release_args(self) -> list[str]:
        owner_context = self.claim["owner_context"]
        self.assertIsInstance(owner_context, dict)
        return [
            "continuation",
            "release",
            str(self.root),
            "--task-id",
            "WS901",
            "--owner-file",
            str(owner_context["handle"]),
        ]

    @staticmethod
    def _snapshot(paths: list[Path]) -> dict[Path, bytes | None]:
        return {path: path.read_bytes() if path.exists() else None for path in paths}

    def test_each_canonical_release_mutation_rolls_back_byte_for_byte(self) -> None:
        canonical_paths = [
            self.state_dir / "state.json",
            self.state_dir / "rounds.json",
            self.state_dir / "workspace.json",
            self.state_dir / "last_run.json",
            self.state_dir / "coordination.json",
            self.state_dir / "lease.json",
        ]
        before = self._snapshot(canonical_paths)
        owner_handle = Path(str(self.claim["owner_context"]["handle"]))

        target_names = (
            "state.json",
            "rounds.json",
            "workspace.json",
            "last_run.json",
            "coordination.json",
            "lease.json",
        )
        for target_name in target_names:
            with self.subTest(target=target_name):
                target = self.state_dir / target_name
                injected = False
                if target_name == "lease.json":
                    original_unlink = continuation_release_atomic._unlink_path

                    def unlink_path(path: Path, *, missing_ok: bool) -> None:
                        nonlocal injected
                        original_unlink(path, missing_ok=missing_ok)
                        if path == target and not injected:
                            injected = True
                            raise OSError("injected lease unlink failure")

                    patcher = patch.object(continuation_release_atomic, "_unlink_path", unlink_path)
                else:
                    original_writer = continuation_release_atomic._atomic_write_bytes

                    def write_bytes(path: Path, content: bytes) -> None:
                        nonlocal injected
                        original_writer(path, content)
                        if path == target and not injected:
                            injected = True
                            raise OSError("injected canonical write failure")

                    patcher = patch.object(continuation_release_atomic, "_atomic_write_bytes", write_bytes)

                with patcher:
                    code, payload, stderr = self._run_json(self._release_args())

                self.assertEqual(5, code, f"{stderr}\n{payload}")
                self.assertEqual("continuation_release_commit_failed", payload["error_code"])
                self.assertFalse(payload["ok"])
                self.assertEqual(str(target), payload["details"]["failed_path"])
                self.assertTrue(payload["details"]["rollback_succeeded"])
                self.assertEqual("OSError", payload["details"]["cause_type"])
                self.assertTrue(injected, f"release plan did not mutate {target_name}")
                self.assertEqual(before, self._snapshot(canonical_paths))
                self.assertTrue(owner_handle.is_file())

    def _canonical_paths(self) -> list[Path]:
        return [self.state_dir / name for name in (
            "state.json", "rounds.json", "workspace.json", "last_run.json", "coordination.json", "lease.json",
        )]

    def test_cli_snapshot_failure_reports_path_without_writes_or_cleanup(self) -> None:
        before = self._snapshot(self._canonical_paths())
        target = self.state_dir / "coordination.json"

        def read_bytes(path: Path) -> bytes:
            if path == target:
                raise PermissionError("injected snapshot failure")
            return path.read_bytes()

        writer = Mock(side_effect=continuation_release_atomic._atomic_write_bytes)
        unlinker = Mock(side_effect=continuation_release_atomic._unlink_path)
        executor = continuation_release_atomic.ExceptionAtomicReleaseExecutor(
            read_bytes=read_bytes, write_bytes=writer, unlink_path=unlinker,
        )
        with patch.object(continuation_release_atomic, "ExceptionAtomicReleaseExecutor", return_value=executor), patch.object(
            workspace_commands.continuation_owner_context, "revoke_owner_context",
        ) as cleanup:
            code, payload, stderr = self._run_json(self._release_args())

        self.assertEqual(5, code, f"{stderr}\n{payload}")
        self.assertFalse(payload["ok"])
        self.assertEqual("continuation_release_snapshot_failed", payload["error_code"])
        self.assertEqual(str(target), payload["details"]["failed_path"])
        self.assertNotIn("rollback_succeeded", payload["details"])
        writer.assert_not_called()
        unlinker.assert_not_called()
        cleanup.assert_not_called()
        self.assertEqual(before, self._snapshot(self._canonical_paths()))
        self.assertTrue(Path(str(self.claim["owner_context"]["handle"])).is_file())

    def test_cli_lease_restore_failure_reports_exact_paths_and_audit_actions(self) -> None:
        before = self._snapshot(self._canonical_paths())
        lease = self.state_dir / "lease.json"
        rolling_back = False
        original_writer = continuation_release_atomic._atomic_write_bytes
        original_unlink = continuation_release_atomic._unlink_path

        def write_bytes(path: Path, content: bytes) -> None:
            if rolling_back and path == lease:
                raise OSError("injected lease restore failure")
            original_writer(path, content)

        def unlink_path(path: Path, *, missing_ok: bool) -> None:
            nonlocal rolling_back
            original_unlink(path, missing_ok=missing_ok)
            if path == lease and not missing_ok:
                rolling_back = True
                raise OSError("injected failure after deleting lease")

        with patch.object(continuation_release_atomic, "_atomic_write_bytes", write_bytes), patch.object(
            continuation_release_atomic, "_unlink_path", unlink_path,
        ), patch.object(workspace_commands.continuation_owner_context, "revoke_owner_context") as cleanup:
            code, payload, stderr = self._run_json(self._release_args())

        self.assertEqual(5, code, f"{stderr}\n{payload}")
        self.assertFalse(payload["ok"])
        self.assertEqual("continuation_release_rollback_failed", payload["error_code"])
        self.assertEqual(str(lease), payload["details"]["failed_path"])
        self.assertEqual([str(lease)], payload["details"]["rollback_failed_paths"])
        self.assertNotIn("rollback_succeeded", payload["details"])
        self.assertEqual([
            "Stop automatic business writes and preserve the continuation state.",
            "Run a fresh audit of the reported paths before any retry.",
        ], payload["next_actions"])
        cleanup.assert_not_called()
        self.assertFalse(lease.exists())
        for path, content in before.items():
            if path != lease:
                self.assertEqual(content, self._snapshot([path])[path])
        self.assertTrue(Path(str(self.claim["owner_context"]["handle"])).is_file())

    def test_cli_lease_restore_failure_text_reports_exact_path_and_audit_guidance(self) -> None:
        lease = self.state_dir / "lease.json"
        rolling_back = False
        original_writer = continuation_release_atomic._atomic_write_bytes
        original_unlink = continuation_release_atomic._unlink_path

        def write_bytes(path: Path, content: bytes) -> None:
            if rolling_back and path == lease:
                raise OSError("injected lease restore failure")
            original_writer(path, content)

        def unlink_path(path: Path, *, missing_ok: bool) -> None:
            nonlocal rolling_back
            original_unlink(path, missing_ok=missing_ok)
            if path == lease and not missing_ok:
                rolling_back = True
                raise OSError("injected failure after deleting lease")

        with patch.object(continuation_release_atomic, "_atomic_write_bytes", write_bytes), patch.object(
            continuation_release_atomic, "_unlink_path", unlink_path,
        ), patch.object(workspace_commands.continuation_owner_context, "revoke_owner_context") as cleanup:
            code, stdout, stderr = self._run_text(self._release_args())

        self.assertEqual(5, code, stderr)
        self.assertIn(str(lease), stdout)
        self.assertIn("Preserve the continuation state", stdout)
        self.assertIn("audit the reported paths before retrying", stdout)
        cleanup.assert_not_called()
        self.assertFalse(lease.exists())

    def test_release_workspace_conflict_commits_reconciling_outcome(self) -> None:
        owned = self.root / "owned.txt"
        owned.write_text("recorded task WIP\n", encoding="utf-8")
        path = self.state_dir / "workspace.json"
        manifest = json.loads(path.read_text(encoding="utf-8"))
        manifest["task_owned"] = workspace_commands.workspace_current_snapshot(self.root)["entries"]
        path.write_bytes(continuation_release_atomic.json_after_image(manifest))
        owned.write_text("changed without write intent\n", encoding="utf-8")
        code, payload, stderr = self._run_json(self._release_args())
        self.assertEqual(2, code, f"{stderr}\n{payload}")
        self.assertFalse(payload["ok"])
        self.assertEqual("released_to_reconciling", payload["status"])
        self.assertEqual("reconciling", payload["state"]["status"])
        self.assertEqual("reconciling", payload["round"]["phase"])
        self.assertEqual("released_to_reconciling", payload["receipt"]["outcome"])
        self.assertTrue(payload["workspace"]["has_conflicts"])
        self.assertFalse((self.state_dir / "lease.json").exists())
        self.assertFalse(Path(str(self.claim["owner_context"]["handle"])).exists())
        for name, expected in (("state.json", payload["state"]), ("last_run.json", payload["receipt"])):
            self.assertEqual(expected, json.loads((self.state_dir / name).read_text(encoding="utf-8")))

    def test_release_missing_workspace_provenance_commits_reconciling_outcome(self) -> None:
        (self.state_dir / "workspace.json").unlink()
        (self.root / "unattributed.txt").write_text("unattributed WIP\n", encoding="utf-8")
        code, payload, stderr = self._run_json(self._release_args())
        self.assertEqual(2, code, f"{stderr}\n{payload}")
        self.assertEqual("released_to_reconciling", payload["status"])
        self.assertEqual("reconciling", payload["round"]["phase"])
        self.assertIn("workspace_provenance_missing", payload["state"]["verification"][-1])
        self.assertFalse((self.state_dir / "workspace.json").exists())
        self.assertFalse((self.state_dir / "lease.json").exists())

    def test_release_compacts_rolling_lists_and_preserves_round_history_at_capacity(self) -> None:
        state_path = self.state_dir / "state.json"
        state = json.loads(state_path.read_text(encoding="utf-8"))
        for field in core.ROLLING_LIST_FIELDS:
            state[field] = [f"{field}:{index}" for index in range(core.MAX_LIST_ITEMS + 2)]
        state_path.write_bytes(continuation_release_atomic.json_after_image(state))
        journal_path = self.state_dir / "rounds.json"
        original = json.loads(journal_path.read_text(encoding="utf-8"))
        current = original["rounds"][0]
        rounds = []
        for generation in range(1, continuation_rounds.MAX_ROUNDS):
            record = dict(current)
            record.update(generation=generation, lease_id=f"lease-history-{generation}", phase="released", ended_at=record["updated_at"])
            rounds.append(record)
        generation = continuation_rounds.MAX_ROUNDS
        current["generation"] = generation
        original["rounds"] = [*rounds, current]
        journal_path.write_bytes(continuation_release_atomic.json_after_image(original))
        lease_path = self.state_dir / "lease.json"
        lease = json.loads(lease_path.read_text(encoding="utf-8"))
        lease["generation"] = generation
        lease_path.write_bytes(continuation_release_atomic.json_after_image(lease))
        # Rebind the fixture's capability to the new fenced generation.
        handle = Path(str(self.claim["owner_context"]["handle"]))
        capability = json.loads(handle.read_text(encoding="utf-8"))
        capability["generation"] = generation
        handle.write_bytes(continuation_release_atomic.json_after_image(capability))

        code, payload, stderr = self._run_json([*self._release_args(), "--verification", "new release verification"])
        self.assertEqual(0, code, f"{stderr}\n{payload}")
        for field in core.ROLLING_LIST_FIELDS:
            expected = state[field][-core.MAX_LIST_ITEMS:]
            if field == "verification":
                expected = [*expected[1:], "new release verification"]
            self.assertEqual(expected, payload["state"][field])
        persisted = json.loads(journal_path.read_text(encoding="utf-8"))
        self.assertEqual(rounds, persisted["rounds"][:-1])
        self.assertEqual(continuation_rounds.MAX_ROUNDS, len(persisted["rounds"]))
        self.assertEqual("released", persisted["rounds"][-1]["phase"])
        self.assertEqual(generation, payload["receipt"]["generation"])

    def test_release_semantic_list_overflow_fails_before_canonical_writes(self) -> None:
        state_path = self.state_dir / "state.json"
        state = json.loads(state_path.read_text(encoding="utf-8"))
        state["constraints"] = [f"constraint:{index}" for index in range(core.MAX_LIST_ITEMS + 1)]
        state_path.write_bytes(continuation_release_atomic.json_after_image(state))
        before = self._snapshot(self._canonical_paths())
        code, payload, _ = self._run_json(self._release_args())
        self.assertEqual(2, code)
        self.assertEqual("state_invalid", payload["error_code"])
        self.assertEqual(before, self._snapshot(self._canonical_paths()))
        self.assertTrue(Path(str(self.claim["owner_context"]["handle"])).is_file())

    def test_release_missing_fenced_round_fails_before_canonical_writes(self) -> None:
        (self.state_dir / "rounds.json").unlink()
        before = self._snapshot(self._canonical_paths())
        with patch.object(continuation_release_atomic, "ExceptionAtomicReleaseExecutor") as executor, patch.object(
            workspace_commands.continuation_owner_context, "revoke_owner_context",
        ) as cleanup:
            code, payload, _ = self._run_json(self._release_args())
        self.assertEqual(3, code)
        self.assertEqual("round_record_missing", payload["error_code"])
        executor.assert_not_called()
        cleanup.assert_not_called()
        self.assertEqual(before, self._snapshot(self._canonical_paths()))
        self.assertTrue(Path(str(self.claim["owner_context"]["handle"])).is_file())

    def test_successful_release_commits_before_owner_context_cleanup(self) -> None:
        owner_handle = Path(str(self.claim["owner_context"]["handle"]))
        code, payload, stderr = self._run_json(self._release_args())

        self.assertEqual(0, code, f"{stderr}\n{payload}")
        self.assertEqual("released", payload["status"])
        self.assertFalse((self.state_dir / "lease.json").exists())
        self.assertTrue((self.state_dir / "last_run.json").is_file())
        coordination = json.loads(
            (self.state_dir / "coordination.json").read_text(encoding="utf-8")
        )
        self.assertEqual("resolved", coordination["challenges"][0]["status"])
        self.assertFalse(owner_handle.exists())

    def test_owner_context_cleanup_failure_keeps_canonical_commit(self) -> None:
        with patch.object(
            workspace_commands.continuation_owner_context,
            "revoke_owner_context",
            return_value=False,
        ):
            code, payload, stderr = self._run_json(self._release_args())

        self.assertEqual(0, code, f"{stderr}\n{payload}")
        self.assertEqual("released", payload["status"])
        self.assertFalse((self.state_dir / "lease.json").exists())
        self.assertTrue((self.state_dir / "last_run.json").is_file())
        self.assertFalse(payload["owner_context_cleanup"]["revoked"])
        self.assertTrue(payload["warnings"])

    def test_owner_context_cleanup_failure_text_surfaces_warning_after_commit(self) -> None:
        with patch.object(
            workspace_commands.continuation_owner_context,
            "revoke_owner_context",
            return_value=False,
        ):
            code, stdout, stderr = self._run_text(self._release_args())

        self.assertEqual(0, code, stderr)
        self.assertIn("released", stdout)
        self.assertIn("Owner context cleanup was incomplete", stdout)
        self.assertIn("remove the local capability file as secret hygiene", stdout)
        self.assertFalse((self.state_dir / "lease.json").exists())
        self.assertTrue((self.state_dir / "last_run.json").is_file())


if __name__ == "__main__":
    unittest.main()
