"""Compile one character gacha draft into matching client tables and server JSON.

The draft names an existing standard pool as ``donor`` (its permanent line-up is
copied) and an existing client row as ``template``. Featured characters are added
with exact per-draw rates. Client odds and the server pool come from the same
integer weights, then both outputs are decoded again and compared.
"""
from __future__ import annotations

import csv
from datetime import datetime
from fractions import Fraction
import html
import io
import json
import math
from pathlib import Path
import re
import zlib

from PIL import Image

import wf_assets
import wf_mod_tool as core
from wf.boss.edit_state import merge_keys

from .drafts import DraftError

GACHA = "master/gacha/gacha.orderedmap"
FEATURE = "master/gacha/gacha_feature_content.orderedmap"
RICH_TEXT = "master/rich_text/rich_text_html.orderedmap"
CHARACTER = "master/character/character.orderedmap"
CHARACTER_TEXT = "master/character/character_text.orderedmap"
TABLES = (GACHA, FEATURE, RICH_TEXT)
SERVER = "assets/gacha_cnmod.json"
# Same order as the server's Object.assign: later files win.
SERVER_LAYERS = ("assets/gacha.json", SERVER, "assets/gacha_rank_p5b.json", "assets/gacha_midautumn_2026.json")
BANNERS = {"list": ("dynamic/gacha_list_banner/{}.png", (510, 180)),
           "main": ("dynamic/gacha_banner/{}.png", (1440, 1789))}
BUCKETS = (("1", 5, 16), ("2", 4, 15), ("3", 3, 14))  # server bucket, rarity, client column
FLAGS = ("isRateUp", "isLimited", "isExchangeable", "trialReadingForced")
COLUMNS = 47
TIME = "%Y-%m-%d %H:%M:%S"
FIELDS = {"id", "code", "name", "start", "end", "listOrder", "donor", "template", "rates", "guarantee",
          "featured", "banners", "notes"}
MAX_WEIGHT = 1_000_000


def _fail(message):
    raise DraftError(f"卡池草稿：{message}")


def _rows(raw):
    table = core.read_orderedmap_raw_rows_from_bytes(raw)
    if len(set(table.keys)) != len(table.keys):
        _fail("表内有重复的键")
    return dict(zip(table.keys, table.rows))


def _pack(rows):
    return core.build_orderedmap_raw_rows(core.OrderedMap("[gacha]", list(rows), list(rows.values()), Path("[memory]")))


def _cells(raw):
    row, = csv.reader(io.StringIO(zlib.decompress(raw).decode("utf-8"), newline=""))
    return row


def _leaf(cells):
    out = io.StringIO(newline="")
    csv.writer(out, lineterminator="\n").writerow(cells)
    return zlib.compress(out.getvalue().encode("utf-8"))


def _append(raw, additions):
    before = _rows(raw)
    after = _pack({**before, **additions})
    decoded = _rows(after)
    if list(decoded) != [*before, *additions] or any(decoded[key] != value for key, value in before.items()):
        _fail("追加后原有行发生变化")
    return after


def _odds_path(code):
    return f"master/gacha_odds/{code}.orderedmap"


def _odds(raw, code):
    outer = _rows(raw)
    if list(outer) != [code]:
        _fail(f"{_odds_path(code)}：表内键应为 {code}")
    return [_cells(value) for value in _rows(outer[code]).values()]


def _permille(value, label, ranks):
    if not isinstance(value, dict) or set(value) != set(ranks):
        _fail(f"{label} 需要且只能包含星级 {'、'.join(ranks)}")
    if any(type(rate) is not int or rate < 0 for rate in value.values()) or sum(value.values()) != 1000:
        _fail(f"{label} 需要非负整数千分比，合计 1000")
    return value


def _date(value, label):
    try:
        return datetime.strptime(value, TIME)
    except (TypeError, ValueError):
        _fail(f"{label} 需要 YYYY-MM-DD HH:MM:SS")


def _validate(draft):
    if not isinstance(draft, dict):
        _fail("需要 JSON 对象")
    if set(draft) - FIELDS:
        _fail("未知字段 " + "、".join(sorted(set(draft) - FIELDS)))
    if missing := FIELDS - {"notes"} - set(draft):
        _fail("缺少字段 " + "、".join(sorted(missing)))
    for key in ("id", "donor", "template"):
        if not isinstance(draft[key], str) or not re.fullmatch(r"[1-9]\d{0,8}", draft[key]):
            _fail(f"{key} 需要数字字符串")
    if not isinstance(draft["code"], str) or not re.fullmatch(r"[a-z][a-z0-9_]{2,63}", draft["code"]):
        _fail("code 需要小写字母、数字和下划线")
    if not isinstance(draft["name"], str) or not draft["name"].strip() or re.search(r"[\x00-\x1f]", draft["name"]):
        _fail("name 不能为空或含控制字符")
    if type(draft["listOrder"]) is not int:
        _fail("listOrder 需要整数")
    if _date(draft["start"], "start") >= _date(draft["end"], "end"):
        _fail("end 必须晚于 start")
    _permille(draft["rates"], "rates", ("5", "4", "3"))
    _permille(draft["guarantee"], "guarantee", ("5", "4"))
    if not isinstance(draft["banners"], dict) or set(draft["banners"]) != set(BANNERS):
        _fail("banners 需要 list 和 main")
    notes = draft.get("notes", [])
    if not isinstance(notes, list) or not all(isinstance(line, str) for line in notes):
        _fail("notes 需要文字列表")
    if not isinstance(draft["featured"], list) or not draft["featured"]:
        _fail("featured 至少需要一个 UP 角色")
    featured = {}
    for item in draft["featured"]:
        if not isinstance(item, dict) or set(item) != {"id", "rate"}:
            _fail("featured 每项需要 id 和 rate")
        cid = str(item["id"])
        try:
            rate = Fraction(item["rate"]) if isinstance(item["rate"], str) else None
        except (ValueError, ZeroDivisionError):
            rate = None
        if rate is None or not 0 < rate < 1:
            _fail(f"UP 角色 {cid} 的 rate 需要 0 到 1 之间的文字，例如 \"0.005\"")
        if cid in featured:
            _fail(f"UP 角色 {cid} 重复")
        featured[cid] = rate
    return featured


def _weights(rarity, group_rate, donors, featured):
    """Smallest integer weights that give every featured character its exact rate."""
    remaining = group_rate - sum(featured.values(), Fraction())
    if remaining < 0 or (donors and remaining == 0) or (remaining and not donors):
        _fail(f"★{rarity} 的 UP 概率与该星级总概率 {float(group_rate):.3%} 不相容")
    shares = [*featured.values(), *([remaining / len(donors)] * len(donors))]
    scale = math.lcm(*(share.denominator for share in shares))
    values = [int(share * scale) for share in shares]
    divisor = math.gcd(*values)
    values = [value // divisor for value in values]
    if max(values) > MAX_WEIGHT:
        _fail(f"★{rarity} 的概率需要过大的整数权重，请换用更整的概率")
    return dict(zip([*featured, *donors], values))


def _pool(draft, featured, donor, rarity_of):
    pool = {}
    by_rarity = {rarity: {} for _, rarity, _ in BUCKETS}
    for cid, rate in featured.items():
        if rarity_of.get(cid) not in by_rarity:
            _fail(f"UP 角色 {cid} 不存在，或星级不在 3 到 5")
        by_rarity[rarity_of[cid]][cid] = rate
    if donor.get("type") != 0 or set(donor.get("pool", {})) != {"1", "2", "3"}:
        _fail(f"母本卡池 {draft['donor']} 不是标准角色池")
    for bucket, rarity, _ in BUCKETS:
        donors = []
        for entry in donor["pool"][bucket]:
            cid = str(entry["id"])
            if entry.get("isLimited") is not False:
                _fail(f"母本卡池 {draft['donor']} 含限定角色 {cid}，请换常驻池")
            if entry["rank"] != rarity or rarity_of.get(cid) != rarity:
                _fail(f"母本卡池 {draft['donor']} 的角色 {cid} 在客户端缺失或星级不同")
            if cid not in featured:
                donors.append(cid)
        if len(set(donors)) != len(donors):
            _fail(f"母本卡池 {draft['donor']} 的 ★{rarity} 名单有重复")
        up = by_rarity[rarity]
        if draft["rates"][str(rarity)] == 0:
            if up:
                _fail(f"★{rarity} 总概率为 0，不能放 UP 角色")
            weights = dict.fromkeys(donors, 1)
        else:
            weights = _weights(rarity, Fraction(draft["rates"][str(rarity)], 1000), donors, up)
        total = sum(weights.values())
        pool[bucket] = [{"id": int(cid), "rank": rarity, "odds": weight, "isRateUp": cid in up,
                         "isLimited": cid in up, "isExchangeable": cid in up, "trialReadingForced": False,
                         "rarity": 1000 * weight / total} for cid, weight in weights.items()]
    return pool


def _banner(raw, size, label):
    try:
        with Image.open(io.BytesIO(raw)) as image:
            image.load()
            kind, actual = image.format, image.size
    except (OSError, ValueError) as exc:
        raise DraftError(f"卡池草稿：{label} 横幅无法读取：{exc}") from exc
    if kind != "PNG" or actual != size:
        _fail(f"{label} 横幅需要 {size[0]}×{size[1]} PNG，现为 {actual[0]}×{actual[1]} {kind}")
    return wf_assets.png_encode(raw)


def _percent(rate):
    return f"{float(rate * 100):.4f}".rstrip("0").rstrip(".") + "%"


def _note(draft, featured, names):
    rates, guarantee = draft["rates"], draft["guarantee"]
    lines = ["可使用星导石抽取；单抽150、十连1500。",
             "普通抽位：" + "，".join(f"★{rank}为{_percent(Fraction(rates[rank], 1000))}" for rank in "543") + "。",
             "每十连的第10位保证★4及以上：" + "，".join(
                 f"★{rank}为{_percent(Fraction(guarantee[rank], 1000))}" for rank in "54") + "。",
             "概率提升角色（普通抽位）：" + "、".join(
                 f"{names[cid]} {_percent(rate)}" for cid, rate in featured.items()) + "。",
             "每抽获得1点本池兑换点数，250点可兑换1名概率提升角色。", *draft.get("notes", [])]
    body = "\n".join(f"<p>・{html.escape(line)}</p><br/>" for line in lines)
    page = (f'<!DOCTYPE html/><html lang="zh-CN"><head><meta charset="utf-8"/><title>{html.escape(draft["name"])}'
            f'注意事项</title><link rel="stylesheet" type="text/css" href="style.css"/></head>'
            f'<body class="body" style_id="1"><div class="container">\n{body}\n</div></body></html>')
    deflater = zlib.compressobj(9, wbits=-15)
    return deflater.compress(page.encode("utf-8")) + deflater.flush()


def _table(code, rows):
    return _pack({code: _pack({str(index): _leaf(cells) for index, cells in enumerate(rows)})})


def verify(members, server_raw, gacha_id):
    """Decode both sides again. Any difference in line-up, weight or rarity rate is an error."""
    entry = json.loads(server_raw.decode("utf-8-sig"))[gacha_id]
    cells = _cells(_rows(members[GACHA])[gacha_id])
    rarity = {int(rank): int(rate) for rank, rate in _odds(members[_odds_path(cells[11])], cells[11])}
    problems = []
    if [rarity[5], rarity[4], rarity[3]] != entry["rankRates"]["normal"]:
        problems.append(f"星级概率：客户端 {rarity}，服务端 {entry['rankRates']['normal']}")
    for bucket, rank, column in BUCKETS:
        client = {row[0]: row[1:] for row in _odds(members[_odds_path(cells[column])], cells[column])}
        server = {str(row["id"]): [str(row["rank"]), str(row["odds"]), *(str(row[flag]).lower() for flag in FLAGS)]
                  for row in entry["pool"][bucket]}
        for cid in sorted(client.keys() | server.keys()):
            if client.get(cid) != server.get(cid):
                problems.append(f"★{rank} 角色 {cid}：客户端 {client.get(cid)}，服务端 {server.get(cid)}")
    if [cells[1], cells[29], cells[30], cells[4]] != [entry["name"], entry["startDate"], entry["endDate"],
                                                        str(entry["pageKind"])]:
        problems.append("名称、时间或卡池类型不一致")
    if problems:
        _fail("两端不一致：" + "；".join(problems[:6]))


def compile_pool(draft, read_client, server_files, read_banner):
    """Return ``(client members, server files, summary)``. Reads through callables, writes nothing."""
    featured = _validate(draft)
    gid, code = draft["id"], draft["code"]

    def need(logical):
        raw = read_client(logical)
        if raw is None:
            _fail(f"客户端基底缺少 {logical}")
        return raw

    base = {logical: need(logical) for logical in TABLES}
    gachas = _rows(base[GACHA])
    layers = {name: json.loads(raw.decode("utf-8-sig")) for name, raw in server_files.items() if name in SERVER_LAYERS}
    if missing := {SERVER_LAYERS[0], SERVER} - layers.keys():
        _fail("服务端镜像缺少 " + "、".join(sorted(missing)))
    occupied = [name for name, table in [(GACHA, gachas), (FEATURE, _rows(base[FEATURE])), *layers.items()] if gid in table]
    if occupied:
        _fail(f"池号 {gid} 已被占用：" + "、".join(occupied))
    if draft["template"] not in gachas:
        _fail(f"客户端模板卡池 {draft['template']} 不存在")
    row = _cells(gachas[draft["template"]])
    if len(row) != COLUMNS:
        _fail(f"客户端卡池表应为 {COLUMNS} 列，模板为 {len(row)} 列")
    if row[4] != "0" or row[13] != "0" or row[5:8] != ["150", "1500", "50"] or row[27:29] != ["(None)", "(None)"]:
        _fail(f"模板 {draft['template']} 不是只收星导石的角色池")

    names = {key: _cells(raw)[0] for key, raw in _rows(need(CHARACTER_TEXT)).items()}
    rarity_of = {key: int(_cells(raw)[2]) for key, raw in _rows(need(CHARACTER)).items()}
    if missing := [cid for cid in featured if cid not in rarity_of or cid not in names]:
        _fail("UP 角色不存在：" + "、".join(missing))
    server_characters = json.loads(server_files["assets/character.json"].decode("utf-8-sig"))
    if missing := [cid for cid in featured if cid not in server_characters]:
        _fail("UP 角色在服务端 character.json 不存在：" + "、".join(missing))
    donor = next((layers[name][draft["donor"]] for name in reversed(SERVER_LAYERS)
                  if draft["donor"] in layers.get(name, {})), None)
    if donor is None:
        _fail(f"母本卡池 {draft['donor']} 在服务端不存在")
    pool = _pool(draft, featured, donor, rarity_of)

    note = f"rich_text/{code}_note"
    columns = {f"{code}_character_{rank}": column for _, rank, column in BUCKETS}
    for index, value in {0: code, 1: draft["name"], 2: str(draft["listOrder"]), 3: f"dynamic/gacha_list_banner/{code}",
                         11: f"{code}_rarity", 12: note, 20: "false", 29: draft["start"], 30: draft["end"],
                         **{column: name for name, column in columns.items()}}.items():
        row[index] = value
    created = {
        _odds_path(f"{code}_rarity"): _table(f"{code}_rarity", [[rank, str(draft["rates"][rank])] for rank in "543"]),
        note + ".html.deflate": _note(draft, featured, names),
    }
    for bucket, rank, _ in BUCKETS:
        created[_odds_path(f"{code}_character_{rank}")] = _table(f"{code}_character_{rank}", [
            [str(entry["id"]), str(rank), str(entry["odds"]), *(str(entry[flag]).lower() for flag in FLAGS)]
            for entry in pool[bucket]])
    for kind, (pattern, size) in BANNERS.items():
        created[pattern.format(code)] = _banner(read_banner(draft["banners"][kind]), size, kind)
    if used := sorted(logical for logical in created if read_client(logical) is not None):
        _fail("新文件路径已被占用：" + "、".join(used))
    if note in _rows(base[RICH_TEXT]):
        _fail(f"说明文字键已被占用：{note}")
    feature = _pack({"1": _leaf(["1", f"dynamic/gacha_banner/{code}", "", "", "", "", "(None)", "", ""])})
    members = {GACHA: _append(base[GACHA], {gid: _leaf(row)}),
               FEATURE: _append(base[FEATURE], {gid: feature}),
               RICH_TEXT: _append(base[RICH_TEXT], {note: _leaf([""])}), **created}

    entry = {"type": 0, "paymentType": 0, "pageKind": 0, "singleCost": 150, "multiCost": 1500, "discountCost": 50,
             "wildcardTicketAvailable": False, "rarityOddsId": f"{code}_rarity", "guaranteeRarity": 4,
             "rankRates": {"normal": [draft["rates"][rank] for rank in "543"],
                           "multiGuarantee": [draft["guarantee"][rank] for rank in "54"]},
             "movieName": row[17], "guaranteeMovieName": row[18], "toUseOddsUpAsTrialReading": False,
             "canBeStartDashExchange": False, "startDate": draft["start"], "endDate": draft["end"],
             "name": draft["name"], "pool": pool}
    servers = {SERVER: merge_keys(server_files[SERVER], {gid: entry})}
    verify(members, servers[SERVER], gid)
    summary = {"id": gid, "code": code, "name": draft["name"], "donor": draft["donor"],
               "counts": {str(rank): len(pool[bucket]) for bucket, rank, _ in BUCKETS},
               "featured": [{"id": cid, "name": names[cid], "rarity": rarity_of[cid], "rate": str(rate),
                             "weight": next(e["odds"] for b, _, _ in BUCKETS for e in pool[b] if str(e["id"]) == cid)}
                            for cid, rate in featured.items()]}
    return members, servers, summary
