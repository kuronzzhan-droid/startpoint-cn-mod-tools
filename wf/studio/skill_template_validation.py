"""Strict, read-only validation for player ActionDSL programs."""
from __future__ import annotations

import copy
import math
import re
import zlib

import wf_client_legality as legality
import wf_dsl
import wf_dsl_sig as signatures
from wf.dsl.references import DSL_SUFFIX, program_logical
from wf.rules.dsl_signature import _dsl_type_ok

from .drafts import DraftError

BOUND = re.compile(r"(?:alv[2-6]?_)?(?:min|max)\Z")
EFFECT_NODES = {"SpecifyEffectDirectly", "ResolveByElement"}
OPTION_SLV = {"ShowEffect": 12, "CreateHitArea": 15}


def walk(value, path=""):
    """Yield every container with a stable JSON Pointer into the bare tree."""
    if isinstance(value, (list, dict)):
        yield path, value
        items = enumerate(value) if isinstance(value, list) else value.items()
        for key, child in items:
            escaped = str(key).replace("~", "~0").replace("/", "~1")
            yield from walk(child, path + "/" + escaped)


def number(value, label):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError(f"{label}: 需要有限数值")
    return value


def slv(value, label):
    """SLvValue terms retain optional runtime multipliers, never scalar arrays."""
    if not isinstance(value, list) or not value:
        raise ValueError(f"{label}: 需要非空 SLvValue 数组，不能使用裸数值")
    for index, term in enumerate(value):
        if not isinstance(term, dict):
            raise ValueError(f"{label}/{index}: 需要含数值上下界的 SLvValue 项")
        bounds = [key for key in term if BOUND.fullmatch(key)]
        if not bounds and not term.get("vlv"):
            raise ValueError(f"{label}/{index}: SLvValue 缺少 min/max、alv 或 vlv 数值项")
        for bound in bounds:
            counterpart = bound[:-3] + ("max" if bound.endswith("min") else "min")
            if counterpart not in term:
                raise ValueError(f"{label}/{index}: SLvValue 数值上下界必须成对")
            number(term[bound], f"{label}/{index}/{bound}")
        if "vlv" in term:
            slv(term["vlv"], f"{label}/{index}/vlv")
    return value

def validate_tree(tree, character_element=None):
    """Reject known crash shapes before encode; return honest static check records."""
    from .skill_template_slots import SLV_SLOTS

    if not isinstance(tree, list) or len(tree) != 12 or tree[0] != "ActionDsl":
        raise ValueError("DSL 必须是含 11 个参数的裸 ActionDsl 树，不能传解析结果包装对象")
    for start, end, expected in ((1, 2, int), (3, 10, bool), (10, 11, int)):
        for index in range(start, end):
            if type(tree[index]) is not expected:
                raise ValueError(f"/{index}: ActionDsl 根参数需要 {expected.__name__}")
    if not _dsl_type_ok(tree[2], "Option"):
        raise ValueError("/2: ActionDsl 根条件 Option 构造名或形状错误")
    if tree[10] not in {0, 1, 2, 3, 4, 101, 102, 104, 131, 132, 133}:
        raise ValueError("ActionDsl params[9] 伤害归属编码非法")
    if not isinstance(tree[11], list) or tree[11][:1] != ["Block"]:
        raise ValueError("ActionDsl params[10] 必须为 Block，不能使用 DoNothing")
    # Native summon p13=null inherits context.slv. The historical signature
    # declares Object and rejects null; {} is only a private validation placeholder.
    checked = copy.deepcopy(tree)
    nullable = []
    for path, node in walk(checked):
        if not isinstance(node, list) or not node or not isinstance(node[0], str):
            continue
        if node[0] == "CreateSummonsMultiball" and len(node) == 14:
            # Native ActionEvaluator only registers the listener if p12 != null.
            # Its p13 is an optional integer ability-power binding ID; the AS3
            # signature's Object is a nullable boxed int, not a dictionary.
            if node[12] is None:
                node[12] = ["Block", []]
                nullable.append(path + "/12")
            if node[13] is None or type(node[13]) is int:
                node[13] = {}
                nullable.append(path + "/13")
            else:
                raise ValueError(f"{path}/13: 召唤能力等级需要 null 或整数能力绑定 ID")
    signatures.validate_action_dsl(checked)
    for path, node in walk(tree):
        if not isinstance(node, list) or not node or not isinstance(node[0], str):
            continue
        slots = SLV_SLOTS.get(node[0], ())
        for slot in slots:
            # Empty optional numeric arrays are native zero/default values.
            if node[slot]:
                slv(node[slot], f"{path}/{slot}")
        optional_slot = OPTION_SLV.get(node[0])
        if optional_slot is not None:
            option = node[optional_slot]
            if option[0] == "Some" and option[1]:
                slv(option[1], f"{path}/{optional_slot}/1")
        if node[0] == "CreateNormalAttack":
            slv(node[6], path + "/6")
            if type(node[2]) is not int or node[2] not in {*range(1, 8), 255}:
                raise ValueError(f"{path}: 伤害元素必须为显式 1..7 或 255；内部元素需加 1")
        if node[0] == "CreateCondition":
            for index, effect in enumerate(node[2]):
                location = f"{path}/2/{index}"
                if not _dsl_type_ok(effect, "AdditionalConditionKind"):
                    raise ValueError(f"{location}: 未知或形状错误的 AdditionalConditionKind 构造")
                for slot, expected in enumerate(signatures.ENUMS["AdditionalConditionKind"][effect[0]], 1):
                    if expected == "Array" and effect[slot]:
                        slv(effect[slot], f"{location}/{slot}")
        if node[0] == "CreateHitArea":
            shape = node[9]
            for slot, expected in enumerate(signatures.ENUMS["Shape"][shape[0]], 1):
                if expected == "Array":
                    slv(shape[slot], f"{path}/9/{slot}")
    from .skill_template_coordinates import coordinate_problems
    problems = (legality.action_dsl_element_problems(tree, character_element=character_element)
                + legality.action_dsl_hit_area_target_problems(tree) + wf_dsl.beam_direction_problems(tree)
                + legality.action_dsl_lookup_scope_problems(tree)
                + wf_dsl.coord_sys_source_problems(tree) + coordinate_problems(tree))
    if problems:
        raise ValueError("；".join(dict.fromkeys(problems)))
    checks = [{"level": "info", "code": "skill_template.dsl",
               "message": "裸树、构造签名、参数形状、元素码及主体坐标静态检查通过"}]
    if nullable:
        checks.append({"level": "info", "code": "skill_template.summon_nullable",
                       "message": "保留原生召唤空回调及 null/整数等级绑定；仅校验副本作类型占位并完整检查后续节点"})
    return checks


class SkillReferences:
    """Verify references against the compiler's in-memory members and locked baseline."""

    def __init__(self, inputs, members, *, official=False):
        self.inputs, self.members, self.official = inputs, members, official
        self.effects, self.actions = set(), set()
        self._multiballs = None

    def read(self, root, logical, *, required=True):
        raw = self.members.get((root, logical))
        if raw is None:
            raw = self.inputs.read(logical, root=root, official=self.official)
        if raw is None and required:
            raise DraftError(f"引用依赖缺失：{root}/{logical}")
        return raw

    def _effect(self, node, element):
        from .deliver_media import png, tree
        from .skill_template_core import _resolved_effect
        from .skill_template_effects_refs import PATH, discover, validate_atlas, validate_metadata

        if len(node) != (2 if node[0] == "SpecifyEffectDirectly" else 3):
            raise DraftError("特效构造参数数量无效")
        if not isinstance(node[1], str) or not PATH.fullmatch(node[1]):
            raise DraftError(f"特效逻辑路径无效：{node[1]!r}")
        path = _resolved_effect(node, element)
        if path in self.effects:
            return path
        groups, metadata = discover(self, [path])
        for directory, names in groups.items():
            sheet = f"{directory}/{directory.rsplit('/', 1)[-1]}"
            atlas = tree(self.read("common", sheet + ".atlas.amf3.deflate"))
            image = png(self.read("common", sheet + ".png"))
            validate_atlas(atlas, image)
            for name in names:
                validate_metadata(f"{directory}/{name}", metadata, atlas)
        self.effects.add(path)
        return path

    def _action(self, value, element):
        logical = program_logical(value)
        if logical is None or value.endswith(DSL_SUFFIX):
            raise DraftError(f"子程序逻辑路径无效：{value!r}")
        if logical not in self.actions:
            raw = self.read("common", logical)
            decoded = wf_dsl.parse_dsl(zlib.decompress(raw, -15))["tree"]
            if not isinstance(decoded, list) or len(decoded) != 12 or decoded[0] != "ActionDsl":
                raise DraftError(f"引用程序缺少 ActionDsl 外壳：{logical}")
            # A dependency can call back into one already being checked.
            self.actions.add(logical)
            self.validate(decoded, element=element, location=logical)
        return logical

    def _summon(self, identity, table_path):
        from .clone_tables import rows

        if self._multiballs is None:
            self._multiballs = rows(self.read("common", table_path), table_path)
        if str(identity) not in self._multiballs:
            raise DraftError(f"召唤 ID 不存在：{identity}")

    def validate(self, tree, *, element, location, effects_only=False):
        from wf.rules.multiplayer_inputs import ACTION_REFERENCES, MULTIBALL

        effects, actions = set(), set()
        for pointer, node in walk(tree):
            if not isinstance(node, list) or not node or not isinstance(node[0], str):
                continue
            name = node[0]
            if name in EFFECT_NODES:
                slot = 1
            elif effects_only:
                continue
            elif name == "CreateSummonsMultiball":
                slot = 2
            elif name in ACTION_REFERENCES:
                slot = ACTION_REFERENCES[name]
            else:
                continue
            try:
                if name in EFFECT_NODES:
                    effects.add(self._effect(node, element))
                elif name == "CreateSummonsMultiball":
                    self._summon(node[slot], MULTIBALL)
                else:
                    actions.add(self._action(node[slot], element))
            except (ValueError, IndexError, KeyError, EOFError, TypeError, OSError, RecursionError, zlib.error) as exc:
                raise DraftError(f"{location}{pointer}/{slot}: {name}: {exc}") from exc
        return {"effectPaths": sorted(effects), "actionPaths": sorted(actions)}
