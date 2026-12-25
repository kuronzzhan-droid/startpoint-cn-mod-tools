"""Rules pack candidates: byte-exact round trip, additive changes only, and the exported reminder."""
import json

import pytest

from wf.deliver.changeset import sha256
from wf.studio import gacha_export, rules_pack
from wf.studio.devrun import DevRunConfig
from wf.studio.devrun_base import BaseMatch
from wf.studio.drafts import DraftError
from wf.view.safety import local_output
from test_studio_gacha_pool import case  # noqa: F401

NAME = "assets/gacha_cnmod.json"


def pack_of(files):
    lock = {name: sha256(raw) for name, raw in files.items()}
    version = rules_pack.lock_id(lock)
    local = {rules_pack.RUNTIME: f'const id="{version}";'.encode(), "local/a.json": b"same", "local/b.json": b"same"}
    return rules_pack.write_pack({**files, **local}), version, lock


def test_rebuild_changes_only_the_new_key_and_version():
    raw, version, lock = pack_of({NAME: b'{"1": {"a": 1}}', "out/x.js": b"x"})
    assert rules_pack.write_pack(rules_pack.read_pack(raw)) == raw
    result, target, new_lock, difference = rules_pack.rebuild(raw, version, lock, {NAME: b'{"1": {"a": 1}, "2": {}}'})
    entries = rules_pack.read_pack(result)
    assert target == rules_pack.lock_id(new_lock) != version
    assert entries[rules_pack.RUNTIME] == f'const id="{target}";'.encode()
    assert entries["local/b.json"] == b"same" and difference["addedKeys"] == {NAME: ["2"]}
    assert difference["changedFiles"] == [NAME, rules_pack.RUNTIME]


@pytest.mark.parametrize("updates, message", [
    ({NAME: b'{"1": {"a": 2}, "2": {}}'}, "改动了已有的键"),
    ({NAME: b'{"2": {}}'}, "改动了已有的键"),
    ({"assets/unknown.json": b"{}"}, "没有 assets/unknown.json"),
    ({NAME: b'{"1": {"a": 1}}'}, "没有改动"),
])
def test_rebuild_refuses_other_changes(updates, message):
    raw, version, lock = pack_of({NAME: b'{"1": {"a": 1}}'})
    with pytest.raises(DraftError, match=message):
        rules_pack.rebuild(raw, version, lock, updates)


def test_rebuild_requires_the_matching_lock():
    raw, version, lock = pack_of({NAME: b"{}"})
    with pytest.raises(DraftError, match="锁文件与当前版本号不对应"):
        rules_pack.rebuild(raw, version, {**lock, "out/y.js": "0"}, {NAME: b'{"2": {}}'})


class Base:
    def __init__(self, files):
        self.files = files

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    read = property(lambda self: self.files.get)

    def matches(self, logical):
        raw = self.files.get(logical)
        return [] if raw is None else [BaseMatch("store", logical, sha256(raw))]


@pytest.mark.parametrize("with_rules", [False, True])
def test_export_always_says_the_client_rules_are_pending(case, tmp_path, monkeypatch, with_rules):  # noqa: F811
    draft, client, server, banners = case
    monkeypatch.setattr(gacha_export, "EXPORT_ROOT", tmp_path / "exports")
    monkeypatch.setattr(gacha_export, "local_output", lambda value: local_output(value, tmp_path))
    monkeypatch.setattr(gacha_export, "write_json", lambda path, value: path.write_text(json.dumps(value), "utf-8"))
    monkeypatch.setattr(gacha_export, "open_unity_base", lambda *_a, **_k: Base(client))
    files = {name: json.dumps(value).encode() for name, value in server.items()}
    for name, raw in {**{f"server/{k}": v for k, v in files.items()}, **banners,
                      "pool.json": json.dumps(draft).encode()}.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_bytes(raw)
    rules = None
    if with_rules:
        raw, version, lock = pack_of(files)
        rules = [tmp_path / "Rules.bytes", tmp_path / "Version.txt", tmp_path / "lock.json"]
        for path, value in zip(rules, (raw, version.encode(), json.dumps(lock).encode())):
            path.write_bytes(value)
    document = gacha_export.export_pool(tmp_path / "pool.json", DevRunConfig(), tmp_path / "server", rules=rules)
    out = tmp_path / "exports" / document["exportId"]
    report = (out / "EXPORT.md").read_text("utf-8")
    assert document["pending"][0] in report and "不能抽取" in report
    assert (out / "rules-candidate/Rules.bytes").is_file() is with_rules
    assert "990013" in json.loads((out / "server" / NAME).read_bytes())
    assert (tmp_path / "server" / NAME).read_bytes() == files[NAME]
