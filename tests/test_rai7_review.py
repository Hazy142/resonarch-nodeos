"""Independent safety regressions for the local rAi7 workstation boundary."""
from __future__ import annotations

import json
import io
import http.client
from concurrent.futures import ThreadPoolExecutor
from email.message import Message
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock

if not sys.platform.startswith("linux"):
    raise unittest.SkipTest("rAi7 runtime and service boundary require Linux")

from rai7 import admin
from rai7.jobs import ACTIVE, MAX_LOG_BYTES, JobManager
from rai7.system import contained_path, export_report, list_workspace, service_action
from rai7.web import ConsoleHandler, ConsoleServer, access_token


class WorkspaceBoundaryReview(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.workspace = self.base / "workspace"
        self.workspace.mkdir()
        self.outside = self.base / "outside"
        self.outside.mkdir()
        (self.outside / "private.txt").write_text("outside content", encoding="utf-8")

    def test_outside_symlinks_and_relative_traversal_are_rejected(self):
        (self.workspace / "escape").symlink_to(self.outside, target_is_directory=True)
        for path in ("../outside", self.outside, "escape/private.txt"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                contained_path(path, self.workspace)
        self.assertNotIn("escape", [item["name"] for item in list_workspace(self.workspace, self.workspace)])

    def test_legal_path_with_shell_characters_is_preserved(self):
        name = "project ; $(not-a-command)"
        target = self.workspace / name
        target.mkdir()
        self.assertEqual(contained_path(name, self.workspace), target)
        self.assertEqual(list_workspace(self.workspace, self.workspace)[0]["path"], str(target))

    def test_report_refuses_overwrite_and_dangling_symlink(self):
        output = self.workspace / "report.json"
        export_report(output, {"hostname": "test"}, [])
        previous = output.read_bytes()
        with self.assertRaises(FileExistsError):
            export_report(output, {"hostname": "changed"}, [])
        self.assertEqual(output.read_bytes(), previous)
        self.assertEqual(json.loads(previous)["system"]["hostname"], "test")
        absent = self.outside / "not-created.json"
        link = self.workspace / "report-link.json"
        link.symlink_to(absent)
        with self.assertRaises(FileExistsError):
            export_report(link, {}, [])
        self.assertFalse(absent.exists())


class AdminBoundaryReview(unittest.TestCase):
    def test_gui_refuses_arbitrary_service_or_action_before_execution(self):
        with mock.patch("rai7.system.subprocess.run") as run:
            for unit, action in (("ssh; id", "start"), ("../../test", "restart"),
                                 ("ssh", "enable"), ("ssh.service", "restart")):
                with self.subTest(unit=unit, action=action), self.assertRaises(ValueError):
                    service_action(unit, action)
            run.assert_not_called()

    def test_helper_refuses_user_supplied_options_and_extra_arguments(self):
        with mock.patch("rai7.admin.subprocess.run") as run, mock.patch("rai7.admin.os.geteuid", return_value=0):
            for args in (["service", "restart", "ssh", "--now"],
                         ["service", "restart", "--root=/tmp"],
                         ["service", "daemon-reload", "ssh"],
                         ["shell", "start", "NetworkManager"]):
                with self.subTest(args=args):
                    self.assertEqual(admin.main(args), 2)
            run.assert_not_called()

    def test_helper_cannot_run_without_root_and_uses_fixed_argv_when_authorized(self):
        with mock.patch("rai7.admin.subprocess.run") as run:
            with mock.patch("rai7.admin.os.geteuid", return_value=1000):
                self.assertEqual(admin.main(["service", "restart", "NetworkManager"]), 1)
            run.assert_not_called()
            with mock.patch("rai7.admin.os.geteuid", return_value=0):
                run.return_value.returncode = 0
                self.assertEqual(admin.main(["service", "restart", "NetworkManager"]), 0)
            args, kwargs = run.call_args
            self.assertEqual(args[0], ["/usr/bin/systemctl", "restart", "NetworkManager.service"])
            self.assertNotIn("shell", kwargs)
            self.assertNotIn("PYTHONPATH", kwargs["env"])


@unittest.skipIf(os.geteuid() == 0, "The workstation deliberately refuses root test jobs")
class JobLifecycleReview(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.workspace = self.base / "workspace"
        self.workspace.mkdir()
        self.state = self.base / "state"
        self.manager = JobManager(self.workspace, self.state)

    def project(self, name, test_source):
        target = self.workspace / name
        tests = target / "tests"
        tests.mkdir(parents=True)
        (tests / "test_project.py").write_text(test_source, encoding="utf-8")
        return target

    def wait_done(self, job, deadline=8):
        stop = time.monotonic() + deadline
        while time.monotonic() < stop:
            state = next((item for item in self.manager.list() if item["id"] == job["id"]), None)
            if state is not None and state["status"] not in ACTIVE:
                # The final status is atomically written just before lock release.
                for child in list(self.manager._children):
                    child.wait(timeout=3)
                return state
            time.sleep(0.05)
        self.manager.cancel(job["id"])
        self.fail(f"Job {job['id']} did not terminate within {deadline} seconds")

    def test_two_managers_share_one_execution_lock_and_cancel(self):
        self.project("slow", "import time, unittest\nclass TestSlow(unittest.TestCase):\n def test_wait(self): time.sleep(30)\n")
        job = self.manager.start("python-tests", "slow", timeout=30)
        competing = JobManager(self.workspace, self.state)
        try:
            with self.assertRaises(RuntimeError):
                competing.start("python-tests", "slow", timeout=30)
        finally:
            self.manager.cancel(job["id"])
        self.assertEqual(self.wait_done(job)["status"], "cancelled")
        self.assertFalse((self.state / (job["id"] + ".cancel")).exists())

    def test_timeout_terminates_descendants_that_hold_the_log_pipe_open(self):
        project = self.project("descendant", "import pathlib, subprocess, sys, time, unittest\nclass TestSlow(unittest.TestCase):\n def test_child(self):\n  p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n  pathlib.Path('descendant.pid').write_text(str(p.pid))\n  time.sleep(30)\n")
        job = self.manager.start("python-tests", "descendant", timeout=1)
        result = self.wait_done(job)
        self.assertEqual(result["status"], "timed_out")
        pidfile = project / "descendant.pid"
        self.assertTrue(pidfile.exists(), "Fixture must have actually created the descendant")
        stat = Path(f"/proc/{pidfile.read_text()}/stat")
        if stat.exists():
            status = stat.read_text().rsplit(") ", 1)[1].split()[0]
            self.assertEqual(status, "Z", "Timed-out descendant is still executing")

    def test_an_empty_suite_cannot_appear_as_a_passing_test_run(self):
        self.project("empty", "# no tests here\n")
        job = self.manager.start("python-tests", "empty", timeout=5)
        result = self.wait_done(job)
        self.assertEqual(result["status"], "failed")
        self.assertIn("Keine Python-Tests", self.manager.read_log(job["id"]))

    def test_build_directory_symlink_cannot_escape_workspace(self):
        project = self.workspace / "cmake"
        project.mkdir()
        (project / "CMakeLists.txt").write_text("cmake_minimum_required(VERSION 3.20)\nproject(Test)\n", encoding="utf-8")
        outside = self.base / "outside-build"
        outside.mkdir()
        (project / "build").symlink_to(outside, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.manager.start("cmake-configure", "cmake")

    def test_passive_doctor_cannot_import_a_project_shadow_package(self):
        package = self.workspace / "shadow" / "rai7"
        package.mkdir(parents=True)
        (package / "__init__.py").write_text("", encoding="utf-8")
        (package / "cli.py").write_text("print('SHADOWED_PASSIVE_SYSTEMCHECK')\n", encoding="utf-8")
        job = self.manager.start("doctor", "shadow", timeout=10)
        self.wait_done(job, deadline=12)
        output = self.manager.read_log(job["id"])
        self.assertNotIn("SHADOWED_PASSIVE_SYSTEMCHECK", output)
        self.assertIn('"automatic_gpu_tests": false', output)

    def test_output_budget_remains_terminal_reason_during_late_cancel(self):
        # Ignore TERM long enough to submit cancellation after the output budget
        # fires, then let the supervisor's bounded KILL escalation finish the job.
        self.project("noisy", "import os, signal, time, unittest\n"
                     "class TestOutput(unittest.TestCase):\n"
                     " def test_output(self):\n"
                     "  signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                     "  for _ in range(144): os.write(1, b'x' * 65536)\n"
                     "  time.sleep(30)\n")
        job = self.manager.start("python-tests", "noisy", timeout=10)
        logfile = self.state / (job["id"] + ".log")
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            # Every concurrent metadata read must remain valid JSON.
            current = next(item for item in self.manager.list() if item["id"] == job["id"])
            if logfile.exists() and logfile.stat().st_size == MAX_LOG_BYTES:
                break
            if current["status"] not in ACTIVE:
                break
            time.sleep(0.01)
        try:
            self.assertEqual(logfile.stat().st_size, 8 * 1024 * 1024)
            self.assertEqual(current["status"], "running", "The race must be exercised before supervisor completion")
            self.assertTrue(self.manager.cancel(job["id"]))
        finally:
            if not logfile.exists() or logfile.stat().st_size < MAX_LOG_BYTES:
                self.manager.cancel(job["id"])
            result = self.wait_done(job)
        self.assertEqual(result["status"], "output_limit")
        self.assertEqual(result["log_bytes"], MAX_LOG_BYTES)
        self.assertIsNotNone(result["finished_at"])
        self.assertIsNotNone(result["returncode"])
        self.assertEqual(logfile.stat().st_size, MAX_LOG_BYTES)
        self.assertFalse((self.state / (job["id"] + ".cancel")).exists())
        self.assertLessEqual(len(self.manager.read_log(job["id"], max_bytes=1024)), 1100)
        self.assertFalse(self.manager.cancel(job["id"]), "Completed jobs must remain completed")


class WebRequestBoundaryReview(unittest.TestCase):
    """Exercise real handler methods without requiring sockets in restricted CI."""

    def handler(self, *, path="/api/jobs", body=None, headers=()):
        raw = json.dumps(body if body is not None else {"recipe": "doctor"}).encode()
        handler = object.__new__(ConsoleHandler)
        handler.path = path
        handler.headers = Message()
        for key, value in headers:
            handler.headers[key] = value
        if "Content-Length" not in handler.headers:
            handler.headers["Content-Length"] = str(len(raw))
        if "Content-Type" not in handler.headers:
            handler.headers["Content-Type"] = "application/json"
        handler.rfile = io.BytesIO(raw)
        handler.server = SimpleNamespace(server_port=8787, token="test-token", jobs=mock.Mock(), app_lock=threading.Lock())
        handler.responses = []
        handler._send = lambda code, data, *args: handler.responses.append((code, data))
        return handler

    def test_cross_origin_and_rebound_host_never_reach_a_mutation(self):
        for host, origin in (("evil.example:8787", None),
                             ("127.0.0.1:8787", "https://evil.example"),
                             ("localhost:8787.evil.example", None),
                             ("localhost:8787", "null")):
            with self.subTest(host=host, origin=origin):
                headers = [("Host", host), ("Authorization", "Bearer test-token")]
                if origin is not None:
                    headers.append(("Origin", origin))
                handler = self.handler(headers=headers)
                handler.do_POST()
                self.assertEqual(handler.responses[0][0], 403)
                handler.server.jobs.start.assert_not_called()

    def test_api_always_needs_exact_bearer_and_unambiguous_headers(self):
        cases = [([("Host", "127.0.0.1:8787")], 401),
                 ([("Host", "127.0.0.1:8787"), ("Authorization", "Bearer wrong")], 401),
                 ([("Host", "127.0.0.1:8787"), ("Host", "localhost:8787"),
                   ("Authorization", "Bearer test-token")], 400),
                 ([("Host", "127.0.0.1:8787"), ("Authorization", "Bearer test-token"),
                   ("Authorization", "Bearer test-token")], 401)]
        for headers, status in cases:
            with self.subTest(headers=headers):
                handler = self.handler(headers=headers)
                handler.do_POST()
                self.assertEqual(handler.responses[0][0], status)
                handler.server.jobs.start.assert_not_called()

    def test_smuggled_or_oversized_bodies_are_rejected_before_backend(self):
        basic = [("Host", "127.0.0.1:8787"), ("Authorization", "Bearer test-token")]
        for extra, code in (([("Content-Length", "65537")], 413),
                            ([("Content-Length", "1"), ("Content-Length", "2")], 400),
                            ([("Transfer-Encoding", "chunked")], 400),
                            ([("Content-Type", "text/plain")], 400)):
            with self.subTest(extra=extra):
                handler = self.handler(headers=basic + extra)
                handler.do_POST()
                self.assertEqual(handler.responses[0][0], code)
                self.assertEqual(handler.rfile.tell(), 0)
                handler.server.jobs.start.assert_not_called()

    def test_service_action_requires_explicit_boolean_confirmation(self):
        headers = [("Host", "127.0.0.1:8787"), ("Authorization", "Bearer test-token")]
        for confirm in (None, False, "true", 1):
            with self.subTest(confirm=confirm), mock.patch("rai7.web.service_action") as action:
                handler = self.handler(path="/api/service", headers=headers,
                                       body={"unit": "ssh", "action": "restart", "confirm": confirm})
                handler.do_POST()
                self.assertEqual(handler.responses[0][0], 400)
                action.assert_not_called()

    def test_token_is_private_stable_and_refuses_symlinks_or_loose_mode(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "token-state"
            first = access_token(root)
            token_file = root / "web-token"
            self.assertEqual(first, access_token(root))
            self.assertEqual(token_file.stat().st_mode & 0o777, 0o600)
            token_file.chmod(0o644)
            with self.assertRaises(PermissionError):
                access_token(root)
            token_file.unlink()
            target = Path(temporary) / "foreign-token"
            target.write_text(first, encoding="ascii")
            token_file.symlink_to(target)
            with self.assertRaises(OSError):
                access_token(root)

    def test_simultaneous_first_token_reads_get_one_complete_token(self):
        def delayed_token(_size):
            time.sleep(0.03)
            return "a" * 64

        with tempfile.TemporaryDirectory() as temporary, \
             mock.patch("rai7.web.secrets.token_urlsafe", side_effect=delayed_token):
            root = Path(temporary) / "state"
            with ThreadPoolExecutor(max_workers=8) as pool:
                results = list(pool.map(lambda _index: access_token(root), range(8)))
            self.assertEqual(set(results), {"a" * 64})

    def test_fifo_token_cannot_hang_a_startup_or_token_request(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "state"
            root.mkdir()
            os.mkfifo(root / "web-token", mode=0o600)
            code = ("import pathlib, sys\nfrom rai7.web import access_token\n"
                    "try: access_token(pathlib.Path(sys.argv[1]))\n"
                    "except PermissionError: sys.exit(0)\n"
                    "sys.exit(1)\n")
            result = subprocess.run([sys.executable, "-c", code, str(root)],
                                    capture_output=True, timeout=3, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)


class RealHttpBoundaryReview(unittest.TestCase):
    """CI integration with real HTTP; socket-restricted sandboxes skip explicitly."""

    @classmethod
    def setUpClass(cls):
        try:
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", 0))
        except OSError as exc:
            raise unittest.SkipTest(f"Local sockets unavailable: {exc}")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.workspace = self.base / "workspace"
        self.workspace.mkdir()
        (self.workspace / "hello.txt").write_text("hello rAi7", encoding="utf-8")
        self.server = ConsoleServer(("127.0.0.1", 0), self.workspace, "test-token", self.base / "jobs")
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_server)

    def stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)

    def request(self, path, *, token=None, origin=None):
        headers = {}
        if token:
            headers["Authorization"] = "Bearer " + token
        if origin:
            headers["Origin"] = origin
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            connection.request("GET", path, headers=headers)
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), json.loads(response.read())
        finally:
            connection.close()

    def test_real_http_requires_auth_and_rejects_cross_origin(self):
        self.assertEqual(self.request("/api/recipes")[0], 401)
        self.assertEqual(self.request("/api/recipes", token="wrong")[0], 401)
        self.assertEqual(self.request("/api/recipes", token="test-token", origin="https://evil.example")[0], 403)
        status, headers, body = self.request("/api/recipes", token="test-token")
        self.assertEqual(status, 200)
        self.assertIn("doctor", [item["id"] for item in body])
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])

    def test_real_http_file_preview_has_workspace_boundary(self):
        status, _, body = self.request("/api/file?path=hello.txt", token="test-token")
        self.assertEqual((status, body["text"]), (200, "hello rAi7"))
        outside = self.base / "secret.txt"
        outside.write_text("not exposed", encoding="utf-8")
        self.assertEqual(self.request("/api/file?path=../secret.txt", token="test-token")[0], 400)
        (self.workspace / "link.txt").symlink_to(outside)
        self.assertEqual(self.request("/api/file?path=link.txt", token="test-token")[0], 400)


if __name__ == "__main__":
    unittest.main()
