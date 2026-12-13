"""Regression gates for compact projects, offline help and exact-match migration."""

import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import acf


class SlimContextTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        home = os.environ.get("ACF_HOME")
        if home is None:
            self.addCleanup(os.environ.pop, "ACF_HOME", None)
        else:
            self.addCleanup(os.environ.__setitem__, "ACF_HOME", home)
        os.environ["ACF_HOME"] = str(self.base / "home")

    def cli(self, *args, plain=False, success=True):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = acf.main([*map(str, args)] + ([] if plain else ["--json"]))
        self.assertEqual(code == 0, success, err.getvalue() or out.getvalue()[:1000])
        return out.getvalue() if plain else json.loads(out.getvalue())

    def create(self, profile):
        root = self.base / profile / "docs" / "ai"
        self.cli("init", root, "--profile", profile, "--strict", "--check-after")
        return root

    def legacy(self):
        root = self.create("standard")
        for name in ("Current_Task.md", "Task_Plan.md"):
            shutil.copyfile(Path(__file__).parent / "fixtures" / ("v103_" + name), root / "active" / name)
        for name in ("reference/System_Manual.md", "worklog/daily/YYYY-MM-DD.md"):
            shutil.copyfile(acf.TEMPLATE_DIR / name, root / name)
        return root

    def test_empty_project_limits(self):
        for profile in ("minimal", "standard"):
            with self.subTest(profile=profile):
                root = self.create(profile)
                for name, limit in (("AGENTS.md", 40), ("active/Current_Task.md", 10),
                                    ("active/Context.md", 30), ("active/Task_Plan.md", 15),
                                    ("active/Feedback_Inbox.md", 10)):
                    self.assertLessEqual(len((root / name).read_bytes().splitlines()), limit)
                for name in ("reference/System_Manual.md", "worklog/daily/YYYY-MM-DD.md"):
                    self.assertFalse((root / name).exists())
                status = self.cli("status", root)
                self.assertEqual(status["profile"], profile)
                self.assertEqual(status["current_task"], "Empty")
                self.assertLessEqual(sum((root / name).stat().st_size for name in status["global_context_files"]), 6144)
                check = self.cli("check", root, "--strict", "--budget")
                self.assertEqual(check["context_warnings"], [])
                self.assertEqual(check["check"]["warnings"], [])
                self.assertEqual(self.cli("upgrade", root, "--dry-run")["changed_files"], [])

    def test_task_lifecycle_and_legacy_input(self):
        for root in (self.legacy(), self.create("minimal")):
            current = root / "active/Current_Task.md"
            if root.parent.parent.name == "standard":
                self.assertEqual(current.read_text(encoding="utf-8").count("## "), 16)
            self.cli("check", root)
            self.cli("plan", "status", root)
            self.cli("plan", "add-task", root, "--id", "T001", "--title", "Sample")
            self.cli("task", "start", root, "--id", "T001")
            self.assertIn("## 输入材料", current.read_text(encoding="utf-8"))
            self.cli("task", "done", root, "--id", "T001", "--evidence", "verified")
            self.cli("archive", "current-task", root, "--reason", "finished")
            self.assertEqual(current.read_text(encoding="utf-8"), acf.render_empty_current_task())
            self.cli("task", "start", root, "--id", "T001")
            self.cli("task", "clear", root)
            self.assertLessEqual(len(current.read_bytes().splitlines()), 10)
            self.assertEqual(self.cli("status", root)["current_task"], "Empty")

    def test_exact_migration_preserves_custom_facts_and_links(self):
        root = self.legacy()
        for name in ("active/Context.md", "active/Task_Plan.md", "reference/System_Manual.md"):
            with (root / name).open("ab") as stream:
                stream.write("\r\n## 非标准约束\r\n禁止覆盖手工数据。\r\n".encode())
        before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
        args = ("upgrade", root, "--slim")
        preview = self.cli(*args, "--dry-run")
        self.assertEqual(self.cli(*args)["files"], preview["files"])
        self.assertEqual(before, {p: p.read_bytes() for p in root.rglob("*") if p.is_file()})
        self.assertEqual(preview["files"]["active/Task_Plan.md"]["action"], "preserve")
        result = self.cli(*args, "--apply")
        self.assertEqual(result["changed_files"], preview["changed_files"])
        self.assertEqual(set(result["changed_files"]), {str(root / "active/Current_Task.md"),
                                                       str(root / "worklog/daily/YYYY-MM-DD.md")})
        for p, data in before.items():
            if str(p) not in result["changed_files"]:
                self.assertEqual(p.read_bytes(), data)
        self.assertEqual(self.cli(*args, "--apply")["changed_files"], [])
        self.assertFalse((root / "worklog/daily/YYYY-MM-DD.md").exists())
        self.assertLessEqual(len((root / "active/Current_Task.md").read_bytes().splitlines()), 10)
        self.cli(*args, "--apply", "--dry-run", success=False)

    def test_offline_topics_and_export(self):
        for topic in ("context", "task", "workstream", "continuation", "budget", "upgrade"):
            content = self.cli("help", topic, plain=True)
            self.assertGreater(len(content), 30)
            self.assertLessEqual(len(content.encode()), 4096)
            self.assertEqual(content.count("### "), 1)
        path = self.base / "manual.md"
        self.cli("manual", "export", path)
        self.assertEqual(path.read_bytes(), (acf.TEMPLATE_DIR / "reference/System_Manual.md").read_bytes())
        path.write_bytes(b"custom")
        self.cli("manual", "export", "--output", path, success=False)
        self.assertEqual(path.read_bytes(), b"custom")
