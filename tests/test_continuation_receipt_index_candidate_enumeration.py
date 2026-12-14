from __future__ import annotations

import ast
import hashlib
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ai_context_framework import continuation_receipt_index_candidate_enumeration as enumeration
from ai_context_framework.continuation_receipt_index import (
    CleanLookupAuthoritySnapshot,
    LOOKUP_AUTHORITY_SCHEMA_VERSION,
    lookup_authority_snapshot_digest,
)
from ai_context_framework.continuation_transaction_contracts import (
    ContinuationCanonicalJsonError,
    ContinuationCasConflict,
    ContinuationLookupIncomplete,
    canonical_json_bytes,
)
from ai_context_framework.continuation_transaction_guard import (
    CANDIDATE_MARKER_SCHEMA_VERSION,
    candidate_marker_digest,
)


ROOT = Path(__file__).resolve().parents[1]
TASK_INSTANCE_ID = "task-instance-1"
TIMESTAMP = "2026-10-12T00:00:00Z"


class _FakeDirEntry:
    def __init__(self, name: str, *, regular_file: bool = True) -> None:
        self.name = name
        self._regular_file = regular_file

    def is_file(self, *, follow_symlinks: bool = True) -> bool:
        del follow_symlinks
        return self._regular_file


class _FakeScandir:
    def __init__(self, entries: list[_FakeDirEntry]) -> None:
        self._entries = entries

    def __enter__(self):
        return iter(self._entries)

    def __exit__(self, exc_type, exc_value, traceback) -> bool:
        del exc_type, exc_value, traceback
        return False


class ReceiptIndexCandidateEnumerationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    @staticmethod
    def snapshot(
        *,
        task_instance_id: str = TASK_INSTANCE_ID,
        authority_revision: int = 7,
    ) -> CleanLookupAuthoritySnapshot:
        projection = {
            "schema_version": LOOKUP_AUTHORITY_SCHEMA_VERSION,
            "task_instance_id": task_instance_id,
            "authority_epoch": 1,
            "authority_revision": authority_revision,
        }
        return CleanLookupAuthoritySnapshot(
            **projection,
            snapshot_digest=lookup_authority_snapshot_digest(projection),
        )

    @staticmethod
    def marker(
        operation_id: str,
        *,
        task_instance_id: str = TASK_INSTANCE_ID,
    ) -> dict[str, object]:
        marker: dict[str, object] = {
            "schema_version": CANDIDATE_MARKER_SCHEMA_VERSION,
            "task_instance_id": task_instance_id,
            "operation_id": operation_id,
            "transaction_epoch": "epoch-1",
            "package_digest": hashlib.sha256(
                ("package:" + operation_id).encode("ascii")
            ).hexdigest(),
            "guard_publication_digest": hashlib.sha256(
                ("guard:" + operation_id).encode("ascii")
            ).hexdigest(),
            "marker_digest": "0" * 64,
            "published_at": TIMESTAMP,
        }
        marker["marker_digest"] = candidate_marker_digest(marker)
        return marker

    def write_marker(
        self,
        operation_id: str,
        *,
        marker: dict[str, object] | None = None,
    ) -> Path:
        candidates = self.root / enumeration.CANDIDATE_NAMESPACE_LOCATOR
        candidates.mkdir(exist_ok=True)
        path = candidates / f"{operation_id}.json"
        path.write_bytes(canonical_json_bytes(marker or self.marker(operation_id)))
        return path

    def enumerate(self, **kwargs) -> enumeration.ActiveCandidateMarkerEnumeration:
        return enumeration.enumerate_active_candidate_markers_under_state_lock(
            self.root,
            clean_authority_snapshot=self.snapshot(),
            expected_task_instance_id=TASK_INSTANCE_ID,
            **kwargs,
        )

    @staticmethod
    def tree_bytes(root: Path) -> tuple[tuple[str, bytes], ...]:
        return tuple(
            sorted(
                (
                    path.relative_to(root).as_posix(),
                    path.read_bytes(),
                )
                for path in root.rglob("*")
                if path.is_file()
            )
        )

    def test_missing_namespace_is_complete_empty_under_clean_snapshot(self) -> None:
        result = self.enumerate()
        self.assertEqual(self.snapshot(), result.clean_authority_snapshot)
        self.assertEqual(0, result.candidate_count)
        self.assertEqual((), result.operation_ids)
        self.assertEqual((), result.marker_locators)
        self.assertEqual((), result.markers)

    def test_one_and_sixty_four_markers_are_validated_and_sorted(self) -> None:
        for count in (1, enumeration.ACTIVE_CANDIDATE_SCAN_LIMIT):
            with self.subTest(count=count), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                operation_ids = [f"{index:064x}" for index in range(count)]
                for operation_id in reversed(operation_ids):
                    candidates = root / enumeration.CANDIDATE_NAMESPACE_LOCATOR
                    candidates.mkdir(exist_ok=True)
                    (candidates / f"{operation_id}.json").write_bytes(
                        canonical_json_bytes(self.marker(operation_id))
                    )
                result = enumeration.enumerate_active_candidate_markers_under_state_lock(
                    root,
                    clean_authority_snapshot=self.snapshot(),
                    expected_task_instance_id=TASK_INSTANCE_ID,
                )
                self.assertEqual(count, result.candidate_count)
                self.assertEqual(tuple(operation_ids), result.operation_ids)
                self.assertEqual(
                    tuple(
                        f"candidates/{operation_id}.json"
                        for operation_id in operation_ids
                    ),
                    result.marker_locators,
                )
                self.assertEqual(
                    tuple(operation_ids),
                    tuple(str(marker["operation_id"]) for marker in result.markers),
                )

    def test_sixty_fifth_candidate_stops_before_marker_read(self) -> None:
        candidates = self.root / enumeration.CANDIDATE_NAMESPACE_LOCATOR
        candidates.mkdir()
        operation_ids = [
            f"{index:064x}"
            for index in range(enumeration.ACTIVE_CANDIDATE_SCAN_LIMIT + 1)
        ]
        entries = [
            _FakeDirEntry(f"{operation_id}.json")
            for operation_id in operation_ids
        ]
        read_paths: list[Path] = []

        def read_marker(path: Path):
            read_paths.append(path)
            operation_id = path.stem
            marker = self.marker(operation_id)
            return marker, canonical_json_bytes(marker)

        with self.assertRaises(enumeration.CandidateScanLimitExceeded) as captured:
            self.enumerate(
                scandir=lambda path: _FakeScandir(entries),
                read_canonical_record=read_marker,
            )
        self.assertEqual(
            enumeration.ACTIVE_CANDIDATE_SCAN_LIMIT,
            captured.exception.limit,
        )
        self.assertEqual(65, captured.exception.observed_count)
        self.assertEqual(enumeration.ACTIVE_CANDIDATE_SCAN_LIMIT, len(read_paths))
        self.assertNotIn(operation_ids[-1], {path.stem for path in read_paths})

    def test_unexpected_name_or_non_regular_entry_is_lookup_incomplete(self) -> None:
        cases = (
            [_FakeDirEntry("temporary.json.tmp")],
            [_FakeDirEntry(f"{'1' * 64}.json", regular_file=False)],
            [_FakeDirEntry(f"{'A' * 64}.json")],
        )
        candidates = self.root / enumeration.CANDIDATE_NAMESPACE_LOCATOR
        candidates.mkdir()
        for entries in cases:
            with self.subTest(entry=entries[0].name):
                with self.assertRaises(ContinuationLookupIncomplete):
                    self.enumerate(
                        scandir=lambda path, entries=entries: _FakeScandir(entries)
                    )

    def test_redirecting_candidate_namespace_is_lookup_incomplete(self) -> None:
        outside = self.root / "outside"
        outside.mkdir()
        redirected = self.root / enumeration.CANDIDATE_NAMESPACE_LOCATOR
        linked = False
        try:
            redirected.symlink_to(outside, target_is_directory=True)
            linked = True
        except OSError:
            if os.name == "nt":
                completed = subprocess.run(
                    [
                        "cmd.exe",
                        "/d",
                        "/c",
                        "mklink",
                        "/J",
                        str(redirected),
                        str(outside),
                    ],
                    check=False,
                    capture_output=True,
                    text=True,
                )
                linked = completed.returncode == 0
        if not linked:
            self.skipTest("symlink/junction creation is unavailable")
        try:
            with self.assertRaises(ContinuationLookupIncomplete):
                self.enumerate()
        finally:
            if redirected.exists() or redirected.is_symlink():
                if redirected.is_symlink():
                    redirected.unlink()
                else:
                    redirected.rmdir()

    def test_scandir_or_marker_read_failure_is_lookup_incomplete(self) -> None:
        candidates = self.root / enumeration.CANDIDATE_NAMESPACE_LOCATOR
        candidates.mkdir()

        def fail_scan(path: Path):
            raise OSError("scan failed")

        with self.assertRaises(ContinuationLookupIncomplete):
            self.enumerate(scandir=fail_scan)

        operation_id = "2" * 64
        entries = [_FakeDirEntry(f"{operation_id}.json")]

        def fail_read(path: Path):
            raise ContinuationCasConflict(path)

        with self.assertRaises(ContinuationLookupIncomplete):
            self.enumerate(
                scandir=lambda path: _FakeScandir(entries),
                read_canonical_record=fail_read,
            )

    def test_noncanonical_duplicate_schema_and_digest_fail_closed(self) -> None:
        operation_id = "3" * 64
        path = self.write_marker(operation_id)
        invalid_bytes = (
            b'{"schema_version": "acf.continuation.candidate-marker.v1"}',
            b'{"schema_version":"acf.continuation.candidate-marker.v1",'
            b'"schema_version":"acf.continuation.candidate-marker.v1"}',
        )
        for content in invalid_bytes:
            with self.subTest(kind="canonical-bytes"):
                path.write_bytes(content)
                with self.assertRaises(ContinuationLookupIncomplete):
                    self.enumerate()

        invalid_schema = self.marker(operation_id)
        invalid_schema["schema_version"] = "acf.continuation.candidate-marker.v0"
        invalid_schema["marker_digest"] = candidate_marker_digest(invalid_schema)
        path.write_bytes(canonical_json_bytes(invalid_schema))
        with self.assertRaises(ContinuationLookupIncomplete):
            self.enumerate()

        invalid_digest = self.marker(operation_id)
        invalid_digest["marker_digest"] = "f" * 64
        path.write_bytes(canonical_json_bytes(invalid_digest))
        with self.assertRaises(ContinuationLookupIncomplete):
            self.enumerate()

    def test_filename_and_task_identity_mismatch_fail_closed(self) -> None:
        filename_operation_id = "4" * 64
        marker_operation_id = "5" * 64
        path = self.write_marker(
            filename_operation_id,
            marker=self.marker(marker_operation_id),
        )
        with self.assertRaises(ContinuationLookupIncomplete):
            self.enumerate()

        path.write_bytes(
            canonical_json_bytes(
                self.marker(
                    filename_operation_id,
                    task_instance_id="task-instance-2",
                )
            )
        )
        with self.assertRaises(ContinuationLookupIncomplete):
            self.enumerate()

    def test_duplicate_operation_identity_from_scandir_seam_is_rejected(self) -> None:
        operation_id = "6" * 64
        candidates = self.root / enumeration.CANDIDATE_NAMESPACE_LOCATOR
        candidates.mkdir()
        entries = [
            _FakeDirEntry(f"{operation_id}.json"),
            _FakeDirEntry(f"{operation_id}.json"),
        ]

        def read_marker(path: Path):
            marker = self.marker(path.stem)
            return marker, canonical_json_bytes(marker)

        with self.assertRaises(ContinuationLookupIncomplete):
            self.enumerate(
                scandir=lambda path: _FakeScandir(entries),
                read_canonical_record=read_marker,
            )

    def test_snapshot_type_digest_and_task_mismatch_are_contract_errors(self) -> None:
        with self.assertRaises(ContinuationCanonicalJsonError):
            enumeration.enumerate_active_candidate_markers_under_state_lock(
                self.root,
                clean_authority_snapshot=object(),  # type: ignore[arg-type]
                expected_task_instance_id=TASK_INSTANCE_ID,
            )

        snapshot = self.snapshot()
        bad_digest = CleanLookupAuthoritySnapshot(
            schema_version=snapshot.schema_version,
            task_instance_id=snapshot.task_instance_id,
            authority_epoch=snapshot.authority_epoch,
            authority_revision=snapshot.authority_revision,
            snapshot_digest="f" * 64,
        )
        with self.assertRaises(ContinuationCanonicalJsonError):
            enumeration.enumerate_active_candidate_markers_under_state_lock(
                self.root,
                clean_authority_snapshot=bad_digest,
                expected_task_instance_id=TASK_INSTANCE_ID,
            )

        with self.assertRaises(ContinuationCanonicalJsonError):
            enumeration.enumerate_active_candidate_markers_under_state_lock(
                self.root,
                clean_authority_snapshot=self.snapshot(),
                expected_task_instance_id="task-instance-2",
            )

    def test_enumerator_is_read_only_marker_only_and_dependency_bounded(self) -> None:
        operation_id = "7" * 64
        self.write_marker(operation_id)
        before = self.tree_bytes(self.root)
        with (
            patch.object(Path, "mkdir", side_effect=AssertionError("must not mkdir")),
            patch.object(Path, "write_bytes", side_effect=AssertionError("must not write")),
            patch.object(Path, "unlink", side_effect=AssertionError("must not unlink")),
            patch.object(Path, "replace", side_effect=AssertionError("must not replace")),
            patch.object(
                enumeration,
                "_read_canonical_record",
                wraps=enumeration._read_canonical_record,
            ) as reader,
        ):
            result = self.enumerate()
        self.assertEqual((operation_id,), result.operation_ids)
        self.assertEqual(before, self.tree_bytes(self.root))
        self.assertTrue(reader.call_args_list)
        for call in reader.call_args_list:
            path = call.args[0]
            self.assertEqual("candidates", path.parent.name)
            self.assertEqual(".json", path.suffix)

        module_path = (
            ROOT
            / "ai_context_framework"
            / "continuation_receipt_index_candidate_enumeration.py"
        )
        source = module_path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(module_path))
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
        self.assertEqual(
            {
                "__future__",
                "os",
                "re",
                "collections.abc",
                "dataclasses",
                "pathlib",
                "typing",
                "ai_context_framework.continuation_receipt_index",
                "ai_context_framework.continuation_transaction_contracts",
                "ai_context_framework.continuation_transaction_guard",
                "ai_context_framework.continuation_transaction_storage",
            },
            imported,
        )
        for forbidden in (
            ".glob(",
            ".rglob(",
            ".iterdir(",
            "package.json",
            "receipts/",
            "archive/",
            "_atomic_write_bytes",
            "publish_immutable_bytes",
            "continuation_transaction import",
            "commands.",
        ):
            self.assertNotIn(forbidden, source)


if __name__ == "__main__":
    unittest.main()
