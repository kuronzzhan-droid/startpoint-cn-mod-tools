from wf.studio import boss_hp
from wf.studio.devrun import DevRunConfig
import wf_quest_lib as codec


def test_boss_hp_follows_hit_and_fix_curves_and_omits_an_incomplete_total(monkeypatch):
    monkeypatch.setattr(boss_hp, "load_devrun_config", DevRunConfig)
    curves = {
        boss_hp.PARTY_ATK: {"9": "1", "19": "2"},
        boss_hp.HIT_HP: {"hit": {"19": "3"}},
        boss_hp.HIT_CORRECTION: {"corr": {"19": "4"}},
        boss_hp.FIX_HP: {"fix": {"19": "1.2"}},
    }

    class Reader:
        def raw(self, logical):
            prefix = "master/battle/enemy/"
            path = logical.removeprefix(prefix).removesuffix("_iosbundled.orderedmap")
            return codec.build_node(curves[path]) if path in curves else None

    hit = {"native_kind": "1", "level": 10, "mode": "single",
           "boss_level": {"row": ["0", "hit", "10", "0.5", "corr", "", ""]}}
    fix = {"native_kind": "1", "level": 10, "mode": "single",
           "boss_level": {"row": ["1", "fix", "", "", "", "50", "1.5"]}}
    document = {"quest": {"kind": "boss_battle", "fields": {"hp_boss": "1.25"}},
                "routing": {"kind": "none"}, "enemies": [hit, fix, {**hit, "mode": "multi"}]}
    boss_hp.add_quest_hp(document, Reader())
    assert hit["max_hp"] == 56_250
    assert fix["max_hp"] == 112
    assert document.pop("total_hp") == 56_362

    document["enemies"].append({"native_kind": "2", "mode": "single", "level": 10})
    boss_hp.add_quest_hp(document, Reader())
    assert "total_hp" not in document
