import asyncio
import io
import json
import os
import random
import sqlite3
import time
import re
import math
import weakref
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
    from PIL import Image, ImageDraw, ImageFont
    HAS_PIL = True
except ImportError:
    HAS_PIL = False

VS_ELEMENT_COLORS = {
    "Physical": (185, 190, 200),
    "Fire": (235, 95, 65),
    "Ice": (95, 200, 240),
    "Lightning": (175, 105, 235),
    "Wind": (85, 210, 160),
    "Quantum": (115, 105, 240),
    "Imaginary": (240, 200, 80),
}
_VS_IMG_CACHE: dict[str, bytes] = {}
_VS_MIN_SIDE = 760  # the VS picture is 1280x720, so bigger art only wastes RAM
_VS_SHRINK_LOCK = asyncio.Lock()  # shrink one image at a time (each is ~16 MB when opened)

import discord
from dotenv import load_dotenv
from discord.ext import commands, tasks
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

load_dotenv()

TOKEN = os.environ["DISCORD_TOKEN"]
PREFIX = ","
DB_PATH = "gacha.db"
GAMES_DIR = Path("games")
ABILITIES_PATH = Path("abilities.json")
FLOORS_PATH = Path("floors.json")
TOWERS_PATH = Path("towers.json")
DEFAULT_GAME = "hsr"

# Live playback tuning (keep TURN_DELAY >= 1.2s to avoid Discord rate limits)
TURN_DELAY = 1.5
MAX_LIVE_FRAMES = 40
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
RAID_TIERS = {
    "easy": {
        "label": "Easy",
        "hp_mult": 20.0,
        "atk_mult": 1.55,
        "def_mult": 1.55,
        "spd_mult": 1.10,
        "dmg_cap_pct": 0.30,
        "max_party": 5,
        "jades": 600,
        "shards": 6,
        "last_hit_jades": 0,
        "random_4_chance": 0.15,
        "boss_drop_chance": 0.01,
        "duration_sec": 120 * 60,
        "color": 0x2ECC71,
    },
    "medium": {
        "label": "Medium",
        "hp_mult": 32.0,
        "atk_mult": 2.10,
        "def_mult": 1.95,
        "spd_mult": 1.15,
        "dmg_cap_pct": 0.24,
        "max_party": 5,
        "jades": 1200,
        "shards": 12,
        "last_hit_jades": 0,
        "random_4_chance": 0.30,
        "boss_drop_chance": 0.03,
        "duration_sec": 120 * 60,
        "color": 0x3498DB,
    },
    "hard": {
        "label": "Hard",
        "hp_mult": 65.0,
        "atk_mult": 2.90,
        "def_mult": 2.70,
        "spd_mult": 1.30,
        "dmg_cap_pct": 0.19,
        "max_party": 5,
        "jades": 2400,
        "shards": 24,
        "last_hit_jades": 0,
        "random_4_chance": 0.50,
        "boss_drop_chance": 0.05,
        "duration_sec": 150 * 60,
        "color": 0xE67E22,
    },
    "impossible": {
        "label": "Impossible",
        "hp_mult": 130.0,
        "atk_mult": 4.35,
        "def_mult": 3.90,
        "spd_mult": 1.45,
        "dmg_cap_pct": 0.17,
        "max_party": 5,
        "jades": 4800,
        "shards": 48,
        "last_hit_jades": 0,
        "random_4_chance": 0.75,
        "boss_drop_chance": 0.10,
        "duration_sec": 180 * 60,
        "color": 0xE74C3C,
    },
}
RAID_COOLDOWN_SEC = 10 * 60             # 10 minutes attack cooldown per user
RAID_LOBBY_DURATION_SEC = 60 * 60       # 60 minutes to start after spawn
RAID_SPAWN_ADMIN_ONLY = False           # Set to True if only Admin/Owner can run ,raid spawn
RAID_SPAWN_COOLDOWN_SEC = 30 * 60       # 30 minutes spawn cooldown per user (Admin/Owner bypass)
RAID_MAX_ENTRIES = 5                    # Max stored raid entries per user
RAID_ENTRY_REGEN_SEC = 3 * 3600         # +1 entry every 3 hours (stops when 5/5)
RAID_DEFAULT_VISIBILITY = "private"     # "private" (default saat spawn) atau "public"
RAID_AUTO_SPAWN_INTERVAL_SEC = 15 * 60  # Jeda auto-spawn di ,raid lobbies (15 menit)
RAID_AUTO_SPAWN_COUNT = 5               # Jumlah boss yang langsung muncul sekali auto-spawn
RAID_AUTO_SPAWN_MAX_OPEN = 50            # Batas maksimal auto-lobby yang masih kosong/unclaimed
RAID_AUTO_SPAWN_IN_LOOP = True          # True: tetap spawn diam-diam di background tiap 15 menit
RAID_AUTO_TIER_WEIGHTS = {
    "easy": 35,
    "medium": 35,
    "hard": 20,
    "impossible": 10,
}
RAID_LOBBIES_PER_PAGE = 6
GUILD_BASE_CAPACITY = 10
GUILD_CREATE_COST = 100_000
GUILD_CAPACITY_PER_LEVEL = 2
GUILD_LEAVE_COOLDOWN_SEC = 24 * 3600
GUILD_INVITE_TTL_SEC = 7 * 24 * 3600
GUILD_NAME_MIN, GUILD_NAME_MAX = 3, 24
GUILD_TAG_MIN, GUILD_TAG_MAX = 2, 5
GUILD_DESC_MAX = 200
GUILD_MOTD_MAX = 200
GUILD_MAX_LOGS = 100
GUILD_PAGE_SIZE = 10
GUILD_JOIN_MODES = ("open", "approval", "invite")
GUILD_DEFAULT_COLOR = 0xD4AF37
GUILD_TAG_RE = re.compile(r"^[A-Za-z0-9]{2,5}$")
GUILD_HEX_RE = re.compile(r"^#?([0-9A-Fa-f]{6})$")

GUILD_ROLE_RANK = {"member": 1, "officer": 2, "leader": 3}
GUILD_ROLE_LABEL = {
    "leader": "👑 Leader",
    "officer": "🛡️ Officer",
    "member": "👤 Member",
}
GUILD_MODE_LABEL = {
    "open": "Open",
    "approval": "Approval",
    "invite": "Invite-only",
}
GUILD_LOG_LABEL = {
    "create": "🏗️ Create",
    "join": "📥 Join",
    "accept": "✉️ Accept Invite",
    "approve": "✅ Approved",
    "request": "📨 Request",
    "reject": "❌ Rejected",
    "invite": "📩 Invite Sent",
    "leave": "📤 Leave",
    "kick": "👢 Kick",
    "promote": "⬆️ Promote",
    "demote": "⬇️ Demote",
    "transfer": "👑 Transfer",
    "motd": "📌 MOTD",
    "settings": "⚙️ Settings",
}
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
MAX_COPIES = MAX_EIDOLON + 1  # 7 copies = E6; 8th+ triggers overflow refund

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
    "Physical": "👊",
    "Quantum": "🔮",
    "Imaginary": "🌟",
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
    "Physical": 0xBDC3C7,
    "Quantum": 0x5B5FC7,
    "Imaginary": 0xF4D03F,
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
def load_abilities() -> dict:
    if not ABILITIES_PATH.exists():
        return {}
    with open(ABILITIES_PATH, "r", encoding="utf-8") as f:
        return json.load(f).get("abilities", {})


def load_floors() -> list[dict]:
    if not FLOORS_PATH.exists():
        return []
    with open(FLOORS_PATH, "r", encoding="utf-8") as f:
        return json.load(f).get("floors", [])

MAPS = [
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
]
MAP_BY_ID = {m["id"]: m for m in MAPS}


def get_floor_map_id(floor: dict) -> str:
    raw = (floor.get("map") or MAPS[0]["id"]).strip().lower()
    return raw if raw in MAP_BY_ID else MAPS[0]["id"]


def get_floors_for_map(map_id: str) -> list[dict]:
    return sorted(
        (f for f in FLOORS if get_floor_map_id(f) == map_id),
        key=lambda f: f["floor"],
    )


def find_map(query: str) -> dict | None:
    q = query.strip().lower()
    if not q:
        return None
    for m in MAPS:
        if m["id"] == q or m["name"].lower() == q:
            return m
    for m in MAPS:
        if q in m["name"].lower() or q in m["id"]:
            return m
    return None


def check_map_unlocked(map_id: str, cleared_floors: set[int]) -> tuple[bool, str]:
    idx = next((i for i, m in enumerate(MAPS) if m["id"] == map_id), None)
    if idx is None:
        return False, "Map not found."
    if idx == 0:
        return True, ""

    prev_map = MAPS[idx - 1]
    prev_floors = get_floors_for_map(prev_map["id"])
    if not prev_floors:
        return False, f"Locked — floors in **{prev_map['name']}** are not available yet."

    if all(f["floor"] in cleared_floors for f in prev_floors):
        return True, ""
    return False, f"Clear all floors in **{prev_map['name']}** first."

def load_towers() -> list[dict]:
    if not TOWERS_PATH.exists():
        return []
    with open(TOWERS_PATH, "r", encoding="utf-8") as f:
        return json.load(f).get("towers", [])

def load_games() -> dict:
    games = {}
    GAMES_DIR.mkdir(exist_ok=True)
    for file in GAMES_DIR.glob("*.json"):
        with open(file, "r", encoding="utf-8") as f:
            data = json.load(f)
            if "id" in data:
                games[data["id"].lower()] = data
    return games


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
    return 320 + floor_num * 160, floor_num * 2


def floor_replay_reward(floor_num: int) -> tuple[int, int]:
    return 40 + floor_num * 20, 1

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


# ---------- Database ----------
def _create_raid_schema(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS raid_bosses (
            raid_id INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id INTEGER,
            channel_id INTEGER,
            game TEXT,
            boss_char_id TEXT,
            tier TEXT,
            leader_id INTEGER,
            max_hp INTEGER,
            cur_hp INTEGER,
            status TEXT DEFAULT 'lobby',
            visibility TEXT DEFAULT 'private',
            is_auto INTEGER DEFAULT 0,
            last_attacker_id INTEGER,
            spawned_at TEXT,
            expires_at REAL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS raid_members (
            raid_id INTEGER,
            user_id INTEGER,
            role TEXT DEFAULT 'member',
            joined_at TEXT,
            PRIMARY KEY (raid_id, user_id)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS raid_damage (
            raid_id INTEGER,
            user_id INTEGER,
            damage INTEGER DEFAULT 0,
            hits INTEGER DEFAULT 0,
            last_hit_ts REAL DEFAULT 0,
            PRIMARY KEY (raid_id, user_id)
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_raid_bosses_lobbies ON raid_bosses(status, visibility, guild_id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_raid_members_user ON raid_members(user_id)"
    )


def init_raid_tables(conn: sqlite3.Connection) -> None:
    raid_cols = [r[1] for r in conn.execute("PRAGMA table_info(raid_bosses)").fetchall()]
    if raid_cols and "raid_id" not in raid_cols:
        mem_cols = [r[1] for r in conn.execute("PRAGMA table_info(raid_members)").fetchall()]
        dmg_cols = [r[1] for r in conn.execute("PRAGMA table_info(raid_damage)").fetchall()]

        conn.execute("ALTER TABLE raid_bosses RENAME TO raid_bosses_old")
        if mem_cols:
            conn.execute("ALTER TABLE raid_members RENAME TO raid_members_old")
        if dmg_cols:
            conn.execute("ALTER TABLE raid_damage RENAME TO raid_damage_old")

        _create_raid_schema(conn)

        ch_to_raid: dict[int, int] = {}
        old_bosses = conn.execute(
            """
            SELECT channel_id, game, boss_char_id, tier, leader_id,
                   max_hp, cur_hp, status, last_attacker_id, spawned_at, expires_at
            FROM raid_bosses_old
            """
        ).fetchall()
        for (
            ch_id, game_id, boss_char_id, tier, leader_id,
            max_hp, cur_hp, status, last_atk, spawned_at, expires_at,
        ) in old_bosses:
            cur = conn.execute(
                """
                INSERT INTO raid_bosses
                (guild_id, channel_id, game, boss_char_id, tier, leader_id, max_hp, cur_hp,
                 status, visibility, is_auto, last_attacker_id, spawned_at, expires_at)
                VALUES (NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)
                """,
                (
                    ch_id, game_id, boss_char_id, tier, leader_id, max_hp, cur_hp,
                    status, RAID_DEFAULT_VISIBILITY, last_atk, spawned_at, expires_at,
                ),
            )
            ch_to_raid[ch_id] = cur.lastrowid

        if mem_cols:
            for ch_id, uid, role, joined_at in conn.execute(
                "SELECT channel_id, user_id, role, joined_at FROM raid_members_old"
            ).fetchall():
                rid = ch_to_raid.get(ch_id)
                if rid is not None:
                    conn.execute(
                        "INSERT OR IGNORE INTO raid_members (raid_id, user_id, role, joined_at) VALUES (?, ?, ?, ?)",
                        (rid, uid, role, joined_at),
                    )
            conn.execute("DROP TABLE raid_members_old")

        if dmg_cols:
            for ch_id, uid, dmg, hits, last_hit_ts in conn.execute(
                "SELECT channel_id, user_id, damage, hits, last_hit_ts FROM raid_damage_old"
            ).fetchall():
                rid = ch_to_raid.get(ch_id)
                if rid is not None:
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO raid_damage (raid_id, user_id, damage, hits, last_hit_ts)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (rid, uid, dmg, hits, last_hit_ts),
                    )
            conn.execute("DROP TABLE raid_damage_old")

        conn.execute("DROP TABLE raid_bosses_old")
        return

    _create_raid_schema(conn)
    existing = [r[1] for r in conn.execute("PRAGMA table_info(raid_bosses)").fetchall()]
    if "guild_id" not in existing:
        conn.execute("ALTER TABLE raid_bosses ADD COLUMN guild_id INTEGER")
    if "visibility" not in existing:
        conn.execute("ALTER TABLE raid_bosses ADD COLUMN visibility TEXT DEFAULT 'private'")
    if "is_auto" not in existing:
        conn.execute("ALTER TABLE raid_bosses ADD COLUMN is_auto INTEGER DEFAULT 0")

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
                last_attack_ts REAL DEFAULT 0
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
        init_quest_tables(conn)
        init_tower_tables(conn)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS guilds (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                name        TEXT NOT NULL COLLATE NOCASE UNIQUE,
                tag         TEXT NOT NULL COLLATE NOCASE UNIQUE,
                leader_id   INTEGER NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                color       INTEGER NOT NULL DEFAULT 13938487,
                join_mode   TEXT NOT NULL DEFAULT 'open',
                min_tower   INTEGER NOT NULL DEFAULT 0,
                level       INTEGER NOT NULL DEFAULT 1,
                xp          INTEGER NOT NULL DEFAULT 0,
                funds       INTEGER NOT NULL DEFAULT 0,
                buffs_json  TEXT NOT NULL DEFAULT '{}',
                motd        TEXT NOT NULL DEFAULT '',
                created_at  INTEGER NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS guild_members (
                user_id        INTEGER PRIMARY KEY,
                guild_id       INTEGER NOT NULL,
                role           TEXT NOT NULL DEFAULT 'member',
                contrib_weekly INTEGER NOT NULL DEFAULT 0,
                contrib_total  INTEGER NOT NULL DEFAULT 0,
                last_checkin   INTEGER NOT NULL DEFAULT 0,
                joined_at      INTEGER NOT NULL
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_guild_members_gid ON guild_members(guild_id)")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS guild_requests (
                guild_id   INTEGER NOT NULL,
                user_id    INTEGER NOT NULL,
                kind       TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                PRIMARY KEY (guild_id, user_id, kind)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS guild_logs (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id   INTEGER NOT NULL,
                actor_id   INTEGER NOT NULL,
                action     TEXT NOT NULL,
                detail     TEXT NOT NULL DEFAULT '',
                created_at INTEGER NOT NULL
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_guild_logs_gid_id ON guild_logs(guild_id, id DESC)")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS guild_state (
                user_id              INTEGER PRIMARY KEY,
                guild_coins          INTEGER NOT NULL DEFAULT 0,
                leave_cooldown_until INTEGER NOT NULL DEFAULT 0
            )
        """)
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


START_EXEMPT_COMMANDS = {"start"}  # hapus "help" kalau mau benar-benar cuma ,start


class NotStartedError(commands.CheckFailure):
    pass

class _GuildError(Exception):
    """Error terkontrol agar transaksi SQLite otomatis rollback sebelum kirim balasan."""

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

    if title_only:
        return f"**{ab['name']}**"

    meta = [ab.get("slot", "any").upper(), ab.get("target", "?")]
    if ab.get("energy_gain"):
        meta.append(f"{ICONS['energy']} +{ab['energy_gain']} EN")
    if ab.get("energy_cost"):
        meta.append(f"{ICONS['energy']} {ab['energy_cost']} EN")
    if ab.get("max_active_per_team"):
        meta.append(f"Max {ab['max_active_per_team']}/team")

    return f"**{ab['name']}** (`{ability_id}`) — *{' • '.join(meta)}*\n{ab.get('description', '')}"


def resolve_game(game_id: str | None) -> dict | None:
    return GAMES.get((game_id or DEFAULT_GAME).lower())


def char_to_unit(
    char: dict,
    uid: str,
    team: str,
    copies: int = 1,
    level: int = 1,
    ascension: int | None = None,
) -> Unit:
    st = compute_stats(char, copies=copies, level=level, ascension=ascension)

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

def build_map_list_embed(user: discord.abc.User, game: dict) -> discord.Embed:
    with sqlite3.connect(DB_PATH) as conn:
        row = conn.execute(
            "SELECT highest_floor FROM progress WHERE user_id=? AND game=?",
            (user.id, game["id"]),
        ).fetchone()
        cleared = get_cleared_floors(conn, user.id, game["id"])
        used_replays = get_replay_usage(conn, user.id, game["id"], "floor")
        conn.commit()

    highest = row[0] if row else 0
    lines = []
    for idx, m in enumerate(MAPS, 1):
        m_floors = get_floors_for_map(m["id"])
        unlocked, reason = check_map_unlocked(m["id"], cleared)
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
        title=f"{ICONS['map']} World Map — {game['name']}",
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
    page: int = 1,
) -> discord.Embed:
    m_floors = get_floors_for_map(map_data["id"])
    with sqlite3.connect(DB_PATH) as conn:
        cleared = get_cleared_floors(conn, user.id, game["id"])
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
        selected_map_id: str | None = None,
        page: int = 1,
    ):
        super().__init__(owner_id, timeout=VIEW_TIMEOUT)
        self.game_id = game_id
        self.selected_map_id = selected_map_id
        self.page = max(1, page)
        self.total_pages = 1
        self.busy = False

        if selected_map_id is None:
            self._build_map_selector()
        else:
            self._build_floor_selector(selected_map_id)

    def _build_map_selector(self) -> None:
        with sqlite3.connect(DB_PATH) as conn:
            cleared = get_cleared_floors(conn, self.owner_id, self.game_id)

        options = []
        for m in MAPS[:25]:
            m_floors = get_floors_for_map(m["id"])
            unlocked, _ = check_map_unlocked(m["id"], cleared)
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

        select = discord.ui.Select(
            placeholder="Select a map to view its floors...",
            min_values=1,
            max_values=1,
            options=options,
            row=0,
        )
        select.callback = self._on_map_select
        self.add_item(select)

    def _build_floor_selector(self, map_id: str) -> None:
        m_floors = get_floors_for_map(map_id)
        with sqlite3.connect(DB_PATH) as conn:
            cleared = get_cleared_floors(conn, self.owner_id, self.game_id)

        self.total_pages = max(1, (len(m_floors) + FLOORS_PER_PAGE - 1) // FLOORS_PER_PAGE)
        self.page = max(1, min(self.page, self.total_pages))
        chunk = m_floors[(self.page - 1) * FLOORS_PER_PAGE : self.page * FLOORS_PER_PAGE]

        if chunk:
            options = []
            for f in chunk:
                fnum = f["floor"]
                tag = "Cleared • Replay" if fnum in cleared else "First Clear"
                options.append(
                    discord.SelectOption(
                        label=f"Floor {fnum} — {f['name']}"[:100],
                        value=str(fnum),
                        description=f"SOLO • {tag}"[:100],
                        emoji=btn_emoji("cleared") if fnum in cleared else btn_emoji("floor"),
                    )
                )
            select = discord.ui.Select(
                placeholder="Select a floor to battle right away...",
                min_values=1,
                max_values=1,
                options=options,
                row=0,
            )
            select.callback = self._on_floor_select
            self.add_item(select)

        btn_row = 1 if chunk else 0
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

    async def _on_map_select(self, interaction: discord.Interaction) -> None:
        if self.busy:
            await interaction.response.defer()
            return
        map_id = interaction.data["values"][0]
        map_data = MAP_BY_ID.get(map_id)
        game = resolve_game(self.game_id)
        if not map_data or not game:
            await interaction.response.send_message("Map not found.", ephemeral=True)
            return

        with sqlite3.connect(DB_PATH) as conn:
            cleared = get_cleared_floors(conn, interaction.user.id, game["id"])
        unlocked, reason = check_map_unlocked(map_id, cleared)
        if not unlocked:
            await interaction.response.send_message(f"{ICONS['lock']} {reason}", ephemeral=True)
            return

        start_page = get_default_floor_page(get_floors_for_map(map_id), cleared)
        self.stop()
        new_view = MapView(
            self.owner_id,
            self.game_id,
            selected_map_id=map_id,
            page=start_page,
        )
        new_view.message = interaction.message
        await interaction.response.edit_message(
            embed=build_map_floors_embed(interaction.user, game, map_data, page=start_page),
            view=new_view,
        )

    async def _on_floor_select(self, interaction: discord.Interaction) -> None:
        if self.busy:
            await interaction.response.defer()
            return
        self.busy = True
        floor_num = int(interaction.data["values"][0])
        for item in self.children:
            item.disabled = True
        self.stop()
        await interaction.response.edit_message(view=self)
        await start_floor_battle(
            interaction.channel, interaction.user, floor_num, self.game_id
        )

    async def _on_prev(self, interaction: discord.Interaction) -> None:
        if self.busy:
            await interaction.response.defer()
            return
        game = resolve_game(self.game_id)
        map_data = MAP_BY_ID.get(self.selected_map_id) if self.selected_map_id else None
        if not game or not map_data:
            await interaction.response.send_message("Map not found.", ephemeral=True)
            return
        self.page = max(1, self.page - 1)
        self.clear_items()
        self._build_floor_selector(self.selected_map_id)
        await interaction.response.edit_message(
            embed=build_map_floors_embed(interaction.user, game, map_data, page=self.page),
            view=self,
        )

    async def _on_next(self, interaction: discord.Interaction) -> None:
        if self.busy:
            await interaction.response.defer()
            return
        game = resolve_game(self.game_id)
        map_data = MAP_BY_ID.get(self.selected_map_id) if self.selected_map_id else None
        if not game or not map_data:
            await interaction.response.send_message("Map not found.", ephemeral=True)
            return
        self.page = min(self.total_pages, self.page + 1)
        self.clear_items()
        self._build_floor_selector(self.selected_map_id)
        await interaction.response.edit_message(
            embed=build_map_floors_embed(interaction.user, game, map_data, page=self.page),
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
        new_view = MapView(self.owner_id, self.game_id, selected_map_id=None)
        new_view.message = interaction.message
        await interaction.response.edit_message(
            embed=build_map_list_embed(interaction.user, game),
            view=new_view,
        )

    async def on_timeout(self) -> None:
        for item in self.children:
            item.disabled = True
        await safe_edit_view(self.message, self)

class FloorEndView(OwnerView):
    def __init__(self, owner_id: int, game_id: str, floor_num: int, won: bool):
        super().__init__(owner_id, timeout=VIEW_TIMEOUT)
        self.game_id = game_id
        self.floor_num = floor_num
        self.busy = False

        retry_btn = discord.ui.Button(
            label=f"Retry Floor {floor_num}",
            style=discord.ButtonStyle.secondary if won else discord.ButtonStyle.primary,
            emoji=btn_emoji("replay"),
        )
        retry_btn.callback = self._on_retry
        self.add_item(retry_btn)

        sorted_floors = sorted(FLOORS, key=lambda f: f["floor"])
        cur_idx = next((i for i, f in enumerate(sorted_floors) if f["floor"] == floor_num), None)
        cur_floor = sorted_floors[cur_idx] if cur_idx is not None else None
        next_floor = (
            sorted_floors[cur_idx + 1]
            if (cur_idx is not None and cur_idx + 1 < len(sorted_floors))
            else None
        )
        if next_floor is not None:
            next_num = next_floor["floor"]
            same_map = cur_floor and get_floor_map_id(cur_floor) == get_floor_map_id(next_floor)
            next_map_name = MAP_BY_ID[get_floor_map_id(next_floor)]["name"]
            with sqlite3.connect(DB_PATH) as conn:
                cleared = get_cleared_floors(conn, owner_id, game_id)
            can_next, _ = check_map_unlocked(get_floor_map_id(next_floor), cleared)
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
                    self.busy = True
                    disable_all_buttons(self)
                    self.stop()
                    await interaction.response.edit_message(view=self)
                    await start_floor_battle(
                        interaction.channel, interaction.user, next_num, self.game_id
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
        self.busy = True
        disable_all_buttons(self)
        self.stop()
        await interaction.response.edit_message(view=self)
        await start_floor_battle(
            interaction.channel, interaction.user, self.floor_num, self.game_id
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
        view = MapView(self.owner_id, self.game_id)
        view.message = await interaction.followup.send(
            embed=build_map_list_embed(interaction.user, game),
            view=view,
            wait=True,
        )

async def start_floor_battle(
    channel: discord.abc.Messageable,
    user: discord.abc.User,
    floor_num: int,
    game_id: str = DEFAULT_GAME,
) -> None:
    game = resolve_game(game_id)
    if not game:
        await channel.send(f"Unknown game `{game_id}`.")
        return

    floor = next((f for f in FLOORS if f["floor"] == floor_num), None)
    if not floor:
        await channel.send(f"Floor `{floor_num}` doesn't exist. Check `{PREFIX}floors`.")
        return
    floor_map_id = get_floor_map_id(floor)
    with sqlite3.connect(DB_PATH) as conn:
        cleared_now = get_cleared_floors(conn, user.id, game["id"])
    unlocked, lock_reason = check_map_unlocked(floor_map_id, cleared_now)
    if not unlocked:
        await channel.send(f"{ICONS['lock']} {lock_reason} Open `{PREFIX}map` to check your progress.")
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
            f"Your team is empty! Run `{PREFIX}team set 1 <name>`, "
            f"or preview battles right now with `{PREFIX}testbattle solo` / `{PREFIX}testbattle team`."
        )
        return

    slot_map = dict(rows)
    first = char_map.get(slot_map.get(1)) or selected_chars[0]
    copies, lvl, asc = inv_map.get(first["id"], (1, 1, 0))
    players = [char_to_unit(first, "p1", "player", copies=copies, level=lvl, ascension=asc)]
    enemies = [char_to_unit(e, f"e{i}", "enemy") for i, e in enumerate(floor["enemies"], 1)]

    result = run_battle(players, enemies, mode="solo")
    reward_text = None

    if result.winner == "player":
        with sqlite3.connect(DB_PATH) as conn:
            row = conn.execute(
                "SELECT highest_floor FROM progress WHERE user_id=? AND game=?",
                (user.id, game["id"]),
            ).fetchone()
            prev = row[0] if row else 0
            if floor_num > prev:
                conn.execute(
                    "INSERT OR REPLACE INTO progress (user_id, game, highest_floor) VALUES (?, ?, ?)",
                    (user.id, game["id"], floor_num),
                )

            cleared_before = conn.execute(
                "SELECT 1 FROM cleared_floors WHERE user_id=? AND game=? AND floor_num=?",
                (user.id, game["id"], floor_num),
            ).fetchone()

            if not cleared_before:
                conn.execute(
                    "INSERT INTO cleared_floors (user_id, game, floor_num) VALUES (?, ?, ?)",
                    (user.id, game["id"], floor_num),
                )
                r_jades, r_shards = floor_first_clear_reward(floor_num)
                new_bal = add_jades(conn, user.id, game["id"], r_jades)
                add_item(conn, user.id, game["id"], SHARD_ITEM, r_shards)
                reward_text = (
                    f"{ICONS['trophy']} **First Clear!** {ICONS['jade']} +`{r_jades}` Jades • "
                    f"{ICONS['shard']} +`{r_shards}` {SHARD_ITEM}\n"
                    f"{ICONS['wallet']} Wallet: `{new_bal:,}` {ICONS['jade']} Jades"
                )
            else:
                used = get_replay_usage(conn, user.id, game["id"], "floor")
                if used < MAX_PAID_REPLAYS:
                    used = increment_replay_usage(conn, user.id, game["id"], "floor")
                    r_jades, r_shards = floor_replay_reward(floor_num)
                    new_bal = add_jades(conn, user.id, game["id"], r_jades)
                    add_item(conn, user.id, game["id"], SHARD_ITEM, r_shards)
                    reward_text = (
                        f"{ICONS['replay']} **Floor Replay ({used}/{MAX_PAID_REPLAYS} today):** "
                        f"{ICONS['jade']} +`{r_jades}` Jades • {ICONS['shard']} +`{r_shards}` {SHARD_ITEM}\n"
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


async def start_test_battle(
    channel: discord.abc.Messageable,
    user: discord.abc.User,
    mode: str = "team",
) -> None:
    mode = mode.lower()
    if mode not in ("solo", "team"):
        await channel.send(f"Usage: `{PREFIX}testbattle solo` or `{PREFIX}testbattle team`")
        return

    if mode == "solo":
        if not FLOORS:
            await channel.send("No floors defined in `floors.json`. Add `floors.json` and restart the bot.")
            return
        players = [
            Unit("p1", "Test Bruiser", "player", "Ice", 1300, 580, 480, 108, skill_id="blood_toll", ult_id="crimson_verdict")
        ]
        floor = next((f for f in FLOORS if f.get("mode") == "solo"), FLOORS[0])
        enemies = [char_to_unit(e, f"e{i}", "enemy") for i, e in enumerate(floor["enemies"], 1)]
    else:
        if not TOWERS and not FLOORS:
            await channel.send("No towers or floors defined in `towers.json` / `floors.json`.")
            return
        players = [
            Unit("p1", "Test Executioner", "player", "Ice", 1180, 620, 430, 109, skill_id="blood_toll", ult_id="crimson_verdict"),
            Unit("p2", "Test Assassin", "player", "Lightning", 1080, 560, 420, 118, skill_id="slipstream_cut", ult_id="chrono_debt"),
            Unit("p3", "Test Bruiser", "player", "Quantum", 1380, 510, 520, 98, skill_id="mirror_grudge", ult_id="hollow_eclipse"),
            Unit("p4", "Test Wildcard", "player", "Fire", 1220, 500, 490, 103, skill_id="tactical_gambit", ult_id="ashen_pact"),
        ]
        game = resolve_game(DEFAULT_GAME)
        with sqlite3.connect(DB_PATH) as conn:
            conn.execute("BEGIN IMMEDIATE")
            _, _, rot_towers = ensure_tower_rotation(conn, game, TOWERS)
            conn.commit()
        if rot_towers:
            t12 = rot_towers[-1]
            enemies = [
                build_tower_enemy_unit(Unit, e, f"e{i}", t12["tower"], "medium", ABILITIES)
                for i, e in enumerate(t12["enemies"], 1)
            ]
        else:
            stage = FLOORS[-1]
            enemies = [char_to_unit(e, f"e{i}", "enemy") for i, e in enumerate(stage["enemies"], 1)]

    result = run_battle(players, enemies, mode=mode)
    post_view = TestBattleEndView(owner_id=user.id, mode=mode)
    await play_battle_live(
        channel,
        user.id,
        "Sandbox Test Battle",
        result,
        post_view=post_view,
    )

class TestBattleEndView(OwnerView):
    def __init__(self, owner_id: int, mode: str):
        super().__init__(owner_id, timeout=VIEW_TIMEOUT)
        self.mode = mode
        self.other_mode = "team" if mode == "solo" else "solo"
        self.busy = False

        again_btn = discord.ui.Button(
            label=f"Run Again ({mode.upper()})",
            style=discord.ButtonStyle.primary,
            emoji=btn_emoji("replay"),
        )
        again_btn.callback = self._on_again
        self.add_item(again_btn)

        switch_btn = discord.ui.Button(
            label=f"Switch to {self.other_mode.upper()}",
            style=discord.ButtonStyle.secondary,
            emoji=btn_emoji("switch"),
        )
        switch_btn.callback = self._on_switch
        self.add_item(switch_btn)

    async def _on_again(self, interaction: discord.Interaction):
        if self.busy:
            await interaction.response.defer()
            return
        self.busy = True
        disable_all_buttons(self)
        self.stop()
        await interaction.response.edit_message(view=self)
        await start_test_battle(interaction.channel, interaction.user, self.mode)

    async def _on_switch(self, interaction: discord.Interaction):
        if self.busy:
            await interaction.response.defer()
            return
        self.busy = True
        disable_all_buttons(self)
        self.stop()
        await interaction.response.edit_message(view=self)
        await start_test_battle(interaction.channel, interaction.user, self.other_mode)


# ---------- Live Turn-by-Turn Battle Renderer ----------
def make_bar(current: int, maximum: int, length: int = 8) -> str:
    if maximum <= 0:
        return "▱" * length
    ratio = max(0.0, min(1.0, current / maximum))
    filled = round(ratio * length)
    if current > 0 and filled == 0:
        filled = 1
    return "▰" * filled + "▱" * (length - filled)


def format_side_snapshot(
    units: list[UnitSnapshot],
    auras: list[str],
    actor_uid: str | None = None,
    show_totals: bool = False,
) -> str:
    lines = []
    for u in units:
        marker = f"{ICONS['turn']} " if (not show_totals and u.uid == actor_uid) else ""
        tag_str = " " + " ".join(f"`{t}`" for t in u.tags) if u.tags else ""
        if u.alive:
            bar = make_bar(u.hp, u.max_hp, 8)
            shield_txt = f" +{u.shield}{ICONS['def']}" if u.shield > 0 else ""
            lines.append(
                f"{marker}{el_icon(u.element)} **{u.name}** `{bar}` {u.hp}/{u.max_hp}{shield_txt} "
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
                data = loaded.get("abilities", loaded) if isinstance(loaded, dict) else {}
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
            [u], [], actor_uid=actor_uid, show_totals=show_totals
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
            snap.enemies, snap.enemy_auras, actor_uid=snap.actor_uid, show_totals=is_final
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

def _load_vs_font(size: int):
    for path in (
        "C:/Windows/Fonts/arialbd.ttf",
        "C:/Windows/Fonts/segoeuib.ttf",
        "arialbd.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ):
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default()


VS_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
}


def _find_unit_image_url(game: dict | None, unit_name: str) -> str | None:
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
                src = c.get("image") or c.get("icon") or None
                if src:
                    return str(src).strip()
    print(f"[VS] Image not found in JSON for: {unit_name}")
    return None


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
    players_data: list[tuple[str, str, bytes | None]],
    enemies_data: list[tuple[str, str, bytes | None]],
) -> BytesIO:
    W, H = 1280, 720
    is_multi = len(players_data) > 1 or len(enemies_data) > 1
    SLANT = 44 if is_multi else 72
    MID = W // 2
    resample = getattr(Image, "Resampling", Image).LANCZOS

    p_col = VS_ELEMENT_COLORS.get(players_data[0][1] if players_data else "", (120, 140, 210))
    e_col = VS_ELEMENT_COLORS.get(enemies_data[0][1] if enemies_data else "", (215, 95, 95))

    def _short_label(text: str, limit: int = 14) -> str:
        text = text.strip()
        return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"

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

    def _cover_crop_rgba(
        im: Image.Image,
        cw: int,
        ch: int,
        cx_ratio: float = 0.5,
        cy_ratio: float = 0.35,
        zoom: float = 1.0,  # increase to 1.15 - 1.3 to zoom closer to the face
    ) -> Image.Image:
        iw, ih = im.size
        scale = max(cw / max(1, iw), ch / max(1, ih)) * zoom
        nw = max(cw, int(round(iw * scale)))
        nh = max(ch, int(round(ih * scale)))
        im_resized = im.resize((nw, nh), resample)
        left = max(0, min(nw - cw, int(round((nw - cw) * cx_ratio))))
        top = max(0, min(nh - ch, int(round((nh - ch) * cy_ratio))))
        return im_resized.crop((left, top, left + cw, top + ch))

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

    def _draw_pill(
        od: ImageDraw.ImageDraw,
        anchor_x: int,
        bottom_y: int,
        text: str,
        color: tuple[int, int, int],
        font,
        pad_x: int = 11,
        pad_y: int = 7,
        align_right: bool = False,
    ) -> None:
        bb = od.textbbox((0, 0), text, font=font)
        tw, th = bb[2] - bb[0], bb[3] - bb[1]
        pw, ph = tw + pad_x * 2, th + pad_y * 2
        x0 = (anchor_x - pw) if align_right else anchor_x
        y0 = bottom_y - ph
        od.rounded_rectangle(
            (x0, y0, x0 + pw, y0 + ph),
            radius=9,
            fill=(10, 11, 18, 215),
            outline=(*color, 235),
            width=2,
        )
        od.text(
            (x0 + pad_x - bb[0], y0 + pad_y - bb[1]),
            text,
            font=font,
            fill=(255, 255, 255, 255),
        )

    def _build_side(
        items: list[tuple[str, str, bytes | None]],
        color: tuple[int, int, int],
        is_left: bool,
    ) -> tuple[Image.Image, list[tuple]]:
        shown = items[:4]
        n = len(shown)
        pills: list[tuple] = []

        if n <= 1:
            panel = _make_panel(color, align_left=is_left)
            if n == 1:
                name, elem, raw = shown[0]
                cx = int(W * (0.24 if is_left else 0.76))
                drawn = False
                if raw:
                    try:
                        im = Image.open(BytesIO(raw)).convert("RGBA")
                        has_transparency = im.getchannel("A").getextrema()[0] < 245
                        if has_transparency:
                            bbox = im.getbbox()
                            if bbox:
                                im = im.crop(bbox)
                            scale = min((H * 0.92) / max(1, im.height), (W * 0.44) / max(1, im.width))
                            nw = max(1, int(im.width * scale))
                            nh = max(1, int(im.height * scale))
                            im = im.resize((nw, nh), resample)
                            px = max(0, min(W - nw, cx - nw // 2))
                            py = max(0, (H - nh) // 2)
                            panel.alpha_composite(im, dest=(px, py))
                        else:
                            x0 = 0 if is_left else (MID - SLANT)
                            panel_w = MID + SLANT
                            fitted = _cover_crop_rgba(im, panel_w, H, cx_ratio=0.5, cy_ratio=0.22)
                            panel.paste(fitted, (x0, 0))
                        drawn = True
                    except Exception as e:
                        print(f"[VS] Failed to decode image {name}: {e}")
                if not drawn:
                    f_init = _load_vs_font(120)
                    d = ImageDraw.Draw(panel)
                    letter = (name.replace("[RAID] ", "")[:1] or "?").upper()
                    bb = d.textbbox((0, 0), letter, font=f_init)
                    col = VS_ELEMENT_COLORS.get(elem, (180, 185, 200))
                    rad = 95
                    cy = H // 2
                    d.ellipse(
                        (cx - rad, cy - rad, cx + rad, cy + rad),
                        fill=(*col, 70),
                        outline=(*col, 220),
                        width=5,
                    )
                    d.text(
                        (cx - (bb[2] - bb[0]) // 2 - bb[0], cy - (bb[3] - bb[1]) // 2 - bb[1]),
                        letter,
                        font=f_init,
                        fill=(255, 255, 255, 240),
                    )
                scrim = Image.new("RGBA", (W, H), (0, 0, 0, 0))
                sd = ImageDraw.Draw(scrim)
                for y in range(H - 110, H):
                    alpha = int(175 * ((y - (H - 110)) / 110))
                    sd.line([(0, y), (W, y)], fill=(10, 11, 18, alpha))
                panel = Image.alpha_composite(panel, scrim)
                pills.append((22 if is_left else W - 22, H - 22, name, color, "lg", not is_left))
            return panel, pills

        # Multi-unit mode (2 - 4 characters): clean non-overlapping grid
        panel = Image.new("RGBA", (W, H), (10, 11, 18, 255))
        rects = _get_grid_rects(n, is_left)
        for (name, elem, raw), (x0, y0, x1, y1) in zip(shown, rects):
            cw, ch = max(1, x1 - x0), max(1, y1 - y0)
            col = VS_ELEMENT_COLORS.get(elem, (180, 185, 200))
            tile = _make_tile_bg(cw, ch, col)
            drawn = False
            if raw:
                try:
                    im = Image.open(BytesIO(raw)).convert("RGBA")
                    has_transparency = im.getchannel("A").getextrema()[0] < 245
                    if has_transparency:
                        bbox = im.getbbox()
                        if bbox:
                            im = im.crop(bbox)
                        cropped = _cover_crop_rgba(im, cw, ch, cx_ratio=0.5, cy_ratio=0.35, zoom=1.05)
                        tile.alpha_composite(cropped, dest=(0, 0))
                    else:
                        cropped = _cover_crop_rgba(im, cw, ch, cx_ratio=0.5, cy_ratio=0.25, zoom=1.0)
                        tile.paste(cropped, (0, 0))
                    drawn = True
                except Exception as e:
                    print(f"[VS] Failed to decode image {name}: {e}")
            if not drawn:
                f_init = _load_vs_font(68)
                d = ImageDraw.Draw(tile)
                letter = (name.replace("[RAID] ", "")[:1] or "?").upper()
                bb = d.textbbox((0, 0), letter, font=f_init)
                rad = min(cw, ch) // 4
                cx_t, cy_t = cw // 2, ch // 2 - 10
                d.ellipse(
                    (cx_t - rad, cy_t - rad, cx_t + rad, cy_t + rad),
                    fill=(*col, 70),
                    outline=(*col, 220),
                    width=4,
                )
                d.text(
                    (cx_t - (bb[2] - bb[0]) // 2 - bb[0], cy_t - (bb[3] - bb[1]) // 2 - bb[1]),
                    letter,
                    font=f_init,
                    fill=(255, 255, 255, 240),
                )

            # Subtle bottom gradient on each tile + element-colored border
            tscrim = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
            tsd = ImageDraw.Draw(tscrim)
            for y in range(max(0, ch - 68), ch):
                alpha = int(175 * ((y - (ch - 68)) / 68))
                tsd.line([(0, y), (cw, y)], fill=(10, 11, 18, alpha))
            tsd.rectangle((0, 0, cw - 1, ch - 1), outline=(*col, 130), width=2)
            tile = Image.alpha_composite(tile, tscrim)

            panel.paste(tile, (x0, y0))
            clean_name = _short_label(name.replace("[RAID] ", ""), 14)
            pills.append((x0 + 12 if is_left else x1 - 12, y1 - 12, clean_name, col, "sm", not is_left))

        return panel, pills

    left_panel, left_pills = _build_side(players_data, p_col, is_left=True)
    right_panel, right_pills = _build_side(enemies_data, e_col, is_left=False)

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
    f_lg = _load_vs_font(32)
    f_sm = _load_vs_font(20)

    for ax, by, txt, col, size_key, align_r in left_pills + right_pills:
        if size_key == "lg":
            _draw_pill(od, ax, by, txt, col, f_lg, pad_x=14, pad_y=8, align_right=align_r)
        else:
            _draw_pill(od, ax, by, txt, col, f_sm, pad_x=10, pad_y=5, align_right=align_r)

    od.line([(MID + SLANT, 0), (MID - SLANT, H)], fill=(255, 225, 140, 100), width=14)
    od.line([(MID + SLANT, 0), (MID - SLANT, H)], fill=(255, 245, 220, 245), width=4)

    diamond = [(MID, H // 2 - 60), (MID + 70, H // 2), (MID, H // 2 + 60), (MID - 70, H // 2)]
    od.polygon(diamond, fill=(16, 17, 26, 245), outline=(255, 215, 120, 255), width=5)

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
            src = _find_unit_image_url(game, u.name)
            raw = await _fetch_image_bytes(session, src, u.name) if src else None
            return (u.name, u.element, raw)

        p_data, e_data = await asyncio.gather(
            asyncio.gather(*(_fetch_one(u) for u in players[:4])),
            asyncio.gather(*(_fetch_one(u) for u in enemies[:4])),
        )
    buf = await asyncio.to_thread(_render_vs_sync, list(p_data), list(e_data))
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

async def play_battle_live(
    channel: discord.abc.Messageable,
    owner_id: int,
    title: str,
    result: BattleResult,
    reward_text: str | None = None,
    post_view: OwnerView | None = None,
) -> None:
    frames = list(result.snapshots)
    trimmed = False
    if len(frames) > MAX_LIVE_FRAMES:
        keep_head = MAX_LIVE_FRAMES - 10
        frames = frames[:keep_head] + frames[-10:]
        trimmed = True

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
        "embed": attach_vs(build_turn_embed(title, result, frames[0], 0, trimmed)),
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
                        embed=attach_vs(build_turn_embed(title, result, snap, idx, trimmed))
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
def get_game_banners(game: dict) -> dict[str, dict]:
    return game.get("banners", {})


def get_default_banner_id(game: dict) -> str | None:
    banners = get_game_banners(game)
    if not banners:
        return None
    default_id = game.get("default_banner")
    if default_id in banners:
        return default_id
    return next(iter(banners))


def resolve_banner(game: dict, query: str | None) -> tuple[str | None, dict | None]:
    banners = get_game_banners(game)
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


def get_active_banner_id(conn: sqlite3.Connection, user_id: int, game: dict) -> str:
    banners = get_game_banners(game)
    row = conn.execute(
        "SELECT banner_id FROM active_banners WHERE user_id=? AND game=?",
        (user_id, game["id"]),
    ).fetchone()
    if row and row[0] in banners:
        return row[0]
    return get_default_banner_id(game) or "standard"


def set_active_banner_id(conn: sqlite3.Connection, user_id: int, game_id: str, banner_id: str) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO active_banners (user_id, game, banner_id) VALUES (?, ?, ?)",
        (user_id, game_id, banner_id),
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


def roll_on_banner(
    conn,
    user_id: int,
    game: dict,
    banner_id: str | None = None,
) -> dict:
    banners = get_game_banners(game)
    if not banners:
        return roll_one(conn, user_id, game)

    game_id = game["id"]
    bid = banner_id if (banner_id and banner_id in banners) else get_active_banner_id(conn, user_id, game)
    banner = banners[bid]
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
    pity_4 += 1

    if pity_5 >= hard_5:
        rate_5 = 1.0
    elif pity_5 >= soft_5:
        rate_5 = min(1.0, base_5 + (pity_5 - soft_5 + 1) * soft_step_5)
    else:
        rate_5 = base_5

    roll = random.random()
    chars = game.get("characters", [])
    char_by_id = {c["id"]: c for c in chars}
    featured_5 = [char_by_id[cid] for cid in banner.get("featured_5", []) if cid in char_by_id]
    std_ids = banner.get("standard_5") or game.get("standard_5", [])
    standard_5 = [char_by_id[cid] for cid in std_ids if cid in char_by_id]
    if not standard_5:
        standard_5 = [c for c in chars if c["rarity"] == 5 and c.get("pool") == "standard"]
    pool_5_any = featured_5 or standard_5 or [c for c in chars if c["rarity"] == 5]
    pool_4 = [c for c in chars if c["rarity"] == 4]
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
            status += " (E6 Max Overflow)"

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
            status = "E6 Max Overflow"
        else:
            status = "4★ Pull" if copies == 1 else f"Duplicate (E{min(copies - 1, MAX_EIDOLON)})"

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
            status += " (E6 Max Overflow)"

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
            status = "E6 Max Overflow"
        else:
            status = "4★ Pull" if copies == 1 else f"Duplicate (E{min(copies - 1, MAX_EIDOLON)})"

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
    game: dict,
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
    desc_line = f"**{game['name']}**\nElement: {el_icon(el)} **{el}**"
    if char.get("path"):
        desc_line += f" | Path: **{char['path']}**"
    weak_list = ELEMENT_WEAK_VS.get(el, [])
    if weak_list:
        desc_line += f"\nWeak vs.: {format_element_list(weak_list)}"

    st = compute_stats(char, copies=copies, level=level, ascension=ascension) if copies is not None else None
    tags = []
    if st is not None:
        tags.append(f"Lv.{st['level']}")
        tags.append(f"A{st['ascension']}")
        if copies > 1:
            tags.append(f"E{st['eidolon']}")
    tag_text = f" • {' '.join(tags)}" if tags else ""

    embed = discord.Embed(
        title=f"{stars} {char['name']}{tag_text}",
        description=desc_line,
        color=color,
    )

    if st is not None:
        if copies > 1 or st["level"] > 1 or st["ascension"] > 0:
            stats_name = f"Combat Stats (Lv.{st['level']} • A{st['ascension']} • E{st['eidolon']})"
            stats_val = (
                f"{ICONS['hp']} HP `{st['hp']}` *({char['hp']})* • {ICONS['atk']} ATK `{st['atk']}` *({char['atk']})*\n"
                f"{ICONS['def']} DEF `{st['def']}` *({char['def']})* • {ICONS['spd']} SPD `{st['spd']}` *({char['spd']})*"
            )
        else:
            stats_name = "Base Stats (Lv.1 • A0 • E0)"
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
            f"**Active (E{cur_eid}):** {format_eidolon_bonuses(eb)}"
            if cur_eid > 0
            else "**Active (E0):** None"
        ]
        if cur_eid < MAX_EIDOLON:
            nxt_eb = get_eidolon_bonus(char, cur_eid + 1)
            eid_lines.append(f"**Next (E{cur_eid + 1}):** {format_eidolon_bonuses(nxt_eb, prev=eb)}")
        else:
            eid_lines.append("**Max Eidolon Reached (E6)**")
        embed.add_field(name=f"{ICONS['star']} Eidolon Bonus", value="\n".join(eid_lines), inline=False)

    embed.add_field(name=f"{ICONS['skill']} Skill", value=format_ability(char.get("skill"), title_only=True), inline=False)
    embed.add_field(name=f"{ICONS['ult']} Ultimate", value=format_ability(char.get("ultimate"), title_only=True), inline=False)
    embed.set_footer(text=footer_text)

    icon = char.get("icon") or ""
    if icon.startswith("http"):
        embed.set_thumbnail(url=icon)

    file_obj = None
    img = char.get("image") or ""
    if img.startswith("http"):
        embed.set_image(url=img)
    elif img and Path(img).exists():
        filename = Path(img).name
        file_obj = discord.File(img, filename=filename)
        embed.set_image(url=f"attachment://{filename}")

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
                f"Not enough Stellar Jades! Need {ICONS['jade']} **`{PULL_COST}`**, "
                f"you have {ICONS['jade']} **`{jades:,}`**. "
                f"Earn more with `{PREFIX}daily`, `{PREFIX}floor <num>`, or `{PREFIX}tower <num>`.",
            )

        add_jades(conn, user.id, game["id"], -PULL_COST)
        track_quest(conn, user.id, game["id"], "pull_count", 1)
        track_quest(conn, user.id, game["id"], "invest_action", 1)

        if use_banners:
            bid = get_active_banner_id(conn, user.id, game)
            banner_cfg = banners[bid]
            banner_name = banner_cfg["name"]
            pity_group = banner_cfg.get("pity_group", bid)
            result = roll_on_banner(conn, user.id, game, bid)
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
        embed = discord.Embed(
            title=f"{ICONS['shard']} ★★★ {result['name']}",
            description=f"Added to inventory (**×{result['qty']}** owned)",
            color=RARITY_COLORS[3],
        )
        embed.set_footer(
            text=(
                f"{user.display_name} • {banner_name} • Jades left: {new_jades:,} • "
                f"5★ Pity: {pity_5}/{game['pity']['hard_5']} | 4★ Pity: {pity_4}/{game['pity']['hard_4']}"
            )
        )
        return embed, None, None

    c = result["char"]
    tag = "NEW!" if result["copies"] == 1 else f"Copy #{result['copies']}"
    embed, file_obj = build_character_embed(
        c,
        game,
        (
            f"{user.display_name} • {banner_name} • {tag} • {result['status']} • "
            f"Jades left: {new_jades:,} • 5★ Pity: {pity_5}/{game['pity']['hard_5']}"
        ),
        copies=result["copies"],
        level=level,
    )
    if result["overflow_jades"] > 0:
        embed.add_field(
            name=f"{ICONS['jade']} E6 Overflow Refund",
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
                f"Not enough Stellar Jades! Need {ICONS['jade']} **`{PULL10_COST:,}`**, "
                f"you have {ICONS['jade']} **`{jades:,}`** ({ICONS['ticket']} `{jades // PULL_COST}` single pulls available). "
                f"Earn more with `{PREFIX}daily`, `{PREFIX}floor <num>`, or `{PREFIX}tower <num>`.",
            )

        add_jades(conn, user.id, game["id"], -PULL10_COST)
        track_quest(conn, user.id, game["id"], "pull_count", 10)
        track_quest(conn, user.id, game["id"], "invest_action", 1)

        if use_banners:
            bid = get_active_banner_id(conn, user.id, game)
            banner_cfg = banners[bid]
            banner_name = banner_cfg["name"]
            pity_group = banner_cfg.get("pity_group", bid)
            has_5050 = bool(banner_cfg.get("has_5050"))
            results = [roll_on_banner(conn, user.id, game, bid) for _ in range(10)]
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
                    f"E6+ *(+{r['overflow_jades']} {ICONS['jade']}, "
                    f"+{r['overflow_shards']} {ICONS['shard']})*"
                )
            else:
                dup = "NEW" if r["copies"] == 1 else f"E{min(r['copies'] - 1, MAX_EIDOLON)}"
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
            name=f"{ICONS['jade']} Total E6 Overflow Refunds",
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
        img = best_char.get("image") or ""
        if img.startswith("http"):
            embed.set_image(url=img)
        elif img and Path(img).exists():
            fn = Path(img).name
            file_obj = discord.File(img, filename=fn)
            embed.set_image(url=f"attachment://{fn}")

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
        game = resolve_game(self.game_id)
        if not game:
            await interaction.response.send_message(f"Unknown game `{self.game_id}`.", ephemeral=True)
            return

        if count == 10:
            embed, file_obj, err = execute_pull_ten(interaction.user, game)
        else:
            embed, file_obj, err = execute_pull_one(interaction.user, game)

        if err:
            await interaction.response.send_message(err, ephemeral=True)
            return

        new_view = PullAgainView(self.owner_id, self.game_id, disable_on_click=True)
        kwargs = {"embed": embed, "view": new_view}
        if file_obj is not None:
            kwargs["file"] = file_obj

        if self.disable_on_click:
            self.busy = True
            disable_all_buttons(self)
            self.stop()
            await interaction.response.edit_message(view=self)
            new_view.message = await interaction.followup.send(**kwargs, wait=True)
        else:
            await interaction.response.send_message(**kwargs)
            new_view.message = await interaction.original_response()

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
def build_roster_embed(
    user: discord.abc.User,
    game: dict,
    page: int = 1,
    show_missing: bool = False,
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

    owned = [
        (char_map[cid], copies, max(1, min(MAX_LEVEL, lvl)), int(raw_asc))
        for cid, copies, lvl, raw_asc in char_rows
        if cid in char_map
    ]
    owned_ids = {c["id"] for c, _, _, _ in owned}

    if show_missing:
        missing = [c for c in all_chars if c["id"] not in owned_ids]
        missing.sort(key=lambda c: (-c["rarity"], c["name"]))
        if not missing:
            embed = discord.Embed(
                title=f"{ICONS['trophy']} {user.display_name}'s Missing — {game['name']}",
                description=f"You own every character in **{game['name']}** ({len(all_chars)}/{len(all_chars)})!",
                color=0x2ECC71,
            )
            embed.set_footer(text=f"Collected: {len(owned)}/{len(all_chars)}")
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
        embed.set_footer(text=f"Page {page}/{total_pages} • Collected: {len(owned)}/{len(all_chars)}")
        return embed, page, total_pages

    if not owned and not item_rows:
        return None, 1, 1

    owned.sort(key=lambda x: (-x[0]["rarity"], -x[2], x[0]["name"]))
    total_copies = sum(copies for _, copies, _, _ in owned)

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
            f"`{stars}` {el_icon(c['element'])} **{c['name']}** — `Lv.{st['level']}` `E{st['eidolon']}`{safe_team_tag}\n"
            f"└ {c['element']}{extra} · `{copies}x`\n"
            f"└ {ICONS['hp']} `{st['hp']}` · {ICONS['atk']} `{st['atk']}` · {ICONS['def']} `{st['def']}` · {ICONS['spd']} `{st['spd']}`\n"
            f"└ {ICONS['skill']} {skill_name} | {ICONS['ult']} {ult_name}"
        )

    embed = discord.Embed(
        title=f"{ICONS['box']} {user.display_name}'s {game['name']} Roster",
        description="\n\n".join(lines) if lines else "No characters pulled yet—only 3★ items so far.",
        color=0x2ECC71,
    )
    total_shards = sum(qty for _, qty in item_rows)
    embed.add_field(
        name=f"{ICONS['wallet']} Collection & Wallet",
        value=(
            f"{ICONS['box']} `{len(owned)}/{len(all_chars)}` unique • `{total_copies}` copies\n"
            f"{ICONS['jade']} Stellar Jades: **`{jades:,}`** • {ICONS['shard']} Shards: **`{total_shards:,}`**"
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
    ):
        super().__init__(owner_id, timeout=VIEW_TIMEOUT)
        self.game_id = game_id
        self.page = page
        self.total_pages = total_pages
        self.show_missing = show_missing
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        self.prev_btn.disabled = self.page <= 1
        self.page_btn.label = f"{self.page}/{self.total_pages}"
        self.next_btn.disabled = self.page >= self.total_pages
        if self.show_missing:
            self.toggle_btn.label = "Owned"
            self.toggle_btn.style = discord.ButtonStyle.primary
        else:
            self.toggle_btn.label = "Missing"
            self.toggle_btn.style = discord.ButtonStyle.secondary

    async def _render(self, interaction: discord.Interaction) -> None:
        game = resolve_game(self.game_id)
        if not game:
            await interaction.response.send_message(f"Unknown game `{self.game_id}`.", ephemeral=True)
            return
        embed, cur_page, total_pages = build_roster_embed(
            interaction.user, game, page=self.page, show_missing=self.show_missing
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
            self.busy = True
            for item in self.children:
                item.disabled = True
            self.stop()
            await interaction.response.edit_message(view=self)
            await start_tower_battle(
                interaction.channel, interaction.user, self.selected_tower, diff_key, self.game_id
            )
        return _cb

    async def _on_select_tower(self, interaction: discord.Interaction):
        self.selected_tower = int(interaction.data["values"][0])
        self._load_and_build()
        await interaction.response.edit_message(embed=self.last_embed, view=self)

    async def _on_prev(self, interaction: discord.Interaction):
        self.page = max(1, self.page - 1)
        self._load_and_build()
        await interaction.response.edit_message(embed=self.last_embed, view=self)

    async def _on_next(self, interaction: discord.Interaction):
        self.page = min(self.total_pages, self.page + 1)
        self._load_and_build()
        await interaction.response.edit_message(embed=self.last_embed, view=self)

    async def _on_back(self, interaction: discord.Interaction):
        self.selected_tower = None
        self._load_and_build()
        await interaction.response.edit_message(embed=self.last_embed, view=self)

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
        char_to_unit(c, f"p{i}", "player", *inv_map.get(c["id"], (1, 1, 0)))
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
                new_bal = add_jades(conn, user.id, game["id"], r_jades)
                add_item(conn, user.id, game["id"], SHARD_ITEM, r_shards)
                reward_text = (
                    f"{ICONS['trophy']} **Season First Clear ({d_label})!** {ICONS['jade']} +`{r_jades}` Jades • "
                    f"{ICONS['shard']} +`{r_shards}` {SHARD_ITEM}\n"
                    f"{ICONS['wallet']} Wallet: `{new_bal:,}` {ICONS['jade']} Jades"
                )
            else:
                used = get_replay_usage(conn, user.id, game["id"], "tower")
                if used < MAX_PAID_REPLAYS:
                    used = increment_replay_usage(conn, user.id, game["id"], "tower")
                    r_jades, r_shards = tower_replay_reward(tower_num, diff_key)
                    new_bal = add_jades(conn, user.id, game["id"], r_jades)
                    add_item(conn, user.id, game["id"], SHARD_ITEM, r_shards)
                    reward_text = (
                        f"{ICONS['replay']} **Replay ({used}/{MAX_PAID_REPLAYS} today):** "
                        f"{ICONS['jade']} +`{r_jades}` Jades • {ICONS['shard']} +`{r_shards}` {SHARD_ITEM}\n"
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
        f"Online as {bot.user} | Games: {len(GAMES)} | Characters: {total_chars} "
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
            f"{ICONS['jade']} **+{STARTER_JADES:,} Stellar Jades** "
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
async def balance(ctx, game_id: str = DEFAULT_GAME):
    game = resolve_game(game_id)
    if not game:
        await ctx.send(f"Unknown game `{game_id}`.")
        return

    today = utc_today_str()
    with sqlite3.connect(DB_PATH) as conn:
        jades, last_daily, streak, _, _ = ensure_economy(
            conn, ctx.author.id, game["id"]
        )
        used_floor = get_replay_usage(conn, ctx.author.id, game["id"], "floor")
        used_tower = get_replay_usage(conn, ctx.author.id, game["id"], "tower")
        shards = get_total_shards(conn, ctx.author.id, game["id"])
        conn.commit()

    daily_status = (
        f"Claimed *({ICONS['clock']} resets in {time_until_utc_reset()})*"
        if last_daily == today
        else f"Ready! Run `{PREFIX}daily`"
    )

    embed = discord.Embed(
        title=f"{ICONS['wallet']} {ctx.author.display_name}'s Wallet — {game['name']}",
        color=0xF1C40F,
    )
    embed.add_field(
        name=f"{ICONS['jade']} Stellar Jades",
        value=f"**`{jades:,}`** *({ICONS['ticket']} `{jades // PULL_COST}` pulls)*",
        inline=False,
    )
    embed.add_field(
        name=f"{ICONS['shard']} Upgrade Shards",
        value=f"**`{shards:,}`** total *(spend with `{PREFIX}level <name> [amt|max]`)*",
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

@bot.command(name="profile", aliases=["p"])
async def profile(
    ctx,
    member: discord.Member | None = None,
    game_id: str = DEFAULT_GAME,
):
    target = member or ctx.author
    if target.bot:
        await ctx.send("Bots don't have profiles.")
        return

    game = resolve_game(game_id)
    if not game:
        await ctx.send(f"Unknown game `{game_id}`.")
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
        floor_row = conn.execute(
            "SELECT highest_floor FROM progress WHERE user_id=? AND game=?",
            (target.id, game["id"]),
        ).fetchone()
        cleared_floors = get_cleared_floors(conn, target.id, game["id"])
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

    highest_floor = floor_row[0] if floor_row else 0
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
                f"`{slot}.` {el_icon(c['element'])} **{c['name']}** — `Lv.{lvl}` `A{asc}` `E{eid}`"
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
        badges.append(f"{ICONS['jade']} E6 Collector")
    if FLOORS and len(cleared_floors) >= len(FLOORS):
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
            f"**{fav_char['name']}** — `Lv.{f_lvl}` `A{f_asc}` `E{f_eid}`"
        )

    title_prefix = f"{guild_tag} " if guild_tag else ""
    embed = discord.Embed(
        title=f"{target.display_name}'s Profile — {game['name']}",
        description=desc,
        color=color,
    )
    embed.add_field(
        name=f"{ICONS['wallet']} Economy",
        value=(
            f"{ICONS['jade']} Jades: **`{jades:,}`** ({ICONS['ticket']} `{jades // PULL_COST}` pulls)\n"
            f"{ICONS['shard']} Shards: **`{shards:,}`**"
        ),
        inline=True,
    )
    embed.add_field(
        name=f"{ICONS['tower']} Progression",
        value=(
            f"{ICONS['floor']} Floors: **`{len(cleared_floors)}/{len(FLOORS)}`** *(Best: {highest_floor})*\n"
            f"{ICONS['tower']} Towers: **`{len(season_clears)}/{TOWER_TOTAL_CLEARS}`** *(Best: {tower_best_txt})*\n"
            f"{ICONS['box']} Roster: **`{owned_count}/{total_chars}`** *({total_copies} copies)*"
        ),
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
        cand = showcase_char.get("icon") or showcase_char.get("image") or ""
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
    default_game = resolve_game(DEFAULT_GAME)
    if not default_game:
        await ctx.send(f"Default game `{DEFAULT_GAME}` not found.")
        return

    q = query.strip()
    game = default_game
    char_query = q

    # Opsional: support `!setfav <game> <char|clear>`
    if q and not find_char(default_game, q):
        parts = q.split(maxsplit=1)
        if len(parts) == 2:
            alt_game = resolve_game(parts[0])
            if alt_game:
                game = alt_game
                char_query = parts[1].strip()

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
                    f"{ICONS['star']} Current favorite ({game['name']}): "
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
            f"{ICONS['cleared']} Favorite character cleared for **{game['name']}**. "
            f"`{PREFIX}profile` will now showcase Slot 1."
        )
        return

    char = find_char(game, char_query)
    if not char:
        await ctx.send(f"Character `{char_query}` not found in **{game['name']}**.")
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
            await ctx.send(f"You don't own **{char['name']}** in **{game['name']}** yet.")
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
            f"Favorite character for **{game['name']}** set to:\n"
            f"{el_icon(char['element'])} **{char['name']}** — `Lv.{lvl}` `A{asc}` `E{eid}`"
        ),
        color=ELEMENT_COLORS.get(char["element"], 0x3498DB),
    )
    thumb_url = char.get("icon") or char.get("image") or ""
    if thumb_url.startswith("http"):
        embed.set_thumbnail(url=thumb_url)
    embed.set_footer(text=f"Check it with {PREFIX}profile • Reset with {PREFIX}setfav clear")
    await ctx.send(embed=embed)

@bot.command(name="daily", aliases=["claim"])
async def daily(ctx, game_id: str = DEFAULT_GAME):
    game = resolve_game(game_id)
    if not game:
        await ctx.send(f"Unknown game `{game_id}`.")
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
        reward_jades = DAILY_BASE_JADES + streak_bonus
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
        title=f"{ICONS['gift']} Daily Claim — {game['name']}",
        description=(
            f"{ICONS['jade']} +**`{reward_jades}`** Stellar Jades{bonus_line}\n"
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
async def cooldown_cmd(ctx, game_id: str = DEFAULT_GAME):
    game = resolve_game(game_id)
    if not game:
        await ctx.send(f"Unknown game `{game_id}`.")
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
    lines = [
        f"`{gid}` — **{g['name']}** ({len(g.get('characters', []))} characters)"
        for gid, g in GAMES.items()
    ]
    embed = discord.Embed(
        title=f"{ICONS['box']} Available Gacha Games",
        description="\n".join(lines) if lines else "No game JSON files found in `games/`.",
        color=0x3498DB,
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


ABILITIES_PER_PAGE = 10  # ubah ke 8 kalau mau lebih pendek di layar HP

def _get_abilities_by_slot(tab: str) -> list[tuple[str, dict]]:
    slot_name = "ultimate" if tab == "ultimate" else "skill"
    return [(aid, ab) for aid, ab in ABILITIES.items() if ab.get("slot") == slot_name]


def build_ability_list_embed(tab: str = "skill", page: int = 1) -> discord.Embed:
    is_ult = tab == "ultimate"
    items = _get_abilities_by_slot(tab)
    total_pages = max(1, (len(items) + ABILITIES_PER_PAGE - 1) // ABILITIES_PER_PAGE)
    page = max(1, min(page, total_pages))
    chunk = items[(page - 1) * ABILITIES_PER_PAGE : page * ABILITIES_PER_PAGE]

    icon = ICONS["ult"] if is_ult else ICONS["skill"]
    label = "Ultimates" if is_ult else "Skills"
    color = 0xE74C3C if is_ult else 0x3498DB

    lines = []
    for aid, ab in chunk:
        en_txt = (
            f"{ab.get('energy_cost', 100)} EN"
            if is_ult
            else f"+{ab.get('energy_gain', 35)} EN"
        )
        lines.append(f"**{ab.get('name', aid)}** — {ICONS['energy']} {en_txt}")

    embed = discord.Embed(
        title=f"{icon} Shared Ability Pool — {label} ({len(items)})",
        description="\n".join(lines) if lines else "None",
        color=color,
    )
    embed.set_footer(
        text=(
            f"Page {page}/{total_pages} • Total: {len(ABILITIES)} abilities • "
            f"Select below or type {PREFIX}abilities <name/id>"
        )
    )
    return embed


def build_ability_detail_embed(ability_id: str) -> discord.Embed:
    ab = ABILITIES.get(ability_id, {})
    slot = ab.get("slot", "any")
    icon = ICONS["ult"] if slot == "ultimate" else ICONS["skill"]
    color = 0xE74C3C if slot == "ultimate" else 0x3498DB

    meta = [slot.upper(), ab.get("target", "?")]
    if ab.get("energy_gain"):
        meta.append(f"{ICONS['energy']} +{ab['energy_gain']} EN")
    if ab.get("energy_cost"):
        meta.append(f"{ICONS['energy']} {ab['energy_cost']} EN")
    if ab.get("max_active_per_team"):
        meta.append(f"Max {ab['max_active_per_team']}/team")

    desc_text = ab.get("description") or "No description yet."
    embed = discord.Embed(
        title=f"{icon} {ab.get('name', ability_id)}",
        description=f"`{ability_id}` — *{' • '.join(meta)}*\n\n{desc_text}",
        color=color,
    )

    users = []
    for g in GAMES.values():
        for c in g.get("characters", []):
            if c.get("skill") == ability_id or c.get("ultimate") == ability_id:
                users.append(f"{el_icon(c['element'])} **{c['name']}**")
    if users:
        embed.add_field(
            name=f"{ICONS['team']} Used By ({len(users)})",
            value=", ".join(users)[:1024],
            inline=False,
        )

    embed.set_footer(text="Select another ability from the dropdown below or click Back to List.")
    return embed


class AbilitiesView(discord.ui.View):
    def __init__(
        self,
        owner_id: int,
        tab: str = "skill",
        page: int = 1,
        selected_id: str | None = None,
    ):
        super().__init__(timeout=VIEW_TIMEOUT)
        self.owner_id = owner_id
        self.tab = "ultimate" if tab == "ultimate" else "skill"
        self.page = max(1, page)
        self.total_pages = 1
        self.selected_id = selected_id
        self.message: discord.Message | None = None
        self._sync_items()

    def current_embed(self) -> discord.Embed:
        if self.selected_id and self.selected_id in ABILITIES:
            return build_ability_detail_embed(self.selected_id)
        return build_ability_list_embed(self.tab, self.page)

    def _sync_items(self) -> None:
        self.clear_items()
        skill_items = _get_abilities_by_slot("skill")
        ult_items = _get_abilities_by_slot("ultimate")
        items = ult_items if self.tab == "ultimate" else skill_items

        self.total_pages = max(1, (len(items) + ABILITIES_PER_PAGE - 1) // ABILITIES_PER_PAGE)
        self.page = max(1, min(self.page, self.total_pages))
        chunk = items[(self.page - 1) * ABILITIES_PER_PAGE : self.page * ABILITIES_PER_PAGE]

        is_ult = self.tab == "ultimate"
        emoji_key = "ult" if is_ult else "skill"

        # Row 0: Dropdown sesuai tab & halaman aktif (selalu <= ABILITIES_PER_PAGE)
        if chunk:
            options = []
            for aid, ab in chunk:
                en_txt = (
                    f"{ab.get('energy_cost', 100)} EN"
                    if is_ult
                    else f"+{ab.get('energy_gain', 35)} EN"
                )
                target = ab.get("target", "?")
                options.append(
                    discord.SelectOption(
                        label=ab.get("name", aid)[:100],
                        value=aid,
                        description=f"{aid} • {en_txt} • {target}"[:100],
                        emoji=btn_emoji(emoji_key),
                        default=(aid == self.selected_id),
                    )
                )
            select = discord.ui.Select(
                placeholder=(
                    "Select an Ultimate to view its description..."
                    if is_ult
                    else "Select a Skill to view its description..."
                ),
                min_values=1,
                max_values=1,
                options=options,
                row=0,
            )
            select.callback = self._on_select
            self.add_item(select)

        # Row 1: Tab Skills / Ultimates
        skills_btn = discord.ui.Button(
            label=f"Skills ({len(skill_items)})",
            style=discord.ButtonStyle.primary if not is_ult else discord.ButtonStyle.secondary,
            emoji=btn_emoji("skill"),
            disabled=(not skill_items),
            row=1,
        )
        skills_btn.callback = self._make_tab_cb("skill")
        self.add_item(skills_btn)

        ults_btn = discord.ui.Button(
            label=f"Ultimates ({len(ult_items)})",
            style=discord.ButtonStyle.primary if is_ult else discord.ButtonStyle.secondary,
            emoji=btn_emoji("ult"),
            disabled=(not ult_items),
            row=1,
        )
        ults_btn.callback = self._make_tab_cb("ultimate")
        self.add_item(ults_btn)

        # Row 2: Pagination + Back to List
        prev_btn = discord.ui.Button(
            label="◀",
            style=discord.ButtonStyle.secondary,
            disabled=(self.page <= 1),
            row=2,
        )
        prev_btn.callback = self._on_prev
        self.add_item(prev_btn)

        page_btn = discord.ui.Button(
            label=f"{self.page}/{self.total_pages}",
            style=discord.ButtonStyle.secondary,
            disabled=True,
            row=2,
        )
        self.add_item(page_btn)

        next_btn = discord.ui.Button(
            label="▶",
            style=discord.ButtonStyle.secondary,
            disabled=(self.page >= self.total_pages),
            row=2,
        )
        next_btn.callback = self._on_next
        self.add_item(next_btn)

        back_btn = discord.ui.Button(
            label="Back to List",
            style=discord.ButtonStyle.secondary,
            emoji="↩️",
            disabled=(self.selected_id is None),
            row=2,
        )
        back_btn.callback = self._on_back
        self.add_item(back_btn)

    async def _check_owner(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "Only the player who ran this command can use these buttons.",
                ephemeral=True,
            )
            return False
        return True

    def _make_tab_cb(self, target_tab: str):
        async def _cb(interaction: discord.Interaction) -> None:
            if not await self._check_owner(interaction):
                return
            self.tab = target_tab
            self.page = 1
            self.selected_id = None
            self._sync_items()
            await interaction.response.edit_message(embed=self.current_embed(), view=self)

        return _cb

    async def _on_select(self, interaction: discord.Interaction) -> None:
        aid = interaction.data["values"][0]
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                embed=build_ability_detail_embed(aid),
                ephemeral=True,
            )
            return
        self.selected_id = aid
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

    async def _on_back(self, interaction: discord.Interaction) -> None:
        if not await self._check_owner(interaction):
            return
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
        aid = find_ability(query)
        if not aid:
            await ctx.send(f"Ability `{query}` not found. Check the list with `{PREFIX}abilities`.")
            return
        slot = ABILITIES[aid].get("slot", "skill")
        tab = "ultimate" if slot == "ultimate" else "skill"
        items = _get_abilities_by_slot(tab)
        idx = next((i for i, (k, _) in enumerate(items) if k == aid), 0)
        start_page = (idx // ABILITIES_PER_PAGE) + 1
        view = AbilitiesView(ctx.author.id, tab=tab, page=start_page, selected_id=aid)
        view.message = await ctx.send(embed=build_ability_detail_embed(aid), view=view)
        return

    default_tab = "skill" if _get_abilities_by_slot("skill") else "ultimate"
    view = AbilitiesView(ctx.author.id, tab=default_tab)
    view.message = await ctx.send(embed=view.current_embed(), view=view)

DEX_PER_PAGE = 8


def _dex_ability_info(ability_id: str | None) -> tuple[str, str]:
    if not ability_id:
        return "None", "-"
    ab_dict = globals().get("ABILITIES")
    if not isinstance(ab_dict, dict):
        loader = globals().get("_get_abilities_dict")
        ab_dict = loader() if callable(loader) else {}
    ab = ab_dict.get(ability_id) if isinstance(ab_dict, dict) else None
    if not isinstance(ab, dict):
        return str(ability_id), "Description not available yet."
    return ab.get("name", str(ability_id)), ab.get("description", "Description not available yet.")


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
        el = c.get("element", "Physical")
        path = c.get("path", "-")
        blocks.append(
            f"**{c['name']}**\n"
            f"{el_icon(el)} {el} • {path}\n"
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


def build_dex_detail_embed(char: dict) -> discord.Embed:
    el = normalize_element(char.get("element")) or char.get("element", "Physical")
    path = char.get("path", "-")
    skill_name, skill_desc = _dex_ability_info(char.get("skill"))
    ult_name, ult_desc = _dex_ability_info(char.get("ultimate"))
    weak_txt = format_element_list(ELEMENT_WEAK_VS.get(el, []))

    embed = discord.Embed(
        title=char["name"],
        description=(
            f"{el_icon(el)} **{el}** • **{path}**\n"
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

    thumb = char.get("image") or char.get("icon") or ""
    if thumb.startswith("http"):
        embed.set_thumbnail(url=thumb)

    embed.set_footer(text="Select another character from the dropdown or click Back.")
    return embed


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

    def _current_embed(self) -> discord.Embed:
        if self.selected_id and self.selected_id in self.char_map:
            return build_dex_detail_embed(self.char_map[self.selected_id])
        return build_dex_list_embed(self.game, self.chars, self.page)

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
        await interaction.response.edit_message(embed=self._current_embed(), view=self)

    async def _on_back(self, interaction: discord.Interaction) -> None:
        self.selected_id = None
        self._sync_items()
        await interaction.response.edit_message(embed=self._current_embed(), view=self)

    async def _on_prev(self, interaction: discord.Interaction) -> None:
        self.page = max(0, self.page - 1)
        self._sync_items()
        await interaction.response.edit_message(embed=self._current_embed(), view=self)

    async def _on_next(self, interaction: discord.Interaction) -> None:
        self.page = min(self.total_pages - 1, self.page + 1)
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
    view.message = await ctx.send(embed=view._current_embed(), view=view)

def build_banner_embed(
    user: discord.abc.User,
    game: dict,
    view_banner_id: str | None = None,
) -> discord.Embed:
    banners = get_game_banners(game)
    char_by_id = {c["id"]: c for c in game.get("characters", [])}

    with sqlite3.connect(DB_PATH) as conn:
        active_id = get_active_banner_id(conn, user.id, game)
        bid = view_banner_id if (view_banner_id and view_banner_id in banners) else active_id
        b = banners[bid]
        pity_group = b.get("pity_group", bid)
        pity_5, pity_4, guaranteed_5 = get_banner_pity(conn, user.id, game["id"], pity_group)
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

    status_tag = "✅ **Active Banner**" if bid == active_id else "👀 Preview"
    embed = discord.Embed(
        title=f"{b.get('emoji', ICONS['target'])} {b['name']}",
        description=f"{status_tag} • Pity Group: `{pity_group}` • `{PULL_COST}` Jades/pull",
        color=color,
    )

    if b.get("has_5050"):
        featured_ids = b.get("featured_5", [])
        embed.add_field(name="⭐ Rate-Up 5★ (50/50)", value=_fmt_chars(featured_ids), inline=False)
        embed.add_field(name="🔄 Lost 50/50 (Standard Pool)", value=_fmt_chars(b.get("standard_5", [])), inline=False)
        g_txt = "🟢 **GUARANTEED**" if guaranteed_5 else "🎲 **50/50**"
        first_char = char_by_id.get(featured_ids[0]) if featured_ids else None
        if first_char and (first_char.get("image") or "").startswith("http"):
            embed.set_thumbnail(url=first_char["image"])
    else:
        embed.add_field(name="⭐ Pool 5★ (Standard)", value=_fmt_chars(b.get("standard_5", [])), inline=False)
        g_txt = "➖ No 50/50"

    embed.add_field(
        name="📊 Your Pity",
        value=f"5★: **`{pity_5}/{hard_5}`** • 4★: **`{pity_4}/{hard_4}`** • Status: {g_txt}",
        inline=False,
    )
    embed.set_footer(text=f"Select a banner from the dropdown below to switch • View all characters: {PREFIX}dex")
    return embed

class BannerView(OwnerView):
    def __init__(self, owner_id: int, game_id: str, active_id: str):
        super().__init__(owner_id, timeout=VIEW_TIMEOUT)
        self.game_id = game_id
        self.active_id = active_id
        self.busy = False

        game = resolve_game(game_id)
        banners = get_game_banners(game) if game else {}
        options = []
        for bid, b in list(banners.items())[:25]:
            desc = "Limited (50/50)" if b.get("has_5050") else "Standard Pool"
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
                placeholder="Select active banner for ,pull...",
                min_values=1,
                max_values=1,
                options=options,
                row=0,
            )
            select.callback = self._on_select
            self.add_item(select)

        pull1_btn = discord.ui.Button(
            label=f"Pull 1x ({PULL_COST})",
            style=discord.ButtonStyle.primary,
            emoji="✨",
            row=1,
        )
        pull1_btn.callback = self._on_pull_one
        self.add_item(pull1_btn)

        pull10_btn = discord.ui.Button(
            label=f"Pull 10x ({PULL10_COST:,})",
            style=discord.ButtonStyle.success,
            emoji="🌟",
            row=1,
        )
        pull10_btn.callback = self._on_pull_ten
        self.add_item(pull10_btn)

    async def _on_select(self, interaction: discord.Interaction) -> None:
        if self.busy:
            await interaction.response.defer()
            return
        bid = interaction.data["values"][0]
        game = resolve_game(self.game_id)
        if not game or bid not in get_game_banners(game):
            await interaction.response.send_message("Banner not found.", ephemeral=True)
            return

        with sqlite3.connect(DB_PATH) as conn:
            set_active_banner_id(conn, interaction.user.id, game["id"], bid)
            conn.commit()

        self.stop()
        new_view = BannerView(self.owner_id, self.game_id, active_id=bid)
        new_view.message = interaction.message
        await interaction.response.edit_message(
            embed=build_banner_embed(interaction.user, game, view_banner_id=bid),
            view=new_view,
        )

    async def _do_pull(self, interaction: discord.Interaction, count: int) -> None:
        if self.busy:
            await interaction.response.defer()
            return
        game = resolve_game(self.game_id)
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
                    await interaction.message.edit(
                        embed=build_banner_embed(interaction.user, game, view_banner_id=self.active_id),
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
    bid = None
    if query:
        q_clean = query.strip()
        if q_clean.lower() in GAMES:
            game = resolve_game(q_clean.lower())
        else:
            if not game:
                await ctx.send(f"Unknown game `{DEFAULT_GAME}`.")
                return
            if not get_game_banners(game):
                await ctx.send(f"No `banners` configuration found for **{game['name']}**.")
                return
            bid, _ = resolve_banner(game, q_clean)
            if not bid:
                await ctx.send(
                    f"Banner `{q_clean}` not found. Options: "
                    f"`standard`, `stellaron_hunter` (`sh`), `herta_space_station` (`hss`)."
                )
                return

    if not game:
        await ctx.send(f"Unknown game `{DEFAULT_GAME}`.")
        return
    if not get_game_banners(game):
        await ctx.send(f"No `banners` configuration found for **{game['name']}**.")
        return

    with sqlite3.connect(DB_PATH) as conn:
        if bid:
            set_active_banner_id(conn, ctx.author.id, game["id"], bid)
        else:
            bid = get_active_banner_id(conn, ctx.author.id, game)
        conn.commit()

    view = BannerView(ctx.author.id, game["id"], active_id=bid)
    view.message = await ctx.send(
        content=f"{ICONS['target']} **Banner — {game['name']}**",
        embed=build_banner_embed(ctx.author, game, view_banner_id=bid),
        view=view,
    )

# ---------- Pull Commands ----------
@bot.command(name="pull", aliases=["warp"])
async def pull(ctx, game_id: str = DEFAULT_GAME):
    game = resolve_game(game_id)
    if not game:
        await ctx.send(f"Unknown game `{game_id}`.")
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
async def pull10(ctx, game_id: str = DEFAULT_GAME):
    game = resolve_game(game_id)
    if not game:
        await ctx.send(f"Unknown game `{game_id}`.")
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
            await ctx.send(
                f"**{char['name']}** hit the cap at **`Lv.{cur_lv}/{cap}`** (`A{asc}`).\n"
                f"Ascend first with `{PREFIX}ascend {char['name']}` → cap **`{next_cap}`** "
                f"(cost: {ICONS['shard']} **`{s_cost}`** + {ICONS['jade']} **`{j_cost:,}`**)."
            )
            return

        shard_bal = get_total_shards(conn, ctx.author.id, game["id"])
        sim_lv = cur_lv
        total_cost = 0
        steps = 0
        max_steps = (cap - cur_lv) if amount == "max" else min(int(amount), cap - cur_lv)

        while steps < max_steps:
            step_cost = shard_cost_for_next_level(sim_lv)
            if total_cost + step_cost > shard_bal:
                break
            total_cost += step_cost
            sim_lv += 1
            steps += 1

        if steps == 0:
            need = shard_cost_for_next_level(cur_lv)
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
    if (char.get("icon") or char.get("image") or "").startswith("http"):
        embed.set_thumbnail(url=char.get("icon") or char["image"])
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
    if (char.get("icon") or char.get("image") or "").startswith("http"):
        embed.set_thumbnail(url=char.get("icon") or char["image"])
    await ctx.send(embed=embed)

# ---------- Roster / Inventory & View ----------
@bot.command(name="roster", aliases=["inventory", "inv", "box"])
async def roster(ctx, *args):
    game_id = DEFAULT_GAME
    page = 1
    show_missing = False

    for arg in args:
        a = arg.lower()
        if a in GAMES:
            game_id = a
        elif a in ("missing", "unowned"):
            show_missing = True
        elif a.isdigit():
            page = max(1, int(arg))
        else:
            await ctx.send(
                f"Unknown option `{arg}`. Try `{PREFIX}roster`, `{PREFIX}roster 2`, "
                f"`{PREFIX}roster missing`, or `{PREFIX}view <name>`."
            )
            return

    game = resolve_game(game_id)
    if not game:
        await ctx.send(f"Unknown game `{game_id}`.")
        return

    embed, cur_page, total_pages = build_roster_embed(
        ctx.author, game, page=page, show_missing=show_missing
    )
    if embed is None:
        with sqlite3.connect(DB_PATH) as conn:
            jades = get_jades(conn, ctx.author.id, game["id"])
            conn.commit()
        await ctx.send(
            f"Your **{game['name']}** roster is empty. Pull with `{PREFIX}pull` or `{PREFIX}pull10` "
            f"(you have {ICONS['jade']} **`{jades:,}`** Jades)!"
        )
        return

    view = RosterView(ctx.author.id, game["id"], cur_page, total_pages, show_missing=show_missing)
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
                owned_text = f"Owned: Lv.{lvl} E{min(copies - 1, MAX_EIDOLON)} ({copies}x) • {next_info}"
            else:
                owned_text = "Not owned yet"

            embed, file_obj = build_character_embed(
                c,
                game,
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
    target_bid = None

    if query:
        q_clean = query.strip()
        maybe_game = resolve_game(q_clean.lower())
        if maybe_game:
            game = maybe_game
        else:
            if not game or not get_game_banners(game):
                await ctx.send(f"Unknown game `{q_clean}`.")
                return
            target_bid, _ = resolve_banner(game, q_clean)
            if not target_bid:
                await ctx.send(f"Unknown game or banner `{q_clean}`.")
                return

    if not game:
        await ctx.send(f"Unknown game `{DEFAULT_GAME}`.")
        return

    banners = get_game_banners(game)
    banner_line = ""
    other_lines = []

    with sqlite3.connect(DB_PATH) as conn:
        if banners:
            bid = target_bid or get_active_banner_id(conn, ctx.author.id, game)
            if bid not in banners:
                bid = next(iter(banners))
            pity_group = banners[bid].get("pity_group", bid)
            pity_5, pity_4, guaranteed_5 = get_banner_pity(conn, ctx.author.id, game["id"], pity_group)
            label = "Banner" if target_bid else "Active Banner"
            banner_line = f"{ICONS['target']} **{label}:** `{banners[bid]['name']}` (`{pity_group}`)\n"

            groups: dict[str, list[str]] = {}
            for b_id, b_cfg in banners.items():
                pg = b_cfg.get("pity_group", b_id)
                if pg == pity_group:
                    continue
                groups.setdefault(pg, []).append(b_cfg["name"])

            for pg, names in groups.items():
                p5, p4, g5 = get_banner_pity(conn, ctx.author.id, game["id"], pg)
                guar_text = "Yes" if g5 else "50/50"
                other_lines.append(
                    f"**{', '.join(names)}** (`{pg}`) — "
                    f"5★ `{p5}/{game['pity']['hard_5']}` | "
                    f"4★ `{p4}/{game['pity']['hard_4']}` | "
                    f"Guar `{guar_text}`"
                )
        else:
            pity_5, pity_4, guaranteed_5 = get_pity(conn, ctx.author.id, game["id"])

        jades = get_jades(conn, ctx.author.id, game["id"])
        conn.commit()

    embed = discord.Embed(
        title=f"{ICONS['target']} {ctx.author.display_name}'s Pity — {game['name']}",
        description=(
            f"{banner_line}"
            f"{ICONS['star']} **5★ Pity:** `{pity_5}/{game['pity']['hard_5']}` (soft pity {game['pity']['soft_5']})\n"
            f"{ICONS['shard']} **4★ Pity:** `{pity_4}/{game['pity']['hard_4']}`\n"
            f"{ICONS['target']} **Guaranteed Featured:** `{'Yes' if guaranteed_5 else 'No (50/50)'}`\n"
            f"{ICONS['jade']} **Stellar Jades:** `{jades:,}` ({ICONS['ticket']} `{jades // PULL_COST}` pulls)"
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
async def team(ctx, game_id: str = DEFAULT_GAME):
    game = resolve_game(game_id)
    if not game:
        await ctx.send(f"Unknown game `{game_id}`.")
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
                f"**Slot {slot}{tag}:** {el_icon(c['element'])} **{c['name']}** (`Lv.{lvl} E{eid} A{asc}`)\n"
                f"└ {ICONS['skill']} **{skill_name}** | {ICONS['ult']} **{ult_name}**"
            )
        else:
            lines.append(f"**Slot {slot}:** *(empty)*")

    embed = discord.Embed(
        title=f"{ICONS['team']} {ctx.author.display_name}'s {game['name']} Team",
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


# ---------- Auto-Battle Floors ----------
@bot.command(name="map", aliases=["maps", "world", "worlds"])
async def show_map(ctx, *, query: str | None = None):
    game = resolve_game(DEFAULT_GAME)
    if not game:
        await ctx.send(f"Unknown game `{DEFAULT_GAME}`.")
        return

    if query:
        q_clean = query.strip()
        if q_clean.lower() in GAMES:
            game = resolve_game(q_clean)
        else:
            map_data = find_map(q_clean)
            if not map_data:
                await ctx.send(f"Map `{q_clean}` not found. Check the list with `{PREFIX}map`.")
                return
            with sqlite3.connect(DB_PATH) as conn:
                cleared = get_cleared_floors(conn, ctx.author.id, game["id"])
            unlocked, reason = check_map_unlocked(map_data["id"], cleared)
            if not unlocked:
                await ctx.send(f"{ICONS['lock']} {reason} Check `{PREFIX}map`.")
                return
            start_page = get_default_floor_page(get_floors_for_map(map_data["id"]), cleared)
            view = MapView(
                ctx.author.id,
                game["id"],
                selected_map_id=map_data["id"],
                page=start_page,
            )
            view.message = await ctx.send(
                embed=build_map_floors_embed(ctx.author, game, map_data, page=start_page),
                view=view,
            )
            return

    view = MapView(ctx.author.id, game["id"])
    view.message = await ctx.send(embed=build_map_list_embed(ctx.author, game), view=view)


@bot.command(name="floors")
async def list_floors(ctx, *, query: str | None = None):
    await show_map(ctx, query=query)


@bot.command(name="floor")
async def run_floor(ctx, floor_num: int, game_id: str = DEFAULT_GAME):
    await start_floor_battle(ctx.channel, ctx.author, floor_num, game_id)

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
    embed.set_footer(text=f"Select an element below or try: {PREFIX}elements <element>")
    return embed


def build_element_detail_embed(game: dict, element: str) -> discord.Embed:
    chars = _element_chars(game, element)
    strong_list = ELEMENT_STRONG_VS.get(element, [])
    weak_list = ELEMENT_WEAK_VS.get(element, [])

    embed = discord.Embed(
        title=f"{el_icon(element)} {element} — Element Matchups",
        description=(
            f"Summary for {el_icon(element)} **{element}** characters "
            f"and elemental effectiveness."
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

@bot.command(name="testbattle", aliases=["sim"])
async def test_battle(ctx, mode: str = "team"):
    """In-memory dummies to preview the 12 abilities immediately."""
    await start_test_battle(ctx.channel, ctx.author, mode)


# ---------- Admin Commands ----------
def is_bot_admin():
    async def predicate(ctx: commands.Context) -> bool:
        if await ctx.bot.is_owner(ctx.author):
            return True
        if ctx.guild and isinstance(ctx.author, discord.Member):
            if ctx.author.guild_permissions.administrator:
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
            f"`{PREFIX}admin resetquest @user [daily|weekly]` — Reset specific quest cooldowns\n"
            f"`{PREFIX}admin resetraid @user` — Reset raid cooldowns & refill entries (5/5)\n"
            f"`{PREFIX}admin resettower [game]` — Force-roll Tower rotation to a new season\n"
            f"`{PREFIX}admin wipe @user` — Delete all player data"
        ),
        color=0xE74C3C,
    )
    embed.set_footer(text="Bot Owner or Server Administrator only")
    await ctx.send(embed=embed)


@admin_group.error
async def admin_group_error(ctx, error):
    if isinstance(error, commands.CheckFailure):
        await ctx.send("This command is only for the **Bot Owner** or server **Administrators**.")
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
        f"to {member.mention} *(now `E{eid}`, total `{total_copies}x` copies)*."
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
        f"{ICONS['cleared']} {ICONS['jade']} **`{sign}{amount:,}`** Stellar Jades for {member.mention} "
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

@admin_group.command(name="resetraid", aliases=["raidcd", "resetentries"])
@is_bot_admin()
async def admin_resetraid(ctx, member: discord.Member):
    now = time.time()
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO raid_entries (user_id, entries, last_regen_ts) VALUES (?, ?, ?)",
            (member.id, RAID_MAX_ENTRIES, now),
        )
        conn.execute("DELETE FROM raid_spawn_cd WHERE user_id=?", (member.id,))
        conn.execute("DELETE FROM raid_attack_cd WHERE user_id=?", (member.id,))
        conn.execute("UPDATE raid_damage SET last_hit_ts=0 WHERE user_id=?", (member.id,))
        conn.commit()

    await ctx.send(
        f"{ICONS['cleared']} Reset raid cooldowns (spawn & attack) and refilled Raid Entries to "
        f"**`{RAID_MAX_ENTRIES}/{RAID_MAX_ENTRIES}`** for {member.mention}."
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
async def admin_resettower(ctx, game_id: str = DEFAULT_GAME):
    game = resolve_game(game_id)
    if not game:
        await ctx.send(f"Unknown game `{game_id}`.")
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
async def list_towers(ctx, page: int = 1, game_id: str = DEFAULT_GAME):
    game = resolve_game(game_id)
    if not game or not game.get("characters"):
        await ctx.send(f"Game `{game_id}` tidak ditemukan atau belum punya karakter.")
        return
    view = TowersView(ctx.author.id, game["id"], page=page)
    view.message = await ctx.send(embed=view.last_embed, view=view)

@bot.command(name="tower")
async def run_tower(ctx, tower_num: int, difficulty: str | None = None, game_id: str = DEFAULT_GAME):
    if tower_num < 1 or tower_num > TOWER_COUNT:
        await ctx.send(f"Tower harus di antara `1` dan `{TOWER_COUNT}`.")
        return
    game = resolve_game(game_id)
    if not game:
        await ctx.send(f"Unknown game `{game_id}`.")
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


# ---------- Raid Boss System ----------
async def is_raid_admin(client: commands.Bot, user: discord.abc.User) -> bool:
    if await client.is_owner(user):
        return True
    if isinstance(user, discord.Member) and user.guild_permissions.administrator:
        return True
    return False


def build_raid_boss_unit(game: dict, char: dict, tier_key: str, cur_hp: int | None = None) -> tuple[Unit, int]:
    t = RAID_TIERS[tier_key]
    base_hp = int(char["hp"])
    max_hp = max(1, round(base_hp * t["hp_mult"]))
    atk = max(1, round(int(char["atk"]) * t["atk_mult"]))
    defense = max(1, round(int(char["def"]) * t["def_mult"]))
    spd = max(1, round(int(char["spd"]) * t.get("spd_mult", 1.0)))
    ult_id = char.get("ultimate")
    max_en = int(ABILITIES.get(ult_id, {}).get("energy_cost", 100)) if ult_id else 100
    el = normalize_element(char.get("element")) or char["element"]
    unit = Unit(
        uid="raid_boss",
        name=f"[RAID] {char['name']}",
        team="enemy",
        element=el,
        max_hp=max_hp,
        base_atk=atk,
        base_def=defense,
        base_spd=spd,
        skill_id=char.get("skill"),
        ult_id=ult_id,
        max_energy=max_en,
        weaknesses=list(ELEMENT_WEAK_VS.get(el, [])),
    )
    hp_now = max_hp if cur_hp is None else max(0, min(max_hp, cur_hp))
    unit.hp = hp_now
    return unit, max_hp

def sync_raid_entries(
    conn: sqlite3.Connection,
    user_id: int,
    now: float | None = None,
) -> tuple[int, float]:
    """Return (current_entries, next_regen_ts). next_regen_ts == 0.0 when full."""
    if now is None:
        now = time.time()
    row = conn.execute(
        "SELECT entries, last_regen_ts FROM raid_entries WHERE user_id=?",
        (user_id,),
    ).fetchone()
    if row is None:
        conn.execute(
            "INSERT INTO raid_entries (user_id, entries, last_regen_ts) VALUES (?, ?, ?)",
            (user_id, RAID_MAX_ENTRIES, now),
        )
        return RAID_MAX_ENTRIES, 0.0

    entries = int(row[0])
    last_regen_ts = float(row[1] or 0.0)

    if entries >= RAID_MAX_ENTRIES:
        if last_regen_ts != now:
            conn.execute(
                "UPDATE raid_entries SET entries=?, last_regen_ts=? WHERE user_id=?",
                (RAID_MAX_ENTRIES, now, user_id),
            )
        return RAID_MAX_ENTRIES, 0.0

    if last_regen_ts <= 0.0 or last_regen_ts > now:
        last_regen_ts = now
        conn.execute(
            "UPDATE raid_entries SET last_regen_ts=? WHERE user_id=?",
            (last_regen_ts, user_id),
        )
        return max(0, entries), last_regen_ts + RAID_ENTRY_REGEN_SEC

    elapsed = now - last_regen_ts
    gained = int(elapsed // RAID_ENTRY_REGEN_SEC)
    if gained > 0:
        entries = min(RAID_MAX_ENTRIES, entries + gained)
        if entries >= RAID_MAX_ENTRIES:
            last_regen_ts = now
        else:
            last_regen_ts += gained * RAID_ENTRY_REGEN_SEC
        conn.execute(
            "UPDATE raid_entries SET entries=?, last_regen_ts=? WHERE user_id=?",
            (entries, last_regen_ts, user_id),
        )

    if entries >= RAID_MAX_ENTRIES:
        return RAID_MAX_ENTRIES, 0.0
    return max(0, entries), last_regen_ts + RAID_ENTRY_REGEN_SEC


def consume_raid_entry(
    conn: sqlite3.Connection,
    user_id: int,
    now: float | None = None,
) -> tuple[bool, int, float]:
    """Spend 1 raid entry. Returns (success, entries_after, next_regen_ts)."""
    if now is None:
        now = time.time()
    entries, next_ts = sync_raid_entries(conn, user_id, now)
    if entries <= 0:
        return False, 0, next_ts

    was_full = entries >= RAID_MAX_ENTRIES
    new_entries = entries - 1
    if was_full:
        # Timer 3 jam baru mulai jalan saat turun dari 5/5 -> 4/5
        new_regen_ts = now
    else:
        row = conn.execute(
            "SELECT last_regen_ts FROM raid_entries WHERE user_id=?",
            (user_id,),
        ).fetchone()
        new_regen_ts = float(row[0]) if row else now

    conn.execute(
        "UPDATE raid_entries SET entries=?, last_regen_ts=? WHERE user_id=?",
        (new_entries, new_regen_ts, user_id),
    )
    return True, new_entries, new_regen_ts + RAID_ENTRY_REGEN_SEC

def charge_party_raid_entries(
    conn: sqlite3.Connection,
    raid_id: int,
    now: float | None = None,
) -> tuple[bool, list[int]]:
    """Cek semua member di party punya >=1 entry; jika aman, potong 1 per member sekaligus."""
    if now is None:
        now = time.time()
    member_ids = get_raid_member_ids(conn, raid_id)
    shortage = []
    for uid in member_ids:
        entries, _ = sync_raid_entries(conn, uid, now)
        if entries <= 0:
            shortage.append(uid)
    if shortage:
        return False, shortage

    for uid in member_ids:
        consume_raid_entry(conn, uid, now)
    return True, []

def refund_raid_entry(
    conn: sqlite3.Connection,
    user_id: int,
    now: float | None = None,
) -> int:
    """Refund 1 raid entry (capped at RAID_MAX_ENTRIES)."""
    if now is None:
        now = time.time()
    entries, _ = sync_raid_entries(conn, user_id, now)
    new_entries = min(RAID_MAX_ENTRIES, entries + 1)
    if new_entries >= RAID_MAX_ENTRIES:
        conn.execute(
            "UPDATE raid_entries SET entries=?, last_regen_ts=? WHERE user_id=?",
            (RAID_MAX_ENTRIES, now, user_id),
        )
    else:
        conn.execute(
            "UPDATE raid_entries SET entries=? WHERE user_id=?",
            (new_entries, user_id),
        )
    return new_entries


def get_raid_attack_ts(conn: sqlite3.Connection, user_id: int) -> float:
    row = conn.execute(
        "SELECT last_attack_ts FROM raid_attack_cd WHERE user_id=?",
        (user_id,),
    ).fetchone()
    return float(row[0]) if row else 0.0


def set_raid_attack_cd(conn: sqlite3.Connection, user_id: int, ts: float) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO raid_attack_cd (user_id, last_attack_ts) VALUES (?, ?)",
        (user_id, ts),
    )

def get_raid_member_ids(conn: sqlite3.Connection, raid_id: int) -> list[int]:
    rows = conn.execute(
        "SELECT user_id FROM raid_members WHERE raid_id=? ORDER BY joined_at ASC",
        (raid_id,),
    ).fetchall()
    return [r[0] for r in rows]


def expire_raid_if_needed(
    conn: sqlite3.Connection,
    raid_id: int,
    commit: bool = True,
    now: float | None = None,
) -> bool:
    """Set status to 'expired' if the lobby/active timer has passed."""
    if now is None:
        now = time.time()
    row = conn.execute(
        "SELECT status, expires_at FROM raid_bosses WHERE raid_id=?",
        (raid_id,),
    ).fetchone()
    if not row:
        return False
    status, expires_at = row
    if status in ("lobby", "active") and expires_at and now >= expires_at:
        conn.execute(
            "UPDATE raid_bosses SET status='expired' WHERE raid_id=? AND status=?",
            (raid_id, status),
        )
        if commit:
            conn.commit()
        return True
    return False

def expire_all_raids(conn: sqlite3.Connection, now: float | None = None) -> int:
    if now is None:
        now = time.time()
    cur = conn.execute(
        """
        UPDATE raid_bosses
        SET status='expired'
        WHERE status IN ('lobby', 'active')
          AND expires_at IS NOT NULL
          AND expires_at <= ?
        """,
        (now,),
    )
    return cur.rowcount

def get_user_active_raid_id(
    conn: sqlite3.Connection,
    user_id: int,
    now: float | None = None,
) -> int | None:
    """Ambil raid_id aktif/lobby milik atau yang diikuti user (lazy-expire tanpa commit)."""
    if now is None:
        now = time.time()
    rows = conn.execute(
        """
        SELECT rb.raid_id, rb.status, rb.expires_at
        FROM raid_members rm
        JOIN raid_bosses rb ON rb.raid_id = rm.raid_id
        WHERE rm.user_id = ? AND rb.status IN ('lobby', 'active')
        ORDER BY rb.raid_id DESC
        """,
        (user_id,),
    ).fetchall()
    for r_id, status, expires_at in rows:
        if expires_at and now >= expires_at:
            conn.execute(
                "UPDATE raid_bosses SET status='expired' WHERE raid_id=? AND status=?",
                (r_id, status),
            )
            continue
        return r_id
    return None

def get_raid_status(raid_id: int) -> str | None:
    with sqlite3.connect(DB_PATH) as conn:
        expire_raid_if_needed(conn, raid_id)
        row = conn.execute(
            "SELECT status FROM raid_bosses WHERE raid_id=?",
            (raid_id,),
        ).fetchone()
        return row[0] if row else None

ACTIVE_RAID_MESSAGES: dict[int, discord.Message] = {}  # keyed by raid_id
ACTIVE_RAID_ATTACKERS: dict[int, set[int]] = {}  # {raid_id: {user_id, ...}}
LIVE_RAID_VIEWS: "weakref.WeakSet[RaidView]" = weakref.WeakSet()


def get_raid_attackers(raid_id: int) -> set[int]:
    return set(ACTIVE_RAID_ATTACKERS.get(raid_id, ()))


def get_user_attacking_raid_id(user_id: int) -> int | None:
    for r_id, uids in ACTIVE_RAID_ATTACKERS.items():
        if user_id in uids:
            return r_id
    return None


def release_raid_attacker(raid_id: int, user_id: int) -> None:
    uids = ACTIVE_RAID_ATTACKERS.get(raid_id)
    if not uids:
        return
    uids.discard(user_id)
    if not uids:
        ACTIVE_RAID_ATTACKERS.pop(raid_id, None)


async def disable_old_raid_message(raid_id: int, exclude_id: int | None = None) -> None:
    msg = ACTIVE_RAID_MESSAGES.get(raid_id)
    if msg is None or (exclude_id is not None and msg.id == exclude_id):
        return
    ACTIVE_RAID_MESSAGES.pop(raid_id, None)
    await _retire_raid_message(msg)


async def _retire_raid_message(msg: discord.Message) -> None:
    # Stop the old view too. Otherwise every old board of a raid times out at the
    # same moment and edits its message, which hits Discord's rate limit (429).
    for view in list(LIVE_RAID_VIEWS):
        if view.message is not None and view.message.id == msg.id:
            view.stop()
    try:
        await msg.edit(view=None)
    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
        pass


async def remember_raid_message(raid_id: int, msg: discord.Message) -> None:
    # Save the new board before any await, so two attacks at once cannot lose one.
    old = ACTIVE_RAID_MESSAGES.get(raid_id)
    ACTIVE_RAID_MESSAGES[raid_id] = msg
    if old is not None and old.id != msg.id:
        await _retire_raid_message(old)

def _auto_spawn_meta_key(guild_id: int | None) -> str:
    return f"raid_auto_spawn_ts:{guild_id if guild_id is not None else 'global'}"    

def pick_auto_raid_tier() -> str:
    tiers = [t for t in RAID_AUTO_TIER_WEIGHTS if t in RAID_TIERS]
    if not tiers:
        return "easy"
    weights = [RAID_AUTO_TIER_WEIGHTS[t] for t in tiers]
    return random.choices(tiers, weights=weights, k=1)[0]

def maybe_auto_spawn_raid(
    conn: sqlite3.Connection,
    guild_id: int | None,
    channel_id: int | None = None,
    now: float | None = None,
) -> tuple[list[int], float]:
    """
    Spawn beberapa raid otomatis publik sekaligus jika sudah lewat RAID_AUTO_SPAWN_INTERVAL_SEC.
    Return: (list_spawned_raid_ids, next_auto_spawn_ts).
    """
    if now is None:
        now = time.time()
    key = _auto_spawn_meta_key(guild_id)
    row = conn.execute("SELECT value FROM bot_meta WHERE key=?", (key,)).fetchone()
    last_ts = float(row[0]) if (row and row[0]) else 0.0
    if last_ts > now:
        last_ts = now

    if (now - last_ts) < RAID_AUTO_SPAWN_INTERVAL_SEC:
        return [], last_ts + RAID_AUTO_SPAWN_INTERVAL_SEC

    if guild_id is None:
        open_auto = conn.execute(
            """
            SELECT COUNT(*) FROM raid_bosses
            WHERE status='lobby' AND is_auto=1 AND leader_id IS NULL AND guild_id IS NULL
            """
        ).fetchone()[0]
    else:
        open_auto = conn.execute(
            """
            SELECT COUNT(*) FROM raid_bosses
            WHERE status='lobby' AND is_auto=1 AND leader_id IS NULL
            """
        ).fetchone()[0]

    slots_left = max(0, RAID_AUTO_SPAWN_MAX_OPEN - open_auto)
    to_spawn = min(RAID_AUTO_SPAWN_COUNT, slots_left)
    if to_spawn <= 0:
        conn.execute(
            "INSERT OR REPLACE INTO bot_meta (key, value) VALUES (?, ?)",
            (key, str(now)),
        )
        return [], now + RAID_AUTO_SPAWN_INTERVAL_SEC

    game = resolve_game(DEFAULT_GAME)
    chars = game.get("characters", []) if game else []
    if not game or not chars:
        return [], now + RAID_AUTO_SPAWN_INTERVAL_SEC

    # Usahakan karakter boss tidak kembar dalam satu batch spawn
    picked_chars = (
        random.sample(chars, to_spawn)
        if len(chars) >= to_spawn
        else [random.choice(chars) for _ in range(to_spawn)]
    )

    expires_at = now + RAID_LOBBY_DURATION_SEC
    today_str = utc_today_str()
    spawned_ids: list[int] = []

    for char in picked_chars:
        tier_key = pick_auto_raid_tier()
        _, max_hp = build_raid_boss_unit(game, char, tier_key)
        cur = conn.execute(
            """
            INSERT INTO raid_bosses
            (guild_id, channel_id, game, boss_char_id, tier, leader_id, max_hp, cur_hp,
             status, visibility, is_auto, last_attacker_id, spawned_at, expires_at)
            VALUES (?, ?, ?, ?, ?, NULL, ?, ?, 'lobby', 'public', 1, NULL, ?, ?)
            """,
            (
                guild_id, channel_id, game["id"], char["id"], tier_key,
                max_hp, max_hp, today_str, expires_at,
            ),
        )
        spawned_ids.append(cur.lastrowid)

    conn.execute(
        "INSERT OR REPLACE INTO bot_meta (key, value) VALUES (?, ?)",
        (key, str(now)),
    )
    return spawned_ids, now + RAID_AUTO_SPAWN_INTERVAL_SEC

def try_join_raid(
    conn: sqlite3.Connection,
    raid_id: int,
    user_id: int,
    guild_id: int | None,
    now: float | None = None,
) -> tuple[bool, str, dict | None]:
    """Helper atomic join untuk ,raid join dan dropdown ,raid lobbies (tanpa commit)."""
    if now is None:
        now = time.time()
    expire_raid_if_needed(conn, raid_id, commit=False, now=now)
    boss = conn.execute(
        """
        SELECT game, tier, leader_id, status, visibility, is_auto, guild_id, expires_at
        FROM raid_bosses WHERE raid_id=?
        """,
        (raid_id,),
    ).fetchone()
    if not boss:
        return False, f"Raid `#{raid_id}` not found.", None

    game_id, tier_key, leader_id, status, visibility, is_auto, _r_guild_id, expires_at = boss
    if status == "expired":
        return False, f"Raid `#{raid_id}` has expired.", None
    if status == "active":
        return False, f"Raid `#{raid_id}` has already started and can no longer be joined.", None
    if status != "lobby":
        return False, f"Raid `#{raid_id}` has already ended.", None
    if visibility != "public":
        return (
            False,
            f"Raid `#{raid_id}` is **private**. Ask the host for an invite or to run `{PREFIX}raid set public`.",
            None,
        )

    game = resolve_game(game_id)
    if game and not has_started(conn, user_id, game["id"]):
        return False, f"You haven't started playing yet! Run `{PREFIX}start` first.", None

    cur_raid = get_user_active_raid_id(conn, user_id, now)
    if cur_raid == raid_id:
        return False, f"You are already in Raid `#{raid_id}`.", None
    if cur_raid is not None:
        return (
            False,
            f"You are already in Raid `#{cur_raid}`! Run `{PREFIX}raid leave` first before joining another raid.",
            None,
        )

    members = get_raid_member_ids(conn, raid_id)
    max_party = RAID_TIERS.get(tier_key, RAID_TIERS["easy"])["max_party"]
    if len(members) >= max_party:
        return False, f"Raid `#{raid_id}` party is full (`{max_party}/{max_party}`).", None

    entries_now, next_ts = sync_raid_entries(conn, user_id, now)
    if entries_now <= 0:
        return (
            False,
            f"{ICONS['clock']} No Raid Entries left (`0/{RAID_MAX_ENTRIES}`)! Next entry <t:{int(next_ts)}:R>.",
            None,
        )
    entry_note = f"Entries: {entries_now}/{RAID_MAX_ENTRIES} — deducted on start"

    became_host = leader_id is None
    role = "leader" if became_host else "member"
    conn.execute(
        """
        INSERT INTO raid_members (raid_id, user_id, role, joined_at)
        VALUES (?, ?, ?, ?)
        """,
        (raid_id, user_id, role, datetime.now(timezone.utc).isoformat()),
    )
    if became_host:
        if is_auto:
            new_exp = max(float(expires_at or 0.0), now + RAID_LOBBY_DURATION_SEC)
            conn.execute(
                "UPDATE raid_bosses SET leader_id=?, expires_at=? WHERE raid_id=?",
                (user_id, new_exp, raid_id),
            )
        else:
            conn.execute(
                "UPDATE raid_bosses SET leader_id=? WHERE raid_id=?",
                (user_id, raid_id),
            )

    host_tag = " as **Host**" if became_host else ""
    plain_note = f"Joined Raid #{raid_id}{' as Host' if became_host else ''} ({entry_note})"
    chat_msg = f"joined Raid **`#{raid_id}`**{host_tag}! ({ICONS['ticket']} {entry_note})"
    return True, chat_msg, {
        "status": status,
        "became_host": became_host,
        "entries_now": entries_now,
        "plain_note": plain_note,
    }

def grant_raid_char_drop(conn, user_id: int, game_id: str, char: dict) -> str:
    copies = add_character(conn, user_id, game_id, char["id"])
    rarity = int(char.get("rarity", 4))
    stars = f"{rarity}★"
    if copies > MAX_COPIES:
        ov_jades, ov_shards = OVERFLOW_REWARDS.get(rarity, (160, 3))
        if ov_jades > 0:
            add_jades(conn, user_id, game_id, ov_jades)
        if ov_shards > 0:
            add_item(conn, user_id, game_id, SHARD_ITEM, ov_shards)
        return f"{stars} **{char['name']}** *(E{MAX_EIDOLON}+ → +{ov_jades} Jade, +{ov_shards} Shard)*"
    tag = "NEW!" if copies == 1 else f"E{copies - 1}"
    return f"{stars} **{char['name']}** *({tag})*"

def compute_raid_view_timeout(raid_id: int) -> float:
    with sqlite3.connect(DB_PATH) as conn:
        row = conn.execute(
            "SELECT status, expires_at FROM raid_bosses WHERE raid_id=?",
            (raid_id,),
        ).fetchone()
    if row and row[0] in ("lobby", "active") and row[1]:
        rem = (row[1] - time.time()) + 60.0
        return max(60.0, min(14400.0, rem))
    return float(LIVE_VIEW_TIMEOUT)


def build_raid_embed(raid_id: int, note: str | None = None) -> discord.Embed | None:
    with sqlite3.connect(DB_PATH) as conn:
        expire_raid_if_needed(conn, raid_id)
        boss = conn.execute(
            """
            SELECT game, boss_char_id, tier, leader_id, max_hp, cur_hp,
                   status, visibility, is_auto, last_attacker_id, expires_at
            FROM raid_bosses WHERE raid_id=?
            """,
            (raid_id,),
        ).fetchone()
        if not boss:
            return None
        members = conn.execute(
            "SELECT user_id, role FROM raid_members WHERE raid_id=? ORDER BY joined_at ASC",
            (raid_id,),
        ).fetchall()
        contrib = conn.execute(
            """
            SELECT user_id, damage, hits FROM raid_damage
            WHERE raid_id=?
            ORDER BY damage DESC, hits DESC LIMIT 8
            """,
            (raid_id,),
        ).fetchall()
        total_dmg = conn.execute(
            "SELECT COALESCE(SUM(damage), 0) FROM raid_damage WHERE raid_id=? AND damage > 0",
            (raid_id,),
        ).fetchone()[0]

    (
        game_id, char_id, tier_key, leader_id, max_hp, cur_hp,
        status, visibility, is_auto, last_atk, expires_at,
    ) = boss
    game = resolve_game(game_id) or {}
    char = next((c for c in game.get("characters", []) if c["id"] == char_id), None)
    t = RAID_TIERS.get(tier_key, RAID_TIERS["easy"])

    boss_name = char["name"] if char else char_id
    element = (normalize_element(char["element"]) or char["element"]) if char else "Physical"
    bar = make_bar(cur_hp, max_hp, 14)
    pct = (cur_hp / max_hp * 100) if max_hp > 0 else 0.0
    dmg_cap = max(1, round(max_hp * t["dmg_cap_pct"]))

    weaknesses = ELEMENT_WEAK_VS.get(element, [])
    weak_line = (
        f"\nWeakness: {' • '.join(f'{el_icon(w)} **{w}**' for w in weaknesses)}"
        if weaknesses
        else ""
    )

    state_map = {
        "lobby": "LOBBY",
        "active": "ACTIVE",
        "defeated": "DEFEATED",
        "expired": "EXPIRED",
    }
    state_txt = state_map.get(status, status.upper())
    attackers = get_raid_attackers(raid_id)
    is_attacking = status == "active" and bool(attackers)

    vis_txt = f"{ICONS['unlock']} Public" if visibility == "public" else f"{ICONS['lock']} Private"
    if leader_id:
        host_txt = f"<@{leader_id}>"
    elif is_auto:
        host_txt = "*Auto-Spawn (join to become Host)*"
    else:
        host_txt = "*Open (join to become Host)*"

    dur_label = format_duration(t["duration_sec"])
    cd_label = format_duration(RAID_COOLDOWN_SEC)
    timer_line = ""
    if expires_at and status == "lobby":
        timer_line = (
            f"\n{ICONS['clock']} Start Deadline: <t:{int(expires_at)}:R> "
            f"• Battle Time: **{dur_label}** • Attack CD: **{cd_label}**"
        )
    elif expires_at and status == "active":
        timer_line = (
            f"\n{ICONS['clock']} Raid Expires: <t:{int(expires_at)}:R> "
            f"• Attack CD: **{cd_label}**"
        )
    elif status == "expired":
        timer_line = f"\n{ICONS['clock']} **Time's up — Raid expired.**"

    if is_attacking:
        atk_mentions = ", ".join(f"<@{uid}>" for uid in sorted(attackers))
        timer_line += f"\n{ICONS['atk']} **Attacking now:** {atk_mentions}"

    embed = discord.Embed(
        title=f"{ICONS['enemy']} Raid #{raid_id}: {boss_name} [{t['label']} • {state_txt}]",
        description=(
            f"Host: {host_txt} • {vis_txt} • Party: **`{len(members)}/{t['max_party']}`** • "
            f"Cap/Hit: **`{dmg_cap:,}`** DMG (`{int(t['dmg_cap_pct']*100)}%`)\n"
            f"Element: {el_icon(element)} **{element}** • Skill: **{get_ability_name(char.get('skill') if char else None)}** "
            f"| Ult: **{get_ability_name(char.get('ultimate') if char else None)}**"
            f"{weak_line}\n"
            f"HP: `{bar}` **`{cur_hp:,}` / `{max_hp:,}`** (`{pct:.1f}%`){timer_line}"
        ),
        color=t["color"] if status in ("lobby", "active") else 0x95A5A6,
    )

    def _member_label(uid: int, role: str) -> str:
        tags = []
        if uid == leader_id or role == "leader":
            tags.append("Host")
        if is_attacking and uid in attackers:
            tags.append("Attacking...")
        return f"<@{uid}>" + (f" *({' • '.join(tags)})*" if tags else "")

    party_txt = (
        ", ".join(_member_label(uid, role) for uid, role in members)
        or f"*Empty — open in `{PREFIX}raid lobbies`*"
    )
    embed.add_field(name=f"{ICONS['team']} Party Members", value=party_txt[:1024], inline=False)

    contrib_uids = {uid for uid, _, _ in contrib}
    lines = []
    if contrib:
        medals = ("🥇", "🥈", "🥉")
        for rank, (uid, dmg, hits) in enumerate(contrib, 1):
            share = (dmg / total_dmg * 100.0) if total_dmg > 0 else 0.0
            hit_label = "hit" if hits == 1 else "hits"
            prefix = medals[rank - 1] if rank <= 3 else f"`#{rank}`"
            tag = " *(Last Hit)*" if uid == last_atk and status == "defeated" else ""
            if is_attacking and uid in attackers:
                tag += " *(Attacking...)*"
            lines.append(
                f"{prefix} <@{uid}> — **{dmg:,}** DMG (`{share:.1f}%` • `{hits}` {hit_label}){tag}"
            )
    if is_attacking:
        for uid in sorted(attackers):
            if uid not in contrib_uids:
                lines.append(f"{ICONS['atk']} <@{uid}> — *Attacking...*")

    embed.add_field(
        name=f"{ICONS['dmg']} Top Contributors",
        value=("\n".join(lines) or "*No damage dealt yet.*")[:1024],
        inline=False,
    )
    r4_pct = int(round(t.get("random_4_chance", 0.0) * 100))
    boss_pct = int(round(t.get("boss_drop_chance", 0.0) * 100))
    boss_rarity = int(char.get("rarity", 4)) if char else 4
    lh_part = f" • Last-Hit: +{ICONS['jade']} **`{t['last_hit_jades']:,}`**" if t.get("last_hit_jades", 0) > 0 else ""
    reward_line = (
        f"Each Participant (`DMG > 0`):\n"
        f"• {ICONS['jade']} **`+{t['jades']:,}`** Jade • {ICONS['shard']} **`+{t['shards']}`** {SHARD_ITEM} *(100%)*{lh_part}\n"
        f"• Random `4★`: **`{r4_pct}%`** • `{boss_rarity}★` **{boss_name}**: **`{boss_pct}%`**"
    )
    embed.add_field(name=f"{ICONS['gift']} Rewards", value=reward_line, inline=False)

    if note:
        embed.set_footer(text=note.replace("`", "")[:200])
    elif status == "lobby":
        embed.set_footer(
            text=(
                f"Invite: {PREFIX}raid invite @user • Set: {PREFIX}raid set public/private • "
                f"Start: {PREFIX}raid start • Leave: {PREFIX}raid leave"
            )
        )
    elif status == "active":
        embed.set_footer(
            text=(
                f"Attack: {PREFIX}raid attack • Leave: {PREFIX}raid leave"
            )
        )
    else:
        embed.set_footer(text=f"Respawn: {PREFIX}raid spawn <tier> • Browse: {PREFIX}raid lobbies")

    if char and (char.get("image") or "").startswith("http"):
        embed.set_thumbnail(url=char["image"])
    return embed

def _fetch_public_lobbies(
    conn: sqlite3.Connection,
    guild_id: int | None = None,
) -> list[dict]:
    rows = conn.execute(
        """
        SELECT raid_id, game, boss_char_id, tier, leader_id, max_hp, cur_hp,
               status, is_auto, expires_at
        FROM raid_bosses
        WHERE status = 'lobby' AND visibility = 'public'
        ORDER BY CASE WHEN leader_id IS NULL THEN 0 ELSE 1 END, is_auto DESC, raid_id DESC
        """
    ).fetchall()

    result = []
    for r_id, game_id, char_id, tier_key, leader_id, max_hp, cur_hp, status, is_auto, expires_at in rows:
        mem_cnt = conn.execute(
            "SELECT COUNT(*) FROM raid_members WHERE raid_id=?",
            (r_id,),
        ).fetchone()[0]
        game = resolve_game(game_id) or {}
        char = next((c for c in game.get("characters", []) if c["id"] == char_id), None)
        t = RAID_TIERS.get(tier_key, RAID_TIERS["easy"])
        result.append(
            {
                "raid_id": r_id,
                "boss_name": char["name"] if char else char_id,
                "element": char["element"] if char else "Physical",
                "tier_key": tier_key,
                "tier_label": t["label"],
                "max_party": t["max_party"],
                "leader_id": leader_id,
                "max_hp": max_hp,
                "cur_hp": cur_hp,
                "status": status,
                "is_auto": bool(is_auto),
                "expires_at": expires_at,
                "members": mem_cnt,
            }
        )
    return result

def build_raid_lobbies_embed(
    lobbies: list[dict],
    page: int,
    total_pages: int,
    next_auto_ts: float,
    spawned_ids: list[int] | None = None,
) -> discord.Embed:
    spawn_banner = ""
    if spawned_ids:
        fresh_list = [lb for lb in lobbies if lb["raid_id"] in spawned_ids]
        if len(fresh_list) == 1:
            f = fresh_list[0]
            spawn_banner = (
                f"🆕 **Auto-Spawned!** Raid **`#{f['raid_id']}`** — "
                f"{el_icon(f['element'])} **{f['boss_name']}** [{f['tier_label']}]\n\n"
            )
        elif len(fresh_list) > 1:
            items = "\n".join(
                f"• **`#{f['raid_id']}`** {el_icon(f['element'])} **{f['boss_name']}** [{f['tier_label']}]"
                for f in fresh_list
            )
            spawn_banner = f"🆕 **Auto-Spawned ({len(fresh_list)})!**\n{items}\n\n"

    if not lobbies:
        desc = (
            f"{spawn_banner}*No public raid lobbies right now.*\n"
            f"Spawn your own with `{PREFIX}raid spawn <tier> [name]` and open it with `{PREFIX}raid set public`!"
        )
    else:
        chunk = lobbies[(page - 1) * RAID_LOBBIES_PER_PAGE : page * RAID_LOBBIES_PER_PAGE]
        blocks = []
        for lb in chunk:
            pct = (lb["cur_hp"] / lb["max_hp"] * 100.0) if lb["max_hp"] > 0 else 0.0
            if lb["leader_id"]:
                host_txt = f"Host: <@{lb['leader_id']}>"
            elif lb["is_auto"]:
                host_txt = "🤖 Auto-Spawn *(Open)*"
            else:
                host_txt = "🆓 Abandoned *(Open)*"
            st_badge = "LOBBY" if lb["status"] == "lobby" else "ACTIVE"
            exp_txt = f"<t:{int(lb['expires_at'])}:R>" if lb["expires_at"] else "-"
            blocks.append(
                f"**`#{lb['raid_id']}`** {el_icon(lb['element'])} **{lb['boss_name']}** "
                f"[{lb['tier_label']} • `{st_badge}`]\n"
                f"└ {host_txt} • Party: **`{lb['members']}/{lb['max_party']}`** • "
                f"HP: **`{pct:.0f}%`** • Ends: {exp_txt}"
            )
        desc = spawn_banner + "\n\n".join(blocks)

    embed = discord.Embed(
        title=f"{ICONS['unlock']} Public Raid Lobbies ({len(lobbies)})",
        description=desc[:4096],
        color=0x3498DB,
    )
    embed.add_field(
        name=f"{ICONS['clock']} Next Auto-Spawn",
        value=f"<t:{int(next_auto_ts)}:R> *(every {format_duration(RAID_AUTO_SPAWN_INTERVAL_SEC)})*",
        inline=False,
    )
    embed.set_footer(
        text=(
            f"Page {page}/{total_pages} • Select a raid below or use {PREFIX}raid join <id> • "
            f"Spawn yours: {PREFIX}raid spawn <tier>"
        )
    )
    return embed

class RaidLobbiesView(discord.ui.View):
    def __init__(self, guild_id: int | None, channel_id: int | None, page: int = 1):
        super().__init__(timeout=VIEW_TIMEOUT)
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.page = max(1, page)
        self.total_pages = 1
        self.message: discord.Message | None = None
        self.last_embed: discord.Embed | None = None
        self._refresh_state()

    def _refresh_state(self) -> discord.Embed:
        now = time.time()
        with sqlite3.connect(DB_PATH) as conn:
            conn.execute("BEGIN IMMEDIATE")
            expire_all_raids(conn, now)
            spawned_ids, next_auto_ts = maybe_auto_spawn_raid(
                conn, None, None, now
            )
            lobbies = _fetch_public_lobbies(conn)
            conn.commit()

        self.total_pages = max(1, (len(lobbies) + RAID_LOBBIES_PER_PAGE - 1) // RAID_LOBBIES_PER_PAGE)
        self.page = max(1, min(self.page, self.total_pages))
        embed = build_raid_lobbies_embed(
            lobbies, self.page, self.total_pages, next_auto_ts, spawned_ids=spawned_ids
        )
        self.last_embed = embed
        self._sync_items(lobbies)
        return embed

    def _sync_items(self, lobbies: list[dict]) -> None:
        self.clear_items()
        chunk = lobbies[(self.page - 1) * RAID_LOBBIES_PER_PAGE : self.page * RAID_LOBBIES_PER_PAGE]
        if chunk:
            options = []
            for lb in chunk[:25]:
                pct = (lb["cur_hp"] / lb["max_hp"] * 100.0) if lb["max_hp"] > 0 else 0.0
                tag = "Open" if lb["leader_id"] is None else "Hosted"
                emo = "🆓" if lb["leader_id"] is None else ("⚔️" if lb["status"] == "active" else "🎯")
                options.append(
                    discord.SelectOption(
                        label=f"#{lb['raid_id']} • {lb['boss_name']} [{lb['tier_label']}]"[:100],
                        value=str(lb["raid_id"]),
                        description=(
                            f"{lb['status'].upper()} • {tag} • "
                            f"HP {pct:.0f}% • Party {lb['members']}/{lb['max_party']}"
                        )[:100],
                        emoji=emo,
                    )
                )
            select = discord.ui.Select(
                placeholder="Pick a public raid to join...",
                min_values=1,
                max_values=1,
                options=options,
                row=0,
            )
            select.callback = self._on_join_select
            self.add_item(select)

        if self.total_pages > 1:
            prev_btn = discord.ui.Button(
                label="◀",
                style=discord.ButtonStyle.secondary,
                disabled=(self.page <= 1),
                row=1,
            )
            prev_btn.callback = self._on_prev
            self.add_item(prev_btn)

            page_btn = discord.ui.Button(
                label=f"{self.page}/{self.total_pages}",
                style=discord.ButtonStyle.secondary,
                disabled=True,
                row=1,
            )
            self.add_item(page_btn)

            next_btn = discord.ui.Button(
                label="▶",
                style=discord.ButtonStyle.secondary,
                disabled=(self.page >= self.total_pages),
                row=1,
            )
            next_btn.callback = self._on_next
            self.add_item(next_btn)

        refresh_btn = discord.ui.Button(
            label="Refresh",
            style=discord.ButtonStyle.primary,
            emoji="🔄",
            row=1,
        )
        refresh_btn.callback = self._on_refresh
        self.add_item(refresh_btn)

    async def _on_join_select(self, interaction: discord.Interaction) -> None:
        raid_id = int(interaction.data["values"][0])
        g_id = interaction.guild.id if interaction.guild else None
        with sqlite3.connect(DB_PATH) as conn:
            conn.execute("BEGIN IMMEDIATE")
            ok, msg, info = try_join_raid(conn, raid_id, interaction.user.id, g_id)
            if ok:
                conn.commit()
            else:
                conn.rollback()

        if not ok:
            await interaction.response.send_message(msg, ephemeral=True)
            return

        updated_embed = self._refresh_state()
        await interaction.response.edit_message(embed=updated_embed, view=self)

        raid_embed = build_raid_embed(raid_id, note=info["plain_note"])
        if raid_embed:
            raid_view = RaidView(raid_id, status=info["status"])
            sent = await interaction.followup.send(
                content=f"{ICONS['cleared']} {interaction.user.mention} {msg}",
                embed=raid_embed,
                view=raid_view,
                wait=True,
            )
            raid_view.message = sent
            await remember_raid_message(raid_id, sent)

    async def _on_prev(self, interaction: discord.Interaction) -> None:
        self.page = max(1, self.page - 1)
        await interaction.response.edit_message(embed=self._refresh_state(), view=self)

    async def _on_next(self, interaction: discord.Interaction) -> None:
        self.page += 1
        await interaction.response.edit_message(embed=self._refresh_state(), view=self)

    async def _on_refresh(self, interaction: discord.Interaction) -> None:
        await interaction.response.edit_message(embed=self._refresh_state(), view=self)

    async def on_timeout(self) -> None:
        for item in self.children:
            item.disabled = True
        await safe_edit_view(self.message, self)

@tasks.loop(seconds=30)
async def raid_expiry_loop():
    now = time.time()
    expired_list: list[tuple[int, int | None, str, int]] = []
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute(
            """
            SELECT raid_id, channel_id, status FROM raid_bosses
            WHERE status IN ('lobby', 'active')
              AND expires_at IS NOT NULL
              AND expires_at <= ?
            """,
            (now,),
        ).fetchall()
        for r_id, ch_id, prev_status in rows:
            if get_raid_attackers(r_id):
                continue
            cur = conn.execute(
                "UPDATE raid_bosses SET status='expired' WHERE raid_id=? AND status=?",
                (r_id, prev_status),
            )
            if cur.rowcount > 0:
                mem_cnt = conn.execute(
                    "SELECT COUNT(*) FROM raid_members WHERE raid_id=?",
                    (r_id,),
                ).fetchone()[0]
                expired_list.append((r_id, ch_id, prev_status, mem_cnt))

        if RAID_AUTO_SPAWN_IN_LOOP:
            maybe_auto_spawn_raid(conn, None, channel_id=None, now=now)
        conn.commit()

    for r_id, ch_id, prev_status, mem_cnt in expired_list:
        await disable_old_raid_message(r_id)
        # Jangan spam channel jika auto-spawn/abandoned raid expired tanpa pemain
        if mem_cnt == 0 or ch_id is None:
            continue
        channel = bot.get_channel(ch_id)
        if channel is None:
            try:
                channel = await bot.fetch_channel(ch_id)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                continue
        lobby_dur_label = format_duration(RAID_LOBBY_DURATION_SEC)
        reason = (
            f"{lobby_dur_label} start deadline passed — Raid #{r_id} expired."
            if prev_status == "lobby"
            else f"Battle time ran out — Raid #{r_id} expired."
        )
        embed = build_raid_embed(r_id, note=reason)
        if embed:
            try:
                await channel.send(content=f"{ICONS['clock']} **{reason}**", embed=embed)
            except (discord.Forbidden, discord.HTTPException):
                pass

async def execute_raid_attack(
    channel: discord.abc.Messageable,
    user: discord.abc.User,
    raid_id: int | None = None,
    on_accepted=None,
) -> tuple[bool, str]:
    now = time.time()

    if get_user_attacking_raid_id(user.id) is not None:
        return (
            False,
            "Your attack is still in progress! Wait until it finishes or click **Skip** first.",
        )

    with sqlite3.connect(DB_PATH) as conn:
        if raid_id is None:
            raid_id = get_user_active_raid_id(conn, user.id, now)
            if raid_id is None:
                return (
                    False,
                    f"You are not in an active raid. Spawn one with `{PREFIX}raid spawn <tier>` or browse `{PREFIX}raid lobbies`.",
                )

        expire_raid_if_needed(conn, raid_id, now=now)
        boss = conn.execute(
            """
            SELECT game, boss_char_id, tier, max_hp, cur_hp, status
            FROM raid_bosses WHERE raid_id=?
            """,
            (raid_id,),
        ).fetchone()
        if not boss:
            return False, f"Raid `#{raid_id}` no longer exists."
        game_id, char_id, tier_key, max_hp, cur_hp, status = boss
        if status == "lobby":
            return False, f"Raid `#{raid_id}` hasn't started yet! The host must click **Start Raid** or run `{PREFIX}raid start` first."
        if status == "expired":
            return False, f"Time's up — Raid `#{raid_id}` has expired. Browse `{PREFIX}raid lobbies` or respawn with `{PREFIX}raid spawn <tier>`."
        if status != "active" or cur_hp <= 0:
            return False, f"Raid Boss `#{raid_id}` has already been defeated."

        in_party = conn.execute(
            "SELECT 1 FROM raid_members WHERE raid_id=? AND user_id=?",
            (raid_id, user.id),
        ).fetchone()
        if not in_party:
            return False, f"You're not in Raid `#{raid_id}`. Join it via `{PREFIX}raid join {raid_id}` or `{PREFIX}raid lobbies`."

        last_atk_ts = get_raid_attack_ts(conn, user.id)
        atk_rem = RAID_COOLDOWN_SEC - (now - last_atk_ts)
        if atk_rem > 0:
            ready_at = int(last_atk_ts + RAID_COOLDOWN_SEC)
            rem_disp = format_duration(int(atk_rem + 0.999))
            return False, f"Attack cooldown: wait **`{rem_disp}`** more (<t:{ready_at}:R>)."

        game = resolve_game(game_id)
        if not game:
            return False, f"Game `{game_id}` not found."
        char = next((c for c in game.get("characters", []) if c["id"] == char_id), None)
        if not char:
            return False, "Boss character data not found."

        char_map = {c["id"]: c for c in game.get("characters", [])}
        team_rows = get_team_rows(conn, user.id, game["id"])
        inv_map = {
            cid: (copies, max(1, min(MAX_LEVEL, lvl)), asc)
            for cid, copies, lvl, asc in conn.execute(
                "SELECT char_id, copies, COALESCE(level, 1), COALESCE(ascension, 0) FROM inventory WHERE user_id=? AND game=?",
                (user.id, game["id"]),
            ).fetchall()
        }
        existing_dmg_rows = conn.execute(
            "SELECT user_id, damage FROM raid_damage WHERE raid_id=? AND damage > 0",
            (raid_id,),
        ).fetchall()

    selected = [char_map[cid] for _, cid in team_rows if cid in char_map][:4]
    if not selected:
        return False, f"Your team is empty! Set it first with `{PREFIX}team set <1-4> <name>`."

    # Lock sinkron sebelum ada await apa pun supaya tidak bisa double-attack
    ACTIVE_RAID_ATTACKERS.setdefault(raid_id, set()).add(user.id)

    defeated_now = False
    committed = False
    abort_msg: str | None = None
    new_hp = cur_hp
    payout_lines: list[str] = []

    try:
        players = [
            char_to_unit(c, f"p{i}", "player", *inv_map.get(c["id"], (1, 1, 0)))
            for i, c in enumerate(selected, 1)
        ]
        boss_unit, battle_max_hp = build_raid_boss_unit(game, char, tier_key, cur_hp=None)
        result = run_battle(players, [boss_unit], mode="team")

        cur_board = ACTIVE_RAID_MESSAGES.get(raid_id)
        if cur_board is not None:
            atk_embed = build_raid_embed(raid_id)
            if atk_embed:
                try:
                    await cur_board.edit(embed=atk_embed)
                except (discord.NotFound, discord.HTTPException):
                    pass

        final_snap = result.snapshots[-1]
        boss_snap = next((e for e in final_snap.enemies if e.uid == "raid_boss"), None)
        remaining_hp = max(0, boss_snap.hp if boss_snap else 0)
        raw_dmg = max(0, battle_max_hp - remaining_hp)
        if raw_dmg == 0:
            player_total = sum(p.total_dmg_dealt for p in final_snap.players)
            if player_total > 0:
                raw_dmg = min(battle_max_hp, player_total)

        t = RAID_TIERS.get(tier_key, RAID_TIERS["easy"])
        dmg_cap = max(1, round(max_hp * t["dmg_cap_pct"]))
        capped_dmg = min(raw_dmg, dmg_cap)
        was_capped = raw_dmg > dmg_cap
        cap_note = f" (capped from {raw_dmg:,})" if was_capped else ""

        # Preview reward_text untuk ditampilkan di akhir animasi / saat klik Skip (belum commit DB)
        preview_actual_dmg = max(0, min(cur_hp, capped_dmg))
        preview_new_hp = max(0, cur_hp - preview_actual_dmg)
        preview_defeated = preview_actual_dmg > 0 and preview_new_hp == 0

        if preview_defeated:
            r4_pct = int(round(t.get("random_4_chance", 0.0) * 100))
            boss_pct = int(round(t.get("boss_drop_chance", 0.0) * 100))
            boss_rarity = int(char.get("rarity", 4))
            reward_text = (
                f"{ICONS['trophy']} **LAST HIT:** {user.display_name} ({preview_actual_dmg:,} DMG{cap_note})\n"
                f"Each participant (`DMG > 0`): +{t['jades']:,} Jade, +{t['shards']} Shard (100%)\n"
                f"Bonus rolls: `{r4_pct}%` Random 4★ • `{boss_pct}%` {boss_rarity}★ {char['name']}\n"
                f"*(Actual rolled drops are shown on the Raid Clear board)*"
            )
        elif preview_actual_dmg == 0:
            ready_at = int(now + RAID_COOLDOWN_SEC)
            reward_text = (
                f"{ICONS['dmg']} **{user.display_name}** dealt no DMG (Boss HP unchanged) • "
                f"Boss HP: {preview_new_hp:,} / {max_hp:,}\n"
                f"⏳ Cooldown ready <t:{ready_at}:R>"
            )
        else:
            ready_at = int(now + RAID_COOLDOWN_SEC)
            reward_text = (
                f"{ICONS['dmg']} **{user.display_name}** dealt **{preview_actual_dmg:,}** DMG{cap_note} "
                f"(Boss HP: {preview_new_hp:,} / {max_hp:,})\n"
                f"⏳ Cooldown ready <t:{ready_at}:R>"
            )
        if len(get_raid_attackers(raid_id)) > 1:
            reward_text += "\n*(Concurrent attack — final HP & payouts updated on the Raid Board)*"

        if on_accepted is not None:
            await on_accepted()

        # Tunggu sampai animasi selesai atau user klik Skip
        await play_battle_live(
            channel,
            user.id,
            f"Raid #{raid_id} [{t['label']}]: {char['name']} (Cap {dmg_cap:,} DMG)",
            result,
            reward_text=reward_text,
        )

        # Baru simpan damage, HP boss, cooldown, quest, dan reward ke DB
        with sqlite3.connect(DB_PATH) as conn:
            conn.execute("BEGIN IMMEDIATE")
            boss_fresh = conn.execute(
                "SELECT cur_hp, status FROM raid_bosses WHERE raid_id=?",
                (raid_id,),
            ).fetchone()
            if not boss_fresh:
                conn.rollback()
                abort_msg = "The Raid Boss is no longer available."
            elif boss_fresh[1] == "expired":
                conn.commit()
                abort_msg = f"Time's up — Raid `#{raid_id}` has expired."
            elif boss_fresh[1] != "active":
                conn.commit()
                abort_msg = "The Raid Boss was just defeated by another player."
            else:
                actual_dmg = max(0, min(boss_fresh[0], capped_dmg))
                new_hp = max(0, boss_fresh[0] - actual_dmg)

                if actual_dmg > 0:
                    if new_hp == 0:
                        cur = conn.execute(
                            """
                            UPDATE raid_bosses
                            SET cur_hp=0, status='defeated', last_attacker_id=?
                            WHERE raid_id=? AND status='active'
                            """,
                            (user.id, raid_id),
                        )
                        if cur.rowcount == 0:
                            conn.rollback()
                            abort_msg = "The Raid Boss was just defeated or has expired."
                        else:
                            defeated_now = True
                    else:
                        cur = conn.execute(
                            "UPDATE raid_bosses SET cur_hp=? WHERE raid_id=? AND status='active'",
                            (new_hp, raid_id),
                        )
                        if cur.rowcount == 0:
                            conn.rollback()
                            abort_msg = "The Raid Boss was just defeated or has expired."

                if abort_msg is None:
                    conn.execute(
                        """
                        INSERT INTO raid_damage (raid_id, user_id, damage, hits, last_hit_ts)
                        VALUES (?, ?, ?, 1, ?)
                        ON CONFLICT(raid_id, user_id) DO UPDATE SET
                            damage = damage + excluded.damage,
                            hits = hits + 1,
                            last_hit_ts = excluded.last_hit_ts
                        """,
                        (raid_id, user.id, actual_dmg, now),
                    )
                    set_raid_attack_cd(conn, user.id, now)
                    track_quest(conn, user.id, game["id"], "raid_attack", 1)

                    if defeated_now:
                        rows = conn.execute(
                            """
                            SELECT user_id, damage FROM raid_damage
                            WHERE raid_id=? AND damage > 0
                            ORDER BY damage DESC
                            """,
                            (raid_id,),
                        ).fetchall()
                        pool_4 = [c for c in game.get("characters", []) if c.get("rarity") == 4]
                        r4_chance = float(t.get("random_4_chance", 0.0))
                        boss_chance = float(t.get("boss_drop_chance", 0.0))
                        lh_bonus = int(t.get("last_hit_jades", 0))

                        for uid, _ in rows:
                            j_gain = int(t["jades"]) + (lh_bonus if uid == user.id else 0)
                            s_gain = int(t["shards"])
                            track_quest(conn, uid, game["id"], "raid_clear", 1)
                            if j_gain > 0:
                                add_jades(conn, uid, game["id"], j_gain)
                            if s_gain > 0:
                                add_item(conn, uid, game["id"], SHARD_ITEM, s_gain)

                            drops = [
                                f"{ICONS['jade']} `+{j_gain:,}`",
                                f"{ICONS['shard']} `+{s_gain}`",
                            ]
                            if pool_4 and random.random() < r4_chance:
                                picked_4 = random.choice(pool_4)
                                drops.append(grant_raid_char_drop(conn, uid, game["id"], picked_4))
                            if random.random() < boss_chance:
                                drops.append(grant_raid_char_drop(conn, uid, game["id"], char))

                            payout_lines.append(f"<@{uid}>: " + " • ".join(drops))

                    conn.commit()
                    committed = True
    finally:
        release_raid_attacker(raid_id, user.id)

    if abort_msg is not None:
        return False, abort_msg
    if not committed:
        return False, "Attack was interrupted before finishing."

    if defeated_now:
        await disable_old_raid_message(raid_id)
        end_embed = build_raid_embed(
            raid_id,
            note=f"{user.display_name} landed the Last Hit ({actual_dmg:,} DMG)! Raid Boss defeated!",
        )
        if end_embed:
            if payout_lines:
                end_embed.add_field(
                    name=f"{ICONS['trophy']} Payouts & Drops",
                    value=_short_text("\n".join(payout_lines), 1020),
                    inline=False,
                )
            await channel.send(embed=end_embed)
    else:
        cur_status = get_raid_status(raid_id)
        if cur_status == "active":
            board_embed = build_raid_embed(
                raid_id,
                note=f"{user.display_name} dealt {actual_dmg:,} DMG{cap_note} • HP Remaining: {new_hp:,}/{max_hp:,}",
            )
            if board_embed:
                view = RaidView(raid_id, status="active")
                sent = await channel.send(embed=board_embed, view=view)
                view.message = sent
                await remember_raid_message(raid_id, sent)
        elif cur_status == "expired":
            await disable_old_raid_message(raid_id)
            end_embed = build_raid_embed(raid_id, note="Time's up — Raid expired!")
            if end_embed:
                await channel.send(embed=end_embed)

    return True, "OK"

class RaidInviteView(discord.ui.View):
    def __init__(self, raid_id: int, invitee_id: int, timeout: float = 120):
        super().__init__(timeout=timeout)
        self.raid_id = raid_id
        self.invitee_id = invitee_id
        self.message: discord.Message | None = None

    @discord.ui.button(label="Accept", style=discord.ButtonStyle.success, emoji="✅")
    async def accept_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.invitee_id:
            await interaction.response.send_message("This invitation is not for you.", ephemeral=True)
            return

        err_msg: str | None = None
        close_invite = False
        host_tag = ""
        entry_note = ""

        with sqlite3.connect(DB_PATH) as conn:
            conn.execute("BEGIN IMMEDIATE")
            expire_raid_if_needed(conn, self.raid_id, commit=False)
            boss = conn.execute(
                "SELECT game, tier, leader_id, status FROM raid_bosses WHERE raid_id=?",
                (self.raid_id,),
            ).fetchone()
            if not boss:
                conn.rollback()
                err_msg = "The raid no longer exists."
                close_invite = True
            else:
                game_id, tier_key, leader_id, status = boss
                if status == "expired":
                    conn.commit()
                    err_msg = "The raid has expired."
                    close_invite = True
                elif status == "active":
                    conn.commit()
                    err_msg = "This raid has already started and can no longer be joined."
                    close_invite = True
                elif status != "lobby":
                    conn.commit()
                    err_msg = "The raid has already ended."
                    close_invite = True
                else:
                    cur_raid = get_user_active_raid_id(conn, self.invitee_id)
                    if cur_raid == self.raid_id:
                        conn.commit()
                        err_msg = "You are already in this raid party."
                        close_invite = True
                    elif cur_raid is not None:
                        conn.commit()
                        err_msg = f"You are already in Raid `#{cur_raid}`. Run `{PREFIX}raid leave` first."
                    else:
                        max_party = RAID_TIERS.get(tier_key, RAID_TIERS["easy"])["max_party"]
                        cur_members = get_raid_member_ids(conn, self.raid_id)
                        if len(cur_members) >= max_party:
                            conn.commit()
                            err_msg = "The raid party is full."
                        else:
                            game = resolve_game(game_id) or resolve_game(DEFAULT_GAME)
                            if game and not has_started(conn, self.invitee_id, game["id"]):
                                conn.commit()
                                err_msg = f"You haven't started playing yet! Run `{PREFIX}start` first."
                            else:
                                entries_now, next_ts = sync_raid_entries(conn, self.invitee_id)
                                if entries_now <= 0:
                                    conn.commit()
                                    err_msg = (
                                        f"{ICONS['clock']} No Raid Entries left (`0/{RAID_MAX_ENTRIES}`)! "
                                        f"Next entry <t:{int(next_ts)}:R>."
                                    )
                                else:
                                    entry_note = (
                                        f"Entries: **`{entries_now}/{RAID_MAX_ENTRIES}`** — deducted on start"
                                    )
                                    became_host = leader_id is None
                                    role = "leader" if became_host else "member"
                                    conn.execute(
                                        """
                                        INSERT INTO raid_members (raid_id, user_id, role, joined_at)
                                        VALUES (?, ?, ?, ?)
                                        """,
                                        (
                                            self.raid_id,
                                            self.invitee_id,
                                            role,
                                            datetime.now(timezone.utc).isoformat(),
                                        ),
                                    )
                                    if became_host:
                                        conn.execute(
                                            "UPDATE raid_bosses SET leader_id=? WHERE raid_id=?",
                                            (self.invitee_id, self.raid_id),
                                        )
                                        host_tag = " as **Host**"
                                    conn.commit()

        if err_msg:
            if close_invite:
                disable_all_buttons(self)
                self.stop()
                await interaction.response.edit_message(view=self)
                await interaction.followup.send(err_msg, ephemeral=True)
            else:
                await interaction.response.send_message(err_msg, ephemeral=True)
            return

        disable_all_buttons(self)
        self.stop()
        await interaction.response.edit_message(
            content=(
                f"✅ <@{self.invitee_id}> joined Raid **`#{self.raid_id}`**{host_tag}! "
                f"({ICONS['ticket']} {entry_note})"
            ),
            view=self,
        )

    @discord.ui.button(label="Decline", style=discord.ButtonStyle.secondary, emoji="❌")
    async def decline_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.invitee_id:
            await interaction.response.send_message("This invitation is not for you.", ephemeral=True)
            return
        disable_all_buttons(self)
        self.stop()
        await interaction.response.edit_message(
            content=f"❌ <@{self.invitee_id}> declined the invitation to Raid `#{self.raid_id}`.",
            view=self,
        )

    async def on_timeout(self) -> None:
        disable_all_buttons(self)
        await safe_edit_view(self.message, self)

class RaidView(discord.ui.View):
    def __init__(self, raid_id: int, status: str = "lobby", timeout: float | None = None):
        if timeout is None:
            timeout = compute_raid_view_timeout(raid_id)
        super().__init__(timeout=timeout)
        self.raid_id = raid_id
        self.message: discord.Message | None = None
        self.busy_users: set[int] = set()
        LIVE_RAID_VIEWS.add(self)

        if status == "lobby":
            start_btn = discord.ui.Button(label="Start Raid", style=discord.ButtonStyle.success, emoji="▶️")
            start_btn.callback = self._on_start
            self.add_item(start_btn)
        elif status == "active":
            atk_btn = discord.ui.Button(
                label="Attack Team",
                style=discord.ButtonStyle.danger,
                emoji="⚔️",
            )
            atk_btn.callback = self._on_attack
            self.add_item(atk_btn)

        if status in ("lobby", "active"):
            refresh_btn = discord.ui.Button(label="Refresh", style=discord.ButtonStyle.secondary, emoji="🔄")
            refresh_btn.callback = self._on_refresh
            self.add_item(refresh_btn)

    async def _on_start(self, interaction: discord.Interaction):
        with sqlite3.connect(DB_PATH) as conn:
            conn.execute("BEGIN IMMEDIATE")
            expire_raid_if_needed(conn, self.raid_id, commit=False)
            boss = conn.execute(
                "SELECT leader_id, tier, status FROM raid_bosses WHERE raid_id=?",
                (self.raid_id,),
            ).fetchone()
            if not boss:
                conn.rollback()
                await interaction.response.send_message("No raid found.", ephemeral=True)
                return
            leader_id, tier_key, status = boss
            if status == "expired":
                conn.commit()
                embed = build_raid_embed(
                    self.raid_id,
                    note=f"Raid expired after passing {format_duration(RAID_LOBBY_DURATION_SEC)}.",
                )
                self.stop()
                await interaction.response.edit_message(embed=embed, view=None)
                return
            if status != "lobby":
                conn.commit()
                await interaction.response.send_message("The raid has already started or ended.", ephemeral=True)
                return

            if interaction.user.id != leader_id and not await is_raid_admin(interaction.client, interaction.user):
                conn.commit()
                await interaction.response.send_message("Only the **Raid Host** or an Admin can start the raid.", ephemeral=True)
                return

            now = time.time()
            ok_entries, shortage_ids = charge_party_raid_entries(conn, self.raid_id, now)
            if not ok_entries:
                conn.commit()
                mentions = ", ".join(f"<@{uid}>" for uid in shortage_ids)
                await interaction.response.send_message(
                    f"{ICONS['clock']} Cannot start raid — no Raid Entries left (`0/{RAID_MAX_ENTRIES}`) for: {mentions}. "
                    f"Kick them or wait for their entry to regenerate.",
                    ephemeral=True,
                )
                return

            duration = RAID_TIERS.get(tier_key, RAID_TIERS["easy"])["duration_sec"]
            cur = conn.execute(
                "UPDATE raid_bosses SET status='active', expires_at=?, channel_id=? WHERE raid_id=? AND status='lobby'",
                (now + duration, interaction.channel_id, self.raid_id),
            )
            if cur.rowcount == 0:
                conn.rollback()
                await interaction.response.send_message("The raid has already started or ended.", ephemeral=True)
                return
            conn.commit()

        embed = build_raid_embed(self.raid_id, note=f"Raid started by {interaction.user.display_name}!")
        new_view = RaidView(self.raid_id, status="active")
        new_view.message = interaction.message
        self.stop()
        await interaction.response.edit_message(embed=embed, view=new_view)

    async def _on_attack(self, interaction: discord.Interaction):
        uid = interaction.user.id
        if uid in self.busy_users:
            await interaction.response.send_message(
                "Your attack is already being processed, please wait a moment.",
                ephemeral=True,
            )
            return
        if get_user_attacking_raid_id(uid) is not None:
            await interaction.response.send_message(
                "Your attack is still in progress! Wait until it finishes or click **Skip** first.",
                ephemeral=True,
            )
            return

        self.busy_users.add(uid)
        await interaction.response.defer(ephemeral=True)

        async def _on_accepted():
            try:
                await interaction.followup.send(f"{ICONS['atk']} Team attack started!", ephemeral=True)
            except (discord.NotFound, discord.HTTPException):
                pass

        try:
            ok, msg = await execute_raid_attack(
                interaction.channel, interaction.user, raid_id=self.raid_id, on_accepted=_on_accepted
            )
            if not ok:
                await interaction.followup.send(msg, ephemeral=True)
        finally:
            self.busy_users.discard(uid)

    async def _on_refresh(self, interaction: discord.Interaction):
        with sqlite3.connect(DB_PATH) as conn:
            expire_raid_if_needed(conn, self.raid_id)
            row = conn.execute(
                "SELECT status, visibility FROM raid_bosses WHERE raid_id=?",
                (self.raid_id,),
            ).fetchone()
            st = row[0] if row else None
            vis = row[1] if row else None
            if st in ("lobby", "active") and vis == "private":
                in_party = conn.execute(
                    "SELECT 1 FROM raid_members WHERE raid_id=? AND user_id=?",
                    (self.raid_id, interaction.user.id),
                ).fetchone()
                if not in_party:
                    await interaction.response.send_message(
                        f"You're not in this private raid (#{self.raid_id}).", ephemeral=True
                    )
                    return

        embed = build_raid_embed(self.raid_id)
        if not embed or not st:
            await interaction.response.send_message("Raid no longer exists.", ephemeral=True)
            return
        self.stop()
        if st in ("lobby", "active"):
            new_view = RaidView(self.raid_id, status=st)
            new_view.message = interaction.message
            await interaction.response.edit_message(embed=embed, view=new_view)
        else:
            await interaction.response.edit_message(embed=embed, view=None)

    async def on_timeout(self) -> None:
        disable_all_buttons(self)
        await safe_edit_view(self.message, self)

@bot.group(name="raid", invoke_without_command=True)
async def raid_group(ctx):
    with sqlite3.connect(DB_PATH) as conn:
        raid_id = get_user_active_raid_id(conn, ctx.author.id)
        if raid_id is None:
            await ctx.send(
                f"You're not in any active Raid Boss right now.\n"
                f"• Spawn your own: `{PREFIX}raid spawn <easy|medium|hard|impossible> [name]`\n"
                f"• Browse open lobbies: `{PREFIX}raid lobbies`"
            )
            return
        row = conn.execute(
            "SELECT status FROM raid_bosses WHERE raid_id=?",
            (raid_id,),
        ).fetchone()
        status = row[0] if row else None

    embed = build_raid_embed(raid_id)
    if not embed or not status:
        await ctx.send(f"No active raid found. Browse `{PREFIX}raid lobbies`.")
        return
    if status in ("lobby", "active"):
        view = RaidView(raid_id, status=status)
        view.message = await ctx.send(embed=embed, view=view)
        await remember_raid_message(raid_id, view.message)
    else:
        await ctx.send(embed=embed)


@raid_group.command(name="spawn")
async def raid_spawn(ctx, tier: str = "easy", *, char_query: str | None = None):
    is_adm = await is_raid_admin(ctx.bot, ctx.author)
    if RAID_SPAWN_ADMIN_ONLY and not is_adm:
        await ctx.send("Only the **Bot Owner** or an **Administrator** can spawn a Raid Boss.")
        return

    tier_key = tier.lower()
    if tier_key not in RAID_TIERS:
        await ctx.send(f"Tier must be one of: `{'`, `'.join(RAID_TIERS.keys())}`.")
        return

    game = resolve_game(DEFAULT_GAME)
    chars = game.get("characters", []) if game else []
    if not chars:
        await ctx.send("Character roster is empty.")
        return

    guild_id = ctx.guild.id if ctx.guild else None
    now_ts = time.time()

    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("BEGIN IMMEDIATE")
        cur_raid = get_user_active_raid_id(conn, ctx.author.id, now_ts)
        if cur_raid is not None:
            conn.commit()
            await ctx.send(
                f"You already have an active raid (**`#{cur_raid}`**)! "
                f"View it with `{PREFIX}raid` or leave it with `{PREFIX}raid leave` (sends it to `{PREFIX}raid lobbies`)."
            )
            return

        if not is_adm and RAID_SPAWN_COOLDOWN_SEC > 0:
            cd_row = conn.execute(
                "SELECT last_spawn_ts FROM raid_spawn_cd WHERE user_id=?",
                (ctx.author.id,),
            ).fetchone()
            if cd_row and (now_ts - cd_row[0]) < RAID_SPAWN_COOLDOWN_SEC:
                ready_at = int(cd_row[0] + RAID_SPAWN_COOLDOWN_SEC)
                conn.commit()
                await ctx.send(f"Raid spawn on cooldown! You can spawn again <t:{ready_at}:R>.")
                return

        char = find_char(game, char_query) if char_query else random.choice(chars)
        if not char:
            conn.commit()
            await ctx.send(f"Character `{char_query}` not found.")
            return

        entries_now, next_ts = sync_raid_entries(conn, ctx.author.id, now_ts)
        if entries_now <= 0:
            conn.commit()
            await ctx.send(
                f"{ICONS['clock']} No Raid Entries left (`0/{RAID_MAX_ENTRIES}`)! "
                f"Next entry <t:{int(next_ts)}:R>."
            )
            return

        _, max_hp = build_raid_boss_unit(game, char, tier_key)
        expires_at = now_ts + RAID_LOBBY_DURATION_SEC
        cur = conn.execute(
            """
            INSERT INTO raid_bosses
            (guild_id, channel_id, game, boss_char_id, tier, leader_id, max_hp, cur_hp,
             status, visibility, is_auto, last_attacker_id, spawned_at, expires_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'lobby', ?, 0, NULL, ?, ?)
            """,
            (
                guild_id, ctx.channel.id, game["id"], char["id"], tier_key,
                ctx.author.id, max_hp, max_hp, RAID_DEFAULT_VISIBILITY, utc_today_str(), expires_at,
            ),
        )
        raid_id = cur.lastrowid
        conn.execute(
            """
            INSERT INTO raid_members (raid_id, user_id, role, joined_at)
            VALUES (?, ?, 'leader', ?)
            """,
            (raid_id, ctx.author.id, datetime.now(timezone.utc).isoformat()),
        )
        if not is_adm and RAID_SPAWN_COOLDOWN_SEC > 0:
            conn.execute(
                "INSERT OR REPLACE INTO raid_spawn_cd (user_id, last_spawn_ts) VALUES (?, ?)",
                (ctx.author.id, now_ts),
            )
        conn.commit()

    embed = build_raid_embed(
        raid_id,
        note=(
            f"Spawned by {ctx.author.display_name} "
            f"(Entries: {entries_now}/{RAID_MAX_ENTRIES} — deducted on start) • "
            f"Use {PREFIX}raid set public/private"
        ),
    )
    view = RaidView(raid_id, status="lobby")
    view.message = await ctx.send(embed=embed, view=view)
    await remember_raid_message(raid_id, view.message)

@raid_group.command(name="lobbies", aliases=["lobby", "list", "open", "browse"])
async def raid_lobbies(ctx, page: int = 1):
    g_id = ctx.guild.id if ctx.guild else None
    view = RaidLobbiesView(g_id, ctx.channel.id, page=page)
    view.message = await ctx.send(embed=view.last_embed, view=view)

@raid_group.command(name="join", aliases=["enter"])
async def raid_join(ctx, raid_id: int):
    g_id = ctx.guild.id if ctx.guild else None
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("BEGIN IMMEDIATE")
        ok, msg, info = try_join_raid(conn, raid_id, ctx.author.id, g_id)
        if ok:
            conn.commit()
        else:
            conn.rollback()

    if not ok:
        await ctx.send(msg)
        return

    embed = build_raid_embed(raid_id, note=info["plain_note"])
    view = RaidView(raid_id, status=info["status"])
    sent = await ctx.send(content=f"{ICONS['cleared']} {ctx.author.mention} {msg}", embed=embed, view=view)
    view.message = sent
    await remember_raid_message(raid_id, sent)


@raid_group.command(name="set", aliases=["visibility", "vis"])
async def raid_set(ctx, mode: str = ""):
    m = mode.lower().strip()
    if m in ("public", "pub", "open"):
        new_vis = "public"
    elif m in ("private", "priv", "close", "closed"):
        new_vis = "private"
    else:
        await ctx.send(f"Usage: `{PREFIX}raid set public` or `{PREFIX}raid set private`.")
        return

    is_adm = await is_raid_admin(ctx.bot, ctx.author)
    err: str | None = None
    raid_id: int | None = None

    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("BEGIN IMMEDIATE")
        raid_id = get_user_active_raid_id(conn, ctx.author.id)
        if raid_id is None:
            conn.commit()
            err = f"You are not in an active raid. Spawn one with `{PREFIX}raid spawn <tier>`."
        else:
            boss = conn.execute(
                "SELECT leader_id, visibility, status FROM raid_bosses WHERE raid_id=?",
                (raid_id,),
            ).fetchone()
            if not boss:
                conn.commit()
                err = "Raid not found."
            else:
                leader_id, cur_vis, status = boss
                if status == "expired":
                    conn.commit()
                    err = "The raid has expired."
                elif status != "lobby":
                    conn.commit()
                    err = "Lobby visibility can only be changed before the raid starts."
                elif ctx.author.id != leader_id and not is_adm:
                    conn.commit()
                    err = "Only the **Raid Host** or an Admin can change lobby visibility."
                elif cur_vis == new_vis:
                    conn.commit()
                    err = f"Raid **`#{raid_id}`** is already **`{new_vis.upper()}`**."
                else:
                    cur = conn.execute(
                        "UPDATE raid_bosses SET visibility=? WHERE raid_id=? AND status='lobby'",
                        (new_vis, raid_id),
                    )
                    conn.commit()
                    if cur.rowcount == 0:
                        err = "Lobby visibility can only be changed before the raid starts."

    if err:
        await ctx.send(err)
        return

    if new_vis == "public":
        await ctx.send(
            f"{ICONS['unlock']} Raid **`#{raid_id}`** is now **PUBLIC** and visible in `{PREFIX}raid lobbies`."
        )
    else:
        await ctx.send(
            f"{ICONS['lock']} Raid **`#{raid_id}`** is now **PRIVATE** (invite-only via `{PREFIX}raid invite @user`)."
        )


@raid_group.command(name="start")
async def raid_start(ctx):
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("BEGIN IMMEDIATE")
        raid_id = get_user_active_raid_id(conn, ctx.author.id)
        if raid_id is None:
            conn.commit()
            await ctx.send("You are not in an active raid.")
            return
        expire_raid_if_needed(conn, raid_id, commit=False)
        boss = conn.execute(
            "SELECT leader_id, tier, status FROM raid_bosses WHERE raid_id=?",
            (raid_id,),
        ).fetchone()
        if not boss:
            conn.rollback()
            await ctx.send("Raid not found.")
            return
        leader_id, tier_key, status = boss
        if status == "expired":
            conn.commit()
            await ctx.send("The raid has expired after passing the time limit.")
            return
        if status != "lobby":
            conn.commit()
            await ctx.send("The raid has already started or ended.")
            return

        if ctx.author.id != leader_id and not await is_raid_admin(ctx.bot, ctx.author):
            conn.commit()
            await ctx.send("Only the **Raid Host** or an Admin can start the raid.")
            return

        now = time.time()
        ok_entries, shortage_ids = charge_party_raid_entries(conn, raid_id, now)
        if not ok_entries:
            conn.commit()
            mentions = ", ".join(f"<@{uid}>" for uid in shortage_ids)
            await ctx.send(
                f"{ICONS['clock']} Cannot start raid — no Raid Entries left (`0/{RAID_MAX_ENTRIES}`) for: {mentions}. "
                f"Kick them or wait for their entry to regenerate."
            )
            return

        duration = RAID_TIERS.get(tier_key, RAID_TIERS["easy"])["duration_sec"]
        cur = conn.execute(
            "UPDATE raid_bosses SET status='active', expires_at=?, channel_id=? WHERE raid_id=? AND status='lobby'",
            (now + duration, ctx.channel.id, raid_id),
        )
        if cur.rowcount == 0:
            conn.rollback()
            await ctx.send("The raid has already started or ended.")
            return
        conn.commit()

    embed = build_raid_embed(raid_id, note=f"Raid started by {ctx.author.display_name}!")
    view = RaidView(raid_id, status="active")
    view.message = await ctx.send(embed=embed, view=view)
    await remember_raid_message(raid_id, view.message)

@raid_group.command(name="attack", aliases=["atk", "hit"])
async def raid_attack_cmd(ctx):
    ok, msg = await execute_raid_attack(ctx.channel, ctx.author)
    if not ok:
        await ctx.send(msg)

@raid_group.command(name="invite")
async def raid_invite(ctx, member: discord.Member):
    if member.bot:
        await ctx.send("Cannot invite bots.")
        return
    with sqlite3.connect(DB_PATH) as conn:
        raid_id = get_user_active_raid_id(conn, ctx.author.id)
        if raid_id is None:
            await ctx.send("You are not in an active raid.")
            return
        expire_raid_if_needed(conn, raid_id)
        boss = conn.execute(
            "SELECT leader_id, tier, status FROM raid_bosses WHERE raid_id=?",
            (raid_id,),
        ).fetchone()
        if not boss:
            await ctx.send("Raid not found.")
            return
        leader_id, tier_key, status = boss
        if status == "expired":
            await ctx.send("The raid has expired.")
            return
        if status == "active":
            await ctx.send("Cannot invite players — this raid has already started.")
            return
        if status != "lobby":
            await ctx.send("The raid has already ended.")
            return
        if ctx.author.id != leader_id and not await is_raid_admin(ctx.bot, ctx.author):
            await ctx.send("Only the **Raid Host** or an Admin can invite players.")
            return
        members = get_raid_member_ids(conn, raid_id)
        if member.id in members:
            await ctx.send(f"{member.mention} is already in your raid party.")
            return
        max_party = RAID_TIERS.get(tier_key, RAID_TIERS["easy"])["max_party"]
        if len(members) >= max_party:
            await ctx.send(f"The raid party is full (`{max_party}/{max_party}`).")
            return

        target_raid = get_user_active_raid_id(conn, member.id)
        if target_raid is not None:
            await ctx.send(
                f"{member.mention} is already in another raid (`#{target_raid}`). "
                f"They need to `{PREFIX}raid leave` first."
            )
            return

        inv_entries, inv_next_ts = sync_raid_entries(conn, member.id)
        conn.commit()
        if inv_entries <= 0:
            await ctx.send(
                f"{member.mention} has no Raid Entries left (`0/{RAID_MAX_ENTRIES}`). "
                f"Next entry <t:{int(inv_next_ts)}:R>."
            )
            return

    view = RaidInviteView(raid_id, member.id)
    view.message = await ctx.send(
        f"{member.mention} has been invited to join **Raid `#{raid_id}`** by {ctx.author.mention}!",
        view=view,
    )


@raid_group.command(name="kick")
async def raid_kick(ctx, member: discord.Member):
    is_adm = await is_raid_admin(ctx.bot, ctx.author)
    err_msg: str | None = None
    raid_id: int | None = None

    with connect_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        raid_id = get_user_active_raid_id(conn, ctx.author.id)
        if raid_id is None:
            conn.commit()
            err_msg = "You are not in an active raid."
        else:
            expire_raid_if_needed(conn, raid_id, commit=False)
            boss = conn.execute(
                "SELECT leader_id, status FROM raid_bosses WHERE raid_id=?",
                (raid_id,),
            ).fetchone()
            if not boss:
                conn.commit()
                err_msg = "Raid not found."
            else:
                leader_id, status = boss
                if status == "expired":
                    conn.commit()
                    err_msg = "The raid has expired."
                elif status == "active":
                    conn.commit()
                    err_msg = "Cannot kick members after the raid has started."
                elif status != "lobby":
                    conn.commit()
                    err_msg = "The raid has already ended."
                elif ctx.author.id != leader_id and not is_adm:
                    conn.commit()
                    err_msg = "Only the **Raid Host** or an Admin can kick members."
                elif member.id == leader_id:
                    conn.commit()
                    err_msg = f"The host cannot be kicked. Use `{PREFIX}raid leave`."
                else:
                    cur = conn.execute(
                        "DELETE FROM raid_members WHERE raid_id=? AND user_id=?",
                        (raid_id, member.id),
                    )
                    if cur.rowcount == 0:
                        conn.commit()
                        err_msg = f"{member.mention} is not in Raid `#{raid_id}`."
                    else:
                        conn.execute(
                            "DELETE FROM raid_damage WHERE raid_id=? AND user_id=?",
                            (raid_id, member.id),
                        )
                        conn.commit()

    if err_msg:
        await ctx.send(err_msg)
        return
    await ctx.send(f"{ICONS['cleared']} {member.mention} has been removed from Raid `#{raid_id}`.")


@raid_group.command(name="leave")
async def raid_leave(ctx):
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("BEGIN IMMEDIATE")
        raid_id = get_user_active_raid_id(conn, ctx.author.id)
        if raid_id is None:
            conn.commit()
            await ctx.send("You are not in an active raid.")
            return
        expire_raid_if_needed(conn, raid_id, commit=False)
        boss = conn.execute(
            "SELECT leader_id, status, visibility FROM raid_bosses WHERE raid_id=?",
            (raid_id,),
        ).fetchone()
        if get_user_attacking_raid_id(ctx.author.id) is not None:
            conn.commit()
            await ctx.send("Your attack is still in progress! Wait until it finishes or click **Skip** first.")
            return
        if not boss:
            conn.rollback()
            await ctx.send("Raid not found.")
            return
        leader_id, status, visibility = boss
        if status not in ("lobby", "active"):
            conn.commit()
            await ctx.send("This raid has already ended or expired.")
            return

        conn.execute(
            "DELETE FROM raid_members WHERE raid_id=? AND user_id=?",
            (raid_id, ctx.author.id),
        )
        conn.execute(
            "DELETE FROM raid_damage WHERE raid_id=? AND user_id=?",
            (raid_id, ctx.author.id),
        )

        remaining = conn.execute(
            "SELECT user_id FROM raid_members WHERE raid_id=? ORDER BY joined_at ASC",
            (raid_id,),
        ).fetchall()

        new_host_id = None
        became_public = False
        deleted_raid = False

        if not remaining:
            if status == "active":
                # Sudah di-start dan semua member keluar -> hapus permanen supaya tidak nyangkut
                conn.execute("DELETE FROM raid_damage WHERE raid_id=?", (raid_id,))
                conn.execute("DELETE FROM raid_members WHERE raid_id=?", (raid_id,))
                conn.execute("DELETE FROM raid_bosses WHERE raid_id=?", (raid_id,))
                deleted_raid = True
            else:
                # Masih status 'lobby' -> kembalikan ke ,raid lobbies supaya bisa diklaim orang lain
                conn.execute(
                    "UPDATE raid_bosses SET leader_id=NULL, visibility='public' WHERE raid_id=?",
                    (raid_id,),
                )
                became_public = True
        elif ctx.author.id == leader_id:
            new_host_id = remaining[0][0]
            conn.execute(
                "UPDATE raid_members SET role='leader' WHERE raid_id=? AND user_id=?",
                (raid_id, new_host_id),
            )
            conn.execute(
                "UPDATE raid_bosses SET leader_id=? WHERE raid_id=?",
                (new_host_id, raid_id),
            )

        conn.commit()

    await disable_old_raid_message(raid_id)
    if deleted_raid:
        await ctx.send(
            f"{ICONS['cleared']} You left Raid **`#{raid_id}`**. Since it was already started and no members remain, the raid has been removed."
        )
    elif became_public:
        await ctx.send(
            f"You left Raid **`#{raid_id}`**. It is now **PUBLIC** (no host) and listed in `{PREFIX}raid lobbies` for anyone to claim!"
        )
    elif new_host_id is not None:
        vis_note = " (still public)" if visibility == "public" else f" (use `{PREFIX}raid set public` to list it)"
        await ctx.send(
            f"You left Raid **`#{raid_id}`**. Host transferred to <@{new_host_id}>{vis_note}."
        )
    else:
        await ctx.send(f"You left Raid **`#{raid_id}`**.")

def guild_capacity(level: int) -> int:
    return GUILD_BASE_CAPACITY + max(0, int(level) - 1) * GUILD_CAPACITY_PER_LEVEL


def _guild_begin(conn: sqlite3.Connection) -> None:
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")


def _guild_clean_tag(raw: str) -> str:
    return raw.strip().strip("[]").upper()


def _guild_clean_text(raw: str, max_len: int) -> str:
    return re.sub(r"\s+", " ", raw.strip())[:max_len]


def _guild_parse_color(raw: str) -> int | None:
    m = GUILD_HEX_RE.match(raw.strip())
    return int(m.group(1), 16) if m else None


def _guild_add_log(
    conn: sqlite3.Connection, guild_id: int, actor_id: int, action: str, detail: str = ""
) -> None:
    now = int(time.time())
    conn.execute(
        """
        INSERT INTO guild_logs (guild_id, actor_id, action, detail, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (guild_id, actor_id, action, detail[:200], now),
    )
    conn.execute(
        """
        DELETE FROM guild_logs
        WHERE guild_id = ? AND id NOT IN (
            SELECT id FROM guild_logs WHERE guild_id = ? ORDER BY id DESC LIMIT ?
        )
        """,
        (guild_id, guild_id, GUILD_MAX_LOGS),
    )


def _guild_prune_expired_requests(conn: sqlite3.Connection) -> None:
    cutoff = int(time.time()) - GUILD_INVITE_TTL_SEC
    conn.execute("DELETE FROM guild_requests WHERE created_at < ?", (cutoff,))


def _guild_set_cooldown(
    conn: sqlite3.Connection, user_id: int, seconds: int = GUILD_LEAVE_COOLDOWN_SEC
) -> int:
    until = int(time.time()) + seconds
    conn.execute(
        """
        INSERT INTO guild_state (user_id, guild_coins, leave_cooldown_until)
        VALUES (?, 0, ?)
        ON CONFLICT(user_id) DO UPDATE SET leave_cooldown_until = excluded.leave_cooldown_until
        """,
        (user_id, until),
    )
    return until


def _guild_get_cooldown(conn: sqlite3.Connection, user_id: int) -> int:
    row = conn.execute(
        "SELECT leave_cooldown_until FROM guild_state WHERE user_id = ?",
        (user_id,),
    ).fetchone()
    return int(row[0]) if row else 0


def _guild_check_cooldown(conn: sqlite3.Connection, user_id: int, target_label: str = "Kamu") -> None:
    until = _guild_get_cooldown(conn, user_id)
    if until > int(time.time()):
        raise _GuildError(
            f"⏳ {target_label} masih dalam cooldown guild hopping — bisa gabung lagi <t:{until}:R>."
        )


def _guild_get_user_highest_tower(conn: sqlite3.Connection, user_id: int) -> int:
    try:
        row = conn.execute(
            "SELECT COALESCE(MAX(highest_tower), 0) FROM tower_progress WHERE user_id = ? AND game = ?",
            (user_id, DEFAULT_GAME),
        ).fetchone()
        return int(row[0]) if row else 0
    except sqlite3.OperationalError:
        return 0


def _guild_find_by_query(conn: sqlite3.Connection, query: str):
    q = query.strip()
    tag_q = _guild_clean_tag(q)
    row = conn.execute(
        """
        SELECT id, name, tag, leader_id, description, color, join_mode,
               min_tower, level, xp, funds, motd, created_at
        FROM guilds WHERE tag = ? COLLATE NOCASE
        """,
        (tag_q,),
    ).fetchone()
    if row:
        return row
    return conn.execute(
        """
        SELECT id, name, tag, leader_id, description, color, join_mode,
               min_tower, level, xp, funds, motd, created_at
        FROM guilds WHERE name = ? COLLATE NOCASE
        """,
        (q,),
    ).fetchone()


def _guild_get_by_id(conn: sqlite3.Connection, guild_id: int):
    return conn.execute(
        """
        SELECT id, name, tag, leader_id, description, color, join_mode,
               min_tower, level, xp, funds, motd, created_at
        FROM guilds WHERE id = ?
        """,
        (guild_id,),
    ).fetchone()

def get_user_guild_tag(user_id: int) -> str:
    """Kembalikan '[TAG]' atau '' jika belum punya guild."""
    with connect_db() as conn:
        row = conn.execute(
            """
            SELECT g.tag FROM guild_members m
            JOIN guilds g ON g.id = m.guild_id
            WHERE m.user_id = ?
            """,
            (user_id,),
        ).fetchone()
    return f"[{row[0]}]" if row else ""

def cleanup_user_guild_on_wipe(conn: sqlite3.Connection, user_id: int) -> None:
    """Panggil saat admin_wipe agar leader tidak yatim dan tidak meninggalkan guild kosong."""
    row = conn.execute(
        "SELECT guild_id, role FROM guild_members WHERE user_id = ?",
        (user_id,),
    ).fetchone()
    conn.execute("DELETE FROM guild_requests WHERE user_id = ?", (user_id,))
    conn.execute("DELETE FROM guild_state WHERE user_id = ?", (user_id,))
    if not row:
        return
    gid, role = row
    conn.execute("DELETE FROM guild_members WHERE user_id = ?", (user_id,))
    if role == "leader":
        nxt = conn.execute(
            """
            SELECT user_id FROM guild_members
            WHERE guild_id = ?
            ORDER BY CASE role WHEN 'officer' THEN 0 ELSE 1 END, joined_at ASC
            LIMIT 1
            """,
            (gid,),
        ).fetchone()
        if nxt:
            new_leader = nxt[0]
            conn.execute(
                "UPDATE guild_members SET role = 'leader' WHERE user_id = ?",
                (new_leader,),
            )
            conn.execute("UPDATE guilds SET leader_id = ? WHERE id = ?", (new_leader, gid))
            _guild_add_log(conn, gid, 0, "transfer", f"Auto-transfer ke <@{new_leader}> (admin wipe)")
        else:
            _guild_disband_tx(conn, gid)
    else:
        _guild_add_log(conn, gid, 0, "leave", f"<@{user_id}> dihapus (admin wipe)")

def _guild_require_member(conn: sqlite3.Connection, user_id: int, min_role: str = "member"):
    mrow = conn.execute(
        "SELECT guild_id, role, contrib_weekly, contrib_total, last_checkin, joined_at "
        "FROM guild_members WHERE user_id = ?",
        (user_id,),
    ).fetchone()
    if not mrow:
        raise _GuildError(
            f"Kamu belum bergabung ke guild. Cek `{PREFIX}guild list` atau buat baru dengan <TAG> <Nama> ({GUILD_CREATE_COST:,} Jade)`."
        )
    gid, role = mrow[0], mrow[1]
    if GUILD_ROLE_RANK.get(role, 0) < GUILD_ROLE_RANK[min_role]:
        needed = "Leader" if min_role == "leader" else "Officer atau Leader"
        raise _GuildError(f"🚫 Aksi ini hanya bisa dilakukan oleh **{needed}**.")
    grow = _guild_get_by_id(conn, gid)
    if not grow:
        raise _GuildError("Data guild tidak ditemukan. Hubungi admin.")
    return mrow, grow


def _guild_count_members(conn: sqlite3.Connection, guild_id: int) -> int:
    return int(
        conn.execute(
            "SELECT COUNT(*) FROM guild_members WHERE guild_id = ?",
            (guild_id,),
        ).fetchone()[0]
    )


def _guild_disband_tx(conn: sqlite3.Connection, guild_id: int) -> None:
    conn.execute("DELETE FROM guild_members WHERE guild_id = ?", (guild_id,))
    conn.execute("DELETE FROM guild_requests WHERE guild_id = ?", (guild_id,))
    conn.execute("DELETE FROM guild_logs WHERE guild_id = ?", (guild_id,))
    conn.execute("DELETE FROM guilds WHERE id = ?", (guild_id,))

def _build_guild_overview_embed(guild_row, member_count: int, my_role: str | None = None) -> discord.Embed:
    (
        gid, name, tag, leader_id, desc, color, join_mode,
        min_tower, level, xp, funds, motd, created_at,
    ) = guild_row
    cap = guild_capacity(level)
    embed = discord.Embed(
        title=f"[{tag}] {name}",
        description=desc if desc else "*Belum ada deskripsi guild.*",
        color=discord.Color(color if color is not None else GUILD_DEFAULT_COLOR),
    )
    embed.add_field(name="Leader", value=f"<@{leader_id}>", inline=True)
    embed.add_field(name="Members", value=f"**{member_count}/{cap}**", inline=True)
    embed.add_field(
        name="Join Mode",
        value=GUILD_MODE_LABEL.get(join_mode, join_mode),
        inline=True,
    )
    embed.add_field(name="Level / XP", value=f"Lv.**{level}** • `{xp:,}` XP", inline=True)
    embed.add_field(name="Guild Funds", value=f"`{funds:,}`", inline=True)
    req_txt = f"Tower ≥ **{min_tower}**" if min_tower > 0 else "Tanpa syarat"
    embed.add_field(name="Syarat Gabung", value=req_txt, inline=True)

    if motd:
        embed.add_field(name="📌 MOTD", value=motd, inline=False)

    embed.add_field(name="Didirikan", value=f"<t:{created_at}:D>", inline=False)
    footer = f"Guild ID #{gid}"
    if my_role:
        footer = f"Role kamu: {my_role.title()} • {footer}"
    embed.set_footer(text=footer)
    return embed


def _build_guild_members_embed(guild_row, members: list, page: int, total_pages: int) -> discord.Embed:
    _, name, tag, _, _, color, _, _, level, _, _, _, _ = guild_row
    cap = guild_capacity(level)
    lines = []
    start = page * GUILD_PAGE_SIZE
    for idx, (uid, role, joined_at) in enumerate(members[start : start + GUILD_PAGE_SIZE], start=start + 1):
        rlabel = GUILD_ROLE_LABEL.get(role, role)
        lines.append(f"`{idx}.` {rlabel} — <@{uid}> • <t:{joined_at}:d>")
    body = "\n".join(lines) if lines else "*Belum ada member.*"
    embed = discord.Embed(
        title=f"👥 Members — [{tag}] {name} ({len(members)}/{cap})",
        description=body,
        color=discord.Color(color if color is not None else GUILD_DEFAULT_COLOR),
    )
    embed.set_footer(text=f"Halaman {page + 1}/{max(1, total_pages)}")
    return embed


def _build_guild_logs_embed(guild_row, logs: list, page: int, total_pages: int) -> discord.Embed:
    _, name, tag, _, _, color, *_ = guild_row
    lines = []
    start = page * GUILD_PAGE_SIZE
    for actor_id, action, detail, created_at in logs[start : start + GUILD_PAGE_SIZE]:
        label = GUILD_LOG_LABEL.get(action, action)
        actor = f"<@{actor_id}>" if actor_id else "System"
        extra = f" — {detail}" if detail else ""
        lines.append(f"`•` **{label}** ({actor}){extra} • <t:{created_at}:R>")
    body = "\n".join(lines) if lines else "*Belum ada aktivitas tercatat.*"
    embed = discord.Embed(
        title=f"📜 Activity Log — [{tag}] {name}",
        description=body,
        color=discord.Color(color if color is not None else GUILD_DEFAULT_COLOR),
    )
    embed.set_footer(text=f"Halaman {page + 1}/{max(1, total_pages)} • Maks {GUILD_MAX_LOGS} log terbaru")
    return embed


def _fetch_hub_payload(guild_id: int, tab: str, page: int, my_role: str | None):
    with connect_db() as conn:
        grow = _guild_get_by_id(conn, guild_id)
        if not grow:
            return None, 0, 1
        if tab == "overview":
            cnt = _guild_count_members(conn, guild_id)
            return _build_guild_overview_embed(grow, cnt, my_role), 0, 1
        if tab == "members":
            rows = conn.execute(
                """
                SELECT user_id, role, joined_at FROM guild_members
                WHERE guild_id = ?
                ORDER BY CASE role WHEN 'leader' THEN 0 WHEN 'officer' THEN 1 ELSE 2 END,
                         joined_at ASC
                """,
                (guild_id,),
            ).fetchall()
            total_pages = max(1, math.ceil(len(rows) / GUILD_PAGE_SIZE))
            page = max(0, min(page, total_pages - 1))
            return _build_guild_members_embed(grow, rows, page, total_pages), page, total_pages
        rows = conn.execute(
            """
            SELECT actor_id, action, detail, created_at FROM guild_logs
            WHERE guild_id = ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (guild_id, GUILD_MAX_LOGS),
        ).fetchall()
        total_pages = max(1, math.ceil(len(rows) / GUILD_PAGE_SIZE))
        page = max(0, min(page, total_pages - 1))
        return _build_guild_logs_embed(grow, rows, page, total_pages), page, total_pages

class GuildHubView(discord.ui.View):
    def __init__(
        self,
        author_id: int,
        guild_id: int,
        is_member: bool,
        my_role: str | None = None,
        initial_tab: str = "overview",
        initial_page: int = 0,
    ):
        super().__init__(timeout=180)
        self.author_id = author_id
        self.guild_id = guild_id
        self.is_member = is_member
        self.my_role = my_role
        self.tab = initial_tab if (is_member or initial_tab != "logs") else "overview"
        self.page = max(0, initial_page)
        self.total_pages = 1
        self.busy = False
        self.message: discord.Message | None = None

        if not self.is_member:
            self.remove_item(self.btn_logs)
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        self.btn_overview.style = (
            discord.ButtonStyle.primary if self.tab == "overview" else discord.ButtonStyle.secondary
        )
        self.btn_members.style = (
            discord.ButtonStyle.primary if self.tab == "members" else discord.ButtonStyle.secondary
        )
        if self.is_member:
            self.btn_logs.style = (
                discord.ButtonStyle.primary if self.tab == "logs" else discord.ButtonStyle.secondary
            )
        paginate = self.tab in ("members", "logs") and self.total_pages > 1
        self.btn_prev.disabled = not paginate or self.page <= 0
        self.btn_next.disabled = not paginate or self.page >= self.total_pages - 1

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message(
                f"Ini panel guild milik orang lain. Ketik `{PREFIX}guild` untuk punyamu sendiri.",
                ephemeral=True,
            )
            return False
        if self.busy:
            await interaction.response.defer()
            return False
        return True

    async def _render(self, interaction: discord.Interaction, tab: str, page: int) -> None:
        self.busy = True
        try:
            embed, new_page, total_pages = _fetch_hub_payload(self.guild_id, tab, page, self.my_role)
            if embed is None:
                for child in self.children:
                    child.disabled = True
                await interaction.response.edit_message(
                    content="Guild ini sudah dibubarkan.", embed=None, view=self
                )
                return
            self.tab = tab
            self.page = new_page
            self.total_pages = total_pages
            self._sync_buttons()
            await interaction.response.edit_message(embed=embed, view=self)
        finally:
            self.busy = False

    @discord.ui.button(label="Overview", emoji="🏠", style=discord.ButtonStyle.primary, row=0)
    async def btn_overview(self, interaction: discord.Interaction, _: discord.ui.Button):
        await self._render(interaction, "overview", 0)

    @discord.ui.button(label="Members", emoji="👥", style=discord.ButtonStyle.secondary, row=0)
    async def btn_members(self, interaction: discord.Interaction, _: discord.ui.Button):
        await self._render(interaction, "members", 0)

    @discord.ui.button(label="Logs", emoji="📜", style=discord.ButtonStyle.secondary, row=0)
    async def btn_logs(self, interaction: discord.Interaction, _: discord.ui.Button):
        await self._render(interaction, "logs", 0)

    @discord.ui.button(emoji="◀️", style=discord.ButtonStyle.secondary, row=1)
    async def btn_prev(self, interaction: discord.Interaction, _: discord.ui.Button):
        await self._render(interaction, self.tab, self.page - 1)

    @discord.ui.button(emoji="▶️", style=discord.ButtonStyle.secondary, row=1)
    async def btn_next(self, interaction: discord.Interaction, _: discord.ui.Button):
        await self._render(interaction, self.tab, self.page + 1)

    async def on_timeout(self) -> None:
        for child in self.children:
            child.disabled = True
        if self.message:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass


class GuildListView(discord.ui.View):
    def __init__(self, author_id: int, page: int = 0):
        super().__init__(timeout=120)
        self.author_id = author_id
        self.page = max(0, page)
        self.total_pages = 1
        self.busy = False
        self.message: discord.Message | None = None

    @staticmethod
    def build_embed(page: int) -> tuple[discord.Embed, int, int]:
        with connect_db() as conn:
            rows = conn.execute(
                """
                SELECT g.id, g.name, g.tag, g.leader_id, g.join_mode, g.min_tower,
                       g.level, COUNT(m.user_id) AS member_cnt
                FROM guilds g
                LEFT JOIN guild_members m ON m.guild_id = g.id
                GROUP BY g.id
                ORDER BY member_cnt DESC, g.level DESC, g.id ASC
                """
            ).fetchall()
        total_pages = max(1, math.ceil(len(rows) / GUILD_PAGE_SIZE))
        page = max(0, min(page, total_pages - 1))
        start = page * GUILD_PAGE_SIZE
        lines = []
        for idx, (_, name, tag, leader_id, mode, min_tower, level, mcnt) in enumerate(
            rows[start : start + GUILD_PAGE_SIZE], start=start + 1
        ):
            cap = guild_capacity(level)
            mlabel = GUILD_MODE_LABEL.get(mode, mode)
            req = f" • Tower ≥{min_tower}" if min_tower > 0 else ""
            lines.append(
                f"`{idx}.` **[{tag}] {name}** — `{mcnt}/{cap}` • Lv.{level} • *{mlabel}*{req}\n"
                f"  Leader: <@{leader_id}>"
            )
        embed = discord.Embed(
            title="🏰 Daftar Guild",
            description="\n".join(lines) if lines else f"*Belum ada guild. Buat yang pertama dengan `{PREFIX}guild create <TAG> <Nama> ({GUILD_CREATE_COST:,} Jade)`.*",
            color=discord.Color(GUILD_DEFAULT_COLOR),
        )
        embed.set_footer(
            text=f"Halaman {page + 1}/{total_pages} • Total {len(rows)} guild • Pakai {PREFIX}guild join <TAG>"
        )
        return embed, page, total_pages

    def sync_buttons(self) -> None:
        self.btn_prev.disabled = self.total_pages <= 1 or self.page <= 0
        self.btn_next.disabled = self.total_pages <= 1 or self.page >= self.total_pages - 1

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("Hanya pemanggil command yang bisa navigasi.", ephemeral=True)
            return False
        if self.busy:
            await interaction.response.defer()
            return False
        return True

    async def _turn(self, interaction: discord.Interaction, target_page: int) -> None:
        self.busy = True
        try:
            embed, page, total = self.build_embed(target_page)
            self.page, self.total_pages = page, total
            self.sync_buttons()
            await interaction.response.edit_message(embed=embed, view=self)
        finally:
            self.busy = False

    @discord.ui.button(emoji="◀️", style=discord.ButtonStyle.secondary)
    async def btn_prev(self, interaction: discord.Interaction, _: discord.ui.Button):
        await self._turn(interaction, self.page - 1)

    @discord.ui.button(emoji="▶️", style=discord.ButtonStyle.secondary)
    async def btn_next(self, interaction: discord.Interaction, _: discord.ui.Button):
        await self._turn(interaction, self.page + 1)

    async def on_timeout(self) -> None:
        for child in self.children:
            child.disabled = True
        if self.message:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass


class GuildConfirmView(discord.ui.View):
    def __init__(self, author_id: int, on_confirm, confirm_label: str = "Konfirmasi"):
        super().__init__(timeout=60)
        self.author_id = author_id
        self.on_confirm = on_confirm
        self.used = False
        self.message: discord.Message | None = None
        self.btn_confirm.label = confirm_label

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("Hanya pemanggil command yang bisa menekan tombol ini.", ephemeral=True)
            return False
        if self.used:
            await interaction.response.defer()
            return False
        return True

    def _disable_all(self) -> None:
        for child in self.children:
            child.disabled = True

    @discord.ui.button(label="Konfirmasi", style=discord.ButtonStyle.danger)
    async def btn_confirm(self, interaction: discord.Interaction, _: discord.ui.Button):
        self.used = True
        self._disable_all()
        msg = self.on_confirm()
        await interaction.response.edit_message(content=msg, embed=None, view=self)

    @discord.ui.button(label="Batal", style=discord.ButtonStyle.secondary)
    async def btn_cancel(self, interaction: discord.Interaction, _: discord.ui.Button):
        self.used = True
        self._disable_all()
        await interaction.response.edit_message(content="Dibatalkan.", embed=None, view=self)

    async def on_timeout(self) -> None:
        if self.used:
            return
        self.used = True
        self._disable_all()
        if self.message:
            try:
                await self.message.edit(content="Waktu konfirmasi habis — dibatalkan.", view=self)
            except discord.HTTPException:
                pass

async def _open_guild_hub(ctx: commands.Context, query: str | None = None) -> None:
    with connect_db() as conn:
        _guild_prune_expired_requests(conn)
        if query:
            grow = _guild_find_by_query(conn, query)
            if not grow:
                await_msg = f"Guild `{query}` tidak ditemukan. Cek `{PREFIX}guild list`."
                gid, is_member, my_role = None, False, None
            else:
                gid = grow[0]
                mrow = conn.execute(
                    "SELECT role FROM guild_members WHERE user_id = ? AND guild_id = ?",
                    (ctx.author.id, gid),
                ).fetchone()
                is_member = bool(mrow)
                my_role = mrow[0] if mrow else None
                await_msg = None
        else:
            mrow = conn.execute(
                "SELECT guild_id, role FROM guild_members WHERE user_id = ?",
                (ctx.author.id,),
            ).fetchone()
            if not mrow:
                inv_cnt = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM guild_requests WHERE user_id = ? AND kind = 'invite'",
                        (ctx.author.id,),
                    ).fetchone()[0]
                )
                cd = _guild_get_cooldown(conn, ctx.author.id)
                gid, is_member, my_role = None, False, None
                extra = []
                if inv_cnt:
                    extra.append(f"📩 Kamu punya **{inv_cnt}** invite aktif — cek `{PREFIX}guild invites`.")
                if cd > int(time.time()):
                    extra.append(f"⏳ Cooldown guild hopping selesai <t:{cd}:R>.")
                await_msg = (
                    "Kamu belum tergabung dalam guild.\n"
                    f"• Lihat daftar: `{PREFIX}guild list`\n"
                    f"• Gabung: `{PREFIX}guild join <TAG atau Nama>`\n"
                    f"• Buat baru: `{PREFIX}guild create <TAG> <Nama Guild> ({GUILD_CREATE_COST:,} Jade).`"
                    + ("\n" + "\n".join(extra) if extra else "")
                )
            else:
                gid, my_role = mrow
                is_member = True
                await_msg = None

    if gid is None:
        await ctx.send(await_msg)
        return

    embed, page, total_pages = _fetch_hub_payload(gid, "overview", 0, my_role)
    view = GuildHubView(ctx.author.id, gid, is_member=is_member, my_role=my_role)
    view.page, view.total_pages = page, total_pages
    msg = await ctx.send(embed=embed, view=view)
    view.message = msg


@bot.group(name="guild", aliases=["g"], invoke_without_command=True)
async def guild_group(ctx: commands.Context, *, query: str | None = None):
    if ctx.invoked_subcommand is not None:
        return
    await _open_guild_hub(ctx, query=query)


@guild_group.command(name="info")
async def guild_info(ctx: commands.Context, *, query: str):
    await _open_guild_hub(ctx, query=query)


@guild_group.command(name="create")
async def guild_create(ctx: commands.Context, tag: str | None = None, *, name: str | None = None):
    if not tag or not name:
        await ctx.send(
            f"Usage: `{PREFIX}guild create <TAG> <Nama Guild>`\n"
            f"Biaya: {ICONS['jade']} **`{GUILD_CREATE_COST:,}`** Stellar Jades\n"
            f"Contoh: `{PREFIX}guild create AST Astral Knights` *(TAG 2–5 huruf/angka, nama 3–24 karakter)*."
        )
        return

    clean_tag = _guild_clean_tag(tag)
    clean_name = _guild_clean_text(name, GUILD_NAME_MAX + 1)
    if not GUILD_TAG_RE.match(clean_tag):
        await ctx.send(f"TAG harus **{GUILD_TAG_MIN}–{GUILD_TAG_MAX}** huruf/angka tanpa spasi (contoh: `AST`).")
        return
    if not (GUILD_NAME_MIN <= len(clean_name) <= GUILD_NAME_MAX):
        await ctx.send(f"Nama guild harus **{GUILD_NAME_MIN}–{GUILD_NAME_MAX}** karakter.")
        return

    game = resolve_game(DEFAULT_GAME)
    game_id = game["id"] if game else DEFAULT_GAME

    try:
        with connect_db() as conn:
            _guild_begin(conn)
            if conn.execute(
                "SELECT 1 FROM guild_members WHERE user_id = ?", (ctx.author.id,)
            ).fetchone():
                raise _GuildError(f"Kamu sudah berada di sebuah guild. Keluar dulu lewat `{PREFIX}guild leave`.")
            _guild_check_cooldown(conn, ctx.author.id)

            jades = get_jades(conn, ctx.author.id, game_id)
            if jades < GUILD_CREATE_COST:
                raise _GuildError(
                    f"Stellar Jade tidak cukup untuk membuat guild! "
                    f"Butuh {ICONS['jade']} **`{GUILD_CREATE_COST:,}`**, "
                    f"kamu punya {ICONS['jade']} **`{jades:,}`**."
                )

            now = int(time.time())
            try:
                cur = conn.execute(
                    "INSERT INTO guilds (name, tag, leader_id, created_at) VALUES (?, ?, ?, ?)",
                    (clean_name, clean_tag, ctx.author.id, now),
                )
            except sqlite3.IntegrityError:
                raise _GuildError("Nama atau TAG guild tersebut sudah dipakai. Pilih yang lain.")

            rem_jades = add_jades(conn, ctx.author.id, game_id, -GUILD_CREATE_COST)
            gid = cur.lastrowid
            conn.execute(
                "INSERT INTO guild_members (user_id, guild_id, role, joined_at) VALUES (?, ?, 'leader', ?)",
                (ctx.author.id, gid, now),
            )
            conn.execute("DELETE FROM guild_requests WHERE user_id = ?", (ctx.author.id,))
            _guild_add_log(
                conn,
                gid,
                ctx.author.id,
                "create",
                f"[{clean_tag}] {clean_name} (-{GUILD_CREATE_COST:,} Jade)",
            )
    except _GuildError as exc:
        await ctx.send(str(exc))
        return

    await ctx.send(
        f"🏰 Guild **[{clean_tag}] {clean_name}** berhasil dibuat! "
        f"Biaya: {ICONS['jade']} **`-{GUILD_CREATE_COST:,}`** Stellar Jades *(sisa: **`{rem_jades:,}`**)*.\n"
        f"Buka hub dengan `{PREFIX}guild` atau atur info pakai `{PREFIX}guild set`."
    )


@guild_group.command(name="list")
async def guild_list(ctx: commands.Context, page: int = 1):
    embed, cur_page, total_pages = GuildListView.build_embed(max(0, page - 1))
    view = GuildListView(ctx.author.id, page=cur_page)
    view.total_pages = total_pages
    view.sync_buttons()
    msg = await ctx.send(embed=embed, view=view)
    view.message = msg


@guild_group.command(name="logs", aliases=["log"])
async def guild_logs(ctx: commands.Context, page: int = 1):
    try:
        with connect_db() as conn:
            mrow, _ = _guild_require_member(conn, ctx.author.id, "member")
            gid, role = mrow[0], mrow[1]
    except _GuildError as exc:
        await ctx.send(str(exc))
        return

    embed, cur_page, total_pages = _fetch_hub_payload(gid, "logs", max(0, page - 1), role)
    view = GuildHubView(
        ctx.author.id, gid, is_member=True, my_role=role, initial_tab="logs", initial_page=cur_page
    )
    view.total_pages = total_pages
    view._sync_buttons()
    msg = await ctx.send(embed=embed, view=view)
    view.message = msg


@guild_group.command(name="join")
async def guild_join(ctx: commands.Context, *, query: str):
    try:
        with connect_db() as conn:
            _guild_begin(conn)
            _guild_prune_expired_requests(conn)
            if conn.execute(
                "SELECT 1 FROM guild_members WHERE user_id = ?", (ctx.author.id,)
            ).fetchone():
                raise _GuildError("Kamu sudah berada di sebuah guild.")
            _guild_check_cooldown(conn, ctx.author.id)
            grow = _guild_find_by_query(conn, query)
            if not grow:
                raise _GuildError(f"Guild `{query}` tidak ditemukan. Cek `{PREFIX}guild list`.")
            gid, name, tag, _, _, _, join_mode, min_tower, level, *_ = grow

            has_invite = conn.execute(
                "SELECT 1 FROM guild_requests WHERE guild_id = ? AND user_id = ? AND kind = 'invite'",
                (gid, ctx.author.id),
            ).fetchone()

            if min_tower > 0 and not has_invite:
                ht = _guild_get_user_highest_tower(conn, ctx.author.id)
                if ht < min_tower:
                    raise _GuildError(
                        f"Syarat masuk **[{tag}] {name}** adalah lantai Tower ≥ **{min_tower}** (tertinggi kamu: `{ht}`)."
                    )

            cap = guild_capacity(level)
            if _guild_count_members(conn, gid) >= cap:
                raise _GuildError(f"Guild **[{tag}] {name}** sudah penuh (`{cap}/{cap}`).")

            now = int(time.time())
            if join_mode == "open" or has_invite:
                conn.execute(
                    "INSERT INTO guild_members (user_id, guild_id, role, joined_at) VALUES (?, ?, 'member', ?)",
                    (ctx.author.id, gid, now),
                )
                conn.execute("DELETE FROM guild_requests WHERE user_id = ?", (ctx.author.id,))
                action = "accept" if has_invite else "join"
                _guild_add_log(conn, gid, ctx.author.id, action, f"Bergabung ke [{tag}] {name}")
                reply = f"🎉 Kamu resmi bergabung ke **[{tag}] {name}**! Cek `{PREFIX}guild`."
            elif join_mode == "approval":
                conn.execute(
                    "INSERT OR REPLACE INTO guild_requests (guild_id, user_id, kind, created_at) VALUES (?, ?, 'request', ?)",
                    (gid, ctx.author.id, now),
                )
                _guild_add_log(conn, gid, ctx.author.id, "request", "Mengajukan permintaan gabung")
                reply = f"📨 Permintaan gabung ke **[{tag}] {name}** terkirim! Tunggu Officer/Leader menyetujui."
            else:
                raise _GuildError(f"Guild **[{tag}] {name}** berstatus **Invite-only**.")
    except _GuildError as exc:
        await ctx.send(str(exc))
        return

    await ctx.send(reply)


@guild_group.command(name="leave")
async def guild_leave(ctx: commands.Context):
    try:
        with connect_db() as conn:
            mrow, grow = _guild_require_member(conn, ctx.author.id, "member")
            gid, role = mrow[0], mrow[1]
            _, name, tag, *_ = grow
            cnt = _guild_count_members(conn, gid)

            if role == "leader":
                if cnt > 1:
                    raise _GuildError(
                        f"Kamu adalah **Leader**. Transfer kepemimpinan dulu via `{PREFIX}guild transfer @member`, "
                        f"atau bubarkan via `{PREFIX}guild disband`."
                    )
                need_confirm = True
            else:
                _guild_begin(conn)
                conn.execute("DELETE FROM guild_members WHERE user_id = ?", (ctx.author.id,))
                until = _guild_set_cooldown(conn, ctx.author.id)
                _guild_add_log(conn, gid, ctx.author.id, "leave", "Keluar dari guild")
                need_confirm = False
    except _GuildError as exc:
        await ctx.send(str(exc))
        return

    if not need_confirm:
        await ctx.send(
            f"📤 Kamu telah keluar dari **[{tag}] {name}**. "
            f"Cooldown gabung guild baru selesai <t:{until}:R>."
        )
        return

    def _confirm_disband_solo() -> str:
        try:
            with connect_db() as conn:
                _guild_begin(conn)
                m, g = _guild_require_member(conn, ctx.author.id, "leader")
                if _guild_count_members(conn, m[0]) > 1:
                    raise _GuildError("Sudah ada member lain yang masuk — tidak bisa bubar lewat `leave`.")
                _guild_disband_tx(conn, m[0])
                until_ts = _guild_set_cooldown(conn, ctx.author.id)
                return f"💥 Guild **[{g[2]}] {g[1]}** dibubarkan. Cooldown gabung baru <t:{until_ts}:R>."
        except _GuildError as e:
            return str(e)

    view = GuildConfirmView(ctx.author.id, _confirm_disband_solo, confirm_label="Keluar & Bubarkan")
    msg = await ctx.send(
        f"⚠️ Kamu satu-satunya anggota **[{tag}] {name}**. Keluar akan **membubarkan guild secara permanen** dan mengaktifkan cooldown 24 jam.",
        view=view,
    )
    view.message = msg


@guild_group.command(name="invite")
async def guild_invite(ctx: commands.Context, member: discord.Member):
    if member.bot:
        await ctx.send("Tidak bisa mengundang bot ke guild.")
        return
    if member.id == ctx.author.id:
        await ctx.send("Kamu tidak bisa mengundang diri sendiri.")
        return

    try:
        with connect_db() as conn:
            _guild_begin(conn)
            _guild_prune_expired_requests(conn)
            _, grow = _guild_require_member(conn, ctx.author.id, "officer")
            gid, name, tag, _, _, _, _, _, level, *_ = grow
            if conn.execute(
                "SELECT 1 FROM guild_members WHERE user_id = ?", (member.id,)
            ).fetchone():
                raise _GuildError(f"{member.display_name} sudah berada di sebuah guild.")
            _guild_check_cooldown(conn, member.id, target_label=member.display_name)
            cap = guild_capacity(level)
            if _guild_count_members(conn, gid) >= cap:
                raise _GuildError(f"Guild sudah penuh (`{cap}/{cap}`).")
            now = int(time.time())
            conn.execute(
                "INSERT OR REPLACE INTO guild_requests (guild_id, user_id, kind, created_at) VALUES (?, ?, 'invite', ?)",
                (gid, member.id, now),
            )
            _guild_add_log(conn, gid, ctx.author.id, "invite", f"Mengundang <@{member.id}>")
    except _GuildError as exc:
        await ctx.send(str(exc))
        return

    await ctx.send(
        f"📩 {member.mention} diundang ke **[{tag}] {name}**! "
        f"Terima dengan `{PREFIX}guild accept {tag}` (atau `{PREFIX}guild decline {tag}`)."
    )


@guild_group.command(name="invites")
async def guild_invites(ctx: commands.Context):
    with connect_db() as conn:
        _guild_prune_expired_requests(conn)
        rows = conn.execute(
            """
            SELECT g.tag, g.name, r.kind, r.created_at
            FROM guild_requests r
            JOIN guilds g ON g.id = r.guild_id
            WHERE r.user_id = ?
            ORDER BY r.created_at DESC
            """,
            (ctx.author.id,),
        ).fetchall()

    inv_lines = [
        f"• **[{tag}] {name}** — <t:{ts}:R> (`{PREFIX}guild accept {tag}` / `{PREFIX}guild decline {tag}`)"
        for tag, name, kind, ts in rows if kind == "invite"
    ]
    req_lines = [
        f"• **[{tag}] {name}** — <t:{ts}:R> *(menunggu approval)*"
        for tag, name, kind, ts in rows if kind == "request"
    ]
    embed = discord.Embed(
        title="📩 Invite & Request Guild Kamu",
        color=discord.Color(GUILD_DEFAULT_COLOR),
    )
    embed.add_field(
        name="Invite Masuk",
        value="\n".join(inv_lines) if inv_lines else "*Tidak ada invite.*",
        inline=False,
    )
    embed.add_field(
        name="Request Terkirim",
        value="\n".join(req_lines) if req_lines else "*Tidak ada request pending.*",
        inline=False,
    )
    await ctx.send(embed=embed)


@guild_group.command(name="accept")
async def guild_accept(ctx: commands.Context, *, query: str):
    try:
        with connect_db() as conn:
            _guild_begin(conn)
            _guild_prune_expired_requests(conn)
            if conn.execute(
                "SELECT 1 FROM guild_members WHERE user_id = ?", (ctx.author.id,)
            ).fetchone():
                raise _GuildError("Kamu sudah berada di sebuah guild.")
            _guild_check_cooldown(conn, ctx.author.id)
            grow = _guild_find_by_query(conn, query)
            if not grow:
                raise _GuildError(f"Guild `{query}` tidak ditemukan.")
            gid, name, tag, _, _, _, _, _, level, *_ = grow
            inv = conn.execute(
                "SELECT 1 FROM guild_requests WHERE guild_id = ? AND user_id = ? AND kind = 'invite'",
                (gid, ctx.author.id),
            ).fetchone()
            if not inv:
                raise _GuildError(f"Tidak ada invite aktif dari **[{tag}] {name}**.")
            cap = guild_capacity(level)
            if _guild_count_members(conn, gid) >= cap:
                raise _GuildError(f"Guild **[{tag}] {name}** sudah penuh (`{cap}/{cap}`).")
            now = int(time.time())
            conn.execute(
                "INSERT INTO guild_members (user_id, guild_id, role, joined_at) VALUES (?, ?, 'member', ?)",
                (ctx.author.id, gid, now),
            )
            conn.execute("DELETE FROM guild_requests WHERE user_id = ?", (ctx.author.id,))
            _guild_add_log(conn, gid, ctx.author.id, "accept", "Menerima undangan guild")
    except _GuildError as exc:
        await ctx.send(str(exc))
        return

    await ctx.send(f"🎉 Selamat datang di **[{tag}] {name}**! Cek `{PREFIX}guild`.")


@guild_group.command(name="decline")
async def guild_decline(ctx: commands.Context, *, query: str):
    try:
        with connect_db() as conn:
            _guild_begin(conn)
            grow = _guild_find_by_query(conn, query)
            if not grow:
                raise _GuildError(f"Guild `{query}` tidak ditemukan.")
            gid, name, tag = grow[0], grow[1], grow[2]
            cur = conn.execute(
                "DELETE FROM guild_requests WHERE guild_id = ? AND user_id = ? AND kind = 'invite'",
                (gid, ctx.author.id),
            )
            if cur.rowcount == 0:
                raise _GuildError(f"Tidak ada invite dari **[{tag}] {name}**.")
    except _GuildError as exc:
        await ctx.send(str(exc))
        return

    await ctx.send(f"Invite dari **[{tag}] {name}** telah ditolak.")


@guild_group.command(name="requests", aliases=["reqs"])
async def guild_requests(ctx: commands.Context):
    try:
        with connect_db() as conn:
            _guild_prune_expired_requests(conn)
            mrow, grow = _guild_require_member(conn, ctx.author.id, "officer")
            rows = conn.execute(
                """
                SELECT user_id, created_at FROM guild_requests
                WHERE guild_id = ? AND kind = 'request'
                ORDER BY created_at ASC
                """,
                (mrow[0],),
            ).fetchall()
    except _GuildError as exc:
        await ctx.send(str(exc))
        return

    lines = [f"`{i}.` <@{uid}> • <t:{ts}:R>" for i, (uid, ts) in enumerate(rows, start=1)]
    embed = discord.Embed(
        title=f"📨 Permintaan Gabung — [{grow[2]}] {grow[1]}",
        description="\n".join(lines) if lines else "*Tidak ada permintaan gabung pending.*",
        color=discord.Color(grow[5] if grow[5] is not None else GUILD_DEFAULT_COLOR),
    )
    embed.set_footer(text=f"Terima: {PREFIX}guild approve @user • Tolak: {PREFIX}guild reject @user")
    await ctx.send(embed=embed)


@guild_group.command(name="approve")
async def guild_approve(ctx: commands.Context, member: discord.Member):
    try:
        with connect_db() as conn:
            _guild_begin(conn)
            _guild_prune_expired_requests(conn)
            _, grow = _guild_require_member(conn, ctx.author.id, "officer")
            gid, name, tag, _, _, _, _, _, level, *_ = grow
            req = conn.execute(
                "SELECT 1 FROM guild_requests WHERE guild_id = ? AND user_id = ? AND kind = 'request'",
                (gid, member.id),
            ).fetchone()
            if not req:
                raise _GuildError(f"Tidak ada request pending dari {member.display_name}.")
            if conn.execute(
                "SELECT 1 FROM guild_members WHERE user_id = ?", (member.id,)
            ).fetchone():
                conn.execute("DELETE FROM guild_requests WHERE user_id = ?", (member.id,))
                raise _GuildError(f"{member.display_name} sudah tergabung di guild lain.")
            _guild_check_cooldown(conn, member.id, target_label=member.display_name)
            cap = guild_capacity(level)
            if _guild_count_members(conn, gid) >= cap:
                raise _GuildError(f"Guild sudah penuh (`{cap}/{cap}`).")
            now = int(time.time())
            conn.execute(
                "INSERT INTO guild_members (user_id, guild_id, role, joined_at) VALUES (?, ?, 'member', ?)",
                (member.id, gid, now),
            )
            conn.execute("DELETE FROM guild_requests WHERE user_id = ?", (member.id,))
            _guild_add_log(conn, gid, ctx.author.id, "approve", f"Menerima <@{member.id}>")
    except _GuildError as exc:
        await ctx.send(str(exc))
        return

    await ctx.send(f"✅ {member.mention} resmi diterima ke **[{tag}] {name}**!")


@guild_group.command(name="reject")
async def guild_reject(ctx: commands.Context, member: discord.Member):
    try:
        with connect_db() as conn:
            _guild_begin(conn)
            mrow, _ = _guild_require_member(conn, ctx.author.id, "officer")
            gid = mrow[0]
            cur = conn.execute(
                "DELETE FROM guild_requests WHERE guild_id = ? AND user_id = ? AND kind = 'request'",
                (gid, member.id),
            )
            if cur.rowcount == 0:
                raise _GuildError(f"Tidak ada request pending dari {member.display_name}.")
            _guild_add_log(conn, gid, ctx.author.id, "reject", f"Menolak <@{member.id}>")
    except _GuildError as exc:
        await ctx.send(str(exc))
        return

    await ctx.send(f"❌ Request gabung dari **{member.display_name}** ditolak.")


@guild_group.command(name="kick")
async def guild_kick(ctx: commands.Context, member: discord.Member):
    if member.id == ctx.author.id:
        await ctx.send(f"Tidak bisa kick diri sendiri — pakai `{PREFIX}guild leave`.")
        return

    try:
        with connect_db() as conn:
            _guild_begin(conn)
            mrow, grow = _guild_require_member(conn, ctx.author.id, "officer")
            gid, my_role = mrow[0], mrow[1]
            trow = conn.execute(
                "SELECT role FROM guild_members WHERE user_id = ? AND guild_id = ?",
                (member.id, gid),
            ).fetchone()
            if not trow:
                raise _GuildError(f"{member.display_name} bukan member guild ini.")
            if GUILD_ROLE_RANK.get(trow[0], 0) >= GUILD_ROLE_RANK[my_role]:
                raise _GuildError("Kamu tidak bisa kick member dengan role setara atau lebih tinggi.")
            conn.execute("DELETE FROM guild_members WHERE user_id = ?", (member.id,))
            until = _guild_set_cooldown(conn, member.id)
            _guild_add_log(conn, gid, ctx.author.id, "kick", f"Mengeluarkan <@{member.id}>")
    except _GuildError as exc:
        await ctx.send(str(exc))
        return

    await ctx.send(
        f"👢 **{member.display_name}** dikeluarkan dari **[{grow[2]}] {grow[1]}** "
        f"(cooldown gabung ulang <t:{until}:R>)."
    )


@guild_group.command(name="promote")
async def guild_promote(ctx: commands.Context, member: discord.Member):
    try:
        with connect_db() as conn:
            _guild_begin(conn)
            mrow, _ = _guild_require_member(conn, ctx.author.id, "leader")
            gid = mrow[0]
            trow = conn.execute(
                "SELECT role FROM guild_members WHERE user_id = ? AND guild_id = ?",
                (member.id, gid),
            ).fetchone()
            if not trow:
                raise _GuildError(f"{member.display_name} bukan member guild ini.")
            if trow[0] != "member":
                raise _GuildError(
                    f"{member.display_name} sudah menjadi **{trow[0].title()}**. "
                    f"Untuk pindah kepemimpinan pakai `{PREFIX}guild transfer @user`."
                )
            conn.execute(
                "UPDATE guild_members SET role = 'officer' WHERE user_id = ? AND guild_id = ?",
                (member.id, gid),
            )
            _guild_add_log(conn, gid, ctx.author.id, "promote", f"<@{member.id}> → Officer")
    except _GuildError as exc:
        await ctx.send(str(exc))
        return

    await ctx.send(f"⬆️ {member.mention} dipromosikan menjadi **Officer**!")


@guild_group.command(name="demote")
async def guild_demote(ctx: commands.Context, member: discord.Member):
    try:
        with connect_db() as conn:
            _guild_begin(conn)
            mrow, _ = _guild_require_member(conn, ctx.author.id, "leader")
            gid = mrow[0]
            trow = conn.execute(
                "SELECT role FROM guild_members WHERE user_id = ? AND guild_id = ?",
                (member.id, gid),
            ).fetchone()
            if not trow:
                raise _GuildError(f"{member.display_name} bukan member guild ini.")
            if trow[0] != "officer":
                raise _GuildError(f"{member.display_name} bukan seorang Officer.")
            conn.execute(
                "UPDATE guild_members SET role = 'member' WHERE user_id = ? AND guild_id = ?",
                (member.id, gid),
            )
            _guild_add_log(conn, gid, ctx.author.id, "demote", f"<@{member.id}> → Member")
    except _GuildError as exc:
        await ctx.send(str(exc))
        return

    await ctx.send(f"⬇️ **{member.display_name}** diturunkan menjadi **Member**.")


@guild_group.command(name="transfer")
async def guild_transfer(ctx: commands.Context, member: discord.Member):
    if member.id == ctx.author.id:
        await ctx.send("Kamu sudah menjadi Leader.")
        return
    try:
        with connect_db() as conn:
            mrow, grow = _guild_require_member(conn, ctx.author.id, "leader")
            trow = conn.execute(
                "SELECT 1 FROM guild_members WHERE user_id = ? AND guild_id = ?",
                (member.id, mrow[0]),
            ).fetchone()
            if not trow:
                raise _GuildError(f"{member.display_name} bukan member guild ini.")
    except _GuildError as exc:
        await ctx.send(str(exc))
        return

    def _do_transfer() -> str:
        try:
            with connect_db() as conn:
                _guild_begin(conn)
                m, g = _guild_require_member(conn, ctx.author.id, "leader")
                tg = conn.execute(
                    "SELECT 1 FROM guild_members WHERE user_id = ? AND guild_id = ?",
                    (member.id, m[0]),
                ).fetchone()
                if not tg:
                    raise _GuildError(f"{member.display_name} sudah tidak ada di guild ini.")
                conn.execute("UPDATE guild_members SET role = 'officer' WHERE user_id = ?", (ctx.author.id,))
                conn.execute("UPDATE guild_members SET role = 'leader' WHERE user_id = ?", (member.id,))
                conn.execute("UPDATE guilds SET leader_id = ? WHERE id = ?", (member.id, m[0]))
                _guild_add_log(conn, m[0], ctx.author.id, "transfer", f"Leader pindah ke <@{member.id}>")
                return f"👑 Kepemimpinan **[{g[2]}] {g[1]}** berhasil dipindahkan ke <@{member.id}>! Role kamu sekarang **Officer**."
        except _GuildError as e:
            return str(e)

    view = GuildConfirmView(ctx.author.id, _do_transfer, confirm_label="Transfer Leader")
    msg = await ctx.send(
        f"⚠️ Yakin ingin memindahkan kepemimpinan **[{grow[2]}] {grow[1]}** ke **{member.display_name}**? Kamu akan turun menjadi Officer.",
        view=view,
    )
    view.message = msg


@guild_group.command(name="disband")
async def guild_disband(ctx: commands.Context):
    try:
        with connect_db() as conn:
            _, grow = _guild_require_member(conn, ctx.author.id, "leader")
            cnt = _guild_count_members(conn, grow[0])
    except _GuildError as exc:
        await ctx.send(str(exc))
        return

    def _do_disband() -> str:
        try:
            with connect_db() as conn:
                _guild_begin(conn)
                m, g = _guild_require_member(conn, ctx.author.id, "leader")
                _guild_disband_tx(conn, m[0])
                until_ts = _guild_set_cooldown(conn, ctx.author.id)
                return (
                    f"💥 Guild **[{g[2]}] {g[1]}** telah dibubarkan. "
                    f"Member lain bisa langsung gabung guild baru; cooldown Leader selesai <t:{until_ts}:R>."
                )
        except _GuildError as e:
            return str(e)

    view = GuildConfirmView(ctx.author.id, _do_disband, confirm_label="Bubarkan Guild")
    msg = await ctx.send(
        f"⚠️ **Peringatan!** Membubarkan **[{grow[2]}] {grow[1]}** akan mengeluarkan seluruh **{cnt}** member dan menghapus semua log secara permanen.",
        view=view,
    )
    view.message = msg


@guild_group.command(name="motd")
async def guild_motd(ctx: commands.Context, *, text: str | None = None):
    try:
        with connect_db() as conn:
            if text is None:
                _, grow = _guild_require_member(conn, ctx.author.id, "member")
                cur_motd = grow[11]
                reply = (
                    f"📌 **MOTD [{grow[2]}] {grow[1]}:**\n{cur_motd}"
                    if cur_motd
                    else f"MOTD belum diatur. Gunakan `{PREFIX}guild motd <pesan>`."
                )
            else:
                _guild_begin(conn)
                mrow, _ = _guild_require_member(conn, ctx.author.id, "officer")
                if text.strip().lower() in ("clear", "reset", "none", "off"):
                    new_motd = ""
                    log_detail = "Menghapus MOTD"
                    reply = "📌 MOTD guild dikosongkan."
                else:
                    new_motd = _guild_clean_text(text, GUILD_MOTD_MAX)
                    log_detail = new_motd[:100]
                    reply = f"📌 MOTD diperbarui:\n{new_motd}"
                conn.execute("UPDATE guilds SET motd = ? WHERE id = ?", (new_motd, mrow[0]))
                _guild_add_log(conn, mrow[0], ctx.author.id, "motd", log_detail)
    except _GuildError as exc:
        await ctx.send(str(exc))
        return

    await ctx.send(reply)


@guild_group.command(name="set")
async def guild_set(ctx: commands.Context, option: str | None = None, *, value: str | None = None):
    if not option or value is None:
        await ctx.send(
            f"Pengaturan guild (`{PREFIX}guild set <opsi> <nilai>`):\n"
            "• `desc <teks|clear>` — deskripsi guild (maks 200 char)\n"
            "• `mode <open|approval|invite>` — cara gabung\n"
            "• `color <#RRGGBB>` — warna embed\n"
            "• `mintower <0-9999>` — syarat minimal lantai Tower\n"
            "• `name <nama baru>` — ubah nama guild\n"
            "• `tag <TAG baru>` — ubah TAG guild (2–5 char)"
        )
        return

    opt = option.strip().lower()
    raw = value.strip()

    try:
        with connect_db() as conn:
            _guild_begin(conn)
            mrow, _ = _guild_require_member(conn, ctx.author.id, "leader")
            gid = mrow[0]

            if opt in ("desc", "description"):
                new_val = (
                    ""
                    if raw.lower() in ("clear", "reset", "none", "off")
                    else _guild_clean_text(raw, GUILD_DESC_MAX)
                )
                conn.execute("UPDATE guilds SET description = ? WHERE id = ?", (new_val, gid))
                detail = "Deskripsi diperbarui" if new_val else "Deskripsi dikosongkan"
            elif opt == "mode":
                mode = raw.lower()
                if mode not in GUILD_JOIN_MODES:
                    raise _GuildError("Mode harus salah satu dari: `open`, `approval`, `invite`.")
                conn.execute("UPDATE guilds SET join_mode = ? WHERE id = ?", (mode, gid))
                detail = f"Mode → {GUILD_MODE_LABEL[mode]}"
            elif opt == "color":
                parsed = _guild_parse_color(raw)
                if parsed is None:
                    raise _GuildError("Format warna tidak valid. Gunakan hex seperti `#D4AF37`.")
                conn.execute("UPDATE guilds SET color = ? WHERE id = ?", (parsed, gid))
                detail = f"Warna → #{parsed:06X}"
            elif opt == "mintower":
                if not raw.isdigit():
                    raise _GuildError("Masukkan angka lantai Tower (`0` untuk tanpa syarat).")
                lv = max(0, min(9999, int(raw)))
                conn.execute("UPDATE guilds SET min_tower = ? WHERE id = ?", (lv, gid))
                detail = f"Syarat Tower → {lv}" if lv > 0 else "Syarat Tower dihapus"
            elif opt == "name":
                clean_name = _guild_clean_text(raw, GUILD_NAME_MAX + 1)
                if not (GUILD_NAME_MIN <= len(clean_name) <= GUILD_NAME_MAX):
                    raise _GuildError(f"Nama guild harus {GUILD_NAME_MIN}–{GUILD_NAME_MAX} karakter.")
                try:
                    conn.execute("UPDATE guilds SET name = ? WHERE id = ?", (clean_name, gid))
                except sqlite3.IntegrityError:
                    raise _GuildError("Nama guild tersebut sudah dipakai guild lain.")
                detail = f"Nama → {clean_name}"
            elif opt == "tag":
                clean_tag = _guild_clean_tag(raw)
                if not GUILD_TAG_RE.match(clean_tag):
                    raise _GuildError(f"TAG harus {GUILD_TAG_MIN}–{GUILD_TAG_MAX} huruf/angka.")
                try:
                    conn.execute("UPDATE guilds SET tag = ? WHERE id = ?", (clean_tag, gid))
                except sqlite3.IntegrityError:
                    raise _GuildError("TAG tersebut sudah dipakai guild lain.")
                detail = f"TAG → [{clean_tag}]"
            else:
                raise _GuildError(f"Opsi `{opt}` tidak dikenal. Ketik `{PREFIX}guild set` untuk melihat daftar opsi.")

            _guild_add_log(conn, gid, ctx.author.id, "settings", detail)
    except _GuildError as exc:
        await ctx.send(str(exc))
        return

    await ctx.send(f"⚙️ Pengaturan diperbarui: **{detail}**.")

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
            f"Mendapat **{ICONS.get('jade', '💎')} +{res['jades_gained']} Jade** dan "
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
            ("games", "", "List available games"),
        ],
    },
    "roster": {
        "label": "Characters & Progress",
        "emoji": "📦",
        "field_name": f"{ICONS['box']} Characters & Progress",
        "commands": [
            ("roster", "", "Your collection, Lv, Eidolons, & wallet"),
            ("dex", "[name]", "Browse all characters, stats, skills, & ults"),
            ("card", "<name>", "View a character's detail card"),
            ("abilities", "", "List all available skills & ultimates"),
            ("level", "<name> [amount|max]", "Level up a character using shards"),
            ("ascend", "<name>", "Unlock the next level cap (20→30→…→80)"),
            ("team", "", "Manage your team (up to 4 slots)"),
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
            ("testbattle", "[solo|team]", "Dummy battle simulation for testing skills"),
            ("elements", "[element]", "View element characters & effectiveness guide"),
        ],
    },
    "guild": {
        "label": "Guild",
        "emoji": "🏰",
        "field_name": f"{ICONS.get('guild', '🏰')} Guild",
        "commands": [
            ("guild", "", f"View your guild info (alias: {PREFIX}g)"),
            ("guild create", "<...>", "Create a new guild"),
            ("guild list", "[page]", "Browse existing guilds"),
            ("guild join/leave", "[guild]", "Join or leave a guild"),
            ("guild invite", "@user", "Invite a player to your guild"),
            ("guild accept/decline", "<...>", "Respond to a guild invite"),
            ("guild requests", "", "View pending join requests"),
            ("guild approve/reject", "@user", "Handle a join request"),
            ("guild kick", "@user", "Kick a member from the guild"),
            ("guild promote/demote", "@user", "Change a member's role"),
            ("guild transfer/disband", "[@user]", "Transfer leader or disband guild"),
            ("guild motd/set", "<...>", "Edit MOTD or guild settings"),
            ("guild logs", "[page]", "View guild activity logs"),
        ],
    },
    "economy": {
        "label": "Economy & General",
        "emoji": "💰",
        "field_name": f"{ICONS['wallet']} Economy & General",
        "commands": [
            ("daily", "", "Claim daily reward & streak bonus"),
            ("balance", "", "Check your Stellar Jades & Shard balance"),
            ("help", "[command]", "Show this command guide"),
            ("cooldown", "", "Check active cooldowns & raid entries"),
            ("profile", "[@user] [game]", "View profile, economy, progression, & active team"),
            ("setfav", "[game] <char|clear>", f"Set showcase character for {PREFIX}profile"),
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
    if await bot.is_owner(ctx.author):
        return True
    perms = getattr(ctx.author, "guild_permissions", None)
    return bool(perms and perms.administrator)


def build_help_overview_embed(show_admin: bool = False) -> discord.Embed:
    bot_name = bot.user.name if bot.user else "Bot"
    embed = discord.Embed(
        title=f"{ICONS['box']} Command Guide — {bot_name}",
        description=(
            f"Prefix: **`{PREFIX}`** • Select a category below for details, "
            f"or type **`{PREFIX}help <command>`**."
        ),
        color=0x5DADE2,
    )
    for cat_key, cat in HELP_CATEGORIES.items():
        if cat_key == "admin" and not show_admin:
            continue
        lines = [f"`{PREFIX}{name}` — {desc}" for name, _usage, desc in cat["commands"]]
        embed.add_field(
            name=cat["field_name"],
            value="\n".join(lines)[:1024],
            inline=False,
        )
    embed.set_footer(text=f"Examples: {PREFIX}help raid • {PREFIX}help ascend • {PREFIX}dex")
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
        if isinstance(cmd, commands.Group) and cmd.commands:
            subs = ", ".join(f"`{c.name}`" for c in sorted(cmd.commands, key=lambda x: x.name))
            sub_txt = f"\n└ Subcommands: {subs}"
        blocks.append(f"**`{PREFIX}{name}{usage_part}`**{alias_txt}\n└ {desc}{sub_txt}")

    embed = discord.Embed(
        title=cat["field_name"],
        description="\n\n".join(blocks)[:4096],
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
            await ctx.send("That category is admin-only.")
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
        await ctx.send("That command is admin-only.")
        return

    await ctx.send(embed=build_help_command_embed(cmd))

bot.run(TOKEN)