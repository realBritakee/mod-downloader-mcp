"""In-game automation tools - Phase 1 integration of mcp-minecraft-remote.

This module provides 25 MCP tools for controlling a live Minecraft bot via
MineFlayer. Because MineFlayer is a Node.js library, this Python module drives
it through a long-lived child process (bin/mineflayer_worker.js) over a simple
NDJSON IPC protocol.

Protocol summary:
  Request  (Python -> Node): {"id": "<uuid>", "cmd": "<name>", "args": {...}}
  Response (Node -> Python): {"id": "<uuid>", "ok": true|false, "result": "<text>"}

The worker is started lazily on the first tool call and kept alive for the
duration of the server process. A timeout of 20 seconds covers all commands
that require a server round-trip (pathfinding, digging, etc.).

Version safety:
  The "bot_connect" tool accepts a "minecraft_version" argument that is passed
  verbatim to MineFlayer's createBot() as the "version" option. This enforces
  correct packet serialization for BOTH Forge 1.20.1 AND NeoForge 1.21.1.
  Without the explicit version pin, MineFlayer defaults to its bundled latest
  version, causing immediate packet desync on older servers.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Worker process manager (singleton)
# ---------------------------------------------------------------------------

# Path to the mineflayer_worker.js relative to this file's package root
_WORKER_SCRIPT = Path(__file__).parents[2] / "bin" / "mineflayer_worker.js"

_worker_proc: subprocess.Popen | None = None
_worker_lock = threading.Lock()

# Pending request futures: id -> threading.Event, result -> str
_pending: dict[str, dict] = {}
_pending_lock = threading.Lock()


def _start_worker() -> str | None:
    """Launch bin/mineflayer_worker.js as a child process if not already running.

    Returns None on success or an error string describing the failure.
    The worker communicates over its stdin/stdout using NDJSON. A background
    thread reads its stdout and dispatches responses to waiting callers.
    """
    global _worker_proc

    if not _WORKER_SCRIPT.exists():
        return (
            f"mineflayer_worker.js not found at {_WORKER_SCRIPT}. "
            "Ensure the file exists in the bin/ directory."
        )

    # Try to locate 'node' on PATH
    node_bin = "node"
    try:
        subprocess.run([node_bin, "--version"], check=True, capture_output=True)
    except (FileNotFoundError, subprocess.CalledProcessError):
        return (
            "Node.js is not installed or not on PATH. "
            "Install Node.js 18+ to use in-game automation tools."
        )

    try:
        _worker_proc = subprocess.Popen(
            [node_bin, str(_WORKER_SCRIPT)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=False,  # binary mode for reliable line buffering
        )
    except Exception as exc:
        return f"Failed to start mineflayer worker: {exc}"

    # Background thread: read worker stdout and resolve waiting futures
    def _reader():
        for raw_line in _worker_proc.stdout:
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            req_id = msg.get("id")
            with _pending_lock:
                slot = _pending.get(req_id)
            if slot:
                slot["ok"] = msg.get("ok", False)
                slot["result"] = msg.get("result", "")
                slot["event"].set()

    threading.Thread(target=_reader, daemon=True, name="mineflayer-reader").start()

    # Background thread: relay worker stderr to Python stderr for debugging
    def _stderr_relay():
        for raw_line in _worker_proc.stderr:
            line = raw_line.decode("utf-8", errors="replace").rstrip()
            if line:
                import sys
                sys.stderr.write(f"[mineflayer] {line}\n")

    threading.Thread(target=_stderr_relay, daemon=True, name="mineflayer-stderr").start()

    return None  # success


def _send(cmd: str, args: dict[str, Any], timeout: float = 20.0) -> str:
    """Send a command to the worker and wait for its response.

    Starts the worker process on first call. Returns a human-readable string
    result suitable for the MCP text response payload.
    """
    global _worker_proc

    with _worker_lock:
        if _worker_proc is None or _worker_proc.poll() is not None:
            err = _start_worker()
            if err:
                return f"ERROR: {err}"

    # Build request with a unique correlation ID
    req_id = str(uuid.uuid4())
    event = threading.Event()
    slot: dict = {"event": event, "ok": None, "result": ""}

    with _pending_lock:
        _pending[req_id] = slot

    try:
        payload = json.dumps({"id": req_id, "cmd": cmd, "args": args}) + "\n"
        _worker_proc.stdin.write(payload.encode("utf-8"))
        _worker_proc.stdin.flush()
    except Exception as exc:
        with _pending_lock:
            _pending.pop(req_id, None)
        return f"ERROR: Failed to write to worker: {exc}"

    fired = event.wait(timeout=timeout)
    with _pending_lock:
        _pending.pop(req_id, None)

    if not fired:
        return f"ERROR: Timed out after {timeout}s waiting for '{cmd}' response."

    # Both ok and non-ok results return the human-readable result string
    prefix = "" if slot["ok"] else "ERROR: "
    return f"{prefix}{slot['result']}"


# ---------------------------------------------------------------------------
# Tool handlers - one function per MCP tool
# ---------------------------------------------------------------------------

def handle_bot_connect(args: dict[str, Any]) -> str:
    """Connect a MineFlayer bot to a Minecraft server.

    The 'minecraft_version' argument is passed directly to MineFlayer's
    createBot() so it uses the correct protocol for the target server.
    For Forge 1.20.1 pass "1.20.1"; for NeoForge 1.21.1 pass "1.21.1".
    Omitting it lets MineFlayer auto-detect, which may fail on older servers.
    """
    host     = str(args.get("host", "localhost"))
    port     = int(args.get("port", 25565))
    username = str(args.get("username", "MCPBot"))
    password = args.get("password")
    # Critical version pin - maps incoming string to MineFlayer's version option.
    mc_version = args.get("minecraft_version")

    worker_args: dict[str, Any] = {
        "host": host,
        "port": port,
        "username": username,
    }
    if password:
        worker_args["password"] = password
    if mc_version:
        # Pass verbatim so MineFlayer loads the exact protocol module
        worker_args["minecraft_version"] = str(mc_version)

    # Connection can take a few seconds - use a generous timeout
    return _send("bot_connect", worker_args, timeout=20.0)


def handle_bot_disconnect(args: dict[str, Any]) -> str:
    """Disconnect the active MineFlayer bot from the server."""
    return _send("bot_disconnect", {})


def handle_bot_move_control(args: dict[str, Any]) -> str:
    """Send a directional movement command to the bot for a given duration.

    'action' must be one of: forward, back, left, right, jump, sprint, sneak, stop.
    'duration' is in seconds (default 1). The control state is cleared automatically
    after the duration expires.
    """
    return _send("bot_move_control", {
        "action":   str(args.get("action", "stop")),
        "duration": float(args.get("duration", 1)),
    })


def handle_bot_look_at(args: dict[str, Any]) -> str:
    """Make the bot rotate to look at a specific world coordinate."""
    return _send("bot_look_at", {
        "x": float(args["x"]),
        "y": float(args["y"]),
        "z": float(args["z"]),
    })


def handle_bot_get_position(args: dict[str, Any]) -> str:
    """Return the bot's current world position as X/Y/Z coordinates."""
    return _send("bot_get_position", {})


def handle_bot_move_to(args: dict[str, Any]) -> str:
    """Pathfind the bot to a target block coordinate using mineflayer-pathfinder.

    Long pathfinding runs (>60s) return a partial status update and continue.
    """
    return _send("bot_move_to", {
        "x": float(args["x"]),
        "y": float(args["y"]),
        "z": float(args["z"]),
    }, timeout=65.0)


def handle_bot_send_chat(args: dict[str, Any]) -> str:
    """Send a chat message to the Minecraft server as the bot."""
    return _send("bot_send_chat", {"message": str(args.get("message", ""))})


def handle_bot_check_inventory(args: dict[str, Any]) -> str:
    """List all items currently in the bot's inventory."""
    return _send("bot_check_inventory", {})


def handle_bot_equip_item(args: dict[str, Any]) -> str:
    """Equip an inventory item to a body slot (hand, head, torso, legs, feet)."""
    return _send("bot_equip_item", {
        "item_name":   str(args["item_name"]),
        "destination": str(args.get("destination", "hand")),
    })


def handle_bot_inventory_details(args: dict[str, Any]) -> str:
    """Return a rich inventory dump including armor slots, held item, and enchantments."""
    return _send("bot_inventory_details", {})


def handle_bot_toss_item(args: dict[str, Any]) -> str:
    """Drop items from the bot's inventory onto the ground."""
    return _send("bot_toss_item", {
        "item_name": str(args["item_name"]),
        "amount":    int(args.get("amount", 1)),
    })


def handle_bot_get_nearby_entities(args: dict[str, Any]) -> str:
    """List all entities within a radius (default 10 blocks) of the bot."""
    return _send("bot_get_nearby_entities", {
        "range": int(args.get("range", 10)),
    })


def handle_bot_attack_entity(args: dict[str, Any]) -> str:
    """Attack an entity by its runtime entity ID (obtained from bot_get_nearby_entities)."""
    return _send("bot_attack_entity", {"entity_id": int(args["entity_id"])})


def handle_bot_use_on_entity(args: dict[str, Any]) -> str:
    """Right-click / interact with an entity using the bot's currently held item."""
    return _send("bot_use_on_entity", {"entity_id": int(args["entity_id"])})


def handle_bot_follow_entity(args: dict[str, Any]) -> str:
    """Continuously pathfind toward an entity, maintaining a set distance.

    Uses mineflayer-pathfinder's GoalFollow, which runs until overridden by
    another movement command or the bot disconnects.
    """
    return _send("bot_follow_entity", {
        "entity_id": int(args["entity_id"]),
        "distance":  int(args.get("distance", 2)),
    })


def handle_bot_dig_block(args: dict[str, Any]) -> str:
    """Dig the block at the specified world coordinates.

    Uses the bot's currently held tool. Digging hard blocks (obsidian, etc.)
    may take many seconds; the tool returns when the block is fully broken.
    """
    return _send("bot_dig_block", {
        "x": float(args["x"]),
        "y": float(args["y"]),
        "z": float(args["z"]),
    }, timeout=35.0)


def handle_bot_place_block(args: dict[str, Any]) -> str:
    """Place an item from inventory as a block at the given coordinates.

    The worker tries all six adjacent faces and uses the first valid surface.
    """
    return _send("bot_place_block", {
        "x":         float(args["x"]),
        "y":         float(args["y"]),
        "z":         float(args["z"]),
        "item_name": str(args["item_name"]),
    })


def handle_bot_open_container(args: dict[str, Any]) -> str:
    """Open a container block (chest, barrel, furnace, hopper, etc.) at coordinates.

    The opened container stays active for withdraw/deposit operations until
    bot_close_container is called.
    """
    return _send("bot_open_container", {
        "x": float(args["x"]),
        "y": float(args["y"]),
        "z": float(args["z"]),
    })


def handle_bot_withdraw_item(args: dict[str, Any]) -> str:
    """Withdraw items from the currently open container into the bot's inventory."""
    return _send("bot_withdraw_item", {
        "item_name": str(args["item_name"]),
        "amount":    int(args.get("amount", 1)),
    })


def handle_bot_deposit_item(args: dict[str, Any]) -> str:
    """Deposit items from the bot's inventory into the currently open container."""
    return _send("bot_deposit_item", {
        "item_name": str(args["item_name"]),
        "amount":    int(args.get("amount", 1)),
    })


def handle_bot_close_container(args: dict[str, Any]) -> str:
    """Close the currently open container window."""
    return _send("bot_close_container", {})


def handle_bot_get_recipes(args: dict[str, Any]) -> str:
    """List available crafting recipes, optionally filtered by output item name."""
    return _send("bot_get_recipes", {"filter": str(args.get("filter", ""))})


def handle_bot_craft_item(args: dict[str, Any]) -> str:
    """Craft an item using available materials and the first matching recipe."""
    return _send("bot_craft_item", {
        "item_name": str(args["item_name"]),
        "count":     int(args.get("count", 1)),
    })


def handle_bot_get_nearby_players(args: dict[str, Any]) -> str:
    """List all other players currently visible to the bot with their distances."""
    return _send("bot_get_nearby_players", {})


def handle_bot_get_server_info(args: dict[str, Any]) -> str:
    """Return connection metadata and live game state (gamemode, health, time, etc.)."""
    return _send("bot_get_server_info", {})
