"""Read-only windows over full Markdown indexes. Never truncate the sources."""

from __future__ import annotations

import argparse
import re
from datetime import date
from pathlib import Path

from ai_context_framework.pagination import add_page_arguments, emit_page
from ai_context_framework.paths import require_context_root
from ai_context_framework.tables import find_table, split_table_line


def add_history_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--date", type=date.fromisoformat, help="exact ISO date")
    parser.add_argument("--type", help="index type (Worklog for the standard daily index)")
    parser.add_argument("--id", "--task-id", dest="task_id", help="exact ID or delimited task token")
    add_page_arguments(parser)


def select_history(args, root, rows, folder):
    token = getattr(args, "task_id", None)
    pattern = re.compile(r"(?<![\w])" + re.escape(token) + r"(?!\w|\.\d)", re.I | re.ASCII) if token else None
    selected = []
    for row in rows:
        if args.date and row["日期"] != args.date.isoformat():
            continue
        requested = args.type
        if folder == "worklog/daily" and requested and requested.casefold() == "daily":
            requested = "Worklog"
        if requested and row["类型"].casefold() != requested.casefold():
            continue
        if pattern and not any(pattern.search(value) for value in row.values()):
            # Older task archives store a title in ID. Only explicit searches
            # may open a linked detail, and only inside this history tree.
            ref = row.get("归档路径") or row.get("详情", "")
            label = re.fullmatch(r"\[([^]]+)\]\([^)]+\)", ref)
            rel = label[1] if label else ref.strip("`")
            if not rel.startswith(folder + "/") or ".." in Path(rel).parts:
                continue
            path = (root / rel).resolve()
            if (not path.is_relative_to(root.resolve() / folder) or path.suffix != ".md"
                    or not path.is_file() or not pattern.search(path.read_text(encoding="utf-8"))):
                continue
        selected.append(row)
    return sorted(selected, key=lambda row: row["日期"], reverse=True)


def worklog_list(args: argparse.Namespace) -> int:
    root = require_context_root(args.path)
    lines = (root / "worklog/Worklog_Index.md").read_text(encoding="utf-8").splitlines()
    # Accept older/custom tables with explicit type or ID columns too.
    required = {"日期", "摘要", "关键结论", "详情"}
    header = next((line for line in lines if line.lstrip().startswith("|")
                   and required.issubset(split_table_line(line))), None)
    if header is None:
        raise SystemExit("worklog index table was not found")
    table = find_table(lines, header)
    rows = []
    for line in lines[table.body_start:table.body_end]:
        cells = split_table_line(line)
        if len(cells) >= len(table.headers):
            row = dict(zip(table.headers, cells))
            if row["日期"] not in {"暂无", "YYYY-MM-DD"}:
                row.setdefault("类型", "Worklog")
                rows.append(row)
    payload = {"command": "worklog list", "ok": True, "context": str(root),
               "worklogs": select_history(args, root, rows, "worklog/daily")}
    return emit_page(args, payload, "worklogs", line=lambda r: f"{r['日期']} {r['摘要']} {r['详情']}")


def register_worklog_parser(subparsers, add_json_argument):
    parser = subparsers.add_parser("worklog", help="query worklog history")
    actions = parser.add_subparsers(dest="worklog_command", required=True)
    listing = actions.add_parser("list", help="list daily entries, newest first")
    listing.add_argument("path", nargs="?", type=Path)
    add_history_arguments(listing)
    add_json_argument(listing)
    listing.set_defaults(func=worklog_list)
