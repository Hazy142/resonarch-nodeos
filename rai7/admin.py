#!/usr/bin/env python3
"""Small root-owned service helper. The GUI itself never runs as root.

Installed through a fixed `python3 -I` wrapper; no user-controlled module path,
commands, unit names, environment options, or shell expressions are accepted.
"""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

UNITS = {"ssh", "NetworkManager", "systemd-timesyncd"}
ACTIONS = {"start", "stop", "restart"}


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 3 or args[0] != "service" or args[1] not in ACTIONS or args[2] not in UNITS:
        print("Erlaubt: rai7-admin service {start|stop|restart} {ssh|NetworkManager|systemd-timesyncd}", file=sys.stderr)
        return 2
    if os.geteuid() != 0:
        print("Dieser Helfer benötigt die installierte sudo-Regel.", file=sys.stderr)
        return 1
    _, action, unit = args
    if unit == "ssh" and action in {"start", "restart"}:
        keyfile = Path("/etc/rai7/authorized_keys")
        if not keyfile.is_file() or keyfile.stat().st_size == 0:
            print("SSH bleibt geschlossen: kein individueller öffentlicher Schlüssel eingerichtet.", file=sys.stderr)
            return 1
    try:
        result = subprocess.run(["/usr/bin/systemctl", action, f"{unit}.service"],
                                timeout=15, check=False,
                                env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8"})
        return result.returncode
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
