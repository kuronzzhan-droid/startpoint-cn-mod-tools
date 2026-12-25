"""Trial inputs from a C12A candidate and its K01 effective Unity base."""
from wf_wiki_catalog import ELEMENTS

from .character_authoring import _level_rules
from .character_authoring_base import CharacterBase
from .character_awake_state import candidate_board, table
from .character_values import CHARACTER_LEVEL, LEVEL_CAP, load_level_rules
from .characters import list_characters
from .clone_tables import T
from .drafts import DraftError
from .subject_evidence import EQUIPMENT


def trial_profile(source, unity, changeset, members, server_dir):
    cid = changeset["characterId"]
    char, nodes = candidate_board(members, cid)
    base = CharacterBase(unity, source)
    growth = changeset["characterAuthoring"]["input"]["base"]["growth"]
    rules = _level_rules(base, cid, int(char[2]), growth, server_dir)
    return {
        "element": ELEMENTS[char[3]],
        "character": {
            "id": int(cid),
            **rules.trial_fields(rules.max_level),
            "evolution_level": 1,
            "mana_node_ids": sorted(map(int, nodes)),
            "awake": cid in table(members, T.AWAKE),
        },
    }


def effective_party(app, unity, element, character_id):
    base = CharacterBase(unity, app.source).source
    origins = {str(item["id"]): item["origin"] for item in app.character_list()}
    growth = base.table("status")
    chars = [item for item in list_characters(base, with_origin=False)
             if item["element"] == element and str(item["id"]).isdigit()
             and str(item["id"]) != character_id and growth.get(str(item["id"]))]
    chars.sort(key=lambda item: (origins.get(item["id"], "official") != "official",
                                 -int(item["rarity"]), int(item["id"])))
    awake = table({T.AWAKE: base.raw(T.AWAKE)}, T.AWAKE)
    level_cap, experience = base.raw(LEVEL_CAP), base.raw(CHARACTER_LEVEL)
    rules = {}
    specs = {}
    for item in chars[:5]:
        rarity = int(item["rarity"])
        if rarity not in rules:
            rules[rarity] = load_level_rules(rarity, level_cap=level_cap, character_level=experience)
        cid = item["id"]
        cap = rules[rarity]
        specs[str(cid)] = {"id": int(cid), **cap.trial_fields(cap.max_level), "evolution_level": 1,
                           "mana_node_ids": "all", "awake": str(cid) in awake}
    return chars[:5], specs, table({EQUIPMENT: base.raw(EQUIPMENT)}, EQUIPMENT)


def reference_character(app, config, cid):
    from .devrun_base import open_unity_base

    with open_unity_base(config, version=app.source.version) as unity:
        source = CharacterBase(unity, app.source).source
        rows = source.table("character").get(cid)
        if not rows:
            raise DraftError(f"Unity 基底中不存在指定母本 {cid}")
        rules = load_level_rules(int(rows[0][2]), level_cap=source.raw(LEVEL_CAP),
                                 character_level=source.raw(CHARACTER_LEVEL))
        return {"id": int(cid), **rules.trial_fields(rules.max_level), "evolution_level": 1, "mana_node_ids": "all",
                "awake": cid in table({T.AWAKE: source.raw(T.AWAKE)}, T.AWAKE)}


def require_character(spec, cid):
    """Reject an omitted candidate, including accidental substitution by a template."""
    party = spec["party"]
    characters = [item for key in ("characters", "unison_characters")
                  for item in (party.get(key) or []) if isinstance(item, dict)]
    if sum(str(item.get("id")) == cid for item in characters) != 1:
        raise DraftError(f"试战队伍必须包含一名候选角色 {cid}")


def baseline_spec(spec, current, previous):
    """Keep the selected level and options where the other revision can express them."""
    from copy import deepcopy

    result = deepcopy(spec)
    for kind in ("characters", "unison_characters"):
        for member in result["party"].get(kind) or []:
            if member is None or str(member.get("id")) != str(current["id"]):
                continue
            if member == current and previous["id"] == current["id"]:
                member.update(previous)
                continue
            member["id"] = previous["id"]
            if member.get("level", current["level"]) > previous["level"]:
                member.update(level=previous["level"], over_limit_step=previous["over_limit_step"])
            if isinstance(member.get("mana_node_ids"), list):
                if previous["id"] != current["id"]:
                    member["mana_node_ids"] = "all"
                elif member["mana_node_ids"] == current["mana_node_ids"]:
                    member["mana_node_ids"] = previous["mana_node_ids"]
                else:
                    allowed = set(previous["mana_node_ids"])
                    member["mana_node_ids"] = [node for node in member["mana_node_ids"] if node in allowed]
            member["awake"] = member.get("awake", False) and previous["awake"]
    return result
