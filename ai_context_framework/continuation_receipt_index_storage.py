"""Read-only storage adapter for Protocol v2 receipt-index records.

The caller must select one exact locator in the ``index/**`` namespace.  This
module deliberately does not derive shard paths, enumerate directories,
acquire locks, publish cache bytes, or repair indexes.  It only composes the
shared safe-locator and canonical-record storage seams with the pure
receipt-index validator.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ai_context_framework.continuation_receipt_index import validate_receipt_index
from ai_context_framework.continuation_transaction_contracts import (
    ContinuationRequestInvalid,
)
from ai_context_framework.continuation_transaction_storage import (
    _observe_optional_canonical_record,
    _read_canonical_record,
    _resolve_runtime_locator,
)


RECEIPT_INDEX_NAMESPACE_PREFIX = "index/"


def _require_exact_receipt_index_locator(locator: Any) -> str:
    """Require a caller-selected locator below the frozen ``index/`` root."""

    if (
        not isinstance(locator, str)
        or not locator.startswith(RECEIPT_INDEX_NAMESPACE_PREFIX)
        or locator == RECEIPT_INDEX_NAMESPACE_PREFIX
    ):
        raise ContinuationRequestInvalid(
            "receipt-index locator must be an exact path in the index/** namespace"
        )
    return locator


def _resolve_receipt_index_path(runtime_root: Path, locator: str) -> Path:
    exact_locator = _require_exact_receipt_index_locator(locator)
    return _resolve_runtime_locator(Path(runtime_root), exact_locator)


def read_receipt_index(
    runtime_root: Path,
    locator: str,
) -> tuple[dict[str, Any], bytes]:
    """Strictly read and validate one exact canonical receipt-index record."""

    path = _resolve_receipt_index_path(runtime_root, locator)
    record, content = _read_canonical_record(path)
    return validate_receipt_index(record), content


def observe_receipt_index(
    runtime_root: Path,
    locator: str,
) -> tuple[str, dict[str, Any] | None]:
    """Observe one optional index without collapsing unknown into absence."""

    path = _resolve_receipt_index_path(runtime_root, locator)
    return _observe_optional_canonical_record(path, validate_receipt_index)


__all__ = [
    "RECEIPT_INDEX_NAMESPACE_PREFIX",
    "observe_receipt_index",
    "read_receipt_index",
]
