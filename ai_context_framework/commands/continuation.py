"""Model-agnostic bounded continuation control for long-running AI work.

The continuation controller is deliberately not an agent runtime or scheduler.
It stores a compact, user-local recovery state for one Git worktree and exposes
deterministic claim/renew/checkpoint/release primitives that external agents or
schedulers can call.  Authoritative plans and evidence remain in the project.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import secrets
import subprocess
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Sequence

try:  # Windows production path.
    import msvcrt
except ImportError:  # pragma: no cover - non-Windows fallback.
    msvcrt = None  # type: ignore[assignment]

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows path.
    fcntl = None  # type: ignore[assignment]

from ai_context_framework.pagination import emit_page
from ai_context_framework.json_contract import json_enabled, print_json, set_result_payload
from ai_context_framework import (
    continuation_coordination,
    continuation_effect_archive,
    continuation_execution,
    continuation_inventory,
    continuation_owner_context,
    continuation_recovery,
    continuation_rounds,
    continuation_transaction,
    continuation_handoff_review,
    continuation_workspace,
)
from ai_context_framework.commands import continuation_parsers
from ai_context_framework.commands import continuation_coordination as continuation_coordination_commands
from ai_context_framework.commands import continuation_directives as continuation_directive_commands
from ai_context_framework.commands import continuation_issue as continuation_issue_commands
from ai_context_framework.commands import continuation_execution as continuation_execution_commands
from ai_context_framework.commands import continuation_handoff_review as continuation_handoff_review_commands
from ai_context_framework.commands import continuation_journal as continuation_journal_commands
from ai_context_framework.commands import continuation_owner as continuation_owner_commands
from ai_context_framework.commands import continuation_setup as continuation_setup_commands
from ai_context_framework.commands import continuation_pause as continuation_pause_commands
from ai_context_framework.commands import continuation_recovery as continuation_recovery_commands
from ai_context_framework.commands import continuation_workspace as continuation_workspace_commands
from ai_context_framework.observability import (
    atomic_write_text,
    usage_project_dir,
)
from ai_context_framework.sensitive_data import contains_credential_like_text, sanitize_public_payload
from ai_context_framework.worktree_service import target_from_registry, verify_target
from ai_context_framework.git_support import discover_git_project
CONTROL_SCHEMA = "acf.continuation.control.v1"
STATE_SCHEMA = "acf.continuation.state.v1"
LEASE_SCHEMA = "acf.continuation.lease.v1"
PAUSE_SCHEMA = "acf.continuation.pause.v1"
RECEIPT_SCHEMA = "acf.continuation.receipt.v1"

ROUND_PHASES = continuation_rounds.ROUND_PHASES
EFFECT_STATUSES = continuation_rounds.EFFECT_STATUSES

DEFAULT_INTERVAL_MINUTES = continuation_workspace_commands.DEFAULT_INTERVAL_MINUTES
DEFAULT_LEASE_TTL_MINUTES = continuation_workspace_commands.DEFAULT_LEASE_TTL_MINUTES
DEFAULT_RENEW_INTERVAL_MINUTES = continuation_workspace_commands.DEFAULT_RENEW_INTERVAL_MINUTES
DEFAULT_HEARTBEAT_INTERVAL_MINUTES = continuation_workspace_commands.DEFAULT_HEARTBEAT_INTERVAL_MINUTES
DEFAULT_STALE_AFTER_MINUTES = continuation_workspace_commands.DEFAULT_STALE_AFTER_MINUTES
MAX_LEASE_TTL_MINUTES = continuation_workspace_commands.MAX_LEASE_TTL_MINUTES
TIMING_PROFILES = continuation_workspace_commands.TIMING_PROFILES
WORK_SELECTION_MODES = tuple(continuation_inventory.WORK_SELECTION_MODES)
DEFAULT_WORK_SELECTION_MODE = continuation_inventory.DEFAULT_WORK_SELECTION_MODE
MAX_STATE_BYTES = 64 * 1024
MAX_LIST_ITEMS = 64
MAX_TEXT_BYTES = 4096

RUNNABLE_STATUSES = frozenset({"ready", "waiting_external"})
STATE_STATUSES = frozenset(
    {
        "ready",
        "running",
        "waiting_external",
        "reconciling",
        "blocked_human",
        "paused",
        "done",
    }
)
FORBIDDEN_STATE_KEYS = frozenset(
    {
        "events",
        "full_history",
        "full_transcript",
        "history",
        "raw_output",
        "rollout",
        "snapshots",
        "stderr",
        "stdout",
        "tool_output",
        "tool_outputs",
        "transcript",
        "transcripts",
    }
)
LIST_FIELDS = (
    "completed",
    "constraints",
    "evidence_refs",
    "open_questions",
    "plan_refs",
    "verification",
)
ROLLING_LIST_FIELDS = frozenset({"completed", "evidence_refs", "verification"})


class ContinuationError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        code: str = "continuation_error",
        exit_code: int = 2,
        details: Mapping[str, Any] | None = None,
        next_actions: Sequence[str] = (),
    ) -> None:
        super().__init__(message)
        self.code = code
        self.exit_code = exit_code
        self.details = dict(details or {})
        self.next_actions = list(next_actions)


class ContinuationBusy(ContinuationError):
    def __init__(self, message: str, *, details: Mapping[str, Any] | None = None) -> None:
        super().__init__(
            message,
            code="continuation_busy",
            exit_code=3,
            details=details,
            next_actions=["Do not start another round; retry after the active lease is released."],
        )


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime | None = None) -> str:
    return (value or _now()).astimezone(timezone.utc).replace(microsecond=0).isoformat().replace(
        "+00:00", "Z"
    )


def _parse_iso(value: Any, *, field: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ContinuationError(f"{field} must be a non-empty timestamp", code="state_invalid")
    text = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ContinuationError(f"{field} is not a valid timestamp", code="state_invalid") from exc
    if parsed.tzinfo is None:
        raise ContinuationError(f"{field} must include a timezone", code="state_invalid")
    return parsed.astimezone(timezone.utc)


def _fence_token_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _public_lease(lease: Mapping[str, Any]) -> dict[str, Any]:
    public = dict(lease)
    public.pop("fence_token_hash", None)
    return public


def _new_fenced_lease(
    *,
    control: Mapping[str, Any],
    root: Path,
    branch: str,
    head: str,
    runner_id: str,
    generation: int,
    ttl_minutes: int,
    now: datetime,
) -> tuple[dict[str, Any], str]:
    fence_token = secrets.token_hex(32)
    lease = {
        "schema_version": LEASE_SCHEMA,
        "lease_id": str(uuid.uuid4()),
        "runner_id": runner_id.strip(),
        "generation": generation,
        "fence_token_hash": _fence_token_hash(fence_token),
        "task_id": control["task_id"],
        "workspace_root": str(root),
        "branch": branch,
        "head": head,
        "issued_at": _iso(now),
        "last_heartbeat_at": _iso(now),
        "last_renew_at": _iso(now),
        "expires_at": _iso(now + timedelta(minutes=ttl_minutes)),
    }
    return lease, fence_token


def _safe_key(value: str) -> str:
    normalized = re.sub(r"[^A-Za-z0-9_.-]+", "-", value.strip()).strip(".-")
    if not normalized:
        raise ContinuationError("task_id cannot render to an empty state key", code="task_id_invalid")
    return normalized[:120]


def _run_git(location: Path, *args: str, allow_failure: bool = False) -> subprocess.CompletedProcess[str]:
    try:
        completed = subprocess.run(
            ["git", "-C", str(location), *args],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError as exc:
        raise ContinuationError("git is unavailable", code="git_unavailable") from exc
    if completed.returncode != 0 and not allow_failure:
        raise ContinuationError(
            f"git command failed: {' '.join(args)}",
            code="git_command_failed",
            details={"stderr": completed.stderr[-2000:]},
        )
    return completed


def _workspace_root(path: str | Path | None) -> Path:
    location = Path(path or Path.cwd()).expanduser().resolve()
    if not location.exists():
        raise ContinuationError(f"path does not exist: {location}", code="workspace_missing")
    completed = _run_git(location, "rev-parse", "--show-toplevel")
    root = Path(completed.stdout.strip()).resolve()
    if not root.is_dir():
        raise ContinuationError("Git top-level is not a directory", code="workspace_invalid")
    return root


def _git_identity(root: Path) -> dict[str, Any]:
    branch = _run_git(root, "symbolic-ref", "--quiet", "--short", "HEAD", allow_failure=True)
    head = _run_git(root, "rev-parse", "HEAD")
    status = _run_git(root, "status", "--porcelain=v1", "--untracked-files=all")
    dirty = [line for line in status.stdout.splitlines() if line.strip()]
    return {
        "workspace_root": str(root),
        "branch": branch.stdout.strip() if branch.returncode == 0 else None,
        "detached": branch.returncode != 0,
        "head": head.stdout.strip(),
        "clean": not dirty,
        "dirty_entries": dirty[:128],
    }


def _task_parent(root: Path) -> Path:
    return usage_project_dir(root) / "continuation"


def _task_dir(root: Path, task_id: str | None) -> Path:
    parent = _task_parent(root)
    candidates = sorted(
        path for path in parent.iterdir() if path.is_dir() and (path / "control.json").is_file()
    ) if parent.is_dir() else []
    if task_id:
        directory = parent / _safe_key(task_id)
        if (directory / "control.json").is_file():
            return directory
        if candidates:
            raise ContinuationError(
                f"continuation task is not configured: {task_id}",
                code="continuation_task_not_found",
                details={
                    "requested_task_id": task_id,
                    "available_tasks": [path.name for path in candidates],
                },
                next_actions=["Use one of the available task ids or omit --task-id when only one task exists."],
            )
        raise ContinuationError(
            "no continuation task is configured for this worktree",
            code="continuation_not_initialized",
            details={"requested_task_id": task_id},
            next_actions=["Run `acf continuation init ...` first."],
        )
    if not candidates:
        raise ContinuationError(
            "no continuation task is configured for this worktree",
            code="continuation_not_initialized",
            next_actions=["Run `acf continuation init ...` first."],
        )
    if len(candidates) > 1:
        raise ContinuationError(
            "multiple continuation tasks exist; pass --task-id",
            code="continuation_task_ambiguous",
            details={"tasks": [path.name for path in candidates]},
        )
    return candidates[0]


def _paths(root: Path, task_id: str | None) -> dict[str, Path]:
    directory = _task_dir(root, task_id)
    return {
        "directory": directory,
        "lock": directory / "state.lock",
        "control": directory / "control.json",
        "state": directory / "state.json",
        "lease": directory / "lease.json",
        "pause": directory / "pause.json",
        "receipt": directory / "last_run.json",
        "rounds": directory / "rounds.json",
        "effects": directory / "effects.json",
        "coordination": directory / "coordination.json",
        "workspace": directory / "workspace.json",
        "workspace_reconcile": directory / "last_workspace_reconcile.json",
        "handoff_takeover": directory / "last_handoff_takeover.json",
        "reconcile": directory / "reconcile.json",
        "recovery": directory / "last_recovery.json",
        "directives": directory / "directives.json",
    }


def _read_json(path: Path, *, label: str) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ContinuationError(f"{label} is missing", code=f"{label}_missing") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise ContinuationError(f"{label} is unreadable", code=f"{label}_invalid") from exc
    if not isinstance(value, dict):
        raise ContinuationError(f"{label} must be a JSON object", code=f"{label}_invalid")
    return value


def _write_json(path: Path, payload: Mapping[str, Any]) -> None:
    atomic_write_text(
        path,
        json.dumps(dict(payload), ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n",
    )


def _round_error(exc: continuation_rounds.ContinuationRoundError) -> ContinuationError:
    return ContinuationError(str(exc), code=exc.code)


def _load_round_journal(
    paths: Mapping[str, Path],
    control: Mapping[str, Any],
    *,
    require_existing: bool = False,
) -> dict[str, Any]:
    path = paths["rounds"]
    if not path.exists():
        if require_existing:
            raise ContinuationError(
                "active fenced round is missing its round journal",
                code="round_record_missing",
                exit_code=3,
            )
        return continuation_rounds.empty_round_journal(str(control["task_id"]))
    try:
        payload = _read_json(path, label="round_journal")
        return continuation_rounds.validate_round_journal(payload, task_id=str(control["task_id"]))
    except continuation_rounds.ContinuationRoundError as exc:
        raise _round_error(exc) from exc


def _load_effect_journal(
    paths: Mapping[str, Path],
    control: Mapping[str, Any],
    *,
    require_existing: bool = False,
) -> dict[str, Any]:
    path = paths["effects"]
    if not path.exists():
        if require_existing:
            raise ContinuationError("effect journal is missing", code="effect_journal_missing")
        journal = continuation_rounds.empty_effect_journal(str(control["task_id"]))
        try:
            continuation_effect_archive.validate_history(path, journal, task_id=str(control["task_id"]))
        except continuation_rounds.ContinuationRoundError as exc:
            raise _round_error(exc) from exc
        return journal
    try:
        payload = _read_json(path, label="effect_journal")
        journal = continuation_rounds.validate_effect_journal(payload, task_id=str(control["task_id"]))
        continuation_effect_archive.validate_history(path, journal, task_id=str(control["task_id"]))
        return journal
    except continuation_rounds.ContinuationRoundError as exc:
        raise _round_error(exc) from exc


def _physical_execution_snapshot(
    paths: Mapping[str, Path],
    control: Mapping[str, Any],
    *,
    generation: int | None,
) -> dict[str, Any]:
    """Probe durable physical-execution effects without inventing liveness."""
    if not paths["effects"].exists():
        return {"state": "absent", "live": False, "probes": []}
    try:
        journal = _load_effect_journal(paths, control)
    except ContinuationError as exc:
        return {
            "state": "invalid",
            "live": False,
            "probes": [],
            "error": str(exc),
        }
    probes = continuation_execution.physical_execution_probes(
        journal["effects"],
        generation=generation,
    )
    live = any(bool(probe.get("live")) for probe in probes)
    return {
        "state": "live" if live else "observed" if probes else "absent",
        "live": live,
        "probes": probes,
    }


def _journal_snapshot(paths: Mapping[str, Path], control: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    round_path = paths["rounds"]
    effect_path = paths["effects"]
    if round_path.exists():
        try:
            rounds = _load_round_journal(paths, control)
            round_snapshot = {
                "state": "valid",
                "path": str(round_path),
                "count": len(rounds["rounds"]),
                "latest": continuation_rounds.latest_round(rounds, task_id=str(control["task_id"])),
            }
        except ContinuationError as exc:
            round_snapshot = {"state": "invalid", "path": str(round_path), "error": str(exc)}
    else:
        round_snapshot = {"state": "absent", "path": str(round_path), "count": 0, "latest": None}

    effect_archives = continuation_effect_archive.archive_paths(effect_path)
    if effect_path.exists() or effect_archives:
        try:
            effects = _load_effect_journal(paths, control)
            _, effect_summary, archive_paths = continuation_effect_archive.list_history(effect_path, effects, task_id=str(control["task_id"]))
            effect_snapshot = {
                "state": "valid",
                "path": str(effect_path),
                "summary": effect_summary,
                "archive_paths": archive_paths,
            }
        except ContinuationError as exc:
            effect_snapshot = {"state": "invalid", "path": str(effect_path), "error": str(exc)}
    else:
        effect_snapshot = {
            "state": "absent",
            "path": str(effect_path),
            "summary": continuation_rounds.effect_summary(
                continuation_rounds.empty_effect_journal(str(control["task_id"])),
                task_id=str(control["task_id"]),
            ),
        }
    return round_snapshot, effect_snapshot


def _require_fenced_generation(lease: Mapping[str, Any]) -> int:
    generation = lease.get("generation")
    if isinstance(generation, bool) or not isinstance(generation, int) or generation < 1:
        raise ContinuationError(
            "this command requires a fenced continuation round",
            code="fenced_round_required",
            exit_code=3,
            next_actions=[
                "Finish the legacy round through its compatible path, then claim a new fenced round before using progress/effect commands."
            ],
        )
    return generation


@contextmanager
def _state_lock(lock_path: Path, *, timeout_seconds: float = 10.0) -> Iterator[None]:
    deadline = time.monotonic() + timeout_seconds
    try:
        stream = lock_path.open("r+b")
    except FileNotFoundError as exc:
        raise ContinuationError("continuation state lock is missing", code="control_missing") from exc
    with stream:
        while True:
            try:
                stream.seek(0)
                if msvcrt is not None:
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                elif fcntl is not None:  # pragma: no cover - POSIX fallback.
                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                else:  # pragma: no cover - unsupported platform.
                    raise ContinuationError("OS file locking is unavailable", code="lock_unavailable")
                break
            except OSError as exc:
                if time.monotonic() >= deadline:
                    raise ContinuationBusy("continuation state transition is already in progress") from exc
                time.sleep(0.05)
        try:
            yield
        finally:
            stream.seek(0)
            if msvcrt is not None:
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            elif fcntl is not None:  # pragma: no cover - POSIX fallback.
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def _validate_text(value: Any, *, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ContinuationError(f"{field} must be a non-empty string", code="state_invalid")
    if len(value.encode("utf-8")) > MAX_TEXT_BYTES:
        raise ContinuationError(f"{field} exceeds {MAX_TEXT_BYTES} bytes", code="state_invalid")
    return value.strip()


def _validate_work_selection_mode(
    value: Any,
    *,
    default_if_missing: bool = False,
) -> str:
    if value is None and default_if_missing:
        return DEFAULT_WORK_SELECTION_MODE
    if not isinstance(value, str) or value not in WORK_SELECTION_MODES:
        raise ContinuationError(
            "invalid control field: work_selection_mode",
            code="control_invalid",
        )
    return value


def _validate_public_input_text(value: Any, *, field: str) -> str:
    text = _validate_text(value, field=field)
    if contains_credential_like_text(text):
        raise ContinuationError(
            f"credential-like material is not allowed in public continuation field: {field}",
            code="sensitive_value_refused",
            exit_code=3,
            next_actions=[
                "Store credentials in a local credential/capability mechanism and pass only a non-secret reference through continuation metadata."
            ],
        )
    return text


def _reject_forbidden_state_keys(value: Any, *, path: str = "$") -> None:
    if isinstance(value, Mapping):
        for key, child in value.items():
            normalized = str(key).strip().lower().replace("-", "_")
            if normalized in FORBIDDEN_STATE_KEYS:
                raise ContinuationError(
                    f"forbidden raw-history field: {path}.{key}",
                    code="state_invalid",
                )
            _reject_forbidden_state_keys(child, path=f"{path}.{key}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            _reject_forbidden_state_keys(child, path=f"{path}[{index}]")


def _validate_state(payload: Mapping[str, Any]) -> dict[str, Any]:
    state = dict(payload)
    required = {"schema_version", "task_id", "objective", "status", "stage", "next_action", "updated_at"}
    missing = sorted(required - set(state))
    if missing or state.get("schema_version") != STATE_SCHEMA:
        raise ContinuationError(f"state schema is invalid; missing={missing}", code="state_invalid")
    _reject_forbidden_state_keys(state)
    for field in ("task_id", "objective", "stage", "next_action", "updated_at"):
        _validate_text(state.get(field), field=field)
    if state.get("status") not in STATE_STATUSES:
        raise ContinuationError(f"unsupported state status: {state.get('status')}", code="state_invalid")
    _parse_iso(state["updated_at"], field="updated_at")
    allowed = required | set(LIST_FIELDS)
    unknown = sorted(set(state) - allowed)
    if unknown:
        raise ContinuationError(f"unsupported state fields: {', '.join(unknown)}", code="state_invalid")
    for field in LIST_FIELDS:
        values = state.get(field, [])
        if not isinstance(values, list) or len(values) > MAX_LIST_ITEMS:
            raise ContinuationError(f"{field} must be a bounded list", code="state_invalid")
        for item in values:
            encoded = json.dumps(item, ensure_ascii=False, sort_keys=True).encode("utf-8")
            if len(encoded) > MAX_TEXT_BYTES:
                raise ContinuationError(f"{field} item is too large", code="state_invalid")
    encoded = json.dumps(state, ensure_ascii=False, sort_keys=True, allow_nan=False).encode("utf-8")
    if len(encoded) > MAX_STATE_BYTES:
        raise ContinuationError("state exceeds bounded continuation limit", code="state_invalid")
    return state


def _compact_state_lists(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Keep compact state fields inside their rolling bounded window.

    Older ACF releases could append beyond ``MAX_LIST_ITEMS`` and then make
    the same state unreadable on the next command.  History-like state lists
    are compact recovery summaries rather than the authoritative history
    journal, so retain their most recent bounded window.  Semantic lists such
    as constraints, open questions and plan refs must never be silently
    dropped; they remain strict and fail closed if an old state exceeds the
    bound.
    """

    state = dict(payload)
    # Capacity repair must not become a way to hide an invalid old entry by
    # trimming it before normal state validation sees it.  Scan the complete
    # pre-compaction payload for the safety properties that apply to every
    # individual item, then relax only the aggregate list-count bound.
    _reject_forbidden_state_keys(state)
    for field in LIST_FIELDS:
        values = state.get(field, [])
        if not isinstance(values, list):
            continue
        for item in values:
            encoded = json.dumps(item, ensure_ascii=False, sort_keys=True).encode("utf-8")
            if len(encoded) > MAX_TEXT_BYTES:
                raise ContinuationError(f"{field} item is too large", code="state_invalid")
        if field in ROLLING_LIST_FIELDS and len(values) > MAX_LIST_ITEMS:
            state[field] = values[-MAX_LIST_ITEMS:]
    return state


def _write_state(path: Path, payload: Mapping[str, Any]) -> dict[str, Any]:
    state = _validate_state(_compact_state_lists(payload))
    _write_json(path, state)
    return state


def _load_control(paths: Mapping[str, Path], root: Path) -> dict[str, Any]:
    control = _read_json(paths["control"], label="control")
    if control.get("schema_version") != CONTROL_SCHEMA:
        raise ContinuationError("control schema mismatch", code="control_invalid")
    if Path(str(control.get("workspace_root") or "")).resolve() != root:
        raise ContinuationError("configured worktree does not match current Git root", code="workspace_mismatch")
    for field in (
        "task_id",
        "title",
        "objective",
        "workspace_root",
        "expected_branch",
        "created_at",
        "updated_at",
    ):
        _validate_text(control.get(field), field=field)
    if "work_selection_mode" not in control:
        control["work_selection_mode"] = DEFAULT_WORK_SELECTION_MODE
    else:
        control["work_selection_mode"] = _validate_work_selection_mode(
            control["work_selection_mode"]
        )
    renew = control.get("renew_interval_minutes")
    if isinstance(renew, bool) or not isinstance(renew, int) or renew < 1:
        raise ContinuationError("invalid control field: renew_interval_minutes", code="control_invalid")
    control.setdefault(
        "heartbeat_interval_minutes",
        min(DEFAULT_HEARTBEAT_INTERVAL_MINUTES, max(1, renew // 2)),
    )
    control.setdefault("stale_after_minutes", renew)
    timing_source = {
        field: control.get(field)
        for field in (
            "interval_minutes",
            "lease_ttl_minutes",
            "renew_interval_minutes",
            "heartbeat_interval_minutes",
            "stale_after_minutes",
        )
    }
    try:
        timing = continuation_workspace_commands.validate_timing_values(timing_source)
    except ContinuationError as exc:
        raise ContinuationError(str(exc), code="control_invalid") from exc
    control.update(timing)
    timing_profile = str(control.get("timing_profile") or "").strip()
    if not timing_profile:
        timing_profile = next(
            (name for name, profile_values in TIMING_PROFILES.items() if timing == profile_values),
            "legacy",
        )
        control["timing_profile"] = timing_profile
    elif timing_profile not in {*TIMING_PROFILES, "custom", "legacy"}:
        raise ContinuationError("invalid control field: timing_profile", code="control_invalid")
    if control.get("history_policy") != "local_first":
        raise ContinuationError("continuation history_policy must be local_first", code="control_invalid")
    generation = control.get("generation", 0)
    if isinstance(generation, bool) or not isinstance(generation, int) or generation < 0:
        raise ContinuationError("invalid control field: generation", code="control_invalid")
    return control


def _load_state(paths: Mapping[str, Path]) -> dict[str, Any]:
    return _validate_state(_compact_state_lists(_read_json(paths["state"], label="state")))


def _lease_snapshot(paths: Mapping[str, Path], control: Mapping[str, Any]) -> dict[str, Any]:
    path = paths["lease"]
    if not path.exists():
        return {"state": "absent", "path": str(path)}
    try:
        lease = _read_json(path, label="lease")
        required = {
            "schema_version",
            "lease_id",
            "runner_id",
            "task_id",
            "workspace_root",
            "branch",
            "head",
            "issued_at",
            "expires_at",
        }
        if lease.get("schema_version") != LEASE_SCHEMA or required - set(lease):
            raise ContinuationError("lease schema is invalid", code="lease_invalid")
        if lease.get("task_id") != control.get("task_id"):
            raise ContinuationError("lease task identity mismatch", code="lease_invalid")
        if Path(str(lease.get("workspace_root"))).resolve() != Path(str(control["workspace_root"])).resolve():
            raise ContinuationError("lease workspace identity mismatch", code="lease_invalid")
        if lease.get("branch") != control.get("expected_branch"):
            raise ContinuationError("lease branch identity mismatch", code="lease_invalid")
        issued = _parse_iso(lease.get("issued_at"), field="issued_at")
        expires = _parse_iso(lease.get("expires_at"), field="expires_at")
        if expires <= issued:
            raise ContinuationError("lease expiry must be after issue time", code="lease_invalid")
        generation = lease.get("generation")
        if generation is not None and (
            isinstance(generation, bool) or not isinstance(generation, int) or generation < 1
        ):
            raise ContinuationError("lease generation is invalid", code="lease_invalid")
        fence_hash = lease.get("fence_token_hash")
        if fence_hash is not None:
            if not isinstance(fence_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", fence_hash):
                raise ContinuationError("lease fence token hash is invalid", code="lease_invalid")
            if generation is None:
                raise ContinuationError("fenced lease requires generation", code="lease_invalid")
        heartbeat_at: datetime | None = None
        if lease.get("last_heartbeat_at") is not None:
            heartbeat_at = _parse_iso(lease.get("last_heartbeat_at"), field="last_heartbeat_at")
            if heartbeat_at < issued:
                raise ContinuationError("lease heartbeat predates issue time", code="lease_invalid")
        if lease.get("last_renew_at") is not None:
            last_renew_at = _parse_iso(lease.get("last_renew_at"), field="last_renew_at")
            if last_renew_at < issued:
                raise ContinuationError("lease renew timestamp predates issue time", code="lease_invalid")
    except ContinuationError as exc:
        return {"state": "invalid", "path": str(path), "error": str(exc)}
    active = expires > _now()
    stale_after_seconds = int(control["stale_after_minutes"]) * 60
    heartbeat_age_seconds: int | None = None
    liveness_source = "lease_expiry"
    physical_execution = {"state": "absent", "live": False, "probes": []}
    if not active:
        liveness = "expired"
    elif heartbeat_at is None:
        liveness = "legacy_unknown"
        liveness_source = "legacy_lease"
    else:
        heartbeat_age_seconds = max(0, int((_now() - heartbeat_at).total_seconds()))
        liveness = "stale" if heartbeat_age_seconds > stale_after_seconds else "fresh"
        liveness_source = "heartbeat"
        if liveness == "stale":
            physical_execution = _physical_execution_snapshot(
                paths,
                control,
                generation=generation,
            )
            if physical_execution["live"]:
                # Keep the public liveness vocabulary backward compatible so
                # existing coordination/prompt branches continue to treat the
                # owner as verified-live.  The source makes the reason explicit.
                liveness = "fresh"
                liveness_source = "physical_execution"
    orphan_candidate = active and liveness == "stale"
    return {
        "state": "active" if active else "expired",
        "path": str(path),
        "lease": lease,
        "liveness": liveness,
        "liveness_source": liveness_source,
        "orphan_candidate": orphan_candidate,
        "heartbeat_age_seconds": heartbeat_age_seconds,
        "stale_after_seconds": stale_after_seconds,
        "physical_execution": physical_execution,
    }


def _assert_lease_owner(
    snapshot: Mapping[str, Any],
    *,
    lease_id: str,
    fence_token: str | None,
    generation: int | None,
) -> dict[str, Any]:
    if snapshot.get("state") != "active":
        raise ContinuationError(
            f"active lease required; current={snapshot.get('state')}",
            code="lease_not_active",
            exit_code=3,
        )
    raw_lease = snapshot.get("lease")
    if not isinstance(raw_lease, Mapping):
        raise ContinuationError("active lease payload is missing", code="lease_invalid")
    lease = dict(raw_lease)
    if lease.get("lease_id") != lease_id:
        raise ContinuationError(
            "lease id does not match active lease",
            code="lease_mismatch",
            exit_code=3,
        )
    lease_generation = lease.get("generation")
    if lease_generation is not None and generation is None:
        raise ContinuationError(
            "lease generation is required for this lease",
            code="fence_generation_required",
            exit_code=3,
            details={"active_generation": lease_generation},
        )
    if generation is not None and lease_generation != generation:
        raise ContinuationError(
            "lease generation does not match active owner",
            code="fence_generation_mismatch",
            exit_code=3,
            details={"active_generation": lease_generation, "provided_generation": generation},
        )
    expected_hash = lease.get("fence_token_hash")
    if expected_hash is not None:
        if not fence_token:
            raise ContinuationError(
                "fence token is required for this lease",
                code="fence_token_required",
                exit_code=3,
            )
        actual_hash = _fence_token_hash(fence_token)
        if not hmac.compare_digest(str(expected_hash), actual_hash):
            raise ContinuationError(
                "fence token does not match active owner",
                code="fence_token_mismatch",
                exit_code=3,
            )
    return lease


def _assert_lease_owner_with_activity(
    paths: Mapping[str, Path],
    control: Mapping[str, Any],
    snapshot: Mapping[str, Any],
    *,
    lease_id: str,
    fence_token: str | None,
    generation: int | None,
) -> dict[str, Any]:
    lease = _assert_lease_owner(
        snapshot,
        lease_id=lease_id,
        fence_token=fence_token,
        generation=generation,
    )
    continuation_coordination_commands.record_authenticated_owner_activity(
        paths,
        control,
        lease,
        now=_iso(),
    )
    return lease


def _workstream_verification(root: Path, workstream_id: str | None) -> dict[str, Any]:
    if not workstream_id:
        return {"required": False, "ok": True, "status": "not_required"}
    try:
        project = discover_git_project(root)
        target = target_from_registry(project, workstream_id=workstream_id, target_path=None)
        result = verify_target(project, target)
    except SystemExit as exc:
        return {"required": True, "ok": False, "status": "invalid", "message": str(exc)}
    result = dict(result)
    result.update({"required": True, "status": "verified" if result.get("ok") else "invalid"})
    return result


def _status(root: Path, task_id: str | None) -> dict[str, Any]:
    paths = _paths(root, task_id)
    control = _load_control(paths, root)
    state = _load_state(paths)
    git = _git_identity(root)
    identity_errors: list[str] = []
    if git["detached"]:
        identity_errors.append("Git HEAD is detached")
    if git["branch"] != control["expected_branch"]:
        identity_errors.append(
            f"branch mismatch: expected {control['expected_branch']}, got {git['branch']}"
        )
    if state["task_id"] != control["task_id"]:
        identity_errors.append("state task_id does not match control task_id")
    workstream = _workstream_verification(root, control.get("workstream_id"))
    if not workstream.get("ok"):
        identity_errors.append("ACF worktree verification failed")
    lease = _lease_snapshot(paths, control)
    if lease["state"] == "invalid":
        identity_errors.append("lease is malformed or identity-mismatched")
    owner_context_transport: dict[str, Any] = {
        "state": "not_applicable",
        "migration_required": False,
    }
    if lease["state"] == "active" and isinstance(lease.get("lease"), Mapping):
        raw_lease = lease["lease"]
        generation = raw_lease.get("generation")
        verifier = raw_lease.get("fence_token_hash")
        if (
            isinstance(generation, int)
            and not isinstance(generation, bool)
            and generation >= 1
            and isinstance(verifier, str)
        ):
            owner_context_transport = continuation_owner_context.inspect_owner_context_transport(
                paths["directory"],
                workspace_root=root,
                task_id=str(control["task_id"]),
                lease_id=str(raw_lease["lease_id"]),
                generation=generation,
                runner_id=str(raw_lease["runner_id"]),
                credential_verifier=verifier,
            )
        else:
            owner_context_transport = {
                "state": "legacy_unfenced",
                "migration_required": True,
            }
    round_journal, effect_journal = _journal_snapshot(paths, control)
    if round_journal["state"] == "invalid":
        identity_errors.append("round journal is malformed or identity-mismatched")
    if effect_journal["state"] == "invalid":
        identity_errors.append("effect journal is malformed or identity-mismatched")
    pause = _read_json(paths["pause"], label="pause") if paths["pause"].exists() else None
    latest_round = round_journal.get("latest")
    ownerless_running_handoff = bool(
        state["status"] == "running"
        and lease["state"] == "absent"
        and isinstance(latest_round, Mapping)
        and latest_round.get("phase") == "released"
        and latest_round.get("milestone") == "released_to_running_handoff"
    )
    rebaseline_workspace = lease["state"] == "absent" and (
        state["status"] in RUNNABLE_STATUSES or ownerless_running_handoff
    )
    workspace = continuation_workspace_commands.workspace_snapshot(
        root,
        paths,
        control,
        rebaseline=rebaseline_workspace,
    )
    if workspace["state"] == "invalid":
        identity_errors.append("workspace ownership manifest is malformed or identity-mismatched")
    expired_running_round = state["status"] == "running" and lease["state"] == "expired"
    expired_round_head_changed = bool(
        expired_running_round
        and isinstance(lease.get("lease"), Mapping)
        and lease["lease"].get("head") != git["head"]
    )
    effect_summary = effect_journal.get("summary", {})
    effect_reconciliation_required = bool(
        expired_running_round
        and effect_journal["state"] == "valid"
        and isinstance(effect_summary, Mapping)
        and int(effect_summary.get("total", 0)) > 0
    )
    recoverable_expired = (
        expired_running_round
        and not expired_round_head_changed
        and not effect_reconciliation_required
    )
    workspace_payload = dict(workspace)
    handoff_reviewable = False
    if (
        workspace.get("state") == "valid"
        and workspace.get("has_conflicts")
        and ownerless_running_handoff
        and not effect_reconciliation_required
        and not expired_round_head_changed
    ):
        conflicts = list(workspace.get("conflicts") or [])
        if conflicts and all(
            str(item.get("reason")) == "task_owned_handoff_drift" for item in conflicts
        ):
            observation = continuation_handoff_review.handoff_review_observation(
                continuation_workspace_commands.load_workspace_manifest(paths, control) or {},
                task_id=str(control["task_id"]),
                snapshot=continuation_workspace_commands.workspace_current_snapshot(root),
            )
            if observation is not None:
                handoff_reviewable = True
                workspace_payload.update(
                    {
                        "handoff_reviewable": True,
                        "review_path_count": len(observation["paths"]),
                        "review_paths": list(observation["paths"]),
                        "source_generation": observation["source_generation"],
                        "observation_digest": observation["observation_digest"],
                    }
                )
    workspace_has_conflicts = bool(workspace.get("has_conflicts"))
    workspace_unclassified_paths = list(workspace.get("unclassified_paths") or [])
    workspace_claimable = (
        (workspace["state"] == "valid" and not workspace_has_conflicts)
        or (workspace["state"] == "absent" and not workspace_unclassified_paths)
    )
    can_claim = (
        not identity_errors
        and workspace_claimable
        and pause is None
        and lease["state"] in {"absent", "expired"}
        and (state["status"] in RUNNABLE_STATUSES or recoverable_expired or ownerless_running_handoff)
    )
    blocked: list[str] = list(identity_errors)
    if workspace["state"] == "absent" and workspace_unclassified_paths:
        blocked.append("workspace_provenance_missing")
    if workspace_has_conflicts:
        blocked.append("workspace_conflict")
        if handoff_reviewable:
            blocked.append("workspace_handoff_review_required")
    if pause is not None:
        blocked.append("paused")
    if lease["state"] == "active":
        blocked.append("active_lease")
    if owner_context_transport.get("migration_required"):
        blocked.append("owner_context_migration_required")
    orphan_candidate = bool(lease.get("orphan_candidate"))
    if orphan_candidate:
        blocked.append("orphan_candidate")
    if expired_round_head_changed:
        blocked.append("expired_round_head_changed")
    if effect_reconciliation_required:
        blocked.append("effect_reconciliation_required")
    if state["status"] not in RUNNABLE_STATUSES and not recoverable_expired and not ownerless_running_handoff:
        blocked.append(f"state_status:{state['status']}")
    return {
        "ok": not identity_errors,
        "can_claim": can_claim,
        "blocked_reasons": blocked,
        "control": control,
        "state": state,
        "git": git,
        "lease": lease,
        "owner_context_transport": owner_context_transport,
        "round_journal": round_journal,
        "effect_journal": effect_journal,
        "workspace": workspace_payload,
        "pause": pause,
        "workstream": workstream,
        "state_dir": str(paths["directory"]),
        "recoverable_expired_round": recoverable_expired,
        "ownerless_running_handoff": ownerless_running_handoff,
        "expired_round_head_changed": expired_round_head_changed,
        "effect_reconciliation_required": effect_reconciliation_required,
        "orphan_candidate": orphan_candidate,
    }


def _append_unique(existing: Iterable[Any], additions: Iterable[Any]) -> list[Any]:
    result = list(existing)
    for value in additions:
        if value not in result:
            result.append(value)
    return result


def _retire_exact_state_items(
    existing: Iterable[Any],
    retirements: Iterable[str],
    *,
    field: str,
) -> tuple[list[Any], list[str]]:
    """Retire exact current semantic-state entries without guessing identity.

    ``constraints`` and ``open_questions`` are current compact authority hints,
    not append-only history.  When newer authority invalidates one of them, an
    authenticated checkpoint may retire the exact old text.  Exact matching is
    deliberate: fuzzy or substring removal could silently discard a different
    still-authoritative constraint/question.
    """

    result = list(existing)
    removed: list[str] = []
    for raw_value in _append_unique([], retirements):
        value = _validate_text(raw_value, field=field)
        if value not in result:
            raise ContinuationError(
                f"{field} item is not current: {value}",
                code="state_item_not_found",
            )
        result.remove(value)
        removed.append(value)
    return result, removed


def _emit(args: argparse.Namespace, command: str, payload: Mapping[str, Any], exit_code: int = 0) -> int:
    result = sanitize_public_payload({
        "schema_version": 1,
        "command": command,
        "ok": exit_code == 0 and bool(payload.get("ok", True)),
        "error_code": None,
        "next_actions": [],
        **dict(payload),
    })
    assert isinstance(result, dict)
    lists = {"continuation list": "tasks", "continuation effect list": "effects",
             "continuation directive list": "directives"}
    if result["ok"] and command in lists:
        if command == "continuation list":
            result["blocked_count"] = sum(t.get("compatibility") == "blocked" for t in result["tasks"])
        header = result["status"]
        if result.get("blocked_count"):
            header += f" (blocked: {result['blocked_count']}, see --all --json)"
        return emit_page(args, result, lists[command], header=header,
                         line=lambda r: str(r.get("effect_id") or r.get("directive_id") or r.get("task_id") or r.get("task_key") or "-"))
    set_result_payload(args, result)
    if json_enabled(args):
        print_json(result)
    else:
        print(result.get("status") or ("ok" if result["ok"] else "error"))
        if result.get("message"):
            print(result["message"])
        if result.get("next_action"):
            print(f"next_action: {result['next_action']}")
    return exit_code


def _emit_error(args: argparse.Namespace, command: str, exc: ContinuationError) -> int:
    return _emit(
        args,
        command,
        {
            "ok": False,
            "error_code": exc.code,
            "message": str(exc),
            "details": exc.details,
            "next_actions": exc.next_actions or ["Inspect continuation status before retrying."],
        },
        exc.exit_code,
    )


def _guarded(args: argparse.Namespace, command: str, operation) -> int:
    try:
        result = operation()
        return _emit(
            args,
            command,
            result,
            exit_code=0 if bool(result.get("ok", True)) else 2,
        )
    except ContinuationError as exc:
        return _emit_error(args, command, exc)


def continuation_doctor_command(args: argparse.Namespace) -> int:
    def operation() -> dict[str, Any]:
        root = _workspace_root(args.path)
        result = _status(root, args.task_id)
        paths = _paths(root, args.task_id)
        compatibility = continuation_inventory.inspect_task_dir(
            paths["directory"],
            contracts=continuation_workspace_commands.continuation_schema_contract(),
        )
        result["status"] = "healthy" if result["ok"] else "invalid"
        result["next_action"] = result["state"]["next_action"]
        result["state_compatibility"] = {
            "compatibility": compatibility["compatibility"],
            "migration_required": compatibility["migration_required"],
            "migration_files": compatibility["migration_files"],
            "blocked_files": compatibility["blocked_files"],
            "schemas": compatibility["schemas"],
        }
        control = _load_control(paths, root)
        result["directive_hygiene"] = continuation_directive_commands.directive_hygiene(
            paths,
            control,
            now=_iso(),
        )
        next_actions: list[str] = []
        if bool(compatibility["migration_required"]):
            next_actions.append(
                "Run `acf continuation migrate ... --dry-run --json` with no active lease, review the history-preserving plan, then apply it explicitly if appropriate."
            )
        if result["owner_context_transport"].get("migration_required"):
            next_actions.append(
                "This active lease has no usable current owner-context capability. Do not use .90 owner-protected writes or re-enable raw-secret argv/environment transport. If the legitimate pre-.90 owner still has its local token file, migrate it in-process with `acf continuation owner migrate-legacy-token-file ... --legacy-token-file <local-path> --json`; otherwise preserve any already-running pre-upgrade process and use evidence-backed reconcile/recover only after ownership becomes stale/expired."
            )
        if "workspace_provenance_missing" in result["blocked_reasons"]:
            next_actions.extend(
                [
                    "Review every path in workspace.unclassified_paths, then run `acf continuation workspace adopt` with an explicit `--task-owned` or `--baseline-external` classification for each path plus durable evidence refs.",
                    "If any changed path cannot be attributed confidently, do not adopt it; preserve the worktree and keep recovery fail-closed until provenance is resolved.",
                ]
            )
        if result["directive_hygiene"]["finding_count"]:
            next_actions.append(
                "Review directive_hygiene mechanically; do not auto-resolve, withdraw, supersede, or infer semantic completion from age/pressure alone."
            )
        workspace_payload = result.get("workspace")
        if isinstance(workspace_payload, Mapping) and workspace_payload.get("handoff_reviewable"):
            task_flag = f" --task-id {json.dumps(str(result['control']['task_id']))}"
            next_actions.extend(
                [
                    "Run `acf continuation workspace review-handoff "
                    f"{json.dumps(str(result['control']['workspace_root']))}{task_flag} "
                    "--runner-id <runner> --draft-file <local-review.json> --json` to generate the fingerprint-bound review package.",
                    "Review the generated decision draft, then claim in the same activation with "
                    "`acf continuation claim ... --runner-id <same-runner> --handoff-review-file <local-review.json> --json`.",
                ]
            )
        result["next_actions"] = next_actions
        return result

    return _guarded(args, "continuation doctor", operation)


def continuation_claim_command(args: argparse.Namespace) -> int:
    def operation() -> dict[str, Any]:
        root = _workspace_root(args.path)
        paths = _paths(root, args.task_id)
        runner_id = _validate_public_input_text(args.runner_id, field="runner_id")
        with _state_lock(paths["lock"]):
            status = _status(root, args.task_id)
            if not status["ok"]:
                raise ContinuationError(
                    "continuation identity checks failed",
                    code="continuation_invalid",
                    details={"blocked_reasons": status["blocked_reasons"]},
                )
            if status["pause"] is not None:
                raise ContinuationError("continuation is paused", code="continuation_paused", exit_code=3)
            if status["lease"]["state"] == "active":
                raise ContinuationBusy(
                    "another round already owns the worktree",
                    details={"lease": status["lease"].get("lease")},
                )
            state = _load_state(paths)
            if status.get("expired_round_head_changed"):
                lease_head = status["lease"].get("lease", {}).get("head")
                raise ContinuationError(
                    "expired round changed Git HEAD; reconcile the uncertain prior outcome before another claim",
                    code="continuation_reconciliation_required",
                    exit_code=3,
                    details={
                        "lease_head": lease_head,
                        "current_head": status["git"]["head"],
                    },
                    next_actions=[
                        "Inspect commits since the expired lease head and reconcile the prior round before retrying."
                    ],
                )
            if status.get("effect_reconciliation_required"):
                raise ContinuationError(
                    "expired round has durable effect records; reconcile them before another claim",
                    code="continuation_reconciliation_required",
                    exit_code=3,
                    details={"effect_summary": status["effect_journal"].get("summary", {})},
                    next_actions=[
                        "Inspect `acf continuation effect list` and use the formal reconcile/recover path once available; do not resubmit recorded effects."
                    ],
                )
            recoverable = state["status"] == "running" and status["lease"]["state"] == "expired"
            ownerless_running_handoff = bool(status.get("ownerless_running_handoff"))
            if state["status"] not in RUNNABLE_STATUSES and not recoverable and not ownerless_running_handoff:
                raise ContinuationError(
                    f"state is not runnable: {state['status']}", code="continuation_not_runnable", exit_code=3
                )
            review_file = getattr(args, "handoff_review_file", None)
            takeover_review = (
                continuation_handoff_review_commands.load_handoff_review_file(review_file)
                if review_file
                else None
            )
            if takeover_review is None:
                if not status["can_claim"]:
                    raise ContinuationError(
                        "continuation round cannot be claimed from the current workspace state",
                        code="continuation_not_claimable",
                        exit_code=3,
                        details={"blocked_reasons": status["blocked_reasons"]},
                    )
            else:
                # The reviewed takeover path is the only way past task-owned
                # handoff drift.  Every other blocker still fails closed, so
                # this never becomes a broad force-claim.
                remaining_blockers = [
                    reason
                    for reason in status["blocked_reasons"]
                    if reason not in {"workspace_conflict", "workspace_handoff_review_required"}
                ]
                if remaining_blockers:
                    raise ContinuationError(
                        "continuation round cannot be claimed with a handoff review file",
                        code="continuation_not_claimable",
                        exit_code=3,
                        details={"blocked_reasons": remaining_blockers},
                        next_actions=[
                            "Resolve the reported blockers first; --handoff-review-file only resolves task-owned handoff drift."
                        ],
                    )
            control = _load_control(paths, root)
            ttl = int(args.ttl_minutes or control["lease_ttl_minutes"])
            if ttl < 1 or ttl > MAX_LEASE_TTL_MINUTES:
                raise ContinuationError("invalid lease TTL", code="timing_invalid")
            now = _now()
            generation = int(control.get("generation", 0)) + 1
            lease, fence_token = _new_fenced_lease(
                control=control,
                root=root,
                branch=str(status["git"]["branch"]),
                head=str(status["git"]["head"]),
                runner_id=runner_id,
                generation=generation,
                ttl_minutes=ttl,
                now=now,
            )
            directive_context = continuation_directive_commands.directive_context(paths, control)
            continuation_directive_commands.observe_directive_context(lease, directive_context)
            round_journal = _load_round_journal(paths, control)
            try:
                round_journal, round_record = continuation_rounds.begin_round(
                    round_journal,
                    task_id=str(control["task_id"]),
                    generation=generation,
                    lease_id=str(lease["lease_id"]),
                    runner_id=str(lease["runner_id"]),
                    now=_iso(now),
                )
            except continuation_rounds.ContinuationRoundError as exc:
                raise _round_error(exc) from exc
            workspace_manifest = continuation_workspace_commands.load_workspace_manifest(paths, control)
            workspace_snapshot = continuation_workspace_commands.workspace_current_snapshot(root)
            if workspace_manifest is None:
                if workspace_snapshot["entries"]:
                    raise ContinuationError(
                        "legacy continuation has changed paths without ownership provenance",
                        code="workspace_provenance_missing",
                        exit_code=3,
                        details={"paths": [entry["path"] for entry in workspace_snapshot["entries"]]},
                    )
                try:
                    workspace_manifest = continuation_workspace.new_manifest(
                        task_id=str(control["task_id"]),
                        snapshot=workspace_snapshot,
                        now=_iso(now),
                    )
                except continuation_workspace.ContinuationWorkspaceError as exc:
                    raise continuation_workspace_commands.workspace_error(exc) from exc
            takeover_receipt: dict[str, Any] | None = None
            try:
                if takeover_review is None:
                    workspace_manifest = continuation_workspace.begin_generation(
                        workspace_manifest,
                        task_id=str(control["task_id"]),
                        generation=generation,
                        snapshot=workspace_snapshot,
                        now=_iso(now),
                    )
                else:
                    assert workspace_manifest is not None
                    handoff_context = continuation_handoff_review_commands.ownerless_handoff_review_context(
                        paths,
                        control,
                    )
                    allowed_scopes, context_root = (
                        continuation_workspace_commands.workstream_direct_write_scopes(
                            root,
                            str(control.get("workstream_id")) if control.get("workstream_id") else None,
                        )
                    )
                    if control.get("workstream_id") and not allowed_scopes:
                        raise ContinuationError(
                            "bound Workstream has no direct write scope for ownerless handoff takeover",
                            code="workspace_handoff_review_scope_conflict",
                            exit_code=3,
                        )
                    candidate_paths: dict[str, list[str]] = {}
                    for entry in [*workspace_snapshot["entries"], *workspace_manifest["task_owned"]]:
                        path_value = str(entry["path"])
                        candidate_paths.setdefault(
                            path_value,
                            continuation_workspace_commands.workspace_intent_candidates(
                                root, context_root, path_value
                            ),
                        )
                    workspace_manifest, takeover_receipt = continuation_handoff_review.apply_handoff_review(
                        workspace_manifest,
                        task_id=str(control["task_id"]),
                        runner_id=runner_id,
                        snapshot=workspace_snapshot,
                        review=takeover_review,
                        allowed_scopes=allowed_scopes,
                        candidate_paths=candidate_paths,
                        accepted_head=getattr(args, "accept_head", None),
                        handoff_round=handoff_context["latest_round"],
                        receipt_id=str(uuid.uuid4()),
                        now=_iso(now),
                        new_generation=generation,
                    )
            except continuation_workspace.ContinuationWorkspaceError as exc:
                error = continuation_workspace_commands.workspace_error(exc)
                error.exit_code = 3
                error.next_actions = continuation_handoff_review_commands.handoff_review_next_actions(
                    exc.code, root, control
                )
                raise error from exc
            transaction_paths = [
                paths["control"],
                paths["lease"],
                paths["rounds"],
                paths["workspace"],
                paths["state"],
            ]
            if takeover_receipt is not None:
                transaction_paths.append(paths["handoff_takeover"])
            transaction_snapshot = continuation_transaction.snapshot_paths(transaction_paths)
            owner_context = continuation_workspace_commands.deliver_owner_context(
                args,
                paths,
                root=root,
                control=control,
                lease=lease,
                credential=fence_token,
            )
            control["generation"] = generation
            control["updated_at"] = _iso(now)
            try:
                _write_json(paths["control"], control)
                _write_json(paths["lease"], lease)
                _write_json(paths["rounds"], round_journal)
                _write_json(paths["workspace"], workspace_manifest)
                if takeover_receipt is not None:
                    _write_json(paths["handoff_takeover"], takeover_receipt)
                state["status"] = "running"
                state["updated_at"] = _iso()
                if takeover_receipt is not None:
                    state["verification"] = _append_unique(
                        state["verification"],
                        [
                            "Accepted reviewed ownerless handoff WIP for triage; inherited dirty WIP is preserved but not yet proven correct."
                        ],
                    )
                elif recoverable:
                    state["verification"] = _append_unique(
                        state["verification"], ["Recovered an expired lease after identity/workspace ownership checks."]
                    )
                elif ownerless_running_handoff:
                    state["verification"] = _append_unique(
                        state["verification"], ["Resumed from an explicit graceful running handoff."]
                    )
                state = _write_state(paths["state"], state)
            except BaseException as exc:
                try:
                    continuation_transaction.restore_paths(transaction_snapshot)
                except continuation_transaction.ContinuationTransactionError as rollback_exc:
                    raise ContinuationError(
                        "fresh owner commit failed and rollback was incomplete",
                        code="continuation_owner_rollback_failed",
                        exit_code=3,
                        details={
                            "rollback_failed_paths": rollback_exc.failures,
                            "owner_context": owner_context.public_handle(),
                        },
                        next_actions=[
                            "Stop owner-protected writes. Inspect the reported files and owner-context handle before formal reconciliation; do not claim again."
                        ],
                    ) from exc
                continuation_workspace_commands.continuation_owner_context.revoke_owner_context(
                    owner_context,
                    paths["directory"],
                )
                raise ContinuationError(
                    "fresh owner commit failed; pre-call continuation state was restored",
                    code="continuation_owner_commit_failed",
                    exit_code=3,
                ) from exc
            try:
                continuation_workspace_commands.continuation_owner_context.revoke_other_owner_contexts(
                    paths["directory"],
                    keep=owner_context.handle,
                )
            except BaseException:
                # Stale-handle hygiene happens only after the new generation is
                # fully committed.  Cleanup failure must never turn a successful
                # owner transition into an ambiguous caller-visible failure.
                pass
            payload = {
                "status": "claimed",
                "task_id": control["task_id"],
                "lease": _public_lease(lease),
                "owner_context": owner_context.public_handle(),
                "generation": generation,
                "round": round_record,
                "workspace": continuation_workspace.summary(
                    workspace_manifest,
                    task_id=str(control["task_id"]),
                ),
                "stage": state["stage"],
                "next_action": state["next_action"],
                "timing_profile": control["timing_profile"],
                "heartbeat_interval_minutes": control["heartbeat_interval_minutes"],
                "stale_after_minutes": control["stale_after_minutes"],
                "renew_interval_minutes": control["renew_interval_minutes"],
                "directive_context": directive_context,
            }
            if takeover_receipt is not None:
                payload["handoff_takeover"] = {
                    "status": "accepted_for_triage",
                    "receipt_id": takeover_receipt["receipt_id"],
                    "source_generation": takeover_receipt["source_generation"],
                    "new_generation": takeover_receipt["new_generation"],
                    "inherited_dirty_wip_count": len(takeover_receipt["inherited_dirty_wip_paths"]),
                    "inherited_dirty_wip_paths": list(takeover_receipt["inherited_dirty_wip_paths"]),
                    "preserved_external_paths": list(takeover_receipt["preserved_external_paths"]),
                    "cleaned_paths": list(takeover_receipt["cleaned_paths"]),
                    "required_initial_action": "triage_inherited_wip",
                }
            return payload

    return _guarded(args, "continuation claim", operation)


def continuation_recover_command(args: argparse.Namespace) -> int:
    def operation() -> dict[str, Any]:
        root = _workspace_root(args.path)
        paths = _paths(root, args.task_id)
        runner_id = _validate_public_input_text(args.runner_id, field="runner_id")
        with _state_lock(paths["lock"]):
            control = _load_control(paths, root)
            (
                receipt,
                status,
                observation,
                effect_journal,
                effect_reconciliations,
            ) = continuation_recovery_commands.validate_recovery_inputs(
                root,
                paths,
                control,
                task_id=args.task_id,
                reconcile_id=str(args.reconcile_id),
            )
            assertions = receipt["assertions"]
            owner_ended = assertions.get("owner_ended") is True
            accepted_head = assertions.get("accepted_head")
            decision, reasons = continuation_recovery.reconcile_decision(
                status,
                observation,
                owner_ended=owner_ended,
                accepted_head=str(accepted_head) if accepted_head is not None else None,
                evidence_refs=[str(value) for value in receipt["evidence_refs"]],
                effect_reconciliations=effect_reconciliations,
            )
            if decision != "eligible":
                raise ContinuationError(
                    "current state no longer satisfies the recorded reconciliation",
                    code="recovery_not_authorized",
                    exit_code=3,
                    details={"reasons": reasons},
                )

            ttl = int(args.ttl_minutes or control["lease_ttl_minutes"])
            if ttl < 1 or ttl > MAX_LEASE_TTL_MINUTES:
                raise ContinuationError("invalid lease TTL", code="timing_invalid")
            old_lease_payload = status["lease"].get("lease")
            if not isinstance(old_lease_payload, Mapping):
                raise ContinuationError("recoverable lease is missing", code="lease_invalid")
            old_lease = dict(old_lease_payload)
            old_generation = old_lease.get("generation")
            generation = max(
                int(control.get("generation", 0)),
                int(old_generation) if isinstance(old_generation, int) and not isinstance(old_generation, bool) else 0,
            ) + 1
            now = _now()
            lease, fence_token = _new_fenced_lease(
                control=control,
                root=root,
                branch=str(status["git"]["branch"]),
                head=str(status["git"]["head"]),
                runner_id=runner_id,
                generation=generation,
                ttl_minutes=ttl,
                now=now,
            )

            reconciled_effect_journal, reconciled_effects = (
                continuation_recovery_commands.apply_recovery_effect_reconciliations(
                    effect_journal,
                    task_id=str(control["task_id"]),
                    generation=generation,
                    reconciliations=effect_reconciliations,
                    reconcile_id=str(receipt["receipt_id"]),
                    now=_iso(now),
                )
            )

            workspace_snapshot = continuation_workspace_commands.workspace_current_snapshot(root)
            workspace_manifest = continuation_workspace_commands.load_workspace_manifest(paths, control)
            try:
                if workspace_manifest is None:
                    if not status["git"]["clean"]:
                        raise ContinuationError(
                            "dirty recovery requires an existing workspace ownership manifest",
                            code="workspace_manifest_missing",
                            exit_code=3,
                        )
                    workspace_manifest = continuation_workspace.new_manifest(
                        task_id=str(control["task_id"]),
                        snapshot=workspace_snapshot,
                        now=_iso(now),
                    )
                    workspace_manifest = continuation_workspace.begin_generation(
                        workspace_manifest,
                        task_id=str(control["task_id"]),
                        generation=generation,
                        snapshot=workspace_snapshot,
                        now=_iso(now),
                    )
                elif isinstance(old_generation, int) and not isinstance(old_generation, bool):
                    workspace_manifest = continuation_workspace.recover_generation(
                        workspace_manifest,
                        task_id=str(control["task_id"]),
                        previous_generation=old_generation,
                        generation=generation,
                        snapshot=workspace_snapshot,
                        now=_iso(now),
                    )
                else:
                    if not status["git"]["clean"]:
                        raise ContinuationError(
                            "legacy dirty recovery cannot prove workspace ownership",
                            code="workspace_generation_mismatch",
                            exit_code=3,
                        )
                    workspace_manifest = continuation_workspace.begin_generation(
                        workspace_manifest,
                        task_id=str(control["task_id"]),
                        generation=generation,
                        snapshot=workspace_snapshot,
                        now=_iso(now),
                    )
            except continuation_workspace.ContinuationWorkspaceError as exc:
                raise continuation_workspace_commands.workspace_error(exc) from exc
            workspace_summary = continuation_workspace.summary(
                workspace_manifest,
                task_id=str(control["task_id"]),
            )

            coordination_state = continuation_coordination_commands.load_coordination_state(
                paths,
                control,
                now=_iso(now),
            )
            challenge_resolution = None
            if isinstance(old_generation, int) and not isinstance(old_generation, bool):
                try:
                    coordination_state, challenge_resolution = continuation_coordination.resolve_recovery(
                        coordination_state,
                        task_id=str(control["task_id"]),
                        owner_generation=old_generation,
                        recovery_generation=generation,
                        reconcile_receipt_id=str(receipt["receipt_id"]),
                        now=_iso(now),
                    )
                except continuation_coordination.ContinuationCoordinationError as exc:
                    raise continuation_coordination_commands.coordination_error(exc) from exc

            round_journal = _load_round_journal(paths, control)
            if isinstance(old_generation, int) and not isinstance(old_generation, bool):
                try:
                    round_journal, _ = continuation_rounds.finish_round(
                        round_journal,
                        task_id=str(control["task_id"]),
                        generation=old_generation,
                        lease_id=str(old_lease["lease_id"]),
                        reconciling=True,
                        milestone="superseded_by_recovery",
                        evidence_refs=[f"reconcile:{receipt['receipt_id']}"],
                        now=_iso(now),
                    )
                except continuation_rounds.ContinuationRoundError as exc:
                    raise _round_error(exc) from exc
            try:
                round_journal, round_record = continuation_rounds.begin_round(
                    round_journal,
                    task_id=str(control["task_id"]),
                    generation=generation,
                    lease_id=str(lease["lease_id"]),
                    runner_id=str(lease["runner_id"]),
                    now=_iso(now),
                )
            except continuation_rounds.ContinuationRoundError as exc:
                raise _round_error(exc) from exc

            control["generation"] = generation
            control["updated_at"] = _iso(now)
            state = _load_state(paths)
            state["status"] = "running"
            state["updated_at"] = _iso(now)
            state["verification"] = _append_unique(
                state["verification"],
                [f"Recovered continuation ownership via reconcile receipt {receipt['receipt_id']}."],
            )
            # Validate/compact the final continuation state before any of the
            # generation-transfer files are persisted.  Older releases wrote
            # control/lease/round/workspace first and could therefore leave a
            # half-committed fresh lease when the final state write rejected
            # an over-capacity verification list.
            state = _validate_state(_compact_state_lists(state))
            recovery = {
                "schema_version": continuation_recovery.RECOVERY_SCHEMA,
                "recovery_id": str(uuid.uuid4()),
                "reconcile_receipt_id": receipt["receipt_id"],
                "task_id": control["task_id"],
                "recovered_at": _iso(now),
                "previous_lease_id": old_lease["lease_id"],
                "previous_generation": old_generation,
                "new_lease_id": lease["lease_id"],
                "new_generation": generation,
                "runner_id": lease["runner_id"],
                "head": status["git"]["head"],
                "effect_digest": observation["effect_digest"],
                "reconciled_effect_digest": continuation_recovery.json_digest(reconciled_effect_journal),
                "effect_reconciliations": [str(effect["logical_key"]) for effect in reconciled_effects],
                "workspace_digest": workspace_summary["manifest_digest"],
                "coordination_digest": observation["coordination_digest"],
                "challenge_resolution": challenge_resolution,
            }
            transaction_snapshot = continuation_transaction.snapshot_paths(
                [
                    paths["control"],
                    paths["lease"],
                    paths["rounds"],
                    paths["effects"],
                    paths["workspace"],
                    paths["state"],
                    paths["coordination"],
                    paths["recovery"],
                ]
            )
            owner_context = continuation_workspace_commands.deliver_owner_context(
                args,
                paths,
                root=root,
                control=control,
                lease=lease,
                credential=fence_token,
            )
            try:
                _write_json(paths["control"], control)
                _write_json(paths["lease"], lease)
                _write_json(paths["rounds"], round_journal)
                if effect_reconciliations:
                    _write_json(paths["effects"], reconciled_effect_journal)
                _write_json(paths["workspace"], workspace_manifest)
                state = _write_state(paths["state"], state)
                if challenge_resolution is not None:
                    _write_json(paths["coordination"], coordination_state)
                _write_json(paths["recovery"], recovery)
            except BaseException as exc:
                try:
                    continuation_transaction.restore_paths(transaction_snapshot)
                except continuation_transaction.ContinuationTransactionError as rollback_exc:
                    raise ContinuationError(
                        "recovery owner commit failed and rollback was incomplete",
                        code="continuation_owner_rollback_failed",
                        exit_code=3,
                        details={
                            "rollback_failed_paths": rollback_exc.failures,
                            "owner_context": owner_context.public_handle(),
                        },
                        next_actions=[
                            "Stop owner-protected writes. Inspect the reported files and owner-context handle before formal reconciliation; do not recover again."
                        ],
                    ) from exc
                continuation_workspace_commands.continuation_owner_context.revoke_owner_context(
                    owner_context,
                    paths["directory"],
                )
                raise ContinuationError(
                    "recovery owner commit failed; pre-call continuation state was restored",
                    code="continuation_owner_commit_failed",
                    exit_code=3,
                ) from exc
            try:
                continuation_workspace_commands.continuation_owner_context.revoke_other_owner_contexts(
                    paths["directory"],
                    keep=owner_context.handle,
                )
            except BaseException:
                pass
            return {
                "status": "recovered",
                "task_id": control["task_id"],
                "lease": _public_lease(lease),
                "owner_context": owner_context.public_handle(),
                "generation": generation,
                "round": round_record,
                "recovery": recovery,
                "workspace": workspace_summary,
                "next_action": state["next_action"],
                "timing_profile": control["timing_profile"],
                "heartbeat_interval_minutes": control["heartbeat_interval_minutes"],
                "stale_after_minutes": control["stale_after_minutes"],
                "renew_interval_minutes": control["renew_interval_minutes"],
            }

    return _guarded(args, "continuation recover", operation)


def continuation_checkpoint_command(args: argparse.Namespace) -> int:
    def operation() -> dict[str, Any]:
        root = _workspace_root(args.path)
        paths = _paths(root, args.task_id)
        with _state_lock(paths["lock"]):
            control = _load_control(paths, root)
            snapshot = _lease_snapshot(paths, control)
            continuation_workspace_commands.assert_owner_context(
                args,
                paths,
                root=root,
                control=control,
                snapshot=snapshot,
            )
            state = _load_state(paths)
            if args.status:
                if args.status not in STATE_STATUSES:
                    raise ContinuationError("unsupported continuation status", code="state_invalid")
                state["status"] = args.status
            if args.stage:
                state["stage"] = _validate_public_input_text(args.stage, field="stage")
            if args.next_action:
                state["next_action"] = _validate_public_input_text(
                    args.next_action,
                    field="next_action",
                )
            superseded_constraints = args.supersede_constraint or []
            resolved_open_questions = args.resolve_open_question or []
            if (superseded_constraints or resolved_open_questions) and not args.evidence_ref:
                raise ContinuationError(
                    "retiring a current constraint/open question requires --evidence-ref",
                    code="state_authority_evidence_required",
                )
            state["constraints"], retired_constraints = _retire_exact_state_items(
                state.get("constraints", []),
                superseded_constraints,
                field="constraint",
            )
            state["open_questions"], retired_open_questions = _retire_exact_state_items(
                state.get("open_questions", []),
                resolved_open_questions,
                field="open_question",
            )
            updates = {
                "completed": args.completed or [],
                "constraints": args.constraint or [],
                "evidence_refs": args.evidence_ref or [],
                "open_questions": args.open_question or [],
                "plan_refs": args.plan_ref or [],
                "verification": args.verification or [],
            }
            for field, values in updates.items():
                validated_values = [
                    _validate_public_input_text(value, field=field)
                    for value in values
                ]
                state[field] = _append_unique(state.get(field, []), validated_values)
            state["updated_at"] = _iso()
            state = _write_state(paths["state"], state)
            return {
                "status": "checkpointed",
                "state": state,
                "next_action": state["next_action"],
                "retired_state_items": {
                    "constraints": retired_constraints,
                    "open_questions": retired_open_questions,
                },
            }

    return _guarded(args, "continuation checkpoint", operation)


def continuation_release_command(args: argparse.Namespace) -> int:
    # Compatibility shim for callers that imported the historical command from
    # this module. Runtime parser wiring lives in the bounded release adapter.
    from ai_context_framework.commands.continuation_release import (
        continuation_release_command as release_command,
    )

    return release_command(args)


def register_round_effect_parsers(subparsers, add_json_argument) -> None:
    continuation_directive_commands.register_directive_parser(subparsers, add_json_argument)
    continuation_parsers.register_round_effect_parsers(
        subparsers,
        add_json_argument,
        round_phases=ROUND_PHASES,
        effect_statuses=EFFECT_STATUSES,
        progress_command=continuation_journal_commands.continuation_progress_command,
        effect_prepare_command=continuation_journal_commands.continuation_effect_prepare_command,
        effect_update_command=continuation_journal_commands.continuation_effect_update_command,
        effect_list_command=continuation_journal_commands.continuation_effect_list_command,
        register_recovery_parsers=continuation_recovery_commands.register_recovery_parsers,
    )


continuation_init_command = continuation_setup_commands.continuation_init_command
continuation_configure_command = continuation_setup_commands.continuation_configure_command
continuation_prompt_command = continuation_workspace_commands.continuation_prompt_command
continuation_workspace_adopt_command = continuation_workspace_commands.continuation_workspace_adopt_command
continuation_workspace_status_command = continuation_workspace_commands.continuation_workspace_status_command
continuation_workspace_intent_command = continuation_workspace_commands.continuation_workspace_intent_command
continuation_workspace_refresh_command = continuation_workspace_commands.continuation_workspace_refresh_command
continuation_coordination_status_command = continuation_coordination_commands.continuation_coordination_status_command
continuation_coordination_attempt_command = continuation_coordination_commands.continuation_coordination_attempt_command
continuation_coordination_challenge_command = continuation_coordination_commands.continuation_coordination_challenge_command
continuation_reconcile_command = continuation_recovery_commands.continuation_reconcile_command
continuation_issue_command = continuation_issue_commands.continuation_issue_command
continuation_assert_owner_command = continuation_owner_commands.continuation_assert_owner_command
continuation_heartbeat_command = continuation_owner_commands.continuation_heartbeat_command
continuation_migrate_legacy_token_file_command = continuation_owner_commands.continuation_migrate_legacy_token_file_command
continuation_effect_prepare_command = continuation_journal_commands.continuation_effect_prepare_command
continuation_effect_update_command = continuation_journal_commands.continuation_effect_update_command
continuation_effect_list_command = continuation_journal_commands.continuation_effect_list_command
continuation_progress_command = continuation_journal_commands.continuation_progress_command
continuation_workspace_review_handoff_command = (
    continuation_handoff_review_commands.continuation_workspace_review_handoff_command
)
continuation_renew_command = continuation_owner_commands.continuation_renew_command
continuation_pause_command = continuation_pause_commands.continuation_pause_command
continuation_resume_command = continuation_pause_commands.continuation_resume_command
register_workspace_parsers = continuation_workspace_commands.register_workspace_parsers
register_configure_parser = continuation_workspace_commands.register_configure_parser
register_coordination_parsers = continuation_coordination_commands.register_coordination_parsers
register_issue_parser = continuation_issue_commands.register_issue_parser
register_execution_parser = continuation_execution_commands.register_execution_parser
register_owner_parser = continuation_owner_commands.register_owner_parser


__all__ = [
    "continuation_assert_owner_command",
    "continuation_checkpoint_command",
    "continuation_claim_command",
    "continuation_configure_command",
    "continuation_coordination_attempt_command",
    "continuation_coordination_challenge_command",
    "continuation_coordination_status_command",
    "continuation_doctor_command",
    "continuation_effect_list_command",
    "continuation_effect_prepare_command",
    "continuation_effect_update_command",
    "continuation_heartbeat_command",
    "continuation_init_command",
    "continuation_issue_command",
    "continuation_migrate_legacy_token_file_command",
    "continuation_pause_command",
    "continuation_progress_command",
    "continuation_prompt_command",
    "continuation_reconcile_command",
    "continuation_recover_command",
    "continuation_release_command",
    "continuation_renew_command",
    "continuation_resume_command",
    "continuation_workspace_adopt_command",
    "continuation_workspace_intent_command",
    "continuation_workspace_refresh_command",
    "continuation_workspace_status_command",
    "register_round_effect_parsers",
    "register_coordination_parsers",
    "register_configure_parser",
    "register_execution_parser",
    "register_owner_parser",
    "register_workspace_parsers",
    "register_issue_parser",
]
