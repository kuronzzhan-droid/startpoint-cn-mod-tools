"""Prepare single-stage native goods whose economics the purchase resolver can mirror."""
from . import schema as s
from .scene_server_projection import number, product
from .scene_types import parse_jst_datetime
from .shop_edit import image_reference, item_reference, server_product
from .shop_model import costs
from .stage_rewards import require_reward_item


def positive_id(value):
    if not isinstance(value, str) or not value.isascii() or not value.isdecimal():
        raise ValueError("商品、分类及道具 ID 须为正整数字符串")
    if number(value) <= 0 or str(int(value)) != value:
        raise ValueError("ID 须为无前导零的正整数字符串")
    return value


def _quantity(value, label):
    if not value.isascii() or not value.isdecimal() or number(value) <= 0:
        raise ValueError(f"{label}须为正整数")
    return int(value)


def native_product(text, label, *, width):
    parsed = s.parse_rows(text) if isinstance(text, str) else []
    if len(parsed) != 1 or len(parsed[0]) < width:
        raise ValueError(f"{label} 需要至少 {width} 列的原生单行 CSV")
    return parsed[0]


def project_product(inputs, row, category, *, advent):
    """Check the entire authored row, including inherited references and all grant slots."""
    offset = int(advent)
    matching_category = row[:3] == ["0", category, "0"] if advent else row[0] == category
    if not matching_category:
        raise ValueError("商品行与当前活动或领主币分类不一致")
    if row[8 + offset] != "1":
        raise ValueError("当前目录/购买镜像仅支持单阶段商品")
    positive_id(row[7 + offset])
    if any(s.present(row[c + offset]) for c in (3, 14, 16)):
        raise ValueError("当前镜像未支持活动商品的特殊价格或定价日程")
    if advent and row[50] != "false":
        raise ValueError("当前购买镜像未支持装备仅持有一件的商品限制")
    start = parse_jst_datetime(row[25 + offset], "availableFrom")
    end = parse_jst_datetime(row[26 + offset], "availableUntil", allow_none=True)
    if end is not None and end <= start:
        raise ValueError("商品开放区间为空或倒置")
    stock = _quantity(row[28 + offset], "库存限购")
    limit_columns = (30, 31) if advent else (29, 30, 31)
    if any(s.present(row[c]) and _quantity(row[c], "频次或周期限购") < stock for c in limit_columns):
        raise ValueError("频次或周期限购低于总库存，当前服务端仅按总库存扣减")
    image_reference(inputs, row[12 + offset], atlases=True)

    price = costs(row, 17 + offset)
    currencies = {positive_id(cost["itemId"]) for cost in price}
    if not price or len(currencies) != len(price):
        raise ValueError("商品需要至少一个币种且币种不能重复")
    for cost in price:
        currency = int(cost["itemId"])
        _quantity(cost["amount"], "单价")
        require_reward_item(inputs, 0, currency)
        item_reference(inputs, currency, require_thumbnail=True)

    grants = 0
    for slot in range(32, 50, 3):
        kind, identity, amount = row[slot:slot + 3]
        if not s.present(kind):
            if s.present(identity) or s.present(amount):
                raise ValueError("空商品奖励槽带有 ID 或数量")
            continue
        if kind not in {"0", "1", "2", "3", "4"}:
            raise ValueError("商品奖励类型未获当前购买镜像支持")
        count = _quantity(amount, "商品奖励数量")
        if kind in {"0", "3", "4"}:
            grant_id = int(positive_id(identity))
            require_reward_item(inputs, {"0": 0, "3": 2, "4": 1}[kind], grant_id)
            if kind == "0":
                item_reference(inputs, grant_id, require_thumbnail=True)
            elif kind == "4":
                weapon = native_product(inputs.table(s.EQUIPMENT)[identity], f"equipment/{identity}", width=7)
                image_reference(inputs, weapon[6], atlases=True)
            elif count != 1:
                raise ValueError("角色奖励每次购买只发一个")
        elif s.present(identity):
            raise ValueError("经验和玛娜奖励不使用对象 ID")
        grants += 1
    if not grants:
        raise ValueError("商品需要至少一项奖励")
    return (product(row, category) if advent else server_product(row)), currencies
