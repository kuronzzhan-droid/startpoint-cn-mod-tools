"""Compile the formal create draft through the C01–C10 native contracts."""
from contextlib import contextmanager
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace

import wf_quest_lib as codec
from wf.balance.rows import split_leaf
from wf.text.draft import check_compiled_text

from . import character_create, character_values as values
from .ability import _requests
from .character_ability import CharacterAbilityEditor, compile_character_abilities
from .character_authoring_base import CandidateTables, open_character_base, require_input_hashes
from .character_awake import (AWAKE_COST, AWAKE_EVENT, AWAKE_MISSION, AWAKE_REWARD, BUNDLED_UPSKILL_TEXT,
                              UPSKILL_TEXT, build_character_awake, required_skill_levels)
from .character_awake_server import COST_FILE, LINK_FILE, MISSION_FILE, UNLOCK_ASSETS, read_awake_server
from .character_clone import overlay_source
from .character_mana import build_character_mana
from .character_skill import compile_character_skill
from .clone_ids import character_claims, character_collisions
from .clone_server import SERVER_FILES, SERVER_OVERRIDES, server_files, server_material_ids
from .clone_tables import T, leaf
from .drafts import DraftError, now, sha256, validate, verify
from .skill_template_inputs import Inputs
from .skill_template_text import mirror_location

SECTIONS = ("base", "skill", "mana", "awakening", "text", "portraits", "rankText")
CORE = ("base", "skill", "mana", "text")
KINDS = {"ability_edit", "speech_rows", "voice_line", "pixel_family", "pixel_action"}
OVERLIMIT = "character_overlimit.json"
AWAKE_INPUTS = (T.ABILITY, T.LEADER, T.AWAKE, T.UPSKILL, UPSKILL_TEXT, BUNDLED_UPSKILL_TEXT,
                AWAKE_COST, AWAKE_EVENT, AWAKE_MISSION, AWAKE_REWARD)
TARGET_TABLES = (T.MANA_NODE, T.MANA_BOARD, T.MANA_OPEN, T.SPEECH, T.AWAKE, T.UPSKILL, UPSKILL_TEXT)


def _server_inputs(server_dir):
    if server_dir is None:
        return {}
    root = Path(server_dir).resolve()
    if (root / "assets").is_dir():
        root = (root / "assets").resolve()
    names = {*SERVER_FILES, *(name for group in SERVER_OVERRIDES.values() for name in group),
             "item_ids.json", "item_ids_rank_p5b.json", OVERLIMIT, COST_FILE, LINK_FILE, *UNLOCK_ASSETS,
             MISSION_FILE + ".json", MISSION_FILE + "_reward.json"}
    inputs = {}
    for name in sorted(names):
        path = root / name
        if not path.resolve().is_relative_to(root):
            raise DraftError(f"Server source is outside the mirror root: {name}")
        inputs[f"server/{name}"] = sha256(path.read_bytes()) if path.is_file() else None
    return inputs


def _input(draft):
    return draft.get("characterAuthoring", {}).get("input", {})


def _fields(value, name, required, optional=()):
    if not isinstance(value, dict):
        raise DraftError(f"{name}: expected an object")
    if missing := set(required) - value.keys():
        raise DraftError(f"{name}: missing {', '.join(sorted(missing))}")
    if unknown := value.keys() - set(required) - set(optional):
        raise DraftError(f"{name}: unknown {', '.join(sorted(unknown))}")
    return value


def _level_rules(base, cid, rarity, growth, server_dir):
    extended = growth.get("extendedOverLimit", False)
    config = None
    if extended is True:
        filename = mirror_location(server_dir, "assets/" + OVERLIMIT) if server_dir is not None else None
        path = Path(server_dir) / filename if filename is not None else None
        if path is not None and path.is_file():
            config = json.loads(path.read_bytes())
        eligible = config.get("characters") if isinstance(config, dict) else None
        if not isinstance(eligible, list) or config.get("rarity") != rarity or int(cid) not in eligible:
            raise DraftError(f"{OVERLIMIT}/{cid}: missing approved server eligibility for Lv120")
    rules = values.load_level_rules(rarity, level_cap=base.source.raw(values.LEVEL_CAP),
                                    character_level=base.source.raw(values.CHARACTER_LEVEL),
                                    extended_over_limit=extended)
    if config is not None:
        extra_caps = [rules.experience_at(level) for level in rules.caps if level > values.RETAIL_CAP]
        if config.get("max_over_limit") != len(rules.caps) - 1 or config.get("extra_exp_caps") != extra_caps:
            raise DraftError(f"{OVERLIMIT}/{cid}: server step or experience caps differ from the Unity tables")
    return rules


def _base_values(base, draft, server_dir, request):
    request = _fields(request, "base", ("templateId", "identity", "growth"), ("resources",))
    identity = {**_fields(request["identity"], "base/identity",
                          ("rarity", "element", "races", "type", "gender", "stance"),
                          ("identity_character_id",)),
                "id": draft["characterId"], "code": draft["code"]}
    template_id = request["templateId"]
    if not isinstance(template_id, str) or not template_id.isascii() or not template_id.isdecimal():
        raise DraftError("base/templateId: expected a native character ID string")
    donor = base.source.table("character").get(template_id)
    if not donor:
        raise DraftError(f"character/{template_id}: missing structure template")
    growth = _fields(request["growth"], "base/growth", (), ("levels", "samples", "overrides", "extendedOverLimit"))
    if ("levels" in growth) == ("samples" in growth):
        raise DraftError("base/growth: supply levels or samples")
    rules = _level_rules(base, draft["characterId"], identity["rarity"], growth, server_dir)
    levels = growth.get("levels")
    if "samples" in growth:
        levels = values.generate_growth(rules, growth["samples"], reference_row=donor[0],
                                        reference_levels=base.source.table("status").get(template_id, []))
    resources = _fields(request.get("resources", {}), "base/resources", (), ("pedestal_image",))
    additions = values.build_character_values(donor[0], identity=identity, resources=resources,
                                              references={"action_skill": draft["code"]}, rules=rules, levels=levels,
                                              overrides=growth.get("overrides", ()))
    return identity, additions


def _data(base, draft, server_dir):
    data = _input(draft)
    identity, additions = _base_values(base, draft, server_dir, data["base"])
    template_id = data["base"]["templateId"]
    text = _fields(data["text"], "text", ("name",), ("title",))
    if not isinstance(text["name"], str) or not text["name"].strip() or not isinstance(text.get("title", ""), str):
        raise DraftError("character_text: a name and a string title are required")
    native_text = base.source.table("text").get(template_id)
    if not native_text or len(native_text[0]) < 11:
        raise DraftError(f"character_text/{template_id}: missing native structure")
    cells = [""] * len(native_text[0])
    cells[0], cells[3] = text["name"], text.get("title", "")
    additions[T.TEXT] = {draft["characterId"]: leaf([cells])}
    return identity, additions


def _prefix(base, store, draft, *, server_dir, revision, required=None):
    if draft.get("characterAuthoring", {}).get("progress") is not None:
        raise DraftError("角色表单进度已保存，请处理基础、技能或文案问题后重新保存")
    data = _input(draft)
    if missing := set(("base", "skill", "text")) - data.keys():
        raise DraftError("Missing character sections: " + ", ".join(sorted(missing)))
    identity, additions = _data(base, draft, server_dir)
    skills = _fields(data["skill"], "skill", (), ("tiers", "template", "levels"))
    if required is None:
        if "tiers" in skills and not isinstance(skills["tiers"], dict):
            raise DraftError("skill/tiers: expected an object")
        required = list(skills["tiers"]) if "tiers" in skills else skills.get("levels")
    declared = skills.get("levels")
    if declared is not None and (not isinstance(declared, list)
                                 or any(not isinstance(level, str) for level in declared)
                                 or not isinstance(required, list) or sorted(declared) != sorted(required)):
        raise DraftError("action_skill: declared levels differ from the reachable mana and awakening levels")
    compiled = compile_character_skill(SimpleNamespace(source=base.source, store=store), identity=identity,
        required_levels=required, tiers=skills.get("tiers"), template=skills.get("template"),
        official_source=base.official, expected_revision=revision, server_dir=server_dir)
    checker = Inputs(base.source, base.official)
    previous = draft.get("characterAuthoring", {}).get("skillInputs", {})
    checker.verify({key: previous[key] for key in compiled["inputs"].keys() & previous.keys()})
    tables = CandidateTables(base)
    tables.add({**additions, **compiled["additions"]})
    return tables, compiled


def _rank(draft):
    value = _input(draft).get("rankText", False)
    if type(value) is not bool:
        raise DraftError("rankText: expected a boolean")
    return value


def _candidate_view(base, tables, skill):
    return overlay_source(base.source, {**skill["members"],
        **{("common", logical): raw for logical, raw in tables.tables.items()}})


def _pre_ability(base, store, draft, *, server_dir):
    tables, skill = _prefix(base, store, draft, server_dir=server_dir, revision=draft["revision"])
    return _candidate_view(base, tables, skill)


def character_detail(source, store, draft, *, server_dir):
    from .characters import character_detail as describe

    with open_character_base(source) as base:
        candidate = _pre_ability(base, store, draft, server_dir=server_dir)
        if server_dir is None:
            raise DraftError("Formal character assembly requires a configured server mirror root")
        ability = compile_character_abilities(base.source, candidate, store, draft,
                                              server_dir=server_dir, rank_text=_rank(draft))
        effective = overlay_source(candidate, {("common", logical): raw for logical, raw in ability["client"].items()})
        require_input_hashes(base.inputs, draft.get("characterAuthoring", {}).get("baseInputs", {}))
        detail = describe(effective, draft["characterId"], official_source=source, base_source=candidate)
        return {**detail, "draftRevision": draft["revision"]}


@contextmanager
def ability_editor(source, store, draft, *, server_dir, unity_base=None):
    with open_character_base(source, unity_base) as base:
        def candidate(document):
            if draft["revision"] != document["revision"]:
                raise DraftError(f"character/{draft['characterId']}: revision changed; reopen the draft")
            view = _pre_ability(base, store, document, server_dir=server_dir)
            require_input_hashes(base.inputs, document.get("characterAuthoring", {}).get("baseInputs", {}))
            return view

        if server_dir is None:
            raise DraftError("Formal character assembly requires a configured server mirror root")
        yield CharacterAbilityEditor(base.source, store, candidate, server_dir=server_dir,
                                     rank_text=_rank(draft), composed=True)


def _load_mana(tables, cid, request, item_ids):
    char, = split_leaf(codec.parse_node(tables.raw(T.CHAR))[cid], f"character/{cid}")
    return build_character_mana(cid, char, request["boards"], item_ids=item_ids,
                                board2_window=request.get("board2Window"))


def _mirrors(tables, cid, server_dir, ability, rank):
    servers, before = server_files(tables.tables, cid, server_dir)
    for target, raw in ability["servers"].items():
        path = mirror_location(server_dir, target)
        digest = ability["server_before"][target]
        if path in servers:
            if before[path] != digest:
                raise DraftError(f"{path}/{cid}: conflicting character_text preimage")
            left, right = (json.loads(data)[cid][0] for data in (servers[path], raw))
            if left != right:
                col = next((i for i, cells in enumerate(zip(left, right)) if cells[0] != cells[1]), min(len(left), len(right)))
                raise DraftError(f"{path}/{cid}/c{col}: conflicting final character_text mirror")
        elif rank:
            servers[path], before[path] = raw, digest
    return servers, before


def _identity_guard(base, store, draft, server_dir):
    reasons = character_collisions(base.source, store, character_claims(draft), server_dir=server_dir,
                                   exclude=store.directory(draft["characterId"]))
    if reasons:
        raise DraftError("；".join(reasons))


def _compile(base, store, draft, *, server_dir):
    from .character_authoring_media import compile_authoring_media

    cid, code = draft["characterId"], draft["code"]
    data = _input(draft)
    if missing := set(CORE) - data.keys():
        raise DraftError("Missing character sections: " + ", ".join(sorted(missing)))
    if server_dir is None:
        raise DraftError("Formal character assembly requires a configured server mirror root")
    if unsupported := {change["kind"] for change in draft["changes"]} - KINDS:
        raise DraftError("Unsupported formal character changes: " + ", ".join(sorted(unsupported)))
    ability_changes = [c for c in draft["changes"] if c["kind"] == "ability_edit"]
    if any(change["target"] != {"character": cid} for change in ability_changes):
        raise DraftError(f"ability_edit/{cid}: unexpected target or phase")
    _identity_guard(base, store, draft, server_dir)

    tables, skill = _prefix(base, store, draft, server_dir=server_dir, revision=draft["revision"])
    effective = _candidate_view(base, tables, skill)
    ability = compile_character_abilities(base.source, effective, store, draft, server_dir=server_dir,
                                          rank_text=_rank(draft))
    for logical, raw in ability["client"].items():
        before = effective.raw(logical)
        if sha256(before) != ability["before"][logical]:
            raise DraftError(f"{logical}/{cid}: ability input changed during compilation")
        tables.merge(logical, before, raw)

    mana = _fields(data["mana"], "mana", ("boards",), ("board2Window",))
    tables.add(_load_mana(tables, cid, mana, server_material_ids(server_dir)))
    awake = _fields(data.get("awakening", {}), "awakening", (), ("awake", "upskill", "upskillText", "expectedCosts"))
    awake_spec = awake.get("awake")
    if awake_spec is not None:
        _fields(awake_spec, "awakening/awake", ("level", "hpPerLargeNode", "atkPerLargeNode"))
    awake_client = {**tables.selected(AWAKE_INPUTS), **tables.tables}
    levels = required_skill_levels(cid, awake_client, awake_level=(awake_spec or {}).get("level", 0))
    actual = [entry["level"] for entry in skill["levels"]]
    if actual != levels:
        raise DraftError(f"{T.ACTION}/{code}: required mana and awakening tiers {levels}, supplied {actual}")
    compiled_awake = build_character_awake(cid, awake_client, awake=awake_spec,
        upskill=awake.get("upskill"), upskill_text=awake.get("upskillText"),
        server=read_awake_server(server_dir, cid), expected_costs=awake.get("expectedCosts"))
    tables.add(compiled_awake["additions"])

    media = compile_authoring_media(base, store, draft, tables)
    assets = dict(skill["members"])
    for key, raw in media.members.items():
        if key in assets:
            raise DraftError(f"{key[0]}/{key[1]}: conflicting media members")
        assets[key] = raw
    declared_paths = set(character_claims(draft)["assetPaths"])
    if undeclared := {logical for _, logical in assets} - declared_paths:
        raise DraftError("New character assets not reserved by this revision: " + ", ".join(sorted(undeclared)))
    if occupied := {logical for _, logical in assets if base.source.raw(logical) is not None}:
        raise DraftError("New character assets already exist: " + ", ".join(sorted(occupied)))

    members = {**assets, **tables.members()}
    servers, before = _mirrors(tables, cid, server_dir, ability, _rank(draft))
    checks = [*skill["checks"], *ability["checks"], *media.checks]
    checks.extend(check_compiled_text(base.source,
        {("common", logical): raw for logical, raw in tables.tables.items()}))
    if blocking := [item for item in checks if item.get("blocking") or item.get("level") == "error"]:
        raise DraftError("Character checks failed: " + "；".join(item["message"] for item in blocking))
    changes = [{"kind": "character_create", "characterId": cid, "code": code},
               *ability["changes"], *media.assertions]
    return members, servers, before, changes, checks


def compile_character(source, store, draft, *, server_dir, unity_base=None):
    """Return the normal compile_draft tuple for exactly this formal revision."""
    cid = draft["characterId"]
    if "characterCreate" not in draft or draft["baseView"] != source.version:
        raise DraftError(f"character/{cid}: draft identity or baseView differs")
    current = character_create._current(store, cid, draft["revision"])
    if current != draft:
        raise DraftError(f"character/{cid}: replay requires the stored draft")
    errors = verify(store, cid, draft)
    if errors:
        raise DraftError("；".join(errors[:6]))
    before = _server_inputs(server_dir)
    expected = draft.get("characterAuthoring", {}).get("baseInputs", {})
    require_input_hashes(before, expected)
    with open_character_base(source, unity_base) as base:
        compiled = _compile(base, store, draft, server_dir=server_dir)
        require_input_hashes(base.inputs, expected)
    require_input_hashes(_server_inputs(server_dir), before)
    character_create._current(store, cid, draft["revision"])
    return compiled


def save_character(source, store, identity, *, inputs=None, revision=None, server_dir, unity_base=None, allow_incomplete=False):
    """Persist optional wizard sections together with the C01 identity reservation."""
    if inputs is not None:
        _fields(inputs, "inputs", (), SECTIONS)
    with open_character_base(source, unity_base) as base:
        ops = SimpleNamespace(source=base.source, store=store)

        def edited_inputs(previous):
            data = {**previous.get("input", {}), **(inputs or {})}
            return {key: value for key, value in data.items() if value is not None}

        def prepare_candidate(draft):
            previous = draft.get("characterAuthoring", {})
            data = edited_inputs(previous)
            if data.get("rankText", False) != previous.get("input", {}).get("rankText", False) and _requests(draft):
                raise DraftError("rankText: revert the existing ability/text change before changing the rank layer")
            if not data and not previous:
                draft["characterAuthoring"] = {"input": {}, "baseInputs": {}}
                return
            draft["characterAuthoring"] = {**previous, "input": data}
            if allow_incomplete or inputs is not None:
                draft["characterAuthoring"].pop("progress", None)
                draft["characterAuthoring"].pop("progressError", None)
            if all(name in data for name in ("base", "skill", "text")):
                tables, skill = _prefix(base, store, draft, server_dir=server_dir, revision=revision)
                paths = set(draft["characterCreate"]["assetPaths"]) - set(previous.get("skillAssets", []))
                draft["characterCreate"]["assetPaths"] = sorted(paths | set(skill["assetPaths"]))
                draft["characterAuthoring"].update(skillInputs=skill["inputs"], skillAssets=skill["assetPaths"])
                if _requests(draft):
                    candidate = _candidate_view(base, tables, skill)
                    compile_character_abilities(base.source, candidate, store, draft,
                                                server_dir=server_dir, rank_text=_rank(draft))
            if all(name in data for name in CORE):
                base.inputs.update(_server_inputs(server_dir))
                for logical in TARGET_TABLES:
                    base.target(logical)
            if "portraits" in data:
                from .character_authoring_media import compile_portrait_inputs

                compile_portrait_inputs(base, store, draft, data["portraits"])
            require_input_hashes(base.inputs, previous.get("baseInputs", {}))
            draft["characterAuthoring"]["baseInputs"] = {**previous.get("baseInputs", {}), **base.inputs}
            if draft["characterAuthoring"] != previous:
                draft["revision"] += 1
                draft["updatedAt"] = now()

        def prepare(draft):
            if not allow_incomplete:
                return prepare_candidate(draft)
            old_claims = deepcopy(draft["characterCreate"])
            old = deepcopy(draft.get("characterAuthoring", {"input": {}, "baseInputs": {}}))
            try:
                prepare_candidate(draft)
            except DraftError as exc:
                # Preserve checked inputs and path claims until the edited form compiles.
                # A revision with pending form values is ineligible for replay and DevRun.
                progress = edited_inputs(old)
                pending = {**old, "progress": progress, "progressError": str(exc)}
                draft["characterCreate"] = old_claims
                draft["characterAuthoring"] = pending
                if pending != old:
                    draft["revision"] += 1
                    draft["updatedAt"] = now()

        return character_create.save(ops, identity, expected_revision=revision, server_dir=server_dir, prepare=prepare)
