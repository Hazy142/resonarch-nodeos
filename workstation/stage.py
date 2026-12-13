#!/usr/bin/env python3
"""Prepare a reviewable live-build input tree without root, downloads or devices."""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import struct
import subprocess

ROOT = Path(__file__).resolve().parents[1]
VERSION = "0.2.0"
MARKER = ".rai7-stage.json"


def public_key(path: Path) -> tuple[str, str]:
    """Accept one structurally valid raw Ed25519 or RSA >=3072 public key."""
    if path.stat().st_size > 16384:
        raise ValueError("Public-key file exceeds 16 KiB")
    lines = [line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if len(lines) != 1:
        raise ValueError("Supply exactly one public key, not a private key or authorized_keys list")
    parts = lines[0].split()
    if len(parts) < 2 or parts[0] not in {"ssh-ed25519", "ssh-rsa"}:
        raise ValueError("Expected a raw ssh-ed25519 or ssh-rsa public key, without key options")
    try:
        blob = base64.b64decode(parts[1], validate=True)
    except ValueError as exc:
        raise ValueError("Invalid public-key encoding") from exc
    offset = 0

    def field() -> bytes:
        nonlocal offset
        if offset + 4 > len(blob):
            raise ValueError("Truncated public key")
        length = struct.unpack_from(">I", blob, offset)[0]
        offset += 4
        if length > len(blob) - offset:
            raise ValueError("Truncated public-key field")
        result = blob[offset:offset + length]
        offset += length
        return result

    if field() != parts[0].encode("ascii"):
        raise ValueError("Public-key type does not match its payload")
    if parts[0] == "ssh-ed25519":
        if len(field()) != 32:
            raise ValueError("Ed25519 public key must contain 32 bytes")
    else:
        exponent, modulus = field(), field()
        e, n = int.from_bytes(exponent, "big"), int.from_bytes(modulus, "big")
        if (not exponent or not modulus or exponent[0] & 0x80 or modulus[0] & 0x80 or
                e < 3 or e % 2 == 0 or n.bit_length() < 3072 or n % 2 == 0):
            raise ValueError("RSA key must have a valid odd exponent and at least 3072 bits")
    if offset != len(blob):
        raise ValueError("Unexpected trailing public-key data")
    fingerprint = "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")
    return f"{parts[0]} {parts[1]}\n", fingerprint


def packages(path: Path) -> list[str]:
    selected = []
    for line in path.read_text(encoding="utf-8").splitlines():
        item = line.split("#", 1)[0].strip()
        if not item:
            continue
        if not re.fullmatch(r"[a-z0-9][a-z0-9+.-]*", item):
            raise ValueError(f"Invalid package entry in {path.name}: {item!r}")
        if item in selected:
            raise ValueError(f"Duplicate package entry: {item}")
        selected.append(item)
    return selected


def write(path: Path, text: str, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(mode)


def copy_tree(source: Path, target: Path) -> None:
    for item in source.rglob("*"):
        if {"__pycache__", ".git", "build", ".venv"}.intersection(item.relative_to(source).parts) or item.suffix == ".pyc":
            continue
        if item.is_symlink():
            raise ValueError(f"Symlink in image inputs is not allowed: {item}")
    shutil.copytree(source, target, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".git", "build", ".venv"))


def git_value(source: Path, *args: str) -> str:
    # The explicitly selected source checkout can be owned by the CI runner
    # while image staging runs as root in its disposable builder container.
    result = subprocess.run(["git", "-c", f"safe.directory={source}", "-C", str(source), *args], text=True,
                            capture_output=True, check=False)
    return result.stdout.strip() if result.returncode == 0 else "unknown"


def stage(source: Path, output: Path, profile: str, key_path: Path | None = None) -> dict:
    if profile not in {"server", "workstation"}:
        raise ValueError("Unknown profile")
    source, output = source.resolve(), output.resolve()
    inputs = source / "workstation"
    required = ["__init__.py", "cli.py", "admin.py", "web.py", "ssh_setup.py"]
    if profile == "workstation":
        required.append("gui.py")
    for module in required:
        if not (source / "rai7" / module).is_file():
            raise ValueError(f"Application is incomplete: rai7/{module} is missing")
    for asset in ("index.html", "style.css", "app.js"):
        if not (source / "rai7/webui" / asset).is_file():
            raise ValueError(f"Web application is incomplete: rai7/webui/{asset} is missing")
    if not (source / "examples/hello-rai7").is_dir():
        raise ValueError("The hello-rai7 workspace example is missing")
    key, fingerprint = public_key(key_path) if key_path else (None, None)
    server_packages = packages(inputs / "packages/server.list")
    gui_packages = packages(inputs / "packages/workstation.list") if profile == "workstation" else []
    if set(server_packages) & set(gui_packages):
        raise ValueError("The desktop package list duplicates server packages")
    if output in {source, Path("/"), Path.home()} or output == inputs or inputs in output.parents:
        raise ValueError("Refusing an unsafe build directory")
    if source in output.parents and output.relative_to(source).parts[0] != "out":
        raise ValueError("In-repository build output must stay under out/, outside the application sources")
    if (output / "chroot").exists() or (output / ".build").exists():
        raise ValueError("A live-build run already uses this directory; run lb clean --purge there or choose a new --output")
    if output.exists() and any(output.iterdir()) and not (output / MARKER).is_file():
        raise ValueError("Refusing to overwrite an unrelated directory")
    output.mkdir(parents=True, exist_ok=True)
    # Only managed inputs are refreshed. Artifacts/caches or unrelated files stay intact.
    for name in ("auto", "config"):
        target = output / name
        if target.is_symlink():
            raise ValueError("Refusing a symlinked build input directory")
        if target.exists():
            shutil.rmtree(target)

    overlay = output / "config/includes.chroot"
    copy_tree(inputs / "overlay", overlay)
    if profile == "workstation":
        copy_tree(inputs / "desktop-overlay", overlay)
        write(overlay / "etc/rai7/workstation", "native-tk\n")
    copy_tree(source / "rai7", overlay / "opt/rai7/rai7")
    copy_tree(source / "examples/hello-rai7", overlay / "etc/skel/workspace/hello-rai7")
    if key is not None:
        # sshd reads this public material using the authenticating account's
        # EUID. Root owns it; the user may read but must never modify it.
        write(overlay / "etc/rai7/authorized_keys", key, 0o644)

    commit = git_value(source, "rev-parse", "HEAD")
    epoch = os.environ.get("SOURCE_DATE_EPOCH", git_value(source, "show", "-s", "--format=%ct", "HEAD"))
    if not epoch.isdigit():
        epoch = "0"
    metadata = {
        "schema_version": 1, "product": "nodeOS: Codename rAi7", "version": VERSION,
        "codename": "rAi7", "profile": profile, "distribution": "Debian 13 trixie",
        "architecture": "amd64", "source_commit": commit,
        "source_dirty": bool(git_value(source, "status", "--porcelain")),
        "source_date_epoch": int(epoch), "ssh_enabled": key is not None,
        "ssh_key_fingerprint": fingerprint, "persistence_default": False,
        "packages": server_packages + gui_packages,
        "boot_verified": False,
    }
    write(overlay / "etc/rai7/release.json", json.dumps(metadata, indent=2) + "\n")
    write(overlay / "etc/hostname", "rai7\n")
    write(overlay / "etc/os-release", '\n'.join([
        'PRETTY_NAME="rAi7-OS — nodeOS: Codename rAi7 (Debian 13)"',
        'NAME="nodeOS: Codename rAi7"', 'ID=debian', 'VERSION_ID="13"',
        f'VERSION="13 (trixie); rAi7 {VERSION}"', 'VERSION_CODENAME=trixie',
        f'BUILD_ID="{commit}"', f'RAI7_VERSION="{VERSION}"',
        'HOME_URL="https://github.com/Hazy142/resonarch-nodeos"',
        'SUPPORT_URL="https://github.com/Hazy142/resonarch-nodeos/issues"', '',
    ]))
    write(output / "config/package-lists/rai7-server.list.chroot", "\n".join(server_packages) + "\n")
    if gui_packages:
        write(output / "config/package-lists/rai7-workstation.list.chroot", "\n".join(gui_packages) + "\n")
    for hook in sorted((inputs / "hooks").iterdir()):
        if hook.name.endswith((".hook.chroot", ".hook.binary")):
            write(output / "config/hooks/live" / hook.name, hook.read_text(encoding="utf-8"), 0o755)
    boot = ("boot=live components=hostname,locales,tzdata,keyboard-configuration,login "
            "username=rai7 hostname=rai7 locales=de_DE.UTF-8,en_US.UTF-8 "
            "keyboard-layouts=de timezone=Europe/Berlin console=tty0 console=ttyS0,115200n8")
    options = [
        "--mode", "debian", "--distribution", "trixie", "--architecture", "amd64",
        "--binary-image", "iso-hybrid", "--bootloaders", "syslinux grub-efi",
        "--uefi-secure-boot", "auto", "--archive-areas", "main non-free-firmware",
        "--apt-recommends", "false", "--apt-secure", "true", "--apt-source-archives", "false",
        "--debootstrap-options", "--variant=minbase", "--debian-installer", "none",
        "--build-with-chroot", "true",
        "--memtest", "none", "--firmware-binary", "false", "--firmware-chroot", "false",
        "--security", "true", "--updates", "true", "--checksums", "sha256",
        "--chroot-filesystem", "squashfs", "--chroot-squashfs-compression-type", "xz",
        "--image-name", f"rai7-{profile}-amd64", "--iso-volume", f"RAI7_{profile.upper()}",
        "--iso-application", "nodeOS: Codename rAi7", "--iso-publisher", "resonArch",
        "--bootappend-live", boot,
    ]
    write(output / "auto/config", "#!/bin/sh\nset -eu\nexport SOURCE_DATE_EPOCH=" + epoch +
          "\nlb config noauto \\\n  " + " \\\n  ".join(shlex.quote(x) for x in options) + ' \\\n  "$@"\n', 0o755)
    for path in overlay.rglob("*"):
        if path.is_file() and path.read_bytes()[:2] == b"#!":
            path.chmod(0o755)
    file_hashes = {}
    for path in sorted(output.rglob("*")):
        if path.is_file() and (path.relative_to(output).parts[0] in {"auto", "config"}):
            file_hashes[str(path.relative_to(output))] = hashlib.sha256(path.read_bytes()).hexdigest()
    metadata["input_sha256"] = file_hashes
    write(output / MARKER, json.dumps(metadata, indent=2) + "\n")
    return metadata


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=("server", "workstation"), default="workstation")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--ssh-pubkey", type=Path)
    args = parser.parse_args()
    try:
        info = stage(ROOT, args.output, args.profile, args.ssh_pubkey)
    except (ValueError, OSError) as exc:
        parser.exit(2, f"rAi7 staging failed: {exc}\n")
    print(json.dumps({"staged": str(args.output.resolve()), "profile": info["profile"],
                      "packages": len(info["packages"]), "ssh_enabled": info["ssh_enabled"],
                      "iso_built": False, "boot_verified": False}, indent=2))


if __name__ == "__main__":
    main()
