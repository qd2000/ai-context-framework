"""Global usage-log project inventory command."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from pathlib import Path
from typing import Iterable

from ai_context_framework.pagination import add_page_arguments, emit_page

from ai_context_framework.observability import acf_home, usage_project_dir, usage_volumes, read_log_set as read_jsonl_events
from ai_context_framework.paths import infer_context_profile, infer_project_root, is_context_root


def projects_root_from_log_root(value: Path | None) -> Path:
    root = (value.expanduser().resolve() if value is not None else acf_home())
    return root if root.name == "projects" else root / "projects"


def command_counts(events: Iterable[dict[str, object]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for event in events:
        command = str(event.get("command") or "unknown")
        counts[command] = counts.get(command, 0) + 1
    return counts


def error_counts(events: Iterable[dict[str, object]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for event in events:
        code = event.get("error_code")
        if code:
            key = str(code)
            counts[key] = counts.get(key, 0) + 1
    return counts


def top_commands(events: Iterable[dict[str, object]], limit: int = 8) -> list[dict[str, object]]:
    counts = command_counts(events)
    return [
        {"command": command, "count": count}
        for command, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:limit]
    ]


def is_synthetic_project_id(project_id: str) -> bool:
    prefixes = (
        "acf-",
        "init-status-check-",
        "human-note",
        "worklog",
        "workstream",
        "plan-reference-",
        "task-stage-",
        "new-object-",
        "tmp",
        "Temp-",
        "wheel-context-",
        "matrix-project-",
        "standard-project-",
    )
    return project_id.startswith(prefixes)


def context_classification(context: Path) -> str:
    if context.name == "template":
        return "template_context"
    lowered_parts = [part.lower() for part in context.parts]
    if any("archive" in part for part in lowered_parts) or context.parent.name.upper() == "TEMP":
        return "archive_or_temp_context"
    return "resolved_context"


def context_match_payload(context: Path) -> dict[str, object]:
    project_root = infer_project_root(context).resolve()
    return {
        "resolved_project_root": str(project_root),
        "context_root": str(context.resolve()),
        "context_profile": infer_context_profile(context),
        "classification": context_classification(context),
    }


def context_match_priority(payload: dict[str, object]) -> int:
    context_root = str(payload.get("context_root") or "").replace("\\", "/")
    classification = str(payload.get("classification") or "")
    if context_root.endswith("/docs/ai"):
        return 0
    if classification == "resolved_context":
        return 1
    if classification == "archive_or_temp_context":
        return 2
    if classification == "template_context":
        return 3
    return 4


def event_context_match(events: list[dict[str, object]]) -> dict[str, object] | None:
    for event in reversed(events):
        context_value = event.get("context_root")
        if isinstance(context_value, str) and context_value.strip():
            context = Path(context_value).expanduser().resolve()
            if is_context_root(context):
                return context_match_payload(context)
            project_value = event.get("project_root")
            return {
                "resolved_project_root": str(Path(project_value).expanduser().resolve()) if isinstance(project_value, str) and project_value.strip() else None,
                "context_root": str(context),
                "context_profile": None,
                "classification": "missing_path",
            }
        project_value = event.get("project_root")
        if isinstance(project_value, str) and project_value.strip():
            project_root = Path(project_value).expanduser().resolve()
            for candidate in (project_root / "docs" / "ai", project_root / "docs-acf" / "ai"):
                if is_context_root(candidate):
                    return context_match_payload(candidate)
            return {
                "resolved_project_root": str(project_root),
                "context_root": None,
                "context_profile": None,
                "classification": "missing_path",
            }
    return None


def scan_context_roots(scan_roots: list[Path]) -> dict[str, dict[str, object]]:
    resolved: dict[str, dict[str, object]] = {}
    for root in scan_roots:
        root = root.expanduser().resolve()
        if not root.exists():
            continue
        candidates = [root] if is_context_root(root) else []
        for agents in root.rglob("AGENTS.md"):
            parent = agents.parent
            if is_context_root(parent):
                candidates.append(parent)
        for context in candidates:
            project_root = infer_project_root(context).resolve()
            project_id = usage_project_dir(project_root).name
            payload = context_match_payload(context)
            existing = resolved.get(project_id)
            if existing is not None and context_match_priority(existing) <= context_match_priority(payload):
                continue
            resolved[project_id] = payload
    return resolved


def collect_log_projects(
    *,
    log_root: Path | None,
    scan_roots: list[Path],
    min_events: int,
    include_unresolved: bool,
    by_repo: bool = False,
    repo_id: str | None = None,
) -> dict[str, object]:
    projects_root = projects_root_from_log_root(log_root)
    scanned = scan_context_roots(scan_roots)
    rows: list[dict[str, object]] = []
    groups = {}
    raw_project_count = 0
    raw_event_count = 0
    bad_line_count = 0
    resolved_context_count = 0
    classification_counts: dict[str, int] = {}
    if projects_root.exists():
        for directory in sorted(path for path in projects_root.iterdir() if path.is_dir()):
            log_path = directory / "logs" / "usage.jsonl"
            if not usage_volumes(log_path):
                continue
            events, bad_lines = read_jsonl_events(log_path)
            raw_project_count += 1
            raw_event_count += len(events)
            bad_line_count += bad_lines
            project_id = directory.name
            context_match = scanned.get(project_id) or event_context_match(events)
            if context_match is not None:
                classification = str(context_match["classification"])
                if classification == "resolved_context":
                    resolved_context_count += 1
            elif is_synthetic_project_id(project_id):
                classification = "synthetic_or_test_like"
            else:
                classification = "unresolved_log"
            classification_counts[classification] = classification_counts.get(classification, 0) + 1
            if classification in {"unresolved_log", "synthetic_or_test_like", "missing_path"} and not include_unresolved:
                continue
            partitions = defaultdict(list)
            for event in events:
                ident = event.get("repo_id")
                ident = ident if isinstance(ident, str) and ident else None
                if not repo_id or repo_id == ident:
                    partitions[ident].append(event)
            if by_repo:
                # No guessed attribution for pre-repo_id and non-Git events.
                for ident, records in partitions.items():
                    key = ("repo", ident) if ident else ("project", project_id)
                    group = groups.setdefault(key, {
                        "project_id": ident or project_id, "repo_id": ident, "project_count": 0,
                        "classification": "repository" if ident else "unattributed",
                        "event_count": 0, "commands": Counter(), "error_counts": Counter(),
                        "first_event_at": None, "latest_event_at": None,
                    })
                    group["project_count"] += 1
                    group["event_count"] += len(records)
                    group["commands"].update(command_counts(records))
                    group["error_counts"].update(error_counts(records))
                    dates = [str(e["timestamp"]) for e in records if e.get("timestamp")]
                    if dates:
                        group["first_event_at"] = min(group["first_event_at"] or dates[0], min(dates))
                        group["latest_event_at"] = max(group["latest_event_at"] or dates[0], max(dates))
                continue
            if repo_id:
                if repo_id not in partitions:
                    continue
                events = partitions[repo_id]
            if len(events) < min_events:
                continue
            row = {
                "project_id": project_id,
                "repo_id": next(iter(partitions)) if len(partitions) == 1 else None,
                "event_count": len(events),
                "first_event_at": events[0].get("timestamp") if events else None,
                "latest_event_at": events[-1].get("timestamp") if events else None,
                "classification": classification,
                "top_commands": top_commands(events),
                "error_counts": error_counts(events),
                "log_path": str(log_path),
            }
            if context_match is not None:
                row.update(context_match)
            rows.append(row)
    for group in groups.values():
        if group["event_count"] >= min_events:
            counts = group.pop("commands")
            group["top_commands"] = [{"command": k, "count": v} for k, v in counts.most_common(8)]
            rows.append(group)
    for project_id, scan_match in scanned.items():
        if usage_volumes(projects_root / project_id / "logs" / "usage.jsonl"):
            continue
        classification = str(scan_match["classification"])
        if min_events > 0 or repo_id or by_repo:
            continue
        classification_counts[classification] = classification_counts.get(classification, 0) + 1
        if classification == "resolved_context":
            resolved_context_count += 1
        row = {
            "project_id": project_id,
            "event_count": 0,
            "first_event_at": None,
            "latest_event_at": None,
            "classification": classification,
            "top_commands": [],
            "error_counts": {},
            **scan_match,
        }
        rows.append(row)
    rows.sort(key=lambda item: (str(item.get("latest_event_at") or ""), str(item.get("project_id"))), reverse=True)
    return {
        "command": "log projects",
        "ok": True,
        "acf_home": str(projects_root.parent),
        "projects_root": str(projects_root),
        "by_repo": by_repo,
        "raw_project_count": raw_project_count,
        "raw_event_count": raw_event_count,
        "bad_line_count": bad_line_count,
        "resolved_context_count": resolved_context_count,
        "classification_counts": classification_counts,
        "projects": rows,
    }


def register_log_projects_parser(subparsers, add_json_argument) -> None:
    parser = subparsers.add_parser("projects", help="summarize all usage-log projects")
    parser.add_argument("--log-root", type=Path, default=None, help="ACF home or projects directory to read")
    parser.add_argument("--scan-root", type=Path, action="append", default=None, help="scan for real context roots; can be repeated")
    parser.add_argument("--min-events", type=int, default=0, help="minimum event count for listed projects")
    parser.add_argument("--include-unresolved", action="store_true", help="include log-only projects not matched to scan roots")
    parser.add_argument("--by-repo", action="store_true", help="aggregate events by Git common directory")
    parser.add_argument("--repo-id", help="only count events carrying this repository ID")
    add_page_arguments(parser)
    add_json_argument(parser)
    parser.set_defaults(func=log_projects_command)


def log_projects_command(args: argparse.Namespace) -> int:
    payload = collect_log_projects(
        log_root=getattr(args, "log_root", None),
        scan_roots=getattr(args, "scan_root", None) or [],
        min_events=max(0, int(getattr(args, "min_events", 0) or 0)),
        include_unresolved=args.include_unresolved or args.by_repo or bool(args.repo_id),
        by_repo=args.by_repo,
        repo_id=args.repo_id,
    )
    return emit_page(args, payload, "projects",
                     header=f"projects: {payload['raw_project_count']}\nevents: {payload['raw_event_count']}",
                     line=lambda r: f"{r['project_id']}\t{r['classification']}\t{r['event_count']}")
