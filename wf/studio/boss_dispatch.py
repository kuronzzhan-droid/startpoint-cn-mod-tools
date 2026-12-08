"""One operation registry shared by HTTP, CLI and persisted boss draft replay."""
from __future__ import annotations

from copy import deepcopy
from importlib import import_module


STAGE_COMPILERS = {
    "stage_encounter": "wf.boss.stage_encounter",
    "stage_phases": "wf.boss.stage_phases",
    "stage_objects": "wf.boss.stage_objects",
    "stage_rewards": "wf.boss.stage_rewards",
    "stage_shop": "wf.boss.stage_shop",
    "stage_practice": "wf.boss.stage_practice",
    "stage_activity": "wf.boss.stage_activity",
}


def replay_stage(base, quest, requests, *, server_dir, reserved, segments=None, capture_base_inputs=False):
    from .drafts import validate
    from wf.boss.stage_draft import StageState, allocate_stage

    state = StageState(base, server_dir=server_dir, capture_base_inputs=capture_base_inputs)
    state.reserved_products = frozenset(reserved.get("products", ()))
    if not requests or requests[0]["operation"] != "create_stage":
        raise ValueError("create_stage must be the first operation in a stage draft")
    create, *operations = requests
    validate(create, "stageCreateRequest")
    if quest != "new" and "stage:" + create.get("questId", "") != quest:
        raise ValueError("stage draft identity mismatch")
    creating = quest == "new"
    if creating and "rewardId" in create:
        raise ValueError("rewardId is assigned by the stage allocator")
    ids, state.next_segments = allocate_stage(state, create.get("questId"), reserved,
                                              reward=create.get("rewardId"), segments=segments,
                                              creating=creating)
    create["questId"] = ids["quest"]
    if creating:
        create["rewardId"] = ids["reward"]

    checks = []
    for request in operations:
        apply_stage_operation(state, ids, request, checks)
    return state, "stage:" + ids["quest"], checks, ids


def apply_stage_operation(state, ids, request, checks):
    from .boss import BossRulesRejected
    from .drafts import validate
    from wf.boss.stage_draft import StageInputs

    validate(request, "stageOperationRequest")
    name = STAGE_COMPILERS[request["operation"]]
    try:
        module = import_module(name)
    except ModuleNotFoundError as exc:
        if exc.name != name:
            raise
        raise ValueError(f"{request['operation']} compiler is pending integration") from exc
    spec = deepcopy(request["spec"])
    operation = request["operation"]
    occupied = None
    if operation == "stage_shop" and (reader := getattr(state.base, "tables", None)) is not None:
        from functools import lru_cache

        read = lru_cache(maxsize=None)(state.effective_table)

        def occupied(logical, key):
            master = read(logical)
            return master is not None and bool(master.occupied(key))

    inputs = StageInputs(state.raw, state.readonly_table, state.server, tuple(checks), occupied,
                         getattr(state, "reserved_products", frozenset()))
    if operation in ("stage_practice", "stage_encounter", "stage_shop"):
        from wf.boss.stage_activity import RULE, latest_activity

        activity = latest_activity(checks)
        if activity is not None and operation == "stage_practice":
            from wf.rules.catalog import result

            failure = result(RULE, "问题", "当前 quest ID 已用于 Advent 单人活动", blocking=True,
                             logical=activity["logical"], path=activity["questPath"])
            raise BossRulesRejected("stage domain rules rejected the candidate", [*checks, failure], ids)
    else:
        activity = None
    if operation == "stage_objects":
        from wf.boss.stage_encounter import latest_encounter, latest_phase_positions, linked_references

        encounter = latest_encounter(checks)
        if encounter is not None:
            try:
                refs, pending = linked_references(inputs, ids, encounter, latest_phase_positions(checks))
                positions = spec.get("positions")
                if pending and isinstance(positions, list) and any(
                        isinstance(edit, dict) and edit.get("action") == "delete" for edit in positions):
                    raise ValueError("cannot delete a linked position with unresolved action references: "
                                     + "; ".join(pending))
            except ValueError as exc:
                from wf.rules.catalog import result

                failure = result("boss.stage-objects-links", "问题", str(exc), blocking=True,
                                 logical=ids["terrain"], path=["references"])
                raise BossRulesRejected("stage domain rules rejected the candidate", [*checks, failure], ids) from exc
            if isinstance(spec.get("references", []), list):
                spec["references"] = [*refs, *spec.get("references", [])]
            spec["cooperative"] = encounter["cooperative"]
        delta = module.compile_stage(inputs, ids.copy(), spec)
    else:
        delta = module.compile_stage(inputs, ids.copy(), spec)
    _merge_stage_operation(state, ids, delta, checks)
    if operation == "stage_encounter":
        from wf.boss import stage_practice

        practice = stage_practice.latest_practice(checks)
        if practice is not None:
            updated = StageInputs(state.raw, state.readonly_table, state.server, tuple(checks))
            delta = stage_practice.compile_stage(updated, ids, practice["spec"])
            _merge_stage_operation(state, ids, delta, checks)

    if activity is not None:
        apply_stage_operation(state, ids, {
            "operation": "stage_activity", "expectedRevision": request["expectedRevision"],
            "spec": {key: activity[key] for key in ("eventId", "sourceTier")},
        }, checks)


def _merge_stage_operation(state, ids, delta, checks):
    from .boss import BossRulesRejected
    from wf.boss.stage_draft import merge_delta

    merge_delta(state, ids, delta)
    checks.extend(delta.checks)
    if any(check["blocking"] for check in delta.checks):
        raise BossRulesRejected("stage domain rules rejected the candidate", checks, ids)


def apply_operation(state, quest, request, *, reserved):
    operation = request["operation"]
    if operation.startswith("terrain_"):
        from wf.boss.terrain_edit import apply_terrain
        return apply_terrain(state, quest, request)
    if operation.startswith("shop_") or operation.startswith("weapon_"):
        from wf.boss.shop_weapon import apply_shop_weapon
        return apply_shop_weapon(state, quest, request, reserved=reserved)
    if operation.startswith("behavior_"):
        from wf.boss.behavior import apply_behavior
        return apply_behavior(state, quest, request)
    raise ValueError(f"unsupported boss operation: {operation}")


def draft_weapons(state, requests):
    from wf.boss.reader import BossReader
    from wf.boss.shop_model import equipment
    reader = BossReader(state)
    identities = dict.fromkeys(req["weapon"]["id"] for req in requests
                               if req["operation"] == "weapon_clone")
    return [equipment(reader, identity) for identity in identities]


def inspect_section(state, document, section, requests=()):
    if section == "timeline-summary":
        from .boss_timeline import timeline_summary
        from .source import StudioSource
        return timeline_summary(StudioSource(state), document)
    if section == "terrain":
        return document["terrain"]
    if section == "shops":
        return document["shops"]
    if section == "weapons":
        associated = {weapon["id"]: weapon for shop in document["shops"] for weapon in shop["weapons"]}
        associated.update({weapon["id"]: weapon for weapon in draft_weapons(state, requests)})
        return list(associated.values())
    if section in {"behavior", "timeline"}:
        from wf.boss.behavior import read_behavior
        behavior = read_behavior(state, document)
        return behavior if section == "behavior" else behavior["timeline"]
    raise ValueError(f"unknown boss section: {section}")
