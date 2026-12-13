"""Passive Linux telemetry and explicit, unprivileged workstation operations.

No device probing, mounting, CUDA initialization or background test execution is
performed here. Missing information is represented as unavailable, never as zero.
"""
from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path
import platform
import shutil
import socket
import subprocess
import tempfile
import threading
import time

from . import PRODUCT, __version__

SERVICES = {
    "ssh": "SSH · Schlüsselzugang",
    "NetworkManager": "Netzwerk",
    "systemd-timesyncd": "Zeitsynchronisation",
}


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def read_text(path: Path, limit: int = 1024 * 1024) -> str:
    try:
        with path.open("r", encoding="utf-8", errors="replace") as stream:
            return stream.read(limit)
    except (OSError, ValueError):
        return ""


def run_readonly(argv: list[str], timeout: float = 2) -> str:
    try:
        result = subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                                check=False, env={**os.environ, "LC_ALL": "C"})
        return result.stdout.strip() if result.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def format_bytes(value: int | float | None) -> str:
    if value is None:
        return "nicht verfügbar"
    size = float(value)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(size) < 1024 or unit == "TiB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{size:.0f} B"
        size /= 1024
    return "nicht verfügbar"


def contained_path(path: Path | str, root: Path | str, *, must_exist: bool = True) -> Path:
    base = Path(root).expanduser().resolve(strict=True)
    candidate = Path(path).expanduser()
    if not candidate.is_absolute():
        candidate = base / candidate
    candidate = candidate.resolve(strict=must_exist)
    if not candidate.is_relative_to(base):
        raise ValueError("Pfad liegt außerhalb des Arbeitsverzeichnisses.")
    return candidate


def list_workspace(path: Path, root: Path) -> list[dict]:
    directory = contained_path(path, root)
    if not directory.is_dir():
        raise ValueError("Kein Verzeichnis.")
    entries = []
    for item in directory.iterdir():
        # A symlink may be shown only when its destination stays in the workspace.
        try:
            resolved = contained_path(item, root)
            info = resolved.stat()
        except (OSError, ValueError, RuntimeError):
            continue
        entries.append({"name": item.name, "path": str(resolved),
                        "is_dir": resolved.is_dir(), "size": info.st_size,
                        "modified": dt.datetime.fromtimestamp(info.st_mtime).isoformat(timespec="seconds")})
        if len(entries) >= 5000:
            break
    return sorted(entries, key=lambda x: (not x["is_dir"], x["name"].casefold()))


def open_terminal(cwd: Path) -> subprocess.Popen:
    directory = Path(cwd).expanduser().resolve(strict=True)
    if not directory.is_dir():
        raise ValueError("Kein Arbeitsverzeichnis.")
    terminal = shutil.which("x-terminal-emulator") or shutil.which("xterm")
    if not terminal:
        raise RuntimeError("Kein Terminal installiert. Auf rAi7 ist xterm enthalten.")
    return subprocess.Popen([terminal], cwd=directory, start_new_session=True,
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)


def open_network_settings() -> subprocess.Popen:
    terminal = shutil.which("x-terminal-emulator") or shutil.which("xterm")
    nmtui = shutil.which("nmtui")
    if not terminal or not nmtui:
        raise RuntimeError("Netzwerkverwaltung benötigt xterm und NetworkManager/nmtui.")
    # nmtui owns credential entry: no Wi-Fi secrets in our arguments or logs.
    return subprocess.Popen([terminal, "-e", nmtui], start_new_session=True,
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)


def network_status() -> dict:
    services = {item["unit"]: item["state"] for item in list_services()}
    ssh = services.get("ssh", "unavailable")
    web_state = run_readonly(["systemctl", "is-active", "rai7-web.service"])
    return {"interfaces": SystemMonitor().sample()["network"],
            "wifi_enabled": run_readonly(["nmcli", "radio", "wifi"]) or "unavailable",
            "hostname": socket.gethostname(),
            "ssh_enabled": None if ssh == "unavailable" else ssh == "active",
            "console_enabled": None if not web_state else web_state == "active",
            "console_url": "http://127.0.0.1:8787",
            "remote_hint": "SSH-Schlüssel einrichten; ssh -N -L 8787:127.0.0.1:8787 rai7@rai7.local; Browser http://127.0.0.1:8787"}


def list_services() -> list[dict]:
    result = []
    for unit, label in SERVICES.items():
        raw = run_readonly(["systemctl", "show", f"{unit}.service", "--no-pager",
                             "--property=LoadState,ActiveState,SubState"])
        data = dict(line.split("=", 1) for line in raw.splitlines() if "=" in line)
        result.append({"unit": unit, "label": label,
                       "state": data.get("ActiveState", "unavailable"),
                       "substate": data.get("SubState", "unavailable"),
                       "load_state": data.get("LoadState", "unavailable")})
    return result


def service_action(unit: str, action: str) -> tuple[bool, str]:
    if unit not in SERVICES or action not in {"start", "stop", "restart"}:
        raise ValueError("Unbekannte Dienstaktion.")
    helper = Path("/usr/local/sbin/rai7-admin")
    if not helper.is_file():
        return False, "Dienststeuerung ist nur im rAi7-System eingerichtet."
    try:
        proc = subprocess.run(["sudo", "-n", str(helper), "service", action, unit],
                              capture_output=True, text=True, timeout=20, check=False)
        return proc.returncode == 0, (proc.stdout or proc.stderr or "Aktion abgeschlossen.").strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)


def read_journal(unit: str | None = None, lines: int = 150) -> str:
    if unit and unit not in SERVICES:
        raise ValueError("Unbekannter Dienst.")
    argv = ["journalctl", "--no-pager", "-b", "-n", str(max(1, min(int(lines), 500))),
            "--output=short-iso"]
    if unit:
        argv.extend(["-u", f"{unit}.service"])
    output = run_readonly(argv, timeout=4)
    return output or "Keine lesbaren Journal-Einträge. systemd oder die Leseberechtigung fehlt."


def atomic_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".rai7-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def export_report(destination: Path, snapshot: dict, jobs: list) -> Path:
    destination = Path(destination).expanduser().absolute()
    if destination.exists():
        raise FileExistsError("Eine vorhandene Datei wird nicht überschrieben.")
    report = {"schema": "resonarch.rai7.report.v1", "product": PRODUCT,
              "version": __version__, "exported_at": now(),
              "system": snapshot, "jobs": jobs,
              "scope": "Passive system data and local job results; no GPU benchmark or hardware certification."}
    # O_EXCL also protects a user-selected symlink or a concurrent export.
    with destination.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")
    return destination


class SystemMonitor:
    def __init__(self, workspace: Path | None = None, *, proc: Path = Path("/proc"),
                 sys: Path = Path("/sys")):
        self.workspace = Path(workspace or Path.home() / "workspace").expanduser().resolve()
        self.proc, self.sys = Path(proc), Path(sys)
        self._previous_cpu: tuple[int, int] | None = None
        self._lock = threading.Lock()
        self._gpu_cache: tuple[float, list[str]] = (0, [])

    def _cpu(self) -> dict:
        info = read_text(self.proc / "cpuinfo")
        model = next((line.split(":", 1)[1].strip() for line in info.splitlines()
                      if line.startswith("model name") and ":" in line), platform.machine())
        percent = None
        row = read_text(self.proc / "stat").splitlines()
        if row and row[0].startswith("cpu "):
            try:
                # guest and guest_nice are already included in user/nice.
                values = [int(x) for x in row[0].split()[1:9]]
                total = sum(values)
                idle = values[3] + (values[4] if len(values) > 4 else 0)
                if self._previous_cpu and total > self._previous_cpu[0]:
                    delta = total - self._previous_cpu[0]
                    percent = round(max(0, min(100, 100 * (1 - (idle - self._previous_cpu[1]) / delta))), 1)
                self._previous_cpu = (total, idle)
            except (ValueError, IndexError):
                pass
        try:
            load = [float(x) for x in read_text(self.proc / "loadavg").split()[:3]]
        except ValueError:
            load = []
        return {"model": model, "count": os.cpu_count() or 1, "percent": percent, "load": load}

    def _memory(self) -> dict:
        data = {}
        for line in read_text(self.proc / "meminfo").splitlines():
            try:
                key, value = line.split(":", 1)
                data[key] = int(value.strip().split()[0]) * 1024
            except (ValueError, IndexError):
                continue
        total, available = data.get("MemTotal"), data.get("MemAvailable")
        used = total - available if total is not None and available is not None else None
        return {"total_bytes": total, "available_bytes": available, "used_bytes": used,
                "percent": round(100 * used / total, 1) if total and used is not None else None}

    def _network(self) -> list[dict]:
        try:
            addresses = json.loads(run_readonly(["ip", "-j", "address", "show"]) or "[]")
        except (ValueError, TypeError):
            addresses = []
        address_map = {entry.get("ifname"): ", ".join(
            str(a.get("local", "")) for a in entry.get("addr_info", []) if a.get("family") == "inet")
                       for entry in addresses if isinstance(entry, dict)}
        result = []
        for device in sorted((self.sys / "class/net").glob("*")):
            if device.name == "lo":
                continue
            def number(name: str) -> int | None:
                try:
                    value = int(read_text(device / name).strip())
                    return value if value >= 0 else None
                except ValueError:
                    return None
            result.append({"name": device.name, "address": address_map.get(device.name, ""),
                           "state": read_text(device / "operstate").strip() or "unknown",
                           "speed_mbps": number("speed"), "rx_bytes": number("statistics/rx_bytes"),
                           "tx_bytes": number("statistics/tx_bytes"),
                           "kind": "WLAN" if (device / "wireless").exists() else "Ethernet / virtuell",
                           "wifi": (device / "wireless").exists(),
                           "ssid": run_readonly(["nmcli", "-g", "GENERAL.CONNECTION", "device", "show", device.name])
                           if (device / "wireless").exists() else ""})
        return result

    def _gpu(self) -> dict:
        timestamp, devices = self._gpu_cache
        if time.monotonic() - timestamp > 30 or not timestamp:
            # PCI inventory only: no nvidia-smi, OpenGL context or CUDA probe.
            devices = []
            for path in sorted((self.sys / "bus/pci/devices").glob("*")):
                pci_class = read_text(path / "class").strip()
                if pci_class.startswith("0x03"):
                    vendor = read_text(path / "vendor").strip()
                    chip = read_text(path / "device").strip()
                    driver = (path / "driver").resolve().name if (path / "driver").exists() else "kein Treiber"
                    devices.append(f"{path.name} · {vendor}:{chip.removeprefix('0x')} · {driver}")
            self._gpu_cache = (time.monotonic(), devices)
        return {"devices": devices, "compute_status": "Nicht geprüft · GPU-Tests nur nach eigener Freigabe",
                "automatic_tests": False}

    def sample(self) -> dict:
        with self._lock:
            try:
                uptime = float(read_text(self.proc / "uptime").split()[0])
            except (ValueError, IndexError):
                uptime = 0
            disk_path = self.workspace
            while not disk_path.exists() and disk_path != disk_path.parent:
                disk_path = disk_path.parent
            try:
                disk = shutil.disk_usage(disk_path)
                storage = {"path": str(self.workspace), "total_bytes": disk.total,
                           "used_bytes": disk.used, "free_bytes": disk.free,
                           "percent": round(100 * disk.used / disk.total, 1) if disk.total else None}
            except OSError:
                storage = {"path": str(self.workspace), "total_bytes": None,
                           "used_bytes": None, "free_bytes": None, "percent": None}
            try:
                os_name = platform.freedesktop_os_release().get("PRETTY_NAME", "Linux")
            except OSError:
                os_name = platform.system()
            mounts = read_text(self.proc / "self/mountinfo")
            persistence = any("/run/live/persistence/" in line or " /live/persistence/" in line
                              for line in mounts.splitlines())
            return {"schema": "resonarch.rai7.system.v1", "sampled_at": now(),
                    "hostname": socket.gethostname(), "os_name": os_name, "kernel": platform.release(),
                    "uptime_seconds": int(uptime), "cpu": self._cpu(), "memory": self._memory(),
                    "storage": storage, "network": self._network(), "gpu": self._gpu(),
                    "boot": {"mode": "UEFI" if (self.sys / "firmware/efi").is_dir() else "BIOS / virtualisiert",
                             "live": Path("/run/live/medium").exists(), "persistence": persistence}}
