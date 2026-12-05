"""tools/sign_release.py: the key is made once and stays outside the repository; what it signs, an
installed copy accepts, and nothing else."""

import base64
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from handstream.core import updates
from tools import sign_release


class SignReleaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)
        self.key_file = self.folder / "key" / sign_release.KEY_NAME
        self.key, public = sign_release.new_key(self.key_file, "2026-12-05")
        patcher = mock.patch.dict(updates.RELEASE_KEYS, {self.key: public}, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.installer = self.folder / "Handstream-Setup-9.1.0.exe"
        self.installer.write_bytes(b"MZ" + bytes(range(256)) * 10)

    def test_a_new_key(self) -> None:
        self.assertTrue(self.key_file.read_bytes().startswith(b"-----BEGIN PRIVATE KEY-----"))
        public = self.key_file.with_suffix(".pub").read_text(encoding="ascii")
        self.assertEqual(public, f"Handstream release key {self.key} {updates.RELEASE_KEYS[self.key]}\n")
        self.assertEqual(self.key, updates.key_id(base64.b64decode(updates.RELEASE_KEYS[self.key])))
        self.assertIn(f"Key {self.key}, made 2026-12-05.", (self.key_file.parent / "READ ME.txt").read_text(encoding="utf-8"))
        with self.assertRaises(FileExistsError):  # never over a key that is there
            sign_release.new_key(self.key_file, "2026-12-06")

    def test_signed_as_an_installed_copy_checks(self) -> None:
        signed = sign_release.sign(self.installer, self.key_file)
        self.assertEqual(signed.name, "Handstream-Setup-9.1.0.exe.sig")
        size, sha256 = sign_release.fingerprint(self.installer)
        self.assertEqual(updates.check_signature(signed.read_bytes(), "9.1.0", size, sha256), self.key)
        self.assertEqual(sign_release.check(self.installer), self.key)
        self.assertEqual(sign_release.main(["check", str(self.installer)]), 0)

    def test_a_changed_installer_is_caught(self) -> None:
        sign_release.sign(self.installer, self.key_file)
        with self.installer.open("ab") as out:
            out.write(b"!")
        with self.assertRaises(updates.SignatureError):
            sign_release.check(self.installer)
        self.assertEqual(sign_release.main(["check", str(self.installer)]), 1)

    def test_only_with_the_key_handstream_trusts(self) -> None:
        other = self.folder / "other" / sign_release.KEY_NAME
        sign_release.new_key(other, "2026-12-05")
        with self.assertRaises(SystemExit):
            sign_release.sign(self.installer, other)

    def test_the_key_stays_outside_the_repository(self) -> None:
        with self.assertRaises(SystemExit):
            sign_release.new_key(sign_release.ROOT / "releases" / sign_release.KEY_NAME, "2026-12-05")
        self.assertFalse((sign_release.ROOT / "releases" / sign_release.KEY_NAME).exists())

    def test_only_handstreams_installers(self) -> None:
        other = self.folder / "setup.exe"
        other.write_bytes(b"MZ")
        with self.assertRaises(SystemExit):
            sign_release.sign(other, self.key_file)


if __name__ == "__main__":
    unittest.main()
