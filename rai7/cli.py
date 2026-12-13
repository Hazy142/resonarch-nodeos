"""Headless counterpart of the rAi7 console, using exactly the same backend."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import sys
import time

from . import PRODUCT, __version__
from .jobs import ACTIVE, JobManager
from .system import SystemMonitor, export_report, format_bytes, list_services, read_journal


def doctor(workspace: Path) -> dict:
    commands = ("git", "gcc", "g++", "make", "cmake", "ninja", "python3", "ssh", "curl")
    tools = {name: shutil.which(name) for name in commands}
    return {"product": PRODUCT, "version": __version__,
            "workspace": str(workspace), "workspace_writable": os.access(workspace, os.W_OK),
            "tools": tools, "missing_tools": [name for name, path in tools.items() if not path],
            "system": SystemMonitor(workspace).sample(), "automatic_gpu_tests": False}


def print_json(data) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="rai7", description=PRODUCT)
    parser.add_argument("--version", action="version", version=f"{PRODUCT} {__version__}")
    parser.add_argument("--workspace", type=Path, default=Path.home() / "workspace")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("status", "doctor", "services", "jobs"):
        item = sub.add_parser(name)
        item.add_argument("--json", action="store_true")
    sub.add_parser("recipes")
    logs = sub.add_parser("logs")
    logs.add_argument("--unit", choices=["ssh", "NetworkManager", "systemd-timesyncd"])
    logs.add_argument("--lines", type=int, default=100)
    run = sub.add_parser("run")
    run.add_argument("recipe", choices=[r["id"] for r in JobManager.recipes()])
    run.add_argument("--project", default=".")
    run.add_argument("--timeout", type=int, default=300)
    run.add_argument("--wait", action="store_true")
    cancel = sub.add_parser("cancel")
    cancel.add_argument("job_id")
    log = sub.add_parser("job-log")
    log.add_argument("job_id")
    report = sub.add_parser("report")
    report.add_argument("destination", type=Path)
    sub.add_parser("gui")
    sub.add_parser("access-token", help="Privaten Zugriffsschlüssel für den Browser anzeigen (auch über SSH).")
    args = parser.parse_args(argv)
    workspace = args.workspace.expanduser().resolve()
    try:
        workspace.mkdir(parents=True, exist_ok=True)
        if args.command == "access-token":
            from .web import access_token
            print(access_token())
            return 0
        if args.command == "gui":
            from .gui import main as gui_main
            return gui_main(["--workspace", str(workspace)]) or 0
        if args.command == "status":
            monitor = SystemMonitor(workspace)
            monitor.sample()
            time.sleep(0.15)
            snapshot = monitor.sample()
            if args.json:
                print_json(snapshot)
            else:
                print(f"{PRODUCT} {__version__} · {snapshot['hostname']}")
                print(f"{snapshot['os_name']} · Kernel {snapshot['kernel']}")
                print(f"CPU: {snapshot['cpu']['model']} · {snapshot['cpu']['percent']} %")
                print(f"RAM: {format_bytes(snapshot['memory']['used_bytes'])} / {format_bytes(snapshot['memory']['total_bytes'])}")
                print(f"Arbeitsverzeichnis: {workspace} · {format_bytes(snapshot['storage']['free_bytes'])} frei")
                for interface in snapshot["network"]:
                    print(f"Netz: {interface['name']} · {interface['state']} · {interface['address'] or 'keine IPv4'}")
                print(f"GPU: {snapshot['gpu']['compute_status']}")
            return 0
        if args.command == "doctor":
            result = doctor(workspace)
            if args.json:
                print_json(result)
            else:
                print(f"{PRODUCT} · Systemcheck")
                for name, path in result["tools"].items():
                    print(f"{'OK' if path else 'FEHLT':5} {name:10} {path or 'nicht installiert'}")
                print(f"Arbeitsverzeichnis schreibbar: {result['workspace_writable']}")
                print("GPU-Ausführung: nicht gestartet")
            return 1 if result["missing_tools"] or not result["workspace_writable"] else 0
        if args.command == "services":
            services = list_services()
            if args.json:
                print_json(services)
            else:
                for service in services:
                    print(f"{service['unit']:24} {service['state']:12} {service['label']}")
            return 0
        if args.command == "logs":
            print(read_journal(args.unit, args.lines))
            return 0
        if args.command == "recipes":
            print_json(JobManager.recipes())
            return 0
        manager = JobManager(workspace)
        if args.command == "jobs":
            if args.json:
                print_json(manager.list())
            else:
                for job in manager.list():
                    print(f"{job['id']}  {job['status']:12}  {job['label']}  {job['project']}")
            return 0
        if args.command == "cancel":
            print("Abbruch angefordert." if manager.cancel(args.job_id) else "Testlauf bereits beendet.")
            return 0
        if args.command == "job-log":
            print(manager.read_log(args.job_id))
            return 0
        if args.command == "report":
            print(export_report(args.destination, SystemMonitor(workspace).sample(), manager.list()))
            return 0
        if args.command == "run":
            job = manager.start(args.recipe, args.project, args.timeout)
            print(job["id"], flush=True)
            if not args.wait:
                return 0
            try:
                while True:
                    current = next((entry for entry in manager.list() if entry["id"] == job["id"]), None)
                    if current and current["status"] not in ACTIVE:
                        print(manager.read_log(job["id"]))
                        print(f"Status: {current['status']} · Exitcode: {current['returncode']}")
                        return 0 if current["status"] == "passed" else 1
                    time.sleep(0.2)
            except KeyboardInterrupt:
                manager.cancel(job["id"])
                print("\nAbbruch angefordert.", file=sys.stderr)
                return 130
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"rAi7: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
