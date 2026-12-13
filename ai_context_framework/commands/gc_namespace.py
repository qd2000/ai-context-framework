"""Fail-closed checks for usage-only namespaces, shared by preview and apply."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

from ai_context_framework.constants import USAGE_LOCK_FILE_NAME, USAGE_LOG_CONFIG_NAME
from ai_context_framework.observability import LOG_NAMES


OBSERVER_SCHEMAS = {
    "observer_status.json": "acf.observer.status.v1",
    "targets.json": "acf.observer.targets.v1",
    "state/current.json": "acf.observer.current.v1",
    "history/index.json": "acf.observer.history-index.v1",
}


def anchor_available(root: Path) -> bool:
    if not root.is_absolute() or not root.anchor:
        return False
    try:
        with os.scandir(root.anchor):
            return True
    except OSError:
        return False


def missing_root_blockers(values: set[str]) -> list[str]:
    if len(values) != 1:
        return ["conflicting_project_roots" if values else "missing_recorded_root"]
    root = Path(next(iter(values)))
    if ".." in root.parts or not anchor_available(root):
        return ["anchor_unavailable"]
    try:
        root.lstat()
    except FileNotFoundError:
        # A dangling junction or symlink is not proof of an absent project.
        for parent in root.parents:
            try:
                parent.lstat()
                if not parent.is_dir() or linked(parent):
                    return ["project_path_uncertain"]
                return []
            except FileNotFoundError:
                continue
        return ["anchor_unavailable"]
    except OSError:
        return ["project_path_uncertain"]
    return ["resolvable_real_project_root"]


def linked(path: Path) -> bool:
    info = path.lstat()
    return (stat.S_ISLNK(info.st_mode)
            or bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
            or (stat.S_ISREG(info.st_mode) and info.st_nlink != 1))


def observer_files(directory: Path) -> list[Path] | None:
    """Only retired, schema-bound snapshots. Notes, arbitrary exports and locks stay."""
    base = directory / "observer"
    files = []
    for item in base.iterdir():
        if linked(item):
            return None
        if item.name in {"state", "history"} and item.is_dir():
            files.extend(item.iterdir())
        else:
            files.append(item)
    if base / "observer_status.json" not in files:
        return None
    for item in files:
        schema = OBSERVER_SCHEMAS.get(item.relative_to(base).as_posix())
        if not schema or linked(item) or not item.is_file():
            return None
        doc = json.loads(item.read_bytes())
        if not isinstance(doc, dict) or doc.get("schema_version") != schema or doc.get("project_id") != directory.name:
            return None
    return files


def inspect_namespace(directory: Path, extended: bool, *, locked: bool = False):
    """Build an explicit removal inventory. Never recurse into durable state."""
    files, folders, blockers = [], [], []
    if linked(directory) or linked(directory.parent):
        return [], [], ["linked_namespace"]
    for entry in directory.iterdir():
        if linked(entry):
            blockers.append("linked_entry")
        elif entry.name == USAGE_LOCK_FILE_NAME:
            if not locked:
                blockers.append("active_lock")
        elif entry.name in {"continuation", "closeout"}:
            blockers.append(f"has_{entry.name}_state")
        elif entry.name == USAGE_LOG_CONFIG_NAME and entry.is_file():
            config = json.loads(entry.read_bytes())
            if not isinstance(config, dict) or set(config) - {"usage_log_enabled", "schema_version", "full"}:
                blockers.append("unknown_config")
            files.append(entry)
        elif entry.name == "logs" and entry.is_dir():
            folders.append(entry)
            for part in entry.iterdir():
                if part.name not in LOG_NAMES or linked(part) or not part.is_file():
                    blockers.append("unknown_log_entry")
                else:
                    files.append(part)
        elif entry.name == "observer" and extended and entry.is_dir():
            snapshots = observer_files(directory)
            if snapshots is None:
                blockers.append("unverified_observer")
            else:
                files.extend(snapshots)
                folders.extend(p for p in entry.iterdir() if p.is_dir())
                folders.append(entry)
        else:
            blockers.append("has_non_log_state")
    return files, folders, blockers
