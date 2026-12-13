"""Mechanical retention signals only. No automatic rewriting or archiving."""

from __future__ import annotations

from pathlib import Path

from ai_context_framework.front_matter import parse_front_matter
from ai_context_framework.tables import find_table, split_table_line


ACTIONS = {
    "active/Context.md": "Keep current facts and constraints. Move superseded detail to worklog or reference.",
    "active/Current_Task.md": "Verify completion evidence before archiving or clearing the task.",
    "active/Task_Plan.md": "Archive completed plans after checking open dependencies and references.",
    "active/Feedback_Inbox.md": "Review closed feedback evidence before using feedback archive.",
    "active/Workstreams.md": "Check merge evidence and retention dates, archive eligible details and sync the index.",
    "rules/Always_Active.md": "Review obsolete constraints and move task-specific guidance to on-demand rules.",
}


def retention_signals(root: Path):
    for name, action in ACTIONS.items():
        path = root / name
        if not path.is_file():
            continue
        data = path.read_bytes()
        lines = data.decode("utf-8").splitlines()
        if len(data) > 16384 or len(lines) > 200:
            yield name, "active_file_growth", f"{len(data)} bytes, {len(lines)} lines (review above 16 KiB or 200 lines)", action
        if name == "active/Feedback_Inbox.md":
            try:
                table = find_table(lines, "| ID | 状态 | 类型 | 内容 | 来源 | 后续处理 |")
            except SystemExit:
                continue
            rows = map(split_table_line, lines[table.body_start:table.body_end])
            closed = sum(len(row) >= 2 and row[1] in {"Done", "Rejected"} for row in rows)
            if closed:
                yield name, "closed_feedback_retained", f"{closed} closed feedback rows remain in the inbox.", action
    for path in sorted((root / "active/workstreams").glob("WS*.md")):
        metadata, _, errors = parse_front_matter(path.read_text(encoding="utf-8"))
        archived = root / "archive/workstreams" / path.name
        if archived.is_file():
            kind = "archived_workstream_retained"
        elif not errors and metadata.get("status") in {"Done", "Cancelled", "Archived"}:
            kind = "terminal_workstream_retained"
        else:
            continue
        yield path.relative_to(root).as_posix(), kind, f"{path.stem} still has an active detail.", ACTIONS["active/Workstreams.md"]
