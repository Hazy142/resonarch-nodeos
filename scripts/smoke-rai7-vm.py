#!/usr/bin/env python3
"""Boot the actual live ISO in a disposable CPU-emulated VM; touch no host disks."""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import selectors
import re
import shutil
import subprocess
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]

PROBE = r'''
import json, os, pathlib, subprocess, sys, time, urllib.request
assert os.geteuid() != 0, "live session must be unprivileged"
assert pathlib.Path('/etc/rai7/release.json').is_file(), "release metadata missing"
workspace = pathlib.Path.home() / 'workspace'
assert (workspace / 'hello-rai7/CMakeLists.txt').is_file(), "editable example missing"
def command(*args):
    return subprocess.run(list(args), text=True, capture_output=True, timeout=100, check=True).stdout
doctor = json.loads(command('rai7', '--workspace', str(workspace), 'doctor', '--json'))
assert not doctor['missing_tools'], doctor['missing_tools']
assert not doctor['automatic_gpu_tests']
assert command('systemctl', 'is-active', 'NetworkManager').strip() == 'active'
assert command('systemctl', 'is-active', 'rai7-web').strip() == 'active'
assert subprocess.run(['systemctl', 'is-enabled', 'ssh'], text=True, capture_output=True).stdout.strip() == 'masked', "SSH must be closed without key"
assert not pathlib.Path('/etc/rai7/authorized_keys').exists(), "CI must not embed keys"
for tool in ('nmcli', 'nmtui', 'iw', 'rfkill', 'wpa_supplicant'):
    assert __import__('shutil').which(tool), tool
for recipe in ('python-tests', 'cmake-configure', 'cmake-build', 'ctest'):
    command('rai7', '--workspace', str(workspace), 'run', recipe, '--project', 'hello-rai7', '--wait')
token = command('rai7', 'access-token').strip()
request = urllib.request.Request('http://127.0.0.1:8787/api/status', headers={'Authorization': 'Bearer '+token})
with urllib.request.urlopen(request, timeout=10) as response:
    data = json.load(response)
assert data['schema'] == 'resonarch.rai7.system.v1'
try:
    urllib.request.urlopen('http://127.0.0.1:8787/api/status', timeout=5)
    raise AssertionError('unauthenticated API unexpectedly accessible')
except urllib.error.HTTPError as error:
    assert error.code == 401
assert command('pgrep', '-u', str(os.getuid()), '-f', 'rai7.gui').strip(), "native GUI did not start"
print('RAI7_'+'BOOT_OK', flush=True)
'''


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--firmware", choices=["bios", "uefi"], required=True)
    parser.add_argument("--iso", type=Path)
    parser.add_argument("--timeout", type=int, default=300)
    args = parser.parse_args()
    candidates = sorted((ROOT / "out/rai7/workstation/artifacts").glob("*.iso"))
    iso = args.iso or (candidates[0] if len(candidates) == 1 else None)
    if iso is None or not iso.is_file():
        parser.error("Exactly one built workstation ISO is required, or pass --iso.")
    iso = iso.resolve()
    digest = hashlib.sha256()
    with iso.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    emulator = shutil.which("qemu-system-x86_64")
    if not emulator:
        parser.error("qemu-system-x86_64 is required.")
    review = ROOT / "out/review"
    review.mkdir(parents=True, exist_ok=True)
    log_path = review / f"boot-{args.firmware}.log"
    report_path = review / f"boot-{args.firmware}.json"
    started = time.monotonic()
    result = {"firmware": args.firmware, "iso": str(iso), "passed": False,
              "iso_sha256": digest.hexdigest(),
              "emulation": "TCG, no GPU acceleration or host disks", "physical_wifi_tested": False}
    with tempfile.TemporaryDirectory(prefix="rai7-vm-") as temporary:
        argv = [emulator, "-machine", "q35", "-accel", "tcg", "-m", "2048", "-smp", "2",
                "-display", "none", "-vga", "std", "-serial", "stdio", "-monitor", "none",
                "-no-reboot", "-boot", "d", "-cdrom", str(iso),
                "-nic", "user,model=e1000"]
        if args.firmware == "uefi":
            variants = [(Path('/usr/share/OVMF/OVMF_CODE_4M.fd'), Path('/usr/share/OVMF/OVMF_VARS_4M.fd')),
                        (Path('/usr/share/OVMF/OVMF_CODE.fd'), Path('/usr/share/OVMF/OVMF_VARS.fd'))]
            pair = next((pair for pair in variants if all(p.is_file() for p in pair)), None)
            if not pair:
                parser.error("OVMF code and vars are required.")
            variables = Path(temporary) / "vars.fd"
            shutil.copyfile(pair[1], variables)
            argv += ["-drive", f"if=pflash,format=raw,readonly=on,file={pair[0]}",
                     "-drive", f"if=pflash,format=raw,file={variables}"]
        process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        sent = False
        ready_at = None
        transcript = b""
        try:
            with log_path.open("wb") as log, selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                while time.monotonic() - started < args.timeout:
                    for key, _ in selector.select(0.5):
                        block = os.read(key.fileobj.fileno(), 65536)
                        if not block:
                            raise RuntimeError(f"VM exited before success (exit={process.poll()})")
                        log.write(block)
                        log.flush()
                        transcript = (transcript + block)[-2 * 1024 * 1024:]
                        plain = re.sub(rb"\x1b\[[0-?]*[ -/]*[@-~]", b"", transcript)
                        if re.search(rb"rai7@rai7:[^\r\n]*\$ ?", plain) and ready_at is None:
                            ready_at = time.monotonic()
                    if ready_at is not None and not sent and time.monotonic() - ready_at > 12:
                        encoded = base64.b64encode(PROBE.encode()).decode()
                        # The Linux canonical TTY input limit is 4096 bytes; send
                        # small lines instead of silently truncating the probe.
                        lines = [": > /tmp/rai7-probe.b64"]
                        lines.extend(f"printf '%s' '{encoded[i:i+512]}' >> /tmp/rai7-probe.b64"
                                     for i in range(0, len(encoded), 512))
                        lines.append("python3 -c \"import base64; exec(base64.b64decode(open('/tmp/rai7-probe.b64').read()))\"")
                        process.stdin.write(("\n".join(lines) + "\n").encode())
                        process.stdin.flush()
                        sent = True
                    if b"RAI7_BOOT_OK" in transcript:
                        result["passed"] = True
                        break
                    if sent and b"Traceback (most recent call last)" in transcript:
                        raise RuntimeError("Guest probe failed; see serial log.")
                if not result["passed"]:
                    raise TimeoutError("VM did not complete boot and functional probe within timeout.")
        except Exception as exc:
            result["error"] = str(exc)
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
            result["elapsed_seconds"] = round(time.monotonic() - started, 2)
            report_path.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
