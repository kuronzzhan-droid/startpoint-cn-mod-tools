"""Compile privately owned skill tiers for a new character without writing a draft."""
from __future__ import annotations

import re
import zlib

import wf_dsl
import wf_quest_lib as codec
from wf.balance.rows import join_leaf

from . import character_create
from .drafts import DraftError, validate
from .skill_template_compile import prepare_template_programs, skill_program, skill_row
from .skill_template_core import encode_tree, rewrite_effects
from .skill_template_inputs import ACTION, Inputs
from .skill_template_validation import SkillReferences

NATIVE_LEVEL = re.compile(r"[1-9][0-9]*\Z")


def _level_keys(levels):
    if not isinstance(levels, (tuple, list)) or any(
        not isinstance(level, str) or not NATIVE_LEVEL.fullmatch(level)
        or len(level) > 10 or int(level) > 2147483647 for level in levels
    ):
        raise DraftError("/tiers: 需要原生正整数档位字符串列表")
    if "1" not in levels or len(set(levels)) != len(levels):
        raise DraftError("/tiers: 必须含基础档位 1，各档不得重复")
    return sorted(levels, key=int)


def _template_tiers(inputs, template, code, element):
    if not isinstance(template, dict):
        raise DraftError("/template: 需要官方技能模板请求")
    request = {**template, "newKey": code}
    if template.get("newKey", code) != code or template.get("element", element) != element:
        raise DraftError("/template: newKey 与 element 必须匹配新角色身份")
    validate(request, "skillTemplateRequest")
    try:
        source_key, _, tiers, prepared, effects, color_checks = prepare_template_programs(
            inputs, request, code, element)
    except (ValueError, IndexError, KeyError, EOFError, TypeError, OSError, zlib.error) as exc:
        raise DraftError(f"/template: {exc}") from exc
    materialized = {
        tier["level"]: {"row": tier["row"], "tree": prepared[tier["level"]]["tree"]}
        for tier in tiers
    }
    return materialized, source_key, effects, [*effects["checks"], *color_checks]


def _check_ownership(ops, request, levels_by_path, *, expected_revision, server_dir):
    if expected_revision is not None:
        current = ops.store.load(request["characterId"])
        if current and "characterCreate" in current:
            request["assetPaths"] = sorted(set(request["assetPaths"]) | set(current["characterCreate"]["assetPaths"]))
    preview = character_create.preview(ops, request, expected_revision=expected_revision, server_dir=server_dir)
    if preview["available"]:
        return
    reasons = []
    for reason in preview["reasons"]:
        for path, level in levels_by_path.items():
            if reason.startswith(f"资源路径 {path} 已占用："):
                reason = f"/tiers/{level}/row/7: {reason}"
                break
        reasons.append(reason)
    raise DraftError("；".join(reasons))


def compile_character_skill(ops, *, identity, required_levels, tiers=None, template=None,
                            official_source=None, expected_revision=None, server_dir=None):
    """Build C02 references, one native action_skill leaf and private CDN members.

    The caller supplies each reachable action-skill evolution as a string, based
    on its mana/awakening candidate. It rechecks and persists assetPaths through
    C01 when saving the same revision. Reads use the effective baseline in ops.
    """
    code, cid = identity.get("code"), identity.get("id")
    request = {"characterId": cid, "code": code}
    validate(request, "characterCreateRequest")
    rarity, element = identity.get("rarity"), identity.get("element")
    if type(rarity) is not int or not 1 <= rarity <= 5:
        raise DraftError("character/c2 rarity 需要 1..5 的整数")
    if type(element) is not int or not 0 <= element <= 5:
        raise DraftError("character/c3 element 需要 0..5 的整数")
    levels = _level_keys(required_levels)
    if (tiers is None) == (template is None):
        raise DraftError("请提供独立技能档位或官方技能模板其中一项")
    inputs = Inputs(ops.source, official_source or ops.source)
    inputs.require(ACTION)
    members, template_key, checks = {}, None, []
    if template is not None:
        tiers, template_key, effects, checks = _template_tiers(inputs, template, code, element)
        members.update(effects["members"])
    if not isinstance(tiers, dict):
        raise DraftError("/tiers: 各档需要按档号提供 row 与 tree")
    for level in levels:
        if level not in tiers:
            raise DraftError(f"/tiers/{level}: 缺少技能档位")
    if extra := tiers.keys() - set(levels):
        raise DraftError(f"/tiers: 未声明的技能档位 {sorted(extra, key=str)!r}")

    leaves, entries, trees, level_paths = {}, [], {}, {}
    for level in levels:
        tier = tiers[level]
        location = f"/tiers/{level}"
        if not isinstance(tier, dict) or set(tier) != {"row", "tree"}:
            raise DraftError(f"{location}: 需要 row 与 tree")
        program = skill_program(code, code, rarity, level)
        logical = wf_dsl.dsl_logical(program)
        row = tier["row"]
        if (template is None and isinstance(row, (list, tuple)) and len(row) > 7
                and row[7] not in ("", program)):
            raise DraftError(f"{location}/row/7: 需要空值或本角色私有程序路径 {program}")
        try:
            row = skill_row(row, program, text=(template or {}).get("text", {}).get(level))
        except ValueError as exc:
            raise DraftError(f"{location}/row: {exc}") from exc
        try:
            encoded = (encode_tree(tier["tree"]) if template is None else
                       rewrite_effects(tier["tree"], effects["rewrite_map"], context_element=element))
        except (ValueError, TypeError, OverflowError, RecursionError) as exc:
            raise DraftError(f"{location}/tree: {exc}") from exc
        leaves[level] = join_leaf("", [row])
        members["common", logical] = encoded["raw"]
        level_paths[logical] = level
        trees[level] = encoded["tree"]
        entries.append({"level": level, "program": program, "logical": logical,
                        "row": row, "damageNodes": encoded["damageNodes"], "checks": encoded["checks"]})

    references = SkillReferences(inputs, members)
    for entry in entries:
        level = entry["level"]
        entry.update(references.validate(trees[level], element=element, location=f"/tiers/{level}/tree"))

    asset_paths = sorted({logical for _, logical in members})
    _check_ownership(ops, {**request, "assetPaths": asset_paths}, level_paths,
                     expected_revision=expected_revision, server_dir=server_dir)
    return {"references": {"action_skill": code}, "additions": {ACTION: {code: codec.build_node(leaves)}},
            "members": members, "assetPaths": asset_paths, "inputs": inputs.hashes,
            "levels": entries, "templateKey": template_key, "checks": checks}
