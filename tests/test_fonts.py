"""The window's words are in EG Tessel, which the installed app carries with its licence (SIL OFL 1.1), and in
Segoe UI if it can't be loaded. Its files live in the EG font family, never in this repository."""

import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PySide6.QtCore import QSettings
from PySide6.QtGui import QFont, QFontInfo
from PySide6.QtWidgets import QApplication, QLabel

import handstream
from handstream.backends import simulated
from handstream.core.session import Session
from handstream.ui import eg, fonts, main_window, theme
from tests.test_app import APP, PrivateClipboard
from tools import bundle_font, collect_licences

NOT_HERE = "the EG font family isn't beside the project on this PC"
OFL = (
    'Copyright (c) 2026 EG,\nwith Reserved Font Name "EG Tessel".\n\n'
    "This Font Software is licensed under the SIL Open Font License, Version 1.1.\n"
)


def font_family(folder: Path, files=fonts.FILES, licence=OFL) -> Path:
    """A stand-in for fonts\\EG-Tessel: the TTF folder and OFL.txt."""
    (folder / "TTF").mkdir()
    for name in files:
        (folder / "TTF" / name).write_bytes(b"font " + name.encode())
    (folder / "OFL.txt").write_text(licence, encoding="utf-8")
    return folder


class FontTests(unittest.TestCase):
    def test_no_font_file_is_in_the_repository(self) -> None:
        package = Path(handstream.__file__).parent
        found = [path for pattern in ("*.ttf", "*.otf", "*.ttc", "*.woff", "*.woff2") for path in package.rglob(pattern)]
        self.assertEqual(found, [])  # the EG font family is its home; the build copies it into the app

    def test_the_installed_app_looks_next_to_itself(self) -> None:
        program = Path(r"C:\Programs\Handstream\Handstream.exe")
        with mock.patch.object(sys, "frozen", True, create=True), mock.patch.object(sys, "executable", str(program)):
            self.assertEqual(fonts.folder(), program.parent / "fonts")
        self.assertEqual(fonts.folder(), fonts.FONT_FAMILY / "TTF")  # from source: the EG font family

    @unittest.skipUnless(fonts.available(), NOT_HERE)
    def test_eg_tessel_when_it_is_there(self) -> None:
        self.assertEqual(len(fonts.FILES), 5)
        self.assertEqual(fonts.family(), fonts.FAMILY)

    def test_segoe_ui_when_it_isnt(self) -> None:
        with tempfile.TemporaryDirectory() as empty, mock.patch.object(fonts, "folder", lambda: Path(empty)):
            self.assertFalse(fonts.available())
            with self.assertLogs("handstream.ui.fonts", "WARNING"):
                self.assertEqual(fonts._register(), fonts.FALLBACK)

    def test_segoe_ui_when_a_file_cant_be_loaded(self) -> None:
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(fonts, "folder", lambda: Path(folder)):
            for name in fonts.FILES:
                (Path(folder) / name).write_bytes(b"not a font")
            with self.assertLogs("handstream.ui.fonts", "WARNING"):
                self.assertEqual(fonts._register(), fonts.FALLBACK)

    @unittest.skipUnless(fonts.available(), NOT_HERE)
    def test_each_weight_has_its_own_style(self) -> None:
        for weight, style in (
            (QFont.Weight.Light, "Light"),
            (QFont.Weight.Normal, "Regular"),
            (QFont.Weight.DemiBold, "SemiBold"),
            (QFont.Weight.Bold, "Bold"),
        ):
            info = QFontInfo(fonts.ui_font(13, weight))
            self.assertTrue(info.family().startswith(fonts.FAMILY), info.family())
            self.assertEqual(info.styleName(), style)  # drawn from its file, not made bolder or lighter
        italic = fonts.ui_font(13)
        italic.setItalic(True)
        self.assertEqual(QFontInfo(italic).styleName(), "Italic")  # its own italic, not a slanted Regular

    def test_the_window_and_the_settings_use_it(self) -> None:
        family = fonts.family()  # EG Tessel, or Segoe UI where it isn't
        self.assertIn(f'font-family: "{family}"', theme.main_style(theme.DARK))
        self.assertIn(f'font-family: "{family}"', eg.style_sheet(eg.tokens(theme.DARK)))
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        settings = QSettings(os.path.join(folder.name, "t.ini"), QSettings.Format.IniFormat)
        window = main_window.MainWindow(Session(lambda events: simulated.SimulatedPhone(events=events)), settings, PrivateClipboard())
        self.addCleanup(window.quit)
        window.show()
        APP.processEvents()
        self.assertEqual(QApplication.font().family(), family)  # tooltips and Qt's own dialogs too
        for label in window.findChildren(QLabel):
            if label.isVisible() and label.text() and label.objectName() != "password":
                self.assertTrue(QFontInfo(label.font()).family().startswith(family), label.objectName())


class BuildTests(unittest.TestCase):
    """build.ps1 puts EG Tessel next to Handstream.exe, with its licence and a line in the licence list."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / "source").mkdir()
        self.app = self.root / "app"
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))  # what it prints while building

    def test_the_fonts_and_their_licence_go_in(self) -> None:
        source = font_family(self.root / "source")
        self.assertTrue(bundle_font.bundle(source, self.app))
        for name in fonts.FILES:
            self.assertEqual((self.app / "fonts" / name).read_bytes(), (source / "TTF" / name).read_bytes())
        self.assertEqual((self.app / "licenses" / "OFL-1.1.txt").read_text("utf-8"), OFL)
        self.assertEqual(
            collect_licences.typeface(self.app / "licenses"),
            ["", "The typeface inside Handstream:",
             'EG Tessel  [OFL-1.1]  (OFL-1.1.txt)  Copyright (c) 2026 EG, with Reserved Font Name "EG Tessel".'],
        )

    def test_nothing_goes_in_when_a_file_is_missing(self) -> None:
        source = font_family(self.root / "source", files=fonts.FILES[:-1])
        self.assertFalse(bundle_font.bundle(source, self.app))
        self.assertFalse(self.app.exists())
        self.assertEqual(collect_licences.typeface(self.app / "licenses"), [])

    def test_only_under_its_open_licence(self) -> None:
        source = font_family(self.root / "source", licence="Private build for EG projects. Not for redistribution.\n")
        with self.assertRaises(SystemExit):
            bundle_font.bundle(source, self.app)
        self.assertFalse((self.app / "fonts").exists())


if __name__ == "__main__":
    unittest.main()
