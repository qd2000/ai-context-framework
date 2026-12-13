import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import acf


class OutputTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "context"
        shutil.copytree(Path(__file__).resolve().parents[1] / "template", self.root)
        env = patch.dict(os.environ, ACF_HOME=str(self.base / "runtime"))
        env.start()
        self.addCleanup(env.stop)

    def cli(self, *args, code=0):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            actual = acf.main(list(map(str, args)))
        self.assertEqual(actual, code, err.getvalue() or out.getvalue()[:500])
        return out.getvalue(), err.getvalue()

    def inventory(self):
        index = self.root / "archive/Archive_Index.md"
        rows = [f"| 2026-01-01 | Task | T{i:03} | active/a.md | archive/{i}.md | Done | {'测' * 260} |"
                for i in range(210)]
        index.write_text(index.read_text(encoding="utf-8").replace(
            "| 暂无 |  |  |  |  |  |  |", "\n".join(rows)), encoding="utf-8")
        for i in range(210):
            name = ("tmp" if i < 45 else "real") + str(i)
            logs = self.base / "inventory/projects" / name / "logs"
            logs.mkdir(parents=True)
            event = {"timestamp": "2020-01-01T00:00:00Z", "command": "status", "ok": True}
            (logs / "usage.jsonl").write_text(json.dumps(event) + "\n", encoding="utf-8")
        return [
            (("archive", "list", self.root), "archives"),
            (("log", "projects", "--include-unresolved", "--log-root", self.base / "inventory"), "projects"),
            (("log", "gc", "--log-root", self.base / "inventory"), "candidates"),
        ]

    def page(self, *args, bounded=True):
        output = self.cli(*args, "--json")[0]
        if bounded:
            self.assertLessEqual(len(output.encode("utf-8")), 16384)
        return json.loads(output)

    def test_large_lists_and_gc_receipt(self):
        for args, key in self.inventory():
            with self.subTest(key=key):
                self.assertLessEqual(len(self.cli(*args)[0].encode("utf-8")), 16384)
                page = self.page(*args)
                count = len(page[key])
                self.assertTrue(0 < count <= 20)
                self.assertEqual(page["returned_count"], count)
                self.assertEqual(page["next_offset"], count)
                self.assertTrue(page["truncated"])
                self.assertEqual(page["total_count"], 45 if key == "candidates" else 210)
                if key == "archives":
                    self.assertLess(count, 20)
                if key == "projects":
                    self.assertEqual(count, 20)
                full = self.page(*args, "--all", bounded=False)
                self.assertFalse(full["truncated"])
                self.assertIsNone(full["next_offset"])
                self.assertEqual(len(full[key]), page["total_count"])
                self.assertEqual(page[key], full[key][:count])
                second = self.page(*args, "--limit", 3, "--offset", count)
                self.assertEqual(second[key], full[key][count:count+3])
                self.assertEqual(second["next_offset"], count+3)
                last = self.page(*args, "--offset", page["total_count"]-1)
                self.assertFalse(last["truncated"])
                self.assertIsNone(last["next_offset"])
                self.assertEqual(last[key], full[key][-1:])
        self.assertNotIn("kept", page)
        self.assertEqual(page["kept_count"], 165)
        self.assertEqual(page["blocker_counts"]["unknown_namespace_origin"], 165)
        details = self.page(*args, "--include-kept", bounded=False)
        self.assertEqual(len(details["kept"]), 165)
        self.assertEqual(len(details["candidates"]), 45)
        applied = self.page(*args, "--apply", "--limit", 1, "--offset", 2)
        self.assertEqual(applied["returned_count"], 1)
        self.assertEqual(applied["removed_count"], 45)
        receipt = json.loads(Path(applied["receipt_path"]).read_text(encoding="utf-8"))
        self.assertEqual(len(receipt["removed_project_ids"]), 45)
        self.assertEqual(len(receipt["kept"]), 165)
        self.assertEqual(self.page(*args)["candidate_count"], 0)

    def test_continuation_inventory(self):
        for i in range(25):
            directory = self.base / f"runtime/projects/demo/continuation/WS{i:03}"
            directory.mkdir(parents=True)
            (directory / "control.json").write_text("{", encoding="utf-8")
        args = ("continuation", "list", "--all-projects")
        page = self.page(*args)
        self.assertEqual(page["blocked_count"], 25)
        self.assertEqual(page["total_count"], 25)
        self.assertTrue(0 < page["returned_count"] < 20)
        self.assertEqual(len(self.page(*args, "--all", bounded=False)["tasks"]), 25)

    def test_help_typo_and_next(self):
        short = self.cli("--help")[0]
        for name in ("Daily", "Knowledge", "Collaboration", "Automation", "Maintenance"):
            self.assertIn(name, short)
        self.assertNotIn("linkify", short)
        self.assertIn("linkify", self.cli("--help-all")[0])
        for args, expected in [(("log", "summrize"), "log summarize"), (("statsu",), "status")]:
            out, err = self.cli(*args, code=2)
            self.assertFalse(out)
            self.assertIn("Did you mean: acf " + expected, err)
            self.assertLessEqual(len(err.splitlines()), 3)
        out = self.cli("next", self.root)[0]
        self.assertIn("Next: acf status", out)
        self.assertNotIn("{", out)
        self.assertIn("workstream_not_found", self.cli("next", self.root, "--workstream", "WS999", code=2)[0])
