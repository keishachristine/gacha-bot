from __future__ import annotations

import json
import random
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


# ============================================================
# Core Config & Feature Toggles
# ============================================================
MAX_ROUNDS = 20
SUDDEN_DEATH_ROUND = 15
WITHER_SEAL_HEAL_SHIELD_PENALTY = 1.0

# Toggle True DMG & DoT
ENABLE_TRUE_DMG = True
TRUE_DMG_FALLBACK_DEF_IGNORE = 0.0    # 0.0 = mitigasi DEF penuh saat True DMG dimatikan
DOT_IGNORES_DEF = True                # DoT damage scales from Max HP and ignores DEF

# Raid rules
RAID_AOE_SPLASH_MULT = 1.0            # 1.0 = 100% splash ke semua party

# Combat math
DMG_VARIANCE = 0.07                   # ±7% damage variance tiap hit langsung
DEFAULT_CRIT_RATE = 0.20              # 20% crit rate default
DEFAULT_CRIT_DMG = 1.50               # 150% crit damage default
WEAKNESS_CRIT_BONUS = 0.10            # +10% crit rate saat mengenai weakness
WEAKNESS_DMG_MULT = 1.50              # 1.5x damage saat mengenai weakness
ELEMENTAL_DISADVANTAGE_DMG_MULT = 0.50
NEUTRAL_ELEMENT_DMG_MULT = 1.0
MAX_DOT_STACKS = 5
MAX_EVASION = 0.30                    # cap dodge maksimal 30%
ULT_GRAZE_MULT = 0.50                 # ultimate yang ke-dodge tetap masuk 50% (GRAZED)

# File default abilities.json (otomatis dibaca jika berada di folder yang sama / working dir)
DEFAULT_ABILITIES_PATH = Path("abilities.json")


# ============================================================
# Elements & Roles
# ============================================================
ELEMENT_STRONG_VS: dict[str, list[str]] = {
    "Fire": ["Ice", "Lightning"],
    "Ice": ["Lightning", "Wind"],
    "Lightning": ["Neutral", "Wind"],
    "Wind": ["Fire", "Neutral"],
    "Neutral": ["Fire", "Ice"],
    "Dark": ["Light"],
    "Light": ["Dark"],
}

ELEMENT_ORDER: tuple[str, ...] = tuple(ELEMENT_STRONG_VS.keys())
ELEMENT_LOOKUP = {el.lower(): el for el in ELEMENT_ORDER}
ELEMENT_ALIASES = {
    "physical": "Neutral",
    "phys": "Neutral",
    "phy": "Neutral",
    "elec": "Lightning",
    "electro": "Lightning",
    "ltg": "Lightning",
    "quantum": "Dark",
    "quant": "Dark",
    "qua": "Dark",
    "imaginary": "Light",
    "img": "Light",
    "imag": "Light",
    "spectro": "Light",
    "havoc": "Dark",
}

ELEMENT_WEAK_VS: dict[str, list[str]] = {
    el: [other for other, targets in ELEMENT_STRONG_VS.items() if el in targets]
    for el in ELEMENT_ORDER
}

VALID_ROLES: tuple[str, ...] = (
    "Tank",
    "Bruiser",
    "Striker",
    "Sweeper",
    "Healer",
    "Buffer",
    "Debuffer",
)
ROLE_LOOKUP = {r.lower(): r for r in VALID_ROLES}
ROLE_ALIASES = {
    "preservation": "Tank",
    "defender": "Tank",
    "fighter": "Bruiser",
    "destruction": "Bruiser",
    "dps": "Striker",
    "the hunt": "Striker",
    "hunt": "Striker",
    "erudition": "Sweeper",
    "aoe": "Sweeper",
    "abundance": "Healer",
    "sustain": "Healer",
    "harmony": "Buffer",
    "support": "Buffer",
    "nihility": "Debuffer",
    "debuff": "Debuffer",
}


def normalize_element(element: str | None) -> str | None:
    if not element:
        return None
    key = element.strip().lower()
    return ELEMENT_LOOKUP.get(key) or ELEMENT_ALIASES.get(key)


def normalize_role(role: str | None) -> str:
    if not role:
        return "Striker"
    key = role.strip().lower()
    return ROLE_LOOKUP.get(key) or ROLE_ALIASES.get(key) or "Striker"


# ============================================================
# Metadata & Config Loader (Sinkron dengan abilities.json)
# ============================================================
DEFAULT_SKILL_SCHEDULES: dict[str, dict[str, Any]] = {
    "bastion_pulse": {"role": "Tank", "type": "active", "cooldown": 3, "start_round": 1, "energy_gain": 20},
    "sunder_strike": {"role": "Bruiser", "type": "active", "cooldown": 2, "start_round": 1, "energy_gain": 20},
    "mercy_shot": {"role": "Striker", "type": "active", "cooldown": 2, "start_round": 2, "energy_gain": {"on_cast": 20, "on_kill_bonus": 15}},
    "tempest_sweep": {"role": "Sweeper", "type": "active", "cooldown": 2, "start_round": 1, "energy_gain": 20},
    "cleave_erosion": {"role": "Sweeper", "type": "active", "cooldown": 2, "start_round": 2, "energy_gain": 20},
    "triage_mend": {"role": "Healer", "type": "active", "cooldown": 2, "start_round": 1, "energy_gain": 25},
    "overdose_barrier": {"role": "Healer", "type": "active", "cooldown": 2, "start_round": 2, "energy_gain": 25},
    "command_surge": {"role": "Buffer", "type": "active", "cooldown": 2, "start_round": 1, "energy_gain": {"self": 20, "highest_atk_ally": 15}},
    "blight_stack": {"role": "Debuffer", "type": "active", "cooldown": 2, "start_round": 1, "energy_gain": 20},
    "paralysis_hex": {"role": "Debuffer", "type": "active", "cooldown": 3, "start_round": 1, "energy_gain": {"on_success": 20, "on_fail": 10}},
    "rupture_detonate": {"role": "Debuffer", "type": "active", "cooldown": 2, "start_round": 2, "energy_gain": 20},
    "armor_shatter": {"role": "Debuffer", "type": "active", "cooldown": 2, "start_round": 1, "energy_gain": 20},
}

DEFAULT_ULT_COSTS: dict[str, int] = {
    "fortress_overdrive": 120,
    "colossus_slam": 110,
    "sacrifice_bulwark": 120,
    "cataclysm_release": 120,
    "unyielding_stance": 120,
    "earthbreaker_impact": 110,
    "final_execution": 120,
    "phantom_flurry": 120,
    "apex_overclock": 130,
    "supernova_collapse": 120,
    "domino_barrage": 120,
    "shatter_wave": 110,
    "sanctuary_pulse": 120,
    "miracle_revival": 140,
    "vital_renewal": 120,
    "grand_fanfare": 130,
    "energy_catalyst": 120,
    "tacticians_order": 120,
    "plague_eruption": 120,
    "null_verdict": 120,
    "absolute_freeze": 130,
    "vulnerability_curse": 110,
}

DEFAULT_ENERGY_RULES: dict[str, Any] = {
    "basic_energy_gain": {
        "Tank": 10,
        "Bruiser": 10,
        "Striker": 10,
        "Sweeper": 10,
        "Healer": 15,
        "Buffer": {"self": 10, "highest_atk_ally": 5},
        "Debuffer": 10,
    },
    "damage_taken_energy_gain": {
        "team": 10,
        "solo": 15,
    },
}

PASSIVE_SKILLS: frozenset[str] = frozenset({
    "aegis_decay",
    "martyr_taunt",
    "iron_link",
    "kinetic_vessel",
    "thorn_reprisal",
    "bloodforge",
    "crimson_hunger",
    "executioners_edge",
    "marked_prey",
    "echo_barrage",
    "chain_spark",
    "verdant_field",
    "last_grace",
    "precision_aura",
    "tailwind_cadence",
    "elemental_resonance",
    "wither_seal",
})


@dataclass
class AbilitiesConfig:
    energy_rules: dict[str, Any] = field(default_factory=lambda: dict(DEFAULT_ENERGY_RULES))
    skills: dict[str, dict[str, Any]] = field(default_factory=lambda: {k: dict(v) for k, v in DEFAULT_SKILL_SCHEDULES.items()})
    ultimates: dict[str, dict[str, Any]] = field(default_factory=dict)

    def is_active_skill(self, skill_id: str | None) -> bool:
        if not skill_id or skill_id in PASSIVE_SKILLS:
            return False
        meta = self.skills.get(skill_id)
        if meta is not None:
            return str(meta.get("type", "active")).lower() == "active"
        return skill_id in DEFAULT_SKILL_SCHEDULES

    def skill_role(self, skill_id: str | None) -> str | None:
        if not skill_id:
            return None
        meta = self.skills.get(skill_id) or DEFAULT_SKILL_SCHEDULES.get(skill_id)
        return meta.get("role") if meta else None

    def skill_cooldown(self, unit: "Unit") -> int:
        if unit.skill_max_cd is not None:
            return max(0, int(unit.skill_max_cd))
        meta = self.skills.get(unit.skill_id or "") or DEFAULT_SKILL_SCHEDULES.get(unit.skill_id or "")
        if meta and meta.get("cooldown") is not None:
            return max(0, int(meta["cooldown"]))
        return 3

    def skill_start_round(self, unit: "Unit") -> int:
        if unit.skill_start_round is not None:
            return max(1, int(unit.skill_start_round))
        meta = self.skills.get(unit.skill_id or "") or DEFAULT_SKILL_SCHEDULES.get(unit.skill_id or "")
        if meta and meta.get("start_round") is not None:
            return max(1, int(meta["start_round"]))
        return 1

    def skill_energy_gain(self, skill_id: str | None, key: str | None = None, default: int = 20) -> int:
        meta = self.skills.get(skill_id or "") or DEFAULT_SKILL_SCHEDULES.get(skill_id or "") or {}
        eg = meta.get("energy_gain")
        if isinstance(eg, (int, float)):
            return int(eg)
        if isinstance(eg, dict):
            if key and key in eg:
                return int(eg[key])
            return int(default)
        return int(default)

    def ult_energy_cost(self, ult_id: str | None, fallback: int = 120) -> int:
        if not ult_id:
            return fallback
        meta = self.ultimates.get(ult_id)
        if meta and meta.get("energy_cost") is not None:
            return max(1, int(meta["energy_cost"]))
        return DEFAULT_ULT_COSTS.get(ult_id, fallback)

    def basic_energy(self, role: str) -> tuple[int, int]:
        """Return (self_gain, highest_atk_ally_gain)."""
        table = self.energy_rules.get("basic_energy_gain") or DEFAULT_ENERGY_RULES["basic_energy_gain"]
        entry = table.get(role, 10)
        if isinstance(entry, dict):
            return int(entry.get("self", 10)), int(entry.get("highest_atk_ally", 0))
        return int(entry), 0

    def damage_taken_energy(self, is_solo: bool) -> int:
        table = self.energy_rules.get("damage_taken_energy_gain") or DEFAULT_ENERGY_RULES["damage_taken_energy_gain"]
        return int(table.get("solo", 15) if is_solo else table.get("team", 10))


def load_abilities_json(source: str | Path | dict[str, Any] = DEFAULT_ABILITIES_PATH) -> AbilitiesConfig:
    if isinstance(source, dict):
        data = source
    else:
        p = Path(source)
        if not p.exists():
            return AbilitiesConfig()
        data = json.loads(p.read_text(encoding="utf-8"))

    skills = {k: dict(v) for k, v in DEFAULT_SKILL_SCHEDULES.items()}
    for k, v in (data.get("skills") or {}).items():
        if isinstance(v, dict):
            skills[str(k)] = dict(v)

    return AbilitiesConfig(
        energy_rules=dict(data.get("energy_rules") or DEFAULT_ENERGY_RULES),
        skills=skills,
        ultimates={str(k): dict(v) for k, v in (data.get("ultimates") or {}).items() if isinstance(v, dict)},
    )


DEFAULT_ABILITIES_CONFIG = load_abilities_json()


def set_default_abilities_config(cfg: AbilitiesConfig) -> None:
    global DEFAULT_ABILITIES_CONFIG
    DEFAULT_ABILITIES_CONFIG = cfg


# ============================================================
# Modifier Helpers
# ============================================================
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


def _infer_scale_stat(
    unit: "Unit",
    allowed: tuple[str, ...],
    configured_stat: str | None = None,
) -> str:
    for stat in (configured_stat, unit.scale_stat):
        if stat:
            normalized_stat = stat.strip().lower()
            if normalized_stat in allowed:
                return normalized_stat
    # Fallback when an ability has no explicit slot-specific scale in global.json.
    if "hp" in allowed and unit.role in ("Tank", "Healer") and unit.max_hp >= unit.base_atk * 2.0:
        return "hp"
    if "def" in allowed and unit.base_def >= unit.base_atk * 1.05:
        return "def"
    return "atk" if "atk" in allowed else allowed[0]


def _bloodforge_steps(unit: "Unit") -> int:
    if unit.skill_id != "bloodforge":
        return 0
    missing_pct = max(0.0, (1.0 - unit.hp_pct) * 100.0)
    return min(7, int((missing_pct + 1e-9) // 10))


# ============================================================
# Core Data Models
# ============================================================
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
    max_energy: int = 120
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

    # Parameter kit baru (opsional, kompatibel penuh dengan pemanggilan lama)
    role: str | None = None
    scale_stat: str | None = None     # Legacy scale fallback for older character data
    skill_scale_stat: str | None = None
    ult_scale_stat: str | None = None
    echo_mode: str = "on_hit"         # "on_hit" | "on_being_hit" (untuk echo_barrage)
    skill_max_cd: int | None = None
    skill_start_round: int | None = None

    hp: int = 0
    shield: int = 0
    perm_shield: int = 0
    temp_shields: list[dict[str, int]] = field(default_factory=list)  # [{"val": int, "turns": int}]
    energy: int = 0
    alive: bool = True

    skill_cd: int = 0

    atk_mods: list[dict] = field(default_factory=list)
    def_mods: list[dict] = field(default_factory=list)
    spd_mods: list[dict] = field(default_factory=list)
    dmg_taken_mods: list[dict] = field(default_factory=list)
    dmg_dealt_mods: list[dict] = field(default_factory=list)
    crit_rate_mods: list[dict] = field(default_factory=list)
    crit_dmg_mods: list[dict] = field(default_factory=list)
    def_ignore_mods: list[dict] = field(default_factory=list)
    heal_shield_mods: list[dict] = field(default_factory=list)  # mis. null_verdict -0.35

    # Status efek baru (abilities.json)
    stun_turns: int = 0
    stun_immunity_turns: int = 0
    energy_lock_turns: int = 0
    taunt_turns: int = 0
    redirect_turns: int = 0          # sacrifice_bulwark (50% redirect)
    unyielding_turns: int = 0        # unyielding_stance (unlimited counter + buff)

    regen_turns: int = 0
    regen_flat_amount: int = 0       # vital_renewal: 8% caster Max HP

    lifesteal_pct: float = 0.0       # crimson_hunger stack (0.10..0.50)
    temp_lifesteal_turns: int = 0
    temp_lifesteal_pct: float = 0.0  # unyielding_stance: 0.20

    dot_stacks: int = 0              # blight_stack / plague_eruption (1% Max HP/stack)
    lock_on_stacks: int = 0          # marked_prey (+8%/stack, max 5)
    lock_on_owner_uid: str | None = None
    lock_on_target_uid: str | None = None

    kinetic_stored: float = 0.0      # kinetic_vessel
    thorn_used_round: int = 0        # thorn_reprisal (1x/round)
    echo_hit_used_round: int = 0     # echo_barrage on_being_hit (1x/round)
    chain_spark_round: int = 0       # chain_spark (max 2x/round)
    chain_spark_count: int = 0

    grace_used: bool = False         # last_grace
    grace_invuln_action: bool = False
    command_surge_pending: bool = False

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
        if self.role:
            self.role = normalize_role(self.role)
        else:
            inferred = (
                DEFAULT_ABILITIES_CONFIG.skill_role(self.skill_id)
                or (
                    DEFAULT_ABILITIES_CONFIG.ultimates.get(self.ult_id or "", {}).get("role")
                )
            )
            self.role = normalize_role(inferred)
        if self.hp <= 0:
            self.hp = self.max_hp
        if self.shield > 0 and self.perm_shield == 0 and not self.temp_shields:
            self.perm_shield = self.shield
        self.crit_rate = max(0.0, min(1.0, self.crit_rate + self.bonus_crit_rate))
        self.crit_dmg = max(1.0, self.crit_dmg + self.bonus_crit_dmg)

    def sync_shield(self) -> int:
        self.perm_shield = max(0, self.perm_shield)
        self.shield = self.perm_shield + sum(max(0, t["val"]) for t in self.temp_shields)
        return self.shield

    @property
    def atk(self) -> int:
        bf_bonus = 0.06 * _bloodforge_steps(self)
        mult = max(0.20, 1.0 + bf_bonus + sum(m["pct"] for m in self.atk_mods))
        return max(1, round(self.base_atk * mult))

    @property
    def defense(self) -> int:
        mult = max(0.20, 1.0 + sum(m["pct"] for m in self.def_mods))
        return max(1, round(self.base_def * mult))

    @property
    def spd(self) -> int:
        mult = max(0.30, 1.0 + sum(m["pct"] for m in self.spd_mods))
        return max(1, round(self.base_spd * mult))

    @property
    def eff_dmg_bonus(self) -> float:
        return max(0.0, self.dmg_bonus + sum(m["pct"] for m in self.dmg_dealt_mods))

    @property
    def eff_crit_rate(self) -> float:
        return max(0.0, min(1.0, self.crit_rate + sum(m["pct"] for m in self.crit_rate_mods)))

    @property
    def eff_crit_dmg(self) -> float:
        return max(1.0, self.crit_dmg + sum(m["pct"] for m in self.crit_dmg_mods))

    @property
    def eff_def_ignore(self) -> float:
        return max(0.0, min(1.0, self.bonus_def_ignore + sum(m["pct"] for m in self.def_ignore_mods)))

    @property
    def dmg_taken_mult(self) -> float:
        return max(0.25, 1.0 + sum(m["pct"] for m in self.dmg_taken_mods))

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
    max_energy: int = 120
    role: str = "Striker"
    skill_cd: int = 0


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
    pass


@dataclass
class BattleState:
    units: list[Unit]
    mode: str  # "solo" or "team"
    config: AbilitiesConfig = field(default_factory=lambda: DEFAULT_ABILITIES_CONFIG)
    enable_true_dmg: bool = ENABLE_TRUE_DMG
    teams: dict[str, TeamState] = field(
        default_factory=lambda: {"player": TeamState(), "enemy": TeamState()}
    )
    initial_sizes: dict[str, int] = field(default_factory=dict)
    logs: list[str] = field(default_factory=list)
    turn_events: list[str] = field(default_factory=list)
    highlights: list[str] = field(default_factory=list)
    round_num: int = 1
    in_ultimate: bool = False

    # Pelacak per-aksi
    _action_dmg_dealt: int = 0
    _action_hit_enemies: list[str] = field(default_factory=list)
    _action_grace_units: list[str] = field(default_factory=list)
    _action_had_attack: bool = False
    _raid_hit_log: list[dict[str, Any]] | None = None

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

    def alive_with_skill(self, team: str, skill_id: str) -> Unit | None:
        for u in self.living(team):
            if u.skill_id == skill_id:
                return u
        return None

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


# ============================================================
# Tags & Snapshots
# ============================================================
def _unit_tags(u: Unit) -> list[str]:
    tags: list[str] = []
    if u.skill_cd > 0:
        tags.append(f"CD:{u.skill_cd}")
    if u.stun_turns > 0:
        tags.append("STUN")
    elif u.stun_immunity_turns > 0:
        tags.append("Stun-Imm")
    if u.energy_lock_turns > 0:
        tags.append("EN-Lock")
    if u.taunt_turns > 0 or u.skill_id == "martyr_taunt":
        tags.append("Taunt")
    if u.redirect_turns > 0:
        tags.append(f"Link50 {u.redirect_turns}t")
    elif u.skill_id == "iron_link":
        tags.append("Link20")
    if u.unyielding_turns > 0:
        tags.append(f"Unyield {u.unyielding_turns}t")
    if u.dot_stacks > 0:
        tags.append(f"DoT×{u.dot_stacks}")
    if u.lock_on_stacks > 0:
        tags.append(f"Lock×{u.lock_on_stacks}")
    if u.kinetic_stored >= 1:
        tags.append(f"Kin:{round(u.kinetic_stored)}")
    if u.lifesteal_pct > 0:
        tags.append(f"LS+{round(u.lifesteal_pct * 100)}%")
    if u.regen_turns > 0:
        tags.append(f"Reg {u.regen_turns}t")
    if u.command_surge_pending:
        tags.append("Cmd+50%")
    if u.skill_id == "bloodforge" and _bloodforge_steps(u) > 0:
        tags.append(f"BF×{_bloodforge_steps(u)}")
    return tags


def _aura_tags(state: BattleState, side: str) -> list[str]:
    opp = "enemy" if side == "player" else "player"
    auras: list[str] = []
    if state.alive_with_skill(side, "aegis_decay") is not None:
        dr_pct = max(1, 21 - state.round_num)
        auras.append(f"Aegis DR {dr_pct}%")
    if state.alive_with_skill(side, "verdant_field") is not None:
        auras.append("Verdant")
    if state.alive_with_skill(side, "last_grace") is not None:
        auras.append("Grace")
    if state.alive_with_skill(side, "precision_aura") is not None:
        auras.append("Precision")
    if state.alive_with_skill(side, "tailwind_cadence") is not None:
        auras.append("Tailwind")
    if state.alive_with_skill(side, "elemental_resonance") is not None:
        auras.append("Resonance")
    wither_active = state.alive_with_skill(opp, "wither_seal") is not None
    null_verdict_penalty = max(
        (
            sum(-mod["pct"] for mod in ally.heal_shield_mods if mod["pct"] < 0)
            for ally in state.living(side)
        ),
        default=0.0,
    )
    if wither_active and null_verdict_penalty > 0:
        auras.append(
            f"Wither -{round(WITHER_SEAL_HEAL_SHIELD_PENALTY * 100)}% "
            "(Null Verdict does not stack)"
        )
    elif wither_active:
        auras.append(
            f"Wither -{round(WITHER_SEAL_HEAL_SHIELD_PENALTY * 100)}%"
        )
    elif null_verdict_penalty > 0:
        auras.append(f"Null Verdict -{round(null_verdict_penalty * 100)}%")
    return auras


def _snapshot_unit(u: Unit) -> UnitSnapshot:
    u.sync_shield()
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
        role=u.role or "Striker",
        skill_cd=u.skill_cd,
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
        player_auras=_aura_tags(state, "player"),
        enemy_auras=_aura_tags(state, "enemy"),
        winner=winner,
    )


# ============================================================
# Targeting & Utility Helpers
# ============================================================
def _respect_taunt(units: list[Unit], respect_taunt: bool) -> list[Unit]:
    if respect_taunt:
        taunted = [u for u in units if u.taunt_turns > 0 or u.skill_id == "martyr_taunt"]
        if taunted:
            return taunted
    return units


def _pick_lowest_hp_pct(units: list[Unit], respect_taunt: bool = False) -> Unit:
    pool = _respect_taunt(units, respect_taunt)
    return min(pool, key=lambda u: (u.hp_pct, u.hp, u.uid))


def _pick_highest_hp(units: list[Unit]) -> Unit:
    return max(units, key=lambda u: (u.hp, u.max_hp, u.uid))


def _pick_highest_atk(units: list[Unit]) -> Unit:
    return max(units, key=lambda u: (u.atk, u.hp, u.uid))


def _pick_support_ally(allies: list[Unit], caster: Unit, is_solo: bool) -> Unit:
    if is_solo:
        return caster
    others = [a for a in allies if a.uid != caster.uid]
    return _pick_highest_atk(others or allies)


def _grant_energy(unit: Unit, amount: int) -> int:
    if not unit.alive or unit.energy_lock_turns > 0 or amount <= 0:
        return 0
    old = unit.energy
    unit.energy = min(unit.max_energy, unit.energy + amount)
    return unit.energy - old


def _incoming_heal_shield_mult(state: BattleState, target: Unit) -> float:
    opp = "enemy" if target.team == "player" else "player"
    if state.alive_with_skill(opp, "wither_seal") is not None:
        return 1.0 - WITHER_SEAL_HEAL_SHIELD_PENALTY
    penalty = 0.0
    for m in target.heal_shield_mods:
        if m["pct"] < 0:
            penalty += abs(m["pct"])
    return max(0.10, 1.0 - penalty)


def _has_elem_advantage(attacker: Unit, target: Unit) -> bool:
    atk_el = normalize_element(attacker.element) or attacker.element
    tgt_el = normalize_element(target.element) or target.element
    return tgt_el in ELEMENT_STRONG_VS.get(atk_el, [])


def _elemental_damage_multiplier(attacker: Unit, target: Unit) -> float:
    if _has_elem_advantage(attacker, target):
        return WEAKNESS_DMG_MULT
    if _has_elem_advantage(target, attacker):
        return ELEMENTAL_DISADVANTAGE_DMG_MULT
    return NEUTRAL_ELEMENT_DMG_MULT


def _eff_crit_rate(state: BattleState, attacker: Unit, weak_hit: bool, extra_cr: float = 0.0) -> float:
    cr = attacker.eff_crit_rate + extra_cr
    if state.alive_with_skill(attacker.team, "precision_aura") is not None:
        cr += 0.10
    if weak_hit:
        cr += WEAKNESS_CRIT_BONUS
    return max(0.0, min(1.0, cr))


def _eff_crit_dmg(state: BattleState, attacker: Unit) -> float:
    cd = attacker.eff_crit_dmg
    if state.alive_with_skill(attacker.team, "precision_aura") is not None:
        cd += 0.22
    return max(1.0, cd)


def _eff_spd(state: BattleState, unit: Unit) -> int:
    mult = max(0.30, 1.0 + sum(m["pct"] for m in unit.spd_mods))
    if state.alive_with_skill(unit.team, "tailwind_cadence") is not None:
        mult += 0.15
    return max(1, round(unit.base_spd * mult))


def _apply_shield(
    state: BattleState,
    target: Unit,
    raw_amount: float,
    turns: int | None = None,
) -> int:
    if not target.alive or raw_amount <= 0:
        return 0
    actual = max(0, round(raw_amount * _incoming_heal_shield_mult(state, target)))
    if actual <= 0:
        return 0
    if turns is None:
        target.perm_shield += actual
    else:
        target.temp_shields.append({"val": actual, "turns": turns})
    target.sync_shield()
    return actual


def _remove_all_shields(target: Unit) -> int:
    removed = target.sync_shield()
    target.perm_shield = 0
    target.temp_shields.clear()
    target.sync_shield()
    return removed


def _consume_shield(target: Unit, dmg_int: int) -> int:
    target.sync_shield()
    left = dmg_int
    used = 0
    # Pakai Shield berdurasi paling pendek dulu agar tidak membuang Shield permanen
    if target.temp_shields:
        target.temp_shields.sort(key=lambda s: s["turns"])
        kept: list[dict[str, int]] = []
        for s in target.temp_shields:
            if left <= 0:
                kept.append(s)
                continue
            take = min(s["val"], left)
            s["val"] -= take
            left -= take
            used += take
            if s["val"] > 0:
                kept.append(s)
        target.temp_shields = kept
    if left > 0 and target.perm_shield > 0:
        take = min(target.perm_shield, left)
        target.perm_shield -= take
        left -= take
        used += take
    target.sync_shield()
    return used


def _apply_heal(
    state: BattleState,
    target: Unit,
    raw_amount: float,
    healer: Unit | None = None,
    bypass_sudden_death: bool = False,
    bypass_anti_heal: bool = False,
) -> tuple[int, int]:
    """Return (actual_healed, excess_before_cap)."""
    if not target.alive or raw_amount <= 0:
        return 0, 0
    if not bypass_sudden_death and state.round_num > SUDDEN_DEATH_ROUND:
        return 0, 0
    mult = 1.0 if bypass_anti_heal else _incoming_heal_shield_mult(state, target)
    actual_amt = max(0, round(raw_amount * mult))
    if actual_amt <= 0:
        return 0, 0
    missing = max(0, target.max_hp - target.hp)
    recovered = min(missing, actual_amt)
    excess = max(0, actual_amt - recovered)
    if recovered > 0:
        target.hp += recovered
        if healer is not None:
            healer.total_heal_done += recovered
    return recovered, excess


def _cleanse_one_debuff(unit: Unit, can_cleanse_stun: bool = False) -> bool:
    """
    Membersihkan 1 debuff aktif.
    - Tidak pernah menghapus Anti-Heal aura pasif (wither_seal).
    - Hanya menghapus Stun jika can_cleanse_stun=True (tacticians_order).
    - Lock-On dari Marked Prey adalah mark, bukan debuff yang dapat dihapus.
    """
    if can_cleanse_stun and unit.stun_turns > 0:
        unit.stun_turns = 0
        unit.stun_immunity_turns = 1
        return True
    if unit.energy_lock_turns > 0:
        unit.energy_lock_turns = 0
        return True
    for i, m in enumerate(unit.heal_shield_mods):
        if m["turns"] is not None and m["pct"] < 0:
            unit.heal_shield_mods.pop(i)
            return True
    if unit.dot_stacks > 0:
        unit.dot_stacks = 0
        return True
    for i, m in enumerate(unit.dmg_taken_mods):
        if m["turns"] is not None and m["pct"] > 0:
            unit.dmg_taken_mods.pop(i)
            return True
    for mod_list in (unit.def_mods, unit.spd_mods, unit.atk_mods):
        for i, m in enumerate(mod_list):
            if m["turns"] is not None and m["pct"] < 0:
                mod_list.pop(i)
                return True
    return False


def _strip_buffs(target: Unit, max_remove: int = 1) -> int:
    """Menghapus hingga max_remove buff aktif (tidak menyentuh aura pasif)."""
    removed = 0
    for mod_list in (
        target.atk_mods,
        target.def_mods,
        target.spd_mods,
        target.dmg_dealt_mods,
        target.crit_rate_mods,
        target.crit_dmg_mods,
        target.def_ignore_mods,
    ):
        for i in range(len(mod_list) - 1, -1, -1):
            if removed >= max_remove:
                return removed
            m = mod_list[i]
            if m["turns"] is not None and m["pct"] > 0:
                if m.get("tag") == "command_surge_atk":
                    target.command_surge_pending = False
                mod_list.pop(i)
                removed += 1
    for i in range(len(target.dmg_taken_mods) - 1, -1, -1):
        if removed >= max_remove:
            return removed
        m = target.dmg_taken_mods[i]
        if m["turns"] is not None and m["pct"] < 0:
            target.dmg_taken_mods.pop(i)
            removed += 1
    if removed < max_remove and target.taunt_turns > 0:
        target.taunt_turns = 0
        removed += 1
    if removed < max_remove and target.regen_turns > 0:
        target.regen_turns = 0
        removed += 1
    if removed < max_remove and target.temp_lifesteal_turns > 0:
        target.temp_lifesteal_turns = 0
        target.temp_lifesteal_pct = 0.0
        removed += 1
    if removed < max_remove and target.unyielding_turns > 0:
        target.unyielding_turns = 0
        removed += 1
    if removed < max_remove and target.redirect_turns > 0:
        target.redirect_turns = 0
        removed += 1
    if removed < max_remove and target.sync_shield() > 0:
        _remove_all_shields(target)
        removed += 1
    return removed


def _apply_stun(state: BattleState, target: Unit, source_name: str = "") -> bool:
    if not target.alive:
        return False
    if target.stun_immunity_turns > 0:
        state.log(f"↳ {target.name} is **immune to Stun**!")
        return False
    target.stun_turns = 1
    src = f" *({source_name})*" if source_name else ""
    state.log(f"↳ ❄ **{target.name}** is **STUNNED** for 1 turn!{src}", highlight=True)
    return True


def _update_lock_on(state: BattleState, attacker: Unit, target: Unit) -> None:
    if attacker.skill_id != "marked_prey":
        return
    if attacker.lock_on_target_uid and attacker.lock_on_target_uid != target.uid:
        for u in state.units:
            if u.uid == attacker.lock_on_target_uid and u.lock_on_owner_uid == attacker.uid:
                u.lock_on_stacks = 0
                u.lock_on_owner_uid = None
    attacker.lock_on_target_uid = target.uid
    if target.alive:
        target.lock_on_owner_uid = attacker.uid
        target.lock_on_stacks = min(5, target.lock_on_stacks + 1)


def _clear_lock_on_on_death(state: BattleState, dead_unit: Unit) -> None:
    dead_unit.lock_on_stacks = 0
    dead_unit.lock_on_owner_uid = None
    for u in state.units:
        if u.lock_on_target_uid == dead_unit.uid:
            u.lock_on_target_uid = None


def _dot_damage_per_round(target: Unit) -> float:
    return target.max_hp * 0.01 * min(MAX_DOT_STACKS, max(0, target.dot_stacks))


def _trigger_dots(state: BattleState, target: Unit, attacker: Unit | None, factor: float, label: str) -> None:
    if not target.alive or target.dot_stacks <= 0:
        return
    raw = _dot_damage_per_round(target) * factor
    _apply_damage(
        state,
        target,
        raw,
        attacker=attacker,
        def_ignore=1.0 if DOT_IGNORES_DEF else 0.0,
        is_triggered=True,
        skip_avoid_crit=True,
        label=f"{label} ×{target.dot_stacks}",
    )


def _active_lifesteal_pct(unit: Unit) -> float:
    return unit.lifesteal_pct + (unit.temp_lifesteal_pct if unit.temp_lifesteal_turns > 0 else 0.0)


# ============================================================
# Damage Resolution (ENABLE_TRUE_DMG=False -> Mitigasi Normal)
# ============================================================
def _handle_defeat(state: BattleState, target: Unit, attacker: Unit | None) -> bool:
    """Return True jika target benar-benar mati."""
    # 1) last_grace (selama pemilik masih hidup)
    if not target.grace_used and state.alive_with_skill(target.team, "last_grace") is not None:
        target.hp = 1
        target.grace_used = True
        target.grace_invuln_action = True
        state._action_grace_units.append(target.uid)
        state.log(f"★ **Last Grace** saves **{target.name}** at 1 HP! *(immune rest of action)*", highlight=True)
        return False
    # 2) Vestige 6 / e6_revive
    if target.e6_revive:
        target.hp = 1
        target.e6_revive = False
        state.log(f"★ **Vestige 6** saves **{target.name}** at 1 HP!", highlight=True)
        return False

    target.hp = 0
    target.alive = False
    _clear_lock_on_on_death(state, target)
    state.log(f"✖ **{target.name}** is defeated!", highlight=True)

    # Kinetic Vessel: jika mati sebelum melepaskan, 60% stored damage ke semua ally lain
    if target.skill_id == "kinetic_vessel" and target.kinetic_stored > 0:
        backlash = target.kinetic_stored * 0.60
        target.kinetic_stored = 0.0
        other_allies = [a for a in state.living(target.team) if a.uid != target.uid]
        if other_allies:
            state.log(
                f"💥 **{target.name}**'s **Kinetic Vessel** ruptures — **{round(backlash)}** DMG to allies!",
                highlight=True,
            )
            for a in list(other_allies):
                if a.alive:
                    _apply_damage(
                        state, a, backlash,
                        is_triggered=True, skip_avoid_crit=True, label="Kinetic Rupture",
                    )

    # Chain Spark: maks 2x per round ketika musuh tumbang
    for cs in list(state.living("enemy" if target.team == "player" else "player")):
        if cs.skill_id != "chain_spark":
            continue
        if cs.chain_spark_round != state.round_num:
            cs.chain_spark_round = state.round_num
            cs.chain_spark_count = 0
        if cs.chain_spark_count >= 2:
            continue
        rem = state.enemies_of(cs)
        if not rem:
            continue
        cs.chain_spark_count += 1
        en = _grant_energy(cs, state.config.skill_energy_gain("chain_spark", "on_blast", 5))
        state.log(
            f"↳ **{cs.name}** triggers **Chain Spark** *({cs.chain_spark_count}/2, +{en} EN)*",
            highlight=True,
        )
        for e in list(rem):
            if e.alive:
                _apply_damage(
                    state, e, cs.atk * 0.55,
                    attacker=cs, is_triggered=True, is_followup=True, label="Chain Spark",
                )
    return True


def _apply_damage(
    state: BattleState,
    target: Unit,
    raw_dmg: float,
    attacker: Unit | None = None,
    is_true: bool = False,
    def_ignore: float = 0.0,
    is_triggered: bool = False,
    is_counter: bool = False,
    is_followup: bool = False,
    is_redirect: bool = False,
    skip_avoid_crit: bool = False,
    label: str = "",
    is_ultimate: bool | None = None,
    extra_crit_rate: float = 0.0,
    extra_crit_dmg: float = 0.0,
    final_dmg_mult: float = 1.0,
    is_pre_mitigated: bool = False,
) -> tuple[int, bool]:
    if not target.alive or raw_dmg <= 0:
        return 0, False

    if target.grace_invuln_action:
        if label:
            state.log(f"↳ {target.name} is protected by **Last Grace**! *({label})*")
        return 0, False

    hit_log = state._raid_hit_log
    if (
        hit_log is not None
        and not is_redirect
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

    effective_is_true = bool(is_true and state.enable_true_dmg)
    converted_from_true = bool(is_true and not state.enable_true_dmg)
    no_dodge_crit = bool(is_triggered or is_redirect or skip_avoid_crit or converted_from_true)

    dmg = raw_dmg
    weak_hit = False
    hit_tag = "normal"

    if not effective_is_true and not is_pre_mitigated:
        atk_ign = attacker.eff_def_ignore if attacker is not None else 0.0
        fallback_ign = TRUE_DMG_FALLBACK_DEF_IGNORE if converted_from_true else 0.0
        eff_def_ignore = min(1.0, max(def_ignore, fallback_ign) + atk_ign)
        eff_def = target.defense * max(0.0, 1.0 - eff_def_ignore)
        dmg *= 200.0 / (200.0 + eff_def)
        dmg *= target.dmg_taken_mult

        # Lock-On (+8% per stack, max +40%)
        if target.lock_on_stacks > 0:
            dmg *= 1.0 + 0.08 * target.lock_on_stacks

        if attacker is not None:
            atk_dmg_bonus = attacker.eff_dmg_bonus
            if atk_dmg_bonus > 0:
                dmg *= 1.0 + atk_dmg_bonus

        # Damage Reduction (gear/buff + Bloodforge + Aegis Decay)
        dr = target.dmg_reduction + 0.04 * _bloodforge_steps(target)
        if state.alive_with_skill(target.team, "aegis_decay") is not None:
            dr += max(1, 21 - state.round_num) / 100.0
        if dr > 0:
            dmg *= max(0.10, 1.0 - min(0.90, dr))

        # Martyr Taunt (+35% untuk pemilik, -15% untuk ally lain)
        if attacker is not None and attacker.team != target.team:
            martyr = state.alive_with_skill(target.team, "martyr_taunt")
            if martyr is not None:
                dmg *= 1.35 if martyr.uid == target.uid else 0.85

        # Executioner's Edge (+30% final dmg bila target HP% < attacker HP%)
        if (
            attacker is not None
            and attacker.team != target.team
            and attacker.skill_id == "executioners_edge"
            and target.hp_pct < attacker.hp_pct
        ):
            dmg *= 1.30

        dmg *= final_dmg_mult

        # Dodge -> Variance -> Crit khusus serangan langsung
        if attacker is not None and attacker.team != target.team and not no_dodge_crit:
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
                cr = _eff_crit_rate(state, attacker, weak_hit, extra_cr=extra_crit_rate)
                if random.random() < cr:
                    dmg *= max(1.0, _eff_crit_dmg(state, attacker) + extra_crit_dmg)
                    hit_tag = "crit"
                    attacker.total_crits += 1
    else:
        dmg *= final_dmg_mult

    if attacker is not None and attacker.team != target.team:
        weak_hit = _has_elem_advantage(attacker, target)
        dmg *= _elemental_damage_multiplier(attacker, target)
        if weak_hit and state.alive_with_skill(attacker.team, "elemental_resonance") is not None:
            dmg *= 1.15

    if state.round_num > SUDDEN_DEATH_ROUND:
        dmg *= 1.0 + 0.15 * (state.round_num - SUDDEN_DEATH_ROUND)

    dmg_int = max(1, round(dmg))

    # Redirect: sacrifice_bulwark (50%) menggantikan iron_link (25% -> 20%), tidak stack
    if not is_triggered and not is_redirect and attacker is not None and attacker.team != target.team:
        redirector = next(
            (a for a in state.allies_of(target) if a.uid != target.uid and a.redirect_turns > 0),
            None,
        )
        redir_ratio, redir_mit, redir_label = 0.0, 1.0, ""
        if redirector is not None:
            redir_ratio, redir_mit, redir_label = 0.50, 1.0, "Sacrifice Bulwark"
        else:
            linker = next(
                (a for a in state.allies_of(target) if a.uid != target.uid and a.skill_id == "iron_link"),
                None,
            )
            if linker is not None:
                redirector = linker
                redir_ratio, redir_mit, redir_label = 0.25, 0.80, "Iron Link"
        if redirector is not None and redir_ratio > 0:
            split = round(dmg_int * redir_ratio)
            dmg_int = max(1, dmg_int - split)
            redir_dmg = max(1, round(split * redir_mit))
            _apply_damage(
                state,
                redirector,
                redir_dmg,
                attacker=attacker,
                is_triggered=True,
                is_redirect=True,
                is_pre_mitigated=True,
                skip_avoid_crit=True,
                label=redir_label,
            )

    shield_used = 0 if effective_is_true else _consume_shield(target, dmg_int)
    hp_dmg = dmg_int - shield_used
    target.hp -= hp_dmg

    if attacker is not None and attacker.team != target.team:
        attacker.total_dmg_dealt += dmg_int
        if not is_redirect:
            state._action_dmg_dealt += dmg_int
            if not is_triggered and target.uid not in state._action_hit_enemies:
                state._action_hit_enemies.append(target.uid)
        # Elemental Resonance: +5 EN saat menyerang target yang weak
        if weak_hit and not is_triggered and not is_redirect:
            if state.alive_with_skill(attacker.team, "elemental_resonance") is not None:
                _grant_energy(attacker, state.config.skill_energy_gain("elemental_resonance", "on_weak_hit", 5))

    # Kinetic Vessel: simpan 50% HP damage yang diterima (setelah DR & Shield)
    if target.skill_id == "kinetic_vessel" and hp_dmg > 0:
        target.kinetic_stored += hp_dmg * 0.50

    if label:
        wtag = " [WEAK]" if weak_hit else ""
        stag = f" ({shield_used} absorbed)" if shield_used > 0 else ""
        ttag = " True" if effective_is_true else ""
        if hit_tag == "crit":
            ctag = " 💥 **CRIT!**"
        elif hit_tag == "graze":
            ctag = " ⚡ **GRAZED!**"
        else:
            ctag = ""
        state.log(f"↳ {target.name} takes **{dmg_int}**{ttag} DMG{ctag}{wtag}{stag} *({label})*")

    # Lifesteal penyerang (Crimson Hunger tetap bekerja saat Sudden Death)
    if not is_triggered and not is_redirect and attacker is not None and attacker.alive and attacker.team != target.team and hp_dmg > 0:
        ls_perm = attacker.lifesteal_pct
        ls_temp = attacker.temp_lifesteal_pct if attacker.temp_lifesteal_turns > 0 else 0.0
        if ls_perm > 0:
            healed, _ = _apply_heal(
                state, attacker, dmg_int * ls_perm, healer=attacker, bypass_sudden_death=True
            )
            if healed > 0:
                state.log(f"+ {attacker.name} lifesteals **{healed}** HP *(Crimson Hunger)*")
        if ls_temp > 0:
            healed, _ = _apply_heal(state, attacker, dmg_int * ls_temp, healer=attacker)
            if healed > 0:
                state.log(f"+ {attacker.name} lifesteals **{healed}** HP *(Unyielding)*")

    killed = False
    if target.hp <= 0:
        killed = _handle_defeat(state, target, attacker)

    # Energy on hit
    if target.alive and not is_triggered and not is_redirect and attacker is not None and attacker.team != target.team:
        gain_amt = state.config.damage_taken_energy(state.is_solo_side(target.team))
        _grant_energy(target, gain_amt)

    # Counter & On-being-hit follow-ups (hanya dari hit langsung musuh)
    if (
        not is_triggered
        and not is_counter
        and not is_followup
        and not is_redirect
        and target.alive
        and attacker is not None
        and attacker.alive
        and attacker.team != target.team
    ):
        # Unyielding Stance (tanpa batas per ronde)
        if target.unyielding_turns > 0:
            sc = _infer_scale_stat(target, ("atk", "def", "hp"), target.ult_scale_stat)
            raw_c = target.max_hp * 0.14 if sc == "hp" else (target.defense * 0.45 if sc == "def" else target.atk * 0.90)
            en = _grant_energy(target, 5)
            state.log(f"↳ **{target.name}** counters (**Unyielding**, +{en} EN)!")
            _apply_damage(
                state, attacker, raw_c,
                attacker=target, is_triggered=True, is_counter=True, label="Unyielding Counter",
            )
        # Thorn Reprisal (1x per ronde)
        elif target.skill_id == "thorn_reprisal" and target.thorn_used_round != state.round_num:
            target.thorn_used_round = state.round_num
            sc = _infer_scale_stat(target, ("atk", "def", "hp"), target.skill_scale_stat)
            raw_c = target.max_hp * 0.16 if sc == "hp" else (target.defense * 0.55 if sc == "def" else target.atk * 1.10)
            en = _grant_energy(target, state.config.skill_energy_gain("thorn_reprisal", "on_counter", 5))
            state.log(f"↳ **{target.name}** counters (**Thorn Reprisal**, +{en} EN)!")
            _apply_damage(
                state, attacker, raw_c,
                attacker=target, is_triggered=True, is_counter=True, label="Thorn Reprisal",
            )

        # Echo Barrage (on_being_hit: 1x per ronde AoE follow-up)
        if (
            target.alive
            and target.skill_id == "echo_barrage"
            and target.echo_mode == "on_being_hit"
            and target.echo_hit_used_round != state.round_num
        ):
            target.echo_hit_used_round = state.round_num
            en = _grant_energy(target, state.config.skill_energy_gain("echo_barrage", "on_followup", 5))
            state.log(f"↳ **{target.name}** triggers **Echo Barrage** AoE *(+{en} EN)*", highlight=True)
            for e in list(state.enemies_of(target)):
                if e.alive:
                    _apply_damage(
                        state, e, target.atk * 0.45,
                        attacker=target, is_triggered=True, is_followup=True, label="Echo Barrage",
                    )

    return dmg_int, killed


# ============================================================
# Basic, Active Skills (12), & Ultimates (22)
# ============================================================
def _cast_basic(state: BattleState, caster: Unit) -> None:
    enemies = state.enemies_of(caster)
    if not enemies:
        return
    target = _pick_lowest_hp_pct(enemies, respect_taunt=True)
    cd_txt = f" *(Skill CD: {caster.skill_cd})*" if state.config.is_active_skill(caster.skill_id) and caster.skill_cd > 0 else ""
    state.log(f"**{caster.name}** `({_eff_spd(state, caster)} SPD)` uses **Basic Attack** on {target.name}{cd_txt}")
    state._action_had_attack = True
    _apply_damage(state, target, caster.atk * 1.00, attacker=caster, label="Basic")
    _update_lock_on(state, caster, target)

    self_en, ally_en = state.config.basic_energy(caster.role or "Striker")
    _grant_energy(caster, self_en)
    if ally_en > 0:
        others = [a for a in state.allies_of(caster) if a.uid != caster.uid]
        if others:
            top = _pick_highest_atk(others)
            gained = _grant_energy(top, ally_en)
            if gained > 0:
                state.log(f"+ {top.name} gains `+{gained}` EN *(Buffer Basic)*")


def _cast_skill(state: BattleState, caster: Unit) -> None:
    enemies = state.enemies_of(caster)
    allies = state.allies_of(caster)
    if not enemies:
        return

    sid = caster.skill_id or ""
    cfg = state.config
    is_solo = state.is_solo_side(caster.team)
    spd = _eff_spd(state, caster)

    if sid == "bastion_pulse":
        sc = _infer_scale_stat(caster, ("hp", "def", "atk"), caster.skill_scale_stat)
        raw = caster.max_hp * 0.18 if sc == "hp" else (caster.defense * 0.38 if sc == "def" else caster.atk * 0.45)
        state.log(f"**{caster.name}** `({spd} SPD)` uses **Bastion Pulse** *(permanent Shield)*")
        for a in allies:
            sh = _apply_shield(state, a, raw, turns=None)
            if sh > 0:
                state.log(f"+ {a.name} gains **+{sh}** Shield *(total {a.shield})*")
        _grant_energy(caster, cfg.skill_energy_gain(sid, default=20))

    elif sid == "sunder_strike":
        sc = _infer_scale_stat(caster, ("atk", "hp"), caster.skill_scale_stat)
        target = _pick_lowest_hp_pct(enemies, respect_taunt=True)
        raw = caster.max_hp * 0.22 if sc == "hp" else caster.atk * 1.45
        state.log(f"**{caster.name}** `({spd} SPD)` uses **Sunder Strike**")
        state._action_had_attack = True
        dmg_int, _ = _apply_damage(state, target, raw, attacker=caster, def_ignore=0.25, label="Sunder Strike")
        _update_lock_on(state, caster, target)
        if dmg_int > 0 and caster.alive:
            healed, _ = _apply_heal(state, caster, min(dmg_int * 0.15, caster.max_hp * 0.12), healer=caster)
            if healed > 0:
                state.log(f"+ {caster.name} heals **{healed}** HP *(Sunder)*")
        _grant_energy(caster, cfg.skill_energy_gain(sid, default=20))

    elif sid == "mercy_shot":
        target = _pick_lowest_hp_pct(enemies, respect_taunt=True)
        mult = 2.30 if target.hp_pct <= 0.35 else 1.75
        state.log(f"**{caster.name}** `({spd} SPD)` uses **Mercy Shot**")
        state._action_had_attack = True
        _, killed = _apply_damage(state, target, caster.atk * mult, attacker=caster, label="Mercy Shot")
        _update_lock_on(state, caster, target)
        _grant_energy(caster, cfg.skill_energy_gain(sid, "on_cast", 20))
        if killed:
            bonus = _grant_energy(caster, cfg.skill_energy_gain(sid, "on_kill_bonus", 15))
            caster.skill_cd = max(0, caster.skill_cd - 1)
            state.log(f"★ **Mercy Kill!** {caster.name} refunds `+{bonus}` EN & `-1` CD!", highlight=True)

    elif sid == "tempest_sweep":
        sc = _infer_scale_stat(caster, ("atk", "hp", "def"), caster.skill_scale_stat)
        solo_mult = 1.35 if len(enemies) == 1 else 1.0
        raw = (caster.max_hp * 0.22 if sc == "hp" else (caster.defense * 0.80 if sc == "def" else caster.atk * 0.95)) * solo_mult
        tag_txt = " *(Solo ×1.35)*" if len(enemies) == 1 else ""
        state.log(f"**{caster.name}** `({spd} SPD)` uses **Tempest Sweep**{tag_txt}")
        state._action_had_attack = True
        for e in list(enemies):
            if e.alive:
                _apply_damage(state, e, raw, attacker=caster, label="Tempest Sweep")
        _grant_energy(caster, cfg.skill_energy_gain(sid, default=20))

    elif sid == "cleave_erosion":
        primary = _pick_lowest_hp_pct(enemies, respect_taunt=True)
        idx = enemies.index(primary)
        adj = [enemies[i] for i in (idx - 1, idx + 1) if 0 <= i < len(enemies)]
        state.log(f"**{caster.name}** `({spd} SPD)` uses **Cleave Erosion**")
        state._action_had_attack = True
        _apply_damage(state, primary, caster.atk * 1.20, attacker=caster, label="Cleave")
        if primary.alive:
            _add_mod(primary.def_mods, -0.12, 2, "cleave_def_down", replace_tag=True)
        for other in adj:
            if other.alive:
                _apply_damage(state, other, caster.atk * 0.70, attacker=caster, label="Cleave Adj")
                if other.alive:
                    _add_mod(other.def_mods, -0.12, 2, "cleave_def_down", replace_tag=True)
        _grant_energy(caster, cfg.skill_energy_gain(sid, default=20))

    elif sid == "triage_mend":
        sc = _infer_scale_stat(caster, ("hp", "def", "atk"), caster.skill_scale_stat)
        target = _pick_lowest_hp_pct(allies)
        raw = caster.max_hp * 0.28 if sc == "hp" else (caster.defense * 0.55 if sc == "def" else caster.atk * 0.65)
        cleansed = _cleanse_one_debuff(target, can_cleanse_stun=False)
        healed, _ = _apply_heal(state, target, raw, healer=caster)
        cl_txt = " *(cleansed 1)*" if cleansed else ""
        state.log(f"**{caster.name}** `({spd} SPD)` uses **Triage Mend** on **{target.name}**{cl_txt}")
        if healed > 0:
            state.log(f"+ {target.name} recovers **{healed}** HP")
        _grant_energy(caster, cfg.skill_energy_gain(sid, default=25))

    elif sid == "overdose_barrier":
        state.log(f"**{caster.name}** `({spd} SPD)` uses **Overdose Barrier**")
        for a in allies:
            healed, excess = _apply_heal(state, a, caster.max_hp * 0.14, healer=caster)
            sh = 0
            if excess > 0:
                sh = _apply_shield(state, a, min(excess * 0.60, a.max_hp * 0.15), turns=2)
            parts = []
            if healed > 0:
                parts.append(f"+**{healed}** HP")
            if sh > 0:
                parts.append(f"+**{sh}** Shield (2r)")
            if parts:
                state.log(f"↳ {a.name}: {', '.join(parts)}")
        _grant_energy(caster, cfg.skill_energy_gain(sid, default=25))

    elif sid == "command_surge":
        target = _pick_support_ally(allies, caster, is_solo)
        _add_mod(target.atk_mods, 0.50, None, "command_surge_atk", replace_tag=True)
        target.command_surge_pending = True
        en_t = _grant_energy(target, cfg.skill_energy_gain(sid, "highest_atk_ally", 15))
        state.log(
            f"**{caster.name}** `({spd} SPD)` uses **Command Surge** on **{target.name}** "
            f"*(+50% ATK next attack, +{en_t} EN)*"
        )
        _grant_energy(caster, cfg.skill_energy_gain(sid, "self", 20))

    elif sid == "blight_stack":
        target = _pick_lowest_hp_pct(enemies, respect_taunt=True)
        target.dot_stacks = min(MAX_DOT_STACKS, target.dot_stacks + 1)
        state.log(
            f"**{caster.name}** `({spd} SPD)` uses **Blight Stack** on **{target.name}** "
            f"*(DoT `{target.dot_stacks}` stacks)*"
        )
        _grant_energy(caster, cfg.skill_energy_gain(sid, default=20))

    elif sid == "paralysis_hex":
        target = _pick_lowest_hp_pct(enemies, respect_taunt=True)
        state.log(f"**{caster.name}** `({spd} SPD)` uses **Paralysis Hex** on **{target.name}**")
        if random.random() < 0.50:
            _apply_stun(state, target, "Paralysis Hex")
            _grant_energy(caster, cfg.skill_energy_gain(sid, "on_success", 20))
        else:
            state.log(f"↳ **Backfire!** {caster.name} fails Paralysis Hex!")
            _apply_stun(state, caster, "Paralysis Backfire")
            _grant_energy(caster, cfg.skill_energy_gain(sid, "on_fail", 10))

    elif sid == "rupture_detonate":
        target = _pick_lowest_hp_pct(enemies, respect_taunt=True)
        state.log(f"**{caster.name}** `({spd} SPD)` uses **Rupture Detonate** on **{target.name}**")
        state._action_had_attack = True
        _apply_damage(state, target, caster.atk * 0.85, attacker=caster, label="Rupture")
        if target.alive and target.dot_stacks > 0:
            _trigger_dots(state, target, caster, 0.75, "DoT Detonate")
        _grant_energy(caster, cfg.skill_energy_gain(sid, default=20))

    elif sid == "armor_shatter":
        target = _pick_lowest_hp_pct(enemies, respect_taunt=True)
        stripped = _strip_buffs(target, max_remove=1)
        _add_mod(target.def_mods, -0.20, 2, "armor_shatter_def", replace_tag=True)
        st_txt = f", stripped {stripped} buff" if stripped else ""
        state.log(
            f"**{caster.name}** `({spd} SPD)` uses **Armor Shatter** on **{target.name}** "
            f"*(-20% DEF 2r{st_txt})*"
        )
        _grant_energy(caster, cfg.skill_energy_gain(sid, default=20))

    else:
        _cast_basic(state, caster)


def _cast_ultimate(state: BattleState, caster: Unit) -> None:
    enemies = state.enemies_of(caster)
    allies = state.allies_of(caster)
    if not enemies:
        return

    uid = caster.ult_id or ""
    cfg = state.config
    is_solo = state.is_solo_side(caster.team)
    spd = _eff_spd(state, caster)
    cost = cfg.ult_energy_cost(uid, caster.max_energy)
    caster.energy = max(0, caster.energy - cost)

    if uid == "fortress_overdrive":
        sc = _infer_scale_stat(caster, ("hp", "def", "atk"), caster.ult_scale_stat)
        raw = caster.max_hp * 0.32 if sc == "hp" else (caster.defense * 0.68 if sc == "def" else caster.atk * 0.80)
        state.log(f"⚡ **{caster.name}** unleashes **FORTRESS OVERDRIVE** *(Shield + 15% DR 2r)*", highlight=True)
        for a in allies:
            sh = _apply_shield(state, a, raw, turns=None)
            t = 3 if a.uid == caster.uid else 2
            _add_mod(a.dmg_taken_mods, -0.15, t, "fortress_dr", replace_tag=True)
            if sh > 0:
                state.log(f"↳ {a.name}: **+{sh}** Shield *(total {a.shield})*")

    elif uid == "colossus_slam":
        sc = _infer_scale_stat(caster, ("hp", "def", "atk"), caster.ult_scale_stat)
        base = caster.max_hp * 0.32 if sc == "hp" else (caster.defense * 1.40 if sc == "def" else caster.atk * 1.65)
        raw = base + caster.sync_shield() * 0.50
        caster.taunt_turns = 3  # 2 full rounds setelah turn_end
        state.log(f"⚡ **{caster.name}** unleashes **COLOSSUS SLAM** *(AoE + Taunt 2r)*", highlight=True)
        state._action_had_attack = True
        for e in list(enemies):
            if e.alive:
                _apply_damage(state, e, raw, attacker=caster, label="Colossus Slam")

    elif uid == "sacrifice_bulwark":
        healed, _ = _apply_heal(state, caster, caster.max_hp * 0.20, healer=caster)
        _add_mod(caster.dmg_taken_mods, -0.25, 3, "sacrifice_dr", replace_tag=True)
        caster.redirect_turns = 3
        state.log(
            f"⚡ **{caster.name}** invokes **SACRIFICE BULWARK** *(+{healed} HP, 25% DR, 50% redirect 2r)*",
            highlight=True,
        )

    elif uid == "cataclysm_release":
        sc = _infer_scale_stat(caster, ("atk", "hp"), caster.ult_scale_stat)
        hp_cost = min(int(caster.hp * 0.15), max(0, caster.hp - 1))
        caster.hp -= hp_cost
        missing_steps = min(7, int(((1.0 - caster.hp_pct) * 100.0 + 1e-9) // 10))
        bonus_mult = 1.0 + 0.15 * missing_steps
        primary = _pick_lowest_hp_pct(enemies, respect_taunt=True)
        p_raw = (caster.max_hp * 0.28 if sc == "hp" else caster.atk * 1.80) * bonus_mult
        s_raw = (caster.max_hp * 0.14 if sc == "hp" else caster.atk * 0.90) * bonus_mult
        state.log(
            f"⚡ **{caster.name}** unleashes **CATACLYSM RELEASE** *(paid {hp_cost} HP, +{missing_steps * 15}% DMG)*",
            highlight=True,
        )
        state._action_had_attack = True
        _apply_damage(state, primary, p_raw, attacker=caster, label="Cataclysm")
        for other in [e for e in enemies if e.uid != primary.uid and e.alive]:
            _apply_damage(state, other, s_raw, attacker=caster, label="Cataclysm Splash")

    elif uid == "unyielding_stance":
        caster.unyielding_turns = 3  # 2 turns aktif setelah turn_end
        _add_mod(caster.atk_mods, 0.35, 3, "unyielding_atk", replace_tag=True)
        _add_mod(caster.dmg_taken_mods, -0.25, 3, "unyielding_dr", replace_tag=True)
        caster.temp_lifesteal_turns = 3
        caster.temp_lifesteal_pct = 0.20
        state.log(
            f"⚡ **{caster.name}** enters **UNYIELDING STANCE** *(+35% ATK, 25% DR, 20% LS, unlimited Counter 2t)*",
            highlight=True,
        )

    elif uid == "earthbreaker_impact":
        sc = _infer_scale_stat(caster, ("atk", "hp", "def"), caster.ult_scale_stat)
        target = _pick_lowest_hp_pct(enemies, respect_taunt=True)
        removed_sh = _remove_all_shields(target)
        raw = caster.max_hp * 0.32 if sc == "hp" else (caster.defense * 1.80 if sc == "def" else caster.atk * 2.10)
        sh_txt = f" *(shattered {removed_sh} Shield)*" if removed_sh > 0 else ""
        state.log(f"⚡ **{caster.name}** drops **EARTHBREAKER IMPACT**!{sh_txt}", highlight=True)
        state._action_had_attack = True
        dmg_int, _ = _apply_damage(state, target, raw, attacker=caster, def_ignore=0.30, label="Earthbreaker")
        _update_lock_on(state, caster, target)
        if dmg_int > 0 and caster.alive:
            healed, _ = _apply_heal(state, caster, dmg_int * 0.20, healer=caster)
            if healed > 0:
                state.log(f"+ {caster.name} heals **{healed}** HP")

    elif uid == "final_execution":
        target = _pick_lowest_hp_pct(enemies, respect_taunt=True)
        f_mult = 1.35 if target.hp_pct <= 0.40 else 1.0
        state.log(f"⚡ **{caster.name}** unleashes **FINAL EXECUTION**!", highlight=True)
        state._action_had_attack = True
        _, killed = _apply_damage(
            state, target, caster.atk * 2.60,
            attacker=caster, final_dmg_mult=f_mult, label="Final Execution",
        )
        _update_lock_on(state, caster, target)
        if killed and caster.alive:
            en = _grant_energy(caster, 40)
            healed, _ = _apply_heal(state, caster, caster.max_hp * 0.15, healer=caster)
            state.log(f"★ **Execution!** {caster.name} refunds `+{en}` EN & heals **{healed}** HP!", highlight=True)

    elif uid == "phantom_flurry":
        target = _pick_lowest_hp_pct(enemies, respect_taunt=True)
        state.log(f"⚡ **{caster.name}** unleashes **PHANTOM FLURRY** *(4 hits, +15% CR, 20% DEF Ign)*", highlight=True)
        state._action_had_attack = True
        for i in range(4):
            if not target.alive:
                break
            _apply_damage(
                state, target, caster.atk * 0.60,
                attacker=caster, def_ignore=0.20, extra_crit_rate=0.15,
                label=f"Flurry {i + 1}",
            )
            _update_lock_on(state, caster, target)

    elif uid == "apex_overclock":
        _add_mod(caster.atk_mods, 0.35, 3, "apex_atk", replace_tag=True)
        _add_mod(caster.crit_rate_mods, 0.20, 3, "apex_cr", replace_tag=True)
        _add_mod(caster.crit_dmg_mods, 0.35, 3, "apex_cd", replace_tag=True)
        _add_mod(caster.spd_mods, 0.20, 3, "apex_spd", replace_tag=True)
        _add_mod(caster.dmg_taken_mods, 0.15, 3, "apex_vuln", replace_tag=True)
        target = _pick_lowest_hp_pct(enemies, respect_taunt=True)
        state.log(
            f"⚡ **{caster.name}** activates **APEX OVERCLOCK** *(+35% ATK, +20% CR, +35% CD, +20% SPD, +15% vuln)*",
            highlight=True,
        )
        state._action_had_attack = True
        _apply_damage(state, target, caster.atk * 1.60, attacker=caster, label="Apex Strike")
        _update_lock_on(state, caster, target)

    elif uid == "supernova_collapse":
        sc = _infer_scale_stat(caster, ("atk", "hp", "def"), caster.ult_scale_stat)
        solo_mult = 1.40 if len(enemies) == 1 else 1.0
        raw = (caster.max_hp * 0.36 if sc == "hp" else (caster.defense * 1.40 if sc == "def" else caster.atk * 1.65)) * solo_mult
        tag_txt = " *(Solo ×1.4)*" if len(enemies) == 1 else ""
        state.log(f"⚡ **{caster.name}** drops **SUPERNOVA COLLAPSE**{tag_txt}!", highlight=True)
        state._action_had_attack = True
        for e in list(enemies):
            if e.alive:
                _apply_damage(state, e, raw, attacker=caster, label="Supernova")

    elif uid == "domino_barrage":
        any_kill = False
        state.log(f"⚡ **{caster.name}** unleashes **DOMINO BARRAGE** *(AoE + 4 Random)*!", highlight=True)
        state._action_had_attack = True
        for e in list(enemies):
            if e.alive:
                _, k = _apply_damage(state, e, caster.atk * 1.10, attacker=caster, label="Domino AoE")
                any_kill = any_kill or k
        for i in range(4):
            living_now = state.enemies_of(caster)
            if not living_now:
                break
            t = random.choice(living_now)
            _, k = _apply_damage(
                state, t, caster.atk * 0.45,
                attacker=caster, def_ignore=0.20, label=f"Domino {i + 1}",
            )
            any_kill = any_kill or k
        if any_kill:
            en = _grant_energy(caster, 20)
            state.log(f"★ **Domino Kill!** {caster.name} refunds `+{en}` EN!", highlight=True)

    elif uid == "shatter_wave":
        sc = _infer_scale_stat(caster, ("atk", "hp", "def"), caster.ult_scale_stat)
        raw = caster.max_hp * 0.28 if sc == "hp" else (caster.defense * 1.10 if sc == "def" else caster.atk * 1.30)
        state.log(f"⚡ **{caster.name}** unleashes **SHATTER WAVE** *(20% DEF Ign, -20% DEF 2r)*!", highlight=True)
        state._action_had_attack = True
        for e in list(enemies):
            if not e.alive:
                continue
            had_sh = e.sync_shield() > 0
            f_mult = 1.50 if had_sh else 1.0
            lbl = "Shatter [VS SHIELD]" if had_sh else "Shatter Wave"
            _apply_damage(state, e, raw, attacker=caster, def_ignore=0.20, final_dmg_mult=f_mult, label=lbl)
            if e.alive:
                _add_mod(e.def_mods, -0.20, 2, "shatter_def_down", replace_tag=True)

    elif uid == "sanctuary_pulse":
        sc = _infer_scale_stat(caster, ("hp", "def", "atk"), caster.ult_scale_stat)
        raw = caster.max_hp * 0.24 if sc == "hp" else (caster.defense * 0.48 if sc == "def" else caster.atk * 0.60)
        state.log(f"⚡ **{caster.name}** `({spd} SPD)` casts **SANCTUARY PULSE**!", highlight=True)
        for a in allies:
            cleansed = _cleanse_one_debuff(a, can_cleanse_stun=False)
            healed, _ = _apply_heal(state, a, raw, healer=caster)
            t = 3 if a.uid == caster.uid else 2
            _add_mod(a.dmg_taken_mods, -0.10, t, "sanctuary_dr", replace_tag=True)
            cl_txt = ", cleansed 1" if cleansed else ""
            state.log(f"↳ {a.name}: +**{healed}** HP, 10% DR 2r{cl_txt}")

    elif uid == "miracle_revival":
        dead_allies = [u for u in state.units if u.team == caster.team and not u.alive]
        if dead_allies:
            rev = max(dead_allies, key=lambda u: (u.base_atk, u.max_hp, u.uid))
            rev.alive = True
            rev.hp = max(1, round(rev.max_hp * 0.35))
            rev.stun_turns = 0
            state.log(
                f"⚡ **{caster.name}** invokes **MIRACLE REVIVAL** — **{rev.name}** returns at **{rev.hp}** HP (35%)!",
                highlight=True,
            )
        else:
            state.log(f"⚡ **{caster.name}** casts **MIRACLE REVIVAL** *(Heal 18% + Shield 12% 2r)*", highlight=True)
            for a in allies:
                healed, _ = _apply_heal(state, a, caster.max_hp * 0.18, healer=caster)
                sh = _apply_shield(state, a, caster.max_hp * 0.12, turns=2)
                state.log(f"↳ {a.name}: +**{healed}** HP, +**{sh}** Shield (2r)")

    elif uid == "vital_renewal":
        state.log(f"⚡ **{caster.name}** casts **VITAL RENEWAL** *(cleanse 1 + Regen 8% Max HP 3r)*", highlight=True)
        regen_val = round(caster.max_hp * 0.08)
        for a in allies:
            _cleanse_one_debuff(a, can_cleanse_stun=False)
            a.regen_turns = 3
            a.regen_flat_amount = regen_val

    elif uid == "grand_fanfare":
        state.log(f"⚡ **{caster.name}** triggers **GRAND FANFARE** *(+25% CR, +50% CD, +20% ATK 2r)*", highlight=True)
        for a in allies:
            t = 3 if a.uid == caster.uid else 2
            _add_mod(a.crit_rate_mods, 0.25, t, "fanfare_cr", replace_tag=True)
            _add_mod(a.crit_dmg_mods, 0.50, t, "fanfare_cd", replace_tag=True)
            _add_mod(a.atk_mods, 0.20, t, "fanfare_atk", replace_tag=True)

    elif uid == "energy_catalyst":
        state.log(f"⚡ **{caster.name}** casts **ENERGY CATALYST** *(+25 EN, +15% SPD 2r)*", highlight=True)
        if is_solo:
            _grant_energy(caster, 25)
        else:
            for a in allies:
                if a.uid != caster.uid:
                    _grant_energy(a, 25)
        for a in allies:
            t = 3 if a.uid == caster.uid else 2
            _add_mod(a.spd_mods, 0.15, t, "catalyst_spd", replace_tag=True)

    elif uid == "tacticians_order":
        target = _pick_support_ally(allies, caster, is_solo)
        cleansed = _cleanse_one_debuff(target, can_cleanse_stun=True)
        en = _grant_energy(target, 30)
        t = 3 if target.uid == caster.uid else 2
        _add_mod(target.atk_mods, 0.40, t, "tactician_atk", replace_tag=True)
        _add_mod(target.crit_rate_mods, 0.20, t, "tactician_cr", replace_tag=True)
        _add_mod(target.spd_mods, 0.25, t, "tactician_spd", replace_tag=True)
        cl_txt = " (cleansed!)" if cleansed else ""
        state.log(
            f"⚡ **{caster.name}** issues **TACTICIAN'S ORDER** on **{target.name}**{cl_txt} "
            f"*(+{en} EN, +40% ATK, +20% CR, +25% SPD 2t)*",
            highlight=True,
        )

    elif uid == "plague_eruption":
        state.log(f"⚡ **{caster.name}** unleashes **PLAGUE ERUPTION** *(AoE +2 DoT + 100% trigger)*!", highlight=True)
        state._action_had_attack = True
        for e in list(enemies):
            if not e.alive:
                continue
            _apply_damage(state, e, caster.atk * 1.10, attacker=caster, label="Plague Eruption")
            if e.alive:
                e.dot_stacks = min(MAX_DOT_STACKS, e.dot_stacks + 2)
                _trigger_dots(state, e, caster, 1.0, "Plague DoT")

    elif uid == "null_verdict":
        state.log(
            f"⚡ **{caster.name}** drops **NULL VERDICT** *(AoE, strip 2, -25 EN, EN-Lock, -35% Heal/Shield 2r)*!",
            highlight=True,
        )
        state._action_had_attack = True
        for e in list(enemies):
            if not e.alive:
                continue
            _apply_damage(state, e, caster.atk * 1.30, attacker=caster, label="Null Verdict")
            if e.alive:
                _strip_buffs(e, max_remove=2)
                e.energy = max(0, e.energy - 25)
                e.energy_lock_turns = 2
                _add_mod(e.heal_shield_mods, -0.35, 2, "null_wither", replace_tag=True)

    elif uid == "absolute_freeze":
        state.log(f"⚡ **{caster.name}** casts **ABSOLUTE FREEZE** *(AoE + 50% Stun)*!", highlight=True)
        state._action_had_attack = True
        stunned_any = False
        for e in list(enemies):
            if not e.alive:
                continue
            _apply_damage(state, e, caster.atk * 1.00, attacker=caster, label="Absolute Freeze")
            if e.alive and random.random() < 0.50:
                if _apply_stun(state, e, "Absolute Freeze"):
                    stunned_any = True
        if not stunned_any and caster.alive:
            state.log(f"↳ **Zero Frozen!** {caster.name} suffers backlash!")
            _apply_stun(state, caster, "Freeze Backlash")

    elif uid == "vulnerability_curse":
        state.log(f"⚡ **{caster.name}** casts **VULNERABILITY CURSE** *(AoE, -25% DEF, +20% DMG taken 2r)*!", highlight=True)
        state._action_had_attack = True
        for e in list(enemies):
            if not e.alive:
                continue
            _apply_damage(state, e, caster.atk * 1.25, attacker=caster, label="Vulnerability Curse")
            if e.alive:
                _add_mod(e.def_mods, -0.25, 2, "vuln_def_down", replace_tag=True)
                _add_mod(e.dmg_taken_mods, 0.20, 2, "vuln_taken_up", replace_tag=True)

    else:
        if cfg.is_active_skill(caster.skill_id):
            _cast_skill(state, caster)
        else:
            _cast_basic(state, caster)


# ============================================================
# Turn & Round Lifecycle
# ============================================================
def _process_turn_start(state: BattleState, unit: Unit) -> None:
    if unit.regen_turns > 0 and unit.alive:
        healed, _ = _apply_heal(state, unit, unit.regen_flat_amount)
        if healed > 0:
            state.log(f"+ {unit.name} regenerates **{healed}** HP *(Vital Renewal)*")
        unit.regen_turns -= 1


def _process_turn_end(state: BattleState, unit: Unit, just_cast_stun: bool = False) -> None:
    for mod_list in (
        unit.atk_mods,
        unit.def_mods,
        unit.spd_mods,
        unit.dmg_taken_mods,
        unit.dmg_dealt_mods,
        unit.crit_rate_mods,
        unit.crit_dmg_mods,
        unit.def_ignore_mods,
        unit.heal_shield_mods,
    ):
        _tick_mods(mod_list)

    # Tick temporary shields (overdose_barrier / miracle_revival)
    if unit.temp_shields:
        kept: list[dict[str, int]] = []
        for s in unit.temp_shields:
            s["turns"] -= 1
            if s["turns"] > 0:
                kept.append(s)
        unit.temp_shields = kept
        unit.sync_shield()

    if unit.skill_cd > 0:
        unit.skill_cd -= 1

    if unit.energy_lock_turns > 0:
        unit.energy_lock_turns -= 1
    if unit.taunt_turns > 0:
        unit.taunt_turns -= 1
    if unit.redirect_turns > 0:
        unit.redirect_turns -= 1
    if unit.unyielding_turns > 0:
        unit.unyielding_turns -= 1
    if unit.temp_lifesteal_turns > 0:
        unit.temp_lifesteal_turns -= 1
        if unit.temp_lifesteal_turns == 0:
            unit.temp_lifesteal_pct = 0.0
    if not just_cast_stun and unit.stun_immunity_turns > 0:
        unit.stun_immunity_turns -= 1


def _resolve_round_start(state: BattleState) -> None:
    for u in state.units:
        if u.alive and u.skill_id == "crimson_hunger":
            u.lifesteal_pct = min(0.50, u.lifesteal_pct + 0.10)


def _resolve_round_end(state: BattleState) -> None:
    # 1) Blight Stack DoT ticks setiap ronde
    for u in list(state.units):
        if u.alive and u.dot_stacks > 0:
            _trigger_dots(state, u, None, 1.0, "Blight DoT")

    # 2) Kinetic Vessel unleash di Round 3, 6, 9, dst.
    if state.round_num % 3 == 0:
        for u in list(state.units):
            if not u.alive or u.skill_id != "kinetic_vessel" or u.kinetic_stored <= 0:
                continue
            enemies = state.enemies_of(u)
            if not enemies:
                continue
            sc = _infer_scale_stat(u, ("atk", "hp"), u.skill_scale_stat)
            cap = u.max_hp * 1.30 if sc == "hp" else u.atk * 2.80
            release_dmg = min(u.kinetic_stored, cap)
            u.kinetic_stored = 0.0
            target = _pick_highest_hp(enemies)
            en = _grant_energy(u, state.config.skill_energy_gain("kinetic_vessel", "on_release", 5))
            dmg_txt = "True DMG" if state.enable_true_dmg else "DMG"
            state.log(
                f"💥 **{u.name}** unleashes **Kinetic Vessel** → **{round(release_dmg)}** {dmg_txt} on {target.name} *(+{en} EN)*!",
                highlight=True,
            )
            _apply_damage(
                state,
                target,
                release_dmg,
                attacker=u,
                is_true=True,
                is_triggered=True,
                label="Kinetic Release",
            )


def _clear_action_grace(state: BattleState) -> None:
    if not state._action_grace_units:
        return
    uid_set = set(state._action_grace_units)
    state._action_grace_units.clear()
    for u in state.units:
        if u.uid in uid_set:
            u.grace_invuln_action = False


# ============================================================
# Battle Loop
# ============================================================
def run_battle(
    players: list[Unit],
    enemies: list[Unit],
    mode: str = "team",
    max_turns: int | None = None,
    *,
    abilities_config: AbilitiesConfig | None = None,
    enable_true_dmg: bool | None = None,
) -> BattleResult:
    cfg = abilities_config or DEFAULT_ABILITIES_CONFIG
    td_flag = ENABLE_TRUE_DMG if enable_true_dmg is None else enable_true_dmg

    # Inisialisasi max_energy sesuai energy_cost Ult & skill_cd sesuai start_round
    for u in players + enemies:
        if u.ult_id:
            u.max_energy = cfg.ult_energy_cost(u.ult_id, u.max_energy)
        if cfg.is_active_skill(u.skill_id):
            u.skill_cd = max(0, cfg.skill_start_round(u) - 1)
        else:
            u.skill_cd = 0

    state = BattleState(
        units=players + enemies,
        mode=mode,
        config=cfg,
        enable_true_dmg=td_flag,
    )
    td_txt = "TD:ON" if td_flag else "TD:OFF"
    start_line = (
        f"=== Battle Start ({mode.upper()} | {td_txt}) "
        f"| Players: {len(players)} vs Enemies: {len(enemies)} ==="
    )
    state.logs.append(start_line)
    state.highlights.append(start_line)

    order_preview = sorted(
        players + enemies,
        key=lambda u: (-_eff_spd(state, u), 0 if u.team == "player" else 1, u.uid),
    )
    turn_order_text = " → ".join(f"{u.name} [{u.role}] ({_eff_spd(state, u)})" for u in order_preview)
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
            events=[f"Battle begins! **Turn Order:** {turn_order_text}"],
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
        _resolve_round_start(state)
        sd_announced = False

        order = sorted(
            [u for u in state.units if u.alive],
            key=lambda u: (-_eff_spd(state, u), 0 if u.team == "player" else 1, u.uid),
        )

        for unit in order:
            if max_turns is not None and turn_counter >= max_turns:
                hit_turn_limit = True
                break
            if not unit.alive or not state.living("player") or not state.living("enemy"):
                break

            state.turn_events = []
            state._action_dmg_dealt = 0
            state._action_hit_enemies = []
            state._action_had_attack = False

            if r == SUDDEN_DEATH_ROUND + 1 and not sd_announced:
                state.log(
                    "🔥 **SUDDEN DEATH** — Healing locked to 0% (except Crimson Hunger), DMG rises +15%/round!",
                    highlight=True,
                )
                sd_announced = True

            _process_turn_start(state, unit)

            if unit.alive and state.living("player") and state.living("enemy"):
                # Cek Stun (diblokir Basic/Skill/Ult; Command Surge TIDAK terbuang)
                if unit.stun_turns > 0:
                    unit.stun_turns -= 1
                    unit.stun_immunity_turns = 1
                    state.log(f"❄ **{unit.name}** is **STUNNED** — turn skipped!")
                    _process_turn_end(state, unit, just_cast_stun=True)
                else:
                    ult_cost = cfg.ult_energy_cost(unit.ult_id, unit.max_energy)
                    can_ult = bool(unit.ult_id) and unit.energy >= ult_cost
                    can_skill = cfg.is_active_skill(unit.skill_id) and unit.skill_cd <= 0
                    is_raid_boss = unit.uid == "raid_boss" and len(state.living("player")) > 1

                    state.in_ultimate = can_ult
                    if is_raid_boss:
                        state._raid_hit_log = []

                    try:
                        if can_ult:
                            _cast_ultimate(state, unit)
                        elif can_skill:
                            unit.skill_cd = cfg.skill_cooldown(unit)
                            _cast_skill(state, unit)
                        else:
                            _cast_basic(state, unit)

                        # Raid Boss AoE Splash jika serangan utama hanya mengenai 1 pemain
                        if is_raid_boss and state._raid_hit_log:
                            hit_log = list(state._raid_hit_log)
                            state._raid_hit_log = None
                            unique_targets = {h["target_uid"] for h in hit_log}
                            if len(unique_targets) == 1:
                                others = [u for u in state.living("player") if u.uid not in unique_targets]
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
                                            is_ultimate=can_ult,
                                        )
                                        if dmg_taken > 0:
                                            got_hit = True
                                    if got_hit and other.alive:
                                        _grant_energy(other, cfg.damage_taken_energy(state.is_solo_side(other.team)))

                        # Echo Barrage (on_hit): 1 follow-up setelah menyerang
                        if (
                            unit.alive
                            and unit.skill_id == "echo_barrage"
                            and unit.echo_mode != "on_being_hit"
                            and state._action_hit_enemies
                            and state.enemies_of(unit)
                        ):
                            unit_map = {u.uid: u for u in state.units}
                            main_t = unit_map.get(state._action_hit_enemies[0])
                            ft = main_t if (main_t and main_t.alive) else random.choice(state.enemies_of(unit))
                            en = _grant_energy(unit, cfg.skill_energy_gain("echo_barrage", "on_followup", 5))
                            state.log(f"↳ **{unit.name}** triggers **Echo Barrage** *(+{en} EN)*", highlight=True)
                            _apply_damage(
                                state, ft, unit.atk * 0.40,
                                attacker=unit, is_triggered=True, is_followup=True, label="Echo Barrage",
                            )

                        # Verdant Field: pulihkan 40% damage dealt (cap 12% Max HP pemilik field)
                        if state._action_dmg_dealt > 0 and state.living(unit.team):
                            vf_owner = state.alive_with_skill(unit.team, "verdant_field")
                            if vf_owner is not None:
                                heal_raw = min(state._action_dmg_dealt * 0.40, vf_owner.max_hp * 0.12)
                                low_ally = _pick_lowest_hp_pct(state.allies_of(unit))
                                healed, _ = _apply_heal(state, low_ally, heal_raw, healer=vf_owner)
                                if healed > 0:
                                    state.log(f"+ {low_ally.name} heals **{healed}** HP *(Verdant Field)*")

                        # Command Surge habis tepat setelah 1 serangan selesai
                        if unit.command_surge_pending and state._action_had_attack:
                            unit.command_surge_pending = False
                            unit.atk_mods[:] = [m for m in unit.atk_mods if m.get("tag") != "command_surge_atk"]

                    finally:
                        state.in_ultimate = False
                        state._raid_hit_log = None
                        _clear_action_grace(state)

                    _process_turn_end(state, unit, just_cast_stun=False)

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

        # Akhir ronde: DoT Blight & Kinetic Vessel unleash
        if not hit_turn_limit and state.living("player") and state.living("enemy"):
            state.turn_events = []
            try:
                _resolve_round_end(state)
            finally:
                _clear_action_grace(state)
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
                        actor_name="Round Effect",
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
        outcome_txt = "PLAYER WIN" if winner == "player" else ("ENEMY WIN" if winner == "enemy" else "DRAW")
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
