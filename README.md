# Mod Downloader MCP

Local MCP server for official mod-host APIs. It intentionally does not scrape
Nexus, Thunderstore, CurseForge, or Steam pages, so it stays out of Cloudflare
and anti-bot flows.

## Secrets

The launcher sources `/var/home/jack/.bashrc.d/.secrets` and accepts any of
these variables:

- `NEXUS_API_KEY`
- `NEXUSMODS_API_KEY`
- `nexux_api_key`
- `THUNDERSTORE_API_KEY`
- `CURSEFORGE_API_KEY`
- `MODRINTH_API_KEY`
- `STEAM_API_KEY`

`nexux_api_key` is supported because that is the current variable name in the
local secrets file.

`THUNDERSTORE_API_KEY` is optional for public Thunderstore search/downloads,
but is sent as a bearer token when configured.

`CURSEFORGE_API_KEY` is required for CurseForge tools and is sent as the
official `x-api-key` header.

`MODRINTH_API_KEY` is optional. Modrinth's search, project, version, and
download endpoints all work fully anonymously; a personal access token only
raises the rate limit and is sent as the `Authorization` header when set.

`STEAM_API_KEY` is required for Steam Workshop search. Published-file details
can often be read without it, but the MCP uses it when available.

Nexus, unlike CurseForge, does not require a key at server startup. Nexus
tools raise a clear error only if actually called without one configured.

## Mirror Preference

The server validates the account before choosing a download location. Premium
status is not assumed to be permanent.

- Premium account: prefer nearby premium mirrors in-country, then free mirrors
  in-country, then premium outside-country, then free outside-country.
- Non-premium account: prefer free mirrors first, with in-country mirrors before
  outside-country mirrors.

Environment variables:

- `NEXUS_COUNTRY` defaults to `US`.
- `NEXUS_PREFERRED_LOCATIONS` can be a comma-separated list such as
  `Chicago,Dallas,Los Angeles,Miami`.

## Tools

### Nexus Mods

- `validate_api_key` - validates the Nexus API key and reports account
  capability fields.
- `find_games` - searches Nexus game names/domain names from `/v1/games.json`.
- `search_mods` - searches official API mod feeds for a game. Nexus API v1 has
  no full text mod search endpoint, so this checks `trending`, `latest_added`,
  `latest_updated`, and optionally updated periods.
- `get_mod` - fetches metadata for a known mod id.
- `list_mod_files` - lists files for a known mod id.
- `get_download_links` - returns official temporary CDN links for a file id.
- `download_mod_file` - downloads a file using an official API-provided CDN
  link.

### Thunderstore

- `thunderstore_list_communities` - searches Thunderstore communities.
- `thunderstore_search_packages` - searches Thunderstore package listings,
  optionally scoped to a community.
- `thunderstore_get_package` - fetches package metadata by namespace and name.
- `thunderstore_get_package_version` - fetches package version metadata.
- `thunderstore_download_package` - downloads a package ZIP from its official
  `download_url`.

### CurseForge

- `curseforge_list_games` - searches CurseForge games visible to the API key.
- `curseforge_search_mods` - searches CurseForge mods by game id and filters.
- `curseforge_get_mod` - fetches CurseForge mod metadata by mod id.
- `curseforge_get_mod_files` - lists files for a CurseForge mod.
- `curseforge_search_mods` - searches CurseForge mods by game id and optional
  filters, including `game_version` and `loader` (loader requires
  `game_version` to also be set, per CurseForge's own API rule).
- `curseforge_get_mod` - fetches CurseForge mod metadata by mod id.
- `curseforge_get_mod_files` - lists CurseForge files for a mod id, optionally
  filtered to a specific `game_version` and/or `loader`.
- `curseforge_get_best_file` - resolves the single newest file matching a
  game version and loader directly, instead of listing and picking manually.
- `curseforge_get_download_url` - returns the official download URL for a file.
- `curseforge_download_file` - downloads a file from its official URL. Pass
  `replace_existing: true` to update an already-installed copy of this mod
  in `output_dir` in place, instead of leaving both versions installed side
  by side (which would crash Minecraft with a duplicate-mod-id error).
- `curseforge_get_mod_dependencies` - resolves a file's required/optional/
  incompatible dependency mods by name (relationType 3/2/5), so you can check
  core mods before downloading.
- `curseforge_get_source_repo` - identifies whether a mod's listed source is
  a GitHub repository. If so, returns owner/repo, a ready `git clone`
  command (and a branch-specific variant), and a
  [GitMCP](https://gitmcp.io) URL for AI doc/code grounding on that repo.
- `curseforge_download_with_dependencies` - downloads the best-matching file
  for a mod, then recursively resolves and downloads all of its required
  dependencies too. Downloading Create with this tool also pulls in
  Architectury API automatically, no second call needed.

### Modrinth

- `modrinth_search` - searches Modrinth projects, with support for Modrinth's
  facet syntax (e.g. `[["project_type:mod"],["versions:1.21.1"],["categories:neoforge"]]`)
  to filter by loader/game version directly.
- `modrinth_get_project` - fetches project metadata by id or slug.
- `modrinth_get_project_versions` - lists a project's versions, optionally
  filtered by loader and/or game version.
- `modrinth_get_best_version` - resolves the single newest version matching a
  game version and loader directly, instead of listing and picking manually.
- `modrinth_get_version` - fetches metadata for a known version id, including
  its files and dependency list.
- `modrinth_get_download_url` - returns the primary download URL for a
  version id.
- `modrinth_download_file` - downloads a version's primary file. Point
  `output_dir` at a `run/<target>/mods` folder to drop it straight into a
  test server or client instance. Pass `replace_existing: true` to update an
  already-installed copy of this project in place instead of leaving both
  versions installed side by side.
- `modrinth_check_for_update` - hashes a locally installed jar (sha1) and
  asks Modrinth directly whether a newer version exists for a given game
  version/loader, without needing to already know the project id. This is
  the tool for "is anything in my mods folder out of date".
- `modrinth_get_dependencies` - resolves a version's required/optional/
  incompatible/embedded dependency projects by name, so you can check core
  mods (e.g. a required API library) before downloading.
- `modrinth_get_source_repo` - identifies whether a project's listed source
  is a GitHub repository. If so, returns owner/repo, a ready `git clone`
  command (and a branch-specific variant), and a
  [GitMCP](https://gitmcp.io) URL for AI doc/code grounding on that repo.
- `modrinth_download_with_dependencies` - downloads the best-matching
  version for a project, then recursively resolves and downloads all of its
  required dependencies too. Downloading Create with this tool also pulls in
  Architectury API automatically, no second call needed.

None of the Modrinth tools require an API key for public data; only
`MODRINTH_API_KEY` for a higher rate limit is optional.

## Downloading a Mod With Its Dependencies

`curseforge_download_with_dependencies` and `modrinth_download_with_dependencies`
are the tools built for the "just get me the mod, working" case. Given a mod
id/project id plus a game version and loader:

1. Resolves the newest matching file/version for that mod.
2. Downloads it into `output_dir`.
3. Reads its dependency list; for every dependency marked *required* (not
   optional or incompatible), repeats the same resolve-and-download process
   for that dependency too.
4. Recurses, so a chain like Create -> Registrate -> Flywheel all gets pulled
   in from one call, not just the first hop.
5. Tracks everything visited so a dependency cycle or a diamond dependency
   (two mods both requiring the same library) only downloads that shared
   file once.

The result lists what was actually `downloaded` and anything `skipped`
(with a reason, e.g. no file exists for that exact game version/loader
combination on that platform). A skipped required dependency is worth
checking manually before assuming the mod will actually boot.

## Identifying and Cloning a Mod's Source Repository

`curseforge_get_source_repo` / `modrinth_get_source_repo` take a mod/project
id and return whether it's actually hosted on GitHub, plus everything needed
to act on that:

- `clone_command` - ready to run as-is for the default branch.
- `clone_command_branch` - the same with `<branch>` left as a placeholder
  for a specific branch/tag checkout.
- `gitmcp_url` - a [GitMCP](https://gitmcp.io) endpoint for that exact repo,
  for AI doc/code grounding (reduces hallucinated API usage) without
  actually cloning anything.

This MCP does not clone repositories itself; `git clone` is a plain shell
command your IDE's terminal tool already runs directly, so there's no
value in wrapping it here. The intended flow is: resolve the mod on
CurseForge/Modrinth, call `get_source_repo` to confirm it's on GitHub and
get the exact clone command, then run that clone yourself (or via your
agent's terminal tool) into wherever your `references/` folder convention
expects it.

## Updating an Installed Mod

Both `curseforge_download_file` and `modrinth_download_file` write a small
`.mcp-manifest.json` file into whichever `output_dir` you download into,
tracking which mod/project last landed there and under what filename. Call
either tool again with `replace_existing: true` and it deletes the old
tracked file for that same mod/project before writing the new one, so
`run/<target>/mods` never ends up with two versions of the same mod
installed side by side (which crashes Minecraft with a duplicate-mod-id
error rather than actually updating anything).

Typical update flow:
1. `modrinth_check_for_update` (or re-run `modrinth_get_best_version` /
   `curseforge_get_best_file`) to see if a newer version exists.
2. If so, download it with `replace_existing: true` pointed at the same
   `output_dir` the old copy lives in.

The manifest is per-folder and keyed by mod/project id, so it is safe to
reuse the same `run/<target>/mods` folder across many different mods without
them clobbering each other's tracked entry.

## Using with Antigravity IDE

Antigravity discovers MCP servers the same way most MCP-compatible IDEs do:
a JSON config listing the command to launch each server over stdio. Check
Antigravity's own MCP settings panel for the exact config file location on
your system, then add an entry like:

```json
{
  "mcpServers": {
    "mod-downloader": {
      "command": "mod-downloader-mcp",
      "env": {
        "CURSEFORGE_API_KEY": "your-key-here",
        "MODRINTH_API_KEY": "your-key-here"
      }
    }
  }
}
```

Typical Minecraft modding workflow once registered: `modrinth_search` or
`curseforge_search_mods` to find a mod, `modrinth_get_dependencies` /
`curseforge_get_mod_dependencies` to confirm required core mods before
committing to a version, then `modrinth_download_file` /
`curseforge_download_file` with `output_dir` pointed at the target's
`run/<target>/mods` folder to drop it straight where the test server or
client will pick it up.

### Steam

- `steam_search_workshop` - searches Steam Workshop items with Steam Web API.
- `steam_get_workshop_details` - fetches published-file metadata.
- `steam_get_workshop_download_info` - returns `file_url` when Steam exposes it,
  plus a Steam subscribe URI.
- `steam_download_workshop_file` - downloads only when Steam exposes a direct
  `file_url`; otherwise it returns the official Steam subscribe URI.
