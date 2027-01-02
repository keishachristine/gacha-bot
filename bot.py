import asyncio
import io
import json
import os
import random
import sqlite3
import time
import re
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from io import BytesIO
from contextlib import contextmanager
import aiohttp
import hashlib

_VS_CACHE_DIR = Path("cache/vs_imgs")
_VS_SMALL_DIR = Path("cache/vs_small")
_VS_TIMEOUT = aiohttp.ClientTimeout(total=20, connect=8)

try:
    from PIL import Image, ImageDraw
    HAS_PIL = True
except ImportError:
    HAS_PIL = False

_VS_IMG_CACHE: dict[str, bytes] = {}
_VS_MIN_SIDE = 760  # the VS picture is 1280x720, so bigger art only wastes RAM
_VS_SHRINK_LOCK = asyncio.Lock()  # shrink one image at a time (each is ~16 MB when opened)

import discord
from dotenv import load_dotenv
from discord.ext import commands
from battle import (
    DEFAULT_CRIT_DMG,
    DEFAULT_CRIT_RATE,
    ELEMENT_ORDER,
    ELEMENT_STRONG_VS,
    ELEMENT_WEAK_VS,
    BattleResult,
    TurnSnapshot,
    Unit,
    UnitSnapshot,
    normalize_element,
    run_battle,
)
from portrait_cards import (
    ELEMENT_COLORS as VS_ELEMENT_COLORS,
    load_character_card,
    load_element_frames as _load_element_frames,
    load_font as _load_vs_font,
    render_character_card,
)
from tower_system import (
    TOWER_COUNT,
    TOWER_CYCLE_DAYS,
    TOWER_DIFFICULTIES,
    TOWER_DIFFICULTY_ORDER,
    TOWER_TOTAL_CLEARS,
    build_tower_enemy_unit,
    bump_tower_cycle_offset,
    ensure_tower_rotation,
    get_season_clears,
    init_tower_tables,
    mark_tower_cleared,
    next_difficulty,
    normalize_difficulty,
    scale_tower_enemy_stats,
    tower_first_clear_reward,
    tower_replay_reward,
)
from quests import (
    init_quest_tables,
    track_quest,
    get_quest_snapshot,
    claim_period_rewards,
    reset_user_quests,
    format_quest_summary_line,
    build_quest_embed,
)
import raid_system as _raid_system
from raid_system import (
    RAID_AUTO_SPAWN_COUNT,
    RAID_AUTO_SPAWN_IN_LOOP,
    RAID_AUTO_SPAWN_INTERVAL_SEC,
    RAID_AUTO_SPAWN_MAX_OPEN,
    RAID_AUTO_TIER_WEIGHTS,
    RAID_COOLDOWN_SEC,
    RAID_DEFAULT_VISIBILITY,
    RAID_ENTRY_REGEN_SEC,
    RAID_LOBBIES_PER_PAGE,
    RAID_LOBBY_DURATION_SEC,
    RAID_MAX_ENTRIES,
    RAID_SPAWN_ADMIN_ONLY,
    RAID_SPAWN_COOLDOWN_SEC,
    RAID_TIERS,
    ACTIVE_RAID_MESSAGES,
    ACTIVE_RAID_ATTACKERS,
    LIVE_RAID_VIEWS,
    charge_party_raid_entries,
    build_raid_boss_unit as _build_raid_boss_unit,
    consume_raid_entry,
    expire_all_raids,
    expire_raid_if_needed,
    get_raid_attack_ts,
    get_raid_member_ids,
    get_user_active_raid_id,
    get_raid_status as _get_raid_status,
    init_raid_tables,
    pick_auto_raid_tier as _pick_auto_raid_tier,
    refund_raid_entry,
    set_raid_attack_cd,
    sync_raid_entries,
    is_raid_admin,
    get_raid_attackers,
    get_user_attacking_raid_id,
    release_raid_attacker,
    disable_old_raid_message,
    remember_raid_message,
    maybe_auto_spawn_raid,
    try_join_raid,
    grant_raid_char_drop,
    compute_raid_view_timeout,
    build_raid_embed,
    build_raid_lobbies_embed,
    RaidLobbiesView,
    raid_expiry_loop,
    execute_raid_attack,
    RaidInviteView,
    RaidView,
    raid_group,
    raid_spawn,
    raid_lobbies,
    raid_join,
    raid_set,
    raid_start,
    raid_attack_cmd,
    raid_invite,
    raid_kick,
    raid_leave,
    admin_resetraid,
    configure_raid_system,
    register_raid_admin_commands,
)
import guild_system as _guild_system
from guild_system import (
    GUILD_BASE_CAPACITY,
    GUILD_CREATE_COST,
    GUILD_CAPACITY_PER_LEVEL,
    GUILD_LEAVE_COOLDOWN_SEC,
    GUILD_INVITE_TTL_SEC,
    GUILD_NAME_MIN,
    GUILD_NAME_MAX,
    GUILD_TAG_MIN,
    GUILD_TAG_MAX,
    GUILD_DESC_MAX,
    GUILD_MOTD_MAX,
    GUILD_MAX_LOGS,
    GUILD_PAGE_SIZE,
    GUILD_JOIN_MODES,
    GUILD_DEFAULT_COLOR,
    GUILD_TAG_RE,
    GUILD_HEX_RE,
    GUILD_ROLE_RANK,
    GUILD_ROLE_LABEL,
    GUILD_MODE_LABEL,
    GUILD_LOG_LABEL,
    _GuildError,
    cleanup_user_guild_on_wipe,
    get_user_guild_tag,
    init_guild_tables,
)


def build_raid_boss_unit(
    game: dict,
    char: dict,
    tier_key: str,
    cur_hp: int | None = None,
) -> tuple[Unit, int]:
    return _build_raid_boss_unit(game, char, tier_key, cur_hp, ABILITIES)


def get_raid_status(raid_id: int) -> str | None:
    return _get_raid_status(raid_id, DB_PATH)


def pick_auto_raid_tier() -> str:
    return _pick_auto_raid_tier()


load_dotenv()

TOKEN = os.environ["DISCORD_TOKEN"]
PREFIX = ","
DB_PATH = "gacha.db"
GAMES_DIR = Path("games")
ABILITIES_PATH = Path("abilities.json")
FLOORS_PATH = Path("floors.json")
TOWERS_PATH = Path("towers.json")
DEFAULT_GAME = "global"
DEFAULT_BANNER_GAME = "honkai_star_rail"

# Live playback tuning (keep TURN_DELAY >= 1.2s to avoid Discord rate limits)
TURN_DELAY = 1.5
MAX_LIVE_FRAMES = 200
LIVE_VIEW_TIMEOUT = 300
VIEW_TIMEOUT = 180

# Economy & progression tuning
PULL_COST = 160
PULL10_COST = 1600
STARTER_JADES = 3200
DAILY_BASE_JADES = 640
DAILY_STREAK_STEP = 80
DAILY_MAX_STREAK_BONUS = 320  # Caps at 960 Jades/day on day 5+
DAILY_SHARDS = 3
MAX_PAID_REPLAYS = 5
SHARD_ITEM = "3★ Shard"

SUDDEN_DEATH_ROUND = 15
ASCENSION_CAPS = (20, 30, 40, 50, 60, 70, 80)
MAX_ASCENSION = len(ASCENSION_CAPS) - 1  # 6
MAX_LEVEL = ASCENSION_CAPS[-1]           # 80

# current_ascension: (shard_cost, jade_cost) to advance to the next stage
ASCENSION_COSTS = {
    0: (15, 300),     # Cap 20 -> 30
    1: (30, 600),     # Cap 30 -> 40
    2: (50, 1200),    # Cap 40 -> 50
    3: (75, 2000),    # Cap 50 -> 60
    4: (100, 3200),   # Cap 60 -> 70
    5: (130, 4800),   # Cap 70 -> 80
}
MAX_EIDOLON = 6
MAX_COPIES = MAX_EIDOLON + 1  # 7 copies = V6; 8th+ triggers overflow refund

OVERFLOW_REWARDS = {
    4: (160, 3),   # (jades, shards)
    5: (480, 10),
}

# ---------- Icons (replace with "<:name:id>" for custom server emojis) ----------
ICONS = {
    "jade": "💎",
    "shard": "🔹",
    "ticket": "🎫",
    "pull1": "🌠",
    "pull10": "✨",
    "star": "⭐",
    "wallet": "👛",
    "gift": "🎁",
    "streak": "🔥",
    "clock": "⏳",
    "hp": "❤️",
    "atk": "⚔️",
    "def": "🛡️",
    "spd": "💨",
    "energy": "⚡",
    "level": "⬆️",
    "skill": "🌀",
    "ult": "💥",
    "dmg": "🗡️",
    "heal": "💚",
    "ko": "💀",
    "field": "🌌",
    "trophy": "🏆",
    "defeat": "💔",
    "draw": "⚖️",
    "team": "👥",
    "solo": "🧍",
    "enemy": "👾",
    "floor": "🏰",
    "cleared": "✅",
    "pending": "☐",
    "replay": "🔁",
    "bag": "🎒",
    "box": "📦",
    "target": "🎯",
    "turn": "▶",
    "pause": "⏸️",
    "resume": "▶️",
    "skip": "⏭️",
    "next": "➡️",
    "switch": "🔄",
    "tower": "🗼",
    "map": "🗺️",
    "lock": "🔒",
    "unlock": "🔓",
}

ELEMENT_ICONS = {
    "Fire": "🔥",
    "Ice": "❄️",
    "Lightning": "🌩️",
    "Wind": "🍃",
    "Neutral": "✨",
    "Dark": "🌙",
    "Light": "☀️",
}

RARITY_COLORS = {
    3: 0x5B9BD5,  # Blue
    4: 0x9B59B6,  # Purple
    5: 0xF1C40F,  # Gold
}

ELEMENT_COLORS = {
    "Fire": 0xE74C3C,
    "Ice": 0x5DADE2,
    "Lightning": 0x9B59B6,
    "Wind": 0x2ECC71,
    "Neutral": 0xBDC3C7,
    "Dark": 0x5B5FC7,
    "Light": 0xF4D03F,
}


def el_icon(element: str) -> str:
    norm = normalize_element(element)
    return ELEMENT_ICONS.get(norm or element, "✦")


def el_btn_emoji(element: str):
    val = el_icon(element)
    if val.startswith("<") and val.endswith(">"):
        return discord.PartialEmoji.from_str(val)
    return val


def format_element_list(elements: list[str]) -> str:
    if not elements:
        return "*None*"
    return ", ".join(f"{el_icon(e)} **{e}**" for e in elements)


def btn_emoji(key: str):
    val = ICONS[key]
    if val.startswith("<") and val.endswith(">"):
        return discord.PartialEmoji.from_str(val)
    return val


# ---------- Data Loaders ----------
def _normalize_abilities_data(data: dict) -> dict:
    legacy_abilities = data.get("abilities")
    if isinstance(legacy_abilities, dict):
        return legacy_abilities

    abilities = {}
    for slot, section in (("skill", data.get("skills")), ("ultimate", data.get("ultimates"))):
        if not isinstance(section, dict):
            continue
        for ability_id, metadata in section.items():
            if not isinstance(metadata, dict):
                continue
            ability = dict(metadata)
            ability["slot"] = slot
            ability.setdefault("name", str(ability_id).replace("_", " ").title())
            abilities[str(ability_id)] = ability
    return abilities


def load_abilities() -> dict:
    if not ABILITIES_PATH.exists():
        return {}
    with open(ABILITIES_PATH, "r", encoding="utf-8") as f:
        return _normalize_abilities_data(json.load(f))


def _format_ability_description(ability: dict, variant: str | None = None) -> str:
    description = ability.get("description")
    if isinstance(description, str):
        return description
    variants = ability.get("descriptions")
    if isinstance(variants, dict):
        if variant is not None:
            variant_key = variant.strip().lower()
            if variant_key in {"atk", "def", "hp"}:
                label = f"{variant_key.upper()} scaling"
            else:
                label = f"{variant_key.replace('_', ' ').title()} mode"
            variant_description = variants.get(variant_key)
            if isinstance(variant_description, str):
                return f"**{label}:** {variant_description}"
            return f"No {label} description configured."
        return "\n".join(
            (
                f"**{stat.upper()} scaling:** {text}"
                if stat in {"atk", "def", "hp"}
                else f"**{stat.replace('_', ' ').title()} mode:** {text}"
            )
            for stat, text in variants.items()
            if isinstance(text, str)
        )
    return "No description yet."


def load_floors() -> list[dict]:
    if not FLOORS_PATH.exists():
        return []
    with open(FLOORS_PATH, "r", encoding="utf-8") as f:
        return json.load(f).get("floors", [])

DEFAULT_MAP_GAME = "hsr"
MAP_GAMES = {
    "hsr": {
        "name": "Honkai: Star Rail",
        "aliases": ("hsr", "star rail", "honkai: star rail", "honkai_star_rail"),
    },
    "wuwa": {
        "name": "Wuthering Waves",
        "aliases": ("wuwa", "ww", "wuthering waves", "wuthering_waves"),
    },
}

MAPS_BY_GAME = {
    "hsr": [
        {
            "id": "herta_space_station",
            "name": "Herta Space Station",
            "emoji": "🛸",
            "color": 0x3498DB,
            "desc": "A space research station belonging to Herta.",
        },
        {
            "id": "jarilo_vi",
            "name": "Jarilo-VI",
            "emoji": "❄️",
            "color": 0x5DADE2,
            "desc": "A frozen ice planet housing the city of Belobog.",
        },
        {
            "id": "xianzhou_luofu",
            "name": "The Xianzhou Luofu",
            "emoji": "🐉",
            "color": 0x2ECC71,
            "desc": "A massive Silkpunk flagship of the Xianzhou Alliance.",
        },
        {
            "id": "penacony",
            "name": "Penacony",
            "emoji": "🎭",
            "color": 0xF1C40F,
            "desc": "The Planet of Festivities hidden within a vast dreamscape.",
        },
        {
            "id": "amphoreus",
            "name": "Amphoreus",
            "emoji": "🏛️",
            "color": 0xE67E22,
            "desc": "The eternal land of the Chrysos Heirs and Titans.",
        },
        {
            "id": "planarcadia",
            "name": "Planarcadia",
            "emoji": "🎡",
            "color": 0x9B59B6,
            "desc": "A fantasy world filled with riddles and mysteries.",
        },
        {
            "id": "astropolis",
            "name": "Astropolis",
            "emoji": "🌆",
            "color": 0xE74C3C,
            "desc": "A star metropolis at the frontier of exploration.",
        },
    ],
    "wuwa": [
        {
            "id": "huanglong",
            "name": "Huanglong",
            "emoji": "🐉",
            "color": 0x2ECC71,
            "desc": "The Huanglong region of Solaris-3.",
        },
        {
            "id": "rinascita",
            "name": "Rinascita",
            "emoji": "🎭",
            "color": 0x9B59B6,
            "desc": "A nation of city-states, masked festivals, and ancient legends.",
        },
    ],
}


def resolve_map_game(query: str) -> str | None:
    q = query.strip().lower()
    for world_id, world in MAP_GAMES.items():
        if q == world_id or q == world["name"].lower() or q in world["aliases"]:
            return world_id
    return None


def get_maps_for_game(world_id: str) -> list[dict]:
    return MAPS_BY_GAME.get(world_id, [])


def get_floor_game_id(floor: dict) -> str:
    raw = str(floor.get("game_id") or DEFAULT_MAP_GAME).strip().lower()
    return resolve_map_game(raw) or raw


def get_floor_map_id(floor: dict, world_id: str = DEFAULT_MAP_GAME) -> str:
    maps = get_maps_for_game(world_id)
    if not maps:
        return ""
    raw = str(floor.get("map") or maps[0]["id"]).strip().lower()
    return raw if any(m["id"] == raw for m in maps) else maps[0]["id"]


def get_floors_for_game(world_id: str) -> list[dict]:
    return sorted(
        (f for f in FLOORS if get_floor_game_id(f) == world_id),
        key=lambda f: f["floor"],
    )


def get_map_by_id(map_id: str, world_id: str) -> dict | None:
    return next(
        (m for m in get_maps_for_game(world_id) if m["id"] == map_id),
        None,
    )


def get_floors_for_map(map_id: str, world_id: str = DEFAULT_MAP_GAME) -> list[dict]:
    return sorted(
        (
            f for f in get_floors_for_game(world_id)
            if get_floor_map_id(f, world_id) == map_id
        ),
        key=lambda f: f["floor"],
    )


def find_map(query: str, world_id: str = DEFAULT_MAP_GAME) -> dict | None:
    q = query.strip().lower()
    if not q:
        return None
    maps = get_maps_for_game(world_id)
    for m in maps:
        if m["id"] == q or m["name"].lower() == q:
            return m
    for m in maps:
        if q in m["name"].lower() or q in m["id"]:
            return m
    return None


def check_map_unlocked(
    map_id: str,
    cleared_floors: set[int],
    world_id: str = DEFAULT_MAP_GAME,
) -> tuple[bool, str]:
    maps = get_maps_for_game(world_id)
    idx = next((i for i, m in enumerate(maps) if m["id"] == map_id), None)
    if idx is None:
        return False, "Map not found."
    if idx == 0:
        return True, ""

    prev_map = maps[idx - 1]
    prev_floors = get_floors_for_map(prev_map["id"], world_id)
    if not prev_floors:
        return False, f"Locked — floors in **{prev_map['name']}** are not available yet."

    if all(f["floor"] in cleared_floors for f in prev_floors):
        return True, ""
    return False, f"Clear all floors in **{prev_map['name']}** first."


def check_floor_unlocked(
    floor_num: int,
    map_id: str,
    cleared_floors: set[int],
    world_id: str = DEFAULT_MAP_GAME,
) -> tuple[bool, str]:
    map_floors = get_floors_for_map(map_id, world_id)
    floor_idx = next(
        (idx for idx, floor in enumerate(map_floors) if floor["floor"] == floor_num),
        None,
    )
    if floor_idx is None:
        return False, f"Floor {floor_num} is not in this map."
    if floor_num in cleared_floors:
        return True, ""

    for previous_floor in map_floors[:floor_idx]:
        if previous_floor["floor"] not in cleared_floors:
            return False, f"Locked — clear Floor {previous_floor['floor']} first."
    return True, ""


def load_towers() -> list[dict]:
    if not TOWERS_PATH.exists():
        return []
    with open(TOWERS_PATH, "r", encoding="utf-8") as f:
        return json.load(f).get("towers", [])

def load_games() -> dict:
    GAMES_DIR.mkdir(exist_ok=True)
    collection_file = GAMES_DIR / "global.json"
    if not collection_file.exists():
        return {}
    with open(collection_file, "r", encoding="utf-8") as f:
        data = json.load(f)
    if data.get("id") != DEFAULT_GAME:
        raise ValueError(
            f"{collection_file} must define the shared collection id `{DEFAULT_GAME}`."
        )
    return {DEFAULT_GAME: data}


ABILITIES = load_abilities()
FLOORS = load_floors()
TOWERS = load_towers()
GAMES = load_games()


# ---------- Time & Stat Scaling Helpers ----------
def utc_today_str() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def utc_yesterday_str() -> str:
    return (datetime.now(timezone.utc).date() - timedelta(days=1)).isoformat()


def time_until_utc_reset() -> str:
    now = datetime.now(timezone.utc)
    next_reset = datetime(now.year, now.month, now.day, tzinfo=timezone.utc) + timedelta(days=1)
    secs = max(0, int((next_reset - now).total_seconds()))
    hrs, rem = divmod(secs, 3600)
    mins = rem // 60
    return f"{hrs}h {mins}m"

def next_utc_reset_ts() -> int:
    now = datetime.now(timezone.utc)
    next_reset = datetime(now.year, now.month, now.day, tzinfo=timezone.utc) + timedelta(days=1)
    return int(next_reset.timestamp())


def format_duration(seconds: float | int) -> str:
    secs = max(0, int(seconds))
    hrs, rem = divmod(secs, 3600)
    mins, s = divmod(rem, 60)
    if hrs > 0:
        return f"{hrs}h {mins}m" if mins > 0 else f"{hrs}h"
    if mins > 0:
        return f"{mins}m {s}s" if s > 0 else f"{mins}m"
    return f"{s}s"

def min_ascension_for_level(level: int) -> int:
    for idx, cap in enumerate(ASCENSION_CAPS):
        if level <= cap:
            return idx
    return MAX_ASCENSION


def level_cap_for_ascension(ascension: int) -> int:
    idx = max(0, min(MAX_ASCENSION, int(ascension)))
    return ASCENSION_CAPS[idx]


def shard_cost_for_next_level(level: int) -> int:
    lv = int(level)
    if lv < 20:
        return max(1, lv)
    return 20 + (lv - 20) // 3

def floor_first_clear_reward(floor_num: int) -> tuple[int, int]:
    return 160 + floor_num * 80, floor_num


def floor_replay_reward(floor_num: int) -> tuple[int, int]:
    return 10 + floor_num * 5, 1

EIDOLON_CURVES = {
    4: {
        # (stat_pct, spd, crit_rate, crit_dmg, dmg_bonus, def_ignore, start_en, dr, open_shield, revive)
        0: (0.00, 0, 0.00, 0.00, 0.00, 0.00, 0,  0.00, 0.00, False),
        1: (0.04, 0, 0.00, 0.00, 0.00, 0.00, 15, 0.00, 0.00, False),
        2: (0.08, 1, 0.05, 0.00, 0.00, 0.00, 15, 0.00, 0.00, False),
        3: (0.12, 1, 0.05, 0.00, 0.05, 0.00, 15, 0.00, 0.00, False),
        4: (0.16, 2, 0.05, 0.10, 0.05, 0.00, 15, 0.00, 0.00, False),
        5: (0.20, 2, 0.05, 0.10, 0.08, 0.00, 15, 0.00, 0.00, False),
        6: (0.24, 3, 0.08, 0.15, 0.10, 0.00, 25, 0.05, 0.00, False),
    },
    5: {
        0: (0.00, 0, 0.00, 0.00, 0.00, 0.00, 0,  0.00, 0.00, False),
        1: (0.05, 0, 0.08, 0.15, 0.00, 0.00, 20, 0.00, 0.00, False),
        2: (0.10, 2, 0.08, 0.15, 0.00, 0.10, 20, 0.00, 0.00, False),
        3: (0.15, 2, 0.08, 0.15, 0.06, 0.10, 20, 0.00, 0.00, False),
        4: (0.20, 3, 0.12, 0.20, 0.06, 0.10, 20, 0.06, 0.15, False),
        5: (0.25, 3, 0.12, 0.20, 0.12, 0.10, 20, 0.06, 0.15, False),
        6: (0.30, 4, 0.15, 0.30, 0.15, 0.18, 40, 0.10, 0.15, True),
    },
}


def get_eidolon_bonus(char: dict, eidolon: int) -> dict:
    r = 5 if int(char.get("rarity", 4)) >= 5 else 4
    e = max(0, min(MAX_EIDOLON, int(eidolon)))
    stat_pct, spd, cr, cd, dmg_b, def_ign, start_en, dr, shd, rev = EIDOLON_CURVES[r][e]
    return {
        "stat_pct": stat_pct,
        "spd": spd,
        "crit_rate": cr,
        "crit_dmg": cd,
        "dmg_bonus": dmg_b,
        "def_ignore": def_ign,
        "start_energy": start_en,
        "dmg_reduction": dr,
        "open_shield_pct": shd,
        "revive": rev,
    }

def format_eidolon_bonuses(eb: dict, prev: dict | None = None) -> str:
    def _pct_delta(key: str) -> int:
        return round((eb[key] - (prev[key] if prev else 0.0)) * 100)

    def _num_delta(key: str) -> int:
        return int(eb[key] - (prev[key] if prev else 0))

    parts = []
    if (v := _pct_delta("stat_pct")) > 0:
        parts.append(f"HP/ATK/DEF `+{v}%`")
    if (v := _num_delta("spd")) > 0:
        parts.append(f"SPD `+{v}`")
    if (v := _pct_delta("crit_rate")) > 0:
        parts.append(f"CRIT Rate `+{v}%`")
    if (v := _pct_delta("crit_dmg")) > 0:
        parts.append(f"CRIT DMG `+{v}%`")
    if (v := _pct_delta("dmg_bonus")) > 0:
        parts.append(f"DMG Bonus `+{v}%`")
    if (v := _pct_delta("def_ignore")) > 0:
        parts.append(f"DEF Ignore `+{v}%`")
    if (v := _num_delta("start_energy")) > 0:
        parts.append(f"Start EN `+{v}`")
    if (v := _pct_delta("dmg_reduction")) > 0:
        parts.append(f"DMG Reduction `+{v}%`")
    if _pct_delta("open_shield_pct") > 0:
        parts.append(f"Start Shield `{round(eb['open_shield_pct'] * 100)}% HP`")
    if eb["revive"] and not (prev and prev["revive"]):
        parts.append("Revive `1× (1 HP)`")

    return " • ".join(parts) if parts else "None"

def compute_stats(
    char: dict,
    copies: int = 1,
    level: int = 1,
    ascension: int | None = None,
) -> dict:
    level = max(1, min(MAX_LEVEL, int(level)))
    min_asc = min_ascension_for_level(level)
    if ascension is None:
        asc = min_asc
    else:
        asc = max(min_asc, min(MAX_ASCENSION, int(ascension)))
    eidolon = min(max(0, int(copies) - 1), MAX_EIDOLON)

    if level <= 20:
        lvl_mult = 1.0 + 0.05 * (level - 1)
    else:
        lvl_mult = 1.95 + 0.015 * (level - 20)

    asc_mult = lvl_mult + 0.03 * asc
    eb = get_eidolon_bonus(char, eidolon)
    eid_mult = 1.0 + eb["stat_pct"]
    total_mult = asc_mult * eid_mult
    spd_bonus = (min(level, 20) - 1) // 4 + max(0, level - 20) // 10 + eb["spd"]

    return {
        "hp": round(int(char["hp"]) * total_mult),
        "atk": round(int(char["atk"]) * total_mult),
        "def": round(int(char["def"]) * total_mult),
        "spd": int(char["spd"]) + spd_bonus,
        "eidolon": eidolon,
        "level": level,
        "ascension": asc,
        "level_cap": level_cap_for_ascension(asc),
        "eidolon_bonus": eb,
    }

def find_char(game: dict, query: str) -> dict | None:
    q = query.strip().lower()
    if not q:
        return None
    chars = game.get("characters", [])
    exact = next((c for c in chars if c["name"].lower() == q or c["id"].lower() == q), None)
    if exact:
        return exact
    return next((c for c in chars if q in c["name"].lower()), None)


def disable_all_buttons(view: discord.ui.View) -> None:
    for item in view.children:
        if isinstance(item, discord.ui.Button):
            item.disabled = True


async def safe_edit_view(message: discord.Message | None, view: discord.ui.View) -> None:
    if message is None:
        return
    try:
        await message.edit(view=view)
    except (discord.NotFound, discord.HTTPException):
        pass


def init_db():
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS pity (
                user_id INTEGER,
                game TEXT,
                pity_5 INTEGER DEFAULT 0,
                pity_4 INTEGER DEFAULT 0,
                guaranteed_5 INTEGER DEFAULT 0,
                PRIMARY KEY (user_id, game)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS inventory (
                user_id INTEGER,
                game TEXT,
                char_id TEXT,
                copies INTEGER DEFAULT 1,
                level INTEGER DEFAULT 1,
                ascension INTEGER DEFAULT 0,
                PRIMARY KEY (user_id, game, char_id)
            )
        """)
        inv_cols = [r[1] for r in conn.execute("PRAGMA table_info(inventory)").fetchall()]
        if "level" not in inv_cols:
            conn.execute("ALTER TABLE inventory ADD COLUMN level INTEGER DEFAULT 1")
        if "ascension" not in inv_cols:
            conn.execute("ALTER TABLE inventory ADD COLUMN ascension INTEGER DEFAULT 0")

        conn.execute("""
            CREATE TABLE IF NOT EXISTS item_inventory (
                user_id INTEGER,
                game TEXT,
                item_name TEXT,
                qty INTEGER DEFAULT 0,
                PRIMARY KEY (user_id, game, item_name)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS teams (
                user_id INTEGER,
                game TEXT,
                slot INTEGER,
                char_id TEXT,
                PRIMARY KEY (user_id, game, slot)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS progress (
                user_id INTEGER,
                game TEXT,
                highest_floor INTEGER DEFAULT 0,
                PRIMARY KEY (user_id, game)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS cleared_floors (
                user_id INTEGER,
                game TEXT,
                floor_num INTEGER,
                PRIMARY KEY (user_id, game, floor_num)
            )
        """)
        legacy_progress = conn.execute(
            "SELECT user_id, highest_floor FROM progress WHERE game=?",
            (DEFAULT_GAME,),
        ).fetchall()
        for user_id, highest_floor in legacy_progress:
            row = conn.execute(
                "SELECT highest_floor FROM progress WHERE user_id=? AND game=?",
                (user_id, DEFAULT_MAP_GAME),
            ).fetchone()
            best_floor = max(highest_floor, row[0] if row else 0)
            conn.execute(
                "INSERT OR REPLACE INTO progress (user_id, game, highest_floor) VALUES (?, ?, ?)",
                (user_id, DEFAULT_MAP_GAME, best_floor),
            )
        conn.execute(
            """
            INSERT OR IGNORE INTO cleared_floors (user_id, game, floor_num)
            SELECT user_id, ?, floor_num FROM cleared_floors WHERE game=?
            """,
            (DEFAULT_MAP_GAME, DEFAULT_GAME),
        )
        conn.execute("DELETE FROM progress WHERE game=?", (DEFAULT_GAME,))
        conn.execute("DELETE FROM cleared_floors WHERE game=?", (DEFAULT_GAME,))
        conn.execute("""
            CREATE TABLE IF NOT EXISTS economy (
                user_id INTEGER,
                game TEXT,
                jades INTEGER DEFAULT 0,
                last_daily TEXT,
                streak INTEGER DEFAULT 0,
                replay_date TEXT,
                replays_today INTEGER DEFAULT 0,
                PRIMARY KEY (user_id, game)
            )
        """)
        econ_cols = [r[1] for r in conn.execute("PRAGMA table_info(economy)").fetchall()]
        if "tower_replay_date" not in econ_cols:
            conn.execute("ALTER TABLE economy ADD COLUMN tower_replay_date TEXT")
        if "tower_replays_today" not in econ_cols:
            conn.execute("ALTER TABLE economy ADD COLUMN tower_replays_today INTEGER DEFAULT 0")

        conn.execute("""
            CREATE TABLE IF NOT EXISTS raid_spawn_cd (
                user_id INTEGER PRIMARY KEY,
                last_spawn_ts REAL DEFAULT 0
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS raid_entries (
                user_id INTEGER PRIMARY KEY,
                entries INTEGER DEFAULT 5,
                last_regen_ts REAL DEFAULT 0
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS raid_attack_cd (
                user_id INTEGER PRIMARY KEY,
                last_attack_ts REAL DEFAULT 0,
                raid_id INTEGER,
                channel_id INTEGER,
                reminder_sent INTEGER NOT NULL DEFAULT 1
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS user_favorites (
                user_id INTEGER,
                game TEXT,
                char_id TEXT,
                PRIMARY KEY (user_id, game)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS tower_progress (
                user_id INTEGER,
                game TEXT,
                highest_tower INTEGER DEFAULT 0,
                PRIMARY KEY (user_id, game)
            )
        """)
        cols = {row[1] for row in conn.execute("PRAGMA table_info(tower_progress)").fetchall()}
        if "highest_diff" not in cols:
            conn.execute("ALTER TABLE tower_progress ADD COLUMN highest_diff TEXT DEFAULT 'easy'")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS cleared_towers (
                user_id INTEGER,
                game TEXT,
                tower_num INTEGER,
                PRIMARY KEY (user_id, game, tower_num)
            )
        """)
        init_raid_tables(conn)
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS banner_pity (
                user_id INTEGER NOT NULL,
                game TEXT NOT NULL,
                pity_group TEXT NOT NULL,
                pity_5 INTEGER NOT NULL DEFAULT 0,
                pity_4 INTEGER NOT NULL DEFAULT 0,
                guaranteed_5 INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (user_id, game, pity_group)
            )
        """)
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS active_banners (
                user_id INTEGER NOT NULL,
                game TEXT NOT NULL,
                banner_id TEXT NOT NULL,
                PRIMARY KEY (user_id, game)
            )
        """)
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS banner_rotations (
                game TEXT NOT NULL,
                banner_id TEXT NOT NULL,
                phase_start TEXT NOT NULL,
                featured_ids TEXT NOT NULL,
                PRIMARY KEY (game, banner_id)
            )
        """)
        init_quest_tables(conn)
        init_tower_tables(conn)
        init_guild_tables(conn)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS started_users (
                user_id INTEGER NOT NULL,
                game TEXT NOT NULL,
                started_at TEXT NOT NULL,
                PRIMARY KEY (user_id, game)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS bot_meta (
                key TEXT PRIMARY KEY,
                value TEXT
            )
        """)
        migrated = conn.execute(
            "SELECT value FROM bot_meta WHERE key='started_users_migrated'"
        ).fetchone()
        if not migrated:
            now_iso = datetime.now(timezone.utc).isoformat()
            conn.execute(
                """
                INSERT OR IGNORE INTO started_users (user_id, game, started_at)
                SELECT user_id, game, ? FROM economy
                UNION
                SELECT user_id, game, ? FROM inventory
                """,
                (now_iso, now_iso),
            )
            conn.execute(
                "INSERT OR REPLACE INTO bot_meta (key, value) VALUES ('started_users_migrated', '1')"
            )
        if not conn.execute(
            "SELECT 1 FROM bot_meta WHERE key = 'shared_collection_migrated'"
        ).fetchone():
            tables = conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
            for (table_name,) in tables:
                columns = {
                    row[1] for row in conn.execute(f'PRAGMA table_info("{table_name}")')
                }
                for column_name in ("game", "game_id"):
                    if column_name in columns:
                        conn.execute(
                            f'UPDATE "{table_name}" SET "{column_name}" = ? WHERE "{column_name}" = ?',
                            (DEFAULT_GAME, "hsr"),
                        )

            old_offset = conn.execute(
                "SELECT value FROM bot_meta WHERE key = 'tower_cycle_offset:hsr'"
            ).fetchone()
            new_offset = conn.execute(
                "SELECT value FROM bot_meta WHERE key = 'tower_cycle_offset:global'"
            ).fetchone()
            if old_offset:
                if new_offset:
                    offset = max(int(old_offset[0]), int(new_offset[0]))
                    conn.execute(
                        "UPDATE bot_meta SET value = ? WHERE key = 'tower_cycle_offset:global'",
                        (str(offset),),
                    )
                    conn.execute(
                        "DELETE FROM bot_meta WHERE key = 'tower_cycle_offset:hsr'"
                    )
                else:
                    conn.execute(
                        "UPDATE bot_meta SET key = 'tower_cycle_offset:global' "
                        "WHERE key = 'tower_cycle_offset:hsr'"
                    )
            conn.execute(
                "INSERT INTO bot_meta (key, value) VALUES ('shared_collection_migrated', '1')"
            )
        conn.execute("""
            CREATE TABLE IF NOT EXISTS redeem_codes (
                code TEXT PRIMARY KEY COLLATE NOCASE,
                message TEXT NOT NULL,
                jades INTEGER NOT NULL DEFAULT 0,
                shards INTEGER NOT NULL DEFAULT 0,
                created_by INTEGER NOT NULL,
                created_at INTEGER NOT NULL,
                expires_at INTEGER,
                max_claims INTEGER NOT NULL DEFAULT 0,
                claimed_count INTEGER NOT NULL DEFAULT 0
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS redeem_claims (
                code TEXT NOT NULL COLLATE NOCASE,
                user_id INTEGER NOT NULL,
                claimed_at INTEGER NOT NULL,
                PRIMARY KEY (code, user_id)
            )
        """)

START_EXEMPT_COMMANDS = {"start"}  # hapus "help" kalau mau benar-benar cuma ,start


class NotStartedError(commands.CheckFailure):
    pass

def has_started(conn: sqlite3.Connection, user_id: int, game_id: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM started_users WHERE user_id=? AND game=?",
        (user_id, game_id),
    ).fetchone()
    return row is not None


def register_user(conn: sqlite3.Connection, user_id: int, game_id: str) -> tuple[bool, int]:
    """Return (is_new_registration, current_jades)."""
    now_iso = datetime.now(timezone.utc).isoformat()
    cur = conn.execute(
        "INSERT OR IGNORE INTO started_users (user_id, game, started_at) VALUES (?, ?, ?)",
        (user_id, game_id, now_iso),
    )
    if cur.rowcount == 0:
        return False, get_jades(conn, user_id, game_id)

    new_bal = add_jades(conn, user_id, game_id, STARTER_JADES)
    return True, new_bal


def ensure_economy(conn, user_id: int, game_id: str) -> tuple[int, str | None, int, str | None, int]:
    row = conn.execute(
        """
        SELECT jades, last_daily, streak, replay_date, replays_today
        FROM economy WHERE user_id=? AND game=?
        """,
        (user_id, game_id),
    ).fetchone()
    if row is None:
        conn.execute(
            """
            INSERT INTO economy (user_id, game, jades, last_daily, streak, replay_date, replays_today)
            VALUES (?, ?, 0, NULL, 0, NULL, 0)
            """,
            (user_id, game_id),
        )
        return 0, None, 0, None, 0
    return row


def get_jades(conn, user_id: int, game_id: str) -> int:
    return ensure_economy(conn, user_id, game_id)[0]


def add_jades(conn, user_id: int, game_id: str, delta: int) -> int:
    cur = get_jades(conn, user_id, game_id)
    new_bal = max(0, cur + delta)
    conn.execute(
        "UPDATE economy SET jades=? WHERE user_id=? AND game=?",
        (new_bal, user_id, game_id),
    )
    return new_bal


def get_pity(conn, user_id: int, game_id: str) -> tuple[int, int, int]:
    row = conn.execute(
        "SELECT pity_5, pity_4, guaranteed_5 FROM pity WHERE user_id=? AND game=?",
        (user_id, game_id),
    ).fetchone()
    if row is None:
        conn.execute(
            "INSERT INTO pity (user_id, game, pity_5, pity_4, guaranteed_5) VALUES (?, ?, 0, 0, 0)",
            (user_id, game_id),
        )
        return 0, 0, 0
    return row


def add_character(conn, user_id: int, game_id: str, char_id: str) -> int:
    row = conn.execute(
        "SELECT copies FROM inventory WHERE user_id=? AND game=? AND char_id=?",
        (user_id, game_id, char_id),
    ).fetchone()
    if row is None:
        conn.execute(
            "INSERT INTO inventory (user_id, game, char_id, copies, level) VALUES (?, ?, ?, 1, 1)",
            (user_id, game_id, char_id),
        )
        return 1
    new_copies = row[0] + 1
    conn.execute(
        "UPDATE inventory SET copies=? WHERE user_id=? AND game=? AND char_id=?",
        (new_copies, user_id, game_id, char_id),
    )
    return new_copies


def add_item(conn, user_id: int, game_id: str, item_name: str, qty: int = 1) -> int:
    row = conn.execute(
        "SELECT qty FROM item_inventory WHERE user_id=? AND game=? AND item_name=?",
        (user_id, game_id, item_name),
    ).fetchone()
    if row is None:
        conn.execute(
            "INSERT INTO item_inventory (user_id, game, item_name, qty) VALUES (?, ?, ?, ?)",
            (user_id, game_id, item_name, qty),
        )
        return qty
    new_qty = row[0] + qty
    conn.execute(
        "UPDATE item_inventory SET qty=? WHERE user_id=? AND game=? AND item_name=?",
        (new_qty, user_id, game_id, item_name),
    )
    return new_qty


REDEEM_CODE_RE = re.compile(r"^[A-Z0-9_-]{3,32}$")


class _RedeemError(Exception):
    pass


def redeem_code(
    conn: sqlite3.Connection,
    user_id: int,
    code: str,
    now: int | None = None,
) -> dict[str, int | str | None]:
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    now_ts = int(time.time()) if now is None else int(now)
    if not conn.execute(
        "SELECT 1 FROM started_users WHERE user_id = ? LIMIT 1",
        (user_id,),
    ).fetchone():
        raise _RedeemError(f"Register first with `{PREFIX}start` before redeeming a code.")

    row = conn.execute(
        """
        SELECT message, jades, shards, expires_at, max_claims, claimed_count
        FROM redeem_codes WHERE code = ? COLLATE NOCASE
        """,
        (code.strip().upper(),),
    ).fetchone()
    if not row:
        raise _RedeemError("That redeem code doesn't exist.")
    message, jades, shards, expires_at, max_claims, claimed_count = row
    if expires_at is not None and int(expires_at) <= now_ts:
        raise _RedeemError("That redeem code has expired.")
    if int(max_claims) > 0 and int(claimed_count) >= int(max_claims):
        raise _RedeemError("That redeem code has reached its total claim limit.")
    if conn.execute(
        "SELECT 1 FROM redeem_claims WHERE code = ? COLLATE NOCASE AND user_id = ?",
        (code.strip().upper(), user_id),
    ).fetchone():
        raise _RedeemError("You have already redeemed that code.")

    game = resolve_game(DEFAULT_GAME)
    if not game:
        raise _RedeemError("The default game is unavailable. Please try again later.")
    ensure_economy(conn, user_id, game["id"])
    if int(jades) > 0:
        add_jades(conn, user_id, game["id"], int(jades))
    if int(shards) > 0:
        add_item(conn, user_id, game["id"], SHARD_ITEM, int(shards))
    conn.execute(
        "INSERT INTO redeem_claims (code, user_id, claimed_at) VALUES (?, ?, ?)",
        (code.strip().upper(), user_id, now_ts),
    )
    conn.execute(
        "UPDATE redeem_codes SET claimed_count = claimed_count + 1 WHERE code = ? COLLATE NOCASE",
        (code.strip().upper(),),
    )
    return {
        "message": message,
        "jades": int(jades),
        "shards": int(shards),
    }


def get_total_shards(conn, user_id: int, game_id: str) -> int:
    row = conn.execute(
        "SELECT COALESCE(SUM(qty), 0) FROM item_inventory WHERE user_id=? AND game=? AND qty > 0",
        (user_id, game_id),
    ).fetchone()
    return row[0] if row else 0


def spend_shards(conn, user_id: int, game_id: str, amount: int) -> bool:
    if amount <= 0:
        return True
    rows = conn.execute(
        "SELECT item_name, qty FROM item_inventory WHERE user_id=? AND game=? AND qty > 0",
        (user_id, game_id),
    ).fetchall()
    if sum(qty for _, qty in rows) < amount:
        return False

    rows.sort(key=lambda r: (0 if r[0] == SHARD_ITEM else 1, r[0]))
    remaining = amount
    for item_name, qty in rows:
        if remaining <= 0:
            break
        take = min(qty, remaining)
        new_qty = qty - take
        if new_qty <= 0:
            conn.execute(
                "DELETE FROM item_inventory WHERE user_id=? AND game=? AND item_name=?",
                (user_id, game_id, item_name),
            )
        else:
            conn.execute(
                "UPDATE item_inventory SET qty=? WHERE user_id=? AND game=? AND item_name=?",
                (new_qty, user_id, game_id, item_name),
            )
        remaining -= take
    return True


def get_team_rows(conn, user_id: int, game_id: str) -> list[tuple[int, str]]:
    return conn.execute(
        "SELECT slot, char_id FROM teams WHERE user_id=? AND game=? ORDER BY slot ASC",
        (user_id, game_id),
    ).fetchall()


def get_cleared_floors(conn, user_id: int, game_id: str) -> set[int]:
    rows = conn.execute(
        "SELECT floor_num FROM cleared_floors WHERE user_id=? AND game=?",
        (user_id, game_id),
    ).fetchall()
    return {r[0] for r in rows}

def get_cleared_towers(conn, user_id: int, game_id: str) -> set[int]:
    rows = conn.execute(
        "SELECT tower_num FROM cleared_towers WHERE user_id=? AND game=?",
        (user_id, game_id),
    ).fetchall()
    return {r[0] for r in rows}

def get_replay_usage(conn, user_id: int, game_id: str, kind: str = "floor") -> int:
    ensure_economy(conn, user_id, game_id)
    today = utc_today_str()
    if kind == "tower":
        row = conn.execute(
            "SELECT tower_replay_date, COALESCE(tower_replays_today, 0) FROM economy WHERE user_id=? AND game=?",
            (user_id, game_id),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT replay_date, COALESCE(replays_today, 0) FROM economy WHERE user_id=? AND game=?",
            (user_id, game_id),
        ).fetchone()
    if not row or row[0] != today:
        return 0
    return row[1]


def increment_replay_usage(conn, user_id: int, game_id: str, kind: str = "floor") -> int:
    used = get_replay_usage(conn, user_id, game_id, kind) + 1
    today = utc_today_str()
    if kind == "tower":
        conn.execute(
            "UPDATE economy SET tower_replay_date=?, tower_replays_today=? WHERE user_id=? AND game=?",
            (today, used, user_id, game_id),
        )
    else:
        conn.execute(
            "UPDATE economy SET replay_date=?, replays_today=? WHERE user_id=? AND game=?",
            (today, used, user_id, game_id),
        )
    return used

# ---------- Helpers ----------
@contextmanager
def connect_db():
    conn = sqlite3.connect(DB_PATH, timeout=10.0)
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def _parse_color(raw, default: int = 0x9B59B6) -> int:
    if isinstance(raw, int):
        return max(0, min(0xFFFFFF, raw))
    if isinstance(raw, str):
        s = raw.strip().lstrip("#")
        if s.lower().startswith("0x"):
            s = s[2:]
        try:
            return max(0, min(0xFFFFFF, int(s, 16)))
        except ValueError:
            return default
    return default


def _clip_lines(lines: list[str], limit: int = 1024, empty: str = "None") -> str:
    if not lines:
        return empty
    out: list[str] = []
    used = 0
    total = len(lines)
    for idx, line in enumerate(lines):
        sep = 1 if out else 0
        rem = total - idx - 1
        reserve = len(f"\n… (+{rem} more)") if rem > 0 else 0
        if used + sep + len(line) + reserve > limit:
            if not out:
                return _short_text(line, limit)
            out.append(f"… (+{total - idx} more)")
            break
        out.append(line)
        used += sep + len(line)
    return "\n".join(out)[:limit]

def get_ability_name(ability_id: str | None) -> str:
    if not ability_id:
        return "None"
    ab = ABILITIES.get(ability_id)
    if ab and ab.get("name"):
        return ab["name"]
    return ability_id


def format_ability(ability_id: str | None, title_only: bool = False) -> str:
    if not ability_id:
        return "None assigned"
    ab = ABILITIES.get(ability_id)
    if not ab:
        return f"Missing ability ID: `{ability_id}`"

    name = ab.get("name", ability_id)
    if title_only:
        return f"**{name}**"

    meta = [ab.get("slot", "any").upper()]
    if ab.get("type"):
        meta.append(str(ab["type"]).upper())
    if ab.get("cooldown") is not None:
        meta.append(f"CD {ab['cooldown']}")
    if ab.get("energy_cost") is not None:
        meta.append(f"{ICONS['energy']} {ab['energy_cost']} EN")
    elif ab.get("energy_gain"):
        meta.append(f"{ICONS['energy']} +{ab['energy_gain']} EN")
    if ab.get("max_active_per_team"):
        meta.append(f"Max {ab['max_active_per_team']}/team")

    return (
        f"**{name}** (`{ability_id}`) — *{' • '.join(meta)}*\n"
        f"{_format_ability_description(ab)}"
    )


def resolve_game(game_id: str | None) -> dict | None:
    return GAMES.get((game_id or DEFAULT_GAME).lower())


def get_game_catalog(game: dict | None = None) -> dict[str, dict]:
    collection = game or resolve_game(DEFAULT_GAME) or {}
    return collection.get("games", {})


def character_game_id(char: dict) -> str:
    return char.get("game_id", DEFAULT_BANNER_GAME)


def game_display_name(game_id: str) -> str:
    metadata = get_game_catalog().get(game_id, {})
    return metadata.get("name", game_id.replace("_", " ").title())


def resolve_catalog_game(query: str | None) -> str | None:
    if not query:
        return None
    q = query.strip().lower().replace(":", "")
    for game_id, metadata in get_game_catalog().items():
        names = [game_id, metadata.get("name", ""), *metadata.get("aliases", [])]
        if q in {name.lower().replace(":", "") for name in names}:
            return game_id
    return None


def char_to_unit(
    char: dict,
    uid: str,
    team: str,
    copies: int = 1,
    level: int = 1,
    ascension: int | None = None,
    user_id: int | None = None,
) -> Unit:
    st = compute_stats(char, copies=copies, level=level, ascension=ascension)
    if user_id is not None:
        guild_buffs = _guild_system.get_user_buff_levels(user_id)
        for stat in ("atk", "hp", "def", "spd"):
            buff_level = guild_buffs.get(stat, 0)
            multiplier = 1.0 + _guild_system.GUILD_BUFFS[stat]["per_level"] * buff_level
            st[stat] = round(st[stat] * multiplier)

    ult_id = char.get("ultimate")
    ult_meta = ABILITIES.get(ult_id, {}) if ult_id else {}
    max_en = int(ult_meta.get("energy_cost", 100))

    eb = st["eidolon_bonus"]
    el = normalize_element(char.get("element")) or char["element"]
    return Unit(
        uid=uid,
        name=char["name"],
        team=team,
        element=el,
        max_hp=st["hp"],
        base_atk=st["atk"],
        base_def=st["def"],
        base_spd=st["spd"],
        skill_id=char.get("skill"),
        scale_stat=char.get("scale_stat"),
        skill_scale_stat=char.get("skill_scale_stat"),
        ult_scale_stat=char.get("ult_scale_stat"),
        echo_mode=char.get("echo_mode", "on_hit"),
        ult_id=ult_id,
        max_energy=max_en,
        weaknesses=list(ELEMENT_WEAK_VS.get(el, [])),
        energy=min(max_en, eb["start_energy"]),
        shield=round(st["hp"] * eb["open_shield_pct"]),
        bonus_crit_rate=eb["crit_rate"],
        bonus_crit_dmg=eb["crit_dmg"],
        bonus_def_ignore=eb["def_ignore"],
        dmg_bonus=eb["dmg_bonus"],
        dmg_reduction=eb["dmg_reduction"],
        e6_revive=eb["revive"],
    )

# ---------- Interactive Battle Views ----------
class OwnerView(discord.ui.View):
    def __init__(self, owner_id: int, timeout: float = VIEW_TIMEOUT):
        super().__init__(timeout=timeout)
        self.owner_id = owner_id
        self.message: discord.Message | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "Only the player who ran this command can use these buttons.",
                ephemeral=True,
            )
            return False
        return True

    async def on_timeout(self) -> None:
        disable_all_buttons(self)
        await safe_edit_view(self.message, self)


class BattleLiveView(OwnerView):
    def __init__(self, owner_id: int):
        super().__init__(owner_id, timeout=LIVE_VIEW_TIMEOUT)
        self.skip_event = asyncio.Event()
        self.resume_event = asyncio.Event()
        self.resume_event.set()
        self.edit_lock = asyncio.Lock()
        self.paused = False
        self.finished = False

    @discord.ui.button(label="Pause", style=discord.ButtonStyle.secondary, emoji=btn_emoji("pause"))
    async def pause_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer()
        async with self.edit_lock:
            if self.finished or self.skip_event.is_set():
                return
            if not self.paused:
                self.paused = True
                self.resume_event.clear()
                button.label = "Resume"
                button.emoji = btn_emoji("resume")
                button.style = discord.ButtonStyle.success
            else:
                self.paused = False
                self.resume_event.set()
                button.label = "Pause"
                button.emoji = btn_emoji("pause")
                button.style = discord.ButtonStyle.secondary
            try:
                await interaction.edit_original_response(view=self)
            except (discord.NotFound, discord.HTTPException):
                pass

    @discord.ui.button(label="Skip to End", style=discord.ButtonStyle.primary, emoji=btn_emoji("skip"))
    async def skip_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer()
        if self.finished or self.skip_event.is_set():
            return
        self.paused = False
        self.skip_event.set()
        self.resume_event.set()

    async def on_timeout(self) -> None:
        self.paused = False
        self.skip_event.set()
        self.resume_event.set()

def build_map_list_embed(
    user: discord.abc.User,
    game: dict,
    world_id: str = DEFAULT_MAP_GAME,
) -> discord.Embed:
    with sqlite3.connect(DB_PATH) as conn:
        row = conn.execute(
            "SELECT highest_floor FROM progress WHERE user_id=? AND game=?",
            (user.id, world_id),
        ).fetchone()
        cleared = get_cleared_floors(conn, user.id, world_id)
        used_replays = get_replay_usage(conn, user.id, game["id"], "floor")
        conn.commit()

    highest = row[0] if row else 0
    lines = []
    for idx, m in enumerate(get_maps_for_game(world_id), 1):
        m_floors = get_floors_for_map(m["id"], world_id)
        unlocked, reason = check_map_unlocked(m["id"], cleared, world_id)
        done = sum(1 for f in m_floors if f["floor"] in cleared)
        total = len(m_floors)

        if not unlocked:
            status_txt = f"{ICONS['lock']} {reason}"
        elif total == 0:
            status_txt = f"🚧 *Coming Soon — no floors yet*"
        elif done == total:
            bar = make_bar(done, total, 8)
            status_txt = f"{ICONS['cleared']} `{bar}` **{done}/{total}** Clear (Floor {m_floors[0]['floor']}–{m_floors[-1]['floor']})"
        else:
            bar = make_bar(done, total, 8)
            status_txt = f"{ICONS['unlock']} `{bar}` **{done}/{total}** (Floor {m_floors[0]['floor']}–{m_floors[-1]['floor']})"

        lines.append(f"`{idx}.` {m['emoji']} **{m['name']}**\n└ {status_txt}")

    embed = discord.Embed(
        title=f"{ICONS['map']} World Map — {MAP_GAMES[world_id]['name']}",
        description="\n".join(lines),
        color=0xE67E22,
    )
    embed.set_footer(
        text=(
            f"Highest: Floor {highest} • Paid floor replays today: {used_replays}/{MAX_PAID_REPLAYS} • "
            f"Select a map from the dropdown below"
        )
    )
    return embed

FLOORS_PER_PAGE = 8  # ubah ke 6 jika ingin lebih pendek di layar HP

def get_default_floor_page(m_floors: list[dict], cleared: set[int]) -> int:
    if not m_floors:
        return 1
    first_open_idx = next(
        (i for i, f in enumerate(m_floors) if f["floor"] not in cleared),
        0,
    )
    return (first_open_idx // FLOORS_PER_PAGE) + 1

def build_map_floors_embed(
    user: discord.abc.User,
    game: dict,
    map_data: dict,
    world_id: str = DEFAULT_MAP_GAME,
    page: int = 1,
) -> discord.Embed:
    m_floors = get_floors_for_map(map_data["id"], world_id)
    with sqlite3.connect(DB_PATH) as conn:
        cleared = get_cleared_floors(conn, user.id, world_id)
        used_replays = get_replay_usage(conn, user.id, game["id"], "floor")
        conn.commit()

    total_pages = max(1, (len(m_floors) + FLOORS_PER_PAGE - 1) // FLOORS_PER_PAGE)
    page = max(1, min(page, total_pages))
    chunk = m_floors[(page - 1) * FLOORS_PER_PAGE : page * FLOORS_PER_PAGE]

    if not m_floors:
        desc = f"*{map_data['desc']}*\n\n🚧 No floors in this map yet."
    else:
        lines = [f"*{map_data['desc']}*\n"]
        for f in chunk:
            fnum = f["floor"]
            floor_unlocked, floor_lock_reason = check_floor_unlocked(
                fnum, map_data["id"], cleared, world_id
            )
            if not floor_unlocked:
                lines.append(
                    f"{ICONS['lock']} **Floor {fnum}** — Locked\n└ {floor_lock_reason}"
                )
                continue

            mark = ICONS["cleared"] if fnum in cleared else ICONS["pending"]
            if fnum in cleared:
                rj, rs = floor_replay_reward(fnum)
                rew = f"{ICONS['replay']} Replay: {ICONS['jade']} `{rj}` • {ICONS['shard']} `{rs}`"
            else:
                fj, fs = floor_first_clear_reward(fnum)
                rew = f"{ICONS['trophy']} First Clear: {ICONS['jade']} `{fj}` • {ICONS['shard']} `{fs}`"
            lines.append(
                f"{mark} **Floor {fnum}** ({ICONS['solo']} `SOLO`) — {f['name']} "
                f"({ICONS['enemy']} {len(f['enemies'])})\n└ {rew}"
            )
        desc = "\n".join(lines)

    done = sum(1 for f in m_floors if f["floor"] in cleared)
    embed = discord.Embed(
        title=f"{map_data['emoji']} {map_data['name']} — Floors ({done}/{len(m_floors)})",
        description=desc,
        color=map_data["color"],
    )
    if chunk:
        range_txt = f" • Floor {chunk[0]['floor']}–{chunk[-1]['floor']}"
        page_txt = f"Page {page}/{total_pages}{range_txt} • "
    else:
        page_txt = ""
    embed.set_footer(
        text=(
            f"{page_txt}Paid floor replays today: {used_replays}/{MAX_PAID_REPLAYS} • "
            f"Select a floor below or type {PREFIX}floor <num>"
        )
    )
    return embed


class MapView(OwnerView):
    def __init__(
        self,
        owner_id: int,
        game_id: str,
        world_id: str = DEFAULT_MAP_GAME,
        selected_map_id: str | None = None,
        page: int = 1,
    ):
        super().__init__(owner_id, timeout=VIEW_TIMEOUT)
        self.game_id = game_id
        self.world_id = world_id
        self.selected_map_id = selected_map_id
        self.page = max(1, page)
        self.total_pages = 1
        self.busy = False

        if selected_map_id is None:
            self._build_map_selector()
        else:
            self._build_floor_selector(selected_map_id)

    def _build_world_selector(self) -> None:
        options = [
            discord.SelectOption(
                label=world["name"],
                value=world_id,
                default=(world_id == self.world_id),
            )
            for world_id, world in MAP_GAMES.items()
        ]
        select = discord.ui.Select(
            placeholder="Switch game...",
            min_values=1,
            max_values=1,
            options=options,
            row=0,
        )
        select.callback = self._on_world_select
        self.add_item(select)

    def _build_map_selector(self) -> None:
        with sqlite3.connect(DB_PATH) as conn:
            cleared = get_cleared_floors(conn, self.owner_id, self.world_id)

        options = []
        for m in get_maps_for_game(self.world_id)[:25]:
            m_floors = get_floors_for_map(m["id"], self.world_id)
            unlocked, _ = check_map_unlocked(m["id"], cleared, self.world_id)
            done = sum(1 for f in m_floors if f["floor"] in cleared)
            if not unlocked:
                desc = "Locked — clear the previous map"
            elif not m_floors:
                desc = "Coming Soon (no floors yet)"
            else:
                desc = f"{done}/{len(m_floors)} cleared • Floor {m_floors[0]['floor']}–{m_floors[-1]['floor']}"

            options.append(
                discord.SelectOption(
                    label=m["name"][:100],
                    value=m["id"],
                    description=desc[:100],
                    emoji=m["emoji"] if unlocked else ICONS["lock"],
                )
            )

        self._build_world_selector()
        select = discord.ui.Select(
            placeholder="Select a map to view its floors...",
            min_values=1,
            max_values=1,
            options=options,
            row=1,
        )
        select.callback = self._on_map_select
        self.add_item(select)

    def _build_floor_selector(self, map_id: str) -> None:
        m_floors = get_floors_for_map(map_id, self.world_id)
        with sqlite3.connect(DB_PATH) as conn:
            cleared = get_cleared_floors(conn, self.owner_id, self.world_id)

        self.total_pages = max(1, (len(m_floors) + FLOORS_PER_PAGE - 1) // FLOORS_PER_PAGE)
        self.page = max(1, min(self.page, self.total_pages))
        chunk = m_floors[(self.page - 1) * FLOORS_PER_PAGE : self.page * FLOORS_PER_PAGE]

        self._build_world_selector()
        if chunk:
            options = []
            for f in chunk:
                fnum = f["floor"]
                floor_unlocked, floor_lock_reason = check_floor_unlocked(
                    fnum, map_id, cleared, self.world_id
                )
                if fnum in cleared:
                    tag = "Cleared • Replay"
                elif floor_unlocked:
                    tag = "First Clear"
                else:
                    tag = floor_lock_reason
                options.append(
                    discord.SelectOption(
                        label=(
                            f"Floor {fnum} — {f['name']}"
                            if floor_unlocked
                            else f"Floor {fnum} — Locked"
                        )[:100],
                        value=str(fnum),
                        description=f"SOLO • {tag}"[:100],
                        emoji=(
                            btn_emoji("cleared")
                            if fnum in cleared
                            else btn_emoji("floor") if floor_unlocked else ICONS["lock"]
                        ),
                    )
                )
            select = discord.ui.Select(
                placeholder="Select a floor to preview...",
                min_values=1,
                max_values=1,
                options=options,
                row=1,
            )
            select.callback = self._on_floor_select
            self.add_item(select)

        btn_row = 2 if chunk else 1
        if self.total_pages > 1:
            prev_btn = discord.ui.Button(
                label="◀",
                style=discord.ButtonStyle.secondary,
                disabled=(self.page <= 1),
                row=btn_row,
            )
            prev_btn.callback = self._on_prev
            self.add_item(prev_btn)

            page_btn = discord.ui.Button(
                label=f"{self.page}/{self.total_pages}",
                style=discord.ButtonStyle.secondary,
                disabled=True,
                row=btn_row,
            )
            self.add_item(page_btn)

            next_btn = discord.ui.Button(
                label="▶",
                style=discord.ButtonStyle.secondary,
                disabled=(self.page >= self.total_pages),
                row=btn_row,
            )
            next_btn.callback = self._on_next
            self.add_item(next_btn)

        back_btn = discord.ui.Button(
            label="Back to Maps",
            style=discord.ButtonStyle.secondary,
            emoji=btn_emoji("map"),
            row=btn_row,
        )
        back_btn.callback = self._on_back
        self.add_item(back_btn)

    async def _on_world_select(self, interaction: discord.Interaction) -> None:
        if self.busy:
            await interaction.response.defer()
            return
        world_id = interaction.data["values"][0]
        if world_id not in MAP_GAMES:
            await interaction.response.send_message("Game map not found.", ephemeral=True)
            return
        game = resolve_game(self.game_id)
        if not game:
            await interaction.response.send_message("Game collection not found.", ephemeral=True)
            return
        self.world_id = world_id
        self.selected_map_id = None
        self.page = 1
        self.clear_items()
        self._build_map_selector()
        await interaction.response.edit_message(
            embed=build_map_list_embed(interaction.user, game, self.world_id),
            view=self,
        )

    async def _on_map_select(self, interaction: discord.Interaction) -> None:
        if self.busy:
            await interaction.response.defer()
            return
        map_id = interaction.data["values"][0]
        map_data = get_map_by_id(map_id, self.world_id)
        game = resolve_game(self.game_id)
        if not map_data or not game:
            await interaction.response.send_message("Map not found.", ephemeral=True)
            return

        with sqlite3.connect(DB_PATH) as conn:
            cleared = get_cleared_floors(conn, interaction.user.id, self.world_id)
        unlocked, reason = check_map_unlocked(map_id, cleared, self.world_id)
        if not unlocked:
            await interaction.response.send_message(f"{ICONS['lock']} {reason}", ephemeral=True)
            return

        start_page = get_default_floor_page(
            get_floors_for_map(map_id, self.world_id), cleared
        )
        self.stop()
        new_view = MapView(
            self.owner_id,
            self.game_id,
            world_id=self.world_id,
            selected_map_id=map_id,
            page=start_page,
        )
        new_view.message = interaction.message
        await interaction.response.edit_message(
            embed=build_map_floors_embed(
                interaction.user, game, map_data, self.world_id, page=start_page
            ),
            view=new_view,
        )

    async def _on_floor_select(self, interaction: discord.Interaction) -> None:
        if self.busy:
            await interaction.response.defer()
            return
        channel = interaction.channel
        if not isinstance(channel, discord.abc.Messageable):
            await interaction.response.send_message(
                "I couldn't determine the channel for this floor battle.",
                ephemeral=True,
            )
            return
        self.busy = True
        floor_num = int(interaction.data["values"][0])
        await interaction.response.defer()
        try:
            await start_floor_battle(
                channel,
                interaction.user,
                floor_num,
                self.game_id,
                self.world_id,
                preview=True,
                interaction=interaction,
                return_map_id=self.selected_map_id,
                return_page=self.page,
                source_view=self,
            )
        finally:
            self.busy = False

    async def _on_prev(self, interaction: discord.Interaction) -> None:
        if self.busy:
            await interaction.response.defer()
            return
        game = resolve_game(self.game_id)
        map_data = (
            get_map_by_id(self.selected_map_id, self.world_id)
            if self.selected_map_id
            else None
        )
        if not game or not map_data:
            await interaction.response.send_message("Map not found.", ephemeral=True)
            return
        self.page = max(1, self.page - 1)
        self.clear_items()
        self._build_floor_selector(self.selected_map_id)
        await interaction.response.edit_message(
            embed=build_map_floors_embed(
                interaction.user, game, map_data, self.world_id, page=self.page
            ),
            view=self,
        )

    async def _on_next(self, interaction: discord.Interaction) -> None:
        if self.busy:
            await interaction.response.defer()
            return
        game = resolve_game(self.game_id)
        map_data = (
            get_map_by_id(self.selected_map_id, self.world_id)
            if self.selected_map_id
            else None
        )
        if not game or not map_data:
            await interaction.response.send_message("Map not found.", ephemeral=True)
            return
        self.page = min(self.total_pages, self.page + 1)
        self.clear_items()
        self._build_floor_selector(self.selected_map_id)
        await interaction.response.edit_message(
            embed=build_map_floors_embed(
                interaction.user, game, map_data, self.world_id, page=self.page
            ),
            view=self,
        )

    async def _on_back(self, interaction: discord.Interaction) -> None:
        if self.busy:
            await interaction.response.defer()
            return
        game = resolve_game(self.game_id)
        if not game:
            await interaction.response.send_message("Game not found.", ephemeral=True)
            return
        self.stop()
        new_view = MapView(
            self.owner_id,
            self.game_id,
            world_id=self.world_id,
            selected_map_id=None,
        )
        new_view.message = interaction.message
        await interaction.response.edit_message(
            embed=build_map_list_embed(interaction.user, game, self.world_id),
            view=new_view,
        )

    async def on_timeout(self) -> None:
        for item in self.children:
            item.disabled = True
        await safe_edit_view(self.message, self)

class FloorEndView(OwnerView):
    def __init__(
        self,
        owner_id: int,
        game_id: str,
        world_id: str,
        floor_num: int,
        won: bool,
    ):
        super().__init__(owner_id, timeout=VIEW_TIMEOUT)
        self.game_id = game_id
        self.world_id = world_id
        self.floor_num = floor_num
        self.busy = False

        retry_btn = discord.ui.Button(
            label=f"Retry Floor {floor_num}",
            style=discord.ButtonStyle.secondary if won else discord.ButtonStyle.primary,
            emoji=btn_emoji("replay"),
        )
        retry_btn.callback = self._on_retry
        self.add_item(retry_btn)

        sorted_floors = get_floors_for_game(self.world_id)
        cur_idx = next((i for i, f in enumerate(sorted_floors) if f["floor"] == floor_num), None)
        cur_floor = sorted_floors[cur_idx] if cur_idx is not None else None
        next_floor = (
            sorted_floors[cur_idx + 1]
            if (cur_idx is not None and cur_idx + 1 < len(sorted_floors))
            else None
        )
        if next_floor is not None:
            next_num = next_floor["floor"]
            cur_map_id = get_floor_map_id(cur_floor, self.world_id) if cur_floor else ""
            next_map_id = get_floor_map_id(next_floor, self.world_id)
            same_map = cur_map_id == next_map_id
            next_map = get_map_by_id(next_map_id, self.world_id)
            next_map_name = next_map["name"] if next_map else "Next Map"
            with sqlite3.connect(DB_PATH) as conn:
                cleared = get_cleared_floors(conn, owner_id, self.world_id)
            can_next, _ = check_map_unlocked(next_map_id, cleared, self.world_id)
            can_next_floor, _ = check_floor_unlocked(
                next_num, next_map_id, cleared, self.world_id
            )
            can_next = can_next and can_next_floor
            if can_next:
                next_label = (
                    f"Next Floor ({next_num})"
                    if same_map
                    else f"Next Map: {next_map_name}"[:80]
                )
                next_btn = discord.ui.Button(
                    label=next_label,
                    style=discord.ButtonStyle.success if won else discord.ButtonStyle.secondary,
                    emoji=btn_emoji("next"),
                )

                async def _on_next(interaction: discord.Interaction):
                    if self.busy:
                        await interaction.response.defer()
                        return
                    channel = interaction.channel
                    if not isinstance(channel, discord.abc.Messageable):
                        await interaction.response.send_message(
                            "I couldn't determine the channel for this floor battle.",
                            ephemeral=True,
                        )
                        return
                    self.busy = True
                    disable_all_buttons(self)
                    self.stop()
                    await interaction.response.edit_message(view=self)
                    await start_floor_battle(
                        channel,
                        interaction.user,
                        next_num,
                        self.game_id,
                        self.world_id,
                    )

                next_btn.callback = _on_next
                self.add_item(next_btn)

        map_btn = discord.ui.Button(
            label="Map",
            style=discord.ButtonStyle.secondary,
            emoji=btn_emoji("map"),
        )
        map_btn.callback = self._on_map
        self.add_item(map_btn)

    async def _on_retry(self, interaction: discord.Interaction):
        if self.busy:
            await interaction.response.defer()
            return
        channel = interaction.channel
        if not isinstance(channel, discord.abc.Messageable):
            await interaction.response.send_message(
                "I couldn't determine the channel for this floor battle.",
                ephemeral=True,
            )
            return
        self.busy = True
        disable_all_buttons(self)
        self.stop()
        await interaction.response.edit_message(view=self)
        await start_floor_battle(
            channel,
            interaction.user,
            self.floor_num,
            self.game_id,
            self.world_id,
        )

    async def _on_map(self, interaction: discord.Interaction):
        if self.busy:
            await interaction.response.defer()
            return
        game = resolve_game(self.game_id)
        if not game:
            await interaction.response.send_message("Game not found.", ephemeral=True)
            return
        self.busy = True
        disable_all_buttons(self)
        self.stop()
        await interaction.response.edit_message(view=self)
        view = MapView(self.owner_id, self.game_id, world_id=self.world_id)
        view.message = await interaction.followup.send(
            embed=build_map_list_embed(interaction.user, game, self.world_id),
            view=view,
            wait=True,
        )

class FloorPreviewView(OwnerView):
    def __init__(
        self,
        owner_id: int,
        game_id: str,
        world_id: str,
        floor_num: int,
        return_map_id: str | None = None,
        return_page: int = 1,
    ):
        super().__init__(owner_id, timeout=VIEW_TIMEOUT)
        self.game_id = game_id
        self.world_id = world_id
        self.floor_num = floor_num
        self.return_map_id = return_map_id
        self.return_page = return_page
        self.busy = False

    @discord.ui.button(label="Battle", style=discord.ButtonStyle.primary, emoji="⚔️")
    async def battle_btn(self, interaction: discord.Interaction, _button: discord.ui.Button):
        if self.busy:
            await interaction.response.defer()
            return
        channel = interaction.channel
        if not isinstance(channel, discord.abc.Messageable):
            await interaction.response.send_message(
                "I couldn't determine the channel for this floor battle.",
                ephemeral=True,
            )
            return
        self.busy = True
        self.stop()
        await interaction.response.edit_message(
            content=f"⚔️ **Starting Floor {self.floor_num} battle...**",
            embed=None,
            attachments=[],
            view=None,
        )
        await start_floor_battle(
            channel,
            interaction.user,
            self.floor_num,
            self.game_id,
            self.world_id,
        )

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel_btn(self, interaction: discord.Interaction, _button: discord.ui.Button):
        if self.busy:
            await interaction.response.defer()
            return
        if self.return_map_id:
            game = resolve_game(self.game_id)
            map_data = get_map_by_id(self.return_map_id, self.world_id)
            if not game or not map_data:
                await interaction.response.send_message(
                    "Map not found.",
                    ephemeral=True,
                )
                return
            self.busy = True
            self.stop()
            map_view = MapView(
                self.owner_id,
                self.game_id,
                world_id=self.world_id,
                selected_map_id=self.return_map_id,
                page=self.return_page,
            )
            map_view.message = interaction.message
            await interaction.response.edit_message(
                embed=build_map_floors_embed(
                    interaction.user,
                    game,
                    map_data,
                    self.world_id,
                    page=self.return_page,
                ),
                attachments=[],
                view=map_view,
            )
            return
        self.busy = True
        self.stop()
        await interaction.response.edit_message(
            content="Floor battle cancelled.",
            embed=None,
            attachments=[],
            view=None,
        )


def build_floor_preview_embed(
    floor: dict,
    enemy_units: list[Unit],
    game: dict,
    world_id: str,
) -> tuple[discord.Embed, discord.File | None]:
    lines = [f"*{floor['name']}*"]
    first_enemy_data = floor["enemies"][0]
    first_enemy = enemy_units[0]
    map_data = get_map_by_id(get_floor_map_id(floor, world_id), world_id)
    for enemy_data, enemy_unit in zip(floor["enemies"], enemy_units):
        skill_name, skill_desc = _dex_ability_info(
            enemy_data.get("skill"),
            enemy_data.get("echo_mode")
            or enemy_data.get("skill_scale_stat")
            or enemy_data.get("scale_stat"),
        )
        ultimate_name, ultimate_desc = _dex_ability_info(
            enemy_data.get("ultimate"),
            enemy_data.get("ult_scale_stat") or enemy_data.get("scale_stat"),
        )
        lines.extend(
            [
                "",
                f"**{enemy_unit.name}**",
                f"**Type:** {enemy_unit.element} {el_icon(enemy_unit.element)}",
                f"**HP:** {enemy_unit.max_hp}",
                f"**ATK:** {enemy_unit.base_atk}",
                f"**DEF:** {enemy_unit.base_def}",
                f"**SPEED:** {enemy_unit.base_spd}",
                "",
                "**Skill**",
                f"🌀 **{skill_name}:** {skill_desc}",
                "",
                "**Ultimate**",
                f"💥 **{ultimate_name}:** {ultimate_desc}",
            ]
        )

    map_name = map_data["name"] if map_data else MAP_GAMES[world_id]["name"]
    embed = discord.Embed(
        title=f"{map_name} — Floor {floor['floor']}",
        description="\n".join(lines),
        color=ELEMENT_COLORS.get(first_enemy.element, 0x5DADE2),
    )
    character = find_char(game, first_enemy_data.get("name", ""))
    card_file = _create_character_card_file(character) if character else None
    if card_file:
        embed.set_image(url=f"attachment://{card_file.filename}")
    else:
        icon_url = first_enemy_data.get("icon") or (character.get("icon") if character else "")
        if icon_url and icon_url.startswith("http"):
            embed.set_thumbnail(url=icon_url)
    return embed, card_file


async def start_floor_battle(
    channel: discord.abc.Messageable,
    user: discord.abc.User,
    floor_num: int,
    game_id: str = DEFAULT_GAME,
    world_id: str = DEFAULT_MAP_GAME,
    preview: bool = False,
    interaction: discord.Interaction | None = None,
    return_map_id: str | None = None,
    return_page: int = 1,
    source_view: OwnerView | None = None,
) -> None:
    game = resolve_game(game_id)
    if not game:
        await channel.send(f"Unknown game `{game_id}`.")
        return
    if world_id not in MAP_GAMES:
        await channel.send(f"Unknown map game `{world_id}`.")
        return

    floor = next(
        (
            f for f in get_floors_for_game(world_id)
            if f["floor"] == floor_num
        ),
        None,
    )
    if not floor:
        await channel.send(
            f"Floor `{floor_num}` doesn't exist in {MAP_GAMES[world_id]['name']}. "
            f"Check `{PREFIX}map`."
        )
        return
    floor_map_id = get_floor_map_id(floor, world_id)
    with sqlite3.connect(DB_PATH) as conn:
        cleared_now = get_cleared_floors(conn, user.id, world_id)
    unlocked, lock_reason = check_map_unlocked(floor_map_id, cleared_now, world_id)
    if not unlocked:
        await channel.send(f"{ICONS['lock']} {lock_reason} Open `{PREFIX}map` to check your progress.")
        return
    floor_unlocked, floor_lock_reason = check_floor_unlocked(
        floor_num, floor_map_id, cleared_now, world_id
    )
    if not floor_unlocked:
        message = f"{ICONS['lock']} {floor_lock_reason}"
        if interaction is not None and interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await channel.send(message)
        return

    char_map = {c["id"]: c for c in game.get("characters", [])}
    with sqlite3.connect(DB_PATH) as conn:
        rows = get_team_rows(conn, user.id, game["id"])
        inv_map = {
            cid: (copies, max(1, min(MAX_LEVEL, lvl)), asc)
            for cid, copies, lvl, asc in conn.execute(
                "SELECT char_id, copies, COALESCE(level, 1), COALESCE(ascension, 0) FROM inventory WHERE user_id=? AND game=?",
                (user.id, game["id"]),
            ).fetchall()
        }

    selected_chars = [char_map[cid] for _, cid in rows if cid in char_map]
    if not selected_chars:
        await channel.send(
            f"Your team is empty! Run `{PREFIX}team set 1 <name>` to set your team."
        )
        return

    slot_map = dict(rows)
    first = char_map.get(slot_map.get(1)) or selected_chars[0]
    enemies = [char_to_unit(e, f"e{i}", "enemy") for i, e in enumerate(floor["enemies"], 1)]

    if preview:
        if not enemies:
            await channel.send("This floor has no enemy data yet.")
            return
        view = FloorPreviewView(
            user.id,
            game["id"],
            world_id,
            floor_num,
            return_map_id=return_map_id,
            return_page=return_page,
        )
        preview_embed, preview_file = build_floor_preview_embed(
            floor, enemies, game, world_id
        )
        if interaction is not None:
            view.message = interaction.message
            await interaction.edit_original_response(
                embed=preview_embed,
                attachments=[preview_file] if preview_file else [],
                view=view,
            )
            if source_view is not None:
                source_view.stop()
        else:
            send_kwargs = {"embed": preview_embed, "view": view}
            if preview_file:
                send_kwargs["file"] = preview_file
            view.message = await channel.send(**send_kwargs)
        return

    copies, lvl, asc = inv_map.get(first["id"], (1, 1, 0))
    players = [
        char_to_unit(
            first, "p1", "player", copies=copies, level=lvl, ascension=asc, user_id=user.id
        )
    ]
    result = run_battle(players, enemies, mode="solo")
    reward_text = None

    if result.winner == "player":
        with sqlite3.connect(DB_PATH) as conn:
            row = conn.execute(
                "SELECT highest_floor FROM progress WHERE user_id=? AND game=?",
                (user.id, world_id),
            ).fetchone()
            prev = row[0] if row else 0
            if floor_num > prev:
                conn.execute(
                    "INSERT OR REPLACE INTO progress (user_id, game, highest_floor) VALUES (?, ?, ?)",
                    (user.id, world_id, floor_num),
                )

            cleared_before = conn.execute(
                "SELECT 1 FROM cleared_floors WHERE user_id=? AND game=? AND floor_num=?",
                (user.id, world_id, floor_num),
            ).fetchone()

            if not cleared_before:
                conn.execute(
                    "INSERT INTO cleared_floors (user_id, game, floor_num) VALUES (?, ?, ?)",
                    (user.id, world_id, floor_num),
                )
                r_jades, r_shards = floor_first_clear_reward(floor_num)
                r_jades = _guild_system.apply_jades_bonus(conn, user.id, r_jades)
                new_bal = add_jades(conn, user.id, game["id"], r_jades)
                add_item(conn, user.id, game["id"], SHARD_ITEM, r_shards)
                guild_rewards = _guild_system.award_guild_activity(conn, user.id, "floor")
                guild_line = (
                    f"Guild: +`{guild_rewards['xp']}` XP • +`{guild_rewards['funds']}` Funds • "
                    f"+`{guild_rewards['coins']}` Coins • +`{guild_rewards['contribution']}` Contribution\n"
                    if any(guild_rewards.values())
                    else ""
                )
                reward_text = (
                    f"{ICONS['trophy']} **First Clear!** {ICONS['jade']} +`{r_jades}` Jades • "
                    f"{ICONS['shard']} +`{r_shards}` {SHARD_ITEM}\n"
                    f"{guild_line}"
                    f"{ICONS['wallet']} Wallet: `{new_bal:,}` {ICONS['jade']} Jades"
                )
            else:
                used = get_replay_usage(conn, user.id, game["id"], "floor")
                if used < MAX_PAID_REPLAYS:
                    used = increment_replay_usage(conn, user.id, game["id"], "floor")
                    r_jades, r_shards = floor_replay_reward(floor_num)
                    r_jades = _guild_system.apply_jades_bonus(conn, user.id, r_jades)
                    new_bal = add_jades(conn, user.id, game["id"], r_jades)
                    add_item(conn, user.id, game["id"], SHARD_ITEM, r_shards)
                    guild_rewards = _guild_system.award_guild_activity(conn, user.id, "floor")
                    guild_line = (
                        f"Guild: +`{guild_rewards['xp']}` XP • +`{guild_rewards['funds']}` Funds • "
                        f"+`{guild_rewards['coins']}` Coins • +`{guild_rewards['contribution']}` Contribution\n"
                        if any(guild_rewards.values())
                        else ""
                    )
                    reward_text = (
                        f"{ICONS['replay']} **Floor Replay ({used}/{MAX_PAID_REPLAYS} today):** "
                        f"{ICONS['jade']} +`{r_jades}` Jades • {ICONS['shard']} +`{r_shards}` {SHARD_ITEM}\n"
                        f"{guild_line}"
                        f"{ICONS['wallet']} Wallet: `{new_bal:,}` {ICONS['jade']} Jades"
                    )
                else:
                    reward_text = (
                        f"{ICONS['clock']} Daily paid floor replay cap reached (`{MAX_PAID_REPLAYS}/{MAX_PAID_REPLAYS}`). "
                        f"Resets in {time_until_utc_reset()}."
                    )
            track_quest(conn, user.id, game["id"], "floor_win", 1)
            track_quest(conn, user.id, game["id"], "battle_win", 1)
            conn.commit()

    post_view = FloorEndView(
        owner_id=user.id,
        game_id=game["id"],
        world_id=world_id,
        floor_num=floor_num,
        won=(result.winner == "player"),
    )
    await play_battle_live(
        channel,
        user.id,
        f"Floor {floor_num}: {floor['name']}",
        result,
        reward_text=reward_text,
        post_view=post_view,
    )


# ---------- Live Turn-by-Turn Battle Renderer ----------
def make_bar(current: int, maximum: int, length: int = 8) -> str:
    if maximum <= 0:
        return "▱" * length
    ratio = max(0.0, min(1.0, current / maximum))
    filled = round(ratio * length)
    if current > 0 and filled == 0:
        filled = 1
    return "▰" * filled + "▱" * (length - filled)


def _raid_hp_display_values(
    raid_hp_state: tuple[int, int, int],
    damage_dealt: int,
) -> tuple[int, int, int, int]:
    boss_hp, boss_max_hp, damage_cap = raid_hp_state
    damage_cap = max(1, damage_cap)
    damage_dealt = max(0, damage_dealt)
    if damage_dealt < damage_cap:
        remaining_cap = damage_cap - damage_dealt
        return remaining_cap, damage_cap, remaining_cap, damage_cap

    counted_damage = min(damage_dealt, damage_cap * 2)
    remaining_boss_hp = max(0, boss_hp - counted_damage)
    return remaining_boss_hp, damage_cap, remaining_boss_hp, boss_max_hp


def format_side_snapshot(
    units: list[UnitSnapshot],
    auras: list[str],
    actor_uid: str | None = None,
    show_totals: bool = False,
    raid_hp_state: tuple[int, int, int] | None = None,
    raid_damage_dealt: int = 0,
) -> str:
    lines = []
    for u in units:
        marker = f"{ICONS['turn']} " if (not show_totals and u.uid == actor_uid) else ""
        tag_str = " " + " ".join(f"`{t}`" for t in u.tags) if u.tags else ""
        if u.alive:
            hp_text = f"{u.hp}/{u.max_hp}"
            if u.uid == "raid_boss" and raid_hp_state is not None:
                hp, hp_max, bar_hp, bar_max = _raid_hp_display_values(
                    raid_hp_state, raid_damage_dealt
                )
                hp_text = f"{hp}/{hp_max}"
                bar = make_bar(bar_hp, bar_max, 8)
            else:
                bar = make_bar(u.hp, u.max_hp, 8)
            shield_txt = f" +{u.shield}{ICONS['def']}" if u.shield > 0 else ""
            lines.append(
                f"{marker}{el_icon(u.element)} **{u.name}** `{bar}` {hp_text}{shield_txt} "
                f"• {ICONS['energy']}`{u.energy}`{tag_str}"
            )
        else:
            lines.append(f"~~**{u.name}**~~ — {ICONS['ko']} **KO**")
        if show_totals:
            lines.append(
                f"└ {ICONS['dmg']} `{u.total_dmg_dealt}` • {ICONS['heal']} `{u.total_heal_done}`"
            )

    if auras and not show_totals:
        lines.append(f"{ICONS['field']} **Field:** " + " | ".join(auras))

    return "\n".join(lines)[:1024] or "None"


_ABILITY_CACHE: dict[str, dict] | None = None


def _short_text(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(1, limit - 1)].rstrip() + "…"


def _get_abilities_dict() -> dict[str, dict]:
    global _ABILITY_CACHE
    for key in ("ABILITIES", "ABILITIES_DATA", "ABILITY_MAP"):
        raw = globals().get(key)
        if isinstance(raw, dict) and raw:
            return raw.get("abilities", raw) if isinstance(raw.get("abilities"), dict) else raw
    if _ABILITY_CACHE is not None:
        return _ABILITY_CACHE
    base = Path(__file__).parent
    for p in (
        Path("abilities.json"),
        Path("data/abilities.json"),
        Path("games/abilities.json"),
        base / "abilities.json",
        base / "data" / "abilities.json",
        base / "games" / "abilities.json",
    ):
        if p.exists():
            try:
                loaded = json.loads(p.read_text(encoding="utf-8"))
                data = _normalize_abilities_data(loaded) if isinstance(loaded, dict) else {}
                _ABILITY_CACHE = data if isinstance(data, dict) else {}
                return _ABILITY_CACHE
            except Exception:
                pass
    _ABILITY_CACHE = {}
    return _ABILITY_CACHE


def _load_ability_meta(ability_id: str | None) -> tuple[str, str]:
    if not ability_id:
        return "-", "-"
    ab = _get_abilities_dict().get(ability_id)
    if isinstance(ab, dict):
        name = ab.get("name") or ability_id
        desc = ab.get("description") or ab.get("desc") or "-"
        return str(name), str(desc)
    return ability_id, "-"


def _build_side_with_kits(
    units: list,
    auras,
    actor_uid: str | None,
    show_totals: bool,
    raid_hp_state: tuple[int, int, int] | None = None,
    raid_damage_dealt: int = 0,
) -> str:
    if not units:
        return format_side_snapshot(units, auras, actor_uid=actor_uid, show_totals=show_totals)

    aura_text = ""
    if auras:
        try:
            raw_aura = format_side_snapshot([], auras, actor_uid=None, show_totals=False).strip()
            if raw_aura and raw_aura.lower() not in {"none", "-", "—", "no units."}:
                aura_text = raw_aura
        except Exception:
            aura_text = ""

    blocks: list[str] = []
    for u in units:
        unit_text = format_side_snapshot(
            [u],
            [],
            actor_uid=actor_uid,
            show_totals=show_totals,
            raid_hp_state=raid_hp_state,
            raid_damage_dealt=raid_damage_dealt,
        ).strip()
        kit_parts = []
        s_id = getattr(u, "skill_id", None)
        u_id = getattr(u, "ult_id", None)
        if s_id:
            s_name, _ = _load_ability_meta(s_id)
            kit_parts.append(f"**Skill:** {s_name}")
        if u_id:
            u_name, _ = _load_ability_meta(u_id)
            kit_parts.append(f"**Ult:** {u_name}")
        if kit_parts:
            blocks.append(f"{unit_text}\n> {' • '.join(kit_parts)}")
        else:
            blocks.append(unit_text)

    if aura_text:
        blocks.append(aura_text)

    return _short_text("\n".join(blocks), 1020)


def build_turn_embed(
    title: str,
    result: BattleResult,
    snap: TurnSnapshot,
    step_idx: int,
    trimmed: bool = False,
    reward_text: str | None = None,
    skipped: bool = False,
    raid_hp_state: tuple[int, int, int] | None = None,
) -> discord.Embed:
    is_final = snap.winner is not None

    if is_final:
        color = {"player": 0x2ECC71, "enemy": 0xE74C3C, "draw": 0xF1C40F}[snap.winner]
        outcome = {
            "player": f"{ICONS['trophy']} VICTORY",
            "enemy": f"{ICONS['defeat']} DEFEAT",
            "draw": f"{ICONS['draw']} DRAW",
        }[snap.winner]
        header = f"{title} — {outcome} ({result.rounds} Rounds)"
        if skipped:
            note = "Skipped to end"
        elif trimmed:
            note = "Finished (some mid-battle turns skipped)"
        else:
            note = "Finished"
        footer = note
    elif snap.turn_num == 0:
        color = 0x3498DB
        header = f"{ICONS['floor']} {title} — Starting..."
        footer = f"Mode: {result.mode.upper()} ({len(result.players)} vs {len(result.enemies)})"
    else:
        color = {
            "player": 0x3498DB,
            "enemy": 0xE67E22,
            "aura": 0x9B59B6,
        }.get(snap.actor_team, 0x3498DB)
        sd_tag = " • SUDDEN DEATH" if snap.round_num > SUDDEN_DEATH_ROUND else ""
        header = f"{title} — R{snap.round_num} • {snap.actor_name}{sd_tag}"
        footer = f"Turn {step_idx} • {result.mode.upper()} auto-battle"

    events_text = "\n".join(snap.events) if snap.events else "No actions."
    raid_boss = next((enemy for enemy in snap.enemies if enemy.uid == "raid_boss"), None)
    raid_damage_dealt = (
        max(0, raid_boss.max_hp - raid_boss.hp)
        if raid_boss is not None
        else 0
    )

    embed = discord.Embed(title=header, color=color)
    embed.add_field(
        name=f"{ICONS['team']} Your Side",
        value=_build_side_with_kits(
            snap.players, snap.player_auras, actor_uid=snap.actor_uid, show_totals=is_final
        ),
        inline=False,
    )
    embed.add_field(
        name=f"{ICONS['enemy']} Enemies",
        value=_build_side_with_kits(
            snap.enemies,
            snap.enemy_auras,
            actor_uid=snap.actor_uid,
            show_totals=is_final,
            raid_hp_state=raid_hp_state,
            raid_damage_dealt=raid_damage_dealt,
        ),
        inline=False,
    )
    embed.add_field(
        name="📜 Battle Log",
        value=_short_text(events_text, 1020),
        inline=False,
    )
    if is_final and reward_text:
        embed.add_field(
            name=f"{ICONS['gift']} Rewards",
            value=_short_text(reward_text, 1020),
            inline=False,
        )
    embed.set_footer(text=footer)
    return embed

VS_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
}


def _find_unit_character(game: dict | None, unit_name: str) -> dict | None:
    clean = unit_name.replace("[RAID] ", "").strip().lower()
    games_to_check = [game] if game else []
    if isinstance(globals().get("GAMES"), dict):
        for g in GAMES.values():
            if g is not game:
                games_to_check.append(g)

    for g in games_to_check:
        if not g:
            continue
        for c in g.get("characters", []):
            cname = str(c.get("name", "")).strip().lower()
            cid = str(c.get("id", "")).strip().lower()
            if cname == clean or (cid and cid == clean):
                return c
    print(f"[VS] Image not found in JSON for: {unit_name}")
    return None


def _find_local_character_card(character: dict) -> Path | None:
    portrait_dir = Path(__file__).parent / "assets" / "portraits"
    char_id = str(character.get("id", "")).strip()
    if not char_id:
        return None
    for extension in (".webp", ".png", ".jpg", ".jpeg"):
        portrait = portrait_dir / f"{char_id}{extension}"
        if portrait.is_file():
            return portrait
    return None


def _create_character_card_file(
    char: dict,
    width: int = 540,
    height: int = 720,
) -> discord.File | None:
    card_path = _find_local_character_card(char)
    if not card_path:
        return None
    filename = f"character_{char['id']}_card{card_path.suffix.lower()}"
    if not HAS_PIL or (width, height) == (540, 720):
        return discord.File(str(card_path), filename=filename)

    with Image.open(card_path) as source:
        card = source.convert("RGB").resize(
            (width, height), getattr(Image, "Resampling", Image).LANCZOS
        )
    buffer = BytesIO()
    if card_path.suffix.lower() == ".webp":
        card.save(buffer, format="WEBP", quality=96, method=6)
    else:
        card.save(buffer, format="JPEG", quality=95, optimize=True)
    buffer.seek(0)
    return discord.File(buffer, filename=filename)


def _read_local_image(src: str) -> bytes | None:
    base_dir = Path(__file__).parent
    for candidate in (Path(src), base_dir / src):
        if candidate.is_file():
            try:
                return candidate.read_bytes()
            except OSError as e:
                print(f"[VS] Failed to read local file {candidate}: {e}")
                return None
    print(f"[VS] Local file not found: {src}")
    return None


def _shrink_vs_image(data: bytes) -> bytes:
    """Trim empty borders and shrink the art so the cache stays small."""
    if not HAS_PIL:
        return data
    try:
        with Image.open(BytesIO(data)) as src_im:
            im = src_im.convert("RGBA")
        bbox = im.getbbox()
        if bbox and bbox != (0, 0, im.width, im.height):
            im = im.crop(bbox)
        scale = _VS_MIN_SIDE / max(1, min(im.size))
        if scale < 1:
            size = (max(1, round(im.width * scale)), max(1, round(im.height * scale)))
            im = im.resize(size, getattr(Image, "Resampling", Image).LANCZOS)
        out = BytesIO()
        im.save(out, format="WEBP", quality=92)
        return out.getvalue()
    except Exception as e:
        print(f"[VS] Failed to shrink image: {type(e).__name__}: {e}")
        return data


async def _fetch_image_bytes(session, src: str, unit_name: str = "") -> bytes | None:
    """Return the small version of an image: from RAM, then disk, then the original."""
    if src in _VS_IMG_CACHE:
        return _VS_IMG_CACHE[src]

    small_file = _VS_SMALL_DIR / f"{hashlib.md5(src.encode('utf-8')).hexdigest()}.webp"
    is_url = src.startswith(("http://", "https://"))
    if is_url and small_file.exists() and small_file.stat().st_size > 0:
        _VS_IMG_CACHE[src] = small_file.read_bytes()
        return _VS_IMG_CACHE[src]

    data = await _fetch_original_image_bytes(session, src, unit_name)
    if not data:
        return None
    if not is_url:
        _VS_IMG_CACHE[src] = data
        return data
    async with _VS_SHRINK_LOCK:
        small = await asyncio.to_thread(_shrink_vs_image, data)
    _VS_IMG_CACHE[src] = small
    if is_url and small is not data:
        try:
            _VS_SMALL_DIR.mkdir(parents=True, exist_ok=True)
            small_file.write_bytes(small)
        except OSError:
            pass
    return small


async def _fetch_original_image_bytes(session, src: str, unit_name: str = "") -> bytes | None:
    data = None
    if src.startswith(("http://", "https://")):
        _VS_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        cache_file = _VS_CACHE_DIR / f"{hashlib.md5(src.encode('utf-8')).hexdigest()}.png"

        # Use local disk cache if previously downloaded
        if cache_file.exists() and cache_file.stat().st_size > 0:
            return cache_file.read_bytes()

        for attempt in range(2):
            try:
                async with session.get(src, headers=VS_HEADERS, timeout=_VS_TIMEOUT) as resp:
                    if resp.status == 200:
                        data = await resp.read()
                        break
                    print(f"[VS] Failed to download {unit_name} ({src}): HTTP {resp.status}")
                    if resp.status not in (429, 500, 502, 503, 504):
                        break
            except Exception as e:
                print(
                    f"[VS] Failed to download {unit_name} ({src}) "
                    f"[attempt {attempt + 1}/2]: {type(e).__name__}: {e}"
                )
            if attempt == 0:
                await asyncio.sleep(0.5)

        if data:
            try:
                cache_file.write_bytes(data)
            except OSError:
                pass
    else:
        data = _read_local_image(src)

    return data

def _render_vs_sync(
    players_data: list[tuple[str, str, bytes | None, str]],
    enemies_data: list[tuple[str, str, bytes | None, str]],
    frames: dict[str, bytes] | None = None,
) -> BytesIO:
    W, H = 1280, 720
    frames = frames or {}
    SLANT = 0
    MID = W // 2

    p_col = VS_ELEMENT_COLORS.get(players_data[0][1] if players_data else "", (120, 140, 210))
    e_col = VS_ELEMENT_COLORS.get(enemies_data[0][1] if enemies_data else "", (215, 95, 95))
    resized_frames: dict[tuple[str, int, int], Image.Image] = {}

    def _make_panel(color: tuple[int, int, int], align_left: bool) -> Image.Image:
        panel = Image.new("RGBA", (W, H), (18, 19, 28, 255))
        draw = ImageDraw.Draw(panel)
        for x in range(W):
            t = (
                (1.0 - x / MID)
                if (align_left and x <= MID)
                else ((x - MID) / MID if (not align_left and x >= MID) else 0.0)
            )
            strength = max(0.0, min(1.0, t)) * 0.55
            r = int(18 + color[0] * strength)
            g = int(19 + color[1] * strength)
            b = int(28 + color[2] * strength)
            draw.line([(x, 0), (x, H)], fill=(r, g, b, 255))
        return panel

    def _make_tile_bg(cw: int, ch: int, color: tuple[int, int, int]) -> Image.Image:
        bg = Image.new("RGBA", (cw, ch), (18, 19, 28, 255))
        d = ImageDraw.Draw(bg)
        for y in range(ch):
            t = 1.0 - (y / max(1, ch))
            strength = 0.16 + 0.36 * t
            r = int(16 + color[0] * strength)
            g = int(17 + color[1] * strength)
            b = int(26 + color[2] * strength)
            d.line([(0, y), (cw, y)], fill=(r, g, b, 255))
        return bg

    def _get_grid_rects(n: int, is_left: bool) -> list[tuple[int, int, int, int]]:
        gap = 3
        sy = H // 2
        if is_left:
            sx = 310
            if n == 2:
                return [(0, 0, MID + SLANT, sy - gap), (0, sy + gap, MID, H)]
            if n == 3:
                return [
                    (0, 0, sx - gap, sy - gap),
                    (sx + gap, 0, MID + SLANT, sy - gap),
                    (0, sy + gap, MID, H),
                ]
            return [
                (0, 0, sx - gap, sy - gap),
                (sx + gap, 0, MID + SLANT, sy - gap),
                (0, sy + gap, sx - gap, H),
                (sx + gap, sy + gap, MID, H),
            ]
        else:
            sx = W - 310
            if n == 2:
                return [(MID, 0, W, sy - gap), (MID - SLANT, sy + gap, W, H)]
            if n == 3:
                return [
                    (MID, 0, sx - gap, sy - gap),
                    (sx + gap, 0, W, sy - gap),
                    (MID - SLANT, sy + gap, W, H),
                ]
            return [
                (MID, 0, sx - gap, sy - gap),
                (sx + gap, 0, W, sy - gap),
                (MID - SLANT, sy + gap, sx - gap, H),
                (sx + gap, sy + gap, W, H),
            ]

    def _build_side(
        items: list[tuple[str, str, bytes | None, str]],
        color: tuple[int, int, int],
        is_left: bool,
    ) -> Image.Image:
        shown = items[:4]
        n = len(shown)

        if n <= 1:
            panel = _make_panel(color, align_left=is_left)
            if n == 1:
                name, elem, raw, game_name = shown[0]
                try:
                    card_w = min(W, round(H * 0.75))
                    card = load_character_card(
                        raw, name, elem, game_name, card_w, H, frames, resized_frames
                    )
                    px = 0 if is_left else W - card_w
                    panel.alpha_composite(card, dest=(px, 0))
                except Exception as e:
                    print(f"[VS] Failed to decode image {name}: {e}")
                    fallback = render_character_card(
                        None, name, elem, game_name, card_w, H, frames, resized_frames
                    )
                    panel.alpha_composite(fallback, dest=(px, 0))
            return panel

        # Multi-unit mode (2 - 4 characters): clean non-overlapping grid
        panel = Image.new("RGBA", (W, H), (10, 11, 18, 255))
        rects = _get_grid_rects(n, is_left)
        for (name, elem, raw, game_name), (x0, y0, x1, y1) in zip(shown, rects):
            cw, ch = max(1, x1 - x0), max(1, y1 - y0)
            col = VS_ELEMENT_COLORS.get(elem, (180, 185, 200))
            tile = _make_tile_bg(cw, ch, col)
            card_h = min(ch, round(cw / 0.75))
            card_w = min(cw, round(card_h * 0.75))
            card = load_character_card(
                raw, name, elem, game_name, card_w, card_h, frames, resized_frames
            )

            # Subtle bottom gradient on each tile + element-colored border
            tscrim = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
            tsd = ImageDraw.Draw(tscrim)
            for y in range(max(0, ch - 68), ch):
                alpha = int(175 * ((y - (ch - 68)) / 68))
                tsd.line([(0, y), (cw, y)], fill=(10, 11, 18, alpha))
            tile = Image.alpha_composite(tile, tscrim)
            tile.alpha_composite(card, dest=((cw - card.width) // 2, (ch - card.height) // 2))
            ImageDraw.Draw(tile).rectangle(
                (0, 0, cw - 1, ch - 1),
                outline=(*col, 130),
                width=2,
            )

            panel.paste(tile, (x0, y0))

        return panel

    left_panel = _build_side(players_data, p_col, is_left=True)
    right_panel = _build_side(enemies_data, e_col, is_left=False)

    canvas = Image.new("RGBA", (W, H), (14, 15, 22, 255))
    left_mask = Image.new("L", (W, H), 0)
    ImageDraw.Draw(left_mask).polygon(
        [(0, 0), (MID + SLANT, 0), (MID - SLANT, H), (0, H)], fill=255
    )
    canvas.paste(left_panel, (0, 0), left_mask)

    right_mask = Image.new("L", (W, H), 0)
    ImageDraw.Draw(right_mask).polygon(
        [(MID + SLANT, 0), (W, 0), (W, H), (MID - SLANT, H)], fill=255
    )
    canvas.paste(right_panel, (0, 0), right_mask)

    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)

    f_vs = _load_vs_font(48)
    vb = od.textbbox((0, 0), "VS", font=f_vs)
    od.text(
        (MID - (vb[2] - vb[0]) // 2 - vb[0], H // 2 - (vb[3] - vb[1]) // 2 - vb[1]),
        "VS",
        font=f_vs,
        fill=(255, 230, 140, 255),
    )

    od.rectangle((0, 0, W - 1, H - 1), outline=(255, 255, 255, 45), width=2)
    canvas = Image.alpha_composite(canvas, overlay)

    out = BytesIO()
    canvas.convert("RGB").save(out, format="PNG", optimize=True)
    out.seek(0)
    return out

async def generate_battle_vs_file(game, players, enemies):
    if not HAS_PIL:
        return None
    async with aiohttp.ClientSession(timeout=_VS_TIMEOUT) as session:
        async def _fetch_one(u):
            character = _find_unit_character(game, u.name)
            raw = None
            card = _find_local_character_card(character) if character else None
            if card:
                raw = await _fetch_image_bytes(session, str(card), u.name)
            game_name = (
                game_display_name(character_game_id(character))
                if character
                else "Unknown game"
            )
            return (u.name, u.element, raw, game_name)

        p_data, e_data = await asyncio.gather(
            asyncio.gather(*(_fetch_one(u) for u in players[:4])),
            asyncio.gather(*(_fetch_one(u) for u in enemies[:4])),
        )
    fallback_elements = {
        element for _, element, raw, _ in (*p_data, *e_data) if raw is None
    }
    frames = _load_element_frames(fallback_elements)
    buf = await asyncio.to_thread(_render_vs_sync, list(p_data), list(e_data), frames)
    return discord.File(buf, filename="battle_vs.png")

def _stamp_vs_final_sync(
    base_png: bytes,
    winner: str | None,
    is_raid_ko: bool = False,
    mvp_name: str | None = None,
    mvp_dmg: int = 0,
) -> bytes:
    if not winner:
        return base_png

    canvas = Image.open(BytesIO(base_png)).convert("RGBA")
    W, H = canvas.size

    if winner == "player":
        label = "RAID DEFEATED" if is_raid_ko else "VICTORY"
        text_col, bar_col = (120, 245, 175), (46, 204, 113)
    elif winner == "enemy":
        label = "DEFEAT"
        text_col, bar_col = (255, 120, 110), (231, 76, 60)
    else:
        label = "DRAW"
        text_col, bar_col = (255, 225, 115), (241, 196, 15)

    # Slightly darken base image so the final stamp stands out
    veil = Image.new("RGBA", (W, H), (8, 10, 16, 80))
    canvas = Image.alpha_composite(canvas, veil)

    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)

    cy = H // 2
    ribbon_half = max(34, int(H * 0.078))
    od.rectangle((0, cy - ribbon_half, W, cy + ribbon_half), fill=(12, 14, 22, 225))
    od.rectangle((0, cy - ribbon_half, W, cy - ribbon_half + 4), fill=(*bar_col, 255))
    od.rectangle((0, cy + ribbon_half - 4, W, cy + ribbon_half), fill=(*bar_col, 255))

    f_big = _load_vs_font(max(28, int(H * 0.095)))
    bb = od.textbbox((0, 0), label, font=f_big)
    tw, th = bb[2] - bb[0], bb[3] - bb[1]
    tx = (W - tw) // 2 - bb[0]
    ty = cy - th // 2 - bb[1]
    od.text((tx + 3, ty + 3), label, font=f_big, fill=(0, 0, 0, 200))
    od.text((tx, ty), label, font=f_big, fill=(*text_col, 255))

    # Top-center MVP pill (for multi-character battles such as 4v1)
    if mvp_name and mvp_dmg > 0:
        short_mvp = mvp_name if len(mvp_name) <= 18 else mvp_name[:17].rstrip() + "..."
        mvp_txt = f"MVP: {short_mvp} • {mvp_dmg:,} DMG"
        f_mvp = _load_vs_font(max(18, int(H * 0.033)))
        mb = od.textbbox((0, 0), mvp_txt, font=f_mvp)
        mw, mh = mb[2] - mb[0], mb[3] - mb[1]
        pad_x, pad_y = 18, 9
        px0 = (W - (mw + pad_x * 2)) // 2
        py0 = max(16, int(H * 0.03))
        od.rounded_rectangle(
            (px0, py0, px0 + mw + pad_x * 2, py0 + mh + pad_y * 2),
            radius=12,
            fill=(12, 14, 22, 225),
            outline=(255, 215, 110, 240),
            width=3,
        )
        od.text((px0 + pad_x - mb[0], py0 + pad_y - mb[1]), mvp_txt, font=f_mvp, fill=(255, 232, 150, 255))

    canvas = Image.alpha_composite(canvas, overlay)
    out = BytesIO()
    canvas.convert("RGB").save(out, format="PNG", optimize=True)
    return out.getvalue()

def _select_live_frames(
    frames: list[TurnSnapshot],
    limit: int,
) -> tuple[list[TurnSnapshot], bool]:
    if len(frames) <= limit:
        return frames, False
    if limit <= 1:
        return [frames[-1]], True
    if limit == 2:
        return [frames[0], frames[-1]], True

    round_groups: dict[int, list[int]] = {}
    for index, frame in enumerate(frames[1:-1], start=1):
        round_groups.setdefault(frame.round_num, []).append(index)

    selected = {0, len(frames) - 1}
    remaining = limit - len(selected)
    groups = list(round_groups.values())
    if len(groups) > remaining:
        group_indices = [
            round(round_index * (len(groups) - 1) / max(1, remaining - 1))
            for round_index in range(remaining)
        ]
        groups = [groups[index] for index in dict.fromkeys(group_indices)]

    for group in groups:
        if remaining <= 0:
            break
        selected.add(group[0])
        remaining -= 1

    depth = 1
    while remaining > 0:
        added = False
        for group in round_groups.values():
            if depth < len(group):
                selected.add(group[depth])
                remaining -= 1
                added = True
                if remaining == 0:
                    break
        if not added:
            break
        depth += 1

    return [frames[index] for index in sorted(selected)], True


async def play_battle_live(
    channel: discord.abc.Messageable,
    owner_id: int,
    title: str,
    result: BattleResult,
    reward_text: str | None = None,
    post_view: OwnerView | None = None,
    raid_hp_state: tuple[int, int, int] | None = None,
) -> None:
    frames, trimmed = _select_live_frames(list(result.snapshots), MAX_LIVE_FRAMES)

    total_steps = len(frames) - 1

    vs_bytes: bytes | None = None
    try:
        vs_file = await generate_battle_vs_file(
            resolve_game(DEFAULT_GAME), result.players, result.enemies
        )
        if vs_file is not None:
            try:
                vs_file.fp.seek(0)
                vs_bytes = vs_file.fp.read()
            finally:
                vs_file.close()
    except Exception:
        vs_bytes = None

    final_snap = frames[-1]
    final_vs_bytes = vs_bytes
    if vs_bytes and final_snap.winner is not None and HAS_PIL:
        mvp_name: str | None = None
        mvp_dmg = 0
        if len(final_snap.players) > 1:
            top_p = max(
                final_snap.players,
                key=lambda p: getattr(p, "total_dmg_dealt", 0),
                default=None,
            )
            if top_p and getattr(top_p, "total_dmg_dealt", 0) > 0:
                mvp_name = top_p.name
                mvp_dmg = int(top_p.total_dmg_dealt)
        try:
            final_vs_bytes = await asyncio.to_thread(
                _stamp_vs_final_sync,
                vs_bytes,
                final_snap.winner,
                is_raid_ko=bool(reward_text and "LAST HIT:" in reward_text),
                mvp_name=mvp_name,
                mvp_dmg=mvp_dmg,
            )
        except Exception:
            final_vs_bytes = vs_bytes

    def make_vs_file(img_bytes: bytes | None = None) -> discord.File:
        data = vs_bytes if img_bytes is None else img_bytes
        return discord.File(fp=io.BytesIO(data), filename="battle_vs.png")

    def attach_vs(embed: discord.Embed) -> discord.Embed:
        if vs_bytes:
            embed.set_image(url="attachment://battle_vs.png")
        return embed

    live_view = BattleLiveView(owner_id)
    send_kwargs = {
        "embed": attach_vs(
            build_turn_embed(
                title,
                result,
                frames[0],
                0,
                trimmed,
                raid_hp_state=raid_hp_state,
            )
        ),
        "view": live_view,
    }
    if vs_bytes:
        send_kwargs["file"] = make_vs_file(vs_bytes)
    msg = await channel.send(**send_kwargs)
    live_view.message = msg

    was_skipped = False
    for idx, snap in enumerate(frames[1:], start=1):
        try:
            await asyncio.wait_for(live_view.skip_event.wait(), timeout=TURN_DELAY)
        except asyncio.TimeoutError:
            pass

        while not live_view.resume_event.is_set() and not live_view.skip_event.is_set():
            await live_view.resume_event.wait()

        if live_view.skip_event.is_set():
            was_skipped = True
            break

        if idx < total_steps:
            async with live_view.edit_lock:
                if live_view.skip_event.is_set():
                    was_skipped = True
                    break
                try:
                    await msg.edit(
                        embed=attach_vs(
                            build_turn_embed(
                                title,
                                result,
                                snap,
                                idx,
                                trimmed,
                                raid_hp_state=raid_hp_state,
                            )
                        )
                    )
                except discord.NotFound:
                    live_view.finished = True
                    live_view.stop()
                    return
                except discord.HTTPException:
                    continue

    final_embed = attach_vs(
        build_turn_embed(
            title,
            result,
            final_snap,
            total_steps,
            trimmed,
            reward_text,
            skipped=was_skipped,
            raid_hp_state=raid_hp_state,
        )
    )

    final_files = []
    if final_vs_bytes:
        final_files.append(make_vs_file(final_vs_bytes))

    async with live_view.edit_lock:
        live_view.finished = True
        live_view.stop()
        if post_view is not None:
            post_view.message = msg
        try:
            await msg.edit(embed=final_embed, attachments=final_files, view=post_view)
        except discord.NotFound:
            if post_view is not None:
                post_view.stop()
            return
        except discord.HTTPException:
            try:
                fallback_files = []
                if final_vs_bytes:
                    fallback_files.append(make_vs_file(final_vs_bytes))
                fallback_kwargs = {"embed": final_embed, "files": fallback_files}
                if post_view is not None:
                    fallback_kwargs["view"] = post_view
                sent = await channel.send(**fallback_kwargs)
                if post_view is not None:
                    post_view.message = sent
            except discord.HTTPException:
                if post_view is not None:
                    post_view.stop()

# ---------- Gacha Logic ----------
def get_game_banners(game: dict, selected_game_id: str | None = None) -> dict[str, dict]:
    banners = game.get("banners", {})
    if selected_game_id is None:
        return banners
    return {
        banner_id: banner
        for banner_id, banner in banners.items()
        if get_banner_game_id(banner) == selected_game_id
    }


def get_banner_game_id(banner: dict) -> str:
    return banner.get("game_id", DEFAULT_BANNER_GAME)


def get_default_banner_id(game: dict, selected_game_id: str | None = None) -> str | None:
    banners = get_game_banners(game, selected_game_id)
    if not banners:
        return None
    default_id = game.get("default_banner")
    if default_id in banners and (
        selected_game_id is None
        or get_banner_game_id(banners[default_id]) == selected_game_id
    ):
        return default_id
    return next(iter(banners))


def resolve_banner(
    game: dict,
    query: str | None,
    selected_game_id: str | None = None,
) -> tuple[str | None, dict | None]:
    banners = get_game_banners(game, selected_game_id)
    if not banners or not query:
        return None, None
    q = query.strip().lower()
    for bid, b in banners.items():
        if bid.lower() == q or b.get("name", "").lower() == q:
            return bid, b
        if q in [a.lower() for a in b.get("aliases", [])]:
            return bid, b
    for bid, b in banners.items():
        if q in bid.lower() or q in b.get("name", "").lower():
            return bid, b
    return None, None


def get_active_banner_selection(
    conn: sqlite3.Connection,
    user_id: int,
    game: dict,
) -> tuple[str, str]:
    banners = get_game_banners(game)
    row = conn.execute(
        "SELECT banner_id FROM active_banners WHERE user_id=? AND game=?",
        (user_id, game["id"]),
    ).fetchone()
    if row:
        stored_selection = row[0]
        if ":" in stored_selection:
            selected_game_id, banner_id = stored_selection.split(":", 1)
        else:
            banner_id = stored_selection
            selected_game_id = (
                get_banner_game_id(banners[banner_id]) if banner_id in banners
                else DEFAULT_BANNER_GAME
            )
        if (
            banner_id in banners
            and get_banner_game_id(banners[banner_id]) == selected_game_id
        ):
            return selected_game_id, banner_id

    banner_id = get_default_banner_id(game) or "standard"
    banner = banners.get(banner_id, {})
    return get_banner_game_id(banner), banner_id


def get_active_banner_id(conn: sqlite3.Connection, user_id: int, game: dict) -> str:
    return get_active_banner_selection(conn, user_id, game)[1]


def set_active_banner_id(
    conn: sqlite3.Connection,
    user_id: int,
    selected_game_id: str,
    banner_id: str,
) -> None:
    game = resolve_game(DEFAULT_GAME)
    banner = get_game_banners(game or {}).get(banner_id)
    if not banner or get_banner_game_id(banner) != selected_game_id:
        raise ValueError(f"Banner `{banner_id}` does not belong to game `{selected_game_id}`.")
    conn.execute(
        "INSERT OR REPLACE INTO active_banners (user_id, game, banner_id) VALUES (?, ?, ?)",
        (user_id, DEFAULT_GAME, f"{selected_game_id}:{banner_id}"),
    )


def get_banner_pity(conn: sqlite3.Connection, user_id: int, game_id: str, pity_group: str) -> tuple[int, int, int]:
    row = conn.execute(
        "SELECT pity_5, pity_4, guaranteed_5 FROM banner_pity WHERE user_id=? AND game=? AND pity_group=?",
        (user_id, game_id, pity_group),
    ).fetchone()
    if row:
        return row[0], row[1], row[2]
    conn.execute(
        "INSERT OR IGNORE INTO banner_pity (user_id, game, pity_group, pity_5, pity_4, guaranteed_5) VALUES (?, ?, ?, 0, 0, 0)",
        (user_id, game_id, pity_group),
    )
    return 0, 0, 0


def save_banner_pity(
    conn: sqlite3.Connection,
    user_id: int,
    game_id: str,
    pity_group: str,
    pity_5: int,
    pity_4: int,
    guaranteed_5: int,
) -> None:
    conn.execute(
        """
        INSERT OR REPLACE INTO banner_pity (user_id, game, pity_group, pity_5, pity_4, guaranteed_5)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (user_id, game_id, pity_group, pity_5, pity_4, guaranteed_5),
    )


def get_banner_rotation(
    conn: sqlite3.Connection,
    game_id: str,
    banner_id: str,
    banner: dict,
) -> tuple[list[str], int | None]:
    candidates = list(dict.fromkeys(banner.get("featured_5", [])))
    if banner.get("type") == "standard" or not candidates:
        return candidates, None

    now = datetime.now(timezone.utc)
    phase_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    phase_key = phase_start.isoformat()
    next_rotation_ts = int((phase_start + timedelta(days=1)).timestamp())

    row = conn.execute(
        "SELECT phase_start, featured_ids FROM banner_rotations WHERE game=? AND banner_id=?",
        (game_id, banner_id),
    ).fetchone()
    if row and row[0] == phase_key:
        try:
            featured_ids = json.loads(row[1])
        except json.JSONDecodeError:
            featured_ids = []
        if (
            isinstance(featured_ids, list)
            and 1 <= len(featured_ids) <= min(2, len(candidates))
            and all(isinstance(char_id, str) for char_id in featured_ids)
            and len(featured_ids) == len(set(featured_ids))
            and all(char_id in candidates for char_id in featured_ids)
        ):
            return featured_ids, next_rotation_ts

    featured_count = random.randint(1, min(2, len(candidates)))
    featured_ids = random.sample(candidates, featured_count)
    conn.execute(
        """
        INSERT INTO banner_rotations (game, banner_id, phase_start, featured_ids)
        VALUES (?, ?, ?, ?)
        ON CONFLICT (game, banner_id) DO UPDATE SET
            phase_start=excluded.phase_start,
            featured_ids=excluded.featured_ids
        """,
        (game_id, banner_id, phase_key, json.dumps(featured_ids)),
    )
    return featured_ids, next_rotation_ts


def roll_on_banner(
    conn,
    user_id: int,
    game: dict,
    banner_id: str | None = None,
    selected_game_id: str | None = None,
) -> dict:
    banners = get_game_banners(game)
    if not banners:
        return roll_one(conn, user_id, game)

    game_id = game["id"]
    _, active_banner_id = get_active_banner_selection(conn, user_id, game)
    bid = banner_id if (banner_id and banner_id in banners) else active_banner_id
    banner = banners[bid]
    selected_game_id = selected_game_id or get_banner_game_id(banner)
    if get_banner_game_id(banner) != selected_game_id:
        raise ValueError(f"Banner `{bid}` does not belong to game `{selected_game_id}`.")
    pity_group = banner.get("pity_group", bid)

    cfg = game["pity"]
    hard_5 = cfg.get("hard_5", 90)
    soft_5 = cfg.get("soft_5", 74)
    base_5 = cfg.get("base_5", 0.006)
    soft_step_5 = cfg.get("soft_step_5", 0.06)
    hard_4 = cfg.get("hard_4", 10)
    base_4 = cfg.get("base_4", 0.051)

    pity_5, pity_4, guaranteed_5 = get_banner_pity(conn, user_id, game_id, pity_group)
    pity_5 += 1

    if pity_5 >= hard_5:
        rate_5 = 1.0
    elif pity_5 >= soft_5:
        rate_5 = min(1.0, base_5 + (pity_5 - soft_5 + 1) * soft_step_5)
    else:
        rate_5 = base_5

    roll = random.random()
    chars = [
        char for char in game.get("characters", [])
        if character_game_id(char) == selected_game_id
    ]
    char_by_id = {c["id"]: c for c in chars}
    rotating_featured_ids, _ = get_banner_rotation(conn, game_id, bid, banner)
    featured_5 = [char_by_id[cid] for cid in rotating_featured_ids if cid in char_by_id]
    std_ids = banner.get("standard_5") or game.get("standard_5", [])
    standard_5 = [char_by_id[cid] for cid in std_ids if cid in char_by_id]
    if not standard_5:
        standard_5 = [c for c in chars if c["rarity"] == 5 and c.get("pool") == "standard"]
    pool_5_any = featured_5 or standard_5 or [c for c in chars if c["rarity"] == 5]
    pool_4 = [c for c in chars if c["rarity"] == 4]
    if pool_4:
        pity_4 += 1
    fillers = game.get("filler_3", [])

    if roll < rate_5 and pool_5_any:
        hit_pity = pity_5
        pity_5 = 0
        if banner.get("has_5050") and featured_5 and standard_5:
            if guaranteed_5 == 1 or random.random() < 0.5:
                chosen = random.choice(featured_5)
                status = "Guaranteed Featured" if guaranteed_5 == 1 else "Won 50/50!"
                guaranteed_5 = 0
            else:
                chosen = random.choice(standard_5)
                status = "Lost 50/50 — next 5★ guaranteed!"
                guaranteed_5 = 1
        elif featured_5:
            chosen = random.choice(featured_5)
            status = "Featured 5★"
            guaranteed_5 = 0
        else:
            chosen = random.choice(standard_5 or pool_5_any)
            status = "Standard 5★" if not banner.get("has_5050") else "5★ Pull"

        copies = add_character(conn, user_id, game_id, chosen["id"])
        overflow_jades, overflow_shards = 0, 0
        if copies > MAX_COPIES:
            overflow_jades, overflow_shards = OVERFLOW_REWARDS[5]
            add_jades(conn, user_id, game_id, overflow_jades)
            add_item(conn, user_id, game_id, SHARD_ITEM, overflow_shards)
            status += " (V6 Max Overflow)"

        result = {
            "type": "character",
            "char": chosen,
            "copies": copies,
            "pity_used": hit_pity,
            "status": status,
            "overflow_jades": overflow_jades,
            "overflow_shards": overflow_shards,
            "banner_id": bid,
        }
    elif pool_4 and (pity_4 >= hard_4 or roll < rate_5 + base_4):
        pity_4 = 0
        chosen = random.choice(pool_4)
        copies = add_character(conn, user_id, game_id, chosen["id"])
        overflow_jades, overflow_shards = 0, 0
        if copies > MAX_COPIES:
            overflow_jades, overflow_shards = OVERFLOW_REWARDS[4]
            add_jades(conn, user_id, game_id, overflow_jades)
            add_item(conn, user_id, game_id, SHARD_ITEM, overflow_shards)
            status = "V6 Max Overflow"
        else:
            status = "4★ Pull" if copies == 1 else f"Duplicate (V{min(copies - 1, MAX_EIDOLON)})"

        result = {
            "type": "character",
            "char": chosen,
            "copies": copies,
            "pity_used": pity_5,
            "status": status,
            "overflow_jades": overflow_jades,
            "overflow_shards": overflow_shards,
            "banner_id": bid,
        }
    else:
        item_name = random.choice(fillers) if fillers else SHARD_ITEM
        total_qty = add_item(conn, user_id, game_id, item_name, 1)
        result = {
            "type": "filler",
            "name": item_name,
            "qty": total_qty,
            "rarity": 3,
            "pity_used": pity_5,
            "overflow_jades": 0,
            "overflow_shards": 0,
            "banner_id": bid,
        }

    save_banner_pity(conn, user_id, game_id, pity_group, pity_5, pity_4, guaranteed_5)
    return result

def roll_one(conn, user_id: int, game: dict) -> dict:
    game_id = game["id"]
    cfg = game["pity"]
    pity_5, pity_4, guaranteed_5 = get_pity(conn, user_id, game_id)

    pity_5 += 1
    pity_4 += 1

    if pity_5 >= cfg["hard_5"]:
        rate_5 = 1.0
    elif pity_5 >= cfg["soft_5"]:
        rate_5 = min(1.0, cfg["base_5"] + (pity_5 - cfg["soft_5"] + 1) * cfg["soft_step_5"])
    else:
        rate_5 = cfg["base_5"]

    roll = random.random()
    chars = game.get("characters", [])
    featured = next((c for c in chars if c["id"] == game.get("featured_5")), None)
    standard_5 = [c for c in chars if c["rarity"] == 5 and c.get("pool") == "standard"]
    pool_5_any = [c for c in chars if c["rarity"] == 5]
    pool_4 = [c for c in chars if c["rarity"] == 4]
    fillers = game.get("filler_3", [])

    if roll < rate_5 and pool_5_any:
        hit_pity = pity_5
        pity_5 = 0
        if featured and standard_5:
            if guaranteed_5 == 1 or random.random() < 0.5:
                chosen = featured
                status = "Guaranteed Featured" if guaranteed_5 == 1 else "Won 50/50!"
                guaranteed_5 = 0
            else:
                chosen = random.choice(standard_5)
                status = "Lost 50/50 — next 5★ guaranteed!"
                guaranteed_5 = 1
        elif featured:
            chosen = featured
            status = "Featured 5★"
            guaranteed_5 = 0
        else:
            chosen = random.choice(standard_5 or pool_5_any)
            status = "5★ Pull"
            guaranteed_5 = 0

        copies = add_character(conn, user_id, game_id, chosen["id"])
        overflow_jades, overflow_shards = 0, 0
        if copies > MAX_COPIES:
            overflow_jades, overflow_shards = OVERFLOW_REWARDS[5]
            add_jades(conn, user_id, game_id, overflow_jades)
            add_item(conn, user_id, game_id, SHARD_ITEM, overflow_shards)
            status += " (V6 Max Overflow)"

        result = {
            "type": "character",
            "char": chosen,
            "copies": copies,
            "pity_used": hit_pity,
            "status": status,
            "overflow_jades": overflow_jades,
            "overflow_shards": overflow_shards,
        }
    elif pool_4 and (pity_4 >= cfg["hard_4"] or roll < rate_5 + cfg["base_4"]):
        pity_4 = 0
        chosen = random.choice(pool_4)
        copies = add_character(conn, user_id, game_id, chosen["id"])
        overflow_jades, overflow_shards = 0, 0
        if copies > MAX_COPIES:
            overflow_jades, overflow_shards = OVERFLOW_REWARDS[4]
            add_jades(conn, user_id, game_id, overflow_jades)
            add_item(conn, user_id, game_id, SHARD_ITEM, overflow_shards)
            status = "V6 Max Overflow"
        else:
            status = "4★ Pull" if copies == 1 else f"Duplicate (V{min(copies - 1, MAX_EIDOLON)})"

        result = {
            "type": "character",
            "char": chosen,
            "copies": copies,
            "pity_used": pity_5,
            "status": status,
            "overflow_jades": overflow_jades,
            "overflow_shards": overflow_shards,
        }
    else:
        item_name = random.choice(fillers) if fillers else SHARD_ITEM
        total_qty = add_item(conn, user_id, game_id, item_name, 1)
        result = {
            "type": "filler",
            "name": item_name,
            "qty": total_qty,
            "rarity": 3,
            "pity_used": pity_5,
            "overflow_jades": 0,
            "overflow_shards": 0,
        }

    conn.execute(
        "UPDATE pity SET pity_5=?, pity_4=?, guaranteed_5=? WHERE user_id=? AND game=?",
        (pity_5, pity_4, guaranteed_5, user_id, game_id),
    )
    return result


def build_character_embed(
    char: dict,
    footer_text: str,
    copies: int | None = None,
    level: int = 1,
    ascension: int | None = None,
    use_element_color: bool = False,
    show_eidolon_bonus: bool = False,
) -> tuple[discord.Embed, discord.File | None]:
    stars = "★" * char["rarity"]
    color = (
        ELEMENT_COLORS.get(char["element"], RARITY_COLORS[char["rarity"]])
        if use_element_color
        else RARITY_COLORS[char["rarity"]]
    )
    el = normalize_element(char.get("element")) or char["element"]
    desc_line = f"Game: **{game_display_name(character_game_id(char))}**\n"
    desc_line += f"Element: {el_icon(el)} **{el}**"
    if char.get("path"):
        desc_line += f" | Path: **{char['path']}**"
    desc_line += f"\nRole: **{char.get('role') or 'Unassigned'}**"
    weak_list = ELEMENT_WEAK_VS.get(el, [])
    if weak_list:
        desc_line += f"\nWeak vs.: {format_element_list(weak_list)}"

    st = compute_stats(char, copies=copies, level=level, ascension=ascension) if copies is not None else None
    tags = []
    if st is not None:
        tags.append(f"Lv.{st['level']}")
        tags.append(f"A{st['ascension']}")
        if copies > 1:
            tags.append(f"V{st['eidolon']}")
    tag_text = f" • {' '.join(tags)}" if tags else ""

    embed = discord.Embed(
        title=f"{stars} {char['name']}{tag_text}",
        description=desc_line,
        color=color,
    )

    if st is not None:
        if copies > 1 or st["level"] > 1 or st["ascension"] > 0:
            stats_name = f"Combat Stats (Lv.{st['level']} • A{st['ascension']} • V{st['eidolon']})"
            stats_val = (
                f"{ICONS['hp']} HP `{st['hp']}` *({char['hp']})* • {ICONS['atk']} ATK `{st['atk']}` *({char['atk']})*\n"
                f"{ICONS['def']} DEF `{st['def']}` *({char['def']})* • {ICONS['spd']} SPD `{st['spd']}` *({char['spd']})*"
            )
        else:
            stats_name = "Base Stats (Lv.1 • A0 • V0)"
            stats_val = (
                f"{ICONS['hp']} HP `{char['hp']}` • {ICONS['atk']} ATK `{char['atk']}` • "
                f"{ICONS['def']} DEF `{char['def']}` • {ICONS['spd']} SPD `{char['spd']}`"
            )

        if show_eidolon_bonus:
            base_cr = round(DEFAULT_CRIT_RATE * 100)
            base_cd = round(DEFAULT_CRIT_DMG * 100)
            eb = st["eidolon_bonus"]
            cr_bonus = round(eb["crit_rate"] * 100)
            cd_bonus = round(eb["crit_dmg"] * 100)
            total_cr = min(100, base_cr + cr_bonus)
            total_cd = base_cd + cd_bonus
            cr_note = f" *(+{cr_bonus}%)*" if cr_bonus > 0 else ""
            cd_note = f" *(+{cd_bonus}%)*" if cd_bonus > 0 else ""
            stats_val += (
                f"\n{ICONS['target']} CRIT Rate `{total_cr}%`{cr_note} • "
                f"{ICONS['ult']} CRIT DMG `{total_cd}%`{cd_note}"
            )
    else:
        stats_name = "Base Stats"
        stats_val = (
            f"{ICONS['hp']} HP `{char['hp']}` • {ICONS['atk']} ATK `{char['atk']}` • "
            f"{ICONS['def']} DEF `{char['def']}` • {ICONS['spd']} SPD `{char['spd']}`"
        )

    embed.add_field(name=stats_name, value=stats_val, inline=False)

    if show_eidolon_bonus and st is not None:
        cur_eid = st["eidolon"]
        eb = st["eidolon_bonus"]
        eid_lines = [
            f"**Active (V{cur_eid}):** {format_eidolon_bonuses(eb)}"
            if cur_eid > 0
            else "**Active (V0):** None"
        ]
        if cur_eid < MAX_EIDOLON:
            nxt_eb = get_eidolon_bonus(char, cur_eid + 1)
            eid_lines.append(f"**Next (V{cur_eid + 1}):** {format_eidolon_bonuses(nxt_eb, prev=eb)}")
        else:
            eid_lines.append("**Max Vestige Reached (V6)**")
        embed.add_field(name=f"{ICONS['star']} Vestige Bonus", value="\n".join(eid_lines), inline=False)

    embed.add_field(name=f"{ICONS['skill']} Skill", value=format_ability(char.get("skill"), title_only=True), inline=False)
    embed.add_field(name=f"{ICONS['ult']} Ultimate", value=format_ability(char.get("ultimate"), title_only=True), inline=False)
    embed.set_footer(text=footer_text)

    icon = char.get("icon") or ""
    if icon.startswith("http"):
        embed.set_thumbnail(url=icon)

    file_obj = _create_character_card_file(char)
    if file_obj:
        embed.set_image(url=f"attachment://{file_obj.filename}")

    return embed, file_obj

def execute_pull_one(
    user: discord.abc.User, game: dict
) -> tuple[discord.Embed | None, discord.File | None, str | None]:
    if not game.get("characters"):
        return None, None, f"**{game['name']}** has no characters yet. Add entries to `games/{game['id']}.json` and restart."

    banners = get_game_banners(game)
    use_banners = bool(banners)

    with sqlite3.connect(DB_PATH) as conn:
        jades = get_jades(conn, user.id, game["id"])
        if jades < PULL_COST:
            conn.commit()
            return (
                None,
                None,
                f"Not enough Jades! Need {ICONS['jade']} **`{PULL_COST}`**, "
                f"you have {ICONS['jade']} **`{jades:,}`**. "
                f"Earn more with `{PREFIX}daily`, `{PREFIX}floor <num>`, or `{PREFIX}tower <num>`.",
            )

        add_jades(conn, user.id, game["id"], -PULL_COST)
        track_quest(conn, user.id, game["id"], "pull_count", 1)
        track_quest(conn, user.id, game["id"], "invest_action", 1)

        selected_game_id = DEFAULT_BANNER_GAME
        if use_banners:
            selected_game_id, bid = get_active_banner_selection(conn, user.id, game)
            banner_cfg = banners[bid]
            banner_name = banner_cfg["name"]
            pity_group = banner_cfg.get("pity_group", bid)
            result = roll_on_banner(conn, user.id, game, bid, selected_game_id)
            pity_5, pity_4, _ = get_banner_pity(conn, user.id, game["id"], pity_group)
        else:
            banner_name = game["name"]
            result = roll_one(conn, user.id, game)
            pity_5, pity_4, _ = get_pity(conn, user.id, game["id"])

        new_jades = get_jades(conn, user.id, game["id"])
        level = 1
        if result["type"] == "character":
            row = conn.execute(
                "SELECT COALESCE(level, 1) FROM inventory WHERE user_id=? AND game=? AND char_id=?",
                (user.id, game["id"], result["char"]["id"]),
            ).fetchone()
            level = row[0] if row else 1
        conn.commit()

    if result["type"] == "filler":
        has_4_star_pool = any(
            char.get("rarity") == 4
            and (not use_banners or character_game_id(char) == selected_game_id)
            for char in game.get("characters", [])
        )
        pity_4_display = (
            f"{pity_4}/{game['pity']['hard_4']}" if has_4_star_pool else "N/A"
        )
        embed = discord.Embed(
            title=f"{ICONS['shard']} ★★★ {result['name']}",
            description=f"Added to inventory (**×{result['qty']}** owned)",
            color=RARITY_COLORS[3],
        )
        embed.set_footer(
            text=(
                f"{user.display_name} • {banner_name} • Jades left: {new_jades:,} • "
                f"5★ Pity: {pity_5}/{game['pity']['hard_5']} | 4★ Pity: {pity_4_display}"
            )
        )
        return embed, None, None

    c = result["char"]
    tag = "NEW!" if result["copies"] == 1 else f"Copy #{result['copies']}"
    embed, file_obj = build_character_embed(
        c,
        (
            f"{user.display_name} • {banner_name} • {tag} • {result['status']} • "
            f"Jades left: {new_jades:,} • 5★ Pity: {pity_5}/{game['pity']['hard_5']}"
        ),
        copies=result["copies"],
        level=level,
    )
    if result["overflow_jades"] > 0:
        embed.add_field(
            name=f"{ICONS['jade']} V6 Overflow Refund",
            value=(
                f"{ICONS['jade']} +**`{result['overflow_jades']}`** Jades • "
                f"{ICONS['shard']} +**`{result['overflow_shards']}`** {SHARD_ITEM}"
            ),
            inline=False,
        )
    return embed, file_obj, None


def execute_pull_ten(
    user: discord.abc.User, game: dict
) -> tuple[discord.Embed | None, discord.File | None, str | None]:
    if not game.get("characters"):
        return None, None, f"**{game['name']}** has no characters yet. Add entries to `games/{game['id']}.json` and restart."

    banners = get_game_banners(game)
    use_banners = bool(banners)

    with sqlite3.connect(DB_PATH) as conn:
        jades = get_jades(conn, user.id, game["id"])
        if jades < PULL10_COST:
            conn.commit()
            return (
                None,
                None,
                f"Not enough Jades! Need {ICONS['jade']} **`{PULL10_COST:,}`**, "
                f"you have {ICONS['jade']} **`{jades:,}`** ({ICONS['ticket']} `{jades // PULL_COST}` single pulls available). "
                f"Earn more with `{PREFIX}daily`, `{PREFIX}floor <num>`, or `{PREFIX}tower <num>`.",
            )

        add_jades(conn, user.id, game["id"], -PULL10_COST)
        track_quest(conn, user.id, game["id"], "pull_count", 10)
        track_quest(conn, user.id, game["id"], "invest_action", 1)

        if use_banners:
            selected_game_id, bid = get_active_banner_selection(conn, user.id, game)
            banner_cfg = banners[bid]
            banner_name = banner_cfg["name"]
            pity_group = banner_cfg.get("pity_group", bid)
            has_5050 = bool(banner_cfg.get("has_5050"))
            results = [
                roll_on_banner(conn, user.id, game, bid, selected_game_id)
                for _ in range(10)
            ]
            pity_5, _, guaranteed_5 = get_banner_pity(conn, user.id, game["id"], pity_group)
        else:
            banner_name = game["name"]
            has_5050 = True
            results = [roll_one(conn, user.id, game) for _ in range(10)]
            pity_5, _, guaranteed_5 = get_pity(conn, user.id, game["id"])

        new_jades = get_jades(conn, user.id, game["id"])
        conn.commit()

    lines, best_char, best_rarity = [], None, 0
    total_refund_jades, total_refund_shards = 0, 0
    for r in results:
        if r["type"] == "character":
            c = r["char"]
            if r["overflow_jades"] > 0:
                total_refund_jades += r["overflow_jades"]
                total_refund_shards += r["overflow_shards"]
                dup = (
                    f"V6+ *(+{r['overflow_jades']} {ICONS['jade']}, "
                    f"+{r['overflow_shards']} {ICONS['shard']})*"
                )
            else:
                dup = "NEW" if r["copies"] == 1 else f"V{min(r['copies'] - 1, MAX_EIDOLON)}"
            status_tag = f" • `{r['status']}`" if c["rarity"] == 5 and r.get("status") else ""
            lines.append(f"`{'★' * c['rarity']}` {el_icon(c['element'])} **{c['name']}** — {dup}{status_tag}")
            if c["rarity"] >= best_rarity:
                best_rarity, best_char = c["rarity"], c
        else:
            lines.append(f"`★★★` {ICONS['shard']} {r['name']}")

    embed = discord.Embed(
        title=f"{ICONS['pull10']} 10x Warp Results — {banner_name}",
        description="\n".join(lines),
        color=RARITY_COLORS.get(best_rarity, RARITY_COLORS[3]),
    )
    if total_refund_jades > 0:
        embed.add_field(
            name=f"{ICONS['jade']} Total V6 Overflow Refunds",
            value=(
                f"{ICONS['jade']} +**`{total_refund_jades}`** Jades • "
                f"{ICONS['shard']} +**`{total_refund_shards}`** {SHARD_ITEM}"
            ),
            inline=False,
        )
    g_txt = f" • Guaranteed: {'Yes' if guaranteed_5 else 'No'}" if has_5050 else " • Standard Pool"
    embed.set_footer(
        text=(
            f"{user.display_name} • Jades left: {new_jades:,} • "
            f"5★ Pity: {pity_5}/{game['pity']['hard_5']}{g_txt}"
        )
    )

    file_obj = None
    if best_char:
        icon = best_char.get("icon") or ""
        if icon.startswith("http"):
            embed.set_thumbnail(url=icon)
        file_obj = _create_character_card_file(best_char)
        if file_obj:
            embed.set_image(url=f"attachment://{file_obj.filename}")

    return embed, file_obj, None

class PullAgainView(OwnerView):
    def __init__(self, owner_id: int, game_id: str, disable_on_click: bool = True):
        super().__init__(owner_id, timeout=VIEW_TIMEOUT)
        self.game_id = game_id
        self.disable_on_click = disable_on_click
        self.busy = False

    async def _run_pull(self, interaction: discord.Interaction, count: int) -> None:
        if self.busy:
            await interaction.response.defer()
            return
        await interaction.response.defer()
        game = resolve_game(self.game_id)
        if not game:
            await interaction.followup.send(f"Unknown game `{self.game_id}`.", ephemeral=True)
            return

        if count == 10:
            embed, file_obj, err = execute_pull_ten(interaction.user, game)
        else:
            embed, file_obj, err = execute_pull_one(interaction.user, game)

        if err:
            await interaction.followup.send(err, ephemeral=True)
            return

        new_view = PullAgainView(self.owner_id, self.game_id, disable_on_click=True)
        kwargs = {"embed": embed, "view": new_view}
        if file_obj is not None:
            kwargs["file"] = file_obj

        if self.disable_on_click:
            self.busy = True
            disable_all_buttons(self)
            self.stop()
            await interaction.edit_original_response(view=self)
            new_view.message = await interaction.followup.send(**kwargs, wait=True)
        else:
            new_view.message = await interaction.followup.send(**kwargs, wait=True)

    @discord.ui.button(
        label=f"Pull 1x ({PULL_COST})",
        style=discord.ButtonStyle.primary,
        emoji=btn_emoji("pull1"),
    )
    async def pull1_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._run_pull(interaction, 1)

    @discord.ui.button(
        label=f"Pull 10x ({PULL10_COST:,})",
        style=discord.ButtonStyle.success,
        emoji=btn_emoji("pull10"),
    )
    async def pull10_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._run_pull(interaction, 10)


# ---------- Roster Builder & Interactive View ----------
def filter_roster_owned(
    owned: list[tuple[dict, int, int, int]],
    element_filter: str | None = None,
    vestige_filter: int | None = None,
) -> list[tuple[dict, int, int, int]]:
    filtered: list[tuple[dict, int, int, int]] = []
    for row in owned:
        char, copies, _, _ = row
        if (
            element_filter is not None
            and normalize_element(char.get("element")) != element_filter
        ):
            continue
        vestige = min(max(0, int(copies) - 1), MAX_EIDOLON)
        if vestige_filter is not None and vestige != vestige_filter:
            continue
        filtered.append(row)
    return filtered


def build_roster_embed(
    user: discord.abc.User,
    game: dict,
    page: int = 1,
    show_missing: bool = False,
    element_filter: str | None = None,
    vestige_filter: int | None = None,
) -> tuple[discord.Embed | None, int, int]:
    all_chars = game.get("characters", [])
    char_map = {c["id"]: c for c in all_chars}

    with sqlite3.connect(DB_PATH) as conn:
        char_rows = conn.execute(
            "SELECT char_id, copies, COALESCE(level, 1), COALESCE(ascension, 0) FROM inventory WHERE user_id=? AND game=?",
            (user.id, game["id"]),
        ).fetchall()
        item_rows = conn.execute(
            "SELECT item_name, qty FROM item_inventory WHERE user_id=? AND game=? AND qty > 0 ORDER BY item_name ASC",
            (user.id, game["id"]),
        ).fetchall()
        slot_by_char = {
            cid: slot for slot, cid in get_team_rows(conn, user.id, game["id"])
        }
        jades = get_jades(conn, user.id, game["id"])
        conn.commit()

    all_owned = [
        (char_map[cid], copies, max(1, min(MAX_LEVEL, lvl)), int(raw_asc))
        for cid, copies, lvl, raw_asc in char_rows
        if cid in char_map
    ]
    owned_ids = {c["id"] for c, _, _, _ in all_owned}

    if show_missing:
        missing = [c for c in all_chars if c["id"] not in owned_ids]
        missing.sort(key=lambda c: (-c["rarity"], c["name"]))
        if not missing:
            embed = discord.Embed(
                title=f"{ICONS['trophy']} {user.display_name}'s Missing — {game['name']}",
                description=f"You own every character in **{game['name']}** ({len(all_chars)}/{len(all_chars)})!",
                color=0x2ECC71,
            )
            embed.set_footer(text=f"Collected: {len(all_owned)}/{len(all_chars)}")
            return embed, 1, 1

        per_page = 15
        total_pages = max(1, (len(missing) + per_page - 1) // per_page)
        page = max(1, min(page, total_pages))
        chunk = missing[(page - 1) * per_page : page * per_page]

        lines = []
        for c in chunk:
            extra = f" / {c['path']}" if c.get("path") else ""
            lines.append(
                f"`{'★' * c['rarity']}` {el_icon(c['element'])} **{c['name']}** ({c['element']}{extra})"
            )

        embed = discord.Embed(
            title=f"{ICONS['box']} {user.display_name}'s Missing — {game['name']}",
            description="\n\n".join(lines)[:4000],
            color=0x95A5A6,
        )
        embed.set_footer(text=f"Page {page}/{total_pages} • Collected: {len(all_owned)}/{len(all_chars)}")
        return embed, page, total_pages

    if not all_owned and not item_rows:
        return None, 1, 1

    owned = filter_roster_owned(all_owned, element_filter, vestige_filter)
    owned.sort(key=lambda x: (-x[0]["rarity"], -x[2], x[0]["name"]))
    total_copies = sum(copies for _, copies, _, _ in all_owned)
    filter_labels = []
    if element_filter is not None:
        filter_labels.append(element_filter)
    if vestige_filter is not None:
        filter_labels.append(f"V{vestige_filter}")
    filter_summary = " • ".join(filter_labels)

    per_page = 5
    total_pages = max(1, (len(owned) + per_page - 1) // per_page)
    page = max(1, min(page, total_pages))
    chunk = owned[(page - 1) * per_page : page * per_page]

    lines = []
    for c, copies, lvl, asc in chunk:
        stars = "★" * c["rarity"]
        st = compute_stats(c, copies=copies, level=lvl, ascension=asc)
        extra = f" / {c['path']}" if c.get("path") else ""
        team_tag = f" • **[Slot {slot_by_char[c['id']]}]**" if c["id"] in slot_by_char else ""
        skill_name = get_ability_name(c.get("skill"))
        ult_name = get_ability_name(c.get("ultimate"))
        safe_team_tag = team_tag.replace("[Slot ", "[Slot\u00a0")
        lines.append(
            f"`{stars}` {el_icon(c['element'])} **{c['name']}** — `Lv.{st['level']}` `V{st['eidolon']}`{safe_team_tag}\n"
            f"└ {c['element']}{extra} · `{copies}x`\n"
            f"└ {ICONS['hp']} `{st['hp']}` · {ICONS['atk']} `{st['atk']}` · {ICONS['def']} `{st['def']}` · {ICONS['spd']} `{st['spd']}`\n"
            f"└ {ICONS['skill']} {skill_name} | {ICONS['ult']} {ult_name}"
        )

    embed = discord.Embed(
        title=(
            f"{ICONS['box']} {user.display_name}'s {game['name']} Roster"
            + (f" — {filter_summary}" if filter_summary else "")
        ),
        description=(
            "\n\n".join(lines)
            if lines
            else (
                f"No owned characters match **{filter_summary}**."
                if filter_summary
                else "No characters pulled yet—only 3★ items so far."
            )
        ),
        color=0x2ECC71,
    )
    total_shards = sum(qty for _, qty in item_rows)
    collection_summary = (
        f"{ICONS['box']} Matches: `{len(owned)}` • "
        f"Total owned: `{len(all_owned)}/{len(all_chars)}` unique • `{total_copies}` copies"
        if filter_summary
        else f"{ICONS['box']} `{len(all_owned)}/{len(all_chars)}` unique • `{total_copies}` copies"
    )
    embed.add_field(
        name=f"{ICONS['wallet']} Collection & Wallet",
        value=(
            f"{collection_summary}\n"
            f"{ICONS['jade']} Jades: **`{jades:,}`** • {ICONS['shard']} Shards: **`{total_shards:,}`**"
        ),
        inline=False,
    )
    if item_rows:
        items_text = "\n".join(
            f"{ICONS['shard']} **{name}** × `{qty}`" for name, qty in item_rows
        )
        embed.add_field(
            name=f"{ICONS['bag']} Items / 3★ Shards",
            value=items_text[:1024],
            inline=False,
        )

    if chunk and (chunk[0][0].get("icon") or "").startswith("http"):
        embed.set_thumbnail(url=chunk[0][0]["icon"])

    embed.set_footer(
        text=f"Page {page}/{total_pages} • Level up: {PREFIX}level <name> max • Details: {PREFIX}view <name>"
    )
    return embed, page, total_pages


class RosterView(OwnerView):
    def __init__(
        self,
        owner_id: int,
        game_id: str,
        page: int,
        total_pages: int,
        show_missing: bool = False,
        element_filter: str | None = None,
        vestige_filter: int | None = None,
    ):
        super().__init__(owner_id, timeout=VIEW_TIMEOUT)
        self.game_id = game_id
        self.page = page
        self.total_pages = total_pages
        self.show_missing = show_missing
        self.element_filter = element_filter
        self.vestige_filter = vestige_filter
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        self.prev_btn.disabled = self.page <= 1
        self.page_btn.label = f"{self.page}/{self.total_pages}"
        self.next_btn.disabled = self.page >= self.total_pages
        has_filters = (
            self.element_filter is not None or self.vestige_filter is not None
        )
        if has_filters:
            self.toggle_btn.label = "Filtered"
            self.toggle_btn.style = discord.ButtonStyle.secondary
        elif self.show_missing:
            self.toggle_btn.label = "Owned"
            self.toggle_btn.style = discord.ButtonStyle.primary
        else:
            self.toggle_btn.label = "Missing"
            self.toggle_btn.style = discord.ButtonStyle.secondary
        self.toggle_btn.disabled = has_filters

    async def _render(self, interaction: discord.Interaction) -> None:
        game = resolve_game(self.game_id)
        if not game:
            await interaction.response.send_message(f"Unknown game `{self.game_id}`.", ephemeral=True)
            return
        embed, cur_page, total_pages = build_roster_embed(
            interaction.user,
            game,
            page=self.page,
            show_missing=self.show_missing,
            element_filter=self.element_filter,
            vestige_filter=self.vestige_filter,
        )
        if embed is None:
            disable_all_buttons(self)
            await interaction.response.edit_message(content="Your roster is empty.", embed=None, view=self)
            return
        self.page = cur_page
        self.total_pages = total_pages
        self._sync_buttons()
        await interaction.response.edit_message(embed=embed, view=self)

    @discord.ui.button(label="◀", style=discord.ButtonStyle.secondary)
    async def prev_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.page = max(1, self.page - 1)
        await self._render(interaction)

    @discord.ui.button(label="1/1", style=discord.ButtonStyle.secondary, disabled=True)
    async def page_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer()

    @discord.ui.button(label="▶", style=discord.ButtonStyle.secondary)
    async def next_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.page += 1
        await self._render(interaction)

    @discord.ui.button(label="Missing", style=discord.ButtonStyle.secondary)
    async def toggle_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.show_missing = not self.show_missing
        self.page = 1
        await self._render(interaction)

def build_tower_list_embed(
    cycle_id: int,
    next_reset_ts: int,
    towers: list[dict],
    clears: set[tuple[int, str]],
    used_replays: int,
    page: int = 1,
) -> discord.Embed:
    per_page = 6
    total_pages = max(1, (len(towers) + per_page - 1) // per_page)
    page = max(1, min(page, total_pages))
    chunk = towers[(page - 1) * per_page : page * per_page]

    lines = []
    for t in chunk:
        tnum = t["tower"]
        marks = " ".join(
            f"{TOWER_DIFFICULTIES[d]['short']}:{ICONS['cleared'] if (tnum, d) in clears else ICONS['pending']}"
            for d in TOWER_DIFFICULTY_ORDER
        )
        enemy_preview = ", ".join(f"{el_icon(e['element'])} {e['name']}" for e in t["enemies"])
        lines.append(
            f"**Tower {tnum}** — {t['name']} ({ICONS['enemy']} {len(t['enemies'])})\n"
            f"└ {marks}\n"
            f"└ Enemies: {enemy_preview}"
        )

    tower_body = ("\n\n" + "\n\n".join(lines)) if lines else ""
    embed = discord.Embed(
        title=f"{ICONS['tower']} Battle Towers — Season #{cycle_id + 1}",
        description=(
            f"Progress: **`{len(clears)}/{TOWER_TOTAL_CLEARS}`** • "
            f"Reset: <t:{next_reset_ts}:R>{tower_body}"
        ),
        color=0x9B59B6,
    )

    embed.set_footer(
        text=(
            f"Page {page}/{total_pages} • Paid tower replays today: {used_replays}/{MAX_PAID_REPLAYS} • "
            f"Choose tower in dropdown button or type {PREFIX}tower <1-12> [easy|medium|hard|impossible]"
        )
    )
    return embed


def build_tower_detail_embed(
    cycle_id: int,
    next_reset_ts: int,
    tower: dict,
    clears: set[tuple[int, str]],
    used_replays: int,
) -> discord.Embed:
    tnum = tower["tower"]
    enemy_lines = []
    for e in tower["enemies"]:
        el = normalize_element(e.get("element")) or e["element"]
        weak_list = ", ".join(f"{el_icon(w)} {w}" for w in ELEMENT_WEAK_VS.get(el, [])) or "-"
        enemy_lines.append(
            f"{el_icon(el)} **{e['name']}** ({el}) • Weak: {weak_list}\n"
            f"└ {ICONS['skill']} {get_ability_name(e.get('skill'))} | {ICONS['ult']} {get_ability_name(e.get('ultimate'))}"
        )

    diff_lines = []
    for d in TOWER_DIFFICULTY_ORDER:
        cfg = TOWER_DIFFICULTIES[d]
        done = (tnum, d) in clears
        mark = ICONS["cleared"] if done else ICONS["pending"]
        if done:
            rj, rs = tower_replay_reward(tnum, d)
            rew = f"{ICONS['replay']} Replay: {ICONS['jade']} `{rj}` • {ICONS['shard']} `{rs}`"
        else:
            fj, fs = tower_first_clear_reward(tnum, d)
            rew = f"{ICONS['trophy']} First Clear: {ICONS['jade']} `{fj}` • {ICONS['shard']} `{fs}`"
        sample = scale_tower_enemy_stats(tower["enemies"][0], tnum, d) if tower["enemies"] else {"hp": 0, "atk": 0}
        diff_lines.append(
            f"{mark} {cfg['emoji']} **{cfg['label']}** — {rew} *(~{sample['hp']} HP / {sample['atk']} ATK)*"
        )

    embed = discord.Embed(
        title=f"{ICONS['tower']} Tower {tnum}: {tower['name']} — Season #{cycle_id + 1}",
        description=(
            f"Mode: {ICONS['team']} `TEAM (4 vs {len(tower['enemies'])})` • "
            f"Reset: <t:{next_reset_ts}:R>"
        ),
        color=0x9B59B6,
    )
    embed.add_field(
        name=f"{ICONS['enemy']} Enemies",
        value="\n".join(enemy_lines)[:1024] or "Empty",
        inline=False,
    )
    embed.add_field(
        name=f"{ICONS['target']} Choose Difficulty",
        value="\n".join(diff_lines)[:1024],
        inline=False,
    )
    embed.set_footer(
        text=(
            f"Paid tower replays today: {used_replays}/{MAX_PAID_REPLAYS} • "
            f"Click the button below or type {PREFIX}tower {tnum} <easy|medium|hard|impossible>"
        )
    )
    return embed


class TowersView(OwnerView):
    def __init__(self, owner_id: int, game_id: str, page: int = 1, selected_tower: int | None = None):
        super().__init__(owner_id, timeout=VIEW_TIMEOUT)
        self.game_id = game_id
        self.page = max(1, page)
        self.total_pages = 2
        self.selected_tower = selected_tower
        self.busy = False
        self._load_and_build()

    def _load_state(self):
        game = resolve_game(self.game_id)
        with sqlite3.connect(DB_PATH) as conn:
            conn.execute("BEGIN IMMEDIATE")
            cycle_id, next_reset_ts, towers = ensure_tower_rotation(conn, game, TOWERS)
            clears = get_season_clears(conn, self.owner_id, game["id"], cycle_id)
            used_replays = get_replay_usage(conn, self.owner_id, game["id"], "tower")
            conn.commit()
        return cycle_id, next_reset_ts, towers, clears, used_replays

    def _load_and_build(self) -> None:
        cycle_id, next_reset_ts, towers, clears, used_replays = self._load_state()
        self.clear_items()

        if self.selected_tower is None:
            per_page = 6
            self.total_pages = max(1, (len(towers) + per_page - 1) // per_page)
            self.page = max(1, min(self.page, self.total_pages))
            chunk = towers[(self.page - 1) * per_page : self.page * per_page]

            if chunk:
                options = []
                for t in chunk:
                    tnum = t["tower"]
                    done_cnt = sum(1 for d in TOWER_DIFFICULTY_ORDER if (tnum, d) in clears)
                    options.append(
                        discord.SelectOption(
                            label=f"Tower {tnum} — {t['name']}"[:100],
                            value=str(tnum),
                            description=f"{done_cnt}/4 cleared • {len(t['enemies'])} enemies"[:100],
                            emoji=btn_emoji("cleared") if done_cnt == 4 else btn_emoji("tower"),
                        )
                    )
                sel = discord.ui.Select(
                    placeholder="Choose Tower to view enemies & difficulty...",
                    options=options,
                    min_values=1,
                    max_values=1,
                    row=0,
                )
                sel.callback = self._on_select_tower
                self.add_item(sel)

            prev_btn = discord.ui.Button(label="◀", style=discord.ButtonStyle.secondary, disabled=(self.page <= 1), row=1)
            prev_btn.callback = self._on_prev
            self.add_item(prev_btn)

            page_btn = discord.ui.Button(label=f"{self.page}/{self.total_pages}", style=discord.ButtonStyle.secondary, disabled=True, row=1)
            self.add_item(page_btn)

            next_btn = discord.ui.Button(label="▶", style=discord.ButtonStyle.secondary, disabled=(self.page >= self.total_pages), row=1)
            next_btn.callback = self._on_next
            self.add_item(next_btn)

            self.last_embed = build_tower_list_embed(cycle_id, next_reset_ts, towers, clears, used_replays, self.page)
        else:
            tower = next((t for t in towers if t["tower"] == self.selected_tower), None)
            if tower is None:
                self.selected_tower = None
                self._load_and_build()
                return

            style_map = {
                "easy": discord.ButtonStyle.success,
                "medium": discord.ButtonStyle.primary,
                "hard": discord.ButtonStyle.secondary,
                "impossible": discord.ButtonStyle.danger,
            }
            for d in TOWER_DIFFICULTY_ORDER:
                cfg = TOWER_DIFFICULTIES[d]
                done = (tower["tower"], d) in clears
                lbl = f"{cfg['label']} ✓" if done else cfg["label"]
                btn = discord.ui.Button(label=lbl, style=style_map[d], emoji=cfg["emoji"], row=0)
                btn.callback = self._make_diff_cb(d)
                self.add_item(btn)

            back_btn = discord.ui.Button(label="Back to Towers", style=discord.ButtonStyle.secondary, emoji=btn_emoji("tower"), row=1)
            back_btn.callback = self._on_back
            self.add_item(back_btn)

            self.last_embed = build_tower_detail_embed(cycle_id, next_reset_ts, tower, clears, used_replays)

    def _make_diff_cb(self, diff_key: str):
        async def _cb(interaction: discord.Interaction):
            if self.busy:
                await interaction.response.defer()
                return
            await interaction.response.defer()
            self.busy = True
            for item in self.children:
                item.disabled = True
            self.stop()
            await interaction.edit_original_response(view=self)
            await start_tower_battle(
                interaction.channel, interaction.user, self.selected_tower, diff_key, self.game_id
            )
        return _cb

    async def _on_select_tower(self, interaction: discord.Interaction):
        await interaction.response.defer()
        self.selected_tower = int(interaction.data["values"][0])
        self._load_and_build()
        await interaction.edit_original_response(embed=self.last_embed, view=self)

    async def _on_prev(self, interaction: discord.Interaction):
        await interaction.response.defer()
        self.page = max(1, self.page - 1)
        self._load_and_build()
        await interaction.edit_original_response(embed=self.last_embed, view=self)

    async def _on_next(self, interaction: discord.Interaction):
        await interaction.response.defer()
        self.page = min(self.total_pages, self.page + 1)
        self._load_and_build()
        await interaction.edit_original_response(embed=self.last_embed, view=self)

    async def _on_back(self, interaction: discord.Interaction):
        await interaction.response.defer()
        self.selected_tower = None
        self._load_and_build()
        await interaction.edit_original_response(embed=self.last_embed, view=self)

    async def on_timeout(self) -> None:
        for item in self.children:
            item.disabled = True
        await safe_edit_view(self.message, self)


class TowerEndView(OwnerView):
    def __init__(self, owner_id: int, game_id: str, tower_num: int, diff_key: str, won: bool):
        super().__init__(owner_id, timeout=VIEW_TIMEOUT)
        self.game_id = game_id
        self.tower_num = tower_num
        self.diff_key = diff_key
        self.busy = False
        d_label = TOWER_DIFFICULTIES[diff_key]["label"]

        retry_btn = discord.ui.Button(
            label=f"Retry T{tower_num} ({d_label})",
            style=discord.ButtonStyle.secondary if won else discord.ButtonStyle.primary,
            emoji=btn_emoji("replay"),
        )
        retry_btn.callback = self._make_start_cb(tower_num, diff_key)
        self.add_item(retry_btn)

        nxt_diff = next_difficulty(diff_key)
        if nxt_diff:
            nd_label = TOWER_DIFFICULTIES[nxt_diff]["label"]
            nd_btn = discord.ui.Button(
                label=f"Next Diff: {nd_label}",
                style=discord.ButtonStyle.success if won else discord.ButtonStyle.secondary,
                emoji=btn_emoji("next"),
            )
            nd_btn.callback = self._make_start_cb(tower_num, nxt_diff)
            self.add_item(nd_btn)

        if tower_num < TOWER_COUNT:
            nt_btn = discord.ui.Button(
                label=f"Tower {tower_num + 1} ({d_label})",
                style=discord.ButtonStyle.primary if (won and not nxt_diff) else discord.ButtonStyle.secondary,
                emoji=btn_emoji("tower"),
            )
            nt_btn.callback = self._make_start_cb(tower_num + 1, diff_key)
            self.add_item(nt_btn)

        list_btn = discord.ui.Button(label="Towers", style=discord.ButtonStyle.secondary, emoji=btn_emoji("map"))
        list_btn.callback = self._on_list
        self.add_item(list_btn)

    def _make_start_cb(self, tnum: int, dkey: str):
        async def _cb(interaction: discord.Interaction):
            if self.busy:
                await interaction.response.defer()
                return
            self.busy = True
            disable_all_buttons(self)
            self.stop()
            await interaction.response.edit_message(view=self)
            await start_tower_battle(interaction.channel, interaction.user, tnum, dkey, self.game_id)
        return _cb

    async def _on_list(self, interaction: discord.Interaction):
        if self.busy:
            await interaction.response.defer()
            return
        self.busy = True
        disable_all_buttons(self)
        self.stop()
        await interaction.response.edit_message(view=self)
        page = ((self.tower_num - 1) // 6) + 1
        view = TowersView(self.owner_id, self.game_id, page=page)
        view.message = await interaction.followup.send(embed=view.last_embed, view=view, wait=True)


async def start_tower_battle(
    channel: discord.abc.Messageable,
    user: discord.abc.User,
    tower_num: int,
    difficulty: str = "easy",
    game_id: str = DEFAULT_GAME,
) -> None:
    game = resolve_game(game_id)
    if not game or not game.get("characters"):
        await channel.send(f"Game `{game_id}` not found.")
        return

    diff_key = normalize_difficulty(difficulty)
    if not diff_key:
        await channel.send("Difficulty must be one of: `easy`, `medium`, `hard`, `impossible`.")
        return

    char_map = {c["id"]: c for c in game.get("characters", [])}
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("BEGIN IMMEDIATE")
        cycle_id, _, rot_towers = ensure_tower_rotation(conn, game, TOWERS)
        rows = get_team_rows(conn, user.id, game["id"])
        inv_map = {
            cid: (copies, max(1, min(MAX_LEVEL, lvl)), asc)
            for cid, copies, lvl, asc in conn.execute(
                "SELECT char_id, copies, COALESCE(level, 1), COALESCE(ascension, 0) FROM inventory WHERE user_id=? AND game=?",
                (user.id, game["id"]),
            ).fetchall()
        }
        conn.commit()

    tower = next((t for t in rot_towers if t["tower"] == tower_num), None)
    if not tower:
        await channel.send(f"Tower `{tower_num}` not found. Choose `1-{TOWER_COUNT}` via `{PREFIX}towers`.")
        return

    selected_chars = [char_map[cid] for _, cid in rows if cid in char_map][:4]
    if not selected_chars:
        await channel.send(
            f"Your team is empty! Assign characters with `{PREFIX}team set <1-4> <name>` first."
        )
        return

    players = [
        char_to_unit(
            c, f"p{i}", "player", *inv_map.get(c["id"], (1, 1, 0)), user_id=user.id
        )
        for i, c in enumerate(selected_chars, 1)
    ]
    enemies = [
        build_tower_enemy_unit(Unit, e, f"e{i}", tower_num, diff_key, ABILITIES)
        for i, e in enumerate(tower["enemies"], 1)
    ]

    result = run_battle(players, enemies, mode="team")
    reward_text = None
    d_label = TOWER_DIFFICULTIES[diff_key]["label"]

    if result.winner == "player":
        with sqlite3.connect(DB_PATH) as conn:
            conn.execute("BEGIN IMMEDIATE")
            diff_rank = {d: i for i, d in enumerate(TOWER_DIFFICULTY_ORDER)}
            new_rank = diff_rank[diff_key]

            row = conn.execute(
                "SELECT highest_tower, COALESCE(highest_diff, 'easy') FROM tower_progress WHERE user_id=? AND game=?",
                (user.id, game["id"]),
            ).fetchone()
            prev_tower, prev_diff = (row[0], row[1]) if row else (0, "easy")
            prev_rank = diff_rank.get(prev_diff, -1) if row else -1

            if (tower_num, new_rank) > (prev_tower, prev_rank):
                conn.execute(
                    """
                    INSERT INTO tower_progress (user_id, game, highest_tower, highest_diff)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(user_id, game) DO UPDATE SET
                        highest_tower = excluded.highest_tower,
                        highest_diff = excluded.highest_diff
                    """,
                    (user.id, game["id"], tower_num, diff_key),
                )

            is_first = mark_tower_cleared(conn, user.id, game["id"], cycle_id, tower_num, diff_key)
            if is_first:
                r_jades, r_shards = tower_first_clear_reward(tower_num, diff_key)
                r_jades = _guild_system.apply_jades_bonus(conn, user.id, r_jades)
                new_bal = add_jades(conn, user.id, game["id"], r_jades)
                add_item(conn, user.id, game["id"], SHARD_ITEM, r_shards)
                guild_rewards = _guild_system.award_guild_activity(conn, user.id, "tower")
                guild_line = (
                    f"Guild: +`{guild_rewards['xp']}` XP • +`{guild_rewards['funds']}` Funds • "
                    f"+`{guild_rewards['coins']}` Coins • +`{guild_rewards['contribution']}` Contribution\n"
                    if any(guild_rewards.values())
                    else ""
                )
                reward_text = (
                    f"{ICONS['trophy']} **Season First Clear ({d_label})!** {ICONS['jade']} +`{r_jades}` Jades • "
                    f"{ICONS['shard']} +`{r_shards}` {SHARD_ITEM}\n"
                    f"{guild_line}"
                    f"{ICONS['wallet']} Wallet: `{new_bal:,}` {ICONS['jade']} Jades"
                )
            else:
                used = get_replay_usage(conn, user.id, game["id"], "tower")
                if used < MAX_PAID_REPLAYS:
                    used = increment_replay_usage(conn, user.id, game["id"], "tower")
                    r_jades, r_shards = tower_replay_reward(tower_num, diff_key)
                    r_jades = _guild_system.apply_jades_bonus(conn, user.id, r_jades)
                    new_bal = add_jades(conn, user.id, game["id"], r_jades)
                    add_item(conn, user.id, game["id"], SHARD_ITEM, r_shards)
                    guild_rewards = _guild_system.award_guild_activity(conn, user.id, "tower")
                    guild_line = (
                        f"Guild: +`{guild_rewards['xp']}` XP • +`{guild_rewards['funds']}` Funds • "
                        f"+`{guild_rewards['coins']}` Coins • +`{guild_rewards['contribution']}` Contribution\n"
                        if any(guild_rewards.values())
                        else ""
                    )
                    reward_text = (
                        f"{ICONS['replay']} **Replay ({used}/{MAX_PAID_REPLAYS} today):** "
                        f"{ICONS['jade']} +`{r_jades}` Jades • {ICONS['shard']} +`{r_shards}` {SHARD_ITEM}\n"
                        f"{guild_line}"
                        f"{ICONS['wallet']} Wallet: `{new_bal:,}` {ICONS['jade']} Jades"
                    )
                else:
                    reward_text = (
                        f"{ICONS['clock']} Daily paid replay cap reached (`{MAX_PAID_REPLAYS}/{MAX_PAID_REPLAYS}`). "
                        f"Resets in {time_until_utc_reset()}."
                    )
            track_quest(conn, user.id, game["id"], "tower_win", 1)
            track_quest(conn, user.id, game["id"], "battle_win", 1)
            conn.commit()

    post_view = TowerEndView(
        owner_id=user.id,
        game_id=game["id"],
        tower_num=tower_num,
        diff_key=diff_key,
        won=(result.winner == "player"),
    )
    await play_battle_live(
        channel,
        user.id,
        f"Tower {tower_num} [{d_label}]: {tower['name']}",
        result,
        reward_text=reward_text,
        post_view=post_view,
    )

# ---------- Bot Setup ----------
intents = discord.Intents.default()
intents.message_content = True

bot = commands.Bot(command_prefix=PREFIX, intents=intents, case_insensitive=True)

configure_guild_system = _guild_system.configure_guild_system
configure_guild_system(
    bot=bot,
    db_path=DB_PATH,
    prefix=PREFIX,
    default_game=DEFAULT_GAME,
    icons=ICONS,
    connect_db=connect_db,
    resolve_game=resolve_game,
    get_jades=get_jades,
    add_jades=add_jades,
)
guild_group = _guild_system.guild_group

configure_raid_system(
    bot=bot,
    db_path=DB_PATH,
    prefix=PREFIX,
    default_game=DEFAULT_GAME,
    live_view_timeout=LIVE_VIEW_TIMEOUT,
    view_timeout=VIEW_TIMEOUT,
    abilities=ABILITIES,
    icons=ICONS,
    shard_item=SHARD_ITEM,
    max_copies=MAX_COPIES,
    max_eidolon=MAX_EIDOLON,
    max_level=MAX_LEVEL,
    overflow_rewards=OVERFLOW_REWARDS,
    resolve_game=resolve_game,
    has_started=has_started,
    find_char=find_char,
    utc_today_str=utc_today_str,
    char_to_unit=char_to_unit,
    get_team_rows=get_team_rows,
    run_battle=run_battle,
    play_battle_live=play_battle_live,
    make_bar=make_bar,
    format_duration=format_duration,
    el_icon=el_icon,
    get_ability_name=get_ability_name,
    disable_all_buttons=disable_all_buttons,
    safe_edit_view=safe_edit_view,
    short_text=_short_text,
    add_character=add_character,
    add_jades=add_jades,
    add_item=add_item,
    track_quest=track_quest,
    connect_db=connect_db,
    award_guild_activity=_guild_system.award_guild_activity,
    make_character_card_file=_create_character_card_file,
)
raid_group = _raid_system.raid_group
raid_spawn = _raid_system.raid_spawn
raid_lobbies = _raid_system.raid_lobbies
raid_join = _raid_system.raid_join
raid_set = _raid_system.raid_set
raid_start = _raid_system.raid_start
raid_attack_cmd = _raid_system.raid_attack_cmd
raid_invite = _raid_system.raid_invite
raid_kick = _raid_system.raid_kick
raid_leave = _raid_system.raid_leave

@bot.check
async def require_started(ctx: commands.Context) -> bool:
    if ctx.command is None:
        return True
    root_name = (ctx.command.root_parent or ctx.command).name
    if root_name in START_EXEMPT_COMMANDS or root_name == "admin":
        return True
    game = resolve_game(DEFAULT_GAME)
    if not game:
        return True
    with sqlite3.connect(DB_PATH) as conn:
        if not has_started(conn, ctx.author.id, game["id"]):
            raise NotStartedError(f"User must run {PREFIX}start first.")
    return True

@bot.event
async def on_ready():
    init_db()
    if not raid_expiry_loop.is_running():
        raid_expiry_loop.start()
    total_chars = sum(len(g.get("characters", [])) for g in GAMES.values())
    print(
        f"Online as {bot.user} | Games: {len(get_game_catalog())} | Characters: {total_chars} "
        f"| Abilities: {len(ABILITIES)} | Floors: {len(FLOORS)} | Towers: {len(TOWERS)}"
    )

@bot.event
async def on_command_error(ctx, error):
    if isinstance(error, commands.CommandNotFound):
        return
    if ctx.command and any(hasattr(c, "on_error") for c in (ctx.command, *ctx.command.parents)):
        return
    if isinstance(error, NotStartedError):
        await ctx.send(
            f"You haven't started playing yet! Run `{PREFIX}start` first to register and claim "
            f"{ICONS['jade']} **`{STARTER_JADES:,}`** ({STARTER_JADES // PULL_COST} pulls)."
        )
        return
    if isinstance(error, commands.CheckFailure):
        await ctx.send("You do not have permission to run this command.")
        return
    if isinstance(error, commands.MemberNotFound):
        await ctx.send("User not found. Make sure you mention a valid `@user`.")
        return
    if isinstance(error, commands.MissingRequiredArgument):
        await ctx.send(
            f"Missing argument! Examples: `{PREFIX}view Kafka`, `{PREFIX}level Kafka max`, "
            f"`{PREFIX}floor 1`, `{PREFIX}tower 1`, `{PREFIX}team set 1 March 7th`."
        )
        return
    if isinstance(error, commands.BadArgument):
        await ctx.send("Invalid argument. Check numbers/names and try again.")
        return
    if isinstance(error, commands.CommandOnCooldown):
        await ctx.send(f"Cooldown! Try again in `{error.retry_after:.1f}s`.")
        return

    orig = getattr(error, "original", error)
    if isinstance(orig, discord.Forbidden):
        await ctx.send("The bot does not have permission to perform this action in that channel.")
        return
    if isinstance(orig, sqlite3.Error):
        print(f"[DB ERROR] {ctx.command}: {orig!r}")
        await ctx.send("A temporary database error occurred. Please try again shortly.")
        return

    print(f"[COMMAND ERROR] {ctx.command}: {orig!r}")
    await ctx.send("An unexpected error occurred while running this command.")


# ---------- Economy Commands ----------
@bot.command(name="start", aliases=["begin", "register"])
async def start_cmd(ctx: commands.Context):
    game = resolve_game(DEFAULT_GAME)
    if not game:
        await ctx.send(f"Unknown game `{DEFAULT_GAME}`.")
        return

    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("BEGIN IMMEDIATE")
        is_new, jades = register_user(conn, ctx.author.id, game["id"])
        conn.commit()

    if not is_new:
        await ctx.send(
            f"You have already started playing **{game['name']}**! "
            f"Current balance: {ICONS['jade']} **`{jades:,}`** (`{jades // PULL_COST}` pulls). "
            f"Use `{PREFIX}help` to see all commands."
        )
        return

    starter_pulls = STARTER_JADES // PULL_COST
    embed = discord.Embed(
        title=f"{ICONS['gift']} Welcome to Herastia, {ctx.author.display_name}!",
        description=(
            f"Your account is now registered and you received starter rewards:\n\n"
            f"{ICONS['jade']} **+{STARTER_JADES:,} Jades** "
            f"({ICONS['ticket']} **`{starter_pulls}` pulls**)\n"
            f"Current balance: {ICONS['jade']} **`{jades:,}`**"
        ),
        color=0x2ECC71,
    )
    embed.add_field(
        name="Getting Started",
        value=(
            f"• `{PREFIX}banner` — View the active banner\n"
            f"• `{PREFIX}pull10` — Do your first 10× pull\n"
            f"• `{PREFIX}daily` — Claim your daily Jades & Shards\n"
            f"• `{PREFIX}team` — Set up your battle team\n"
            f"• `{PREFIX}help` — View all commands"
        ),
        inline=False,
    )
    embed.set_footer(text=f"Good luck, Player! • {PREFIX}profile to check your account")
    await ctx.send(embed=embed)

@bot.command(name="balance", aliases=["bal", "jades", "wallet", "currency"])
async def balance(ctx):
    game = resolve_game(DEFAULT_GAME)
    if not game:
        await ctx.send("The shared collection is unavailable.")
        return

    today = utc_today_str()
    with sqlite3.connect(DB_PATH) as conn:
        jades, last_daily, streak, _, _ = ensure_economy(
            conn, ctx.author.id, game["id"]
        )
        used_floor = get_replay_usage(conn, ctx.author.id, game["id"], "floor")
        used_tower = get_replay_usage(conn, ctx.author.id, game["id"], "tower")
        shards = get_total_shards(conn, ctx.author.id, game["id"])
        guild_coins = _guild_system.get_guild_coins(conn, ctx.author.id)
        conn.commit()

    daily_status = (
        f"Claimed *({ICONS['clock']} resets in {time_until_utc_reset()})*"
        if last_daily == today
        else f"Ready! Run `{PREFIX}daily`"
    )

    embed = discord.Embed(
        title=f"{ICONS['wallet']} {ctx.author.display_name}'s Wallet",
        color=0xF1C40F,
    )
    embed.add_field(
        name=f"{ICONS['jade']} Jades",
        value=f"**`{jades:,}`** *({ICONS['ticket']} `{jades // PULL_COST}` pulls)*",
        inline=False,
    )
    embed.add_field(
        name=f"{ICONS['shard']} Upgrade Shards",
        value=f"**`{shards:,}`** total *(spend with `{PREFIX}level <name> [amt|max]`)*",
        inline=False,
    )
    embed.add_field(
        name="🪙 Guild Coins",
        value=f"**`{guild_coins:,}`** *(earned from Guild check-ins and activities)*",
        inline=False,
    )
    embed.add_field(
        name=f"{ICONS['gift']} Daily Status",
        value=(
            f"Daily Claim: {daily_status} • {ICONS['streak']} Streak: **`{streak}` day(s)**\n"
            f"{ICONS['replay']} Paid Replays Today: {ICONS['floor']} Floor **`{used_floor}/{MAX_PAID_REPLAYS}`** • "
            f"{ICONS['tower']} Tower **`{used_tower}/{MAX_PAID_REPLAYS}`**"
        ),
        inline=False,
    )
    embed.set_footer(text=f"Pull cost: {PULL_COST} Jades (1x) / {PULL10_COST} Jades (10x)")
    await ctx.send(embed=embed)


@bot.command(name="redeem")
async def redeem_cmd(ctx: commands.Context, *, code: str):
    normalized_code = code.strip().upper()
    try:
        with sqlite3.connect(DB_PATH) as conn:
            reward = redeem_code(conn, ctx.author.id, normalized_code)
            conn.commit()
    except _RedeemError as exc:
        await ctx.send(str(exc))
        return

    reward_lines = []
    if reward["jades"]:
        reward_lines.append(f"{ICONS['jade']} **+{reward['jades']:,} Jades**")
    if reward["shards"]:
        reward_lines.append(f"{ICONS['shard']} **+{reward['shards']:,} {SHARD_ITEM}**")
    message = str(reward.get("message") or "").strip()
    embed = discord.Embed(
        title=f"🎉 Code {normalized_code} Redeemed!",
        description=message or None,
        color=0x5DADE2,
    )
    embed.add_field(
        name="Rewards Received",
        value="\n".join(reward_lines) if reward_lines else "None",
        inline=False,
    )
    await ctx.send(
        embed=embed,
        allowed_mentions=discord.AllowedMentions.none(),
    )


@bot.command(name="profile", aliases=["p"])
async def profile(
    ctx,
    member: discord.Member | None = None,
):
    target = member or ctx.author
    if target.bot:
        await ctx.send("Bots don't have profiles.")
        return

    game = resolve_game(DEFAULT_GAME)
    if not game:
        await ctx.send("The shared collection is unavailable.")
        return

    all_chars = game.get("characters", [])
    char_map = {c["id"]: c for c in all_chars}

    with sqlite3.connect(DB_PATH) as conn:
        if target.id == ctx.author.id:
            jades, _, _, _, _ = ensure_economy(conn, target.id, game["id"])
            conn.commit()
        else:
            econ_row = conn.execute(
                "SELECT jades FROM economy WHERE user_id=? AND game=?",
                (target.id, game["id"]),
            ).fetchone()
            jades = econ_row[0] if econ_row else 0

        shards = get_total_shards(conn, target.id, game["id"])
        inv_rows = conn.execute(
            """
            SELECT char_id, copies, COALESCE(level, 1), COALESCE(ascension, 0)
            FROM inventory WHERE user_id=? AND game=?
            """,
            (target.id, game["id"]),
        ).fetchall()
        slot_map = dict(get_team_rows(conn, target.id, game["id"]))
        map_progress = {}
        for world_id in MAP_GAMES:
            floor_row = conn.execute(
                "SELECT highest_floor FROM progress WHERE user_id=? AND game=?",
                (target.id, world_id),
            ).fetchone()
            map_progress[world_id] = {
                "cleared": len(get_cleared_floors(conn, target.id, world_id)),
                "total": len(get_floors_for_game(world_id)),
                "best": int(floor_row[0] or 0) if floor_row else 0,
            }
        tower_row = conn.execute(
            "SELECT highest_tower, COALESCE(highest_diff, 'easy') FROM tower_progress WHERE user_id=? AND game=?",
            (target.id, game["id"]),
        ).fetchone()
        cycle_id, _, _ = ensure_tower_rotation(conn, game, TOWERS)
        season_clears = get_season_clears(conn, target.id, game["id"], cycle_id)
        fav_row = conn.execute(
            "SELECT char_id FROM user_favorites WHERE user_id=? AND game=?",
            (target.id, game["id"]),
        ).fetchone()
        guild_coins = _guild_system.get_guild_coins(conn, target.id)
    guild_tag = get_user_guild_tag(target.id)

    valid_inv = {
        cid: (copies, max(1, min(MAX_LEVEL, int(lvl))), int(asc))
        for cid, copies, lvl, asc in inv_rows
        if cid in char_map
    }
    owned_count = len(valid_inv)
    total_chars = len(all_chars)
    total_copies = sum(v[0] for v in valid_inv.values())
    max_lv_owned = max((v[1] for v in valid_inv.values()), default=0)
    e6_count = sum(1 for v in valid_inv.values() if v[0] >= MAX_COPIES)

    highest_tower = int(tower_row[0]) if tower_row else 0
    highest_diff = tower_row[1] if tower_row else "easy"
    diff_cfg = TOWER_DIFFICULTIES.get(highest_diff)
    tower_best_txt = (
        f"T{highest_tower} ({diff_cfg['label']})"
        if highest_tower > 0 and diff_cfg
        else f"T{highest_tower}"
    )

    # Active team (Slots 1-4) & embed accent from first filled slot
    team_lines = []
    fav_char_id = fav_row[0] if fav_row else None
    fav_char = char_map.get(fav_char_id) if fav_char_id else None
    if fav_char and fav_char_id not in valid_inv:
        fav_char = None

    showcase_char = fav_char
    for slot in range(1, 5):
        cid = slot_map.get(slot)
        if cid and cid in char_map:
            c = char_map[cid]
            copies, lvl, raw_asc = valid_inv.get(cid, (1, 1, 0))
            asc = max(min_ascension_for_level(lvl), min(MAX_ASCENSION, raw_asc))
            eid = min(max(0, copies - 1), MAX_EIDOLON)
            if showcase_char is None:
                showcase_char = c
            team_lines.append(
                f"`{slot}.` {el_icon(c['element'])} **{c['name']}** — `Lv.{lvl}` `A{asc}` `V{eid}`"
            )
        else:
            team_lines.append(f"`{slot}.` *(empty)*")

    color = (
        ELEMENT_COLORS.get(showcase_char["element"], 0x3498DB)
        if showcase_char
        else 0x3498DB
    )

    badges = []
    if total_chars > 0 and owned_count >= total_chars:
        badges.append(f"{ICONS['trophy']} Full Roster")
    if max_lv_owned >= MAX_LEVEL:
        badges.append(f"{ICONS['star']} Max Level")
    if e6_count > 0:
        badges.append(f"{ICONS['jade']} V6 Collector")
    hsr_progress = map_progress[DEFAULT_MAP_GAME]
    if hsr_progress["total"] and hsr_progress["cleared"] >= hsr_progress["total"]:
        badges.append(f"{ICONS['map']} Floor Master")
    if len(season_clears) >= TOWER_TOTAL_CLEARS:
        badges.append(f"{ICONS['tower']} Tower Conqueror")

    desc = None
    if fav_char:
        f_copies, f_lvl, f_raw_asc = valid_inv[fav_char["id"]]
        f_asc = max(min_ascension_for_level(f_lvl), min(MAX_ASCENSION, f_raw_asc))
        f_eid = min(max(0, f_copies - 1), MAX_EIDOLON)
        desc = (
            f"{ICONS['star']} Showcase: {el_icon(fav_char['element'])} "
            f"**{fav_char['name']}** — `Lv.{f_lvl}` `A{f_asc}` `V{f_eid}`"
        )

    title_prefix = f"{guild_tag} " if guild_tag else ""
    embed = discord.Embed(
        title=f"{title_prefix}{target.display_name}'s Profile",
        description=desc,
        color=color,
    )
    embed.add_field(
        name=f"{ICONS['wallet']} Economy",
        value=(
            f"{ICONS['jade']} Jades: **`{jades:,}`** ({ICONS['ticket']} `{jades // PULL_COST}` pulls)\n"
            f"{ICONS['shard']} Shards: **`{shards:,}`**\n"
            f"🪙 Guild Coins: **`{guild_coins:,}`**"
        ),
        inline=True,
    )
    map_progress_lines = []
    for world_id, icon, label in (
        ("hsr", "🌌", "HSR"),
        ("wuwa", "🌊", "Wuwa"),
    ):
        progress = map_progress[world_id]
        best_floor = f"F{progress['best']}" if progress["best"] > 0 else "—"
        map_progress_lines.append(
            f"{icon} **{label}** — `{progress['cleared']}/{progress['total']}` floors · "
            f"Best `{best_floor}`"
        )
    embed.add_field(
        name=f"{ICONS['map']} Map Progress",
        value="\n".join(map_progress_lines),
        inline=False,
    )
    embed.add_field(
        name=f"{ICONS['tower']} Tower Progress",
        value=(
            f"{ICONS['tower']} **`{len(season_clears)}/{TOWER_TOTAL_CLEARS}`** "
            f"*(Best: {tower_best_txt})*"
        ),
        inline=True,
    )
    embed.add_field(
        name=f"{ICONS['box']} Roster",
        value=f"**`{owned_count}/{total_chars}`** *({total_copies} copies)*",
        inline=True,
    )
    embed.add_field(
        name=f"{ICONS['team']} Active Team",
        value="\n".join(team_lines),
        inline=False,
    )
    embed.add_field(
        name=f"{ICONS['trophy']} Badges",
        value=" • ".join(badges) if badges else "*Keep progressing to unlock badges.*",
        inline=False,
    )

    thumb_url = ""
    if showcase_char:
        cand = showcase_char.get("icon") or ""
        if cand.startswith("http"):
            thumb_url = cand
    if thumb_url:
        embed.set_thumbnail(url=thumb_url)
    elif target.display_avatar:
        embed.set_thumbnail(url=target.display_avatar.url)

    embed.set_footer(
        text=f"Use {PREFIX}cd for daily, replays & raid timers • {PREFIX}roster for full inventory"
    )
    await ctx.send(embed=embed)


@bot.command(name="setfav", aliases=["fav"])
async def setfav(ctx, *, query: str = ""):
    game = resolve_game(DEFAULT_GAME)
    if not game:
        await ctx.send(f"Default game `{DEFAULT_GAME}` not found.")
        return

    q = query.strip()
    char_query = q

    if not char_query:
        with sqlite3.connect(DB_PATH) as conn:
            row = conn.execute(
                "SELECT char_id FROM user_favorites WHERE user_id=? AND game=?",
                (ctx.author.id, game["id"]),
            ).fetchone()
        if row:
            cur_char = next(
                (c for c in game.get("characters", []) if c["id"] == row[0]),
                None,
            )
            if cur_char:
                await ctx.send(
                    f"{ICONS['star']} Current favorite: "
                    f"{el_icon(cur_char['element'])} **{cur_char['name']}**\n"
                    f"Change: `{PREFIX}setfav <character>` • Reset: `{PREFIX}setfav clear`"
                )
                return
        await ctx.send(
            f"Usage: `{PREFIX}setfav <character>` (or `{PREFIX}setfav clear` to reset to Slot 1)."
        )
        return

    if char_query.lower() in ("clear", "reset", "none", "off", "remove"):
        with sqlite3.connect(DB_PATH) as conn:
            conn.execute(
                "DELETE FROM user_favorites WHERE user_id=? AND game=?",
                (ctx.author.id, game["id"]),
            )
            conn.commit()
        await ctx.send(
            f"{ICONS['cleared']} Favorite character cleared. "
            f"`{PREFIX}profile` will now showcase Slot 1."
        )
        return

    char = find_char(game, char_query)
    if not char:
        await ctx.send(f"Character `{char_query}` was not found in the shared collection.")
        return

    with sqlite3.connect(DB_PATH) as conn:
        inv_row = conn.execute(
            """
            SELECT copies, COALESCE(level, 1), COALESCE(ascension, 0)
            FROM inventory WHERE user_id=? AND game=? AND char_id=?
            """,
            (ctx.author.id, game["id"], char["id"]),
        ).fetchone()
        if not inv_row:
            await ctx.send(f"You don't own **{char['name']}** yet.")
            return
        conn.execute(
            """
            INSERT OR REPLACE INTO user_favorites (user_id, game, char_id)
            VALUES (?, ?, ?)
            """,
            (ctx.author.id, game["id"], char["id"]),
        )
        conn.commit()

    copies, raw_lvl, raw_asc = inv_row
    lvl = max(1, min(MAX_LEVEL, int(raw_lvl)))
    asc = max(min_ascension_for_level(lvl), min(MAX_ASCENSION, int(raw_asc)))
    eid = min(max(0, int(copies) - 1), MAX_EIDOLON)

    embed = discord.Embed(
        title=f"{ICONS['star']} Showcase Updated",
        description=(
            "Favorite character set to:\n"
            f"{el_icon(char['element'])} **{char['name']}** — `Lv.{lvl}` `A{asc}` `V{eid}`"
        ),
        color=ELEMENT_COLORS.get(char["element"], 0x3498DB),
    )
    thumb_url = char.get("icon") or ""
    if thumb_url.startswith("http"):
        embed.set_thumbnail(url=thumb_url)
    embed.set_footer(text=f"Check it with {PREFIX}profile • Reset with {PREFIX}setfav clear")
    await ctx.send(embed=embed)

@bot.command(name="daily", aliases=["claim"])
async def daily(ctx):
    game = resolve_game(DEFAULT_GAME)
    if not game:
        await ctx.send("The shared collection is unavailable.")
        return

    today = utc_today_str()
    yesterday = utc_yesterday_str()

    with sqlite3.connect(DB_PATH) as conn:
        jades, last_daily, streak, _, _ = ensure_economy(conn, ctx.author.id, game["id"])
        if last_daily == today:
            await ctx.send(
                f"You already claimed today's daily reward ({ICONS['streak']} **{streak}-day streak**). "
                f"{ICONS['clock']} Next claim in **{time_until_utc_reset()}** (`00:00 UTC`)."
            )
            return

        new_streak = (streak + 1) if last_daily == yesterday else 1
        streak_bonus = min((new_streak - 1) * DAILY_STREAK_STEP, DAILY_MAX_STREAK_BONUS)
        reward_jades = _guild_system.apply_jades_bonus(
            conn, ctx.author.id, DAILY_BASE_JADES + streak_bonus
        )
        new_jades = jades + reward_jades

        conn.execute(
            "UPDATE economy SET jades=?, last_daily=?, streak=? WHERE user_id=? AND game=?",
            (new_jades, today, new_streak, ctx.author.id, game["id"]),
        )
        add_item(conn, ctx.author.id, game["id"], SHARD_ITEM, DAILY_SHARDS)
        total_shards = get_total_shards(conn, ctx.author.id, game["id"])
        track_quest(conn, ctx.author.id, game["id"], "daily_claim", 1)
        conn.commit()

    bonus_line = f" *(incl. `+{streak_bonus}` {ICONS['streak']} streak bonus)*" if streak_bonus > 0 else ""
    embed = discord.Embed(
        title=f"{ICONS['gift']} Daily Claim",
        description=(
            f"{ICONS['jade']} +**`{reward_jades}`** Jades{bonus_line}\n"
            f"{ICONS['shard']} +**`{DAILY_SHARDS}`** {SHARD_ITEM}"
        ),
        color=0x2ECC71,
    )
    embed.add_field(
        name=f"{ICONS['wallet']} Current Wallet",
        value=(
            f"{ICONS['jade']} **`{new_jades:,}`** ({ICONS['ticket']} `{new_jades // PULL_COST}` pulls) • "
            f"{ICONS['shard']} **`{total_shards:,}`**"
        ),
        inline=False,
    )
    embed.set_footer(text=f"Streak: {new_streak} day(s) • Next claim resets at 00:00 UTC")
    await ctx.send(embed=embed)

@bot.command(name="cooldown", aliases=["cd", "cooldowns", "cds"])
async def cooldown_cmd(ctx):
    game = resolve_game(DEFAULT_GAME)
    if not game:
        await ctx.send("The shared collection is unavailable.")
        return

    now = time.time()
    today = utc_today_str()
    reset_ts = next_utc_reset_ts()
    reset_in = time_until_utc_reset()
    is_adm = await is_raid_admin(ctx.bot, ctx.author)

    with sqlite3.connect(DB_PATH) as conn:
        _, last_daily, streak, _, _ = ensure_economy(conn, ctx.author.id, game["id"])
        used_floor = get_replay_usage(conn, ctx.author.id, game["id"], "floor")
        used_tower = get_replay_usage(conn, ctx.author.id, game["id"], "tower")

        entries, next_entry_ts = sync_raid_entries(conn, ctx.author.id, now)
        spawn_row = conn.execute(
            "SELECT last_spawn_ts FROM raid_spawn_cd WHERE user_id=?",
            (ctx.author.id,),
        ).fetchone()
        last_spawn_ts = float(spawn_row[0]) if spawn_row else 0.0
        last_attack_ts = get_raid_attack_ts(conn, ctx.author.id)

        my_raid_id = get_user_active_raid_id(conn, ctx.author.id, now)
        ch_boss = None
        if my_raid_id is not None:
            ch_boss = conn.execute(
                """
                SELECT game, boss_char_id, tier, status, expires_at
                FROM raid_bosses WHERE raid_id=?
                """,
                (my_raid_id,),
            ).fetchone()

    # Daily & Replays
    if last_daily == today:
        daily_txt = f"🔴 Claimed • Reset <t:{reset_ts}:R> (`{reset_in}`)"
    else:
        daily_txt = f"🟢 Ready! *(Run `{PREFIX}daily`)*"

    floor_rep_txt = (
        f"🔴 `{used_floor}/{MAX_PAID_REPLAYS}` used • Reset <t:{reset_ts}:R>"
        if used_floor >= MAX_PAID_REPLAYS
        else f"🟢 `{used_floor}/{MAX_PAID_REPLAYS}` used (`{MAX_PAID_REPLAYS - used_floor}` left)"
    )
    tower_rep_txt = (
        f"🔴 `{used_tower}/{MAX_PAID_REPLAYS}` used • Reset <t:{reset_ts}:R>"
        if used_tower >= MAX_PAID_REPLAYS
        else f"🟢 `{used_tower}/{MAX_PAID_REPLAYS}` used (`{MAX_PAID_REPLAYS - used_tower}` left)"
    )

    # Raid Entries
    if entries >= RAID_MAX_ENTRIES:
        entries_txt = f"🟢 **`{entries}/{RAID_MAX_ENTRIES}`** *(FULL — max reached)*"
    else:
        missing = RAID_MAX_ENTRIES - entries
        next_rem = max(1, int((next_entry_ts - now) + 0.999))
        full_ts = int(next_entry_ts + (missing - 1) * RAID_ENTRY_REGEN_SEC)
        dot = "🟡" if entries > 0 else "🔴"
        entries_txt = (
            f"{dot} **`{entries}/{RAID_MAX_ENTRIES}`**\n"
            f"└ +1 Entry: <t:{int(next_entry_ts)}:R> (`{format_duration(next_rem)}`)"
            + (f"\n└ Full (`{RAID_MAX_ENTRIES}/{RAID_MAX_ENTRIES}`): <t:{full_ts}:R>" if missing > 1 else "")
        )

    # Raid Spawn CD
    if is_adm:
        spawn_txt = "🟢 Ready *(Admin bypass)*"
    elif RAID_SPAWN_COOLDOWN_SEC <= 0:
        spawn_txt = "🟢 Ready *(No cooldown)*"
    else:
        spawn_rem = RAID_SPAWN_COOLDOWN_SEC - (now - last_spawn_ts)
        if spawn_rem > 0:
            spawn_ready_ts = int(last_spawn_ts + RAID_SPAWN_COOLDOWN_SEC)
            spawn_txt = f"🔴 <t:{spawn_ready_ts}:R> (`{format_duration(int(spawn_rem + 0.999))}`)"
        else:
            spawn_txt = "🟢 Ready"

    # Raid Attack CD
    atk_rem = RAID_COOLDOWN_SEC - (now - last_attack_ts)
    if atk_rem > 0:
        atk_ready_ts = int(last_attack_ts + RAID_COOLDOWN_SEC)
        atk_txt = f"🔴 <t:{atk_ready_ts}:R> (`{format_duration(int(atk_rem + 0.999))}`)"
    else:
        atk_txt = "🟢 Ready"

    embed = discord.Embed(
        title=f"{ICONS['clock']} {ctx.author.display_name}'s Cooldowns & Limits",
        color=0x3498DB,
    )
    embed.add_field(
        name=f"{ICONS['gift']} Daily & Replays ({game['name']})",
        value=(
            f"**Daily Claim:** {daily_txt} • {ICONS['streak']} `{streak}d`\n"
            f"**Floor Replays:** {floor_rep_txt}\n"
            f"**Tower Replays:** {tower_rep_txt}"
        ),
        inline=False,
    )
    embed.add_field(
        name=f"{ICONS['enemy']} Raid System",
        value=(
            f"**Raid Entries:** {entries_txt}\n"
            f"**Raid Spawn CD (`{format_duration(RAID_SPAWN_COOLDOWN_SEC)}`):** {spawn_txt}\n"
            f"**Raid Attack CD (`{format_duration(RAID_COOLDOWN_SEC)}`):** {atk_txt}"
        ),
        inline=False,
    )

    if ch_boss and ch_boss[3] in ("lobby", "active") and ch_boss[4]:
        b_game_id, b_char_id, b_tier, b_status, b_exp = ch_boss
        b_game = resolve_game(b_game_id) or {}
        b_char = next((c for c in b_game.get("characters", []) if c["id"] == b_char_id), None)
        b_name = b_char["name"] if b_char else b_char_id
        t_label = RAID_TIERS.get(b_tier, RAID_TIERS["easy"])["label"]
        lbl = "Start Deadline" if b_status == "lobby" else "Expires"
        embed.add_field(
            name=f"{ICONS['target']} Your Active Raid (#{my_raid_id})",
            value=f"**{b_name}** [{t_label} • {b_status.upper()}] — {lbl}: <t:{int(b_exp)}:R>",
            inline=False,
        )

    embed.set_footer(
        text=(
            f"Daily resets at 00:00 UTC • "
            f"Raid Entries: +1 every {format_duration(RAID_ENTRY_REGEN_SEC)} (max {RAID_MAX_ENTRIES})"
        )
    )
    await ctx.send(embed=embed)

# ---------- Info Commands ----------
@bot.command(name="games")
async def list_games(ctx):
    collection = resolve_game(DEFAULT_GAME)
    if not collection:
        await ctx.send("The shared collection configuration is missing.")
        return
    catalog = get_game_catalog(collection)
    if not catalog:
        await ctx.send("No game catalog is configured.")
        return
    embed = discord.Embed(
        title=f"{ICONS['box']} Available Games",
        description="Games use separate character/banner pools with shared Jades and battle roster.",
        color=0x3498DB,
    )
    chars = collection.get("characters", [])
    banners = get_game_banners(collection)
    for game_id, metadata in catalog.items():
        character_count = sum(character_game_id(char) == game_id for char in chars)
        banner_count = sum(
            get_banner_game_id(banner) == game_id for banner in banners.values()
        )
        embed.add_field(
            name=metadata.get("name", game_display_name(game_id)),
            value=f"Characters: **{character_count}** • Banners: **{banner_count}**",
            inline=True,
        )
    embed.set_footer(text=f"Abilities: {len(ABILITIES)} • Floors: {len(FLOORS)} • Towers: {len(TOWERS)}")
    await ctx.send(embed=embed)

def find_ability(query: str) -> str | None:
    q = query.strip().lower()
    if not q:
        return None
    for aid, ab in ABILITIES.items():
        if aid.lower() == q or ab.get("name", "").lower() == q:
            return aid
    for aid, ab in ABILITIES.items():
        if q in aid.lower() or q in ab.get("name", "").lower():
            return aid
    return None


ABILITIES_PER_PAGE = 10


def _get_ability_roles() -> list[str]:
    return sorted(
        {
            str(ability["role"])
            for ability in ABILITIES.values()
            if ability.get("role")
        }
    )


def _get_abilities_by_slot(
    tab: str,
    role: str | None = None,
) -> list[tuple[str, dict]]:
    slot_name = "ultimate" if tab == "ultimate" else "skill"
    return [
        (ability_id, ability)
        for ability_id, ability in ABILITIES.items()
        if ability.get("slot") == slot_name
        and (role is None or ability.get("role") == role)
    ]


def _ability_energy_summary(ability: dict, slot: str) -> str:
    if slot == "ultimate":
        return f"{ability.get('energy_cost', '?')} EN cost"
    energy_gain = ability.get("energy_gain")
    if isinstance(energy_gain, dict):
        return ", ".join(
            f"{key.replace('_', ' ')}: +{value} EN"
            for key, value in energy_gain.items()
        )
    if energy_gain is not None:
        return f"+{energy_gain} EN"
    return "energy not specified"


def build_ability_roles_embed() -> discord.Embed:
    lines = []
    for role in _get_ability_roles():
        skill_count = len(_get_abilities_by_slot("skill", role))
        ult_count = len(_get_abilities_by_slot("ultimate", role))
        lines.append(
            f"**{role}** — {skill_count} skills/passives • {ult_count} ultimates"
        )
    embed = discord.Embed(
        title=f"{ICONS['skill']} Ability Roles",
        description="\n".join(lines) or "No roles are configured.",
        color=0x3498DB,
    )
    embed.set_footer(text="Choose a role below to browse its Skills and Ultimates.")
    return embed


def build_ability_list_embed(role: str, tab: str, page: int = 1) -> discord.Embed:
    is_ult = tab == "ultimate"
    items = _get_abilities_by_slot(tab, role)
    total_pages = max(1, (len(items) + ABILITIES_PER_PAGE - 1) // ABILITIES_PER_PAGE)
    page = max(1, min(page, total_pages))
    chunk = items[(page - 1) * ABILITIES_PER_PAGE : page * ABILITIES_PER_PAGE]

    icon = ICONS["ult"] if is_ult else ICONS["skill"]
    label = "Ultimates" if is_ult else "Skills & Passives"
    color = 0xE74C3C if is_ult else 0x3498DB
    lines = []
    for ability_id, ability in chunk:
        details = [str(ability.get("type", "ability")).title()]
        if ability.get("cooldown") is not None:
            details.append(f"CD {ability['cooldown']}")
        details.append(_ability_energy_summary(ability, "ultimate" if is_ult else "skill"))
        lines.append(
            f"**{ability.get('name', ability_id)}** — {' • '.join(details)}"
        )

    embed = discord.Embed(
        title=f"{icon} {role} — {label} ({len(items)})",
        description="\n".join(lines) or "No abilities in this category.",
        color=color,
    )
    embed.set_footer(
        text=f"Page {page}/{total_pages} • Select an ability below for its description."
    )
    return embed


def build_ability_detail_embed(ability_id: str) -> discord.Embed:
    ability = ABILITIES.get(ability_id, {})
    slot = ability.get("slot", "skill")
    is_ult = slot == "ultimate"
    icon = ICONS["ult"] if is_ult else ICONS["skill"]
    metadata = [str(ability.get("role", "Unassigned")), slot.title()]
    if ability.get("type"):
        metadata.append(str(ability["type"]).title())
    if ability.get("cooldown") is not None:
        metadata.append(f"Cooldown: {ability['cooldown']} rounds")
    if ability.get("start_round") is not None:
        metadata.append(f"Starts Round {ability['start_round']}")
    metadata.append(_ability_energy_summary(ability, slot))

    embed = discord.Embed(
        title=f"{icon} {ability.get('name', ability_id)}",
        description=(
            f"`{ability_id}` — *{' • '.join(metadata)}*\n\n"
            f"{_format_ability_description(ability)}"
        ),
        color=0xE74C3C if is_ult else 0x3498DB,
    )

    users = []
    for game in GAMES.values():
        for character in game.get("characters", []):
            if character.get("skill") == ability_id or character.get("ultimate") == ability_id:
                users.append(f"{el_icon(character['element'])} **{character['name']}**")
    if users:
        embed.add_field(
            name=f"{ICONS['team']} Used By ({len(users)})",
            value=", ".join(users)[:1024],
            inline=False,
        )
    embed.set_footer(text="Choose another ability or switch category/role below.")
    return embed


class AbilitiesView(discord.ui.View):
    def __init__(
        self,
        owner_id: int,
        role: str | None = None,
        tab: str = "skill",
        page: int = 1,
        selected_id: str | None = None,
    ):
        super().__init__(timeout=VIEW_TIMEOUT)
        self.owner_id = owner_id
        self.role = role if role in _get_ability_roles() else None
        self.tab = "ultimate" if tab == "ultimate" else "skill"
        self.page = max(1, page)
        self.total_pages = 1
        self.selected_id = selected_id
        self.message: discord.Message | None = None
        self._sync_items()

    def current_embed(self) -> discord.Embed:
        if self.role is None:
            return build_ability_roles_embed()
        if self.selected_id and self.selected_id in ABILITIES:
            return build_ability_detail_embed(self.selected_id)
        return build_ability_list_embed(self.role, self.tab, self.page)

    def _sync_items(self) -> None:
        self.clear_items()
        roles = _get_ability_roles()
        if not roles:
            return

        if self.role is None:
            options = [
                discord.SelectOption(
                    label=role,
                    value=role,
                    description=(
                        f"{len(_get_abilities_by_slot('skill', role))} skills/passives • "
                        f"{len(_get_abilities_by_slot('ultimate', role))} ultimates"
                    )[:100],
                )
                for role in roles
            ]
            role_select = discord.ui.Select(
                placeholder="Select a role",
                min_values=1,
                max_values=1,
                options=options,
                row=0,
            )
            role_select.callback = self._on_role_select
            self.add_item(role_select)
            return

        role_options = [
            discord.SelectOption(
                label=role,
                value=role,
                default=(role == self.role),
            )
            for role in roles
        ]
        role_select = discord.ui.Select(
            placeholder=f"Role: {self.role}",
            min_values=1,
            max_values=1,
            options=role_options,
            row=0,
        )
        role_select.callback = self._on_role_select
        self.add_item(role_select)

        is_ult = self.tab == "ultimate"
        items = _get_abilities_by_slot(self.tab, self.role)
        self.total_pages = max(
            1, (len(items) + ABILITIES_PER_PAGE - 1) // ABILITIES_PER_PAGE
        )
        self.page = max(1, min(self.page, self.total_pages))
        chunk = items[(self.page - 1) * ABILITIES_PER_PAGE : self.page * ABILITIES_PER_PAGE]
        if chunk:
            options = []
            for ability_id, ability in chunk:
                detail = _ability_energy_summary(
                    ability, "ultimate" if is_ult else "skill"
                )
                if ability.get("cooldown") is not None:
                    detail = f"CD {ability['cooldown']} • {detail}"
                options.append(
                    discord.SelectOption(
                        label=ability.get("name", ability_id)[:100],
                        value=ability_id,
                        description=f"{ability_id} • {detail}"[:100],
                        emoji=btn_emoji("ult" if is_ult else "skill"),
                        default=(ability_id == self.selected_id),
                    )
                )
            ability_select = discord.ui.Select(
                placeholder=(
                    "Select an Ultimate"
                    if is_ult
                    else "Select a Skill or Passive"
                ),
                min_values=1,
                max_values=1,
                options=options,
                row=1,
            )
            ability_select.callback = self._on_select
            self.add_item(ability_select)

        for row, tab, label, icon_key in (
            (2, "skill", "Skills & Passives", "skill"),
            (2, "ultimate", "Ultimates", "ult"),
        ):
            tab_items = _get_abilities_by_slot(tab, self.role)
            tab_button = discord.ui.Button(
                label=f"{label} ({len(tab_items)})",
                style=(
                    discord.ButtonStyle.primary
                    if self.tab == tab
                    else discord.ButtonStyle.secondary
                ),
                emoji=btn_emoji(icon_key),
                disabled=(not tab_items),
                row=row,
            )
            tab_button.callback = self._make_tab_cb(tab)
            self.add_item(tab_button)

        prev_button = discord.ui.Button(
            label="◀",
            style=discord.ButtonStyle.secondary,
            disabled=(self.page <= 1),
            row=3,
        )
        prev_button.callback = self._on_prev
        self.add_item(prev_button)
        self.add_item(
            discord.ui.Button(
                label=f"{self.page}/{self.total_pages}",
                style=discord.ButtonStyle.secondary,
                disabled=True,
                row=3,
            )
        )
        next_button = discord.ui.Button(
            label="▶",
            style=discord.ButtonStyle.secondary,
            disabled=(self.page >= self.total_pages),
            row=3,
        )
        next_button.callback = self._on_next
        self.add_item(next_button)
        back_button = discord.ui.Button(
            label="Roles",
            style=discord.ButtonStyle.secondary,
            emoji="↩️",
            row=3,
        )
        back_button.callback = self._on_back_roles
        self.add_item(back_button)

        detail_button = discord.ui.Button(
            label="Back to Abilities",
            style=discord.ButtonStyle.secondary,
            disabled=(self.selected_id is None),
            row=3,
        )
        detail_button.callback = self._on_back_to_abilities
        self.add_item(detail_button)

    async def _check_owner(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "Only the player who ran this command can use these buttons.",
                ephemeral=True,
            )
            return False
        return True

    async def _on_role_select(self, interaction: discord.Interaction) -> None:
        if not await self._check_owner(interaction):
            return
        role = interaction.data["values"][0]
        if role not in _get_ability_roles():
            await interaction.response.send_message("Role not found.", ephemeral=True)
            return
        self.role = role
        self.tab = "skill"
        self.page = 1
        self.selected_id = None
        self._sync_items()
        await interaction.response.edit_message(embed=self.current_embed(), view=self)

    def _make_tab_cb(self, target_tab: str):
        async def _callback(interaction: discord.Interaction) -> None:
            if not await self._check_owner(interaction):
                return
            self.tab = target_tab
            self.page = 1
            self.selected_id = None
            self._sync_items()
            await interaction.response.edit_message(embed=self.current_embed(), view=self)

        return _callback

    async def _on_select(self, interaction: discord.Interaction) -> None:
        ability_id = interaction.data["values"][0]
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                embed=build_ability_detail_embed(ability_id),
                ephemeral=True,
            )
            return
        self.selected_id = ability_id
        self._sync_items()
        await interaction.response.edit_message(embed=self.current_embed(), view=self)

    async def _on_prev(self, interaction: discord.Interaction) -> None:
        if not await self._check_owner(interaction):
            return
        self.page = max(1, self.page - 1)
        self.selected_id = None
        self._sync_items()
        await interaction.response.edit_message(embed=self.current_embed(), view=self)

    async def _on_next(self, interaction: discord.Interaction) -> None:
        if not await self._check_owner(interaction):
            return
        self.page = min(self.total_pages, self.page + 1)
        self.selected_id = None
        self._sync_items()
        await interaction.response.edit_message(embed=self.current_embed(), view=self)

    async def _on_back_to_abilities(self, interaction: discord.Interaction) -> None:
        if not await self._check_owner(interaction):
            return
        self.selected_id = None
        self._sync_items()
        await interaction.response.edit_message(embed=self.current_embed(), view=self)

    async def _on_back_roles(self, interaction: discord.Interaction) -> None:
        if not await self._check_owner(interaction):
            return
        self.role = None
        self.page = 1
        self.selected_id = None
        self._sync_items()
        await interaction.response.edit_message(embed=self.current_embed(), view=self)

    async def on_timeout(self) -> None:
        for item in self.children:
            item.disabled = True
        await safe_edit_view(self.message, self)


@bot.command(name="abilities", aliases=["skills", "ability"])
async def list_abilities(ctx, *, query: str | None = None):
    if not ABILITIES:
        await ctx.send("No abilities defined in `abilities.json`.")
        return

    if query:
        ability_id = find_ability(query)
        if not ability_id:
            await ctx.send(
                f"Ability `{query}` not found. Check the list with `{PREFIX}abilities`."
            )
            return
        ability = ABILITIES[ability_id]
        role = ability.get("role")
        tab = "ultimate" if ability.get("slot") == "ultimate" else "skill"
        items = _get_abilities_by_slot(tab, role)
        index = next(
            (i for i, (candidate_id, _) in enumerate(items) if candidate_id == ability_id),
            0,
        )
        page = index // ABILITIES_PER_PAGE + 1
        view = AbilitiesView(
            ctx.author.id,
            role=role,
            tab=tab,
            page=page,
            selected_id=ability_id,
        )
        view.message = await ctx.send(
            embed=build_ability_detail_embed(ability_id),
            view=view,
        )
        return

    view = AbilitiesView(ctx.author.id)
    view.message = await ctx.send(embed=view.current_embed(), view=view)

DEX_PER_PAGE = 8


def _dex_ability_info(
    ability_id: str | None,
    variant: str | None = None,
) -> tuple[str, str]:
    if not ability_id:
        return "None", "-"
    ab_dict = globals().get("ABILITIES")
    if not isinstance(ab_dict, dict):
        loader = globals().get("_get_abilities_dict")
        ab_dict = loader() if callable(loader) else {}
    ab = ab_dict.get(ability_id) if isinstance(ab_dict, dict) else None
    if not isinstance(ab, dict):
        return str(ability_id), "Description not available yet."
    return (
        ab.get("name", str(ability_id)),
        _format_ability_description(ab, variant),
    )


def _dex_stats_line(char: dict) -> str:
    return (
        f"{ICONS['hp']} `{char.get('hp', 0)}` • "
        f"{ICONS['atk']} `{char.get('atk', 0)}` • "
        f"{ICONS['def']} `{char.get('def', 0)}` • "
        f"{ICONS['spd']} `{char.get('spd', 0)}`"
    )


def build_dex_list_embed(game: dict, chars: list[dict], page: int) -> discord.Embed:
    total_pages = max(1, (len(chars) + DEX_PER_PAGE - 1) // DEX_PER_PAGE)
    page = max(0, min(page, total_pages - 1))
    chunk = chars[page * DEX_PER_PAGE : (page + 1) * DEX_PER_PAGE]

    blocks = []
    for c in chunk:
        el = c.get("element", "Neutral")
        role_line = f" • Role: {c['role']}" if c.get("role") else ""
        path_line = f" • Path: {c['path']}" if c.get("path") else ""
        blocks.append(
            f"**{c['name']}**\n"
            f"{el_icon(el)} {el}{role_line}{path_line}\n"
            f"{_dex_stats_line(c)}"
        )

    embed = discord.Embed(
        title=f"{ICONS['box']} Character Dex — {game.get('name', 'Characters')}",
        description="\n\n".join(blocks) if blocks else "No characters yet.",
        color=0x5DADE2,
    )
    embed.set_footer(
        text=f"Page {page + 1}/{total_pages} • Select a character from the dropdown to view Skill & Ultimate"
    )
    return embed


def build_dex_detail_embed(
    char: dict,
) -> tuple[discord.Embed, discord.File | None]:
    el = normalize_element(char.get("element")) or char.get("element", "Neutral")
    path_line = f" • **{char['path']}**" if char.get("path") else ""
    skill_name, skill_desc = _dex_ability_info(
        char.get("skill"),
        char.get("echo_mode")
        or char.get("skill_scale_stat")
        or char.get("scale_stat"),
    )
    ult_name, ult_desc = _dex_ability_info(
        char.get("ultimate"),
        char.get("ult_scale_stat") or char.get("scale_stat"),
    )
    weak_txt = format_element_list(ELEMENT_WEAK_VS.get(el, []))

    embed = discord.Embed(
        title=char["name"],
        description=(
            f"{el_icon(el)} **{el}**{path_line}\n"
            f"Role: **{char.get('role') or 'Unassigned'}**\n"
            f"Weak vs.: {weak_txt}\n"
            f"{_dex_stats_line(char)}"
        ),
        color=0x5DADE2,
    )
    embed.add_field(
        name=f"{ICONS['skill']} Skill — {skill_name}",
        value=skill_desc[:1024] or "-",
        inline=False,
    )
    embed.add_field(
        name=f"{ICONS['ult']} Ultimate — {ult_name}",
        value=ult_desc[:1024] or "-",
        inline=False,
    )

    file_obj = _create_character_card_file(char)
    if file_obj:
        embed.set_thumbnail(url=f"attachment://{file_obj.filename}")
    else:
        icon = char.get("icon") or ""
        if icon.startswith("http"):
            embed.set_thumbnail(url=icon)

    embed.set_footer(text="Select another character from the dropdown or click Back.")
    return embed, file_obj


class DexView(OwnerView):
    def __init__(
        self,
        owner_id: int,
        game: dict,
        chars: list[dict],
        page: int = 0,
        selected_id: str | None = None,
    ):
        super().__init__(owner_id, timeout=180)
        self.game = game
        self.chars = chars
        self.char_map = {str(c["id"]): c for c in chars}
        self.total_pages = max(1, (len(chars) + DEX_PER_PAGE - 1) // DEX_PER_PAGE)
        self.page = max(0, min(page, self.total_pages - 1))
        self.selected_id = selected_id
        self._sync_items()

    def _current_embed(self) -> tuple[discord.Embed, discord.File | None]:
        if self.selected_id and self.selected_id in self.char_map:
            return build_dex_detail_embed(self.char_map[self.selected_id])
        return build_dex_list_embed(self.game, self.chars, self.page), None

    async def _edit_current_embed(self, interaction: discord.Interaction) -> None:
        embed, file_obj = self._current_embed()
        await interaction.response.edit_message(
            embed=embed,
            attachments=[file_obj] if file_obj else [],
            view=self,
        )

    def _sync_items(self) -> None:
        self.clear_items()
        chunk = self.chars[self.page * DEX_PER_PAGE : (self.page + 1) * DEX_PER_PAGE]

        if chunk:
            options = [
                discord.SelectOption(
                    label=c["name"][:100],
                    value=str(c["id"])[:100],
                    description=f"{c.get('element', '?')} • {c.get('path', '?')}"[:100],
                    default=(str(c["id"]) == self.selected_id),
                )
                for c in chunk
            ]
            select = discord.ui.Select(
                placeholder="Select a character to view Skill & Ult...",
                options=options,
                min_values=1,
                max_values=1,
                row=0,
            )
            select.callback = self._on_select
            self.add_item(select)

        if self.selected_id:
            back_btn = discord.ui.Button(
                label="Back",
                style=discord.ButtonStyle.secondary,
                row=1,
            )
            back_btn.callback = self._on_back
            self.add_item(back_btn)
        elif self.total_pages > 1:
            prev_btn = discord.ui.Button(
                label="◀",
                style=discord.ButtonStyle.secondary,
                disabled=(self.page <= 0),
                row=1,
            )
            prev_btn.callback = self._on_prev
            self.add_item(prev_btn)

            page_btn = discord.ui.Button(
                label=f"{self.page + 1} / {self.total_pages}",
                style=discord.ButtonStyle.secondary,
                disabled=True,
                row=1,
            )
            self.add_item(page_btn)

            next_btn = discord.ui.Button(
                label="▶",
                style=discord.ButtonStyle.secondary,
                disabled=(self.page >= self.total_pages - 1),
                row=1,
            )
            next_btn.callback = self._on_next
            self.add_item(next_btn)

    async def _on_select(self, interaction: discord.Interaction) -> None:
        self.selected_id = interaction.data["values"][0]
        self._sync_items()
        await self._edit_current_embed(interaction)

    async def _on_back(self, interaction: discord.Interaction) -> None:
        self.selected_id = None
        self._sync_items()
        await self._edit_current_embed(interaction)

    async def _on_prev(self, interaction: discord.Interaction) -> None:
        self.page = max(0, self.page - 1)
        self._sync_items()
        await self._edit_current_embed(interaction)

    async def _on_next(self, interaction: discord.Interaction) -> None:
        self.page = min(self.total_pages - 1, self.page + 1)
        self._sync_items()
        await self._edit_current_embed(interaction)

    async def on_timeout(self) -> None:
        for item in self.children:
            item.disabled = True
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except (discord.NotFound, discord.HTTPException):
                pass


@bot.command(name="dex")
async def dex(ctx, *, query: str | None = None):
    game = resolve_game(DEFAULT_GAME)
    if not game:
        await ctx.send("Game not found.")
        return

    chars = sorted(game.get("characters", []), key=lambda c: c.get("name", "").lower())
    if not chars:
        await ctx.send("No characters in the database yet.")
        return

    selected_id = None
    start_page = 0

    if query:
        q = query.strip().lower()
        found_idx = next(
            (i for i, c in enumerate(chars) if str(c["id"]).lower() == q or c["name"].lower() == q),
            None,
        )
        if found_idx is None:
            found_idx = next(
                (i for i, c in enumerate(chars) if q in c["name"].lower()),
                None,
            )
        if found_idx is None:
            await ctx.send(f"Character `{query}` not found. Check the full list with `{PREFIX}dex`.")
            return
        selected_id = str(chars[found_idx]["id"])
        start_page = found_idx // DEX_PER_PAGE

    view = DexView(ctx.author.id, game, chars, page=start_page, selected_id=selected_id)
    embed, file_obj = view._current_embed()
    if file_obj:
        view.message = await ctx.send(embed=embed, file=file_obj, view=view)
    else:
        view.message = await ctx.send(embed=embed, view=view)

def build_banner_embed(
    user: discord.abc.User,
    game: dict,
    view_banner_id: str | None = None,
    view_game_id: str | None = None,
) -> tuple[discord.Embed, discord.File | None]:
    active_game_id, active_id = DEFAULT_BANNER_GAME, ""

    with sqlite3.connect(DB_PATH) as conn:
        active_game_id, active_id = get_active_banner_selection(conn, user.id, game)
        conn.commit()

    selected_game_id = view_game_id or active_game_id
    banners = get_game_banners(game, selected_game_id)
    if not banners:
        return discord.Embed(
            title=f"{ICONS['target']} {game_display_name(selected_game_id)}",
            description="No banners are configured for this game yet.",
            color=0x3498DB,
        ), None
    bid = view_banner_id if (view_banner_id and view_banner_id in banners) else None
    if bid is None:
        bid = active_id if active_game_id == selected_game_id and active_id in banners else None
    if bid is None:
        bid = get_default_banner_id(game, selected_game_id) or next(iter(banners))
    b = banners[bid]
    chars = [
        char for char in game.get("characters", [])
        if character_game_id(char) == selected_game_id
    ]
    char_by_id = {c["id"]: c for c in chars}

    with sqlite3.connect(DB_PATH) as conn:
        pity_group = b.get("pity_group", bid)
        pity_5, pity_4, guaranteed_5 = get_banner_pity(conn, user.id, game["id"], pity_group)
        featured_ids, rotation_ts = get_banner_rotation(conn, game["id"], bid, b)
        conn.commit()

    color = int(str(b.get("color", "9B59B6")).lstrip("#"), 16)
    pity_cfg = game.get("pity", {})
    hard_5 = pity_cfg.get("hard_5", 90)
    hard_4 = pity_cfg.get("hard_4", 10)

    def _fmt_chars(ids: list[str]) -> str:
        items = [
            f"{el_icon(char_by_id[cid]['element'])} **{char_by_id[cid]['name']}**"
            for cid in ids
            if cid in char_by_id
        ]
        return ", ".join(items) or "Empty"

    is_active = bid == active_id and selected_game_id == active_game_id
    status_tag = "✅ **Active Banner**" if is_active else "👀 Preview"
    rotation_text = (
        f"\nFeatured rotation resets <t:{rotation_ts}:R> (daily at 00:00 UTC)."
        if rotation_ts is not None
        else ""
    )
    embed = discord.Embed(
        title=f"{b.get('emoji', ICONS['target'])} {b['name']}",
        description=(
            f"Game: **{game_display_name(selected_game_id)}** • {status_tag}\n"
            f"Pity Group: `{pity_group}` • `{PULL_COST}` Jades/pull{rotation_text}"
        ),
        color=color,
    )

    if b.get("has_5050"):
        embed.add_field(name="⭐ Rate-Up 5★ (50/50)", value=_fmt_chars(featured_ids), inline=False)
        embed.add_field(name="🔄 Lost 50/50 (Standard Pool)", value=_fmt_chars(b.get("standard_5", [])), inline=False)
        g_txt = "🟢 **GUARANTEED**" if guaranteed_5 else "🎲 **50/50**"
    elif b.get("type") == "limited":
        embed.add_field(name="⭐ Featured 5★ (No 50/50)", value=_fmt_chars(featured_ids), inline=False)
        g_txt = "➖ No 50/50 pool configured"
    else:
        embed.add_field(name="⭐ Pool 5★ (Standard)", value=_fmt_chars(b.get("standard_5", [])), inline=False)
        g_txt = "➖ No 50/50"

    thumbnail_ids = featured_ids or b.get("standard_5", [])
    thumbnail_char = char_by_id.get(thumbnail_ids[0]) if thumbnail_ids else None
    thumbnail_file = _create_character_card_file(thumbnail_char) if thumbnail_char else None
    if thumbnail_file:
        embed.set_thumbnail(url=f"attachment://{thumbnail_file.filename}")
    elif thumbnail_char and (thumbnail_char.get("icon") or "").startswith("http"):
        embed.set_thumbnail(url=thumbnail_char["icon"])

    pool_4 = [char for char in chars if char.get("rarity") == 4]
    pity_4_text = f"`{pity_4}/{hard_4}`" if pool_4 else "Not available (no 4★ characters configured)"
    embed.add_field(
        name="📊 Your Pity",
        value=f"5★: **`{pity_5}/{hard_5}`** • 4★: **{pity_4_text}** • Status: {g_txt}",
        inline=False,
    )
    embed.set_footer(text=f"Choose a game, then its banner • View all characters: {PREFIX}dex")
    return embed, thumbnail_file

class BannerView(OwnerView):
    def __init__(
        self,
        owner_id: int,
        game_id: str,
        active_id: str,
    ):
        super().__init__(owner_id, timeout=VIEW_TIMEOUT)
        self.game_id = game_id
        self.active_id = active_id
        self.busy = False

        game = resolve_game(DEFAULT_GAME)
        catalog = get_game_catalog(game)
        banners = get_game_banners(game, game_id) if game else {}
        game_options = [
            discord.SelectOption(
                label=metadata.get("name", game_display_name(catalog_game_id))[:100],
                value=catalog_game_id,
                default=(catalog_game_id == game_id),
            )
            for catalog_game_id, metadata in list(catalog.items())[:25]
        ]
        game_select = discord.ui.Select(
            placeholder="1. Select a game",
            min_values=1,
            max_values=1,
            options=game_options,
            row=0,
        )
        game_select.callback = self._on_game_select
        self.add_item(game_select)

        options = []
        for bid, b in list(banners.items())[:25]:
            if b.get("type") == "limited":
                desc = "Limited (50/50)" if b.get("has_5050") else "Limited (no 50/50 pool)"
            else:
                desc = "Standard Pool"
            if bid == active_id:
                desc += " • Active"
            options.append(
                discord.SelectOption(
                    label=b["name"][:100],
                    value=bid,
                    description=desc[:100],
                    emoji=b.get("emoji", "🎯"),
                    default=(bid == active_id),
                )
            )

        if options:
            select = discord.ui.Select(
                placeholder="2. Select a banner",
                min_values=1,
                max_values=1,
                options=options,
                row=1,
            )
            select.callback = self._on_banner_select
            self.add_item(select)

        pull1_btn = discord.ui.Button(
            label=f"Pull 1x ({PULL_COST})",
            style=discord.ButtonStyle.primary,
            emoji="✨",
            row=2,
        )
        pull1_btn.callback = self._on_pull_one
        self.add_item(pull1_btn)

        pull10_btn = discord.ui.Button(
            label=f"Pull 10x ({PULL10_COST:,})",
            style=discord.ButtonStyle.success,
            emoji="🌟",
            row=2,
        )
        pull10_btn.callback = self._on_pull_ten
        self.add_item(pull10_btn)

    async def _on_game_select(self, interaction: discord.Interaction) -> None:
        if self.busy:
            await interaction.response.defer()
            return
        selected_game_id = interaction.data["values"][0]
        game = resolve_game(DEFAULT_GAME)
        if not game or selected_game_id not in get_game_catalog(game):
            await interaction.response.send_message("Game not found.", ephemeral=True)
            return

        with sqlite3.connect(DB_PATH) as conn:
            active_game_id, active_id = get_active_banner_selection(
                conn, interaction.user.id, game
            )
        if selected_game_id != active_game_id:
            active_id = get_default_banner_id(game, selected_game_id) or ""
            if active_id:
                with sqlite3.connect(DB_PATH) as conn:
                    set_active_banner_id(
                        conn, interaction.user.id, selected_game_id, active_id
                    )
                    conn.commit()

        self.stop()
        new_view = BannerView(self.owner_id, selected_game_id, active_id)
        new_view.message = interaction.message
        embed, file_obj = build_banner_embed(
            interaction.user,
            game,
            view_banner_id=active_id,
            view_game_id=selected_game_id,
        )
        await interaction.response.edit_message(
            embed=embed,
            attachments=[file_obj] if file_obj else [],
            view=new_view,
        )

    async def _on_banner_select(self, interaction: discord.Interaction) -> None:
        if self.busy:
            await interaction.response.defer()
            return
        bid = interaction.data["values"][0]
        game = resolve_game(DEFAULT_GAME)
        if not game or bid not in get_game_banners(game, self.game_id):
            await interaction.response.send_message("Banner not found.", ephemeral=True)
            return

        with sqlite3.connect(DB_PATH) as conn:
            set_active_banner_id(conn, interaction.user.id, self.game_id, bid)
            conn.commit()

        self.stop()
        new_view = BannerView(self.owner_id, self.game_id, active_id=bid)
        new_view.message = interaction.message
        embed, file_obj = build_banner_embed(
            interaction.user,
            game,
            view_banner_id=bid,
            view_game_id=self.game_id,
        )
        await interaction.response.edit_message(
            embed=embed,
            attachments=[file_obj] if file_obj else [],
            view=new_view,
        )

    async def _do_pull(self, interaction: discord.Interaction, count: int) -> None:
        if self.busy:
            await interaction.response.defer()
            return
        game = resolve_game(DEFAULT_GAME)
        if not game:
            await interaction.response.send_message("Game not found.", ephemeral=True)
            return

        self.busy = True
        try:
            await interaction.response.defer()
            if count == 10:
                embed, file_obj, err = execute_pull_ten(interaction.user, game)
            else:
                embed, file_obj, err = execute_pull_one(interaction.user, game)

            if err:
                await interaction.followup.send(err)
                return

            result_view = PullAgainView(interaction.user.id, game["id"], disable_on_click=True)
            kwargs = {"embed": embed, "view": result_view}
            if file_obj is not None:
                kwargs["file"] = file_obj
            result_view.message = await interaction.followup.send(**kwargs, wait=True)

            if interaction.message is not None:
                try:
                    banner_embed, banner_file = build_banner_embed(
                        interaction.user,
                        game,
                        view_banner_id=self.active_id,
                        view_game_id=self.game_id,
                    )
                    await interaction.message.edit(
                        embed=banner_embed,
                        attachments=[banner_file] if banner_file else [],
                        view=self,
                    )
                except discord.HTTPException:
                    pass
        finally:
            self.busy = False

    async def _on_pull_one(self, interaction: discord.Interaction) -> None:
        await self._do_pull(interaction, 1)

    async def _on_pull_ten(self, interaction: discord.Interaction) -> None:
        await self._do_pull(interaction, 10)

    async def on_timeout(self) -> None:
        for item in self.children:
            item.disabled = True
        await safe_edit_view(self.message, self)


@bot.command(name="banner", aliases=["banners"])
async def banner(ctx, *, query: str | None = None):
    game = resolve_game(DEFAULT_GAME)
    if not game:
        await ctx.send("The shared collection is unavailable.")
        return

    selected_game_id, bid = DEFAULT_BANNER_GAME, None
    if query:
        q_clean = query.strip()
        selected_game_id = resolve_catalog_game(q_clean)
        banner_query = None
        if selected_game_id is None:
            catalog = get_game_catalog(game)
            candidates = [
                (game_id, name)
                for game_id, metadata in catalog.items()
                for name in [metadata.get("name", ""), *metadata.get("aliases", []), game_id]
                if name
            ]
            for game_id, name in sorted(candidates, key=lambda pair: len(pair[1]), reverse=True):
                prefix = name.lower()
                if q_clean.lower().startswith(prefix + " "):
                    selected_game_id = game_id
                    banner_query = q_clean[len(name):].strip()
                    break

        if selected_game_id is not None:
            if banner_query:
                bid, _ = resolve_banner(game, banner_query, selected_game_id)
            else:
                bid = get_default_banner_id(game, selected_game_id)
        else:
            bid, found_banner = resolve_banner(game, q_clean)
            if found_banner:
                selected_game_id = get_banner_game_id(found_banner)

        if not bid:
            await ctx.send(
                f"Game or banner `{q_clean}` not found. Use `{PREFIX}banner` to browse available games."
            )
            return

    if not get_game_banners(game, selected_game_id):
        await ctx.send("No banner configuration is available.")
        return

    with sqlite3.connect(DB_PATH) as conn:
        if not bid:
            active_game_id, bid = get_active_banner_selection(conn, ctx.author.id, game)
            selected_game_id = active_game_id
        else:
            set_active_banner_id(conn, ctx.author.id, selected_game_id, bid)
        conn.commit()

    view = BannerView(ctx.author.id, selected_game_id, active_id=bid)
    banner_embed, banner_file = build_banner_embed(
        ctx.author,
        game,
        view_banner_id=bid,
        view_game_id=selected_game_id,
    )
    send_kwargs = {
        "content": f"{ICONS['target']} **Banner**",
        "embed": banner_embed,
        "view": view,
    }
    if banner_file:
        send_kwargs["file"] = banner_file
    view.message = await ctx.send(
        **send_kwargs,
    )

# ---------- Pull Commands ----------
@bot.command(name="pull", aliases=["warp"])
async def pull(ctx):
    game = resolve_game(DEFAULT_GAME)
    if not game:
        await ctx.send("The shared collection is unavailable.")
        return
    embed, file_obj, err = execute_pull_one(ctx.author, game)
    if err:
        await ctx.send(err)
        return
    view = PullAgainView(ctx.author.id, game["id"], disable_on_click=True)
    kwargs = {"embed": embed, "view": view}
    if file_obj is not None:
        kwargs["file"] = file_obj
    view.message = await ctx.send(**kwargs)


@bot.command(name="pull10", aliases=["warp10"])
async def pull10(ctx):
    game = resolve_game(DEFAULT_GAME)
    if not game:
        await ctx.send("The shared collection is unavailable.")
        return
    embed, file_obj, err = execute_pull_ten(ctx.author, game)
    if err:
        await ctx.send(err)
        return
    view = PullAgainView(ctx.author.id, game["id"], disable_on_click=True)
    kwargs = {"embed": embed, "view": view}
    if file_obj is not None:
        kwargs["file"] = file_obj
    view.message = await ctx.send(**kwargs)


# ---------- Leveling / Shard Upgrades ----------
@bot.command(name="level", aliases=["lv", "lvl", "upgrade"])
async def level_char(ctx, *, args: str):
    game = resolve_game(DEFAULT_GAME)
    if not game or not game.get("characters"):
        await ctx.send(f"No characters loaded in `games/{DEFAULT_GAME}.json`.")
        return

    raw = args.strip()
    char = find_char(game, raw)
    amount: int | str = 1
    if char is None:
        parts = raw.rsplit(maxsplit=1)
        if len(parts) == 2 and (parts[1].isdigit() or parts[1].lower() == "max"):
            amount = "max" if parts[1].lower() == "max" else int(parts[1])
            char = find_char(game, parts[0])

    if char is None:
        await ctx.send(f"Couldn't find character in `{raw}`.")
        return

    if isinstance(amount, int) and amount < 1:
        await ctx.send("Level amount must be at least `1` (or type `max`).")
        return

    with sqlite3.connect(DB_PATH) as conn:
        row = conn.execute(
            """
            SELECT copies, level, COALESCE(ascension, 0)
            FROM inventory
            WHERE user_id=? AND game=? AND char_id=?
            """,
            (ctx.author.id, game["id"], char["id"]),
        ).fetchone()
        if not row:
            await ctx.send(f"You don't own **{char['name']}** yet.")
            return

        copies, cur_lv, cur_asc = row
        cur_lv = max(1, min(MAX_LEVEL, int(cur_lv)))
        asc = max(min_ascension_for_level(cur_lv), min(MAX_ASCENSION, int(cur_asc)))
        cap = level_cap_for_ascension(asc)

        if cur_lv >= MAX_LEVEL:
            await ctx.send(f"**{char['name']}** is already maxed out at **`Lv.{MAX_LEVEL}/{MAX_LEVEL}`** (`A{MAX_ASCENSION}`).")
            return

        if cur_lv >= cap:
            next_cap = level_cap_for_ascension(asc + 1)
            s_cost, j_cost = ASCENSION_COSTS[asc]
            s_cost = _guild_system.apply_upgrade_discount(conn, ctx.author.id, s_cost)
            j_cost = _guild_system.apply_upgrade_discount(conn, ctx.author.id, j_cost)
            await ctx.send(
                f"**{char['name']}** hit the cap at **`Lv.{cur_lv}/{cap}`** (`A{asc}`).\n"
                f"Ascend first with `{PREFIX}ascend {char['name']}` → cap **`{next_cap}`** "
                f"(cost: {ICONS['shard']} **`{s_cost}`** + {ICONS['jade']} **`{j_cost:,}`**)."
            )
            return

        shard_bal = get_total_shards(conn, ctx.author.id, game["id"])
        discount_level = _guild_system.get_user_guild_buff_levels(
            conn, ctx.author.id
        ).get("discount", 0)
        sim_lv = cur_lv
        total_cost = 0
        steps = 0
        max_steps = (cap - cur_lv) if amount == "max" else min(int(amount), cap - cur_lv)

        while steps < max_steps:
            step_cost = _guild_system.apply_upgrade_discount(
                conn, ctx.author.id, shard_cost_for_next_level(sim_lv), discount_level
            )
            if total_cost + step_cost > shard_bal:
                break
            total_cost += step_cost
            sim_lv += 1
            steps += 1

        if steps == 0:
            need = _guild_system.apply_upgrade_discount(
                conn, ctx.author.id, shard_cost_for_next_level(cur_lv), discount_level
            )
            await ctx.send(
                f"Not enough shards to reach **`Lv.{cur_lv + 1}`**.\n"
                f"Need {ICONS['shard']} **`{need}`**, you have **`{shard_bal}`**."
            )
            return

        if not spend_shards(conn, ctx.author.id, game["id"], total_cost):
            conn.rollback()
            await ctx.send("Failed to deduct shards. Please try again.")
            return

        conn.execute(
            """
            UPDATE inventory
            SET level=?, ascension=?
            WHERE user_id=? AND game=? AND char_id=?
            """,
            (sim_lv, asc, ctx.author.id, game["id"], char["id"]),
        )
        rem_shards = get_total_shards(conn, ctx.author.id, game["id"])
        track_quest(conn, ctx.author.id, game["id"], "invest_action", 1)
        conn.commit()

    old_st = compute_stats(char, copies, cur_lv, asc)
    new_st = compute_stats(char, copies, sim_lv, asc)

    cap_note = ""
    if sim_lv >= cap and cap < MAX_LEVEL:
        next_cap = level_cap_for_ascension(asc + 1)
        s_cost, j_cost = ASCENSION_COSTS[asc]
        s_cost = _guild_system.apply_upgrade_discount(
            conn, ctx.author.id, s_cost, discount_level
        )
        j_cost = _guild_system.apply_upgrade_discount(
            conn, ctx.author.id, j_cost, discount_level
        )
        cap_note = (
            f"\n{ICONS['target']} Hit `A{asc}` cap — run `{PREFIX}ascend {char['name']}` "
            f"→ cap **`{next_cap}`** ({ICONS['shard']} `{s_cost}` + {ICONS['jade']} `{j_cost:,}`)"
        )

    embed = discord.Embed(
        title=f"{ICONS['level']} Level Up — {char['name']}",
        description=(
            f"**`Lv.{cur_lv}/{cap}` → `Lv.{sim_lv}/{cap}`** (`A{asc}` • `+{steps}` level)\n"
            f"{ICONS['hp']} `{old_st['hp']}` → **`{new_st['hp']}`** • "
            f"{ICONS['atk']} `{old_st['atk']}` → **`{new_st['atk']}`**\n"
            f"{ICONS['def']} `{old_st['def']}` → **`{new_st['def']}`** • "
            f"{ICONS['spd']} `{old_st['spd']}` → **`{new_st['spd']}`**\n"
            f"Cost: {ICONS['shard']} **`{total_cost:,}`** (remaining: `{rem_shards:,}`)"
            f"{cap_note}"
        ),
        color=0x5DADE2,
    )
    if (char.get("icon") or "").startswith("http"):
        embed.set_thumbnail(url=char["icon"])
    await ctx.send(embed=embed)


@bot.command(name="ascend", aliases=["asc", "ascension"])
async def ascend_char(ctx, *, args: str):
    game = resolve_game(DEFAULT_GAME)
    if not game or not game.get("characters"):
        await ctx.send(f"No characters loaded in `games/{DEFAULT_GAME}.json`.")
        return

    raw = args.strip()
    char = find_char(game, raw)
    if char is None:
        await ctx.send(f"Couldn't find character in `{raw}`.")
        return

    with sqlite3.connect(DB_PATH) as conn:
        row = conn.execute(
            """
            SELECT copies, level, COALESCE(ascension, 0)
            FROM inventory
            WHERE user_id=? AND game=? AND char_id=?
            """,
            (ctx.author.id, game["id"], char["id"]),
        ).fetchone()
        if not row:
            await ctx.send(f"You don't own **{char['name']}** yet.")
            return

        copies, cur_lv, cur_asc = row
        cur_lv = max(1, min(MAX_LEVEL, int(cur_lv)))
        asc = max(min_ascension_for_level(cur_lv), min(MAX_ASCENSION, int(cur_asc)))
        cap = level_cap_for_ascension(asc)

        if asc >= MAX_ASCENSION:
            await ctx.send(
                f"**{char['name']}** is already at max Ascension **`A{MAX_ASCENSION}`** (cap `Lv.{MAX_LEVEL}`)."
            )
            return

        if cur_lv < cap:
            await ctx.send(
                f"**{char['name']}** must reach **`Lv.{cap}`** before ascending "
                f"(currently `Lv.{cur_lv}/{cap}`). Use `{PREFIX}level {char['name']} max`."
            )
            return

        shard_cost, jade_cost = ASCENSION_COSTS[asc]
        discount_level = _guild_system.get_user_guild_buff_levels(
            conn, ctx.author.id
        ).get("discount", 0)
        shard_cost = _guild_system.apply_upgrade_discount(
            conn, ctx.author.id, shard_cost, discount_level
        )
        jade_cost = _guild_system.apply_upgrade_discount(
            conn, ctx.author.id, jade_cost, discount_level
        )
        shard_bal = get_total_shards(conn, ctx.author.id, game["id"])
        jade_bal = get_jades(conn, ctx.author.id, game["id"])

        if shard_bal < shard_cost or jade_bal < jade_cost:
            next_cap = level_cap_for_ascension(asc + 1)
            await ctx.send(
                f"Not enough materials to ascend **{char['name']}** (`A{asc} → A{asc + 1}`, cap `{next_cap}`):\n"
                f"• {ICONS['shard']} Shard: **`{shard_bal:,}` / `{shard_cost:,}`**\n"
                f"• {ICONS['jade']} Jades: **`{jade_bal:,}` / `{jade_cost:,}`**"
            )
            return

        if not spend_shards(conn, ctx.author.id, game["id"], shard_cost):
            conn.rollback()
            await ctx.send("Failed to deduct shards. Please try again.")
            return

        rem_jades = add_jades(conn, ctx.author.id, game["id"], -jade_cost)
        new_asc = asc + 1
        new_cap = level_cap_for_ascension(new_asc)

        conn.execute(
            """
            UPDATE inventory
            SET ascension=?
            WHERE user_id=? AND game=? AND char_id=?
            """,
            (new_asc, ctx.author.id, game["id"], char["id"]),
        )
        rem_shards = get_total_shards(conn, ctx.author.id, game["id"])
        track_quest(conn, ctx.author.id, game["id"], "invest_action", 1)
        conn.commit()

    old_st = compute_stats(char, copies, cur_lv, asc)
    new_st = compute_stats(char, copies, cur_lv, new_asc)

    embed = discord.Embed(
        title=f"{ICONS['star']} Ascended — {char['name']}",
        description=(
            f"**`A{asc}` → `A{new_asc}`** • Level Cap: **`Lv.{cap}` → `Lv.{new_cap}`**\n"
            f"{ICONS['hp']} `{old_st['hp']}` → **`{new_st['hp']}`** • "
            f"{ICONS['atk']} `{old_st['atk']}` → **`{new_st['atk']}`**\n"
            f"{ICONS['def']} `{old_st['def']}` → **`{new_st['def']}`** • "
            f"{ICONS['spd']} `{old_st['spd']}` → **`{new_st['spd']}`**\n"
            f"Cost: {ICONS['shard']} **`{shard_cost:,}`** (remaining: `{rem_shards:,}`) • "
            f"{ICONS['jade']} **`{jade_cost:,}`** (remaining: `{rem_jades:,}`)\n"
            f"Continue leveling: `{PREFIX}level {char['name']} max`"
        ),
        color=0xF1C40F,
    )
    if (char.get("icon") or "").startswith("http"):
        embed.set_thumbnail(url=char["icon"])
    await ctx.send(embed=embed)

# ---------- Roster / Inventory & View ----------
@bot.command(name="roster", aliases=["inventory", "inv", "box"])
async def roster(ctx, *args):
    page = 1
    show_missing = False
    element_filter = None
    vestige_filter = None
    idx = 0

    while idx < len(args):
        arg = args[idx]
        a = arg.lower()
        if a in ("missing", "unowned"):
            show_missing = True
        elif a.isdigit():
            page = max(1, int(arg))
        elif a in ("-e", "--element"):
            if idx + 1 >= len(args):
                await ctx.send(
                    f"Missing element. Use `{PREFIX}inv -e neutral` "
                    f"(available: {', '.join(ELEMENT_ORDER)})."
                )
                return
            element_filter = normalize_element(args[idx + 1])
            if element_filter is None:
                await ctx.send(
                    f"Unknown element `{args[idx + 1]}`. "
                    f"Available: {', '.join(ELEMENT_ORDER)}."
                )
                return
            idx += 1
        elif a in ("-v", "-vestige", "--vestige"):
            if idx + 1 >= len(args):
                await ctx.send(
                    f"Missing Vestige rank. Use `{PREFIX}inv -vestige 6` "
                    f"(valid range: 0-{MAX_EIDOLON})."
                )
                return
            try:
                vestige_filter = int(args[idx + 1])
            except ValueError:
                await ctx.send(
                    f"Invalid Vestige rank `{args[idx + 1]}`. "
                    f"Use a number from `0` to `{MAX_EIDOLON}`."
                )
                return
            if not 0 <= vestige_filter <= MAX_EIDOLON:
                await ctx.send(
                    f"Vestige rank must be from `0` to `{MAX_EIDOLON}`."
                )
                return
            idx += 1
        else:
            await ctx.send(
                f"Unknown option `{arg}`. Try `{PREFIX}inv`, `{PREFIX}inv 2`, "
                f"`{PREFIX}inv -e neutral`, `{PREFIX}inv -vestige 6`, "
                f"`{PREFIX}inv missing`, or `{PREFIX}view <name>`."
            )
            return
        idx += 1

    if show_missing and (element_filter is not None or vestige_filter is not None):
        await ctx.send(
            "Element and Vestige filters apply to owned inventory; "
            f"they cannot be combined with `{PREFIX}inv missing`."
        )
        return

    game = resolve_game(DEFAULT_GAME)
    if not game:
        await ctx.send("The shared collection is unavailable.")
        return

    embed, cur_page, total_pages = build_roster_embed(
        ctx.author,
        game,
        page=page,
        show_missing=show_missing,
        element_filter=element_filter,
        vestige_filter=vestige_filter,
    )
    if embed is None:
        with sqlite3.connect(DB_PATH) as conn:
            jades = get_jades(conn, ctx.author.id, game["id"])
            conn.commit()
        await ctx.send(
            f"Your roster is empty. Pull with `{PREFIX}pull` or `{PREFIX}pull10` "
            f"(you have {ICONS['jade']} **`{jades:,}`** Jades)!"
        )
        return

    view = RosterView(
        ctx.author.id,
        game["id"],
        cur_page,
        total_pages,
        show_missing=show_missing,
        element_filter=element_filter,
        vestige_filter=vestige_filter,
    )
    view.message = await ctx.send(embed=embed, view=view)


@bot.command(name="card", aliases=["view", "char", "info"])
async def card(ctx, *, query: str):
    for game in GAMES.values():
        c = find_char(game, query)
        if c:
            with sqlite3.connect(DB_PATH) as conn:
                row = conn.execute(
                    "SELECT copies, COALESCE(level, 1), COALESCE(ascension, 0) FROM inventory WHERE user_id=? AND game=? AND char_id=?",
                    (ctx.author.id, game["id"], c["id"]),
                ).fetchone()
            copies = row[0] if row else None
            lvl = max(1, min(MAX_LEVEL, row[1])) if row else 1
            asc = max(min_ascension_for_level(lvl), min(MAX_ASCENSION, int(row[2]))) if row else 0
            if copies:
                next_info = (
                    f"Next Lv: {shard_cost_for_next_level(lvl)} shards"
                    if lvl < MAX_LEVEL
                    else "MAX LV"
                )
                owned_text = f"Owned: Lv.{lvl} V{min(copies - 1, MAX_EIDOLON)} ({copies}x) • {next_info}"
            else:
                owned_text = "Not owned yet"

            embed, file_obj = build_character_embed(
                c,
                footer_text=f"{owned_text} • Back: {PREFIX}roster",
                copies=copies,
                level=lvl,
                ascension=asc,
                use_element_color=True,
                show_eidolon_bonus=True,
            )
            if file_obj is not None:
                await ctx.send(embed=embed, file=file_obj)
            else:
                await ctx.send(embed=embed)
            return
    await ctx.send(f"Couldn't find a character matching `{query}`.")


@bot.command(name="pity")
async def pity(ctx, *, query: str | None = None):
    game = resolve_game(DEFAULT_GAME)
    if not game:
        await ctx.send("The shared collection is unavailable.")
        return

    with sqlite3.connect(DB_PATH) as conn:
        active_game_id, active_bid = get_active_banner_selection(conn, ctx.author.id, game)
        selected_game_id = active_game_id
        target_bid = None
        if query:
            q_clean = query.strip()
            selected_game_id = resolve_catalog_game(q_clean) or active_game_id
            if selected_game_id == active_game_id and not resolve_catalog_game(q_clean):
                target_bid, target_banner = resolve_banner(game, q_clean)
                if target_banner:
                    selected_game_id = get_banner_game_id(target_banner)
                else:
                    await ctx.send(f"Unknown game or banner `{q_clean}`.")
                    return

        banners = get_game_banners(game, selected_game_id)
        if not banners:
            await ctx.send(f"No banners are configured for {game_display_name(selected_game_id)}.")
            return
        bid = target_bid or (
            active_bid if active_game_id == selected_game_id and active_bid in banners
            else get_default_banner_id(game, selected_game_id)
        )
        if bid not in banners:
            bid = next(iter(banners))
        banner_cfg = banners[bid]
        pity_group = banner_cfg.get("pity_group", bid)
        pity_5, pity_4, guaranteed_5 = get_banner_pity(
            conn, ctx.author.id, game["id"], pity_group
        )
        all_banners = get_game_banners(game)
        group_names: dict[str, list[str]] = {}
        for other_id, other_banner in all_banners.items():
            other_group = other_banner.get("pity_group", other_id)
            if other_group == pity_group:
                continue
            label = (
                f"{game_display_name(get_banner_game_id(other_banner))}: "
                f"{other_banner['name']}"
            )
            group_names.setdefault(other_group, []).append(label)
        other_lines = []
        for other_group, names in group_names.items():
            p5, p4, g5 = get_banner_pity(conn, ctx.author.id, game["id"], other_group)
            other_lines.append(
                f"**{', '.join(names)}** (`{other_group}`) — "
                f"5★ `{p5}/{game['pity']['hard_5']}` | "
                f"4★ `{p4}/{game['pity']['hard_4']}` | "
                f"Guaranteed `{ 'Yes' if g5 else 'No' }`"
            )
        jades = get_jades(conn, ctx.author.id, game["id"])
        conn.commit()

    char_pool = [
        char for char in game.get("characters", [])
        if character_game_id(char) == selected_game_id
    ]
    has_4_star_pool = any(char.get("rarity") == 4 for char in char_pool)
    pity_4_display = (
        f"`{pity_4}/{game['pity']['hard_4']}`"
        if has_4_star_pool else "Not available (no 4★ characters configured)"
    )
    guarantee_display = (
        "Yes" if guaranteed_5 else "No (50/50)"
    ) if banner_cfg.get("has_5050") else "No 50/50 pool configured"

    embed = discord.Embed(
        title=(
            f"{ICONS['target']} {ctx.author.display_name}'s Pity — "
            f"{game_display_name(selected_game_id)}"
        ),
        description=(
            f"{ICONS['target']} **Banner:** `{banner_cfg['name']}` (`{pity_group}`)\n"
            f"{ICONS['star']} **5★ Pity:** `{pity_5}/{game['pity']['hard_5']}` (soft pity {game['pity']['soft_5']})\n"
            f"{ICONS['shard']} **4★ Pity:** {pity_4_display}\n"
            f"{ICONS['target']} **Guaranteed Featured:** `{guarantee_display}`\n"
            f"{ICONS['jade']} **Jades:** `{jades:,}` ({ICONS['ticket']} `{jades // PULL_COST}` pulls)"
        ),
        color=0xF1C40F,
    )
    if other_lines:
        embed.add_field(
            name="Other Pity Pools",
            value="\n".join(other_lines)[:1024],
            inline=False,
        )
    await ctx.send(embed=embed)


# ---------- Team Builder ----------
@bot.group(name="team", invoke_without_command=True)
async def team(ctx):
    game = resolve_game(DEFAULT_GAME)
    if not game:
        await ctx.send("The shared collection is unavailable.")
        return
    char_map = {c["id"]: c for c in game.get("characters", [])}
    with sqlite3.connect(DB_PATH) as conn:
        slot_map = dict(get_team_rows(conn, ctx.author.id, game["id"]))
        inv_map = {
            cid: (copies, max(1, min(MAX_LEVEL, lvl)), asc)
            for cid, copies, lvl, asc in conn.execute(
                "SELECT char_id, copies, COALESCE(level, 1), COALESCE(ascension, 0) FROM inventory WHERE user_id=? AND game=?",
                (ctx.author.id, game["id"]),
            ).fetchall()
        }

    lines = []
    for slot in range(1, 5):
        cid = slot_map.get(slot)
        if cid and cid in char_map:
            c = char_map[cid]
            copies, lvl, asc = inv_map.get(cid, (1, 1, 0))
            eid = min(max(0, copies - 1), MAX_EIDOLON)
            tag = f" *({ICONS['solo']} Solo Slot)*" if slot == 1 else ""
            skill_name = get_ability_name(c.get("skill"))
            ult_name = get_ability_name(c.get("ultimate"))
            lines.append(
                f"**Slot {slot}{tag}:** {el_icon(c['element'])} **{c['name']}** (`Lv.{lvl} V{eid} A{asc}`)\n"
                f"└ {ICONS['skill']} **{skill_name}** | {ICONS['ult']} **{ult_name}**"
            )
        else:
            lines.append(f"**Slot {slot}:** *(empty)*")

    embed = discord.Embed(
        title=f"{ICONS['team']} {ctx.author.display_name}'s Team",
        description="\n".join(lines),
        color=0x3498DB,
    )
    embed.set_footer(text=f"Set: {PREFIX}team set <1-4> <name> | Clear: {PREFIX}team clear [slot]")
    await ctx.send(embed=embed)


@team.command(name="set")
async def team_set(ctx, slot: int, *, query: str):
    if slot < 1 or slot > 4:
        await ctx.send("Slot must be between `1` and `4` (Slot 1 is also used for Solo floors).")
        return
    game = resolve_game(DEFAULT_GAME)
    if not game or not game.get("characters"):
        await ctx.send(f"No characters exist in `games/{DEFAULT_GAME}.json` yet.")
        return

    char = find_char(game, query)
    if not char:
        await ctx.send(f"Couldn't find `{query}` in **{game['name']}**.")
        return

    with sqlite3.connect(DB_PATH) as conn:
        owns = conn.execute(
            "SELECT 1 FROM inventory WHERE user_id=? AND game=? AND char_id=?",
            (ctx.author.id, game["id"], char["id"]),
        ).fetchone()
        if not owns:
            await ctx.send(f"You don't own **{char['name']}** yet!")
            return
        conn.execute(
            "DELETE FROM teams WHERE user_id=? AND game=? AND char_id=?",
            (ctx.author.id, game["id"], char["id"]),
        )
        conn.execute(
            "INSERT OR REPLACE INTO teams (user_id, game, slot, char_id) VALUES (?, ?, ?, ?)",
            (ctx.author.id, game["id"], slot, char["id"]),
        )
        conn.commit()

    await ctx.send(f"{ICONS['cleared']} Assigned {el_icon(char['element'])} **{char['name']}** to **Slot {slot}**!")


@team.command(name="clear")
async def team_clear(ctx, slot: int | None = None):
    game = resolve_game(DEFAULT_GAME)
    with sqlite3.connect(DB_PATH) as conn:
        if slot is None:
            conn.execute("DELETE FROM teams WHERE user_id=? AND game=?", (ctx.author.id, game["id"]))
            conn.commit()
            await ctx.send("Cleared all 4 team slots.")
        elif 1 <= slot <= 4:
            conn.execute(
                "DELETE FROM teams WHERE user_id=? AND game=? AND slot=?",
                (ctx.author.id, game["id"], slot),
            )
            conn.commit()
            await ctx.send(f"Cleared **Slot {slot}**.")
        else:
            await ctx.send("Slot must be between `1` and `4`.")


_HEALING_OR_SHIELD_ABILITIES = {
    "bastion_pulse",
    "crimson_hunger",
    "earthbreaker_impact",
    "final_execution",
    "fortress_overdrive",
    "miracle_revival",
    "overdose_barrier",
    "sacrifice_bulwark",
    "sanctuary_pulse",
    "sunder_strike",
    "triage_mend",
    "unyielding_stance",
    "verdant_field",
    "vital_renewal",
}

_GENERAL_TEAM_BLUEPRINTS = (
    {
        "title": "DoT Engine",
        "focus": "Stack damage over time, then trigger it for burst damage.",
        "slots": (
            ("DoT builder", ("blight_stack",)),
            ("DoT trigger (choose one)", ("plague_eruption", "rupture_detonate")),
            ("Damage amplifier", ("grand_fanfare", "vulnerability_curse")),
            ("Sustain", (), "Any Healer or Tank kit."),
        ),
        "synergy": (
            "Blight Stack builds persistent DoT. Plague Eruption applies more stacks "
            "and triggers all stacks at full damage; Rupture Detonate triggers existing "
            "stacks for 75% damage without removing them."
        ),
    },
    {
        "title": "Highest-ATK Hypercarry",
        "focus": "Concentrate support on one high-ATK damage dealer.",
        "slots": (
            ("Main damage dealer", (), "Choose a high-ATK Striker or Bruiser."),
            ("ATK and Energy support", ("command_surge",)),
            ("ATK, Crit, SPD, cleanse, and Energy support", ("tacticians_order",)),
            ("Sustain", (), "Any Healer or Tank kit."),
        ),
        "synergy": (
            "Command Surge and Tactician's Order both prioritize the living ally with "
            "the highest ATK, focusing their buffs and Energy on the same carry."
        ),
    },
    {
        "title": "Critical Multi-Hit Burst",
        "focus": "Set up team-wide Crit buffs before a multi-hit Ultimate.",
        "slots": (
            ("Team Crit aura", ("precision_aura",)),
            ("Timed Crit and ATK burst", ("grand_fanfare",)),
            ("Multi-hit damage dealer", ("phantom_flurry",)),
            ("Sustain", (), "Any Healer or Tank kit."),
        ),
        "synergy": (
            "Precision Aura gives the team Crit Rate and Crit DMG from the start. "
            "Grand Fanfare adds a timed Crit/ATK window, while Phantom Flurry lands "
            "four hits and gains Crit Rate on each hit."
        ),
    },
    {
        "title": "Lock-On Boss Killer",
        "focus": "Build a single-target damage-taken debuff through consecutive hits.",
        "slots": (
            ("Core Striker kit (same kit)", ("marked_prey", "phantom_flurry"), "and"),
            ("Damage window", ("vulnerability_curse", "armor_shatter")),
            ("ATK or Crit support", ("command_surge", "precision_aura")),
            ("Sustain", (), "Any Healer or Tank kit."),
        ),
        "synergy": (
            "Marked Prey increases damage taken as Lock-On stacks build. Phantom "
            "Flurry's four consecutive hits each count toward those stacks."
        ),
    },
    {
        "title": "AoE Kill Chain",
        "focus": "Turn enemy defeats into extra damage across the remaining group.",
        "slots": (
            ("On-defeat chain damage", ("chain_spark",)),
            ("AoE wave finisher", ("domino_barrage",)),
            ("ATK or team damage support", ("command_surge", "grand_fanfare")),
            ("Sustain", ()),
        ),
        "synergy": (
            "Domino Barrage pressures several enemies at once. When an enemy is "
            "defeated, Chain Spark damages the remaining enemies and gains Energy."
        ),
    },
    {
        "title": "Speed and Energy Cycle",
        "focus": "Improve team tempo and help the team reach Ultimates sooner.",
        "slots": (
            ("Team SPD aura", ("tailwind_cadence",)),
            ("Team SPD and Energy", ("energy_catalyst",)),
            ("High-impact Ultimate damage dealer", (), "Choose a strong Ultimate kit."),
            ("Sustain", (), "Any Healer or Tank kit."),
        ),
        "synergy": (
            "Tailwind Cadence raises team SPD throughout the battle. Energy Catalyst "
            "adds a temporary SPD boost and restores Energy to allies."
        ),
    },
    {
        "title": "Defense-Down Burst Window",
        "focus": "Amplify a short burst window for the whole team.",
        "slots": (
            ("Defense-down opener (choose one)", ("armor_shatter", "vulnerability_curse")),
            ("Team damage burst", ("grand_fanfare",)),
            ("High-damage dealer", (), "Choose a burst-focused Striker, Bruiser, or Sweeper."),
            ("Sustain", (), "Any Healer or Tank kit."),
        ),
        "synergy": (
            "Armor Shatter lowers enemy DEF; Vulnerability Curse lowers DEF and "
            "increases all damage the target takes. Pair either opening with a "
            "high-damage window and team-wide buffs."
        ),
    },
)


def _build_general_team_blueprint_embeds() -> list[discord.Embed]:
    pages = []
    total_pages = len(_GENERAL_TEAM_BLUEPRINTS)
    for page, blueprint in enumerate(_GENERAL_TEAM_BLUEPRINTS, 1):
        slot_lines = []
        for component in blueprint["slots"]:
            label, ability_ids = component[:2]
            slot_note = component[2] if len(component) > 2 else "or"
            if not ability_ids:
                slot_lines.append(f"**{label}:** {slot_note}")
                continue
            options = []
            for ability_id in ability_ids:
                ability = ABILITIES.get(ability_id)
                if not ability:
                    raise ValueError(
                        f"Team blueprint references unknown ability `{ability_id}`."
                    )
                ability_slot = str(ability.get("slot", "ability")).title()
                options.append(f"**{get_ability_name(ability_id)}** ({ability_slot})")
            connector = " + " if slot_note == "and" else " or "
            slot_lines.append(f"**{label}:** {connector.join(options)}")

        embed = discord.Embed(
            title=f"Team Synergy Blueprint — {blueprint['title']}",
            description=(
                f"{blueprint['focus']}\n"
                "Choose any characters with these kits. Character names and elements "
                "are intentionally not used."
            ),
            color=0x3498DB,
        )
        embed.add_field(
            name="Suggested team slots",
            value="\n".join(slot_lines),
            inline=False,
        )
        embed.add_field(
            name="Why this synergy works",
            value=blueprint["synergy"],
            inline=False,
        )
        embed.set_footer(text=f"Blueprint {page}/{total_pages} • Use ◀ and ▶ to browse")
        pages.append(embed)
    return pages


class TeamBlueprintView(OwnerView):
    def __init__(self, owner_id: int, pages: list[discord.Embed]):
        if not pages:
            raise ValueError("Team blueprint pagination requires at least one page.")
        super().__init__(owner_id)
        self.pages = pages
        self.page = 0
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        self.previous_btn.disabled = self.page <= 0
        self.page_btn.label = f"{self.page + 1}/{len(self.pages)}"
        self.next_btn.disabled = self.page >= len(self.pages) - 1

    async def _show_page(self, interaction: discord.Interaction) -> None:
        self._sync_buttons()
        await interaction.response.edit_message(
            embed=self.pages[self.page],
            view=self,
        )

    @discord.ui.button(label="◀", style=discord.ButtonStyle.secondary)
    async def previous_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        self.page = max(0, self.page - 1)
        await self._show_page(interaction)

    @discord.ui.button(label="1/1", style=discord.ButtonStyle.secondary, disabled=True)
    async def page_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        await interaction.response.defer()

    @discord.ui.button(label="▶", style=discord.ButtonStyle.secondary)
    async def next_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        self.page = min(len(self.pages) - 1, self.page + 1)
        await self._show_page(interaction)


def _recommend_team(
    characters: list[dict],
    enemies: list[dict],
    inventory: dict[str, tuple[int, int, int]],
    difficulty: str,
) -> list[tuple[dict, int, int, str]]:
    role_weights = {
        "Healer": 3.5,
        "Tank": 2.5,
        "Buffer": 2.2,
        "Debuffer": 2.0,
        "Striker": 1.4,
        "Bruiser": 1.2,
        "Sweeper": 1.1,
    }
    if difficulty == "impossible":
        role_weights["Healer"] += 1.0
        role_weights["Tank"] += 1.0

    enemy_has_healing_or_shielding = any(
        enemy.get(ability_slot) in _HEALING_OR_SHIELD_ABILITIES
        for enemy in enemies
        for ability_slot in ("skill", "ultimate")
    )

    candidates = []
    for char in characters:
        char_id = str(char.get("id", ""))
        if char_id not in inventory:
            continue
        copies, level, ascension = inventory[char_id]
        stats = compute_stats(char, copies=copies, level=level, ascension=ascension)
        roles = {
            role.strip()
            for role in str(char.get("role", "")).split("/")
            if role.strip()
        }
        if char.get("skill") == "wither_seal" and not enemy_has_healing_or_shielding:
            roles.discard("Debuffer")
        advantage_targets = {
            index
            for index, enemy in enumerate(enemies)
            if (normalize_element(enemy.get("element")) or enemy.get("element"))
            in ELEMENT_STRONG_VS.get(
                normalize_element(char.get("element")) or char.get("element"), []
            )
        }
        candidates.append(
            (char, level, ascension, stats, roles, advantage_targets)
        )

    recommendations = []
    chosen_ids: set[str] = set()
    covered_roles: set[str] = set()
    covered_targets: set[int] = set()
    for _ in range(min(4, len(candidates))):
        best: tuple[dict, int, int, dict, set[str], set[int]] | None = None
        best_score: tuple[float, int, int, str] | None = None
        for candidate in candidates:
            char, level, ascension, stats, roles, advantage_targets = candidate
            if char["id"] in chosen_ids:
                continue
            score = sum(
                3.0 if target_index not in covered_targets else 0.5
                for target_index in advantage_targets
            )
            score += sum(
                role_weights.get(role, 0.0)
                * (1.0 if role not in covered_roles else 0.2)
                for role in roles
            )
            score += min(1.0, stats["atk"] / 2000 + stats["hp"] / 10000)
            tie_break = (score, int(char.get("rarity", 0)), stats["atk"], char["name"])
            if best_score is None or tie_break > best_score:
                best = candidate
                best_score = tie_break

        if best is None:
            break
        char, level, ascension, _, roles, advantage_targets = best
        chosen_ids.add(char["id"])
        covered_roles.update(roles)
        covered_targets.update(advantage_targets)
        strong_against = [
            enemies[index]["name"]
            for index in sorted(advantage_targets)
        ]
        reason = []
        if strong_against:
            reason.append("Strong vs. " + ", ".join(strong_against))
        if roles:
            reason.append("Role: " + "/".join(sorted(roles)))
        if char.get("skill") == "wither_seal" and not enemy_has_healing_or_shielding:
            reason.append("Wither Seal has no heal/shield target")
        recommendations.append(
            (char, level, ascension, " • ".join(reason) or "Adds team coverage")
        )
    return recommendations


@team.command(name="recommendation", aliases=["recommend", "rec"])
async def team_recommendation(
    ctx: commands.Context,
    target: str | None = None,
    *,
    query: str = "",
):
    target_key = (target or "").strip().lower()
    if not target_key:
        if query.strip():
            await ctx.send(
                f"Use `{PREFIX}team recommendation` for synergy blueprints, "
                f"`{PREFIX}team recommendation raid [id]`, or "
                f"`{PREFIX}team recommendation tower <1-{TOWER_COUNT}> [difficulty]`."
            )
            return
        pages = _build_general_team_blueprint_embeds()
        view = TeamBlueprintView(ctx.author.id, pages)
        view.message = await ctx.send(embed=pages[0], view=view)
        return

    game = resolve_game(DEFAULT_GAME)
    if not game:
        await ctx.send("The shared collection is unavailable.")
        return
    arguments = query.split()
    enemies: list[dict] = []
    title = ""
    difficulty = "easy"

    if target_key == "raid":
        raid_id = None
        if len(arguments) > 1:
            await ctx.send(f"Use `{PREFIX}team recommendation raid [raid id]`.")
            return
        if arguments:
            try:
                raid_id = int(arguments[0].lstrip("#"))
            except ValueError:
                await ctx.send(f"Use `{PREFIX}team recommendation raid [raid id]`.")
                return

        with sqlite3.connect(DB_PATH) as conn:
            if raid_id is None:
                raid_id = get_user_active_raid_id(conn, ctx.author.id)
            if raid_id is None:
                await ctx.send(
                    f"Join an active raid first, or specify its ID: "
                    f"`{PREFIX}team recommendation raid <id>`."
                )
                return
            raid = conn.execute(
                """
                SELECT game, boss_char_id, tier, status, visibility
                FROM raid_bosses
                WHERE raid_id=?
                """,
                (raid_id,),
            ).fetchone()
            if not raid:
                await ctx.send(f"Raid `#{raid_id}` was not found.")
                return
            game_id, boss_char_id, tier, status, visibility = raid
            member = conn.execute(
                "SELECT 1 FROM raid_members WHERE raid_id=? AND user_id=?",
                (raid_id, ctx.author.id),
            ).fetchone()
        if visibility == "private" and not member:
            await ctx.send(f"That raid is private. Join Raid `#{raid_id}` to view recommendations.")
            return
        if status not in {"active", "lobby"}:
            await ctx.send(f"Raid `#{raid_id}` is no longer available for team recommendations.")
            return
        game = resolve_game(game_id)
        boss = next(
            (char for char in game.get("characters", []) if char["id"] == boss_char_id),
            None,
        ) if game else None
        if not game or not boss:
            await ctx.send("The raid boss character data is unavailable.")
            return
        enemies = [boss]
        difficulty = normalize_difficulty(tier) or "easy"
        title = (
            f"Raid #{raid_id} — {boss['name']} "
            f"({RAID_TIERS[difficulty]['label']})"
        )
    elif target_key == "tower":
        if not arguments or len(arguments) > 2 or not arguments[0].isdigit():
            await ctx.send(
                f"Use `{PREFIX}team recommendation tower <1-{TOWER_COUNT}> [difficulty]`."
            )
            return
        tower_num = int(arguments[0])
        if not 1 <= tower_num <= TOWER_COUNT:
            await ctx.send(f"Tower must be between `1` and `{TOWER_COUNT}`.")
            return
        if len(arguments) > 1:
            difficulty = normalize_difficulty(arguments[1]) or ""
            if not difficulty:
                await ctx.send("Difficulty must be `easy`, `medium`, `hard`, or `impossible`.")
                return
        with sqlite3.connect(DB_PATH) as conn:
            cycle_id, _, towers = ensure_tower_rotation(conn, game, TOWERS)
            conn.commit()
        tower = next((entry for entry in towers if entry["tower"] == tower_num), None)
        if not tower:
            await ctx.send(f"Tower `{tower_num}` was not found in the current rotation.")
            return
        enemies = tower["enemies"]
        title = (
            f"Tower {tower_num}: {tower['name']} "
            f"({TOWER_DIFFICULTIES[difficulty]['label']} • Cycle {cycle_id})"
        )
    else:
        await ctx.send(
            f"Use `{PREFIX}team recommendation` for synergy blueprints, "
            f"`{PREFIX}team recommendation raid [id]`, or "
            f"`{PREFIX}team recommendation tower <1-{TOWER_COUNT}> [difficulty]`."
        )
        return

    character_map = {char["id"]: char for char in game.get("characters", [])}
    with sqlite3.connect(DB_PATH) as conn:
        inventory = {
            char_id: (copies, max(1, min(MAX_LEVEL, level)), ascension)
            for char_id, copies, level, ascension in conn.execute(
                """
                SELECT char_id, copies, COALESCE(level, 1), COALESCE(ascension, 0)
                FROM inventory
                WHERE user_id=? AND game=?
                """,
                (ctx.author.id, game["id"]),
            ).fetchall()
        }
    all_characters = list(character_map.values())
    owned_characters = [
        character_map[char_id]
        for char_id in inventory
        if char_id in character_map
    ]

    planning_inventory = {
        str(char["id"]): (1, MAX_LEVEL, MAX_ASCENSION)
        for char in all_characters
    }
    ideal_recommendations = _recommend_team(
        all_characters, enemies, planning_inventory, difficulty
    )
    owned_recommendations = _recommend_team(
        owned_characters, enemies, inventory, difficulty
    )
    if not ideal_recommendations:
        await ctx.send("No characters could be matched to this target.")
        return

    owned_ideal = [
        char["name"]
        for char, _, _, _ in ideal_recommendations
        if str(char["id"]) in inventory
    ]
    missing_ideal = [
        char["name"]
        for char, _, _, _ in ideal_recommendations
        if str(char["id"]) not in inventory
    ]
    coverage = f"{len(owned_ideal)}/{len(ideal_recommendations)} ideal picks owned"
    if missing_ideal:
        coverage += " • Priority to obtain: " + ", ".join(missing_ideal)

    embed = discord.Embed(
        title=f"{ICONS['team']} Team Recommendation — {title}",
        description=(
            f"{coverage}\n"
            "Ideal team uses a shared Lv.80/A6/V0 baseline; your available team uses current progression."
        ),
        color=0x3498DB,
    )
    ideal_lines = []
    for slot, (char, _, _, reason) in enumerate(ideal_recommendations, 1):
        owned_status = "✅ Owned" if str(char["id"]) in inventory else "🔒 Not owned"
        skill_name = get_ability_name(char.get("skill"))
        ult_name = get_ability_name(char.get("ultimate"))
        ideal_lines.append(
            f"**{slot}.** {el_icon(char['element'])} **{char['name']}** — {owned_status}\n"
            f"└ Skill: **{skill_name}** • Ult: **{ult_name}**\n"
            f"└ {reason}"
        )
    embed.add_field(
        name="Ideal team (full roster)",
        value=_short_text("\n".join(ideal_lines), 1024),
        inline=False,
    )
    if owned_recommendations:
        owned_lines = []
        for slot, (char, level, ascension, reason) in enumerate(owned_recommendations, 1):
            copies = inventory[str(char["id"])][0]
            eidolon = min(max(0, copies - 1), MAX_EIDOLON)
            skill_name = get_ability_name(char.get("skill"))
            ult_name = get_ability_name(char.get("ultimate"))
            owned_lines.append(
                f"**{slot}.** {el_icon(char['element'])} **{char['name']}** "
                f"— Lv.{level} • V{eidolon} • A{ascension}\n"
                f"└ Skill: **{skill_name}** • Ult: **{ult_name}**\n"
                f"└ {reason}"
            )
        embed.add_field(
            name="Best team from your roster",
            value=_short_text("\n".join(owned_lines), 1024),
            inline=False,
        )
    else:
        embed.add_field(
            name="Best team from your roster",
            value="You don't own any characters in this collection yet.",
            inline=False,
        )
    embed.set_footer(
        text=f"Assign with {PREFIX}team set <slot> <name> • "
        "Element advantage: 1.5x damage; otherwise 0.5x"
    )
    await ctx.send(embed=embed)


# ---------- Auto-Battle Floors ----------
@bot.command(name="map", aliases=["maps", "world", "worlds"])
async def show_map(ctx, *, query: str | None = None):
    game = resolve_game(DEFAULT_GAME)
    if not game:
        await ctx.send(f"Unknown game `{DEFAULT_GAME}`.")
        return

    world_id = DEFAULT_MAP_GAME
    if query:
        q_clean = query.strip()
        selected_world = resolve_map_game(q_clean)
        if selected_world:
            world_id = selected_world
        else:
            map_data = find_map(q_clean, world_id)
            if not map_data:
                for candidate_world in MAP_GAMES:
                    map_data = find_map(q_clean, candidate_world)
                    if map_data:
                        world_id = candidate_world
                        break
            if not map_data:
                await ctx.send(f"Map `{q_clean}` not found. Check the list with `{PREFIX}map`.")
                return
            with sqlite3.connect(DB_PATH) as conn:
                cleared = get_cleared_floors(conn, ctx.author.id, world_id)
            unlocked, reason = check_map_unlocked(map_data["id"], cleared, world_id)
            if not unlocked:
                await ctx.send(f"{ICONS['lock']} {reason} Check `{PREFIX}map {world_id}`.")
                return
            start_page = get_default_floor_page(
                get_floors_for_map(map_data["id"], world_id), cleared
            )
            view = MapView(
                ctx.author.id,
                game["id"],
                world_id=world_id,
                selected_map_id=map_data["id"],
                page=start_page,
            )
            view.message = await ctx.send(
                embed=build_map_floors_embed(
                    ctx.author, game, map_data, world_id, page=start_page
                ),
                view=view,
            )
            return

    view = MapView(ctx.author.id, game["id"], world_id=world_id)
    view.message = await ctx.send(
        embed=build_map_list_embed(ctx.author, game, world_id),
        view=view,
    )


@bot.command(name="floors")
async def list_floors(ctx, *, query: str | None = None):
    await show_map(ctx, query=query)


@bot.command(name="floor")
async def run_floor(ctx, game_or_floor: str, floor_arg: str | None = None):
    if floor_arg is None:
        try:
            floor_num = int(game_or_floor)
        except ValueError:
            await ctx.send(
                f"Usage: `{PREFIX}floor <number>` for HSR, or "
                f"`{PREFIX}floor <hsr|wuwa> <number>`."
            )
            return
        world_id = DEFAULT_MAP_GAME
    else:
        world_id = resolve_map_game(game_or_floor)
        if not world_id:
            await ctx.send(
                f"Unknown map game `{game_or_floor}`. Use `hsr` or `wuwa`."
            )
            return
        try:
            floor_num = int(floor_arg)
        except ValueError:
            await ctx.send(
                f"Floor must be a number, e.g. `{PREFIX}floor wuwa 1`."
            )
            return

    await start_floor_battle(
        ctx.channel,
        ctx.author,
        floor_num,
        DEFAULT_GAME,
        world_id,
        preview=True,
    )

def _element_chars(game: dict, element: str) -> list[dict]:
    return sorted(
        (
            c for c in game.get("characters", [])
            if normalize_element(c.get("element")) == element
        ),
        key=lambda x: (-x.get("rarity", 0), x["name"]),
    )


def build_elements_overview_embed(game: dict) -> discord.Embed:
    blocks = []
    for el in ELEMENT_ORDER:
        chars = _element_chars(game, el)
        strong_txt = format_element_list(ELEMENT_STRONG_VS.get(el, []))
        weak_txt = format_element_list(ELEMENT_WEAK_VS.get(el, []))
        blocks.append(
            f"{el_icon(el)} **{el.upper()}** — `{len(chars)}` chars\n"
            f"Strong vs. {strong_txt}\n"
            f"Weak vs. {weak_txt}"
        )

    embed = discord.Embed(
        title=f"{ICONS['target']} Elemental Effectiveness Guide — {game['name']}",
        description="\n\n".join(blocks),
        color=0x5DADE2,
    )
    embed.set_footer(
        text=(
            f"Strong matchups: 1.5x DMG (+10% CRIT) • Other matchups: 0.5x DMG • "
            f"Select an element or use {PREFIX}elements <element>"
        )
    )
    return embed


def build_element_detail_embed(game: dict, element: str) -> discord.Embed:
    chars = _element_chars(game, element)
    strong_list = ELEMENT_STRONG_VS.get(element, [])
    weak_list = ELEMENT_WEAK_VS.get(element, [])

    embed = discord.Embed(
        title=f"{el_icon(element)} {element} — Element Matchups",
        description=(
            f"Summary for {el_icon(element)} **{element}** characters "
            "and elemental effectiveness.\n"
            "Strong matchups deal 1.5x damage (+10% CRIT); all other matchups deal 0.5x damage."
        ),
        color=ELEMENT_COLORS.get(element, 0x5DADE2),
    )

    char_names = [f"**{c['name']}** ({c.get('rarity', '?')}★)" for c in chars]
    char_txt = ", ".join(char_names) if char_names else "*None*"
    if len(char_txt) > 1024:
        char_txt = char_txt[:1020].rsplit(",", 1)[0] + ", …"
    embed.add_field(
        name=f"{ICONS['box']} Characters ({len(chars)})",
        value=char_txt,
        inline=False,
    )

    embed.add_field(
        name="Strong vs.",
        value=format_element_list(strong_list),
        inline=True,
    )
    embed.add_field(
        name="Weak vs.",
        value=format_element_list(weak_list),
        inline=True,
    )

    embed.set_footer(text=f"Select another element below or use {PREFIX}elements for the full guide.")
    return embed


class ElementsView(OwnerView):
    def __init__(self, owner_id: int, game: dict, selected: str = "overview"):
        super().__init__(owner_id, timeout=VIEW_TIMEOUT)
        self.game = game
        self.selected = selected
        self._sync_items()

    def _current_embed(self) -> discord.Embed:
        if self.selected in ELEMENT_ICONS:
            return build_element_detail_embed(self.game, self.selected)
        return build_elements_overview_embed(self.game)

    def _sync_items(self) -> None:
        self.clear_items()

        options = [
            discord.SelectOption(
                label="Overview (All Elements)",
                value="overview",
                emoji="🏠",
                description="Full Strong vs. / Weak vs. guide",
                default=(self.selected == "overview"),
            )
        ]
        for el in ELEMENT_ORDER:
            n_chars = len(_element_chars(self.game, el))
            strong = ", ".join(ELEMENT_STRONG_VS.get(el, []))
            options.append(
                discord.SelectOption(
                    label=el,
                    value=el,
                    emoji=el_btn_emoji(el),
                    description=f"{n_chars} chars • Strong vs. {strong}"[:100],
                    default=(self.selected == el),
                )
            )

        select = discord.ui.Select(
            placeholder="Select an element...",
            options=options,
            min_values=1,
            max_values=1,
            row=0,
        )
        select.callback = self._on_select
        self.add_item(select)

    async def _on_select(self, interaction: discord.Interaction) -> None:
        self.selected = interaction.data["values"][0]
        self._sync_items()
        await interaction.response.edit_message(embed=self._current_embed(), view=self)

    async def on_timeout(self) -> None:
        for item in self.children:
            item.disabled = True
        await safe_edit_view(self.message, self)


@bot.command(name="elements", aliases=["element", "elem", "weakness", "weak"])
async def elements_cmd(ctx, *, query: str | None = None):
    game = resolve_game(DEFAULT_GAME)
    if not game:
        await ctx.send(f"Unknown game `{DEFAULT_GAME}`.")
        return

    if not query:
        view = ElementsView(ctx.author.id, game)
        view.message = await ctx.send(embed=view._current_embed(), view=view)
        return

    q_clean = query.strip()
    q_low = q_clean.lower()

    if q_low in GAMES:
        game = resolve_game(q_low)
        view = ElementsView(ctx.author.id, game)
        view.message = await ctx.send(embed=view._current_embed(), view=view)
        return

    el = normalize_element(q_clean)
    if el:
        view = ElementsView(ctx.author.id, game, selected=el)
        view.message = await ctx.send(embed=view._current_embed(), view=view)
        return

    await ctx.send(
        f"Couldn't find element `{q_clean}`. "
        f"Try `{PREFIX}elements` or `{PREFIX}elements fire`."
    )




# ---------- Admin Commands ----------
def is_bot_admin():
    async def predicate(ctx: commands.Context) -> bool:
        if await ctx.bot.is_owner(ctx.author):
            return True
        raise commands.CheckFailure("Admin only.")
    return commands.check(predicate)


@bot.group(name="admin", aliases=["adm"], invoke_without_command=True)
@is_bot_admin()
async def admin_group(ctx):
    embed = discord.Embed(
        title=f"{ICONS['target']} Admin Commands",
        description=(
            f"`{PREFIX}admin givechar @user <name> [copies]` — Grant a character\n"
            f"`{PREFIX}admin givejade @user <amount>` — Add/remove Jades (negative allowed)\n"
            f"`{PREFIX}admin giveshard @user <amount>` — Add/remove Shards\n"
            f"`{PREFIX}admin setlevel @user <name> <1-{MAX_LEVEL}>` — Set a character's level\n"
            f"`{PREFIX}admin setpity @user <pity_5> [0|1]` — Set pity & guaranteed status\n"
            f"`{PREFIX}admin resetdaily @user` — Reset daily & replay cooldowns\n"
            f"`{PREFIX}admin resetfloor` — Reset floor progress for all players\n"
            f"`{PREFIX}admin resetquest @user [daily|weekly]` — Reset specific quest cooldowns\n"
            f"`{PREFIX}admin announce <code> <jades> <shards> <hours|0> <claims|0> <message>` [attach one image] — DM a redeem campaign\n"
            f"`{PREFIX}admin resetraid @user` — Reset raid cooldowns & refill entries (5/5)\n"
            f"`{PREFIX}admin resettower` — Force-roll Tower rotation to a new season\n"
            f"`{PREFIX}admin wipe @user` — Delete all player data"
        ),
        color=0xE74C3C,
    )
    embed.set_footer(text="Bot Owner only")
    await ctx.send(embed=embed)


register_raid_admin_commands(admin_group, is_bot_admin())
admin_resetraid = _raid_system.admin_resetraid


@admin_group.error
async def admin_group_error(ctx, error):
    if isinstance(error, commands.CheckFailure):
        await ctx.send("This command is only for the **Bot Owner**.")
        return
    if isinstance(error, commands.MemberNotFound):
        await ctx.send("User not found. Make sure you mention a valid `@user`.")
        return
    if isinstance(error, commands.MissingRequiredArgument):
        await ctx.send(f"Missing argument. Check `{PREFIX}admin` for command usage.")
        return
    if isinstance(error, commands.BadArgument):
        await ctx.send(f"Invalid argument. Check `{PREFIX}admin` for command usage.")
        return

    orig = getattr(error, "original", error)
    if isinstance(orig, discord.Forbidden):
        await ctx.send("The bot does not have permission to perform this action in that channel.")
        return
    if isinstance(orig, sqlite3.Error):
        print(f"[ADMIN DB ERROR] {ctx.command}: {orig!r}")
        await ctx.send("A temporary database error occurred. Please try again shortly.")
        return

    print(f"[ADMIN ERROR] {ctx.command}: {orig!r}")
    await ctx.send("An unexpected error occurred while running this admin command.")


@admin_group.command(name="announce", aliases=["broadcast", "redeemcode"])
@is_bot_admin()
async def admin_announce(
    ctx: commands.Context,
    code: str,
    jades: int,
    shards: int,
    expires_hours: int,
    max_claims: int,
    *,
    message: str,
):
    normalized_code = code.strip().upper()
    if not REDEEM_CODE_RE.fullmatch(normalized_code):
        await ctx.send("Code must be 3–32 characters using only letters, numbers, `_` or `-`.")
        return
    if jades < 0 or shards < 0 or (jades == 0 and shards == 0):
        await ctx.send("Enter non-negative Jades and Shards amounts; at least one must be greater than zero.")
        return
    if expires_hours < 0 or max_claims < 0:
        await ctx.send("Expiration hours and total claims must be non-negative (`0` means unlimited).")
        return
    clean_message = message.strip()
    if not clean_message or len(clean_message) > 3000:
        await ctx.send("Announcement message must contain 1–3000 characters.")
        return
    image_data = None
    image_filename = None
    if len(ctx.message.attachments) > 1:
        await ctx.send("Attach at most one image to the announcement.")
        return
    if ctx.message.attachments:
        image = ctx.message.attachments[0]
        image_extension = Path(image.filename).suffix.lower()
        supported_image_types = {
            ".gif": "image/gif",
            ".jpeg": "image/jpeg",
            ".jpg": "image/jpeg",
            ".png": "image/png",
            ".webp": "image/webp",
        }
        image_content_type = (image.content_type or "").lower()
        if (
            image_extension not in supported_image_types
            or (
                image_content_type
                and image_content_type != supported_image_types[image_extension]
            )
        ):
            await ctx.send("The optional attachment must be a PNG, JPEG, GIF, or WebP image.")
            return
        if image.size > 25 * 1024 * 1024:
            await ctx.send("Announcement images must be 25 MB or smaller.")
            return
        image_data = await image.read()
        image_filename = f"announcement_image{image_extension}"
    game = resolve_game(DEFAULT_GAME)
    if not game:
        await ctx.send(f"Default game `{DEFAULT_GAME}` is unavailable.")
        return

    now = int(time.time())
    expires_at = now + expires_hours * 3600 if expires_hours else None
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute(
            "SELECT 1 FROM redeem_codes WHERE code = ? COLLATE NOCASE",
            (normalized_code,),
        ).fetchone():
            conn.rollback()
            await ctx.send(f"Redeem code `{normalized_code}` already exists. Choose a different code.")
            return
        recipients = [
            int(row[0])
            for row in conn.execute(
                "SELECT DISTINCT user_id FROM started_users ORDER BY user_id"
            ).fetchall()
        ]
        conn.execute(
            """
            INSERT INTO redeem_codes
                (code, message, jades, shards, created_by, created_at, expires_at, max_claims)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                normalized_code,
                clean_message,
                jades,
                shards,
                ctx.author.id,
                now,
                expires_at,
                max_claims,
            ),
        )
        conn.commit()

    expiration_text = (
        f"Expires <t:{expires_at}:R>."
        if expires_at is not None
        else "No expiration."
    )
    claims_text = f"Maximum claims: {max_claims:,}." if max_claims else "No total claim limit."
    announcement = discord.Embed(
        title="📢 Game Announcement",
        description=clean_message,
        color=0x5DADE2,
    )
    if image_filename:
        announcement.set_image(url=f"attachment://{image_filename}")
    reward_lines = []
    if jades:
        reward_lines.append(f"{ICONS['jade']} **{jades:,} Jades**")
    if shards:
        reward_lines.append(f"{ICONS['shard']} **{shards:,} {SHARD_ITEM}**")
    announcement.add_field(
        name=f"Redeem Reward — {game['name']}",
        value="\n".join(reward_lines),
        inline=False,
    )
    announcement.add_field(
        name="Redeem Code",
        value=f"Use `{PREFIX}redeem {normalized_code}`. One claim per registered player.\n{expiration_text} {claims_text}",
        inline=False,
    )

    await ctx.send(
        f"Campaign `{normalized_code}` created. "
        f"Sending DMs to {len(recipients):,} registered players…"
    )
    sent_count = 0
    failed_count = 0
    for user_id in recipients:
        image_file = (
            discord.File(io.BytesIO(image_data), filename=image_filename)
            if image_data is not None and image_filename is not None
            else None
        )
        try:
            recipient = ctx.bot.get_user(user_id) or await ctx.bot.fetch_user(user_id)
            if image_file is not None:
                await recipient.send(
                    embed=announcement,
                    file=image_file,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            else:
                await recipient.send(
                    embed=announcement,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            sent_count += 1
        except discord.HTTPException:
            failed_count += 1
        finally:
            if image_file is not None:
                image_file.close()

    await ctx.send(
        f"📬 Campaign `{normalized_code}` DM broadcast finished: "
        f"**{sent_count:,} sent**, **{failed_count:,} failed** "
        f"(registered recipients: {len(recipients):,}). "
        f"Rewards apply to **{game['name']}**. {expiration_text} {claims_text}"
    )


@admin_group.command(name="givechar", aliases=["addchar", "char"])
@is_bot_admin()
async def admin_givechar(ctx, member: discord.Member, *, args: str):
    game = resolve_game(DEFAULT_GAME)
    if not game or not game.get("characters"):
        await ctx.send(f"No characters found in `games/{DEFAULT_GAME}.json`.")
        return

    raw = args.strip()
    char = find_char(game, raw)
    copies = 1
    if char is None:
        parts = raw.rsplit(maxsplit=1)
        if len(parts) == 2 and parts[1].isdigit():
            copies = max(1, min(20, int(parts[1])))
            char = find_char(game, parts[0])

    if char is None:
        await ctx.send(f"Character `{raw}` not found.")
        return

    with sqlite3.connect(DB_PATH) as conn:
        total_copies = 0
        for _ in range(copies):
            total_copies = add_character(conn, member.id, game["id"], char["id"])
        conn.commit()

    eid = min(max(0, total_copies - 1), MAX_EIDOLON)
    await ctx.send(
        f"{ICONS['cleared']} Granted **`{copies}x`** {el_icon(char['element'])} **{char['name']}** "
        f"to {member.mention} *(now `V{eid}`, total `{total_copies}x` copies)*."
    )


@admin_group.command(name="givejade", aliases=["jade", "jades", "addjade"])
@is_bot_admin()
async def admin_givejade(ctx, member: discord.Member, amount: int):
    game = resolve_game(DEFAULT_GAME)
    with sqlite3.connect(DB_PATH) as conn:
        new_bal = add_jades(conn, member.id, game["id"], amount)
        conn.commit()

    sign = "+" if amount >= 0 else ""
    await ctx.send(
        f"{ICONS['cleared']} {ICONS['jade']} **`{sign}{amount:,}`** Jades for {member.mention} "
        f"*(new balance: **`{new_bal:,}`**)*."
    )


@admin_group.command(name="giveshard", aliases=["shard", "shards", "addshard"])
@is_bot_admin()
async def admin_giveshard(ctx, member: discord.Member, amount: int):
    game = resolve_game(DEFAULT_GAME)
    with sqlite3.connect(DB_PATH) as conn:
        if amount >= 0:
            add_item(conn, member.id, game["id"], SHARD_ITEM, amount)
        else:
            ok = spend_shards(conn, member.id, game["id"], abs(amount))
            if not ok:
                await ctx.send(f"{member.mention} does not have enough shards to remove `{abs(amount)}`.")
                return
        total = get_total_shards(conn, member.id, game["id"])
        conn.commit()

    sign = "+" if amount >= 0 else ""
    await ctx.send(
        f"{ICONS['cleared']} {ICONS['shard']} **`{sign}{amount:,}`** {SHARD_ITEM} for {member.mention} "
        f"*(total shards now: **`{total:,}`**)*."
    )


@admin_group.command(name="setlevel", aliases=["level", "lv"])
@is_bot_admin()
async def admin_setlevel(ctx, member: discord.Member, *, args: str):
    game = resolve_game(DEFAULT_GAME)
    parts = args.strip().rsplit(maxsplit=1)
    if len(parts) != 2 or not parts[1].isdigit():
        await ctx.send(f"Format: `{PREFIX}admin setlevel @user <name> <1-{MAX_LEVEL}>`")
        return

    char = find_char(game, parts[0])
    if not char:
        await ctx.send(f"Character `{parts[0]}` not found.")
        return

    target_lv = max(1, min(MAX_LEVEL, int(parts[1])))
    with sqlite3.connect(DB_PATH) as conn:
        row = conn.execute(
            "SELECT copies FROM inventory WHERE user_id=? AND game=? AND char_id=?",
            (member.id, game["id"], char["id"]),
        ).fetchone()
        if not row:
            await ctx.send(f"{member.mention} does not own **{char['name']}** yet. Use `givechar` first.")
            return
        target_asc = min_ascension_for_level(target_lv)
        conn.execute(
            "UPDATE inventory SET level=?, ascension=? WHERE user_id=? AND game=? AND char_id=?",
            (target_lv, target_asc, member.id, game["id"], char["id"]),
        )
        conn.commit()

    await ctx.send(
        f"{ICONS['cleared']} Set {member.mention}'s **{char['name']}** level to **`Lv.{target_lv}`**."
    )

@admin_group.command(name="setpity", aliases=["pity"])
@is_bot_admin()
async def admin_setpity(ctx, member: discord.Member, pity_5: int, guaranteed: int | None = None):
    game = resolve_game(DEFAULT_GAME)
    if not game:
        await ctx.send("The shared collection is unavailable.")
        return
    pity_5 = max(0, min(game["pity"]["hard_5"] - 1, pity_5))
    banners = get_game_banners(game)
    with sqlite3.connect(DB_PATH) as conn:
        if banners:
            bid = get_active_banner_id(conn, member.id, game)
            pity_group = banners[bid].get("pity_group", bid)
            _, pity_4, cur_guar = get_banner_pity(conn, member.id, game["id"], pity_group)
            new_guar = cur_guar if guaranteed is None else (1 if guaranteed else 0)
            save_banner_pity(conn, member.id, game["id"], pity_group, pity_5, pity_4, new_guar)
            target_label = f" ({banners[bid]['name']})"
        else:
            _, pity_4, cur_guar = get_pity(conn, member.id, game["id"])
            new_guar = cur_guar if guaranteed is None else (1 if guaranteed else 0)
            conn.execute(
                "UPDATE pity SET pity_5=?, guaranteed_5=? WHERE user_id=? AND game=?",
                (pity_5, new_guar, member.id, game["id"]),
            )
            target_label = ""
        conn.commit()

    await ctx.send(
        f"{ICONS['cleared']} Updated {member.mention}'s pity{target_label}: **5★ Pity `{pity_5}`**, "
        f"**Guaranteed `{'Yes' if new_guar else 'No'}`**."
    )


@admin_group.command(name="resetdaily", aliases=["daily"])
@is_bot_admin()
async def admin_resetdaily(ctx, member: discord.Member):
    game = resolve_game(DEFAULT_GAME)
    with sqlite3.connect(DB_PATH) as conn:
        ensure_economy(conn, member.id, game["id"])
        conn.execute(
            """
            UPDATE economy
            SET last_daily=NULL, replay_date=NULL, replays_today=0,
                tower_replay_date=NULL, tower_replays_today=0
            WHERE user_id=? AND game=?
            """,
            (member.id, game["id"]),
        )
        conn.commit()

    await ctx.send(f"{ICONS['cleared']} Reset `,daily` cooldown and daily replay limits for {member.mention}.")


@admin_group.command(name="resetfloor", aliases=["resetfloors", "resetallfloors"])
@is_bot_admin()
async def admin_resetfloor(ctx: commands.Context):
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("BEGIN IMMEDIATE")
        progress_deleted = conn.execute("DELETE FROM progress").rowcount
        clears_deleted = conn.execute("DELETE FROM cleared_floors").rowcount
        conn.commit()

    await ctx.send(
        f"{ICONS['cleared']} Reset floor progress for all players "
        f"({progress_deleted:,} progress records and {clears_deleted:,} floor clears removed)."
    )


@admin_group.command(name="resetquest")
@is_bot_admin()
async def admin_resetquest(ctx: commands.Context, member: discord.Member, period: str = "all"):
    game = resolve_game(DEFAULT_GAME)
    p = period.lower().strip()
    target_period = p if p in ("daily", "weekly") else None
    with sqlite3.connect(DB_PATH) as conn:
        deleted = reset_user_quests(conn, member.id, game["id"], period=target_period)
        conn.commit()
    scope = target_period or "daily & weekly"
    await ctx.send(f"Reset quest ({scope}) for {member.mention} finished ({deleted} rows deleted).")

@admin_group.command(name="resettower", aliases=["rerolltower"])
@is_bot_admin()
async def admin_resettower(ctx):
    game = resolve_game(DEFAULT_GAME)
    if not game:
        await ctx.send("The shared collection is unavailable.")
        return
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("BEGIN IMMEDIATE")
        bump_tower_cycle_offset(conn, game["id"])
        cycle_id, next_reset_ts, towers = ensure_tower_rotation(conn, game, TOWERS)
        conn.commit()
    sample = ", ".join(e["name"] for e in towers[0]["enemies"]) if towers else "-"
    await ctx.send(
        f"{ICONS['cleared']} Tower reset to **Season #{cycle_id + 1}** with new characters!\n"
        f"Example Tower 1: {sample} • Next reset: <t:{next_reset_ts}:R>"
    )

@admin_group.command(name="wipe", aliases=["reset"])
@is_bot_admin()
async def admin_wipe(ctx, member: discord.Member):
    if get_user_attacking_raid_id(member.id) is not None:
        await ctx.send(
            f"Cannot wipe {member.mention} while their raid attack is still in progress."
        )
        return

    game = resolve_game(DEFAULT_GAME)
    affected_raids: list[int] = []
    with connect_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        for table in (
            "started_users", "pity", "inventory", "item_inventory", "teams",
            "progress", "cleared_floors", "economy", "tower_progress",
            "cleared_towers", "banner_pity", "active_banners",
            "user_favorites", "user_quests", "tower_season_clears",
        ):
            conn.execute(
                f"DELETE FROM {table} WHERE user_id=? AND game=?",
                (member.id, game["id"]),
            )
        for table in ("raid_spawn_cd", "raid_entries", "raid_attack_cd"):
            conn.execute(f"DELETE FROM {table} WHERE user_id=?", (member.id,))

        raid_rows = conn.execute(
            """
            SELECT raid_id, leader_id, status FROM raid_bosses
            WHERE leader_id=? OR raid_id IN (
                SELECT raid_id FROM raid_members WHERE user_id=?
            )
            """,
            (member.id, member.id),
        ).fetchall()

        conn.execute("DELETE FROM raid_damage WHERE user_id=?", (member.id,))
        conn.execute("DELETE FROM raid_members WHERE user_id=?", (member.id,))

        for r_id, leader_id, status in raid_rows:
            if status in ("lobby", "active"):
                affected_raids.append(r_id)
                remaining = conn.execute(
                    "SELECT user_id FROM raid_members WHERE raid_id=? ORDER BY joined_at ASC",
                    (r_id,),
                ).fetchall()
                if not remaining:
                    if status == "active":
                        conn.execute("DELETE FROM raid_damage WHERE raid_id=?", (r_id,))
                        conn.execute("DELETE FROM raid_members WHERE raid_id=?", (r_id,))
                        conn.execute("DELETE FROM raid_bosses WHERE raid_id=?", (r_id,))
                    else:
                        conn.execute(
                            "UPDATE raid_bosses SET leader_id=NULL, visibility='public' WHERE raid_id=?",
                            (r_id,),
                        )
                elif leader_id == member.id:
                    new_host_id = remaining[0][0]
                    conn.execute(
                        "UPDATE raid_members SET role='leader' WHERE raid_id=? AND user_id=?",
                        (r_id, new_host_id),
                    )
                    conn.execute(
                        "UPDATE raid_bosses SET leader_id=? WHERE raid_id=?",
                        (new_host_id, r_id),
                    )
            elif leader_id == member.id:
                conn.execute(
                    "UPDATE raid_bosses SET leader_id=NULL WHERE raid_id=?",
                    (r_id,),
                )
        cleanup_user_guild_on_wipe(conn, member.id)
        conn.commit()

    for r_id in affected_raids:
        await disable_old_raid_message(r_id)

    await ctx.send(f"{ICONS['cleared']} Wiped all **{game['name']}** data for {member.mention}.")

@bot.command(name="towers", aliases=["towerlist"])
async def list_towers(ctx, page: int = 1):
    game = resolve_game(DEFAULT_GAME)
    if not game or not game.get("characters"):
        await ctx.send("The shared collection is unavailable or has no characters yet.")
        return
    view = TowersView(ctx.author.id, game["id"], page=page)
    view.message = await ctx.send(embed=view.last_embed, view=view)

@bot.command(name="tower")
async def run_tower(ctx, tower_num: int, difficulty: str | None = None):
    if tower_num < 1 or tower_num > TOWER_COUNT:
        await ctx.send(f"Tower harus di antara `1` dan `{TOWER_COUNT}`.")
        return
    game = resolve_game(DEFAULT_GAME)
    if not game:
        await ctx.send("The shared collection is unavailable.")
        return

    # Kalau difficulty tidak diketik, langsung buka menu 4 tombol difficulty
    if difficulty is None:
        view = TowersView(ctx.author.id, game["id"], selected_tower=tower_num)
        view.message = await ctx.send(embed=view.last_embed, view=view)
        return

    diff_key = normalize_difficulty(difficulty)
    if not diff_key:
        await ctx.send(
            f"Difficulty `{difficulty}` tidak valid. Pakai: `easy`, `medium`, `hard`, atau `impossible` "
            f"(bisa disingkat `e`, `m`, `h`, `imp`)."
        )
        return

    await start_tower_battle(ctx.channel, ctx.author, tower_num, diff_key, game["id"])


class QuestView(OwnerView):
    def __init__(self, user: discord.Member | discord.User, game: dict, period: str = "daily"):
        super().__init__(user.id)
        self.user = user
        self.game = game
        self.period = period if period in ("daily", "weekly") else "daily"
        self.message: discord.Message | None = None
        self._sync_ui()

    def _get_snapshots(self) -> tuple[dict, dict]:
        with sqlite3.connect(DB_PATH) as conn:
            d_snap = get_quest_snapshot(conn, self.user.id, self.game["id"], "daily")
            w_snap = get_quest_snapshot(conn, self.user.id, self.game["id"], "weekly")
        return d_snap, w_snap

    def _sync_ui(self) -> dict:
        d_snap, w_snap = self._get_snapshots()
        active_snap = d_snap if self.period == "daily" else w_snap

        self.daily_btn.style = (
            discord.ButtonStyle.primary if self.period == "daily" else discord.ButtonStyle.secondary
        )
        self.daily_btn.label = (
            f"Daily ({d_snap['total_claimable']})" if d_snap["total_claimable"] > 0 else "Daily"
        )

        self.weekly_btn.style = (
            discord.ButtonStyle.primary if self.period == "weekly" else discord.ButtonStyle.secondary
        )
        self.weekly_btn.label = (
            f"Weekly ({w_snap['total_claimable']})" if w_snap["total_claimable"] > 0 else "Weekly"
        )

        if active_snap["total_claimable"] > 0:
            self.claim_btn.disabled = False
            self.claim_btn.label = f"Claim All ({active_snap['total_claimable']})"
        else:
            self.claim_btn.disabled = True
            self.claim_btn.label = "Claim All"

        return active_snap

    def make_embed(self, snap: dict | None = None) -> discord.Embed:
        if snap is None:
            with sqlite3.connect(DB_PATH) as conn:
                snap = get_quest_snapshot(conn, self.user.id, self.game["id"], self.period)
        return build_quest_embed(self.user, self.game, snap, make_bar, ICONS)

    @discord.ui.button(label="Daily", style=discord.ButtonStyle.primary, row=0)
    async def daily_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.period = "daily"
        snap = self._sync_ui()
        await interaction.response.edit_message(embed=self.make_embed(snap), view=self)

    @discord.ui.button(label="Weekly", style=discord.ButtonStyle.secondary, row=0)
    async def weekly_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.period = "weekly"
        snap = self._sync_ui()
        await interaction.response.edit_message(embed=self.make_embed(snap), view=self)

    @discord.ui.button(label="Claim All", style=discord.ButtonStyle.success, row=0)
    async def claim_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        with sqlite3.connect(DB_PATH) as conn:
            res = claim_period_rewards(
                conn,
                self.user.id,
                self.game["id"],
                self.period,
                add_jades,
                add_item,
                SHARD_ITEM,
            )
            conn.commit()

        snap = self._sync_ui()
        await interaction.response.edit_message(embed=self.make_embed(snap), view=self)

        if res["jades_gained"] == 0 and res["shards_gained"] == 0:
            await interaction.followup.send("No reward quest that is ready to be claimed.", ephemeral=True)
            return

        label = "Daily" if self.period == "daily" else "Weekly"
        parts = []
        if res["claimed_titles"]:
            parts.append(f"**{len(res['claimed_titles'])}** quest claimed")
        if res["bonus_claimed_now"]:
            parts.append(f"**Bonus Complete {label}** opened!")
        detail = " • ".join(parts)

        await interaction.followup.send(
            f"{ICONS.get('gift', '🎁')} {detail}\n"
            f"Got **{ICONS.get('jade', '💎')} +{res['jades_gained']} Jade** dan "
            f"**{ICONS.get('shard', '🔹')} +{res['shards_gained']} {SHARD_ITEM}**!",
            ephemeral=True,
        )

    async def on_timeout(self):
        disable_all_buttons(self)
        await safe_edit_view(self.message, self)


@bot.command(name="quest", aliases=["quests", "q", "missions"])
async def quest_cmd(ctx: commands.Context, tab: str = "daily"):
    game = resolve_game(DEFAULT_GAME)
    if not game:
        await ctx.send("Default game belum dikonfigurasi.")
        return

    t = tab.lower().strip()
    if t in ("weekly", "week", "w"):
        period = "weekly"
    else:
        period = "daily"

    view = QuestView(ctx.author, game, period=period)
    msg = await ctx.send(embed=view.make_embed(), view=view)
    view.message = msg

bot.remove_command("help")

HELP_CATEGORIES = {
    "gacha": {
        "label": "Gacha & Banners",
        "emoji": "🎟️",
        "field_name": f"{ICONS['ticket']} Gacha & Banners",
        "commands": [
            ("banner", "[name]", "View active banner, 5★ rate-ups, & pity"),
            ("pull", "", "Pull 1× on the active banner"),
            ("pull10", "", "Pull 10× on the active banner"),
            ("pity", "", "Check 5★/4★ pity count & 50/50 status"),
            ("games", "", "View the shared collection and character count"),
        ],
    },
    "roster": {
        "label": "Characters & Progress",
        "emoji": "📦",
        "field_name": f"{ICONS['box']} Characters & Progress",
        "commands": [
            ("roster", "[-e element] [-vestige rank] [page]", "Filter your owned collection by element or Vestige rank"),
            ("dex", "[name]", "Browse all characters, stats, skills, & ults"),
            ("card", "<name>", "View a character's detail card"),
            ("abilities", "", "Browse skills and ultimates by role"),
            ("level", "<name> [amount|max]", "Level up a character using shards"),
            ("ascend", "<name>", "Unlock the next level cap (20→30→…→80)"),
            ("team", "", "Manage your team and get raid/tower recommendations"),
            ("team recommendation", "[raid [id] | tower <1-12> [difficulty]]", "Browse multiple synergy blueprints or get a target-specific team"),
        ],
    },
    "battle": {
        "label": "Battle & Raid",
        "emoji": "⚔️",
        "field_name": f"{ICONS['dmg']} Battle & Raid",
        "commands": [
            ("floors", "", "List solo Floor stages"),
            ("floor", "<number>", "Start a solo Floor battle"),
            ("towers", "", "List team Tower stages"),
            ("tower", "<1-12> [easy|medium|hard|impossible]", "Start a team Tower battle"),
            ("map", "", "View stage map / progression"),
            ("raid", "<subcommand>", "Server co-op Raid Boss mode"),
            ("elements", "[element]", "View element characters & effectiveness guide"),
        ],
    },
    "guild": {
        "label": "Guild",
        "emoji": "🏰",
        "field_name": f"{ICONS.get('guild', '🏰')} Guild",
        "commands": [
            ("guild", "", "Open your Guild hub and overview"),
            ("guild info", "<guild>", "View a guild by name or TAG"),
            ("guild checkin", "", "Claim daily Guild XP, Funds, Coins, and contribution"),
            ("guild tech", "", "View the Guild Tech Tree and upgrade controls"),
            ("guild upgrade", "<buff>", "Upgrade a Guild buff using Guild Funds"),
            ("guild buffcap", "<buff> <level|unlimited>", "Set a buff's maximum level"),
            ("guild create", "<TAG> <Guild Name>", "Create a new guild"),
            ("guild list", "[page]", "Browse existing guilds"),
            ("guild logs", "[page]", "View recent Guild activity"),
            ("guild join", "<TAG or name>", "Join or request to join a guild"),
            ("guild leave", "", "Leave your guild"),
            ("guild invite", "@member", "Invite a player to your guild"),
            ("guild invites", "", "View and manage your guild invitations"),
            ("guild accept", "<guild>", "Accept a Guild invitation"),
            ("guild decline", "<guild>", "Decline a Guild invitation"),
            ("guild requests", "", "View pending join requests"),
            ("guild approve", "@member", "Approve a join request"),
            ("guild reject", "@member", "Reject a join request"),
            ("guild kick", "@member", "Remove a member from your guild"),
            ("guild promote", "@member", "Promote a member to Officer"),
            ("guild demote", "@member", "Demote an Officer"),
            ("guild transfer", "@member", "Transfer Guild leadership"),
            ("guild disband", "", "Disband your guild"),
            ("guild motd", "[text|clear]", "View or update the Guild MOTD"),
            ("guild set", "<option> <value>", "Change Guild settings and Officer Tech permission"),
        ],
    },
    "economy": {
        "label": "Economy & General",
        "emoji": "💰",
        "field_name": f"{ICONS['wallet']} Economy & General",
        "commands": [
            ("daily", "", "Claim daily reward & streak bonus"),
            ("balance", "", "Check your Jades & Shard balance"),
            ("redeem", "<code>", "Redeem a registered player's promotional code once"),
            ("help", "[command]", "Show this command guide"),
            ("cooldown", "", "Check active cooldowns & raid entries"),
            ("profile", "[@user]", "View profile, economy, progression, & active team"),
            ("setfav", "<char|clear>", f"Set showcase character for {PREFIX}profile"),
            ("quest", "[daily|weekly]", "View & claim Daily and Weekly Quests"),
        ],
    },
    "admin": {
        "label": "Admin",
        "emoji": "🛠️",
        "field_name": f"{ICONS['target']} Admin",
        "commands": [
            ("admin", "<subcommand>", "Manage user resources, levels, pity, & accounts"),
        ],
    },
}



def _find_help_meta(cmd_name: str) -> tuple[str | None, tuple[str, str, str] | None]:
    for cat_key, cat in HELP_CATEGORIES.items():
        for entry in cat["commands"]:
            if entry[0] == cmd_name:
                return cat_key, entry
    return None, None


async def _can_see_admin_help(ctx) -> bool:
    return await bot.is_owner(ctx.author)


def build_help_overview_embed(show_admin: bool = False) -> discord.Embed:
    bot_name = bot.user.name if bot.user else "Bot"
    embed = discord.Embed(
        title=f"{ICONS['box']} Command Guide — {bot_name}",
        description=(
            f"Choose a category below to browse commands. Use **`{PREFIX}help <command>`** "
            f"for usage and aliases."
        ),
        color=0x5DADE2,
    )
    for cat_key, cat in HELP_CATEGORIES.items():
        if cat_key == "admin" and not show_admin:
            continue
        examples = ", ".join(
            f"`{PREFIX}{entry[0]}`" for entry in cat["commands"][:3]
        )
        embed.add_field(
            name=cat["field_name"],
            value=f"**{len(cat['commands'])} commands**\nTry: {examples}",
            inline=True,
        )
    embed.set_footer(text=f"Examples: {PREFIX}help guild • {PREFIX}help guild checkin • {PREFIX}help raid")
    return embed


def build_help_category_embed(cat_key: str) -> discord.Embed:
    cat = HELP_CATEGORIES[cat_key]
    blocks = []
    for name, usage, desc in cat["commands"]:
        usage_part = f" {usage}" if usage else ""
        cmd = bot.get_command(name)
        alias_txt = ""
        if cmd and cmd.aliases:
            alias_txt = f" *(aliases: {', '.join(f'`{PREFIX}{a}`' for a in cmd.aliases)})*"
        sub_txt = ""
        children_listed = any(
            entry[0].startswith(f"{cmd.qualified_name} ")
            for entry in cat["commands"]
        ) if cmd else False
        if isinstance(cmd, commands.Group) and cmd.commands and not children_listed:
            subs = ", ".join(f"`{c.name}`" for c in sorted(cmd.commands, key=lambda x: x.name))
            sub_txt = f" • Subcommands: {subs}"
        blocks.append(f"**`{PREFIX}{name}{usage_part}`** — {desc}{alias_txt}{sub_txt}")

    embed = discord.Embed(
        title=cat["field_name"],
        description="\n".join(blocks),
        color=0x5DADE2,
    )
    embed.set_footer(text=f"Type {PREFIX}help <command> for details on a specific command.")
    return embed


def build_help_command_embed(cmd: commands.Command) -> discord.Embed:
    root_name = cmd.root_parent.name if cmd.root_parent else cmd.name
    _cat_key, meta = _find_help_meta(cmd.qualified_name)
    usage = ""
    if meta and meta[1]:
        usage = f" {meta[1]}"
    elif cmd.signature:
        usage = f" {cmd.signature}"

    if meta:
        desc = meta[2]
    elif cmd.help:
        desc = cmd.help.strip()
    elif root_name != cmd.qualified_name:
        desc = f"Subcommand of `{PREFIX}{root_name}`."
    else:
        desc = "No description available."

    embed = discord.Embed(
        title=f"{ICONS['target']} {PREFIX}{cmd.qualified_name}",
        description=desc[:4096],
        color=0x5DADE2,
    )
    embed.add_field(name="Usage", value=f"`{PREFIX}{cmd.qualified_name}{usage}`", inline=False)

    if cmd.aliases:
        embed.add_field(
            name="Aliases",
            value=", ".join(f"`{PREFIX}{a}`" for a in cmd.aliases),
            inline=False,
        )

    if isinstance(cmd, commands.Group) and cmd.commands:
        subs = ", ".join(f"`{c.name}`" for c in sorted(cmd.commands, key=lambda x: x.name))
        embed.add_field(name="Subcommands", value=subs[:1024], inline=False)

    embed.set_footer(text=f"Type {PREFIX}help to return to the overview.")
    return embed


class HelpView(OwnerView):
    def __init__(self, owner_id: int, show_admin: bool = False, selected: str = "overview"):
        super().__init__(owner_id, timeout=180)
        self.show_admin = show_admin
        self.selected = selected
        self._sync_items()

    def _current_embed(self) -> discord.Embed:
        if self.selected in HELP_CATEGORIES and (self.selected != "admin" or self.show_admin):
            return build_help_category_embed(self.selected)
        return build_help_overview_embed(show_admin=self.show_admin)

    def _sync_items(self) -> None:
        self.clear_items()
        options = [
            discord.SelectOption(
                label="Overview (All Categories)",
                value="overview",
                emoji="🏠",
                default=(self.selected == "overview"),
            )
        ]
        for cat_key, cat in HELP_CATEGORIES.items():
            if cat_key == "admin" and not self.show_admin:
                continue
            options.append(
                discord.SelectOption(
                    label=cat["label"],
                    value=cat_key,
                    emoji=cat["emoji"],
                    default=(self.selected == cat_key),
                )
            )
        select = discord.ui.Select(
            placeholder="Select a command category...",
            options=options,
            min_values=1,
            max_values=1,
            row=0,
        )
        select.callback = self._on_select
        self.add_item(select)

    async def _on_select(self, interaction: discord.Interaction) -> None:
        self.selected = interaction.data["values"][0]
        self._sync_items()
        await interaction.response.edit_message(embed=self._current_embed(), view=self)

    async def on_timeout(self) -> None:
        for item in self.children:
            item.disabled = True
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except (discord.NotFound, discord.HTTPException):
                pass


@bot.command(name="help", aliases=["h", "commands"])
async def help_cmd(ctx, *, query: str | None = None):
    show_admin = await _can_see_admin_help(ctx)

    if not query:
        view = HelpView(ctx.author.id, show_admin=show_admin)
        view.message = await ctx.send(embed=view._current_embed(), view=view)
        return

    q = query.strip().lstrip(PREFIX).lower()
    if q in HELP_CATEGORIES:
        if q == "admin" and not show_admin:
            await ctx.send("That category is restricted to the Bot Owner.")
            return
        view = HelpView(ctx.author.id, show_admin=show_admin, selected=q)
        view.message = await ctx.send(embed=view._current_embed(), view=view)
        return

    cmd = bot.get_command(q)
    if cmd is None:
        await ctx.send(f"Command `{query}` not found. Use `{PREFIX}help` to see all commands.")
        return

    root_name = cmd.root_parent.name if cmd.root_parent else cmd.name
    if root_name == "admin" and not show_admin:
        await ctx.send("That command is restricted to the Bot Owner.")
        return

    await ctx.send(embed=build_help_command_embed(cmd))

bot.run(TOKEN)