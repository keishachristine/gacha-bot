from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Callable

import discord

# ============================================================
# Fixed Quest Definitions (Daily & Weekly)
# ============================================================

DAILY_QUESTS: list[dict] = [
    {
        "id": "d_daily_claim",
        "metric": "daily_claim",
        "title": "Claim `!daily` today",
        "target": 1,
        "jades": 40,
        "shards": 3,
    },
    {
        "id": "d_floor_win",
        "metric": "floor_win",
        "title": "Win 2× Floor battles (first clear / replay)",
        "target": 2,
        "jades": 80,
        "shards": 4,
    },
    {
        "id": "d_tower_win",
        "metric": "tower_win",
        "title": "Win 1× Tower battle (first clear / replay)",
        "target": 1,
        "jades": 80,
        "shards": 5,
    },
    {
        "id": "d_raid_attack",
        "metric": "raid_attack",
        "title": "Attack a Raid Boss 1×",
        "target": 1,
        "jades": 80,
        "shards": 5,
    },
    {
        "id": "d_invest_action",
        "metric": "invest_action",
        "title": "Do 1× Pull, Level Up, or Ascend",
        "target": 1,
        "jades": 60,
        "shards": 3,
    },
]

WEEKLY_QUESTS: list[dict] = [
    {
        "id": "w_daily_claim",
        "metric": "daily_claim",
        "title": "Claim `!daily` on 5 days",
        "target": 5,
        "jades": 200,
        "shards": 15,
    },
    {
        "id": "w_battle_win",
        "metric": "battle_win",
        "title": "Win 15× Battles (Floor / Tower)",
        "target": 15,
        "jades": 240,
        "shards": 20,
    },
    {
        "id": "w_tower_win",
        "metric": "tower_win",
        "title": "Win 5× Tower battles",
        "target": 5,
        "jades": 200,
        "shards": 20,
    },
    {
        "id": "w_raid_attack",
        "metric": "raid_attack",
        "title": "Attack a Raid Boss 7×",
        "target": 7,
        "jades": 240,
        "shards": 25,
    },
    {
        "id": "w_raid_clear",
        "metric": "raid_clear",
        "title": "Help defeat 2× Raid Bosses (damage > 0)",
        "target": 2,
        "jades": 320,
        "shards": 25,
    },
    {
        "id": "w_pull_count",
        "metric": "pull_count",
        "title": "Perform 20× Pulls",
        "target": 20,
        "jades": 200,
        "shards": 15,
    },
]

QUEST_BONUS: dict[str, dict] = {
    "daily": {"id": "d_bonus", "threshold": 4, "jades": 160, "shards": 10},
    "weekly": {"id": "w_bonus", "threshold": 5, "jades": 480, "shards": 40},
}

ALL_QUESTS_BY_PERIOD: dict[str, list[dict]] = {
    "daily": DAILY_QUESTS,
    "weekly": WEEKLY_QUESTS,
}


# ============================================================
# Schema & UTC Period Helpers
# ============================================================

def init_quest_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS user_quests (
            user_id    INTEGER NOT NULL,
            game       TEXT    NOT NULL,
            quest_id   TEXT    NOT NULL,
            period_key TEXT    NOT NULL,
            progress   INTEGER NOT NULL DEFAULT 0,
            claimed    INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (user_id, game, quest_id, period_key)
        )
        """
    )


def get_period_key(period: str, now: datetime | None = None) -> str:
    dt = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    if period == "weekly":
        iso_year, iso_week, _ = dt.isocalendar()
        return f"{iso_year}-W{iso_week:02d}"
    return dt.date().isoformat()


def next_reset_ts(period: str, now: datetime | None = None) -> int:
    dt = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    midnight = datetime(dt.year, dt.month, dt.day, tzinfo=timezone.utc)
    if period == "weekly":
        days_until_monday = 7 - dt.weekday()  # Mon=0 -> +7, Sun=6 -> +1
        return int((midnight + timedelta(days=days_until_monday)).timestamp())
    return int((midnight + timedelta(days=1)).timestamp())


# ============================================================
# Progress Tracking & Reward Claiming
# ============================================================

def track_quest(
    conn: sqlite3.Connection,
    user_id: int,
    game_id: str,
    metric: str,
    amount: int = 1,
    now: datetime | None = None,
) -> None:
    if amount <= 0:
        return
    dt = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    keys = {p: get_period_key(p, dt) for p in ("daily", "weekly")}

    for period, q_list in ALL_QUESTS_BY_PERIOD.items():
        pkey = keys[period]
        for q in q_list:
            if q["metric"] != metric:
                continue
            target = q["target"]
            init_prog = min(target, amount)
            conn.execute(
                """
                INSERT INTO user_quests (user_id, game, quest_id, period_key, progress, claimed)
                VALUES (?, ?, ?, ?, ?, 0)
                ON CONFLICT(user_id, game, quest_id, period_key) DO UPDATE SET
                    progress = MIN(?, progress + excluded.progress)
                """,
                (user_id, game_id, q["id"], pkey, init_prog, target),
            )


def get_quest_snapshot(
    conn: sqlite3.Connection,
    user_id: int,
    game_id: str,
    period: str,
    now: datetime | None = None,
) -> dict:
    period = period if period in ("daily", "weekly") else "daily"
    dt = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    pkey = get_period_key(period, dt)
    q_list = ALL_QUESTS_BY_PERIOD[period]
    bonus_cfg = QUEST_BONUS[period]

    rows = conn.execute(
        """
        SELECT quest_id, progress, claimed
        FROM user_quests
        WHERE user_id=? AND game=? AND period_key=?
        """,
        (user_id, game_id, pkey),
    ).fetchall()
    row_map = {qid: (int(prog), bool(clm)) for qid, prog, clm in rows}

    items: list[dict] = []
    done_count = 0
    claimable_quests = 0
    pending_jades = 0
    pending_shards = 0

    for q in q_list:
        raw_prog, claimed = row_map.get(q["id"], (0, False))
        prog = min(q["target"], max(0, raw_prog))
        done = prog >= q["target"]
        claimable = done and not claimed

        if done:
            done_count += 1
        if claimable:
            claimable_quests += 1
            pending_jades += q["jades"]
            pending_shards += q["shards"]

        items.append(
            {
                **q,
                "progress": prog,
                "done": done,
                "claimed": claimed,
                "claimable": claimable,
            }
        )

    _, bonus_claimed = row_map.get(bonus_cfg["id"], (0, False))
    bonus_unlocked = done_count >= bonus_cfg["threshold"]
    bonus_claimable = bonus_unlocked and not bonus_claimed
    if bonus_claimable:
        pending_jades += bonus_cfg["jades"]
        pending_shards += bonus_cfg["shards"]

    return {
        "period": period,
        "period_key": pkey,
        "reset_ts": next_reset_ts(period, dt),
        "quests": items,
        "done_count": done_count,
        "total_count": len(q_list),
        "claimable_quests": claimable_quests,
        "bonus": {
            **bonus_cfg,
            "unlocked": bonus_unlocked,
            "claimed": bonus_claimed,
            "claimable": bonus_claimable,
        },
        "total_claimable": claimable_quests + (1 if bonus_claimable else 0),
        "pending_jades": pending_jades,
        "pending_shards": pending_shards,
    }


def claim_period_rewards(
    conn: sqlite3.Connection,
    user_id: int,
    game_id: str,
    period: str,
    add_jades_fn: Callable[[sqlite3.Connection, int, str, int], int],
    add_item_fn: Callable[[sqlite3.Connection, int, str, str, int], int],
    shard_item: str,
    now: datetime | None = None,
) -> dict:
    snap = get_quest_snapshot(conn, user_id, game_id, period, now=now)
    pkey = snap["period_key"]
    claimed_titles: list[str] = []
    jades_gained = 0
    shards_gained = 0
    bonus_claimed_now = False

    for q in snap["quests"]:
        if not q["claimable"]:
            continue
        cur = conn.execute(
            """
            UPDATE user_quests
            SET claimed=1
            WHERE user_id=? AND game=? AND quest_id=? AND period_key=? AND claimed=0
            """,
            (user_id, game_id, q["id"], pkey),
        )
        if cur.rowcount == 1:
            jades_gained += q["jades"]
            shards_gained += q["shards"]
            claimed_titles.append(q["title"])

    b = snap["bonus"]
    if b["claimable"]:
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO user_quests (user_id, game, quest_id, period_key, progress, claimed)
            VALUES (?, ?, ?, ?, ?, 1)
            """,
            (user_id, game_id, b["id"], pkey, snap["done_count"]),
        )
        if cur.rowcount == 1:
            jades_gained += b["jades"]
            shards_gained += b["shards"]
            bonus_claimed_now = True

    if jades_gained > 0:
        add_jades_fn(conn, user_id, game_id, jades_gained)
    if shards_gained > 0:
        add_item_fn(conn, user_id, game_id, shard_item, shards_gained)

    return {
        "claimed_titles": claimed_titles,
        "bonus_claimed_now": bonus_claimed_now,
        "jades_gained": jades_gained,
        "shards_gained": shards_gained,
    }


def reset_user_quests(
    conn: sqlite3.Connection,
    user_id: int,
    game_id: str,
    period: str | None = None,
    now: datetime | None = None,
) -> int:
    if period in ("daily", "weekly"):
        pkey = get_period_key(period, now)
        cur = conn.execute(
            "DELETE FROM user_quests WHERE user_id=? AND game=? AND period_key=?",
            (user_id, game_id, pkey),
        )
        return cur.rowcount
    cur = conn.execute(
        "DELETE FROM user_quests WHERE user_id=? AND game=?",
        (user_id, game_id),
    )
    return cur.rowcount


# ============================================================
# Embed & Summary Formatting
# ============================================================

def format_quest_summary_line(
    conn: sqlite3.Connection,
    user_id: int,
    game_id: str,
    period: str,
    now: datetime | None = None,
) -> str:
    snap = get_quest_snapshot(conn, user_id, game_id, period, now=now)
    claim_note = f" • **{snap['total_claimable']} claimable**" if snap["total_claimable"] > 0 else ""
    bonus_note = " (Bonus Claimed)" if snap["bonus"]["claimed"] else ""
    return (
        f"{snap['done_count']}/{snap['total_count']}{bonus_note}{claim_note} "
        f"• Resets <t:{snap['reset_ts']}:R>"
    )


def build_quest_embed(
    user: discord.Member | discord.User,
    game: dict,
    snap: dict,
    make_bar_fn: Callable[[int, int, int], str],
    icons: dict[str, str],
) -> discord.Embed:
    period_label = "Daily Quests" if snap["period"] == "daily" else "Weekly Quests"
    jade_ic = icons.get("jade", "💎")
    shard_ic = icons.get("shard", "🔹")
    gift_ic = icons.get("gift", "🎁")
    done_ic = icons.get("cleared", "✅")

    color = discord.Color.teal() if snap["period"] == "daily" else discord.Color.blurple()
    embed = discord.Embed(
        title=f"📋 {period_label} — {game['name']}",
        description=(
            f"Progress: **{snap['done_count']}/{snap['total_count']}** selesai • "
            f"Reset: <t:{snap['reset_ts']}:R> (`00:00 UTC`)"
        ),
        color=color,
    )
    embed.set_author(name=user.display_name, icon_url=user.display_avatar.url)

    lines: list[str] = []
    for q in snap["quests"]:
        if q["claimed"]:
            status = done_ic
        elif q["claimable"]:
            status = gift_ic
        else:
            status = "▫️"

        bar = make_bar_fn(q["progress"], q["target"], 8)
        reward = f"{jade_ic} `{q['jades']}` • {shard_ic} `{q['shards']}`"
        lines.append(
            f"{status} **{q['title']}**\n"
            f" `{bar}` **{q['progress']}/{q['target']}** — {reward}"
        )

    embed.add_field(name="Daftar Quest", value="\n".join(lines), inline=False)

    b = snap["bonus"]
    if b["claimed"]:
        b_status = f"{done_ic} Already claimed"
    elif b["claimable"]:
        b_status = f"{gift_ic} **Siap diklaim!**"
    else:
        b_status = f"Complete **{b['threshold']}/{snap['total_count']}** quests to unlock"

    b_bar = make_bar_fn(min(snap["done_count"], b["threshold"]), b["threshold"], 8)
    embed.add_field(
        name=f"{gift_ic} Bonus Complete",
        value=(
            f"`{b_bar}` **{min(snap['done_count'], b['threshold'])}/{b['threshold']}** — "
            f"{jade_ic} `{b['jades']}` • {shard_ic} `{b['shards']}`\n"
            f"{b_status}"
        ),
        inline=False,
    )

    if snap["total_claimable"] > 0:
        embed.set_footer(
            text=(
                f"Siap diklaim: {snap['total_claimable']} item "
                f"(+{snap['pending_jades']} Jade, +{snap['pending_shards']} Shard) • Period: {snap['period_key']}"
            )
        )
    else:
        embed.set_footer(text=f"Period: {snap['period_key']} • Semua hadiah saat ini sudah up to date")

    return embed