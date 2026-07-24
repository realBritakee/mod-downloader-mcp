from __future__ import annotations

import time
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from minecraft_mcp.core.config import Config
from minecraft_mcp.core.utils import (
    clamp,
    dict_or_empty,
    download_uri,
    filename_from_uri,
    list_or_empty,
    request_json,
    safe_filename,
    unique_path,
)

STEAM_API_ROOT = "https://api.steampowered.com"


# Slims a Steam Workshop item to its most relevant fields
def slim_steam_workshop_item(item: dict[str, Any]) -> dict[str, Any]:
    """Returns a condensed version of a Steam Workshop published file detail."""
    return {
        "published_file_id": item.get("publishedfileid"),
        "title": item.get("title"),
        "description": (item.get("short_description") or item.get("description") or "")[:500],
        "creator": item.get("creator"),
        "creator_app_id": item.get("creator_appid"),
        "consumer_app_id": item.get("consumer_appid"),
        "file_url": item.get("file_url"),
        "preview_url": item.get("preview_url"),
        "url": item.get("url"),
        "file_size": item.get("file_size"),
        "subscriptions": item.get("subscriptions"),
        "favorited": item.get("favorited"),
        "views": item.get("views"),
        "tags": [tag.get("tag") for tag in item.get("tags", []) if isinstance(tag, dict)],
        "time_created": item.get("time_created"),
        "time_updated": item.get("time_updated"),
    }


class SteamClient:
    """Client wrapper for Steam Web API Workshop endpoints."""

    def __init__(self, config: Config) -> None:
        self.config = config

    def _require_key(self) -> str:
        """Returns the Steam API key or raises if not configured."""
        if not self.config.steam_api_key:
            raise RuntimeError("Missing STEAM_API_KEY in environment or sourced .secrets")
        return self.config.steam_api_key

    def search_workshop(
        self, app_id: int, query: str = "", page: int = 1, page_size: int = 20
    ) -> dict[str, Any]:
        """Queries Steam Workshop items for a specific game by app ID."""
        params: dict[str, Any] = {
            "key": self._require_key(),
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
        """Fetches detailed metadata for up to 50 Workshop items by ID."""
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
        """Returns download info for a Workshop item, including file_url when available."""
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

    def download_workshop_file(
        self, published_file_id: int, output_dir: str = "", filename: str = ""
    ) -> dict[str, Any]:
        """Downloads a Workshop item's direct file if file_url is present."""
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
        """Performs a GET request to the Steam Web API."""
        url = f"{STEAM_API_ROOT}{path}?{urlencode(params)}"
        return request_json(url, {"Accept": "application/json", "User-Agent": "minecraft-mcp/0.1.0"})

    def request_post(self, path: str, data: dict[str, Any]) -> dict[str, Any]:
        """Performs a POST request to the Steam Web API with form-encoded body."""
        url = f"{STEAM_API_ROOT}{path}"
        encoded = urlencode(data).encode("utf-8")
        return request_json(url, {"Accept": "application/json", "User-Agent": "minecraft-mcp/0.1.0"}, encoded)
