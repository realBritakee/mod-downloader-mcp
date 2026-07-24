from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from modhelper_mcp.core.config import Config
from modhelper_mcp.core.utils import (
    clamp,
    dict_or_empty,
    download_uri,
    filename_from_uri,
    list_or_empty,
    load_manifest,
    normalize_terms,
    replace_managed_file,
    safe_filename,
    save_manifest,
)

CURSEFORGE_ROOT = "https://api.curseforge.com"


class CurseForgeClient:
    """Client wrapper for CurseForge official API endpoints."""

    LOADER_TYPES = {"forge": 2, "cauldron": 3, "liteloader": 4, "fabric": 5, "quilt": 6, "neoforge": 7}

    def __init__(self, config: Config) -> None:
        self.config = config

    def list_games(self, query: str = "", limit: int = 20, index: int = 0) -> dict[str, Any]:
        """Lists games supported on CurseForge."""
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
        """Searches mods on CurseForge with filtering parameters."""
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
        """Fetches metadata for a CurseForge mod by ID."""
        payload = self.request(f"/v1/mods/{int(mod_id)}")
        return curseforge_data_dict(payload)

    def get_mod_files(
        self,
        mod_id: int,
        game_version: str = "",
        loader: str = "",
        index: int = 0,
        page_size: int = 20,
    ) -> dict[str, Any]:
        """Lists files associated with a CurseForge mod."""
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
        """Resolves single best matching file for game version and loader."""
        files = self.get_mod_files(mod_id, game_version=game_version, loader=loader, page_size=50)["files"]
        if not files:
            raise RuntimeError(f"No CurseForge files found for mod {mod_id} matching game_version={game_version!r}, loader={loader!r}")
        return max(files, key=lambda file: file.get("fileDate") or "")

    def get_download_url(self, mod_id: int, file_id: int) -> dict[str, Any]:
        """Gets direct download URL for a CurseForge mod file."""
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
        """Downloads a CurseForge mod file."""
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
        """Downloads mod file and recursively resolves required dependencies."""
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
            if dep.get("relationType") != 3:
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
        """Fetches required, optional, and incompatible dependencies for a mod file."""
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
            raise RuntimeError("Missing CURSEFORGE_API_KEY in environment or configuration")
        query = f"?{urlencode(params)}" if params else ""
        url = f"{CURSEFORGE_ROOT}{path}{query}"
        req = Request(
            url,
            headers={
                "Accept": "application/json",
                "User-Agent": "minecraft-mcp/0.1.0",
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
        "dependencies": [
            {"modId": dep.get("modId"), "relationType": dep.get("relationType")}
            for dep in list_or_empty(file.get("dependencies"))
            if isinstance(dep, dict)
        ],
    }
