"""Modding Knowledge tools - Phase 1 integration of mcmodding-mcp.

This module provides hybrid search tools over Minecraft modding documentation,
code examples, Parchment mappings, and canonical open-source mod examples.

Architecture note: The original mcmodding-mcp uses a Node.js SQLite-backed
service layer. In this Python port, each tool performs direct lookups against
the local SQLite databases maintained by mcmodding-mcp's indexer (stored in
MCMODDING_DATA_DIR, defaulting to ./data/mcmodding/). Tools that require the
database will return a helpful "not indexed" message when the DB is absent,
mirroring the original graceful degradation behaviour.
"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import Any

# --- Database location helper ------------------------------------------------

def _data_dir() -> Path:
    """Resolve the mcmodding data directory from env or fall back to ./data/mcmodding."""
    return Path(os.environ.get("MCMODDING_DATA_DIR", "./data/mcmodding"))


def _db_path(name: str) -> Path:
    """Return the full path to a named SQLite database inside the data dir."""
    return _data_dir() / name


def _db_available(name: str) -> bool:
    """Return True when the named SQLite database exists and is readable."""
    p = _db_path(name)
    return p.exists() and p.stat().st_size > 0


def _open_db(name: str) -> sqlite3.Connection:
    """Open and return a read-only SQLite connection to the named database."""
    p = _db_path(name)
    conn = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


# Shared availability message so callers know how to fix a missing database
_NOT_INDEXED = (
    "The {db} database is not available. "
    "Run `npx mcmodding-mcp manage` inside the mcmodding-mcp directory to "
    "build and index the documentation. "
    "Standard reference tools (sync_platform_documentation, "
    "search_platform_documentation) remain available."
)

# =============================================================================
# Tool: explain_concept
# =============================================================================

def handle_explain_concept(args: dict[str, Any]) -> str:
    """Explain a Minecraft modding concept using indexed documentation.

    Mirrors mcmodding-mcp's explain_fabric_concept with FTS full-text search
    against the docs SQLite database. Returns a formatted explanation.
    """
    concept = str(args.get("concept", "")).strip()
    if not concept:
        return "Error: 'concept' parameter is required and cannot be empty."
    if len(concept) > 100:
        return (
            "Error: Concept must be 100 characters or fewer. "
            "Use a concise term such as 'mixin', 'registry', or 'sided logic'."
        )

    if not _db_available("docs.db"):
        return _NOT_INDEXED.format(db="documentation")

    try:
        conn = _open_db("docs.db")
        # FTS5 full-text search with LIKE fallback
        try:
            rows = conn.execute(
                "SELECT title, content, category, loader FROM sections "
                "WHERE sections MATCH ? ORDER BY rank LIMIT 5",
                (concept,),
            ).fetchall()
        except sqlite3.OperationalError:
            # Fallback to LIKE when FTS is not available or query has special chars
            rows = conn.execute(
                "SELECT title, content, category, loader FROM sections "
                "WHERE content LIKE ? OR title LIKE ? LIMIT 5",
                (f"%{concept}%", f"%{concept}%"),
            ).fetchall()
        conn.close()

        if not rows:
            return (
                f"No documentation found for '{concept}'. "
                "Try a more common term (e.g. 'mixin', 'block entity', 'registry') "
                "or use search_modding_docs for a broader search."
            )

        out = [f"## Concept: {concept}\n"]
        for row in rows:
            out.append(f"### {row['title']} ({row['loader'] or 'shared'})")
            # Truncate very long bodies for readability
            body = row["content"] or ""
            if len(body) > 600:
                body = body[:600] + "\n...(truncated)"
            out.append(body)
            out.append("")
        return "\n".join(out)
    except Exception as exc:
        return f"Error explaining concept: {exc}"


# =============================================================================
# Tool: get_example
# =============================================================================

def handle_get_example(args: dict[str, Any]) -> str:
    """Retrieve verified code examples from indexed documentation.

    Accepts optional filters for language (default java), loader, and
    Minecraft version. Returns up to `limit` formatted examples.
    """
    topic = str(args.get("topic", "")).strip()
    if not topic:
        return (
            "Error: 'topic' parameter is required. "
            "Examples: 'register item', 'block entity', 'networking'."
        )

    language = str(args.get("language", "java")).lower()
    loader = args.get("loader")
    mc_version = args.get("minecraft_version")
    limit = max(1, min(int(args.get("limit", 5)), 10))

    if not _db_available("docs.db"):
        return _NOT_INDEXED.format(db="documentation")

    try:
        conn = _open_db("docs.db")
        query = (
            "SELECT title, code, language, loader, minecraft_version, category "
            "FROM examples WHERE (code LIKE ? OR title LIKE ?)"
        )
        params: list[Any] = [f"%{topic}%", f"%{topic}%"]

        if language and language != "all":
            query += " AND language = ?"
            params.append(language)
        if loader:
            query += " AND loader = ?"
            params.append(loader)
        if mc_version and mc_version != "latest":
            query += " AND minecraft_version = ?"
            params.append(mc_version)

        query += f" LIMIT {limit}"
        rows = conn.execute(query, params).fetchall()
        conn.close()

        if not rows:
            return (
                f"No code examples found for '{topic}'. "
                "Try broader search terms or remove version/loader filters."
            )

        out = [f"## Code Examples: {topic}\n"]
        for i, row in enumerate(rows, 1):
            out.append(
                f"### Example {i}: {row['title']} "
                f"({row['loader'] or 'shared'} / MC {row['minecraft_version'] or '?'})"
            )
            lang_hint = row["language"] or "java"
            out.append(f"```{lang_hint}")
            out.append(row["code"] or "")
            out.append("```\n")
        return "\n".join(out)
    except Exception as exc:
        return f"Error retrieving examples: {exc}"


# =============================================================================
# Tool: search_modding_docs
# =============================================================================

def handle_search_modding_docs(args: dict[str, Any]) -> str:
    """Full-text search over indexed Minecraft modding documentation.

    Supports optional category, loader, and minecraft_version filters.
    Returns up to `limit` (max 20) formatted results with metadata.
    """
    query = str(args.get("query", "")).strip()
    if not query:
        return "Error: 'query' parameter is required."

    category = args.get("category")
    loader = args.get("loader")
    mc_version = args.get("minecraft_version")
    include_code = bool(args.get("include_code", True))
    limit = max(1, min(int(args.get("limit", 10)), 20))

    if not _db_available("docs.db"):
        return _NOT_INDEXED.format(db="documentation")

    try:
        conn = _open_db("docs.db")
        try:
            sql = (
                "SELECT title, content, category, loader, minecraft_version "
                "FROM sections WHERE sections MATCH ?"
            )
            params: list[Any] = [query]
        except Exception:
            sql = (
                "SELECT title, content, category, loader, minecraft_version "
                "FROM sections WHERE content LIKE ? OR title LIKE ?"
            )
            params = [f"%{query}%", f"%{query}%"]

        if category and category != "all":
            sql += " AND category = ?"
            params.append(category)
        if loader:
            sql += " AND loader = ?"
            params.append(loader)
        if mc_version:
            sql += " AND minecraft_version = ?"
            params.append(mc_version)

        sql += f" LIMIT {limit}"
        rows = conn.execute(sql, params).fetchall()
        conn.close()

        if not rows:
            return (
                f"No documentation found for '{query}'. "
                "Try broader terms or remove filters."
            )

        out = [f"## Search Results for '{query}' ({len(rows)} found)\n"]
        for row in rows:
            out.append(
                f"### {row['title']} "
                f"[{row['loader'] or 'shared'} | {row['category'] or 'general'}]"
            )
            body = row["content"] or ""
            if not include_code:
                # Strip fenced code blocks
                import re
                body = re.sub(r"```[\s\S]*?```", "[code block omitted]", body)
            if len(body) > 500:
                body = body[:500] + "\n...(truncated)"
            out.append(body)
            out.append("")
        return "\n".join(out)
    except Exception as exc:
        return f"Error searching documentation: {exc}"


# =============================================================================
# Tool: get_minecraft_version_info
# =============================================================================

def handle_get_minecraft_version_info(args: dict[str, Any]) -> str:
    """Return Minecraft version information from the indexed documentation.

    Pass type='all' to list all indexed versions, or type='latest' (default)
    for only the most recent version available in the database.
    """
    query_type = str(args.get("type", "latest"))

    if not _db_available("docs.db"):
        return _NOT_INDEXED.format(db="documentation")

    try:
        conn = _open_db("docs.db")
        rows = conn.execute(
            "SELECT DISTINCT minecraft_version FROM examples "
            "WHERE minecraft_version IS NOT NULL "
            "ORDER BY minecraft_version DESC"
        ).fetchall()
        conn.close()

        versions = [r["minecraft_version"] for r in rows if r["minecraft_version"]]
        if not versions:
            return "No Minecraft versions found in the indexed documentation."

        if query_type == "all":
            lines = ["## Indexed Minecraft Versions\n"]
            for v in versions:
                lines.append(f"- {v}")
            lines.append(f"\n**Latest:** {versions[0]}")
            return "\n".join(lines)

        return f"The latest Minecraft version in the documentation is: **{versions[0]}**"
    except Exception as exc:
        return f"Error retrieving Minecraft version: {exc}"


# =============================================================================
# Mappings tools (Parchment database)
# =============================================================================

_MAPPINGS_NOT_AVAILABLE = _NOT_INDEXED.format(db="Parchment mappings")


def _mappings_available() -> bool:
    return _db_available("mappings.db")


def handle_search_mappings(args: dict[str, Any]) -> str:
    """Search Minecraft class/method/field mappings from Parchment data.

    Returns deobfuscated names, parameter names, and Javadoc documentation.
    """
    query = str(args.get("query", "")).strip()
    if not query:
        return "Error: 'query' parameter is required."
    if not _mappings_available():
        return _MAPPINGS_NOT_AVAILABLE

    mapping_type = str(args.get("type", "all"))
    mc_version = args.get("minecraft_version")
    pkg_filter = args.get("package_filter")
    include_javadoc = bool(args.get("include_javadoc", True))
    limit = max(1, min(int(args.get("limit", 15)), 50))

    try:
        conn = _open_db("mappings.db")
        sql = (
            "SELECT type, full_name, obfuscated_name, descriptor, javadoc, "
            "minecraft_version FROM mappings "
            "WHERE (full_name LIKE ? OR obfuscated_name LIKE ?)"
        )
        params: list[Any] = [f"%{query}%", f"%{query}%"]

        if mapping_type != "all":
            sql += " AND type = ?"
            params.append(mapping_type)
        if mc_version:
            sql += " AND minecraft_version = ?"
            params.append(mc_version)
        if pkg_filter:
            sql += " AND full_name LIKE ?"
            params.append(f"{pkg_filter}%")

        sql += f" LIMIT {limit}"
        rows = conn.execute(sql, params).fetchall()
        conn.close()

        if not rows:
            return (
                f"No mappings found for '{query}'. "
                "Try a broader search or use list_mapping_versions to see available versions."
            )

        out = [f"Found {len(rows)} mapping(s) for '{query}':\n"]
        for row in rows:
            out.append(f"### {row['type'].capitalize()}: `{row['full_name']}`")
            if row["obfuscated_name"]:
                out.append(f"**Obfuscated:** `{row['obfuscated_name']}`")
            if row["descriptor"]:
                out.append(f"**Descriptor:** `{row['descriptor']}`")
            if include_javadoc and row["javadoc"]:
                out.append(f"**Javadoc:** {row['javadoc']}")
            out.append(f"**Version:** {row['minecraft_version']}")
            out.append("\n---\n")
        return "\n".join(out)
    except Exception as exc:
        return f"Error searching mappings: {exc}"


def handle_get_class_details(args: dict[str, Any]) -> str:
    """Get detailed information about a specific Minecraft class.

    Returns all mapped methods and fields with parameter names and Javadocs.
    """
    class_name = str(args.get("class_name", "")).strip()
    if not class_name:
        return "Error: 'class_name' parameter is required."
    if not _mappings_available():
        return _MAPPINGS_NOT_AVAILABLE

    mc_version = args.get("minecraft_version")
    include_methods = bool(args.get("include_methods", True))
    include_fields = bool(args.get("include_fields", True))

    try:
        conn = _open_db("mappings.db")
        sql = "SELECT * FROM mappings WHERE full_name LIKE ? AND type = 'class'"
        params: list[Any] = [f"%{class_name}%"]
        if mc_version:
            sql += " AND minecraft_version = ?"
            params.append(mc_version)
        sql += " LIMIT 1"
        cls_row = conn.execute(sql, params).fetchone()

        if not cls_row:
            conn.close()
            return f"Class '{class_name}' not found. Use search_mappings to find the correct name."

        out = [f"# Class: `{cls_row['full_name']}`\n"]
        if cls_row["obfuscated_name"]:
            out.append(f"**Obfuscated:** `{cls_row['obfuscated_name']}`")
        if cls_row["javadoc"]:
            out.append(f"**Javadoc:** {cls_row['javadoc']}")
        out.append(f"**Version:** {cls_row['minecraft_version']}\n")

        if include_methods:
            methods = conn.execute(
                "SELECT full_name, obfuscated_name, descriptor, javadoc "
                "FROM mappings WHERE type = 'method' AND full_name LIKE ? LIMIT 30",
                (f"{cls_row['full_name'].split('.')[-1]}.%",),
            ).fetchall()
            out.append(f"## Methods ({len(methods)})\n")
            for m in methods:
                out.append(f"### `{m['full_name']}`")
                if m["descriptor"]:
                    out.append(f"**Descriptor:** `{m['descriptor']}`")
                if m["javadoc"]:
                    out.append(f"**Javadoc:** {m['javadoc']}")
                out.append("")

        if include_fields:
            fields = conn.execute(
                "SELECT full_name, obfuscated_name, descriptor, javadoc "
                "FROM mappings WHERE type = 'field' AND full_name LIKE ? LIMIT 30",
                (f"{cls_row['full_name'].split('.')[-1]}.%",),
            ).fetchall()
            out.append(f"## Fields ({len(fields)})\n")
            for f in fields:
                line = f"- **`{f['full_name']}`**"
                if f["obfuscated_name"]:
                    line += f" (obf: `{f['obfuscated_name']}`)"
                out.append(line)

        conn.close()
        return "\n".join(out)
    except Exception as exc:
        return f"Error getting class details: {exc}"


def handle_lookup_obfuscated(args: dict[str, Any]) -> str:
    """Look up the deobfuscated name for an obfuscated Minecraft class/method/field."""
    obf_name = str(args.get("obfuscated_name", "")).strip()
    if not obf_name:
        return "Error: 'obfuscated_name' parameter is required."
    if not _mappings_available():
        return _MAPPINGS_NOT_AVAILABLE

    mc_version = args.get("minecraft_version")
    try:
        conn = _open_db("mappings.db")
        sql = "SELECT * FROM mappings WHERE obfuscated_name = ?"
        params: list[Any] = [obf_name]
        if mc_version:
            sql += " AND minecraft_version = ?"
            params.append(mc_version)
        sql += " LIMIT 1"
        row = conn.execute(sql, params).fetchone()
        conn.close()

        if not row:
            return f"Obfuscated name '{obf_name}' not found in the mappings database."

        out = [
            "# Deobfuscation Result\n",
            f"**Obfuscated:** `{row['obfuscated_name']}`",
            f"**Deobfuscated:** `{row['full_name']}`",
            f"**Type:** {row['type']}",
            f"**Version:** {row['minecraft_version']}",
        ]
        if row["javadoc"]:
            out.append(f"\n**Javadoc:**\n{row['javadoc']}")
        return "\n".join(out)
    except Exception as exc:
        return f"Error looking up obfuscated name: {exc}"


def handle_get_method_signature(args: dict[str, Any]) -> str:
    """Get the full signature of a specific method including Javadoc."""
    class_name = str(args.get("class_name", "")).strip()
    method_name = str(args.get("method_name", "")).strip()
    if not class_name or not method_name:
        return "Error: 'class_name' and 'method_name' are both required."
    if not _mappings_available():
        return _MAPPINGS_NOT_AVAILABLE

    mc_version = args.get("minecraft_version")
    try:
        conn = _open_db("mappings.db")
        sql = (
            "SELECT * FROM mappings WHERE type = 'method' "
            "AND full_name LIKE ? AND full_name LIKE ?"
        )
        params: list[Any] = [f"%{class_name}%", f"%{method_name}%"]
        if mc_version:
            sql += " AND minecraft_version = ?"
            params.append(mc_version)
        sql += " LIMIT 1"
        row = conn.execute(sql, params).fetchone()
        conn.close()

        if not row:
            return f"Method '{method_name}' not found in class '{class_name}'."

        out = [
            f"# Method: `{row['full_name']}`\n",
            f"**Descriptor:** `{row['descriptor']}`",
            f"**Version:** {row['minecraft_version']}",
        ]
        if row["obfuscated_name"]:
            out.append(f"**Obfuscated:** `{row['obfuscated_name']}`")
        if row["javadoc"]:
            out.append(f"\n## Javadoc\n\n{row['javadoc']}")
        return "\n".join(out)
    except Exception as exc:
        return f"Error getting method signature: {exc}"


def handle_list_mapping_versions(args: dict[str, Any]) -> str:
    """List all Minecraft versions available in the mappings database."""
    if not _mappings_available():
        return _MAPPINGS_NOT_AVAILABLE

    include_stats = bool(args.get("include_stats", False))
    try:
        conn = _open_db("mappings.db")
        rows = conn.execute(
            "SELECT DISTINCT minecraft_version FROM mappings "
            "ORDER BY minecraft_version DESC"
        ).fetchall()
        versions = [r["minecraft_version"] for r in rows if r["minecraft_version"]]

        out = ["# Available Minecraft Versions (Parchment Mappings)\n"]
        for i, v in enumerate(versions):
            out.append(f"- **{v}**" + (" _(latest)_" if i == 0 else ""))

        if include_stats:
            total = conn.execute("SELECT COUNT(*) AS c FROM mappings").fetchone()["c"]
            out.append(f"\n**Total mapped entries:** {total:,}")

        conn.close()
        return "\n".join(out)
    except Exception as exc:
        return f"Error listing mapping versions: {exc}"


def handle_browse_package(args: dict[str, Any]) -> str:
    """Browse all classes inside a specific Minecraft package."""
    package_name = str(args.get("package_name", "")).strip()
    if not package_name:
        return "Error: 'package_name' parameter is required."
    if not _mappings_available():
        return _MAPPINGS_NOT_AVAILABLE

    mc_version = args.get("minecraft_version")
    try:
        conn = _open_db("mappings.db")
        sql = (
            "SELECT full_name, javadoc FROM mappings "
            "WHERE type = 'class' AND full_name LIKE ?"
        )
        params: list[Any] = [f"{package_name}.%"]
        if mc_version:
            sql += " AND minecraft_version = ?"
            params.append(mc_version)
        sql += " LIMIT 50"
        rows = conn.execute(sql, params).fetchall()
        conn.close()

        if not rows:
            return f"No classes found in package '{package_name}'."

        out = [f"# Package: `{package_name}`\n", f"Found {len(rows)} class(es):\n"]
        for row in rows:
            short_name = row["full_name"].split(".")[-1]
            line = f"- **`{short_name}`**"
            if row["javadoc"]:
                doc = row["javadoc"][:100] + ("..." if len(row["javadoc"]) > 100 else "")
                line += f"\n  _{doc}_"
            out.append(line)
        return "\n".join(out)
    except Exception as exc:
        return f"Error browsing package: {exc}"


# =============================================================================
# Mod Examples tools
# =============================================================================

_MOD_EXAMPLES_NOT_AVAILABLE = _NOT_INDEXED.format(db="mod-examples")


def _mod_examples_available() -> bool:
    return _db_available("mod_examples.db")


def handle_search_mod_examples(args: dict[str, Any]) -> str:
    """Search canonical code examples from popular open-source mods (Create, Botania, AE2)."""
    if not _mod_examples_available():
        return _MOD_EXAMPLES_NOT_AVAILABLE

    query = str(args.get("query", "")).strip()
    mod = args.get("mod")
    category = args.get("category")
    pattern_type = args.get("pattern_type")
    complexity = args.get("complexity")
    min_quality = float(args.get("min_quality", 0.5))
    featured_only = bool(args.get("featured_only", False))
    limit = max(1, min(int(args.get("limit", 5)), 20))

    try:
        conn = _open_db("mod_examples.db")
        sql = "SELECT id, title, mod_name, category, pattern_type, complexity, quality_score, is_featured, caption, code, language FROM examples WHERE quality_score >= ?"
        params: list[Any] = [min_quality]

        if query:
            sql += " AND (title LIKE ? OR caption LIKE ? OR code LIKE ?)"
            params += [f"%{query}%", f"%{query}%", f"%{query}%"]
        if mod:
            sql += " AND mod_name LIKE ?"
            params.append(f"%{mod}%")
        if category:
            sql += " AND category = ?"
            params.append(category)
        if pattern_type:
            sql += " AND pattern_type = ?"
            params.append(pattern_type)
        if complexity:
            sql += " AND complexity = ?"
            params.append(complexity)
        if featured_only:
            sql += " AND is_featured = 1"

        sql += f" ORDER BY is_featured DESC, quality_score DESC LIMIT {limit}"
        rows = conn.execute(sql, params).fetchall()
        conn.close()

        if not rows:
            return (
                "No mod examples found matching your criteria. "
                "Try list_canonical_mods or list_mod_categories to explore available content."
            )

        out = [f"Found {len(rows)} canonical mod example(s):\n"]
        for i, row in enumerate(rows, 1):
            featured_marker = " | Featured" if row["is_featured"] else ""
            out.append(f"### {i}. {row['title']}")
            out.append(
                f"**ID:** {row['id']} | **Mod:** {row['mod_name']} "
                f"| **Quality:** {int(row['quality_score'] * 100)}%{featured_marker}"
            )
            out.append(
                f"**Category:** {row['category']} | **Pattern:** {row['pattern_type']} "
                f"| **Complexity:** {row['complexity']}"
            )
            out.append(f"\n{row['caption']}\n")
            code = row["code"] or ""
            if len(code) > 500:
                code = code[:500] + "\n// ... (use get_mod_example with ID for full code)"
            out.append(f"```{row['language'] or 'java'}\n{code}\n```\n")
            out.append(f"→ Use `get_mod_example` with ID {row['id']} for full details\n\n---\n")
        return "\n".join(out)
    except Exception as exc:
        return f"Error searching mod examples: {exc}"


def handle_get_mod_example(args: dict[str, Any]) -> str:
    """Get full details of a specific mod example by ID."""
    example_id = args.get("id")
    if example_id is None:
        return "Error: 'id' parameter is required."
    if not _mod_examples_available():
        return _MOD_EXAMPLES_NOT_AVAILABLE

    include_related = bool(args.get("include_related", True))
    try:
        conn = _open_db("mod_examples.db")
        row = conn.execute(
            "SELECT * FROM examples WHERE id = ?", (int(example_id),)
        ).fetchone()
        if not row:
            conn.close()
            return f"Example with ID {example_id} not found. Use search_mod_examples to find valid IDs."

        out = [
            f"# {row['title']}\n",
            f"**Mod:** {row['mod_name']} | **Category:** {row['category']}",
            f"**Pattern:** {row['pattern_type']} | **Complexity:** {row['complexity']}",
            f"**Quality Score:** {int(row['quality_score'] * 100)}%",
            f"\n{row['caption']}\n",
            f"```{row['language'] or 'java'}\n{row['code'] or ''}\n```\n",
        ]

        if row.get("best_practices"):
            out.append(f"## Best Practices\n{row['best_practices']}\n")
        if row.get("pitfalls"):
            out.append(f"## Pitfalls\n{row['pitfalls']}\n")

        if include_related:
            related = conn.execute(
                "SELECT r.relation_type, r.strength, e.id, e.title "
                "FROM relations r JOIN examples e ON r.target_id = e.id "
                "WHERE r.source_id = ? ORDER BY r.strength DESC LIMIT 5",
                (int(example_id),),
            ).fetchall()
            if related:
                out.append("## Related Examples\n")
                for rel in related:
                    out.append(
                        f"- **{rel['relation_type']}** (ID: {rel['id']}, "
                        f"strength: {int(rel['strength'] * 100)}%) - {rel['title']}"
                    )

        conn.close()
        return "\n".join(out)
    except Exception as exc:
        return f"Error retrieving example: {exc}"


def handle_list_canonical_mods(args: dict[str, Any]) -> str:
    """List all indexed canonical mods with example counts."""
    if not _mod_examples_available():
        return _MOD_EXAMPLES_NOT_AVAILABLE

    include_stats = bool(args.get("include_stats", False))
    try:
        conn = _open_db("mod_examples.db")
        mods = conn.execute(
            "SELECT name, repo, loader, star_count, description, "
            "(SELECT COUNT(*) FROM examples e WHERE e.mod_name = m.name) AS example_count "
            "FROM mods m ORDER BY star_count DESC"
        ).fetchall()
        conn.close()

        if not mods:
            return "No canonical mods indexed yet. Run the indexer to populate the database."

        out = ["# Indexed Canonical Mods\n"]
        for mod in mods:
            out.append(f"### {mod['name']}")
            out.append(f"**Loader:** {mod['loader']} | **Stars:** {mod['star_count']:,} | **Examples:** {mod['example_count']}")
            out.append(f"{mod['description']}\n---\n")
        return "\n".join(out)
    except Exception as exc:
        return f"Error listing mods: {exc}"


def handle_list_mod_categories(_args: dict[str, Any]) -> str:
    """List available pattern categories with example counts."""
    if not _mod_examples_available():
        return _MOD_EXAMPLES_NOT_AVAILABLE

    try:
        conn = _open_db("mod_examples.db")
        rows = conn.execute(
            "SELECT category, COUNT(*) AS cnt FROM examples GROUP BY category ORDER BY cnt DESC"
        ).fetchall()
        conn.close()

        if not rows:
            return "No categories found."

        out = ["# Pattern Categories\n", "| Category | Examples |", "|----------|----------|"]
        for row in rows:
            out.append(f"| `{row['category']}` | {row['cnt']} |")
        out.append("\n**Usage:** `search_mod_examples` with `category` parameter")
        return "\n".join(out)
    except Exception as exc:
        return f"Error listing categories: {exc}"


def handle_get_mod_patterns(_args: dict[str, Any]) -> str:
    """Get all available pattern types with example counts."""
    if not _mod_examples_available():
        return _MOD_EXAMPLES_NOT_AVAILABLE

    try:
        conn = _open_db("mod_examples.db")
        rows = conn.execute(
            "SELECT pattern_type, COUNT(*) AS cnt FROM examples "
            "GROUP BY pattern_type ORDER BY cnt DESC"
        ).fetchall()
        conn.close()

        if not rows:
            return "No pattern types found."

        out = ["# Pattern Types\n", "| Pattern Type | Count |", "|-------------|-------|"]
        for row in rows:
            out.append(f"| `{row['pattern_type']}` | {row['cnt']} |")
        out.append("\n**Usage:** `search_mod_examples` with `pattern_type` parameter")
        return "\n".join(out)
    except Exception as exc:
        return f"Error getting patterns: {exc}"
