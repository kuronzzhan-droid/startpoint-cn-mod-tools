"""Read and verify the integrated server inputs used by character awakening."""
from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from .character_mana import _integer
from .drafts import DraftError

COST_FILE = "mana_node_awake.json"
LINK_FILE = "character_awake_extension.json"
MISSION_FILE = "mission_char_awake"
UNLOCK_ASSETS = (f"{MISSION_FILE}_cnmod.json", f"{MISSION_FILE}_reward_cnmod.json")
MANA_ROUTE = "out/routes/api/character/mana.js"


class AwakeServerRequest(DraftError):
    """A blocking difference the author must hand to the service lane."""

    def __init__(self, location, reason, *targets):
        self.location = location
        self.reason = reason
        self.targets = targets
        super().__init__(f"{location}：{reason}（转 SR：{', '.join(targets)}）")

    def as_dict(self):
        return {"location": self.location, "reason": self.reason, "targets": list(self.targets)}


@dataclass(frozen=True)
class AwakeServer:
    costs: Mapping
    unlocks: tuple[tuple[str, str, int], ...]  # mission, stage, board-one level
    links: tuple[Mapping, ...]


def _json_object(root, filename):
    try:
        data = json.loads((root / filename).read_bytes())
    except (OSError, ValueError) as exc:
        raise DraftError(f"{filename}：缺少可读的整合服输入") from exc
    if not isinstance(data, dict):
        raise DraftError(f"{filename}：需要 JSON 对象")
    return data


def _disjoint(root, stem):
    base = _json_object(root, stem + ".json")
    extension = _json_object(root, stem + "_cnmod.json")
    if duplicates := base.keys() & extension.keys():
        raise DraftError(f"{stem}：基础层与 cnmod 重复 {sorted(duplicates)}")
    return base | extension


def read_awake_server(server_dir, character_id):
    """Read effective data from an integrated-server root or approved assets root."""
    root = Path(server_dir)
    if (root / "assets").is_dir():
        root /= "assets"
    cid = str(character_id)
    definitions = _disjoint(root, MISSION_FILE)
    rewards = _disjoint(root, MISSION_FILE + "_reward")
    unlocks = []
    for mission in sorted(definitions):
        if mission[:-1] != cid:
            continue
        for stage, reward in sorted(rewards.get(mission, {}).items()):
            if reward and len(reward[0]) >= 6 and list(map(str, reward[0][1:4])) == ["0", cid, "1"]:
                row = reward[0]
                label = f"{MISSION_FILE}_reward/{mission}/{stage}"
                _integer(row[0], label + "/c0", 1)
                _integer(stage, label + "/stage", 1)
                # Shipped awakening unlocks use integral progress and level.
                _integer(row[5], label + "/c5")
                unlocks.append((mission, stage, _integer(row[4], label + "/c4", 1)))
    extension = _json_object(root, LINK_FILE)
    links = extension.get(cid, {}).get("linked_mana_node_slots", ())
    return AwakeServer(_json_object(root, COST_FILE), tuple(unlocks), tuple(links))


def cost_values(row, location):
    """Convert the native ID/count/mana cells without silently dropping material."""
    if not isinstance(row, (tuple, list)) or len(row) != 3:
        raise DraftError(f"{location}：觉醒成本需要三列")
    ids = str(row[0]).split(",") if row[0] != "" else []
    amounts = str(row[1]).split(",") if row[1] != "" else []
    if len(ids) != len(amounts):
        raise DraftError(f"{location}：材料 ID 与数量列长度不同")
    items = {}
    for key, amount in zip(ids, amounts):
        item = str(_integer(key, location + "/材料 ID", 1))
        items[item] = _integer(amount, location + f"/材料 {item}", 1) + items.get(item, 0)
    return {"manaAmount": _integer(row[2], location + "/玛纳"), "items": items}


def linked_slots(server, cid):
    """The shipped extension advances a complete second board, all at level 1."""
    found = set()
    for link in server.links:
        if (not isinstance(link, Mapping) or type(link.get("ability_slot")) is not int
                or link["ability_slot"] not in (4, 5, 6) or link.get("board_index") != 2
                or link.get("awake_level") != 1 or link["ability_slot"] in found):
            raise AwakeServerRequest(f"{LINK_FILE}/{cid}", "需要原生二板整板同步的 4–6 槽、觉醒 1 级配置",
                                     LINK_FILE, MANA_ROUTE)
        found.add(link["ability_slot"])
    return found
