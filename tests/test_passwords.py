"""The AirPlay password: made on each PC, kept there, new on request and never repeated."""

import os
import tempfile
import unittest
from unittest import mock

from PySide6.QtCore import QSettings

from handstream.core import passwords


class PasswordTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, "settings.ini")
        self.settings = QSettings(self.path, QSettings.Format.IniFormat)

    def reopen(self) -> QSettings:
        """The same file, read afresh, as the next start would."""
        self.settings.sync()
        return QSettings(self.path, QSettings.Format.IniFormat)

    def test_made_once_and_kept(self) -> None:
        first = passwords.current(self.settings, lambda: "pc-a")
        self.assertRegex(first, r"^\d{6}$")
        self.assertFalse(passwords.easy(first))
        self.assertEqual(passwords.current(self.reopen(), lambda: "pc-a"), first)

    def test_each_pc_has_its_own(self) -> None:
        a = passwords.current(self.settings, lambda: "pc-a")
        b = passwords.current(self.settings, lambda: "pc-b")  # the same settings, roamed or copied
        self.assertNotEqual(a, b)
        # and each keeps its own
        self.assertEqual(passwords.current(self.reopen(), lambda: "pc-a"), a)
        self.assertEqual(passwords.current(self.reopen(), lambda: "pc-b"), b)

    def test_the_machine_id_is_not_stored(self) -> None:
        passwords.current(self.settings, lambda: "1b2c3d4e-machine-guid")
        self.settings.sync()
        with open(self.path, encoding="utf-8") as file:
            self.assertNotIn("1b2c3d4e", file.read())

    def test_a_new_one_never_repeats(self) -> None:
        # With only a few passwords left to choose from, every one must still be new.
        allowed = [f"{n:06d}" for n in (135792, 246813, 975310, 864209, 102938)]
        # Each time the draw offers an easy one, then every earlier one, before the new one.
        order: list[int] = []
        for k in range(len(allowed)):
            order += [123456, *(int(p) for p in allowed[: k + 1])]
        draws = iter(order)
        with mock.patch.object(passwords.secrets, "randbelow", lambda _: next(draws)):
            seen = [passwords.current(self.settings, lambda: "pc-a")]
            for _ in range(4):
                seen.append(passwords.renew(self.reopen(), lambda: "pc-a"))
        self.assertEqual(sorted(seen), sorted(allowed))

    def test_never_another_pcs(self) -> None:
        draws = iter([135792, 135792, 246813])
        with mock.patch.object(passwords.secrets, "randbelow", lambda _: next(draws)):
            a = passwords.current(self.settings, lambda: "pc-a")
            b = passwords.current(self.settings, lambda: "pc-b")
        self.assertEqual((a, b), ("135792", "246813"))

    def test_easy_ones_are_left_out(self) -> None:
        for easy in ("000000", "777777", "123456", "987654", "121212", "123123", "456789"):
            self.assertTrue(passwords.easy(easy), easy)
        for fine in ("135792", "830154", "102938", "112358"):
            self.assertFalse(passwords.easy(fine), fine)

    def test_an_older_password_stays_on_the_first_pc(self) -> None:
        self.settings.setValue(passwords.LEGACY, "830154")
        self.assertEqual(passwords.current(self.settings, lambda: "pc-a"), "830154")
        self.assertNotEqual(passwords.current(self.settings, lambda: "pc-b"), "830154")
        self.assertIsNone(self.reopen().value(passwords.LEGACY))

    def test_this_pcs_id_is_read(self) -> None:
        self.assertTrue(passwords.machine_id())
        self.assertEqual(passwords.machine_id(), passwords.machine_id())


if __name__ == "__main__":
    unittest.main()
