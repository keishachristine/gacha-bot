from __future__ import annotations

import math
import json
import re
import sqlite3
import time
from datetime import datetime, timezone

import discord
from discord.ext import commands


bot = None
DB_PATH = "gacha.db"
PREFIX = ","
DEFAULT_GAME = "hsr"
ICONS: dict = {}
connect_db = None
resolve_game = None
get_jades = None
add_jades = None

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
GUILD_CHECKIN_FUNDS = 100
GUILD_CHECKIN_COINS = 50
GUILD_CHECKIN_XP = 100
GUILD_CHECKIN_CONTRIBUTION = 100
GUILD_ACTIVITY_XP_DAILY_CAP = 100
GUILD_ACTIVITY_REWARDS = {
    "floor": {"xp": 20, "funds": 10, "coins": 5, "contribution": 10},
    "tower": {"xp": 30, "funds": 20, "coins": 10, "contribution": 20},
    "raid": {"xp": 40, "funds": 30, "coins": 15, "contribution": 30},
}
GUILD_BUFFS = {
    "atk": {"label": "ATK", "per_level": 0.02, "kind": "stat"},
    "hp": {"label": "HP", "per_level": 0.02, "kind": "stat"},
    "def": {"label": "DEF", "per_level": 0.02, "kind": "stat"},
    "spd": {"label": "SPD", "per_level": 0.02, "kind": "stat"},
    "guild_xp": {"label": "Guild XP", "per_level": 0.01, "kind": "rate"},
    "jades": {"label": "Jades", "per_level": 0.01, "kind": "rate"},
    "discount": {"label": "Upgrade Discount", "per_level": 0.02, "kind": "discount"},
    "slots": {"label": "Member Slots", "per_level": 1, "kind": "slots"},
}
GUILD_BUFF_BASE_COST = 250
GUILD_BUFF_COST_STEP = 250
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
    "checkin": "✅ Check-in",
    "level_up": "⬆️ Level Up",
    "upgrade": "🧪 Tech Upgrade",
    "tech_cap": "🧪 Tech Cap",
}

class _GuildError(Exception):
    """Controlled error so SQLite transactions automatically roll back before sending a reply."""


def init_guild_tables(conn: sqlite3.Connection) -> None:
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
    guild_cols = {row[1] for row in conn.execute("PRAGMA table_info(guilds)")}
    if "officer_upgrade" not in guild_cols:
        conn.execute("ALTER TABLE guilds ADD COLUMN officer_upgrade INTEGER NOT NULL DEFAULT 0")
    member_cols = {row[1] for row in conn.execute("PRAGMA table_info(guild_members)")}
    if "contrib_week_key" not in member_cols:
        conn.execute("ALTER TABLE guild_members ADD COLUMN contrib_week_key TEXT NOT NULL DEFAULT ''")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS guild_activity_daily (
            user_id INTEGER NOT NULL,
            day_key TEXT NOT NULL,
            activity_xp INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (user_id, day_key)
        )
    """)

def guild_capacity(level: int) -> int:
    return GUILD_BASE_CAPACITY + max(0, int(level) - 1) * GUILD_CAPACITY_PER_LEVEL


def guild_member_capacity(level: int, slot_levels: int = 0) -> int:
    return guild_capacity(level) + max(0, int(slot_levels))


def _guild_member_capacity(conn: sqlite3.Connection, guild_id: int, level: int) -> int:
    slots = _guild_buff_levels(conn, guild_id).get("slots", 0)
    return guild_member_capacity(level, slots)


def guild_xp_to_next(level: int) -> int:
    return 1_000 + 250 * max(0, int(level) - 1) ** 2


def _guild_buff_data(conn: sqlite3.Connection, guild_id: int) -> dict:
    row = conn.execute("SELECT buffs_json FROM guilds WHERE id = ?", (guild_id,)).fetchone()
    if not row:
        return {"levels": {}, "caps": {}}
    data = json.loads(row[0] or "{}")
    if not isinstance(data, dict):
        raise ValueError(f"Invalid Guild buffs data for guild #{guild_id}")
    levels = data.get("levels", {})
    caps = data.get("caps", {})
    if not isinstance(levels, dict) or not isinstance(caps, dict):
        raise ValueError(f"Invalid Guild buff levels or caps for guild #{guild_id}")
    return {"levels": levels, "caps": caps}


def _guild_buff_levels(conn: sqlite3.Connection, guild_id: int) -> dict[str, int]:
    data = _guild_buff_data(conn, guild_id)
    return {
        key: max(0, int(data["levels"].get(key, 0)))
        for key in GUILD_BUFFS
    }


def get_user_guild_buff_levels(conn: sqlite3.Connection, user_id: int) -> dict[str, int]:
    row = conn.execute(
        "SELECT guild_id FROM guild_members WHERE user_id = ?",
        (user_id,),
    ).fetchone()
    return _guild_buff_levels(conn, int(row[0])) if row else {}


def get_user_buff_levels(user_id: int) -> dict[str, int]:
    with connect_db() as conn:
        return get_user_guild_buff_levels(conn, user_id)


def get_guild_coins(conn: sqlite3.Connection, user_id: int) -> int:
    row = conn.execute(
        "SELECT guild_coins FROM guild_state WHERE user_id = ?",
        (user_id,),
    ).fetchone()
    return int(row[0]) if row else 0


def _add_guild_coins(conn: sqlite3.Connection, user_id: int, amount: int) -> int:
    conn.execute(
        """
        INSERT INTO guild_state (user_id, guild_coins, leave_cooldown_until)
        VALUES (?, ?, 0)
        ON CONFLICT(user_id) DO UPDATE SET guild_coins = guild_coins + excluded.guild_coins
        """,
        (user_id, amount),
    )
    return get_guild_coins(conn, user_id)


def apply_jades_bonus(conn: sqlite3.Connection, user_id: int, amount: int) -> int:
    levels = get_user_guild_buff_levels(conn, user_id)
    multiplier = 1.0 + GUILD_BUFFS["jades"]["per_level"] * levels.get("jades", 0)
    return max(0, round(amount * multiplier))


def apply_upgrade_discount(
    conn: sqlite3.Connection,
    user_id: int,
    amount: int,
    discount_level: int | None = None,
) -> int:
    if discount_level is None:
        discount_level = get_user_guild_buff_levels(conn, user_id).get("discount", 0)
    multiplier = 1.0 / (1.0 + GUILD_BUFFS["discount"]["per_level"] * discount_level)
    return max(1, math.ceil(amount * multiplier)) if amount > 0 else amount


def _add_guild_xp(conn: sqlite3.Connection, guild_id: int, amount: int, actor_id: int = 0) -> tuple[int, int, int]:
    row = conn.execute(
        "SELECT level, xp FROM guilds WHERE id = ?",
        (guild_id,),
    ).fetchone()
    if not row:
        raise _GuildError("Guild data not found. Please contact an admin.")
    level, xp = row
    level = int(level)
    xp = int(xp) + max(0, int(amount))
    old_level = level
    while xp >= guild_xp_to_next(level):
        xp -= guild_xp_to_next(level)
        level += 1
    conn.execute(
        "UPDATE guilds SET level = ?, xp = ? WHERE id = ?",
        (level, xp, guild_id),
    )
    if level > old_level:
        _guild_add_log(conn, guild_id, actor_id, "level_up", f"Guild reached Level {level}")
    return level, xp, level - old_level


def _add_contribution(
    conn: sqlite3.Connection,
    user_id: int,
    amount: int,
    now: int,
) -> None:
    iso = datetime.fromtimestamp(now, timezone.utc).isocalendar()
    week_key = f"{iso.year}-W{iso.week:02d}"
    row = conn.execute(
        "SELECT contrib_week_key FROM guild_members WHERE user_id = ?",
        (user_id,),
    ).fetchone()
    if not row:
        return
    if row[0] != week_key:
        conn.execute(
            """
            UPDATE guild_members
            SET contrib_weekly = ?, contrib_total = contrib_total + ?, contrib_week_key = ?
            WHERE user_id = ?
            """,
            (amount, amount, week_key, user_id),
        )
    else:
        conn.execute(
            """
            UPDATE guild_members
            SET contrib_weekly = contrib_weekly + ?, contrib_total = contrib_total + ?
            WHERE user_id = ?
            """,
            (amount, amount, user_id),
        )


def award_guild_activity(
    conn: sqlite3.Connection,
    user_id: int,
    activity: str,
    now: int | None = None,
) -> dict[str, int]:
    rewards = GUILD_ACTIVITY_REWARDS.get(activity)
    if rewards is None:
        raise ValueError(f"Unknown Guild activity: {activity}")
    member = conn.execute(
        "SELECT guild_id FROM guild_members WHERE user_id = ?",
        (user_id,),
    ).fetchone()
    if not member:
        return {"xp": 0, "funds": 0, "coins": 0, "contribution": 0}
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")

    now_ts = int(time.time()) if now is None else int(now)
    day_key = datetime.fromtimestamp(now_ts, timezone.utc).date().isoformat()
    guild_id = int(member[0])
    conn.execute(
        """
        INSERT OR IGNORE INTO guild_activity_daily (user_id, day_key, activity_xp)
        VALUES (?, ?, 0)
        """,
        (user_id, day_key),
    )
    spent_xp = int(conn.execute(
        "SELECT activity_xp FROM guild_activity_daily WHERE user_id = ? AND day_key = ?",
        (user_id, day_key),
    ).fetchone()[0])
    xp_award = min(rewards["xp"], max(0, GUILD_ACTIVITY_XP_DAILY_CAP - spent_xp))
    conn.execute(
        """
        UPDATE guild_activity_daily SET activity_xp = activity_xp + ?
        WHERE user_id = ? AND day_key = ?
        """,
        (xp_award, user_id, day_key),
    )

    levels = _guild_buff_levels(conn, guild_id)
    boosted_xp = round(xp_award * (1.0 + GUILD_BUFFS["guild_xp"]["per_level"] * levels["guild_xp"]))
    level, xp, levels_gained = _add_guild_xp(conn, guild_id, boosted_xp, user_id)
    conn.execute(
        "UPDATE guilds SET funds = funds + ? WHERE id = ?",
        (rewards["funds"], guild_id),
    )
    _add_guild_coins(conn, user_id, rewards["coins"])
    _add_contribution(conn, user_id, rewards["contribution"], now_ts)
    return {
        "xp": boosted_xp,
        "funds": rewards["funds"],
        "coins": rewards["coins"],
        "contribution": rewards["contribution"],
        "level": level,
        "guild_xp": xp,
        "levels_gained": levels_gained,
    }


def claim_guild_checkin(
    conn: sqlite3.Connection,
    user_id: int,
    now: int | None = None,
) -> dict:
    now_ts = int(time.time()) if now is None else int(now)
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    day_key = datetime.fromtimestamp(now_ts, timezone.utc).date().isoformat()
    member = conn.execute(
        """
        SELECT m.guild_id, m.last_checkin, g.name, g.tag
        FROM guild_members m JOIN guilds g ON g.id = m.guild_id
        WHERE m.user_id = ?
        """,
        (user_id,),
    ).fetchone()
    if not member:
        raise _GuildError("You are not in a guild yet.")
    guild_id, last_checkin, name, tag = member
    if last_checkin:
        last_day = datetime.fromtimestamp(int(last_checkin), timezone.utc).date().isoformat()
        if last_day == day_key:
            raise _GuildError("You have already checked in today. Check in again after `00:00 UTC`.")
    levels = _guild_buff_levels(conn, int(guild_id))
    xp_gain = round(
        GUILD_CHECKIN_XP
        * (1.0 + GUILD_BUFFS["guild_xp"]["per_level"] * levels["guild_xp"])
    )
    conn.execute(
        """
        UPDATE guild_members SET last_checkin = ?
        WHERE user_id = ? AND guild_id = ?
        """,
        (now_ts, user_id, guild_id),
    )
    conn.execute(
        "UPDATE guilds SET funds = funds + ? WHERE id = ?",
        (GUILD_CHECKIN_FUNDS, guild_id),
    )
    _add_guild_coins(conn, user_id, GUILD_CHECKIN_COINS)
    _add_contribution(conn, user_id, GUILD_CHECKIN_CONTRIBUTION, now_ts)
    level, xp, levels_gained = _add_guild_xp(conn, int(guild_id), xp_gain, user_id)
    _guild_add_log(conn, int(guild_id), user_id, "checkin", "Daily Guild check-in")
    return {
        "guild_name": name,
        "guild_tag": tag,
        "funds": GUILD_CHECKIN_FUNDS,
        "coins": GUILD_CHECKIN_COINS,
        "xp_gain": xp_gain,
        "level": level,
        "xp": xp,
        "levels_gained": levels_gained,
        "contribution": GUILD_CHECKIN_CONTRIBUTION,
    }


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


def _guild_check_cooldown(conn: sqlite3.Connection, user_id: int, target_label: str = "You") -> None:
    until = _guild_get_cooldown(conn, user_id)
    if until > int(time.time()):
        verb = "are" if target_label == "You" else "is"
        raise _GuildError(
            f"⏳ {target_label} {verb} still on guild-hopping cooldown — can join again <t:{until}:R>."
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
    """Return '[TAG]' or '' if the user does not have a guild."""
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
    """Call during admin_wipe so a guild is not left leaderless or empty."""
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
            _guild_add_log(conn, gid, 0, "transfer", f"Auto-transferred to <@{new_leader}> (admin wipe)")
        else:
            _guild_disband_tx(conn, gid)
    else:
        _guild_add_log(conn, gid, 0, "leave", f"<@{user_id}> removed (admin wipe)")


def _guild_require_member(conn: sqlite3.Connection, user_id: int, min_role: str = "member"):
    mrow = conn.execute(
        "SELECT guild_id, role, contrib_weekly, contrib_total, last_checkin, joined_at "
        "FROM guild_members WHERE user_id = ?",
        (user_id,),
    ).fetchone()
    if not mrow:
        raise _GuildError(
            f"You are not in a guild yet. Check `{PREFIX}guild list` or create one with `{PREFIX}guild create <TAG> <Name>` ({GUILD_CREATE_COST:,} Jades)."
        )
    gid, role = mrow[0], mrow[1]
    if GUILD_ROLE_RANK.get(role, 0) < GUILD_ROLE_RANK[min_role]:
        needed = "the **Leader**" if min_role == "leader" else "an **Officer** or **Leader**"
        raise _GuildError(f"🚫 This action can only be performed by {needed}.")
    grow = _guild_get_by_id(conn, gid)
    if not grow:
        raise _GuildError("Guild data not found. Please contact an admin.")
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


def _build_guild_overview_embed(
    guild_row,
    member_count: int,
    my_role: str | None = None,
    slot_levels: int = 0,
) -> discord.Embed:
    (
        gid, name, tag, leader_id, desc, color, join_mode,
        min_tower, level, xp, funds, motd, created_at,
    ) = guild_row
    cap = guild_member_capacity(level, slot_levels)
    embed = discord.Embed(
        title=f"[{tag}] {name}",
        description=desc if desc else "*No guild description yet.*",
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
    req_txt = f"Tower ≥ **{min_tower}**" if min_tower > 0 else "No requirement"
    embed.add_field(name="Join Requirement", value=req_txt, inline=True)

    if motd:
        embed.add_field(name="📌 MOTD", value=motd, inline=False)

    embed.add_field(name="Founded", value=f"<t:{created_at}:D>", inline=False)
    footer = f"Guild ID #{gid}"
    if my_role:
        footer = f"Your role: {my_role.title()} • {footer}"
    embed.set_footer(text=footer)
    return embed


def _build_guild_members_embed(
    guild_row,
    members: list,
    page: int,
    total_pages: int,
    slot_levels: int = 0,
) -> discord.Embed:
    _, name, tag, _, _, color, _, _, level, _, _, _, _ = guild_row
    cap = guild_member_capacity(level, slot_levels)
    lines = []
    start = page * GUILD_PAGE_SIZE
    for idx, (uid, role, joined_at) in enumerate(members[start : start + GUILD_PAGE_SIZE], start=start + 1):
        rlabel = GUILD_ROLE_LABEL.get(role, role)
        lines.append(f"`{idx}.` {rlabel} — <@{uid}> • <t:{joined_at}:d>")
    body = "\n".join(lines) if lines else "*No members yet.*"
    embed = discord.Embed(
        title=f"👥 Members — [{tag}] {name} ({len(members)}/{cap})",
        description=body,
        color=discord.Color(color if color is not None else GUILD_DEFAULT_COLOR),
    )
    embed.set_footer(text=f"Page {page + 1}/{max(1, total_pages)}")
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
    body = "\n".join(lines) if lines else "*No activity recorded yet.*"
    embed = discord.Embed(
        title=f"📜 Activity Log — [{tag}] {name}",
        description=body,
        color=discord.Color(color if color is not None else GUILD_DEFAULT_COLOR),
    )
    embed.set_footer(text=f"Page {page + 1}/{max(1, total_pages)} • Max {GUILD_MAX_LOGS} recent logs")
    return embed


def _fetch_hub_payload(guild_id: int, tab: str, page: int, my_role: str | None):
    with connect_db() as conn:
        grow = _guild_get_by_id(conn, guild_id)
        if not grow:
            return None, 0, 1
        slot_levels = _guild_buff_levels(conn, guild_id).get("slots", 0)
        if tab == "overview":
            cnt = _guild_count_members(conn, guild_id)
            return _build_guild_overview_embed(grow, cnt, my_role, slot_levels), 0, 1
        if tab == "tech":
            return _build_guild_tech_embed(guild_id), 0, 1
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
            return _build_guild_members_embed(grow, rows, page, total_pages, slot_levels), page, total_pages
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


def _guild_buff_effect(key: str, level: int) -> str:
    config = GUILD_BUFFS[key]
    if config["kind"] == "stat":
        return f"+{config['per_level'] * level:.0%}"
    if config["kind"] == "rate":
        return f"+{config['per_level'] * level:.0%}"
    if config["kind"] == "discount":
        discount = 1.0 - 1.0 / (1.0 + config["per_level"] * level)
        return f"{discount:.1%} effective discount"
    return f"+{level} member slot(s)"


def _build_guild_tech_embed(guild_id: int) -> discord.Embed:
    with connect_db() as conn:
        row = conn.execute(
            "SELECT name, tag, level, xp, funds, officer_upgrade FROM guilds WHERE id = ?",
            (guild_id,),
        ).fetchone()
        if not row:
            raise _GuildError("Guild data not found. Please contact an admin.")
        name, tag, level, xp, funds, officer_upgrade = row
        data = _guild_buff_data(conn, guild_id)
        levels, caps = data["levels"], data["caps"]

    lines = []
    for key, config in GUILD_BUFFS.items():
        buff_level = max(0, int(levels.get(key, 0)))
        cap = caps.get(key)
        cap_txt = str(cap) if cap is not None else "Unlimited"
        next_cost = GUILD_BUFF_BASE_COST + buff_level * GUILD_BUFF_COST_STEP
        lines.append(
            f"**{config['label']}** — Lv.{buff_level} ({_guild_buff_effect(key, buff_level)})\n"
            f"└ Cap: `{cap_txt}` • Next upgrade: `{next_cost:,}` Funds"
        )

    embed = discord.Embed(
        title=f"🧪 Guild Tech — [{tag}] {name}",
        description="\n\n".join(lines),
        color=GUILD_DEFAULT_COLOR,
    )
    embed.add_field(
        name="Guild Funds",
        value=f"`{funds:,}` • Guild Lv.{level} — `{xp:,}/{guild_xp_to_next(level):,}` XP",
        inline=False,
    )
    embed.add_field(
        name="Officer Upgrades",
        value="Enabled" if officer_upgrade else "Disabled",
        inline=True,
    )
    embed.set_footer(
        text=f"Upgrade with {PREFIX}guild upgrade <buff> • Change caps with {PREFIX}guild buffcap <buff> <number|unlimited>"
    )
    return embed


def _upgrade_guild_buff(conn: sqlite3.Connection, user_id: int, key: str) -> tuple[int, int, int]:
    if key not in GUILD_BUFFS:
        raise _GuildError(f"Unknown buff `{key}`. Use `{PREFIX}guild tech` to view available buffs.")
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    member = conn.execute(
        "SELECT guild_id, role FROM guild_members WHERE user_id = ?",
        (user_id,),
    ).fetchone()
    if not member:
        raise _GuildError("You are not in a guild yet.")
    guild_id, role = int(member[0]), member[1]
    row = conn.execute(
        "SELECT funds, buffs_json, officer_upgrade FROM guilds WHERE id = ?",
        (guild_id,),
    ).fetchone()
    if not row:
        raise _GuildError("Guild data not found. Please contact an admin.")
    funds, raw_buffs, officer_upgrade = row
    if role != "leader" and not (role == "officer" and officer_upgrade):
        raise _GuildError("Only the **Leader** or an authorized **Officer** can upgrade Guild Tech.")

    data = json.loads(raw_buffs or "{}")
    if not isinstance(data, dict):
        raise _GuildError("Guild Tech data is invalid. Please contact an admin.")
    levels = data.setdefault("levels", {})
    caps = data.setdefault("caps", {})
    if not isinstance(levels, dict) or not isinstance(caps, dict):
        raise _GuildError("Guild Tech data is invalid. Please contact an admin.")
    current = max(0, int(levels.get(key, 0)))
    cap = caps.get(key)
    if cap is not None and current >= int(cap):
        raise _GuildError(f"**{GUILD_BUFFS[key]['label']}** has reached its level cap (`{cap}`).")
    cost = GUILD_BUFF_BASE_COST + current * GUILD_BUFF_COST_STEP
    if int(funds) < cost:
        raise _GuildError(f"Not enough Guild Funds. Need `{cost:,}`, available `{int(funds):,}`.")

    levels[key] = current + 1
    conn.execute(
        "UPDATE guilds SET funds = funds - ?, buffs_json = ? WHERE id = ?",
        (cost, json.dumps(data, separators=(",", ":")), guild_id),
    )
    _guild_add_log(
        conn, guild_id, user_id, "upgrade",
        f"{GUILD_BUFFS[key]['label']} upgraded to Lv.{current + 1} (-{cost:,} Funds)",
    )
    return guild_id, current + 1, cost


class GuildTechView(discord.ui.View):
    def __init__(self, guild_id: int):
        super().__init__(timeout=180)
        self.guild_id = guild_id
        options = [
            discord.SelectOption(label=config["label"], value=key)
            for key, config in GUILD_BUFFS.items()
        ]
        select = discord.ui.Select(
            placeholder="Select a Guild Tech to upgrade...",
            min_values=1,
            max_values=1,
            options=options,
        )
        select.callback = self._on_upgrade
        self.add_item(select)

    async def _on_upgrade(self, interaction: discord.Interaction) -> None:
        key = interaction.data["values"][0]
        try:
            with connect_db() as conn:
                guild_id, level, cost = _upgrade_guild_buff(conn, interaction.user.id, key)
        except _GuildError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        embed = _build_guild_tech_embed(guild_id)
        await interaction.response.edit_message(
            content=f"{GUILD_BUFFS[key]['label']} upgraded to Level {level} for {cost:,} Guild Funds.",
            embed=embed,
            view=self,
        )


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
        self.btn_tech.style = (
            discord.ButtonStyle.primary if self.tab == "tech" else discord.ButtonStyle.secondary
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
                f"This guild panel belongs to someone else. Type `{PREFIX}guild` to view your own.",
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
                    content="This guild has been disbanded.", embed=None, view=self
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

    @discord.ui.button(label="Tech", emoji="🧪", style=discord.ButtonStyle.secondary, row=0)
    async def btn_tech(self, interaction: discord.Interaction, _: discord.ui.Button):
        await self._render(interaction, "tech", 0)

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
                       g.level, g.buffs_json, COUNT(m.user_id) AS member_cnt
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
        for idx, (_, name, tag, leader_id, mode, min_tower, level, buffs_json, mcnt) in enumerate(
            rows[start : start + GUILD_PAGE_SIZE], start=start + 1
        ):
            buffs = json.loads(buffs_json or "{}")
            levels = buffs.get("levels", {}) if isinstance(buffs, dict) else {}
            cap = guild_member_capacity(level, int(levels.get("slots", 0)))
            mlabel = GUILD_MODE_LABEL.get(mode, mode)
            req = f" • Tower ≥{min_tower}" if min_tower > 0 else ""
            lines.append(
                f"`{idx}.` **[{tag}] {name}** — `{mcnt}/{cap}` • Lv.{level} • *{mlabel}*{req}\n"
                f"  Leader: <@{leader_id}>"
            )
        embed = discord.Embed(
            title="🏰 Guild List",
            description="\n".join(lines) if lines else f"*No guilds yet. Create the first one with `{PREFIX}guild create <TAG> <Name>` ({GUILD_CREATE_COST:,} Jades).*",
            color=discord.Color(GUILD_DEFAULT_COLOR),
        )
        embed.set_footer(
            text=f"Page {page + 1}/{total_pages} • Total {len(rows)} guild(s) • Use {PREFIX}guild join <TAG>"
        )
        return embed, page, total_pages

    def sync_buttons(self) -> None:
        self.btn_prev.disabled = self.total_pages <= 1 or self.page <= 0
        self.btn_next.disabled = self.total_pages <= 1 or self.page >= self.total_pages - 1

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("Only the command invoker can navigate.", ephemeral=True)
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
    def __init__(self, author_id: int, on_confirm, confirm_label: str = "Confirm"):
        super().__init__(timeout=60)
        self.author_id = author_id
        self.on_confirm = on_confirm
        self.used = False
        self.message: discord.Message | None = None
        self.btn_confirm.label = confirm_label

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("Only the command invoker can press this button.", ephemeral=True)
            return False
        if self.used:
            await interaction.response.defer()
            return False
        return True

    def _disable_all(self) -> None:
        for child in self.children:
            child.disabled = True

    @discord.ui.button(label="Confirm", style=discord.ButtonStyle.danger)
    async def btn_confirm(self, interaction: discord.Interaction, _: discord.ui.Button):
        self.used = True
        self._disable_all()
        msg = self.on_confirm()
        await interaction.response.edit_message(content=msg, embed=None, view=self)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def btn_cancel(self, interaction: discord.Interaction, _: discord.ui.Button):
        self.used = True
        self._disable_all()
        await interaction.response.edit_message(content="Cancelled.", embed=None, view=self)

    async def on_timeout(self) -> None:
        if self.used:
            return
        self.used = True
        self._disable_all()
        if self.message:
            try:
                await self.message.edit(content="Confirmation timed out — cancelled.", view=self)
            except discord.HTTPException:
                pass


async def _open_guild_hub(ctx: commands.Context, query: str | None = None) -> None:
    with connect_db() as conn:
        _guild_prune_expired_requests(conn)
        my_guild_coins = get_guild_coins(conn, ctx.author.id)
        if query:
            grow = _guild_find_by_query(conn, query)
            if not grow:
                await_msg = f"Guild `{query}` not found. Check `{PREFIX}guild list`."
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
                    extra.append(f"📩 You have **{inv_cnt}** active invite(s) — check `{PREFIX}guild invites`.")
                if cd > int(time.time()):
                    extra.append(f"⏳ Guild-hopping cooldown ends <t:{cd}:R>.")
                await_msg = (
                    "You are not in a guild yet.\n"
                    f"• View list: `{PREFIX}guild list`\n"
                    f"• Join: `{PREFIX}guild join <TAG or Name>`\n"
                    f"• Create new: `{PREFIX}guild create <TAG> <Guild Name>` ({GUILD_CREATE_COST:,} Jades)."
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
    embed.add_field(
        name="Your Guild Coins",
        value=f"`{my_guild_coins:,}`",
        inline=True,
    )
    view = GuildHubView(ctx.author.id, gid, is_member=is_member, my_role=my_role)
    view.page, view.total_pages = page, total_pages
    msg = await ctx.send(embed=embed, view=view)
    view.message = msg


async def guild_group(ctx: commands.Context, *, query: str | None = None):
    if ctx.invoked_subcommand is not None:
        return
    await _open_guild_hub(ctx, query=query)


async def guild_info(ctx: commands.Context, *, query: str):
    await _open_guild_hub(ctx, query=query)


async def guild_checkin(ctx: commands.Context):
    try:
        with connect_db() as conn:
            result = claim_guild_checkin(conn, ctx.author.id)
    except _GuildError as exc:
        await ctx.send(str(exc))
        return

    level_up = f" • Level up! Guild is now Level {result['level']}." if result["levels_gained"] else ""
    await ctx.send(
        f"✅ Daily check-in complete for **[{result['guild_tag']}] {result['guild_name']}**!\n"
        f"Rewards: **+{result['funds']:,} Funds**, **+{result['coins']:,} Guild Coins**, "
        f"**+{result['xp_gain']:,} Guild XP**, **+{result['contribution']:,} Contribution**."
        f"{level_up}"
    )


async def guild_tech(ctx: commands.Context):
    try:
        with connect_db() as conn:
            mrow, _ = _guild_require_member(conn, ctx.author.id)
            guild_id = int(mrow[0])
        embed = _build_guild_tech_embed(guild_id)
    except _GuildError as exc:
        await ctx.send(str(exc))
        return
    await ctx.send(embed=embed, view=GuildTechView(guild_id))


async def guild_upgrade(ctx: commands.Context, *, buff: str | None = None):
    if not buff:
        await ctx.send(f"Usage: `{PREFIX}guild upgrade <buff>` — see `{PREFIX}guild tech`.")
        return
    key = buff.strip().lower().replace("-", "_").replace(" ", "_")
    try:
        with connect_db() as conn:
            _, level, cost = _upgrade_guild_buff(conn, ctx.author.id, key)
    except _GuildError as exc:
        await ctx.send(str(exc))
        return
    await ctx.send(
        f"🧪 **{GUILD_BUFFS[key]['label']}** upgraded to Level **{level}** "
        f"for **{cost:,} Guild Funds**. View `{PREFIX}guild tech` for the updated tree."
    )


async def guild_buffcap(ctx: commands.Context, buff: str | None = None, cap: str | None = None):
    if not buff or cap is None:
        await ctx.send(f"Usage: `{PREFIX}guild buffcap <buff> <level|unlimited>`.")
        return
    key = buff.strip().lower().replace("-", "_").replace(" ", "_")
    if key not in GUILD_BUFFS:
        await ctx.send(f"Unknown buff `{key}`. View `{PREFIX}guild tech` for available buffs.")
        return
    raw_cap = cap.strip()
    cap_value = None
    if raw_cap.lower() not in ("unlimited", "none", "off"):
        if not raw_cap.isdigit():
            await ctx.send("The cap must be a non-negative whole number or `unlimited`.")
            return
        cap_value = int(raw_cap)

    try:
        with connect_db() as conn:
            _guild_begin(conn)
            mrow, _ = _guild_require_member(conn, ctx.author.id, "leader")
            guild_id = int(mrow[0])
            data = _guild_buff_data(conn, guild_id)
            current = max(0, int(data["levels"].get(key, 0)))
            if cap_value is not None and cap_value < current:
                raise _GuildError(f"The cap cannot be lower than the current level (`{current}`).")
            data["caps"][key] = cap_value
            conn.execute(
                "UPDATE guilds SET buffs_json = ? WHERE id = ?",
                (json.dumps(data, separators=(",", ":")), guild_id),
            )
            cap_label = str(cap_value) if cap_value is not None else "Unlimited"
            _guild_add_log(conn, guild_id, ctx.author.id, "tech_cap", f"{GUILD_BUFFS[key]['label']} cap → {cap_label}")
    except _GuildError as exc:
        await ctx.send(str(exc))
        return
    await ctx.send(f"⚙️ **{GUILD_BUFFS[key]['label']}** level cap set to **{cap_label}**.")


async def guild_create(ctx: commands.Context, tag: str | None = None, *, name: str | None = None):
    if not tag or not name:
        await ctx.send(
            f"Usage: `{PREFIX}guild create <TAG> <Guild Name>`\n"
            f"Cost: {ICONS['jade']} **`{GUILD_CREATE_COST:,}`** Stellar Jades\n"
            f"Example: `{PREFIX}guild create AST Astral Knights` *(TAG: 2–5 letters/numbers, name: 3–24 characters)*."
        )
        return

    clean_tag = _guild_clean_tag(tag)
    clean_name = _guild_clean_text(name, GUILD_NAME_MAX + 1)
    if not GUILD_TAG_RE.match(clean_tag):
        await ctx.send(f"TAG must be **{GUILD_TAG_MIN}–{GUILD_TAG_MAX}** letters/numbers with no spaces (example: `AST`).")
        return
    if not (GUILD_NAME_MIN <= len(clean_name) <= GUILD_NAME_MAX):
        await ctx.send(f"Guild name must be **{GUILD_NAME_MIN}–{GUILD_NAME_MAX}** characters.")
        return

    game = resolve_game(DEFAULT_GAME)
    game_id = game["id"] if game else DEFAULT_GAME

    try:
        with connect_db() as conn:
            _guild_begin(conn)
            if conn.execute(
                "SELECT 1 FROM guild_members WHERE user_id = ?", (ctx.author.id,)
            ).fetchone():
                raise _GuildError(f"You are already in a guild. Leave first with `{PREFIX}guild leave`.")
            _guild_check_cooldown(conn, ctx.author.id)

            jades = get_jades(conn, ctx.author.id, game_id)
            if jades < GUILD_CREATE_COST:
                raise _GuildError(
                    f"Not enough Stellar Jades to create a guild! "
                    f"Need {ICONS['jade']} **`{GUILD_CREATE_COST:,}`**, "
                    f"you have {ICONS['jade']} **`{jades:,}`**."
                )

            now = int(time.time())
            try:
                cur = conn.execute(
                    "INSERT INTO guilds (name, tag, leader_id, created_at) VALUES (?, ?, ?, ?)",
                    (clean_name, clean_tag, ctx.author.id, now),
                )
            except sqlite3.IntegrityError:
                raise _GuildError("That guild name or TAG is already taken. Please choose another.")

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
                f"[{clean_tag}] {clean_name} (-{GUILD_CREATE_COST:,} Jades)",
            )
    except _GuildError as exc:
        await ctx.send(str(exc))
        return

    await ctx.send(
        f"🏰 Guild **[{clean_tag}] {clean_name}** created! "
        f"Cost: {ICONS['jade']} **`-{GUILD_CREATE_COST:,}`** Stellar Jades *(remaining: **`{rem_jades:,}`**)*.\n"
        f"Open the hub with `{PREFIX}guild` or configure settings with `{PREFIX}guild set`."
    )


async def guild_list(ctx: commands.Context, page: int = 1):
    embed, cur_page, total_pages = GuildListView.build_embed(max(0, page - 1))
    view = GuildListView(ctx.author.id, page=cur_page)
    view.total_pages = total_pages
    view.sync_buttons()
    msg = await ctx.send(embed=embed, view=view)
    view.message = msg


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


async def guild_join(ctx: commands.Context, *, query: str):
    try:
        with connect_db() as conn:
            _guild_begin(conn)
            _guild_prune_expired_requests(conn)
            if conn.execute(
                "SELECT 1 FROM guild_members WHERE user_id = ?", (ctx.author.id,)
            ).fetchone():
                raise _GuildError("You are already in a guild.")
            _guild_check_cooldown(conn, ctx.author.id)
            grow = _guild_find_by_query(conn, query)
            if not grow:
                raise _GuildError(f"Guild `{query}` not found. Check `{PREFIX}guild list`.")
            gid, name, tag, _, _, _, join_mode, min_tower, level, *_ = grow

            has_invite = conn.execute(
                "SELECT 1 FROM guild_requests WHERE guild_id = ? AND user_id = ? AND kind = 'invite'",
                (gid, ctx.author.id),
            ).fetchone()

            if min_tower > 0 and not has_invite:
                ht = _guild_get_user_highest_tower(conn, ctx.author.id)
                if ht < min_tower:
                    raise _GuildError(
                        f"Entry requirement for **[{tag}] {name}** is Tower ≥ **{min_tower}** (your highest: `{ht}`)."
                    )

            cap = _guild_member_capacity(conn, gid, level)
            if _guild_count_members(conn, gid) >= cap:
                raise _GuildError(f"Guild **[{tag}] {name}** is full (`{cap}/{cap}`).")

            now = int(time.time())
            if join_mode == "open" or has_invite:
                conn.execute(
                    "INSERT INTO guild_members (user_id, guild_id, role, joined_at) VALUES (?, ?, 'member', ?)",
                    (ctx.author.id, gid, now),
                )
                conn.execute("DELETE FROM guild_requests WHERE user_id = ?", (ctx.author.id,))
                action = "accept" if has_invite else "join"
                _guild_add_log(conn, gid, ctx.author.id, action, f"Joined [{tag}] {name}")
                reply = f"🎉 You have joined **[{tag}] {name}**! Check `{PREFIX}guild`."
            elif join_mode == "approval":
                conn.execute(
                    "INSERT OR REPLACE INTO guild_requests (guild_id, user_id, kind, created_at) VALUES (?, ?, 'request', ?)",
                    (gid, ctx.author.id, now),
                )
                _guild_add_log(conn, gid, ctx.author.id, "request", "Submitted a join request")
                reply = f"📨 Join request sent to **[{tag}] {name}**! Waiting for an Officer/Leader to approve."
            else:
                raise _GuildError(f"Guild **[{tag}] {name}** is **Invite-only**.")
    except _GuildError as exc:
        await ctx.send(str(exc))
        return

    await ctx.send(reply)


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
                        f"You are the **Leader**. Transfer leadership first via `{PREFIX}guild transfer @member`, "
                        f"or disband via `{PREFIX}guild disband`."
                    )
                need_confirm = True
            else:
                _guild_begin(conn)
                conn.execute("DELETE FROM guild_members WHERE user_id = ?", (ctx.author.id,))
                until = _guild_set_cooldown(conn, ctx.author.id)
                _guild_add_log(conn, gid, ctx.author.id, "leave", "Left the guild")
                need_confirm = False
    except _GuildError as exc:
        await ctx.send(str(exc))
        return

    if not need_confirm:
        await ctx.send(
            f"📤 You have left **[{tag}] {name}**. "
            f"Your cooldown to join a new guild ends <t:{until}:R>."
        )
        return

    def _confirm_disband_solo() -> str:
        try:
            with connect_db() as conn:
                _guild_begin(conn)
                m, g = _guild_require_member(conn, ctx.author.id, "leader")
                if _guild_count_members(conn, m[0]) > 1:
                    raise _GuildError("Another member has already joined — cannot disband via `leave`.")
                _guild_disband_tx(conn, m[0])
                until_ts = _guild_set_cooldown(conn, ctx.author.id)
                return f"💥 Guild **[{g[2]}] {g[1]}** has been disbanded. Cooldown to join a new guild ends <t:{until_ts}:R>."
        except _GuildError as e:
            return str(e)

    view = GuildConfirmView(ctx.author.id, _confirm_disband_solo, confirm_label="Leave & Disband")
    msg = await ctx.send(
        f"⚠️ You are the only member of **[{tag}] {name}**. Leaving will **permanently disband the guild** and trigger a 24-hour cooldown.",
        view=view,
    )
    view.message = msg


async def guild_invite(ctx: commands.Context, member: discord.Member):
    if member.bot:
        await ctx.send("Cannot invite bots to a guild.")
        return
    if member.id == ctx.author.id:
        await ctx.send("You cannot invite yourself.")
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
                raise _GuildError(f"{member.display_name} is already in a guild.")
            _guild_check_cooldown(conn, member.id, target_label=member.display_name)
            cap = _guild_member_capacity(conn, gid, level)
            if _guild_count_members(conn, gid) >= cap:
                raise _GuildError(f"Guild is full (`{cap}/{cap}`).")
            now = int(time.time())
            conn.execute(
                "INSERT OR REPLACE INTO guild_requests (guild_id, user_id, kind, created_at) VALUES (?, ?, 'invite', ?)",
                (gid, member.id, now),
            )
            _guild_add_log(conn, gid, ctx.author.id, "invite", f"Invited <@{member.id}>")
    except _GuildError as exc:
        await ctx.send(str(exc))
        return

    await ctx.send(
        f"📩 {member.mention} has been invited to **[{tag}] {name}**! "
        f"Accept with `{PREFIX}guild accept {tag}` (or `{PREFIX}guild decline {tag}`)."
    )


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
        f"• **[{tag}] {name}** — <t:{ts}:R> *(awaiting approval)*"
        for tag, name, kind, ts in rows if kind == "request"
    ]
    embed = discord.Embed(
        title="📩 Your Guild Invites & Requests",
        color=discord.Color(GUILD_DEFAULT_COLOR),
    )
    embed.add_field(
        name="Incoming Invites",
        value="\n".join(inv_lines) if inv_lines else "*No invites.*",
        inline=False,
    )
    embed.add_field(
        name="Sent Requests",
        value="\n".join(req_lines) if req_lines else "*No pending requests.*",
        inline=False,
    )
    await ctx.send(embed=embed)


async def guild_accept(ctx: commands.Context, *, query: str):
    try:
        with connect_db() as conn:
            _guild_begin(conn)
            _guild_prune_expired_requests(conn)
            if conn.execute(
                "SELECT 1 FROM guild_members WHERE user_id = ?", (ctx.author.id,)
            ).fetchone():
                raise _GuildError("You are already in a guild.")
            _guild_check_cooldown(conn, ctx.author.id)
            grow = _guild_find_by_query(conn, query)
            if not grow:
                raise _GuildError(f"Guild `{query}` not found.")
            gid, name, tag, _, _, _, _, _, level, *_ = grow
            inv = conn.execute(
                "SELECT 1 FROM guild_requests WHERE guild_id = ? AND user_id = ? AND kind = 'invite'",
                (gid, ctx.author.id),
            ).fetchone()
            if not inv:
                raise _GuildError(f"No active invite from **[{tag}] {name}**.")
            cap = _guild_member_capacity(conn, gid, level)
            if _guild_count_members(conn, gid) >= cap:
                raise _GuildError(f"Guild **[{tag}] {name}** is full (`{cap}/{cap}`).")
            now = int(time.time())
            conn.execute(
                "INSERT INTO guild_members (user_id, guild_id, role, joined_at) VALUES (?, ?, 'member', ?)",
                (ctx.author.id, gid, now),
            )
            conn.execute("DELETE FROM guild_requests WHERE user_id = ?", (ctx.author.id,))
            _guild_add_log(conn, gid, ctx.author.id, "accept", "Accepted guild invite")
    except _GuildError as exc:
        await ctx.send(str(exc))
        return

    await ctx.send(f"🎉 Welcome to **[{tag}] {name}**! Check `{PREFIX}guild`.")


async def guild_decline(ctx: commands.Context, *, query: str):
    try:
        with connect_db() as conn:
            _guild_begin(conn)
            grow = _guild_find_by_query(conn, query)
            if not grow:
                raise _GuildError(f"Guild `{query}` not found.")
            gid, name, tag = grow[0], grow[1], grow[2]
            cur = conn.execute(
                "DELETE FROM guild_requests WHERE guild_id = ? AND user_id = ? AND kind = 'invite'",
                (gid, ctx.author.id),
            )
            if cur.rowcount == 0:
                raise _GuildError(f"No invite from **[{tag}] {name}**.")
    except _GuildError as exc:
        await ctx.send(str(exc))
        return

    await ctx.send(f"Declined the invite from **[{tag}] {name}**.")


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
        title=f"📨 Join Requests — [{grow[2]}] {grow[1]}",
        description="\n".join(lines) if lines else "*No pending join requests.*",
        color=discord.Color(grow[5] if grow[5] is not None else GUILD_DEFAULT_COLOR),
    )
    embed.set_footer(text=f"Approve: {PREFIX}guild approve @user • Reject: {PREFIX}guild reject @user")
    await ctx.send(embed=embed)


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
                raise _GuildError(f"No pending request from {member.display_name}.")
            if conn.execute(
                "SELECT 1 FROM guild_members WHERE user_id = ?", (member.id,)
            ).fetchone():
                conn.execute("DELETE FROM guild_requests WHERE user_id = ?", (member.id,))
                raise _GuildError(f"{member.display_name} is already in another guild.")
            _guild_check_cooldown(conn, member.id, target_label=member.display_name)
            cap = _guild_member_capacity(conn, gid, level)
            if _guild_count_members(conn, gid) >= cap:
                raise _GuildError(f"Guild is full (`{cap}/{cap}`).")
            now = int(time.time())
            conn.execute(
                "INSERT INTO guild_members (user_id, guild_id, role, joined_at) VALUES (?, ?, 'member', ?)",
                (member.id, gid, now),
            )
            conn.execute("DELETE FROM guild_requests WHERE user_id = ?", (member.id,))
            _guild_add_log(conn, gid, ctx.author.id, "approve", f"Approved <@{member.id}>")
    except _GuildError as exc:
        await ctx.send(str(exc))
        return

    await ctx.send(f"✅ {member.mention} has been accepted into **[{tag}] {name}**!")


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
                raise _GuildError(f"No pending request from {member.display_name}.")
            _guild_add_log(conn, gid, ctx.author.id, "reject", f"Rejected <@{member.id}>")
    except _GuildError as exc:
        await ctx.send(str(exc))
        return

    await ctx.send(f"❌ Join request from **{member.display_name}** has been rejected.")


async def guild_kick(ctx: commands.Context, member: discord.Member):
    if member.id == ctx.author.id:
        await ctx.send(f"You cannot kick yourself — use `{PREFIX}guild leave`.")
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
                raise _GuildError(f"{member.display_name} is not a member of this guild.")
            if GUILD_ROLE_RANK.get(trow[0], 0) >= GUILD_ROLE_RANK[my_role]:
                raise _GuildError("You cannot kick a member with an equal or higher role.")
            conn.execute("DELETE FROM guild_members WHERE user_id = ?", (member.id,))
            until = _guild_set_cooldown(conn, member.id)
            _guild_add_log(conn, gid, ctx.author.id, "kick", f"Kicked <@{member.id}>")
    except _GuildError as exc:
        await ctx.send(str(exc))
        return

    await ctx.send(
        f"👢 **{member.display_name}** has been kicked from **[{grow[2]}] {grow[1]}** "
        f"(rejoin cooldown ends <t:{until}:R>)."
    )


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
                raise _GuildError(f"{member.display_name} is not a member of this guild.")
            if trow[0] != "member":
                raise _GuildError(
                    f"{member.display_name} already holds the **{trow[0].title()}** role. "
                    f"To transfer leadership, use `{PREFIX}guild transfer @user`."
                )
            conn.execute(
                "UPDATE guild_members SET role = 'officer' WHERE user_id = ? AND guild_id = ?",
                (member.id, gid),
            )
            _guild_add_log(conn, gid, ctx.author.id, "promote", f"<@{member.id}> → Officer")
    except _GuildError as exc:
        await ctx.send(str(exc))
        return

    await ctx.send(f"⬆️ {member.mention} has been promoted to **Officer**!")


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
                raise _GuildError(f"{member.display_name} is not a member of this guild.")
            if trow[0] != "officer":
                raise _GuildError(f"{member.display_name} is not an Officer.")
            conn.execute(
                "UPDATE guild_members SET role = 'member' WHERE user_id = ? AND guild_id = ?",
                (member.id, gid),
            )
            _guild_add_log(conn, gid, ctx.author.id, "demote", f"<@{member.id}> → Member")
    except _GuildError as exc:
        await ctx.send(str(exc))
        return

    await ctx.send(f"⬇️ **{member.display_name}** has been demoted to **Member**.")


async def guild_transfer(ctx: commands.Context, member: discord.Member):
    if member.id == ctx.author.id:
        await ctx.send("You are already the Leader.")
        return
    try:
        with connect_db() as conn:
            mrow, grow = _guild_require_member(conn, ctx.author.id, "leader")
            trow = conn.execute(
                "SELECT 1 FROM guild_members WHERE user_id = ? AND guild_id = ?",
                (member.id, mrow[0]),
            ).fetchone()
            if not trow:
                raise _GuildError(f"{member.display_name} is not a member of this guild.")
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
                    raise _GuildError(f"{member.display_name} is no longer in this guild.")
                conn.execute("UPDATE guild_members SET role = 'officer' WHERE user_id = ?", (ctx.author.id,))
                conn.execute("UPDATE guild_members SET role = 'leader' WHERE user_id = ?", (member.id,))
                conn.execute("UPDATE guilds SET leader_id = ? WHERE id = ?", (member.id, m[0]))
                _guild_add_log(conn, m[0], ctx.author.id, "transfer", f"Leadership transferred to <@{member.id}>")
                return f"👑 Leadership of **[{g[2]}] {g[1]}** has been transferred to <@{member.id}>! Your role is now **Officer**."
        except _GuildError as e:
            return str(e)

    view = GuildConfirmView(ctx.author.id, _do_transfer, confirm_label="Transfer Leader")
    msg = await ctx.send(
        f"⚠️ Are you sure you want to transfer leadership of **[{grow[2]}] {grow[1]}** to **{member.display_name}**? You will be demoted to Officer.",
        view=view,
    )
    view.message = msg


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
                    f"💥 Guild **[{g[2]}] {g[1]}** has been disbanded. "
                    f"Other members can join a new guild immediately; Leader cooldown ends <t:{until_ts}:R>."
                )
        except _GuildError as e:
            return str(e)

    view = GuildConfirmView(ctx.author.id, _do_disband, confirm_label="Disband Guild")
    msg = await ctx.send(
        f"⚠️ **Warning!** Disbanding **[{grow[2]}] {grow[1]}** will remove all **{cnt}** member(s) and permanently delete all logs.",
        view=view,
    )
    view.message = msg


async def guild_motd(ctx: commands.Context, *, text: str | None = None):
    try:
        with connect_db() as conn:
            if text is None:
                _, grow = _guild_require_member(conn, ctx.author.id, "member")
                cur_motd = grow[11]
                reply = (
                    f"📌 **MOTD [{grow[2]}] {grow[1]}:**\n{cur_motd}"
                    if cur_motd
                    else f"No MOTD has been set yet. Use `{PREFIX}guild motd <message>`."
                )
            else:
                _guild_begin(conn)
                mrow, _ = _guild_require_member(conn, ctx.author.id, "officer")
                if text.strip().lower() in ("clear", "reset", "none", "off"):
                    new_motd = ""
                    log_detail = "Cleared MOTD"
                    reply = "📌 Guild MOTD cleared."
                else:
                    new_motd = _guild_clean_text(text, GUILD_MOTD_MAX)
                    log_detail = new_motd[:100]
                    reply = f"📌 MOTD updated:\n{new_motd}"
                conn.execute("UPDATE guilds SET motd = ? WHERE id = ?", (new_motd, mrow[0]))
                _guild_add_log(conn, mrow[0], ctx.author.id, "motd", log_detail)
    except _GuildError as exc:
        await ctx.send(str(exc))
        return

    await ctx.send(reply)


async def guild_set(ctx: commands.Context, option: str | None = None, *, value: str | None = None):
    if not option or value is None:
        await ctx.send(
            f"Guild settings (`{PREFIX}guild set <option> <value>`):\n"
            "• `desc <text|clear>` — guild description (max 200 chars)\n"
            "• `mode <open|approval|invite>` — join mode\n"
            "• `color <#RRGGBB>` — embed color\n"
            "• `mintower <0-12>` — minimum Tower floor requirement\n"
            "• `officer-upgrade <on|off>` — allow Officers to upgrade Guild Tech\n"
            "• `name <new name>` — change guild name\n"
            "• `tag <new TAG>` — change guild TAG (2–5 chars)"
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
                detail = "Description updated" if new_val else "Description cleared"
            elif opt == "mode":
                mode = raw.lower()
                if mode not in GUILD_JOIN_MODES:
                    raise _GuildError("Mode must be one of: `open`, `approval`, `invite`.")
                conn.execute("UPDATE guilds SET join_mode = ? WHERE id = ?", (mode, gid))
                detail = f"Mode → {GUILD_MODE_LABEL[mode]}"
            elif opt == "color":
                parsed = _guild_parse_color(raw)
                if parsed is None:
                    raise _GuildError("Invalid color format. Use a hex code like `#D4AF37`.")
                conn.execute("UPDATE guilds SET color = ? WHERE id = ?", (parsed, gid))
                detail = f"Color → #{parsed:06X}"
            elif opt == "mintower":
                if not raw.isdigit():
                    raise _GuildError("Enter a Tower floor number (`0` for no requirement).")
                lv = max(0, min(12, int(raw)))
                conn.execute("UPDATE guilds SET min_tower = ? WHERE id = ?", (lv, gid))
                detail = f"Tower requirement → {lv}" if lv > 0 else "Tower requirement removed"
            elif opt in ("officer-upgrade", "officer_upgrade"):
                setting = raw.lower()
                if setting not in ("on", "off", "true", "false", "yes", "no"):
                    raise _GuildError("Use `on` or `off` for the Officer upgrade permission.")
                enabled = setting in ("on", "true", "yes")
                conn.execute("UPDATE guilds SET officer_upgrade = ? WHERE id = ?", (int(enabled), gid))
                detail = f"Officer Guild Tech upgrades {'enabled' if enabled else 'disabled'}"
            elif opt == "name":
                clean_name = _guild_clean_text(raw, GUILD_NAME_MAX + 1)
                if not (GUILD_NAME_MIN <= len(clean_name) <= GUILD_NAME_MAX):
                    raise _GuildError(f"Guild name must be {GUILD_NAME_MIN}–{GUILD_NAME_MAX} characters.")
                try:
                    conn.execute("UPDATE guilds SET name = ? WHERE id = ?", (clean_name, gid))
                except sqlite3.IntegrityError:
                    raise _GuildError("That guild name is already taken by another guild.")
                detail = f"Name → {clean_name}"
            elif opt == "tag":
                clean_tag = _guild_clean_tag(raw)
                if not GUILD_TAG_RE.match(clean_tag):
                    raise _GuildError(f"TAG must be {GUILD_TAG_MIN}–{GUILD_TAG_MAX} letters/numbers.")
                try:
                    conn.execute("UPDATE guilds SET tag = ? WHERE id = ?", (clean_tag, gid))
                except sqlite3.IntegrityError:
                    raise _GuildError("That TAG is already taken by another guild.")
                detail = f"TAG → [{clean_tag}]"
            else:
                raise _GuildError(f"Unknown option `{opt}`. Type `{PREFIX}guild set` to see the list of options.")

            _guild_add_log(conn, gid, ctx.author.id, "settings", detail)
    except _GuildError as exc:
        await ctx.send(str(exc))
        return

    await ctx.send(f"⚙️ Settings updated: **{detail}**.")



def configure_guild_system(*, bot, db_path: str, prefix: str, default_game: str,
                           icons: dict, connect_db, resolve_game, get_jades, add_jades) -> None:
    globals().update({
        "bot": bot,
        "DB_PATH": db_path,
        "PREFIX": prefix,
        "DEFAULT_GAME": default_game,
        "ICONS": icons,
        "connect_db": connect_db,
        "resolve_game": resolve_game,
        "get_jades": get_jades,
        "add_jades": add_jades,
    })

    group = bot.group(name="guild", aliases=["g"], invoke_without_command=True)(guild_group)
    registrations = (
        ("info", "guild_info", {}),
        ("checkin", "guild_checkin", {"aliases": ["check-in"]}),
        ("tech", "guild_tech", {}),
        ("upgrade", "guild_upgrade", {}),
        ("buffcap", "guild_buffcap", {}),
        ("create", "guild_create", {}),
        ("list", "guild_list", {}),
        ("logs", "guild_logs", {"aliases": ["log"]}),
        ("join", "guild_join", {}),
        ("leave", "guild_leave", {}),
        ("invite", "guild_invite", {}),
        ("invites", "guild_invites", {}),
        ("accept", "guild_accept", {}),
        ("decline", "guild_decline", {}),
        ("requests", "guild_requests", {"aliases": ["reqs"]}),
        ("approve", "guild_approve", {}),
        ("reject", "guild_reject", {}),
        ("kick", "guild_kick", {}),
        ("promote", "guild_promote", {}),
        ("demote", "guild_demote", {}),
        ("transfer", "guild_transfer", {}),
        ("disband", "guild_disband", {}),
        ("motd", "guild_motd", {}),
        ("set", "guild_set", {}),
    )
    for command_name, function_name, options in registrations:
        group.command(name=command_name, **options)(globals()[function_name])
    globals()["guild_group"] = group
