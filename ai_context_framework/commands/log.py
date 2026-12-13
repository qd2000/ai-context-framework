"""Usage log command handlers and event recording."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from ai_context_framework.pagination import add_page_arguments, emit_page

from ai_context_framework.constants import JSON_SCHEMA_VERSION
from ai_context_framework.json_contract import (
    check_after_enabled,
    dry_run_enabled,
    get_result_payload,
    json_enabled,
    print_json,
)
from ai_context_framework.models import ContextLocation
from ai_context_framework.commands.log_gc import register_gc_parser
from ai_context_framework.commands.log_inventory import register_log_projects_parser
from ai_context_framework.commands.log_issue import (
    apply_issue_ledger,
    read_issue_ledger,
    register_log_issue_parser,
)
from ai_context_framework.observability import (
    acf_home,
    append_usage_event,
    filter_usage_events,
    parse_usage_since,
    parse_usage_timestamp,
    read_usage_events,
    summarize_usage_events,
    usage_config_path,
    usage_log_enabled,
    usage_log_path,
    usage_log_status_payload,
    utc_now_iso,
    write_usage_config,
    prune_usage_events,
    read_usage_config,
    usage_volumes,
    read_log_volume,
)
from ai_context_framework.paths import (
    discover_context,
    make_context_location,
    relative_display_path,
    require_context_root,
    resolve_context_root,
    resolve_status_location,
)
from ai_context_framework.sensitive_data import contains_credential_like_text, sanitize_public_payload


def command_label(args: argparse.Namespace) -> str:
    command = getattr(args, "command", "") or ""
    if command == "new":
        return f"new {getattr(args, 'entry_type', '')}".strip()
    if command == "writeback":
        return f"writeback {getattr(args, 'writeback_command', '')}".strip()
    if command == "edit":
        edit_target = getattr(args, "edit_target", "")
        if edit_target == "section":
            return f"edit section {getattr(args, 'section_command', '')}".strip()
        if edit_target == "table":
            return f"edit table {getattr(args, 'table_command', '')}".strip()
    if command in {"feedback", "human", "worklog", "links", "draft"}:
        return f"{command} {getattr(args, command + '_command', '')}".strip()
    if command == "log":
        return f"log {getattr(args, 'log_command', '')}".strip()
    if command == "version":
        return f"version {getattr(args, 'version_command', '')}".strip()
    if command == "plan":
        plan_command = getattr(args, "plan_command", "")
        if plan_command == "stage":
            return f"plan stage {getattr(args, 'plan_stage_command', '')}".strip()
        return f"plan {plan_command}".strip()
    if command == "task":
        return f"task {getattr(args, 'task_command', '')}".strip()
    if command == "archive":
        return f"archive {getattr(args, 'archive_command', '')}".strip()
    if command == "decisions":
        return f"decisions {getattr(args, 'decisions_command', '')}".strip()
    if command == "knowledge":
        return f"knowledge {getattr(args, 'knowledge_command', '')}".strip()
    if command == "review":
        return f"review {getattr(args, 'review_command', '')}".strip()
    if command == "audit":
        return f"audit {getattr(args, 'audit_command', '')}".strip()
    if command == "curate":
        return f"curate {getattr(args, 'curate_command', '')}".strip()
    if command == "doctor":
        return "doctor"
    if command == "workstream":
        return f"workstream {getattr(args, 'workstream_command', '')}".strip()
    if command == "worktree":
        return f"worktree {getattr(args, 'worktree_command', '')}".strip()
    if command == "continuation":
        continuation_command = getattr(args, "continuation_command", "")
        if continuation_command == "owner":
            return f"continuation owner {getattr(args, 'continuation_owner_command', '')}".strip()
        return f"continuation {continuation_command}".strip()
    if command == "link":
        return f"link {getattr(args, 'link_command', '')}".strip()
    return command


def usage_loggable(args: argparse.Namespace) -> bool:
    if getattr(args, "command", None) == "upgrade" and bool(getattr(args, "plan", False)):
        return False
    return getattr(args, "command", None) != "log"


def context_location_for_args(args: argparse.Namespace) -> ContextLocation:
    command = getattr(args, "command", None)
    if command in {"status", "next", "log"}:
        return resolve_status_location(getattr(args, "path", None))
    if command == "check":
        return make_context_location(resolve_context_root(getattr(args, "path", None)))
    if command == "init":
        return make_context_location(getattr(args, "target").resolve())
    if command == "simplify":
        return make_context_location(getattr(args, "target").resolve())
    if command == "upgrade":
        return make_context_location(require_context_root(getattr(args, "path", None)))
    if command == "linkify":
        return make_context_location(require_context_root(getattr(args, "path", None)))
    if command == "link":
        return make_context_location(require_context_root(getattr(args, "path", None)))
    if command == "new":
        return make_context_location(require_context_root(getattr(args, "path", None)))
    if command == "writeback":
        return make_context_location(require_context_root(getattr(args, "path", None)))
    if command == "edit":
        return make_context_location(require_context_root(getattr(args, "context", None)))
    if command in {"plan", "task", "archive", "decisions", "knowledge", "review", "audit", "doctor",
                   "workstream", "feedback", "human", "links", "draft", "curate", "worklog"}:
        return make_context_location(require_context_root(getattr(args, "path", None)))
    if command in {"worktree", "continuation"}:
        start = Path(getattr(args, "path", None) or Path.cwd()).resolve()
        try:
            return discover_context(start)
        except SystemExit:
            completed = subprocess.run(
                ["git", "-C", str(start), "rev-parse", "--show-toplevel"],
                check=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            if completed.returncode != 0 or not completed.stdout.strip():
                raise
            project_root = Path(completed.stdout.strip()).resolve()
            return ContextLocation(
                project_root=project_root,
                context_root=project_root,
                profile="git",
            )
    raise SystemExit("usage log is not available for this command")


def relative_usage_paths(values: object, project_root: Path) -> list[str]:
    if not isinstance(values, list):
        return []
    paths: list[str] = []
    for value in values:
        if not isinstance(value, str):
            continue
        paths.append(relative_display_path(Path(value).resolve(), project_root))
    return paths


def check_counts(payload: dict[str, object]) -> tuple[int, int]:
    check = payload.get("check")
    if not isinstance(check, dict):
        return 0, 0
    errors = check.get("errors")
    warnings = check.get("warnings")
    return (
        len(errors) if isinstance(errors, list) else 0,
        len(warnings) if isinstance(warnings, list) else 0,
    )


def build_usage_event(
    args: argparse.Namespace,
    location: ContextLocation,
    exit_code: int,
    duration_ms: int,
) -> dict[str, object]:
    payload = get_result_payload(args)
    error_count, warning_count = check_counts(payload)
    return {
        "schema_version": JSON_SCHEMA_VERSION,
        "timestamp": utc_now_iso(),
        "command": command_label(args),
        "project_root": str(location.project_root),
        "context_root": str(location.context_root),
        "cwd_rel": relative_display_path(Path.cwd().resolve(), location.project_root),
        "context_rel": relative_display_path(location.context_root, location.project_root),
        "profile": location.profile,
        "ok": bool(payload.get("ok", exit_code == 0)),
        "exit_code": exit_code,
        "error_code": payload.get("error_code"),
        "duration_ms": duration_ms,
        "dry_run": dry_run_enabled(args),
        "check_after": check_after_enabled(args),
        "strict": bool(getattr(args, "strict", False)),
        "json": json_enabled(args),
        "changed_files": relative_usage_paths(payload.get("changed_files"), location.project_root),
        "check_errors_count": error_count,
        "check_warnings_count": warning_count,
    }


# Positive list: unrecognized commands, lifecycle actions and authorizations
# stay logged. A heartbeat writes the lease and is not a read-only probe.
QUIET_READS = {
    "status", "check", "next", "doctor", "review stale", "audit context",
    "archive list", "worklog list", "knowledge list", "feedback list", "human list",
    "plan status", "plan reference list", "plan stage list", "edit section get",
    "workstream list", "workstream status", "workstream show", "workstream context",
    "workstream dashboard", "workstream next-actions", "workstream stage list",
    "worktree list", "worktree audit", "worktree verify", "draft status",
    "continuation status", "continuation doctor", "continuation list", "continuation prompt",
    "continuation workspace status", "continuation directive list", "continuation effect list",
    "continuation coordination status",
}


def quiet_success(args: argparse.Namespace, exit_code: int) -> bool:
    result = get_result_payload(args)
    if exit_code or result.get("ok") is False or result.get("error_code") or result.get("changed_files"):
        return False
    if any(result.get(k) for k in ("timed_out_challenge_ids", "blocked_count", "blockers", "blocked_reasons")):
        return False
    if getattr(args, "command", "") == "doctor" and (
        getattr(args, "fix", "none") != "none" or getattr(args, "report", False)
        or getattr(args, "draft_semantic", False)
    ):
        return False
    # Supervised executions expose a structured child command, never a read label.
    label = result.get("command") or command_label(args)
    return isinstance(label, str) and label in QUIET_READS


def record_usage_event(args: argparse.Namespace, exit_code: int, duration_ms: int) -> None:
    if not usage_loggable(args) and not (exit_code and getattr(args, "command", "") == "log"
                                         and getattr(args, "path", None) is not None):
        return
    try:
        location = context_location_for_args(args)
        config = read_usage_config(location.project_root)
        if not config.get("usage_log_enabled") or (not config.get("full") and quiet_success(args, exit_code)):
            return
        append_usage_event(location.project_root, build_usage_event(args, location, exit_code, duration_ms))
    except (SystemExit, Exception):  # Telemetry must never change the command result.
        return


def log_enable_command(args: argparse.Namespace) -> int:
    location = resolve_status_location(args.path)
    write_usage_config(location.project_root, True, full=args.full)
    payload: dict[str, object] = {
        "command": "log enable",
        "ok": True,
        "enabled": True,
        "full": args.full,
        "project_root": str(location.project_root),
        "config_path": str(usage_config_path(location.project_root)),
        "log_path": str(usage_log_path(location.project_root)),
    }
    if json_enabled(args):
        print_json(payload)
    else:
        print(f"usage log enabled: {usage_log_path(location.project_root)}")
    return 0


def log_disable_command(args: argparse.Namespace) -> int:
    location = resolve_status_location(args.path)
    write_usage_config(location.project_root, False)
    payload: dict[str, object] = {
        "command": "log disable",
        "ok": True,
        "enabled": False,
        "project_root": str(location.project_root),
        "config_path": str(usage_config_path(location.project_root)),
        "log_path": str(usage_log_path(location.project_root)),
    }
    if json_enabled(args):
        print_json(payload)
    else:
        print(f"usage log disabled: {usage_log_path(location.project_root)}")
    return 0


def log_status_command(args: argparse.Namespace) -> int:
    location = resolve_status_location(args.path)
    payload = usage_log_status_payload(location.project_root)
    if json_enabled(args):
        print_json(payload)
    else:
        state = "enabled" if payload["enabled"] else "disabled"
        print(f"usage log: {state}")
        print(f"project root: {payload['project_root']}")
        print(f"log path: {payload['log_path']}")
        print(f"events: {payload['event_count']}")
        if payload["latest_event_at"]:
            print(f"latest event: {payload['latest_event_at']}")
    return 0


def log_tail_command(args: argparse.Namespace) -> int:
    location = resolve_status_location(args.path)
    events = read_usage_events(location.project_root)
    public_tail_events = sanitize_public_payload(events[::-1])
    assert isinstance(public_tail_events, list)
    payload: dict[str, object] = {
        "command": "log tail",
        "ok": True,
        "project_root": str(location.project_root),
        "log_path": str(usage_log_path(location.project_root)),
        "limit": args.limit,
        "event_count": len(public_tail_events),
        "events": public_tail_events,
    }
    def chronological(page):
        page["events"].reverse()
        page["event_count"] = page["returned_count"]

    return emit_page(args, payload, "events", project=chronological,
                     line=lambda event: json.dumps(event, ensure_ascii=False, sort_keys=True))


def log_summarize_command(args: argparse.Namespace) -> int:
    if args.days is not None and args.days < 0:
        raise SystemExit("log summarize days cannot be negative")
    if args.repo_id:
        if args.path:
            raise SystemExit("use --repo-id without a project path")
        events = [event for event in _collect_issue_events(None, True)[0] if event.get("repo_id") == args.repo_id]
        location = None
    else:
        location = resolve_status_location(args.path)
        events = read_usage_events(location.project_root)
    since = parse_usage_since(args.since) if args.since else None
    if args.days is not None:
        days_since = datetime.now(timezone.utc) - timedelta(days=args.days)
        since = max(since, days_since) if since is not None else days_since
    filtered_events = filter_usage_events(events, since=since, commands=args.command_filter or (), errors_only=args.errors_only)
    payload: dict[str, object] = {
        "command": "log summarize",
        "ok": True,
        "project_root": str(location.project_root) if location else None,
        "log_path": str(usage_log_path(location.project_root)) if location else None,
        "repo_id": args.repo_id,
        "filters": {
            "days": args.days,
            "since": args.since,
            "command": args.command_filter or [],
            "errors_only": args.errors_only,
        },
        "total_event_count": len(events),
        **summarize_usage_events(filtered_events),
    }
    if json_enabled(args):
        print_json(payload)
    else:
        print(f"events: {payload['event_count']}")
        print(f"ok: {payload['ok_count']}")
        print(f"failed: {payload['failed_count']}")
        print(f"dry-run: {payload['dry_run_count']}")
        print(f"changed files: {payload['changed_files_count']}")
        print("commands:")
        for command, count in sorted(payload["command_counts"].items()):
            print(f"- {command}: {count}")
        if payload["error_counts"]:
            print("errors:")
            for error_code, count in sorted(payload["error_counts"].items()):
                print(f"- {error_code}: {count}")
    return 0


_ISSUE_SEVERITY_RANK = {"low": 1, "medium": 2, "high": 3, "critical": 4}


def _continuation_issue_groups(events: list[dict[str, object]]) -> list[dict[str, object]]:
    groups: dict[str, dict[str, object]] = {}
    for event in sorted(events, key=lambda item: str(item.get("timestamp") or "")):
        event_kind = event.get("event_kind")
        if event_kind == "continuation_issue_resolution":
            fingerprint = str(event.get("fingerprint") or "")
            current = groups.get(fingerprint)
            if current is not None:
                current["status"] = "resolved"
                current["resolved_at"] = event.get("timestamp")
                current["resolution_text"] = event.get("text")
                current["resolution_evidence_refs"] = list(event.get("evidence_refs") or [])
            continue
        if event_kind != "continuation_issue":
            continue
        fingerprint = str(event.get("fingerprint") or "")
        if not fingerprint:
            seed = "|".join(
                str(event.get(key) or "")
                for key in ("category", "related_command", "text")
            )
            fingerprint = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:20]
        current = groups.get(fingerprint)
        severity = str(event.get("severity") or "medium")
        if current is None:
            current = {
                "fingerprint": fingerprint,
                "category": event.get("category"),
                "severity": severity,
                "text": event.get("text"),
                "count": 0,
                "first_seen": event.get("timestamp"),
                "last_seen": event.get("timestamp"),
                "tasks": [],
                "projects": [],
                "evidence_refs": [],
                "related_commands": [],
                "status": "open",
                "resolved_at": None,
                "resolution_text": None,
                "resolution_evidence_refs": [],
                "reopened_at": None,
            }
            groups[fingerprint] = current
        elif current.get("status") == "resolved":
            current["status"] = "open"
            current["reopened_at"] = event.get("timestamp")
            current["resolved_at"] = None
            current["resolution_text"] = None
            current["resolution_evidence_refs"] = []
        current["count"] = int(current["count"]) + 1
        current["last_seen"] = event.get("timestamp")
        if _ISSUE_SEVERITY_RANK.get(severity, 2) > _ISSUE_SEVERITY_RANK.get(
            str(current.get("severity") or "medium"), 2
        ):
            current["severity"] = severity
        for field, event_key in (
            ("tasks", "task_id"),
            ("projects", "project_root"),
            ("related_commands", "related_command"),
        ):
            value = event.get(event_key)
            if value and value not in current[field]:
                current[field].append(value)
        for value in event.get("evidence_refs") or []:
            if value not in current["evidence_refs"]:
                current["evidence_refs"].append(value)
    return sorted(
        groups.values(),
        key=lambda item: (
            _ISSUE_SEVERITY_RANK.get(str(item.get("severity") or "medium"), 2),
            str(item.get("last_seen") or ""),
        ),
        reverse=True,
    )


def _issue_summary(groups: list[dict[str, object]]) -> dict[str, object]:
    by_severity: dict[str, int] = {}
    by_status: dict[str, int] = {}
    by_category: dict[str, int] = {}
    for group in groups:
        severity = str(group.get("severity") or "medium")
        by_severity[severity] = by_severity.get(severity, 0) + 1
        status = str(group.get("status") or "open")
        by_status[status] = by_status.get(status, 0) + 1
        category = str(group.get("category") or "other")
        by_category[category] = by_category.get(category, 0) + 1
    return {
        "total": len(groups),
        "by_severity": dict(sorted(by_severity.items())),
        "by_status": dict(sorted(by_status.items())),
        "by_category": dict(sorted(by_category.items())),
    }


def _collect_issue_events(
    path: Path | None,
    all_projects: bool,
) -> tuple[list[dict[str, object]], list[str], str | None]:
    events: list[dict[str, object]] = []
    paths: list[str] = []
    if all_projects:
        projects_root = acf_home() / "projects"
        if projects_root.is_dir():
            for directory in sorted(projects_root.iterdir()):
                for log_path in usage_volumes(directory / "logs/usage.jsonl"):
                    paths.append(str(log_path))
                    events.extend(read_log_volume(log_path)[0])
        return events, paths, None
    location = resolve_status_location(path)
    project_root = str(location.project_root)
    paths.extend(map(str, usage_volumes(usage_log_path(location.project_root))))
    events = read_usage_events(location.project_root)
    return events, paths, project_root


def log_issues_command(args: argparse.Namespace) -> int:
    events, paths, project_root = _collect_issue_events(
        getattr(args, "path", None),
        bool(getattr(args, "all_projects", False)),
    )
    groups = _continuation_issue_groups(events)
    apply_issue_ledger(groups, read_issue_ledger())
    if bool(getattr(args, "open_only", False)):
        groups = [group for group in groups if group.get("status") == "open"]
    total_issue_count = len(groups)
    occurrence_count = sum(int(group.get("count") or 0) for group in groups)
    summary_only = bool(getattr(args, "summary_only", False))
    public_groups = [] if summary_only else sanitize_public_payload(groups)
    path_limit = 20
    include_paths = bool(getattr(args, "include_paths", False))
    if include_paths or len(paths) <= path_limit:
        payload_paths = paths
        paths_truncated = False
    else:
        payload_paths = paths[:path_limit]
        paths_truncated = True
    payload: dict[str, object] = {
        "command": "log issues",
        "ok": True,
        "project_root": project_root,
        "all_projects": bool(getattr(args, "all_projects", False)),
        "log_path_count": len(paths),
        "log_paths_truncated": paths_truncated,
        "log_paths": payload_paths,
        "issue_count": total_issue_count,
        "occurrence_count": occurrence_count,
        "returned_count": 0,
        "offset": 0 if args.all else args.offset,
        "limit": None if args.all else args.limit,
        "has_more": False,
        "summary_only": summary_only,
        "summary": {**_issue_summary(groups), "occurrence_count": occurrence_count},
        "issues": public_groups,
    }
    if not summary_only:
        return emit_page(args, payload, "issues",
                         line=lambda r: f"[{r['severity']}] {r['fingerprint']} x{r['count']} {r['category']}: {r['text']}")
    if json_enabled(args):
        print_json(payload)
    else:
        print(f"issues: {total_issue_count}")
        print(f"occurrences: {occurrence_count}")
        print(f"by_severity: {payload['summary']['by_severity']}")
        print(f"by_status: {payload['summary']['by_status']}")
    return 0


def register_log_issues_parser(subparsers, add_json_argument) -> None:
    parser = subparsers.add_parser(
        "issues",
        help="summarize structured continuation dogfood issues",
    )
    parser.add_argument("path", nargs="?", type=Path)
    parser.add_argument("--all-projects", action="store_true")
    parser.add_argument("--open-only", action="store_true")
    parser.add_argument("--summary-only", action="store_true", help="omit the issue page and return summary counts only")
    parser.add_argument("--include-paths", action="store_true", help="include the full usage-log path list")
    add_page_arguments(parser)
    add_json_argument(parser)
    parser.set_defaults(func=log_issues_command)


def read_log_feedback_input(args: argparse.Namespace) -> str:
    if args.text and args.input:
        raise SystemExit("use either --text or --input, not both")
    if args.text:
        return args.text
    if args.input:
        input_path = args.input.resolve()
        if not input_path.is_file():
            raise SystemExit(f"log feedback input file does not exist: {input_path}")
        return input_path.read_text(encoding="utf-8")
    if not sys.stdin.isatty():
        return sys.stdin.read()
    raise SystemExit("log feedback requires --text, --input, or stdin")


def log_feedback_command(args: argparse.Namespace) -> int:
    location = resolve_status_location(args.path)
    if not usage_log_enabled(location.project_root):
        raise SystemExit("usage log is disabled for this project")
    text = read_log_feedback_input(args).strip()
    if not text:
        raise SystemExit("log feedback text cannot be empty")
    feedback_type = (args.type or "Feedback").strip() or "Feedback"
    source = (args.source or "manual").strip() or "manual"
    related_command = (args.related_command or "").strip()
    for field, value in (
        ("text", text),
        ("type", feedback_type),
        ("source", source),
        ("related command", related_command),
    ):
        if value and contains_credential_like_text(value):
            raise SystemExit(f"log feedback {field} cannot contain credential-like material")
    event: dict[str, object] = {
        "schema_version": JSON_SCHEMA_VERSION,
        "timestamp": utc_now_iso(),
        "event_kind": "feedback",
        "command": "log feedback",
        "cwd_rel": relative_display_path(Path.cwd().resolve(), location.project_root),
        "context_rel": relative_display_path(location.context_root, location.project_root),
        "profile": location.profile,
        "ok": True,
        "exit_code": 0,
        "error_code": None,
        "feedback_type": feedback_type,
        "source": source,
        "text": text,
    }
    if related_command:
        event["related_command"] = related_command
    append_usage_event(location.project_root, event)
    payload: dict[str, object] = {
        "command": "log feedback",
        "ok": True,
        "project_root": str(location.project_root),
        "log_path": str(usage_log_path(location.project_root)),
        "feedback_type": feedback_type,
        "source": source,
        "message": "recorded feedback event",
        "event": event,
    }
    if json_enabled(args):
        print_json(payload)
    else:
        print(f"recorded feedback: {feedback_type}")
        print(f"log path: {payload['log_path']}")
    return 0


def log_prune_command(args: argparse.Namespace) -> int:
    if args.days < 0:
        raise SystemExit("log prune days cannot be negative")
    location = resolve_status_location(args.path)
    threshold = datetime.now(timezone.utc) - timedelta(days=args.days) if args.days else None
    removed_count, kept_count = prune_usage_events(location.project_root, threshold)
    payload: dict[str, object] = {
        "command": "log prune",
        "ok": True,
        "project_root": str(location.project_root),
        "log_path": str(usage_log_path(location.project_root)),
        "days": args.days,
        "removed_count": removed_count,
        "kept_count": kept_count,
    }
    if json_enabled(args):
        print_json(payload)
    else:
        print(f"removed events: {removed_count}")
        print(f"kept events: {kept_count}")
    return 0


def register_log_parsers(
    subparsers: Any,
    add_json_argument: Callable[..., None],
    *,
    enable_handler: Callable[..., int],
    disable_handler: Callable[..., int],
    status_handler: Callable[..., int],
    tail_handler: Callable[..., int],
    summarize_handler: Callable[..., int],
    feedback_handler: Callable[..., int],
    prune_handler: Callable[..., int],
) -> None:
    """Register the whole `log` parser tree (moved out of ``runtime.build_parser``).

    Handlers are injected because the CLI binds the ``runtime_parts`` adapters that
    supply each handler's dependencies. The pagination, GC, and issue lifecycle
    sub-parsers are delegated to the modules that own them.
    """

    log_parser = subparsers.add_parser("log", help="manage global acf usage logs")
    log_subparsers = log_parser.add_subparsers(dest="log_command", required=True)

    log_enable_parser = log_subparsers.add_parser("enable", help="enable user-global usage logging for this project")
    log_enable_parser.add_argument("path", nargs="?", type=Path, help="context path or a directory inside a project")
    log_enable_parser.add_argument("--full", action="store_true", help="also record ordinary successful reads")
    add_json_argument(log_enable_parser)
    log_enable_parser.set_defaults(func=enable_handler)

    log_disable_parser = log_subparsers.add_parser("disable", help="disable user-global usage logging for this project")
    log_disable_parser.add_argument("path", nargs="?", type=Path, help="context path or a directory inside a project")
    add_json_argument(log_disable_parser)
    log_disable_parser.set_defaults(func=disable_handler)

    log_status_parser = log_subparsers.add_parser("status", help="show usage log status")
    log_status_parser.add_argument("path", nargs="?", type=Path, help="context path or a directory inside a project")
    add_json_argument(log_status_parser)
    log_status_parser.set_defaults(func=status_handler)

    log_tail_parser = log_subparsers.add_parser("tail", help="show recent usage events")
    log_tail_parser.add_argument("path", nargs="?", type=Path, help="context path or a directory inside a project")
    add_page_arguments(log_tail_parser)
    add_json_argument(log_tail_parser)
    log_tail_parser.set_defaults(func=tail_handler)

    log_summarize_parser = log_subparsers.add_parser("summarize", help="summarize usage events")
    log_summarize_parser.add_argument("path", nargs="?", type=Path, help="context path or a directory inside a project")
    log_summarize_parser.add_argument("--days", type=int, default=None, help="summarize events from this many recent days")
    log_summarize_parser.add_argument("--since", default=None, help="summarize events since YYYY-MM-DD or ISO timestamp")
    log_summarize_parser.add_argument("--command", dest="command_filter", action="append", default=None, help="only include an exact command label; can be repeated")
    log_summarize_parser.add_argument("--errors-only", action="store_true", help="only include failed events")
    log_summarize_parser.add_argument("--repo-id", help="aggregate matching events across worktrees")
    add_json_argument(log_summarize_parser)
    log_summarize_parser.set_defaults(func=summarize_handler)

    log_feedback_parser = log_subparsers.add_parser("feedback", help="record explicit user feedback in the usage log")
    log_feedback_parser.add_argument("path", nargs="?", type=Path, help="context path or a directory inside a project")
    log_feedback_parser.add_argument("--text", default=None, help="feedback text to record explicitly")
    log_feedback_parser.add_argument("--input", type=Path, default=None, help="file containing feedback text")
    log_feedback_parser.add_argument("--type", default="Feedback", help="feedback type, for example Problem, Request, or UX")
    log_feedback_parser.add_argument("--source", default="manual", help="feedback source label")
    log_feedback_parser.add_argument("--related-command", default=None, help="optional related command label")
    add_json_argument(log_feedback_parser)
    log_feedback_parser.set_defaults(func=feedback_handler)

    log_prune_parser = log_subparsers.add_parser("prune", help="remove old usage events")
    log_prune_parser.add_argument("path", nargs="?", type=Path, help="context path or a directory inside a project")
    log_prune_parser.add_argument("--days", type=int, default=30, help="keep events from this many recent days")
    add_json_argument(log_prune_parser)
    log_prune_parser.set_defaults(func=prune_handler)

    register_log_projects_parser(log_subparsers, add_json_argument)
    register_log_issues_parser(log_subparsers, add_json_argument)
    register_gc_parser(log_subparsers, add_json_argument)
    register_log_issue_parser(log_subparsers, add_json_argument)
