# Minecraft-MCP

Local Model Context Protocol (MCP) server providing official API integrations for Modrinth, CurseForge, Nexus Mods, Thunderstore, Steam Workshop, offline platform documentation, automated MDK bootstrapping, and dev-environment execution.

---

## ⚡ Quick Start

```bash
git clone https://github.com/realBritakee/minecraft-mcp.git
cd minecraft-mcp
pip install -e .
```

---

## ⚙️ IDE Configuration (`mcp_config.json`)

All tools are **disabled by default**. Set `MINECRAFT_MCP_ENABLED_TOOLS` to activate the groups you need.

Available Group Names:

| Group | Activates |
|---|---|
| `modrinth` | 10 Modrinth tools |
| `curseforge` | 9 CurseForge tools |
| `nexus` | 7 Nexus Mods tools |
| `thunderstore` | 5 Thunderstore tools |
| `steam` | 4 Steam Workshop tools |
| `git` | clone_source_reference, download_mdk_template |
| `docs` | search_reference_code, sync_platform_documentation, search_platform_documentation |
| `dev` | setup_dev_server, launch_dev_client, configure_mod_template, cleanup_workspace_references |

Add to your `mcp_config.json`:

### Option A: Via `npx` (After `npm publish` or `npm link`)
```json
{
  "mcpServers": {
    "minecraft-mcp": {
      "command": "npx",
      "args": ["-y", "@britakee/minecraft-mcp"],
      "env": {
        "CURSEFORGE_API_KEY": "YOUR_CURSEFORGE_API_KEY",
        "MODRINTH_API_KEY": "YOUR_MODRINTH_API_KEY",
        "MINECRAFT_MCP_ENABLED_TOOLS": "modrinth,curseforge,dev,docs,git"
      }
    }
  }
}
```

### Option B: Direct Local Development (Python `cwd`)
```json
{
  "mcpServers": {
    "minecraft-mcp": {
      "command": "python",
      "args": ["-m", "minecraft_mcp.server"],
      "cwd": "/path/to/cloned/minecraft-mcp",
      "env": {
        "CURSEFORGE_API_KEY": "YOUR_CURSEFORGE_API_KEY",
        "MODRINTH_API_KEY": "YOUR_MODRINTH_API_KEY",
        "MINECRAFT_MCP_ENABLED_TOOLS": "modrinth,curseforge,dev,docs,git"
      }
    }
  }
}
```

---

## 🔑 Environment Variables & API Keys

Keys can be set in `mcp_config.json` or sourced via a local `.secrets` file:

| Key | Description | Requirement |
|---|---|---|
| `CURSEFORGE_API_KEY` | Official CurseForge API token (`x-api-key`) | Required for CurseForge tools |
| `MODRINTH_API_KEY` | Modrinth API token | Optional (increases rate limits) |
| `STEAM_API_KEY` | Steam Web API Key | Required for Steam Workshop search |
| `NEXUS_API_KEY` | Nexus Mods API key | Optional (required only when calling Nexus tools) |
| `THUNDERSTORE_API_KEY` | Thunderstore Bearer token | Optional |

---

## 🛠️ Tool Summary (44 Tools Registered)

### 📦 Mod Search & Download
* **Modrinth**: `modrinth_search`, `modrinth_get_project`, `modrinth_get_project_versions`, `modrinth_get_best_version`, `modrinth_get_version`, `modrinth_get_download_url`, `modrinth_download_file`, `modrinth_check_for_update`, `modrinth_get_dependencies`, `modrinth_download_with_dependencies`
* **CurseForge**: `curseforge_list_games`, `curseforge_search_mods`, `curseforge_get_mod`, `curseforge_get_mod_files`, `curseforge_get_best_file`, `curseforge_get_download_url`, `curseforge_download_file`, `curseforge_get_mod_dependencies`, `curseforge_download_with_dependencies`
* **Nexus Mods**: `validate_api_key`, `find_games`, `search_mods`, `get_mod`, `list_mod_files`, `get_download_links`, `download_mod_file`
* **Thunderstore**: `thunderstore_list_communities`, `thunderstore_search_packages`, `thunderstore_get_package`, `thunderstore_get_package_version`, `thunderstore_download_package`
* **Steam Workshop**: `steam_search_workshop`, `steam_get_workshop_details`, `steam_get_workshop_download_info`, `steam_download_workshop_file`

### 🏗️ Source References & MDK Management
* `clone_source_reference`: Resolves GitHub repository URLs from Modrinth/CurseForge metadata and shallow-clones (`--depth 1`) into `references/mc_VERSION/LOADER/NAME`.
* `download_mdk_template`: Shallow-clones official MDKs/templates (`neoforge`, `forge`, `fabric`, `multiloader`, `stonecutter`) into `references/mdks/` or `references/templates/`. Handles automatic fallback from ModDevGradle to NeoGradle for older NeoForge versions.

### 🔍 Code & Offline Documentation Search
* `search_reference_code`: Line-by-line local code search across cloned reference repos under `references/` (capped at 50 matches).
* `sync_platform_documentation`: Shallow-clones/updates raw markdown docs into `docs/` (`neoforge`, `forge`, `fabric`).
* `search_platform_documentation`: Line-by-line offline documentation search in `docs/` (capped at 30 matches).

### 🖥️ Dev Environment & Templating
* `setup_dev_server`: Bootstraps headless test servers under `run/server_VERSION_LOADER` with auto EULA acceptance (`eula=true`) and `start_dev_server.bat` generation.
* `launch_dev_client`: Non-blocking asynchronous launch of `gradlew runClient` in a separate console window.
* `configure_mod_template`: Automates refactoring boilerplate placeholders (mod ID, group ID, author) and restructures Java package directories (`com/example` -> `group_id`).
* `cleanup_workspace_references`: Safely removes cached reference folders under `references/` and `docs/` (`all`, `mdks`, `templates`, `docs`, `specific_mod`).
