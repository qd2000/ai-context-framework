"""Read-only context size warnings for the default active context chain."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from ai_context_framework.tables import find_table, split_table_line


DEFAULT_CONTEXT_BUDGETS: Mapping[str, tuple[int, int]] = {
    'active/Context.md': (240, 32 * 1024),
    'active/Current_Task.md': (160, 24 * 1024),
    'selected_workstream': (260, 32 * 1024),
    'selected_activity_log': (120, 16 * 1024),
}


def _measure(text: str) -> tuple[int, int]:
    return len(text.splitlines()), len(text.encode('utf-8'))


def _section_body(text: str, heading: str) -> str:
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if line.strip() != heading:
            continue
        body: list[str] = []
        for candidate in lines[index + 1:]:
            if candidate.strip().startswith('## '):
                break
            body.append(candidate)
        return '\n'.join(body).strip('\n')
    return ''


def _warning(path: str, text: str, line_limit: int, byte_limit: int, *, kind: str) -> dict[str, object]:
    line_count, byte_count = _measure(text)
    reasons: list[str] = []
    if line_count > line_limit:
        reasons.append('lines')
    if byte_count > byte_limit:
        reasons.append('bytes')
    return {
        'kind': kind,
        'path': path,
        'line_count': line_count,
        'byte_count': byte_count,
        'line_limit': line_limit,
        'byte_limit': byte_limit,
        'reasons': reasons,
        'message': (
            f'{path} exceeds context budget: '
            f'{line_count}/{line_limit} lines, {byte_count}/{byte_limit} bytes'
        ),
    }


def _selected_workstream_id(routing: Mapping[str, object] | None) -> str | None:
    if not routing:
        return None
    selected = routing.get('selected_workstream')
    if selected:
        return str(selected)
    if routing.get('context_mode') == 'global':
        return None
    # Compatibility fallback for callers constructing an older routing payload.
    entry = routing.get('recommended_entry')
    if not isinstance(entry, Mapping):
        return None
    workstream_id = entry.get('workstream_id')
    return str(workstream_id) if workstream_id else None


GLOBAL_CONTEXT_FILE_ORDER = (
    "AGENTS.md",
    "rules/Always_Active.md",
    "active/Context.md",
    "active/Task_Plan.md",
    "active/Current_Task.md",
    "active/Workstreams.md",
)

def global_context_files(root: Path) -> list[str]:
    files = [name for name in GLOBAL_CONTEXT_FILE_ORDER if (root / name).is_file()]
    inbox = "active/Feedback_Inbox.md"
    if (root / inbox).is_file():
        lines = (root / inbox).read_text(encoding="utf-8").splitlines()
        try:
            table = find_table(lines, "| ID | 状态 | 类型 | 内容 | 来源 | 后续处理 |")
        except SystemExit:
            # Structural errors belong to check. Budget conservatively if unreadable.
            files.append(inbox)
        else:
            rows = map(split_table_line, lines[table.body_start:table.body_end])
            if any(len(row) >= 2 and row[0] != "暂无" and row[1] == "Open" for row in rows):
                files.append(inbox)
    return files


def context_budget_warnings(
    root: Path,
    routing: Mapping[str, object] | None = None,
) -> list[dict[str, object]]:
    """Measure exactly the selected route, retaining existing per-file guards."""
    routing = routing or {}
    ws = _selected_workstream_id(routing)
    files = routing.get("global_context_files")
    paths = list(files) if isinstance(files, list) else global_context_files(root)
    selected = routing.get("selected_context_files") or [f"active/workstreams/{ws}.md"]
    if ws:
        paths.extend(selected)
    warnings = []
    total_lines = total_bytes = 0
    seen = set()
    for name in paths:
        path = (root / name).resolve()
        if path in seen or not path.is_relative_to(root.resolve()) or not path.is_file():
            continue
        seen.add(path)
        text = path.read_bytes().decode("utf-8")
        lines = text.splitlines()
        total_lines += len(lines)
        total_bytes += len(text.encode("utf-8"))
        longest = max(map(len, lines), default=0)
        if longest > 500:
            number = next(i for i, line in enumerate(lines, 1) if len(line) == longest)
            warnings.append(dict(kind="line_length", path=name, line_number=number,
                                 char_count=longest, soft_limit=500, hard_limit=1000,
                                 severity="hard" if longest > 1000 else "soft",
                                 message=f"{name}:{number} longest line: {longest} characters (500/1000)"))

        def check_part(label: str, body: str, key: str, kind: str) -> None:
            item = _warning(label, body, *DEFAULT_CONTEXT_BUDGETS[key], kind=kind)
            if item["reasons"]:
                warnings.append(dict(item, severity="hard"))

        if name in ("active/Context.md", "active/Current_Task.md"):
            check_part(name, text, name, path.stem.lower())
        if ws and name in selected:
            check_part(name, text, "selected_workstream", "selected_workstream")
            check_part(name + "#Activity Log", _section_body(text, "## Activity Log"),
                       "selected_activity_log", "selected_activity_log")

    soft, hard = (32768, 49152) if ws else (16384, 24576)
    if total_bytes > soft or (not ws and total_lines > 300):
        severity = "hard" if total_bytes > hard or (not ws and total_lines > 400) else "soft"
        route = "selected" if ws else "global"
        warnings.append(dict(kind="chain", path=route, files=list(dict.fromkeys(paths)),
                             byte_count=total_bytes, line_count=total_lines,
                             soft_limit=soft, hard_limit=hard, severity=severity,
                             message=f"{route} chain ({severity}): {total_bytes} bytes ({soft}/{hard}), "
                                     f"{total_lines} lines" + ("" if ws else " (300/400)")))
    return warnings
