"""Complete server baselines and byte-preserving character-key merge plans."""
import json
from pathlib import Path

import wf_character_pack as pack
from wf.boss.edit_state import merge_keys
from .clone_tables import server_entries
from .drafts import DraftError, sha256
from .id_catalog import server_ids

SERVER_FILES = ("character.json", "cdndata/character.json", "cdndata/character_text.json", "mana_node.json", "mana_board.json")
# Match the shallow overlays in content-master.js and assets.js, in load order.
SERVER_OVERRIDES = {
    "character.json": ("character_rank_p5b.json",),
    "cdndata/character.json": ("cdndata/character_rank_p5b.json",),
    "cdndata/character_text.json": ("cdndata/character_text_rank_p5b.json",),
    "mana_node.json": ("mana_node_cnmod.json", "mana_node_rank_p5b.json"),
    "mana_board.json": ("mana_board_cnmod.json",),
}


def server_root(server_dir):
    root = Path(server_dir)
    if not root.is_dir():
        raise DraftError(f"Server input directory does not exist: {root}")
    root = root / "assets" if (root / "assets").is_dir() else root
    missing = [name for name in SERVER_FILES if not (root / name).is_file()]
    if missing:
        raise DraftError("Required server mirrors are missing: " + ", ".join(missing))
    return root


def server_material_ids(server_dir):
    """Read the server material catalog with the same union as content-master.js."""
    root = Path(server_dir)
    root = root / "assets" if (root / "assets").is_dir() else root
    ids = set()
    for name in ("item_ids.json", "item_ids_rank_p5b.json"):
        path = root / name
        if name == "item_ids_rank_p5b.json" and not path.exists():
            continue
        try:
            values = json.loads(path.read_bytes())
        except (OSError, ValueError) as exc:
            raise DraftError(f"无法读取服务端材料目录：{name}") from exc
        if not isinstance(values, list) or any(
            type(value) not in (int, str) or not str(value).isascii()
            or not str(value).isdigit() or str(value).startswith("0") for value in values
        ):
            raise DraftError(f"服务端材料目录需要原生数字 ID 数组：{name}")
        ids.update(map(str, values))
    return ids


def _ensure_free(raw, name, cid):
    entries = pack.load_server_json_mirror(raw, name)
    if cid in entries:
        raise DraftError(f"服务端目标角色已占用：{name}/{cid}")
    if name.startswith("mana_node"):
        for segment, owner in server_ids("mana_node", name, entries):
            if segment == cid:
                raise DraftError(f"服务端玛纳号段已占用：{name}/{cid}，所属角色 {owner}")


def server_files(client, cid, server_dir):
    root = server_root(server_dir)
    cid = str(cid)
    servers, before = {}, {}
    for name, additions in server_entries(client, cid).items():
        path = root / name
        raw = path.read_bytes()
        _ensure_free(raw, name, cid)
        for override in SERVER_OVERRIDES[name]:
            override_path = root / override
            if override_path.is_file():
                _ensure_free(override_path.read_bytes(), override, cid)
        target = ("assets/" if root != Path(server_dir) else "") + name
        servers[target] = merge_keys(raw, additions)
        before[target] = sha256(raw)
    return servers, before


def server_plan(client, cid, server_dir):
    cid = str(cid)
    if server_dir is None:
        return [{"target": name, "addedKeys": [cid], "baselineVerified": False} for name in SERVER_FILES]
    servers, before = server_files(client, cid, server_dir)
    return [{"target": target, "addedKeys": [cid], "baselineVerified": True,
             "beforeSha256": before[target], "sha256": sha256(raw), "size": len(raw)}
            for target, raw in servers.items()]
