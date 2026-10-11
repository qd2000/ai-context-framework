"""Dependency-light exact-byte storage primitives for Continuation.

This module imports only shared canonical/CAS/storage contracts and no command
or compatibility facade. Higher layers can therefore depend on the same
snapshot, rollback, immutable-publication and canonical-record helpers without
creating a facade-to-implementation import cycle.
"""

from __future__ import annotations

import json
import os
import stat
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from ai_context_framework.continuation_transaction_contracts import (
    ContinuationCanonicalJsonError,
    ContinuationCasConflict,
    ContinuationImmutableConflict,
    ContinuationRequestInvalid,
    _WINDOWS_RESERVED_BASENAMES,
    canonical_json_bytes,
)


class ContinuationTransactionError(RuntimeError):
    """A bounded rollback could not restore every target."""

    def __init__(self, failures: list[str]) -> None:
        super().__init__("continuation transaction rollback failed")
        self.failures = failures


@dataclass(frozen=True)
class FileSnapshot:
    path: Path
    existed: bool
    content: bytes | None


def _write_all(fd: int, content: bytes) -> None:
    view = memoryview(content)
    while view:
        written = os.write(fd, view)
        if written <= 0:  # pragma: no cover - defensive OS boundary
            raise OSError("continuation write made no progress")
        view = view[written:]


def publish_immutable_bytes(
    path: Path,
    content: bytes,
    *,
    write_all: Callable[[int, bytes], None] | None = None,
) -> str:
    """Create one immutable artifact and verify exact-byte replay.

    New bytes are first written and flushed to a same-directory staging file.
    The final locator is then published with an atomic create-if-absent hard
    link, so a process crash while writing can leave only an orphan staging
    file, never a partial final artifact. Existing final bytes are replayed
    exactly and are never replaced. Windows parent-directory durability still
    has the Protocol v2 P-level limitation documented by the frozen contract.

    ``write_all`` is an internal compatibility seam used by the transaction
    facade's existing fault-injection tests. Normal callers use this module's
    exact-byte writer.
    """

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        existing = path.read_bytes()
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise ContinuationImmutableConflict(path) from exc
    else:
        if existing != content:
            raise ContinuationImmutableConflict(path)
        return "replayed"

    write_all = _write_all if write_all is None else write_all
    temp_path = path.with_name(f".{path.name}.publish-{os.getpid()}-{time.time_ns()}")
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(temp_path, flags, 0o600)
        try:
            write_all(fd, content)
            os.fsync(fd)
        finally:
            os.close(fd)

        try:
            os.link(temp_path, path)
        except FileExistsError:
            try:
                existing = path.read_bytes()
            except OSError as exc:
                raise ContinuationImmutableConflict(path) from exc
            if existing != content:
                raise ContinuationImmutableConflict(path)
            return "replayed"
        except OSError as exc:
            raise ContinuationImmutableConflict(path) from exc

        try:
            reopened = path.read_bytes()
        except OSError as exc:
            raise ContinuationImmutableConflict(path) from exc
        if reopened != content:
            raise ContinuationImmutableConflict(path)
        return "created"
    finally:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass


def _decode_canonical_record(path: Path, content: bytes) -> tuple[dict[str, Any], bytes]:
    """Decode exact canonical JSON bytes already read from one protocol path."""

    def reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        record: dict[str, Any] = {}
        for key, value in pairs:
            if key in record:
                raise ContinuationCanonicalJsonError(
                    f"mutable record contains duplicate key: {key}"
                )
            record[key] = value
        return record

    try:
        decoded = content.decode("utf-8")
        record = json.loads(decoded, object_pairs_hook=reject_duplicate_keys)
    except (UnicodeDecodeError, json.JSONDecodeError, ContinuationCanonicalJsonError) as exc:
        raise ContinuationCasConflict(path) from exc
    if not isinstance(record, Mapping):
        raise ContinuationCasConflict(path)
    candidate = dict(record)
    try:
        if canonical_json_bytes(candidate) != content:
            raise ContinuationCasConflict(path)
    except ContinuationCanonicalJsonError as exc:
        raise ContinuationCasConflict(path) from exc
    return candidate, content


def _read_canonical_record(path: Path) -> tuple[dict[str, Any], bytes]:
    """Read one mutable Protocol v2 record without accepting non-canonical JSON."""

    try:
        content = path.read_bytes()
    except OSError as exc:
        raise ContinuationCasConflict(path) from exc
    return _decode_canonical_record(path, content)


def _require_exact_artifact_bytes(path: Path, expected: bytes) -> None:
    """Require one durable artifact to match the expected bytes exactly."""

    try:
        current = path.read_bytes()
    except OSError as exc:
        raise ContinuationCasConflict(path) from exc
    if current != expected:
        raise ContinuationCasConflict(path)


def _observe_optional_canonical_record(
    path: Path,
    validator: Any,
) -> tuple[str, dict[str, Any] | None]:
    """Observe one optional record without collapsing unknown into absence."""

    try:
        content = path.read_bytes()
    except FileNotFoundError:
        return "verified_absent", None
    except OSError:
        return "unknown", None
    try:
        record, _ = _decode_canonical_record(path, content)
        validated = validator(record)
    except (ContinuationCasConflict, ContinuationCanonicalJsonError):
        return "unknown", None
    return "present", validated


def _runtime_locator_component_redirects(path: Path) -> bool:
    if path.is_symlink():
        return True
    is_junction = getattr(path, "is_junction", None)
    if callable(is_junction) and is_junction():
        return True
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        return False
    attributes = int(getattr(metadata, "st_file_attributes", 0) or 0)
    reparse_flag = int(getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))
    return bool(attributes & reparse_flag)


def _resolve_runtime_locator(runtime_root: Path, locator: str) -> Path:
    """Resolve one protocol locator without permitting path redirection.

    Safe-locator schemas are only the first layer. Durable protocol reads and
    writes must also reject filesystem aliases that can redirect a syntactically
    valid task-local locator outside the runtime root.
    """

    if not isinstance(locator, str) or not locator or "\\" in locator:
        raise ContinuationRequestInvalid("caller-request locator is not a safe relative path")
    segments = locator.split("/")
    if any(not segment or segment in {".", ".."} for segment in segments):
        raise ContinuationRequestInvalid("caller-request locator contains an invalid path segment")
    for segment in segments:
        if ":" in segment or segment.endswith((" ", ".")):
            raise ContinuationRequestInvalid(
                "caller-request locator contains a Windows-unsafe path segment"
            )
        basename = segment.split(".", 1)[0].upper()
        if basename in _WINDOWS_RESERVED_BASENAMES:
            raise ContinuationRequestInvalid(
                "caller-request locator contains a reserved path segment"
            )

    root = Path(os.path.abspath(os.fspath(runtime_root)))
    candidate = root.joinpath(*segments)
    try:
        if _runtime_locator_component_redirects(root):
            raise ContinuationRequestInvalid(
                "caller-request runtime root cannot be a symbolic link, junction, or reparse point",
                path=root,
            )
        current = root
        for segment in segments:
            current = current / segment
            if _runtime_locator_component_redirects(current):
                raise ContinuationRequestInvalid(
                    "caller-request locator cannot traverse a symbolic link, junction, or reparse point",
                    path=current,
                )
        resolved_root = root.resolve(strict=True)
        resolved_candidate = candidate.resolve(strict=False)
    except ContinuationRequestInvalid:
        raise
    except OSError as exc:
        raise ContinuationRequestInvalid(
            "caller-request locator cannot be validated",
            path=candidate,
        ) from exc
    if resolved_candidate != resolved_root and not resolved_candidate.is_relative_to(resolved_root):
        raise ContinuationRequestInvalid(
            "caller-request locator resolves outside the runtime root",
            path=candidate,
        )
    return candidate


def snapshot_paths(paths: Iterable[Path]) -> list[FileSnapshot]:
    snapshots: list[FileSnapshot] = []
    seen: set[Path] = set()
    for raw_path in paths:
        path = Path(raw_path)
        if path in seen:
            continue
        seen.add(path)
        try:
            content = path.read_bytes()
        except FileNotFoundError:
            snapshots.append(FileSnapshot(path=path, existed=False, content=None))
        else:
            snapshots.append(FileSnapshot(path=path, existed=True, content=content))
    return snapshots


def _atomic_write_bytes(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(f".{path.name}.rollback-{os.getpid()}-{time.time_ns()}")
    try:
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)
        fd = os.open(temp_path, flags, 0o600)
        try:
            _write_all(fd, content)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(temp_path, path)
    finally:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass


def _cas_replace_canonical_bytes(
    path: Path,
    *,
    expected_bytes: bytes,
    replacement_bytes: bytes,
) -> str:
    """Replace one mutable record only from exact expected canonical bytes.

    This helper assumes the caller already holds the task state lock required
    by Protocol v2. It also recognizes response-loss replay: if the durable
    bytes already equal the requested replacement, no second write occurs.
    """

    try:
        current = path.read_bytes()
    except OSError as exc:
        raise ContinuationCasConflict(path) from exc
    if current == replacement_bytes:
        return "replayed"
    if current != expected_bytes:
        raise ContinuationCasConflict(path)
    _atomic_write_bytes(path, replacement_bytes)
    try:
        reopened = path.read_bytes()
    except OSError as exc:
        raise ContinuationCasConflict(path) from exc
    if reopened != replacement_bytes:
        raise ContinuationCasConflict(path)
    return "updated"


def restore_paths(snapshots: Iterable[FileSnapshot]) -> None:
    failures: list[str] = []
    for snapshot in reversed(list(snapshots)):
        try:
            if snapshot.existed:
                assert snapshot.content is not None
                _atomic_write_bytes(snapshot.path, snapshot.content)
            else:
                snapshot.path.unlink(missing_ok=True)
        except OSError:
            failures.append(str(snapshot.path))
    if failures:
        raise ContinuationTransactionError(failures)


__all__ = [
    "ContinuationTransactionError",
    "FileSnapshot",
    "publish_immutable_bytes",
    "restore_paths",
    "snapshot_paths",
]
