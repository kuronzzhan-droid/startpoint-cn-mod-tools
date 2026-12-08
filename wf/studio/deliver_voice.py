"""Registered-path voice uploads, including the strict stored MP3 gate."""
from __future__ import annotations

import wf_assets

from .deliver_media import MediaResult, draft_file, read_root
from .drafts import DraftError, sha256
from .speech import effective_rows, voice_logical
from .voice import FIXED_LINES


def compile_voices(source, store, changeset: dict) -> MediaResult:
    result = MediaResult()
    cid, code = changeset["characterId"], changeset["code"]
    for change in changeset["changes"]:
        if change["kind"] != "voice_line":
            continue
        voice = change["target"]["voice"]
        logical = voice_logical(code, voice)
        if len(change["files"]) != 1:
            raise DraftError("问题：语音草稿必须且只能含一个 MP3")
        entry = change["files"][0]
        if (entry["root"], entry["logical"], entry["encoding"]) != ("common", logical, "mp3"):
            raise DraftError("问题：语音草稿的路径、根或编码与目标不一致")
        before = read_root(source, "common", logical)
        if "characterCreate" in changeset and before is not None:
            raise DraftError(f"正式草稿的私有语音路径已占用：{logical}")
        if before is None and voice not in FIXED_LINES:
            if not any(len(row) == 5 and row[4] == voice for row in effective_rows(source, cid, changeset)):
                raise DraftError(f"问题：新音频没有对应的新增台词登记：{logical}")
        try:
            stored = draft_file(source, store, cid, entry)
        except DraftError as exc:
            raise DraftError(f"{logical}：{exc}") from (exc.__cause__ or exc)
        probe = wf_assets.mp3_probe(stored, 1023)
        if not probe["frames"] or probe["tail"] < 0:
            raise DraftError(f"{logical}：语音存储态音频帧不完整")
        if probe["srates"] != {44100} or probe["channels"] != {1}:
            raise DraftError(f"{logical}：语音必须为 44.1 kHz 单声道 MP3")
        result.members["common", logical] = stored
        result.assertions.append({"kind": "voice_line", "logical": logical,
                                  "before_sha256": sha256(before) if before is not None else None, "sha256": sha256(stored)})
        result.checks.append({"state": "满足", "code": "studio.voice.stored",
                              "message": f"{logical}：已登记路径、44.1 kHz 单声道、CBR 存储态与逐字节往返通过"})
    return result
