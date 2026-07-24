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
    cursor_from_next,
    download_uri,
    filename_from_uri,
    normalize_terms,
    page_results,
    safe_filename,
    thunderstore_package_text,
    unique_path,
)

THUNDERSTORE_ROOT = "https://thunderstore.io"


# Slims a Thunderstore package to its most relevant fields
def slim_thunderstore_package(package: dict[str, Any]) -> dict[str, Any]:
    """Returns a condensed version of a Thunderstore package record."""
    latest = package.get("latest") if isinstance(package.get("latest"), dict) else {}
    return {
        "namespace": package.get("namespace"),
        "name": package.get("name"),
        "full_name": package.get("full_name"),
        "owner": package.get("owner"),
        "description": latest.get("description"),
        "version_number": latest.get("version_number"),
        "download_url": latest.get("download_url"),
        "downloads": package.get("total_downloads"),
        "rating": package.get("rating_score"),
        "is_nsfw": package.get("is_nsfw"),
        "is_pinned": package.get("is_pinned"),
        "is_deprecated": package.get("is_deprecated"),
        "date_created": package.get("date_created"),
        "date_updated": package.get("date_updated"),
        "categories": [
            listing.get("categories", [])
            for listing in (package.get("community_listings") or [])
            if isinstance(listing, dict)
        ],
    }


class ThunderstoreClient:
    """Client wrapper for the Thunderstore experimental REST API."""

    def __init__(self, config: Config) -> None:
        self.config = config

    def list_communities(self, query: str = "", limit: int = 20) -> dict[str, Any]:
        """Lists/searches all Thunderstore communities."""
        payload = self.request("/api/experimental/community/")
        results = page_results(payload)
        terms = normalize_terms(query)
        if terms:
            results = [
                community for community in results
                if all(term in json.dumps(community, ensure_ascii=False).lower() for term in terms)
            ]
        return {"query": query, "matches": results[:clamp(limit, 1, 200)]}

    def search_packages(
        self, query: str = "", community: str = "", limit: int = 20, cursor: str = ""
    ) -> dict[str, Any]:
        """Searches Thunderstore packages across communities with optional query and community filter."""
        path = "/api/experimental/package/"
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
        """Fetches a specific Thunderstore package by namespace and name."""
        payload = self.request(f"/api/experimental/package/{quote(namespace)}/{quote(name)}/")
        if not isinstance(payload, dict):
            raise RuntimeError("Unexpected Thunderstore package response")
        return payload

    def get_package_version(self, namespace: str, name: str, version: str) -> dict[str, Any]:
        """Fetches a specific version of a Thunderstore package."""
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
        """Downloads a Thunderstore package zip, resolving latest version if none specified."""
        version_payload = (
            self.get_package_version(namespace, name, version) if version else self.latest_version(namespace, name)
        )
        download_url = str(version_payload.get("download_url", ""))
        if not download_url:
            raise RuntimeError("Thunderstore package version did not include download_url")
        target_dir = Path(output_dir).expanduser() if output_dir else self.config.download_dir / "thunderstore"
        target_dir.mkdir(parents=True, exist_ok=True)
        target_name = (
            filename
            or filename_from_uri(download_url)
            or f"{namespace}-{name}-{version_payload.get('version_number', 'latest')}.zip"
        )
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
        """Resolves and returns the latest version metadata for a Thunderstore package."""
        package = self.get_package(namespace, name)
        latest = package.get("latest")
        if not isinstance(latest, dict):
            raise RuntimeError("Thunderstore package did not include latest version metadata")
        return latest

    def request(self, path: str, params: dict[str, Any] | None = None) -> Any:
        """Performs a GET request to the Thunderstore API."""
        query = f"?{urlencode(params)}" if params else ""
        url = f"{THUNDERSTORE_ROOT}{path}{query}"
        headers = {"Accept": "application/json", "User-Agent": "minecraft-mcp/0.1.0"}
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
