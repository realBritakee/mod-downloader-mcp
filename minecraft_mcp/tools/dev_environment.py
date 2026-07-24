from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.request import Request, urlopen

from minecraft_mcp.core.utils import find_workspace_root


def handle_setup_dev_server(loader: str, game_version: str, specific_version: str = "") -> dict[str, Any]:
    """Downloads and installs a headless Minecraft development server under run/server_VERSION_LOADER.
    For Fabric, uses the meta API to get a pre-bundled server jar directly.
    For NeoForge and Forge, downloads the official maven installer and runs it headlessly.
    Writes eula.txt with eula=true and generates a start_dev_server.bat script."""
    loader_lower = loader.lower()
    if loader_lower not in {"neoforge", "forge", "fabric"}:
        raise ValueError(f"Unsupported loader '{loader}'. Allowed: neoforge, forge, fabric.")

    base_dir = find_workspace_root()
    version_clean = game_version.replace(".", "")
    server_dir = os.path.join(base_dir, "run", f"server_{version_clean}_{loader_lower}")
    os.makedirs(server_dir, exist_ok=True)

    installed_files: list[str] = []

    if loader_lower == "fabric":
        # Fabric meta provides a pre-bundled server jar URL that bypasses the GUI installer
        loader_ver = specific_version
        installer_ver = "1.0.1"

        if not loader_ver:
            try:
                meta_url = f"https://meta.fabricmc.net/v2/versions/loader/{game_version}"
                req = Request(meta_url, headers={"User-Agent": "Minecraft-MCP/1.0"})
                with urlopen(req, timeout=10) as resp:
                    loaders_data = json.loads(resp.read().decode("utf-8"))
                    if loaders_data and isinstance(loaders_data, list):
                        loader_ver = loaders_data[0]["loader"]["version"]
            except Exception:
                loader_ver = "0.16.9"

        jar_url = f"https://meta.fabricmc.net/v2/versions/loader/{game_version}/{loader_ver}/{installer_ver}/server/jar"
        jar_path = os.path.join(server_dir, "fabric-server.jar")
        req = Request(jar_url, headers={"User-Agent": "Minecraft-MCP/1.0"})
        with urlopen(req, timeout=30) as resp, open(jar_path, "wb") as out:
            out.write(resp.read())
        installed_files.append("fabric-server.jar")

    elif loader_lower == "neoforge":
        # NeoForge installer is obtained from the official NeoForge maven repository
        ver_tag = specific_version
        if not ver_tag:
            if game_version.startswith("1.21"):
                ver_tag = "21.4.111-beta" if game_version == "1.21.4" else "21.1.111"
            elif game_version.startswith("1.20"):
                ver_tag = "20.4.80-beta"
            else:
                ver_tag = f"{game_version}-latest"

        installer_url = (
            f"https://maven.neoforged.net/releases/net/neoforged/neoforge/"
            f"{ver_tag}/neoforge-{ver_tag}-installer.jar"
        )
        installer_path = os.path.join(server_dir, "installer.jar")
        req = Request(installer_url, headers={"User-Agent": "Minecraft-MCP/1.0"})
        with urlopen(req, timeout=40) as resp, open(installer_path, "wb") as out:
            out.write(resp.read())
        installed_files.append("installer.jar")

        # Run the installer headlessly to generate the server directory structure
        subprocess.run(
            ["java", "-jar", "installer.jar", "--installServer"],
            cwd=server_dir, check=True, text=True, capture_output=True,
        )

    elif loader_lower == "forge":
        # Forge installer is obtained from files.minecraftforge.net maven repository
        ver_tag = specific_version
        if not ver_tag:
            try:
                promo_url = "https://files.minecraftforge.net/net/minecraftforge/forge/promotions_slim.json"
                req = Request(promo_url, headers={"User-Agent": "Minecraft-MCP/1.0"})
                with urlopen(req, timeout=10) as resp:
                    promos = json.loads(resp.read().decode("utf-8")).get("promos", {})
                    build = promos.get(f"{game_version}-recommended") or promos.get(f"{game_version}-latest")
                    if build:
                        ver_tag = f"{game_version}-{build}"
            except Exception:
                pass
            if not ver_tag:
                ver_tag = f"{game_version}-47.3.0" if game_version == "1.20.1" else f"{game_version}-latest"

        installer_url = (
            f"https://maven.minecraftforge.net/net/minecraftforge/forge/"
            f"{ver_tag}/forge-{ver_tag}-installer.jar"
        )
        installer_path = os.path.join(server_dir, "installer.jar")
        req = Request(installer_url, headers={"User-Agent": "Minecraft-MCP/1.0"})
        with urlopen(req, timeout=40) as resp, open(installer_path, "wb") as out:
            out.write(resp.read())
        installed_files.append("installer.jar")

        subprocess.run(
            ["java", "-jar", "installer.jar", "--installServer"],
            cwd=server_dir, check=True, text=True, capture_output=True,
        )

    # Auto-accept EULA to skip interactive startup block for headless server use
    eula_path = os.path.join(server_dir, "eula.txt")
    with open(eula_path, "w", encoding="utf-8") as fh:
        fh.write("# Auto-generated by Minecraft-MCP\neula=true\n")

    # Generate start_dev_server.bat that handles both Fabric and installer-based launchers
    bat_path = os.path.join(server_dir, "start_dev_server.bat")
    if loader_lower == "fabric":
        bat_content = "@echo off\necho Starting Fabric Dev Server...\njava -Xmx4G -Xms2G -jar fabric-server.jar nogui\npause\n"
    else:
        bat_content = (
            "@echo off\n"
            "echo Starting Modded Dev Server...\n"
            "if exist run.bat (\n"
            "  call run.bat nogui %*\n"
            ") else if exist user_jvm_args.txt (\n"
            "  java -Xmx4G -Xms2G @user_jvm_args.txt @libraries/net/neoforged/neoforge/*/win_args.txt nogui %*\n"
            ") else (\n"
            "  for %%f in (*server*.jar) do (\n"
            "    java -Xmx4G -Xms2G -jar \"%%f\" nogui %*\n"
            "    goto :done\n"
            "  )\n"
            ")\n"
            ":done\n"
            "pause\n"
        )

    with open(bat_path, "w", encoding="utf-8") as fh:
        fh.write(bat_content)

    return {
        "status": "success",
        "loader": loader_lower,
        "game_version": game_version,
        "server_directory": server_dir,
        "eula_accepted": True,
        "start_script": bat_path,
        "installed_files": installed_files,
    }


def handle_launch_dev_client(project_name: str, username: str = "Dev") -> dict[str, Any]:
    """Asynchronously launches the Minecraft dev client via Gradle runClient in an independent
    console window, so the agent session is not blocked waiting for the client to exit.
    Searches references/mdks/, references/templates/ recursively, and the workspace root."""
    base_dir = Path(find_workspace_root()).resolve()
    target_path: Path | None = None

    # Check references/mdks/ first (MDKs are stored flat by name)
    candidate = base_dir / "references" / "mdks" / project_name
    if candidate.exists() and candidate.is_dir():
        target_path = candidate

    # Then walk references/templates/ for nested directory matches
    if not target_path:
        templates_dir = base_dir / "references" / "templates"
        if templates_dir.exists():
            for root, dirs, _ in os.walk(templates_dir):
                for d in dirs:
                    if d == project_name:
                        target_path = Path(root) / d
                        break
                if target_path:
                    break

    # Finally check if the workspace root itself is the project
    if not target_path:
        if (base_dir / "build.gradle").exists() or (base_dir / "build.gradle.kts").exists():
            target_path = base_dir

    if not target_path or not target_path.exists():
        raise RuntimeError(
            f"Could not locate project directory for '{project_name}' under references/ or workspace root."
        )

    # Use OS-appropriate Gradle wrapper command
    if sys.platform == "win32":
        gradle_cmd = str(target_path / "gradlew.bat")
        if not os.path.exists(gradle_cmd):
            gradle_cmd = "gradlew.bat"
    else:
        gradle_cmd = "./gradlew"

    # Inject username into both Pargs and appArgs to support multiple loader conventions
    cmd = [
        gradle_cmd,
        "runClient",
        f"-Pargs=--username={username}",
        f"-PappArgs=['--username', '{username}']",
    ]

    # CREATE_NEW_CONSOLE on Windows opens a separate window and prevents blocking the server
    creationflags = 0
    if sys.platform == "win32":
        creationflags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010)

    proc = subprocess.Popen(
        cmd,
        cwd=str(target_path),
        creationflags=creationflags,
        shell=(sys.platform == "win32"),
    )

    return {
        "status": "launched",
        "project_name": project_name,
        "username": username,
        "project_path": str(target_path),
        "pid": proc.pid,
        "note": "Dev client launched asynchronously in separate window.",
    }
