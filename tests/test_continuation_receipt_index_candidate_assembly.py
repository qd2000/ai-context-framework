from __future__ import annotations

import ast
import copy
import tempfile
import unittest
from dataclasses import FrozenInstanceError, replace
from pathlib import Path
from unittest.mock import patch

from ai_context_framework import continuation_receipt_index_candidate_assembly as assembly
from ai_context_framework import continuation_receipt_index_candidate_enumeration as enumeration
from ai_context_framework.continuation_operation import finalize_scope_id, operation_id
from ai_context_framework.continuation_receipt_index import (
    CleanLookupAuthoritySnapshot,
    LOOKUP_AUTHORITY_SCHEMA_VERSION,
    lookup_authority_snapshot_digest,
)
from ai_context_framework.continuation_receipt_index_projection import (
    build_candidate_package_index_entry,
)
from ai_context_framework.continuation_transaction_contracts import (
    ContinuationCanonicalJsonError,
    ContinuationRequestInvalid,
    canonical_json_bytes,
    transaction_package_digest,
)
from ai_context_framework.continuation_transaction_guard import (
    candidate_marker_locator,
)
from ai_context_framework.continuation_transaction_storage import (
    _observe_optional_canonical_record,
)
from tests import test_continuation_receipt_index_projection as projection_fixtures


ROOT = Path(__file__).resolve().parents[1]
TASK_INSTANCE_ID = "task-instance-1"


class ReceiptIndexCandidateAssemblyTests(unittest.TestCase):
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
    def package(index: int) -> dict[str, object]:
        package = copy.deepcopy(
            projection_fixtures.ReceiptIndexProjectionTests.package()
        )
        package["client_request_id"] = f"candidate-request-{index}"
        package["operation_id"] = operation_id(
            task_instance_id=str(package["task_instance_id"]),
            lease_id=str(package["lease_id"]),
            generation=int(package["generation"]),
            client_request_id=str(package["client_request_id"]),
        )
        package["finalize_scope_id"] = finalize_scope_id(
            task_instance_id=str(package["task_instance_id"]),
            lease_id=str(package["lease_id"]),
            generation=int(package["generation"]),
        )
        package["package_digest"] = transaction_package_digest(package)
        return package

    @staticmethod
    def marker(package: dict[str, object]) -> dict[str, object]:
        return projection_fixtures.ReceiptIndexProjectionTests.marker(package)

    @classmethod
    def marker_enumeration(
        cls,
        packages: list[dict[str, object]],
        *,
        snapshot: CleanLookupAuthoritySnapshot | None = None,
    ) -> enumeration.ActiveCandidateMarkerEnumeration:
        ordered = sorted(packages, key=lambda package: str(package["operation_id"]))
        operation_ids = tuple(str(package["operation_id"]) for package in ordered)
        return enumeration.ActiveCandidateMarkerEnumeration(
            clean_authority_snapshot=snapshot or cls.snapshot(),
            candidate_count=len(ordered),
            operation_ids=operation_ids,
            marker_locators=tuple(
                candidate_marker_locator(operation_id)
                for operation_id in operation_ids
            ),
            markers=tuple(cls.marker(package) for package in ordered),
        )

    def write_package(self, package: dict[str, object]) -> Path:
        operation_id_value = str(package["operation_id"])
        path = self.root / f"transactions/{operation_id_value}/package.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(canonical_json_bytes(package))
        return path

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

    def assemble(
        self,
        packages: list[dict[str, object]],
        **kwargs,
    ) -> assembly.ActiveCandidatePackageAssembly:
        snapshot = kwargs.pop("clean_authority_snapshot", self.snapshot())
        marker_enumeration = kwargs.pop(
            "enumeration",
            self.marker_enumeration(packages, snapshot=snapshot),
        )
        return assembly.assemble_active_candidate_packages_under_state_lock(
            self.root,
            clean_authority_snapshot=snapshot,
            enumeration=marker_enumeration,
            expected_task_instance_id=TASK_INSTANCE_ID,
            **kwargs,
        )

    def assemble_evidence(
        self,
        packages: list[dict[str, object]],
        **kwargs,
    ) -> assembly.ActiveCandidatePackageEvidenceAssembly:
        snapshot = kwargs.pop("clean_authority_snapshot", self.snapshot())
        marker_enumeration = kwargs.pop(
            "enumeration",
            self.marker_enumeration(packages, snapshot=snapshot),
        )
        return assembly.assemble_active_candidate_package_evidence_under_state_lock(
            self.root,
            clean_authority_snapshot=snapshot,
            enumeration=marker_enumeration,
            expected_task_instance_id=TASK_INSTANCE_ID,
            **kwargs,
        )

    def test_exact_evidence_empty_one_and_sixty_four_are_single_read_and_canonical(self) -> None:
        for count in (0, 1, enumeration.ACTIVE_CANDIDATE_SCAN_LIMIT):
            with self.subTest(count=count), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                packages = [self.package(index + 100) for index in range(count)]
                ordered = sorted(
                    packages,
                    key=lambda package: str(package["operation_id"]),
                )
                for package in reversed(ordered):
                    operation_id_value = str(package["operation_id"])
                    path = root / f"transactions/{operation_id_value}/package.json"
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(canonical_json_bytes(package))

                package_reads: list[str] = []
                original_read_bytes = Path.read_bytes

                def counted_read_bytes(path: Path) -> bytes:
                    try:
                        locator = path.relative_to(root).as_posix()
                    except ValueError:
                        locator = ""
                    if locator.endswith("/package.json"):
                        package_reads.append(locator)
                    return original_read_bytes(path)

                snapshot = self.snapshot()
                with patch.object(Path, "read_bytes", counted_read_bytes):
                    result = (
                        assembly.assemble_active_candidate_package_evidence_under_state_lock(
                            root,
                            clean_authority_snapshot=snapshot,
                            enumeration=self.marker_enumeration(
                                packages,
                                snapshot=snapshot,
                            ),
                            expected_task_instance_id=TASK_INSTANCE_ID,
                        )
                    )

                expected_locators = tuple(
                    f"transactions/{package['operation_id']}/package.json"
                    for package in ordered
                )
                self.assertEqual(expected_locators, tuple(package_reads))
                self.assertEqual("complete", result.package_assembly.completeness)
                self.assertEqual(count, len(result.package_evidence))
                self.assertEqual(
                    tuple(
                        str(entry["operation_id"])
                        for entry in result.package_assembly.entries
                    ),
                    tuple(evidence.operation_id for evidence in result.package_evidence),
                )
                packages_by_operation = {
                    str(package["operation_id"]): package for package in ordered
                }
                for evidence in result.package_evidence:
                    package = packages_by_operation[evidence.operation_id]
                    self.assertEqual(package, evidence.package_record)
                    self.assertEqual(
                        canonical_json_bytes(package),
                        evidence.package_record_bytes,
                    )
                    self.assertEqual(
                        evidence.operation_id,
                        evidence.index_entry["operation_id"],
                    )
                self.assertFalse(result.namespace_completeness_proven)
                self.assertFalse(result.fresh_capacity_admission_granted)
                self.assertEqual(0, result.business_write_count)
                self.assertFalse(result.write_authority_granted)
                with self.assertRaises(FrozenInstanceError):
                    result.write_authority_granted = True  # type: ignore[misc]

    def test_exact_evidence_preserves_digest_excluded_published_at_bytes(self) -> None:
        package = self.package(170)
        original_digest = package["package_digest"]
        package["published_at"] = "2026-10-12T18:30:00Z"
        self.assertEqual(original_digest, transaction_package_digest(package))
        self.write_package(package)

        result = self.assemble_evidence([package])

        self.assertEqual(1, len(result.package_evidence))
        evidence = result.package_evidence[0]
        self.assertEqual(package["published_at"], evidence.package_record["published_at"])
        self.assertEqual(canonical_json_bytes(package), evidence.package_record_bytes)

    def test_exact_evidence_missing_corrupt_and_invalid_builder_have_no_evidence(self) -> None:
        packages = [self.package(index + 200) for index in range(4)]
        ordered = sorted(packages, key=lambda package: str(package["operation_id"]))
        valid_package, missing_package, corrupt_package, invalid_package = ordered
        self.write_package(valid_package)
        corrupt_path = self.write_package(corrupt_package)
        corrupt_path.write_bytes(b'{"schema_version":"not-canonical"}\n')
        self.write_package(invalid_package)
        invalid_operation = str(invalid_package["operation_id"])

        def builder(marker, package, *, expected_task_instance_id):
            if package["operation_id"] == invalid_operation:
                return {"entry_type": "candidate_package"}
            return build_candidate_package_index_entry(
                marker,
                package,
                expected_task_instance_id=expected_task_instance_id,
            )

        result = self.assemble_evidence(
            packages,
            build_candidate_entry=builder,
        )

        self.assertEqual("unknown", result.package_assembly.completeness)
        self.assertEqual(
            (str(valid_package["operation_id"]),),
            tuple(evidence.operation_id for evidence in result.package_evidence),
        )
        issues = {
            issue.operation_id: (issue.completeness, issue.reason_code)
            for issue in result.package_assembly.issues
        }
        self.assertEqual(
            ("partial", "candidate_package_missing"),
            issues[str(missing_package["operation_id"])],
        )
        self.assertEqual(
            ("unknown", "candidate_package_unknown"),
            issues[str(corrupt_package["operation_id"])],
        )
        self.assertEqual(
            ("unknown", "candidate_package_invalid"),
            issues[invalid_operation],
        )
        self.assertEqual(
            result.package_assembly.candidate_count,
            len(result.package_assembly.entries) + len(result.package_assembly.issues),
        )

    def test_exact_evidence_observer_contract_and_byte_mismatch_fail_closed(self) -> None:
        package = self.package(300)
        package_bytes = canonical_json_bytes(package)

        malformed = (
            ("present", None, package_bytes),
            ("verified_absent", {}, None),
            ("unknown", None, b"payload"),
            ("invalid", None, None),
            ("present", package),
        )
        for observation in malformed:
            with self.subTest(observation=observation):
                def malformed_observer(path: Path, validator, value=observation):
                    del path, validator
                    return value

                with self.assertRaises(ContinuationCanonicalJsonError):
                    self.assemble_evidence(
                        [package],
                        observe_optional_canonical_record_with_bytes=malformed_observer,
                    )

        def mismatched_observer(path: Path, validator):
            del path
            return "present", validator(copy.deepcopy(package)), package_bytes + b" "

        result = self.assemble_evidence(
            [package],
            observe_optional_canonical_record_with_bytes=mismatched_observer,
        )
        self.assertEqual((), result.package_evidence)
        self.assertEqual("unknown", result.package_assembly.completeness)
        self.assertEqual(
            "candidate_package_invalid",
            result.package_assembly.issues[0].reason_code,
        )

    def test_exact_evidence_sixty_fifth_candidate_fails_before_io(self) -> None:
        packages = [
            self.package(index + 400)
            for index in range(enumeration.ACTIVE_CANDIDATE_SCAN_LIMIT + 1)
        ]
        snapshot = self.snapshot()
        marker_enumeration = self.marker_enumeration(packages, snapshot=snapshot)

        def no_resolve(runtime_root: Path, locator: str) -> Path:
            del runtime_root, locator
            raise AssertionError("package resolver must not run")

        def no_observe(path: Path, validator):
            del path, validator
            raise AssertionError("package observer must not run")

        with self.assertRaisesRegex(
            ContinuationCanonicalJsonError,
            "exceeds the frozen bounded limit",
        ):
            assembly.assemble_active_candidate_package_evidence_under_state_lock(
                self.root,
                clean_authority_snapshot=snapshot,
                enumeration=marker_enumeration,
                expected_task_instance_id=TASK_INSTANCE_ID,
                resolve_runtime_locator=no_resolve,
                observe_optional_canonical_record_with_bytes=no_observe,
            )

    def test_empty_one_and_sixty_four_candidates_are_complete_and_canonical(self) -> None:
        for count in (0, 1, enumeration.ACTIVE_CANDIDATE_SCAN_LIMIT):
            with self.subTest(count=count), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                packages = [self.package(index) for index in range(count)]
                ordered = sorted(
                    packages,
                    key=lambda package: str(package["operation_id"]),
                )
                for package in reversed(ordered):
                    operation_id_value = str(package["operation_id"])
                    path = root / f"transactions/{operation_id_value}/package.json"
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(canonical_json_bytes(package))

                reads: list[str] = []

                def observer(path: Path, validator):
                    reads.append(path.relative_to(root).as_posix())
                    return _observe_optional_canonical_record(path, validator)

                snapshot = self.snapshot()
                result = assembly.assemble_active_candidate_packages_under_state_lock(
                    root,
                    clean_authority_snapshot=snapshot,
                    enumeration=self.marker_enumeration(
                        packages,
                        snapshot=snapshot,
                    ),
                    expected_task_instance_id=TASK_INSTANCE_ID,
                    observe_optional_canonical_record=observer,
                )

                expected_operation_ids = tuple(
                    str(package["operation_id"]) for package in ordered
                )
                expected_locators = tuple(
                    f"transactions/{operation_id_value}/package.json"
                    for operation_id_value in expected_operation_ids
                )
                self.assertEqual("complete", result.completeness)
                self.assertEqual(count, result.candidate_count)
                self.assertEqual((), result.issues)
                self.assertEqual(expected_locators, tuple(reads))
                self.assertEqual(
                    expected_operation_ids,
                    tuple(str(entry["operation_id"]) for entry in result.entries),
                )

    def test_forged_enumeration_is_rejected_before_any_package_read(self) -> None:
        packages = [self.package(1), self.package(2)]
        snapshot = self.snapshot()
        valid = self.marker_enumeration(packages, snapshot=snapshot)
        other_snapshot = self.snapshot(authority_revision=8)
        wrong_locators = list(valid.marker_locators)
        wrong_locators[0] = candidate_marker_locator("f" * 64)
        swapped_markers = list(valid.markers)
        swapped_markers.reverse()
        cases = (
            replace(valid, clean_authority_snapshot=other_snapshot),
            replace(valid, candidate_count=valid.candidate_count + 1),
            replace(valid, operation_ids=tuple(reversed(valid.operation_ids))),
            replace(valid, marker_locators=tuple(wrong_locators)),
            replace(valid, markers=tuple(swapped_markers)),
        )

        def no_resolve(runtime_root: Path, locator: str) -> Path:
            del runtime_root, locator
            raise AssertionError("package resolver must not run")

        def no_observe(path: Path, validator):
            del path, validator
            raise AssertionError("package observer must not run")

        for forged in cases:
            with self.subTest(forged=forged):
                with self.assertRaises(ContinuationCanonicalJsonError):
                    assembly.assemble_active_candidate_packages_under_state_lock(
                        self.root,
                        clean_authority_snapshot=snapshot,
                        enumeration=forged,
                        expected_task_instance_id=TASK_INSTANCE_ID,
                        resolve_runtime_locator=no_resolve,
                        observe_optional_canonical_record=no_observe,
                    )

    def test_missing_and_corrupt_packages_classify_without_losing_valid_entries(self) -> None:
        packages = [self.package(index) for index in range(3)]
        ordered = sorted(packages, key=lambda package: str(package["operation_id"]))
        valid_package, missing_package, corrupt_package = ordered
        self.write_package(valid_package)
        corrupt_path = self.write_package(corrupt_package)
        corrupt_path.write_bytes(b'{"schema_version": "not-canonical"}\n')

        result = self.assemble(packages)

        self.assertEqual("unknown", result.completeness)
        self.assertEqual(
            (str(valid_package["operation_id"]),),
            tuple(str(entry["operation_id"]) for entry in result.entries),
        )
        issues = {
            issue.operation_id: (issue.completeness, issue.reason_code)
            for issue in result.issues
        }
        self.assertEqual(
            ("partial", "candidate_package_missing"),
            issues[str(missing_package["operation_id"])],
        )
        self.assertEqual(
            ("unknown", "candidate_package_unknown"),
            issues[str(corrupt_package["operation_id"])],
        )
        self.assertEqual(
            tuple(sorted(issues)),
            tuple(issue.operation_id for issue in result.issues),
        )

    def test_present_but_marker_package_binding_invalid_is_unknown(self) -> None:
        packages = [self.package(11), self.package(12)]
        ordered = sorted(packages, key=lambda package: str(package["operation_id"]))
        valid_package, invalid_package = ordered
        self.write_package(valid_package)
        drifted = copy.deepcopy(invalid_package)
        drifted["transaction_epoch"] = "epoch-drift"
        drifted["package_digest"] = transaction_package_digest(drifted)
        self.write_package(drifted)

        result = self.assemble(packages)

        self.assertEqual("unknown", result.completeness)
        self.assertEqual(
            (str(valid_package["operation_id"]),),
            tuple(str(entry["operation_id"]) for entry in result.entries),
        )
        self.assertEqual(1, len(result.issues))
        self.assertEqual(str(invalid_package["operation_id"]), result.issues[0].operation_id)
        self.assertEqual("candidate_package_invalid", result.issues[0].reason_code)

    def test_unsafe_resolver_and_observer_error_are_unknown_and_bounded(self) -> None:
        packages = [self.package(21), self.package(22)]
        ordered = sorted(packages, key=lambda package: str(package["operation_id"]))
        first_operation = str(ordered[0]["operation_id"])
        observed: list[str] = []

        def resolver(runtime_root: Path, locator: str) -> Path:
            if first_operation in locator:
                raise ContinuationRequestInvalid("unsafe package locator")
            return runtime_root / locator

        def observer(path: Path, validator):
            del validator
            observed.append(path.as_posix())
            raise OSError("package read failed")

        result = self.assemble(
            packages,
            resolve_runtime_locator=resolver,
            observe_optional_canonical_record=observer,
        )

        self.assertEqual("unknown", result.completeness)
        self.assertEqual((), result.entries)
        self.assertEqual(2, len(result.issues))
        self.assertTrue(
            all(issue.reason_code == "candidate_package_unknown" for issue in result.issues)
        )
        self.assertEqual(1, len(observed))

    def test_invalid_observation_envelope_is_a_contract_error(self) -> None:
        package = self.package(31)

        def invalid_observer(path: Path, validator):
            del path, validator
            return "present", None

        with self.assertRaises(ContinuationCanonicalJsonError):
            self.assemble(
                [package],
                observe_optional_canonical_record=invalid_observer,
            )

    def test_invalid_builder_output_is_unknown_and_valid_entries_are_retained(self) -> None:
        packages = [self.package(41), self.package(42)]
        ordered = sorted(packages, key=lambda package: str(package["operation_id"]))
        for package in ordered:
            self.write_package(package)
        invalid_operation = str(ordered[-1]["operation_id"])

        def builder(marker, package, *, expected_task_instance_id):
            if package["operation_id"] == invalid_operation:
                return {"entry_type": "candidate_package"}
            return build_candidate_package_index_entry(
                marker,
                package,
                expected_task_instance_id=expected_task_instance_id,
            )

        result = self.assemble(packages, build_candidate_entry=builder)

        self.assertEqual("unknown", result.completeness)
        self.assertEqual(
            (str(ordered[0]["operation_id"]),),
            tuple(str(entry["operation_id"]) for entry in result.entries),
        )
        self.assertEqual("candidate_package_invalid", result.issues[0].reason_code)

    def test_assembler_is_read_only_exact_package_only_and_dependency_bounded(self) -> None:
        package = self.package(51)
        self.write_package(package)
        before = self.tree_bytes(self.root)
        observed_paths: list[str] = []

        def observer(path: Path, validator):
            observed_paths.append(path.relative_to(self.root).as_posix())
            return _observe_optional_canonical_record(path, validator)

        with (
            patch.object(Path, "mkdir", side_effect=AssertionError("must not mkdir")),
            patch.object(Path, "write_bytes", side_effect=AssertionError("must not write")),
            patch.object(Path, "unlink", side_effect=AssertionError("must not unlink")),
            patch.object(Path, "replace", side_effect=AssertionError("must not replace")),
            patch.object(Path, "iterdir", side_effect=AssertionError("must not scan")),
            patch.object(Path, "glob", side_effect=AssertionError("must not scan")),
            patch.object(Path, "rglob", side_effect=AssertionError("must not scan")),
        ):
            result = self.assemble(
                [package],
                observe_optional_canonical_record=observer,
            )
        self.assertEqual("complete", result.completeness)
        self.assertEqual(before, self.tree_bytes(self.root))
        self.assertEqual(
            [f"transactions/{package['operation_id']}/package.json"],
            observed_paths,
        )

        module_path = (
            ROOT
            / "ai_context_framework"
            / "continuation_receipt_index_candidate_assembly.py"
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
                "collections.abc",
                "dataclasses",
                "pathlib",
                "typing",
                "ai_context_framework.continuation_receipt_index",
                "ai_context_framework.continuation_receipt_index_candidate_enumeration",
                "ai_context_framework.continuation_receipt_index_projection",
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
            "scandir(",
            "receipts/",
            "archive/",
            "transaction-guard.json",
            "_atomic_write_bytes",
            "publish_immutable_bytes",
            "continuation_transaction import",
            "commands.",
        ):
            self.assertNotIn(forbidden, source)


if __name__ == "__main__":
    unittest.main()
