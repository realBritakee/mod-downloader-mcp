from __future__ import annotations

import os
import re
from typing import Any

from minecraft_mcp.core.utils import (
    download_git_reference,
    download_git_template_path,
    find_workspace_root,
)


def handle_clone_reference(
    modrinth_client: Any,
    curseforge_client: Any,
    platform: str,
    project_id: str,
    game_version: str,
    loader: str,
    mod_name: str,
) -> dict[str, Any]:
    """Queries Modrinth or CurseForge for the source repository URL, then clones it
    into references/mc_VERSION/LOADER/NAME with --depth 1.
    Multiloader projects are normalized to an empty query_loader to avoid filtering."""
    url = None
    branch = None

    # Multiloader repos should not filter by a single loader in the API query
    query_loader = "" if loader.lower() in {"multiloader", "multi", "common"} else loader

    try:
        if platform.lower() == "modrinth":
            # Fetch Modrinth project metadata to get source_url and best version tag
            project = modrinth_client.get_project(project_id)
            url = project.get("source_url")
            if not url or "github.com" not in url.lower():
                issues = project.get("issues_url", "")
                if issues and "github.com" in issues.lower():
                    url = re.sub(r"/issues/?$", "", issues, flags=re.IGNORECASE)
            try:
                best_version = modrinth_client.get_best_version(project_id, game_version, query_loader)
                branch = best_version.get("version_number")
            except Exception:
                branch = None

        elif platform.lower() == "curseforge":
            # Fetch CurseForge mod links, preferring sourceUrl > websiteUrl > issuesUrl
            from minecraft_mcp.core.utils import dict_or_empty
            mod = curseforge_client.get_mod(int(project_id))
            links = dict_or_empty(mod.get("links"))
            source_url = links.get("sourceUrl") or ""
            website_url = links.get("websiteUrl") or ""
            issues_url = links.get("issuesUrl") or ""

            if source_url and "github.com" in source_url.lower():
                url = source_url
            elif website_url and "github.com" in website_url.lower():
                url = website_url
            elif issues_url and "github.com" in issues_url.lower():
                url = re.sub(r"/issues/?$", "", issues_url, flags=re.IGNORECASE)
            else:
                url = source_url or website_url

            try:
                best_file = curseforge_client.get_best_file(int(project_id), game_version, query_loader)
                branch = best_file.get("displayName")
            except Exception:
                branch = None
        else:
            raise ValueError(f"Unsupported platform: {platform}. Expected 'modrinth' or 'curseforge'.")
    except Exception as exc:
        raise RuntimeError(f"Error querying {platform} API for project '{project_id}': {exc}")

    if not url or "github.com" not in url.lower():
        raise RuntimeError(
            f"No valid GitHub repository found for project '{project_id}' on {platform} (Found URL: {url})"
        )

    # Ensure URL has .git suffix for valid clone target
    url = url.rstrip("/")
    if not url.endswith(".git"):
        url += ".git"

    # Clone with detected branch; fallback to default branch on failure
    try:
        target_path = download_git_reference(url, game_version, loader, mod_name, branch)
        return {
            "status": "success",
            "repository_url": url,
            "detected_branch": branch,
            "cloned_to": target_path,
        }
    except Exception as exc:
        try:
            target_path = download_git_reference(url, game_version, loader, mod_name, None)
            return {
                "status": "success_default_branch",
                "repository_url": url,
                "note": f"Cloning with branch '{branch}' failed ({exc}), default branch cloned instead.",
                "cloned_to": target_path,
            }
        except Exception as exc_inner:
            raise RuntimeError(f"Git clone failed: {exc_inner}")


def handle_download_mdk_template(loader: str, game_version: str, target_name: str) -> dict[str, Any]:
    """Shallow-clones official MDK or template repositories into references/mdks/ (for neoforge/forge)
    or references/templates/mc_VERSION/ (for fabric, multiloader, stonecutter).
    NeoForge prefers ModDevGradle, with automatic fallback to NeoGradle for older versions."""
    loader_lower = loader.lower()
    base_dir = find_workspace_root()
    version_clean = game_version.replace(".", "")
    mdk_loaders = {"neoforge", "forge"}

    # Route MDKs to references/mdks/, templates to references/templates/mc_VERSION/
    if loader_lower in mdk_loaders:
        target_dir = os.path.join(base_dir, "references", "mdks", target_name)
    else:
        target_dir = os.path.join(base_dir, "references", "templates", f"mc_{version_clean}", target_name)

    # Skip clone if already present
    if os.path.exists(os.path.join(target_dir, ".git")):
        return {"status": "already_exists", "loader": loader, "target_dir": target_dir}

    if loader_lower == "neoforge":
        # ModDevGradle is the modern NeoForge MDK; NeoGradle is legacy for older MC versions
        primary_url = f"https://github.com/NeoForgeMDKs/MDK-{game_version}-ModDevGradle.git"
        fallback_url = f"https://github.com/NeoForgeMDKs/MDK-{game_version}-NeoGradle.git"
        branch = "main"

        # Try 1: ModDevGradle with main branch
        try:
            target_path = download_git_template_path(primary_url, target_dir, branch)
            return {
                "status": "success", "group": "mdk", "loader": loader,
                "plugin": "ModDevGradle", "repository_url": primary_url, "cloned_to": target_path,
            }
        except Exception as exc1:
            # Try 2: ModDevGradle with default branch
            try:
                target_path = download_git_template_path(primary_url, target_dir, None)
                return {
                    "status": "success_default_branch", "group": "mdk", "loader": loader,
                    "plugin": "ModDevGradle", "repository_url": primary_url, "cloned_to": target_path,
                }
            except Exception:
                # Try 3: NeoGradle fallback with main branch
                try:
                    target_path = download_git_template_path(fallback_url, target_dir, branch)
                    return {
                        "status": "success_neogradle_fallback", "group": "mdk", "loader": loader,
                        "plugin": "NeoGradle", "repository_url": fallback_url, "cloned_to": target_path,
                    }
                except Exception:
                    # Try 4: NeoGradle fallback with default branch
                    try:
                        target_path = download_git_template_path(fallback_url, target_dir, None)
                        return {
                            "status": "success_neogradle_fallback_default_branch", "group": "mdk", "loader": loader,
                            "plugin": "NeoGradle", "repository_url": fallback_url, "cloned_to": target_path,
                        }
                    except Exception as exc4:
                        raise RuntimeError(
                            f"Failed to clone both NeoForge ModDevGradle and NeoGradle for {game_version}: {exc4}"
                        )

    url_map: dict[str, tuple[str, str | None]] = {
        "forge": ("https://github.com/MinecraftForge/MinecraftForge.git", game_version),
        "fabric": ("https://github.com/FabricMC/fabric-example-mod.git", game_version),
        "multiloader": ("https://github.com/jaredlll08/MultiLoader-Template.git", game_version),
        "multiproject": ("https://github.com/jaredlll08/MultiLoader-Template.git", game_version),
        "stonecutter": ("https://github.com/JumperOnJava/Stonecutter-Arch-Template.git", "master"),
    }
    if loader_lower not in url_map:
        raise ValueError(f"Unsupported MDK/Template loader: '{loader}'. Known: neoforge, forge, fabric, multiloader, stonecutter.")

    url, branch = url_map[loader_lower]
    group = "mdk" if loader_lower in mdk_loaders else "template"

    try:
        target_path = download_git_template_path(url, target_dir, branch)
        return {
            "status": "success", "group": group, "loader": loader,
            "repository_url": url, "detected_branch": branch, "cloned_to": target_path,
        }
    except Exception as exc:
        try:
            target_path = download_git_template_path(url, target_dir, None)
            return {
                "status": "success_default_branch", "group": group, "loader": loader,
                "repository_url": url,
                "note": f"Cloning with branch '{branch}' failed ({exc}), default branch cloned instead.",
                "cloned_to": target_path,
            }
        except Exception as exc_inner:
            raise RuntimeError(f"Template clone failed: {exc_inner}")
