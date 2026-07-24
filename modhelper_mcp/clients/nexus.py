from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from modhelper_mcp.core.config import Config
from modhelper_mcp.core.utils import (
    clamp,
    download_uri,
    filename_from_uri,
    normalize_terms,
    rank_links,
    safe_filename,
    sanitize_account,
    unique_path,
)

API_ROOT = "https://api.nexusmods.com/v1"


class NexusClient:
    """Client wrapper for Nexus Mods API v1 endpoints."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self._account: dict[str, Any] | None = None

    def validate_api_key(self) -> dict[str, Any]:
        """Validates configured Nexus API key."""
        account = self.request("/users/validate.json")
        if not isinstance(account, dict):
            raise RuntimeError("Unexpected validation response from Nexus Mods API")
        self._account = account
        return sanitize_account(account)

    def find_games(self, query: str = "", limit: int = 20, include_unapproved: bool = False) -> list[dict[str, Any]]:
        """Searches Nexus Mods supported game domains."""
        params = {"include_unapproved": str(bool(include_unapproved)).lower()}
        games = self.request("/games.json", params)
        if not isinstance(games, list):
            raise RuntimeError("Unexpected games response from Nexus Mods API")
        terms = normalize_terms(query)
        matches: list[dict[str, Any]] = []
        for game in games:
            haystack = " ".join(str(game.get(key, "")) for key in ("name", "domain_name", "genre")).lower()
            if terms and not all(term in haystack for term in terms):
                continue
            matches.append(slim_game(game))
            if len(matches) >= clamp(limit, 1, 100):
                break
        return matches

    def search_mods(
        self,
        game_domain_name: str,
        query: str = "",
        limit: int = 20,
        include_updated_periods: bool = True,
    ) -> dict[str, Any]:
        """Searches mods within a specified Nexus game domain."""
        feeds: list[tuple[str, str, dict[str, str] | None]] = [
            ("trending", f"/games/{quote(game_domain_name)}/mods/trending.json", None),
            ("latest_added", f"/games/{quote(game_domain_name)}/mods/latest_added.json", None),
            ("latest_updated", f"/games/{quote(game_domain_name)}/mods/latest_updated.json", None),
        ]
        if include_updated_periods:
            for period in ("1d", "1w", "1m"):
                feeds.append((f"updated_{period}", f"/games/{quote(game_domain_name)}/mods/updated.json", {"period": period}))

        terms = normalize_terms(query)
        seen: set[int] = set()
        matches: list[dict[str, Any]] = []
        errors: list[dict[str, str]] = []
        max_matches = clamp(limit, 1, 100)
        for feed_name, path, params in feeds:
            try:
                mods = self.request(path, params)
            except RuntimeError as exc:
                errors.append({"feed": feed_name, "error": str(exc)})
                continue
            if not isinstance(mods, list):
                continue
            for mod in mods:
                mod_id = int(mod.get("mod_id") or mod.get("id") or 0)
                if mod_id in seen:
                    continue
                haystack = mod_text(mod)
                if terms and not all(term in haystack for term in terms):
                    continue
                slim = slim_mod(mod)
                slim["matched_feed"] = feed_name
                matches.append(slim)
                seen.add(mod_id)
                if len(matches) >= max_matches:
                    return search_payload(game_domain_name, query, matches, errors)
        return search_payload(game_domain_name, query, matches, errors)

    def get_mod(self, game_domain_name: str, mod_id: int) -> dict[str, Any]:
        """Retrieves detailed metadata for a specific Nexus mod."""
        mod = self.request(f"/games/{quote(game_domain_name)}/mods/{int(mod_id)}.json")
        if not isinstance(mod, dict):
            raise RuntimeError("Unexpected mod response from Nexus Mods API")
        return mod

    def list_mod_files(self, game_domain_name: str, mod_id: int, category: str = "") -> dict[str, Any]:
        """Lists downloadable files for a specific Nexus mod."""
        params = {"category": category} if category else None
        files = self.request(f"/games/{quote(game_domain_name)}/mods/{int(mod_id)}/files.json", params)
        if not isinstance(files, dict):
            raise RuntimeError("Unexpected files response from Nexus Mods API")
        return files

    def get_download_links(self, game_domain_name: str, mod_id: int, file_id: int) -> dict[str, Any]:
        """Resolves mirror download links for a specific file."""
        links = self._download_links(game_domain_name, mod_id, file_id)
        account = self.account()
        ranked = rank_links(links, account, self.config.country, self.config.preferred_locations)
        return {
            "game_domain_name": game_domain_name,
            "mod_id": int(mod_id),
            "file_id": int(file_id),
            "account": sanitize_account(account),
            "country": self.config.country,
            "preferred_locations": list(self.config.preferred_locations),
            "links": ranked,
        }

    def download_mod_file(
        self,
        game_domain_name: str,
        mod_id: int,
        file_id: int,
        output_dir: str = "",
        filename: str = "",
    ) -> dict[str, Any]:
        """Downloads a mod file from optimal mirror."""
        link_payload = self.get_download_links(game_domain_name, mod_id, file_id)
        links = link_payload["links"]
        if not links:
            raise RuntimeError("No official Nexus download links were returned for this file")
        selected = links[0]
        target_dir = Path(output_dir).expanduser() if output_dir else self.config.download_dir
        target_dir.mkdir(parents=True, exist_ok=True)
        target_name = filename or filename_from_uri(selected["URI"]) or f"{game_domain_name}-{mod_id}-{file_id}.download"
        target_path = unique_path(target_dir / safe_filename(target_name))
        started = time.time()
        size = download_uri(selected["URI"], target_path)
        return {
            "downloaded": str(target_path),
            "bytes": size,
            "duration_seconds": round(time.time() - started, 2),
            "selected_mirror": {key: selected[key] for key in selected if key != "URI"},
            "selection_reason": selected.get("selection_reason", ""),
        }

    def account(self) -> dict[str, Any]:
        """Fetches and caches current account validation data."""
        if self._account is None:
            account = self.request("/users/validate.json")
            if not isinstance(account, dict):
                raise RuntimeError("Unexpected validation response from Nexus Mods API")
            self._account = account
        return self._account

    def _download_links(self, game_domain_name: str, mod_id: int, file_id: int) -> list[dict[str, Any]]:
        links = self.request(f"/games/{quote(game_domain_name)}/mods/{int(mod_id)}/files/{int(file_id)}/download_link.json")
        if not isinstance(links, list):
            raise RuntimeError("Unexpected download link response from Nexus Mods API")
        return [dict(link) for link in links if isinstance(link, dict) and link.get("URI")]

    def request(self, path: str, params: dict[str, Any] | None = None) -> Any:
        if not self.config.api_key:
            raise RuntimeError("Missing Nexus Mods API key. Set NEXUS_API_KEY, NEXUSMODS_API_KEY, or nexus_api_key.")
        query = f"?{urlencode(params)}" if params else ""
        url = f"{API_ROOT}{path}{query}"
        req = Request(
            url,
            headers={
                "apikey": self.config.api_key,
                "Accept": "application/json",
                "User-Agent": "minecraft-mcp/0.1.0",
            },
        )
        try:
            with urlopen(req, timeout=60) as resp:
                body = resp.read()
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:1000]
            raise RuntimeError(f"Nexus API HTTP {exc.code} for {path}: {detail}") from exc
        except URLError as exc:
            raise RuntimeError(f"Nexus API request failed for {path}: {exc}") from exc
        return json.loads(body.decode("utf-8"))


def slim_game(game: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": game.get("id"),
        "name": game.get("name"),
        "domain_name": game.get("domain_name"),
        "genre": game.get("genre"),
        "mods": game.get("mods"),
        "downloads": game.get("downloads"),
        "nexusmods_url": game.get("nexusmods_url"),
    }


def slim_mod(mod: dict[str, Any]) -> dict[str, Any]:
    keys = (
        "mod_id",
        "name",
        "summary",
        "version",
        "author",
        "category_id",
        "endorsement_count",
        "download_count",
        "updated_time",
        "mod_downloads",
        "domain_name",
        "nexusmods_url",
    )
    return {key: mod.get(key) for key in keys if key in mod}


def search_payload(game_domain_name: str, query: str, matches: list[dict[str, Any]], errors: list[dict[str, str]]) -> dict[str, Any]:
    note = "Nexus Mods API v1 does not expose broad full-text mod search; searched official mod feeds only."
    return {"game_domain_name": game_domain_name, "query": query, "note": note, "matches": matches, "errors": errors}


def mod_text(mod: dict[str, Any]) -> str:
    fields = ("name", "summary", "description", "author", "version")
    return " ".join(str(mod.get(field, "")) for field in fields).lower()
