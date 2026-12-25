"""Build the native base and status leaves for a new Studio character."""
from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from fractions import Fraction
from math import ceil
from zlib import decompress, error as ZlibError

import wf_mod_tool as core
from wf.chars.support.table_rows import CHAR, STATUS
from wf_client_legality import character_stance_problems
from wf_wiki_catalog import GENDERS, RACES, TYPES

from .clone_tables import leaf, rows
from .drafts import DraftError, validate
from .ids import canonical

LEVEL_CAP = "master/character/level_cap.orderedmap"
CHARACTER_LEVEL = "master/character/character_level.orderedmap"
INT_MAX = 2**31 - 1
RETAIL_CAP = 100
EXTENDED_CAP = 120
NONE = "(None)"


def _integer(value, field, minimum=0, maximum=INT_MAX):
    if isinstance(value, str) and re.fullmatch(r"0|[1-9][0-9]{0,9}", value):
        value = int(value)
    if type(value) is not int or not minimum <= value <= maximum:
        raise DraftError(f"{field} 必须是 {minimum}–{maximum} 的整数")
    return value


@dataclass(frozen=True)
class CharacterLevelRules:
    rarity: int
    caps: tuple[int, ...]  # indexed by over_limit_step, including step zero
    experience: tuple[int, ...]  # min total experience, starting at Lv1

    @property
    def base_level(self):
        return self.caps[0]

    @property
    def max_level(self):
        return self.caps[-1]

    @property
    def sample_levels(self):
        return (1, 80, RETAIL_CAP, EXTENDED_CAP) if self.max_level > RETAIL_CAP else (1, 80, RETAIL_CAP)

    def experience_at(self, level):
        return self.experience[_integer(level, "level", 1, self.max_level) - 1]

    def level_at_experience(self, exp, over_limit_step):
        step = _integer(over_limit_step, "over_limit_step", 0, len(self.caps) - 1)
        return min(self.caps[step], bisect_right(self.experience, _integer(exp, "experience")))

    def trial_fields(self, level):
        """Fields for the trial spec, using the minimum native uncap step."""
        level = _integer(level, "level", 1, self.max_level)
        return {"level": level, "over_limit_step": bisect_left(self.caps, level)}


def load_level_rules(rarity, *, level_cap, character_level, extended_over_limit=False):
    """Read effective client tables. The caller supplies server eligibility for the new ID."""
    rarity = _integer(rarity, "rarity", 1, 5)
    if type(extended_over_limit) is not bool:
        raise DraftError("extended_over_limit 必须是服务端资格的布尔值")
    key = str(rarity)
    try:
        cap_row = core.read_orderedmap_file_from_bytes(level_cap)[key]
        base, steps, increment, _, _ = core.read_csv_lines(cap_row)[0]
        xp_blob = rows(character_level, CHARACTER_LEVEL)[key]
        native_xp = core.read_orderedmap_raw_rows_from_bytes(xp_blob, f"{CHARACTER_LEVEL}/{key}")
        xp_rows = zip(native_xp.keys, native_xp.rows)
    except (KeyError, IndexError, TypeError, ValueError, ZlibError) as exc:
        raise DraftError(f"星级 {rarity} 缺少可读取的 level_cap 或 character_level") from exc

    base = _integer(base, f"level_cap/{key}/c0", 1, RETAIL_CAP)
    steps = _integer(steps, f"level_cap/{key}/c1", 0, 12)
    increment = _integer(increment, f"level_cap/{key}/c2", 1, RETAIL_CAP)
    # The server records one step per five levels from the rarity's base cap.
    if base != 40 + (rarity - 1) * 10 or increment != 5:
        raise DraftError(f"level_cap/{key} 的基础上限或每步等级与当前服务端不一致")
    retail_steps = (RETAIL_CAP - base) // increment
    if steps < retail_steps or (rarity != 5 and steps != retail_steps):
        raise DraftError(f"level_cap/{key} 无法表示当前常规 Lv{RETAIL_CAP} 上限")
    if extended_over_limit:
        if rarity != 5 or base + steps * increment != EXTENDED_CAP:
            raise DraftError(f"level_cap/{key} 不支持五星超限 Lv{EXTENDED_CAP}")
    else:
        steps = retail_steps
    caps = tuple(base + i * increment for i in range(steps + 1))

    thresholds = {}
    for raw_level, blob in xp_rows:
        level = _integer(raw_level, f"character_level/{key}/level", 1, EXTENDED_CAP)
        if level in thresholds:
            raise DraftError(f"character_level/{key}/{level} 等级重复")
        try:
            xp = core.read_csv_lines(decompress(blob).decode("utf-8"))
            (total,), = xp
        except (ValueError, ZlibError) as exc:
            raise DraftError(f"character_level/{key}/{level} 必须是一列累计经验") from exc
        thresholds[level] = _integer(total, f"character_level/{key}/{level}")
    experience = []
    for level in range(1, caps[-1] + 1):
        if level not in thresholds:
            raise DraftError(f"character_level/{key}/{level} 缺少累计经验")
        total = thresholds[level]
        if (level == 1 and total != 0) or (experience and total <= experience[-1]):
            raise DraftError(f"character_level/{key}/{level} 累计经验必须从 0 开始且逐级递增")
        experience.append(total)
    return CharacterLevelRules(rarity, caps, tuple(experience))


def _stat_rows(entries, label, max_level):
    if not isinstance(entries, (tuple, list)):
        raise DraftError(f"{label} 必须是逐行等级列表")
    result = {}
    for index, entry in enumerate(entries):
        if not isinstance(entry, (tuple, list)) or len(entry) != 3:
            raise DraftError(f"{label}/{index} 必须是 [level, hp, atk]")
        raw_level, hp, atk = entry
        level = _integer(raw_level, f"{label}/{index}/level", 1, max_level)
        if level in result:
            raise DraftError(f"{label}/{level} 等级重复")
        result[level] = (_integer(hp, f"{label}/{level}/hp"), _integer(atk, f"{label}/{level}/atk"))
    return result


def _require_levels(stats, required, label):
    missing = sorted(set(required) - stats.keys())
    if missing:
        raise DraftError(f"{label} 缺少等级：{', '.join(map(str, missing))}")


def _reference_curve(reference, max_level):
    keys = sorted(reference)
    curve = {}
    for level in range(1, max_level + 1):
        if level in reference:
            curve[level] = reference[level]
        else:
            index = bisect_right(keys, level)
            left, right = keys[index - 1], keys[index]
            progress = Fraction(level - left, right - left)
            curve[level] = tuple(start + (end - start) * progress
                                 for start, end in zip(reference[left], reference[right]))
    return curve


def generate_growth(rules, samples, *, reference_row, reference_levels):
    """Fit independently for HP and ATK in each interval using the native breakpoint shape."""
    if len(reference_row) != 37 or str(reference_row[2]) != str(rules.rarity):
        raise DraftError("成长参考必须是原版同星级角色的 37 列 character 行")
    authored = _stat_rows(samples, "samples", rules.max_level)
    _require_levels(authored, rules.sample_levels, "samples")
    extras = sorted(authored.keys() - set(rules.sample_levels))
    if extras:
        raise DraftError(f"samples 含额外采样等级：{extras}")
    reference = _stat_rows(reference_levels, "reference", EXTENDED_CAP)
    if 1 not in reference or max(reference) < rules.max_level:
        raise DraftError(f"reference 必须覆盖 Lv1–Lv{rules.max_level}")
    curve = _reference_curve(reference, rules.max_level)

    result = dict(authored)
    for left, right in zip(rules.sample_levels, rules.sample_levels[1:]):
        for level in range(left + 1, right):
            values = []
            for column, name in enumerate(("hp", "atk")):
                start, end = authored[left][column], authored[right][column]
                ref_start, ref_end = curve[left][column], curve[right][column]
                if ref_start == ref_end:
                    if start != end:
                        raise DraftError(f"reference/Lv{left}–Lv{right}/{name} 两端相同，无法拟合不同采样值")
                    stat = start
                else:
                    progress = Fraction(curve[level][column] - ref_start, ref_end - ref_start)
                    stat = ceil(start + (end - start) * progress)
                values.append(_integer(stat, f"character_status/{level}/{name}"))
            result[level] = tuple(values)
    return [(str(level), *result[level]) for level in range(1, rules.max_level + 1)]


def validate_growth(rules, levels, *, overrides=()):
    """Validate all required levels and apply explicit per-level stat replacements."""
    growth = _stat_rows(levels, "character_status", rules.max_level)
    required = range(1, rules.max_level + 1)
    _require_levels(growth, required, "character_status")
    growth.update(_stat_rows(overrides, "overrides", rules.max_level))
    return [(str(level), *growth[level]) for level in required]


def _option_key(value, field):
    return NONE if value is None else str(_integer(value, field, 1))


def _skill_key(value, field):
    if not isinstance(value, str):
        raise DraftError(f"{field} 需要技能键")
    return canonical("action_skill", value)


def build_character_row(template, *, identity, resources, references):
    """Fill the selected structural template with owned identity and explicit references."""
    rarity = _integer(identity.get("rarity"), "character/c2 rarity", 1, 5)
    element = _integer(identity.get("element"), "character/c3 element", 0, 5)
    if len(template) != 37 or tuple(template[2:4]) != (str(rarity), str(element)):
        raise DraftError("基础底板必须是同属性、同星级的 37 列 character 行")
    code = identity.get("code")
    validate(code, "code")
    row = list(template)
    row[0] = code
    races = identity.get("races")
    if not isinstance(races, (list, tuple)) or any(not isinstance(race, str) or race not in RACES for race in races):
        raise DraftError("character/c4 races 必须是原生种族键列表")
    row[4] = ",".join(races)
    row[6] = str(_integer(identity.get("type"), "character/c6 type", 0, len(TYPES) - 1))
    gender = identity.get("gender")
    if not isinstance(gender, str) or gender not in GENDERS:
        raise DraftError("character/c7 gender 必须是原生性别键")
    row[7] = gender
    row[8] = _skill_key(references.get("action_skill"), "character/c8 action_skill")
    switching = references.get("skill_switching")
    if switching is None:
        row[9:17] = [NONE, "", "", "", "", "", "", ""]
    else:
        if (not isinstance(switching, (tuple, list)) or len(switching) != 8
                or any(not isinstance(value, str) for value in switching)
                or switching[0] not in {"0", "1", "2", "3", "4"}):
            raise DraftError("character/c9–c16 skill_switching 需要八列原生技能切换引用")
        _skill_key(switching[5], "character/c14 action_skill")
        row[9:17] = switching
    row[17] = _option_key(references.get("leader_ability"), "character/c17 leader_ability")
    row[18] = references.get("leader_name", "")
    if not isinstance(row[18], str) or (row[17] == NONE and row[18]):
        raise DraftError("character/c18 leader_name 必须是文字且对应 c17 队长键")
    abilities = references.get("abilities", [None] * 6)
    if not isinstance(abilities, (list, tuple)) or len(abilities) != 6:
        raise DraftError("character/c19–c24 abilities 必须有六个能力槽")
    row[19:25] = [_option_key(value, f"character/c{i} ability") for i, value in enumerate(abilities, 19)]
    row[26] = identity.get("stance")
    if not isinstance(row[26], str) or row[26] != row[26].strip():
        raise DraftError("character/c26 stance 必须是原生定位键")
    problems = character_stance_problems(row)
    if problems:
        raise DraftError(problems[0])
    cid = canonical("character", identity.get("id"))
    row[27] = canonical("character", identity.get("identity_character_id", cid))
    pedestal = resources.get("pedestal_image")
    if pedestal is not None and (not isinstance(pedestal, str) or not pedestal or any(c in pedestal for c in "\r\n")):
        raise DraftError("character/c28 pedestal_image 必须是单个资源键")
    row[28] = NONE if pedestal is None else pedestal
    return row


def build_character_values(template, *, identity, resources, references, rules, levels, overrides=()):
    """Return clone_tables.insert-compatible additions for the two client tables."""
    row = build_character_row(template, identity=identity, resources=resources, references=references)
    if int(row[2]) != rules.rarity:
        raise DraftError("character/c2 rarity 与成长等级规则不同")
    cid = str(identity["id"])
    status = validate_growth(rules, levels, overrides=overrides)
    return {CHAR: {cid: leaf([row])}, STATUS: {cid: core.encode_status_row(status)}}
