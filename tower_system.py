from __future__ import annotations

import json
import random
import sqlite3
import time
from datetime import datetime, timezone
from typing import Any

TOWER_COUNT = 12
TOWER_CYCLE_DAYS = 14
TOWER_CYCLE_SECONDS = TOWER_CYCLE_DAYS * 86400
# Senin, 21 Des 2026 00:00 UTC -> reset otomatis tiap 14 hari (4 Jan 2027, 18 Jan 2027, dst.)
TOWER_RESET_ANCHOR_TS = int(datetime(2026, 12, 21, 0, 0, 0, tzinfo=timezone.utc).timestamp())

TOWER_DIFFICULTY_ORDER = ("easy", "medium", "hard", "impossible")
TOWER_DIFFICULTIES: dict[str, dict[str, Any]] = {
    "easy": {
        "label": "Easy",
        "short": "E",
        "emoji": "🟢",
        "color": 0x2ECC71,
        "hp_mult": 0.65,
        "atk_mult": 0.55,
        "def_mult": 0.55,
        "spd_mult": 0.90,
        "jade_base": 70,
        "jade_step": 10,
        "shard_base": 2,
        "shard_step": 0.5,
        "replay_jade_base": 20,
        "replay_jade_step": 4,
        "replay_shard": 1,
    },
    "medium": {
        "label": "Medium",
        "short": "M",
        "emoji": "🔵",
        "color": 0x3498DB,
        "hp_mult": 0.95,
        "atk_mult": 0.85,
        "def_mult": 0.78,
        "spd_mult": 0.98,
        "jade_base": 100,
        "jade_step": 20,
        "shard_base": 3,
        "shard_step": 1.0,
        "replay_jade_base": 30,
        "replay_jade_step": 6,
        "replay_shard": 2,
    },
    "hard": {
        "label": "Hard",
        "short": "H",
        "emoji": "🟠",
        "color": 0xE67E22,
        "hp_mult": 1.30,
        "atk_mult": 1.15,
        "def_mult": 1.00,
        "spd_mult": 1.04,
        "jade_base": 150,
        "jade_step": 30,
        "shard_base": 5,
        "shard_step": 1.25,
        "replay_jade_base": 45,
        "replay_jade_step": 8,
        "replay_shard": 2,
    },
    "impossible": {
        "label": "Impossible",
        "short": "I",
        "emoji": "🔴",
        "color": 0xE74C3C,
        "hp_mult": 1.70,
        "atk_mult": 1.50,
        "def_mult": 1.22,
        "spd_mult": 1.10,
        "jade_base": 220,
        "jade_step": 40,
        "shard_base": 8,
        "shard_step": 1.5,
        "replay_jade_base": 65,
        "replay_jade_step": 10,
        "replay_shard": 3,
    },
}

TOWER_DIFFICULTY_ALIASES: dict[str, str] = {
    "e": "easy", "ez": "easy", "easy": "easy",
    "m": "medium", "med": "medium", "mid": "medium", "medium": "medium",
    "h": "hard", "hard": "hard",
    "i": "impossible", "imp": "impossible", "impos": "impossible", "impossible": "impossible",
}

DEFAULT_TOWER_TEMPLATES: list[dict[str, Any]] = [
    {"tower": 1,  "name": "Outer Courtyard",  "enemy_count": 2},
    {"tower": 2,  "name": "Volt Relay",       "enemy_count": 2},
    {"tower": 3,  "name": "Frost Gate",       "enemy_count": 2},
    {"tower": 4,  "name": "Ashen Bastion",    "enemy_count": 3},
    {"tower": 5,  "name": "Echo Corridor",    "enemy_count": 3},
    {"tower": 6,  "name": "Shattered Spire",  "enemy_count": 3},
    {"tower": 7,  "name": "Astral Bridge",    "enemy_count": 3},
    {"tower": 8,  "name": "Crimson Keep",     "enemy_count": 3},
    {"tower": 9,  "name": "Eclipse Sanctum",  "enemy_count": 4},
    {"tower": 10, "name": "Tempest Vault",    "enemy_count": 4},
    {"tower": 11, "name": "Oblivion Hall",    "enemy_count": 4},
    {"tower": 12, "name": "Apex Citadel",     "enemy_count": 4},
]

TOWER_TOTAL_CLEARS = TOWER_COUNT * len(TOWER_DIFFICULTY_ORDER)  # 48


def normalize_difficulty(raw: str | None) -> str | None:
    if not raw:
        return None
    return TOWER_DIFFICULTY_ALIASES.get(raw.strip().lower())


def next_difficulty(diff_key: str) -> str | None:
    idx = TOWER_DIFFICULTY_ORDER.index(diff_key)
    return TOWER_DIFFICULTY_ORDER[idx + 1] if idx + 1 < len(TOWER_DIFFICULTY_ORDER) else None


def get_tower_templates(raw_towers: list[dict] | None) -> list[dict[str, Any]]:
    by_num = {int(t["tower"]): t for t in (raw_towers or []) if "tower" in t}
    templates: list[dict[str, Any]] = []
    for default in DEFAULT_TOWER_TEMPLATES:
        num = default["tower"]
        custom = by_num.get(num, {})
        if "enemy_count" in custom:
            count = int(custom["enemy_count"])
        elif isinstance(custom.get("enemies"), list) and custom["enemies"]:
            count = len(custom["enemies"])
        else:
            count = default["enemy_count"]
        templates.append(
            {
                "tower": num,
                "name": str(custom.get("name") or default["name"]),
                "enemy_count": max(1, min(4, count)),
            }
        )
    return templates


def init_tower_tables(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS tower_rotation (
            game TEXT NOT NULL,
            cycle_id INTEGER NOT NULL,
            tower_num INTEGER NOT NULL,
            name TEXT NOT NULL,
            enemy_ids_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY (game, cycle_id, tower_num)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS tower_season_clears (
            user_id INTEGER NOT NULL,
            game TEXT NOT NULL,
            cycle_id INTEGER NOT NULL,
            tower_num INTEGER NOT NULL,
            difficulty TEXT NOT NULL,
            cleared_at TEXT NOT NULL,
            PRIMARY KEY (user_id, game, cycle_id, tower_num, difficulty)
        )
    """)


def _offset_meta_key(game_id: str) -> str:
    return f"tower_cycle_offset:{game_id}"


def get_tower_cycle_info(
    conn: sqlite3.Connection,
    game_id: str,
    now: float | None = None,
) -> tuple[int, int]:
    """Return (cycle_id, next_reset_ts_utc)."""
    now_ts = time.time() if now is None else now
    base_cycle = max(0, int((now_ts - TOWER_RESET_ANCHOR_TS) // TOWER_CYCLE_SECONDS))
    next_reset_ts = TOWER_RESET_ANCHOR_TS + (base_cycle + 1) * TOWER_CYCLE_SECONDS

    row = conn.execute(
        "SELECT value FROM bot_meta WHERE key=?",
        (_offset_meta_key(game_id),),
    ).fetchone()
    offset = int(row[0]) if (row and row[0] and str(row[0]).lstrip("-").isdigit()) else 0
    return base_cycle + offset, next_reset_ts


def bump_tower_cycle_offset(conn: sqlite3.Connection, game_id: str) -> int:
    """Admin force-reset: langsung naikkan cycle_id agar karakter diacak ulang & clear reset."""
    key = _offset_meta_key(game_id)
    row = conn.execute("SELECT value FROM bot_meta WHERE key=?", (key,)).fetchone()
    cur = int(row[0]) if (row and row[0] and str(row[0]).lstrip("-").isdigit()) else 0
    new_offset = cur + 1
    conn.execute(
        "INSERT OR REPLACE INTO bot_meta (key, value) VALUES (?, ?)",
        (key, str(new_offset)),
    )
    return new_offset


def _generate_cycle_lineup(
    chars: list[dict],
    templates: list[dict[str, Any]],
    prev_by_tower: dict[int, set[str]],
    seed: str,
) -> list[tuple[int, str, list[str]]]:
    rng = random.Random(seed)
    all_ids = [c["id"] for c in chars]
    bag: list[str] = []
    out: list[tuple[int, str, list[str]]] = []

    for tpl in templates:
        tnum = tpl["tower"]
        cnt = tpl["enemy_count"]
        prev_ids = prev_by_tower.get(tnum, set())
        chosen: list[str] = []
        attempts = 0

        while len(chosen) < cnt and attempts < 6:
            if not bag:
                bag = all_ids[:]
                rng.shuffle(bag)
            leftover: list[str] = []
            for cid in bag:
                if (
                    len(chosen) < cnt
                    and cid not in chosen
                    and (cid not in prev_ids or attempts >= 2)
                ):
                    chosen.append(cid)
                else:
                    leftover.append(cid)
            bag = leftover
            attempts += 1

        while len(chosen) < cnt:
            pool = [cid for cid in all_ids if cid not in chosen] or all_ids
            chosen.append(rng.choice(pool))

        if len(all_ids) > cnt and set(chosen) == prev_ids:
            alts = [cid for cid in all_ids if cid not in chosen]
            if alts:
                chosen[0] = rng.choice(alts)

        out.append((tnum, tpl["name"], chosen))
    return out


def ensure_tower_rotation(
    conn: sqlite3.Connection,
    game: dict,
    raw_towers: list[dict] | None = None,
    now: float | None = None,
) -> tuple[int, int, list[dict[str, Any]]]:
    game_id = game["id"]
    chars = game.get("characters", [])
    char_map = {c["id"]: c for c in chars}
    templates = get_tower_templates(raw_towers)
    cycle_id, next_reset_ts = get_tower_cycle_info(conn, game_id, now=now)

    rows = conn.execute(
        """
        SELECT tower_num, name, enemy_ids_json
        FROM tower_rotation
        WHERE game=? AND cycle_id=?
        ORDER BY tower_num ASC
        """,
        (game_id, cycle_id),
    ).fetchall()

    if len(rows) < TOWER_COUNT and chars:
        prev_row = conn.execute(
            "SELECT MAX(cycle_id) FROM tower_rotation WHERE game=? AND cycle_id < ?",
            (game_id, cycle_id),
        ).fetchone()
        prev_by_tower: dict[int, set[str]] = {}
        if prev_row and prev_row[0] is not None:
            for tnum, ejson in conn.execute(
                "SELECT tower_num, enemy_ids_json FROM tower_rotation WHERE game=? AND cycle_id=?",
                (game_id, prev_row[0]),
            ).fetchall():
                try:
                    prev_by_tower[int(tnum)] = set(json.loads(ejson))
                except (json.JSONDecodeError, TypeError):
                    pass

        generated = _generate_cycle_lineup(
            chars, templates, prev_by_tower, seed=f"{game_id}:{cycle_id}"
        )
        now_iso = datetime.now(timezone.utc).isoformat()
        for tnum, tname, enemy_ids in generated:
            conn.execute(
                """
                INSERT OR IGNORE INTO tower_rotation
                (game, cycle_id, tower_num, name, enemy_ids_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (game_id, cycle_id, tnum, tname, json.dumps(enemy_ids), now_iso),
            )
        rows = conn.execute(
            """
            SELECT tower_num, name, enemy_ids_json
            FROM tower_rotation
            WHERE game=? AND cycle_id=?
            ORDER BY tower_num ASC
            """,
            (game_id, cycle_id),
        ).fetchall()

    towers: list[dict[str, Any]] = []
    for tnum, tname, ejson in rows:
        try:
            eids = json.loads(ejson)
        except (json.JSONDecodeError, TypeError):
            eids = []
        enemy_chars = [char_map[cid] for cid in eids if cid in char_map]
        if not enemy_chars and chars:
            enemy_chars = [chars[0]]
        towers.append(
            {
                "tower": int(tnum),
                "name": tname,
                "enemy_ids": [c["id"] for c in enemy_chars],
                "enemies": enemy_chars,
            }
        )
    return cycle_id, next_reset_ts, towers


def get_season_clears(
    conn: sqlite3.Connection,
    user_id: int,
    game_id: str,
    cycle_id: int,
) -> set[tuple[int, str]]:
    rows = conn.execute(
        """
        SELECT tower_num, difficulty
        FROM tower_season_clears
        WHERE user_id=? AND game=? AND cycle_id=?
        """,
        (user_id, game_id, cycle_id),
    ).fetchall()
    return {(int(r[0]), str(r[1])) for r in rows}


def mark_tower_cleared(
    conn: sqlite3.Connection,
    user_id: int,
    game_id: str,
    cycle_id: int,
    tower_num: int,
    diff_key: str,
) -> bool:
    """Return True jika first clear di cycle 2 minggu ini."""
    now_iso = datetime.now(timezone.utc).isoformat()
    cur = conn.execute(
        """
        INSERT OR IGNORE INTO tower_season_clears
        (user_id, game, cycle_id, tower_num, difficulty, cleared_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (user_id, game_id, cycle_id, tower_num, diff_key, now_iso),
    )
    return cur.rowcount > 0


def tower_first_clear_reward(tower_num: int, diff_key: str) -> tuple[int, int]:
    cfg = TOWER_DIFFICULTIES[diff_key]
    jades = round((cfg["jade_base"] + tower_num * cfg["jade_step"]) * 0.5)
    shards = max(1, round((cfg["shard_base"] + (tower_num - 1) * cfg["shard_step"]) * 0.5))
    return int(jades), int(shards)


def tower_replay_reward(tower_num: int, diff_key: str) -> tuple[int, int]:
    cfg = TOWER_DIFFICULTIES[diff_key]
    jades = round((cfg["replay_jade_base"] + tower_num * cfg["replay_jade_step"]) * 0.5)
    shards = max(1, round(cfg["replay_shard"] * 0.5))
    return int(jades), shards


def scale_tower_enemy_stats(char: dict, tower_num: int, diff_key: str) -> dict[str, int]:
    cfg = TOWER_DIFFICULTIES[diff_key]
    t = max(1, min(TOWER_COUNT, int(tower_num)))
    t_hp = 1.0 + 0.14 * (t - 1)
    t_atk = 1.0 + 0.12 * (t - 1)
    t_def = 1.0 + 0.08 * (t - 1)
    t_spd = 1.0 + 0.01 * (t - 1)
    return {
        "hp": max(1, round(int(char["hp"]) * t_hp * cfg["hp_mult"])),
        "atk": max(1, round(int(char["atk"]) * t_atk * cfg["atk_mult"])),
        "def": max(1, round(int(char["def"]) * t_def * cfg["def_mult"])),
        "spd": max(1, round(int(char["spd"]) * t_spd * cfg["spd_mult"])),
    }


def build_tower_enemy_unit(
    unit_cls,
    char: dict,
    uid: str,
    tower_num: int,
    diff_key: str,
    abilities: dict,
):
    st = scale_tower_enemy_stats(char, tower_num, diff_key)
    ult_id = char.get("ultimate")
    ult_meta = abilities.get(ult_id, {}) if ult_id else {}
    max_en = int(ult_meta.get("energy_cost", 100))
    return unit_cls(
        uid=uid,
        name=char["name"],  # tanpa prefix agar portrait VS screen ter-load otomatis
        team="enemy",
        element=char["element"],
        max_hp=st["hp"],
        base_atk=st["atk"],
        base_def=st["def"],
        base_spd=st["spd"],
        skill_id=char.get("skill"),
        ult_id=ult_id,
        max_energy=max_en,
        weaknesses=char.get("weaknesses", []),
    )
