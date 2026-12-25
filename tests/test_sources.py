from __future__ import annotations

import unittest
from datetime import date
from pathlib import Path
from typing import Any

from tools.pack_watcher.models import (
    CharacterEntry,
    PackOverride,
    PackState,
    WikiRosterConfig,
    WikiVersionConfig,
)
from tools.pack_watcher.sources import is_known_character
from tools.pack_watcher.sources.mediawiki import fetch_wiki_roster, fetch_wiki_version
from tools.pack_watcher.sources.steam import extract_steam_characters, extract_steam_version


class _FakeHttpClient:
    def __init__(self, responses: dict[str, Any]) -> None:
        self._responses = responses

    def get_json(self, url: str, params: dict[str, Any] | None = None) -> Any:
        key = f"{url}:{params.get('action')}:{params.get('page') or params.get('apprefix') or ''}"
        return self._responses[key]


def _make_pack(
    *,
    pack_id: str = "guilty-gear-strive",
    version: str = "2.04",
    chars: tuple[CharacterEntry, ...] = (
        CharacterEntry("Sol Badguy", "sol-badguy"),
        CharacterEntry("Ramlethal", "ramlethal"),
        CharacterEntry("A.B.A", "aba"),
    ),
    override: PackOverride | None = None,
) -> PackState:
    return PackState(
        pack_id=pack_id,
        name="Guilty Gear -Strive-",
        game_version=version,
        steam_app_id=1384160,
        pack_dir=Path("/tmp") / pack_id,
        manifest_path=Path("/tmp") / pack_id / "manifest.json",
        characters=chars,
        override=override or PackOverride(),
    )


class TestSources(unittest.TestCase):
    def test_known_character_matching(self) -> None:
        pack = _make_pack(override=PackOverride(ignore_characters=("Test Dummy",)))
        self.assertTrue(is_known_character("Sol Badguy", pack))
        self.assertTrue(is_known_character("Ramlethal Valentine", pack))
        self.assertTrue(is_known_character("ABA", pack))
        self.assertTrue(is_known_character("Test Dummy", pack))
        self.assertFalse(is_known_character("Ragna the Bloodedge", pack))

    def test_generic_character_matching_without_aliases(self) -> None:
        pack = _make_pack(
            chars=(
                CharacterEntry("Yuki Terumi", "terumi"),
                CharacterEntry("Mu-12", "mu-12"),
                CharacterEntry("Nu-13", "nu-13"),
                CharacterEntry("Lambda-11", "lambda-11"),
                CharacterEntry("Goku (Super Saiyan 4, DAIMA)", "goku-super-saiyan-4-daima"),
                CharacterEntry("Hinako Shijou", "hinako-shijou"),
                CharacterEntry("B.B. Hood", "bb-hood"),
                CharacterEntry("Roa", "roa"),
                CharacterEntry("Gran", "gran"),
            )
        )
        for variant in (
            "Yuuki Terumi",
            "μ-No.12-",
            "ν-No.13-",
            "ᴧ-No.11-",
            "Goku (SS4, DAIMA)",
            "Hinako Shijo",
            "Baby Bonnie Hood",
            "Michael Roa Valdamjong",
            "Gran (EX)",
        ):
            self.assertTrue(is_known_character(variant, pack), f"Expected match for {variant!r}")
        self.assertFalse(is_known_character("Completely New Fighter", pack))

    def test_steam_version_and_character_extraction(self) -> None:
        pack = _make_pack()
        news = [
            {
                "title": "[Ver. 2.05] Patch Notes (December 22, 2026)",
                "contents": "Balance adjustments.",
                "url": "https://steam.example/205",
                "date": 1797900000,
                "feed_type": 1,
            },
            {
                "title": 'GGST Season5 DLC Character #3 "Ragna the Bloodedge" Available Now!',
                "contents": "Ragna joins.",
                "url": "https://steam.example/ragna",
                "date": 1797800000,
                "feed_type": 1,
            },
        ]
        ver = extract_steam_version(pack, news)
        self.assertIsNotNone(ver)
        self.assertEqual(ver.version, "2.05")

        chars = extract_steam_characters(pack, news, today=date(2026, 12, 25))
        self.assertEqual([c.slug for c in chars], ["ragna-the-bloodedge"])
        self.assertTrue(chars[0].released)

    def test_steam_upcoming_vs_live_characters(self) -> None:
        pack = _make_pack(pack_id="street-fighter-6", version="12.17.2026", chars=())
        news = [
            {
                "title": "The third Year 4 character, Tifa, arrives on January 26, 2027!",
                "contents": "Tifa arrives on January 26, 2027.",
                "url": "https://steam.example/tifa",
                "date": 1797000000,
                "feed_type": 1,
            },
            {
                "title": "Patch 5.0 is LIVE: Tagah breaks free!",
                "contents": "Tagah joins now.",
                "url": "https://steam.example/tagah",
                "date": 1797800000,
                "feed_type": 1,
            },
        ]
        chars = {c.slug: c for c in extract_steam_characters(pack, news, today=date(2026, 12, 25))}
        self.assertIn("tifa", chars)
        self.assertFalse(chars["tifa"].released)
        self.assertEqual(chars["tifa"].release_date, "2027-01-26")
        self.assertIn("tagah", chars)
        self.assertTrue(chars["tagah"].released)

    def test_mediawiki_roster_and_version(self) -> None:
        pack = _make_pack(
            pack_id="2xko",
            version="1.3.1",
            chars=(CharacterEntry("Ahri", "ahri"), CharacterEntry("Ekko", "ekko")),
            override=PackOverride(
                wiki_roster=WikiRosterConfig(
                    api_url="https://wiki.example/api.php",
                    target="Champions",
                    page_base_url="https://wiki.example",
                ),
                wiki_version=WikiVersionConfig(
                    api_url="https://wiki.example/api.php",
                    prefix="Patch ",
                    page_base_url="https://wiki.example",
                ),
            ),
        )
        client = _FakeHttpClient(
            {
                "https://wiki.example/api.php:parse:Champions": {
                    "parse": {
                        "links": [
                            {"ns": 0, "exists": "", "*": "Ahri"},
                            {"ns": 0, "exists": "", "*": "Controls"},
                            {"ns": 0, "exists": "", "*": "Katarina"},
                        ]
                    }
                },
                "https://wiki.example/api.php:query:Patch ": {
                    "query": {
                        "allpages": [
                            {"title": "Patch 1.3.1"},
                            {"title": "Patch 1.3.3b"},
                        ]
                    }
                },
            }
        )
        roster = fetch_wiki_roster(client, pack)  # type: ignore[arg-type]
        self.assertEqual([c.slug for c in roster], ["katarina"])

        ver = fetch_wiki_version(client, pack)  # type: ignore[arg-type]
        self.assertIsNotNone(ver)
        self.assertEqual(ver.version, "1.3.3b")


if __name__ == "__main__":
    unittest.main()
