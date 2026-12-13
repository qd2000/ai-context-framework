"""Display-only windows over complete, already validated public results."""

from __future__ import annotations

import argparse
import os
from typing import Any, Callable

from ai_context_framework.json_contract import json_enabled, render_json, set_result_payload


PAGE_BYTES = 16 * 1024
SOFT_BYTES = 8 * 1024


def _nonnegative(value: str) -> int:
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError("must be non-negative")
    return number


def _positive(value: str) -> int:
    number = _nonnegative(value)
    if not number:
        raise argparse.ArgumentTypeError("use --all for unlimited output")
    return number


def add_page_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--limit", type=_positive, default=20, help="maximum rows (default 20, up to 16 KiB)")
    parser.add_argument("--offset", type=_nonnegative, default=0, help="skip this many rows")
    parser.add_argument("--all", action="store_true", help="export all rows without display limits")


def emit_page(
    args: argparse.Namespace,
    payload: dict[str, Any],
    key: str,
    *,
    line: Callable[[Any], str] | None = None,
    header: str = "",
    empty: str = "",
    project: Callable[[dict[str, Any]], None] | None = None,
) -> int:
    """Keep whole rows. Never use the displayed subset for an operation or receipt."""
    full = getattr(args, "all", False) or getattr(args, "include_kept", False)
    offset = 0 if full else getattr(args, "offset", 0)
    rows = payload[key]
    total = len(rows)
    count = total if full else min(getattr(args, "limit", 20), PAGE_BYTES, max(0, total - offset))
    machine = json_enabled(args)

    def render(n: int) -> tuple[dict[str, Any], str]:
        more = offset + n < total
        page = dict(payload, total_count=total, returned_count=n, truncated=more,
                    next_offset=offset + n if more and n else None)
        page[key] = rows[offset:offset + n]
        if "has_more" in page:
            page["has_more"] = more
        if key == "candidates" and payload.get("mode") == "apply":
            page["removed_project_ids"] = payload["removed_project_ids"][offset:offset + n]
        if more and not n:
            page["next_actions"] = ["Row exceeds 16 KiB. Use --all to export the complete list."]
        if project:
            project(page)
        if machine:
            return page, render_json(page)
        lines = [header] if header else []
        if line:
            lines.extend(map(line, page.get(key, [])))
        if not total and empty:
            lines.append(empty)
        if more:
            lines.append(f"Showing {n} of {total}. Continue with --offset {offset + n} or --all."
                         if n else page["next_actions"][0])
        return page, "\n".join(lines)

    def size(text: str) -> int:
        return len((text + "\n").replace("\n", os.linesep).encode("utf-8"))

    page, output = render(count)
    if not full and size(output) > PAGE_BYTES:
        low, high = 0, count
        while low < high:
            mid = (low + high + 1) // 2
            if size(render(mid)[1]) <= PAGE_BYTES:
                low = mid
            else:
                high = mid - 1
        page, output = render(low)
        if size(output) > PAGE_BYTES:
            # Oversized metadata cannot be safely split or silently omitted.
            page = dict(command=payload["command"], ok=False, error_code="page_metadata_too_large",
                        total_count=total, returned_count=0, truncated=True, next_offset=None,
                        next_actions=["Use --all for complete metadata and rows."])
            output = render_json(page) if machine else page["next_actions"][0]
    if not full and size(output) > SOFT_BYTES and machine:
        annotated = dict(page, soft_limit_exceeded=True)
        if size(render_json(annotated)) <= PAGE_BYTES:
            page, output = annotated, render_json(annotated)
    set_result_payload(args, page)
    if output:
        print(output)
    return 0 if page.get("ok") else 1
