"""Dependency-light runtime workspace observation contracts.

This module owns byte-faithful Git index and HEAD-tree parsing used by
Protocol v2 workspace observation.  It deliberately depends only on the
standard library and shared continuation contracts so the transaction facade
and command layer can reuse the same objects without a reverse import.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

from ai_context_framework.continuation_transaction_contracts import (
    ContinuationCanonicalJsonError,
    ContinuationImmutableConflict,
    _EXPECTED_HEAD_RE,
    _WINDOWS_RESERVED_BASENAMES,
    _require_digest,
    _require_exact_fields,
    _require_timestamp,
    canonical_domain_digest,
    canonical_json_bytes,
    canonical_projection_digest,
    validate_transaction_package,
    workspace_content_digest,
)


@dataclass(frozen=True)
class RuntimeGitIndexStageEntry:
    """One byte-faithful Git index entry from a runtime observation.

    This is deliberately not a ``workspace-components.v1`` record.  It is a
    partial runtime observation that can later feed the complete workspace
    sampler without accidentally granting recovery authority on its own.
    """

    path: str
    raw_path: bytes
    mode: str
    oid: str
    stage: int


_FULL_GIT_OBJECT_ID_RE = re.compile(r"(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})\Z")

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
    index_stage: tuple[RuntimeGitIndexStageEntry, ...]
    status_candidates: tuple[RuntimeGitStatusCandidate, ...]
    raw_index: bytes
    raw_flags: bytes
    raw_status: bytes

def _require_workspace_path(value: Any, *, label: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 4096:
        raise ContinuationCanonicalJsonError(
            f"{label} must be a non-empty repository-relative path up to 4096 characters"
        )
    if value.startswith(("/", "\\")) or "\\" in value or ":" in value or "\x00" in value:
        raise ContinuationCanonicalJsonError(f"{label} is not a safe repository-relative path")
    segments = value.split("/")
    for segment in segments:
        if not segment or segment in {".", ".."} or segment.endswith((".", " ")):
            raise ContinuationCanonicalJsonError(f"{label} contains an unsafe path segment")
        basename = segment.split(".", 1)[0].upper()
        if basename in _WINDOWS_RESERVED_BASENAMES:
            raise ContinuationCanonicalJsonError(f"{label} uses a Windows reserved device name")
    return value


def _workspace_path_sort_key(value: str) -> bytes:
    return value.encode("utf-8")


def parse_runtime_git_index_stage(
    raw: bytes,
    *,
    head: str,
) -> tuple[RuntimeGitIndexStageEntry, ...]:
    """Parse ``git ls-files --stage -z`` without lossy path decoding.

    The parser accepts only the subset of index modes Protocol v2 can later
    represent.  Gitlinks and sparse-directory entries fail closed instead of
    being filtered from the observation.
    """

    if not isinstance(raw, bytes):
        raise ContinuationCanonicalJsonError("runtime Git index observation must be bytes")
    if not isinstance(head, str) or _EXPECTED_HEAD_RE.fullmatch(head) is None:
        raise ContinuationCanonicalJsonError("runtime Git HEAD must be lowercase 40-64 hex")
    if raw and not raw.endswith(b"\x00"):
        raise ContinuationCanonicalJsonError("runtime Git index observation is truncated")

    oid_length = len(head)
    alias_spellings: dict[str, str] = {}
    logical_keys: set[tuple[str, int]] = set()
    parsed: list[RuntimeGitIndexStageEntry] = []
    records = raw[:-1].split(b"\x00") if raw else []
    for index, record in enumerate(records):
        if not record:
            raise ContinuationCanonicalJsonError("runtime Git index contains an empty record")
        try:
            metadata, raw_path = record.split(b"\t", 1)
        except ValueError as exc:
            raise ContinuationCanonicalJsonError(
                f"runtime Git index record {index} is missing its path separator"
            ) from exc
        if not raw_path:
            raise ContinuationCanonicalJsonError(
                f"runtime Git index record {index} has an empty path"
            )
        try:
            metadata_text = metadata.decode("ascii")
        except UnicodeDecodeError as exc:
            raise ContinuationCanonicalJsonError(
                f"runtime Git index record {index} metadata is not ASCII"
            ) from exc
        metadata_parts = metadata_text.split(" ")
        if len(metadata_parts) != 3 or any(not part for part in metadata_parts):
            raise ContinuationCanonicalJsonError(
                f"runtime Git index record {index} metadata is malformed"
            )
        mode, oid, stage_text = metadata_parts
        if mode == "160000":
            raise ContinuationCanonicalJsonError(
                "Protocol v2 runtime workspace observation rejects Git gitlinks"
            )
        if mode not in {"100644", "100755", "120000"}:
            raise ContinuationCanonicalJsonError("runtime Git index mode is unsupported")
        if len(oid) != oid_length or _EXPECTED_HEAD_RE.fullmatch(oid) is None:
            raise ContinuationCanonicalJsonError(
                "runtime Git index oid does not match the repository object format"
            )
        if stage_text not in {"0", "1", "2", "3"}:
            raise ContinuationCanonicalJsonError("runtime Git index stage is invalid")
        stage = int(stage_text)
        try:
            path = raw_path.decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            raise ContinuationCanonicalJsonError(
                f"runtime Git index record {index} path is not strict UTF-8"
            ) from exc
        if path.encode("utf-8") != raw_path:
            raise ContinuationCanonicalJsonError(
                f"runtime Git index record {index} path does not round-trip to the observed bytes"
            )
        path = _require_workspace_path(path, label=f"runtime Git index record {index} path")
        alias = path.casefold()
        prior = alias_spellings.get(alias)
        if prior is not None and prior != path:
            raise ContinuationCanonicalJsonError(
                f"runtime Git index contains a Windows case-fold alias: {prior!r} / {path!r}"
            )
        alias_spellings[alias] = path
        logical_key = (path, stage)
        if logical_key in logical_keys:
            raise ContinuationCanonicalJsonError(
                "runtime Git index contains a duplicate (path, stage) entry"
            )
        logical_keys.add(logical_key)
        parsed.append(
            RuntimeGitIndexStageEntry(
                path=path,
                raw_path=raw_path,
                mode=mode,
                oid=oid,
                stage=stage,
            )
        )

    parsed.sort(key=lambda entry: (entry.raw_path, entry.stage))
    return tuple(parsed)


def validate_runtime_git_head_tree(raw: bytes, *, head: str) -> None:
    """Validate a fixed-HEAD ``git ls-tree -r -z`` for unsupported gitlinks."""

    if not isinstance(raw, bytes):
        raise ContinuationCanonicalJsonError("runtime Git HEAD tree observation must be bytes")
    if not isinstance(head, str) or _EXPECTED_HEAD_RE.fullmatch(head) is None:
        raise ContinuationCanonicalJsonError("runtime Git HEAD must be lowercase 40-64 hex")
    if raw and not raw.endswith(b"\x00"):
        raise ContinuationCanonicalJsonError("runtime Git HEAD tree observation is truncated")

    oid_length = len(head)
    alias_spellings: dict[str, str] = {}
    records = raw[:-1].split(b"\x00") if raw else []
    for index, record in enumerate(records):
        if not record:
            raise ContinuationCanonicalJsonError("runtime Git HEAD tree contains an empty record")
        try:
            metadata, raw_path = record.split(b"\t", 1)
        except ValueError as exc:
            raise ContinuationCanonicalJsonError(
                f"runtime Git HEAD tree record {index} is missing its path separator"
            ) from exc
        try:
            metadata_text = metadata.decode("ascii")
        except UnicodeDecodeError as exc:
            raise ContinuationCanonicalJsonError(
                f"runtime Git HEAD tree record {index} metadata is not ASCII"
            ) from exc
        metadata_parts = metadata_text.split(" ")
        if len(metadata_parts) != 3 or any(not part for part in metadata_parts):
            raise ContinuationCanonicalJsonError(
                f"runtime Git HEAD tree record {index} metadata is malformed"
            )
        mode, object_type, oid = metadata_parts
        if mode == "160000" or object_type == "commit":
            raise ContinuationCanonicalJsonError(
                "Protocol v2 runtime workspace observation rejects Git gitlinks"
            )
        if mode not in {"100644", "100755", "120000"} or object_type != "blob":
            raise ContinuationCanonicalJsonError("runtime Git HEAD tree entry is unsupported")
        if len(oid) != oid_length or _EXPECTED_HEAD_RE.fullmatch(oid) is None:
            raise ContinuationCanonicalJsonError(
                "runtime Git HEAD tree oid does not match the repository object format"
            )
        try:
            path = raw_path.decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            raise ContinuationCanonicalJsonError(
                f"runtime Git HEAD tree record {index} path is not strict UTF-8"
            ) from exc
        if path.encode("utf-8") != raw_path:
            raise ContinuationCanonicalJsonError(
                f"runtime Git HEAD tree record {index} path does not round-trip"
            )
        path = _require_workspace_path(path, label=f"runtime Git HEAD tree record {index} path")
        alias = path.casefold()
        prior = alias_spellings.get(alias)
        if prior is not None and prior != path:
            raise ContinuationCanonicalJsonError(
                f"runtime Git HEAD tree contains a Windows case-fold alias: {prior!r} / {path!r}"
            )
        alias_spellings[alias] = path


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
        return _require_workspace_path(path, label=label)
    except ContinuationCanonicalJsonError as exc:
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
    index_stage: tuple[RuntimeGitIndexStageEntry, ...],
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


def _run_runtime_git_bytes(
    root: Path,
    args: tuple[str, ...],
    *,
    deadline: float,
    os_module: Any,
    monotonic: Callable[[], float],
    subprocess_module: Any,
    queue_module: Any,
    threading_module: Any,
    runtime_git_environment: Callable[[], dict[str, str]],
    create_windows_job: Callable[[], int],
    assign_and_resume_windows_job: Callable[[int, Any], None],
    terminate_and_close_windows_job: Callable[[int], None],
    terminate_process_tree: Callable[..., None],
    windows_create_suspended: int,
    max_output_bytes: int,
    cleanup_timeout_seconds: float,
) -> bytes:
    """Capture one bounded Git command using caller-injected runtime seams."""

    remaining = deadline - monotonic()
    if remaining <= 0:
        raise RuntimeWorkspaceObservationError(
            "git_timeout", "runtime Git observation exceeded its shared deadline"
        )
    runtime_env = runtime_git_environment()
    git_executable = "git.exe" if os_module.name == "nt" else "git"
    creationflags = 0
    popen_platform_kwargs: dict[str, Any] = {}
    windows_job_handle: int | None = None
    if os_module.name == "nt":
        try:
            windows_job_handle = create_windows_job()
        except OSError as exc:
            raise RuntimeWorkspaceObservationError(
                "git_unavailable", f"runtime Git observation could not create process job: {exc}"
            ) from exc
        creationflags = (
            subprocess_module.CREATE_NO_WINDOW
            | subprocess_module.CREATE_NEW_PROCESS_GROUP
            | windows_create_suspended
        )
    else:
        popen_platform_kwargs["start_new_session"] = True
    process: Any | None = None
    try:
        process = subprocess_module.Popen(
            [
                git_executable,
                "--no-optional-locks",
                "-c",
                "core.fsmonitor=false",
                "-C",
                str(root),
                *args,
            ],
            stdin=subprocess_module.DEVNULL,
            stdout=subprocess_module.PIPE,
            stderr=subprocess_module.PIPE,
            shell=False,
            text=False,
            bufsize=0,
            env=runtime_env,
            creationflags=creationflags,
            **popen_platform_kwargs,
        )
        if windows_job_handle is not None:
            assign_and_resume_windows_job(windows_job_handle, process)
    except (FileNotFoundError, OSError) as exc:
        if process is not None and process.poll() is None:
            try:
                process.kill()
                process.wait(timeout=1.0)
            except (OSError, subprocess_module.TimeoutExpired):
                pass
        if windows_job_handle is not None:
            terminate_and_close_windows_job(windows_job_handle)
            windows_job_handle = None
        raise RuntimeWorkspaceObservationError(
            "git_unavailable", f"runtime Git observation could not start Git: {exc}"
        ) from exc

    # Windows anonymous pipes cannot be selected. Drain both concurrently with
    # unbuffered, bounded reads; never use communicate(), which buffers to EOF.
    # stderr has the same byte budget but retains only the diagnostic prefix.
    captures = (bytearray(), bytearray())
    results = queue_module.Queue(maxsize=2)
    readers: list[Any] = []

    def capture(stream: Any, index: int) -> None:
        error: BaseException | None = None
        total = 0
        budget = max_output_bytes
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
            reader = threading_module.Thread(target=capture, args=(stream, index), daemon=True)
            reader.start()
            readers.append(reader)
        for _ in readers:
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise subprocess_module.TimeoutExpired(process.args, remaining)
            try:
                error = results.get(timeout=remaining)
            except queue_module.Empty as exc:
                raise subprocess_module.TimeoutExpired(process.args, remaining) from exc
            if error is not None:
                raise error
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise subprocess_module.TimeoutExpired(process.args, remaining)
        process.wait(timeout=remaining)
    except subprocess_module.TimeoutExpired as exc:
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
        cleanup_deadline = monotonic() + cleanup_timeout_seconds
        if windows_job_handle is not None:
            terminate_and_close_windows_job(windows_job_handle)
            windows_job_handle = None
        elif process.poll() is None:
            terminate_process_tree(
                process,
                timeout_seconds=max(0.05, cleanup_deadline - monotonic()),
            )
        elif any(reader.is_alive() for reader in readers):
            import signal

            try:
                os_module.killpg(process.pid, signal.SIGKILL)
            except (OSError, ProcessLookupError):
                pass
        for stream in (process.stdout, process.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
        for reader in readers:
            remaining = cleanup_deadline - monotonic()
            if remaining <= 0:
                break
            reader.join(timeout=remaining)
        if process.poll() is None:
            remaining = cleanup_deadline - monotonic()
            if remaining > 0:
                try:
                    process.wait(timeout=remaining)
                except (OSError, subprocess_module.TimeoutExpired):
                    pass

    if process.returncode != 0:
        stderr = captures[1].decode("utf-8", errors="backslashreplace")
        raise RuntimeWorkspaceObservationError(
            "git_failed",
            f"runtime Git observation command failed with exit {process.returncode}: {stderr}",
        )
    return bytes(captures[0])


def _sample_stable_git_head_index(
    root: Path,
    *,
    run_runtime_git_bytes: Callable[..., bytes],
    monotonic: Callable[[], float],
    timeout_seconds: float,
) -> StableGitHeadIndexObservation:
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
    deadline = monotonic() + timeout_seconds
    prefix = run_runtime_git_bytes(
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
            run_runtime_git_bytes(
                root,
                ("rev-parse", "--verify", "--end-of-options", "HEAD^{commit}"),
                deadline=deadline,
            )
        )

    def read_index() -> bytes:
        return run_runtime_git_bytes(
            root,
            ("ls-files", "--stage", "--full-name", "-z", "--"),
            deadline=deadline,
        )

    def read_flags() -> bytes:
        return run_runtime_git_bytes(
            root,
            ("ls-files", "-v", "-z", "--full-name", "--"),
            deadline=deadline,
        )

    def read_status() -> bytes:
        return run_runtime_git_bytes(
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
    head_tree = run_runtime_git_bytes(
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
        index_stage = parse_runtime_git_index_stage(index1, head=head1)
        validate_runtime_git_head_tree(head_tree, head=head1)
    except ContinuationCanonicalJsonError as exc:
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


def _build_current_runtime_workspace_components(
    root: Path,
    observation: StableGitHeadIndexObservation,
    *,
    sampled_at: str,
    deadline: float,
    budget: Any,
    require_runtime_workspace_deadline: Callable[[float], None],
    runtime_workspace_node: Callable[..., tuple[str, bytes | None, str | None]],
    runtime_staged_blob: Callable[..., bytes],
    workspace_content_digest_fn: Callable[[bytes], str],
    validate_workspace_components_fn: Callable[..., dict[str, Any]],
) -> tuple[dict[str, Any], dict[tuple[str, int, str], bytes]]:
    """Build typed exact-content evidence from the current stable Git view."""

    require_runtime_workspace_deadline(deadline)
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
            cached = runtime_workspace_node(root, path, deadline=deadline, budget=budget)
            node_cache[path] = cached
        return cached

    tracked_records: list[dict[str, Any]] = []
    stat_only_paths: set[str] = set()
    tracked_candidates = sorted(
        (candidate for candidate in candidates if candidate.kind == "tracked"),
        key=lambda candidate: candidate.path.encode("utf-8"),
    )
    for candidate in tracked_candidates:
        require_runtime_workspace_deadline(deadline)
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
            staged_bytes = runtime_staged_blob(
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
        require_runtime_workspace_deadline(deadline)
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
        require_runtime_workspace_deadline(deadline)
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
                    workspace_content_digest_fn(staged_bytes)
                    if staged_bytes is not None
                    else None
                ),
                "unstaged_state": "present" if unstaged_bytes is not None else "absent",
                "unstaged_digest": (
                    workspace_content_digest_fn(unstaged_bytes)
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
                    workspace_content_digest_fn(content)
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
        validated = validate_workspace_components_fn(
            components,
            content_witnesses=witnesses,
        )
    except ContinuationCanonicalJsonError as exc:
        raise RuntimeWorkspaceObservationError(
            "workspace_binding_mismatch",
            str(exc),
        ) from exc
    require_runtime_workspace_deadline(deadline)
    return validated, witnesses


WORKSPACE_COMPONENTS_SCHEMA_VERSION = "acf.continuation.workspace-components.v1"
WORKSPACE_FINGERPRINT_SCHEMA_VERSION = "acf.continuation.workspace-fingerprint.v1"
WORKSPACE_FINGERPRINT_DOMAIN = "acf.finalize.workspace-fingerprint.v1"
PREPARED_WORKSPACE_SNAPSHOT_DOMAIN = "acf.finalize.prepared-workspace-snapshot.v1"
WORKSPACE_COMPONENT_DOMAINS = {
    "index_stage": "acf.finalize.workspace.index-stage.v1",
    "tracked_dirty": "acf.finalize.workspace.tracked-dirty.v1",
    "untracked": "acf.finalize.workspace.untracked.v1",
    "rename_copy": "acf.finalize.workspace.rename-copy.v1",
    "symlink": "acf.finalize.workspace.symlink.v1",
    "stat_only": "acf.finalize.workspace.stat-only.v1",
    "submodule": "acf.finalize.workspace.submodule.v1",
}
WORKSPACE_COMPONENTS_FIELDS = (
    "schema_version",
    "snapshot_version",
    "head",
    "index_stage",
    "tracked_dirty",
    "untracked",
    "rename_copy",
    "symlink",
    "stat_only",
    "submodule",
    "sampled_at",
)
WORKSPACE_FINGERPRINT_FIELDS = (
    "schema_version",
    "snapshot_version",
    "head",
    "index_stage_digest",
    "tracked_dirty_digest",
    "untracked_digest",
    "rename_copy_digest",
    "symlink_digest",
    "stat_only_digest",
    "submodule_digest",
    "fingerprint_digest",
    "sampled_at",
)
WORKSPACE_FINGERPRINT_DIGEST_FIELDS = WORKSPACE_FINGERPRINT_FIELDS[:-2]
WORKSPACE_COMPONENT_ENTRY_FIELDS = {
    "index_stage": ("path", "mode", "oid", "stage"),
    "tracked_dirty": (
        "path",
        "staged_state",
        "staged_digest",
        "unstaged_state",
        "unstaged_digest",
    ),
    "untracked": ("path", "kind", "content_digest", "symlink_target"),
    "rename_copy": ("kind", "source", "destination"),
    "symlink": ("path", "target"),
    "stat_only": ("path",),
    "submodule": ("path", "head", "index_head", "dirty"),
}


def _workspace_detached_copy(value: Mapping[str, Any]) -> dict[str, Any]:
    return json.loads(canonical_json_bytes(value).decode("utf-8"))


def _validate_workspace_components_structure(
    record: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[tuple[str, int, str], str]]:
    if not isinstance(record, Mapping):
        raise ContinuationCanonicalJsonError("workspace components must be an object")
    _require_exact_fields(record, WORKSPACE_COMPONENTS_FIELDS, label="workspace components")
    if record["schema_version"] != WORKSPACE_COMPONENTS_SCHEMA_VERSION:
        raise ContinuationCanonicalJsonError("workspace components schema_version is invalid")
    if type(record["snapshot_version"]) is not int or record["snapshot_version"] != 1:
        raise ContinuationCanonicalJsonError("workspace components snapshot_version must be 1")
    head = record["head"]
    if not isinstance(head, str) or _EXPECTED_HEAD_RE.fullmatch(head) is None:
        raise ContinuationCanonicalJsonError("workspace components head must be lowercase 40-64 hex")
    _require_timestamp(record["sampled_at"], label="workspace components sampled_at")

    alias_spellings: dict[str, str] = {}
    required_witnesses: dict[tuple[str, int, str], str] = {}

    def register_path(path: str, *, label: str) -> str:
        checked = _require_workspace_path(path, label=label)
        alias = checked.casefold()
        prior = alias_spellings.get(alias)
        if prior is not None and prior != checked:
            raise ContinuationCanonicalJsonError(
                f"workspace paths contain a Windows case-fold alias: {prior!r} / {checked!r}"
            )
        alias_spellings[alias] = checked
        return checked

    for component in WORKSPACE_COMPONENT_DOMAINS:
        entries = record[component]
        if not isinstance(entries, list):
            raise ContinuationCanonicalJsonError(f"workspace component {component} must be an array")
        if component == "submodule" and entries:
            raise ContinuationCanonicalJsonError("Protocol v2 workspace submodule component must be empty")
        canonical_entries: list[bytes] = []
        logical_keys: list[Any] = []
        sort_keys: list[Any] = []
        for index, entry in enumerate(entries):
            if not isinstance(entry, Mapping):
                raise ContinuationCanonicalJsonError(
                    f"workspace component {component}[{index}] must be an object"
                )
            _require_exact_fields(
                entry,
                WORKSPACE_COMPONENT_ENTRY_FIELDS[component],
                label=f"workspace component {component}[{index}]",
            )
            canonical_entries.append(canonical_json_bytes(entry))

            if component == "index_stage":
                path = register_path(entry["path"], label=f"{component}[{index}].path")
                mode = entry["mode"]
                if not isinstance(mode, str) or re.fullmatch(r"[0-7]{6}", mode) is None:
                    raise ContinuationCanonicalJsonError("workspace index mode must be six octal digits")
                if mode not in {"100644", "100755", "120000"}:
                    raise ContinuationCanonicalJsonError("workspace index mode is unsupported")
                oid = entry["oid"]
                if not isinstance(oid, str) or _EXPECTED_HEAD_RE.fullmatch(oid) is None:
                    raise ContinuationCanonicalJsonError("workspace index oid must be lowercase 40-64 hex")
                stage = entry["stage"]
                if type(stage) is not int or stage not in {0, 1, 2, 3}:
                    raise ContinuationCanonicalJsonError("workspace index stage is invalid")
                logical_keys.append((path, stage))
                sort_keys.append((_workspace_path_sort_key(path), stage))
            elif component == "tracked_dirty":
                path = register_path(entry["path"], label=f"{component}[{index}].path")
                for prefix in ("staged", "unstaged"):
                    state = entry[f"{prefix}_state"]
                    digest = entry[f"{prefix}_digest"]
                    if not isinstance(state, str) or state not in {"present", "absent"}:
                        raise ContinuationCanonicalJsonError(
                            f"workspace tracked {prefix}_state is invalid"
                        )
                    if state == "present":
                        _require_digest(digest, label=f"{component}[{index}].{prefix}_digest")
                        required_witnesses[(component, index, f"{prefix}_digest")] = digest
                    elif digest is not None:
                        raise ContinuationCanonicalJsonError(
                            f"workspace tracked absent {prefix} state requires null digest"
                        )
                logical_keys.append(path)
                sort_keys.append(_workspace_path_sort_key(path))
            elif component == "untracked":
                path = register_path(entry["path"], label=f"{component}[{index}].path")
                kind = entry["kind"]
                if not isinstance(kind, str):
                    raise ContinuationCanonicalJsonError("workspace untracked kind is invalid")
                if kind == "file":
                    digest = _require_digest(
                        entry["content_digest"], label=f"{component}[{index}].content_digest"
                    )
                    if entry["symlink_target"] is not None:
                        raise ContinuationCanonicalJsonError(
                            "workspace untracked file requires null symlink_target"
                        )
                    required_witnesses[(component, index, "content_digest")] = digest
                elif kind == "symlink":
                    if entry["content_digest"] is not None:
                        raise ContinuationCanonicalJsonError(
                            "workspace untracked symlink requires null content_digest"
                        )
                    target = entry["symlink_target"]
                    if not isinstance(target, str) or not target or len(target) > 4096:
                        raise ContinuationCanonicalJsonError(
                            "workspace untracked symlink target is invalid"
                        )
                else:
                    raise ContinuationCanonicalJsonError("workspace untracked kind is invalid")
                logical_keys.append(path)
                sort_keys.append(_workspace_path_sort_key(path))
            elif component == "rename_copy":
                kind = entry["kind"]
                if not isinstance(kind, str) or kind not in {"rename", "copy"}:
                    raise ContinuationCanonicalJsonError("workspace rename_copy kind is invalid")
                source = register_path(entry["source"], label=f"{component}[{index}].source")
                destination = register_path(
                    entry["destination"], label=f"{component}[{index}].destination"
                )
                sort_keys.append(
                    (_workspace_path_sort_key(source), _workspace_path_sort_key(destination), kind)
                )
                logical_keys.append((source, destination, kind))
            elif component == "symlink":
                path = register_path(entry["path"], label=f"{component}[{index}].path")
                target = entry["target"]
                if not isinstance(target, str) or not target or len(target) > 4096:
                    raise ContinuationCanonicalJsonError("workspace symlink target is invalid")
                logical_keys.append(path)
                sort_keys.append(_workspace_path_sort_key(path))
            elif component == "stat_only":
                path = register_path(entry["path"], label=f"{component}[{index}].path")
                logical_keys.append(path)
                sort_keys.append(_workspace_path_sort_key(path))

        if len(set(canonical_entries)) != len(canonical_entries):
            raise ContinuationCanonicalJsonError(f"workspace component {component} contains duplicates")
        if len(set(logical_keys)) != len(logical_keys):
            raise ContinuationCanonicalJsonError(
                f"workspace component {component} contains duplicate logical entries"
            )
        if sort_keys != sorted(sort_keys):
            raise ContinuationCanonicalJsonError(
                f"workspace component {component} is not in frozen canonical order"
            )

    return _workspace_detached_copy(record), required_witnesses


def validate_workspace_components(
    record: Mapping[str, Any],
    *,
    content_witnesses: Mapping[tuple[str, int, str], bytes],
) -> dict[str, Any]:
    """Validate typed workspace structure and all raw-byte content witnesses.

    The result proves self-consistency of the supplied evidence only. Runtime
    freshness, complete Git enumeration and concurrent-writer exclusion remain
    separate outer-sampler obligations.
    """

    validated, required_witnesses = _validate_workspace_components_structure(record)
    if not isinstance(content_witnesses, Mapping):
        raise ContinuationCanonicalJsonError("workspace content_witnesses must be a mapping")
    supplied_witness_keys = set(content_witnesses)
    for key in supplied_witness_keys:
        if (
            not isinstance(key, tuple)
            or len(key) != 3
            or not isinstance(key[0], str)
            or type(key[1]) is not int
            or not isinstance(key[2], str)
        ):
            raise ContinuationCanonicalJsonError("workspace content witness key is invalid")
    if supplied_witness_keys != set(required_witnesses):
        raise ContinuationCanonicalJsonError(
            "workspace content witnesses do not exactly cover present content digests"
        )
    for key, expected_digest in required_witnesses.items():
        content = content_witnesses[key]
        if not isinstance(content, bytes):
            raise ContinuationCanonicalJsonError("workspace content witness must contain exact bytes")
        if workspace_content_digest(content) != expected_digest:
            raise ContinuationCanonicalJsonError("workspace content witness digest does not match")
    return validated


def workspace_component_digests(record: Mapping[str, Any]) -> dict[str, str]:
    """Compute frozen component projections after structural validation only."""

    validated, _ = _validate_workspace_components_structure(record)
    result: dict[str, str] = {}
    for component, domain in WORKSPACE_COMPONENT_DOMAINS.items():
        projection = {
            "schema_version": validated["schema_version"],
            "snapshot_version": validated["snapshot_version"],
            "entries": validated[component],
        }
        result[f"{component}_digest"] = canonical_domain_digest(domain, projection)
    return result


def workspace_fingerprint_digest(record: Mapping[str, Any]) -> str:
    if not isinstance(record, Mapping):
        raise ContinuationCanonicalJsonError("workspace fingerprint must be an object")
    _require_exact_fields(record, WORKSPACE_FINGERPRINT_FIELDS, label="workspace fingerprint")
    if record["schema_version"] != WORKSPACE_FINGERPRINT_SCHEMA_VERSION:
        raise ContinuationCanonicalJsonError("workspace fingerprint schema_version is invalid")
    if type(record["snapshot_version"]) is not int or record["snapshot_version"] != 1:
        raise ContinuationCanonicalJsonError("workspace fingerprint snapshot_version must be 1")
    head = record["head"]
    if not isinstance(head, str) or _EXPECTED_HEAD_RE.fullmatch(head) is None:
        raise ContinuationCanonicalJsonError("workspace fingerprint head is invalid")
    for field in WORKSPACE_FINGERPRINT_DIGEST_FIELDS[3:]:
        _require_digest(record[field], label=field)
    _require_digest(record["fingerprint_digest"], label="fingerprint_digest")
    _require_timestamp(record["sampled_at"], label="workspace fingerprint sampled_at")
    return canonical_projection_digest(
        WORKSPACE_FINGERPRINT_DOMAIN, record, WORKSPACE_FINGERPRINT_DIGEST_FIELDS
    )


def build_workspace_fingerprint(
    record: Mapping[str, Any],
) -> dict[str, Any]:
    """Build the typed fingerprint from an already sampled structural record.

    This digest builder does not prove raw content witnesses or sampler freshness.
    Call ``validate_workspace_components`` before using the result as evidence.
    """

    validated, _ = _validate_workspace_components_structure(record)
    fingerprint: dict[str, Any] = {
        "schema_version": WORKSPACE_FINGERPRINT_SCHEMA_VERSION,
        "snapshot_version": validated["snapshot_version"],
        "head": validated["head"],
        **workspace_component_digests(validated),
        "fingerprint_digest": "0" * 64,
        "sampled_at": validated["sampled_at"],
    }
    fingerprint["fingerprint_digest"] = workspace_fingerprint_digest(fingerprint)
    return fingerprint


def validate_workspace_fingerprint(record: Mapping[str, Any]) -> dict[str, Any]:
    calculated = workspace_fingerprint_digest(record)
    if record["fingerprint_digest"] != calculated:
        raise ContinuationCanonicalJsonError("workspace fingerprint digest does not match content")
    return _workspace_detached_copy(record)


def prepared_workspace_snapshot_digest(
    record: Mapping[str, Any],
) -> str:
    """Compute the frozen prepared-workspace projection digest.

    Raw content witness verification is intentionally separate so Closure golden
    vectors can be recomputed from their typed record alone.
    """

    validated, _ = _validate_workspace_components_structure(record)
    projection = {field: validated[field] for field in WORKSPACE_COMPONENTS_FIELDS if field != "sampled_at"}
    return canonical_domain_digest(PREPARED_WORKSPACE_SNAPSHOT_DOMAIN, projection)


def validate_prepared_workspace_binding(
    package: Mapping[str, Any],
    components: Mapping[str, Any],
    fingerprint: Mapping[str, Any],
    *,
    content_witnesses: Mapping[tuple[str, int, str], bytes],
) -> dict[str, Any]:
    metadata_binding = validate_prepared_workspace_metadata_binding(
        package,
        components,
        fingerprint,
    )
    validated_components = validate_workspace_components(
        components, content_witnesses=content_witnesses
    )
    if canonical_json_bytes(validated_components) != canonical_json_bytes(
        metadata_binding["components"]
    ):
        raise ContinuationCanonicalJsonError(
            "prepared workspace content validation changed component bytes"
        )
    return {
        **metadata_binding,
        "components": validated_components,
    }


def validate_prepared_workspace_metadata_binding(
    package: Mapping[str, Any],
    components: Mapping[str, Any],
    fingerprint: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate frozen prepared-workspace metadata without rereading workspace bytes.

    Initial prepare still requires ``validate_prepared_workspace_binding`` with
    exact content witnesses.  This narrower validator exists for response-loss
    replay after the initial guard has already been durably consumed: immutable
    prepared bytes must remain self-consistent, while current user workspace
    drift is review evidence rather than a reason to block metadata completion.
    """

    validated_package = validate_transaction_package(package)
    validated_components, _ = _validate_workspace_components_structure(components)
    validated_fingerprint = validate_workspace_fingerprint(fingerprint)
    expected_fingerprint = build_workspace_fingerprint(validated_components)
    if canonical_json_bytes(validated_fingerprint) != canonical_json_bytes(expected_fingerprint):
        raise ContinuationCanonicalJsonError(
            "prepared workspace fingerprint does not match components"
        )
    if validated_package["expected_head"] != validated_components["head"]:
        raise ContinuationCanonicalJsonError("prepared workspace head does not match package")
    if validated_package["prepared_workspace_fingerprint"] != validated_fingerprint["fingerprint_digest"]:
        raise ContinuationCanonicalJsonError(
            "prepared workspace fingerprint digest does not match package"
        )
    snapshot_digest = prepared_workspace_snapshot_digest(validated_components)
    if validated_package["prepared_workspace_snapshot_digest"] != snapshot_digest:
        raise ContinuationCanonicalJsonError(
            "prepared workspace snapshot digest does not match package"
        )
    return {
        "components": validated_components,
        "fingerprint": validated_fingerprint,
        "snapshot_digest": snapshot_digest,
    }


def _verify_prepared_workspace_components(
    operation_root: Path,
    package: Mapping[str, Any],
    components: Mapping[str, Any],
    fingerprint: Mapping[str, Any],
    *,
    resolve_runtime_locator: Callable[[Path, str], Path],
    require_exact_artifact_bytes: Callable[[Path, bytes], None],
) -> dict[str, Any]:
    """Reopen immutable prepared-workspace bytes for response-loss replay."""

    binding = validate_prepared_workspace_metadata_binding(
        package,
        components,
        fingerprint,
    )
    validated_package = validate_transaction_package(package)
    locator = validated_package["prepared_workspace_snapshot_locator"]
    path = resolve_runtime_locator(Path(operation_root), locator)
    expected = canonical_json_bytes(binding["components"])
    require_exact_artifact_bytes(path, expected)
    return {
        "publication": "replayed",
        "locator": locator,
        "snapshot_digest": binding["snapshot_digest"],
        "fingerprint_digest": binding["fingerprint"]["fingerprint_digest"],
    }


def _publish_prepared_workspace_components(
    operation_root: Path,
    package: Mapping[str, Any],
    components: Mapping[str, Any],
    fingerprint: Mapping[str, Any],
    *,
    content_witnesses: Mapping[tuple[str, int, str], bytes],
    resolve_runtime_locator: Callable[[Path, str], Path],
    publish_immutable_bytes: Callable[[Path, bytes], str],
) -> dict[str, Any]:
    """Publish and reopen immutable prepared-workspace component bytes."""

    binding = validate_prepared_workspace_binding(
        package,
        components,
        fingerprint,
        content_witnesses=content_witnesses,
    )
    validated_package = validate_transaction_package(package)
    locator = validated_package["prepared_workspace_snapshot_locator"]
    path = resolve_runtime_locator(Path(operation_root), locator)
    canonical_components = canonical_json_bytes(binding["components"])
    publication = publish_immutable_bytes(path, canonical_components)
    try:
        reopened_bytes = path.read_bytes()
        reopened = json.loads(reopened_bytes.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ContinuationImmutableConflict(path) from exc
    if reopened_bytes != canonical_components:
        raise ContinuationImmutableConflict(path)
    reopened_binding = validate_prepared_workspace_binding(
        validated_package,
        reopened,
        binding["fingerprint"],
        content_witnesses=content_witnesses,
    )
    return {
        "publication": publication,
        "locator": locator,
        "snapshot_digest": reopened_binding["snapshot_digest"],
        "fingerprint_digest": reopened_binding["fingerprint"]["fingerprint_digest"],
    }


__all__ = [
    "PREPARED_WORKSPACE_SNAPSHOT_DOMAIN",
    "RuntimeGitIndexStageEntry",
    "RuntimeGitStatusCandidate",
    "RuntimeWorkspaceObservationError",
    "StableGitHeadIndexObservation",
    "WORKSPACE_COMPONENTS_FIELDS",
    "WORKSPACE_COMPONENTS_SCHEMA_VERSION",
    "WORKSPACE_COMPONENT_DOMAINS",
    "WORKSPACE_COMPONENT_ENTRY_FIELDS",
    "WORKSPACE_FINGERPRINT_DIGEST_FIELDS",
    "WORKSPACE_FINGERPRINT_DOMAIN",
    "WORKSPACE_FINGERPRINT_FIELDS",
    "WORKSPACE_FINGERPRINT_SCHEMA_VERSION",
    "build_workspace_fingerprint",
    "parse_runtime_git_index_stage",
    "parse_runtime_git_status_candidates",
    "prepared_workspace_snapshot_digest",
    "validate_prepared_workspace_binding",
    "validate_prepared_workspace_metadata_binding",
    "validate_runtime_git_head_tree",
    "validate_workspace_components",
    "validate_workspace_fingerprint",
    "workspace_component_digests",
    "workspace_fingerprint_digest",
]
