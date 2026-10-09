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
    continuation_recovery,
    continuation_rounds,
    continuation_transaction,
)
from ai_context_framework.commands import continuation_coordination as coordination_commands


_FULL_GIT_OBJECT_ID_RE = re.compile(r"(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})\Z")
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


class RuntimeWorkspaceObservationError(RuntimeError):
    """A read-only runtime Git observation could not be proven stable."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True)
class RuntimeGitStatusCandidate:
    """One strictly parsed porcelain-v2 candidate from a stable observation.

    This remains candidate evidence only.  In particular, it does not carry
    content witnesses and therefore cannot satisfy a workspace fingerprint or
    recovery authorization proof by itself.
    """

    kind: str
    path: str
    raw_path: bytes
    xy: str | None
    submodule: str | None
    modes: tuple[str, ...]
    oids: tuple[str, ...]


@dataclass(frozen=True)
class StableGitHeadIndexObservation:
    """Partial runtime evidence: stable HEAD/index plus raw change candidates."""

    head: str
    index_stage: tuple[continuation_transaction.RuntimeGitIndexStageEntry, ...]
    status_candidates: tuple[RuntimeGitStatusCandidate, ...]
    raw_index: bytes
    raw_flags: bytes
    raw_status: bytes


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
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise RuntimeWorkspaceObservationError(
            "git_timeout", "runtime Git observation exceeded its shared deadline"
        )
    runtime_env = _runtime_git_environment()
    git_executable = "git.exe" if os.name == "nt" else "git"
    creationflags = 0
    popen_platform_kwargs: dict[str, Any] = {}
    windows_job_handle: int | None = None
    if os.name == "nt":
        try:
            windows_job_handle = _create_runtime_git_windows_job()
        except OSError as exc:
            raise RuntimeWorkspaceObservationError(
                "git_unavailable", f"runtime Git observation could not create process job: {exc}"
            ) from exc
        creationflags = (
            subprocess.CREATE_NO_WINDOW
            | subprocess.CREATE_NEW_PROCESS_GROUP
            | _WINDOWS_CREATE_SUSPENDED
        )
    else:
        popen_platform_kwargs["start_new_session"] = True
    process: subprocess.Popen[Any] | None = None
    try:
        process = subprocess.Popen(
            [
                git_executable,
                "--no-optional-locks",
                "-c",
                "core.fsmonitor=false",
                "-C",
                str(root),
                *args,
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
            text=False,
            bufsize=0,
            env=runtime_env,
            creationflags=creationflags,
            **popen_platform_kwargs,
        )
        if windows_job_handle is not None:
            _assign_and_resume_runtime_git_windows_job(windows_job_handle, process)
    except (FileNotFoundError, OSError) as exc:
        if process is not None and process.poll() is None:
            try:
                process.kill()
                process.wait(timeout=1.0)
            except (OSError, subprocess.TimeoutExpired):
                pass
        if windows_job_handle is not None:
            _terminate_and_close_runtime_git_windows_job(windows_job_handle)
            windows_job_handle = None
        raise RuntimeWorkspaceObservationError(
            "git_unavailable", f"runtime Git observation could not start Git: {exc}"
        ) from exc

    # Windows anonymous pipes cannot be selected. Drain both concurrently with
    # unbuffered, bounded reads; never use communicate(), which buffers to EOF.
    # stderr has the same byte budget but retains only the diagnostic prefix.
    captures = (bytearray(), bytearray())
    results: queue.Queue[BaseException | None] = queue.Queue(maxsize=2)
    readers: list[threading.Thread] = []

    def capture(stream: Any, index: int) -> None:
        error: BaseException | None = None
        total = 0
        budget = RUNTIME_GIT_OBSERVATION_MAX_OUTPUT_BYTES
        retained_limit = budget if index == 0 else min(budget, 4096)
        try:
            while True:
                # One sentinel byte distinguishes exactly-at-budget from
                # over-budget without ever reading an unbounded allocation.
                chunk = stream.read(min(64 * 1024, budget - total + 1))
                if not chunk:
                    break
                total += len(chunk)
                if total > budget:
                    name = "stdout" if index == 0 else "stderr"
                    raise RuntimeWorkspaceObservationError(
                        "git_output_over_budget",
                        f"runtime Git observation {name} exceeds the bounded budget",
                    )
                captures[index].extend(chunk[:max(0, retained_limit - len(captures[index]))])
        except BaseException as exc:
            error = exc
        finally:
            results.put(error)

    try:
        for index, stream in enumerate((process.stdout, process.stderr)):
            reader = threading.Thread(target=capture, args=(stream, index), daemon=True)
            reader.start()
            readers.append(reader)
        for _ in readers:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(process.args, remaining)
            try:
                error = results.get(timeout=remaining)
            except queue.Empty as exc:
                raise subprocess.TimeoutExpired(process.args, remaining) from exc
            if error is not None:
                raise error
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired(process.args, remaining)
        process.wait(timeout=remaining)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeWorkspaceObservationError(
            "git_timeout", "runtime Git observation command timed out"
        ) from exc
    except OSError as exc:
        raise RuntimeWorkspaceObservationError(
            "git_unavailable", f"runtime Git observation could not capture Git output: {exc}"
        ) from exc
    finally:
        # Cleanup has its own bounded deadline because the observation deadline
        # may already be exhausted. Windows keeps the child suspended until it
        # is assigned to a kill-on-close Job Object, so descendants stay killable
        # even after the direct root exits. POSIX descendants inherit the child's
        # dedicated process group, which can likewise be killed after root exit.
        cleanup_deadline = time.monotonic() + RUNTIME_GIT_OBSERVATION_CLEANUP_TIMEOUT_SECONDS
        if windows_job_handle is not None:
            _terminate_and_close_runtime_git_windows_job(windows_job_handle)
            windows_job_handle = None
        elif process.poll() is None:
            continuation_execution.terminate_process_tree(
                process,
                timeout_seconds=max(0.05, cleanup_deadline - time.monotonic()),
            )
        elif any(reader.is_alive() for reader in readers):
            import signal

            try:
                os.killpg(process.pid, signal.SIGKILL)
            except (OSError, ProcessLookupError):
                pass
        for stream in (process.stdout, process.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
        for reader in readers:
            remaining = cleanup_deadline - time.monotonic()
            if remaining <= 0:
                break
            reader.join(timeout=remaining)
        if process.poll() is None:
            remaining = cleanup_deadline - time.monotonic()
            if remaining > 0:
                try:
                    process.wait(timeout=remaining)
                except (OSError, subprocess.TimeoutExpired):
                    pass

    if process.returncode != 0:
        stderr = captures[1].decode("utf-8", errors="backslashreplace")
        raise RuntimeWorkspaceObservationError(
            "git_failed",
            f"runtime Git observation command failed with exit {process.returncode}: {stderr}",
        )
    return bytes(captures[0])


def _parse_runtime_git_head(raw: bytes) -> str:
    if raw.endswith(b"\r\n"):
        token = raw[:-2]
    elif raw.endswith(b"\n"):
        token = raw[:-1]
    else:
        raise RuntimeWorkspaceObservationError(
            "git_output_invalid", "runtime Git HEAD output is missing its line terminator"
        )
    if not token or b"\r" in token or b"\n" in token:
        raise RuntimeWorkspaceObservationError(
            "git_output_invalid", "runtime Git HEAD output contains extra lines"
        )
    try:
        head = token.decode("ascii")
    except UnicodeDecodeError as exc:
        raise RuntimeWorkspaceObservationError(
            "git_output_invalid", "runtime Git HEAD output is not ASCII"
        ) from exc
    if _FULL_GIT_OBJECT_ID_RE.fullmatch(head) is None or head.lower() != head:
        raise RuntimeWorkspaceObservationError(
            "git_output_invalid", "runtime Git HEAD is not a full lowercase object id"
        )
    return head


def _parse_runtime_status_path(raw_path: bytes, *, label: str) -> str:
    if not raw_path:
        raise RuntimeWorkspaceObservationError(
            "git_output_invalid", f"{label} has an empty path"
        )
    try:
        path = raw_path.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise RuntimeWorkspaceObservationError(
            "git_output_invalid", f"{label} path is not strict UTF-8"
        ) from exc
    if path.encode("utf-8") != raw_path:
        raise RuntimeWorkspaceObservationError(
            "git_output_invalid", f"{label} path does not round-trip to observed bytes"
        )
    try:
        return continuation_transaction._require_workspace_path(path, label=label)
    except continuation_transaction.ContinuationCanonicalJsonError as exc:
        raise RuntimeWorkspaceObservationError("git_output_invalid", str(exc)) from exc


def _parse_runtime_status_mode(raw: bytes, *, label: str) -> str:
    try:
        mode = raw.decode("ascii")
    except UnicodeDecodeError as exc:
        raise RuntimeWorkspaceObservationError(
            "git_output_invalid", f"{label} mode is not ASCII"
        ) from exc
    if mode == "160000":
        raise RuntimeWorkspaceObservationError(
            "git_output_invalid",
            "Protocol v2 runtime workspace observation rejects Git gitlinks",
        )
    if mode not in {"000000", "100644", "100755", "120000"}:
        raise RuntimeWorkspaceObservationError(
            "git_output_invalid", f"{label} mode is unsupported"
        )
    return mode


def _parse_runtime_status_oid(raw: bytes, *, oid_length: int, label: str) -> str:
    try:
        oid = raw.decode("ascii")
    except UnicodeDecodeError as exc:
        raise RuntimeWorkspaceObservationError(
            "git_output_invalid", f"{label} oid is not ASCII"
        ) from exc
    if (
        len(oid) != oid_length
        or _FULL_GIT_OBJECT_ID_RE.fullmatch(oid) is None
        or oid.lower() != oid
    ):
        raise RuntimeWorkspaceObservationError(
            "git_output_invalid", f"{label} oid does not match the repository object format"
        )
    return oid


def _validate_runtime_status_mode_oid_pairs(
    modes: tuple[str, ...],
    oids: tuple[str, ...],
    *,
    label: str,
) -> None:
    """Reject impossible porcelain-v2 tree/index stage mode/OID pairs.

    Git uses an all-zero object id for an absent tree/index stage.  Accepting a
    zero mode paired with a non-zero object id (or the inverse) would turn
    internally contradictory status metadata into candidate evidence.  The
    working-tree mode has no corresponding object id and is intentionally not
    checked here.
    """

    if len(modes) < len(oids):
        raise RuntimeWorkspaceObservationError(
            "git_output_invalid", f"{label} has incomplete mode/OID metadata"
        )
    for slot, (mode, oid) in enumerate(zip(modes, oids, strict=True)):
        oid_is_zero = not oid.strip("0")
        mode_is_zero = mode == "000000"
        if mode_is_zero != oid_is_zero:
            raise RuntimeWorkspaceObservationError(
                "git_output_invalid",
                f"{label} mode/OID slot {slot} is internally inconsistent",
            )


def parse_runtime_git_status_candidates(
    raw: bytes,
    *,
    head: str,
) -> tuple[RuntimeGitStatusCandidate, ...]:
    """Parse the expected ``git status --porcelain=v2 -z`` candidate subset.

    The sampler deliberately invokes Git with ``--no-renames`` and does not
    request ignored files.  Consequently rename/copy (``2``), ignored
    (``!``), headers, submodule state, and unknown record types fail closed
    rather than being silently discarded.  Parsed records still contain no
    file-content witness and are not a complete Protocol-v2 workspace proof.
    """

    if not isinstance(raw, bytes):
        raise RuntimeWorkspaceObservationError(
            "git_output_invalid", "runtime Git status observation must be bytes"
        )
    if not isinstance(head, str) or _FULL_GIT_OBJECT_ID_RE.fullmatch(head) is None or head.lower() != head:
        raise RuntimeWorkspaceObservationError(
            "git_output_invalid", "runtime Git HEAD must be full lowercase hex"
        )
    if raw and not raw.endswith(b"\x00"):
        raise RuntimeWorkspaceObservationError(
            "git_output_invalid", "runtime Git status observation is truncated"
        )

    oid_length = len(head)
    records = raw[:-1].split(b"\x00") if raw else []
    parsed: list[RuntimeGitStatusCandidate] = []
    seen_roles: set[tuple[str, str]] = set()
    candidates_by_path: dict[str, list[RuntimeGitStatusCandidate]] = {}
    alias_spellings: dict[str, str] = {}

    for index, record in enumerate(records):
        if not record:
            raise RuntimeWorkspaceObservationError(
                "git_output_invalid", "runtime Git status contains an empty record"
            )
        label = f"runtime Git status record {index}"
        kind: str
        xy: str | None
        submodule: str | None
        modes: tuple[str, ...]
        oids: tuple[str, ...]

        if record.startswith(b"1 "):
            parts = record.split(b" ", 8)
            if len(parts) != 9 or parts[0] != b"1":
                raise RuntimeWorkspaceObservationError(
                    "git_output_invalid", f"{label} tracked metadata is malformed"
                )
            try:
                xy = parts[1].decode("ascii")
                submodule = parts[2].decode("ascii")
            except UnicodeDecodeError as exc:
                raise RuntimeWorkspaceObservationError(
                    "git_output_invalid", f"{label} tracked metadata is not ASCII"
                ) from exc
            if (
                len(xy) != 2
                or any(char not in ".MADT" for char in xy)
                or xy in {"..", "AA", "DD"}
            ):
                raise RuntimeWorkspaceObservationError(
                    "git_output_invalid", f"{label} tracked XY status is unsupported"
                )
            if submodule != "N...":
                raise RuntimeWorkspaceObservationError(
                    "git_output_invalid", f"{label} contains unsupported submodule state"
                )
            modes = tuple(
                _parse_runtime_status_mode(value, label=label) for value in parts[3:6]
            )
            oids = tuple(
                _parse_runtime_status_oid(value, oid_length=oid_length, label=label)
                for value in parts[6:8]
            )
            _validate_runtime_status_mode_oid_pairs(modes[:2], oids, label=label)
            raw_path = parts[8]
            kind = "tracked"
        elif record.startswith(b"u "):
            parts = record.split(b" ", 10)
            if len(parts) != 11 or parts[0] != b"u":
                raise RuntimeWorkspaceObservationError(
                    "git_output_invalid", f"{label} unmerged metadata is malformed"
                )
            try:
                xy = parts[1].decode("ascii")
                submodule = parts[2].decode("ascii")
            except UnicodeDecodeError as exc:
                raise RuntimeWorkspaceObservationError(
                    "git_output_invalid", f"{label} unmerged metadata is not ASCII"
                ) from exc
            if xy not in {"DD", "AU", "UD", "UA", "DU", "AA", "UU"}:
                raise RuntimeWorkspaceObservationError(
                    "git_output_invalid", f"{label} unmerged XY status is unsupported"
                )
            if submodule != "N...":
                raise RuntimeWorkspaceObservationError(
                    "git_output_invalid", f"{label} contains unsupported submodule state"
                )
            modes = tuple(
                _parse_runtime_status_mode(value, label=label) for value in parts[3:7]
            )
            oids = tuple(
                _parse_runtime_status_oid(value, oid_length=oid_length, label=label)
                for value in parts[7:10]
            )
            _validate_runtime_status_mode_oid_pairs(modes[:3], oids, label=label)
            raw_path = parts[10]
            kind = "unmerged"
        elif record.startswith(b"? "):
            kind = "untracked"
            xy = None
            submodule = None
            modes = ()
            oids = ()
            raw_path = record[2:]
        elif record.startswith(b"2 "):
            raise RuntimeWorkspaceObservationError(
                "git_output_invalid",
                f"{label} unexpectedly contains rename/copy output despite --no-renames",
            )
        elif record.startswith(b"! "):
            raise RuntimeWorkspaceObservationError(
                "git_output_invalid", f"{label} unexpectedly contains an ignored-file record"
            )
        else:
            raise RuntimeWorkspaceObservationError(
                "git_output_invalid", f"{label} has an unsupported porcelain-v2 record type"
            )

        path = _parse_runtime_status_path(raw_path, label=label)
        alias = path.casefold()
        prior = alias_spellings.get(alias)
        if prior is not None and prior != path:
            raise RuntimeWorkspaceObservationError(
                "git_output_invalid",
                f"runtime Git status contains a Windows case-fold alias: {prior!r} / {path!r}",
            )
        role_key = (path, kind)
        if role_key in seen_roles:
            raise RuntimeWorkspaceObservationError(
                "git_output_invalid", "runtime Git status contains a duplicate logical role"
            )
        candidate = RuntimeGitStatusCandidate(
            kind=kind,
            path=path,
            raw_path=raw_path,
            xy=xy,
            submodule=submodule,
            modes=modes,
            oids=oids,
        )
        same_path = candidates_by_path.get(path, [])
        if same_path:
            if len(same_path) != 1:
                raise RuntimeWorkspaceObservationError(
                    "git_output_invalid", "runtime Git status contains an ambiguous logical path"
                )
            prior_candidate = same_path[0]
            pair = {prior_candidate.kind, candidate.kind}
            tracked = (
                candidate
                if candidate.kind == "tracked"
                else prior_candidate
                if prior_candidate.kind == "tracked"
                else None
            )
            if pair != {"tracked", "untracked"} or tracked is None or tracked.xy != "D.":
                raise RuntimeWorkspaceObservationError(
                    "git_output_invalid", "runtime Git status contains an ambiguous logical path"
                )
        alias_spellings[alias] = path
        seen_roles.add(role_key)
        candidates_by_path.setdefault(path, []).append(candidate)
        parsed.append(candidate)

    parsed.sort(key=lambda candidate: (candidate.raw_path, candidate.kind))
    return tuple(parsed)


def _validate_runtime_git_index_flags(
    raw: bytes,
    index_stage: tuple[continuation_transaction.RuntimeGitIndexStageEntry, ...],
) -> None:
    """Fail closed on hidden index flags and incomplete tracked-path coverage.

    ``ls-files --stage`` does not expose assume-unchanged / skip-worktree.
    Their ``ls-files -v`` tags can hide changed tracked bytes from porcelain
    status, so only the ordinary uppercase H tag is accepted.  Compare the
    complete path multiset with the stage-index entries, not merely a subset.
    """

    if raw and not raw.endswith(b"\x00"):
        raise RuntimeWorkspaceObservationError(
            "git_output_invalid", "runtime Git index flags output is truncated"
        )
    observed_paths: list[str] = []
    for record in raw[:-1].split(b"\x00") if raw else []:
        if len(record) < 3 or record[1:2] != b" ":
            raise RuntimeWorkspaceObservationError(
                "git_output_invalid", "runtime Git index flags record is malformed"
            )
        path = _parse_runtime_status_path(record[2:], label="runtime Git index flags")
        if record[:1] != b"H":
            raise RuntimeWorkspaceObservationError(
                "git_index_flags_unsafe",
                f"runtime Git index flags hide or alter tracked worktree observation: {path}",
            )
        observed_paths.append(path)
    if sorted(observed_paths) != sorted(entry.path for entry in index_stage):
        raise RuntimeWorkspaceObservationError(
            "git_output_invalid", "runtime Git index flags do not cover exactly the staged index paths"
        )


def sample_stable_git_head_index(root: Path) -> StableGitHeadIndexObservation:
    """Observe a bounded H1/I1/V1/S1 -> H2/tree/I2/V2/S2 -> H3 Git window.

    Equality of repeated reads rejects observable HEAD, index, index-flag,
    and status drift during this window.  It does not exclude A -> B -> A ABA
    changes between reads, nor same-status exact-content changes.  The fixed
    HEAD tree is also checked so a staged deletion cannot hide a
    Protocol-v2-forbidden gitlink.  ``raw_status`` remains an exact
    porcelain-v2 NUL-framed candidate enumeration only; this helper does not
    prove content witnesses, rename/copy semantics, symlink/stat-only state,
    or concurrent-writer exclusion.
    """

    root = Path(root).resolve(strict=True)
    if not root.is_dir():
        raise RuntimeWorkspaceObservationError(
            "repository_invalid", "runtime Git observation root is not a directory"
        )
    deadline = time.monotonic() + RUNTIME_GIT_OBSERVATION_TIMEOUT_SECONDS
    prefix = _run_runtime_git_bytes(
        root,
        ("rev-parse", "--show-prefix"),
        deadline=deadline,
    )
    if prefix not in {b"\n", b"\r\n"}:
        raise RuntimeWorkspaceObservationError(
            "repository_not_toplevel",
            "runtime Git observation must start at the worktree top-level",
        )

    def read_head() -> str:
        return _parse_runtime_git_head(
            _run_runtime_git_bytes(
                root,
                ("rev-parse", "--verify", "--end-of-options", "HEAD^{commit}"),
                deadline=deadline,
            )
        )

    def read_index() -> bytes:
        return _run_runtime_git_bytes(
            root,
            ("ls-files", "--stage", "--full-name", "-z", "--"),
            deadline=deadline,
        )

    def read_flags() -> bytes:
        return _run_runtime_git_bytes(
            root,
            ("ls-files", "-v", "-z", "--full-name", "--"),
            deadline=deadline,
        )

    def read_status() -> bytes:
        return _run_runtime_git_bytes(
            root,
            (
                "status",
                "--porcelain=v2",
                "-z",
                "--untracked-files=all",
                "--ignore-submodules=none",
                "--no-renames",
            ),
            deadline=deadline,
        )

    head1 = read_head()
    index1 = read_index()
    flags1 = read_flags()
    status1 = read_status()
    head2 = read_head()
    head_tree = _run_runtime_git_bytes(
        root,
        ("ls-tree", "-r", "-z", "--full-tree", head1, "--"),
        deadline=deadline,
    )
    index2 = read_index()
    flags2 = read_flags()
    status2 = read_status()
    head3 = read_head()
    if (
        head1 != head2
        or head1 != head3
        or index1 != index2
        or flags1 != flags2
        or status1 != status2
    ):
        raise RuntimeWorkspaceObservationError(
            "changed_during_sample", "runtime Git HEAD/index/flags/status changed during observation"
        )
    try:
        index_stage = continuation_transaction.parse_runtime_git_index_stage(
            index1, head=head1
        )
        continuation_transaction.validate_runtime_git_head_tree(head_tree, head=head1)
    except continuation_transaction.ContinuationCanonicalJsonError as exc:
        raise RuntimeWorkspaceObservationError(
            "git_output_invalid", str(exc)
        ) from exc
    _validate_runtime_git_index_flags(flags1, index_stage)
    status_candidates = parse_runtime_git_status_candidates(status1, head=head1)
    return StableGitHeadIndexObservation(
        head=head1,
        index_stage=index_stage,
        status_candidates=status_candidates,
        raw_index=index1,
        raw_flags=flags1,
        raw_status=status1,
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
    """Build typed exact-content evidence from the current stable Git view."""

    _require_runtime_workspace_deadline(deadline)
    candidates = observation.status_candidates
    if any(candidate.kind == "unmerged" for candidate in candidates):
        raise RuntimeWorkspaceObservationError(
            "workspace_status_unsupported", "runtime workspace contains an unmerged path"
        )

    stage_zero = {entry.path: entry for entry in observation.index_stage if entry.stage == 0}
    node_cache: dict[str, tuple[str, bytes | None, str | None]] = {}

    def read_node(path: str) -> tuple[str, bytes | None, str | None]:
        cached = node_cache.get(path)
        if cached is None:
            cached = _runtime_workspace_node(root, path, deadline=deadline, budget=budget)
            node_cache[path] = cached
        return cached

    tracked_records: list[dict[str, Any]] = []
    stat_only_paths: set[str] = set()
    tracked_candidates = sorted(
        (candidate for candidate in candidates if candidate.kind == "tracked"),
        key=lambda candidate: candidate.path.encode("utf-8"),
    )
    for candidate in tracked_candidates:
        _require_runtime_workspace_deadline(deadline)
        path = candidate.path
        if candidate.xy is None or len(candidate.modes) != 3 or len(candidate.oids) != 2:
            raise RuntimeWorkspaceObservationError(
                "workspace_status_unsupported",
                f"runtime tracked path lacks ordinary status metadata: {path}",
            )
        head_mode, index_mode, worktree_mode = candidate.modes
        head_oid, index_oid = candidate.oids
        staged_bytes: bytes | None = None
        if index_mode != "000000":
            indexed = stage_zero.get(path)
            if indexed is None or indexed.mode != index_mode or indexed.oid != index_oid:
                raise RuntimeWorkspaceObservationError(
                    "workspace_binding_mismatch",
                    f"runtime index entry disagrees with status metadata: {path}",
                )
            staged_bytes = _runtime_staged_blob(
                root,
                index_oid,
                deadline=deadline,
                budget=budget,
            )

        unstaged_bytes: bytes | None = None
        if worktree_mode != "000000":
            node_kind, node_bytes, _ = read_node(path)
            expected_kind = "symlink" if worktree_mode == "120000" else "file"
            if node_kind != expected_kind or node_bytes is None:
                raise RuntimeWorkspaceObservationError(
                    "workspace_binding_mismatch",
                    f"runtime worktree node type does not match Git status: {path}",
                )
            unstaged_bytes = node_bytes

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

        tracked_records.append(
            {
                "path": path,
                "staged_bytes": staged_bytes,
                "unstaged_bytes": unstaged_bytes,
            }
        )

    untracked_records: list[dict[str, Any]] = []
    untracked_candidates = sorted(
        (candidate for candidate in candidates if candidate.kind == "untracked"),
        key=lambda candidate: candidate.path.encode("utf-8"),
    )
    for candidate in untracked_candidates:
        _require_runtime_workspace_deadline(deadline)
        node_kind, node_bytes, target = read_node(candidate.path)
        if node_kind == "file":
            if node_bytes is None or target is not None:
                raise RuntimeWorkspaceObservationError(
                    "workspace_binding_mismatch",
                    f"runtime untracked file evidence is invalid: {candidate.path}",
                )
        elif node_kind == "symlink":
            if node_bytes is None or target is None:
                raise RuntimeWorkspaceObservationError(
                    "workspace_binding_mismatch",
                    f"runtime untracked symlink evidence is invalid: {candidate.path}",
                )
        else:
            raise RuntimeWorkspaceObservationError(
                "workspace_path_unsupported",
                f"runtime untracked node type is unsupported: {candidate.path}",
            )
        untracked_records.append(
            {
                "path": candidate.path,
                "kind": node_kind,
                "content": node_bytes,
                "target": target,
            }
        )

    tracked_by_path = {candidate.path: candidate for candidate in tracked_candidates}
    possible_symlinks = {
        entry.path for entry in observation.index_stage if entry.stage == 0 and entry.mode == "120000"
    }
    possible_symlinks.update(
        candidate.path
        for candidate in tracked_candidates
        if len(candidate.modes) == 3 and candidate.modes[2] == "120000"
    )
    current_symlinks: dict[str, str] = {}
    for path in sorted(possible_symlinks, key=lambda value: value.encode("utf-8")):
        _require_runtime_workspace_deadline(deadline)
        candidate = tracked_by_path.get(path)
        if candidate is not None and len(candidate.modes) == 3 and candidate.modes[2] != "120000":
            continue
        try:
            node_kind, _, target = read_node(path)
        except RuntimeWorkspaceObservationError:
            if candidate is not None and len(candidate.modes) == 3 and candidate.modes[2] == "000000":
                continue
            raise
        if node_kind != "symlink" or target is None:
            raise RuntimeWorkspaceObservationError(
                "workspace_binding_mismatch",
                f"runtime tracked symlink is not a symlink: {path}",
            )
        current_symlinks[path] = target

    tracked_dirty: list[dict[str, Any]] = []
    untracked: list[dict[str, Any]] = []
    witnesses: dict[tuple[str, int, str], bytes] = {}
    for index, record in enumerate(tracked_records):
        staged_bytes = record["staged_bytes"]
        unstaged_bytes = record["unstaged_bytes"]
        tracked_dirty.append(
            {
                "path": record["path"],
                "staged_state": "present" if staged_bytes is not None else "absent",
                "staged_digest": (
                    continuation_transaction.workspace_content_digest(staged_bytes)
                    if staged_bytes is not None
                    else None
                ),
                "unstaged_state": "present" if unstaged_bytes is not None else "absent",
                "unstaged_digest": (
                    continuation_transaction.workspace_content_digest(unstaged_bytes)
                    if unstaged_bytes is not None
                    else None
                ),
            }
        )
        if staged_bytes is not None:
            witnesses[("tracked_dirty", index, "staged_digest")] = staged_bytes
        if unstaged_bytes is not None:
            witnesses[("tracked_dirty", index, "unstaged_digest")] = unstaged_bytes

    for index, record in enumerate(untracked_records):
        content = record["content"]
        kind = record["kind"]
        untracked.append(
            {
                "path": record["path"],
                "kind": kind,
                "content_digest": (
                    continuation_transaction.workspace_content_digest(content)
                    if kind == "file" and content is not None
                    else None
                ),
                "symlink_target": record["target"] if kind == "symlink" else None,
            }
        )
        if kind == "file":
            assert isinstance(content, bytes)
            witnesses[("untracked", index, "content_digest")] = content

    components = {
        "schema_version": "acf.continuation.workspace-components.v1",
        "snapshot_version": 1,
        "head": observation.head,
        "index_stage": [
            {"path": entry.path, "mode": entry.mode, "oid": entry.oid, "stage": entry.stage}
            for entry in observation.index_stage
        ],
        "tracked_dirty": tracked_dirty,
        "untracked": untracked,
        "rename_copy": [],
        "symlink": [
            {"path": path, "target": current_symlinks[path]}
            for path in sorted(current_symlinks, key=lambda value: value.encode("utf-8"))
        ],
        "stat_only": [
            {"path": path}
            for path in sorted(stat_only_paths, key=lambda value: value.encode("utf-8"))
        ],
        "submodule": [],
        "sampled_at": sampled_at,
    }
    try:
        validated = continuation_transaction.validate_workspace_components(
            components,
            content_witnesses=witnesses,
        )
    except continuation_transaction.ContinuationCanonicalJsonError as exc:
        raise RuntimeWorkspaceObservationError(
            "workspace_binding_mismatch",
            str(exc),
        ) from exc
    _require_runtime_workspace_deadline(deadline)
    return validated, witnesses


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


def register_recovery_parsers(subparsers, add_json_argument) -> None:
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
