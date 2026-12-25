from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class WikiRosterConfig:
    api_url: str
    target: str
    prefix: str = ""
    page_base_url: str = ""
    character_template: str = ""
    required_subpage: str = ""


@dataclass(frozen=True)
class WikiVersionConfig:
    api_url: str
    prefix: str
    page_base_url: str = ""


@dataclass(frozen=True)
class PackOverride:
    wiki_roster: WikiRosterConfig | None = None
    wiki_version: WikiVersionConfig | None = None
    ignore_characters: tuple[str, ...] = ()


@dataclass(frozen=True)
class CharacterEntry:
    name: str
    slug: str
    dlc: bool = False


@dataclass(frozen=True)
class PackState:
    pack_id: str
    name: str
    game_version: str
    steam_app_id: int | None
    pack_dir: Path
    manifest_path: Path
    characters: tuple[CharacterEntry, ...]
    override: PackOverride = field(default_factory=PackOverride)


@dataclass(frozen=True)
class VersionCandidate:
    version: str
    source_name: str
    source_url: str
    title: str


@dataclass(frozen=True)
class CharacterCandidate:
    name: str
    slug: str
    dlc: bool
    source_name: str
    source_url: str
    wiki_api_url: str | None = None
    wiki_page: str | None = None
    portrait_url: str | None = None
    released: bool = True
    release_date: str | None = None


@dataclass
class PackAnalysis:
    pack: PackState
    version_update: VersionCandidate | None = None
    new_characters: list[CharacterCandidate] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def has_changes(self) -> bool:
        return self.version_update is not None or bool(self.new_characters)


@dataclass
class ApplyResult:
    pack_id: str
    version_updated_to: str | None = None
    added_characters: list[CharacterCandidate] = field(default_factory=list)
    pending_characters: list[CharacterCandidate] = field(default_factory=list)
    upcoming_characters: list[CharacterCandidate] = field(default_factory=list)
    files_changed: bool = False
    warnings: list[str] = field(default_factory=list)
