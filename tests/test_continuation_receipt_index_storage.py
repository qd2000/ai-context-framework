from __future__ import annotations

import ast
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ai_context_framework import continuation_receipt_index as receipt_index
from ai_context_framework import continuation_receipt_index_storage as storage
from ai_context_framework.continuation_transaction_contracts import (
    ContinuationCanonicalJsonError,
    ContinuationCasConflict,
    ContinuationRequestInvalid,
    canonical_json_bytes,
)


ROOT = Path(__file__).resolve().parents[1]
OPERATION_ID = "4" * 64
INDEX_LOCATOR = "index/shard-1.json"


class ReceiptIndexStorageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def entry(self) -> dict[str, object]:
        return {
            "entry_type": "terminal_receipt",
            "operation_id": OPERATION_ID,
            "client_request_id": "request-1",
            "lease_id": "lease-1",
            "generation": 7,
            "record_digest": "a" * 64,
            "record_locator": f"receipts/{OPERATION_ID}.json",
        }

    def record(self) -> dict[str, object]:
        record: dict[str, object] = {
            "schema_version": receipt_index.RECEIPT_INDEX_SCHEMA_VERSION,
            "shard": "shard-1",
            "covered_path_start": "operations/" + "0" * 64,
            "covered_path_end": "operations/" + "f" * 64,
            "last_rebuilt_revision": 1,
            "authority_epoch": 1,
            "coverage_through_authority_revision": 1,
            "coverage_snapshot_digest": "0" * 64,
            "completeness": "complete",
            "index_digest": "0" * 64,
            "entries": [self.entry()],
            "updated_at": "2026-10-03T09:00:00Z",
            "task_instance_id": "task-1",
        }
        record["coverage_snapshot_digest"] = receipt_index.coverage_snapshot_digest(record)
        record["index_digest"] = receipt_index.receipt_index_digest(record)
        return record

    def write_record(self, record: dict[str, object] | None = None) -> tuple[dict[str, object], bytes]:
        current = self.record() if record is None else record
        content = canonical_json_bytes(current)
        path = self.root / INDEX_LOCATOR
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return current, content

    def test_exact_reader_returns_validated_record_and_exact_bytes_without_writes_scans_or_locks(self) -> None:
        expected, content = self.write_record()
        with (
            patch.object(Path, "mkdir", side_effect=AssertionError("reader must not mkdir")),
            patch.object(Path, "write_bytes", side_effect=AssertionError("reader must not write")),
            patch.object(Path, "iterdir", side_effect=AssertionError("reader must not scan")),
            patch.object(Path, "glob", side_effect=AssertionError("reader must not scan")),
            patch.object(Path, "rglob", side_effect=AssertionError("reader must not scan")),
            patch("os.scandir", side_effect=AssertionError("reader must not scan")),
        ):
            actual, actual_bytes = storage.read_receipt_index(self.root, INDEX_LOCATOR)
        self.assertEqual(expected, actual)
        self.assertEqual(content, actual_bytes)

    def test_optional_observer_separates_absent_unknown_and_present(self) -> None:
        self.assertEqual(
            ("verified_absent", None),
            storage.observe_receipt_index(self.root, INDEX_LOCATOR),
        )

        path = self.root / INDEX_LOCATOR
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'{"schema_version":"not-canonical"}\n')
        self.assertEqual(("unknown", None), storage.observe_receipt_index(self.root, INDEX_LOCATOR))

        expected, _ = self.write_record()
        self.assertEqual(
            ("present", expected),
            storage.observe_receipt_index(self.root, INDEX_LOCATOR),
        )

    def test_optional_observer_treats_schema_or_digest_failure_as_unknown(self) -> None:
        invalid = self.record()
        invalid["index_digest"] = "f" * 64
        path = self.root / INDEX_LOCATOR
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(canonical_json_bytes(invalid))
        self.assertEqual(("unknown", None), storage.observe_receipt_index(self.root, INDEX_LOCATOR))

        path.write_bytes(
            b'{"schema_version":"acf.continuation.receipt-index.v1",'
            b'"schema_version":"acf.continuation.receipt-index.v1"}'
        )
        self.assertEqual(("unknown", None), storage.observe_receipt_index(self.root, INDEX_LOCATOR))

    def test_strict_reader_fails_closed_for_missing_or_invalid_records(self) -> None:
        with self.assertRaises(ContinuationCasConflict):
            storage.read_receipt_index(self.root, INDEX_LOCATOR)

        invalid = self.record()
        invalid["index_digest"] = "f" * 64
        path = self.root / INDEX_LOCATOR
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(canonical_json_bytes(invalid))
        with self.assertRaises(ContinuationCanonicalJsonError):
            storage.read_receipt_index(self.root, INDEX_LOCATOR)

    def test_wrong_namespace_and_unsafe_locators_are_rejected_before_read(self) -> None:
        invalid_locators = (
            "receipts/shard-1.json",
            "index",
            "index/",
            "index/../shard-1.json",
            "index\\shard-1.json",
            "/index/shard-1.json",
            "index/CON.json",
        )
        with patch.object(Path, "read_bytes", side_effect=AssertionError("must not read")):
            for locator in invalid_locators:
                with self.subTest(locator=locator):
                    with self.assertRaises(ContinuationRequestInvalid):
                        storage.observe_receipt_index(self.root, locator)

    def test_redirecting_index_ancestor_is_rejected(self) -> None:
        outside = self.root / "outside"
        outside.mkdir()
        redirected = self.root / "index"
        linked = False
        try:
            redirected.symlink_to(outside, target_is_directory=True)
            linked = True
        except OSError:
            if os.name == "nt":
                completed = subprocess.run(
                    ["cmd.exe", "/d", "/c", "mklink", "/J", str(redirected), str(outside)],
                    check=False,
                    capture_output=True,
                    text=True,
                )
                linked = completed.returncode == 0
        if not linked:
            self.skipTest("symlink/junction creation is unavailable")
        try:
            with self.assertRaises(ContinuationRequestInvalid):
                storage.observe_receipt_index(self.root, INDEX_LOCATOR)
        finally:
            if redirected.exists() or redirected.is_symlink():
                if redirected.is_symlink():
                    redirected.unlink()
                else:
                    redirected.rmdir()

    def test_runtime_helpers_are_dynamic_patch_seams(self) -> None:
        expected = self.record()
        content = canonical_json_bytes(expected)
        sentinel = self.root / "sentinel.json"
        with (
            patch.object(storage, "_resolve_runtime_locator", return_value=sentinel) as resolver,
            patch.object(storage, "_read_canonical_record", return_value=(expected, content)) as reader,
            patch.object(storage, "validate_receipt_index", return_value=expected) as validator,
        ):
            self.assertEqual(
                (expected, content),
                storage.read_receipt_index(self.root, INDEX_LOCATOR),
            )
        resolver.assert_called_once_with(self.root, INDEX_LOCATOR)
        reader.assert_called_once_with(sentinel)
        validator.assert_called_once_with(expected)

    def test_module_dependency_boundary_excludes_commands_facades_scans_locks_and_writes(self) -> None:
        path = ROOT / "ai_context_framework" / "continuation_receipt_index_storage.py"
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
        self.assertEqual(
            {
                "__future__",
                "pathlib",
                "typing",
                "ai_context_framework.continuation_receipt_index",
                "ai_context_framework.continuation_transaction_contracts",
                "ai_context_framework.continuation_transaction_storage",
            },
            imported,
        )
        for forbidden in (
            ".iterdir(",
            ".glob(",
            ".rglob(",
            "scandir(",
            "_state_lock",
            "_atomic_write_bytes",
            "_cas_replace_canonical_bytes",
            "publish_immutable_bytes",
        ):
            self.assertNotIn(forbidden, source)


if __name__ == "__main__":
    unittest.main()
