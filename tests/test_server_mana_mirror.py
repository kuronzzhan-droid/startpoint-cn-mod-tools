# -*- coding: utf-8 -*-
"""服务端玛纳镜像门禁：assets/mana_board.json 与 assets/mana_node.json 的覆盖面。

背景（事实）：`src/lib/assets.ts` 的 `getManaNodeAwakeCost` 先查
`assets/mana_board.json[characterId]`，查不到就返回 null，`/api/character/mana`
随即 400（玛纳板觉醒直接不可用）。`assets/mana_node.json` 同理被
`learn_mana_node` 的校验/扣费读取。

角色包管线过去只把 `mana_node.json` 列进 `SERVER_LOGICAL_PATHS`，
`mana_board.json` 结构上进不了包，所以每发一个自制角色，服务端镜像就少一行。
本门禁把"两张镜像表必须同时覆盖全部可玩角色"钉成红/绿信号。

`700xxx` 是敌方/boss 侧条目（`assets/character.json` 里存在但没有玛纳板），
按现状排除。
"""
from __future__ import annotations

import json
import unittest
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
ASSETS = REPO_ROOT / "assets"
# 敌方/boss 前缀：这些 id 在 character.json 里有行，但官方从不给玛纳板。
ENEMY_ID_PREFIX = "700"


def _load(name: str) -> dict:
    from external_sources import server_source
    return json.loads(server_source("assets/" + name).read_text(encoding="utf-8"))


class ServerManaMirrorCoverageTest(unittest.TestCase):
    """assets/ 三张表的键级一致性（只读仓库，不写盘）。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.characters = _load("character.json")
        cls.mana_board = _load("mana_board.json")
        cls.mana_node = _load("mana_node.json")

    def _playable_ids(self) -> set[str]:
        return {
            key for key in self.characters
            if not str(key).startswith(ENEMY_ID_PREFIX)
        }

    def test_every_playable_character_has_a_mana_board_entry(self) -> None:
        missing = sorted(self._playable_ids() - set(self.mana_board))
        self.assertEqual(
            missing, [],
            "assets/mana_board.json 缺角色条目 → getManaNodeAwakeCost 返回 null，"
            f"/api/character/mana 400：{missing[:20]}",
        )

    def test_every_playable_character_has_a_mana_node_entry(self) -> None:
        missing = sorted(self._playable_ids() - set(self.mana_node))
        self.assertEqual(
            missing, [],
            "assets/mana_node.json 缺角色条目 → learn_mana_node 校验/扣费失败："
            f"{missing[:20]}",
        )

    def test_mana_board_rows_have_the_six_column_client_shape(self) -> None:
        """服务端行 = 客户端 CSV 行原样 [nodeId,x,y,shape,pedestal,parent]。"""
        bad: list[str] = []
        for character_id, boards in self.mana_board.items():
            if not isinstance(boards, dict):
                bad.append(f"{character_id}: boards is not an object")
                continue
            for board_key, slots in boards.items():
                if not isinstance(slots, dict):
                    bad.append(f"{character_id}/{board_key}: slots is not an object")
                    continue
                for slot_key, rows in slots.items():
                    label = f"{character_id}/{board_key}/{slot_key}"
                    if not isinstance(rows, list) or not rows:
                        bad.append(f"{label}: rows must be a non-empty array")
                        continue
                    for row in rows:
                        if (
                            not isinstance(row, list)
                            or len(row) != 6
                            or any(not isinstance(cell, str) for cell in row)
                        ):
                            bad.append(f"{label}: row is not six CSV strings")
        self.assertEqual(bad[:20], [], "mana_board.json 行形状异常")


@pytest.fixture
def integrated_mirror(tmp_path):
    # Synthetic fixture following content-master.js and assets.js precedence.
    root = tmp_path / "assets"
    raw = b'{\n  "10011" : {"lexeme":"\\u6c34","rows":[1e+00,  0]},\n  "10012":[["keep", "spaces"]]\n}\n'
    for name in ("character.json", "cdndata/character.json", "cdndata/character_text.json",
                 "mana_node.json", "mana_board.json", "character_rank_p5b.json",
                 "cdndata/character_rank_p5b.json", "cdndata/character_text_rank_p5b.json",
                 "mana_node_cnmod.json", "mana_node_rank_p5b.json", "mana_board_cnmod.json"):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
    # The two lists are combined by the server, including rank-only materials.
    (root / "item_ids.json").write_bytes(b'["3","4","99"]')
    (root / "item_ids_rank_p5b.json").write_bytes(b'["50", "99"]')
    return root


def server_candidate():
    from test_studio_character_values import ordered
    from wf.studio.clone_tables import T, leaf

    cid = "199001"
    char = [""] * 37
    char[0], char[2], char[3], char[27] = "candidate", "5", "1", cid
    layout = ordered({"1": leaf([["398002201", "1", "2", "ww", "2", "(None)"]])})
    costs = ordered({"1": leaf([["398002201", "0", "3,50", "7,2", "301", "0", "1"]])})
    return {
        T.CHAR: ordered({cid: leaf([char])}),
        T.TEXT: ordered({cid: leaf([["candidate name", ""]])}),
        T.MANA_BOARD: ordered({cid: ordered({"1": layout})}),
        T.MANA_NODE: ordered({cid: ordered({"1": costs})}),
    }, cid


def test_server_candidate_adds_five_keys_and_preserves_old_leaf_sha(integrated_mirror):
    from hashlib import sha256

    from wf.deliver.json_merge import _json_spans
    from wf.studio.clone_server import server_files, server_material_ids

    client, cid = server_candidate()
    on_disk = {path.relative_to(integrated_mirror.parent).as_posix(): path.read_bytes()
               for path in integrated_mirror.rglob("*.json")}
    after, before = server_files(client, cid, integrated_mirror.parent)
    assert set(after) == set(before) == {
        "assets/character.json", "assets/cdndata/character.json",
        "assets/cdndata/character_text.json", "assets/mana_node.json", "assets/mana_board.json"}
    assert server_material_ids(integrated_mirror) == {"3", "4", "50", "99"}
    for target, data in after.items():
        original, old_rows, old_spans = _json_spans(on_disk[target])
        output, new_rows, new_spans = _json_spans(data)
        assert set(new_rows) - set(old_rows) == {cid}
        assert before[target] == sha256(on_disk[target]).hexdigest()
        for key in old_rows:
            old_leaf = original[slice(*old_spans[key])].encode()
            new_leaf = output[slice(*new_spans[key])].encode()
            assert sha256(old_leaf).digest() == sha256(new_leaf).digest()
    assert json.loads(after["assets/mana_node.json"])[cid]["1"]["398002201"] == {
        "field1": "0", "field5": "0", "field6": "1", "items": {"3": 7, "50": 2}, "manaCost": 301}
    assert json.loads(after["assets/mana_board.json"])[cid]["1"]["1"] == [
        ["398002201", "1", "2", "ww", "2", "(None)"]]
    assert {name: (integrated_mirror.parent / name).read_bytes() for name in on_disk} == on_disk


@pytest.mark.parametrize("override", [
    "character_rank_p5b.json", "cdndata/character_rank_p5b.json",
    "cdndata/character_text_rank_p5b.json", "mana_node_cnmod.json",
    "mana_node_rank_p5b.json", "mana_board_cnmod.json",
])
def test_shadowing_layer_cannot_override_new_character(integrated_mirror, override):
    from wf.studio.clone_server import server_files
    from wf.studio.drafts import DraftError

    client, cid = server_candidate()
    path = integrated_mirror / override
    data = json.dumps({cid: {"rank-marker": True}}).encode()
    path.write_bytes(data)
    with pytest.raises(DraftError, match=rf"{override}.*{cid}"):
        server_files(client, cid, integrated_mirror)
    assert path.read_bytes() == data


def test_rank_node_with_another_owner_blocks_occupied_segment(integrated_mirror):
    from wf.studio.clone_server import server_files
    from wf.studio.drafts import DraftError

    client, cid = server_candidate()
    (integrated_mirror / "mana_node_rank_p5b.json").write_text(
        '{"10011":{"1":{"398002299":null}}}', encoding="utf-8")
    with pytest.raises(DraftError, match=rf"mana_node_rank_p5b.json.*{cid}.*10011"):
        server_files(client, cid, integrated_mirror)


if __name__ == "__main__":
    unittest.main()
