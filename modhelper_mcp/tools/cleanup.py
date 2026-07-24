from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

from modhelper_mcp.core.utils import find_workspace_root, safe_rmtree


def handle_workspace_cleanup(
    target_type: str,
    game_version: str = "",
    loader: str = "",
    mod_name: str = "",
) -> dict[str, Any]:
    """Securely removes cache directories under references/ and docs/ to free disk space.
    Strictly validates that all targets resolve inside references/ or docs/ before deletion,
    preventing any accidental removal of project source files outside the cache tree."""
    base_dir = Path(find_workspace_root()).resolve()
    ref_root = (base_dir / "references").resolve()
    docs_root = (base_dir / "docs").resolve()

    if not ref_root.exists() and not docs_root.exists():
        return {"status": "nothing_to_clean", "removed": []}

    removed: list[str] = []
    ttype = target_type.lower()

    def safe_remove(target_path: Path) -> None:
        """Validates the target is strictly inside references/ or docs/ before removing."""
        if not target_path.exists():
            return
        resolved = target_path.resolve()
        # Allow removal only inside references/ or docs/, never the roots themselves or above
        is_in_refs = ref_root in resolved.parents or resolved == ref_root
        is_in_docs = docs_root in resolved.parents
        if not (is_in_refs or is_in_docs):
            raise ValueError(
                f"Safety violation: '{resolved}' is outside references/ and docs/ boundaries."
            )
        if resolved.is_dir():
            safe_rmtree(resolved)
            try:
                rel = str(resolved.relative_to(base_dir)).replace("\\", "/")
            except ValueError:
                rel = str(resolved)
            removed.append(rel)

    if ttype == "all":
        # Wipe all subdirectories under references/ and the known doc platform directories
        if ref_root.exists():
            for child in list(ref_root.iterdir()):
                if child.is_dir():
                    safe_remove(child)
        if docs_root.exists():
            for platform_name in ("neoforge", "forge", "fabric"):
                safe_remove(docs_root / platform_name)

    elif ttype == "mdks":
        safe_remove(ref_root / "mdks")

    elif ttype == "templates":
        if game_version:
            version_clean = game_version.replace(".", "")
            safe_remove(ref_root / "templates" / f"mc_{version_clean}")
        else:
            safe_remove(ref_root / "templates")

    elif ttype == "docs":
        # Remove both references/docs/ (legacy location) and docs/PLATFORM/ (current location)
        safe_remove(ref_root / "docs")
        if docs_root.exists():
            for platform_name in ("neoforge", "forge", "fabric"):
                safe_remove(docs_root / platform_name)

    elif ttype == "specific_mod":
        if not (game_version and loader and mod_name):
            raise ValueError(
                "target_type='specific_mod' requires game_version, loader, and mod_name arguments."
            )
        version_clean = game_version.replace(".", "")
        safe_remove(ref_root / f"mc_{version_clean}" / loader / mod_name)

    else:
        raise ValueError(
            f"Unknown target_type '{target_type}'. Expected: all, mdks, templates, docs, specific_mod."
        )

    return {
        "status": "success",
        "target_type": target_type,
        "total_removed": len(removed),
        "removed_directories": removed,
    }
