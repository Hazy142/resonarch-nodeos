#!/usr/bin/env python3
"""Enroll one explicit public key after local setup; no password SSH or default key.

Run only through the root-owned isolated launcher `sudo rai7-enable-ssh KEY.pub`.
This module is self-contained so Python -I cannot import workspace code.
"""
from __future__ import annotations

import base64
import hashlib
import os
from pathlib import Path
import stat
import struct
import subprocess
import sys
import tempfile


def validate_key(raw: bytes) -> tuple[str, str]:
    if len(raw) > 16384:
        raise ValueError("Öffentlicher Schlüssel ist größer als 16 KiB.")
    lines = [line.strip() for line in raw.decode("utf-8").splitlines() if line.strip()]
    if len(lines) != 1:
        raise ValueError("Genau einen öffentlichen Schlüssel angeben.")
    fields = lines[0].split()
    if len(fields) < 2 or fields[0] not in {"ssh-ed25519", "ssh-rsa"}:
        raise ValueError("Ed25519 oder RSA-Public-Key ohne Optionen erwartet; niemals den privaten Schlüssel.")
    blob = base64.b64decode(fields[1], validate=True)
    offset = 0

    def field() -> bytes:
        nonlocal offset
        if offset + 4 > len(blob):
            raise ValueError("Unvollständiger öffentlicher Schlüssel.")
        length = struct.unpack_from(">I", blob, offset)[0]
        offset += 4
        if length > len(blob) - offset:
            raise ValueError("Unvollständiges Schlüsselfeld.")
        value = blob[offset:offset + length]
        offset += length
        return value

    if field() != fields[0].encode("ascii"):
        raise ValueError("Schlüsseltyp und Inhalt passen nicht zusammen.")
    if fields[0] == "ssh-ed25519":
        if len(field()) != 32:
            raise ValueError("Ed25519 benötigt 32 öffentliche Schlüsselbytes.")
    else:
        exponent, modulus = int.from_bytes(field(), "big"), int.from_bytes(field(), "big")
        if exponent < 3 or exponent % 2 == 0 or modulus.bit_length() < 3072 or modulus % 2 == 0:
            raise ValueError("RSA benötigt einen gültigen Exponenten und mindestens 3072 Bit.")
    if offset != len(blob):
        raise ValueError("Unerwartete Daten nach dem Schlüssel.")
    fingerprint = "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")
    return f"{fields[0]} {fields[1]}\n", fingerprint


def load_key(path: Path) -> tuple[str, str]:
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > 16384:
            raise ValueError("Eine reguläre kleine Public-Key-Datei angeben.")
        return validate_key(stream.read(16385))


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 1 or args[0].startswith("-"):
        print("Aufruf: sudo rai7-enable-ssh /pfad/zum/id_ed25519.pub", file=sys.stderr)
        return 2
    if os.geteuid() != 0:
        print("Zuerst lokales Passwort einrichten, dann mit sudo aufrufen.", file=sys.stderr)
        return 1
    try:
        key, fingerprint = load_key(Path(args[0]))
        config = Path("/etc/rai7")
        info = config.stat()
        if config.is_symlink() or info.st_uid != 0 or info.st_mode & 0o022:
            raise PermissionError("/etc/rai7 muss ein geschütztes Systemverzeichnis sein.")
        clean_env = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8"}
        # Verify prerequisites before enabling the listener or replacing a key.
        subprocess.run(["/usr/bin/ssh-keygen", "-A"], check=True, timeout=30, env=clean_env)
        Path("/run/sshd").mkdir(mode=0o755, exist_ok=True)
        subprocess.run(["/usr/sbin/sshd", "-t"], check=True, timeout=10, env=clean_env)
        fd, temporary = tempfile.mkstemp(prefix=".authorized-", dir=config)
        try:
            with os.fdopen(fd, "w", encoding="ascii") as stream:
                # This is public material. sshd must be able to read it while
                # checking the unprivileged account; only root may change it.
                os.fchmod(stream.fileno(), 0o644)
                stream.write(key)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, config / "authorized_keys")
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
        marker = config / "ssh-enabled"
        fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o644)
        os.close(fd)
        subprocess.run(["/usr/bin/systemctl", "unmask", "ssh.service", "ssh.socket"], check=True, timeout=15, env=clean_env)
        subprocess.run(["/usr/bin/systemctl", "enable", "rai7-ssh-keys.service", "ssh.service"], check=True, timeout=15, env=clean_env)
        subprocess.run(["/usr/bin/systemctl", "restart", "ssh.service"], check=True, timeout=20, env=clean_env)
        print(f"rAi7: SSH-Schlüssel eingerichtet ({fingerprint}).")
        print("Key-only SSH ist über die LAN-/WLAN-Adresse erreichbar. Live-Änderungen brauchen Persistenz für Neustarts.")
        return 0
    except (OSError, ValueError, UnicodeError, subprocess.SubprocessError) as exc:
        print(f"rAi7: SSH-Einrichtung fehlgeschlagen: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
