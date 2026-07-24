from __future__ import annotations

import os
import subprocess
from typing import Any

from minecraft_mcp.core.utils import download_git_template_path, find_workspace_root


def handle_sync_platform_documentation(platform: str) -> dict[str, Any]:
    """Shallow-clones or updates official raw markdown documentation repositories.
    Targets docs/PLATFORM in the workspace root so they are correctly sorted per platform.
    Runs git pull when the directory already exists instead of re-cloning."""
    platform_lower = platform.lower()
    repos = {
        "neoforge": "https://github.com/neoforged/documentation.git",
        "forge": "https://github.com/MinecraftForge/Documentation.git",
        "fabric": "https://github.com/FabricMC/fabric-docs.git",
    }
    if platform_lower not in repos:
        raise ValueError(f"Unsupported platform '{platform}'. Known: neoforge, forge, fabric.")

    url = repos[platform_lower]
    base_dir = find_workspace_root()
    target_dir = os.path.join(base_dir, "docs", platform_lower)

    git_dir = os.path.join(target_dir, ".git")
    if os.path.exists(git_dir):
        try:
            subprocess.run(["git", "pull"], cwd=target_dir, check=True, text=True, capture_output=True)
            return {
                "status": "updated",
                "platform": platform_lower,
                "repository_url": url,
                "path": target_dir,
            }
        except Exception as exc:
            return {
                "status": "git_pull_failed",
                "platform": platform_lower,
                "repository_url": url,
                "path": target_dir,
                "error": str(exc),
            }

    try:
        target_path = download_git_template_path(url, target_dir, None)
        return {
            "status": "success",
            "platform": platform_lower,
            "repository_url": url,
            "path": target_path,
        }
    except Exception as exc:
        raise RuntimeError(f"Failed to clone documentation for '{platform_lower}': {exc}")


def handle_search_platform_documentation(platform: str, query: str) -> dict[str, Any]:
    """Walks the local docs/PLATFORM directory line-by-line searching for a query string.
    Only scans .md and .mdx files, skips .git, and caps results at 30 matches to preserve
    agent context window budget."""
    if not query:
        raise ValueError("Query parameter cannot be empty.")

    platform_lower = platform.lower()
    base_dir = find_workspace_root()
    target_dir = os.path.join(base_dir, "docs", platform_lower)

    if not os.path.exists(target_dir):
        raise RuntimeError(
            f"Documentation directory does not exist for '{platform_lower}'. "
            "Please run sync_platform_documentation first."
        )

    query_lower = query.lower()
    matches: list[dict[str, Any]] = []
    max_matches = 30

    for root, dirs, files in os.walk(target_dir):
        if ".git" in dirs:
            dirs.remove(".git")

        for file in files:
            if not (file.lower().endswith(".md") or file.lower().endswith(".mdx")):
                continue

            full_file_path = os.path.join(root, file)
            rel_file_path = os.path.relpath(full_file_path, target_dir).replace("\\", "/")
            page_title = file

            try:
                with open(full_file_path, "r", encoding="utf-8", errors="replace") as fh:
                    lines = fh.readlines()

                # Extract the first # heading as the readable page title
                for line in lines[:15]:
                    stripped = line.strip()
                    if stripped.startswith("# "):
                        page_title = stripped[2:].strip()
                        break

                for line_num, line in enumerate(lines, start=1):
                    if query_lower in line.lower():
                        matches.append({
                            "file": rel_file_path,
                            "title": page_title,
                            "line": line_num,
                            "snippet": line.strip(),
                        })
                        if len(matches) >= max_matches:
                            break
            except Exception:
                continue

            if len(matches) >= max_matches:
                break

        if len(matches) >= max_matches:
            break

    return {
        "platform": platform_lower,
        "query": query,
        "total_matches": len(matches),
        "matches": matches,
    }


def handle_search_reference_code(
    game_version: str, loader: str, mod_name: str, query: str, file_extension: str = ""
) -> dict[str, Any]:
    """Line-by-line local code search across cloned reference repositories.
    Supports both references/mc_VERSION/LOADER/NAME paths and references/mdks/NAME.
    Excludes build, .git, and IDE directories; caps output at 50 results."""
    if not query:
        raise ValueError("Query parameter cannot be empty.")

    base_dir = find_workspace_root()
    loader_lower = loader.lower()
    version_lower = game_version.lower()

    # mdks is a special alias for searching inside references/mdks/NAME directly
    if loader_lower == "mdks" or version_lower == "mdks":
        target_dir = os.path.join(base_dir, "references", "mdks", mod_name)
    else:
        version_clean = game_version.replace(".", "")
        target_dir = os.path.join(base_dir, "references", f"mc_{version_clean}", loader, mod_name)

    if not os.path.exists(target_dir):
        raise RuntimeError(f"Target reference directory does not exist: '{target_dir}'")

    skip_dirs = {".git", "build", ".gradle", "out", ".idea", "bin", "node_modules", ".vs", "__pycache__", ".venv"}

    # Normalize extension filter to include leading dot
    ext_filter = file_extension.strip().lower()
    if ext_filter and not ext_filter.startswith("."):
        ext_filter = f".{ext_filter}"

    query_lower = query.lower()
    matches: list[dict[str, Any]] = []
    max_matches = 50

    for root, dirs, files in os.walk(target_dir):
        dirs[:] = [d for d in dirs if d.lower() not in skip_dirs]

        for file in files:
            if ext_filter and not file.lower().endswith(ext_filter):
                continue

            full_file_path = os.path.join(root, file)
            rel_file_path = os.path.relpath(full_file_path, target_dir).replace("\\", "/")

            try:
                with open(full_file_path, "r", encoding="utf-8", errors="replace") as fh:
                    for line_num, line in enumerate(fh, start=1):
                        if query_lower in line.lower():
                            matches.append({
                                "file": rel_file_path,
                                "line": line_num,
                                "snippet": line.strip(),
                            })
                            if len(matches) >= max_matches:
                                break
            except Exception:
                continue

            if len(matches) >= max_matches:
                break

        if len(matches) >= max_matches:
            break

    return {
        "target_dir": target_dir,
        "query": query,
        "file_extension": file_extension,
        "total_matches": len(matches),
        "matches": matches,
    }
