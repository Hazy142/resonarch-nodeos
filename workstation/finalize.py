#!/usr/bin/env python3
"""Collect a completed ISO and exact package provenance; never claim it booted."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def finalize(stage: Path, output: Path) -> dict:
    info = json.loads((stage / ".rai7-stage.json").read_text(encoding="utf-8"))
    candidates = sorted(stage.glob("*.iso"))
    if len(candidates) != 1 or not candidates[0].is_file() or candidates[0].stat().st_size == 0:
        raise ValueError("Expected exactly one completed, nonempty ISO in the live-build directory")
    packages = stage / "chroot/etc/rai7/packages.tsv"
    if not packages.is_file() or packages.stat().st_size == 0:
        raise ValueError("Exact installed-package inventory is missing")
    output.mkdir(parents=True, exist_ok=True)
    iso = output / f"rai7-{info['profile']}-{info['version']}-amd64.iso"
    shutil.copy2(candidates[0], iso)
    shutil.copy2(packages, output / "packages.tsv")
    shutil.copy2(stage / ".rai7-stage.json", output / "build-inputs.json")
    manifest = {
        "schema_version": 1,
        "product": info["product"], "version": info["version"], "profile": info["profile"],
        "source_commit": info["source_commit"], "source_dirty": info["source_dirty"],
        "distribution": info["distribution"], "architecture": "amd64",
        "image_built": True, "ssh_enabled": info["ssh_enabled"],
        "ssh_key_fingerprint": info["ssh_key_fingerprint"],
        "boot_validation": {"bios": "not-run", "uefi": "not-run", "secure_boot": "not-run", "physical": "not-run"},
        "reproducibility": "Source inputs hashed; signed Debian trixie/security packages remain mutable. Exact versions are recorded in packages.tsv.",
        "files": {p.name: {"sha256": sha256(p), "bytes": p.stat().st_size}
                  for p in (iso, output / "packages.tsv", output / "build-inputs.json")},
    }
    manifest_path = output / "build-manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    paths = (iso, output / "packages.tsv", output / "build-inputs.json", manifest_path)
    (output / "SHA256SUMS").write_text("".join(f"{sha256(p)}  {p.name}\n" for p in paths), encoding="utf-8")
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        manifest = finalize(args.stage, args.output)
    except (OSError, ValueError, KeyError) as exc:
        parser.exit(2, f"rAi7 artifact collection failed: {exc}\n")
    print(json.dumps({"artifacts": str(args.output.resolve()), "image_built": True,
                      "boot_validation": manifest["boot_validation"]}, indent=2))


if __name__ == "__main__":
    main()
