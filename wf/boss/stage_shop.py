"""Apply a shop batch to the native table, catalog and purchase resolver together."""
from collections import Counter
from copy import deepcopy

from wf.rules.catalog import result
from wf.view.base149 import join

from . import schema as s
from .scene_server_projection import advent_shop_mapping
from .scene_types import SHOP as EVENT_SHOP
from .shop_edit import image_reference
from .shop_model import SERVER_MAP, SERVER_SHOP
from .stage_activity import latest_activity
from .stage_activity_economy import SHOP_MAP, SHOP_MIRROR, shop_binding
from .stage_draft import ServerEdit, StageDelta, TableEdit, server_key_sha256
from .stage_rewards import MIRRORS, QUESTS
from .stage_shop_product import native_product, positive_id, project_product

RULE = "boss.stage-shop"
FLAT_SHOPS = ("treasure_shop", "general_shop", "star_grain_shop", "equipment_enhancement_shop")
EXTENSION = "assets/event_item_shop_rank_p5b.json"
EXTENSION_MAP = "assets/event_item_shop_id_map_rank_p5b.json"


def _boss_category(inputs, ids, spec, category):
    path = tuple(map(positive_id, spec.get("questPath", ())))
    logical = QUESTS["boss_battle"]
    quest = s.get_leaf(inputs.table(logical), path)
    row = native_product(quest, logical, width=110)
    if (len(path) != 3 or row[0] != ids["quest"] or row[109] != ids["fieldData"]
            or ids["quest"] not in inputs.server(MIRRORS["boss_battle"])):
        raise ValueError("领主币商店需要本草稿已挂载的同号领主战入口")
    node_path = path[:2]
    node = s.get_leaf(inputs.table(s.NODE), node_path)
    node_row = native_product(node, s.NODE, width=11)
    categories = inputs.table(s.SHOP_CATEGORY)
    if "categoryRow" not in spec:
        native_product(categories.get(category), s.SHOP_CATEGORY, width=13)
        if node_row[6] != category:
            raise ValueError("领主币分类未挂在当前关卡节点")
        return []
    if (category in categories or category in inputs.server(SERVER_SHOP)
            or int(category) in inputs.server(SERVER_MAP).values()
            or (inputs.occupied and inputs.occupied(s.SHOP_CATEGORY, category))):
        raise ValueError(f"领主币分类 ID 已占用：{category}")
    if s.present(node_row[6]):
        raise ValueError("当前节点已有领主币分类")
    leaf = spec["categoryRow"]
    category_row = native_product(leaf, s.SHOP_CATEGORY, width=13)
    if (category_row[3:8] != ["2", *path, ids["quest"]] or category_row[12] != "false"
            or s.present(category_row[11])):
        raise ValueError("新领主币分类须使用当前关卡的原生可见性引用")
    for icon in category_row[9:11]:
        image_reference(inputs, icon)
    node_row[6] = category
    return [TableEdit(s.SHOP_CATEGORY, (category,), None, leaf),
            TableEdit(s.NODE, node_path, node, join(node_row))]


def _client_catalog(table, category, *, advent):
    return {path[0]: row for path, row in s.rows_at(table, ())
            if len(path) == 1 and (row[:2] == ["0", category] if advent else row[0] == category)}


def _occupied_products(inputs):
    occupied = set(inputs.table(EVENT_SHOP)) | set(inputs.table(s.SHOP))
    for target in (SHOP_MAP, SERVER_MAP, EXTENSION_MAP):
        occupied.update(inputs.server(target, required=False))
    for target in (SHOP_MIRROR, EXTENSION):
        for event_type in inputs.server(target, required=False).values():
            for catalog in event_type.values():
                occupied.update(catalog)
    for catalog in inputs.server(SERVER_SHOP, required=False).values():
        occupied.update(catalog)
    for name in FLAT_SHOPS:
        occupied.update(inputs.server(f"assets/{name}.json", required=False))
    for check in inputs.checks:
        if check["rule"] == RULE and not check["blocking"]:
            occupied.update(check.get("addedProductIds", ()))
    return occupied | set(inputs.reserved_products)


def added_product_ids(spec):
    products = spec.get("products")
    if not isinstance(products, list):
        return ()
    return tuple(entry["productId"] for entry in products
                 if isinstance(entry, dict) and entry.get("action") == "add"
                 and isinstance(entry.get("productId"), str))


def latest_shop(checks):
    return next((check["shop"] for check in reversed(checks)
                 if check["rule"] == RULE and "shop" in check and not check["blocking"]), None)


def _compile(inputs, ids, spec):
    kind = spec["kind"]
    advent = kind == "advent"
    if kind not in ("advent", "boss_battle"):
        raise ValueError("副本商品仅支持 Advent 和领主币入口")
    allowed = {"kind", "products"} if advent else {"kind", "products", "categoryId", "questPath", "categoryRow"}
    if spec.keys() - allowed:
        raise ValueError("商店操作含未知字段")
    operations = spec["products"]
    if not isinstance(operations, list) or not operations:
        raise ValueError("products 必须包含至少一项商品操作")
    if advent:
        activity = latest_activity(inputs.checks)
        if activity is None or activity["questId"] != ids["quest"]:
            raise ValueError("先挂载已有 Advent 活动，再编辑其商品")
        category = positive_id(str(activity["shop"]["eventId"]))
        binding = shop_binding(inputs, category)
        outer_key, mapping = "0", advent_shop_mapping(category)
        logical, target, map_target = EVENT_SHOP, SHOP_MIRROR, SHOP_MAP
        tables = []
    else:
        if latest_activity(inputs.checks) is not None:
            raise ValueError("当前 Advent 草稿应使用活动商品入口")
        category = positive_id(spec["categoryId"])
        tables = _boss_category(inputs, ids, spec, category)
        outer_key, mapping = category, int(category)
        logical, target, map_target = s.SHOP, SERVER_SHOP, SERVER_MAP
        binding = {"categoryId": int(category)}

    table, document, index = inputs.table(logical), inputs.server(target), inputs.server(map_target)
    outer = deepcopy(document.get(outer_key, {}))
    catalog = outer.setdefault(category, {}) if advent else outer
    client = _client_catalog(table, category, advent=advent)
    original_ids = set(client)
    if original_ids != set(catalog) or original_ids != {pid for pid, owner in index.items() if owner == mapping}:
        raise ValueError("商品在客户端、服务端目录及购买索引中的归属不一致")

    occupied = _occupied_products(inputs)
    directories = (group for event_type in document.values() for group in event_type.values()) if advent else document.values()
    owners = Counter(pid for group in directories for pid in group)
    group_col = 8 if advent else 7
    servers, checked, added, edited, currencies = [], set(), [], [], set()
    for entry in operations:
        action, pid = entry["action"], positive_id(entry["productId"])
        if action not in ("add", "edit", "delete") or entry.keys() != (
                {"action", "productId"} if action == "delete" else {"action", "productId", "row"}):
            raise ValueError(f"商品 {pid} 操作格式无效")
        if pid in checked:
            raise ValueError(f"商品 ID 在同批次重复：{pid}")
        checked.add(pid)
        before, after = table.get(pid), entry.get("row")
        if action == "add":
            if (pid in occupied or (inputs.occupied and any(
                    inputs.occupied(name, pid) for name in (EVENT_SHOP, s.SHOP)))):
                raise ValueError(f"商品 ID 已占用：{pid}")
            added.append(pid)
        elif pid not in original_ids:
            raise ValueError(f"商品不属于当前分类：{pid}")
        elif owners[pid] != 1:
            raise ValueError(f"商品 ID 在多个服务端分类中重复：{pid}")
        if action == "delete":
            del catalog[pid], client[pid]
        else:
            row = native_product(after, f"商品 {pid}", width=51 if advent else 50)
            value, cost_ids = project_product(inputs, row, category, advent=advent)
            if action == "edit" and row[group_col] != client[pid][group_col]:
                raise ValueError(f"已有商品 {pid} 的购买组 ID 不可改写")
            old = catalog.get(pid, {})
            if not isinstance(old, dict) or old.keys() & {
                    "compatibilityPeriods", "userCost", "enhancementMaxLevel", "enhancementPurchaseMode"}:
                raise ValueError(f"商品 {pid} 含当前镜像无法同步的服务端购买条件")
            catalog[pid] = {**old, **value}
            client[pid] = row
            edited.append(pid)
            currencies.update(cost_ids)
        tables.append(TableEdit(logical, (pid,), before, after))
        if action != "edit":
            servers.append(ServerEdit(map_target, pid, server_key_sha256(index, pid), mapping,
                                      delete=action == "delete"))

    for pid in edited:
        group = int(client[pid][group_col])
        if any(other != pid and s.cell(row, group_col).isdigit() and int(row[group_col]) == group
               for other, row in client.items()):
            raise ValueError(f"商品 {pid} 的购买组 {group} 与其他商品共用")
    for pid in original_ids - set(client):
        removed = native_product(table[pid], f"商品 {pid}", width=group_col + 1)
        if any(s.cell(row, group_col) == removed[group_col] for row in client.values()):
            raise ValueError(f"商品 {pid} 仍与其余商品共用购买组，应整组处理")
    if outer != document.get(outer_key):
        servers.append(ServerEdit(target, outer_key, server_key_sha256(document, outer_key), outer))
    warning = None
    if not advent:
        warning = result(RULE, "问题", "领主币商品窗口写入双端，现行购买路由仅对活动商品执行时间拦截",
                         logical=logical, path=[category])
    return StageDelta(tables=tuple(tables), servers=tuple(servers), checks=(
        result(RULE, "满足", "商品及限购已同步客户端、目录和购买索引",
               logical=logical, path=[category], questId=ids["quest"],
               shop={**binding, "productIds": sorted(client, key=int)},
               currencyIds=sorted(currencies, key=int), addedProductIds=added),
        *((warning,) if warning is not None else ()),
    ))


def compile_stage(inputs, ids, spec):
    try:
        return _compile(inputs, ids, spec)
    except (ValueError, TypeError, KeyError, IndexError, AttributeError) as exc:
        logical = EVENT_SHOP if isinstance(spec, dict) and spec.get("kind") == "advent" else s.SHOP
        return StageDelta(checks=(result(RULE, "问题", str(exc), blocking=True, logical=logical, path=[]),))
