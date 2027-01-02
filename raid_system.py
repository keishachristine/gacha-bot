from __future__ import annotations

import sqlite3
import time
import logging
import random
import weakref
from contextlib import closing
from datetime import datetime, timezone
from typing import Any, Callable

import discord
from discord.ext import commands, tasks

from battle import (
    ELEMENT_WEAK_VS,
    Unit,
    normalize_element,
)

logger = logging.getLogger(__name__)

bot = None
DB_PATH = "gacha.db"
PREFIX = ","
DEFAULT_GAME = "global"
LIVE_VIEW_TIMEOUT = 180
VIEW_TIMEOUT = 180
ABILITIES: dict = {}
ICONS: dict = {}
SHARD_ITEM = "3★ Shard"
MAX_COPIES = 7
MAX_EIDOLON = 6
MAX_LEVEL = 80
OVERFLOW_REWARDS: dict = {}

resolve_game = None
has_started = None
find_char = None
utc_today_str = None
char_to_unit = None
get_team_rows = None
run_battle = None
play_battle_live = None
make_bar = None
format_duration = None
el_icon = None
get_ability_name = None
disable_all_buttons = None
safe_edit_view = None
_short_text = None
add_character = None
add_jades = None
add_item = None
track_quest = None
connect_db = None
award_guild_activity = None
create_character_card_file: Callable[[dict], discord.File | None] | None = None


RAID_TIERS = {
    "easy": {
        "label": "Easy",
        "hp_mult": 20.0,
        "atk_mult": 1.55,
        "def_mult": 1.55,
        "spd_mult": 1.10,
        "dmg_cap_pct": 0.30,
        "max_party": 5,
        "jades": 150,
        "shards": 2,
        "last_hit_jades": 0,
        "random_4_chance": 0.15,
        "boss_drop_chance": 0.01,
        "boss_5_drop_chance": 0.005,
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
        "jades": 300,
        "shards": 3,
        "last_hit_jades": 0,
        "random_4_chance": 0.30,
        "boss_drop_chance": 0.03,
        "boss_5_drop_chance": 0.01,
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
        "jades": 600,
        "shards": 6,
        "last_hit_jades": 0,
        "random_4_chance": 0.50,
        "boss_drop_chance": 0.05,
        "boss_5_drop_chance": 0.02,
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
        "jades": 1200,
        "shards": 12,
        "last_hit_jades": 0,
        "random_4_chance": 0.75,
        "boss_drop_chance": 0.10,
        "boss_5_drop_chance": 0.03,
        "duration_sec": 180 * 60,
        "color": 0xE74C3C,
    },
}

RAID_COOLDOWN_SEC = 10 * 60
RAID_LOBBY_DURATION_SEC = 60 * 60
RAID_SPAWN_ADMIN_ONLY = False
RAID_SPAWN_COOLDOWN_SEC = 30 * 60
RAID_MAX_ENTRIES = 5
RAID_ENTRY_REGEN_SEC = 3 * 3600
RAID_DEFAULT_VISIBILITY = "private"
RAID_AUTO_SPAWN_INTERVAL_SEC = 15 * 60
RAID_AUTO_SPAWN_COUNT = 5
RAID_AUTO_SPAWN_MAX_OPEN = 50
RAID_AUTO_SPAWN_IN_LOOP = True
def raid_boss_drop_chance(tier: dict, char: dict) -> float:
    if int(char.get("rarity", 4)) == 5:
        return float(tier.get("boss_5_drop_chance", tier.get("boss_drop_chance", 0.0)))
    return float(tier.get("boss_drop_chance", 0.0))


RAID_AUTO_TIER_WEIGHTS = {
    "easy": 35,
    "medium": 35,
    "hard": 20,
    "impossible": 10,
}
RAID_LOBBIES_PER_PAGE = 6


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
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS raid_attack_cd (
            user_id INTEGER PRIMARY KEY,
            last_attack_ts REAL DEFAULT 0
        )
        """
    )
    attack_cd_cols = {
        row[1] for row in conn.execute("PRAGMA table_info(raid_attack_cd)").fetchall()
    }
    if "raid_id" not in attack_cd_cols:
        conn.execute("ALTER TABLE raid_attack_cd ADD COLUMN raid_id INTEGER")
    if "channel_id" not in attack_cd_cols:
        conn.execute("ALTER TABLE raid_attack_cd ADD COLUMN channel_id INTEGER")
    if "reminder_sent" not in attack_cd_cols:
        conn.execute(
            "ALTER TABLE raid_attack_cd ADD COLUMN reminder_sent INTEGER NOT NULL DEFAULT 1"
        )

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


def sync_raid_entries(
    conn: sqlite3.Connection,
    user_id: int,
    now: float | None = None,
) -> tuple[int, float]:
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
    if now is None:
        now = time.time()
    entries, next_ts = sync_raid_entries(conn, user_id, now)
    if entries <= 0:
        return False, 0, next_ts

    was_full = entries >= RAID_MAX_ENTRIES
    new_entries = entries - 1
    if was_full:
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


def set_raid_attack_cd(
    conn: sqlite3.Connection,
    user_id: int,
    ts: float,
    raid_id: int,
    channel_id: int,
) -> None:
    conn.execute(
        """
        INSERT INTO raid_attack_cd (user_id, last_attack_ts, raid_id, channel_id, reminder_sent)
        VALUES (?, ?, ?, ?, 0)
        ON CONFLICT(user_id) DO UPDATE SET
            last_attack_ts=excluded.last_attack_ts,
            raid_id=excluded.raid_id,
            channel_id=excluded.channel_id,
            reminder_sent=0
        """,
        (user_id, ts, raid_id, channel_id),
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


def build_raid_boss_unit(
    game: dict,
    char: dict,
    tier_key: str,
    cur_hp: int | None = None,
    abilities: dict | None = None,
) -> tuple[Unit, int]:
    t = RAID_TIERS[tier_key]
    base_hp = int(char["hp"])
    max_hp = max(1, round(base_hp * t["hp_mult"]))
    atk = max(1, round(int(char["atk"]) * t["atk_mult"]))
    defense = max(1, round(int(char["def"]) * t["def_mult"]))
    spd = max(1, round(int(char["spd"]) * t.get("spd_mult", 1.0)))
    ult_id = char.get("ultimate")
    ability_data = abilities or ABILITIES
    max_en = int(ability_data.get(ult_id, {}).get("energy_cost", 100)) if ult_id else 100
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
        scale_stat=char.get("scale_stat"),
        skill_scale_stat=char.get("skill_scale_stat"),
        ult_scale_stat=char.get("ult_scale_stat"),
        echo_mode=char.get("echo_mode", "on_hit"),
        ult_id=ult_id,
        max_energy=max_en,
        weaknesses=list(ELEMENT_WEAK_VS.get(el, [])),
    )
    hp_now = max_hp if cur_hp is None else max(0, min(max_hp, cur_hp))
    unit.hp = hp_now
    return unit, max_hp


def get_raid_status(
    raid_id: int,
    db_path: str | None = None,
) -> str | None:
    if db_path is None:
        db_path = DB_PATH
    with sqlite3.connect(db_path) as conn:
        expire_raid_if_needed(conn, raid_id)
        row = conn.execute(
            "SELECT status FROM raid_bosses WHERE raid_id=?",
            (raid_id,),
        ).fetchone()
        return row[0] if row else None


def pick_auto_raid_tier() -> str:
    tiers = [t for t in RAID_AUTO_TIER_WEIGHTS if t in RAID_TIERS]
    if not tiers:
        return "easy"
    weights = [RAID_AUTO_TIER_WEIGHTS[t] for t in tiers]
    return random.choices(tiers, weights=weights, k=1)[0]

async def is_raid_admin(client: commands.Bot, user: discord.abc.User) -> bool:
    return await client.is_owner(user)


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
        scale_stat=char.get("scale_stat"),
        skill_scale_stat=char.get("skill_scale_stat"),
        ult_scale_stat=char.get("ult_scale_stat"),
        echo_mode=char.get("echo_mode", "on_hit"),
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


def set_raid_attack_cd(
    conn: sqlite3.Connection,
    user_id: int,
    ts: float,
    raid_id: int,
    channel_id: int,
) -> None:
    conn.execute(
        """
        INSERT INTO raid_attack_cd (user_id, last_attack_ts, raid_id, channel_id, reminder_sent)
        VALUES (?, ?, ?, ?, 0)
        ON CONFLICT(user_id) DO UPDATE SET
            last_attack_ts=excluded.last_attack_ts,
            raid_id=excluded.raid_id,
            channel_id=excluded.channel_id,
            reminder_sent=0
        """,
        (user_id, ts, raid_id, channel_id),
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
        return f"{stars} **{char['name']}** *(V{MAX_EIDOLON}+ → +{ov_jades} Jade, +{ov_shards} Shard)*"
    tag = "NEW!" if copies == 1 else f"V{copies - 1}"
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


def build_raid_embed(
    raid_id: int,
    note: str | None = None,
) -> tuple[discord.Embed | None, discord.File | None]:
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
            return None, None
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
    boss_stats = (
        build_raid_boss_unit(
            game,
            char,
            tier_key if tier_key in RAID_TIERS else "easy",
            cur_hp=cur_hp,
        )[0]
        if char
        else None
    )
    stats_line = (
        f"\nATK: `{boss_stats.base_atk:,}` • DEF: `{boss_stats.base_def:,}` • "
        f"SPD: `{boss_stats.base_spd}`"
        if boss_stats
        else "\nBoss stats unavailable."
    )

    boss_name = char["name"] if char else char_id
    element = (normalize_element(char["element"]) or char["element"]) if char else "Neutral"
    bar = make_bar(cur_hp, max_hp, 14)
    pct = (cur_hp / max_hp * 100) if max_hp > 0 else 0.0
    dmg_cap = max(1, round(max_hp * t["dmg_cap_pct"]))
    attack_cap = dmg_cap * 2
    if total_dmg > 0:
        hp_bar = bar
        hp_display = cur_hp
        hp_display_max = dmg_cap
        hp_pct = pct
    else:
        hp_bar = make_bar(dmg_cap, dmg_cap, 14)
        hp_display = dmg_cap
        hp_display_max = dmg_cap
        hp_pct = 100.0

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
            f"Cap/stage: **`{dmg_cap:,}`** DMG • Max/attack: **`{attack_cap:,}`** "
            f"(`{int(t['dmg_cap_pct']*100)}%` × 2)\n"
            f"Element: {el_icon(element)} **{element}** • Skill: **{get_ability_name(char.get('skill') if char else None)}** "
            f"| Ult: **{get_ability_name(char.get('ultimate') if char else None)}**"
            f"{weak_line}\n"
            f"HP: `{hp_bar}` **`{hp_display:,}` / `{hp_display_max:,}`** (`{hp_pct:.1f}%`)"
            f"{stats_line}{timer_line}"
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
    boss_rarity = int(char.get("rarity", 4)) if char else 4
    boss_pct = f"{raid_boss_drop_chance(t, char or {'rarity': boss_rarity}) * 100:g}%"
    lh_part = f" • Last-Hit: +{ICONS['jade']} **`{t['last_hit_jades']:,}`**" if t.get("last_hit_jades", 0) > 0 else ""
    reward_line = (
        f"Each Participant (`DMG > 0`):\n"
        f"• {ICONS['jade']} **`+{t['jades']:,}`** Jade • {ICONS['shard']} **`+{t['shards']}`** {SHARD_ITEM} *(100%)*{lh_part}\n"
        f"• Random `4★`: **`{r4_pct}%`** • `{boss_rarity}★` **{boss_name}**: **`{boss_pct}`**"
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

    file_obj = create_character_card_file(char) if char and create_character_card_file else None
    if file_obj:
        embed.set_thumbnail(url=f"attachment://{file_obj.filename}")
    elif char and (char.get("icon") or "").startswith("http"):
        embed.set_thumbnail(url=char["icon"])
    return embed, file_obj


def _raid_embed_send_kwargs(
    embed: discord.Embed,
    file_obj: discord.File | None,
) -> dict[str, Any]:
    kwargs: dict[str, Any] = {"embed": embed}
    if file_obj:
        kwargs["file"] = file_obj
    return kwargs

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
                "element": char["element"] if char else "Neutral",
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

        raid_embed, raid_file = build_raid_embed(raid_id, note=info["plain_note"])
        if raid_embed:
            raid_view = RaidView(raid_id, status=info["status"])
            sent = await interaction.followup.send(
                content=f"{ICONS['cleared']} {interaction.user.mention} {msg}",
                **_raid_embed_send_kwargs(raid_embed, raid_file),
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
        embed, file_obj = build_raid_embed(r_id, note=reason)
        if embed:
            try:
                await channel.send(
                    content=f"{ICONS['clock']} **{reason}**",
                    **_raid_embed_send_kwargs(embed, file_obj),
                )
            except (discord.Forbidden, discord.HTTPException):
                pass

    await _send_ready_attack_reminders(now)


async def _send_ready_attack_reminders(now: float | None = None) -> None:
    if now is None:
        now = time.time()
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        ready_rows = conn.execute(
            """
            SELECT cd.user_id, cd.channel_id, cd.raid_id
            FROM raid_attack_cd cd
            JOIN raid_bosses rb ON rb.raid_id = cd.raid_id AND rb.status = 'active'
            JOIN raid_members rm ON rm.raid_id = rb.raid_id AND rm.user_id = cd.user_id
            WHERE cd.reminder_sent = 0
              AND cd.channel_id IS NOT NULL
              AND cd.last_attack_ts + ? <= ?
            """,
            (RAID_COOLDOWN_SEC, now),
        ).fetchall()

        claimed_rows = []
        for user_id, channel_id, raid_id in ready_rows:
            cur = conn.execute(
                """
                UPDATE raid_attack_cd SET reminder_sent = 1
                WHERE user_id = ? AND raid_id = ? AND reminder_sent = 0
                """,
                (user_id, raid_id),
            )
            if cur.rowcount:
                claimed_rows.append((int(user_id), int(channel_id), int(raid_id)))
        conn.commit()

    for user_id, channel_id, raid_id in claimed_rows:
        channel = bot.get_channel(channel_id)
        if channel is None:
            try:
                channel = await bot.fetch_channel(channel_id)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException) as exc:
                logger.warning(
                    "Could not fetch Raid reminder channel %s for user %s (Raid #%s): %s",
                    channel_id,
                    user_id,
                    raid_id,
                    exc,
                )
                continue
        try:
            await channel.send(
                f"<@{user_id}> Raid attack is available! Use `{PREFIX}raid attack` "
                "or click the Raid board button.",
                allowed_mentions=discord.AllowedMentions(
                    users=[discord.Object(id=user_id)],
                    roles=False,
                    everyone=False,
                ),
            )
        except (discord.NotFound, discord.Forbidden, discord.HTTPException) as exc:
            logger.warning(
                "Could not send Raid reminder in channel %s for user %s (Raid #%s): %s",
                channel_id,
                user_id,
                raid_id,
                exc,
            )

async def _send_raid_clear_dms(
    raid_id: int,
    boss_name: str,
    tier_label: str,
    payouts_by_user: dict[int, str],
) -> list[int]:
    failed_user_ids = []
    for user_id, reward_summary in payouts_by_user.items():
        try:
            recipient = bot.get_user(user_id) or await bot.fetch_user(user_id)
            embed = discord.Embed(
                title=f"Raid #{raid_id} Cleared!",
                description=f"**{boss_name}** was defeated on **{tier_label}** difficulty.",
                color=0x2ECC71,
            )
            embed.add_field(
                name="Your Rewards",
                value=_short_text(reward_summary, 1024),
                inline=False,
            )
            await recipient.send(embed=embed)
        except discord.HTTPException:
            failed_user_ids.append(user_id)
    return failed_user_ids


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
    payouts_by_user: dict[int, str] = {}

    try:
        players = [
            char_to_unit(
                c, f"p{i}", "player", *inv_map.get(c["id"], (1, 1, 0)), user_id=user.id
            )
            for i, c in enumerate(selected, 1)
        ]
        boss_unit, battle_max_hp = build_raid_boss_unit(game, char, tier_key, cur_hp=None)
        result = run_battle(players, [boss_unit], mode="team")

        cur_board = ACTIVE_RAID_MESSAGES.get(raid_id)
        if cur_board is not None:
            atk_embed, atk_file = build_raid_embed(raid_id)
            if atk_embed:
                try:
                    await cur_board.edit(
                        embed=atk_embed,
                        attachments=[atk_file] if atk_file else [],
                    )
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
        attack_cap = dmg_cap * 2
        capped_dmg = min(raw_dmg, attack_cap)
        was_capped = raw_dmg > attack_cap
        cap_note = (
            f" (capped from {raw_dmg:,} at {attack_cap:,})"
            if was_capped
            else ""
        )

        # Preview reward_text untuk ditampilkan di akhir animasi / saat klik Skip (belum commit DB)
        preview_actual_dmg = max(0, min(cur_hp, capped_dmg))
        preview_new_hp = max(0, cur_hp - preview_actual_dmg)
        preview_defeated = preview_actual_dmg > 0 and preview_new_hp == 0
        raid_hp_text = (
            f"Damage cap used: `{preview_actual_dmg:,}/{attack_cap:,}` "
            f"(`{dmg_cap:,}` × 2)\n"
            f"Boss HP/cap: `{preview_new_hp:,}/{dmg_cap:,}`"
        )

        if preview_defeated:
            r4_pct = int(round(t.get("random_4_chance", 0.0) * 100))
            boss_rarity = int(char.get("rarity", 4))
            boss_pct = f"{raid_boss_drop_chance(t, char) * 100:g}%"
            reward_text = (
                f"{ICONS['trophy']} **LAST HIT:** {user.display_name} ({preview_actual_dmg:,} DMG{cap_note})\n"
                f"{raid_hp_text}\n"
                f"Each participant (`DMG > 0`): +{t['jades']:,} Jade, +{t['shards']} Shard (100%)\n"
                f"Bonus rolls: `{r4_pct}%` Random 4★ • `{boss_pct}` {boss_rarity}★ {char['name']}\n"
                f"*(Actual rolled drops are shown on the Raid Clear board)*"
            )
        elif preview_actual_dmg == 0:
            reward_text = (
                f"{ICONS['dmg']} **{user.display_name}** dealt no DMG (Boss HP unchanged) • "
                f"{raid_hp_text}\n"
                "⏳ Attack cooldown starts when this attack finishes."
            )
        else:
            reward_text = (
                f"{ICONS['dmg']} **{user.display_name}** dealt **{preview_actual_dmg:,}** DMG{cap_note} "
                f"\n{raid_hp_text}\n"
                "⏳ Attack cooldown starts when this attack finishes."
            )
        if len(get_raid_attackers(raid_id)) > 1:
            reward_text += "\n*(Concurrent attack — final HP & payouts updated on the Raid Board)*"

        if on_accepted is not None:
            await on_accepted()

        # Tunggu sampai animasi selesai atau user klik Skip
        await play_battle_live(
            channel,
            user.id,
            f"Raid #{raid_id} [{t['label']}]: {char['name']} (Cap {attack_cap:,} DMG)",
            result,
            reward_text=reward_text,
            raid_hp_state=(cur_hp, max_hp, dmg_cap),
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
                    set_raid_attack_cd(
                        conn,
                        user.id,
                        time.time(),
                        raid_id,
                        channel.id,
                    )
                    track_quest(conn, user.id, game["id"], "raid_attack", 1)

                    if defeated_now:
                        conn.execute(
                            "DELETE FROM raid_attack_cd WHERE raid_id=?",
                            (raid_id,),
                        )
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
                        boss_chance = raid_boss_drop_chance(t, char)
                        lh_bonus = int(t.get("last_hit_jades", 0))

                        for uid, _ in rows:
                            j_gain = int(t["jades"]) + (lh_bonus if uid == user.id else 0)
                            s_gain = int(t["shards"])
                            track_quest(conn, uid, game["id"], "raid_clear", 1)
                            if j_gain > 0:
                                add_jades(conn, uid, game["id"], j_gain)
                            if s_gain > 0:
                                add_item(conn, uid, game["id"], SHARD_ITEM, s_gain)
                            guild_rewards = award_guild_activity(conn, uid, "raid")

                            drops = [
                                f"{ICONS['jade']} `+{j_gain:,}`",
                                f"{ICONS['shard']} `+{s_gain}`",
                            ]
                            if any(guild_rewards.values()):
                                drops.append(
                                    f"Guild: `+{guild_rewards['xp']} XP / {guild_rewards['funds']} Funds / "
                                    f"{guild_rewards['coins']} Coins / "
                                    f"{guild_rewards['contribution']} Contribution`"
                                )
                            if pool_4 and random.random() < r4_chance:
                                picked_4 = random.choice(pool_4)
                                drops.append(grant_raid_char_drop(conn, uid, game["id"], picked_4))
                            if random.random() < boss_chance:
                                drops.append(grant_raid_char_drop(conn, uid, game["id"], char))

                            payouts_by_user[int(uid)] = " • ".join(drops)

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
        failed_dm_user_ids = await _send_raid_clear_dms(
            raid_id,
            char["name"],
            t["label"],
            payouts_by_user,
        )
        dm_note = (
            f" Reward details were sent by DM to {len(payouts_by_user) - len(failed_dm_user_ids)} "
            f"participant(s)."
        )
        if failed_dm_user_ids:
            failed_mentions = ", ".join(f"<@{uid}>" for uid in failed_dm_user_ids)
            dm_note += (
                f" Couldn't send DM to {failed_mentions}; please enable DMs or contact a Raid admin."
            )
        end_embed, end_file = build_raid_embed(
            raid_id,
            note=(
                f"{user.display_name} landed the Last Hit ({actual_dmg:,} DMG)! "
                f"Raid Boss defeated.{dm_note}"
            ),
        )
        if end_embed:
            await channel.send(**_raid_embed_send_kwargs(end_embed, end_file))
    else:
        cur_status = get_raid_status(raid_id)
        if cur_status == "active":
            board_embed, board_file = build_raid_embed(
                raid_id,
                note=f"{user.display_name} dealt {actual_dmg:,} DMG{cap_note} • HP Remaining: {new_hp:,}/{max_hp:,}",
            )
            if board_embed:
                view = RaidView(raid_id, status="active")
                sent = await channel.send(
                    **_raid_embed_send_kwargs(board_embed, board_file),
                    view=view,
                )
                view.message = sent
                await remember_raid_message(raid_id, sent)
        elif cur_status == "expired":
            await disable_old_raid_message(raid_id)
            end_embed, end_file = build_raid_embed(
                raid_id, note="Time's up — Raid expired!"
            )
            if end_embed:
                await channel.send(**_raid_embed_send_kwargs(end_embed, end_file))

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

        await interaction.response.defer()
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
                await interaction.edit_original_response(view=self)
                await interaction.followup.send(err_msg, ephemeral=True)
            else:
                await interaction.followup.send(err_msg, ephemeral=True)
            return

        disable_all_buttons(self)
        self.stop()
        await interaction.edit_original_response(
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
                embed, file_obj = build_raid_embed(
                    self.raid_id,
                    note=f"Raid expired after passing {format_duration(RAID_LOBBY_DURATION_SEC)}.",
                )
                self.stop()
                await interaction.response.edit_message(
                    embed=embed,
                    attachments=[file_obj] if file_obj else [],
                    view=None,
                )
                return
            if status != "lobby":
                conn.commit()
                await interaction.response.send_message("The raid has already started or ended.", ephemeral=True)
                return

            if interaction.user.id != leader_id and not await is_raid_admin(interaction.client, interaction.user):
                conn.commit()
                await interaction.response.send_message("Only the **Raid Host** or the **Bot Owner** can start the raid.", ephemeral=True)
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

        embed, file_obj = build_raid_embed(
            self.raid_id, note=f"Raid started by {interaction.user.display_name}!"
        )
        new_view = RaidView(self.raid_id, status="active")
        new_view.message = interaction.message
        self.stop()
        await interaction.response.edit_message(
            embed=embed,
            attachments=[file_obj] if file_obj else [],
            view=new_view,
        )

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

        embed, file_obj = build_raid_embed(self.raid_id)
        if not embed or not st:
            await interaction.response.send_message("Raid no longer exists.", ephemeral=True)
            return
        self.stop()
        if st in ("lobby", "active"):
            new_view = RaidView(self.raid_id, status=st)
            new_view.message = interaction.message
            await interaction.response.edit_message(
                embed=embed,
                attachments=[file_obj] if file_obj else [],
                view=new_view,
            )
        else:
            await interaction.response.edit_message(
                embed=embed,
                attachments=[file_obj] if file_obj else [],
                view=None,
            )

    async def on_timeout(self) -> None:
        disable_all_buttons(self)
        await safe_edit_view(self.message, self)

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

    embed, file_obj = build_raid_embed(raid_id)
    if not embed or not status:
        await ctx.send(f"No active raid found. Browse `{PREFIX}raid lobbies`.")
        return
    if status in ("lobby", "active"):
        view = RaidView(raid_id, status=status)
        view.message = await ctx.send(
            **_raid_embed_send_kwargs(embed, file_obj),
            view=view,
        )
        await remember_raid_message(raid_id, view.message)
    else:
        await ctx.send(**_raid_embed_send_kwargs(embed, file_obj))


async def raid_spawn(ctx, tier: str = "easy", *, char_query: str | None = None):
    is_adm = await is_raid_admin(ctx.bot, ctx.author)
    if RAID_SPAWN_ADMIN_ONLY and not is_adm:
        await ctx.send("Only the **Bot Owner** can spawn a Raid Boss.")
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

    embed, file_obj = build_raid_embed(
        raid_id,
        note=(
            f"Spawned by {ctx.author.display_name} "
            f"(Entries: {entries_now}/{RAID_MAX_ENTRIES} — deducted on start) • "
            f"Use {PREFIX}raid set public/private"
        ),
    )
    view = RaidView(raid_id, status="lobby")
    if not embed:
        await ctx.send("Raid not found.")
        return
    view.message = await ctx.send(
        **_raid_embed_send_kwargs(embed, file_obj),
        view=view,
    )
    await remember_raid_message(raid_id, view.message)

async def raid_lobbies(ctx, page: int = 1):
    g_id = ctx.guild.id if ctx.guild else None
    view = RaidLobbiesView(g_id, ctx.channel.id, page=page)
    view.message = await ctx.send(embed=view.last_embed, view=view)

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

    embed, file_obj = build_raid_embed(raid_id, note=info["plain_note"])
    if not embed:
        await ctx.send("Raid not found.")
        return
    view = RaidView(raid_id, status=info["status"])
    sent = await ctx.send(
        content=f"{ICONS['cleared']} {ctx.author.mention} {msg}",
        **_raid_embed_send_kwargs(embed, file_obj),
        view=view,
    )
    view.message = sent
    await remember_raid_message(raid_id, sent)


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
                    err = "Only the **Raid Host** or the **Bot Owner** can change lobby visibility."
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
            await ctx.send("Only the **Raid Host** or the **Bot Owner** can start the raid.")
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

    embed, file_obj = build_raid_embed(
        raid_id, note=f"Raid started by {ctx.author.display_name}!"
    )
    if not embed:
        await ctx.send("Raid not found.")
        return
    view = RaidView(raid_id, status="active")
    view.message = await ctx.send(
        **_raid_embed_send_kwargs(embed, file_obj),
        view=view,
    )
    await remember_raid_message(raid_id, view.message)

async def raid_attack_cmd(ctx):
    ok, msg = await execute_raid_attack(ctx.channel, ctx.author)
    if not ok:
        await ctx.send(msg)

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
            await ctx.send("Only the **Raid Host** or the **Bot Owner** can invite players.")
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
                    err_msg = "Only the **Raid Host** or the **Bot Owner** can kick members."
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


def configure_raid_system(
    *,
    bot,
    db_path: str,
    prefix: str,
    default_game: str,
    live_view_timeout: float,
    view_timeout: float,
    abilities: dict,
    icons: dict,
    shard_item: str,
    max_copies: int,
    max_eidolon: int,
    max_level: int,
    overflow_rewards: dict,
    resolve_game,
    has_started,
    find_char,
    utc_today_str,
    char_to_unit,
    get_team_rows,
    run_battle,
    play_battle_live,
    make_bar,
    format_duration,
    el_icon,
    get_ability_name,
    disable_all_buttons,
    safe_edit_view,
    short_text,
    add_character,
    add_jades,
    add_item,
    track_quest,
    connect_db,
    award_guild_activity,
    make_character_card_file: Callable[[dict], discord.File | None],
) -> None:
    globals()["bot"] = bot
    globals()["DB_PATH"] = db_path
    globals()["PREFIX"] = prefix
    globals()["DEFAULT_GAME"] = default_game
    globals()["LIVE_VIEW_TIMEOUT"] = live_view_timeout
    globals()["VIEW_TIMEOUT"] = view_timeout
    globals()["ABILITIES"] = abilities
    globals()["ICONS"] = icons
    globals()["SHARD_ITEM"] = shard_item
    globals()["MAX_COPIES"] = max_copies
    globals()["MAX_EIDOLON"] = max_eidolon
    globals()["MAX_LEVEL"] = max_level
    globals()["OVERFLOW_REWARDS"] = overflow_rewards
    globals()["resolve_game"] = resolve_game
    globals()["has_started"] = has_started
    globals()["find_char"] = find_char
    globals()["utc_today_str"] = utc_today_str
    globals()["char_to_unit"] = char_to_unit
    globals()["get_team_rows"] = get_team_rows
    globals()["run_battle"] = run_battle
    globals()["play_battle_live"] = play_battle_live
    globals()["make_bar"] = make_bar
    globals()["format_duration"] = format_duration
    globals()["el_icon"] = el_icon
    globals()["get_ability_name"] = get_ability_name
    globals()["disable_all_buttons"] = disable_all_buttons
    globals()["safe_edit_view"] = safe_edit_view
    globals()["_short_text"] = short_text
    globals()["add_character"] = add_character
    globals()["add_jades"] = add_jades
    globals()["add_item"] = add_item
    globals()["track_quest"] = track_quest
    globals()["connect_db"] = connect_db
    globals()["award_guild_activity"] = award_guild_activity
    globals()["create_character_card_file"] = make_character_card_file

    raid_group_obj = bot.group(name="raid", invoke_without_command=True)(globals()["raid_group"])
    globals()["raid_group"] = raid_group_obj
    globals()["raid_spawn"] = raid_group_obj.command(name="spawn")(globals()["raid_spawn"])
    globals()["raid_lobbies"] = raid_group_obj.command(
        name="lobbies", aliases=["lobby", "list", "open", "browse"]
    )(globals()["raid_lobbies"])
    globals()["raid_join"] = raid_group_obj.command(name="join", aliases=["enter"])(globals()["raid_join"])
    globals()["raid_set"] = raid_group_obj.command(
        name="set", aliases=["visibility", "vis"]
    )(globals()["raid_set"])
    globals()["raid_start"] = raid_group_obj.command(name="start")(globals()["raid_start"])
    globals()["raid_attack_cmd"] = raid_group_obj.command(
        name="attack", aliases=["atk", "hit"]
    )(globals()["raid_attack_cmd"])
    globals()["raid_invite"] = raid_group_obj.command(name="invite")(globals()["raid_invite"])
    globals()["raid_kick"] = raid_group_obj.command(name="kick")(globals()["raid_kick"])
    globals()["raid_leave"] = raid_group_obj.command(name="leave")(globals()["raid_leave"])


def register_raid_admin_commands(admin_group, admin_check) -> None:
    globals()["admin_resetraid"] = admin_group.command(
        name="resetraid", aliases=["raidcd", "resetentries"]
    )(admin_check(globals()["admin_resetraid"]))
