"""Opt-in migration of exact 0.0.3.103 template bytes, allowing LF/CRLF only."""

from __future__ import annotations

import argparse
import hashlib
from pathlib import Path

from ai_context_framework.json_contract import emit_write_result, json_enabled
from ai_context_framework.observability import atomic_write_text
from ai_context_framework.paths import infer_context_profile, is_context_root, require_context_root
from ai_context_framework.templates import TEMPLATE_DIR, minimal_agents


# Frozen from 2104440 standard/minimal init and task/plan reset renderers.
LEGACY = {
    "AGENTS.md": {
        "0031b5382b8836c7531d75eb3bab6e0dc13766dade9f83505a061b6a28927098",
        "23112a1f08d090ea88857fa8297eb71c9287a80cc0640316ddb73636aa478ac1",
    },
    "active/Context.md": {
        "366b62e5b2cd2d12562e11365485f0c5651432ba56b50676d5c942c262bf1fd5",
    },
    "active/Task_Plan.md": {
        "2d1dbcf25cc42c476ae4413394e0814873f456b910d3a9af5c56c7891fbfae29",
        "78e3a1a0ba4637d4ea4cbb0700dad3ad5746b9c8391d150fdf9b5013155317e4",
    },
    "active/Current_Task.md": {
        "6e885fd275b1f994a888156332a9e07b25ca351b317f7ec7af7249d2c06a6fef",
        "a64e1be94f10180662ec4837d16a8a3a4933865f8d19bde5dc8d076f0c7968ed",
    },
    "active/Feedback_Inbox.md": {
        "e86f8d5f7610e3c2e0330b12dc3af6843c6c91e2c8da485b3713472edcb794e6",
    },
    "reference/Project_Brief.md": {
        "714a832ff577681b59ca593399dad86a347df36e91fb33210c7b7f59dfa5fcb6",
    },
    "reference/Tech_Context.md": {
        "7806c1fc20a4f01c9754f115a660518d6756d1903ed08de2ee7923ab38d6b603",
    },
    "reference/Architecture.md": {
        "b0e2ca0cb4ea58fb37415898ade560e881cc4375703a42a8392db944d73e30b2",
    },
    "reference/Decisions_Index.md": {
        "976bfdaef626842a1091550616f5009c0f9795a99a55ce1a702fe32db6b308a2",
        "a9d4f6e5fb776a08209b61a22e8f08dde413f395921b5d54f2435be013bbe50c",
    },
    "reference/Sources_Index.md": {
        "c99d2486b776a822f79a474838576061b4be3deba20c77b5dc3136a413918ca9",
    },
    "worklog/Worklog_Index.md": {
        "c3b517ef812e317ec24f3a64e9404d29d85e3ca88e4f21a42fb88b1aeff42aed",
        "f0a235952dc3508f64079759292016be536ae663d816848de41b4f6e29ff5f7d",
    },
    "reference/System_Manual.md": {
        "4895a0361a611331edce4ec7ff4af802a33b79454fd0f2cc27daaaa5761d5af9",
    },
    "worklog/daily/YYYY-MM-DD.md": {
        "9ffc0f1ec474e6d458650ad5b55b0a855cbec6a68401430d0cfb8570f0bbe1d8",
    },
}


REMOVABLE = {"reference/System_Manual.md", "worklog/daily/YYYY-MM-DD.md"}


def safe_file(root: Path, path: Path) -> bool:
    return (path.is_file() and not path.is_symlink() and path.resolve() == path
            and path.stat().st_nlink == 1)


def slim_command(args: argparse.Namespace, maybe_check_after) -> int:
    if not args.slim or args.plan or (args.apply and args.dry_run):
        raise SystemExit("use upgrade --slim with either --dry-run or --apply")
    root = require_context_root(args.path)
    if not is_context_root(root) or root == TEMPLATE_DIR.resolve():
        raise SystemExit("slim requires an initialized project context")
    args.dry_run = not args.apply
    minimal = infer_context_profile(root) == "minimal"
    changes: dict[Path, tuple[bytes, str | None]] = {}
    report = {}
    for name, allowed in LEGACY.items():
        path = root / name
        if not path.exists():
            continue
        if not safe_file(root, path):
            report[name] = {"action": "preserve", "reason": "linked_or_not_regular"}
            continue
        raw = path.read_bytes()
        data = raw.replace(b"\r\n", b"\n")
        digest = hashlib.sha256(data).hexdigest()
        entry = {"before_bytes": len(raw)}
        report[name] = entry
        if name in REMOVABLE:
            replacement = None
        elif name == "AGENTS.md" and minimal:
            replacement = minimal_agents()
        else:
            replacement = (TEMPLATE_DIR / name).read_text(encoding="utf-8")
        if replacement is not None and data == replacement.encode():
            entry.update(action="unchanged", reason="current_template")
        elif digest not in allowed:
            entry.update(action="preserve", reason="modified_or_unknown", sha256=digest)
        else:
            entry.update(action="remove" if replacement is None else "replace", reason="exact_0.0.3.103")
            changes[path] = raw, replacement

    # References in customized Markdown must remain usable after migration.
    for name in sorted(REMOVABLE):
        target = root / name
        if target not in changes:
            continue
        for source in root.rglob("*.md"):
            if source == target or not source.is_file():
                continue
            if source in changes and changes[source][1] is not None:
                body = changes[source][1]
            elif not safe_file(root, source):
                body = None
            else:
                body = source.read_text(encoding="utf-8", errors="replace")
            if body is None or target.name.casefold() in body.casefold():
                report[name].update(action="preserve", reason="possible_reference",
                                    source=source.relative_to(root).as_posix())
                del changes[target]
                break

    if args.apply:
        for path, (raw, replacement) in changes.items():
            if not safe_file(root, path) or path.read_bytes() != raw:
                raise SystemExit(f"file changed during slim preview, stopping: {path}")
            if replacement is None:
                path.unlink()
            else:
                atomic_write_text(path, replacement)
    if not json_enabled(args):
        for name, item in report.items():
            print(f"{item['action']} {name} ({item['reason']})")
    return emit_write_result(args, "upgrade", "slim applied" if args.apply else "slim preview",
                             list(changes), maybe_check_after(args, root, None),
                             extra_payload={"slim": True, "files": report})
