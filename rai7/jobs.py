"""One bounded, explicitly started test job per Unix user.

Each job has a separate supervisor so CLI and GUI share a persistent history.
This is a convenience runner for trusted local projects, not a security sandbox.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import selectors
import signal
import subprocess
import sys
import time
import uuid

from .system import atomic_json, contained_path, now, read_text

RECIPES = (
    {"id": "doctor", "label": "Systemcheck", "description": "Werkzeuge, Arbeitsverzeichnis und passive Systemdaten prüfen."},
    {"id": "python-tests", "label": "Python-Tests", "description": "unittest discovery in tests/; führt den Code dieses Projekts aus."},
    {"id": "cmake-configure", "label": "CMake vorbereiten", "description": "CMake mit Ninja nach build/rai7 konfigurieren."},
    {"id": "cmake-build", "label": "C/C++ bauen", "description": "Den vorbereiteten Build mit höchstens zwei parallelen Prozessen bauen."},
    {"id": "ctest", "label": "CTest ausführen", "description": "Tests aus build/rai7 mit Ausgabe bei Fehlern ausführen."},
)
ACTIVE = {"queued", "running"}
TERMINAL = {"passed", "failed", "cancelled", "timed_out", "output_limit", "interrupted"}
JOB_ID = re.compile(r"^[0-9]{8}T[0-9]{6}-[a-f0-9]{12}$")
MAX_LOG_BYTES = 8 * 1024 * 1024
MAX_HISTORY = 100


def _process_start(pid: int) -> str:
    # /proc/PID/stat field 22 (starttime); comm can contain spaces and parentheses.
    content = read_text(Path(f"/proc/{pid}/stat"), 8192)
    try:
        return content.rsplit(") ", 1)[1].split()[19]
    except (IndexError, ValueError):
        return ""


def _argv(recipe: str, project: Path, workspace: Path) -> list[str]:
    build = contained_path(project / "build/rai7", workspace, must_exist=False)
    if recipe == "doctor":
        return [sys.executable, "-P", "-m", "rai7.cli", "--workspace", str(workspace), "doctor", "--json"]
    if recipe == "python-tests":
        tests = contained_path(project / "tests", workspace)
        if not tests.is_dir():
            raise ValueError("Das Projekt benötigt ein tests/-Verzeichnis.")
        return [sys.executable, "-P", "-m", "rai7.test_runner", str(tests)]
    if recipe == "cmake-configure":
        cmake = contained_path(project / "CMakeLists.txt", workspace)
        if not cmake.is_file():
            raise ValueError("CMakeLists.txt fehlt.")
        return ["cmake", "-S", str(project), "-B", str(build), "-G", "Ninja", "-DCMAKE_BUILD_TYPE=Debug"]
    if recipe == "cmake-build":
        if not build.is_dir():
            raise ValueError("Zuerst CMake vorbereiten.")
        return ["cmake", "--build", str(build), "--parallel", "2"]
    if recipe == "ctest":
        if not build.is_dir():
            raise ValueError("Zuerst CMake vorbereiten und bauen.")
        return ["ctest", "--test-dir", str(build), "--output-on-failure", "--no-tests=error", "--parallel", "2"]
    raise ValueError("Unbekanntes Testrezept.")


class JobManager:
    def __init__(self, workspace: Path, state_dir: Path | None = None):
        self.workspace = Path(workspace).expanduser().resolve()
        self.workspace.mkdir(parents=True, exist_ok=True)
        root = Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local/state")))
        self.state_dir = Path(state_dir or root / "rai7/jobs").expanduser().resolve()
        self.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self.state_dir.stat().st_uid != os.getuid():
            raise PermissionError("Testverzeichnis gehört einem anderen Benutzer.")
        self.state_dir.chmod(0o700)
        self._children: list[subprocess.Popen] = []

    @staticmethod
    def recipes() -> list[dict]:
        return [dict(recipe) for recipe in RECIPES]

    def _path(self, job_id: str) -> Path:
        if not JOB_ID.fullmatch(job_id):
            raise ValueError("Ungültige Testlauf-ID.")
        return self.state_dir / f"{job_id}.json"

    def _read(self, job_id: str) -> dict:
        path = self._path(job_id)
        if path.is_symlink():
            raise ValueError("Verlinkte Testmetadaten sind nicht erlaubt.")
        data = json.loads(read_text(path, 65536))
        if data.get("id") != job_id:
            raise ValueError("Inkonsistente Testlauf-ID.")
        return data

    def list(self) -> list[dict]:
        self._children = [child for child in self._children if child.poll() is None]
        jobs = []
        for path in sorted(self.state_dir.glob("*.json"), reverse=True)[:MAX_HISTORY]:
            try:
                data = self._read(path.stem)
            except (OSError, ValueError, TypeError):
                continue
            if data.get("workspace") != str(self.workspace):
                continue
            if data.get("status") in ACTIVE:
                pid = data.get("supervisor_pid")
                started = data.get("supervisor_start")
                stale = (isinstance(pid, int) and started and _process_start(pid) != started)
                if not pid and time.time() - data.get("created_epoch", time.time()) > 10:
                    stale = True
                if stale:
                    # Report only: avoid racing a supervisor's final atomic write.
                    data = {**data, "status": "interrupted", "error": "Supervisor nicht mehr aktiv."}
            jobs.append(data)
        return jobs

    def start(self, recipe_id: str, project: str | Path = ".", timeout: int = 300) -> dict:
        if os.geteuid() == 0:
            raise PermissionError("Testläufe werden nicht als root gestartet.")
        if isinstance(timeout, bool) or not isinstance(timeout, int) or not 1 <= timeout <= 3600:
            raise ValueError("Zeitlimit muss zwischen 1 und 3600 Sekunden liegen.")
        recipes = {recipe["id"]: recipe for recipe in RECIPES}
        if recipe_id not in recipes:
            raise ValueError("Unbekanntes Testrezept.")
        directory = contained_path(project, self.workspace)
        if not directory.is_dir():
            raise ValueError("Projekt ist kein Verzeichnis.")
        argv = _argv(recipe_id, directory, self.workspace)
        lock_path = self.state_dir / "execution.lock"
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise RuntimeError("Ein Testlauf ist bereits aktiv. Erst beenden oder abbrechen.") from exc
            job_id = time.strftime("%Y%m%dT%H%M%S", time.gmtime()) + "-" + uuid.uuid4().hex[:12]
            path = self._path(job_id)
            job = {"schema": "resonarch.rai7.job.v1", "id": job_id, "recipe": recipe_id,
                   "label": recipes[recipe_id]["label"], "status": "queued", "project": str(directory),
                   "workspace": str(self.workspace), "argv": argv, "timeout": timeout,
                   "started_at": now(), "created_epoch": time.time(), "finished_at": None,
                   "returncode": None, "log_path": str(self.state_dir / f"{job_id}.log"),
                   "supervisor_pid": None, "supervisor_start": None,
                   "max_log_bytes": MAX_LOG_BYTES, "automatic_gpu_tests": False}
            atomic_json(path, job)
            env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1]), "PYTHONSAFEPATH": "1"}
            try:
                child = subprocess.Popen([sys.executable, "-P", "-m", "rai7.jobs", "--worker", str(path),
                                          "--lock-fd", str(fd)], pass_fds=(fd,), env=env,
                                         cwd=Path(__file__).resolve().parents[1], start_new_session=True,
                                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL)
            except OSError as exc:
                job.update(status="failed", error=str(exc), finished_at=now())
                atomic_json(path, job)
                raise
            self._children.append(child)
            return job
        finally:
            # The worker inherited this same open-file description and keeps the
            # flock until it exits. Do NOT explicitly unlock it in the parent.
            os.close(fd)

    def cancel(self, job_id: str) -> bool:
        data = self._read(job_id)
        if data.get("workspace") != str(self.workspace):
            raise ValueError("Testlauf gehört zu einem anderen Arbeitsverzeichnis.")
        if data.get("status") not in ACTIVE:
            return False
        marker = self.state_dir / f"{job_id}.cancel"
        fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        return True

    def read_log(self, job_id: str, max_bytes: int = 65536) -> str:
        data = self._read(job_id)
        if data.get("workspace") != str(self.workspace):
            raise ValueError("Testlauf gehört zu einem anderen Arbeitsverzeichnis.")
        path = self.state_dir / f"{job_id}.log"
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        except FileNotFoundError:
            return "Testlauf wird vorbereitet …"
        with os.fdopen(fd, "rb") as stream:
            stream.seek(0, os.SEEK_END)
            size = stream.tell()
            count = max(1, min(int(max_bytes), MAX_LOG_BYTES))
            stream.seek(max(0, size - count))
            return ("[ältere Ausgabe ausgeblendet]\n" if size > count else "") + stream.read(count).decode("utf-8", "replace")


def _signal_group(process: subprocess.Popen, sig: int) -> None:
    try:
        os.killpg(process.pid, sig)
    except ProcessLookupError:
        pass


def _supervise(path: Path, lock_fd: int) -> int:
    # Worker receives only a parent-created metadata file and an inherited lock.
    os.fstat(lock_fd)
    job = json.loads(path.read_text(encoding="utf-8"))
    if not JOB_ID.fullmatch(job["id"]) or path.name != job["id"] + ".json":
        return 2
    workspace = Path(job["workspace"]).resolve(strict=True)
    project = contained_path(job["project"], workspace)
    cancel = path.with_suffix(".cancel")
    log_path = path.with_suffix(".log")
    process = None
    status = "failed"
    returncode = None
    interrupted = False

    def on_signal(_signum, _frame):
        nonlocal interrupted
        interrupted = True

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    job.update(status="running", supervisor_pid=os.getpid(), supervisor_start=_process_start(os.getpid()))
    atomic_json(path, job)
    try:
        argv = _argv(job["recipe"], project, workspace)
        fd = os.open(log_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb", buffering=0) as log:
            header = (f"rAi7 · {job['label']}\nProjekt: {project}\nStart: {job['started_at']}\n"
                      f"Zeitlimit: {job['timeout']} s · maximal 8 MiB Ausgabe\n\n").encode()
            log.write(header)
            size = len(header)
            env = {**os.environ, "PYTHONUNBUFFERED": "1", "CMAKE_BUILD_PARALLEL_LEVEL": "2",
                   "OMP_NUM_THREADS": "2", "CUDA_VISIBLE_DEVICES": "", "HIP_VISIBLE_DEVICES": "",
                   "ROCR_VISIBLE_DEVICES": "", "NVIDIA_VISIBLE_DEVICES": "void"}
            process = subprocess.Popen(argv, cwd=project, env=env, stdin=subprocess.DEVNULL,
                                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                       start_new_session=True, close_fds=True)
            job["child_pid"] = process.pid
            atomic_json(path, job)
            started = time.monotonic()
            stop_at = None
            leader_done_at = None
            pipe_closed = False
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                while True:
                    instant = time.monotonic()
                    if stop_at is None:
                        if cancel.exists() or interrupted:
                            status, stop_at = "cancelled", instant
                        elif instant - started >= job["timeout"]:
                            status, stop_at = "timed_out", instant
                        if stop_at is not None:
                            _signal_group(process, signal.SIGTERM)
                    if stop_at is not None and instant - stop_at >= 1:
                        _signal_group(process, signal.SIGKILL)
                    for key, _ in selector.select(0.1):
                        block = os.read(key.fileobj.fileno(), 16384)
                        if not block:
                            selector.unregister(key.fileobj)
                            pipe_closed = True
                            continue
                        remaining = MAX_LOG_BYTES - size
                        if remaining:
                            chunk = block[:remaining]
                            log.write(chunk)
                            size += len(chunk)
                        if len(block) > remaining and stop_at is None:
                            status, stop_at = "output_limit", time.monotonic()
                            _signal_group(process, signal.SIGTERM)
                    returncode = process.poll()
                    if returncode is not None and leader_done_at is None:
                        leader_done_at = instant
                        # Clean up descendants even when the direct child exited.
                        _signal_group(process, signal.SIGTERM)
                    if leader_done_at is not None and instant - leader_done_at >= 1:
                        _signal_group(process, signal.SIGKILL)
                    if returncode is not None and (pipe_closed or instant - leader_done_at > 2):
                        if stop_at is None:
                            status = "passed" if returncode == 0 else "failed"
                        break
            process.wait(timeout=3)
            process.stdout.close()
            job["log_bytes"] = size
    except Exception as exc:
        job["error"] = f"{type(exc).__name__}: {exc}"
        status = "failed"
    finally:
        if process is not None:
            _signal_group(process, signal.SIGKILL)
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                pass
        job.update(status=status, returncode=returncode, finished_at=now())
        atomic_json(path, job)
        cancel.unlink(missing_ok=True)
        # Bound retained records and output to at most 100 jobs (~800 MiB worst case).
        for old in sorted(path.parent.glob("*.json"), reverse=True)[MAX_HISTORY:]:
            if JOB_ID.fullmatch(old.stem):
                for suffix in (".json", ".log", ".cancel"):
                    old.with_suffix(suffix).unlink(missing_ok=True)
        os.close(lock_fd)
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="rAi7 test supervisor (internal)")
    parser.add_argument("--worker", type=Path, required=True)
    parser.add_argument("--lock-fd", type=int, required=True)
    args = parser.parse_args()
    raise SystemExit(_supervise(args.worker, args.lock_fd))
