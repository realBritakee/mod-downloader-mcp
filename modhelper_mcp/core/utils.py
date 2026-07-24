from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Iterable
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, urlparse, urlunparse
from urllib.request import Request, urlopen

# Mapping table for Nexus Mods download mirror country locations
MIRROR_COUNTRIES = {
    "chicago": "US",
    "los_angeles": "US",
    "miami": "US",
    "amsterdam": "NL",
    "london": "GB",
    "prague": "CZ",
    "singapore": "SG",
    "sydney": "AU",
}


# Resolves the workspace root directory by looking upwards for workspace markers (.agents, build_profile.json, root references).
def find_workspace_root() -> str:
    """Finds the workspace root directory by checking parent directories for workspace markers."""
    cwd = os.getcwd()
    curr = Path(cwd).resolve()

    # Primary check: top-level project markers (.agents, build_profile.json)
    for parent in [curr] + list(curr.parents):
        if (parent / ".agents").exists() or (parent / "build_profile.json").exists():
            return str(parent)

    # Secondary check: existing references folder outside of mcp subdirectories
    for parent in [curr] + list(curr.parents):
        if (parent / "references").exists() and parent.name != "mcp" and not any(p.name == "mcp" for p in parent.parents):
            return str(parent)

    return cwd


# Recursively removes a directory tree, ensuring read-only files (such as .git object packs on Windows) are handled without PermissionError crashes.
def safe_rmtree(target_path: Path | str) -> None:
    """Recursively removes a directory tree, clearing Windows read-only flags if necessary."""
    import stat

    def _on_error(func: Any, filepath: str, _exc_info: Any) -> None:
        try:
            os.chmod(filepath, stat.S_IWRITE)
            func(filepath)
        except Exception:
            pass

    path_obj = Path(target_path)
    if not path_obj.exists():
        return

    try:
        shutil.rmtree(path_obj, onexc=_on_error)
    except TypeError:
        shutil.rmtree(path_obj, onerror=_on_error)


# Shallow-clones a remote Git template repository into a specified target directory.
def download_git_template_path(url: str, target_dir: str, branch: str | None = None) -> str:
    """Clones a git repository into a specific target_dir with shallow depth (--depth 1)."""
    git_dir = os.path.join(target_dir, ".git")
    if os.path.exists(git_dir):
        return target_dir

    if os.path.exists(target_dir):
        try:
            safe_rmtree(target_dir)
        except Exception:
            pass

    os.makedirs(target_dir, exist_ok=True)
    git_command = ["git", "clone", "--depth", "1"]
    if branch:
        git_command.extend(["--branch", branch])
    git_command.extend([url, target_dir])

    try:
        subprocess.run(git_command, check=True, text=True, capture_output=True)
        return target_dir
    except Exception:
        try:
            safe_rmtree(target_dir)
        except Exception:
            pass
        raise


# Shallow-clones a remote Git reference repository into references/mc_VERSION/LOADER/NAME
def download_git_reference(url: str, version: str, loader: str, mod_name: str, branch: str | None = None) -> str:
    """Creates the ordered directory structure and executes a shallow clone."""
    version_clean = version.replace('.', '')
    base_dir = find_workspace_root()
    target_dir = os.path.join(base_dir, "references", f"mc_{version_clean}", loader, mod_name)
    return download_git_template_path(url, target_dir, branch)


# Truncates large string or JSON payloads to fit within MCP response context character limits
def truncate_payload(data: Any, max_chars: int) -> str:
    """Formats payload as JSON string and truncates if it exceeds max_chars."""
    text = json.dumps(data, indent=2, ensure_ascii=False, default=str) if not isinstance(data, str) else data
    if len(text) <= max_chars:
        return text
    return text[:max_chars] + f"\n... [Truncated {len(text) - max_chars} characters]"


# Maps Nexus mirror name strings to country codes
def mirror_country(text: str) -> str:
    """Returns the country code corresponding to a mirror location string."""
    for needle, country in MIRROR_COUNTRIES.items():
        if needle in text:
            return country
    return "UNKNOWN"


# Ranks mirror locations based on preferred country preferences
def location_rank(text: str, preferred_locations: tuple[str, ...]) -> int:
    """Calculates location rank index for Nexus download mirror selection."""
    for index, location in enumerate(preferred_locations):
        if location.lower() in text:
            return index
    return len(preferred_locations) + 100


# Returns explanation for chosen Nexus mirror selection
def mirror_reason(link: dict[str, Any], premium_account: bool) -> str:
    """Generates human-readable mirror selection reasoning."""
    account = "premium account" if premium_account else "non-premium account"
    tier = "premium mirror" if link.get("premium") else "free mirror"
    if link.get("in_country"):
        place = "in configured country"
    elif link.get("global"):
        place = "global CDN"
    else:
        place = "outside configured country"
    return f"Selected order for {account}: {tier}, {place}."


# Checks whether a user account has active premium status
def is_premium(account: dict[str, Any]) -> bool:
    """Checks premium flag in Nexus account response data."""
    for key in ("is_premium", "is_premium?"):
        value = account.get(key)
        if isinstance(value, bool):
            return value
        if isinstance(value, str) and value.lower() in {"true", "1", "yes"}:
            return True
    return False


# Sanitizes account metadata dictionary by stripping sensitive keys
def sanitize_account(account: dict[str, Any]) -> dict[str, Any]:
    """Removes sensitive keys (key, email) from account dictionary."""
    return {key: value for key, value in account.items() if key.lower() not in {"key", "email"}}


# Clamps integer values between low and high bounds
def clamp(value: int, low: int, high: int) -> int:
    """Clamps integer value between low and high bounds."""
    return max(low, min(high, int(value)))


# Normalizes search terms from a query string into lowercase tokens
def normalize_terms(query: str) -> list[str]:
    """Extracts clean alphanumeric search terms from query string."""
    return [term.lower() for term in re.findall(r"[A-Za-z0-9_.+-]+", query) if term]


# Loads JSON download manifest from directory if available
def load_manifest(target_dir: Path) -> dict[str, Any]:
    """Loads .mcp-manifest.json file if present."""
    manifest_path = target_dir / ".mcp-manifest.json"
    if not manifest_path.exists():
        return {}
    try:
        return json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception:
        return {}


# Saves JSON download manifest into target directory
def save_manifest(target_dir: Path, manifest: dict[str, Any]) -> None:
    """Writes manifest dictionary to .mcp-manifest.json."""
    manifest_path = target_dir / ".mcp-manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")


# Deletes old version of a managed file recorded in manifest before downloading update
def replace_managed_file(target_dir: Path, manifest_key: str, manifest: dict[str, Any]) -> str | None:
    """Deletes previously managed download version to prevent side-by-side duplicates."""
    existing = manifest.get(manifest_key)
    if not existing:
        return None
    old_path = target_dir / existing.get("filename", "")
    removed = None
    if old_path.exists():
        old_path.unlink()
        removed = str(old_path)
    return removed


# Extracts filename from a URL path
def filename_from_uri(uri: str) -> str:
    """Extracts filename from URL path."""
    parsed = urlparse(uri)
    return Path(parsed.path).name


# Cleans special characters from filename for filesystem safety
def safe_filename(filename: str) -> str:
    """Sanitizes filename for cross-platform filesystem safety."""
    cleaned = re.sub(r"[^A-Za-z0-9._ -]+", "_", filename).strip(" .")
    return cleaned or "download"


# Resolves unique non-colliding file path by appending numerical index
def unique_path(path: Path) -> Path:
    """Appends -1, -2 to filename if target path already exists."""
    if not path.exists():
        return path
    stem = path.stem
    suffix = path.suffix
    for index in range(1, 10000):
        candidate = path.with_name(f"{stem}-{index}{suffix}")
        if not candidate.exists():
            return candidate
    raise RuntimeError(f"Could not find unique download path for {path}")


# Downloads file from HTTP URL to target file path
def download_uri(uri: str, target_path: Path) -> int:
    """Downloads binary file from HTTP URI to target_path."""
    req = Request(escape_uri_path(uri), headers={"User-Agent": "minecraft-mcp/0.1.0"})
    try:
        with urlopen(req, timeout=300) as resp, target_path.open("wb") as fh:
            total = 0
            while True:
                chunk = resp.read(1024 * 1024)
                if not chunk:
                    return total
                fh.write(chunk)
                total += len(chunk)
    except Exception:
        try:
            target_path.unlink()
        except FileNotFoundError:
            pass
        raise


# Sends HTTP request and returns parsed JSON dictionary
def request_json(url: str, headers: dict[str, str], data: bytes | None = None) -> dict[str, Any]:
    """Sends HTTP request and parses JSON dictionary response."""
    req = Request(url, data=data, headers=headers)
    try:
        with urlopen(req, timeout=60) as resp:
            body = resp.read()
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:1000]
        raise RuntimeError(f"HTTP {exc.code} for {urlparse(url).path}: {detail}") from exc
    except URLError as exc:
        raise RuntimeError(f"Request failed for {urlparse(url).path}: {exc}") from exc
    payload = json.loads(body.decode("utf-8"))
    if not isinstance(payload, dict):
        raise RuntimeError("Unexpected JSON response")
    return payload


# Safely escapes URI path component characters
def escape_uri_path(uri: str) -> str:
    """Escapes special characters in URL path."""
    parsed = urlparse(uri)
    escaped_path = quote(parsed.path, safe="/%")
    return urlunparse((parsed.scheme, parsed.netloc, escaped_path, parsed.params, parsed.query, parsed.fragment))


# Reads JSON-RPC framed or json-line messages from input stream
def read_messages(stream: Any) -> Iterable[tuple[dict[str, Any], str]]:
    """Yields incoming JSON-RPC messages from stdio stream."""
    while True:
        first_line = stream.readline()
        if not first_line:
            return
        if first_line in (b"\n", b"\r\n"):
            continue
        stripped = first_line.lstrip()
        if stripped.startswith((b"{", b"[")) or b":" not in first_line:
            yield json.loads(first_line.decode("utf-8")), "json-line"
            continue

        headers = parse_headers(first_line, stream)
        length_value = headers.get("content-length")
        if length_value is None:
            raise ValueError(f"Missing Content-Length header: {headers}")
        body = stream.read(int(length_value))
        yield json.loads(body.decode("utf-8")), "framed"


# Parses headers from incoming stdio framed stream
def parse_headers(first_line: bytes, stream: Any) -> dict[str, str]:
    """Parses HTTP-style headers from stream."""
    headers: dict[str, str] = {}
    line = first_line
    while line not in (b"\n", b"\r\n", b""):
        key, value = line.decode("ascii", errors="replace").split(":", 1)
        headers[key.strip().lower()] = value.strip()
        line = stream.readline()
    return headers


# Writes JSON-RPC response message to output stream
def write_message(stream: Any, message: dict[str, Any], mode: str = "framed") -> None:
    """Writes framed or json-line JSON-RPC message to stdio output stream."""
    body = json.dumps(message, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if mode == "json-line":
        stream.write(body + b"\n")
    else:
        stream.write(f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body)
    stream.flush()


# Returns value as dict or empty dict if None/wrong type
def dict_or_empty(value: Any) -> dict[str, Any]:
    """Returns value if dict, else empty dict."""
    return value if isinstance(value, dict) else {}


# Returns value as list or empty list if None/wrong type
def list_or_empty(value: Any) -> list[Any]:
    """Returns value if list, else empty list."""
    return value if isinstance(value, list) else []


# Extracts cursor token from Thunderstore paginated next URL
def cursor_from_next(next_url: Any) -> str:
    """Extracts cursor parameter value from next page URL."""
    if not isinstance(next_url, str) or not next_url:
        return ""
    from urllib.parse import parse_qs
    values = parse_qs(urlparse(next_url).query).get("cursor", [])
    return values[0] if values else ""


# Extracts Thunderstore package list from paginated API response
def page_results(payload: Any) -> list[dict[str, Any]]:
    """Extracts result list from Thunderstore paginated response."""
    if isinstance(payload, dict) and isinstance(payload.get("results"), list):
        return [item for item in payload["results"] if isinstance(item, dict)]
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    raise RuntimeError("Unexpected paginated Thunderstore response")


# Builds flat searchable text from a Thunderstore package
def thunderstore_package_text(package: dict[str, Any]) -> str:
    """Concatenates searchable text fields from a Thunderstore package."""
    latest = dict_or_empty(package.get("latest"))
    listings = list_or_empty(package.get("community_listings"))
    fields = [
        package.get("namespace", ""),
        package.get("name", ""),
        package.get("full_name", ""),
        package.get("owner", ""),
        latest.get("description", ""),
        latest.get("version_number", ""),
        " ".join(str(dep) for dep in latest.get("dependencies", [])),
    ]
    for listing in listings:
        if not isinstance(listing, dict):
            continue
        fields.append(str(listing.get("community", "")))
        fields.extend(str(category) for category in listing.get("categories", []))
    return " ".join(str(field) for field in fields).lower()


# Ranks Nexus download mirrors by premium status, country, and preferred location
def rank_links(
    links: list[dict[str, Any]], account: dict[str, Any], country: str, preferred_locations: tuple[str, ...]
) -> list[dict[str, Any]]:
    """Ranks Nexus download mirrors by premium account, country match, and preferred location."""
    premium_account = is_premium(account)
    enriched = [enrich_link(link, index, country, preferred_locations) for index, link in enumerate(links)]

    def order(link: dict[str, Any]) -> tuple[int, int, int, str]:
        in_country = bool(link["in_country"])
        global_link = bool(link["global"])
        premium = bool(link["premium"])
        if premium_account:
            if premium and in_country:
                group = 0
            elif (not premium) and in_country:
                group = 1
            elif premium:
                group = 2
            elif global_link:
                group = 3
            else:
                group = 4
        else:
            if (not premium) and in_country:
                group = 0
            elif (not premium) and global_link:
                group = 1
            elif not premium:
                group = 2
            elif premium and in_country:
                group = 3
            else:
                group = 4
        return (group, int(link["location_rank"]), int(link["original_index"]), str(link.get("name", "")))

    ranked = sorted(enriched, key=order)
    for idx, link in enumerate(ranked, start=1):
        link["rank"] = idx
        link["selection_reason"] = mirror_reason(link, premium_account)
    return ranked


# Enriches a Nexus download link with country, premium, and rank metadata
def enrich_link(
    link: dict[str, Any], original_index: int, country: str, preferred_locations: tuple[str, ...]
) -> dict[str, Any]:
    """Adds country, premium, and location ranking metadata to a raw Nexus mirror link."""
    result = dict(link)
    text = f"{link.get('name', '')} {link.get('short_name', '')} {link.get('URI', '')}".lower()
    result["premium"] = "premium" in text or "premium" in urlparse(str(link.get("URI", ""))).netloc.lower()
    result["country"] = mirror_country(text)
    result["global"] = result["country"] == "GLOBAL"
    result["in_country"] = result["country"] == country
    result["location_rank"] = location_rank(text, preferred_locations)
    result["original_index"] = original_index
    return result

