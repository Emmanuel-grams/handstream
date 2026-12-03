"""Telling an installed copy about a new version: what is asked, and what the answer means."""

import email.message
import time
import unittest
import urllib.error
from unittest import mock

from handstream.core import updates


def redirect_to(location: str, code: int = 302) -> mock.Mock:
    """An opener whose answer is GitHub's: a redirect, not followed."""
    headers = email.message.Message()
    headers["Location"] = location
    opener = mock.Mock()
    opener.open.side_effect = urllib.error.HTTPError(updates.LATEST, code, "Found", headers, None)
    return opener


class VersionTests(unittest.TestCase):
    def test_version_numbers(self) -> None:
        self.assertEqual(updates.parse_version("v0.2.0"), (0, 2, 0))
        self.assertEqual(updates.parse_version("1.4"), (1, 4, 0))
        self.assertIsNone(updates.parse_version("v1.0-beta"))
        self.assertIsNone(updates.parse_version("latest"))

    def test_newer(self) -> None:
        self.assertTrue(updates.is_newer("0.2.0", "0.1.1"))
        self.assertTrue(updates.is_newer("0.10.0", "0.9.9"))  # as numbers, not as text
        self.assertFalse(updates.is_newer("0.1.1", "0.1.1"))
        self.assertFalse(updates.is_newer("0.1.0", "0.1.1"))
        self.assertFalse(updates.is_newer("nonsense", "0.1.1"))

    def test_once_a_day(self) -> None:
        now = time.time()
        self.assertTrue(updates.due(0.0, now))
        self.assertFalse(updates.due(now - 3600, now))
        self.assertTrue(updates.due(now - 25 * 3600, now))
        self.assertTrue(updates.due(now + 3600, now))  # a clock set back: ask again rather than never

    def test_release_page(self) -> None:
        self.assertEqual(updates.release_page("0.2.0"), "https://github.com/Emmanuel-grams/handstream/releases/tag/v0.2.0")


class LatestVersionTests(unittest.TestCase):
    def ask(self, opener: mock.Mock) -> str:
        with mock.patch.object(updates.urllib.request, "build_opener", return_value=opener):
            return updates.latest_version()

    def test_the_answer_is_where_github_points(self) -> None:
        opener = redirect_to("https://github.com/Emmanuel-grams/handstream/releases/tag/v0.3.1")
        self.assertEqual(self.ask(opener), "0.3.1")
        request = opener.open.call_args.args[0]
        self.assertEqual(request.get_method(), "HEAD")  # only the headers: no page, no download
        self.assertEqual(request.full_url, updates.LATEST)
        self.assertEqual(set(request.headers), {"User-agent"})  # nothing else about this PC
        self.assertTrue(request.headers["User-agent"].startswith("Handstream/"))

    def test_anything_unexpected_is_no_answer(self) -> None:
        for location in (
            "https://example.com/Emmanuel-grams/handstream/releases/tag/v9.0.0",  # another site
            "https://github.com/Emmanuel-grams/handstream/releases",  # no release at all
            "https://github.com/Emmanuel-grams/handstream/releases/tag/nightly",  # not a version
        ):
            with self.subTest(location=location), self.assertRaises(ValueError):
                self.ask(redirect_to(location))

    def test_github_failing_is_no_answer(self) -> None:
        opener = mock.Mock()
        opener.open.side_effect = urllib.error.HTTPError(updates.LATEST, 503, "Unavailable", email.message.Message(), None)
        with self.assertRaises(urllib.error.HTTPError):
            self.ask(opener)


if __name__ == "__main__":
    unittest.main()
