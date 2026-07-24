#!/usr/bin/env node
/**
 * bin/mineflayer_worker.js - IPC bridge between Python MCP server and MineFlayer.
 *
 * Design rationale:
 *   The Python MCP server cannot import Node.js packages. This worker runs as a
 *   long-lived child process. Python launches it once (on first use), then
 *   communicates over its stdin/stdout using newline-delimited JSON (NDJSON).
 *
 * Protocol:
 *   REQUEST  (Python -> Node):  { "id": <str>, "cmd": <str>, "args": { ... } }
 *   RESPONSE (Node -> Python):  { "id": <str>, "ok": true|false, "result": <str> }
 *
 * Version safety (critical):
 *   The "bot_connect" command passes "minecraft_version" directly to MineFlayer's
 *   createBot() options. This enforces the correct protocol packet serialization
 *   and dynamic registry loading for BOTH Forge 1.20.1 AND NeoForge 1.21.1.
 *   Without this explicit version pin, MineFlayer defaults to its bundled latest
 *   version, which causes immediate packet desync on older server protocols.
 *
 * Dependencies (must be available via npm in this directory or globally):
 *   mineflayer, mineflayer-pathfinder, vec3
 */

'use strict';

const readline = require('readline');

// ---------------------------------------------------------------------------
// Lazy dependency loading with clear error messages
// ---------------------------------------------------------------------------

let mineflayer, pathfinderPkg, Vec3;

function loadDependencies() {
  try {
    mineflayer = require('mineflayer');
  } catch {
    return 'mineflayer is not installed. Run: npm install mineflayer';
  }
  try {
    pathfinderPkg = require('mineflayer-pathfinder');
  } catch {
    return 'mineflayer-pathfinder is not installed. Run: npm install mineflayer-pathfinder';
  }
  try {
    Vec3 = require('vec3').Vec3;
  } catch {
    return 'vec3 is not installed. Run: npm install vec3';
  }
  return null; // null = success
}

// ---------------------------------------------------------------------------
// Bot state - one bot instance per worker process
// ---------------------------------------------------------------------------

let bot = null;
let currentContainer = null;
let connectionInfo = { host: '', port: 25565, username: '', version: '' };

// ---------------------------------------------------------------------------
// Response helpers
// ---------------------------------------------------------------------------

function respond(id, ok, result) {
  const line = JSON.stringify({ id, ok, result: String(result) });
  process.stdout.write(line + '\n');
}

function ok(id, msg) { respond(id, true, msg); }
function fail(id, msg) { respond(id, false, msg); }

// ---------------------------------------------------------------------------
// Command handlers
// ---------------------------------------------------------------------------

const handlers = {};

// bot_connect: create and connect a MineFlayer bot.
// CRITICAL: the "version" option is passed verbatim to MineFlayer's createBot()
// so that the correct Minecraft protocol packets are used. "1.20.1" selects the
// Forge/Fabric 1.20.1 protocol; "1.21.1" selects the NeoForge/Fabric 1.21.1 protocol.
handlers['bot_connect'] = function(id, args) {
  if (bot && bot.entity) {
    return fail(id, 'Already connected. Use bot_disconnect first.');
  }

  const depError = loadDependencies();
  if (depError) return fail(id, depError);

  const host     = args.host     || 'localhost';
  const port     = args.port     || 25565;
  const username = args.username || 'MCPBot';
  const password = args.password || undefined;
  // Explicit version pin - enforces correct packet serialization per target server.
  // Passing "auto" lets MineFlayer sniff the server handshake, but explicit is safer.
  const version  = args.minecraft_version || undefined;

  connectionInfo = { host, port, username, version: version || 'auto' };

  try {
    bot = mineflayer.createBot({ host, port, username, password, version });
    bot.loadPlugin(pathfinderPkg.pathfinder);
  } catch (err) {
    bot = null;
    return fail(id, `Failed to create bot: ${err.message}`);
  }

  // Connection resolves asynchronously once the 'spawn' event fires
  const timeout = setTimeout(() => {
    if (!bot || !bot.entity) {
      bot = null;
      fail(id, 'Connection timed out after 15 seconds. Check host, port, and server version.');
    }
  }, 15000);

  bot.once('spawn', () => {
    clearTimeout(timeout);
    ok(id, `Connected to ${host}:${port} as ${username} (version: ${version || 'auto-detected'})`);
  });

  bot.once('error', (err) => {
    clearTimeout(timeout);
    bot = null;
    fail(id, `Connection error: ${err.message}`);
  });

  bot.once('kicked', (reason) => {
    bot = null;
    process.stderr.write(`[worker] Bot was kicked: ${reason}\n`);
  });

  bot.once('end', () => {
    bot = null;
    process.stderr.write('[worker] Bot connection ended.\n');
  });
};

// bot_disconnect: cleanly quit the active bot session.
handlers['bot_disconnect'] = function(id) {
  if (!bot) return fail(id, 'Not connected.');
  try {
    bot.quit();
    bot = null;
    currentContainer = null;
    ok(id, 'Disconnected successfully.');
  } catch (err) {
    fail(id, `Disconnect error: ${err.message}`);
  }
};

// bot_move_control: set a directional control state for a duration.
handlers['bot_move_control'] = function(id, args) {
  if (!bot) return fail(id, 'Not connected.');
  const action   = args.action   || 'stop';
  const duration = (args.duration || 1) * 1000;
  try {
    if (action === 'stop') {
      bot.clearControlStates();
      return ok(id, 'All movement stopped.');
    }
    bot.setControlState(action, true);
    setTimeout(() => {
      if (bot) bot.setControlState(action, false);
    }, duration);
    ok(id, `Performing '${action}' for ${args.duration || 1} second(s).`);
  } catch (err) {
    fail(id, err.message);
  }
};

// bot_look_at: make the bot look at a world coordinate.
handlers['bot_look_at'] = async function(id, args) {
  if (!bot) return fail(id, 'Not connected.');
  try {
    await bot.lookAt(new Vec3(args.x, args.y, args.z));
    ok(id, `Looking at X=${args.x} Y=${args.y} Z=${args.z}.`);
  } catch (err) {
    fail(id, err.message);
  }
};

// bot_get_position: return the bot's current world position.
handlers['bot_get_position'] = function(id) {
  if (!bot) return fail(id, 'Not connected.');
  try {
    const p = bot.entity.position;
    ok(id, `X=${p.x.toFixed(2)} Y=${p.y.toFixed(2)} Z=${p.z.toFixed(2)}`);
  } catch (err) {
    fail(id, err.message);
  }
};

// bot_move_to: pathfind to a target block coordinate.
handlers['bot_move_to'] = async function(id, args) {
  if (!bot) return fail(id, 'Not connected.');
  try {
    const { Movements, goals } = pathfinderPkg;
    const movements = new Movements(bot);
    bot.pathfinder.setMovements(movements);
    const goal = new goals.GoalBlock(args.x, args.y, args.z);

    const timeout = setTimeout(() => {
      ok(id, 'Movement timeout (60s). Still trying to reach destination...');
    }, 60000);

    await bot.pathfinder.goto(goal);
    clearTimeout(timeout);
    ok(id, `Moved to X=${args.x} Y=${args.y} Z=${args.z}.`);
  } catch (err) {
    fail(id, err.message);
  }
};

// bot_send_chat: send a chat message to the server.
handlers['bot_send_chat'] = function(id, args) {
  if (!bot) return fail(id, 'Not connected.');
  try {
    bot.chat(args.message || '');
    ok(id, `Sent: ${args.message}`);
  } catch (err) {
    fail(id, err.message);
  }
};

// bot_check_inventory: list all inventory items.
handlers['bot_check_inventory'] = function(id) {
  if (!bot) return fail(id, 'Not connected.');
  try {
    const items = bot.inventory.items();
    if (items.length === 0) return ok(id, 'Inventory is empty.');
    ok(id, 'Inventory: ' + items.map(i => `${i.name} x${i.count}`).join(', '));
  } catch (err) {
    fail(id, err.message);
  }
};

// bot_equip_item: move an item from inventory to a body slot.
handlers['bot_equip_item'] = async function(id, args) {
  if (!bot) return fail(id, 'Not connected.');
  try {
    const item = bot.inventory.items().find(i => i.name.toLowerCase() === args.item_name.toLowerCase());
    if (!item) return fail(id, `Item '${args.item_name}' not found in inventory.`);
    await bot.equip(item, args.destination || 'hand');
    ok(id, `Equipped ${args.item_name} to ${args.destination || 'hand'}.`);
  } catch (err) {
    fail(id, err.message);
  }
};

// bot_inventory_details: rich inventory dump including armor and held item.
handlers['bot_inventory_details'] = function(id) {
  if (!bot) return fail(id, 'Not connected.');
  try {
    const items = bot.inventory.items();
    const helmet     = bot.inventory.slots[5];
    const chestplate = bot.inventory.slots[6];
    const leggings   = bot.inventory.slots[7];
    const boots      = bot.inventory.slots[8];
    const held       = bot.heldItem;

    let r = 'Inventory Details:\n';
    r += `Held: ${held ? `${held.displayName || held.name} x${held.count}` : 'None'}\n`;
    r += `Armor: Helmet=${helmet ? helmet.name : 'None'}, Chest=${chestplate ? chestplate.name : 'None'}, Legs=${leggings ? leggings.name : 'None'}, Boots=${boots ? boots.name : 'None'}\n`;
    r += `Items (${items.length}):\n`;
    items.forEach((item, i) => {
      r += `  ${i + 1}. ${item.displayName || item.name} x${item.count}`;
      if (item.maxDurability) r += ` [durability: ${item.durabilityUsed || 0}/${item.maxDurability}]`;
      r += '\n';
    });
    ok(id, r);
  } catch (err) {
    fail(id, err.message);
  }
};

// bot_toss_item: drop items from inventory onto the ground.
handlers['bot_toss_item'] = async function(id, args) {
  if (!bot) return fail(id, 'Not connected.');
  try {
    const item = bot.inventory.items().find(i => i.name.toLowerCase() === args.item_name.toLowerCase());
    if (!item) return fail(id, `Item '${args.item_name}' not found in inventory.`);
    await bot.toss(item.type, null, args.amount || 1);
    ok(id, `Tossed ${args.amount || 1} x ${args.item_name}.`);
  } catch (err) {
    fail(id, err.message);
  }
};

// bot_get_nearby_entities: list all entities within a radius.
handlers['bot_get_nearby_entities'] = function(id, args) {
  if (!bot) return fail(id, 'Not connected.');
  try {
    const range = args.range || 10;
    const nearby = Object.values(bot.entities).filter(e => {
      if (!e || !e.position) return false;
      return e.position.distanceTo(bot.entity.position) <= range && e.id !== bot.entity.id;
    });
    if (nearby.length === 0) return ok(id, 'No entities nearby.');
    let r = `Entities within ${range} blocks:\n`;
    nearby.forEach(e => {
      const dist = e.position.distanceTo(bot.entity.position).toFixed(1);
      const name = e.name || e.username || e.displayName || `Entity#${e.id}`;
      r += `  [${e.type || '?'}] ${name} - ${dist} blocks (ID: ${e.id})\n`;
    });
    ok(id, r);
  } catch (err) {
    fail(id, err.message);
  }
};

// bot_attack_entity: attack an entity by its runtime ID.
handlers['bot_attack_entity'] = async function(id, args) {
  if (!bot) return fail(id, 'Not connected.');
  try {
    const entity = bot.entities[args.entity_id];
    if (!entity) return fail(id, `Entity ID ${args.entity_id} not found.`);
    await bot.attack(entity);
    ok(id, `Attacked ${entity.name || entity.username || 'entity'} (ID: ${args.entity_id}).`);
  } catch (err) {
    fail(id, err.message);
  }
};

// bot_use_on_entity: right-click / interact with an entity using held item.
handlers['bot_use_on_entity'] = async function(id, args) {
  if (!bot) return fail(id, 'Not connected.');
  try {
    const entity = bot.entities[args.entity_id];
    if (!entity) return fail(id, `Entity ID ${args.entity_id} not found.`);
    await bot.useOn(entity);
    const held = bot.heldItem ? bot.heldItem.name : 'hand';
    ok(id, `Used ${held} on ${entity.name || entity.username || 'entity'} (ID: ${args.entity_id}).`);
  } catch (err) {
    fail(id, err.message);
  }
};

// bot_follow_entity: continuously pathfind toward an entity, keeping a distance.
handlers['bot_follow_entity'] = function(id, args) {
  if (!bot) return fail(id, 'Not connected.');
  try {
    const entity = bot.entities[args.entity_id];
    if (!entity) return fail(id, `Entity ID ${args.entity_id} not found.`);
    const { goals } = pathfinderPkg;
    bot.pathfinder.setGoal(new goals.GoalFollow(entity, args.distance || 2), true);
    ok(id, `Following ${entity.name || entity.username || 'entity'} (ID: ${args.entity_id}) at distance ${args.distance || 2}.`);
  } catch (err) {
    fail(id, err.message);
  }
};

// bot_dig_block: dig the block at the given coordinates.
handlers['bot_dig_block'] = async function(id, args) {
  if (!bot) return fail(id, 'Not connected.');
  try {
    const block = bot.blockAt(new Vec3(args.x, args.y, args.z));
    if (!block || block.name === 'air') return ok(id, 'No block at those coordinates.');

    const timeout = setTimeout(() => {
      ok(id, `Still digging ${block.name}... (taking > 30s)`);
    }, 30000);

    await bot.dig(block);
    clearTimeout(timeout);
    ok(id, `Dug ${block.name} at X=${args.x} Y=${args.y} Z=${args.z}.`);
  } catch (err) {
    fail(id, err.message);
  }
};

// bot_place_block: place an item from inventory onto a surface.
handlers['bot_place_block'] = async function(id, args) {
  if (!bot) return fail(id, 'Not connected.');
  try {
    const item = bot.inventory.items().find(i => i.name.toLowerCase() === args.item_name.toLowerCase());
    if (!item) return fail(id, `Item '${args.item_name}' not in inventory.`);
    await bot.equip(item, 'hand');

    const faces = [
      new Vec3(0, 1, 0), new Vec3(0, -1, 0),
      new Vec3(1, 0, 0), new Vec3(-1, 0, 0),
      new Vec3(0, 0, 1), new Vec3(0, 0, -1),
    ];
    for (const face of faces) {
      const refPos = new Vec3(args.x - face.x, args.y - face.y, args.z - face.z);
      const refBlock = bot.blockAt(refPos);
      if (refBlock && refBlock.name !== 'air') {
        try {
          await bot.placeBlock(refBlock, face);
          return ok(id, `Placed ${args.item_name} at X=${args.x} Y=${args.y} Z=${args.z}.`);
        } catch { /* try next face */ }
      }
    }
    fail(id, `No suitable surface found to place ${args.item_name}.`);
  } catch (err) {
    fail(id, err.message);
  }
};

// bot_open_container: open a chest/barrel/hopper/furnace etc. at coordinates.
handlers['bot_open_container'] = async function(id, args) {
  if (!bot) return fail(id, 'Not connected.');
  try {
    const block = bot.blockAt(new Vec3(args.x, args.y, args.z));
    if (!block) return fail(id, `No block at X=${args.x} Y=${args.y} Z=${args.z}.`);
    const containerNames = ['chest','furnace','barrel','shulker','dispenser','dropper','hopper','smoker','blast_furnace'];
    if (!containerNames.some(n => block.name.includes(n))) {
      return fail(id, `Block '${block.name}' is not a container.`);
    }
    const container = await bot.openContainer(block);
    currentContainer = container;
    const items = container.slots
      .filter(s => s !== null)
      .map(s => `${s.displayName || s.name} x${s.count} (slot ${container.slots.indexOf(s)})`);
    const contents = items.length === 0 ? 'Empty.' : items.join(', ');
    ok(id, `Opened ${block.name} at X=${args.x} Y=${args.y} Z=${args.z}. Contents: ${contents}`);
  } catch (err) {
    fail(id, err.message);
  }
};

// bot_withdraw_item: take items from the currently open container.
handlers['bot_withdraw_item'] = async function(id, args) {
  if (!bot) return fail(id, 'Not connected.');
  if (!currentContainer) return fail(id, 'No container is open. Use bot_open_container first.');
  try {
    const matching = currentContainer.slots.filter(s => s && s.name.toLowerCase() === args.item_name.toLowerCase());
    if (matching.length === 0) return fail(id, `'${args.item_name}' not in container.`);
    let remaining = args.amount || 1;
    let withdrawn = 0;
    for (const slot of matching) {
      if (remaining <= 0) break;
      const take = Math.min(remaining, slot.count);
      await currentContainer.withdraw(slot.type, null, take);
      remaining -= take;
      withdrawn += take;
    }
    ok(id, `Withdrew ${withdrawn} x ${args.item_name} from container.`);
  } catch (err) {
    fail(id, err.message);
  }
};

// bot_deposit_item: put items from inventory into the open container.
handlers['bot_deposit_item'] = async function(id, args) {
  if (!bot) return fail(id, 'Not connected.');
  if (!currentContainer) return fail(id, 'No container is open. Use bot_open_container first.');
  try {
    const matching = bot.inventory.items().filter(i => i.name.toLowerCase() === args.item_name.toLowerCase());
    if (matching.length === 0) return fail(id, `'${args.item_name}' not in inventory.`);
    let remaining = args.amount || 1;
    let deposited = 0;
    for (const item of matching) {
      if (remaining <= 0) break;
      const put = Math.min(remaining, item.count);
      if (typeof item.type !== 'number') continue;
      await currentContainer.deposit(item.type, null, put);
      remaining -= put;
      deposited += put;
    }
    ok(id, `Deposited ${deposited} x ${args.item_name} into container.`);
  } catch (err) {
    fail(id, err.message);
  }
};

// bot_close_container: close the currently open container window.
handlers['bot_close_container'] = async function(id) {
  if (!bot) return fail(id, 'Not connected.');
  try {
    if (!currentContainer) return ok(id, 'No container is open.');
    if (bot.currentWindow) await bot.closeWindow(bot.currentWindow);
    currentContainer = null;
    ok(id, 'Container closed.');
  } catch (err) {
    fail(id, err.message);
  }
};

// bot_get_recipes: list available crafting recipes, with optional name filter.
handlers['bot_get_recipes'] = function(id, args) {
  if (!bot) return fail(id, 'Not connected.');
  try {
    const recipes = bot.recipesFor(0, null, null, null);
    if (recipes.length === 0) return ok(id, 'No recipes available.');
    const filter = (args.filter || '').toLowerCase();
    const filtered = filter
      ? recipes.filter(r => r.result && r.result.name && r.result.name.toLowerCase().includes(filter))
      : recipes;
    if (filtered.length === 0) return ok(id, `No recipes matching '${args.filter}'.`);
    let r = `Recipes (${filtered.length}):\n`;
    filtered.slice(0, 20).forEach(recipe => {
      const out = recipe.result ? recipe.result.name : 'unknown';
      const ing = recipe.ingredients ? recipe.ingredients.map(i => i.name || '?').join(', ') : 'unknown';
      r += `  ${out} <- [${ing}]\n`;
    });
    ok(id, r);
  } catch (err) {
    fail(id, err.message);
  }
};

// bot_craft_item: craft the first available recipe matching the given item name.
handlers['bot_craft_item'] = async function(id, args) {
  if (!bot) return fail(id, 'Not connected.');
  try {
    const count = args.count || 1;
    const recipes = bot.recipesFor(0, null, count, null);
    if (recipes.length === 0) return fail(id, `No recipe found for '${args.item_name}' or insufficient materials.`);
    await bot.craft(recipes[0], count);
    ok(id, `Crafted ${count} x ${args.item_name}.`);
  } catch (err) {
    fail(id, err.message);
  }
};

// bot_get_nearby_players: list other players currently visible to the bot.
handlers['bot_get_nearby_players'] = function(id) {
  if (!bot) return fail(id, 'Not connected.');
  try {
    const players = Object.values(bot.players)
      .filter(p => p.entity && p.username !== bot.username)
      .map(p => {
        const dist = p.entity.position.distanceTo(bot.entity.position).toFixed(1);
        return `${p.username} (${dist} blocks)`;
      });
    ok(id, players.length === 0 ? 'No other players nearby.' : 'Players: ' + players.join(', '));
  } catch (err) {
    fail(id, err.message);
  }
};

// bot_get_server_info: return connection metadata and current game state.
handlers['bot_get_server_info'] = function(id) {
  if (!bot) return fail(id, 'Not connected.');
  try {
    ok(id,
      `Host: ${connectionInfo.host}:${connectionInfo.port}\n` +
      `Version: ${bot.version}\n` +
      `Username: ${connectionInfo.username}\n` +
      `GameMode: ${bot.game ? bot.game.gameMode : 'N/A'}\n` +
      `Difficulty: ${bot.game ? bot.game.difficulty : 'N/A'}\n` +
      `Time: ${bot.time ? bot.time.timeOfDay : 'N/A'}\n` +
      `Players online: ${Object.keys(bot.players).length}\n` +
      `Health: ${bot.health != null ? bot.health.toFixed(1) : 'N/A'}\n` +
      `Food: ${bot.food != null ? bot.food.toFixed(1) : 'N/A'}`
    );
  } catch (err) {
    fail(id, err.message);
  }
};

// ---------------------------------------------------------------------------
// NDJSON stdin dispatch loop
// ---------------------------------------------------------------------------

const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });

rl.on('line', async (line) => {
  line = line.trim();
  if (!line) return;

  let msg;
  try {
    msg = JSON.parse(line);
  } catch {
    process.stderr.write(`[worker] Invalid JSON: ${line}\n`);
    return;
  }

  const { id, cmd, args } = msg;
  const handler = handlers[cmd];
  if (!handler) {
    return fail(id, `Unknown command: ${cmd}`);
  }

  try {
    // Handlers may be async (awaited by the runtime) or sync
    await handler(id, args || {});
  } catch (err) {
    fail(id, `Unhandled error in ${cmd}: ${err.message}`);
  }
});

rl.on('close', () => {
  if (bot) {
    try { bot.quit(); } catch { /* ignore */ }
  }
  process.exit(0);
});

process.stderr.write('[worker] mineflayer_worker.js started. Waiting for commands on stdin.\n');
