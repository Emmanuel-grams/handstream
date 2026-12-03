"""The EG colours stay readable: words 4.5:1 on what they sit on, icons and focus rings 3:1."""

import unittest

from PySide6.QtGui import QColor

from handstream.ui import eg, theme


def solid(colour: str, on: str) -> str:
    """A colour as it shows on a background (rgba() as the style sheets write it)."""
    if not colour.startswith("rgba"):
        return colour
    r, g, b, a = (float(v) for v in colour[5:-1].split(","))
    a = a if a <= 1 else a / 255
    return eg.blend(QColor(on), QColor(int(r), int(g), int(b)), a).name()


class ThemeTests(unittest.TestCase):
    def test_words_and_icons_are_readable(self) -> None:
        ratio = theme.contrast_ratio
        for t in (theme.DARK, theme.LIGHT):
            with self.subTest(theme=t.name):
                for words in (t.text, t.text2, t.muted, t.link):
                    self.assertGreaterEqual(ratio(words, t.window), 4.5, words)
                    self.assertGreaterEqual(ratio(words, t.panel), 4.5, words)
                self.assertGreaterEqual(ratio(t.accent_text, t.accent), 4.5)  # the orange button's words
                self.assertGreaterEqual(ratio(t.accent_text, t.accent_hover), 4.5)
                self.assertGreaterEqual(ratio(t.seg_on, t.seg_on_bg), 4.5)
                self.assertGreaterEqual(ratio(t.link, t.tip_bg), 4.5)  # a toast's action
                for icon in (t.icon, t.icon_hover):
                    self.assertGreaterEqual(ratio(icon, t.panel), 3)
                    self.assertGreaterEqual(ratio(icon, t.raised), 3)
                self.assertGreaterEqual(ratio(t.icon_on, solid(t.on_bg, t.panel)), 3)  # a button that is on
                self.assertGreaterEqual(ratio(t.icon_on, solid(t.on_bg_hover, t.panel)), 3)
                self.assertGreaterEqual(ratio(t.icon_on, t.float_on_bg), 3)
                self.assertGreaterEqual(ratio(t.focus, t.panel), 3)  # the focus ring

    def test_the_family_colours(self) -> None:
        """The same orange and greys as the settings, which take EG's tokens."""
        for t in (theme.DARK, theme.LIGHT):
            k = eg.tokens(t)
            with self.subTest(theme=t.name):
                self.assertEqual(t.accent, k.accent.name())
                self.assertEqual(t.panel, k.panel.name())
                self.assertEqual(t.window, k.window.name())
                self.assertEqual(t.text, k.text.name())
                self.assertEqual(t.text2, k.text2.name())
                self.assertEqual(t.accent_text, k.on_accent.name())

    def test_high_contrast_is_windows_own(self) -> None:
        from PySide6.QtGui import QPalette

        palette = QPalette()
        for role, colour in (
            (QPalette.ColorRole.Window, "#000000"),
            (QPalette.ColorRole.WindowText, "#ffffff"),
            (QPalette.ColorRole.Highlight, "#1aebff"),
            (QPalette.ColorRole.HighlightedText, "#000000"),
        ):
            palette.setColor(QPalette.ColorGroup.Active, role, QColor(colour))
        t = theme.contrast(palette)
        sheet = theme.main_style(t)
        self.assertNotIn("#ff7a3d", sheet)
        self.assertIn("#1aebff", sheet)
        self.assertEqual(t.field, "#000000")


if __name__ == "__main__":
    unittest.main()
