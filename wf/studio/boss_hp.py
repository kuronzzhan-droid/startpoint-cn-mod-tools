"""Static quest HP when the translated GeneralBoss formula is fully resolved."""
from __future__ import annotations

from contextlib import ExitStack
from functools import cache
import math

import wf_mod_tool as core
import wf_quest_lib as codec

from .devrun import DevRunConfigError, load_devrun_config
from .devrun_base import open_unity_base

PARTY_ATK = "party/party_atk_curve"
HIT_HP = "hp/hit_hp_basic_curve"
HIT_CORRECTION = "hp/hit_hp_correction_curve"
FIX_HP = "hp/fix_hp_basic_curve"


def _positive(value):
    try:
        number = float(value)
        return number if math.isfinite(number) and number > 0 else None
    except (TypeError, ValueError):
        return None


def _curve_value(curves, table, name, level):
    rows = curves(table)
    if name is not None:
        rows = rows.get(name)
    if isinstance(rows, dict):
        # GeneralEnemySourceHelper.getSurjectivity uses the first eligible key in table order.
        for bound, value in rows.items():
            if bound.isdigit() and int(bound) >= level:
                return _positive(value)
    return None


def _enemy_hp(enemy, quest, curves):
    if enemy.get("missing") or enemy.get("native_kind") != "1":
        return None
    row = (enemy.get("boss_level") or {}).get("row", [])
    level = enemy.get("level", 0)
    hp_boss = _positive(quest["fields"].get("hp_boss"))
    if len(row) < 7 or not hp_boss or level <= 0:
        return None
    # BossLevelValues and EnemySourceBase: ordinary quest mode has no shared-HP override.
    if row[0] == "0":
        factors = (
            375, _curve_value(curves, PARTY_ATK, None, level),
            _curve_value(curves, HIT_HP, row[1], level), _positive(row[2]),
            _positive(row[3]), _curve_value(curves, HIT_CORRECTION, row[4], level), hp_boss,
        )
    elif row[0] == "1":
        factors = (_curve_value(curves, FIX_HP, row[1], level),
                   _positive(row[5]), _positive(row[6]), hp_boss)
    else:
        return None
    if None not in factors:
        hp = math.prod(factors)
        if math.isfinite(hp) and 1 <= hp <= (1 << 53) - 1:
            return math.floor(hp)
    return None


def add_quest_hp(document, reader):
    quest = document["quest"]
    enemies = document["enemies"]
    if document["routing"]["kind"] == "BothBoss" or quest["kind"] not in {"boss_battle", "practice", "hard_multi"}:
        return
    if not any(enemy.get("boss_level") for enemy in enemies):
        return

    with ExitStack() as stack:
        try:
            baseline = stack.enter_context(open_unity_base(load_devrun_config()))
        except DevRunConfigError:
            baseline = None

        @cache
        def curves(table):
            merged = {}
            for variant in ("_bundled", "_iosbundled", ""):
                logical = f"master/battle/enemy/{table}{variant}.orderedmap"
                raw = reader.raw(logical)
                if raw is None and baseline is not None:
                    raw = baseline.read(logical)
                if raw is None:
                    continue
                try:
                    tree = codec.parse_node(raw)
                except ValueError:
                    try:
                        if not core.read_orderedmap_raw_rows_from_bytes(raw).keys:
                            continue
                    except (ValueError, OSError):
                        pass
                    return {}
                if isinstance(tree, dict):
                    merged.update(tree)
            return merged

        for enemy in enemies:
            hp = _enemy_hp(enemy, quest, curves)
            if hp is not None:
                enemy["max_hp"] = hp

    mode = "multi" if quest["kind"] == "hard_multi" else "single"
    selected = [enemy for enemy in enemies if enemy["mode"] in (mode, "both")]
    if selected and all("max_hp" in enemy for enemy in selected):
        document["total_hp"] = sum(enemy["max_hp"] for enemy in selected)
