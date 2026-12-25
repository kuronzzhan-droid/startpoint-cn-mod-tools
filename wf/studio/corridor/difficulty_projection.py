"""Project the locked difficulty inputs without applying gameplay formulas."""
from __future__ import annotations

from decimal import Decimal
import math
import re

from .encounters import theme_encounters
from .source_map import check_workspace_target, field_matrix

_DECIMAL = re.compile(r"(?:0|[1-9][0-9]*)(?:\.[0-9]{1,90})?")
_SAFE_INTEGER = 2**53 - 1
_PRESSURE_KEYS = {
    "start_lives": "开局命数", "coop_start_lives": "联机开局命数",
    "base_max_lives": "命数上限", "coop_base_max_lives": "联机命数上限",
    "rest_base_heal": "篝火基础回复", "rest_bonus_heal_bps": "篝火额外回复（基点）",
    "boss_loss_extra": "首领失败额外扣命", "elite_affix_strength_bps": "词缀强度（基点）",
}
_SCALING_KEYS = {
    "strength_base": "强度基数", "strength_exponent": "强度指数",
    "absorption_low": "起始吸收率", "absorption_step": "进阶吸收增量",
    "attack_absorption": "攻击吸收率",
}
_GOLD_SOURCES = (
    "start", "battle", "elite", "mini_boss", "boss", "ambush", "event", "contract",
    "opening", "cashout", "duplicate", "relic_pickup", "boon", "challenge", "core_refund",
)
_ROLES = {
    "difficulty.r9_pressure#/pressure": "r9",
    "difficulty.endless#/endless": "r9",
    "difficulty.endless#/laws": "r9",
    "difficulty.scaling#/profiles": "scaling",
}


def _fields(data):
    r9 = data.get("r9", {})
    for i, row in enumerate(r9.get("pressure", {}).get("ascensions", [])):
        start = ("pressure", "ascensions", i)
        group = f"A{row['ascension']}"
        evidence = "difficulty.r9_pressure#/pressure"
        for key, label in _PRESSURE_KEYS.items():
            if key in row:
                yield evidence, start + (key,), group, label, row[key], "number"
        for kind, mode in (("acts", "单人"), ("coop_acts", "联机")):
            for j, act in enumerate(row.get(kind, [])):
                for key, label in (("hp_mult", "HP"), ("atk_mult", "ATK")):
                    if key in act:
                        yield (evidence, start + (kind, j, key), group,
                               f"{mode}第 {act['act']} 幕 {label} 压力系数", act[key], "number")
        gold_bps = row.get("gold_bps", {})
        for key in _GOLD_SOURCES:
            if key in gold_bps:
                yield evidence, start + ("gold_bps", key), group, f"金币 {key}（基点）", gold_bps[key], "number"

    for role, label in (("fixed", "固定属性"), ("all", "全属性")):
        party = data.get("scaling", {}).get("profiles", {}).get(role, {}).get("party", {}).get("1", {})
        for key, field in _SCALING_KEYS.items():
            if key in party:
                yield ("difficulty.scaling#/profiles", ("profiles", role, "party", "1", key),
                       f"{label} · 单人", field, party[key], "number")

    for area, keys in (
        ("endless", {"x": "倍率基数", "hp_per_map": "每图 HP 倍率", "attack_per_map": "每图 ATK 倍率"}),
        ("laws", {"regeneration_base": "再生基础倍率", "regeneration_every_frames": "再生间隔（帧）",
                  "regeneration_base_triggers": "再生基础次数", "cold_fire_floor": "冷火下限",
                  "cold_fire_tail": "冷火衰减系数", "cold_fire_remaining": "冷火剩余比例"}),
    ):
        for key, label in keys.items():
            if key in r9.get(area, {}):
                shape = "wide_integer" if key in {"regeneration_every_frames", "regeneration_base_triggers"} else "decimal"
                yield f"difficulty.endless#/{area}", (area, key), "无尽", label, r9[area][key], shape


def _pointer(parts):
    return "/" + "/".join(str(part).replace("~", "~0").replace("/", "~1") for part in parts)


def _wide_text(value):
    return isinstance(value, str) and _DECIMAL.fullmatch(value)


def _field_rows(data, target):
    evidence = {row["id"]: row for row in field_matrix(target)}
    for field_id, parts, group, label, value, shape in _fields(data):
        row = evidence[field_id]
        path = f"/data/effective_inputs/{_ROLES[field_id]}{_pointer(parts)}"
        reason = "；".join(f"{name}：{proof['reason']}" for name, proof in row["consumers"].items()
                          if proof["reader"] and proof["reason"])
        yield parts, {
            "id": field_id, "pointer": path, "file": row["file"], "group": group,
            "label": label, "kind": shape, "value": value, "status": row["status"],
            "reason": reason, "modes": row["modes"],
        }


def difficulty_projection(workspace, target=None):
    """View of one revision. Static source coefficients and actual run results are distinct."""
    data = check_workspace_target(workspace, target) if target else workspace["data"].get("effective_inputs", {})
    r9 = data.get("r9", {})
    config = data.get("rules", {}).get("difficulty", {})
    solo = target.pin["consumers"].get("solo_vm", {}).get("flags", {}) if target else {}
    theme_pool = None
    if {"themes", "sr005"} <= data.keys():
        themes = theme_encounters({"themes": data["themes"], "catalog": data["sr005"]})
        names = {row["theme_id"]: row["name"] for row in themes["themes"]}
        theme_pool = {mode: [{"id": key, "name": names[key]} for key in pool]
                      for mode, pool in themes["endless_pool"].items()}
    return {
        "revision": workspace["revision"],
        "target_identity": target.pin["identity"] if target else None,
        "profile": solo.get("ROGUE_DIFFICULTY_PROFILE", config.get("active_profile")),
        "fields": [row for _, row in _field_rows(data, target)],
        "a10_reference": data.get("difficulty_v7", {}).get("a10_composite", {}).get("waves"),
        "a10_hp_anchors": data.get("relics_v6", {}).get("reference_hp", {}).get("a10_waves"),
        "endless": {
            "theme_pool": theme_pool, "theme_policy": r9.get("theme_pool"),
            "elite_affixes": r9.get("pressure", {}).get("elite_affix_pool"),
            "cycle_affixes": data.get("relics_v6", {}).get("flame_elite_affix", {}).get("pool"),
            "floors_per_map": 20, "maps_per_cycle": 3, "coop_locked": True,
        },
    }


def _checked_value(field, value):
    key = field["pointer"].rsplit("/", 1)[-1]
    if field["kind"] != "number":
        if not _wide_text(value) or (field["kind"] == "wide_integer" and "." in value):
            raise ValueError("请使用十进制字符串")
        positive = {"x", "hp_per_map", "attack_per_map", "cold_fire_remaining", "regeneration_every_frames"}
        if key in positive and Decimal(value) <= 0:
            raise ValueError("此值须大于零")
        return
    if type(value) not in (int, float) or abs(value) > _SAFE_INTEGER or not math.isfinite(value):
        raise ValueError("请使用有限的安全数值")
    gold = "/gold_bps/" in field["pointer"]
    if (gold or key in _PRESSURE_KEYS or key == "strength_base") and type(value) is not int:
        raise ValueError("此字段须为整数")
    if key in {"hp_mult", "atk_mult"} and not 1 <= value <= 10:
        raise ValueError("压力系数须在 1–10 之间")
    if (key.endswith("_bps") or gold) and not 0 <= value <= 10000:
        raise ValueError("基点须在 0–10000 之间")
    if key in _PRESSURE_KEYS and not key.endswith("_bps"):
        if not (1 if "lives" in key else 0) <= value <= 100:
            raise ValueError("命数或回复超出规则范围")
    if key in _SCALING_KEYS and (value < 0 or key == "strength_base" and value == 0):
        raise ValueError("缩放参数超出规则范围")


def set_difficulty_field(workspace, command, target):
    """Edit a known scalar on the same C01 revision and only with consumer evidence."""
    if target is None:
        raise ValueError("难度编辑需要审定规则输入锁")
    data = check_workspace_target(workspace, target)
    path = command.get("pointer")
    for parts, field in _field_rows(data, target):
        if field["pointer"] != path:
            continue
        if field["status"] != "verified":
            raise ValueError(f"{path} 的消费能力未验证：{field['reason']}")
        value = command.get("value")
        _checked_value(field, value)
        node = data[_ROLES[field["id"]]]
        for part in parts[:-1]:
            node = node[part]
        node[parts[-1]] = value
        return {"pointer": path, "before": field["value"], "after": value}
    raise ValueError(f"难度字段 {path!r} 不可编辑")
