"""The settings' search: it finds settings by their words and a few everyday ones, keeps their groups'
headings with them, says when nothing matches, and gives every setting back, in its place, when it is
emptied."""

import os
import tempfile
import time
import unittest
from unittest import mock

from PySide6.QtCore import QPoint, QSettings, Qt
from PySide6.QtTest import QTest

from handstream.ui import preferences
from tests.test_app import APP

EXTRAS = [text for _, text, _ in preferences._EXTRAS_SHOWN]


class SearchTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        for name, value in (("starts_with_windows", lambda: False), ("set_start_with_windows", lambda on: True)):
            patcher = mock.patch.object(preferences, name, value)  # never the real Run key
            patcher.start()
            self.addCleanup(patcher.stop)
        self.settings = QSettings(os.path.join(folder.name, "t.ini"), QSettings.Format.IniFormat)
        self.dialog = preferences.SettingsDialog(self.settings, lambda: "472915", lambda: "583026", lambda: None)
        self.addCleanup(self.dialog.deleteLater)
        self.addCleanup(self.dialog.close)
        self.dialog.show()
        self.pump(0.1)

    def pump(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            APP.processEvents()
            time.sleep(0.003)

    def search(self, text: str) -> list[str]:
        self.dialog.search.setText(text)
        self.pump(0.05)
        return self.dialog.shown()

    def groups_shown(self) -> list[str]:
        return [group.title for group in self.dialog._groups if group.box.isVisibleTo(self.dialog)]

    def test_a_word_finds_its_settings_with_their_groups(self) -> None:
        self.assertEqual(
            self.search("start"),
            ["Go to the notification area when mirroring stops", "Play the intro when it starts", "Start with Windows"],
        )
        self.assertEqual(self.groups_shown(), ["Window", "Starting"])

    def test_every_word_must_match(self) -> None:
        self.assertEqual(self.search("start windows"), ["Start with Windows"])
        self.assertEqual(self.search("  windows   START "), ["Start with Windows"])

    def test_everyday_words_find_settings_too(self) -> None:
        self.assertEqual(self.search("startup"), ["Start with Windows"])
        self.assertEqual(self.search("dark mode"), ["Follow Windows: light or dark, and high contrast"])
        self.assertEqual(self.search("Updates"), ["Tell me when there is a new version"])

    def test_colour_or_color_in_any_case(self) -> None:
        self.assertEqual(self.search("COLOR"), ["Colours", "Your own colours"])
        self.assertEqual(self.search("colours"), ["Colours", "Your own colours"])

    def test_with_or_without_apostrophes(self) -> None:
        self.assertEqual(self.search("phones battery"), ["Show the phone's battery"])
        self.assertEqual(self.search("phone’s battery"), ["Show the phone's battery"])

    def test_a_groups_name_finds_all_of_it(self) -> None:
        self.assertEqual(self.search("extras"), EXTRAS)
        self.assertEqual(self.search("airplay password"), ["AirPlay password"])

    def test_hairlines_only_between_the_rows_shown(self) -> None:
        self.search("start")
        window, starting = self.dialog._groups[0], self.dialog._groups[2]
        self.assertFalse(window.rows[1].parting.isVisibleTo(self.dialog))  # it is the first shown
        self.assertTrue(starting.rows[1].parting.isVisibleTo(self.dialog))
        self.search("speed")  # a row inside the waves' choices
        self.assertEqual(self.dialog.shown(), ["Speed"])
        self.assertFalse(self.dialog._groups[3].rows[3].parting.isVisibleTo(self.dialog))

    def test_it_says_when_nothing_matches(self) -> None:
        self.assertEqual(self.search("zzzz"), [])
        self.assertEqual(self.groups_shown(), [])
        self.assertTrue(self.dialog._nothing.isVisibleTo(self.dialog))
        self.assertEqual(self.dialog.nothing_found.text(), "No settings match “zzzz”")
        self.search("battery")
        self.assertFalse(self.dialog._nothing.isVisibleTo(self.dialog))

    def test_emptied_every_setting_is_back_in_its_place(self) -> None:
        self.dialog.resize(600, 500)  # short enough to scroll
        self.pump(0.1)
        everything = self.dialog.shown()
        bar = self.dialog._scroll.verticalScrollBar()
        where = {w: w.mapTo(self.dialog._page, QPoint(0, 0)) for w in (self.dialog.close_toggle, self.dialog.waves_box)}
        right = self.dialog.close_toggle.mapTo(self.dialog, QPoint(0, 0)).x()
        self.assertTrue(bar.isVisible())
        self.assertFalse(self.dialog._clear.isVisible())
        self.search("keep running")
        self.assertFalse(bar.isVisible())  # the scroll bar went ...
        self.assertEqual(self.dialog.close_toggle.mapTo(self.dialog, QPoint(0, 0)).x(), right)  # ... and nothing moved
        self.assertTrue(self.dialog._clear.isVisible())
        self.search("")
        self.pump(0.1)
        self.assertEqual(self.dialog.shown(), everything)
        self.assertEqual(self.groups_shown(), ["Window", "AirPlay password", "Starting", "Waves", "Extras"])
        self.assertEqual({w: w.mapTo(self.dialog._page, QPoint(0, 0)) for w in where}, where)
        self.assertFalse(self.dialog._clear.isVisible())

    def test_esc_empties_the_search_before_it_closes_the_window(self) -> None:
        self.search("battery")
        QTest.keyClick(self.dialog.search, Qt.Key.Key_Escape)
        self.assertEqual(self.dialog.search.text(), "")
        self.assertTrue(self.dialog.isVisible())
        QTest.keyClick(self.dialog.search, Qt.Key.Key_Escape)
        self.assertFalse(self.dialog.isVisible())

    def test_enter_goes_to_the_first_match_and_keeps_the_window_open(self) -> None:
        self.search("start")
        QTest.keyClick(self.dialog.search, Qt.Key.Key_Return)
        self.assertTrue(self.dialog.isVisible())
        self.assertIs(self.dialog.focusWidget(), self.dialog.ended_toggle)

    def test_ctrl_f_goes_to_the_search(self) -> None:
        self.dialog.search.setText("battery")
        self.dialog.close_toggle.setFocus()
        self.dialog._focus_search()  # what Ctrl+F does
        self.assertIs(self.dialog.focusWidget(), self.dialog.search)
        self.assertEqual(self.dialog.search.selectedText(), "battery")  # typing replaces it
        keys = [s.key().toString() for s in self.dialog.findChildren(preferences.QShortcut)]
        self.assertIn("Ctrl+F", keys)

    def test_it_opens_again_with_every_setting(self) -> None:
        everything = self.search("")
        self.search("battery")
        self.dialog.close()
        self.dialog.show()
        self.pump(0.05)
        self.assertEqual(self.dialog.search.text(), "")
        self.assertEqual(self.dialog.shown(), everything)

    def test_a_screen_reader_knows_the_search(self) -> None:
        self.assertEqual(self.dialog.search.accessibleName(), "Search settings")
        self.assertEqual(self.dialog.search.placeholderText(), "Search settings")


if __name__ == "__main__":
    unittest.main()
