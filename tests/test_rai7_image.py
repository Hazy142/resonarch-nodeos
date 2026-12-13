"""Image input contracts and dangerous-input regression tests; no device access."""
from __future__ import annotations

import base64
import importlib.util
import json
import os
from pathlib import Path
import pty
import shlex
import shutil
import struct
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


def load_module(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / "workstation" / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


stager = load_module("rai7_stage", "stage.py")
collector = load_module("rai7_finalize", "finalize.py")


def key_blob(algorithm=b"ssh-ed25519", key=b"a" * 32):
    return struct.pack(">I", len(algorithm)) + algorithm + struct.pack(">I", len(key)) + key


class ImageStageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.source = self.base / "source"
        self.source.mkdir()
        shutil.copytree(ROOT / "workstation", self.source / "workstation",
                        ignore=shutil.ignore_patterns("__pycache__"))
        app = self.source / "rai7"
        app.mkdir()
        for name in ("__init__.py", "cli.py", "gui.py", "web.py", "admin.py", "ssh_setup.py"):
            (app / name).write_text("# isolated image-input fixture\n")
        (app / "webui").mkdir()
        for asset in ("index.html", "style.css", "app.js"):
            (app / "webui" / asset).write_text("image-input fixture\n")
        sample = self.source / "examples/hello-rai7"
        sample.mkdir(parents=True)
        (sample / "CMakeLists.txt").write_text("cmake_minimum_required(VERSION 3.16)\n")
        self.output = self.base / "output"
        self.key = self.base / "key.pub"
        self.key.write_text("ssh-ed25519 " + base64.b64encode(key_blob()).decode() + " test-key\n")

    def test_profile_switch_removes_gui_and_key_without_losing_foreign_directory(self):
        stager.stage(self.source, self.output, "workstation", self.key)
        rootfs = self.output / "config/includes.chroot"
        self.assertTrue((rootfs / "etc/rai7/workstation").is_file())
        self.assertTrue((rootfs / "usr/local/bin/rai7-desktop").is_file())
        self.assertTrue((rootfs / "etc/rai7/authorized_keys").is_file())
        self.assertEqual((rootfs / "etc/rai7/authorized_keys").stat().st_mode & 0o777, 0o644)
        keep = self.output / "independent-evidence.txt"
        keep.write_text("retain me")
        info = stager.stage(self.source, self.output, "server")
        self.assertFalse((rootfs / "etc/rai7/workstation").exists())
        self.assertFalse((rootfs / "usr/local/bin/rai7-desktop").exists())
        self.assertFalse((rootfs / "etc/rai7/authorized_keys").exists())
        self.assertNotIn("python3-tk", info["packages"])
        self.assertFalse(info["ssh_enabled"])
        self.assertEqual(keep.read_text(), "retain me")
        self.assertTrue((rootfs / "etc/skel/workspace/hello-rai7/CMakeLists.txt").is_file())

    def test_example_does_not_ship_host_cmake_cache_or_virtual_environment(self):
        example = self.source / "examples/hello-rai7"
        cache = example / "build/rai7"
        cache.mkdir(parents=True)
        (cache / "CMakeCache.txt").write_text("CMAKE_HOME_DIRECTORY:INTERNAL=/unrelated/build/host\n")
        venv = example / ".venv/bin"
        venv.mkdir(parents=True)
        (venv / "python").symlink_to("/unrelated/host/python")
        stager.stage(self.source, self.output, "workstation")
        bundled = self.output / "config/includes.chroot/etc/skel/workspace/hello-rai7"
        self.assertTrue((bundled / "CMakeLists.txt").is_file())
        self.assertFalse((bundled / "build").exists())
        self.assertFalse((bundled / ".venv").exists())

    def test_unsafe_input_does_not_destroy_existing_stage(self):
        stager.stage(self.source, self.output, "server")
        before = (self.output / stager.MARKER).read_bytes()
        self.key.write_text("-----BEGIN OPENSSH PRIVATE KEY-----\nsecret\n")
        with self.assertRaises(ValueError):
            stager.stage(self.source, self.output, "server", self.key)
        self.assertEqual((self.output / stager.MARKER).read_bytes(), before)
        (self.output / "chroot").mkdir()
        with self.assertRaises(ValueError):
            stager.stage(self.source, self.output, "server")

    def test_refuses_unrelated_directory_and_source_symlink(self):
        self.output.mkdir()
        marker = self.output / "unrelated"
        marker.write_text("do not delete")
        with self.assertRaises(ValueError):
            stager.stage(self.source, self.output, "server")
        self.assertEqual(marker.read_text(), "do not delete")
        with self.assertRaises(ValueError):
            stager.stage(self.source, self.source / "rai7/nested-build", "server")
        (self.source / "rai7/secret.py").symlink_to(self.key)
        with self.assertRaises(ValueError):
            stager.stage(self.source, self.base / "different", "server")

    def test_staged_shell_programs_parse_and_services_have_required_dependencies(self):
        info = stager.stage(self.source, self.output, "workstation", self.key)
        for path in self.output.rglob("*"):
            if path.is_file() and path.read_bytes().startswith(b"#!/bin/sh"):
                result = subprocess.run(["sh", "-n", str(path)], capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, f"{path}: {result.stderr}")
                self.assertTrue(path.stat().st_mode & 0o111)
        rootfs = self.output / "config/includes.chroot"
        service = (rootfs / "etc/systemd/system/rai7-web.service").read_text()
        self.assertIn("User=rai7", service)
        self.assertIn("Requires=rai7-firstboot.service", service)
        self.assertTrue((rootfs / "usr/local/sbin/rai7-firstboot").is_file())
        self.assertTrue(info["ssh_key_fingerprint"].startswith("SHA256:"))
        self.assertFalse(info["boot_verified"])
        installed = json.loads((rootfs / "etc/rai7/release.json").read_text())
        self.assertEqual(installed["source_commit"], info["source_commit"])

    def test_wlan_is_available_in_headless_profile_and_not_a_saved_secret(self):
        info = stager.stage(self.source, self.output, "server")
        self.assertTrue({"network-manager", "wpasupplicant", "iw", "rfkill"} <= set(info["packages"]))
        self.assertIn("firmware-iwlwifi", info["packages"])
        self.assertIn("firmware-realtek", info["packages"])
        rootfs = self.output / "config/includes.chroot"
        self.assertFalse((rootfs / "etc/NetworkManager/system-connections").exists())
        self.assertFalse((rootfs / "etc/wpa_supplicant/wpa_supplicant.conf").exists())

    def test_boot_menu_hook_makes_default_infinite_menu_bootable_without_input(self):
        binary = self.base / "binary"
        (binary / "isolinux").mkdir(parents=True)
        (binary / "boot/grub").mkdir(parents=True)
        bios = binary / "isolinux/isolinux.cfg"
        uefi = binary / "boot/grub/grub.cfg"
        bios.write_text("include menu.cfg\ndefault vesamenu.c32\nprompt 0\ntimeout 0\n")
        uefi.write_text('menuentry "rAi7" { linux /live/vmlinuz boot=live; }\n')
        subprocess.run(["sh", str(ROOT / "workstation/hooks/0950-rai7-boot-menu.hook.binary")],
                       cwd=binary, check=True, capture_output=True)
        self.assertNotIn("timeout 0", bios.read_text())
        self.assertIn("timeout 50", bios.read_text())
        self.assertIn("set timeout=5", uefi.read_text())
        self.assertIn("/live/vmlinuz", uefi.read_text())

    def test_password_bootstrap_uses_controlling_console_not_redirectable_stdin(self):
        guard = ROOT / "workstation/overlay/usr/local/lib/rai7/console-origin.sh"
        # A PTY supplies interactive stdin; stub only ps's kernel-origin metadata
        # to model a real VT versus an SSH/proxy PTY. No passwd/root code runs.
        master, slave = pty.openpty()
        try:
            for terminal, allowed in (("tty2", True), ("pts/3", False), ("?", False)):
                script = (f". {shlex.quote(str(guard))}\n"
                          f"ps() {{ printf '%s\\n' {shlex.quote(terminal)}; }}\n"
                          "rai7_local_console\n")
                result = subprocess.run(["sh", "-c", script], stdin=slave, capture_output=True)
                self.assertEqual(result.returncode == 0, allowed, terminal)
            noninteractive = subprocess.run(["sh", "-c", f". {shlex.quote(str(guard))}; rai7_local_console"],
                                            stdin=subprocess.DEVNULL, capture_output=True)
            self.assertNotEqual(noninteractive.returncode, 0)
        finally:
            os.close(master)
            os.close(slave)

    def test_public_key_rejects_mismatched_truncated_multiple_and_option_keys(self):
        bad = [
            "ssh-rsa " + base64.b64encode(key_blob()).decode(),
            "ssh-ed25519 " + base64.b64encode(key_blob()[:-1]).decode(),
            'command="sh" ssh-ed25519 ' + base64.b64encode(key_blob()).decode(),
            self.key.read_text() * 2,
            "ssh-ed25519 " + base64.b64encode(key_blob(key=b"short")).decode(),
        ]
        for value in bad:
            with self.subTest(value=value[:32]):
                self.key.write_text(value)
                with self.assertRaises(ValueError):
                    stager.public_key(self.key)

    def test_artifacts_require_package_inventory_and_do_not_claim_boot(self):
        stager.stage(self.source, self.output, "server")
        (self.output / "test.iso").write_bytes(b"fixture representing completed build output")
        with self.assertRaises(ValueError):
            collector.finalize(self.output, self.base / "artifacts")
        inventory = self.output / "chroot/etc/rai7/packages.tsv"
        inventory.parent.mkdir(parents=True)
        inventory.write_text("python3\t3.13\t1000\n")
        manifest = collector.finalize(self.output, self.base / "artifacts")
        self.assertTrue(all(v == "not-run" for v in manifest["boot_validation"].values()))
        for name, metadata in manifest["files"].items():
            self.assertEqual(collector.sha256(self.base / "artifacts" / name), metadata["sha256"])

    def test_vm_plan_is_software_only_and_has_no_host_storage(self):
        iso = self.base / "sample image.iso"
        iso.write_bytes(b"test input")
        result = subprocess.run([str(ROOT / "scripts/run-rai7-vm.sh"), str(iso),
                                 "--dry-run", "--headless", "--ssh-port=2222"],
                                text=True, capture_output=True, check=True)
        self.assertIn("-accel tcg", result.stdout)
        self.assertIn("-cdrom", result.stdout)
        self.assertIn("127.0.0.1:2222", result.stdout)
        self.assertNotIn("-drive", result.stdout)
        self.assertNotIn("vfio", result.stdout)
        bad = subprocess.run([str(ROOT / "scripts/run-rai7-vm.sh"), "/dev/null", "--dry-run"],
                             text=True, capture_output=True)
        self.assertNotEqual(bad.returncode, 0)


if __name__ == "__main__":
    unittest.main()
