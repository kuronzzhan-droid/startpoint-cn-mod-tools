"""Linked character identity checks, including draft-only keys and assets."""
from pathlib import Path

from wf.deliver.changeset import ROOTS, relative_path
from .clone_tables import T
from .drafts import DraftError
from .id_catalog import collect_server, collect_tables, load_json, table
from .id_drafts import collect_drafts, draft_files
from .ids import canonical, collect_occupancy, check_id

_LINKED_TABLES = {"ability": T.ABILITY, "leader_ability": T.LEADER, "action_skill": T.ACTION}


def _ability_keys(cid):
    return [f"{cid}{slot}" for slot in range(1, 7)]


def _linked_keys(cid, skill_key):
    keys = [(T.LEADER, cid), *((T.ABILITY, key) for key in _ability_keys(cid))]
    if skill_key is not None:
        keys.append((T.ACTION, skill_key))
    return keys


def _change_assets(change):
    for item in (*change.get("files", []), *change.get("pending", [])):
        logical = item.get("logical", "")
        if logical.startswith(("character/", "battle/")):
            yield logical


def _draft_keys(draft):
    keys, paths = set(), set()
    if "characterCreate" in draft:
        keys.update(_linked_keys(draft["characterId"], draft["code"]))
        paths.update(draft["characterCreate"]["assetPaths"])
    for change in draft.get("changes", []):
        params = change.get("params", {})
        for logical, owned in params.get("ownedRows", {}).items():
            keys.update((logical, key) for key in owned)
        for req in params.get("requests", []):
            for op in req.get("operations", []):
                logical = _LINKED_TABLES.get(op.get("table"))
                if logical and op.get("op") == "attach_key":
                    keys.add((logical, op["key"]))
        paths.update(item["logical"] for item in change.get("files", []))
        paths.update(_change_assets(change))
    return keys, paths


def draft_keys(store):
    keys, paths = set(), set()
    for path in draft_files(store.root):
        owned_keys, owned_paths = _draft_keys(load_json(path))
        keys.update(owned_keys)
        paths.update(owned_paths)
    return keys, paths


def character_string_ids(draft):
    # Follow the character kit's leader and six slot text keys.
    code = draft["code"]
    keys = {code, *(f"{code}_{slot}" for slot in range(1, 7))}
    keys.update(draft["characterCreate"]["stringIds"])
    keys.update(draft.get("reservations", {}).get("string_id", ()))
    for change in draft["changes"]:
        keys.update(change.get("params", {}).get("reservations", {}).get("string_id", ()))
    return sorted(canonical("string_id", key) for key in keys)


def character_claims(draft):
    from wf.tools.character.character_requirements import char_asset_requirements
    from .voice import FIXED_LINES

    cid, code = draft["characterId"], draft["code"]
    prefix = f"character/{code}/"
    paths = {item.logical_path for item in char_asset_requirements(code)}
    paths.update(f"{prefix}voice/{line}.mp3" for line in (*FIXED_LINES, "home/home_0", "home/home_1"))
    paths.update(draft["characterCreate"]["assetPaths"])
    for change in draft["changes"]:
        paths.update(_change_assets(change))
    for path in paths:
        relative_path(path)
        if path.endswith(("\n", "\r")):
            raise DraftError(f"角色私有路径无效：{path!r}")
        if path.startswith("character/") and not path.startswith(prefix):
            raise DraftError(f"角色私有路径必须使用 {prefix}：{path}")
    node_start = int(cid) * 2000
    return {"characterId": cid, "code": code, "skillKey": code, "abilityKeys": _ability_keys(cid),
            "leaderAbilityKey": cid, "stringIds": character_string_ids(draft),
            "assetPaths": sorted(paths), "manaSegment": {"start": str(node_start), "end": str(node_start + 999)}}


def _server_characters(server_dir):
    if server_dir is None:
        return
    root = Path(server_dir).resolve()
    for parent in (root / "assets", root):
        for name in ("character.json", "character_rank_p5b.json"):
            path = parent / "cdndata" / name
            if path.is_file():
                if not path.resolve().is_relative_to(root):
                    raise DraftError(f"服务端角色来源越界：{path}")
                yield str(path), load_json(path)


def _row_conflicts(rows, claims, location):
    cid, code = claims["characterId"], claims["code"]
    slots = set(claims["abilityKeys"])
    if not isinstance(rows, dict):
        raise DraftError(f"角色来源必须是对象：{location}")
    for owner, values in rows.items():
        if not isinstance(values, list):
            continue
        for row in values:
            if not isinstance(row, list) or not row:
                continue
            if row[0] == code:
                yield f"角色 code/{code} 已占用：{location}/{owner}"
            # CharacterValues links the skill at c8, leader at c17 and slots at c19–24.
            if len(row) > 8 and row[8] == claims["skillKey"]:
                yield f"技能键 {row[8]} 已被角色引用：{location}/{owner}"
            if len(row) > 17 and str(row[17]) == cid:
                yield f"队长技键 {cid} 已被角色引用：{location}/{owner}"
            for key in slots.intersection(map(str, row[19:25])):
                yield f"能力键 {key} 已被角色引用：{location}/{owner}"


def character_collisions(source, store, claims, *, server_dir=None, exclude=None):
    """Check the current view, optional mirrors and other drafts for private claims."""
    from .deliver_media import read_root

    cid, code = claims["characterId"], claims["code"]
    wanted = {"character": {cid}, "mana_node": {cid}, "action_skill": {claims["skillKey"]},
              "string_id": set(claims["stringIds"])}
    paths = set(claims["assetPaths"])
    prefix = f"character/{code}/"
    linked = _linked_keys(cid, claims["skillKey"])
    reasons, known_strings = [], set()

    def add(kind, identity, owner, origin, location):
        if kind == "string_id" and origin != "draft":
            known_strings.add(identity)
        if identity in wanted.get(kind, ()):
            reasons.append(f"{kind}/{identity} 已占用：{origin} {location} ({owner})")

    collect_tables(source, add)
    collect_server(server_dir, add)
    collect_drafts(store.root, add, known_strings=known_strings, source=source, exclude=exclude)
    reasons.extend(_row_conflicts(source.table("character"), claims, "view " + T.CHAR))
    for location, rows in _server_characters(server_dir):
        reasons.extend(_row_conflicts(rows, claims, "server " + location))

    for logical, key in linked:
        if logical != T.ACTION and key in source.table(logical):
            reasons.append(f"{logical}/{key} 已占用：view")
    for logical in (T.CHAR_IMAGE, T.FULL_SHOT_ATTR, T.SKILL_PREVIEW):
        if cid in table(source, logical):
            reasons.append(f"{logical}/{cid} 已占用：view")
    for key in source.table(T.TRIMMED):
        if key.startswith(prefix):
            reasons.append(f"{T.TRIMMED}/{key} 已占用：view")
    for path in sorted(paths):
        if any(read_root(source, root, path) is not None for root in ROOTS):
            reasons.append(f"资源路径 {path} 已占用：view")

    for filename in draft_files(store.root, exclude=exclude):
        draft = load_json(filename)
        if draft.get("subjectKind", "character") == "character" and draft.get("code") == code:
            reasons.append(f"角色 code/{code} 已占用：draft {filename}")
        keys, owned_paths = _draft_keys(draft)
        for logical, key in linked:
            if (logical, key) in keys:
                reasons.append(f"{logical}/{key} 已占用：draft {filename}")
        for path in sorted(owned_paths):
            if path in paths or path.startswith(prefix):
                reasons.append(f"资源路径 {path} 已占用：draft {filename}")
    return sorted(set(reasons))


def linked_check(ops, cid, *, code=None, server_dir=None, occupancy=None, reserved=None):
    canonical("character", cid)
    canonical("mana_node", cid)
    occupancy = occupancy if occupancy is not None else collect_occupancy(ops.source, ops.store.root, server_dir)
    keys, _ = reserved if reserved is not None else draft_keys(ops.store)
    reasons = []
    for kind in ("character", "mana_node"):
        if not check_id(ops.source, kind, cid, occupancy=occupancy)["available"]:
            reasons.append(f"{kind}/{cid} 已占用")
    if ops.store.directory(cid).exists():
        reasons.append("目标草稿目录已存在")
    wanted = _linked_keys(cid, code)
    if code:
        if not check_id(ops.source, "action_skill", code, occupancy=occupancy)["available"]:
            reasons.append(f"action_skill/{code} 已占用")
    for logical, key in wanted:
        if (logical, key) in keys or key in ops.source.table(logical):
            label = {T.ABILITY: "能力键", T.LEADER: "队长技键", T.ACTION: "技能键"}[logical]
            reasons.append(f"{label}已占用或被草稿预留：{logical}/{key}")
    return {"id": cid, "available": not reasons, "reasons": reasons, "serverChecked": server_dir is not None}


def next_linked(ops, near=None, *, donor, server_dir=None):
    cid = canonical("mana_node", near or "199000")
    occupancy = collect_occupancy(ops.source, ops.store.root, server_dir)
    reserved = draft_keys(ops.store)
    while True:
        result = linked_check(ops, cid, code=f"variant_{donor}_{cid}", server_dir=server_dir,
                              occupancy=occupancy, reserved=reserved)
        if result["available"]:
            return result
        cid = canonical("mana_node", str(int(cid) + 1))
