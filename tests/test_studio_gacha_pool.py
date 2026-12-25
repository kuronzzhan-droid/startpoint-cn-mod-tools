"""Gacha draft compiler: both sides agree, and every wrong input is refused."""
import copy
from fractions import Fraction
import io
import json
import zlib

from PIL import Image
import pytest

from wf.studio import gacha_pool as pool
from wf.studio.drafts import DraftError

TEMPLATE = ("old_pool,旧池,1,dynamic/gacha_list_banner/old_pool,0,150,1500,50,,1,4,old_pool_rarity,rich_text/old_note,0,"
            "old_3,old_4,old_5,normal,normal_guarantee,false,true,false,,,,,,(None),(None),2020-12-31 12:00:00,"
            "2199-12-31 23:59:59,(None),true,112,113,165,166,(None),false,(None),(None),(None),(None),false,true,(None),false")
CHARACTERS = {"1": 5, "2": 5, "3": 5, "4": 4, "5": 4, "6": 3, "9": 5, "8": 4}


def png(size):
    out = io.BytesIO()
    Image.new("RGBA", size, "navy").save(out, "PNG")
    return out.getvalue()


def entry(cid):
    return {"id": int(cid), "rank": CHARACTERS[cid], "odds": 1, "isRateUp": False, "isLimited": False,
            "isExchangeable": False, "trialReadingForced": False, "rarity": 1.0}


@pytest.fixture
def case():
    cells = TEMPLATE.split(",")
    client = {
        pool.GACHA: pool._pack({"100": pool._leaf(cells)}),
        pool.FEATURE: pool._pack({"100": pool._pack({"1": pool._leaf(["1"])})}),
        pool.RICH_TEXT: pool._pack({"rich_text/old_note": pool._leaf([""])}),
        pool.CHARACTER: pool._pack({c: pool._leaf([f"code{c}", "", str(r)]) for c, r in CHARACTERS.items()}),
        pool.CHARACTER_TEXT: pool._pack({c: pool._leaf([f"角色{c}"]) for c in CHARACTERS}),
    }
    donor = {"type": 0, "pool": {"1": [entry("1"), entry("2"), entry("3")], "2": [entry("4"), entry("5")],
                                 "3": [entry("6")]}}
    server = {"assets/gacha.json": {"100": donor}, "assets/gacha_cnmod.json": {"990001": {"name": "旧"}},
              "assets/character.json": {c: {} for c in CHARACTERS}}
    draft = {"id": "990013", "code": "test_pool", "name": "测试,池", "start": "2020-12-31 12:00:00",
             "end": "2199-12-31 23:59:59", "listOrder": -31, "donor": "100", "template": "100",
             "rates": {"5": 75, "4": 150, "3": 775}, "guarantee": {"5": 75, "4": 925},
             "featured": [{"id": "9", "rate": "0.005"}, {"id": "8", "rate": "0.03"}],
             "banners": {"list": "list.png", "main": "main.png"}}
    banners = {"list.png": png((510, 180)), "main.png": png((1440, 1789))}
    return draft, client, server, banners


def build(case):
    draft, client, server, banners = case
    files = {name: json.dumps(value, ensure_ascii=False, indent=2).encode() for name, value in server.items()}
    return pool.compile_pool(draft, client.get, files, banners.__getitem__)


def test_both_sides_share_exact_rates_and_keep_old_rows(case):
    members, servers, summary = build(case)
    document = json.loads(servers[pool.SERVER])
    made = document["990013"]
    assert document["990001"] == {"name": "旧"}
    for cid, bucket, group, want in (("9", "1", 75, "0.005"), ("8", "2", 150, "0.03")):
        rows = made["pool"][bucket]
        weight = next(row["odds"] for row in rows if row["id"] == int(cid))
        assert Fraction(group, 1000) * Fraction(weight, sum(row["odds"] for row in rows)) == Fraction(want)
    assert pool._rows(members[pool.GACHA])["100"] == pool._rows(case[1][pool.GACHA])["100"]
    row = pool._cells(pool._rows(members[pool.GACHA])["990013"])
    assert len(row) == pool.COLUMNS and row[1] == "测试,池" and row[20] == "false" and made["wildcardTicketAvailable"] is False
    assert summary["counts"] == {"5": 4, "4": 3, "3": 1}
    assert "角色9 0.5%" in zlib.decompress(members["rich_text/test_pool_note.html.deflate"], -15).decode()


def test_featured_character_already_in_donor_is_listed_once(case):
    case[0]["featured"] = [{"id": "1", "rate": "0.015"}]
    made = json.loads(build(case)[1][pool.SERVER])["990013"]
    assert [row["id"] for row in made["pool"]["1"]] == [1, 2, 3]


@pytest.mark.parametrize("side", ["weight", "member", "rarity"])
def test_verify_reports_a_difference_between_the_two_sides(case, side):
    members, servers, _ = build(case)
    document = json.loads(servers[pool.SERVER])
    made = document["990013"]
    if side == "weight":
        made["pool"]["1"][0]["odds"] += 1
    elif side == "member":
        made["pool"]["2"].pop()
    else:
        made["rankRates"]["normal"] = [70, 155, 775]
    with pytest.raises(DraftError, match="两端不一致"):
        pool.verify(members, json.dumps(document).encode(), "990013")


@pytest.mark.parametrize("change, message", [
    (lambda d, c, s, b: d.update(id="100"), "已被占用"),
    (lambda d, c, s, b: d.update(id="990001"), "已被占用"),
    (lambda d, c, s, b: d.update(featured=[{"id": "77", "rate": "0.01"}]), "UP 角色不存在"),
    (lambda d, c, s, b: s["assets/character.json"].pop("9"), "服务端 character.json 不存在"),
    (lambda d, c, s, b: d.update(featured=[{"id": "9", "rate": "0.08"}]), "不相容"),
    (lambda d, c, s, b: d.update(featured=[{"id": "9", "rate": 0.005}]), "需要 0 到 1"),
    (lambda d, c, s, b: d.update(featured=[{"id": "9", "rate": "0.0050000001"}]), "过大的整数权重"),
    (lambda d, c, s, b: d.update(rates={"5": 75, "4": 150, "3": 700}), "合计 1000"),
    (lambda d, c, s, b: d.update(end="2019-01-01 00:00:00"), "end 必须晚于"),
    (lambda d, c, s, b: d.update(ticket=1), "未知字段"),
    (lambda d, c, s, b: d.update(donor="555"), "母本卡池 555"),
    (lambda d, c, s, b: s["assets/gacha.json"]["100"]["pool"]["1"][0].update(isLimited=True), "含限定角色"),
    (lambda d, c, s, b: b.update({"main.png": png((720, 895))}), "1440×1789"),
    (lambda d, c, s, b: c.update({"rich_text/test_pool_note.html.deflate": b"x"}), "新文件路径已被占用"),
    (lambda d, c, s, b: c.update({pool.GACHA: pool._pack({"100": pool._leaf(
        TEMPLATE.replace("150,1500,50", ",,").split(","))})}), "只收星导石"),
])
def test_invalid_pool_is_refused(case, change, message):
    case = copy.deepcopy(case)
    change(*case)
    with pytest.raises(DraftError, match=message):
        build(case)
