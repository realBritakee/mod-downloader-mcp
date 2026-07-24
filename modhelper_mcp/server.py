"""ModHelper-MCP server - lightweight dispatch entrypoint.

All tool handler logic lives in modhelper_mcp/tools/*.py.
All API client logic lives in modhelper_mcp/clients/*.py.
Shared utilities and configuration live in modhelper_mcp/core/*.py.
This file wires everything together and runs the JSON-RPC stdio loop.
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any, Callable

from modhelper_mcp.core.config import Config
from modhelper_mcp.core.utils import (
    read_messages,
    truncate_payload,
    write_message,
)
from modhelper_mcp.clients.nexus import NexusClient
from modhelper_mcp.clients.curseforge import CurseForgeClient
from modhelper_mcp.clients.modrinth import ModrinthClient
from modhelper_mcp.clients.thunderstore import ThunderstoreClient
from modhelper_mcp.clients.steam import SteamClient
from modhelper_mcp.tools.git_manager import handle_clone_reference, handle_download_mdk_template
from modhelper_mcp.tools.code_search import (
    handle_sync_platform_documentation,
    handle_search_platform_documentation,
    handle_search_reference_code,
)
from modhelper_mcp.tools.dev_environment import handle_setup_dev_server, handle_launch_dev_client
from modhelper_mcp.tools.template_config import handle_configure_template
from modhelper_mcp.tools.cleanup import handle_workspace_cleanup

# Phase 1 integrations
from modhelper_mcp.tools.modding_knowledge import (
    handle_explain_concept,
    handle_get_example,
    handle_search_modding_docs,
    handle_get_minecraft_version_info,
    handle_search_mappings,
    handle_get_class_details,
    handle_lookup_obfuscated,
    handle_get_method_signature,
    handle_list_mapping_versions,
    handle_browse_package,
    handle_search_mod_examples,
    handle_get_mod_example,
    handle_list_canonical_mods,
    handle_list_mod_categories,
    handle_get_mod_patterns,
)
from modhelper_mcp.tools.ingame_automation import (
    handle_bot_connect,
    handle_bot_disconnect,
    handle_bot_move_control,
    handle_bot_look_at,
    handle_bot_get_position,
    handle_bot_move_to,
    handle_bot_send_chat,
    handle_bot_check_inventory,
    handle_bot_equip_item,
    handle_bot_inventory_details,
    handle_bot_toss_item,
    handle_bot_get_nearby_entities,
    handle_bot_attack_entity,
    handle_bot_use_on_entity,
    handle_bot_follow_entity,
    handle_bot_dig_block,
    handle_bot_place_block,
    handle_bot_open_container,
    handle_bot_withdraw_item,
    handle_bot_deposit_item,
    handle_bot_close_container,
    handle_bot_get_recipes,
    handle_bot_craft_item,
    handle_bot_get_nearby_players,
    handle_bot_get_server_info,
)

__version__ = "0.2.0"


# Helper schema builders keep tool registration readable
def _download_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "required": ["game_domain_name", "mod_id", "file_id"],
        "properties": {
            "game_domain_name": {"type": "string"},
            "mod_id": {"type": "integer"},
            "file_id": {"type": "integer"},
        },
    }


def _thunderstore_package_schema(required_version: bool) -> dict[str, Any]:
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


def _curseforge_file_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "required": ["mod_id", "file_id"],
        "properties": {"mod_id": {"type": "integer"}, "file_id": {"type": "integer"}},
    }


def _steam_file_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "required": ["published_file_id"],
        "properties": {"published_file_id": {"type": "integer"}},
    }


# Maps logical group names to the set of tool keys belonging to each platform or feature area.
# Used for both auto-disabling (when API keys are absent) and explicit opt-out via env var.
TOOL_GROUPS: dict[str, set[str]] = {
    "nexus": {
        "validate_api_key", "find_games", "search_mods", "get_mod",
        "list_mod_files", "get_download_links", "download_mod_file",
    },
    "thunderstore": {
        "thunderstore_list_communities", "thunderstore_search_packages",
        "thunderstore_get_package", "thunderstore_get_package_version",
        "thunderstore_download_package",
    },
    "curseforge": {
        "curseforge_list_games", "curseforge_search_mods", "curseforge_get_mod",
        "curseforge_get_mod_files", "curseforge_get_best_file", "curseforge_get_download_url",
        "curseforge_download_file", "curseforge_get_mod_dependencies",
        "curseforge_download_with_dependencies",
    },
    "modrinth": {
        "modrinth_search", "modrinth_get_project", "modrinth_get_project_versions",
        "modrinth_get_best_version", "modrinth_get_version", "modrinth_get_download_url",
        "modrinth_download_file", "modrinth_check_for_update",
        "modrinth_get_dependencies", "modrinth_download_with_dependencies",
    },
    "steam": {
        "steam_search_workshop", "steam_get_workshop_details",
        "steam_get_workshop_download_info", "steam_download_workshop_file",
    },
    "git": {"clone_source_reference", "download_mdk_template"},
    "docs": {"search_reference_code", "sync_platform_documentation", "search_platform_documentation"},
    "dev": {"setup_dev_server", "launch_dev_client", "configure_mod_template", "cleanup_workspace_references"},
    # Modding knowledge tools (SQLite-backed, require mcmodding-mcp indexer)
    "knowledge": {
        "explain_concept", "get_example", "search_modding_docs",
        "get_minecraft_version_info", "search_mappings", "get_class_details",
        "lookup_obfuscated", "get_method_signature", "list_mapping_versions",
        "browse_package", "search_mod_examples", "get_mod_example",
        "list_canonical_mods", "list_mod_categories", "get_mod_patterns",
    },
    # In-game automation tools (require Node.js + mineflayer npm packages)
    "automation": {
        "bot_connect", "bot_disconnect", "bot_move_control", "bot_look_at",
        "bot_get_position", "bot_move_to", "bot_send_chat", "bot_check_inventory",
        "bot_equip_item", "bot_inventory_details", "bot_toss_item",
        "bot_get_nearby_entities", "bot_attack_entity", "bot_use_on_entity",
        "bot_follow_entity", "bot_dig_block", "bot_place_block",
        "bot_open_container", "bot_withdraw_item", "bot_deposit_item",
        "bot_close_container", "bot_get_recipes", "bot_craft_item",
        "bot_get_nearby_players", "bot_get_server_info",
    },
}


class McpServer:
    """JSON-RPC MCP server that dispatches tool calls to modular handler functions.
    Each tool tuple is (description, inputSchema, callable). The callable receives
    the raw args dict and returns a JSON-serializable payload."""

    def __init__(self, config: Config) -> None:
        self.config = config

        # Instantiate API clients once; they are reused across all tool calls
        nexus = NexusClient(config)
        curseforge = CurseForgeClient(config)
        modrinth = ModrinthClient(config)
        thunderstore = ThunderstoreClient(config)
        steam = SteamClient(config)

        self.tools: dict[str, tuple[str, dict[str, Any], Callable[[dict[str, Any]], Any]]] = {

            # ------------------------------------------------------------------ Nexus Mods
            "validate_api_key": (
                "Validate the configured Nexus Mods API key and show account capability fields.",
                {"type": "object", "properties": {}},
                lambda _args: nexus.validate_api_key(),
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
                lambda args: nexus.find_games(
                    str(args.get("query", "")),
                    int(args.get("limit", 20)),
                    bool(args.get("include_unapproved", False)),
                ),
            ),
            "search_mods": (
                "Search official Nexus API mod feeds for a game.",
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
                lambda args: nexus.search_mods(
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
                lambda args: nexus.get_mod(str(args["game_domain_name"]), int(args["mod_id"])),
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
                lambda args: nexus.list_mod_files(
                    str(args["game_domain_name"]), int(args["mod_id"]), str(args.get("category", ""))
                ),
            ),
            "get_download_links": (
                "Get official temporary Nexus CDN links, ranked by premium/free and location preference.",
                _download_schema(),
                lambda args: nexus.get_download_links(
                    str(args["game_domain_name"]), int(args["mod_id"]), int(args["file_id"])
                ),
            ),
            "download_mod_file": (
                "Download a Nexus mod file through the best official API-provided CDN link.",
                {
                    **_download_schema(),
                    "properties": {
                        **_download_schema()["properties"],
                        "output_dir": {"type": "string"},
                        "filename": {"type": "string"},
                    },
                },
                lambda args: nexus.download_mod_file(
                    str(args["game_domain_name"]),
                    int(args["mod_id"]),
                    int(args["file_id"]),
                    str(args.get("output_dir", "")),
                    str(args.get("filename", "")),
                ),
            ),

            # ------------------------------------------------------------------ Thunderstore
            "thunderstore_list_communities": (
                "List/search Thunderstore communities using the official API.",
                {
                    "type": "object",
                    "properties": {"query": {"type": "string"}, "limit": {"type": "integer"}},
                },
                lambda args: thunderstore.list_communities(
                    str(args.get("query", "")), int(args.get("limit", 20))
                ),
            ),
            "thunderstore_search_packages": (
                "Search Thunderstore packages with optional query and community filter.",
                {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string"},
                        "community": {"type": "string"},
                        "limit": {"type": "integer"},
                        "cursor": {"type": "string"},
                    },
                },
                lambda args: thunderstore.search_packages(
                    str(args.get("query", "")),
                    str(args.get("community", "")),
                    int(args.get("limit", 20)),
                    str(args.get("cursor", "")),
                ),
            ),
            "thunderstore_get_package": (
                "Fetch a Thunderstore package by namespace and name.",
                _thunderstore_package_schema(False),
                lambda args: thunderstore.get_package(str(args["namespace"]), str(args["name"])),
            ),
            "thunderstore_get_package_version": (
                "Fetch a specific version of a Thunderstore package.",
                _thunderstore_package_schema(True),
                lambda args: thunderstore.get_package_version(
                    str(args["namespace"]), str(args["name"]), str(args["version"])
                ),
            ),
            "thunderstore_download_package": (
                "Download a Thunderstore package zip.",
                {
                    **_thunderstore_package_schema(False),
                    "properties": {
                        **_thunderstore_package_schema(False)["properties"],
                        "output_dir": {"type": "string"},
                        "filename": {"type": "string"},
                    },
                },
                lambda args: thunderstore.download_package(
                    str(args["namespace"]),
                    str(args["name"]),
                    str(args.get("version", "")),
                    str(args.get("output_dir", "")),
                    str(args.get("filename", "")),
                ),
            ),

            # ------------------------------------------------------------------ CurseForge
            "curseforge_list_games": (
                "List or search all CurseForge games.",
                {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string"},
                        "limit": {"type": "integer"},
                        "index": {"type": "integer"},
                    },
                },
                lambda args: curseforge.list_games(
                    str(args.get("query", "")), int(args.get("limit", 20)), int(args.get("index", 0))
                ),
            ),
            "curseforge_search_mods": (
                "Search CurseForge mods by game ID with optional filters.",
                {
                    "type": "object",
                    "required": ["game_id"],
                    "properties": {
                        "game_id": {"type": "integer"},
                        "query": {"type": "string"},
                        "class_id": {"type": "integer"},
                        "category_id": {"type": "integer"},
                        "game_version": {"type": "string"},
                        "loader": {"type": "string"},
                        "sort_field": {"type": "integer"},
                        "sort_order": {"type": "string"},
                        "index": {"type": "integer"},
                        "page_size": {"type": "integer"},
                    },
                },
                lambda args: curseforge.search_mods(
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
                "Fetch CurseForge mod metadata by mod ID.",
                {
                    "type": "object",
                    "required": ["mod_id"],
                    "properties": {"mod_id": {"type": "integer"}},
                },
                lambda args: curseforge.get_mod(int(args["mod_id"])),
            ),
            "curseforge_get_mod_files": (
                "List files for a CurseForge mod with optional game version and loader filters.",
                {
                    "type": "object",
                    "required": ["mod_id"],
                    "properties": {
                        "mod_id": {"type": "integer"},
                        "game_version": {"type": "string"},
                        "loader": {"type": "string"},
                        "index": {"type": "integer"},
                        "page_size": {"type": "integer"},
                    },
                },
                lambda args: curseforge.get_mod_files(
                    int(args["mod_id"]),
                    str(args.get("game_version", "")),
                    str(args.get("loader", "")),
                    int(args.get("index", 0)),
                    int(args.get("page_size", 20)),
                ),
            ),
            "curseforge_get_best_file": (
                "Resolve the single newest CurseForge file matching a game version and loader.",
                {
                    "type": "object",
                    "required": ["mod_id", "game_version"],
                    "properties": {
                        "mod_id": {"type": "integer"},
                        "game_version": {"type": "string"},
                        "loader": {"type": "string"},
                    },
                },
                lambda args: curseforge.get_best_file(
                    int(args["mod_id"]), str(args["game_version"]), str(args.get("loader", ""))
                ),
            ),
            "curseforge_get_download_url": (
                "Get direct download URL for a CurseForge mod file.",
                _curseforge_file_schema(),
                lambda args: curseforge.get_download_url(int(args["mod_id"]), int(args["file_id"])),
            ),
            "curseforge_download_file": (
                "Download a CurseForge mod file.",
                {
                    **_curseforge_file_schema(),
                    "properties": {
                        **_curseforge_file_schema()["properties"],
                        "output_dir": {"type": "string"},
                        "filename": {"type": "string"},
                        "replace_existing": {"type": "boolean"},
                    },
                },
                lambda args: curseforge.download_file(
                    int(args["mod_id"]),
                    int(args["file_id"]),
                    str(args.get("output_dir", "")),
                    str(args.get("filename", "")),
                    bool(args.get("replace_existing", False)),
                ),
            ),
            "curseforge_get_mod_dependencies": (
                "Resolve required, optional, and incompatible dependencies for a CurseForge mod file.",
                _curseforge_file_schema(),
                lambda args: curseforge.get_dependencies(int(args["mod_id"]), int(args["file_id"])),
            ),
            "curseforge_download_with_dependencies": (
                "Download CurseForge mod and all required dependencies recursively.",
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
                lambda args: curseforge.download_with_dependencies(
                    int(args["mod_id"]),
                    str(args["game_version"]),
                    str(args.get("loader", "")),
                    str(args.get("output_dir", "")),
                    bool(args.get("replace_existing", False)),
                ),
            ),

            # ------------------------------------------------------------------ Modrinth
            "modrinth_search": (
                "Search Modrinth projects with optional facets.",
                {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string"},
                        "facets": {"type": "string"},
                        "index": {"type": "string"},
                        "offset": {"type": "integer"},
                        "limit": {"type": "integer"},
                    },
                },
                lambda args: modrinth.search_projects(
                    str(args.get("query", "")),
                    str(args.get("facets", "")),
                    str(args.get("index", "relevance")),
                    int(args.get("offset", 0)),
                    int(args.get("limit", 20)),
                ),
            ),
            "modrinth_get_project": (
                "Fetch Modrinth project metadata by slug or ID.",
                {
                    "type": "object",
                    "required": ["project_id"],
                    "properties": {"project_id": {"type": "string"}},
                },
                lambda args: modrinth.get_project(str(args["project_id"])),
            ),
            "modrinth_get_project_versions": (
                "List all versions of a Modrinth project with optional loader and game version filters.",
                {
                    "type": "object",
                    "required": ["project_id"],
                    "properties": {
                        "project_id": {"type": "string"},
                        "loaders": {"type": "string"},
                        "game_versions": {"type": "string"},
                        "featured": {"type": "boolean"},
                    },
                },
                lambda args: modrinth.get_project_versions(
                    str(args["project_id"]),
                    str(args.get("loaders", "")),
                    str(args.get("game_versions", "")),
                    args.get("featured"),
                ),
            ),
            "modrinth_get_best_version": (
                "Resolve the single newest Modrinth version matching a game version and loader.",
                {
                    "type": "object",
                    "required": ["project_id", "game_version"],
                    "properties": {
                        "project_id": {"type": "string"},
                        "game_version": {"type": "string"},
                        "loader": {"type": "string"},
                    },
                },
                lambda args: modrinth.get_best_version(
                    str(args["project_id"]), str(args["game_version"]), str(args.get("loader", ""))
                ),
            ),
            "modrinth_get_version": (
                "Fetch a specific Modrinth version by version ID.",
                {
                    "type": "object",
                    "required": ["version_id"],
                    "properties": {"version_id": {"type": "string"}},
                },
                lambda args: modrinth.get_version(str(args["version_id"])),
            ),
            "modrinth_get_download_url": (
                "Get the primary download URL for a Modrinth version ID.",
                {
                    "type": "object",
                    "required": ["version_id"],
                    "properties": {"version_id": {"type": "string"}},
                },
                lambda args: modrinth.get_download_url(str(args["version_id"])),
            ),
            "modrinth_download_file": (
                "Download a Modrinth version's primary file. Set replace_existing=true to update an installed copy.",
                {
                    "type": "object",
                    "required": ["version_id"],
                    "properties": {
                        "version_id": {"type": "string"},
                        "output_dir": {"type": "string"},
                        "filename": {"type": "string"},
                        "replace_existing": {
                            "type": "boolean",
                            "description": "Delete this project's previously downloaded file in output_dir first.",
                        },
                    },
                },
                lambda args: modrinth.download_file(
                    str(args["version_id"]),
                    str(args.get("output_dir", "")),
                    str(args.get("filename", "")),
                    bool(args.get("replace_existing", False)),
                ),
            ),
            "modrinth_check_for_update": (
                "Hash a locally installed jar and check Modrinth for a newer version without knowing the project ID.",
                {
                    "type": "object",
                    "required": ["file_path"],
                    "properties": {
                        "file_path": {"type": "string"},
                        "game_versions": {"type": "string"},
                        "loaders": {"type": "string"},
                    },
                },
                lambda args: modrinth.check_for_update(
                    str(args["file_path"]), str(args.get("game_versions", "")), str(args.get("loaders", ""))
                ),
            ),
            "modrinth_get_dependencies": (
                "Resolve required/optional/incompatible/embedded dependency projects for a Modrinth version.",
                {"type": "object", "required": ["version_id"], "properties": {"version_id": {"type": "string"}}},
                lambda args: modrinth.get_dependencies(str(args["version_id"])),
            ),
            "modrinth_download_with_dependencies": (
                "Download the best-matching Modrinth version and all required dependencies recursively.",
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
                lambda args: modrinth.download_with_dependencies(
                    str(args["project_id"]),
                    str(args["game_version"]),
                    str(args.get("loader", "")),
                    str(args.get("output_dir", "")),
                    bool(args.get("replace_existing", False)),
                ),
            ),

            # ------------------------------------------------------------------ Steam Workshop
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
                lambda args: steam.search_workshop(
                    int(args["app_id"]), str(args.get("query", "")),
                    int(args.get("page", 1)), int(args.get("page_size", 20)),
                ),
            ),
            "steam_get_workshop_details": (
                "Fetch Steam Workshop published-file metadata for one or more IDs.",
                {
                    "type": "object",
                    "required": ["published_file_ids"],
                    "properties": {"published_file_ids": {"type": "array", "items": {"type": "integer"}}},
                },
                lambda args: steam.get_workshop_details([int(v) for v in args["published_file_ids"]]),
            ),
            "steam_get_workshop_download_info": (
                "Return direct Steam Workshop file_url when exposed, plus official Steam subscribe URI.",
                _steam_file_schema(),
                lambda args: steam.get_workshop_download_info(int(args["published_file_id"])),
            ),
            "steam_download_workshop_file": (
                "Best-effort Steam Workshop download when Steam exposes a direct file_url.",
                {
                    **_steam_file_schema(),
                    "properties": {
                        **_steam_file_schema()["properties"],
                        "output_dir": {"type": "string"},
                        "filename": {"type": "string"},
                    },
                },
                lambda args: steam.download_workshop_file(
                    int(args["published_file_id"]),
                    str(args.get("output_dir", "")),
                    str(args.get("filename", "")),
                ),
            ),

            # ------------------------------------------------------------------ Git & MDK Tools
            "clone_source_reference": (
                "Resolve GitHub repository via Modrinth/CurseForge API and clone into references/mc_VERSION/LOADER/NAME with --depth 1.",
                {
                    "type": "object",
                    "required": ["platform", "project_id", "game_version", "loader", "mod_name"],
                    "properties": {
                        "platform": {"type": "string", "enum": ["modrinth", "curseforge"]},
                        "project_id": {"type": "string"},
                        "game_version": {"type": "string"},
                        "loader": {
                            "type": "string",
                            "enum": ["neoforge", "forge", "fabric", "quilt", "multiloader"],
                        },
                        "mod_name": {"type": "string"},
                    },
                },
                lambda args: handle_clone_reference(
                    modrinth, curseforge,
                    str(args["platform"]), str(args["project_id"]),
                    str(args["game_version"]), str(args["loader"]), str(args["mod_name"]),
                ),
            ),
            "download_mdk_template": (
                "Shallow-clone official MDKs or multi-loader template repositories into references/mdks/ or references/templates/.",
                {
                    "type": "object",
                    "required": ["loader", "game_version", "target_name"],
                    "properties": {
                        "loader": {
                            "type": "string",
                            "enum": ["neoforge", "forge", "fabric", "multiloader", "stonecutter"],
                        },
                        "game_version": {"type": "string"},
                        "target_name": {"type": "string"},
                    },
                },
                lambda args: handle_download_mdk_template(
                    str(args["loader"]), str(args["game_version"]), str(args["target_name"])
                ),
            ),

            # ------------------------------------------------------------------ Code & Doc Search
            "search_reference_code": (
                "Line-by-line local code search across cloned reference repositories in references/ (capped at 50 matches).",
                {
                    "type": "object",
                    "required": ["game_version", "loader", "mod_name", "query"],
                    "properties": {
                        "game_version": {"type": "string"},
                        "loader": {"type": "string"},
                        "mod_name": {"type": "string"},
                        "query": {"type": "string"},
                        "file_extension": {"type": "string"},
                    },
                },
                lambda args: handle_search_reference_code(
                    str(args["game_version"]), str(args["loader"]),
                    str(args["mod_name"]), str(args["query"]),
                    str(args.get("file_extension", "")),
                ),
            ),
            "sync_platform_documentation": (
                "Shallow-clone or update official markdown documentation for neoforge, forge, or fabric into docs/PLATFORM.",
                {
                    "type": "object",
                    "required": ["platform"],
                    "properties": {
                        "platform": {"type": "string", "enum": ["neoforge", "forge", "fabric"]},
                    },
                },
                lambda args: handle_sync_platform_documentation(str(args["platform"])),
            ),
            "search_platform_documentation": (
                "Search local offline markdown documentation in docs/PLATFORM (capped at 30 matches).",
                {
                    "type": "object",
                    "required": ["platform", "query"],
                    "properties": {
                        "platform": {"type": "string", "enum": ["neoforge", "forge", "fabric"]},
                        "query": {"type": "string"},
                    },
                },
                lambda args: handle_search_platform_documentation(str(args["platform"]), str(args["query"])),
            ),

            # ------------------------------------------------------------------ Dev Environment
            "setup_dev_server": (
                "Bootstrap a headless Minecraft dev server under run/server_VERSION_LOADER with eula=true and start script.",
                {
                    "type": "object",
                    "required": ["loader", "game_version"],
                    "properties": {
                        "loader": {"type": "string", "enum": ["neoforge", "forge", "fabric"]},
                        "game_version": {"type": "string"},
                        "specific_version": {"type": "string"},
                    },
                },
                lambda args: handle_setup_dev_server(
                    str(args["loader"]), str(args["game_version"]), str(args.get("specific_version", ""))
                ),
            ),
            "launch_dev_client": (
                "Asynchronously launch a dev client via Gradle runClient in a separate console without blocking.",
                {
                    "type": "object",
                    "required": ["project_name"],
                    "properties": {
                        "project_name": {"type": "string"},
                        "username": {"type": "string"},
                    },
                },
                lambda args: handle_launch_dev_client(
                    str(args["project_name"]), str(args.get("username", "Dev"))
                ),
            ),

            # ------------------------------------------------------------------ Template Config
            "configure_mod_template": (
                "Refactor a cloned MDK/template by replacing boilerplate placeholders and restructuring Java package directories.",
                {
                    "type": "object",
                    "required": ["target_name", "mod_id", "group_id", "mod_name", "author"],
                    "properties": {
                        "target_name": {"type": "string"},
                        "mod_id": {"type": "string"},
                        "group_id": {"type": "string"},
                        "mod_name": {"type": "string"},
                        "author": {"type": "string"},
                        "github_repo": {"type": "string"},
                    },
                },
                lambda args: handle_configure_template(
                    str(args["target_name"]), str(args["mod_id"]),
                    str(args["group_id"]), str(args["mod_name"]),
                    str(args["author"]), str(args.get("github_repo", "")),
                ),
            ),

            # ------------------------------------------------------------------ Cleanup
            "cleanup_workspace_references": (
                "Safely remove cached reference/doc directories under references/ and docs/ to free disk space.",
                {
                    "type": "object",
                    "required": ["target_type"],
                    "properties": {
                        "target_type": {
                            "type": "string",
                            "enum": ["all", "mdks", "templates", "docs", "specific_mod"],
                        },
                        "game_version": {"type": "string"},
                        "loader": {"type": "string"},
                        "mod_name": {"type": "string"},
                    },
                },
                lambda args: handle_workspace_cleanup(
                    str(args["target_type"]),
                    str(args.get("game_version", "")),
                    str(args.get("loader", "")),
                    str(args.get("mod_name", "")),
                ),
            ),

            # ================================================================ Modding Knowledge
            # Tools backed by local SQLite databases populated by the mcmodding-mcp indexer.
            # All 15 tools degrade gracefully (return helpful message) when DBs are absent.

            "explain_concept": (
                "Explain a Minecraft modding concept (mixin, registry, event, etc.) using indexed documentation. Uses FTS + LIKE fallback search.",
                {
                    "type": "object",
                    "required": ["concept"],
                    "properties": {
                        "concept": {"type": "string", "description": "Concise term to explain, e.g. 'mixin', 'registry', 'sided logic'"},
                    },
                },
                handle_explain_concept,
            ),
            "get_example": (
                "Retrieve verified code examples from indexed documentation with optional language, loader, and version filters.",
                {
                    "type": "object",
                    "required": ["topic"],
                    "properties": {
                        "topic":             {"type": "string"},
                        "language":          {"type": "string"},
                        "loader":            {"type": "string"},
                        "minecraft_version": {"type": "string"},
                        "limit":             {"type": "integer"},
                    },
                },
                handle_get_example,
            ),
            "search_modding_docs": (
                "Full-text search over indexed Minecraft modding documentation with category, loader, and version filters.",
                {
                    "type": "object",
                    "required": ["query"],
                    "properties": {
                        "query":             {"type": "string"},
                        "category":          {"type": "string"},
                        "loader":            {"type": "string"},
                        "minecraft_version": {"type": "string"},
                        "include_code":      {"type": "boolean"},
                        "limit":             {"type": "integer"},
                    },
                },
                handle_search_modding_docs,
            ),
            "get_minecraft_version_info": (
                "Return Minecraft version(s) present in the indexed documentation. Pass type='all' to list all versions.",
                {
                    "type": "object",
                    "properties": {
                        "type": {"type": "string", "enum": ["latest", "all"]},
                    },
                },
                handle_get_minecraft_version_info,
            ),

            # --- Parchment Mappings (optional SQLite database) ---
            "search_mappings": (
                "Search Minecraft class/method/field mappings from Parchment data. Returns deobfuscated names, param names, and Javadocs.",
                {
                    "type": "object",
                    "required": ["query"],
                    "properties": {
                        "query":             {"type": "string"},
                        "type":              {"type": "string", "enum": ["class", "method", "field", "all"]},
                        "minecraft_version": {"type": "string"},
                        "package_filter":    {"type": "string"},
                        "include_javadoc":   {"type": "boolean"},
                        "limit":             {"type": "integer"},
                    },
                },
                handle_search_mappings,
            ),
            "get_class_details": (
                "Get all mapped methods and fields for a specific Minecraft class with parameter names and Javadocs.",
                {
                    "type": "object",
                    "required": ["class_name"],
                    "properties": {
                        "class_name":        {"type": "string"},
                        "minecraft_version": {"type": "string"},
                        "include_methods":   {"type": "boolean"},
                        "include_fields":    {"type": "boolean"},
                    },
                },
                handle_get_class_details,
            ),
            "lookup_obfuscated": (
                "Resolve an obfuscated Minecraft name (e.g. m_46859_) to its deobfuscated name via Parchment mappings.",
                {
                    "type": "object",
                    "required": ["obfuscated_name"],
                    "properties": {
                        "obfuscated_name":   {"type": "string"},
                        "minecraft_version": {"type": "string"},
                    },
                },
                handle_lookup_obfuscated,
            ),
            "get_method_signature": (
                "Get the full signature, descriptor, parameters, and Javadoc of a specific Minecraft method.",
                {
                    "type": "object",
                    "required": ["class_name", "method_name"],
                    "properties": {
                        "class_name":        {"type": "string"},
                        "method_name":       {"type": "string"},
                        "minecraft_version": {"type": "string"},
                    },
                },
                handle_get_method_signature,
            ),
            "list_mapping_versions": (
                "List all Minecraft versions available in the Parchment mappings database.",
                {
                    "type": "object",
                    "properties": {
                        "include_stats": {"type": "boolean"},
                    },
                },
                handle_list_mapping_versions,
            ),
            "browse_package": (
                "Browse all mapped classes inside a specific Minecraft package (e.g. net.minecraft.world.level.block).",
                {
                    "type": "object",
                    "required": ["package_name"],
                    "properties": {
                        "package_name":      {"type": "string"},
                        "minecraft_version": {"type": "string"},
                    },
                },
                handle_browse_package,
            ),

            # --- Canonical Mod Examples (optional SQLite database) ---
            "search_mod_examples": (
                "Search real-world code examples from popular open-source mods (Create, Botania, AE2). Filter by mod, category, pattern, complexity.",
                {
                    "type": "object",
                    "properties": {
                        "query":         {"type": "string"},
                        "mod":           {"type": "string"},
                        "category":      {"type": "string"},
                        "pattern_type":  {"type": "string"},
                        "complexity":    {"type": "string", "enum": ["beginner", "intermediate", "advanced", "expert"]},
                        "min_quality":   {"type": "number"},
                        "featured_only": {"type": "boolean"},
                        "limit":         {"type": "integer"},
                    },
                },
                handle_search_mod_examples,
            ),
            "get_mod_example": (
                "Get full details of a canonical mod example by ID: complete code, best practices, pitfalls, and related examples.",
                {
                    "type": "object",
                    "required": ["id"],
                    "properties": {
                        "id":              {"type": "integer"},
                        "include_related": {"type": "boolean"},
                    },
                },
                handle_get_mod_example,
            ),
            "list_canonical_mods": (
                "List all indexed canonical mods with example counts, star counts, and descriptions.",
                {
                    "type": "object",
                    "properties": {
                        "include_stats": {"type": "boolean"},
                    },
                },
                handle_list_canonical_mods,
            ),
            "list_mod_categories": (
                "List available pattern categories in the mod examples database with their example counts.",
                {"type": "object", "properties": {}},
                lambda args: handle_list_mod_categories(args),
            ),
            "get_mod_patterns": (
                "List all specific implementation pattern types with example counts from indexed canonical mods.",
                {"type": "object", "properties": {}},
                lambda args: handle_get_mod_patterns(args),
            ),

            # ================================================================ In-Game Automation
            # All 25 tools communicate with a long-lived mineflayer_worker.js child process.
            # Requires Node.js 18+ and: npm install mineflayer mineflayer-pathfinder vec3
            # CRITICAL: bot_connect accepts 'minecraft_version' to pin the protocol version,
            # preventing packet desync between Forge 1.20.1 and NeoForge 1.21.1 servers.

            "bot_connect": (
                "Connect a MineFlayer bot to a Minecraft server. Pass minecraft_version ('1.20.1' or '1.21.1') to enforce the correct packet protocol.",
                {
                    "type": "object",
                    "required": ["host", "username"],
                    "properties": {
                        "host":              {"type": "string", "description": "Server hostname or IP"},
                        "port":              {"type": "integer", "description": "Server port (default 25565)"},
                        "username":          {"type": "string", "description": "Bot username"},
                        "password":          {"type": "string", "description": "Password for premium accounts"},
                        "minecraft_version": {"type": "string", "description": "Target protocol version, e.g. '1.20.1' for Forge or '1.21.1' for NeoForge"},
                    },
                },
                handle_bot_connect,
            ),
            "bot_disconnect": (
                "Disconnect the active MineFlayer bot from the server.",
                {"type": "object", "properties": {}},
                handle_bot_disconnect,
            ),
            "bot_move_control": (
                "Send a directional movement command (forward/back/left/right/jump/sprint/sneak/stop) for a given duration in seconds.",
                {
                    "type": "object",
                    "required": ["action"],
                    "properties": {
                        "action":   {"type": "string", "enum": ["forward", "back", "left", "right", "jump", "sprint", "sneak", "stop"]},
                        "duration": {"type": "number", "description": "Duration in seconds (default 1)"},
                    },
                },
                handle_bot_move_control,
            ),
            "bot_look_at": (
                "Rotate the bot to look at a specific world coordinate.",
                {
                    "type": "object",
                    "required": ["x", "y", "z"],
                    "properties": {
                        "x": {"type": "number"},
                        "y": {"type": "number"},
                        "z": {"type": "number"},
                    },
                },
                handle_bot_look_at,
            ),
            "bot_get_position": (
                "Return the bot's current X/Y/Z world position.",
                {"type": "object", "properties": {}},
                handle_bot_get_position,
            ),
            "bot_move_to": (
                "Pathfind the bot to a target block coordinate using mineflayer-pathfinder.",
                {
                    "type": "object",
                    "required": ["x", "y", "z"],
                    "properties": {
                        "x": {"type": "number"},
                        "y": {"type": "number"},
                        "z": {"type": "number"},
                    },
                },
                handle_bot_move_to,
            ),
            "bot_send_chat": (
                "Send a chat message to the Minecraft server as the bot.",
                {
                    "type": "object",
                    "required": ["message"],
                    "properties": {"message": {"type": "string"}},
                },
                handle_bot_send_chat,
            ),
            "bot_check_inventory": (
                "List all items currently in the bot's inventory.",
                {"type": "object", "properties": {}},
                handle_bot_check_inventory,
            ),
            "bot_equip_item": (
                "Equip an inventory item to hand, head, torso, legs, or feet slot.",
                {
                    "type": "object",
                    "required": ["item_name"],
                    "properties": {
                        "item_name":   {"type": "string"},
                        "destination": {"type": "string", "enum": ["hand", "head", "torso", "legs", "feet"]},
                    },
                },
                handle_bot_equip_item,
            ),
            "bot_inventory_details": (
                "Return a rich inventory dump: held item, armor slots, all items with durability and enchantments.",
                {"type": "object", "properties": {}},
                handle_bot_inventory_details,
            ),
            "bot_toss_item": (
                "Drop items from the bot's inventory onto the ground.",
                {
                    "type": "object",
                    "required": ["item_name"],
                    "properties": {
                        "item_name": {"type": "string"},
                        "amount":    {"type": "integer"},
                    },
                },
                handle_bot_toss_item,
            ),
            "bot_get_nearby_entities": (
                "List all entities within a radius of the bot, grouped by type with distances.",
                {
                    "type": "object",
                    "properties": {"range": {"type": "integer", "description": "Search radius in blocks (default 10)"}},
                },
                handle_bot_get_nearby_entities,
            ),
            "bot_attack_entity": (
                "Attack an entity by its runtime entity ID (use bot_get_nearby_entities to find IDs).",
                {
                    "type": "object",
                    "required": ["entity_id"],
                    "properties": {"entity_id": {"type": "integer"}},
                },
                handle_bot_attack_entity,
            ),
            "bot_use_on_entity": (
                "Right-click / use the held item on a specific entity by ID.",
                {
                    "type": "object",
                    "required": ["entity_id"],
                    "properties": {"entity_id": {"type": "integer"}},
                },
                handle_bot_use_on_entity,
            ),
            "bot_follow_entity": (
                "Continuously pathfind toward an entity, maintaining a target distance.",
                {
                    "type": "object",
                    "required": ["entity_id"],
                    "properties": {
                        "entity_id": {"type": "integer"},
                        "distance":  {"type": "integer", "description": "Blocks to maintain from entity (default 2)"},
                    },
                },
                handle_bot_follow_entity,
            ),
            "bot_dig_block": (
                "Dig the block at the specified world coordinates using the bot's held tool.",
                {
                    "type": "object",
                    "required": ["x", "y", "z"],
                    "properties": {
                        "x": {"type": "number"},
                        "y": {"type": "number"},
                        "z": {"type": "number"},
                    },
                },
                handle_bot_dig_block,
            ),
            "bot_place_block": (
                "Place an item from inventory as a block at the given coordinates. The worker tries all six faces.",
                {
                    "type": "object",
                    "required": ["x", "y", "z", "item_name"],
                    "properties": {
                        "x":         {"type": "number"},
                        "y":         {"type": "number"},
                        "z":         {"type": "number"},
                        "item_name": {"type": "string"},
                    },
                },
                handle_bot_place_block,
            ),
            "bot_open_container": (
                "Open a container block (chest, barrel, furnace, hopper, shulker, etc.) at coordinates.",
                {
                    "type": "object",
                    "required": ["x", "y", "z"],
                    "properties": {
                        "x": {"type": "number"},
                        "y": {"type": "number"},
                        "z": {"type": "number"},
                    },
                },
                handle_bot_open_container,
            ),
            "bot_withdraw_item": (
                "Withdraw items from the currently open container into the bot's inventory.",
                {
                    "type": "object",
                    "required": ["item_name"],
                    "properties": {
                        "item_name": {"type": "string"},
                        "amount":    {"type": "integer"},
                    },
                },
                handle_bot_withdraw_item,
            ),
            "bot_deposit_item": (
                "Deposit items from the bot's inventory into the currently open container.",
                {
                    "type": "object",
                    "required": ["item_name"],
                    "properties": {
                        "item_name": {"type": "string"},
                        "amount":    {"type": "integer"},
                    },
                },
                handle_bot_deposit_item,
            ),
            "bot_close_container": (
                "Close the currently open container window.",
                {"type": "object", "properties": {}},
                handle_bot_close_container,
            ),
            "bot_get_recipes": (
                "List available crafting recipes, optionally filtered by output item name.",
                {
                    "type": "object",
                    "properties": {"filter": {"type": "string", "description": "Filter recipes by item name"}},
                },
                handle_bot_get_recipes,
            ),
            "bot_craft_item": (
                "Craft an item using available inventory materials and the first matching recipe.",
                {
                    "type": "object",
                    "required": ["item_name"],
                    "properties": {
                        "item_name": {"type": "string"},
                        "count":     {"type": "integer"},
                    },
                },
                handle_bot_craft_item,
            ),
            "bot_get_nearby_players": (
                "List all other players currently visible to the bot with distances.",
                {"type": "object", "properties": {}},
                handle_bot_get_nearby_players,
            ),
            "bot_get_server_info": (
                "Return live server info: host, version, gamemode, difficulty, time, health, food.",
                {"type": "object", "properties": {}},
                handle_bot_get_server_info,
            ),
        }

        # --- Tool filtering ---
        # Default: ALL tools are disabled. Set MODHELPER_MCP_ENABLED_TOOLS (or legacy MINECRAFT_MCP_ENABLED_TOOLS).
        import os as _os

        enabled_env = (
            _os.environ.get("MODHELPER_MCP_ENABLED_TOOLS")
            or _os.environ.get("MINECRAFT_MCP_ENABLED_TOOLS")
            or ""
        ).strip()
        if enabled_env:
            # Build the allowed set from comma-separated group names or exact tool names
            allowed: set[str] = set()
            for entry in enabled_env.split(","):
                entry = entry.strip().lower()
                if entry in TOOL_GROUPS:
                    # Expand a group alias into all its tool names
                    allowed |= TOOL_GROUPS[entry]
                elif entry:
                    # Allow a single exact tool name
                    allowed.add(entry)
            # Remove every tool not explicitly allowed
            for name in list(self.tools.keys()):
                if name not in allowed:
                    self.tools.pop(name)
        else:
            # No enabled tools configured: clear the registry entirely so the
            # server starts cleanly with zero tools rather than silently doing nothing.
            self.tools.clear()

        # Optional secondary filter: remove specific tools from an already-enabled group.
        disabled_env = (
            _os.environ.get("MODHELPER_MCP_DISABLED_TOOLS")
            or _os.environ.get("MINECRAFT_MCP_DISABLED_TOOLS")
            or ""
        ).strip()
        for entry in disabled_env.split(","):
            entry = entry.strip().lower()
            if not entry:
                continue
            if entry in TOOL_GROUPS:
                # Remove an entire group by alias
                for name in TOOL_GROUPS[entry]:
                    self.tools.pop(name, None)
            else:
                # Remove a single exact tool name
                self.tools.pop(entry, None)


    def handle(self, message: dict[str, Any]) -> dict[str, Any] | None:
        """Dispatches incoming JSON-RPC messages to the appropriate handler."""
        if "id" not in message:
            return None
        method = message.get("method")
        try:
            if method == "initialize":
                requested_version = message.get("params", {}).get("protocolVersion", "2024-11-05")
                return self.result(message, {
                    "protocolVersion": requested_version,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "modhelper-mcp", "version": __version__},
                })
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


def run_stdio(config: Config) -> None:
    """Runs the MCP JSON-RPC stdio loop, dispatching each incoming message."""
    server = McpServer(config)
    for message, mode in read_messages(sys.stdin.buffer):
        response = server.handle(message)
        if response is not None:
            write_message(sys.stdout.buffer, response, mode)


def run_tool(config: Config, tool: str, args: dict[str, Any]) -> None:
    """Runs a single tool call directly for smoke-testing without a full MCP client."""
    server = McpServer(config)
    if tool not in server.tools:
        raise SystemExit(f"Unknown tool: {tool}")
    print(truncate_payload(server.tools[tool][2](args), config.max_result_chars))


def main(argv: list[str] | None = None) -> None:
    """Entry point: parses --tool / --args for direct invocation, or starts stdio loop."""
    parser = argparse.ArgumentParser(description="Minecraft-MCP MCP server")
    parser.add_argument("--tool", help="Run a tool directly for smoke tests instead of MCP stdio")
    parser.add_argument("--args", default="{}", help="JSON arguments for --tool")
    parsed = parser.parse_args(argv)
    config = Config.load()
    if parsed.tool:
        run_tool(config, parsed.tool, json.loads(parsed.args))
        return
    run_stdio(config)


if __name__ == "__main__":
    main()
