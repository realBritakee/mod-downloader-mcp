from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from modhelper_mcp.core.config import Config, split_csv
from modhelper_mcp.core.utils import (
    clamp,
    download_uri,
    filename_from_uri,
    list_or_empty,
    load_manifest,
    replace_managed_file,
    safe_filename,
    save_manifest,
    unique_path,
)

MODRINTH_ROOT = "https://api.modrinth.com/v2"


class ModrinthClient:
    """Client wrapper for Modrinth API v2 endpoints."""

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
        """Searches Modrinth projects with optional facet filters."""
        params: dict[str, Any] = {
            "query": query,
            "index": index,
            "offset": int(offset),
            "limit": clamp(limit, 1, 100),
        }
        if facets:
            params["facets"] = facets
        payload = self.request("/search", params)
        hits = payload.get("hits") if isinstance(payload, dict) else None
        return {
            "query": query,
            "matches": [slim_modrinth_hit(hit) for hit in list_or_empty(hits)],
            "total_hits": payload.get("total_hits") if isinstance(payload, dict) else None,
        }

    def get_project(self, project_id: str) -> dict[str, Any]:
        """Fetches full project metadata from Modrinth."""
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
        """Lists all available versions for a Modrinth project with loader/version filters."""
        params: dict[str, Any] = {}
        if loaders:
            params["loaders"] = json.dumps(list(split_csv(loaders)))
        if game_versions:
            params["game_versions"] = json.dumps(list(split_csv(game_versions)))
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
        """Fetches a specific version's metadata from Modrinth."""
        payload = self.request(f"/version/{quote(version_id)}")
        if not isinstance(payload, dict):
            raise RuntimeError("Unexpected Modrinth version response")
        return slim_modrinth_version(payload)

    def get_best_version(self, project_id: str, game_version: str, loader: str = "") -> dict[str, Any]:
        """Resolves single newest version matching game version and loader."""
        result = self.get_project_versions(project_id, loaders=loader, game_versions=game_version)
        versions = result["versions"]
        if not versions:
            raise RuntimeError(
                f"No Modrinth versions found for project {project_id!r} matching "
                f"game_version={game_version!r}, loader={loader!r}"
            )
        return max(versions, key=lambda version: version.get("date_published") or "")

    def get_download_url(self, version_id: str) -> dict[str, Any]:
        """Gets direct download URL for a Modrinth version."""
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
        """Downloads a Modrinth mod file."""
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
        """Checks if a locally installed jar has a newer version on Modrinth using SHA1 hash lookup."""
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
            "User-Agent": "realBritakee/minecraft-mcp (contact via GitHub)",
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
        is_current = latest.get("id") and any(f.get("filename") == path.name for f in latest.get("files", []))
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
        """Downloads a project and its required dependencies recursively."""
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
            sub = self.download_with_dependencies(dep_project_id, game_version, loader, output_dir, replace_existing, visited)
            downloaded.extend(sub["downloaded"])
            skipped.extend(sub["skipped"])

        return {"downloaded": downloaded, "skipped": skipped}

    def get_dependencies(self, version_id: str) -> dict[str, Any]:
        """Fetches required, optional, incompatible, and embedded dependencies for a version."""
        version = self.get_version(version_id)
        required: list[dict[str, Any]] = []
        optional: list[dict[str, Any]] = []
        incompatible: list[dict[str, Any]] = []
        embedded: list[dict[str, Any]] = []
        buckets = {"required": required, "optional": optional, "incompatible": incompatible, "embedded": embedded}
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
        from urllib.parse import urlencode
        query = f"?{urlencode(params)}" if params else ""
        url = f"{MODRINTH_ROOT}{path}{query}"
        headers = {
            "User-Agent": "realBritakee/minecraft-mcp (contact via GitHub)",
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


# Slimmed payload helpers - referenced by nexus.py, curseforge.py, steam.py via utils re-export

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
    from modhelper_mcp.core.utils import list_or_empty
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
            {"url": file.get("url"), "filename": file.get("filename"), "primary": file.get("primary"), "size": file.get("size")}
            for file in list_or_empty(version.get("files"))
            if isinstance(file, dict)
        ],
        "dependencies": [
            {"project_id": dep.get("project_id"), "version_id": dep.get("version_id"), "dependency_type": dep.get("dependency_type")}
            for dep in list_or_empty(version.get("dependencies"))
            if isinstance(dep, dict)
        ],
    }
