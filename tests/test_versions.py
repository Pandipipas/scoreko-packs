from __future__ import annotations

import unittest

from tools.pack_watcher.versions import (
    extract_version_from_announcement,
    infer_scheme,
    is_newer_version,
    parse_natural_date,
)


class TestVersions(unittest.TestCase):
    def test_infer_scheme(self) -> None:
        self.assertEqual(infer_scheme("12.17.2026"), "mmddyyyy")
        self.assertEqual(infer_scheme("2.04"), "dotted")
        self.assertEqual(infer_scheme("1.3.3b"), "dotted")
        self.assertEqual(infer_scheme("3.03.06"), "dotted")
        self.assertEqual(infer_scheme("TBD"), "tbd")

    def test_is_newer_dotted_and_suffix(self) -> None:
        self.assertTrue(is_newer_version("2.04", "2.05"))
        self.assertTrue(is_newer_version("1.8.2", "1.8.2.1"))
        self.assertTrue(is_newer_version("1.3.3", "1.3.3b"))
        self.assertTrue(is_newer_version("1.3.3b", "1.3.3c"))
        self.assertTrue(is_newer_version("3.03.06", "3.04.00"))
        self.assertFalse(is_newer_version("2.04", "2.04"))
        self.assertFalse(is_newer_version("2.04", "2.03"))
        self.assertFalse(is_newer_version("1.8.2", "2026.01"))

    def test_is_newer_mmddyyyy(self) -> None:
        self.assertTrue(is_newer_version("12.17.2026", "12.22.2026"))
        self.assertTrue(is_newer_version("12.17.2026", "01.10.2027"))
        self.assertFalse(is_newer_version("12.17.2026", "12.17.2026"))
        self.assertFalse(is_newer_version("12.17.2026", "11.30.2026"))

    def test_is_newer_tbd(self) -> None:
        self.assertTrue(is_newer_version("TBD", "1.0"))
        self.assertTrue(is_newer_version("TBD", "05.01.2027"))
        self.assertFalse(is_newer_version("TBD", "TBD"))

    def test_extract_from_announcements(self) -> None:
        self.assertEqual(
            extract_version_from_announcement(
                "[Ver. 2.05] Patch Notes (December 22, 2026)",
                "",
                current_version="2.04",
            ),
            "2.05",
        )
        self.assertEqual(
            extract_version_from_announcement(
                "Patch 1.8.2.1 Notes",
                "",
                current_version="1.8.2",
            ),
            "1.8.2.1",
        )
        self.assertEqual(
            extract_version_from_announcement(
                "Invincible VS Hotfix - Dec 17, 2026",
                "",
                current_version="12.08.2026",
            ),
            "12.17.2026",
        )
        self.assertIsNone(
            extract_version_from_announcement(
                "[Ver.2.04] Known Issues (December 18, 2026)",
                "",
                current_version="2.04",
            )
        )
        self.assertIsNone(
            extract_version_from_announcement(
                "Season 3 Pass 50% Off Sale!",
                "Version 9.9 available",
                current_version="2.04",
            )
        )

    def test_parse_natural_date(self) -> None:
        self.assertEqual(parse_natural_date("Arrives May 5, 2026"), (2026, 5, 5))
        self.assertEqual(parse_natural_date("Update Sept. 14th, 2026"), (2026, 9, 14))
        self.assertEqual(parse_natural_date("Patch December 22, 2026"), (2026, 12, 22))
        self.assertIsNone(parse_natural_date("Invalid Feb 30, 2026"))


if __name__ == "__main__":
    unittest.main()
