"""Structured edits of the selected event catalogue and its bilingual story input."""
from copy import deepcopy
import json
from math import isfinite

from .locales_projection import project
from .workspace import EVENT_ID, new_option_id, next_id

CATALOGS = {"event_catalog": "stories", "event_extension": "story_extension"}
NUMERIC_EFFECTS = {"gain_gold": 200, "lose_gold": 200, "gain_lives": 10, "lose_lives": 10}
REQUIREMENTS = ("min_gold", "min_lives", "min_relics")
MISSING_LIVES = "missing_lives_at_least"
BASE = "/data/effective_inputs"
REFS = "event_option_refs"


class EditError(ValueError):
    pass


def records(inputs):
    for role, story_role in CATALOGS.items():
        catalog = inputs.get(role)
        if not isinstance(catalog, dict):
            continue
        for group in ("legacy_event_updates", "events") if role == "event_catalog" else ("events",):
            entries = catalog.get(group, [])
            if not isinstance(entries, list):
                continue
            for index, event in enumerate(entries):
                if (isinstance(event, dict) and isinstance(event.get("event_id"), str)
                        and isinstance(event.get("options"), list)
                        and all(isinstance(option, dict) and isinstance(option.get("option_id"), str)
                                and isinstance(option.get("label_key"), str) for option in event["options"])):
                    yield role, story_role, group, index, event


def _story_table(inputs, role):
    table = inputs.get(role)
    return table if isinstance(table, dict) else {}


def _story_role(inputs, profile, default, key):
    if (profile == "trial_preview" and "event_extension" in inputs
            and isinstance(key, str) and key in _story_table(inputs, "story_extension")):
        return "story_extension"
    return default


def _valid_story(story):
    return (isinstance(story, dict) and isinstance(story.get("options"), list)
            and all(isinstance(row, dict) and isinstance(row.get("key"), str) for row in story["options"]))


def references(inputs):
    table = inputs.get("effects_v6")
    entries = table.get("entries") if isinstance(table, dict) else None
    if not isinstance(entries, list):
        return {}
    return {row["id"]: {"id": row["id"], "kind": row["kind"], "name": row.get("name", row["id"])}
            for row in entries if isinstance(row, dict) and isinstance(row.get("id"), str)
            and row.get("kind") in ("relic", "supply")}


def _pair(value):
    if (not isinstance(value, dict) or value.keys() != {"zh", "en"}
            or any(not isinstance(text, str) for text in value.values())):
        raise EditError("文案须提交 zh/en 文本对")
    return deepcopy(value)


def simple_effects(effects):
    """Recognize the existing effect recipes the form can edit losslessly."""
    if not isinstance(effects, list) or not 1 <= len(effects) <= 8:
        return False
    for effect in effects:
        if (not isinstance(effect, dict) or effect.keys() != {"type", "value", "scope", "runtime", "trigger"}
                or (effect["scope"], effect["runtime"], effect["trigger"]) != ("run", "server", "on_choose")):
            return False
        kind, value = effect["type"], effect["value"]
        if isinstance(kind, str) and kind in NUMERIC_EFFECTS and type(value) is int and 0 <= value <= NUMERIC_EFFECTS[kind]:
            continue
        if (kind == "leave" and value is True or kind == "enhance_weapon"
                and value == {"selection": "one_run_unupgraded_nontemporary"}):
            continue
        if (kind == "gain_relic" and isinstance(value, dict) and value.keys() == {"rarity"}
                and value["rarity"] in ("common", "rare", "boss", "random")):
            continue
        return False
    return True


def _option(raw, previous, old_text, eid, known, refs):
    if not isinstance(raw, dict) or raw.keys() - {"option_id", "label", "result", "requires", "effects", "refs"}:
        raise EditError("选项含未登记的字段")
    option = deepcopy(previous)
    if not option:
        oid = f"{eid}.{new_option_id()}"
        option = {"option_id": oid, "label_key": f"rogue.option.{oid}", "conditions": {"all": []},
                  "ascension_cost_scalable": False}
    text = deepcopy(old_text) or {"key": option["label_key"]}
    for name in ("label", "result"):
        if name in raw or name not in text:
            text[name] = _pair(raw.get(name, {"zh": "", "en": ""}))
    if "label" in raw or not previous:
        option.update(label=text["label"]["zh"], label_en=text["label"]["en"])
    if "requires" in raw:
        rules = raw["requires"]
        if (not isinstance(rules, dict) or rules.keys() - set(REQUIREMENTS)
                or any(type(v) is not int or not 0 <= v <= 9_007_199_254_740_991 for v in rules.values())):
            raise EditError("条件须为非负整数的金币、生命或遗物下限")
        option["requires"] = {**option.get("requires", {}), **rules}
        option["requires"] = {key: value for key, value in option["requires"].items()
                              if key not in REQUIREMENTS or key in rules}
    if "effects" in raw or not previous:
        effects = raw.get("effects")
        if not simple_effects(effects):
            raise EditError("效果须采用已登记的事件效果配置")
        option["effects"] = deepcopy(effects)
    if "refs" in raw:
        ids = raw["refs"]
        if (not isinstance(ids, list) or any(not isinstance(key, str) or key not in known for key in ids)
                or len(ids) != len(set(ids))):
            raise EditError("候选引用须使用同一修订已登记的 SR-006 遗物或补给 ID")
        if ids:
            refs[option["option_id"]] = ids.copy()
        else:
            refs.pop(option["option_id"], None)
    return option, text


def apply(ws, cmd):
    allowed = {"op", "role", "event_id", "template", "title", "body", "weight", "options", "min_missing_lives"}
    if cmd.keys() - allowed:
        raise EditError("事件含未登记的字段")
    inputs = ws["data"].get("effective_inputs", {})
    role = cmd.get("role")
    if (not isinstance(role, str) or role not in CATALOGS or role not in inputs
            or not isinstance(inputs.get(CATALOGS[role]), dict)):
        raise EditError("请先导入登记事件与故事表的审定输入锁")
    items = list(records(inputs))
    creating = cmd["op"] == "event.story.create"
    lookup = cmd.get("template" if creating else "event_id")
    match = next((row for row in items if row[0] == role and row[-1].get("event_id") == lookup), None)
    if not match:
        raise EditError("找不到事件或同目录模板")
    _, story_role, group, index, original = match
    if not creating:
        story_role = _story_role(inputs, ws["source"]["rule_target"]["profile"], story_role, original.get("story_key"))
    stories = inputs[story_role]
    event = deepcopy(original)
    eid = original["event_id"]
    if creating:
        eid = next_id("e", ws, (row[-1].get("event_id") for row in items))
        if not EVENT_ID.fullmatch(eid):
            raise EditError("事件 ID 已超出编号范围")
        key = f"rogue.event.{eid}.story"
        # Retain the selected catalogue's feature and admission contract.
        event.update(event_id=eid, text="", title_key=f"rogue.event.{eid}.title",
                     text_key=key, story_key=key)
        event.pop("source_instance_id", None)
    key = event.get("story_key")
    if not isinstance(key, str) or not key:
        raise EditError("事件缺少稳定故事键")
    original_story = stories.get(original.get("story_key"), {})
    if original_story and not _valid_story(original_story):
        raise EditError("锁定故事选项结构无效")
    story = {} if creating else deepcopy(original_story)
    for name in ("title", "body"):
        if name in cmd or name not in story:
            story[name] = _pair(cmd.get(name, {"zh": "", "en": ""}))
    if creating or "title" in cmd:
        event.update(title=story["title"]["zh"], title_en=story["title"]["en"])
    if creating or "body" in cmd:
        event.update(synopsis=story["body"]["zh"], synopsis_en=story["body"]["en"])

    if "weight" in cmd:
        weight = cmd["weight"]
        if type(weight) not in (int, float) or not 0 < weight <= 9_007_199_254_740_991 or not isfinite(weight):
            raise EditError("事件权重须为有限正数")
        event["weight"] = weight
    if "min_missing_lives" in cmd:
        minimum = cmd["min_missing_lives"]
        if minimum is not None and (type(minimum) is not int or not 1 <= minimum <= 25):
            raise EditError("缺失生命下限须为 1–25")
        conditions = event.setdefault("conditions", {"all": []})
        rows = [row for row in conditions.get("all", []) if row["type"] != MISSING_LIVES]
        if minimum is not None:
            rows.append({"type": MISSING_LIVES, "value": minimum})
        conditions["all"] = rows

    if creating or "options" in cmd:
        rows = cmd.get("options")
        if not isinstance(rows, list) or not 1 <= len(rows) <= 6:
            raise EditError("事件须有 1–6 个选项")
        by_id = {} if creating else {opt["option_id"]: opt for opt in event["options"]}
        texts = {text["key"]: text for text in original_story.get("options", [])}
        refs = ws["policy"].get(REFS, {}).copy()
        known = references(inputs)
        event["options"], story["options"] = [], []
        for raw in rows:
            oid = raw.get("option_id") if isinstance(raw, dict) else None
            if oid is not None and (not isinstance(oid, str) or oid not in by_id):
                raise EditError("选项 ID 重复、已删除或不属于该事件")
            old = by_id.pop(oid, {})
            option, text = _option(raw, old, texts.get(old.get("label_key")), eid, known, refs)
            event["options"].append(option)
            story["options"].append(text)
        for removed in by_id:
            refs.pop(removed, None)
            ws["lifecycle"]["tombstones"].append({"kind": "event_option", "id": removed,
                "at_revision": ws["revision"] + 1, "reason": f"{eid} 故事选项删除"})
        if refs:
            ws["policy"][REFS] = refs
        else:
            ws["policy"].pop(REFS, None)

    order = [option["label_key"] for option in event["options"]]
    if not _valid_story(story):
        raise EditError("锁定故事选项结构无效")
    projection = project({}, stories={key: story}, story_order={key: order})
    if not any(issue.code == "invalid_option_order" for issue in projection.issues):
        by_key = {row["key"]: row for row in story["options"]}
        story["options"] = [by_key[row["key"]] for row in json.loads(projection.stories)[key]["options"]]
    stories[key] = story
    if creating:
        inputs[role]["events"].append(event)
        ws["lifecycle"]["reserved_event_ids"].append(eid)
    else:
        inputs[role][group][index] = event
    return {"event_id": eid, "role": role}


def view(ws):
    inputs = ws["data"].get("effective_inputs", {})
    profile = ws["source"].get("rule_target", {}).get("profile")
    result = []
    for role, story_role, group, index, event in records(inputs):
        key = event.get("story_key")
        story_role = _story_role(inputs, profile, story_role, key)
        result.append({"role": role, "event": event, "story": _story_table(inputs, story_role).get(key),
                       "pointer": f"{BASE}/{role}/{group}/{index}", "story_pointer": f"{BASE}/{story_role}/{key}",
                       "editable": isinstance(inputs.get(story_role), dict) and bool(key),
                       "simple_option_ids": [o["option_id"] for o in event["options"] if simple_effects(o.get("effects"))]})
    return result


def findings(ws, original, out):
    inputs = ws["data"].get("effective_inputs", {})
    profile = ws["source"]["rule_target"]["profile"]
    old = {(role, event["event_id"]): (event, _story_table(
        original, _story_role(original, profile, story_role, event.get("story_key"))).get(event.get("story_key")))
        for role, story_role, _, _, event in records(original)}
    refs = ws["policy"].get(REFS, {})
    known = references(inputs)
    for role, story_role, group, index, event in records(inputs):
        eid = event.get("event_id")
        key = event.get("story_key")
        story_role = _story_role(inputs, profile, story_role, key)
        story = _story_table(inputs, story_role).get(key)
        before = old.get((role, eid))
        path = f"{BASE}/{role}/{group}/{index}"

        def block(pointer, message, related=()):
            out.add("B-014", pointer, message, entity_type="event_story", entity_id=eid, related=related)

        if (event, story) != before:
            if before is None:
                block(path, "目标加载器校验固定目录条目数。新增事件需规则线接入")
            if not any(any(isinstance(fx, dict) and fx.get("type") != "leave" for fx in (option.get("effects") or []))
                       for option in event.get("options", [])):
                block(f"{path}/options", "事件没有非离开选项，规则抽取将跳过该事件")
            if not _valid_story(story):
                block(f"{BASE}/{story_role}", "事件缺少双语故事或故事选项结构无效", [str(key)])
            elif story != (before or (None, None))[1]:
                order = [opt["label_key"] for opt in event["options"]]
                for issue in project({}, stories={key: story}, story_order={key: order}).issues:
                    block(f"{BASE}/{story_role}/{key}", f"故事文案校验：{issue.code}", [issue.key])
        for option in event.get("options", []):
            oid = option["option_id"]
            if oid in refs:
                ids = refs[oid]
                missing = [item for item in ids if item not in known]
                message = ("引用已不在同修订目录" if missing else
                           "当前事件规则未登记按 ID 发放 SR-006 遗物或补给")
                block(f"/policy/{REFS}/{oid}", message, missing or ids)
