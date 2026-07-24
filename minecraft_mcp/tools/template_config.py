from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

from minecraft_mcp.core.utils import find_workspace_root, safe_rmtree


def handle_configure_template(
    target_name: str,
    mod_id: str,
    group_id: str,
    mod_name: str,
    author: str,
    github_repo: str = "",
) -> dict[str, Any]:
    """Automates refactoring a cloned MDK or template boilerplate by:
    - Replacing all default placeholder strings (examplemod, com.example, AuthorName) across
      .properties, .json, .toml, .gradle, .kts, .java, and related config extensions.
    - Moving and restructuring old Java source package directories (com/example) to match
      the new group_id layout (e.g., net/britakeestudios/mymod)."""
    base_dir = Path(find_workspace_root()).resolve()
    target_path: Path | None = None

    # Search order: references/mdks/ -> references/templates/ -> any subdirectory under references/
    candidate_mdks = base_dir / "references" / "mdks" / target_name
    if candidate_mdks.exists() and candidate_mdks.is_dir():
        target_path = candidate_mdks

    if not target_path:
        templates_dir = base_dir / "references" / "templates"
        if templates_dir.exists():
            for root, dirs, _ in os.walk(templates_dir):
                for d in dirs:
                    if d == target_name:
                        target_path = Path(root) / d
                        break
                if target_path:
                    break

    if not target_path:
        ref_dir = base_dir / "references"
        if ref_dir.exists():
            for root, dirs, _ in os.walk(ref_dir):
                for d in dirs:
                    if d == target_name:
                        target_path = Path(root) / d
                        break
                if target_path:
                    break

    if not target_path or not target_path.exists():
        raise RuntimeError(f"Template/MDK directory '{target_name}' not found under references/.")

    # CamelCase version of mod_name used for class name replacements
    mod_name_camel = mod_name.replace(" ", "").replace("-", "").replace("_", "")

    # Java source package directories that boilerplates commonly use as defaults
    old_package_dirs = ["com/example/examplemod", "com/example/mod", "com/example"]
    new_package_path = group_id.replace(".", "/")

    # Ordered replacement pairs: most specific first to avoid double-substitution
    replacements = [
        ("com.example.examplemod", group_id),
        ("com.example.mod", group_id),
        ("com.example", group_id),
        ("examplemod", mod_id),
        ("ExampleMod", mod_name_camel),
        ("Example Mod", mod_name),
        ("AuthorName", author),
        ("ExampleAuthor", author),
        ("ModAuthor", author),
    ]

    if github_repo:
        replacements.append(("https://github.com/example/examplemod", github_repo))

    # Directories to skip to avoid modifying build artifacts and IDE metadata
    skip_dirs = {".git", "build", ".gradle", "out", ".idea", "bin", "__pycache__"}

    # Only scan text-based config and source files that are likely to contain placeholders
    valid_extensions = {".properties", ".json", ".toml", ".gradle", ".kts", ".java", ".md", ".txt", ".xml", ".yml", ".yaml", ".mcmeta"}

    files_modified = 0

    # Step A: Content replacement pass across all valid source/config files
    for root, dirs, files in os.walk(target_path):
        dirs[:] = [d for d in dirs if d.lower() not in skip_dirs]

        for file in files:
            ext = os.path.splitext(file)[1].lower()
            if ext not in valid_extensions:
                continue

            filepath = os.path.join(root, file)
            try:
                with open(filepath, "r", encoding="utf-8", errors="replace") as fh:
                    content = fh.read()

                new_content = content
                for old_str, new_str in replacements:
                    new_content = new_content.replace(old_str, new_str)

                if new_content != content:
                    with open(filepath, "w", encoding="utf-8") as fh:
                        fh.write(new_content)
                    files_modified += 1
            except Exception:
                continue

    # Step B: Directory structure refactoring - move old package directories to new layout
    packages_refactored = 0
    src_roots: list[Path] = []

    # Locate all standard Java source root directories in the project
    for root, dirs, _ in os.walk(target_path):
        dirs[:] = [d for d in dirs if d.lower() not in skip_dirs]
        norm_root = root.replace("\\", "/")
        if (
            norm_root.endswith("/src/main/java")
            or norm_root.endswith("/src/client/java")
            or norm_root.endswith("/src/test/java")
        ):
            src_roots.append(Path(root))

    for src_root in src_roots:
        for old_pkg in old_package_dirs:
            old_pkg_dir = src_root / old_pkg
            if old_pkg_dir.exists() and old_pkg_dir.is_dir():
                new_pkg_dir = src_root / new_package_path
                new_pkg_dir.mkdir(parents=True, exist_ok=True)

                # Move all items out of the old package directory into the new one
                for item in os.listdir(old_pkg_dir):
                    src_item = old_pkg_dir / item
                    dst_item = new_pkg_dir / item
                    if not dst_item.exists():
                        shutil.move(str(src_item), str(dst_item))

                packages_refactored += 1

                # Remove the now-empty old package directory using safe_rmtree
                try:
                    safe_rmtree(old_pkg_dir)
                except Exception:
                    pass

                # Only move the first matching package to avoid double-moves
                break

    return {
        "status": "success",
        "target_name": target_name,
        "project_path": str(target_path),
        "mod_id": mod_id,
        "group_id": group_id,
        "mod_name": mod_name,
        "author": author,
        "files_modified": files_modified,
        "packages_refactored": packages_refactored,
    }
