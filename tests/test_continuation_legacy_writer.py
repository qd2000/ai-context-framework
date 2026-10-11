from __future__ import annotations

import hashlib
import os
import tempfile
import unittest
from pathlib import Path

from ai_context_framework import continuation_legacy_writer as legacy


class LegacyWriterAdmissionTests(unittest.TestCase):
    def reference(
        self,
        *,
        inventory_id: str,
        exact: bool,
        source: str = "path",
    ) -> legacy.LegacyWriterReference:
        identity = legacy.LegacyWriterIdentity(
            inventory_id=inventory_id,
            exact=exact,
            launcher_path="C:/probe/acf.cmd" if source == "path" else None,
            launcher_sha256="a" * 64 if source == "path" else None,
            identity_digest=hashlib.sha256(
                f"{source}:{inventory_id}:{exact}".encode("utf-8")
            ).hexdigest(),
        )
        return legacy.LegacyWriterReference(
            source=source,
            locator_digest="b" * 64,
            identity=identity,
        )

    def test_complete_isolation_admits_only_classification_proof(self) -> None:
        result = legacy.evaluate_legacy_writer_admission(
            legacy.LegacyWriterDiscovery(
                complete=True,
                references=(),
                warnings=(),
            )
        )
        self.assertTrue(result.admitted)
        self.assertEqual(("classification_storage_legacy",), result.verified_proofs)
        self.assertEqual((), result.warnings)
        self.assertFalse(result.write_authority_granted)

    def test_current_candidate_path_is_not_a_legacy_writer(self) -> None:
        result = legacy.evaluate_legacy_writer_admission(
            legacy.LegacyWriterDiscovery(
                complete=True,
                references=(
                    self.reference(
                        inventory_id=legacy.CURRENT_CANDIDATE_IDENTITY,
                        exact=True,
                    ),
                ),
                warnings=(),
            )
        )
        self.assertTrue(result.admitted)
        self.assertEqual(("classification_storage_legacy",), result.verified_proofs)

    def test_current_candidate_scheduler_reference_remains_blocking(self) -> None:
        result = legacy.evaluate_legacy_writer_admission(
            legacy.LegacyWriterDiscovery(
                complete=True,
                references=(
                    self.reference(
                        inventory_id=legacy.CURRENT_CANDIDATE_IDENTITY,
                        exact=True,
                        source="scheduled_task",
                    ),
                ),
                warnings=(),
            )
        )
        self.assertFalse(result.admitted)
        self.assertEqual((), result.verified_proofs)

    def test_incomplete_discovery_fails_closed(self) -> None:
        result = legacy.evaluate_legacy_writer_admission(
            legacy.LegacyWriterDiscovery(
                complete=False,
                references=(),
                warnings=("legacy_process_discovery_incomplete",),
            )
        )
        self.assertFalse(result.admitted)
        self.assertIn("legacy_writer_discovery_incomplete", result.warnings)

    def test_unlisted_reference_fails_closed(self) -> None:
        result = legacy.evaluate_legacy_writer_admission(
            legacy.LegacyWriterDiscovery(
                complete=True,
                references=(
                    self.reference(
                        inventory_id=legacy.UNLISTED_WRITER_IDENTITY,
                        exact=False,
                        source="live_process",
                    ),
                ),
                warnings=(),
            )
        )
        self.assertFalse(result.admitted)
        self.assertIn("legacy_writer_identity_unknown", result.warnings)

    def test_reachable_known_legacy_is_never_admitted(self) -> None:
        observed: list[str] = []

        def probe(
            identity: legacy.LegacyWriterIdentity,
        ) -> legacy.LegacyWriterZeroWriteProbe:
            observed.append(identity.inventory_id)
            return legacy.LegacyWriterZeroWriteProbe(
                inventory_id=identity.inventory_id,
                probe="continuation_init_force_v2_namespace",
                completed=True,
                unchanged=False,
                exit_code=0,
                changed_files=("control.json",),
                warning="legacy_init_force_zero_write_failed",
            )

        result = legacy.evaluate_legacy_writer_admission(
            legacy.LegacyWriterDiscovery(
                complete=True,
                references=(
                    self.reference(
                        inventory_id=legacy.LEGACY_INSTALLED_V003102,
                        exact=True,
                    ),
                ),
                warnings=(),
            ),
            zero_write_probe=probe,
        )
        self.assertEqual([legacy.LEGACY_INSTALLED_V003102], observed)
        self.assertFalse(result.admitted)
        self.assertIn("legacy_writer_not_isolated", result.warnings)
        self.assertIn("legacy_init_force_zero_write_failed", result.warnings)
        self.assertEqual(("control.json",), result.probes[0].changed_files)

    def test_unknown_path_launcher_is_discovered_without_execution(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            directory = Path(raw)
            launcher = directory / ("acf.cmd" if os.name == "nt" else "acf")
            launcher.write_text("echo fake\n", encoding="utf-8")
            discovery = legacy.discover_legacy_writer_references(
                directory,
                directory / "runtime",
                environment={"PATH": str(directory)},
                injected_scheduled_texts=(),
                injected_process_rows=(),
                injected_startup_files=(),
            )
        self.assertTrue(discovery.complete)
        self.assertEqual(1, len(discovery.references))
        self.assertEqual(
            legacy.UNLISTED_WRITER_IDENTITY,
            discovery.references[0].identity.inventory_id,
        )
        self.assertFalse(
            legacy.evaluate_legacy_writer_admission(discovery).admitted
        )

    def test_scheduled_python_module_reference_is_unlisted(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            discovery = legacy.discover_legacy_writer_references(
                root,
                root / "runtime",
                environment={"PATH": ""},
                injected_path_launchers=(),
                injected_scheduled_texts=(
                    r'C:\Python\python.exe -m acf continuation claim C:\repo',
                ),
                injected_process_rows=(),
                injected_startup_files=(),
            )
        self.assertTrue(discovery.complete)
        self.assertEqual("scheduled_task", discovery.references[0].source)
        self.assertEqual(
            legacy.UNLISTED_WRITER_IDENTITY,
            discovery.references[0].identity.inventory_id,
        )

    @unittest.skipUnless(
        os.name == "nt"
        and Path(r"D:\EnvData\uv\tool-bin\acf.cmd").is_file(),
        "canonical installed Windows legacy writer is unavailable",
    )
    def test_canonical_installed_writer_actual_probe_detects_init_force_write(self) -> None:
        launcher = Path(r"D:\EnvData\uv\tool-bin\acf.cmd")
        if hashlib.sha256(launcher.read_bytes()).hexdigest() != (
            "38d7004c7f0c19e7dbe9b8bb260281a3b75dc3c4d0ee7e5db8e2c26847918314"
        ):
            self.skipTest("installed launcher identity differs from the frozen inventory")
        discovery = legacy.discover_legacy_writer_references(
            Path(__file__).resolve().parents[1],
            Path(__file__).resolve().parents[1] / ".omx" / "unused-runtime",
            injected_path_launchers=(launcher,),
            injected_scheduled_texts=(),
            injected_process_rows=(),
            injected_startup_files=(),
        )
        self.assertTrue(discovery.complete)
        identity = discovery.references[0].identity
        self.assertTrue(identity.exact)
        self.assertEqual(legacy.LEGACY_INSTALLED_V003102, identity.inventory_id)
        probe = legacy.probe_legacy_init_force_zero_write(identity)
        self.assertTrue(probe.completed)
        self.assertFalse(probe.unchanged)
        self.assertEqual(0, probe.exit_code)
        self.assertIn("control.json", probe.changed_files)
        self.assertEqual("legacy_init_force_zero_write_failed", probe.warning)


if __name__ == "__main__":
    unittest.main()
