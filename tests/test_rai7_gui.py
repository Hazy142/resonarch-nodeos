"""Boundaries that matter even when the test host has no X display."""
from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest

try:
    from rai7.gui import (Rai7Console, is_running, job_status, percent, text_preview,
                         uptime, workspace_path)
    HAVE_TK = True
except ImportError as exc:
    if exc.name not in {"tkinter", "_tkinter"}:
        raise
    HAVE_TK = False


@unittest.skipUnless(HAVE_TK, "Tk not installed; headless profile intentionally omits GUI dependencies")
class PreviewBoundaryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.workspace = self.base / "work"
        self.workspace.mkdir()

    def test_outside_selection_and_escaping_symlink_rejected(self) -> None:
        outside = self.base / "private.txt"
        outside.write_text("not in workspace")
        with self.assertRaises(ValueError):
            text_preview(outside, self.workspace)
        with self.assertRaises(ValueError):
            workspace_path(self.workspace, "../private.txt")
        if hasattr(os, "symlink"):
            link = self.workspace / "shortcut"
            try:
                link.symlink_to(outside)
            except OSError:
                self.skipTest("host cannot create symlinks")
            with self.assertRaises(ValueError):
                text_preview(link, self.workspace)

    def test_large_text_is_bounded_and_binary_is_not_rendered(self) -> None:
        text = self.workspace / "large.log"
        text.write_bytes(b"abc" * 10000)
        preview = text_preview(text, self.workspace, limit=1024)
        self.assertTrue(preview.startswith("abcabc"))
        self.assertIn("Vorschau auf 1 KiB begrenzt", preview)
        self.assertLess(len(preview), 1200)
        binary = self.workspace / "binary.bin"
        binary.write_bytes(b"ELF\0not text")
        self.assertIn("Binärdatei", text_preview(binary, self.workspace))

    @unittest.skipUnless(hasattr(os, "mkfifo"), "POSIX FIFO required")
    def test_named_pipe_is_rejected_without_waiting_for_a_writer(self) -> None:
        fifo = self.workspace / "pipe"
        os.mkfifo(fifo)
        with self.assertRaises(ValueError):
            text_preview(fifo, self.workspace)

    def test_unknown_metrics_do_not_become_false_zeroes(self) -> None:
        for value in (None, "unknown", float("nan"), float("inf")):
            self.assertIsNone(percent(value))
        self.assertEqual(percent(-5), 0)
        self.assertEqual(percent(120), 100)
        self.assertEqual(uptime(90061), "1 T · 01:01 h")
        self.assertFalse(is_running({"status": "interrupted"}))
        self.assertTrue(is_running({"status": "running"}))
        self.assertEqual(job_status("output_limit"), "Ausgabelimit")


@unittest.skipUnless(HAVE_TK and os.environ.get("DISPLAY"), "requires X display; CI uses Xvfb")
class NativeGuiTests(unittest.TestCase):
    def test_real_native_widgets_and_all_views(self) -> None:
        import tkinter as tk
        import time
        with tempfile.TemporaryDirectory() as directory:
            root = tk.Tk()
            app = Rai7Console(root, Path(directory))
            try:
                for page in ("overview", "jobs", "network", "files", "services", "logs"):
                    app.show_page(page)
                    root.update()
                    self.assertEqual(app.current_page, page)
                deadline = time.monotonic() + 2.5
                while time.monotonic() < deadline:
                    root.update()
                    time.sleep(0.03)
                self.assertEqual(app.render_errors, [])
                self.assertTrue(app.snapshot.get("hostname"))
                self.assertTrue(app.recipes)
                self.assertEqual(app.manager.list(), [])
                self.assertFalse(app.snapshot["gpu"]["automatic_tests"])
            finally:
                app.close(force=True)


if __name__ == "__main__":
    unittest.main()
