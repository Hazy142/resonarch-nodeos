"""Enrollment rejects unsafe inputs before it mutates the running OS."""
import base64
from pathlib import Path
import os
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

if sys.platform != "linux":
    raise unittest.SkipTest("rAi7 runtime targets Linux")

from rai7.ssh_setup import load_key, main, validate_key


def encoded_key(kind=b"ssh-ed25519", payload=b"q" * 32):
    blob = struct.pack(">I", len(kind)) + kind + struct.pack(">I", len(payload)) + payload
    return b"ssh-ed25519 " + base64.b64encode(blob) + b" user@client\n"


class EnrollmentTests(unittest.TestCase):
    def test_valid_key_is_normalized_and_has_fingerprint(self):
        result, fingerprint = validate_key(encoded_key())
        self.assertTrue(result.startswith("ssh-ed25519 "))
        self.assertNotIn("user@client", result)
        self.assertTrue(fingerprint.startswith("SHA256:"))

    def test_invalid_key_never_runs_system_commands(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "key.pub"
            for value in (b"PRIVATE KEY", encoded_key() * 2, encoded_key(payload=b"short"),
                          encoded_key(kind=b"ssh-rsa"), b"command=bad " + encoded_key()):
                path.write_bytes(value)
                with patch("rai7.ssh_setup.os.geteuid", return_value=0), patch("rai7.ssh_setup.subprocess.run") as run:
                    self.assertEqual(main([str(path)]), 1)
                    run.assert_not_called()

    def test_unprivileged_or_invalid_cli_cannot_enroll(self):
        with patch("rai7.ssh_setup.subprocess.run") as run:
            with patch("rai7.ssh_setup.os.geteuid", return_value=1000):
                self.assertEqual(main(["some.pub"]), 1)
            self.assertEqual(main(["--shell"]), 2)
            self.assertEqual(main(["a", "b"]), 2)
            run.assert_not_called()

    def test_fifo_and_symlink_are_rejected_without_blocking(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            pipe = root / "pipe"
            os.mkfifo(pipe)
            with self.assertRaises(ValueError):
                load_key(pipe)
            key = root / "key.pub"
            key.write_bytes(encoded_key())
            alias = root / "alias"
            alias.symlink_to(key)
            with self.assertRaises(OSError):
                load_key(alias)


if __name__ == "__main__":
    unittest.main()
