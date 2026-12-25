"""Private rows and programs carried by a character clone, with closed reference checks."""
from __future__ import annotations

import base64
import binascii
import re
import zlib

from .clone_tables import T, insert, leaf, rows, validate_speech
from .drafts import DraftError

UNIQUE = "master/character/unique_condition.orderedmap"
STRINGS = "master/string/custom_ability_string.orderedmap"
SUFFIX = ".action.dsl.amf3.deflate"
ACTION_ROOT = "battle/action/skill/action/"
FIELDS = ("uniqueConditions", "strings", "programs")


def split_request(request):
    """Return (stored clone identity, carried payloads, ability request)."""
    spec = {**request, "skill": request.get("skill", "copy")}
    extras = spec.pop("extras", None) or {}
    return spec, {key: extras.get(key) or {} for key in FIELDS}, spec.pop("abilityEdits", None)


def program_kind(path, code, rarity):
    """'ability' or 'skill' for this character's own program path; anything else is out of range."""
    name = re.escape(code)
    if re.fullmatch(re.escape(ACTION_ROOT) + rf"ability_skill/(ability_skill_{name}(?:_[a-z0-9_]+)?)\$\1", path):
        return "ability"
    if re.fullmatch(re.escape(ACTION_ROOT) + rf"rare{rarity}/{name}\${name}_[1-3]", path):
        return "skill"
    raise DraftError(f"技能程序路径越界：{path}；只允许 {ACTION_ROOT}ability_skill/ability_skill_{code}… "
                     f"或 {ACTION_ROOT}rare{rarity}/{code}${code}_<档号>")


def _replace(raw, key, value, logical):
    import wf_mod_tool as core
    table = core.read_orderedmap_raw_rows_from_bytes(raw, logical)
    table.rows[table.keys.index(key)] = value
    return core.build_orderedmap_raw_rows(table)


def _profile(source, spec, client, assets):
    profile = spec.get("profile") or {}
    import wf_mod_tool as core
    characters = source.table("character")
    for key in ("identityCharacterId", "statusFrom"):
        if key in profile and profile[key] not in characters:
            raise DraftError(f"{key} 角色不存在：{profile[key]}")
    row = core.read_csv_lines(zlib.decompress(rows(client[T.CHAR])[spec["to"]]).decode("utf-8"))[0]
    if "race" in profile:
        known = {part for rs in characters.values() for part in rs[0][4].split(",")}
        if unknown := sorted(set(profile["race"].split(",")) - known):
            raise DraftError("未知种族：" + ", ".join(unknown))
        row[4] = profile["race"]
    row[27] = profile.get("identityCharacterId", row[27])
    client[T.CHAR] = _replace(client[T.CHAR], spec["to"], leaf([row]), T.CHAR)
    if "statusFrom" in profile:
        status = rows(source.raw(T.STATUS)).get(profile["statusFrom"])
        if status is None:
            raise DraftError(f"数值来源缺少 character_status 行：{profile['statusFrom']}")
        client[T.STATUS] = _replace(client[T.STATUS], spec["to"], status, T.STATUS)
    if "speech" in profile:
        validate_speech(profile["speech"])
        before = core.read_csv_lines(zlib.decompress(rows(client[T.SPEECH])[spec["to"]]).decode("utf-8"))
        client[T.SPEECH] = _replace(client[T.SPEECH], spec["to"], leaf(profile["speech"]), T.SPEECH)
        # Donor clips that no remaining line plays are not carried along.
        for voice in {row[4] for row in before} - {row[4] for row in profile["speech"]}:
            assets.pop(("common", f"character/{spec['code']}/voice/{voice}.mp3"), None)


def _decode(path, text):
    from .deliver_media import tree
    try:
        raw = base64.b64decode(text, validate=True)
        return raw, tree(raw)
    except (ValueError, binascii.Error, zlib.error, IndexError, KeyError, TypeError, EOFError) as exc:
        raise DraftError(f"技能程序无法解码：{path}：{exc}") from exc


def add_extras(ops, spec, extras, client, tables, assets, *, server_dir=None):
    """Insert carried rows into the in-memory clone; every key must be vacant."""
    from .clone_ids import draft_keys
    from .ids import check_id, collect_occupancy
    source = ops.source
    if spec.get("profile"):
        _profile(source, spec, client, assets)
    if not any(extras.values()):
        return None
    occupancy = collect_occupancy(source, ops.store.root, server_dir)
    for kind, field in (("unique_condition", "uniqueConditions"), ("string_id", "strings")):
        for key in extras[field]:
            state = check_id(source, kind, key, occupancy=occupancy)
            if not state["available"]:
                raise DraftError(f"{kind} 键已占用：{key}：{state['owners'][0]['location']}")
    for logical, additions in ((UNIQUE, {key: leaf([row]) for key, row in extras["uniqueConditions"].items()}),
                               (STRINGS, {key: leaf([[text]]) for key, text in extras["strings"].items()})):
        if additions:
            raw = source.raw(logical)
            if raw is None:
                raise DraftError(f"当前视图缺少表：{logical}")
            tables[logical], client[logical] = raw, insert(raw, additions, logical)
    rarity = source.table("character")[spec["from"]][0][2]
    _, reserved = draft_keys(ops.store)
    for path, text in extras["programs"].items():
        program_kind(path, spec["code"], rarity)
        target = path + SUFFIX
        if source.raw(target) is not None or target in reserved:
            raise DraftError(f"技能程序路径已占用：{path}")
        assets["common", target], _ = _decode(path, text)
    return {key: sorted(value) for key, value in extras.items()}


class _Inputs:
    def __init__(self, source):
        self.source = source

    def read(self, logical, *, root="common", official=False):
        from .deliver_media import read_root
        return read_root(self.source, root, logical)


def _ability_references(final, character):
    """Unique IDs, string keys and program paths used by the character's leader and ability rows."""
    from wf.dsl.references import ACTION_SKILL, ability_references, resolve_programs
    from .clone_tables import rows as raw_rows
    from .id_requests import ability_ids
    skills = final.table("skill")
    unique, strings, programs = {}, set(), {}
    for table, name, logical, keys in (("leader", "leader_ability", T.LEADER, character[17:18]),
                                       ("ability", "ability", T.ABILITY, character[19:25])):
        for key in keys:
            if key in ("", "(None)"):
                continue
            records = final.table(table).get(key)
            if not records:
                raise DraftError(f"能力键不存在：{name}/{key}")
            for index, row in enumerate(records):
                where = f"{name}/{key}/{index}"
                operation = {"table": name, "op": "insert_row", "key": key, "row": 0, "column_space": "native",
                             "cells": [{"column": n, "old": None, "new": cell} for n, cell in enumerate(row)]}
                for kind, value in ability_ids([operation]):
                    if kind == "unique_condition":
                        unique.setdefault(value, where)
                    else:
                        strings.update((value, "desc_override_" + value))
            text = zlib.decompress(raw_rows(final.raw(logical))[key]).decode("utf-8")
            for reference in ability_references(logical, {key: text}):
                known = {reference["skill"]: _leaves(skills.get(reference["skill"]))}
                try:
                    found = resolve_programs(reference, known)
                except ValueError as exc:
                    raise DraftError(f"{name}/{key}/{reference['row']}: {exc}") from exc
                for path in found:
                    programs.setdefault(path, f"{name}/{key}/{reference['row']}")
    return unique, strings, programs


def _leaves(tiers):
    import wf_mod_tool as core
    return {level: core.write_csv_lines(value) for level, value in tiers.items()} if isinstance(tiers, dict) else None


def check_references(final, change, *, edited=False):
    """Close every state / string / program reference of the finished clone; raise on any gap."""
    import wf_wfx
    from .deliver_media import tree
    from .skill_template_validation import SkillReferences, validate_tree, walk
    carried = change["params"].get("extras")
    if not carried and not edited:
        return []
    carried = carried or {key: [] for key in FIELDS}
    spec = change["params"]["spec"]
    character = final.table("character")[spec["to"]][0]
    unique, strings, programs = _ability_references(final, character)
    for level, records in (final.table("skill").get(character[8]) or {}).items():
        programs.setdefault(records[0][7] + SUFFIX, f"action_skill/{character[8]}/{level}")
    own = {path + SUFFIX for path in carried["programs"]}
    for path in sorted(own):
        kind = program_kind(path.removesuffix(SUFFIX), spec["code"], character[2])
        if path not in programs:
            raise DraftError(f"技能程序未被引用：{path}")
        if kind == "skill" and programs[path] != f"action_skill/{character[8]}/{path.removesuffix(SUFFIX)[-1]}":
            raise DraftError(f"主动技能程序的档号与引用它的技能档不一致：{path}（{programs[path]}）")
    references = SkillReferences(_Inputs(final), {})
    checks = []
    for path, where in sorted(programs.items()):
        raw = final.raw(path)
        if raw is None:
            raise DraftError(f"被引用的技能程序缺失：{path}（{where}）")
        if path not in own:
            continue
        try:
            value = tree(raw)
            validate_tree(value, character_element=int(character[3]))
            references.validate(value, element=int(character[3]), location=path)
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise DraftError(f"技能程序检查失败：{path}：{exc}") from exc
        for pointer, node in walk(value):
            if isinstance(node, list) and len(node) > 1 and node[0] in ("ACUnique", "DCUnique"):
                unique.setdefault(str(node[1]), path + pointer)
    table = final.table("condition")
    for key, where in sorted(unique.items()):
        if key not in table:
            raise DraftError(f"被引用的固有状态不存在：{key}（{where}）")
    for key in carried["uniqueConditions"]:
        if key not in unique:
            raise DraftError(f"固有状态未被引用：{key}")
        row = table[key][0]
        width = {len(r) for name, rs in table.items() if name != key for r in rs}
        problems = wf_wfx.unique_row_problems(row)
        if width and len(row) not in width:
            problems.append(f"列数 {len(row)} 与现有行 {sorted(width)} 不同")
        if final.raw(row[2] + ".png") is None:
            problems.append(f"图标不存在：{row[2]}")
        if problems:
            raise DraftError(f"固有状态 {key} 无效：" + "；".join(problems))
    for key in carried["strings"]:
        if key not in strings:
            raise DraftError(f"文案键未被引用：{key}")
    checks.append({"level": "info", "code": "character.extras",
                   "message": f"自带状态 {len(carried['uniqueConditions'])}、文案 {len(carried['strings'])}、"
                              f"技能程序 {len(own)}；引用、特效、子程序和召唤检查通过"})
    return checks
