"""Formal continuation reconciliation command orchestration.

This adapter keeps bounded coordination evidence and reconcile receipt
construction out of the main continuation controller.  Recovery itself stays
in the controller because it owns the lease/workspace/round state transition.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import queue
import re
import stat
import subprocess
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Iterator, Mapping

from ai_context_framework import (
    continuation_coordination,
    continuation_execution,
    continuation_legacy_writer,
    continuation_recovery,
    continuation_rounds,
    continuation_transaction,
)
from ai_context_framework.commands import continuation_coordination as coordination_commands
from ai_context_framework.commands.continuation_abort import register_operation_parsers
from ai_context_framework.commands.continuation_operation import (
    _continuation_operation_query_command as _continuation_operation_query_command_impl,
    _continuation_operation_recover_command as _continuation_operation_recover_command_impl,
)
from ai_context_framework.continuation_runtime_workspace import (
    RuntimeGitStatusCandidate,
    RuntimeWorkspaceObservationError,
    StableGitHeadIndexObservation,
    _FULL_GIT_OBJECT_ID_RE,
    _parse_runtime_git_head,
    _parse_runtime_status_mode,
    _parse_runtime_status_oid,
    _parse_runtime_status_path,
    _build_current_runtime_workspace_components as _build_current_runtime_workspace_components_impl,
    _run_runtime_git_bytes as _run_runtime_git_bytes_impl,
    _sample_stable_git_head_index as _sample_stable_git_head_index_impl,
    _validate_runtime_git_index_flags,
    _validate_runtime_status_mode_oid_pairs,
    parse_runtime_git_status_candidates,
)


_OPERATION_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,119}\Z")
INITIAL_GUARD_RECOVERY_LOCK_TIMEOUT_SECONDS = 5.0
# Eleven bounded Git probes, including the two independent index-flag reads.
# A five-second aggregate deadline proved insufficient for Windows process
# startup under the full continuation suite; retain a bounded 15s window.
RUNTIME_GIT_OBSERVATION_TIMEOUT_SECONDS = 15.0
RUNTIME_GIT_OBSERVATION_MAX_OUTPUT_BYTES = 32 * 1024 * 1024
RUNTIME_GIT_OBSERVATION_CLEANUP_TIMEOUT_SECONDS = 2.0
RUNTIME_WORKSPACE_CONTENT_TIMEOUT_SECONDS = 10.0
RUNTIME_WORKSPACE_CONTENT_MAX_BYTES = 32 * 1024 * 1024
RUNTIME_WORKSPACE_CONTENT_MAX_TOTAL_BYTES = 128 * 1024 * 1024
RUNTIME_WORKSPACE_CONTENT_MAX_TOTAL_ENTRIES = 4096
_WINDOWS_CREATE_SUSPENDED = 0x00000004
_RUNTIME_GIT_ROUTING_ENV = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
)


def _continuation():
    # Lazy import avoids a module cycle because the main continuation module
    # imports this adapter for its public command alias.
    from ai_context_framework.commands import continuation

    return continuation


@dataclass(frozen=True)
class InitialGuardRecoveryLockedContext:
    """Fresh Protocol §3.1 prefix held under the canonical task state lock.

    The object is intentionally valid only while the surrounding context
    manager is active.  It binds the caller-supplied operation id to the
    canonical task runtime layout and gives later branch-specific proof
    collectors one place to continue without releasing/reacquiring the lock.
    It grants no write authority by itself.
    """

    root: Path
    runtime_root: Path
    operation_root: Path
    operation_id: str
    package_locator: str
    candidate_marker_locator: str
    snapshot: continuation_transaction.InitialGuardRecoverySnapshot
    decision: continuation_transaction.InitialGuardRecoveryPrefixDecision
    plan: continuation_recovery.InitialGuardRecoveryPlan
    _lock_session: "_InitialGuardRecoveryLockSession"


@dataclass
class _InitialGuardRecoveryLockSession:
    """Mutable lifetime marker shared by contexts produced under one task lock."""

    active: bool = True


@dataclass(frozen=True)
class InitialGuardRecoveryDurableProofs:
    """Durable §3.1 proofs collected from one fresh same-lock snapshot.

    The bundle is intentionally incomplete: it records only facts that can be
    proven from the transaction namespace while the task state lock is held.
    Owner/capability, workspace/HEAD/Effect, classification/storage/legacy and
    concurrent-writer proofs remain separate command-layer responsibilities.
    Consequently this object is evidence, never an authorization token.
    """

    prefix_kind: str
    verified_proofs: tuple[str, ...]
    remaining_proofs: tuple[str, ...]
    verified_targets: tuple[str, ...]

    @property
    def write_authority_granted(self) -> bool:
        return False

    @property
    def formal_operation_created(self) -> bool:
        return False


@dataclass(frozen=True)
class RuntimeWorkspaceContentEvidence:
    """Exact staged/unstaged/untracked bytes bound to one stable Git window.

    The tuple representation keeps the captured evidence immutable after the
    sampler returns.  It deliberately does not grant writer authority or prove
    concurrent-writer exclusion; callers must satisfy those outer protocol
    gates separately.
    """

    head: str
    raw_index: bytes
    raw_status: bytes
    content_witnesses: tuple[tuple[tuple[str, int, str], bytes], ...]

    def witness_mapping(self) -> dict[tuple[str, int, str], bytes]:
        return {key: value for key, value in self.content_witnesses}


@dataclass(frozen=True)
class RuntimeCurrentWorkspaceEvidence:
    """Complete bounded evidence for the current review-only workspace state.

    Unlike ``RuntimeWorkspaceContentEvidence``, this record is constructed
    independently of the prepared snapshot.  It is used after the initial
    guard has already been consumed, where ordinary user drift is permitted
    but incomplete, unstable, unreadable or over-budget evidence must still
    block any metadata publication.
    """

    head: str
    raw_index_digest: str
    raw_flags_digest: str
    raw_status_digest: str
    workspace_fingerprint: str
    workspace_snapshot_digest: str
    status_candidate_count: int
    content_witness_count: int


@dataclass
class _RuntimeWorkspaceContentBudget:
    """Shared retained-content ceiling for both exact-byte sampling passes."""

    max_bytes: int
    max_entries: int
    retained_bytes: int = 0
    retained_entries: int = 0

    def reserve(self, size: int, *, label: str) -> None:
        if size < 0:
            raise RuntimeWorkspaceObservationError(
                "git_output_invalid", f"runtime workspace content size is invalid: {label}"
            )
        if (
            self.retained_entries >= self.max_entries
            or size > self.max_bytes - self.retained_bytes
        ):
            raise RuntimeWorkspaceObservationError(
                "workspace_content_over_budget",
                "runtime workspace exact-content evidence exceeds the cumulative "
                f"byte/entry budget while retaining: {label}",
            )
        self.retained_entries += 1
        self.retained_bytes += size


def _new_runtime_workspace_content_budget() -> _RuntimeWorkspaceContentBudget:
    return _RuntimeWorkspaceContentBudget(
        max_bytes=RUNTIME_WORKSPACE_CONTENT_MAX_TOTAL_BYTES,
        max_entries=RUNTIME_WORKSPACE_CONTENT_MAX_TOTAL_ENTRIES,
    )


def _require_runtime_workspace_deadline(deadline: float) -> None:
    """Reject a successful observation once its absolute deadline has elapsed.

    Synchronous filesystem calls cannot be pre-empted portably.  They are
    therefore checked on both sides so a call that returns after the deadline
    can never produce successful evidence.
    """

    if time.monotonic() >= deadline:
        raise RuntimeWorkspaceObservationError(
            "workspace_content_timeout", "runtime workspace content sampling timed out"
        )


def _runtime_git_environment() -> dict[str, str]:
    for name in _RUNTIME_GIT_ROUTING_ENV:
        if os.environ.get(name):
            raise RuntimeWorkspaceObservationError(
                "git_environment_override",
                f"runtime Git observation refuses inherited {name}",
            )
    env = os.environ.copy()
    env["GIT_OPTIONAL_LOCKS"] = "0"
    env["GIT_NO_LAZY_FETCH"] = "1"
    env["GIT_NO_REPLACE_OBJECTS"] = "1"
    for name in tuple(env):
        if name.startswith("GIT_TRACE"):
            env.pop(name, None)
    return env


def _create_runtime_git_windows_job() -> int:
    """Create a kill-on-close Job Object before a runtime Git child can run."""
    import ctypes
    from ctypes import wintypes

    class _JobObjectBasicLimitInformation(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_longlong),
            ("PerJobUserTimeLimit", ctypes.c_longlong),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _IoCounters(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_ulonglong),
            ("WriteOperationCount", ctypes.c_ulonglong),
            ("OtherOperationCount", ctypes.c_ulonglong),
            ("ReadTransferCount", ctypes.c_ulonglong),
            ("WriteTransferCount", ctypes.c_ulonglong),
            ("OtherTransferCount", ctypes.c_ulonglong),
        ]

    class _JobObjectExtendedLimitInformation(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _JobObjectBasicLimitInformation),
            ("IoInfo", _IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create_job = kernel32.CreateJobObjectW
    create_job.argtypes = (ctypes.c_void_p, ctypes.c_wchar_p)
    create_job.restype = ctypes.c_void_p
    set_information = kernel32.SetInformationJobObject
    set_information.argtypes = (
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    )
    set_information.restype = wintypes.BOOL
    close_handle = kernel32.CloseHandle
    close_handle.argtypes = (ctypes.c_void_p,)
    close_handle.restype = wintypes.BOOL

    job_handle = create_job(None, None)
    if not job_handle:
        raise OSError(ctypes.get_last_error(), "CreateJobObjectW failed")
    limits = _JobObjectExtendedLimitInformation()
    limits.BasicLimitInformation.LimitFlags = 0x00002000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not set_information(job_handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
        error = ctypes.get_last_error()
        close_handle(job_handle)
        raise OSError(error, "SetInformationJobObject failed")
    return int(job_handle)


def _assign_and_resume_runtime_git_windows_job(
    job_handle: int, process: subprocess.Popen[Any]
) -> None:
    """Bind a suspended child to its Job Object before any descendant can spawn."""
    import ctypes
    from ctypes import wintypes

    process_handle = getattr(process, "_handle", None)
    if process_handle is None:
        raise OSError("runtime Git process handle is unavailable")
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    assign = kernel32.AssignProcessToJobObject
    assign.argtypes = (ctypes.c_void_p, ctypes.c_void_p)
    assign.restype = wintypes.BOOL
    if not assign(ctypes.c_void_p(job_handle), ctypes.c_void_p(int(process_handle))):
        raise OSError(ctypes.get_last_error(), "AssignProcessToJobObject failed")

    ntdll = ctypes.WinDLL("ntdll")
    resume = ntdll.NtResumeProcess
    resume.argtypes = (ctypes.c_void_p,)
    resume.restype = ctypes.c_long
    status = int(resume(ctypes.c_void_p(int(process_handle))))
    if status != 0:
        raise OSError(f"NtResumeProcess failed with NTSTATUS 0x{status & 0xFFFFFFFF:08x}")


def _terminate_and_close_runtime_git_windows_job(job_handle: int) -> None:
    """Bound runtime Git descendants even when the direct root already exited."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    terminate = kernel32.TerminateJobObject
    terminate.argtypes = (ctypes.c_void_p, wintypes.UINT)
    terminate.restype = wintypes.BOOL
    close_handle = kernel32.CloseHandle
    close_handle.argtypes = (ctypes.c_void_p,)
    close_handle.restype = wintypes.BOOL
    handle = ctypes.c_void_p(job_handle)
    try:
        terminate(handle, 1)
    finally:
        # KILL_ON_JOB_CLOSE is the durable fallback if explicit termination failed.
        close_handle(handle)


def _run_runtime_git_bytes(
    root: Path,
    args: tuple[str, ...],
    *,
    deadline: float,
) -> bytes:
    """Capture one bounded Git command through the current facade seams."""

    return _run_runtime_git_bytes_impl(
        root,
        args,
        deadline=deadline,
        os_module=os,
        monotonic=time.monotonic,
        subprocess_module=subprocess,
        queue_module=queue,
        threading_module=threading,
        runtime_git_environment=_runtime_git_environment,
        create_windows_job=_create_runtime_git_windows_job,
        assign_and_resume_windows_job=_assign_and_resume_runtime_git_windows_job,
        terminate_and_close_windows_job=_terminate_and_close_runtime_git_windows_job,
        terminate_process_tree=continuation_execution.terminate_process_tree,
        windows_create_suspended=_WINDOWS_CREATE_SUSPENDED,
        max_output_bytes=RUNTIME_GIT_OBSERVATION_MAX_OUTPUT_BYTES,
        cleanup_timeout_seconds=RUNTIME_GIT_OBSERVATION_CLEANUP_TIMEOUT_SECONDS,
    )


def sample_stable_git_head_index(root: Path) -> StableGitHeadIndexObservation:
    """Observe one stable Git HEAD/index/status window via current facade seams."""

    return _sample_stable_git_head_index_impl(
        root,
        run_runtime_git_bytes=_run_runtime_git_bytes,
        monotonic=time.monotonic,
        timeout_seconds=RUNTIME_GIT_OBSERVATION_TIMEOUT_SECONDS,
    )


def _runtime_workspace_path(root: Path, path: str) -> Path:
    """Return one already-validated repository-relative path without resolving links."""

    return root.joinpath(*path.split("/"))


def _runtime_workspace_node(
    root: Path,
    path: str,
    *,
    deadline: float,
    budget: _RuntimeWorkspaceContentBudget | None = None,
) -> tuple[str, bytes | None, str | None]:
    """Read one worktree node exactly and fail closed on replacement/unsupported type."""

    if budget is None:
        budget = _new_runtime_workspace_content_budget()
    _require_runtime_workspace_deadline(deadline)
    node = _runtime_workspace_path(root, path)
    try:
        before = os.lstat(node)
    except FileNotFoundError as exc:
        raise RuntimeWorkspaceObservationError(
            "workspace_path_missing", f"runtime workspace path disappeared: {path}"
        ) from exc
    except OSError as exc:
        raise RuntimeWorkspaceObservationError(
            "workspace_path_unreadable",
            f"runtime workspace path could not be inspected: {path}",
        ) from exc
    _require_runtime_workspace_deadline(deadline)

    if stat.S_ISLNK(before.st_mode):
        try:
            _require_runtime_workspace_deadline(deadline)
            target = os.readlink(node)
            _require_runtime_workspace_deadline(deadline)
            after = os.lstat(node)
            _require_runtime_workspace_deadline(deadline)
        except OSError as exc:
            raise RuntimeWorkspaceObservationError(
                "workspace_path_unreadable", f"runtime workspace symlink could not be read: {path}"
            ) from exc
        if (
            before.st_dev,
            before.st_ino,
            before.st_mode,
            before.st_size,
            before.st_mtime_ns,
        ) != (
            after.st_dev,
            after.st_ino,
            after.st_mode,
            after.st_size,
            after.st_mtime_ns,
        ):
            raise RuntimeWorkspaceObservationError(
                "changed_during_sample", f"runtime workspace symlink changed while sampled: {path}"
            )
        encoded_target = os.fsencode(target)
        budget.reserve(len(encoded_target), label=f"worktree symlink {path}")
        _require_runtime_workspace_deadline(deadline)
        return "symlink", encoded_target, target

    if not stat.S_ISREG(before.st_mode):
        raise RuntimeWorkspaceObservationError(
            "workspace_path_unsupported",
            f"runtime workspace path is neither a regular file nor symlink: {path}",
        )

    content = bytearray()
    if before.st_size > RUNTIME_WORKSPACE_CONTENT_MAX_BYTES:
        raise RuntimeWorkspaceObservationError(
            "workspace_content_over_budget",
            f"runtime workspace file exceeds the bounded content budget: {path}",
        )
    budget.reserve(before.st_size, label=f"worktree file {path}")
    try:
        _require_runtime_workspace_deadline(deadline)
        with node.open("rb", buffering=0) as stream:
            opened = os.fstat(stream.fileno())
            _require_runtime_workspace_deadline(deadline)
            if (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
                raise RuntimeWorkspaceObservationError(
                    "changed_during_sample", f"runtime workspace file was replaced before read: {path}"
                )
            while True:
                _require_runtime_workspace_deadline(deadline)
                chunk = stream.read(min(64 * 1024, RUNTIME_WORKSPACE_CONTENT_MAX_BYTES - len(content) + 1))
                _require_runtime_workspace_deadline(deadline)
                if not chunk:
                    break
                content.extend(chunk)
                if len(content) > RUNTIME_WORKSPACE_CONTENT_MAX_BYTES:
                    raise RuntimeWorkspaceObservationError(
                        "workspace_content_over_budget",
                        f"runtime workspace file exceeds the bounded content budget: {path}",
                    )
            opened_after = os.fstat(stream.fileno())
            _require_runtime_workspace_deadline(deadline)
        after = os.lstat(node)
        _require_runtime_workspace_deadline(deadline)
    except RuntimeWorkspaceObservationError:
        raise
    except OSError as exc:
        raise RuntimeWorkspaceObservationError(
            "workspace_path_unreadable", f"runtime workspace file could not be read: {path}"
        ) from exc

    before_identity = (
        before.st_dev,
        before.st_ino,
        before.st_mode,
        before.st_size,
        before.st_mtime_ns,
    )
    if before_identity != (
        opened_after.st_dev,
        opened_after.st_ino,
        opened_after.st_mode,
        opened_after.st_size,
        opened_after.st_mtime_ns,
    ) or before_identity != (
        after.st_dev,
        after.st_ino,
        after.st_mode,
        after.st_size,
        after.st_mtime_ns,
    ):
        raise RuntimeWorkspaceObservationError(
            "changed_during_sample", f"runtime workspace file changed while sampled: {path}"
        )
    if len(content) != before.st_size:
        raise RuntimeWorkspaceObservationError(
            "changed_during_sample", f"runtime workspace file size changed while sampled: {path}"
        )
    _require_runtime_workspace_deadline(deadline)
    return "file", bytes(content), None


def _runtime_staged_blob(
    root: Path,
    oid: str,
    *,
    deadline: float,
    budget: _RuntimeWorkspaceContentBudget | None = None,
) -> bytes:
    if budget is None:
        budget = _new_runtime_workspace_content_budget()
    _require_runtime_workspace_deadline(deadline)
    raw_size = _run_runtime_git_bytes(root, ("cat-file", "-s", oid), deadline=deadline)
    _require_runtime_workspace_deadline(deadline)
    if re.fullmatch(rb"[0-9]+\r?\n", raw_size) is None:
        raise RuntimeWorkspaceObservationError(
            "git_output_invalid", "runtime Git staged blob size is malformed"
        )
    size = int(raw_size.strip())
    if size > RUNTIME_WORKSPACE_CONTENT_MAX_BYTES:
        raise RuntimeWorkspaceObservationError(
            "workspace_content_over_budget",
            f"runtime staged blob exceeds the bounded content budget: {oid}",
        )
    budget.reserve(size, label=f"staged blob {oid}")
    content = _run_runtime_git_bytes(root, ("cat-file", "blob", oid), deadline=deadline)
    _require_runtime_workspace_deadline(deadline)
    if len(content) != size:
        raise RuntimeWorkspaceObservationError(
            "git_output_invalid", "runtime Git staged blob size does not match cat-file output"
        )
    return content


def _collect_runtime_workspace_content_witnesses(
    root: Path,
    components: Mapping[str, Any],
    observation: StableGitHeadIndexObservation,
    *,
    deadline: float,
    budget: _RuntimeWorkspaceContentBudget,
) -> tuple[dict[tuple[str, int, str], bytes], list[dict[str, str]], list[dict[str, str]]]:
    """Collect exact content leaves for a structurally matching stable observation."""

    _require_runtime_workspace_deadline(deadline)
    index_stage = [
        {"path": entry.path, "mode": entry.mode, "oid": entry.oid, "stage": entry.stage}
        for entry in observation.index_stage
    ]
    _require_runtime_workspace_deadline(deadline)
    if components["head"] != observation.head or components["index_stage"] != index_stage:
        raise RuntimeWorkspaceObservationError(
            "workspace_binding_mismatch", "runtime HEAD/index does not match prepared workspace components"
        )

    candidates = observation.status_candidates
    if any(candidate.kind == "unmerged" for candidate in candidates):
        raise RuntimeWorkspaceObservationError(
            "workspace_status_unsupported", "runtime workspace contains an unmerged path"
        )
    tracked = {candidate.path: candidate for candidate in candidates if candidate.kind == "tracked"}
    untracked = {candidate.path: candidate for candidate in candidates if candidate.kind == "untracked"}
    expected_tracked = [entry["path"] for entry in components["tracked_dirty"]]
    expected_untracked = [entry["path"] for entry in components["untracked"]]
    if set(expected_tracked) != set(tracked):
        raise RuntimeWorkspaceObservationError(
            "workspace_binding_mismatch", "runtime tracked-dirty paths do not match prepared components"
        )
    if set(expected_untracked) != set(untracked):
        raise RuntimeWorkspaceObservationError(
            "workspace_binding_mismatch", "runtime untracked paths do not match prepared components"
        )
    if components["rename_copy"]:
        raise RuntimeWorkspaceObservationError(
            "workspace_status_unsupported",
            "runtime --no-renames observation cannot prove non-empty rename/copy components",
        )

    stage_zero = {entry.path: entry for entry in observation.index_stage if entry.stage == 0}
    node_cache: dict[str, tuple[str, bytes | None, str | None]] = {}

    def read_node(path: str) -> tuple[str, bytes | None, str | None]:
        cached = node_cache.get(path)
        if cached is None:
            cached = _runtime_workspace_node(root, path, deadline=deadline, budget=budget)
            node_cache[path] = cached
        return cached

    witnesses: dict[tuple[str, int, str], bytes] = {}
    stat_only_paths: set[str] = set()
    for index, entry in enumerate(components["tracked_dirty"]):
        _require_runtime_workspace_deadline(deadline)
        path = entry["path"]
        candidate = tracked[path]
        if candidate.xy is None or len(candidate.modes) != 3 or len(candidate.oids) != 2:
            raise RuntimeWorkspaceObservationError(
                "workspace_status_unsupported", f"runtime tracked path lacks ordinary status metadata: {path}"
            )
        head_mode, index_mode, worktree_mode = candidate.modes
        head_oid, index_oid = candidate.oids
        staged_present = index_mode != "000000"
        unstaged_present = worktree_mode != "000000"
        if entry["staged_state"] != ("present" if staged_present else "absent"):
            raise RuntimeWorkspaceObservationError(
                "workspace_binding_mismatch", f"runtime staged state does not match prepared component: {path}"
            )
        if entry["unstaged_state"] != ("present" if unstaged_present else "absent"):
            raise RuntimeWorkspaceObservationError(
                "workspace_binding_mismatch", f"runtime unstaged state does not match prepared component: {path}"
            )

        staged_bytes: bytes | None = None
        if staged_present:
            indexed = stage_zero.get(path)
            if indexed is None or indexed.mode != index_mode or indexed.oid != index_oid:
                raise RuntimeWorkspaceObservationError(
                    "workspace_binding_mismatch", f"runtime index entry disagrees with status metadata: {path}"
                )
            staged_bytes = _runtime_staged_blob(
                root, index_oid, deadline=deadline, budget=budget
            )
            witnesses[("tracked_dirty", index, "staged_digest")] = staged_bytes

        unstaged_bytes: bytes | None = None
        if unstaged_present:
            node_kind, node_bytes, _ = read_node(path)
            expected_kind = "symlink" if worktree_mode == "120000" else "file"
            if node_kind != expected_kind or node_bytes is None:
                raise RuntimeWorkspaceObservationError(
                    "workspace_binding_mismatch", f"runtime worktree node type does not match Git status: {path}"
                )
            unstaged_bytes = node_bytes
            witnesses[("tracked_dirty", index, "unstaged_digest")] = unstaged_bytes

        if (
            head_mode != index_mode
            and head_mode in {"100644", "100755"}
            and index_mode in {"100644", "100755"}
            and head_oid == index_oid
        ) or (
            index_mode != worktree_mode
            and index_mode in {"100644", "100755"}
            and worktree_mode in {"100644", "100755"}
            and staged_bytes is not None
            and staged_bytes == unstaged_bytes
        ):
            stat_only_paths.add(path)

    for index, entry in enumerate(components["untracked"]):
        _require_runtime_workspace_deadline(deadline)
        path = entry["path"]
        node_kind, node_bytes, target = read_node(path)
        if entry["kind"] != node_kind:
            raise RuntimeWorkspaceObservationError(
                "workspace_binding_mismatch", f"runtime untracked node type does not match prepared component: {path}"
            )
        if node_kind == "file":
            if node_bytes is None or entry["symlink_target"] is not None:
                raise RuntimeWorkspaceObservationError(
                    "workspace_binding_mismatch", f"runtime untracked file evidence is invalid: {path}"
                )
            witnesses[("untracked", index, "content_digest")] = node_bytes
        elif entry["symlink_target"] != target:
            raise RuntimeWorkspaceObservationError(
                "workspace_binding_mismatch", f"runtime untracked symlink target does not match: {path}"
            )

    current_symlinks: dict[str, str] = {}
    candidate_by_path = {candidate.path: candidate for candidate in candidates if candidate.kind == "tracked"}
    possible_symlinks = {
        entry.path for entry in observation.index_stage if entry.stage == 0 and entry.mode == "120000"
    }
    possible_symlinks.update(
        candidate.path
        for candidate in tracked.values()
        if len(candidate.modes) == 3 and candidate.modes[2] == "120000"
    )
    for path in possible_symlinks:
        _require_runtime_workspace_deadline(deadline)
        candidate = candidate_by_path.get(path)
        if candidate is not None and len(candidate.modes) == 3 and candidate.modes[2] != "120000":
            continue
        try:
            node_kind, _, target = read_node(path)
        except RuntimeWorkspaceObservationError as exc:
            if candidate is not None and len(candidate.modes) == 3 and candidate.modes[2] == "000000":
                continue
            raise
        if node_kind != "symlink" or target is None:
            raise RuntimeWorkspaceObservationError(
                "workspace_binding_mismatch", f"runtime tracked symlink is not a symlink: {path}"
            )
        current_symlinks[path] = target

    symlink_entries = [
        {"path": path, "target": current_symlinks[path]}
        for path in sorted(current_symlinks, key=lambda value: value.encode("utf-8"))
    ]
    stat_only_entries = [
        {"path": path} for path in sorted(stat_only_paths, key=lambda value: value.encode("utf-8"))
    ]
    _require_runtime_workspace_deadline(deadline)
    return witnesses, symlink_entries, stat_only_entries


def _build_current_runtime_workspace_components(
    root: Path,
    observation: StableGitHeadIndexObservation,
    *,
    sampled_at: str,
    deadline: float,
    budget: _RuntimeWorkspaceContentBudget,
) -> tuple[dict[str, Any], dict[tuple[str, int, str], bytes]]:
    """Build current workspace components through current façade seams."""

    return _build_current_runtime_workspace_components_impl(
        root,
        observation,
        sampled_at=sampled_at,
        deadline=deadline,
        budget=budget,
        require_runtime_workspace_deadline=_require_runtime_workspace_deadline,
        runtime_workspace_node=_runtime_workspace_node,
        runtime_staged_blob=_runtime_staged_blob,
        workspace_content_digest_fn=continuation_transaction.workspace_content_digest,
        validate_workspace_components_fn=(
            continuation_transaction.validate_workspace_components
        ),
    )

def sample_current_runtime_workspace_evidence(
    root: Path,
    *,
    sampled_at: str,
) -> RuntimeCurrentWorkspaceEvidence:
    """Capture complete current workspace evidence without prepared equality.

    Two independent exact-content passes share one retained-content budget.
    Repeated Git observations bracket both passes, so same-status content
    instability, unreadable nodes and over-budget content fail closed before a
    caller can use the result to advance transaction metadata.
    """

    root = Path(root).resolve(strict=True)
    budget = _new_runtime_workspace_content_budget()
    first = sample_stable_git_head_index(root)
    first_deadline = time.monotonic() + RUNTIME_WORKSPACE_CONTENT_TIMEOUT_SECONDS
    first_components, first_witnesses = _build_current_runtime_workspace_components(
        root,
        first,
        sampled_at=sampled_at,
        deadline=first_deadline,
        budget=budget,
    )
    _require_runtime_workspace_deadline(first_deadline)

    middle = sample_stable_git_head_index(root)
    if (
        first.head != middle.head
        or first.raw_index != middle.raw_index
        or first.raw_flags != middle.raw_flags
        or first.raw_status != middle.raw_status
    ):
        raise RuntimeWorkspaceObservationError(
            "changed_during_sample",
            "runtime Git state changed between current-workspace evidence passes",
        )

    second_deadline = time.monotonic() + RUNTIME_WORKSPACE_CONTENT_TIMEOUT_SECONDS
    second_components, second_witnesses = _build_current_runtime_workspace_components(
        root,
        middle,
        sampled_at=sampled_at,
        deadline=second_deadline,
        budget=budget,
    )
    _require_runtime_workspace_deadline(second_deadline)
    final = sample_stable_git_head_index(root)
    if (
        middle.head != final.head
        or middle.raw_index != final.raw_index
        or middle.raw_flags != final.raw_flags
        or middle.raw_status != final.raw_status
        or continuation_transaction.canonical_json_bytes(first_components)
        != continuation_transaction.canonical_json_bytes(second_components)
        or first_witnesses != second_witnesses
    ):
        raise RuntimeWorkspaceObservationError(
            "changed_during_sample",
            "runtime workspace changed during current exact-content evidence sampling",
        )

    fingerprint = continuation_transaction.build_workspace_fingerprint(first_components)
    snapshot_digest = continuation_transaction.prepared_workspace_snapshot_digest(
        first_components
    )
    return RuntimeCurrentWorkspaceEvidence(
        head=final.head,
        raw_index_digest=hashlib.sha256(final.raw_index).hexdigest(),
        raw_flags_digest=hashlib.sha256(final.raw_flags).hexdigest(),
        raw_status_digest=hashlib.sha256(final.raw_status).hexdigest(),
        workspace_fingerprint=fingerprint["fingerprint_digest"],
        workspace_snapshot_digest=snapshot_digest,
        status_candidate_count=len(final.status_candidates),
        content_witness_count=len(first_witnesses),
    )


def sample_runtime_workspace_content_witnesses(
    root: Path,
    components: Mapping[str, Any],
) -> RuntimeWorkspaceContentEvidence:
    """Prove exact prepared content leaves against two stable runtime passes.

    This slice binds staged index blobs, unstaged worktree bytes and untracked
    file bytes.  Git structural state is sampled before/between/after the two
    byte passes so ordinary same-status content drift is detected.  ABA races
    and concurrent-writer exclusion remain outer protocol obligations.
    """

    root = Path(root).resolve(strict=True)
    try:
        continuation_transaction.workspace_component_digests(components)
    except continuation_transaction.ContinuationCanonicalJsonError as exc:
        raise RuntimeWorkspaceObservationError("workspace_components_invalid", str(exc)) from exc

    budget = _new_runtime_workspace_content_budget()
    first = sample_stable_git_head_index(root)
    first_deadline = time.monotonic() + RUNTIME_WORKSPACE_CONTENT_TIMEOUT_SECONDS
    first_witnesses, first_symlinks, first_stat_only = _collect_runtime_workspace_content_witnesses(
        root,
        components,
        first,
        deadline=first_deadline,
        budget=budget,
    )
    _require_runtime_workspace_deadline(first_deadline)
    middle = sample_stable_git_head_index(root)
    if (
        first.head != middle.head
        or first.raw_index != middle.raw_index
        or first.raw_flags != middle.raw_flags
        or first.raw_status != middle.raw_status
    ):
        raise RuntimeWorkspaceObservationError(
            "changed_during_sample", "runtime Git state changed between exact-content passes"
        )
    second_deadline = time.monotonic() + RUNTIME_WORKSPACE_CONTENT_TIMEOUT_SECONDS
    second_witnesses, second_symlinks, second_stat_only = _collect_runtime_workspace_content_witnesses(
        root,
        components,
        middle,
        deadline=second_deadline,
        budget=budget,
    )
    _require_runtime_workspace_deadline(second_deadline)
    final = sample_stable_git_head_index(root)
    if (
        middle.head != final.head
        or middle.raw_index != final.raw_index
        or middle.raw_flags != final.raw_flags
        or middle.raw_status != final.raw_status
        or first_witnesses != second_witnesses
        or first_symlinks != second_symlinks
        or first_stat_only != second_stat_only
    ):
        raise RuntimeWorkspaceObservationError(
            "changed_during_sample", "runtime workspace content changed during exact-content sampling"
        )
    if components["symlink"] != first_symlinks or components["stat_only"] != first_stat_only:
        raise RuntimeWorkspaceObservationError(
            "workspace_binding_mismatch", "runtime symlink/stat-only state does not match prepared components"
        )
    try:
        continuation_transaction.validate_workspace_components(
            components, content_witnesses=first_witnesses
        )
    except continuation_transaction.ContinuationCanonicalJsonError as exc:
        raise RuntimeWorkspaceObservationError("workspace_binding_mismatch", str(exc)) from exc

    frozen_witnesses = tuple(
        sorted(first_witnesses.items(), key=lambda item: (item[0][0], item[0][1], item[0][2]))
    )
    return RuntimeWorkspaceContentEvidence(
        head=final.head,
        raw_index=final.raw_index,
        raw_status=final.raw_status,
        content_witnesses=frozen_witnesses,
    )


def validate_runtime_prepared_workspace_binding(
    root: Path,
    package: Mapping[str, Any],
    components: Mapping[str, Any],
    fingerprint: Mapping[str, Any],
) -> dict[str, Any]:
    """Bind one immutable prepared workspace record to fresh exact runtime bytes."""

    evidence = sample_runtime_workspace_content_witnesses(root, components)
    binding = continuation_transaction.validate_prepared_workspace_binding(
        package,
        components,
        fingerprint,
        content_witnesses=evidence.witness_mapping(),
    )
    return {
        **binding,
        "content_witnesses": evidence.witness_mapping(),
    }


def publish_runtime_prepared_workspace_binding(
    root: Path,
    operation_root: Path,
    package: Mapping[str, Any],
    components: Mapping[str, Any],
    fingerprint: Mapping[str, Any],
) -> dict[str, Any]:
    """Publish the prepared snapshot only after fresh exact runtime binding.

    This is a durability primitive, not an authorization gate.  Owner/Effect,
    ACL/path-root preparation and concurrent-writer exclusion remain separate
    protocol dependencies that the caller must establish before invoking it.
    """

    evidence = sample_runtime_workspace_content_witnesses(root, components)
    return continuation_transaction.publish_prepared_workspace_components(
        operation_root,
        package,
        components,
        fingerprint,
        content_witnesses=evidence.witness_mapping(),
    )


def prepare_runtime_transaction_guard(
    root: Path,
    task_id: str | None,
    request_payload: Mapping[str, Any],
    package: Mapping[str, Any],
    components: Mapping[str, Any],
    fingerprint: Mapping[str, Any],
    *,
    prepared_at: str,
) -> dict[str, Any]:
    """Run the formal prepare/initial-guard sequence under the task lock.

    The surrounding command remains responsible for authenticating the owner
    capability and proving Effect, storage, ACL/path-root and concurrent-writer
    gates.  This adapter contributes the canonical task lock plus fresh exact
    workspace samples before the formal marker and guard writes; it never
    converts a stale structural observation into write authority.
    """

    core = _continuation()
    paths = core._paths(root, task_id)
    runtime_root = Path(paths["directory"])
    repository_root = Path(root)
    with _initial_guard_recovery_state_lock(core, paths["lock"]):
        # A lost terminal response is a historical read: do not rebind the
        # request, resample a changed checkout or recreate an old guard.
        terminal_replay = continuation_transaction.replay_terminal_preparation(
            runtime_root,
            request_payload,
            package,
            prepared_at=prepared_at,
        )
        if terminal_replay is not None:
            return terminal_replay

        # The task-instance-wide request binding is the first durable action.
        # A blocking workspace preflight may fail afterwards, but the same
        # request id can never be rebound to a different payload on retry.
        request_binding = continuation_transaction.bind_caller_request_envelope(
            runtime_root,
            request_payload,
            persisted_at=prepared_at,
        )

        def refresh(durable_package: Mapping[str, Any]) -> dict[str, Any]:
            return validate_runtime_prepared_workspace_binding(
                repository_root,
                durable_package,
                components,
                fingerprint,
            )

        def observe_current_workspace() -> dict[str, Any]:
            try:
                observation = sample_current_runtime_workspace_evidence(
                    repository_root,
                    sampled_at=prepared_at,
                )
            except RuntimeWorkspaceObservationError as exc:
                return {
                    "status": "unknown",
                    "error_code": exc.reason,
                    "error_message": str(exc),
                    "review_required": True,
                    "write_authority_granted": False,
                }
            return {
                "status": "observed",
                "head": observation.head,
                "expected_head": package["expected_head"],
                "raw_index_digest": observation.raw_index_digest,
                "raw_flags_digest": observation.raw_flags_digest,
                "raw_status_digest": observation.raw_status_digest,
                "current_workspace_fingerprint": observation.workspace_fingerprint,
                "current_workspace_snapshot_digest": observation.workspace_snapshot_digest,
                "status_candidate_count": observation.status_candidate_count,
                "content_witness_count": observation.content_witness_count,
                "review_required": (
                    observation.head != package["expected_head"]
                    or observation.workspace_fingerprint
                    != package["prepared_workspace_fingerprint"]
                    or observation.workspace_snapshot_digest
                    != package["prepared_workspace_snapshot_digest"]
                ),
                "write_authority_granted": False,
            }

        return continuation_transaction.prepare_initial_transaction_guard(
            runtime_root,
            request_payload,
            package,
            components,
            fingerprint,
            content_witnesses=None,
            prepared_at=prepared_at,
            refresh_prepared_workspace=refresh,
            request_binding=request_binding,
            observe_current_workspace=observe_current_workspace,
        )


def recover_runtime_terminal_own_guard(
    root: Path,
    task_id: str | None,
    operation_id: str,
    expected_guard: Mapping[str, Any],
    *,
    updated_at: str,
) -> dict[str, Any]:
    """Recover exact terminal responsibility/guard metadata under one task lock.

    This is the bounded M2 adapter, not a new operation CLI or business writer.
    Historical receipt authority suffices for the exact old guard cleanup;
    current owner/workspace changes do not invalidate the old terminal result.
    """

    core = _continuation()
    canonical_operation_id = _validate_operation_id(operation_id, core)
    paths = core._paths(root, task_id)
    with _initial_guard_recovery_state_lock(core, paths["lock"]):
        return continuation_transaction.recover_terminal_own_guard(
            Path(paths["directory"]),
            canonical_operation_id,
            expected_guard,
            updated_at=updated_at,
        )


def _validate_operation_id(value: Any, core) -> str:
    operation_id = core._validate_public_input_text(value, field="operation_id")
    if not _OPERATION_ID_RE.fullmatch(operation_id):
        raise core.ContinuationError(
            "operation_id contains unsupported path or identity characters",
            code="input_invalid",
            exit_code=2,
        )
    return operation_id


@contextmanager
def _initial_guard_recovery_state_lock(core, lock_path: Path) -> Iterator[None]:
    """Acquire the Protocol v2 lock while preserving v2 public error codes."""

    lock_context = core._state_lock(
        lock_path,
        timeout_seconds=INITIAL_GUARD_RECOVERY_LOCK_TIMEOUT_SECONDS,
    )
    try:
        lock_context.__enter__()
    except core.ContinuationBusy as exc:
        raise core.ContinuationError(
            str(exc),
            code="state_busy",
            exit_code=3,
        ) from exc
    try:
        yield
    except BaseException:
        if not lock_context.__exit__(*sys.exc_info()):
            raise
    else:
        lock_context.__exit__(None, None, None)


@contextmanager
def locked_initial_guard_recovery_context(
    root: Path,
    task_id: str | None,
    operation_id: str,
) -> Iterator[InitialGuardRecoveryLockedContext]:
    """Open and classify one initial-guard recovery prefix under one 5s lock.

    This is the command-layer foundation for ``continuation operation
    recover``.  It does not perform branch mutations yet; later orchestration
    must continue inside this same context so branch1/2/3 writes and mandatory
    reopen/reclassification never cross a task-lock release boundary.
    """

    core = _continuation()
    canonical_operation_id = _validate_operation_id(operation_id, core)
    paths = core._paths(root, task_id)
    runtime_root = Path(paths["directory"])
    package_locator = "package.json"
    candidate_marker_locator = f"candidates/{canonical_operation_id}.json"

    with _initial_guard_recovery_state_lock(core, paths["lock"]):
        lock_session = _InitialGuardRecoveryLockSession()
        try:
            operation_root = continuation_transaction._resolve_runtime_locator(
                runtime_root,
                f"transactions/{canonical_operation_id}",
            )
            snapshot = continuation_transaction.read_initial_guard_recovery_snapshot(
                runtime_root,
                operation_root,
                package_locator=package_locator,
                candidate_marker_locator=candidate_marker_locator,
                live_guard_locator=continuation_transaction.TRANSACTION_GUARD_LOCATOR,
            )
            if snapshot.package["operation_id"] != canonical_operation_id:
                raise core.ContinuationError(
                    "operation_id does not match the durable transaction package",
                    code="identity_conflict",
                    exit_code=2,
                )
            decision = continuation_transaction.classify_initial_guard_recovery_prefix(
                snapshot.package,
                snapshot.marker,
                snapshot.publication,
                snapshot.proposal,
                snapshot.authority,
                live_guard_locator=snapshot.live_guard_locator,
                live_guard_observation=snapshot.live_guard_observation,
                live_guard=snapshot.live_guard,
                receipt_observation=snapshot.receipt_observation,
            )
            plan = continuation_recovery.build_initial_guard_recovery_plan(decision)
        except core.ContinuationError:
            raise
        except continuation_transaction.ContinuationRequestInvalid as exc:
            raise core.ContinuationError(
                str(exc),
                code="request_invalid",
                exit_code=2,
            ) from exc
        except (
            continuation_transaction.ContinuationCasConflict,
            continuation_transaction.ContinuationCanonicalJsonError,
            continuation_recovery.ContinuationRecoveryError,
        ) as exc:
            raise core.ContinuationError(
                str(exc),
                code="transaction_corrupt",
                exit_code=5,
            ) from exc

        try:
            yield InitialGuardRecoveryLockedContext(
                root=Path(root),
                runtime_root=runtime_root,
                operation_root=operation_root,
                operation_id=canonical_operation_id,
                package_locator=package_locator,
                candidate_marker_locator=candidate_marker_locator,
                snapshot=snapshot,
                decision=decision,
                plan=plan,
                _lock_session=lock_session,
            )
        finally:
            lock_session.active = False


def refresh_locked_initial_guard_recovery_context(
    locked: InitialGuardRecoveryLockedContext,
) -> InitialGuardRecoveryLockedContext:
    """Reopen and reclassify one §3.1 prefix without reacquiring the task lock.

    Callers may use this only while the surrounding
    :func:`locked_initial_guard_recovery_context` is still active.  Branch
    mutations deliberately do not receive a helper that releases/reacquires
    the task lock: after branch1/2/3 changes, the coordinator must reopen the
    durable prefix under the same lock and make its next decision from those
    fresh bytes.

    Runtime-path safety is revalidated on every refresh so a filesystem alias
    introduced between prefix reads cannot silently redirect the transaction
    root.  The returned value is a new immutable context; the previous
    snapshot/decision/plan remains historical evidence only.
    """

    core = _continuation()
    if not isinstance(locked, InitialGuardRecoveryLockedContext):
        raise core.ContinuationError(
            "initial guard recovery context is invalid",
            code="input_invalid",
            exit_code=2,
        )
    if not locked._lock_session.active:
        raise core.ContinuationError(
            "initial guard recovery task lock is no longer active",
            code="input_invalid",
            exit_code=2,
        )
    try:
        operation_root = continuation_transaction._resolve_runtime_locator(
            locked.runtime_root,
            f"transactions/{locked.operation_id}",
        )
        if operation_root != locked.operation_root:
            raise core.ContinuationError(
                "operation root changed during initial guard recovery",
                code="identity_conflict",
                exit_code=2,
            )
        snapshot = continuation_transaction.read_initial_guard_recovery_snapshot(
            locked.runtime_root,
            operation_root,
            package_locator=locked.package_locator,
            candidate_marker_locator=locked.candidate_marker_locator,
            live_guard_locator=continuation_transaction.TRANSACTION_GUARD_LOCATOR,
        )
        if snapshot.package["operation_id"] != locked.operation_id:
            raise core.ContinuationError(
                "operation_id does not match the durable transaction package",
                code="identity_conflict",
                exit_code=2,
            )
        decision = continuation_transaction.classify_initial_guard_recovery_prefix(
            snapshot.package,
            snapshot.marker,
            snapshot.publication,
            snapshot.proposal,
            snapshot.authority,
            live_guard_locator=snapshot.live_guard_locator,
            live_guard_observation=snapshot.live_guard_observation,
            live_guard=snapshot.live_guard,
            receipt_observation=snapshot.receipt_observation,
        )
        plan = continuation_recovery.build_initial_guard_recovery_plan(decision)
    except core.ContinuationError:
        raise
    except continuation_transaction.ContinuationRequestInvalid as exc:
        raise core.ContinuationError(
            str(exc),
            code="request_invalid",
            exit_code=2,
        ) from exc
    except (
        continuation_transaction.ContinuationCasConflict,
        continuation_transaction.ContinuationCanonicalJsonError,
        continuation_recovery.ContinuationRecoveryError,
    ) as exc:
        raise core.ContinuationError(
            str(exc),
            code="transaction_corrupt",
            exit_code=5,
        ) from exc

    return InitialGuardRecoveryLockedContext(
        root=locked.root,
        runtime_root=locked.runtime_root,
        operation_root=operation_root,
        operation_id=locked.operation_id,
        package_locator=locked.package_locator,
        candidate_marker_locator=locked.candidate_marker_locator,
        snapshot=snapshot,
        decision=decision,
        plan=plan,
        _lock_session=locked._lock_session,
    )


def collect_locked_initial_guard_durable_proofs(
    locked: InitialGuardRecoveryLockedContext,
) -> tuple[InitialGuardRecoveryLockedContext, InitialGuardRecoveryDurableProofs]:
    """Collect only namespace-derived §3.1 proofs from a fresh same-lock read.

    The function always refreshes the durable prefix first.  It therefore
    cannot turn the caller's pre-mutation snapshot into current evidence, and
    the refresh primitive guarantees that a stale context used after the outer
    task lock has been released fails before any further durable read.

    Only proof names that are independently established by the validated
    durable snapshot are marked verified.  In particular, this function never
    fabricates owner, workspace/HEAD/Effect, storage/legacy, or local-writer
    evidence.  Business target before-images are reopened byte-for-byte through
    ``verify_transaction_targets_all_before`` whenever the current plan requires
    that proof.
    """

    core = _continuation()
    fresh = refresh_locked_initial_guard_recovery_context(locked)
    plan = fresh.plan
    snapshot = fresh.snapshot
    verified: list[str] = ["same_task_state_lock", "fresh_snapshot"]
    verified_targets: tuple[str, ...] = ()

    def require(condition: bool, message: str) -> None:
        if not condition:
            raise core.ContinuationError(
                message,
                code="transaction_corrupt",
                exit_code=5,
            )

    try:
        required = set(plan.required_proofs)
        if "receipt_absence" in required:
            require(
                snapshot.receipt_observation == "verified_absent",
                "initial guard recovery requires proven terminal receipt absence",
            )
            verified.append("receipt_absence")

        if "exact_guard_create_pending" in required:
            require(
                fresh.decision.kind == "branch2_resume_pending",
                "initial guard recovery plan requires an exact guard/create pending prefix",
            )
            verified.append("exact_guard_create_pending")

        if "exact_initial_live_guard" in required:
            require(
                fresh.decision.kind == "branch3_complete_metadata",
                "initial guard recovery plan requires the exact initial live guard prefix",
            )
            verified.append("exact_initial_live_guard")

        if "clean_lookup_authority" in required:
            require(
                fresh.decision.kind
                in {
                    "branch1_needs_fresh_gates",
                    "branch3_complete_metadata",
                    "published_replay",
                }
                and snapshot.authority.get("state") == "clean"
                and snapshot.authority.get("pending") is None,
                "initial guard recovery plan requires clean lookup authority",
            )
            continuation_transaction.verify_lookup_guard_cancellation_chain(
                fresh.runtime_root,
                snapshot.authority,
            )
            verified.append("clean_lookup_authority")

        if "published_lineage" in required:
            require(
                fresh.decision.kind == "published_replay",
                "initial guard recovery plan requires exact published initial-guard lineage",
            )
            verified.append("published_lineage")

        if "six_targets_all_before" in required:
            try:
                verified_targets = continuation_transaction.verify_transaction_targets_all_before(
                    fresh.runtime_root,
                    fresh.operation_root,
                    snapshot.package,
                )
            except continuation_transaction.ContinuationTargetBeforeImageDrift as exc:
                decision = continuation_transaction.InitialGuardRecoveryPrefixDecision(
                    "needs_review",
                    str(exc),
                )
                plan = continuation_recovery.build_initial_guard_recovery_plan(decision)
                fresh = replace(fresh, decision=decision, plan=plan)
                verified_targets = ()
            else:
                require(
                    len(verified_targets) == len(snapshot.package["targets"]),
                    "initial guard recovery target proof is incomplete",
                )
                verified.append("six_targets_all_before")
    except core.ContinuationError:
        raise
    except continuation_transaction.ContinuationRequestInvalid as exc:
        raise core.ContinuationError(
            str(exc),
            code="request_invalid",
            exit_code=2,
        ) from exc
    except continuation_transaction.ContinuationLookupIncomplete as exc:
        raise core.ContinuationError(
            str(exc),
            code="operation_lookup_incomplete",
            exit_code=4,
        ) from exc
    except (
        continuation_transaction.ContinuationCasConflict,
        continuation_transaction.ContinuationCanonicalJsonError,
    ) as exc:
        raise core.ContinuationError(
            str(exc),
            code="transaction_corrupt",
            exit_code=5,
        ) from exc

    verified_set = set(verified)
    verified_ordered = tuple(
        proof for proof in plan.required_proofs if proof in verified_set
    )
    remaining = tuple(
        proof for proof in plan.required_proofs if proof not in verified_set
    )
    return fresh, InitialGuardRecoveryDurableProofs(
        prefix_kind=plan.prefix_kind,
        verified_proofs=verified_ordered,
        remaining_proofs=remaining,
        verified_targets=verified_targets,
    )


def reconcile_observation(
    root: Path,
    task_id: str | None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    core = _continuation()
    status = core._status(root, task_id)
    paths = core._paths(root, task_id)
    control = status["control"]
    rounds = core._load_round_journal(paths, control)
    effects = core._load_effect_journal(paths, control)
    now = core._iso()
    if paths["coordination"].exists():
        coordination_state, _ = coordination_commands.refresh_coordination_timeouts(
            paths,
            control,
            now=now,
        )
        try:
            coordination_summary = continuation_coordination.summary(
                coordination_state,
                task_id=str(control["task_id"]),
                now=now,
            )
        except continuation_coordination.ContinuationCoordinationError as exc:
            raise coordination_commands.coordination_error(exc) from exc
        coordination_observation: Mapping[str, Any] = coordination_state
    else:
        # A synthesized empty coordination state has a moving updated_at and
        # would make a no-contention receipt stale on every subsequent read.
        coordination_observation = {
            "state": "absent",
            "task_id": str(control["task_id"]),
        }
        coordination_summary = {"challenges": []}
    observation = continuation_recovery.build_observation(
        status,
        rounds=rounds,
        effects=effects,
        coordination=coordination_observation,
        coordination_summary=coordination_summary,
        task_id=str(control["task_id"]),
    )
    return status, observation


def validate_recovery_effect_reconciliations(
    effect_journal: Mapping[str, Any],
    observation: Mapping[str, Any],
    *,
    task_id: str,
    receipt: Mapping[str, Any],
) -> list[dict[str, Any]]:
    core = _continuation()
    try:
        return continuation_recovery.validate_effect_reconciliations(
            effect_journal,
            observation,
            task_id=task_id,
            reconciliations=receipt.get("effect_reconciliations", []),
            owner_ended=receipt["assertions"].get("owner_ended") is True,
        )
    except continuation_recovery.ContinuationRecoveryError as exc:
        raise core.ContinuationError(str(exc), code=exc.code, exit_code=3) from exc


def apply_recovery_effect_reconciliations(
    effect_journal: Mapping[str, Any],
    *,
    task_id: str,
    generation: int,
    reconciliations: list[dict[str, Any]],
    reconcile_id: str,
    now: str,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    core = _continuation()
    try:
        return continuation_recovery.apply_effect_reconciliations(
            effect_journal,
            task_id=task_id,
            generation=generation,
            reconciliations=reconciliations,
            reconcile_id=reconcile_id,
            now=now,
        )
    except continuation_rounds.ContinuationRoundError as exc:
        raise core._round_error(exc) from exc


def validate_recovery_inputs(
    root: Path,
    paths: Mapping[str, Path],
    control: Mapping[str, Any],
    *,
    task_id: str | None,
    reconcile_id: str,
) -> tuple[
    dict[str, Any],
    dict[str, Any],
    dict[str, Any],
    dict[str, Any],
    list[dict[str, Any]],
]:
    core = _continuation()
    try:
        receipt = continuation_recovery.validate_reconcile_receipt(
            core._read_json(paths["reconcile"], label="reconcile")
        )
    except continuation_recovery.ContinuationRecoveryError as exc:
        raise core.ContinuationError(str(exc), code=exc.code) from exc
    if receipt["task_id"] != control["task_id"]:
        raise core.ContinuationError("reconcile receipt task mismatch", code="reconcile_invalid")
    if receipt["receipt_id"] != reconcile_id:
        raise core.ContinuationError(
            "reconcile receipt id does not match",
            code="reconcile_mismatch",
            exit_code=3,
        )
    if receipt["decision"] != "eligible":
        raise core.ContinuationError(
            "reconcile receipt does not authorize recovery",
            code="recovery_not_authorized",
            exit_code=3,
            details={"reasons": receipt["reasons"]},
        )
    status, observation = reconcile_observation(root, task_id)
    if dict(receipt["observation"]) != observation:
        raise core.ContinuationError(
            "continuation state changed after reconciliation",
            code="reconciliation_stale",
            exit_code=3,
            details={"recorded": receipt["observation"], "current": observation},
            next_actions=["Run `acf continuation reconcile` again against the current state."],
        )
    effect_journal = core._load_effect_journal(paths, control)
    effect_reconciliations = validate_recovery_effect_reconciliations(
        effect_journal,
        observation,
        task_id=str(control["task_id"]),
        receipt=receipt,
    )
    return receipt, status, observation, effect_journal, effect_reconciliations


def _bounded_unique_public_values(
    values: list[str] | None,
    *,
    field: str,
    core,
) -> list[str]:
    unique = list(dict.fromkeys(values or []))
    if len(unique) > core.MAX_LIST_ITEMS:
        raise core.ContinuationError(
            f"{field} exceeds the bounded continuation list limit",
            code="state_invalid",
        )
    return [core._validate_public_input_text(value, field=field) for value in unique]


def _bounded_public_values(
    values: list[str] | None,
    *,
    field: str,
    core,
) -> list[str]:
    items = list(values or [])
    if len(items) > core.MAX_LIST_ITEMS:
        raise core.ContinuationError(
            f"{field} exceeds the bounded continuation list limit",
            code="state_invalid",
        )
    return [core._validate_public_input_text(value, field=field) for value in items]


def _validate_reconcile_public_inputs(args: argparse.Namespace, core) -> dict[str, Any]:
    """Validate all reconcile arguments that do not require continuation state."""

    evidence_refs = _bounded_unique_public_values(
        args.evidence_ref,
        field="evidence_ref",
        core=core,
    )
    effect_keys = _bounded_public_values(args.effect_key, field="effect_key", core=core)
    effect_terminal_statuses = list(args.effect_terminal_status or [])
    effect_external_ids = _bounded_public_values(
        args.effect_external_id,
        field="effect_external_id",
        core=core,
    )
    effect_milestones = _bounded_public_values(
        args.effect_milestone,
        field="effect_milestone",
        core=core,
    )
    effect_evidence_refs = _bounded_unique_public_values(
        args.effect_evidence_ref,
        field="effect_evidence_ref",
        core=core,
    )
    if len(effect_terminal_statuses) > core.MAX_LIST_ITEMS:
        raise core.ContinuationError(
            "effect_terminal_status exceeds the bounded continuation list limit",
            code="state_invalid",
        )

    effect_requested = any(
        (effect_keys, effect_terminal_statuses, effect_external_ids, effect_milestones)
    ) or bool(args.effect_not_started) or bool(args.effect_local_terminal) or bool(effect_evidence_refs)
    if effect_requested:
        if not effect_keys or len(effect_keys) != len(effect_terminal_statuses):
            raise core.ContinuationError(
                "ownerless effect reconciliation requires one terminal status for each effect key",
                code="effect_reconcile_incomplete",
            )
        if args.effect_not_started and (len(effect_keys) != 1 or effect_external_ids):
            raise core.ContinuationError(
                "effect-not-started accepts exactly one effect key and cannot be combined with an external id",
                code="effect_identity_conflict",
            )
        if args.effect_not_started and args.effect_local_terminal:
            raise core.ContinuationError(
                "effect-not-started and effect-local-terminal are mutually exclusive",
                code="effect_identity_conflict",
            )
        if args.effect_local_terminal and effect_external_ids:
            raise core.ContinuationError(
                "effect-local-terminal cannot be combined with an external id",
                code="effect_identity_conflict",
            )
        if not args.effect_not_started and not args.effect_local_terminal and len(effect_external_ids) != len(effect_keys):
            raise core.ContinuationError(
                "ownerless effect reconciliation requires one external id for each effect key unless effect-not-started or effect-local-terminal is asserted",
                code="effect_reconcile_incomplete",
            )
        if effect_milestones and len(effect_milestones) != len(effect_keys):
            raise core.ContinuationError(
                "ownerless effect reconciliation requires either no milestones or one milestone for each effect key",
                code="effect_reconcile_incomplete",
            )

    accepted_head = (
        core._validate_public_input_text(args.accept_head, field="accepted_head")
        if args.accept_head is not None
        else None
    )
    if accepted_head is not None and not _FULL_GIT_OBJECT_ID_RE.fullmatch(accepted_head):
        raise core.ContinuationError(
            "accepted_head must be a full Git object id",
            code="reconcile_accepted_head_invalid",
            exit_code=3,
        )
    reason = (
        core._validate_public_input_text(args.reason, field="reason")
        if args.reason is not None
        else None
    )
    if args.record and reason is None:
        raise core.ContinuationError(
            "reason must be provided when recording reconciliation",
            code="state_invalid",
        )
    return {
        "evidence_refs": evidence_refs,
        "effect_keys": effect_keys,
        "effect_terminal_statuses": effect_terminal_statuses,
        "effect_external_ids": effect_external_ids,
        "effect_milestones": effect_milestones,
        "effect_evidence_refs": effect_evidence_refs,
        "effect_requested": effect_requested,
        "accepted_head": accepted_head,
        "reason": reason,
    }


def continuation_reconcile_command(args: argparse.Namespace) -> int:
    core = _continuation()

    def operation() -> dict[str, Any]:
        validated = _validate_reconcile_public_inputs(args, core)
        root = core._workspace_root(args.path)
        paths = core._paths(root, args.task_id)
        with core._state_lock(paths["lock"]):
            status, observation = reconcile_observation(root, args.task_id)
            evidence_refs = validated["evidence_refs"]
            effect_keys = validated["effect_keys"]
            effect_terminal_statuses = validated["effect_terminal_statuses"]
            effect_external_ids = validated["effect_external_ids"]
            effect_milestones = validated["effect_milestones"]
            effect_evidence_refs = validated["effect_evidence_refs"]
            effect_requested = bool(validated["effect_requested"])
            effect_reconciliations: list[dict[str, Any]] = []
            if effect_requested:
                effects = core._load_effect_journal(paths, status["control"], require_existing=True)
                try:
                    for index, effect_key in enumerate(effect_keys):
                        effect_reconciliations.append(
                            continuation_recovery.build_effect_reconciliation(
                                effects,
                                observation,
                                task_id=str(status["control"]["task_id"]),
                                logical_key=effect_key,
                                external_id=(
                                    None
                                    if args.effect_not_started or args.effect_local_terminal
                                    else effect_external_ids[index]
                                ),
                                terminal_status=str(effect_terminal_statuses[index]),
                                milestone=(
                                    effect_milestones[index]
                                    if effect_milestones
                                    else None
                                ),
                                evidence_refs=effect_evidence_refs,
                                owner_ended=bool(args.owner_ended),
                                not_started=bool(args.effect_not_started),
                                local_terminal=bool(args.effect_local_terminal),
                            )
                        )
                except continuation_recovery.ContinuationRecoveryError as exc:
                    raise core.ContinuationError(str(exc), code=exc.code) from exc
            accepted_head = validated["accepted_head"]
            decision, reasons = continuation_recovery.reconcile_decision(
                status,
                observation,
                owner_ended=bool(args.owner_ended),
                accepted_head=accepted_head,
                evidence_refs=evidence_refs,
                effect_reconciliations=effect_reconciliations,
            )
            result: dict[str, Any] = {
                "status": "reconciled",
                "decision": decision,
                "eligible_for_recover": decision == "eligible",
                "reasons": reasons,
                "observation": observation,
                "assertions": {
                    "owner_ended": bool(args.owner_ended),
                    "accepted_head": accepted_head,
                },
                "evidence_refs": evidence_refs,
                "effect_reconciliations": effect_reconciliations,
                "recorded": False,
            }
            if args.record:
                reason = validated["reason"]
                receipt = {
                    "schema_version": continuation_recovery.RECONCILE_SCHEMA,
                    "receipt_id": str(uuid.uuid4()),
                    "task_id": status["control"]["task_id"],
                    "created_at": core._iso(),
                    "decision": decision,
                    "reasons": reasons,
                    "reason": reason,
                    "evidence_refs": evidence_refs,
                    "assertions": result["assertions"],
                    "observation": observation,
                }
                if effect_reconciliations:
                    receipt["effect_reconciliations"] = effect_reconciliations
                core._write_json(paths["reconcile"], receipt)
                result["recorded"] = True
                result["receipt"] = receipt
            return result

    return core._guarded(args, "continuation reconcile", operation)


def _query_record(runtime_root: Path, locator: str, validator) -> dict[str, Any] | None:
    """Read one exact safe locator, with no lock, scan, mkdir or repair."""
    transaction = continuation_transaction
    path = transaction._resolve_runtime_locator(runtime_root, locator)
    try:
        with path.open("rb") as stream:
            content = stream.read(64 * 1024 + 1)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise transaction.ContinuationLookupIncomplete("query evidence is unreadable", path=path) from exc
    if len(content) > 64 * 1024:
        raise transaction.ContinuationLookupIncomplete("query evidence exceeds the read budget", path=path)
    record, _ = transaction._decode_canonical_record(path, content)
    return validator(record)


def continuation_operation_query_command(args: argparse.Namespace) -> int:
    """Compatibility adapter preserving the recovery-module query seam."""

    return _continuation_operation_query_command_impl(
        args,
        continuation_factory=_continuation,
        query_record=_query_record,
        lock_timeout_seconds=INITIAL_GUARD_RECOVERY_LOCK_TIMEOUT_SECONDS,
    )


def continuation_operation_recover_command(args: argparse.Namespace) -> int:
    """Compatibility adapter preserving current recovery-module seams."""

    return _continuation_operation_recover_command_impl(
        args,
        continuation_factory=_continuation,
        query_record=_query_record,
        task_lock=_initial_guard_recovery_state_lock,
        direct_lookup_operation=continuation_transaction.direct_lookup_operation,
        recover_terminal_own_guard=continuation_transaction.recover_terminal_own_guard,
        recover_original_guard_to_prepared=continuation_transaction.recover_original_guard_to_prepared,
        locked_initial_guard_recovery_context=locked_initial_guard_recovery_context,
        collect_initial_guard_durable_proofs=collect_locked_initial_guard_durable_proofs,
        sample_current_workspace=sample_current_runtime_workspace_evidence,
        verify_legacy_writer_admission=continuation_legacy_writer.verify_legacy_writer_admission,
    )


def register_recovery_parsers(subparsers, add_json_argument) -> None:
    register_operation_parsers(
        subparsers,
        add_json_argument,
        query_handler=continuation_operation_query_command,
        recover_handler=continuation_operation_recover_command,
    )

    reconcile = subparsers.add_parser(
        "reconcile",
        help="classify an interrupted round, including bounded dirty ownership, and optionally record an auditable recovery decision",
        description="Classify an interrupted round using lease/effect/workspace ownership evidence and optionally record an auditable recovery decision.",
    )
    reconcile.add_argument("path", nargs="?", type=Path)
    reconcile.add_argument("--task-id", default=None)
    reconcile.add_argument("--owner-ended", action="store_true")
    reconcile.add_argument("--accept-head", default=None)
    reconcile.add_argument("--evidence-ref", action="append", default=None)
    reconcile.add_argument(
        "--effect-key",
        action="append",
        default=None,
        help="existing deterministic effect key to reconcile from external terminal evidence; repeat with the matching terminal-status/external-id to reconcile multiple effects atomically",
    )
    reconcile.add_argument(
        "--effect-terminal-status",
        action="append",
        choices=tuple(sorted(continuation_rounds.TERMINAL_EFFECT_STATUSES)),
        default=None,
        help="authoritatively observed terminal status for an effect; repeat in the same order as --effect-key",
    )
    reconcile.add_argument(
        "--effect-external-id",
        action="append",
        default=None,
        help="existing durable external identity; repeat in the same order as --effect-key and each value must exactly match the prepared effect",
    )
    reconcile.add_argument(
        "--effect-not-started",
        action="store_true",
        help="assert that a still-prepared effect never crossed the external submission boundary; requires failed status, no external id, and external authority evidence",
    )
    reconcile.add_argument(
        "--effect-local-terminal",
        action="store_true",
        help=(
            "assert that one or more prepared/active effects with no external id are local deterministic actions "
            "whose durable local authority evidence proves terminal completion/failure; unknown effects remain rejected"
        ),
    )
    reconcile.add_argument(
        "--effect-milestone",
        action="append",
        default=None,
        help="compact terminal milestone to record if recovery succeeds; when repeated effect keys are used, provide one milestone per key or omit milestones",
    )
    reconcile.add_argument(
        "--effect-evidence-ref",
        action="append",
        default=None,
        help="external authority evidence for the terminal effect observation; can be repeated",
    )
    reconcile.add_argument("--reason", default=None)
    reconcile.add_argument("--record", action="store_true")
    add_json_argument(reconcile)
    reconcile.set_defaults(func=continuation_reconcile_command)

    recover = subparsers.add_parser(
        "recover",
        help="fence an interrupted owner and transfer evidence-backed WIP using one eligible reconcile receipt",
        description="Fence an interrupted owner and transfer evidence-backed write intent/WIP ownership using one eligible reconcile receipt.",
    )
    recover.add_argument("path", nargs="?", type=Path)
    recover.add_argument("--task-id", default=None)
    recover.add_argument("--reconcile-id", required=True)
    recover.add_argument("--runner-id", required=True)
    recover.add_argument("--ttl-minutes", type=int, default=None)
    add_json_argument(recover)
    recover.set_defaults(func=_continuation().continuation_recover_command)


__all__ = [
    "INITIAL_GUARD_RECOVERY_LOCK_TIMEOUT_SECONDS",
    "InitialGuardRecoveryDurableProofs",
    "InitialGuardRecoveryLockedContext",
    "RUNTIME_GIT_OBSERVATION_MAX_OUTPUT_BYTES",
    "RUNTIME_GIT_OBSERVATION_TIMEOUT_SECONDS",
    "RUNTIME_WORKSPACE_CONTENT_MAX_BYTES",
    "RUNTIME_WORKSPACE_CONTENT_MAX_TOTAL_BYTES",
    "RUNTIME_WORKSPACE_CONTENT_MAX_TOTAL_ENTRIES",
    "RUNTIME_WORKSPACE_CONTENT_TIMEOUT_SECONDS",
    "RuntimeCurrentWorkspaceEvidence",
    "RuntimeWorkspaceContentEvidence",
    "RuntimeWorkspaceObservationError",
    "StableGitHeadIndexObservation",
    "collect_locked_initial_guard_durable_proofs",
    "continuation_reconcile_command",
    "continuation_operation_query_command",
    "continuation_operation_recover_command",
    "locked_initial_guard_recovery_context",
    "prepare_runtime_transaction_guard",
    "publish_runtime_prepared_workspace_binding",
    "refresh_locked_initial_guard_recovery_context",
    "reconcile_observation",
    "register_recovery_parsers",
    "sample_current_runtime_workspace_evidence",
    "sample_runtime_workspace_content_witnesses",
    "sample_stable_git_head_index",
    "validate_runtime_prepared_workspace_binding",
]
