from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, urlencode, urlparse, urlunparse
from urllib.request import Request, urlopen

from nexusmods_mcp import __version__


API_ROOT = "https://api.nexusmods.com/v1"
THUNDERSTORE_ROOT = "https://thunderstore.io"
CURSEFORGE_ROOT = "https://api.curseforge.com"
MODRINTH_ROOT = "https://api.modrinth.com/v2"
STEAM_API_ROOT = "https://api.steampowered.com"
PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DOWNLOAD_DIR = PROJECT_ROOT / "downloads"
MIRROR_COUNTRIES = {
    "amsterdam": "NL",
    "prague": "CZ",
    "chicago": "US",
    "los angeles": "US",
    "la": "US",
    "miami": "US",
    "dallas": "US",
    "nexus cdn": "GLOBAL",
    "nexus global content delivery network": "GLOBAL",
}
DEFAULT_US_LOCATIONS = ("Chicago", "Dallas", "Los Angeles", "Miami")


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
    def load() -> "Config":
        api_key = first_env("NEXUS_API_KEY", "NEXUSMODS_API_KEY", "nexux_api_key")
        # Nexus is optional: this server is used for Minecraft mod downloads via
        # CurseForge/Modrinth far more often than Nexus, so startup no longer hard-fails
        # without a Nexus key. Nexus tools raise their own clear error at call time
        # instead, the same way CurseForgeClient.request() already does.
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


class NexusClient:
    def __init__(self, config: Config) -> None:
        self.config = config
        self._account: dict[str, Any] | None = None

    def validate_api_key(self) -> dict[str, Any]:
        account = self.request("/users/validate.json")
        if not isinstance(account, dict):
            raise RuntimeError("Unexpected validation response from Nexus Mods API")
        self._account = account
        return sanitize_account(account)

    def find_games(self, query: str = "", limit: int = 20, include_unapproved: bool = False) -> list[dict[str, Any]]:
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
        mod = self.request(f"/games/{quote(game_domain_name)}/mods/{int(mod_id)}.json")
        if not isinstance(mod, dict):
            raise RuntimeError("Unexpected mod response from Nexus Mods API")
        return mod

    def list_mod_files(self, game_domain_name: str, mod_id: int, category: str = "") -> dict[str, Any]:
        params = {"category": category} if category else None
        files = self.request(f"/games/{quote(game_domain_name)}/mods/{int(mod_id)}/files.json", params)
        if not isinstance(files, dict):
            raise RuntimeError("Unexpected files response from Nexus Mods API")
        return files

    def get_download_links(self, game_domain_name: str, mod_id: int, file_id: int) -> dict[str, Any]:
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
        if self._account is None:
            account = self.request("/users/validate.json")
            if not isinstance(account, dict):
                raise RuntimeError("Unexpected validation response from Nexus Mods API")
            self._account = account
        return self._account

    def _download_links(self, game_domain_name: str, mod_id: int, file_id: int) -> list[dict[str, Any]]:
        links = self.request(
            f"/games/{quote(game_domain_name)}/mods/{int(mod_id)}/files/{int(file_id)}/download_link.json"
        )
        if not isinstance(links, list):
            raise RuntimeError("Unexpected download link response from Nexus Mods API")
        return [dict(link) for link in links if isinstance(link, dict) and link.get("URI")]

    def request(self, path: str, params: dict[str, Any] | None = None) -> Any:
        if not self.config.api_key:
            raise RuntimeError(
                "Missing Nexus Mods API key. Set NEXUS_API_KEY, NEXUSMODS_API_KEY, or nexux_api_key."
            )
        query = f"?{urlencode(params)}" if params else ""
        url = f"{API_ROOT}{path}{query}"
        req = Request(
            url,
            headers={
                "apikey": self.config.api_key,
                "Accept": "application/json",
                "User-Agent": "nexusmods-mcp/0.1.0",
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


class ThunderstoreClient:
    def __init__(self, config: Config) -> None:
        self.config = config

    def list_communities(self, query: str = "", limit: int = 20) -> dict[str, Any]:
        terms = normalize_terms(query)
        matches: list[dict[str, Any]] = []
        cursor = ""
        pages_scanned = 0
        next_url = None
        max_matches = clamp(limit, 1, 100)
        while pages_scanned < 20 and len(matches) < max_matches:
            payload = self.request("/api/experimental/community/", {"cursor": cursor} if cursor else None)
            next_url = payload.get("next") if isinstance(payload, dict) else None
            for community in page_results(payload):
                haystack = json.dumps(community, ensure_ascii=False).lower()
                if terms and not all(term in haystack for term in terms):
                    continue
                matches.append(community)
                if len(matches) >= max_matches:
                    break
            pages_scanned += 1
            cursor = cursor_from_next(next_url)
            if not cursor:
                break
        return {
            "query": query,
            "matches": matches,
            "pages_scanned": pages_scanned,
            "api_key_configured": bool(self.config.thunderstore_api_key),
        }

    def search_packages(
        self, query: str = "", community: str = "", limit: int = 20, cursor: str = ""
    ) -> dict[str, Any]:
        path = "/api/experimental/package/"
        params = {"cursor": cursor} if cursor else None
        terms = normalize_terms(query)
        matches: list[dict[str, Any]] = []
        next_url = None
        pages_scanned = 0
        max_matches = clamp(limit, 1, 100)
        while pages_scanned < 20 and len(matches) < max_matches:
            params = {"cursor": cursor} if cursor else None
            payload = self.request(path, params)
            next_url = payload.get("next") if isinstance(payload, dict) else None
            for package in page_results(payload):
                haystack = thunderstore_package_text(package)
                if community and community.lower() not in haystack:
                    continue
                if terms and not all(term in haystack for term in terms):
                    continue
                matches.append(slim_thunderstore_package(package))
                if len(matches) >= max_matches:
                    break
            pages_scanned += 1
            cursor = cursor_from_next(next_url)
            if not cursor:
                break
        return {
            "query": query,
            "community": community,
            "next": next_url,
            "pages_scanned": pages_scanned,
            "matches": matches,
        }

    def get_package(self, namespace: str, name: str) -> dict[str, Any]:
        payload = self.request(f"/api/experimental/package/{quote(namespace)}/{quote(name)}/")
        if not isinstance(payload, dict):
            raise RuntimeError("Unexpected Thunderstore package response")
        return payload

    def get_package_version(self, namespace: str, name: str, version: str) -> dict[str, Any]:
        payload = self.request(f"/api/experimental/package/{quote(namespace)}/{quote(name)}/{quote(version)}/")
        if not isinstance(payload, dict):
            raise RuntimeError("Unexpected Thunderstore package version response")
        return payload

    def download_package(
        self,
        namespace: str,
        name: str,
        version: str = "",
        output_dir: str = "",
        filename: str = "",
    ) -> dict[str, Any]:
        version_payload = self.get_package_version(namespace, name, version) if version else self.latest_version(namespace, name)
        download_url = str(version_payload.get("download_url", ""))
        if not download_url:
            raise RuntimeError("Thunderstore package version did not include download_url")
        target_dir = Path(output_dir).expanduser() if output_dir else self.config.download_dir / "thunderstore"
        target_dir.mkdir(parents=True, exist_ok=True)
        target_name = filename or filename_from_uri(download_url) or f"{namespace}-{name}-{version_payload.get('version_number', 'latest')}.zip"
        target_path = unique_path(target_dir / safe_filename(target_name))
        started = time.time()
        size = download_uri(download_url, target_path)
        return {
            "downloaded": str(target_path),
            "bytes": size,
            "duration_seconds": round(time.time() - started, 2),
            "namespace": namespace,
            "name": name,
            "version": version_payload.get("version_number", version),
            "download_url": download_url,
        }

    def latest_version(self, namespace: str, name: str) -> dict[str, Any]:
        package = self.get_package(namespace, name)
        latest = package.get("latest")
        if not isinstance(latest, dict):
            raise RuntimeError("Thunderstore package did not include latest version metadata")
        return latest

    def request(self, path: str, params: dict[str, Any] | None = None) -> Any:
        query = f"?{urlencode(params)}" if params else ""
        url = f"{THUNDERSTORE_ROOT}{path}{query}"
        headers = {"Accept": "application/json", "User-Agent": "nexusmods-mcp/0.1.0"}
        if self.config.thunderstore_api_key:
            headers["Authorization"] = f"Bearer {self.config.thunderstore_api_key}"
        req = Request(url, headers=headers)
        try:
            with urlopen(req, timeout=60) as resp:
                body = resp.read()
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:1000]
            raise RuntimeError(f"Thunderstore API HTTP {exc.code} for {path}: {detail}") from exc
        except URLError as exc:
            raise RuntimeError(f"Thunderstore API request failed for {path}: {exc}") from exc
        return json.loads(body.decode("utf-8"))


class CurseForgeClient:
    def __init__(self, config: Config) -> None:
        self.config = config

    def list_games(self, query: str = "", limit: int = 20, index: int = 0) -> dict[str, Any]:
        terms = normalize_terms(query)
        matches: list[dict[str, Any]] = []
        page_size = 50 if terms else clamp(limit, 1, 50)
        current_index = int(index)
        pages_scanned = 0
        pagination = None
        max_matches = clamp(limit, 1, 100)
        while pages_scanned < 20 and len(matches) < max_matches:
            payload = self.request("/v1/games", {"index": current_index, "pageSize": page_size})
            pagination = payload.get("pagination")
            for game in curseforge_data_list(payload):
                haystack = json.dumps(game, ensure_ascii=False).lower()
                if terms and not all(term in haystack for term in terms):
                    continue
                matches.append(slim_curseforge_game(game))
                if len(matches) >= max_matches:
                    break
            pages_scanned += 1
            page = dict_or_empty(pagination)
            result_count = int(page.get("resultCount") or 0)
            total_count = int(page.get("totalCount") or 0)
            current_index += page_size
            if result_count <= 0 or current_index >= total_count:
                break
        return {"query": query, "matches": matches, "pagination": pagination, "pages_scanned": pages_scanned}

    def search_mods(
        self,
        game_id: int,
        query: str = "",
        class_id: int = 0,
        category_id: int = 0,
        game_version: str = "",
        loader: str = "",
        sort_field: int = 0,
        sort_order: str = "desc",
        index: int = 0,
        page_size: int = 20,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "gameId": int(game_id),
            "index": int(index),
            "pageSize": clamp(page_size, 1, 50),
        }
        if query:
            params["searchFilter"] = query
        if class_id:
            params["classId"] = int(class_id)
        if category_id:
            params["categoryId"] = int(category_id)
        if game_version:
            params["gameVersion"] = game_version
        if loader:
            # modLoaderType requires gameVersion to also be set, per CurseForge's docs
            if not game_version:
                raise RuntimeError("loader filter requires game_version to also be set")
            loader_type = self.LOADER_TYPES.get(loader.lower())
            if loader_type is None:
                raise RuntimeError(f"Unknown loader '{loader}'. Known: {', '.join(self.LOADER_TYPES)}")
            params["modLoaderType"] = loader_type
        if sort_field:
            params["sortField"] = int(sort_field)
            params["sortOrder"] = sort_order if sort_order in {"asc", "desc"} else "desc"
        payload = self.request("/v1/mods/search", params)
        return {
            "query": query,
            "game_id": int(game_id),
            "matches": [slim_curseforge_mod(mod) for mod in curseforge_data_list(payload)],
            "pagination": payload.get("pagination"),
        }

    def get_mod(self, mod_id: int) -> dict[str, Any]:
        payload = self.request(f"/v1/mods/{int(mod_id)}")
        return curseforge_data_dict(payload)

    # CurseForge modLoaderType enum: 1 Any, 2 Forge, 3 Cauldron, 4 LiteLoader,
    # 5 Fabric, 6 Quilt, 7 NeoForge
    LOADER_TYPES = {"forge": 2, "cauldron": 3, "liteloader": 4, "fabric": 5, "quilt": 6, "neoforge": 7}

    def get_mod_files(
        self,
        mod_id: int,
        game_version: str = "",
        loader: str = "",
        index: int = 0,
        page_size: int = 20,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"index": int(index), "pageSize": clamp(page_size, 1, 50)}
        if game_version:
            params["gameVersion"] = game_version
        if loader:
            loader_type = self.LOADER_TYPES.get(loader.lower())
            if loader_type is None:
                raise RuntimeError(f"Unknown loader '{loader}'. Known: {', '.join(self.LOADER_TYPES)}")
            params["modLoaderType"] = loader_type
        payload = self.request(f"/v1/mods/{int(mod_id)}/files", params)
        return {
            "mod_id": int(mod_id),
            "files": [slim_curseforge_file(file) for file in curseforge_data_list(payload)],
            "pagination": payload.get("pagination"),
        }

    def get_best_file(self, mod_id: int, game_version: str, loader: str = "") -> dict[str, Any]:
        """Resolve the single newest file matching a game version and loader, for a
        direct 'get me the right file to install' call instead of scanning a list."""
        files = self.get_mod_files(mod_id, game_version=game_version, loader=loader, page_size=50)["files"]
        if not files:
            raise RuntimeError(
                f"No CurseForge files found for mod {mod_id} matching game_version={game_version!r}, loader={loader!r}"
            )
        best = max(files, key=lambda file: file.get("fileDate") or "")
        return best

    def get_download_url(self, mod_id: int, file_id: int) -> dict[str, Any]:
        payload = self.request(f"/v1/mods/{int(mod_id)}/files/{int(file_id)}/download-url")
        url = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(url, str) or not url:
            raise RuntimeError("CurseForge did not return a download URL for this file")
        return {"mod_id": int(mod_id), "file_id": int(file_id), "download_url": url}

    def download_file(
        self,
        mod_id: int,
        file_id: int,
        output_dir: str = "",
        filename: str = "",
        replace_existing: bool = False,
    ) -> dict[str, Any]:
        payload = self.get_download_url(mod_id, file_id)
        download_url = payload["download_url"]
        target_dir = Path(output_dir).expanduser() if output_dir else self.config.download_dir / "curseforge"
        target_dir.mkdir(parents=True, exist_ok=True)
        target_name = filename or filename_from_uri(download_url) or f"curseforge-{mod_id}-{file_id}.download"

        manifest = load_manifest(target_dir)
        manifest_key = f"curseforge:{mod_id}"
        removed_old = None
        if replace_existing:
            removed_old = replace_managed_file(target_dir, manifest_key, manifest)
            target_path = target_dir / safe_filename(target_name)
        else:
            target_path = unique_path(target_dir / safe_filename(target_name))

        started = time.time()
        size = download_uri(download_url, target_path)
        manifest[manifest_key] = {"filename": target_path.name, "file_id": int(file_id), "platform": "curseforge"}
        save_manifest(target_dir, manifest)
        return {
            "downloaded": str(target_path),
            "replaced": removed_old,
            "bytes": size,
            "duration_seconds": round(time.time() - started, 2),
            "mod_id": int(mod_id),
            "file_id": int(file_id),
            "download_url": download_url,
        }

    def download_with_dependencies(
        self,
        mod_id: int,
        game_version: str,
        loader: str = "",
        output_dir: str = "",
        replace_existing: bool = False,
        _visited: set[int] | None = None,
    ) -> dict[str, Any]:
        """Download a mod's best-matching file, then recursively resolve and download
        its required dependencies the same way, so e.g. downloading Create also pulls
        in Architectury API without a second manual step."""
        visited = _visited if _visited is not None else set()
        downloaded: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []

        if mod_id in visited:
            return {"downloaded": downloaded, "skipped": skipped}
        visited.add(mod_id)

        try:
            best_file = self.get_best_file(mod_id, game_version, loader)
        except Exception as exc:
            skipped.append({"mod_id": mod_id, "reason": str(exc)})
            return {"downloaded": downloaded, "skipped": skipped}

        result = self.download_file(mod_id, best_file["id"], output_dir, "", replace_existing)
        downloaded.append({"mod_id": mod_id, **result})

        for dep in best_file.get("dependencies", []):
            if dep.get("relationType") != 3:  # only recurse into required dependencies
                continue
            dep_mod_id = dep.get("modId")
            if dep_mod_id is None or dep_mod_id in visited:
                continue
            sub = self.download_with_dependencies(
                int(dep_mod_id), game_version, loader, output_dir, replace_existing, visited
            )
            downloaded.extend(sub["downloaded"])
            skipped.extend(sub["skipped"])

        return {"downloaded": downloaded, "skipped": skipped}

    def get_dependencies(self, mod_id: int, file_id: int) -> dict[str, Any]:
        files = self.get_mod_files(mod_id)["files"]
        target = next((file for file in files if file.get("id") == int(file_id)), None)
        if target is None:
            payload = self.request(f"/v1/mods/{int(mod_id)}/files/{int(file_id)}")
            target = slim_curseforge_file(curseforge_data_dict(payload))
        required: list[dict[str, Any]] = []
        optional: list[dict[str, Any]] = []
        incompatible: list[dict[str, Any]] = []
        for dep in target.get("dependencies", []):
            relation = dep.get("relationType")
            dep_mod_id = dep.get("modId")
            if dep_mod_id is None:
                continue
            try:
                dep_mod = slim_curseforge_mod(self.get_mod(int(dep_mod_id)))
            except Exception as exc:
                dep_mod = {"id": dep_mod_id, "error": str(exc)}
            if relation == 3:
                required.append(dep_mod)
            elif relation == 2:
                optional.append(dep_mod)
            elif relation == 5:
                incompatible.append(dep_mod)
        return {
            "mod_id": int(mod_id),
            "file_id": int(file_id),
            "required": required,
            "optional": optional,
            "incompatible": incompatible,
        }

    def request(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        if not self.config.curseforge_api_key:
            raise RuntimeError("Missing CURSEFORGE_API_KEY in environment or sourced .secrets")
        query = f"?{urlencode(params)}" if params else ""
        url = f"{CURSEFORGE_ROOT}{path}{query}"
        req = Request(
            url,
            headers={
                "Accept": "application/json",
                "User-Agent": "nexusmods-mcp/0.1.0",
                "x-api-key": self.config.curseforge_api_key,
            },
        )
        try:
            with urlopen(req, timeout=60) as resp:
                body = resp.read()
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:1000]
            raise RuntimeError(f"CurseForge API HTTP {exc.code} for {path}: {detail}") from exc
        except URLError as exc:
            raise RuntimeError(f"CurseForge API request failed for {path}: {exc}") from exc
        payload = json.loads(body.decode("utf-8"))
        if not isinstance(payload, dict):
            raise RuntimeError("Unexpected CurseForge API response")
        return payload


class ModrinthClient:
    def __init__(self, config: Config) -> None:
        self.config = config

    def search_projects(
        self,
        query: str = "",
        facets: str = "",
        index: str = "relevance",
        offset: int = 0,
        limit: int = 20,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "query": query,
            "index": index,
            "offset": int(offset),
            "limit": clamp(limit, 1, 100),
        }
        if facets:
            # Facets are passed through as-is; caller supplies Modrinth's own
            # facet JSON syntax, e.g. [["project_type:mod"],["versions:1.21.1"]]
            params["facets"] = facets
        payload = self.request("/search", params)
        hits = payload.get("hits") if isinstance(payload, dict) else None
        return {
            "query": query,
            "matches": [slim_modrinth_hit(hit) for hit in list_or_empty(hits)],
            "total_hits": payload.get("total_hits") if isinstance(payload, dict) else None,
        }

    def get_project(self, project_id: str) -> dict[str, Any]:
        payload = self.request(f"/project/{quote(project_id)}")
        if not isinstance(payload, dict):
            raise RuntimeError("Unexpected Modrinth project response")
        return slim_modrinth_project(payload)

    def get_project_versions(
        self,
        project_id: str,
        loaders: str = "",
        game_versions: str = "",
        featured: bool | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {}
        if loaders:
            params["loaders"] = json.dumps(split_csv(loaders))
        if game_versions:
            params["game_versions"] = json.dumps(split_csv(game_versions))
        if featured is not None:
            params["featured"] = "true" if featured else "false"
        payload = self.request(f"/project/{quote(project_id)}/version", params)
        if not isinstance(payload, list):
            raise RuntimeError("Unexpected Modrinth version list response")
        return {
            "project_id": project_id,
            "versions": [slim_modrinth_version(version) for version in payload if isinstance(version, dict)],
        }

    def get_version(self, version_id: str) -> dict[str, Any]:
        payload = self.request(f"/version/{quote(version_id)}")
        if not isinstance(payload, dict):
            raise RuntimeError("Unexpected Modrinth version response")
        return slim_modrinth_version(payload)

    def get_best_version(self, project_id: str, game_version: str, loader: str = "") -> dict[str, Any]:
        """Resolve the single newest version matching a game version and loader, for a
        direct 'get me the right version to install' call instead of scanning a list."""
        result = self.get_project_versions(project_id, loaders=loader, game_versions=game_version)
        versions = result["versions"]
        if not versions:
            raise RuntimeError(
                f"No Modrinth versions found for project {project_id!r} matching "
                f"game_version={game_version!r}, loader={loader!r}"
            )
        return max(versions, key=lambda version: version.get("date_published") or "")

    def get_download_url(self, version_id: str) -> dict[str, Any]:
        version = self.get_version(version_id)
        files = version.get("files", [])
        primary = next((file for file in files if file.get("primary")), files[0] if files else None)
        if not primary or not primary.get("url"):
            raise RuntimeError(f"Modrinth version {version_id} has no downloadable file")
        return {
            "project_id": version.get("project_id"),
            "version_id": version_id,
            "download_url": primary["url"],
            "filename": primary.get("filename"),
        }

    def download_file(
        self,
        version_id: str,
        output_dir: str = "",
        filename: str = "",
        replace_existing: bool = False,
    ) -> dict[str, Any]:
        info = self.get_download_url(version_id)
        download_url = info["download_url"]
        target_dir = Path(output_dir).expanduser() if output_dir else self.config.download_dir / "modrinth"
        target_dir.mkdir(parents=True, exist_ok=True)
        target_name = filename or info.get("filename") or filename_from_uri(download_url) or f"modrinth-{version_id}.download"

        manifest = load_manifest(target_dir)
        project_id = info.get("project_id") or "unknown"
        manifest_key = f"modrinth:{project_id}"
        removed_old = None
        if replace_existing:
            removed_old = replace_managed_file(target_dir, manifest_key, manifest)
            target_path = target_dir / safe_filename(target_name)
        else:
            target_path = unique_path(target_dir / safe_filename(target_name))

        started = time.time()
        size = download_uri(download_url, target_path)
        manifest[manifest_key] = {"filename": target_path.name, "version_id": version_id, "platform": "modrinth"}
        save_manifest(target_dir, manifest)
        return {
            "downloaded": str(target_path),
            "replaced": removed_old,
            "bytes": size,
            "duration_seconds": round(time.time() - started, 2),
            "version_id": version_id,
            "download_url": download_url,
        }

    def check_for_update(self, file_path: str, game_versions: str = "", loaders: str = "") -> dict[str, Any]:
        """Given a locally installed jar, hash it and ask Modrinth for the newest
        matching version, without needing to already know the project id."""
        import hashlib

        path = Path(file_path).expanduser()
        if not path.exists():
            raise RuntimeError(f"File not found: {path}")
        sha1 = hashlib.sha1(path.read_bytes()).hexdigest()

        body: dict[str, Any] = {}
        if loaders:
            body["loaders"] = list(split_csv(loaders))
        if game_versions:
            body["game_versions"] = list(split_csv(game_versions))

        headers = {
            "User-Agent": "realBritakee/mod-downloader-mcp (contact via GitHub)",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        if self.config.modrinth_api_key:
            headers["Authorization"] = self.config.modrinth_api_key
        url = f"{MODRINTH_ROOT}/version_file/{sha1}/update?algorithm=sha1"
        req = Request(url, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
        try:
            with urlopen(req, timeout=60) as resp:
                payload = json.loads(resp.read())
        except HTTPError as exc:
            if exc.code == 404:
                return {"file_path": str(path), "sha1": sha1, "known_to_modrinth": False}
            detail = exc.read().decode("utf-8", errors="replace")[:1000]
            raise RuntimeError(f"Modrinth API HTTP {exc.code} for update check: {detail}") from exc
        except URLError as exc:
            raise RuntimeError(f"Modrinth API request failed for update check: {exc}") from exc

        latest = slim_modrinth_version(payload)
        is_current = latest.get("id") and any(
            f.get("filename") == path.name for f in latest.get("files", [])
        )
        return {
            "file_path": str(path),
            "sha1": sha1,
            "known_to_modrinth": True,
            "up_to_date": bool(is_current),
            "latest_version": latest,
        }

    def download_with_dependencies(
        self,
        project_id: str,
        game_version: str,
        loader: str = "",
        output_dir: str = "",
        replace_existing: bool = False,
        _visited: set[str] | None = None,
    ) -> dict[str, Any]:
        """Download a project's best-matching version, then recursively resolve and
        download its required dependencies the same way, so e.g. downloading Create
        also pulls in Architectury API without a second manual step."""
        visited = _visited if _visited is not None else set()
        downloaded: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []

        if project_id in visited:
            return {"downloaded": downloaded, "skipped": skipped}
        visited.add(project_id)

        try:
            best_version = self.get_best_version(project_id, game_version, loader)
        except Exception as exc:
            skipped.append({"project_id": project_id, "reason": str(exc)})
            return {"downloaded": downloaded, "skipped": skipped}

        result = self.download_file(best_version["id"], output_dir, "", replace_existing)
        downloaded.append({"project_id": project_id, **result})

        for dep in best_version.get("dependencies", []):
            if dep.get("dependency_type") != "required":
                continue
            dep_project_id = dep.get("project_id")
            if dep_project_id is None or dep_project_id in visited:
                continue
            sub = self.download_with_dependencies(
                dep_project_id, game_version, loader, output_dir, replace_existing, visited
            )
            downloaded.extend(sub["downloaded"])
            skipped.extend(sub["skipped"])

        return {"downloaded": downloaded, "skipped": skipped}

    def get_dependencies(self, version_id: str) -> dict[str, Any]:
        version = self.get_version(version_id)
        required: list[dict[str, Any]] = []
        optional: list[dict[str, Any]] = []
        incompatible: list[dict[str, Any]] = []
        embedded: list[dict[str, Any]] = []
        buckets = {
            "required": required,
            "optional": optional,
            "incompatible": incompatible,
            "embedded": embedded,
        }
        for dep in version.get("dependencies", []):
            dep_type = dep.get("dependency_type", "required")
            project_id = dep.get("project_id")
            entry: dict[str, Any] = {"project_id": project_id, "version_id": dep.get("version_id")}
            if project_id:
                try:
                    project = self.get_project(project_id)
                    entry["title"] = project.get("title")
                    entry["slug"] = project.get("slug")
                except Exception as exc:
                    entry["error"] = str(exc)
            buckets.get(dep_type, optional).append(entry)
        return {
            "version_id": version_id,
            "project_id": version.get("project_id"),
            "required": required,
            "optional": optional,
            "incompatible": incompatible,
            "embedded": embedded,
        }

    def request(self, path: str, params: dict[str, Any] | None = None) -> Any:
        query = f"?{urlencode(params)}" if params else ""
        url = f"{MODRINTH_ROOT}{path}{query}"
        headers = {
            # Modrinth requires an identifying User-Agent per its API guidelines
            "User-Agent": "realBritakee/mod-downloader-mcp (contact via GitHub)",
            "Accept": "application/json",
        }
        if self.config.modrinth_api_key:
            headers["Authorization"] = self.config.modrinth_api_key
        req = Request(url, headers=headers)
        try:
            with urlopen(req, timeout=60) as resp:
                body = resp.read()
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:1000]
            raise RuntimeError(f"Modrinth API HTTP {exc.code} for {path}: {detail}") from exc
        except URLError as exc:
            raise RuntimeError(f"Modrinth API request failed for {path}: {exc}") from exc
        return json.loads(body.decode("utf-8"))


class SteamClient:
    def __init__(self, config: Config) -> None:
        self.config = config

    def search_workshop(self, app_id: int, query: str = "", page: int = 1, page_size: int = 20) -> dict[str, Any]:
        if not self.config.steam_api_key:
            raise RuntimeError("Missing STEAM_API_KEY in environment or sourced .secrets")
        params: dict[str, Any] = {
            "key": self.config.steam_api_key,
            "appid": int(app_id),
            "page": max(1, int(page)),
            "numperpage": clamp(page_size, 1, 50),
            "return_metadata": "true",
            "return_children": "true",
            "return_tags": "true",
        }
        if query:
            params["search_text"] = query
        payload = self.request_get("/IPublishedFileService/QueryFiles/v1/", params)
        response = dict_or_empty(payload.get("response"))
        details = list_or_empty(response.get("publishedfiledetails"))
        return {
            "app_id": int(app_id),
            "query": query,
            "total": response.get("total"),
            "details": [slim_steam_workshop_item(item) for item in details if isinstance(item, dict)],
        }

    def get_workshop_details(self, published_file_ids: list[int]) -> dict[str, Any]:
        ids = [int(value) for value in published_file_ids[:50]]
        if not ids:
            raise RuntimeError("At least one published_file_id is required")
        data: dict[str, Any] = {"itemcount": len(ids)}
        for index, published_file_id in enumerate(ids):
            data[f"publishedfileids[{index}]"] = published_file_id
        payload = self.request_post("/ISteamRemoteStorage/GetPublishedFileDetails/v1/", data)
        response = dict_or_empty(payload.get("response"))
        details = list_or_empty(response.get("publishedfiledetails"))
        return {"details": [slim_steam_workshop_item(item) for item in details if isinstance(item, dict)]}

    def get_workshop_download_info(self, published_file_id: int) -> dict[str, Any]:
        payload = self.get_workshop_details([int(published_file_id)])
        details = payload["details"]
        if not details:
            raise RuntimeError("Steam did not return details for that published file id")
        item = details[0]
        file_url = item.get("file_url")
        return {
            "published_file_id": int(published_file_id),
            "file_url": file_url,
            "steam_url": item.get("url"),
            "steam_subscribe_uri": f"steam://url/CommunityFilePage/{int(published_file_id)}",
            "note": "Steam Workshop often omits direct file_url; use the Steam URI or Steam client subscription when absent.",
            "item": item,
        }

    def download_workshop_file(self, published_file_id: int, output_dir: str = "", filename: str = "") -> dict[str, Any]:
        info = self.get_workshop_download_info(published_file_id)
        file_url = info.get("file_url")
        if not isinstance(file_url, str) or not file_url:
            return {"downloaded": None, **info}
        target_dir = Path(output_dir).expanduser() if output_dir else self.config.download_dir / "steam"
        target_dir.mkdir(parents=True, exist_ok=True)
        target_name = filename or filename_from_uri(file_url) or f"steam-workshop-{published_file_id}.download"
        target_path = unique_path(target_dir / safe_filename(target_name))
        started = time.time()
        size = download_uri(file_url, target_path)
        return {
            "downloaded": str(target_path),
            "bytes": size,
            "duration_seconds": round(time.time() - started, 2),
            **info,
        }

    def request_get(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        url = f"{STEAM_API_ROOT}{path}?{urlencode(params)}"
        return request_json(url, {"Accept": "application/json", "User-Agent": "nexusmods-mcp/0.1.0"})

    def request_post(self, path: str, data: dict[str, Any]) -> dict[str, Any]:
        url = f"{STEAM_API_ROOT}{path}"
        encoded = urlencode(data).encode("utf-8")
        return request_json(url, {"Accept": "application/json", "User-Agent": "nexusmods-mcp/0.1.0"}, encoded)


class McpServer:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.client = NexusClient(config)
        self.thunderstore = ThunderstoreClient(config)
        self.curseforge = CurseForgeClient(config)
        self.modrinth = ModrinthClient(config)
        self.steam = SteamClient(config)
        self.tools: dict[str, tuple[str, dict[str, Any], Callable[[dict[str, Any]], Any]]] = {
            "validate_api_key": (
                "Validate the configured Nexus Mods API key and show account capability fields.",
                {"type": "object", "properties": {}},
                lambda _args: self.client.validate_api_key(),
            ),
            "find_games": (
                "Find Nexus game domain names by game title, domain, or genre.",
                {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string"},
                        "limit": {"type": "integer"},
                        "include_unapproved": {"type": "boolean"},
                    },
                },
                lambda args: self.client.find_games(
                    str(args.get("query", "")),
                    int(args.get("limit", 20)),
                    bool(args.get("include_unapproved", False)),
                ),
            ),
            "search_mods": (
                "Search official Nexus API mod feeds for a game; Nexus API v1 has no broad text search endpoint.",
                {
                    "type": "object",
                    "required": ["game_domain_name"],
                    "properties": {
                        "game_domain_name": {"type": "string"},
                        "query": {"type": "string"},
                        "limit": {"type": "integer"},
                        "include_updated_periods": {"type": "boolean"},
                    },
                },
                lambda args: self.client.search_mods(
                    str(args["game_domain_name"]),
                    str(args.get("query", "")),
                    int(args.get("limit", 20)),
                    bool(args.get("include_updated_periods", True)),
                ),
            ),
            "get_mod": (
                "Fetch metadata for a known Nexus mod id.",
                {
                    "type": "object",
                    "required": ["game_domain_name", "mod_id"],
                    "properties": {"game_domain_name": {"type": "string"}, "mod_id": {"type": "integer"}},
                },
                lambda args: self.client.get_mod(str(args["game_domain_name"]), int(args["mod_id"])),
            ),
            "list_mod_files": (
                "List files for a known Nexus mod id.",
                {
                    "type": "object",
                    "required": ["game_domain_name", "mod_id"],
                    "properties": {
                        "game_domain_name": {"type": "string"},
                        "mod_id": {"type": "integer"},
                        "category": {"type": "string"},
                    },
                },
                lambda args: self.client.list_mod_files(
                    str(args["game_domain_name"]), int(args["mod_id"]), str(args.get("category", ""))
                ),
            ),
            "get_download_links": (
                "Get official temporary Nexus CDN links, ranked by premium/free and location preference.",
                download_schema(),
                lambda args: self.client.get_download_links(
                    str(args["game_domain_name"]), int(args["mod_id"]), int(args["file_id"])
                ),
            ),
            "download_mod_file": (
                "Download a Nexus mod file through the best official API-provided CDN link.",
                {
                    **download_schema(),
                    "properties": {
                        **download_schema()["properties"],
                        "output_dir": {"type": "string"},
                        "filename": {"type": "string"},
                    },
                },
                lambda args: self.client.download_mod_file(
                    str(args["game_domain_name"]),
                    int(args["mod_id"]),
                    int(args["file_id"]),
                    str(args.get("output_dir", "")),
                    str(args.get("filename", "")),
                ),
            ),
            "thunderstore_list_communities": (
                "List/search Thunderstore communities using the official API.",
                {
                    "type": "object",
                    "properties": {"query": {"type": "string"}, "limit": {"type": "integer"}},
                },
                lambda args: self.thunderstore.list_communities(str(args.get("query", "")), int(args.get("limit", 20))),
            ),
            "thunderstore_search_packages": (
                "Search Thunderstore package listings, optionally scoped to a community identifier.",
                {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string"},
                        "community": {"type": "string"},
                        "limit": {"type": "integer"},
                        "cursor": {"type": "string"},
                    },
                },
                lambda args: self.thunderstore.search_packages(
                    str(args.get("query", "")),
                    str(args.get("community", "")),
                    int(args.get("limit", 20)),
                    str(args.get("cursor", "")),
                ),
            ),
            "thunderstore_get_package": (
                "Fetch Thunderstore package metadata by namespace and package name.",
                thunderstore_package_schema(required_version=False),
                lambda args: self.thunderstore.get_package(str(args["namespace"]), str(args["name"])),
            ),
            "thunderstore_get_package_version": (
                "Fetch Thunderstore package version metadata by namespace, package name, and version.",
                thunderstore_package_schema(required_version=True),
                lambda args: self.thunderstore.get_package_version(
                    str(args["namespace"]), str(args["name"]), str(args["version"])
                ),
            ),
            "thunderstore_download_package": (
                "Download a Thunderstore package ZIP from its official download_url.",
                {
                    **thunderstore_package_schema(required_version=False),
                    "properties": {
                        **thunderstore_package_schema(required_version=False)["properties"],
                        "version": {"type": "string"},
                        "output_dir": {"type": "string"},
                        "filename": {"type": "string"},
                    },
                },
                lambda args: self.thunderstore.download_package(
                    str(args["namespace"]),
                    str(args["name"]),
                    str(args.get("version", "")),
                    str(args.get("output_dir", "")),
                    str(args.get("filename", "")),
                ),
            ),
            "curseforge_list_games": (
                "List/search CurseForge games available to the configured API key.",
                {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string"},
                        "limit": {"type": "integer"},
                        "index": {"type": "integer"},
                    },
                },
                lambda args: self.curseforge.list_games(
                    str(args.get("query", "")), int(args.get("limit", 20)), int(args.get("index", 0))
                ),
            ),
            "curseforge_search_mods": (
                "Search CurseForge mods by game id and optional filters, including game version and loader.",
                {
                    "type": "object",
                    "required": ["game_id"],
                    "properties": {
                        "game_id": {"type": "integer"},
                        "query": {"type": "string"},
                        "class_id": {"type": "integer"},
                        "category_id": {"type": "integer"},
                        "game_version": {"type": "string", "description": "e.g. 1.21.1. Required if loader is set."},
                        "loader": {"type": "string", "description": "forge, neoforge, fabric, quilt, liteloader, cauldron"},
                        "sort_field": {"type": "integer"},
                        "sort_order": {"type": "string"},
                        "index": {"type": "integer"},
                        "page_size": {"type": "integer"},
                    },
                },
                lambda args: self.curseforge.search_mods(
                    int(args["game_id"]),
                    str(args.get("query", "")),
                    int(args.get("class_id", 0)),
                    int(args.get("category_id", 0)),
                    str(args.get("game_version", "")),
                    str(args.get("loader", "")),
                    int(args.get("sort_field", 0)),
                    str(args.get("sort_order", "desc")),
                    int(args.get("index", 0)),
                    int(args.get("page_size", 20)),
                ),
            ),
            "curseforge_get_mod": (
                "Fetch CurseForge mod metadata by mod id.",
                {"type": "object", "required": ["mod_id"], "properties": {"mod_id": {"type": "integer"}}},
                lambda args: self.curseforge.get_mod(int(args["mod_id"])),
            ),
            "curseforge_get_mod_files": (
                "List CurseForge files for a mod id, optionally filtered to a specific game version and/or loader.",
                {
                    "type": "object",
                    "required": ["mod_id"],
                    "properties": {
                        "mod_id": {"type": "integer"},
                        "game_version": {"type": "string", "description": "e.g. 1.21.1"},
                        "loader": {"type": "string", "description": "forge, neoforge, fabric, quilt, liteloader, cauldron"},
                        "index": {"type": "integer"},
                        "page_size": {"type": "integer"},
                    },
                },
                lambda args: self.curseforge.get_mod_files(
                    int(args["mod_id"]),
                    str(args.get("game_version", "")),
                    str(args.get("loader", "")),
                    int(args.get("index", 0)),
                    int(args.get("page_size", 20)),
                ),
            ),
            "curseforge_get_best_file": (
                "Resolve the single newest CurseForge file matching a game version and loader directly, instead of listing files and picking manually. Use this before download when you just want 'the right file'.",
                {
                    "type": "object",
                    "required": ["mod_id", "game_version"],
                    "properties": {
                        "mod_id": {"type": "integer"},
                        "game_version": {"type": "string"},
                        "loader": {"type": "string"},
                    },
                },
                lambda args: self.curseforge.get_best_file(
                    int(args["mod_id"]), str(args["game_version"]), str(args.get("loader", ""))
                ),
            ),
            "curseforge_get_download_url": (
                "Get an official CurseForge download URL for a mod file.",
                curseforge_file_schema(),
                lambda args: self.curseforge.get_download_url(int(args["mod_id"]), int(args["file_id"])),
            ),
            "curseforge_download_file": (
                "Download a CurseForge mod file from its official download URL. Set replace_existing=true to update an already-installed copy of this mod in output_dir in place, instead of leaving both versions installed side by side.",
                {
                    **curseforge_file_schema(),
                    "properties": {
                        **curseforge_file_schema()["properties"],
                        "output_dir": {"type": "string"},
                        "filename": {"type": "string"},
                        "replace_existing": {"type": "boolean", "description": "Delete this mod's previously downloaded file in output_dir first, if one is tracked."},
                    },
                },
                lambda args: self.curseforge.download_file(
                    int(args["mod_id"]),
                    int(args["file_id"]),
                    str(args.get("output_dir", "")),
                    str(args.get("filename", "")),
                    bool(args.get("replace_existing", False)),
                ),
            ),
            "curseforge_get_mod_dependencies": (
                "Resolve a CurseForge file's required/optional/incompatible dependency mods by name, for checking core mods before downloading.",
                curseforge_file_schema(),
                lambda args: self.curseforge.get_dependencies(int(args["mod_id"]), int(args["file_id"])),
            ),
            "curseforge_download_with_dependencies": (
                "Download the best-matching CurseForge file for a mod, then automatically resolve and download all of its required dependencies too (e.g. downloading Create also pulls in Architectury API), recursively. This is the tool to use when you just want 'get me this mod and everything it needs'.",
                {
                    "type": "object",
                    "required": ["mod_id", "game_version"],
                    "properties": {
                        "mod_id": {"type": "integer"},
                        "game_version": {"type": "string"},
                        "loader": {"type": "string"},
                        "output_dir": {"type": "string"},
                        "replace_existing": {"type": "boolean"},
                    },
                },
                lambda args: self.curseforge.download_with_dependencies(
                    int(args["mod_id"]),
                    str(args["game_version"]),
                    str(args.get("loader", "")),
                    str(args.get("output_dir", "")),
                    bool(args.get("replace_existing", False)),
                ),
            ),
            "modrinth_search": (
                "Search Modrinth projects. Use facets like [[\"project_type:mod\"],[\"versions:1.21.1\"],[\"categories:neoforge\"]] to narrow by loader/version.",
                {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string"},
                        "facets": {"type": "string", "description": "Modrinth facet JSON as a string, e.g. [[\"versions:1.21.1\"]]"},
                        "index": {"type": "string"},
                        "offset": {"type": "integer"},
                        "limit": {"type": "integer"},
                    },
                },
                lambda args: self.modrinth.search_projects(
                    str(args.get("query", "")),
                    str(args.get("facets", "")),
                    str(args.get("index", "relevance")),
                    int(args.get("offset", 0)),
                    int(args.get("limit", 20)),
                ),
            ),
            "modrinth_get_project": (
                "Fetch Modrinth project metadata by project id or slug.",
                {"type": "object", "required": ["project_id"], "properties": {"project_id": {"type": "string"}}},
                lambda args: self.modrinth.get_project(str(args["project_id"])),
            ),
            "modrinth_get_project_versions": (
                "List a Modrinth project's versions, optionally filtered by loader/game version.",
                {
                    "type": "object",
                    "required": ["project_id"],
                    "properties": {
                        "project_id": {"type": "string"},
                        "loaders": {"type": "string", "description": "Comma-separated, e.g. neoforge,forge"},
                        "game_versions": {"type": "string", "description": "Comma-separated, e.g. 1.21.1,1.20.1"},
                    },
                },
                lambda args: self.modrinth.get_project_versions(
                    str(args["project_id"]), str(args.get("loaders", "")), str(args.get("game_versions", ""))
                ),
            ),
            "modrinth_get_best_version": (
                "Resolve the single newest Modrinth version matching a game version and loader directly, instead of listing versions and picking manually. Use this before download when you just want 'the right version'.",
                {
                    "type": "object",
                    "required": ["project_id", "game_version"],
                    "properties": {
                        "project_id": {"type": "string"},
                        "game_version": {"type": "string"},
                        "loader": {"type": "string"},
                    },
                },
                lambda args: self.modrinth.get_best_version(
                    str(args["project_id"]), str(args["game_version"]), str(args.get("loader", ""))
                ),
            ),
            "modrinth_get_version": (
                "Fetch metadata for a known Modrinth version id, including its files and dependencies.",
                {"type": "object", "required": ["version_id"], "properties": {"version_id": {"type": "string"}}},
                lambda args: self.modrinth.get_version(str(args["version_id"])),
            ),
            "modrinth_get_download_url": (
                "Get the primary download URL for a Modrinth version id.",
                {"type": "object", "required": ["version_id"], "properties": {"version_id": {"type": "string"}}},
                lambda args: self.modrinth.get_download_url(str(args["version_id"])),
            ),
            "modrinth_download_file": (
                "Download a Modrinth version's primary file. Point output_dir at a run/<target>/mods folder to drop it straight into a test server. Set replace_existing=true to update an already-installed copy of this mod in place, instead of leaving both versions installed side by side.",
                {
                    "type": "object",
                    "required": ["version_id"],
                    "properties": {
                        "version_id": {"type": "string"},
                        "output_dir": {"type": "string"},
                        "filename": {"type": "string"},
                        "replace_existing": {"type": "boolean", "description": "Delete this project's previously downloaded file in output_dir first, if one is tracked."},
                    },
                },
                lambda args: self.modrinth.download_file(
                    str(args["version_id"]),
                    str(args.get("output_dir", "")),
                    str(args.get("filename", "")),
                    bool(args.get("replace_existing", False)),
                ),
            ),
            "modrinth_check_for_update": (
                "Hash a locally installed mod jar and ask Modrinth if a newer version exists for the given game version/loader, without needing to already know the project id. Use this to check installed mods for updates.",
                {
                    "type": "object",
                    "required": ["file_path"],
                    "properties": {
                        "file_path": {"type": "string", "description": "Path to the installed jar, e.g. run/neoforge-1.21.1/mods/create-6.0.4.jar"},
                        "game_versions": {"type": "string", "description": "Comma-separated, e.g. 1.21.1"},
                        "loaders": {"type": "string", "description": "Comma-separated, e.g. neoforge"},
                    },
                },
                lambda args: self.modrinth.check_for_update(
                    str(args["file_path"]), str(args.get("game_versions", "")), str(args.get("loaders", ""))
                ),
            ),
            "modrinth_get_dependencies": (
                "Resolve a Modrinth version's required/optional/incompatible/embedded dependency projects by name, for checking core mods before downloading.",
                {"type": "object", "required": ["version_id"], "properties": {"version_id": {"type": "string"}}},
                lambda args: self.modrinth.get_dependencies(str(args["version_id"])),
            ),
            "modrinth_download_with_dependencies": (
                "Download the best-matching Modrinth version for a project, then automatically resolve and download all of its required dependencies too (e.g. downloading Create also pulls in Architectury API), recursively. This is the tool to use when you just want 'get me this mod and everything it needs'.",
                {
                    "type": "object",
                    "required": ["project_id", "game_version"],
                    "properties": {
                        "project_id": {"type": "string"},
                        "game_version": {"type": "string"},
                        "loader": {"type": "string"},
                        "output_dir": {"type": "string"},
                        "replace_existing": {"type": "boolean"},
                    },
                },
                lambda args: self.modrinth.download_with_dependencies(
                    str(args["project_id"]),
                    str(args["game_version"]),
                    str(args.get("loader", "")),
                    str(args.get("output_dir", "")),
                    bool(args.get("replace_existing", False)),
                ),
            ),
            "steam_search_workshop": (
                "Search Steam Workshop items with the Steam Web API.",
                {
                    "type": "object",
                    "required": ["app_id"],
                    "properties": {
                        "app_id": {"type": "integer"},
                        "query": {"type": "string"},
                        "page": {"type": "integer"},
                        "page_size": {"type": "integer"},
                    },
                },
                lambda args: self.steam.search_workshop(
                    int(args["app_id"]), str(args.get("query", "")), int(args.get("page", 1)), int(args.get("page_size", 20))
                ),
            ),
            "steam_get_workshop_details": (
                "Fetch Steam Workshop published-file metadata for one or more ids.",
                {
                    "type": "object",
                    "required": ["published_file_ids"],
                    "properties": {"published_file_ids": {"type": "array", "items": {"type": "integer"}}},
                },
                lambda args: self.steam.get_workshop_details([int(value) for value in args["published_file_ids"]]),
            ),
            "steam_get_workshop_download_info": (
                "Return direct Steam Workshop file_url when exposed, plus official Steam subscribe URI.",
                steam_file_schema(),
                lambda args: self.steam.get_workshop_download_info(int(args["published_file_id"])),
            ),
            "steam_download_workshop_file": (
                "Best-effort Steam Workshop download: downloads direct file_url when Steam exposes one.",
                {
                    **steam_file_schema(),
                    "properties": {
                        **steam_file_schema()["properties"],
                        "output_dir": {"type": "string"},
                        "filename": {"type": "string"},
                    },
                },
                lambda args: self.steam.download_workshop_file(
                    int(args["published_file_id"]), str(args.get("output_dir", "")), str(args.get("filename", ""))
                ),
            ),
        }

    def handle(self, message: dict[str, Any]) -> dict[str, Any] | None:
        if "id" not in message:
            return None
        method = message.get("method")
        try:
            if method == "initialize":
                requested_version = message.get("params", {}).get("protocolVersion", "2024-11-05")
                return self.result(
                    message,
                    {
                        "protocolVersion": requested_version,
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "nexusmods-mcp", "version": __version__},
                    },
                )
            if method == "tools/list":
                return self.result(message, {"tools": self._tool_descriptions()})
            if method == "tools/call":
                params = message.get("params", {})
                name = params.get("name")
                args = params.get("arguments") or {}
                if name not in self.tools:
                    raise ValueError(f"Unknown tool: {name}")
                payload = self.tools[name][2](args)
                return self.result(
                    message,
                    {"content": [{"type": "text", "text": truncate_payload(payload, self.config.max_result_chars)}]},
                )
            return self.error(message, -32601, f"Method not found: {method}")
        except Exception as exc:
            return self.error(message, -32000, str(exc))

    def _tool_descriptions(self) -> list[dict[str, Any]]:
        return [
            {"name": name, "description": desc, "inputSchema": schema}
            for name, (desc, schema, _handler) in self.tools.items()
        ]

    @staticmethod
    def result(message: dict[str, Any], result: Any) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": message["id"], "result": result}

    @staticmethod
    def error(message: dict[str, Any], code: int, text: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": message["id"], "error": {"code": code, "message": text}}


def download_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "required": ["game_domain_name", "mod_id", "file_id"],
        "properties": {
            "game_domain_name": {"type": "string"},
            "mod_id": {"type": "integer"},
            "file_id": {"type": "integer"},
        },
    }


def thunderstore_package_schema(required_version: bool) -> dict[str, Any]:
    required = ["namespace", "name"]
    if required_version:
        required.append("version")
    return {
        "type": "object",
        "required": required,
        "properties": {
            "namespace": {"type": "string"},
            "name": {"type": "string"},
            "version": {"type": "string"},
        },
    }


def curseforge_file_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "required": ["mod_id", "file_id"],
        "properties": {"mod_id": {"type": "integer"}, "file_id": {"type": "integer"}},
    }


def steam_file_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "required": ["published_file_id"],
        "properties": {"published_file_id": {"type": "integer"}},
    }


def rank_links(
    links: list[dict[str, Any]], account: dict[str, Any], country: str, preferred_locations: tuple[str, ...]
) -> list[dict[str, Any]]:
    premium_account = is_premium(account)
    enriched = [enrich_link(link, index, country, preferred_locations) for index, link in enumerate(links)]

    def order(link: dict[str, Any]) -> tuple[int, int, int, str]:
        in_country = bool(link["in_country"])
        global_link = bool(link["global"])
        premium = bool(link["premium"])
        if premium_account:
            if premium and in_country:
                group = 0
            elif (not premium) and in_country:
                group = 1
            elif premium:
                group = 2
            elif global_link:
                group = 3
            else:
                group = 4
        else:
            if (not premium) and in_country:
                group = 0
            elif (not premium) and global_link:
                group = 1
            elif not premium:
                group = 2
            elif premium and in_country:
                group = 3
            else:
                group = 4
        return (group, int(link["location_rank"]), int(link["original_index"]), str(link.get("name", "")))

    ranked = sorted(enriched, key=order)
    for idx, link in enumerate(ranked, start=1):
        link["rank"] = idx
        link["selection_reason"] = mirror_reason(link, premium_account)
    return ranked


def enrich_link(
    link: dict[str, Any], original_index: int, country: str, preferred_locations: tuple[str, ...]
) -> dict[str, Any]:
    result = dict(link)
    text = f"{link.get('name', '')} {link.get('short_name', '')} {link.get('URI', '')}".lower()
    result["premium"] = "premium" in text or "premium" in urlparse(str(link.get("URI", ""))).netloc.lower()
    result["country"] = mirror_country(text)
    result["global"] = result["country"] == "GLOBAL"
    result["in_country"] = result["country"] == country
    result["location_rank"] = location_rank(text, preferred_locations)
    result["original_index"] = original_index
    return result


def mirror_country(text: str) -> str:
    for needle, country in MIRROR_COUNTRIES.items():
        if needle in text:
            return country
    return "UNKNOWN"


def location_rank(text: str, preferred_locations: tuple[str, ...]) -> int:
    for index, location in enumerate(preferred_locations):
        if location.lower() in text:
            return index
    return len(preferred_locations) + 100


def mirror_reason(link: dict[str, Any], premium_account: bool) -> str:
    account = "premium account" if premium_account else "non-premium account"
    tier = "premium mirror" if link.get("premium") else "free mirror"
    if link.get("in_country"):
        place = "in configured country"
    elif link.get("global"):
        place = "global CDN"
    else:
        place = "outside configured country"
    return f"Selected order for {account}: {tier}, {place}."


def is_premium(account: dict[str, Any]) -> bool:
    for key in ("is_premium", "is_premium?"):
        value = account.get(key)
        if isinstance(value, bool):
            return value
        if isinstance(value, str) and value.lower() in {"true", "1", "yes"}:
            return True
    return False


def sanitize_account(account: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in account.items() if key.lower() not in {"key", "email"}}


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


def slim_thunderstore_package(package: dict[str, Any]) -> dict[str, Any]:
    latest = dict_or_empty(package.get("latest"))
    listings = list_or_empty(package.get("community_listings"))
    return {
        "namespace": package.get("namespace"),
        "name": package.get("name"),
        "full_name": package.get("full_name"),
        "owner": package.get("owner"),
        "package_url": package.get("package_url"),
        "is_deprecated": package.get("is_deprecated"),
        "total_downloads": package.get("total_downloads"),
        "rating_score": package.get("rating_score"),
        "latest": {
            "version_number": latest.get("version_number"),
            "description": latest.get("description"),
            "download_url": latest.get("download_url"),
            "downloads": latest.get("downloads"),
            "dependencies": latest.get("dependencies", []),
            "date_created": latest.get("date_created"),
            "website_url": latest.get("website_url"),
            "is_active": latest.get("is_active"),
        },
        "communities": [listing.get("community") for listing in listings if isinstance(listing, dict)],
        "categories": sorted(
            {
                category
                for listing in listings
                if isinstance(listing, dict)
                for category in listing.get("categories", [])
                if isinstance(category, str)
            }
        ),
    }


def curseforge_data_list(payload: dict[str, Any]) -> list[dict[str, Any]]:
    data = payload.get("data")
    if not isinstance(data, list):
        raise RuntimeError("Unexpected CurseForge list response")
    return [item for item in data if isinstance(item, dict)]


def curseforge_data_dict(payload: dict[str, Any]) -> dict[str, Any]:
    data = payload.get("data")
    if not isinstance(data, dict):
        raise RuntimeError("Unexpected CurseForge object response")
    return data


def slim_curseforge_game(game: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": game.get("id"),
        "name": game.get("name"),
        "slug": game.get("slug"),
        "dateModified": game.get("dateModified"),
        "status": game.get("status"),
        "apiStatus": game.get("apiStatus"),
    }


def slim_curseforge_mod(mod: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": mod.get("id"),
        "gameId": mod.get("gameId"),
        "name": mod.get("name"),
        "slug": mod.get("slug"),
        "summary": mod.get("summary"),
        "downloadCount": mod.get("downloadCount"),
        "isAvailable": mod.get("isAvailable"),
        "mainFileId": mod.get("mainFileId"),
        "dateModified": mod.get("dateModified"),
        "dateReleased": mod.get("dateReleased"),
        "websiteUrl": dict_or_empty(mod.get("links")).get("websiteUrl"),
        "authors": [author.get("name") for author in list_or_empty(mod.get("authors")) if isinstance(author, dict)],
        "latestFiles": [slim_curseforge_file(file) for file in list_or_empty(mod.get("latestFiles")) if isinstance(file, dict)][:5],
    }


def slim_curseforge_file(file: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": file.get("id"),
        "gameId": file.get("gameId"),
        "modId": file.get("modId"),
        "displayName": file.get("displayName"),
        "fileName": file.get("fileName"),
        "fileDate": file.get("fileDate"),
        "fileLength": file.get("fileLength"),
        "downloadCount": file.get("downloadCount"),
        "downloadUrl": file.get("downloadUrl"),
        "gameVersions": file.get("gameVersions", []),
        "isAvailable": file.get("isAvailable"),
        # relationType: 1 EmbeddedLibrary, 2 OptionalDependency, 3 RequiredDependency,
        # 4 Tool, 5 Incompatible, 6 Include
        "dependencies": [
            {"modId": dep.get("modId"), "relationType": dep.get("relationType")}
            for dep in list_or_empty(file.get("dependencies"))
            if isinstance(dep, dict)
        ],
    }


def slim_modrinth_hit(hit: dict[str, Any]) -> dict[str, Any]:
    return {
        "project_id": hit.get("project_id"),
        "slug": hit.get("slug"),
        "title": hit.get("title"),
        "description": hit.get("description"),
        "categories": hit.get("categories", []),
        "client_side": hit.get("client_side"),
        "server_side": hit.get("server_side"),
        "project_type": hit.get("project_type"),
        "downloads": hit.get("downloads"),
        "versions": hit.get("versions", []),
        "latest_version": hit.get("latest_version"),
    }


def slim_modrinth_project(project: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": project.get("id"),
        "slug": project.get("slug"),
        "title": project.get("title"),
        "description": project.get("description"),
        "categories": project.get("categories", []),
        "client_side": project.get("client_side"),
        "server_side": project.get("server_side"),
        "game_versions": project.get("game_versions", []),
        "loaders": project.get("loaders", []),
        "versions": project.get("versions", []),
        "downloads": project.get("downloads"),
        "source_url": project.get("source_url"),
        "issues_url": project.get("issues_url"),
    }


def slim_modrinth_version(version: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": version.get("id"),
        "project_id": version.get("project_id"),
        "name": version.get("name"),
        "version_number": version.get("version_number"),
        "game_versions": version.get("game_versions", []),
        "loaders": version.get("loaders", []),
        "version_type": version.get("version_type"),
        "featured": version.get("featured"),
        "date_published": version.get("date_published"),
        "files": [
            {
                "url": file.get("url"),
                "filename": file.get("filename"),
                "primary": file.get("primary"),
                "size": file.get("size"),
            }
            for file in list_or_empty(version.get("files"))
            if isinstance(file, dict)
        ],
        # dependency_type: required, optional, incompatible, embedded
        "dependencies": [
            {
                "project_id": dep.get("project_id"),
                "version_id": dep.get("version_id"),
                "dependency_type": dep.get("dependency_type"),
            }
            for dep in list_or_empty(version.get("dependencies"))
            if isinstance(dep, dict)
        ],
    }


def slim_steam_workshop_item(item: dict[str, Any]) -> dict[str, Any]:
    published_file_id = item.get("publishedfileid") or item.get("published_file_id")
    return {
        "published_file_id": published_file_id,
        "result": item.get("result"),
        "title": item.get("title"),
        "description": item.get("description"),
        "creator": item.get("creator"),
        "consumer_app_id": item.get("consumer_app_id") or item.get("consumer_appid"),
        "filename": item.get("filename"),
        "file_size": item.get("file_size"),
        "file_url": item.get("file_url"),
        "preview_url": item.get("preview_url"),
        "time_created": item.get("time_created"),
        "time_updated": item.get("time_updated"),
        "subscriptions": item.get("subscriptions"),
        "favorited": item.get("favorited"),
        "url": f"https://steamcommunity.com/sharedfiles/filedetails/?id={published_file_id}" if published_file_id else None,
    }


def page_results(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, dict) and isinstance(payload.get("results"), list):
        return [item for item in payload["results"] if isinstance(item, dict)]
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    raise RuntimeError("Unexpected paginated Thunderstore response")


def thunderstore_package_text(package: dict[str, Any]) -> str:
    latest = dict_or_empty(package.get("latest"))
    listings = list_or_empty(package.get("community_listings"))
    fields = [
        package.get("namespace", ""),
        package.get("name", ""),
        package.get("full_name", ""),
        package.get("owner", ""),
        latest.get("description", ""),
        latest.get("version_number", ""),
        " ".join(str(dep) for dep in latest.get("dependencies", [])),
    ]
    for listing in listings:
        if not isinstance(listing, dict):
            continue
        fields.append(str(listing.get("community", "")))
        fields.extend(str(category) for category in listing.get("categories", []))
    return " ".join(str(field) for field in fields).lower()


def dict_or_empty(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def list_or_empty(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def cursor_from_next(next_url: Any) -> str:
    if not isinstance(next_url, str) or not next_url:
        return ""
    values = parse_qs(urlparse(next_url).query).get("cursor", [])
    return values[0] if values else ""


def search_payload(game_domain_name: str, query: str, matches: list[dict[str, Any]], errors: list[dict[str, str]]) -> dict[str, Any]:
    note = "Nexus Mods API v1 does not expose broad full-text mod search; searched official mod feeds only."
    return {"game_domain_name": game_domain_name, "query": query, "note": note, "matches": matches, "errors": errors}


def mod_text(mod: dict[str, Any]) -> str:
    fields = ("name", "summary", "description", "author", "version")
    return " ".join(str(mod.get(field, "")) for field in fields).lower()


def normalize_terms(query: str) -> list[str]:
    return [term.lower() for term in re.findall(r"[A-Za-z0-9_.+-]+", query) if term]


def first_env(*names: str) -> str:
    for name in names:
        value = os.environ.get(name)
        if value:
            return value.strip().strip('"').strip("'")
    return ""


def split_csv(value: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in value.split(",") if part.strip())


def clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, int(value)))


def truncate_payload(value: Any, max_chars: int) -> str:
    text = json.dumps(value, indent=2, ensure_ascii=False, default=str)
    if len(text) <= max_chars:
        return text
    return text[:max_chars] + "\n... truncated ..."


def load_manifest(target_dir: Path) -> dict[str, Any]:
    manifest_path = target_dir / ".mcp-manifest.json"
    if not manifest_path.exists():
        return {}
    try:
        return json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_manifest(target_dir: Path, manifest: dict[str, Any]) -> None:
    manifest_path = target_dir / ".mcp-manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")


def replace_managed_file(target_dir: Path, manifest_key: str, manifest: dict[str, Any]) -> str | None:
    """If a previous download for this mod key exists in this folder, delete it so
    an update does not leave two versions of the same mod installed side by side."""
    existing = manifest.get(manifest_key)
    if not existing:
        return None
    old_path = target_dir / existing.get("filename", "")
    removed = None
    if old_path.exists():
        old_path.unlink()
        removed = str(old_path)
    return removed


def filename_from_uri(uri: str) -> str:
    parsed = urlparse(uri)
    return Path(parsed.path).name


def safe_filename(filename: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._ -]+", "_", filename).strip(" .")
    return cleaned or "download"


def unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    stem = path.stem
    suffix = path.suffix
    for index in range(1, 10000):
        candidate = path.with_name(f"{stem}-{index}{suffix}")
        if not candidate.exists():
            return candidate
    raise RuntimeError(f"Could not find unique download path for {path}")


def download_uri(uri: str, target_path: Path) -> int:
    req = Request(escape_uri_path(uri), headers={"User-Agent": "nexusmods-mcp/0.1.0"})
    try:
        with urlopen(req, timeout=300) as resp, target_path.open("wb") as fh:
            total = 0
            while True:
                chunk = resp.read(1024 * 1024)
                if not chunk:
                    return total
                fh.write(chunk)
                total += len(chunk)
    except Exception:
        try:
            target_path.unlink()
        except FileNotFoundError:
            pass
        raise


def request_json(url: str, headers: dict[str, str], data: bytes | None = None) -> dict[str, Any]:
    req = Request(url, data=data, headers=headers)
    try:
        with urlopen(req, timeout=60) as resp:
            body = resp.read()
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:1000]
        raise RuntimeError(f"HTTP {exc.code} for {urlparse(url).path}: {detail}") from exc
    except URLError as exc:
        raise RuntimeError(f"Request failed for {urlparse(url).path}: {exc}") from exc
    payload = json.loads(body.decode("utf-8"))
    if not isinstance(payload, dict):
        raise RuntimeError("Unexpected JSON response")
    return payload


def escape_uri_path(uri: str) -> str:
    parsed = urlparse(uri)
    escaped_path = quote(parsed.path, safe="/%")
    return urlunparse((parsed.scheme, parsed.netloc, escaped_path, parsed.params, parsed.query, parsed.fragment))


def read_messages(stream: Any) -> Iterable[tuple[dict[str, Any], str]]:
    while True:
        first_line = stream.readline()
        if not first_line:
            return
        if first_line in (b"\n", b"\r\n"):
            continue
        stripped = first_line.lstrip()
        if stripped.startswith((b"{", b"[")) or b":" not in first_line:
            yield json.loads(first_line.decode("utf-8")), "json-line"
            continue

        headers = parse_headers(first_line, stream)
        length_value = headers.get("content-length")
        if length_value is None:
            raise ValueError(f"Missing Content-Length header: {headers}")
        body = stream.read(int(length_value))
        yield json.loads(body.decode("utf-8")), "framed"


def parse_headers(first_line: bytes, stream: Any) -> dict[str, str]:
    headers: dict[str, str] = {}
    line = first_line
    while line not in (b"\n", b"\r\n", b""):
        key, value = line.decode("ascii", errors="replace").split(":", 1)
        headers[key.strip().lower()] = value.strip()
        line = stream.readline()
    return headers


def write_message(stream: Any, message: dict[str, Any], mode: str = "framed") -> None:
    body = json.dumps(message, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if mode == "json-line":
        stream.write(body + b"\n")
    else:
        stream.write(f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body)
    stream.flush()


def run_stdio(config: Config) -> None:
    server = McpServer(config)
    for message, mode in read_messages(sys.stdin.buffer):
        response = server.handle(message)
        if response is not None:
            write_message(sys.stdout.buffer, response, mode)


def run_tool(config: Config, tool: str, args: dict[str, Any]) -> None:
    server = McpServer(config)
    if tool not in server.tools:
        raise SystemExit(f"Unknown tool: {tool}")
    print(truncate_payload(server.tools[tool][2](args), config.max_result_chars))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Nexus Mods API MCP server")
    parser.add_argument("--tool", help="Run a tool directly for smoke tests instead of MCP stdio")
    parser.add_argument("--args", default="{}", help="JSON arguments for --tool")
    args = parser.parse_args(argv)
    config = Config.load()
    if args.tool:
        run_tool(config, args.tool, json.loads(args.args))
        return
    run_stdio(config)


if __name__ == "__main__":
    main()
