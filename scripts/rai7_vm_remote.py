"""Exercise the local setup and SSH control path of a disposable rAi7 VM.

Only the caller's QEMU serial pipe, QMP socket and localhost SSH forwarding are
used. The test key and console password are ephemeral and are never reported.
QMP key codes are physical positions; the image configures a German keyboard.
Protocol reference: https://www.qemu.org/docs/master/interop/qemu-qmp-ref.html
"""
from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
import secrets
import shlex
import socket
import subprocess
import time
from typing import BinaryIO
import urllib.error
import urllib.request


def _remaining(deadline: float, maximum: float = 5) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("The VM remote-control probe exceeded its 90-second budget.")
    return min(maximum, remaining)


class _QMP:
    def __init__(self, path: Path, deadline: float):
        self.deadline = deadline
        self.connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.connection.settimeout(_remaining(deadline))
        self.connection.connect(str(path))
        self.stream = self.connection.makefile("rwb", buffering=0)
        self.sequence = 0
        greeting = json.loads(self.stream.readline())
        if "QMP" not in greeting:
            self.close()
            raise RuntimeError("The disposable VM did not send a QMP greeting.")
        self.execute("qmp_capabilities")

    def execute(self, command: str, arguments: dict | None = None):
        self.connection.settimeout(_remaining(self.deadline))
        self.sequence += 1
        request = {"execute": command, "id": self.sequence}
        if arguments is not None:
            request["arguments"] = arguments
        self.stream.write(json.dumps(request).encode("ascii") + b"\n")
        while True:
            self.connection.settimeout(_remaining(self.deadline))
            response = json.loads(self.stream.readline())
            if response.get("id") != self.sequence:
                continue  # Asynchronous QMP events are independent of replies.
            if "error" in response:
                # Do not include an echoed request: it can contain test secrets.
                raise RuntimeError(f"QMP command failed: {command}")
            return response.get("return")

    def chord(self, *codes: str) -> None:
        self.execute("send-key", {"keys": [{"type": "qcode", "data": code} for code in codes],
                                  "hold-time": 20})
        time.sleep(min(0.05, _remaining(self.deadline)))

    def type_text(self, text: str) -> None:
        # Deliberately narrow alphabet: every typed command is a fixed fixture,
        # and the random password contains only hexadecimal characters.
        substitutions = {"y": "z", "z": "y", " ": "spc", "\n": "ret", "-": "slash", ".": "dot"}
        for character in text:
            if character in substitutions:
                code = substitutions[character]
            elif character in "abcdefghijklmnopqrstuvwxyz0123456789":
                code = character
            else:
                raise ValueError("Unsupported character in the VM keyboard fixture.")
            self.chord(code)

    def close(self) -> None:
        self.stream.close()
        self.connection.close()


def verify_remote(serial_input: BinaryIO, qmp_path: Path, ssh_port: int, tempdir: Path) -> dict:
    """Prove local password bootstrap, key enrollment, SSH and the HTTP tunnel.

    The baseline guest probe must already have passed with SSH masked. QEMU must
    forward its guest port 22 to ``127.0.0.1:ssh_port``. No physical Wi-Fi or other
    machine is contacted. The caller retains ownership of the VM and tempdir.
    """
    if not 1 <= ssh_port <= 65535:
        raise ValueError("Invalid disposable VM SSH port.")
    # Reserve cleanup time, keeping the complete operation below 90 seconds.
    deadline = time.monotonic() + 85
    key = tempdir / "remote-login-key"
    known_hosts = tempdir / "remote-known-hosts"
    generated = subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)],
                               capture_output=True, timeout=_remaining(deadline, 8))
    if generated.returncode:
        raise RuntimeError("Could not generate the disposable VM test key.")
    public_key = key.with_suffix(".pub").read_text(encoding="ascii").strip()
    blob = base64.b64decode(public_key.split()[1], validate=True)
    fingerprint = "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")
    # The serial shell only writes public material as the ordinary live user.
    command = "printf '%s\\n' " + shlex.quote(public_key) + " > /home/rai7/rai7-public.pub\n"
    serial_input.write(command.encode("ascii"))
    serial_input.flush()

    password = secrets.token_hex(16)
    qmp = None
    tunnel = None
    try:
        qmp = _QMP(qmp_path, deadline)
        qmp.chord("ctrl", "alt", "f2")
        time.sleep(min(2, _remaining(deadline)))
        qmp.type_text("sudo rai7-set-password\n")
        time.sleep(min(2, _remaining(deadline)))
        qmp.type_text(password + "\n")
        time.sleep(min(1, _remaining(deadline)))
        qmp.type_text(password + "\n")
        time.sleep(min(2, _remaining(deadline)))
        # -k deliberately exercises ordinary password-protected sudo for the
        # enrollment, even if a distribution changes its credential caching.
        qmp.type_text("sudo -k rai7-enable-ssh rai7-public.pub\n")
        time.sleep(min(2, _remaining(deadline)))
        qmp.type_text(password + "\n")

        ssh = ["ssh", "-F", "/dev/null", "-i", str(key), "-p", str(ssh_port),
               "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes", "-o", "ConnectTimeout=2",
               "-o", "ConnectionAttempts=1", "-o", "StrictHostKeyChecking=accept-new",
               "-o", f"UserKnownHostsFile={known_hosts}", "-o", "LogLevel=ERROR"]
        target = "rai7@127.0.0.1"
        check = "id -u; test -f /var/lib/rai7/password-set && printf 'local-bootstrap-ready\\n'"
        last_error = "SSH was not ready."
        while True:
            _remaining(deadline, 10)
            try:
                login = subprocess.run(ssh + [target, check], text=True, capture_output=True,
                                       timeout=_remaining(deadline, 5))
            except subprocess.TimeoutExpired:
                last_error = "SSH connection timed out."
            else:
                if login.returncode == 0:
                    lines = login.stdout.splitlines()
                    if len(lines) != 2 or not lines[0].isdigit() or int(lines[0]) == 0 or lines[1] != "local-bootstrap-ready":
                        raise RuntimeError("SSH did not reach the unprivileged user after local password setup.")
                    break
                last_error = login.stderr.strip().splitlines()[-1] if login.stderr.strip() else "SSH login was rejected."
            if deadline - time.monotonic() < 12:
                raise RuntimeError("SSH public-key login failed after local setup: " + last_error[:250])
            time.sleep(min(1, _remaining(deadline)))

        token_result = subprocess.run(ssh + [target, "rai7 access-token"], text=True, capture_output=True,
                                      timeout=_remaining(deadline))
        token = token_result.stdout.strip()
        if token_result.returncode or not token or len(token) > 1024 or any(char.isspace() for char in token):
            raise RuntimeError("Could not read the VM web-access token over authenticated SSH.")

        # Keep the application port: its Host/Origin checks intentionally
        # require the same localhost port on both ends of the SSH tunnel.
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as reservation:
            reservation.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                reservation.bind(("127.0.0.1", 8787))
            except OSError as exc:
                raise RuntimeError("The test runner's localhost port 8787 is already in use.") from exc
        tunnel = subprocess.Popen(ssh + ["-o", "ExitOnForwardFailure=yes", "-N", "-L",
                                        "127.0.0.1:8787:127.0.0.1:8787", target],
                                  stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        request = urllib.request.Request("http://127.0.0.1:8787/api/status",
                                         headers={"Authorization": "Bearer " + token})
        while True:
            if tunnel.poll() is not None:
                raise RuntimeError("The authenticated SSH tunnel exited before serving HTTP.")
            try:
                with opener.open(request, timeout=_remaining(deadline, 3)) as response:
                    status = json.load(response)
                if status.get("schema") != "resonarch.rai7.system.v1":
                    raise RuntimeError("The SSH tunnel returned an unexpected status document.")
                break
            except urllib.error.HTTPError as exc:
                raise RuntimeError(f"The SSH tunnel rejected authenticated HTTP (status {exc.code}).") from None
            except (urllib.error.URLError, OSError):
                time.sleep(min(0.25, _remaining(deadline)))

        return {"local_bootstrap": True, "ssh_key_login": True, "tunnel_http": True,
                "public_key_fingerprint": fingerprint, "guest_uid": int(lines[0]),
                "physical_wifi_tested": False}
    finally:
        if tunnel is not None:
            tunnel.terminate()
            try:
                tunnel.wait(timeout=2)
            except subprocess.TimeoutExpired:
                tunnel.kill()
                tunnel.wait(timeout=1)
            if tunnel.stderr is not None:
                tunnel.stderr.close()
        if qmp is not None:
            # The caller captures the actual desktop after this probe.
            qmp.deadline = time.monotonic() + 1
            try:
                qmp.chord("ctrl", "alt", "f1")
                time.sleep(0.3)
            except (OSError, ValueError, RuntimeError):
                # Cleanup must not hide the original SSH/HTTP failure. The
                # caller still captures the current framebuffer as evidence.
                pass
            finally:
                qmp.close()
