"""Verify the stage authoring read model through the Studio routing boundary."""
from contextlib import contextmanager
import json
from urllib.parse import quote

from test_studio_stage_draft import CREATE, app, send
from test_studio_stage_encounter import INITIAL, base
from test_studio_stage_practice import SPEC, practice_app
from wf.studio.boss import compile_boss


def test_stage_routes_bind_and_close_configured_base_on_each_request(practice_app, monkeypatch):
    source = practice_app.source
    effective = source.stage_base
    del source.stage_base
    events = []

    @contextmanager
    def opened(config, *, version):
        assert version == source.version
        events.append("open")
        effective.version = version
        yield effective
        events.append("close")

    monkeypatch.setattr("wf.studio.devrun_base.open_unity_base", opened)
    created = send(practice_app, "POST", "/drafts", CREATE)
    quest = created["questId"]
    path = "/" + quote(quest, safe="")
    assert send(practice_app, "GET", path)["boss"] is None
    send(practice_app, "POST", "/drafts" + path, {
        "operation": "stage_encounter", "expectedRevision": 1, "spec": INITIAL,
    })
    send(practice_app, "POST", "/drafts" + path, {
        "operation": "stage_practice", "expectedRevision": 2, "spec": SPEC,
    })
    detail = send(practice_app, "GET", path)
    send(practice_app, "POST", "/drafts" + path + "/save", {"expectedRevision": 3})
    assert detail["practice"]["questId"] == detail["allocation"]["quest"]
    assert detail["practice"]["fieldData"] == detail["encounter"]["fieldData"]
    assert detail["changeset"]["revision"] == 3
    store = practice_app.boss.store
    compiled = compile_boss(source, store, store.load(quest), server_dir=practice_app.server_dir)
    assert detail["allocation"]["quest"] in json.loads(compiled["servers"]["assets/practice_quest.json"])
    assert events == ["open", "close"] * 7
