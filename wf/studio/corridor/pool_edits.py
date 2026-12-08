"""Edits to the C01 pool policy and tier overlay for an attested target."""
from .catalog import Master
from .pool_rules import POLICY_FIELDS
from .runner.inputs import InputError
from .source_map import check_workspace_target, field_matrix


def edit_policy(batch, target, cmd):
    from .commands import _clean_policy, _ids, _policy_patch, _text

    kind = cmd.get("kind")
    if not isinstance(kind, str) or kind not in POLICY_FIELDS:
        raise InputError("INVALID_POOL_KIND", "/kind")
    table = POLICY_FIELDS[kind]
    values = check_workspace_target(batch.ws, target)
    patch = {k: v for k, v in cmd.items() if k not in {"op", "kind", "ids", "tier", "reason"}}
    if set(patch) - set(table) or not patch and "tier" not in cmd:
        raise InputError("INVALID_POOL_POLICY_PATCH", "/policy")
    fields = {row["id"]: row for row in field_matrix(target)}

    def require(field, path):
        if fields[field]["status"] != "verified":
            raise InputError("POOL_FIELD_UNVERIFIED", path)

    master = Master(None, None, values.get("tier_table"), values.get("soul_catalog"))
    if kind == "souls":
        catalog = {str(row["ability_soul_id"]): row for row in master.soul_list()}
    else:
        rows = master.characters() if kind == "characters" else master.weapons()
        catalog = {str(row["id"]): row for row in rows}
        if kind == "characters":
            bosses = values.get("pool_overlay", {}).get("boss_playable", {}).get("characters", [])
            catalog.update({str(row["id"]): row for row in bosses})

    ids = _ids(cmd)
    for id_ in ids:
        if id_ not in catalog:
            raise InputError("POOL_ID_UNAVAILABLE", f"/policy/{kind}/{id_}")
    if kind == "characters" and patch.get("enabled") is True:
        # v3f exclusions run before the v3g policy. Restore the source row
        # explicitly when enabling a character removed by a v3f null override.
        by_char = values.get("pool_overlay", {}).get("tier_overrides", {}).get("characters", {})
        for id_ in ids:
            if id_ in by_char and by_char[id_].get("tier") is None:
                require("pools.tier_overlay#/tier_overrides/characters", f"/tier/{id_}")
                del by_char[id_]
    if patch:
        for key in patch:
            require(f"pools.{kind[:-1]}_policy#/policy/{kind}/*/{key}", f"/policy/{kind}/{key}")
        policy = values["pool_policy"]["policy"].setdefault(kind, {})
        for id_ in ids:
            _policy_patch(policy.setdefault(id_, {}), patch, set(table))
            _clean_policy(policy, id_)
    if "tier" in cmd:
        if kind != "characters":
            raise InputError("INVALID_POOL_POLICY_PATCH", "/tier")
        require("pools.tier_overlay#/tier_overrides/characters", "/tier")
        eligible = {str(row["id"]) for row in master.characters()}
        tier = cmd["tier"]
        if tier != "source" and (type(tier) is not int or not 1 <= tier <= 4):
            raise InputError("INVALID_POOL_TIER", "/tier")
        by_char = values["pool_overlay"].setdefault("tier_overrides", {}).setdefault("characters", {})
        for id_ in ids:
            if id_ not in eligible:
                raise InputError("POOL_TIER_ID_UNAVAILABLE", f"/tier/{id_}")
            # A legacy null override still disables the entry regardless of v3g.
            old = by_char.get(id_)
            if old is not None and old.get("tier") is None:
                raise InputError("POOL_DISABLED_BY_OVERLAY", f"/tier/{id_}")
            source = catalog[id_]
            if tier in ("source", source["tier"]):
                by_char.pop(id_, None)
            else:
                by_char[id_] = {"tier": tier, "element": source["element"], "from_tier": source["tier"],
                               "name": source.get("name") or id_,
                               "reason": _text(cmd.get("reason") or f"编辑台 r{batch.next_revision}：档位调整", "理由", False)}
    return {kind: ids}
