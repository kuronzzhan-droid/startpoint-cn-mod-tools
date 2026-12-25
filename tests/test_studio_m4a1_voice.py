"""M4a.1 strict voice format and API-safe MP3 failure counterexamples."""
from __future__ import annotations

import base64
import json

import pytest

import wf_assets
import wf_mod_tool as core
from wf.studio.deliver_media import compile_media
from wf.studio.drafts import DraftError, DraftStore, sha256
from wf.studio.character_create import save
from wf.studio.clone_ids import character_claims
from wf.studio.clone_tables import leaf, rows
from wf.studio.server import StudioApp
from wf.studio.source import StudioSource
from wf.studio.speech import LOGICAL
from test_studio_character_clone import NEW, View, env as clone_env, ordered, request as clone_request
from wf.studio.character_clone import clone
from test_studio_deliver_media import CID, changeset, mp3_frame, voice


def _audio_frame(sample_rate=44100, mode=3):
    rate_index = {44100: 0, 48000: 1, 32000: 2}[sample_rate]
    header = bytes((255, 251, (7 << 4) | (rate_index << 2), mode << 6))
    return header + bytes(int(144 * 96000 / sample_rate) - 4)


def _replace_voice(voice, raw):
    source, store, change, _ = voice
    entry = change["files"][0]
    store.write_file(CID, entry["draft"], raw)
    entry.update(sha256=sha256(raw), size=len(raw))
    entry.pop("storeSha256", None)
    return compile_media(source, store, changeset([change]))


@pytest.mark.parametrize("raw", [
    _audio_frame(48000) * 3, _audio_frame(32000) * 3,
    _audio_frame(mode=0) * 3, _audio_frame(mode=1) * 3, _audio_frame(mode=2) * 3,
    _audio_frame() + _audio_frame(mode=0), _audio_frame() + _audio_frame(48000),
])
def test_voice_rejects_wrong_or_mixed_sample_rate_and_channels(voice, raw):
    with pytest.raises(DraftError, match="44.1 kHz 单声道"):
        _replace_voice(voice, raw)


def test_voice_accepts_mono_44100_with_id3_and_checks_every_frame(voice):
    raw = b"ID3\x04\x00\x00\x00\x00\x00\x00" + _audio_frame() * 3 + b"TAG" + bytes(125)
    result = _replace_voice(voice, raw)
    stored = next(iter(result.members.values()))
    assert wf_assets.mp3_decode(stored) == raw
    assert wf_assets.mp3_probe(stored, 1023)["channels"] == {1}


@pytest.mark.parametrize("raw", [b"broken mp3", mp3_frame() + mp3_frame(9)])
def test_mp3_encoder_value_error_is_exposed_as_draft_error(voice, raw):
    with pytest.raises(DraftError, match="语音 MP3 无效") as raised:
        _replace_voice(voice, raw)
    assert isinstance(raised.value.__cause__, ValueError)


NEW_ID = "199100"
NEW_CODE = "voice_fixture"
PRIVATE_VOICE = "home/new_0"
PRIVATE_PATH = f"character/{NEW_CODE}/voice/{PRIVATE_VOICE}.mp3"
FIXED_PATH = f"character/{NEW_CODE}/voice/battle/skill_0.mp3"
OTHER = "100"
OTHER_LEAF = leaf([["0", "2", "0", "旧角色台词", "(None)"]])


@pytest.fixture
def studio(tmp_path):
    source = StudioSource(View({("common", LOGICAL): ordered({OTHER: OTHER_LEAF})}))
    store = DraftStore(tmp_path / "drafts")
    app = StudioApp(source, drafts=store, screenshot_dirs=[])
    save(app.ops, {"characterId": NEW_ID, "code": NEW_CODE})
    return app, source, store


@pytest.fixture
def speech_rows():
    # C04 fixture: the character enters native evolution state 1.
    return [
        ["0", "0", "", "未进化", PRIVATE_VOICE],
        ["0", "1", "", "进化后的主页\n仍是同一句字幕", "(None)"],
        ["2", "", "", "入队\n第二行", "(None)"],
        ["1", "", "1", "进化\n第二行", "(None)"],
    ]


def post_speech(app, rows, *, replace=None):
    body = {"rows": rows}
    if replace is not None:
        body["replace"] = replace
    return app.dispatch("POST", f"/api/drafts/{NEW_ID}/speech", {}, body)


def post_voice(app, monkeypatch, voice=PRIVATE_VOICE, frames=3):
    raw = _audio_frame() * frames
    monkeypatch.setattr("wf.studio.voice.convert", lambda *args: (raw, {"sampleRate": 44100}))
    response = app.dispatch("POST", f"/api/drafts/{NEW_ID}/voice", {}, {
        "voice": voice, "audio": base64.b64encode(raw).decode(), "filename": "take.mp3",
    })
    assert response.status == 200, response.body
    return json.loads(response.body)["change"], raw


def test_formal_speech_from_identity_to_replayed_media(studio, speech_rows, monkeypatch):
    app, source, store = studio
    before = dict(source.view.files)
    shown = app.ops.voice_lines(NEW_ID)
    assert shown["code"] == NEW_CODE and not any(line["speechRow"] for line in shown["lines"])
    assert any(line["voice"] == "battle/skill_0" and not line["present"] for line in shown["lines"])
    with pytest.raises(DraftError, match="缺少正式草稿台词"):
        compile_media(source, store, store.load(NEW_ID))

    response = post_speech(app, speech_rows)
    assert response.status == 200, response.body
    speech = json.loads(response.body)["change"]
    assert not speech["checks"]
    assert PRIVATE_PATH in character_claims(store.load(NEW_ID))["assetPaths"]
    with pytest.raises(DraftError, match=r"第 1 行缺少音频：.*home/new_0"):
        compile_media(source, store, store.load(NEW_ID))

    first, _ = post_voice(app, monkeypatch)
    final, audio = post_voice(app, monkeypatch, frames=4)
    assert store.read_file(NEW_ID, first["files"][0]["draft"]) is None
    assert store.read_file(NEW_ID, first["params"]["sourceFile"]) is None
    assert store.read_file(NEW_ID, final["files"][0]["draft"]) == audio
    _, fixed = post_voice(app, monkeypatch, voice="battle/skill_0")
    reopened = StudioApp(source, drafts=DraftStore(store.root), screenshot_dirs=[])
    reloaded = reopened.dispatch("GET", f"/api/characters/{NEW_ID}/voice", {})
    data = json.loads(reloaded.body)
    assert data["speechChangeId"] == speech["id"]
    assert [line["draftSpeechRow"] for line in data["lines"][:4]] == [1, 2, 3, 4]
    assert data["lines"][1]["voice"] is None and data["lines"][1]["subtitle"] == speech_rows[1][3]
    assert data["lines"][0]["draft"]["id"] == final["id"]

    draft = reopened.ops.store.load(NEW_ID)
    compiled = compile_media(source, store, draft).members
    table = compiled["common", LOGICAL]
    assert rows(table)[OTHER] == OTHER_LEAF
    assert core.read_csv_lines(core.read_orderedmap_file_from_bytes(table)[NEW_ID]) == speech_rows
    assert wf_assets.mp3_decode(compiled["common", PRIVATE_PATH]) == audio
    assert wf_assets.mp3_decode(compiled["common", FIXED_PATH]) == fixed
    assert compile_media(source, store, draft).members == compiled
    assert source.view.files == before


def test_replace_draft_row_rejects_stale_duplicate_and_orphaned_audio(studio, speech_rows, monkeypatch):
    app, _, store = studio
    speech_rows[1][4] = PRIVATE_VOICE
    assert post_speech(app, speech_rows).status == 200
    audio, _ = post_voice(app, monkeypatch)

    def target(row):
        return {"changeId": app.ops.voice_lines(NEW_ID)["speechChangeId"], "row": row}

    stale = target(1)
    first = ["0", "0", "", "改为无声字幕", "(None)"]
    assert post_speech(app, [first], replace=stale).status == 200
    current = store.load(NEW_ID)
    assert post_speech(app, [first], replace=stale).status == 400
    assert post_speech(app, [first], replace=target(5)).status == 400
    duplicate = post_speech(app, [first], replace=target(2))
    assert duplicate.status == 400 and "第 2 行重复" in json.loads(duplicate.body)["error"]

    second = ["0", "1", "", "也改为无声字幕", "(None)"]
    blocked = post_speech(app, [second], replace=target(2))
    assert blocked.status == 400 and PRIVATE_VOICE in json.loads(blocked.body)["error"]
    with pytest.raises(DraftError, match=PRIVATE_VOICE):
        app.ops.revert(NEW_ID, target(2)["changeId"])
    assert store.load(NEW_ID) == current

    app.ops.revert(NEW_ID, audio["id"])
    assert post_speech(app, [second], replace=target(2)).status == 200
    assert PRIVATE_PATH not in character_claims(store.load(NEW_ID))["assetPaths"]


@pytest.mark.parametrize("voice_path", ["../home/a", "home/a.mp3", "home/a\n", "character/other/voice/home/a"])
def test_bad_formal_speech_path_points_to_row_and_column(studio, voice_path):
    app, _, store = studio
    before = store.load(NEW_ID)
    response = post_speech(app, [["0", "2", "", "一行", voice_path]])
    assert response.status == 400 and "rows/0/4" in json.loads(response.body)["error"]
    assert store.load(NEW_ID) == before


def test_old_source_rows_remain_read_only_when_new_rows_are_editable(tmp_path):
    char = ["old_code", "", "3", "0"]
    source = StudioSource(View({
        ("common", LOGICAL): ordered({OTHER: OTHER_LEAF}),
        ("common", "master/character/character.orderedmap"): ordered({OTHER: leaf([char])}),
    }))
    store = DraftStore(tmp_path / "drafts")
    app = StudioApp(source, drafts=store, screenshot_dirs=[])
    row = ["0", "2", "", "草稿字幕", "(None)"]
    response = app.dispatch("POST", f"/api/drafts/{OTHER}/speech", {}, {"rows": [row]})
    assert response.status == 200, response.body
    native, owned = app.ops.voice_lines(OTHER)["lines"]
    assert native["subtitle"] == "旧角色台词" and "draftSpeechRow" not in native
    assert owned["speechRow"] == 2 and owned["draftSpeechRow"] == 1
    replacement = ["0", "2", "", "草稿字幕更新", "(None)"]
    change_id = json.loads(response.body)["change"]["id"]
    response = app.dispatch("POST", f"/api/drafts/{OTHER}/speech", {}, {
        "rows": [replacement], "replace": {"row": 1, "changeId": change_id},
    })
    assert response.status == 200, response.body
    assert [line["subtitle"] for line in app.ops.voice_lines(OTHER)["lines"]] == [
        "旧角色台词", "草稿字幕更新",
    ]


def test_voice_replacement_failure_keeps_previous_bytes(studio, speech_rows, monkeypatch):
    app, source, store = studio
    assert post_speech(app, speech_rows).status == 200
    post_voice(app, monkeypatch)
    before = store.load(NEW_ID)
    compiled = compile_media(source, store, before).members
    files = {p for p in store.directory(NEW_ID).rglob("*") if p.is_file()}

    def fail(*args):
        raise OSError("simulated write failure")

    with monkeypatch.context() as patch:
        patch.setattr(store, "_write", fail)
        with pytest.raises(OSError, match="simulated write failure"):
            post_voice(app, patch, frames=4)

    assert store.load(NEW_ID) == before
    assert compile_media(source, store, before).members == compiled
    assert {p for p in store.directory(NEW_ID).rglob("*") if p.is_file()} == files


def test_upload_rechecks_registration_if_speech_changes_during_conversion(studio, speech_rows, monkeypatch):
    app, _, store = studio
    assert post_speech(app, speech_rows).status == 200

    def convert(*args):
        change_id = app.ops.voice_lines(NEW_ID)["speechChangeId"]
        changed = [*speech_rows[0][:4], "(None)"]
        assert post_speech(app, [changed], replace={"changeId": change_id, "row": 1}).status == 200
        return _audio_frame() * 3, {"sampleRate": 44100}

    monkeypatch.setattr("wf.studio.voice.convert", convert)
    response = app.dispatch("POST", f"/api/drafts/{NEW_ID}/voice", {}, {
        "voice": PRIVATE_VOICE, "filename": "take.mp3", "audio": "YQ==",
    })
    assert response.status == 400 and "不是已登记的语音路径" in json.loads(response.body)["error"]
    assert [change["kind"] for change in store.load(NEW_ID)["changes"]] == ["speech_rows"]


def test_upload_cannot_restore_a_clone_discarded_during_conversion(clone_env, monkeypatch):
    source, store, ops, server_dir = clone_env
    clone(ops, clone_request(), server_dir=server_dir)
    app = StudioApp(source, drafts=store, server_dir=server_dir, screenshot_dirs=[])

    def convert(*args):
        store.discard_all(NEW)
        return _audio_frame() * 3, {"sampleRate": 44100}

    monkeypatch.setattr("wf.studio.voice.convert", convert)
    response = app.dispatch("POST", f"/api/drafts/{NEW}/voice", {}, {
        "voice": "home/home_0", "filename": "take.mp3", "audio": "YQ==",
    })
    assert response.status == 400 and "不在当前视图" in json.loads(response.body)["error"]
    assert not store.directory(NEW).exists()
