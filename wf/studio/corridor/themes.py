"""Read-only SR-005 projection over an explicitly selected content source."""
from __future__ import annotations

import re

ROLES = ("battle", "elite", "mini_boss", "act_boss", "final_boss")
COUNTERS = {1: 4, 4: 3, 3: 2, 2: 1, 5: 6, 6: 5}
ACTS = (1, 2, 3)
MODES = ("solo", "coop")
MANIFEST = re.compile(r"sha256:[0-9a-f]{64}")
NONCOMBAT = {"chest", "rest", "shop", "event"}


def _eligible(hosts, element):
    if element == 0:
        return all(_eligible(hosts, affinity) for affinity in COUNTERS)
    return all(
        any(row["element"] == COUNTERS[element] for row in hosts[role])
        and sum(COUNTERS.get(row["element"]) != element for row in hosts[role]) >= 2
        for role in ROLES
    )


def _host(row, source, evidence, issue, pointer, manifest_hash=None):
    quest, source_id, element = (row.get(key) for key in ("quest_id", "source_quest_id", "element"))
    matching = next(
        (variant for variant in (source, *source.get("variants", []))
         if quest is not None and str(variant.get("native_quest_id")) == str(quest)
         and (manifest_hash is None or variant.get("native_manifest_hash") == manifest_hash)),
        {},
    )
    manifest = matching.get("native_manifest_hash")
    bound = bool(
        matching and type(element) is int and element in (0, *COUNTERS)
        and element == matching.get("element", source.get("element"))
        and isinstance(manifest, str) and MANIFEST.fullmatch(manifest)
    )
    installed = evidence.get("installed_hosts")
    certificate = evidence.get("certified_hosts")
    resources = None if installed is None else bound and installed.get(str(quest)) == manifest
    certified = None if certificate is None else bound and str(certificate.get(str(quest))) == str(source_id)
    if not bound:
        issue("INVALID_HOST_BINDING", pointer)
    elif resources is False:
        issue("HOST_RESOURCE_MISSING", pointer)
    return {
        "quest_id": quest, "source_quest_id": source_id, "element": element,
        "name": source.get("name"), "source_ref": source.get("source_ref", row.get("source_ref")),
        "original_source_quest_id": source.get("original_source_quest_id"),
        "native_background": matching.get("native_background", source.get("native_background", row.get("native_background"))),
        "native_manifest_hash": manifest, "borrowed": row.get("borrowed", False),
        "binding_resolved": bound, "resources_verified": resources, "coop_certified": certified,
        "pointer": pointer,
    }


def project(inputs, *, run=None, element=0):
    """Return the declared pools, evidence and optional static route diagnostics."""
    issues = []

    def issue(code, pointer):
        issues.append({"code": code, "pointer": pointer})

    if run is not None:
        element = run.get("element", element)
    if type(element) is not int or element not in (0, *COUNTERS):
        raise ValueError("element must be 0 (all) or 1–6")
    sources = inputs["catalog"]["sources"]
    evidence = inputs.get("evidence", {})
    map_assets = evidence.get("map_assets")
    if map_assets is not None:
        map_assets = set(map_assets)
    themes = {}
    for index, theme in enumerate(inputs["themes"]["themes"]):
        pointer = f"/themes/themes/{index}"
        theme_id = theme["theme_id"]
        if theme_id in themes:
            issue("DUPLICATE_THEME", pointer)
            continue
        backgrounds = theme.get("map_bg", [])
        atlas = theme.get("landmark_atlas")
        asset_refs = [*backgrounds, *([atlas] if atlas else [])]
        assets_verified = None if map_assets is None else bool(backgrounds and atlas and set(asset_refs) <= map_assets)
        if theme.get("enabled") and assets_verified is False:
            issue("MAP_RESOURCE_MISSING", pointer)

        hosts = {}
        for role in ROLES:
            rows = theme.get("hosts", {}).get(role)
            path = f"{pointer}/hosts/{role}"
            if theme.get("enabled") and not rows:
                issue("MISSING_ROLE" if rows is None else "EMPTY_POOL", path)
            hosts[role] = [
                _host(row, sources.get(str(row.get("source_quest_id")), {}), evidence, issue, f"{path}/{i}")
                for i, row in enumerate(rows or [])
            ]
        usable = {role: [row for row in rows if row["binding_resolved"] and row["resources_verified"] is not False]
                  for role, rows in hosts.items()}
        resources_verified = None
        if assets_verified is not None and evidence.get("installed_hosts") is not None:
            resources_verified = assets_verified and all(
                row["resources_verified"] is True for rows in hosts.values() for row in rows
            )
        eligible = assets_verified is not False and _eligible(usable, element)
        solo = bool(theme.get("enabled") and eligible)
        coop = False
        if theme.get("enabled") and theme.get("coop_certified") is True:
            for rows in hosts.values():
                for row in rows:
                    if row["coop_certified"] is False:
                        issue("UNCERTIFIED_HOST", row["pointer"])
            coop = bool(solo and resources_verified and all(
                row["coop_certified"] is True for rows in hosts.values() for row in rows
            ))
        # R9 can stage a disabled mainline theme when all its sources exist.
        staged = all(str(row["source_quest_id"]) in sources for rows in hosts.values() for row in rows)

        themes[theme_id] = {
            "theme_id": theme_id, "name": theme.get("name"), "name_key": theme.get("name_key"),
            "act_slots": list(theme.get("act_slots", [])), "map_bg": list(backgrounds),
            "landmark_prefix": theme.get("landmark_prefix"), "landmark_atlas": atlas,
            "map_assets_verified": assets_verified, "hosts": hosts, "pointer": pointer,
            "solo": solo, "coop": coop, "coop_declared": theme.get("coop_certified") is True,
            "endless": eligible and (solo or staged), "resources_verified": resources_verified,
            "coop_reason": theme.get("coop_reason"),
        }

    endless = {"solo": [key for key, theme in themes.items() if theme["endless"]], "coop": []}
    mainline = {
        mode: {act: [key for key, theme in themes.items() if theme[mode] and act in theme["act_slots"]] for act in ACTS}
        for mode in MODES
    }
    result = {
        "themes": list(themes.values()), "mainline_pools": mainline, "endless_pool": endless,
        "issues": issues, "route": [], "bindings": {},
    }
    if run is not None:
        _run_projection(run, element, themes, mainline, endless, result, issue, sources, evidence)
    return result


def _run_projection(run, element, themes, mainline, endless, result, issue, sources, evidence):
    mode = run["mode"]
    selected = run["theme_ids"]
    is_endless = run.get("endless", False)
    previous = (run.get("previous_themes") or [None])[-1]
    seen = set()
    admitted = True
    for act, theme_id in enumerate(selected, 1):
        pointer = f"/run/theme_ids/{act - 1}"
        pool = endless[mode] if is_endless else mainline[mode].get(act, [])
        excluded = {previous} if is_endless else seen
        if not set(pool) - excluded:
            issue("EMPTY_POOL", pointer)
        if theme_id in excluded:
            issue("ENDLESS_THEME_REPEAT" if is_endless else "THEME_REPEAT", pointer)
        if theme_id not in pool or theme_id in excluded:
            admitted = False
        if theme_id not in pool:
            issue("THEME_UNAVAILABLE", pointer)
        seen.add(theme_id)
        previous = theme_id

    if "floors" not in run:
        return
    floors = run["floors"]
    if str(run.get("ascension")) == "10" and not is_endless and not _a10_pair(floors, len(selected)):
        issue("MISSING_FINAL_BOSS_BINDING", "/run/floors")
        admitted = False
    paths = {}
    for i, floor in enumerate(floors):
        reachable = {}
        for j, node in enumerate(floor):
            node_id = node["node_id"]
            parent = paths.get(node_id) if i else ()
            if parent is None:
                continue
            pointer = f"/run/floors/{i}/{j}"
            act, kind = node["act"], node["kind"]
            if not 1 <= act <= len(selected) or selected[act - 1] not in themes:
                issue("THEME_UNAVAILABLE", pointer)
                continue
            theme = themes[selected[act - 1]]
            binding = _node_bindings(node, theme, mode, element, pointer, issue, sources, evidence)
            if binding is not None:
                result["bindings"][str(node_id)] = binding
                if not binding:
                    continue
            if theme["map_assets_verified"] is True and (i < len(floors) - 1 or kind == "boss"):
                reachable[node_id] = (parent, node["next"])
        if i == len(floors) - 1 and reachable and admitted:
            node_id, (parent, _) = next(iter(reachable.items()))
            result["route"] = [*parent, node_id]
        paths = {}
        for node_id, (parent, edges) in reachable.items():
            for target in edges:
                paths.setdefault(target, (*parent, node_id))
    if not result["route"]:
        issue("NO_ROUTE", "/run/floors")


def _a10_pair(floors, final_act):
    if len(floors) < 2 or any(len(floor) != 1 for floor in floors[-2:]):
        return False
    first, second = floors[-2][0], floors[-1][0]
    return (
        final_act == 3
        and first["node_id"] != second["node_id"]
        and first["next"] == [second["node_id"]] and second["next"] == []
        and all(node["kind"] == "boss" and node["act"] == final_act and node.get("r9_boss_index") == i
                for i, node in enumerate((first, second), 1))
    )


def _node_bindings(node, theme, mode, element, pointer, issue, sources, evidence):
    kind = node["kind"]
    if kind in NONCOMBAT:
        return None
    # SR-005 freezes the boss pool from final_boss even in non-final acts.
    role = "final_boss" if kind == "boss" else kind
    if role not in ROLES:
        issue("UNKNOWN_NODE_KIND", pointer)
        return []

    def verified(row):
        return row["resources_verified"] is True and (mode == "solo" or row["coop_certified"] is True)

    role_hosts = theme["hosts"][role]
    if "difficulty_v6" in node or node.get("r9_boss_index") in (1, 2):
        plan = node.get("difficulty_v6") or {}
        source_id = plan.get("actual_source_quest_id")
        path = f"{pointer}/difficulty_v6"
        if plan.get("native_manifest_hash") and any(str(row["source_quest_id"]) == str(source_id) for row in role_hosts):
            source = sources.get(str(source_id), {})
            row = _host(
                {"source_quest_id": source_id, "quest_id": plan.get("native_quest_id"),
                 "element": plan.get("enemy_element", source.get("element"))},
                source, evidence, issue, path, manifest_hash=plan["native_manifest_hash"],
            )
            if verified(row):
                return [{**row, "binding_source": "provided_plan"}]
        code = "MISSING_FINAL_BOSS_BINDING" if node.get("r9_boss_index") in (1, 2) else "INVALID_HOST_BINDING"
        issue(code, path)
        return []

    pool = [
        row for row in role_hosts if row["binding_resolved"] and verified(row)
    ]
    if element:
        if node.get("favorable"):
            pool = [row for row in pool if row["element"] == COUNTERS[element]]
        else:
            pool = [row for row in pool if COUNTERS.get(row["element"]) != element]
    if not pool:
        issue("EMPTY_POOL", pointer)
    return [{**row, "binding_source": "static_candidate"} for row in pool]
