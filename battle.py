from __future__ import annotations

import random
from dataclasses import dataclass, field


MAX_ROUNDS = 20
SUDDEN_DEATH_ROUND = 15
RAID_AOE_SPLASH_MULT = 1.0  # 1.0 = 100% penuh ke semua party (turunkan ke 0.6–0.75 kalau terlalu sakit)
RAID_BOSS_TRUE_DMG_MULT = 0.15  # Bos Raid cuma menerima 15% dari semua True DMG masuk
RAID_BOSS_OUT_TRUE_DMG_CAP_PCT = 0.10  # Maks True DMG bos ke 1 pemain = 10% Max HP target
DMG_VARIANCE = 0.07          # ±7% damage variance tiap hit
DEFAULT_CRIT_RATE = 0.20     # 20% crit rate default
DEFAULT_CRIT_DMG = 1.50      # 150% crit damage default
WEAKNESS_CRIT_BONUS = 0.10   # +10% crit rate saat mengenai elemen weakness
MAX_EVASION = 0.30           # cap dodge maksimal 30%
ULT_GRAZE_MULT = 0.50        # ultimate yang ke-dodge tetap masuk 50% (GRAZED)

ELEMENT_STRONG_VS: dict[str, list[str]] = {
    "Fire": ["Ice", "Lightning"],
    "Ice": ["Lightning", "Wind"],
    "Lightning": ["Physical", "Wind"],
    "Wind": ["Fire", "Physical"],
    "Physical": ["Fire", "Ice"],
    "Quantum": ["Imaginary"],
    "Imaginary": ["Quantum"],
}

ELEMENT_ORDER: tuple[str, ...] = tuple(ELEMENT_STRONG_VS.keys())
ELEMENT_LOOKUP = {el.lower(): el for el in ELEMENT_ORDER}
ELEMENT_ALIASES = {
    "phys": "Physical",
    "phy": "Physical",
    "elec": "Lightning",
    "electro": "Lightning",
    "ltg": "Lightning",
    "quant": "Quantum",
    "qua": "Quantum",
    "img": "Imaginary",
    "imag": "Imaginary",
}

ELEMENT_WEAK_VS: dict[str, list[str]] = {
    el: [other for other, targets in ELEMENT_STRONG_VS.items() if el in targets]
    for el in ELEMENT_ORDER
}


def normalize_element(element: str | None) -> str | None:
    if not element:
        return None
    key = element.strip().lower()
    return ELEMENT_LOOKUP.get(key) or ELEMENT_ALIASES.get(key)

def _add_mod(
    mod_list: list[dict],
    pct: float,
    turns: int | None,
    tag: str,
    max_stacks: int | None = None,
    replace_tag: bool = False,
) -> None:
    if replace_tag:
        mod_list[:] = [m for m in mod_list if m.get("tag") != tag]
    elif max_stacks is not None:
        tagged = [m for m in mod_list if m.get("tag") == tag]
        if len(tagged) >= max_stacks:
            refreshable = [m for m in tagged if m["turns"] is not None]
            if refreshable and turns is not None:
                oldest = min(refreshable, key=lambda m: m["turns"])
                oldest["turns"] = turns
            return
    mod_list.append({"pct": pct, "turns": turns, "tag": tag})


def _set_flat_mod(mod_list: list[dict], val: float, turns: int, tag: str) -> None:
    mod_list[:] = [m for m in mod_list if m.get("tag") != tag]
    if val != 0:
        mod_list.append({"val": val, "turns": turns, "tag": tag})


def _tick_mods(mod_list: list[dict]) -> None:
    kept = []
    for m in mod_list:
        if m["turns"] is None:
            kept.append(m)
        else:
            m["turns"] -= 1
            if m["turns"] > 0:
                kept.append(m)
    mod_list[:] = kept


@dataclass
class Unit:
    uid: str
    name: str
    team: str  # "player" or "enemy"
    element: str
    max_hp: int
    base_atk: int
    base_def: int
    base_spd: int
    max_energy: int = 100
    skill_id: str | None = None
    ult_id: str | None = None
    weaknesses: list[str] = field(default_factory=list)
    crit_rate: float = DEFAULT_CRIT_RATE
    crit_dmg: float = DEFAULT_CRIT_DMG
    evasion: float = 0.06
    accuracy: float = 0.0
    bonus_crit_rate: float = 0.0
    bonus_crit_dmg: float = 0.0
    bonus_def_ignore: float = 0.0
    dmg_bonus: float = 0.0
    dmg_reduction: float = 0.0
    e6_revive: bool = False

    hp: int = 0
    shield: int = 0
    energy: int = 0
    alive: bool = True

    atk_mods: list[dict] = field(default_factory=list)
    def_mods: list[dict] = field(default_factory=list)
    spd_mods: list[dict] = field(default_factory=list)
    dmg_taken_mods: list[dict] = field(default_factory=list)
    flat_atk_mods: list[dict] = field(default_factory=list)
    flat_def_mods: list[dict] = field(default_factory=list)

    lifesteal_turns: int = 0
    lifesteal_pct: float = 0.0
    regen_turns: int = 0
    regen_pct: float = 0.0
    energy_lock_turns: int = 0

    grudge_active: bool = False
    hex_stacks: int = 0
    hex_cap_atk: float = 0.0

    overclock_count: int = 0
    sovereign_stacks: int = 0
    chrono_spd_stacks: int = 0
    ashen_triggered: bool = False

    charging_stacks: int = 0
    interpretation_stacks: int = 0
    combustion_turns: int = 0

    counter_stance: bool = False
    counter_mark: int = 0
    sentinel_turns: int = 0
    sentinel_charges: int = 0

    taunt_active: bool = False
    bulwark_stacks: int = 0
    aegis_shield: int = 0
    aegis_shield_turns: int = 0

    total_dmg_dealt: int = 0
    total_heal_done: int = 0

    total_crits: int = 0
    total_dodges: int = 0

    def __post_init__(self) -> None:
        norm_el = normalize_element(self.element)
        if norm_el:
            self.element = norm_el
        if self.element in ELEMENT_WEAK_VS:
            self.weaknesses = list(ELEMENT_WEAK_VS[self.element])
        if self.hp <= 0:
            self.hp = self.max_hp
            # di akhir Unit.__post_init__:
        self.crit_rate = max(0.0, min(1.0, self.crit_rate + self.bonus_crit_rate))
        self.crit_dmg = max(1.0, self.crit_dmg + self.bonus_crit_dmg)

    @property
    def atk(self) -> int:
        flat = sum(m["val"] for m in self.flat_atk_mods)
        mult = max(0.20, 1.0 + sum(m["pct"] for m in self.atk_mods))
        return max(1, round((self.base_atk + flat) * mult))

    @property
    def defense(self) -> int:
        flat = sum(m["val"] for m in self.flat_def_mods)
        mult = max(0.20, 1.0 + sum(m["pct"] for m in self.def_mods))
        return max(1, round((self.base_def + flat) * mult))

    @property
    def spd(self) -> int:
        mult = max(0.30, 1.0 + sum(m["pct"] for m in self.spd_mods))
        return max(1, round(self.base_spd * mult))

    @property
    def dmg_taken_mult(self) -> float:
        return max(0.25, 1.0 + sum(m["pct"] for m in self.dmg_taken_mods))

    @property
    def heal_shield_mult(self) -> float:
        return max(0.25, 1.0 - 0.15 * self.hex_stacks)

    @property
    def hp_pct(self) -> float:
        return 0.0 if self.max_hp <= 0 else self.hp / self.max_hp

    @property
    def total_stats(self) -> int:
        return self.max_hp + self.atk + self.defense + self.spd


@dataclass
class UnitSnapshot:
    uid: str
    name: str
    element: str
    hp: int
    max_hp: int
    shield: int
    energy: int
    alive: bool
    tags: list[str]
    total_dmg_dealt: int
    total_heal_done: int
    skill_id: str | None = None
    ult_id: str | None = None
    max_energy: int = 100


@dataclass
class TurnSnapshot:
    round_num: int
    turn_num: int
    actor_uid: str | None
    actor_name: str | None
    actor_team: str | None  # "player", "enemy", "aura", or None
    events: list[str]
    players: list[UnitSnapshot]
    enemies: list[UnitSnapshot]
    player_auras: list[str]
    enemy_auras: list[str]
    winner: str | None = None


@dataclass
class TeamState:
    eclipse: dict | None = None
    chrono: dict | None = None
    ashen_pact: dict | None = None
    ruan_mei: dict | None = None


@dataclass
class BattleState:
    units: list[Unit]
    mode: str  # "solo" or "team"
    teams: dict[str, TeamState] = field(
        default_factory=lambda: {"player": TeamState(), "enemy": TeamState()}
    )
    initial_sizes: dict[str, int] = field(default_factory=dict)
    logs: list[str] = field(default_factory=list)
    turn_events: list[str] = field(default_factory=list)
    highlights: list[str] = field(default_factory=list)
    round_num: int = 1
    in_ultimate: bool = False

    def __post_init__(self) -> None:
        if not self.initial_sizes:
            self.initial_sizes = {
                "player": sum(1 for u in self.units if u.team == "player"),
                "enemy": sum(1 for u in self.units if u.team == "enemy"),
            }

    def living(self, team: str) -> list[Unit]:
        return [u for u in self.units if u.team == team and u.alive]

    def enemies_of(self, unit: Unit) -> list[Unit]:
        other = "enemy" if unit.team == "player" else "player"
        return self.living(other)

    def allies_of(self, unit: Unit) -> list[Unit]:
        return self.living(unit.team)

    def is_solo_side(self, team: str) -> bool:
        return self.initial_sizes.get(team, 1) == 1

    def log(self, text: str, highlight: bool = False) -> None:
        self.logs.append(text)
        self.turn_events.append(text)
        if highlight:
            self.highlights.append(text)


@dataclass
class BattleResult:
    winner: str  # "player", "enemy", or "draw"
    rounds: int
    mode: str
    players: list[Unit]
    enemies: list[Unit]
    log_lines: list[str]
    highlights: list[str]
    snapshots: list[TurnSnapshot]


def _unit_tags(u: Unit) -> list[str]:
    tags: list[str] = []
    if u.hex_stacks > 0:
        tags.append(f"Hex×{u.hex_stacks}")
    if u.grudge_active:
        tags.append("Grudge")
    if u.lifesteal_turns > 0:
        tags.append(f"OD {u.lifesteal_turns}t")
    if u.regen_turns > 0:
        tags.append(f"Reg {u.regen_turns}t")
    if u.energy_lock_turns > 0:
        tags.append("EN-Lock")
    if u.sovereign_stacks > 0:
        tags.append(f"Sov×{u.sovereign_stacks}")
    if u.chrono_spd_stacks > 0:
        tags.append(f"SPD+{u.chrono_spd_stacks * 12}%")
    if u.ashen_triggered:
        tags.append("Revived")
    if u.charging_stacks > 0:
        tags.append(f"Chg×{u.charging_stacks}")
    if u.interpretation_stacks > 0:
        tags.append(f"Int×{u.interpretation_stacks}")
    if u.combustion_turns > 0:
        tags.append(f"Comb {u.combustion_turns}t")
    if u.counter_stance:
        tags.append("Counter")
    if u.counter_mark > 0:
        tags.append(f"Mark×{u.counter_mark}")
    if u.sentinel_turns > 0 or u.sentinel_charges > 0:
        tags.append(f"Sent {u.sentinel_charges}c")
    if u.taunt_active or u.sentinel_turns > 0:
        tags.append("Taunt")
    if u.bulwark_stacks > 0:
        tags.append(f"Bwk×{u.bulwark_stacks}")
    return tags


def _aura_tags(ts: TeamState) -> list[str]:
    auras: list[str] = []
    if ts.eclipse is not None:
        auras.append(f"Eclipse ({ts.eclipse['rounds_left']}r, {round(ts.eclipse['stored'])})")
    if ts.chrono is not None:
        auras.append(f"Chrono ({ts.chrono['rounds_left']}r, {round(ts.chrono['enemy_healed'])})")
    if ts.ashen_pact is not None:
        auras.append(f"Ashen ({ts.ashen_pact['rounds_left']}r)")
    if ts.ruan_mei is not None:
        auras.append(f"Plum ({ts.ruan_mei['rounds_left']}r)")
    return auras


def _snapshot_unit(u: Unit) -> UnitSnapshot:
    return UnitSnapshot(
        uid=u.uid,
        name=u.name,
        element=u.element,
        hp=u.hp,
        max_hp=u.max_hp,
        shield=u.shield,
        energy=u.energy,
        max_energy=u.max_energy,
        alive=u.alive,
        tags=_unit_tags(u),
        total_dmg_dealt=u.total_dmg_dealt,
        total_heal_done=u.total_heal_done,
        skill_id=u.skill_id,
        ult_id=u.ult_id,
    )


def _capture_snapshot(
    state: BattleState,
    players: list[Unit],
    enemies: list[Unit],
    round_num: int,
    turn_num: int,
    actor_uid: str | None,
    actor_name: str | None,
    actor_team: str | None,
    events: list[str],
    winner: str | None = None,
) -> TurnSnapshot:
    return TurnSnapshot(
        round_num=round_num,
        turn_num=turn_num,
        actor_uid=actor_uid,
        actor_name=actor_name,
        actor_team=actor_team,
        events=list(events),
        players=[_snapshot_unit(u) for u in players],
        enemies=[_snapshot_unit(u) for u in enemies],
        player_auras=_aura_tags(state.teams["player"]),
        enemy_auras=_aura_tags(state.teams["enemy"]),
        winner=winner,
    )

def _pick_lowest_hp_pct(units: list[Unit], respect_taunt: bool = False) -> Unit:
    if respect_taunt:
        taunted = [u for u in units if u.taunt_active]
        if taunted:
            units = taunted
    return min(units, key=lambda u: (u.hp_pct, u.hp, u.uid))


def _pick_highest_energy(units: list[Unit], respect_taunt: bool = False) -> Unit:
    if respect_taunt:
        taunted = [u for u in units if u.taunt_active]
        if taunted:
            units = taunted
    return max(units, key=lambda u: (u.energy, -u.hp_pct, u.uid))


def _pick_hex_target(units: list[Unit], respect_taunt: bool = False) -> Unit:
    if respect_taunt:
        taunted = [u for u in units if u.taunt_active]
        if taunted:
            units = taunted
    return min(units, key=lambda u: (u.hex_stacks, -u.max_hp, u.uid))


def _grant_energy(unit: Unit, amount: int) -> int:
    if not unit.alive or unit.energy_lock_turns > 0 or amount <= 0:
        return 0
    old = unit.energy
    unit.energy = min(unit.max_energy, unit.energy + amount)
    return unit.energy - old


def _strip_buffs(target: Unit) -> int:
    removed = 0
    for mod_list in (target.atk_mods, target.def_mods, target.spd_mods):
        before = len(mod_list)
        mod_list[:] = [m for m in mod_list if not (m["turns"] is not None and m["pct"] > 0)]
        removed += before - len(mod_list)
    for flat_list in (target.flat_atk_mods, target.flat_def_mods):
        before = len(flat_list)
        flat_list[:] = [m for m in flat_list if not (m["turns"] is not None and m["val"] > 0)]
        removed += before - len(flat_list)
    before = len(target.dmg_taken_mods)
    target.dmg_taken_mods[:] = [
        m for m in target.dmg_taken_mods if not (m["turns"] is not None and m["pct"] < 0)
    ]
    removed += before - len(target.dmg_taken_mods)
    if target.lifesteal_turns > 0:
        target.lifesteal_turns = 0
        removed += 1
    if target.regen_turns > 0:
        target.regen_turns = 0
        removed += 1
    if target.grudge_active:
        target.grudge_active = False
        removed += 1
    if target.taunt_active:
        target.taunt_active = False
        removed += 1
    if target.shield > 0 or target.aegis_shield > 0:
        target.shield = 0
        target.aegis_shield = 0
        target.aegis_shield_turns = 0
        removed += 1
    return removed


def _cleanse_debuffs(unit: Unit) -> int:
    removed = 0
    for mod_list in (unit.atk_mods, unit.def_mods, unit.spd_mods):
        before = len(mod_list)
        mod_list[:] = [m for m in mod_list if not (m["turns"] is not None and m["pct"] < 0)]
        removed += before - len(mod_list)
    for flat_list in (unit.flat_atk_mods, unit.flat_def_mods):
        before = len(flat_list)
        flat_list[:] = [m for m in flat_list if not (m["turns"] is not None and m["val"] < 0)]
        removed += before - len(flat_list)
    before = len(unit.dmg_taken_mods)
    unit.dmg_taken_mods[:] = [
        m for m in unit.dmg_taken_mods if not (m["turns"] is not None and m["pct"] > 0)
    ]
    removed += before - len(unit.dmg_taken_mods)
    if unit.hex_stacks > 0:
        unit.hex_stacks = 0
        removed += 1
    if unit.energy_lock_turns > 0:
        unit.energy_lock_turns = 0
        removed += 1
    if unit.interpretation_stacks > 0:
        unit.interpretation_stacks = 0
        removed += 1
    return removed


def _apply_shield(
    target: Unit,
    raw_amount: float,
    turns: int | None = None,
    refresh_tag: str | None = None,
) -> int:
    if not target.alive or raw_amount <= 0:
        return 0
    actual = max(0, round(raw_amount * target.heal_shield_mult))
    if refresh_tag == "aegis":
        new_aegis = max(target.aegis_shield, actual)
        delta = new_aegis - target.aegis_shield
        target.aegis_shield = new_aegis
        target.shield += delta
        if turns is not None:
            target.aegis_shield_turns = max(target.aegis_shield_turns, turns)
        return delta
    target.shield += actual
    return actual


def _apply_heal(
    state: BattleState,
    target: Unit,
    raw_amount: float,
    healer: Unit | None = None,
) -> int:
    if not target.alive or raw_amount <= 0 or state.round_num > SUDDEN_DEATH_ROUND:
        return 0
    actual = max(0, round(raw_amount * target.heal_shield_mult))
    old_hp = target.hp
    target.hp = min(target.max_hp, target.hp + actual)
    recovered = target.hp - old_hp
    if recovered <= 0:
        return 0

    if healer is not None:
        healer.total_heal_done += recovered

    own_state = state.teams[target.team]
    if own_state.chrono is not None:
        prev = own_state.chrono["ally_peak_pct"].get(target.uid, 0.0)
        own_state.chrono["ally_peak_pct"][target.uid] = max(prev, target.hp_pct)

    opp_key = "enemy" if target.team == "player" else "player"
    opp_state = state.teams[opp_key]
    if opp_state.eclipse is not None:
        opp_state.eclipse["stored"] += recovered * 0.20
    if opp_state.chrono is not None:
        opp_state.chrono["enemy_healed"] += recovered

    return recovered

def _count_debuffs(target: Unit) -> int:
    count = 0
    for mod_list in (target.atk_mods, target.def_mods, target.spd_mods):
        count += sum(1 for m in mod_list if m["pct"] < 0)
    for flat_list in (target.flat_atk_mods, target.flat_def_mods):
        count += sum(1 for m in flat_list if m["val"] < 0)
    count += sum(1 for m in target.dmg_taken_mods if m["pct"] > 0)
    if target.hex_stacks > 0:
        count += 1
    if target.energy_lock_turns > 0:
        count += 1
    if target.interpretation_stacks > 0:
        count += 1
    return count

def _apply_damage(
    state: BattleState,
    target: Unit,
    raw_dmg: float,
    attacker: Unit | None = None,
    is_true: bool = False,
    def_ignore: float = 0.0,
    is_triggered: bool = False,
    label: str = "",
    is_ultimate: bool | None = None,
) -> tuple[int, bool]:
    if not target.alive or raw_dmg <= 0:
        return 0, False

    hit_log = getattr(state, "_raid_hit_log", None)
    if (
        hit_log is not None
        and attacker is not None
        and attacker.uid == "raid_boss"
        and target.team == "player"
    ):
        hit_log.append(
            {
                "target_uid": target.uid,
                "raw_dmg": raw_dmg,
                "is_true": is_true,
                "def_ignore": def_ignore,
                "is_triggered": is_triggered,
                "label": label,
            }
        )

    dmg = raw_dmg
    weak_hit = False
    hit_tag = "normal"

    if not is_true:
        rm_active = (
            attacker is not None
            and attacker.team != target.team
            and state.teams[attacker.team].ruan_mei is not None
        )
        atk_ign = attacker.bonus_def_ignore if attacker is not None else 0.0
        eff_def_ignore = min(1.0, def_ignore + atk_ign + (0.25 if rm_active else 0.0))
        eff_def = target.defense * max(0.0, 1.0 - eff_def_ignore)
        def_mult = 200.0 / (200.0 + eff_def)
        dmg *= def_mult
        dmg *= target.dmg_taken_mult
        if attacker is not None and attacker.dmg_bonus > 0:
            dmg *= 1.0 + attacker.dmg_bonus
        if target.dmg_reduction > 0:
            dmg *= max(0.10, 1.0 - target.dmg_reduction)
        if rm_active:
            dmg *= 1.15
        if (
            attacker is not None
            and attacker.team != target.team
            and (normalize_element(target.element) or target.element)
            in ELEMENT_STRONG_VS.get(normalize_element(attacker.element) or attacker.element, [])
        ):
            dmg *= 1.25  # sesuaikan multiplier sesuai balancing kamu
            weak_hit = True

        # Dodge -> Variance -> Crit (khusus serangan langsung, bukan DoT/True DMG/Aura)
        if attacker is not None and attacker.team != target.team:
            is_ult_hit = (
                (state.in_ultimate and not is_triggered)
                if is_ultimate is None
                else is_ultimate
            )
            dodge_chance = max(0.0, min(MAX_EVASION, target.evasion - attacker.accuracy))
            if random.random() < dodge_chance:
                target.total_dodges += 1
                if not is_ult_hit:
                    if label:
                        state.log(f"↳ {target.name} **DODGED!** 💨 *({label})*")
                    return 0, False
                dmg *= random.uniform(1.0 - DMG_VARIANCE, 1.0 + DMG_VARIANCE) * ULT_GRAZE_MULT
                hit_tag = "graze"
            else:
                dmg *= random.uniform(1.0 - DMG_VARIANCE, 1.0 + DMG_VARIANCE)
                crit_rate = attacker.crit_rate + (WEAKNESS_CRIT_BONUS if weak_hit else 0.0)
                crit_rate = max(0.0, min(1.0, crit_rate))
                if random.random() < crit_rate:
                    dmg *= attacker.crit_dmg
                    hit_tag = "crit"
                    attacker.total_crits += 1

    if (
        is_true
        and attacker is not None
        and attacker.uid == "raid_boss"
        and target.team == "player"
    ):
        dmg = min(dmg, target.max_hp * RAID_BOSS_OUT_TRUE_DMG_CAP_PCT)

    if is_true and target.uid == "raid_boss":
        dmg *= RAID_BOSS_TRUE_DMG_MULT

    if state.round_num > SUDDEN_DEATH_ROUND:
        dmg *= 1.0 + 0.15 * (state.round_num - SUDDEN_DEATH_ROUND)

    dmg_int = max(1, round(dmg))

    if is_true:
        shield_used = 0
    else:
        shield_used = min(target.shield, dmg_int)
        target.shield -= shield_used
        if target.aegis_shield > 0:
            used_aegis = min(target.aegis_shield, shield_used)
            target.aegis_shield -= used_aegis
            if target.aegis_shield == 0:
                target.aegis_shield_turns = 0

    hp_dmg = dmg_int - shield_used
    target.hp -= hp_dmg

    if attacker is not None and attacker.team != target.team:
        attacker.total_dmg_dealt += dmg_int

    if label:
        wtag = " [WEAK]" if weak_hit else ""
        stag = f" ({shield_used} absorbed)" if shield_used > 0 else ""
        ttag = " True" if is_true else ""
        if hit_tag == "crit":
            ctag = " 💥 **CRIT!**"
        elif hit_tag == "graze":
            ctag = " ⚡ **GRAZED!**"
        else:
            ctag = ""
        state.log(f"↳ {target.name} takes **{dmg_int}**{ttag} DMG{ctag}{wtag}{stag} *({label})*")

    if not is_triggered and attacker is not None and attacker.team != target.team:
        def_state = state.teams[target.team]
        if def_state.eclipse is not None:
            def_state.eclipse["stored"] += dmg_int * 0.30

    killed = False
    if target.hp <= 0:
        def_state = state.teams[target.team]
        if def_state.ashen_pact is not None and not target.ashen_triggered:
            target.hp = 1
            target.ashen_triggered = True
            _add_mod(target.atk_mods, 0.30, None, "ashen_revive_atk", replace_tag=True)
            _add_mod(target.spd_mods, 0.20, None, "ashen_revive_spd", replace_tag=True)
            state.log(
                f"★ **Ashen Pact** saves **{target.name}** at 1 HP! (+30% ATK, +20% SPD)",
                highlight=True,
            )
        elif target.e6_revive:
            target.hp = 1
            target.e6_revive = False
            state.log(f"★ **Eidolon 6** saves **{target.name}** at 1 HP!", highlight=True)
        else:
            target.hp = 0
            target.alive = False
            killed = True
            state.log(f"✖ **{target.name}** is defeated!", highlight=True)

    if (
        target.alive
        and not is_triggered
        and attacker is not None
        and attacker.team != target.team
    ):
        gain_amt = 15 if state.is_solo_side(target.team) else 10
        _grant_energy(target, gain_amt)
        if target.taunt_active and dmg_int > 0:
            old_bw = target.bulwark_stacks
            target.bulwark_stacks = min(4, target.bulwark_stacks + 1)
            bw_en = _grant_energy(target, 5)
            if target.bulwark_stacks > old_bw or bw_en > 0:
                state.log(
                    f"+ {target.name} gains Bulwark `{target.bulwark_stacks}/4` & `+{bw_en}` EN *(Taunt)*"
                )
    if (
        not is_triggered
        and attacker is not None
        and attacker.alive
        and attacker.team != target.team
        and attacker.lifesteal_turns > 0
        and hp_dmg > 0
    ):
        healed = _apply_heal(state, attacker, hp_dmg * attacker.lifesteal_pct, healer=attacker)
        if healed > 0:
            state.log(f"+ {attacker.name} lifesteals **{healed}** HP")

    if (
        not is_triggered
        and attacker is not None
        and attacker.alive
        and attacker.team != target.team
        and target.grudge_active
        and dmg_int > 0
    ):
        reflect_pct = 0.45 if state.is_solo_side(target.team) else 0.30
        _apply_damage(
            state,
            attacker,
            dmg_int * reflect_pct,
            attacker=target,
            is_true=True,
            is_triggered=True,
            label="Grudge Reflect",
        )
        if attacker.atk > target.atk:
            gap = round((attacker.atk - target.atk) * 0.15)
            _set_flat_mod(target.flat_atk_mods, gap, 2, "grudge_atk_gain")
            _set_flat_mod(attacker.flat_atk_mods, -gap, 2, "grudge_atk_loss")
        if attacker.defense > target.defense:
            gap = round((attacker.defense - target.defense) * 0.15)
            _set_flat_mod(target.flat_def_mods, gap, 2, "grudge_def_gain")
            _set_flat_mod(attacker.flat_def_mods, -gap, 2, "grudge_def_loss")

    if (
        not is_triggered
        and attacker is not None
        and attacker.alive
        and attacker.team != target.team
        and dmg_int > 0
    ):
        # 1) Sentinel Protocol (Enhanced Counter saat target ATAU ally diserang)
        sentinels = [
            a for a in state.allies_of(target)
            if a.sentinel_charges > 0
        ]
        for s in sentinels:
            if not attacker.alive:
                break
            s.sentinel_charges -= 1
            state.log(
                f"↳ **{s.name}** triggers **Sentinel Counter**! *({s.sentinel_charges} charges left)*",
                highlight=True,
            )
            _apply_damage(
                state,
                attacker,
                s.atk * 1.20,
                attacker=s,
                is_triggered=True,
                label="Sentinel Counter",
            )
            if attacker.alive:
                attacker.counter_mark = min(2, attacker.counter_mark + 1)
            for other in [e for e in state.enemies_of(s) if e.uid != attacker.uid and e.alive]:
                _apply_damage(
                    state,
                    other,
                    s.atk * 0.60,
                    attacker=s,
                    is_triggered=True,
                    label="Sentinel Blast",
                )
            _grant_energy(s, 10)

        # 2) Iron Reprisal (Counter Stance biasa saat caster diserang)
        if target.alive and attacker.alive and target.counter_stance:
            state.log(f"↳ **{target.name}** counters with **Iron Reprisal**!")
            _apply_damage(
                state,
                attacker,
                target.atk * 0.70,
                attacker=target,
                is_triggered=True,
                label="Counter",
            )
            if attacker.alive:
                attacker.counter_mark = min(2, attacker.counter_mark + 1)
            _grant_energy(target, 5)
    return dmg_int, killed


# ---------- Skills ----------
def _cast_skill(state: BattleState, caster: Unit) -> None:
    enemies = state.enemies_of(caster)
    allies = state.allies_of(caster)
    if not enemies:
        return

    sid = caster.skill_id or "basic"
    is_solo = state.is_solo_side(caster.team)

    if sid == "blood_toll":
        target = _pick_lowest_hp_pct(enemies, respect_taunt=True)
        if caster.combustion_turns > 0:
            healed = _apply_heal(state, caster, caster.max_hp * 0.15, healer=caster)
            state.log(
                f"**{caster.name}** `({caster.spd} SPD)` uses **Enhanced Blood Toll** *(Combustion +{healed} HP)*"
            )
            _apply_damage(state, target, caster.atk * 1.25, attacker=caster, label="Combustion")
            if target.alive:
                _apply_damage(
                    state,
                    target,
                    caster.defense * 0.40,
                    attacker=caster,
                    is_true=True,
                    label="Super Break",
                )
            for other in [e for e in enemies if e.uid != target.uid and e.alive]:
                _apply_damage(state, other, caster.atk * 0.65, attacker=caster, label="Blast")
            _grant_energy(caster, 25)
        else:
            cost = int(caster.hp * 0.10)
            caster.hp = max(1, caster.hp - cost)
            missing = caster.max_hp - caster.hp
            mult = 1.3 if is_solo else 1.0
            state.log(f"**{caster.name}** `({caster.spd} SPD)` uses **Blood Toll** *(paid {cost} HP)*")
            _apply_damage(state, target, caster.atk * 1.05, attacker=caster, label="Blood Toll")
            _apply_damage(
                state, target, min(missing * 0.40 * mult, caster.atk * 2.5), attacker=caster, is_true=True, label="Missing HP"
            )
            _grant_energy(caster, 35)

    elif sid == "slipstream_cut":
        target = _pick_lowest_hp_pct(enemies, respect_taunt=True)
        spd_gap = max(0, caster.spd - target.spd)
        state.log(f"**{caster.name}** `({caster.spd} SPD)` uses **Slipstream Cut**")
        _apply_damage(state, target, caster.atk * 0.70, attacker=caster, label="Slipstream")
        if spd_gap > 0 and target.alive:
            _apply_damage(
                state, target, spd_gap * 8.0, attacker=caster, is_true=True, label=f"SPD +{spd_gap}"
            )
        if target.alive:
            _add_mod(target.spd_mods, -0.08, 2, "slipstream_steal", max_stacks=3)
            _add_mod(caster.spd_mods, 0.08, 2, "slipstream_gain", max_stacks=3)
        _grant_energy(caster, 30)

    elif sid == "siphon_pulse":
        target = _pick_highest_energy(enemies, respect_taunt=True)
        was_zero = target.energy <= 0
        drained = min(target.energy, 20)
        target.energy -= drained
        unique_els = len({a.element for a in allies})
        bonus_pct = 0.10 if is_solo else 0.03 * unique_els
        state.log(
            f"**{caster.name}** `({caster.spd} SPD)` uses **Siphon Pulse** *(drained {drained} EN)*"
        )
        _apply_damage(state, target, caster.atk * 0.65, attacker=caster, label="Siphon Pulse")
        if target.alive:
            true_raw = target.max_hp * bonus_pct
            true_cap = caster.atk * 1.5
            pct_int = round(bonus_pct * 100)
            bonus_label = (
                f"{pct_int}% Max HP [CAP]"
                if true_raw > true_cap
                else f"{pct_int}% Max HP"
            )
            _apply_damage(
                state,
                target,
                min(true_raw, true_cap),
                attacker=caster,
                is_true=True,
                label=bonus_label,
            )
        if was_zero:
            _add_mod(caster.dmg_taken_mods, -0.10, 2, "siphon_dr", replace_tag=True)
            state.log(f"+ {caster.name} gains 10% DMG Reduction")
        _grant_energy(caster, 30)

    elif sid == "cinder_hex":
        target = _pick_hex_target(enemies, respect_taunt=True)
        state.log(f"**{caster.name}** `({caster.spd} SPD)` uses **Cinder Hex**")
        _apply_damage(state, target, caster.atk * 0.60, attacker=caster, label="Cinder Hex")
        if target.alive:
            target.hex_stacks = min(5, target.hex_stacks + 1)
            target.hex_cap_atk = max(target.hex_cap_atk, float(caster.atk))
            state.log(f"+ {target.name} Hex stacks: `{target.hex_stacks}/5`")
        _grant_energy(caster, 30)

    elif sid == "mirror_grudge":
        target = _pick_lowest_hp_pct(enemies, respect_taunt=True)
        caster.grudge_active = True
        state.log(f"**{caster.name}** `({caster.spd} SPD)` uses **Mirror Grudge** *(reflect up)*")
        _apply_damage(state, target, caster.atk * 0.55, attacker=caster, label="Mirror Grudge")
        _grant_energy(caster, 25)

    elif sid == "tactical_gambit":
        target = _pick_lowest_hp_pct(enemies, respect_taunt=True)
        roll = random.randint(1, 12)
        state.log(
            f"**{caster.name}** `({caster.spd} SPD)` uses **Tactical Gambit** `[D12 = {roll}]`"
        )
        if roll <= 4:
            _apply_damage(state, target, caster.atk * 0.75, attacker=caster, label="Gambit Low")
            if target.alive:
                _add_mod(target.def_mods, -0.15, 2, "gambit_def_down", replace_tag=True)
        elif roll <= 9:
            _apply_damage(state, target, caster.atk * 0.95, attacker=caster, label="Gambit Mid")
            ally = _pick_lowest_hp_pct(allies)
            sh = _apply_shield(ally, caster.defense * 0.50)
            en = _grant_energy(ally, 10)
            state.log(f"+ {ally.name} gains **{sh}** Shield & `+{en}` EN")
        else:
            _apply_damage(
                state,
                target,
                caster.atk * 1.30,
                attacker=caster,
                def_ignore=0.30,
                label="Gambit High",
            )
            ally = _pick_lowest_hp_pct(allies)
            healed = _apply_heal(state, ally, ally.max_hp * 0.12, healer=caster)
            for a in allies:
                _add_mod(a.atk_mods, 0.15, 2, "gambit_team_atk", replace_tag=True)
            state.log(f"+ High roll! {ally.name} heals **{healed}** HP & team `+15% ATK`")
        _grant_energy(caster, 25)

    elif sid == "meteor_storm":
        target = _pick_lowest_hp_pct(enemies, respect_taunt=True)
        hit_ids: set[str] = set()
        state.log(f"**{caster.name}** `({caster.spd} SPD)` uses **Meteor Storm**")
        for i in range(5):
            living_now = state.enemies_of(caster)
            if not living_now:
                break
            t = target if (i == 0 and target.alive) else random.choice(living_now)
            hit_ids.add(t.uid)
            _apply_damage(state, t, caster.atk * 0.22, attacker=caster, label=f"Meteor {i + 1}")
        gained = 2 + (1 if len(hit_ids) > 1 else 0)
        caster.charging_stacks = min(5, caster.charging_stacks + gained)
        atk_bonus = 0.06 * caster.charging_stacks
        for a in allies:
            _add_mod(a.atk_mods, atk_bonus, 2, "asta_charging", replace_tag=True)
        state.log(
            f"+ Charging `{caster.charging_stacks}/5` — team `+{round(atk_bonus * 100)}% ATK` (2t)"
        )
        _grant_energy(caster, 25)

    elif sid == "one_time_offer":
        mult = 0.85 if is_solo else 0.60
        state.log(f"**{caster.name}** `({caster.spd} SPD)` uses **One-Time Offer**")
        for e in list(enemies):
            bonus = 1.15 if e.hp_pct >= 0.50 else 1.0
            _apply_damage(state, e, caster.atk * mult * bonus, attacker=caster, label="One-Time Offer")
            if e.alive:
                e.interpretation_stacks = min(10, e.interpretation_stacks + 1)
        bonus_en = 0
        rem_enemies = state.enemies_of(caster)
        if any(e.hp_pct <= 0.50 for e in rem_enemies):
            state.log(f"↳ **{caster.name}** follow-up! *(Follow-up ≤50% HP)*", highlight=True)
            for e in list(rem_enemies):
                _apply_damage(
                    state, e, caster.atk * 0.35, attacker=caster, is_triggered=True, label="Follow-up"
                )
            bonus_en = 5
        _grant_energy(caster, 25 + bonus_en)

    elif sid == "intellectual_midwifery":
        target = _pick_lowest_hp_pct(enemies, respect_taunt=True)
        state.log(f"**{caster.name}** `({caster.spd} SPD)` uses **Intellectual Midwifery**")
        _apply_damage(state, target, caster.atk * 0.85, attacker=caster, label="Midwifery")
        bonus_en = 0
        if target.alive:
            _add_mod(target.def_mods, -0.10, 2, "ratio_def_down", replace_tag=True)
            debuffs = _count_debuffs(target)
            chance = min(1.0, 0.40 + 0.20 * debuffs)
            if random.random() < chance:
                state.log(
                    f"↳ **Chalk Follow-up!** *({debuffs} debuff • {round(chance * 100)}% chance)*",
                    highlight=True,
                )
                _apply_damage(
                    state,
                    target,
                    caster.atk * 0.95,
                    attacker=caster,
                    is_triggered=True,
                    label="Chalk Follow-up",
                )
                bonus_en = 10
        _grant_energy(caster, 25 + bonus_en)

    elif sid == "field_triage":
        living_allies = [a for a in allies if a.alive] or [caster]
        target = min(living_allies, key=lambda a: a.hp / max(1, a.max_hp))
        cleansed = _cleanse_debuffs(target)
        healed = _apply_heal(state, target, caster.atk * 1.15, healer=caster)
        cleanse_txt = f" *(cleansed {cleansed})*" if cleansed > 0 else ""
        state.log(
            f"**{caster.name}** `({caster.spd} SPD)` uses **Field Triage** on **{target.name}**{cleanse_txt}"
        )
        if healed > 0:
            state.log(f"+ {target.name} recovers **{healed}** HP")
        _grant_energy(caster, 25)

    elif sid == "arc_surge":
        living_enemies = [e for e in enemies if e.alive]
        if not living_enemies:
            _grant_energy(caster, 25)
            return
        mult = 0.85 if len(living_enemies) == 1 else 0.55
        mode_txt = " *(Solo)*" if len(living_enemies) == 1 else " *(AoE)*"
        state.log(
            f"**{caster.name}** `({caster.spd} SPD)` uses **Arc Surge**{mode_txt}"
        )
        for e in list(living_enemies):
            _apply_damage(state, e, caster.atk * mult, attacker=caster, label="Arc Surge")
        alive_after = [e for e in living_enemies if e.alive]
        if alive_after:
            prim = max(alive_after, key=lambda e: e.atk)
            prim.hex_stacks = min(5, prim.hex_stacks + 1)
            prim.hex_cap_atk = max(prim.hex_cap_atk, caster.atk)
            state.log(f"↳ {prim.name} gains **1 Hex** stack (`{prim.hex_stacks}/5`)")
        _grant_energy(caster, 25)

    elif sid == "iron_reprisal":
        mult = 0.80 if is_solo else 0.55
        caster.counter_stance = True
        _add_mod(caster.dmg_taken_mods, -0.15, 2, "iron_reprisal_dr", replace_tag=True)
        state.log(
            f"**{caster.name}** `({caster.spd} SPD)` uses **Iron Reprisal** *(Counter Stance + 15% DR)*"
        )
        for e in list(enemies):
            if not e.alive:
                continue
            marks = e.counter_mark
            bonus = 0.45 * marks
            e.counter_mark = 0
            label = f"Iron Reprisal +{marks} Mark" if marks > 0 else "Iron Reprisal"
            _apply_damage(
                state,
                e,
                caster.atk * (mult + bonus),
                attacker=caster,
                label=label,
            )
        _grant_energy(caster, 20)

    elif sid == "aegis_vow":
        target = _pick_lowest_hp_pct(enemies, respect_taunt=True)
        dmg_mult = 0.75 if is_solo else 0.45
        shield_mult = 0.65 if is_solo else 0.40
        caster.taunt_active = True
        # turns=2 karena _process_turn_end langsung mengurangi 1; dibersihkan di _process_turn_start berikutnya
        _add_mod(caster.dmg_taken_mods, -0.25, 2, "aegis_vow_dr", replace_tag=True)
        caster.bulwark_stacks = min(4, caster.bulwark_stacks + 1)
        state.log(
            f"**{caster.name}** `({caster.spd} SPD)` uses **Aegis Vow** "
            f"*(Taunt, 25% DR, Bulwark `{caster.bulwark_stacks}/4`)*"
        )
        for a in allies:
            sh_turns = 3 if a.uid == caster.uid else 2
            delta = _apply_shield(
                a, caster.defense * shield_mult, turns=sh_turns, refresh_tag="aegis"
            )
            if delta > 0:
                state.log(f"+ {a.name} gains **{delta}** Shield *(Aegis {a.aegis_shield})*")
            elif a.aegis_shield > 0:
                state.log(f"+ {a.name} refreshes Aegis Shield *({a.aegis_shield})*")
        _apply_damage(
            state, target, caster.defense * dmg_mult, attacker=caster, label="Aegis Vow"
        )
        _grant_energy(caster, 20)
    else:
        target = _pick_lowest_hp_pct(enemies, respect_taunt=True)
        state.log(f"**{caster.name}** `({caster.spd} SPD)` strikes {target.name}")
        _apply_damage(state, target, caster.atk * 1.00, attacker=caster, label="Attack")
        _grant_energy(caster, 15)


# ---------- Ultimates ----------
def _cast_ultimate(state: BattleState, caster: Unit) -> None:
    enemies = state.enemies_of(caster)
    allies = state.allies_of(caster)
    if not enemies:
        return

    uid = caster.ult_id or ""
    is_solo = state.is_solo_side(caster.team)
    team_state = state.teams[caster.team]
    caster.energy = 0

    if uid == "crimson_verdict":
        target = _pick_lowest_hp_pct(enemies, respect_taunt=True)
        low_bonus = 1.35 if target.hp_pct < 0.35 else 1.0
        missing = target.max_hp - target.hp
        state.log(
            f"⚡ **{caster.name}** `({caster.spd} SPD)` unleashes **CRIMSON VERDICT**!",
            highlight=True,
        )
        _, killed1 = _apply_damage(
            state, target, caster.atk * 2.10 * low_bonus, attacker=caster, label="Verdict"
        )
        killed2 = False
        if target.alive:
            _, killed2 = _apply_damage(
                state,
                target,
                missing * 0.18 * low_bonus,
                attacker=caster,
                is_true=True,
                label="Execute True",
            )
        if killed1 or killed2:
            en = _grant_energy(caster, 25)
            healed = _apply_heal(state, caster, caster.max_hp * 0.15, healer=caster)
            state.log(
                f"★ Kill Reset! {caster.name} refunds `+{en}` EN & heals **{healed}** HP",
                highlight=True,
            )

    elif uid == "hollow_eclipse":
        if team_state.eclipse is not None:
            bonus = caster.atk * 0.50
            team_state.eclipse["stored"] += bonus
            state.log(
                f"⚡ **{caster.name}** surges **HOLLOW ECLIPSE** *(+{round(bonus)} charge)*",
                highlight=True,
            )
        else:
            team_state.eclipse = {
                "rounds_left": 2,
                "stored": 0.0,
                "caster_name": caster.name,
            }
            state.log(
                f"⚡ **{caster.name}** raises **HOLLOW ECLIPSE** *(2 rounds)*",
                highlight=True,
            )

    elif uid == "chrono_debt":
        if team_state.chrono is not None:
            state.log(
                f"⚡ **{caster.name}** accelerates **CHRONO DEBT**!",
                highlight=True,
            )
            for e in list(enemies):
                _apply_damage(state, e, caster.atk * 1.10, attacker=caster, label="Chrono Pulse")
        else:
            team_state.chrono = {
                "rounds_left": 2,
                "caster_atk": float(caster.atk),
                "caster_name": caster.name,
                "ally_peak_pct": {a.uid: a.hp_pct for a in allies},
                "enemy_healed": 0.0,
            }
            state.log(
                f"⚡ **{caster.name}** casts **CHRONO DEBT** *(rewinds in 2 rounds)*",
                highlight=True,
            )

    elif uid == "ashen_pact":
        ally = _pick_lowest_hp_pct(allies)
        heal_pct = 0.25 if is_solo else 0.18
        healed = _apply_heal(state, ally, ally.max_hp * heal_pct, healer=caster)
        if is_solo:
            _add_mod(ally.atk_mods, 0.20, 2, "ashen_solo_atk", replace_tag=True)
        team_state.ashen_pact = {"rounds_left": 2, "caster_name": caster.name}
        extra = " +20% ATK (2t)" if is_solo else ""
        state.log(
            f"⚡ **{caster.name}** invokes **ASHEN PACT** *(2r)* — {ally.name} `+{healed}` HP{extra}",
            highlight=True,
        )

    elif uid == "overclock_override":
        caster.overclock_count += 1
        if caster.overclock_count % 2 == 1:
            for a in allies:
                _add_mod(a.atk_mods, 0.45, 3, "overdrive_atk", replace_tag=True)
                _add_mod(a.spd_mods, 0.15, 3, "overdrive_spd", replace_tag=True)
                _add_mod(a.dmg_taken_mods, 0.15, 3, "overdrive_vuln", replace_tag=True)
                a.lifesteal_turns = 3
                a.lifesteal_pct = 0.15
            state.log(
                f"⚡ **{caster.name}** triggers **OVERCLOCK: OVERDRIVE** *(team +45% ATK, +15% SPD, 15% Lifesteal)*",
                highlight=True,
            )
        else:
            for a in allies:
                _cleanse_debuffs(a)
                _add_mod(a.def_mods, 0.50, 3, "bastion_def", replace_tag=True)
                a.regen_turns = 3
                a.regen_pct = 0.08
            state.log(
                f"⚡ **{caster.name}** triggers **OVERCLOCK: BASTION** *(cleanse, +50% DEF, 8% regen)*",
                highlight=True,
            )

    elif uid == "sovereign_collapse":
        my_total = sum(a.total_stats for a in allies)
        en_total = sum(e.total_stats for e in enemies)
        underdog = my_total < en_total
        mult = 2.20 if is_solo else 1.50
        targets = [_pick_lowest_hp_pct(enemies, respect_taunt=True)] if is_solo else list(enemies)

        state.log(
            f"⚡ **{caster.name}** drops **SOVEREIGN COLLAPSE** *({'Underdog' if underdog else 'Dominant'})*",
            highlight=True,
        )
        for e in targets:
            _strip_buffs(e)
            e.energy_lock_turns = 1
            _apply_damage(state, e, caster.atk * mult, attacker=caster, label="Collapse")
            if not underdog and e.alive:
                _apply_damage(
                    state,
                    e,
                    caster.atk * mult * 0.30,
                    attacker=caster,
                    is_true=True,
                    label="Collapse Bonus",
                )
        if underdog:
            for a in allies:
                if a.sovereign_stacks < 3:
                    a.sovereign_stacks += 1
                    bonus_hp = round(a.max_hp * 0.10)
                    a.max_hp += bonus_hp
                    a.hp = min(a.max_hp, a.hp + bonus_hp)
                    _add_mod(a.atk_mods, 0.10, None, f"sov_atk_{a.sovereign_stacks}")
                    _add_mod(a.def_mods, 0.10, None, f"sov_def_{a.sovereign_stacks}")
                    _add_mod(a.spd_mods, 0.10, None, f"sov_spd_{a.sovereign_stacks}")
            state.log("+ Underdog boost: team `+10%` all stats!", highlight=True)

    elif uid == "petals_to_stream":
        if team_state.ruan_mei is not None:
            team_state.ruan_mei["rounds_left"] = 2
            state.log(
                f"⚡ **{caster.name}** blooms **PETALS TO STREAM** *(refresh + Rebloom!)*",
                highlight=True,
            )
            for e in list(enemies):
                _apply_damage(
                    state,
                    e,
                    caster.atk * 0.60,
                    attacker=caster,
                    is_true=True,
                    is_triggered=True,
                    label="Rebloom",
                )
        else:
            team_state.ruan_mei = {
                "rounds_left": 2,
                "caster_atk": float(caster.atk),
                "caster_name": caster.name,
            }
            for e in enemies:
                e.energy = max(0, e.energy - 15)
                _add_mod(e.spd_mods, -0.12, 2, "ruan_mei_delay", replace_tag=True)
            state.log(
                f"⚡ **{caster.name}** unfolds **PETALS TO STREAM** *(2r: +25% DEF Ignore, +15% DMG, enemies delayed)*",
                highlight=True,
            )

    elif uid == "complete_combustion":
        _cleanse_debuffs(caster)
        healed = _apply_heal(state, caster, caster.max_hp * 0.20, healer=caster)
        caster.combustion_turns = 4  # turun jadi 3 full turn setelah _process_turn_end
        _add_mod(caster.spd_mods, 0.35, 4, "combustion_spd", replace_tag=True)
        _add_mod(caster.atk_mods, 0.40, 4, "combustion_atk", replace_tag=True)
        _set_flat_mod(caster.flat_atk_mods, round(caster.defense * 0.45), 4, "combustion_def_atk")
        caster.lifesteal_turns = max(caster.lifesteal_turns, 4)
        caster.lifesteal_pct = max(caster.lifesteal_pct, 0.15)
        state.log(
            f"⚡ **{caster.name}** ignites **COMPLETE COMBUSTION** *(+{healed} HP, +35% SPD, +40% ATK, DEF→ATK)*",
            highlight=True,
        )
        primary = _pick_lowest_hp_pct(enemies, respect_taunt=True)
        _apply_damage(state, primary, caster.atk * 1.40, attacker=caster, label="Combustion Blast")
        if primary.alive:
            _apply_damage(
                state,
                primary,
                caster.defense * 0.50,
                attacker=caster,
                is_true=True,
                label="Super Break",
            )
        for other in [e for e in enemies if e.uid != primary.uid and e.alive]:
            _apply_damage(state, other, caster.atk * 0.70, attacker=caster, label="Combustion Blast")

    elif uid == "told_ya_magic":
        mult = 1.65 if is_solo else 1.15
        _add_mod(caster.atk_mods, 0.35, 3, "the_herta_atk", replace_tag=True)
        state.log(
            f"⚡ **{caster.name}** casts **TOLD YA! MAGIC HAPPENS** *(+2 Interpretation, +35% ATK)*",
            highlight=True,
        )
        for e in list(enemies):
            e.interpretation_stacks = min(10, e.interpretation_stacks + 2)
            stacks = e.interpretation_stacks
            _apply_damage(state, e, caster.atk * mult, attacker=caster, label="Magic Happens")
            if e.alive and stacks > 0:
                _apply_damage(
                    state,
                    e,
                    caster.atk * 0.10 * stacks,
                    attacker=caster,
                    is_true=True,
                    label=f"Interpretation ×{stacks}",
                )
            if e.alive:
                e.interpretation_stacks = max(1, stacks // 2)
        en = _grant_energy(caster, 15)
        state.log(f"+ {caster.name} refunds `+{en}` EN")

    elif uid == "renewal_wave":
        living_allies = [a for a in allies if a.alive] or [caster]
        state.log(
            f"⚡ **{caster.name}** `({caster.spd} SPD)` unleashes **RENEWAL WAVE!**",
            highlight=True,
        )
        for a in living_allies:
            cleansed = _cleanse_debuffs(a)
            healed = _apply_heal(state, a, caster.atk * 0.95, healer=caster)
            _add_mod(a.dmg_taken_mods, -0.12, 2, "renewal_dr", replace_tag=True)
            parts = []
            if healed > 0:
                parts.append(f"+**{healed}** HP")
            if cleansed > 0:
                parts.append(f"cleansed {cleansed}")
            parts.append("12% DR 2t")
            state.log(f"↳ {a.name}: {', '.join(parts)}")

    elif uid == "rupture_echo":
        living_enemies = [e for e in enemies if e.alive]
        state.log(
            f"⚡ **{caster.name}** `({caster.spd} SPD)` unleashes **RUPTURE ECHO!**",
            highlight=True,
        )
        for e in list(living_enemies):
            if not e.alive:
                continue
            _apply_damage(state, e, caster.atk * 1.10, attacker=caster, label="Rupture Echo")
            if e.alive:
                _add_mod(e.dmg_taken_mods, 0.15, 2, "rupture_vuln", replace_tag=True)
                if e.hex_stacks > 0:
                    cap_atk = e.hex_cap_atk if e.hex_cap_atk > 0 else caster.atk
                    per_stack = min(e.max_hp * 0.035, cap_atk * 1.2)
                    _apply_damage(
                        state,
                        e,
                        per_stack * e.hex_stacks,
                        attacker=caster,
                        is_true=True,
                        is_triggered=True,
                        label=f"Hex Echo ×{e.hex_stacks}",
                    )
    elif uid == "sentinel_protocol":
        caster.sentinel_turns = 2
        caster.sentinel_charges = 2
        _add_mod(caster.dmg_taken_mods, -0.25, 2, "sentinel_dr", replace_tag=True)
        state.log(
            f"⚡ **{caster.name}** activates **SENTINEL PROTOCOL** *(25% DR, 2 Enhanced Counters)*",
            highlight=True,
        )
    elif uid == "citadel_impact":
        stacks = min(4, caster.bulwark_stacks)
        caster.bulwark_stacks = 0
        atk_mult = 1.20 if is_solo else 0.85
        def_dmg_mult = (1.20 if is_solo else 0.80) + 0.25 * stacks
        def_sh_mult = (0.50 if is_solo else 0.30) + (0.15 if is_solo else 0.10) * stacks
        raw_dmg = caster.atk * atk_mult + caster.defense * def_dmg_mult
        stack_txt = f" *(consumed {stacks} Bulwark)*" if stacks > 0 else ""
        state.log(
            f"⚡ **{caster.name}** unleashes **CITADEL IMPACT**!{stack_txt}",
            highlight=True,
        )
        for e in list(enemies):
            if not e.alive:
                continue
            label = f"Citadel +{stacks} Bwk" if stacks > 0 else "Citadel Impact"
            _apply_damage(state, e, raw_dmg, attacker=caster, label=label)
        for a in allies:
            if not a.alive:
                continue
            sh_turns = 3 if a.uid == caster.uid else 2
            delta = _apply_shield(
                a, caster.defense * def_sh_mult, turns=sh_turns, refresh_tag="aegis"
            )
            if delta > 0:
                state.log(f"+ {a.name} gains **{delta}** Shield *(Aegis {a.aegis_shield})*")
            elif a.aegis_shield > 0:
                state.log(f"+ {a.name} refreshes Aegis Shield *({a.aegis_shield})*")
    else:
        _cast_skill(state, caster)


# ---------- Turn & Round Lifecycle ----------
def _process_turn_start(state: BattleState, unit: Unit) -> None:
    unit.grudge_active = False
    unit.counter_stance = False
    unit.taunt_active = False
    unit.dmg_taken_mods[:] = [
        m for m in unit.dmg_taken_mods if m.get("tag") != "aegis_vow_dr"
    ]
    if unit.charging_stacks > 0:
        unit.charging_stacks -= 1

    if unit.regen_turns > 0:
        healed = _apply_heal(state, unit, unit.max_hp * unit.regen_pct, healer=unit)
        if healed > 0:
            state.log(f"+ {unit.name} regenerates **{healed}** HP *(Bastion)*")
        unit.regen_turns -= 1

    if unit.hex_stacks > 0 and unit.alive:
        per_stack = min(unit.max_hp * 0.035, unit.hex_cap_atk * 1.2)
        _apply_damage(
            state,
            unit,
            per_stack * unit.hex_stacks,
            is_true=True,
            is_triggered=True,
            label=f"Hex ×{unit.hex_stacks}",
        )


def _process_turn_end(unit: Unit) -> None:
    for mod_list in (
        unit.atk_mods,
        unit.def_mods,
        unit.spd_mods,
        unit.dmg_taken_mods,
        unit.flat_atk_mods,
        unit.flat_def_mods,
    ):
        _tick_mods(mod_list)
    if unit.lifesteal_turns > 0:
        unit.lifesteal_turns -= 1
    if unit.energy_lock_turns > 0:
        unit.energy_lock_turns -= 1
    if unit.combustion_turns > 0:
        unit.combustion_turns -= 1
    if unit.sentinel_turns > 0:
        unit.sentinel_turns -= 1
        if unit.sentinel_turns == 0:
            unit.sentinel_charges = 0
    if unit.aegis_shield_turns > 0:
        unit.aegis_shield_turns -= 1
        if unit.aegis_shield_turns == 0 and unit.aegis_shield > 0:
            unit.shield = max(0, unit.shield - unit.aegis_shield)
            unit.aegis_shield = 0


def _resolve_team_auras_round_end(state: BattleState) -> None:
    for side in ("player", "enemy"):
        opp = "enemy" if side == "player" else "player"
        ts = state.teams[side]

        if ts.eclipse is not None:
            ts.eclipse["rounds_left"] -= 1
            if ts.eclipse["rounds_left"] <= 0:
                blast = max(1, round(ts.eclipse["stored"]))
                ts.eclipse = None
                enemies = state.living(opp)
                allies = state.living(side)
                if enemies:
                    state.log(
                        f"💥 **Hollow Eclipse** detonates ({side.upper()}) for **{blast}** uncapped True DMG!",
                        highlight=True,
                    )
                    for e in list(enemies):
                        _apply_damage(
                            state, e, blast, is_true=True, is_triggered=True, label="Eclipse Blast"
                        )
                    for a in allies:
                        healed = _apply_heal(state, a, blast * 0.25)
                        if healed > 0:
                            state.log(f"+ {a.name} heals **{healed}** HP *(Eclipse)*")

        if ts.chrono is not None:
            ts.chrono["rounds_left"] -= 1
            if ts.chrono["rounds_left"] <= 0:
                cd = ts.chrono
                ts.chrono = None
                allies = state.living(side)
                enemies = state.living(opp)
                state.log(f"⏳ **Chrono Debt** resolves ({side.upper()})!", highlight=True)
                for a in allies:
                    peak = cd["ally_peak_pct"].get(a.uid, a.hp_pct)
                    target_pct = a.hp_pct + (peak - a.hp_pct) * 0.5
                    raw_heal = max(a.max_hp * 0.12, (target_pct - a.hp_pct) * a.max_hp)
                    healed = _apply_heal(state, a, raw_heal)
                    if healed > 0:
                        state.log(f"+ {a.name} rewinds `+{healed}` HP")
                    if a.chrono_spd_stacks < 2:
                        a.chrono_spd_stacks += 1
                        _add_mod(a.spd_mods, 0.12, None, f"chrono_spd_{a.chrono_spd_stacks}")
                for e in list(enemies):
                    _apply_damage(
                        state, e, cd["caster_atk"] * 1.20, is_triggered=True, label="Chrono Strike"
                    )
                    if e.alive and cd["enemy_healed"] > 0:
                        _apply_damage(
                            state,
                            e,
                            cd["enemy_healed"],
                            is_true=True,
                            is_triggered=True,
                            label="Chrono Debt",
                        )

        if ts.ashen_pact is not None:
            ts.ashen_pact["rounds_left"] -= 1
            if ts.ashen_pact["rounds_left"] <= 0:
                ts.ashen_pact = None
                state.log(f"• Ashen Pact fades ({side.upper()}).")

        if ts.ruan_mei is not None:
            ts.ruan_mei["rounds_left"] -= 1
            if ts.ruan_mei["rounds_left"] <= 0:
                rm = ts.ruan_mei
                ts.ruan_mei = None
                enemies = state.living(opp)
                if enemies:
                    state.log(
                        f"🌸 **Thanatoplum Rebloom** triggers ({side.upper()})!",
                        highlight=True,
                    )
                    for e in list(enemies):
                        _apply_damage(
                            state,
                            e,
                            rm["caster_atk"] * 0.60,
                            is_true=True,
                            is_triggered=True,
                            label="Rebloom",
                        )


def run_battle(
    players: list[Unit],
    enemies: list[Unit],
    mode: str = "team",
    max_turns: int | None = None,
) -> BattleResult:
    state = BattleState(units=players + enemies, mode=mode)
    start_line = f"=== Battle Start ({mode.upper()}) | Players: {len(players)} vs Enemies: {len(enemies)} ==="
    state.logs.append(start_line)
    state.highlights.append(start_line)

    order_preview = sorted(
        players + enemies, key=lambda u: (-u.spd, 0 if u.team == "player" else 1, u.uid)
    )
    turn_order_text = " → ".join(f"{u.name} ({u.spd})" for u in order_preview)
    snapshots: list[TurnSnapshot] = [
        _capture_snapshot(
            state,
            players,
            enemies,
            round_num=0,
            turn_num=0,
            actor_uid=None,
            actor_name=None,
            actor_team=None,
            events=[f"Battle begins!\n**Turn Order:** {turn_order_text}"],
        )
    ]

    winner = "draw"
    rounds_played = 0
    turn_counter = 0
    hit_turn_limit = False

    for r in range(1, MAX_ROUNDS + 1):
        state.round_num = r
        rounds_played = r
        state.logs.append(f"\n--- Round {r} ---")
        sd_announced = False

        order = sorted(
            [u for u in state.units if u.alive],
            key=lambda u: (-u.spd, 0 if u.team == "player" else 1, u.uid),
        )

        for unit in order:
            if max_turns is not None and turn_counter >= max_turns:
                hit_turn_limit = True
                break
            if not unit.alive:
                continue
            if not state.living("player") or not state.living("enemy"):
                break

            state.turn_events = []
            if r == SUDDEN_DEATH_ROUND + 1 and not sd_announced:
                state.log(
                    "🔥 **SUDDEN DEATH** — Healing locked to 0%, DMG rises +15%/round!",
                    highlight=True,
                )
                sd_announced = True

            _process_turn_start(state, unit)

            if unit.alive and state.living("player") and state.living("enemy"):
                is_raid_boss = (
                    unit.uid == "raid_boss" and len(state.living("player")) > 1
                )
                was_ult = unit.energy >= unit.max_energy and bool(unit.ult_id)
                state.in_ultimate = was_ult
                if is_raid_boss:
                    state._raid_hit_log = []

                try:
                    if was_ult:
                        _cast_ultimate(state, unit)
                    else:
                        _cast_skill(state, unit)

                    if is_raid_boss:
                        hit_log = getattr(state, "_raid_hit_log", None) or []
                        state._raid_hit_log = None
                        unique_targets = {h["target_uid"] for h in hit_log}

                        # Hanya splash kalau skill/ult tadi single-target (kena 1 pemain)
                        if len(unique_targets) == 1:
                            others = [
                                u for u in state.living("player") if u.uid not in unique_targets
                            ]
                            if others:
                                state.log("↳ **[Raid AoE]** Attack spreads to the whole party!")
                            for other in others:
                                got_hit = False
                                for h in hit_log:
                                    if not other.alive:
                                        break
                                    dmg_taken, _ = _apply_damage(
                                        state,
                                        other,
                                        h["raw_dmg"] * RAID_AOE_SPLASH_MULT,
                                        def_ignore=h["def_ignore"],
                                        is_triggered=True,
                                        attacker=unit,
                                        is_true=h["is_true"],
                                        label=h["label"],
                                        is_ultimate=was_ult,
                                    )
                                    if dmg_taken > 0:
                                        got_hit = True
                                # Beri energy ke anggota yang kena splash (1x per serangan bos)
                                if got_hit and other.alive:
                                    gain_amt = 15 if state.is_solo_side(other.team) else 10
                                    _grant_energy(other, gain_amt)
                finally:
                    state.in_ultimate = False
                    state._raid_hit_log = None

                _process_turn_end(unit)

            turn_counter += 1
            snapshots.append(
                _capture_snapshot(
                    state,
                    players,
                    enemies,
                    round_num=r,
                    turn_num=turn_counter,
                    actor_uid=unit.uid,
                    actor_name=unit.name,
                    actor_team=unit.team,
                    events=state.turn_events,
                )
            )
            if max_turns is not None and turn_counter >= max_turns:
                hit_turn_limit = True
                break

        if not hit_turn_limit and state.living("player") and state.living("enemy"):
            state.turn_events = []
            _resolve_team_auras_round_end(state)
            if state.turn_events:
                turn_counter += 1
                snapshots.append(
                    _capture_snapshot(
                        state,
                        players,
                        enemies,
                        round_num=r,
                        turn_num=turn_counter,
                        actor_uid=None,
                        actor_name="Field Effect",
                        actor_team="aura",
                        events=state.turn_events,
                    )
                )
                if max_turns is not None and turn_counter >= max_turns:
                    hit_turn_limit = True

        p_alive = bool(state.living("player"))
        e_alive = bool(state.living("enemy"))
        if not e_alive and p_alive:
            winner = "player"
            break
        if not p_alive and e_alive:
            winner = "enemy"
            break
        if not p_alive and not e_alive:
            winner = "draw"
            break
        if hit_turn_limit:
            break

    if winner == "draw" and state.living("player") and state.living("enemy"):
        p_pct = sum(u.hp_pct for u in players) / max(1, len(players))
        e_pct = sum(u.hp_pct for u in enemies) / max(1, len(enemies))
        winner = "player" if p_pct > e_pct else ("enemy" if e_pct > p_pct else "draw")
        reason = "Turn limit reached" if hit_turn_limit else "Round limit reached"
        outcome_txt = (
            "PLAYER WIN"
            if winner == "player"
            else ("ENEMY WIN" if winner == "enemy" else "DRAW")
        )
        summary_line = (
            f"⏱ **{reason} ({turn_counter} turns)** — "
            f"HP Left: Player **`{p_pct * 100:.1f}%`** vs Enemy **`{e_pct * 100:.1f}%`** → **{outcome_txt}**"
        )
        snapshots[-1].events.append(summary_line)
        state.logs.append(summary_line)

    snapshots[-1].winner = winner
    state.logs.append(f"\n=== Result: {winner.upper()} after {rounds_played} rounds ({turn_counter} turns) ===")

    return BattleResult(
        winner=winner,
        rounds=rounds_played,
        mode=mode,
        players=players,
        enemies=enemies,
        log_lines=state.logs,
        highlights=state.highlights,
        snapshots=snapshots,
    )
