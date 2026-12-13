"""Offline topic lookup and explicit, non-overwriting manual export."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from ai_context_framework.json_contract import emit_write_result, json_enabled, print_json, set_result_payload
from ai_context_framework.templates import TEMPLATE_DIR


TOPICS = ("context", "task", "workstream", "continuation", "budget", "upgrade")
MANUAL = TEMPLATE_DIR / "reference/System_Manual.md"


def topic_command(args: argparse.Namespace) -> int:
    marker = f"<!-- topic:{args.topic} -->"
    _, found, body = MANUAL.read_text(encoding="utf-8").partition(marker)
    content, end, _ = body.partition("<!-- /topic -->")
    if not found or not end or len(content.encode("utf-8")) > 4096:
        raise SystemExit(f"missing or oversized help topic: {args.topic}")
    payload = {"command": "help", "topic": args.topic, "ok": True, "text": content.strip()}
    set_result_payload(args, payload)
    if json_enabled(args):
        print_json(payload)
    else:
        try:
            print(content.strip())
        except UnicodeEncodeError:
            # Redirected Windows stdout may use a code page without Chinese.
            sys.stdout.buffer.write((content.strip() + "\n").encode("utf-8"))
    return 0


def export_command(args: argparse.Namespace) -> int:
    if args.path and args.output:
        raise SystemExit("provide a destination either positionally or with --output")
    path = args.output or args.path or Path("System_Manual.md")
    if path.is_dir():
        path /= "System_Manual.md"
    data = MANUAL.read_bytes()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as handle:
            handle.write(data)
    except FileExistsError:
        raise SystemExit(f"manual destination already exists: {path}") from None
    return emit_write_result(args, "manual export", f"exported manual to {path}", [path.resolve()],
                             extra_payload={"byte_count": len(data)})


def register_manual_parsers(subparsers, add_json_argument) -> None:
    topic = subparsers.add_parser("help", help="read one offline help topic")
    topic.add_argument("topic", choices=TOPICS)
    add_json_argument(topic)
    topic.set_defaults(func=topic_command)
    manual = subparsers.add_parser("manual", help="access the complete offline manual")
    actions = manual.add_subparsers(dest="manual_command", required=True)
    export = actions.add_parser("export", help="export to a new file (default System_Manual.md)")
    export.add_argument("path", nargs="?", type=Path)
    export.add_argument("--output", type=Path)
    add_json_argument(export)
    export.set_defaults(func=export_command)
