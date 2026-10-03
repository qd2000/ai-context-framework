"""Ordinary-exception rollback for the continuation release write-set.

Release's canonical write-set is bounded to these task-local targets:

* ``state.json``: always, with the selected released/paused/reconciling state.
* ``rounds.json``: when a fenced generation has a round journal.
* ``workspace.json``: when a workspace manifest exists and handoff is planned.
* ``last_run.json``: always, with the release receipt.
* ``coordination.json``: only when owner-release planning changes timeout or
  challenge state.  The helper must return this after-image without writing it.
* ``lease.json``: always deleted as the final canonical mutation.

The owner-context handle is best-effort cleanup after this canonical commit;
it is intentionally outside the rollback set.  Control, pause, and Git/workspace
observations are read-only inputs.  This executor covers ordinary exceptions
inside one Python process, not process or machine interruption.
"""

from __future__ import annotations

import json
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from ai_context_framework.continuation_transaction import _atomic_write_bytes


@dataclass(frozen=True)
class ReleaseMutation:
    """One canonical file after-image, or ``None`` for a deletion."""

    path: Path
    after_image: bytes | None


class ReleaseSnapshotError(RuntimeError):
    def __init__(self, path: Path) -> None:
        super().__init__(f"could not snapshot release target: {path}")
        self.path = path


class ReleaseCommitError(RuntimeError):
    def __init__(self, path: Path) -> None:
        super().__init__(f"release mutation failed; canonical before-images were restored: {path}")
        self.path = path


class ReleaseRollbackError(RuntimeError):
    def __init__(self, path: Path, failed_paths: Sequence[Path]) -> None:
        failed = tuple(dict.fromkeys(str(item) for item in failed_paths))
        super().__init__(f"release mutation and rollback failed; inspect: {', '.join(failed)}")
        self.path = path
        self.failed_paths = failed


def json_after_image(payload: Mapping[str, Any]) -> bytes:
    """Serialize a complete canonical JSON after-image before any write."""

    text = json.dumps(
        dict(payload),
        ensure_ascii=False,
        indent=2,
        sort_keys=True,
        allow_nan=False,
    ) + "\n"
    return text.encode("utf-8")


def json_mutation(path: Path, payload: Mapping[str, Any]) -> ReleaseMutation:
    return ReleaseMutation(Path(path), json_after_image(payload))


def delete_mutation(path: Path) -> ReleaseMutation:
    return ReleaseMutation(Path(path), None)


def _unlink_path(path: Path, *, missing_ok: bool) -> None:
    path.unlink(missing_ok=missing_ok)


def _is_redirecting_component(path: Path) -> bool:
    """Return whether one existing path component can redirect traversal."""

    if path.is_symlink():
        return True
    is_junction = getattr(path, "is_junction", None)
    if is_junction is not None and is_junction():
        return True
    if os.name == "nt":
        try:
            attributes = getattr(path.lstat(), "st_file_attributes", 0)
        except FileNotFoundError:
            return False
        if attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400):
            return True
    return False


def _assert_unredirected_target(path: Path) -> None:
    """Reject a target if it or any existing ancestor redirects traversal."""

    absolute = Path(os.path.abspath(os.fspath(path)))
    try:
        for component in (absolute, *absolute.parents):
            if _is_redirecting_component(component):
                raise ReleaseSnapshotError(path)
    except ReleaseSnapshotError:
        raise
    except OSError as exc:
        raise ReleaseSnapshotError(path) from exc


class ReleasePlanBuilder:
    """Prepare the fixed release write-set before any canonical mutation.

    The caller supplies only already-validated domain after-images.  No
    arbitrary path or additional mutation may be added through this API.
    """

    def __init__(self, paths: Mapping[str, Path]) -> None:
        self._paths = paths

    def build(
        self,
        *,
        state: Mapping[str, Any],
        receipt: Mapping[str, Any],
        round_journal: Mapping[str, Any] | None = None,
        workspace_manifest: Mapping[str, Any] | None = None,
        coordination_after_image: Mapping[str, Any] | None = None,
    ) -> tuple[ReleaseMutation, ...]:
        payloads = (
            ("state", state),
            ("rounds", round_journal),
            ("workspace", workspace_manifest),
            ("receipt", receipt),
            ("coordination", coordination_after_image),
        )
        mutations: list[ReleaseMutation] = []
        targets: set[Path] = set()
        for key, payload in payloads:
            if payload is None:
                continue
            path = Path(self._paths[key])
            canonical = path.resolve(strict=False)
            if canonical in targets:
                raise ValueError(f"duplicate release canonical target: {path}")
            targets.add(canonical)
            mutations.append(ReleaseMutation(path, json_after_image(payload)))

        lease = Path(self._paths["lease"])
        if lease.resolve(strict=False) in targets:
            raise ValueError(f"release lease aliases another canonical target: {lease}")
        mutations.append(delete_mutation(lease))
        return tuple(mutations)


class ExceptionAtomicReleaseExecutor:
    """Snapshot, apply, verify, and restore one bounded release file set."""

    def __init__(
        self,
        *,
        write_bytes: Callable[[Path, bytes], None] | None = None,
        unlink_path: Callable[..., None] | None = None,
        read_bytes: Callable[[Path], bytes] | None = None,
    ) -> None:
        self._write_bytes = write_bytes or _atomic_write_bytes
        self._unlink_path = unlink_path or _unlink_path
        self._read_bytes = read_bytes or (lambda path: path.read_bytes())

    def execute(self, mutations: Sequence[ReleaseMutation]) -> None:
        planned = tuple(mutations)
        seen: set[Path] = set()
        for mutation in planned:
            path = Path(mutation.path)
            if path in seen:
                raise ValueError(f"release plan contains a duplicate target: {path}")
            seen.add(path)
            if mutation.after_image is not None and not isinstance(mutation.after_image, bytes):
                raise TypeError(f"release after-image must be bytes or None: {path}")

        before: dict[Path, bytes | None] = {}
        for mutation in planned:
            path = Path(mutation.path)
            _assert_unredirected_target(path)
            try:
                before[path] = self._read_bytes(path)
            except FileNotFoundError:
                before[path] = None
            except Exception as exc:
                raise ReleaseSnapshotError(path) from exc

        attempted: list[Path] = []
        current_path: Path | None = None
        try:
            for mutation in planned:
                current_path = Path(mutation.path)
                attempted.append(current_path)
                if mutation.after_image is None:
                    self._unlink_path(current_path, missing_ok=False)
                    try:
                        self._read_bytes(current_path)
                    except FileNotFoundError:
                        continue
                    raise OSError("release delete verification failed")
                self._write_bytes(current_path, mutation.after_image)
                if self._read_bytes(current_path) != mutation.after_image:
                    raise OSError("release after-image verification failed")
        except Exception as exc:
            rollback_failed: list[Path] = []
            for path in reversed(attempted):
                old_image = before[path]
                try:
                    if old_image is None:
                        self._unlink_path(path, missing_ok=True)
                        try:
                            self._read_bytes(path)
                        except FileNotFoundError:
                            continue
                        raise OSError("release rollback delete verification failed")
                    self._write_bytes(path, old_image)
                    if self._read_bytes(path) != old_image:
                        raise OSError("release rollback after-image verification failed")
                except Exception:
                    rollback_failed.append(path)
            if rollback_failed:
                raise ReleaseRollbackError(current_path or Path("."), rollback_failed) from exc
            raise ReleaseCommitError(current_path or Path(".")) from exc


__all__ = [
    "ExceptionAtomicReleaseExecutor",
    "ReleasePlanBuilder",
    "ReleaseCommitError",
    "ReleaseMutation",
    "ReleaseRollbackError",
    "ReleaseSnapshotError",
    "delete_mutation",
    "json_after_image",
    "json_mutation",
]
