from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

# Default download directory location if NEXUS_DOWNLOAD_DIR environment variable is not explicitly set
DEFAULT_DOWNLOAD_DIR = Path.home() / "Downloads"
DEFAULT_US_LOCATIONS = ("chicago", "los_angeles", "miami")


# Helper function to return the first populated environment variable from a list of fallback keys
def first_env(*keys: str) -> str:
    """Returns the first non-empty environment variable matching any of the given keys."""
    for key in keys:
        value = os.environ.get(key, "").strip()
        if value:
            return value
    return ""


# Helper function to split comma-separated values from environment variables into clean string tuples
def split_csv(raw: str) -> tuple[str, ...]:
    """Splits a comma-separated string into a clean tuple of trimmed strings."""
    return tuple(part.strip() for part in raw.split(",") if part.strip())


# Configuration container holding API keys, download directories, and search limits for Minecraft-MCP
@dataclass(frozen=True)
class Config:
    api_key: str
    thunderstore_api_key: str
    curseforge_api_key: str
    modrinth_api_key: str
    steam_api_key: str
    country: str
    preferred_locations: tuple[str, ...]
    download_dir: Path
    max_result_chars: int

    @staticmethod
    def load() -> Config:
        """Loads configuration options from environment variables with sensible defaults."""
        api_key = first_env("NEXUS_API_KEY", "NEXUSMODS_API_KEY", "nexus_api_key")
        country = os.environ.get("NEXUS_COUNTRY", "US").strip().upper() or "US"
        preferred = split_csv(os.environ.get("NEXUS_PREFERRED_LOCATIONS", ""))
        if country == "US" and not preferred:
            preferred = DEFAULT_US_LOCATIONS
        download_dir = Path(os.environ.get("NEXUS_DOWNLOAD_DIR", str(DEFAULT_DOWNLOAD_DIR))).expanduser()

        return Config(
            api_key=api_key,
            thunderstore_api_key=os.environ.get("THUNDERSTORE_API_KEY", "").strip(),
            curseforge_api_key=os.environ.get("CURSEFORGE_API_KEY", "").strip(),
            modrinth_api_key=os.environ.get("MODRINTH_API_KEY", "").strip(),
            steam_api_key=os.environ.get("STEAM_API_KEY", "").strip(),
            country=country,
            preferred_locations=tuple(preferred),
            download_dir=download_dir,
            max_result_chars=int(os.environ.get("NEXUS_MCP_MAX_RESULT_CHARS", "16000")),
        )
