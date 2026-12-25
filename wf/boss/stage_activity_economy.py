"""Bind an Advent stage to the existing shop and applicable continue cost."""
from . import schema as s
from .scene_server import CONTINUE_COST
from .scene_server_projection import EMPTY, advent_shop_mapping, number
from .scene_types import CAS, CONTINUE_PREFIX, SHOP, parse_continue_cost
from .stage_draft import ServerEdit, TableEdit, server_key_sha256
from .stage_rewards import require_reward_item


SHOP_MIRROR = "assets/event_item_shop.json"
SHOP_MAP = "assets/event_item_shop_id_map.json"
CONTINUE_MIRROR = f"assets/{CONTINUE_COST}"


def shop_binding(inputs, event):
    """S06 readback: the native rows, event catalog and purchase index agree on ownership."""
    mapping = advent_shop_mapping(event)
    client = {path[0] for path, row in s.rows_at(inputs.table(SHOP), ())
              if len(path) == 1 and row[:2] == ["0", event]}
    catalogs = inputs.server(SHOP_MIRROR)
    index = inputs.server(SHOP_MAP)
    catalog = catalogs.get("0", {}).get(event, {})
    if not isinstance(catalog, dict) or not isinstance(index, dict):
        raise ValueError(f"活动商店镜像结构无效：{event}")
    indexed = {pid for pid, target in index.items() if target == mapping}
    mismatched = (client ^ set(catalog)) | (client ^ indexed)
    if mismatched:
        raise ValueError(f"活动商品缺少同号目录或服务端映射：{event}/" + ", ".join(sorted(mismatched)))
    return {**mapping, "productIds": sorted(client, key=int)}


def continue_edits(inputs, quest, source, maximum, *, attached):
    strings, document = inputs.table(CAS), inputs.server(CONTINUE_MIRROR, required=False)
    source_key, key = CONTINUE_PREFIX + source, CONTINUE_PREFIX + quest
    source_text, before = strings.get(source_key), strings.get(key)
    if not attached and (before is not None or quest in document):
        raise ValueError(f"续战消耗 quest ID 碰撞：{quest}")
    cost = None
    if source_text is not None or source in document:
        if source_text is None or source not in document:
            raise ValueError(f"续战消耗缺少客户端或服务端镜像：{source}")
        cost = parse_continue_cost(source_text, source_key)
        if cost != document[source] or maximum == 0:
            raise ValueError(f"续战消耗镜像或最大续战次数不一致：{source}")
        require_reward_item(inputs, 0, cost["item_id"])
    tables = (TableEdit(CAS, (key,), before, source_text),) if before != source_text else ()
    servers = ()
    if cost != document.get(quest):
        servers = (ServerEdit(CONTINUE_MIRROR, quest, server_key_sha256(document, quest),
                              cost, delete=cost is None),)
    return tables, servers, cost


def max_continue(row):
    return None if row[125] in EMPTY else number(row[125])
