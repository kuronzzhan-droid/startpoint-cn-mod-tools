"""Edit draft-owned speech rows while preserving unrelated orderedmap leaves."""
from __future__ import annotations

import re

import wf_mod_tool as core

from .clone_tables import leaf, validate_speech
from .deliver_media import MediaResult, read_root
from .drafts import DraftError, sha256, validate

LOGICAL = "master/character/character_speech.orderedmap"


def additions(draft):
    changes = [c for c in (draft or {}).get("changes", []) if c["kind"] == "speech_rows"]
    if len(changes) > 1:
        raise DraftError("新增台词草稿重复")
    return changes[0] if changes else None


def voice_logical(code, voice):
    if voice.startswith("character/") or not re.fullmatch(r"[a-z0-9_]+(?:/[a-z0-9_]+)+", voice):
        raise DraftError(f"语音相对路径无效：{voice!r}")
    return f"character/{code}/voice/{voice}.mp3"


def baseline_rows(source, cid):
    if hasattr(source, "table"):
        original = source.table(LOGICAL).get(cid)
    else:
        # Media compilers also accept root-only sources without a table cache.
        raw = read_root(source, "common", LOGICAL)
        entries = core.read_orderedmap_file_from_bytes(raw) if raw is not None else {}
        original = core.read_csv_lines(entries[cid]) if cid in entries else None
    return [list(row) for row in original] if original is not None else None


def effective_rows(source, cid, draft):
    change = additions(draft)
    return (baseline_rows(source, cid) or []) + (change["params"]["rows"] if change else [])


def speech_code(ops, cid, draft):
    if draft and "characterCreate" in draft:
        if draft["characterId"] != cid or draft["baseView"] != ops.source.version:
            raise DraftError(f"角色 {cid} 的正式草稿身份或基线不一致")
        return draft["code"]
    return ops.character(cid)["code"]


def guard_revert(draft, removed, baseline=None, *, retained=()):
    """Keep speech registrations while uploaded audio still depends on them.

    API callers provide baseline registrations. Offline CLI reverts have no
    source: without baseline audio bytes, conservatively require audio removal
    first instead of deleting potentially shared uploads.
    """
    from .voice import FIXED_LINES
    voices = {r[4] for c in removed if c["kind"] == "speech_rows" for r in c["params"]["rows"]}
    voices.difference_update(r[4] for r in retained)
    voices.difference_update(FIXED_LINES)
    if baseline is not None:
        voices.difference_update(baseline)
    dependent = [c["target"]["voice"] for c in draft["changes"] if c["kind"] == "voice_line"
                 and c["target"]["voice"] in voices
                 and (baseline is not None or not c["files"][0].get("base", {}).get("sha256"))]
    if dependent:
        raise DraftError("请先撤销依赖新增台词的音频，再撤销台词：" + "、".join(dependent))


def coverage(rows):
    try:
        validate_speech(rows)
    except DraftError as exc:
        return [{"level": "error", "code": "speech.home_states", "message": str(exc)}]
    return []


def _check_rows(cid, original, added, *, formal):
    if formal and original is not None:
        raise DraftError(f"{LOGICAL} 角色 {cid} 的原生键已占用")
    existing = original or []
    seen = {tuple(row): number for number, row in enumerate(existing, 1)}
    for number, row in enumerate(added, len(existing) + 1):
        key = tuple(row)
        if key in seen:
            raise DraftError(f"{LOGICAL} 角色 {cid} 第 {number} 行重复（与第 {seen[key]} 行相同）")
        seen[key] = number


def append(ops, cid, request):
    """Add rows or replace one 1-based draft row guarded by the speech change ID."""
    from .character_clone import ops_for

    validate(request, "speechRequest")
    with ops.store.transaction():
        bound = ops_for(ops, cid)
        draft = bound.store.load(cid)
        code = speech_code(bound, cid, draft)
        for number, row in enumerate(request["rows"], 1):
            if row[4] != "(None)":
                try:
                    voice_logical(code, row[4])
                except DraftError as exc:
                    raise DraftError(f"rows/{number - 1}/4：{exc}") from exc
        previous = additions(draft)
        raw = read_root(bound.source, "common", LOGICAL)
        digest = sha256(raw) if raw is not None else None
        if previous and previous["params"]["beforeSha256"] != digest:
            raise DraftError(f"{LOGICAL} 角色 {cid} 台词表旧值断言失败，请重建台词草稿")
        original = baseline_rows(bound.source, cid)
        rows = list(previous["params"]["rows"]) if previous else []
        replacement = request.get("replace")
        if replacement:
            index = replacement["row"] - 1
            if not previous or replacement["changeId"] != previous["id"] or index >= len(rows):
                raise DraftError(f"草稿台词第 {index + 1} 行已变化或不属于草稿，请重新读取")
            rows[index] = request["rows"][0]
        else:
            rows.extend(request["rows"])
        formal = bool(draft and "characterCreate" in draft)
        _check_rows(cid, original, rows, formal=formal)
        if replacement:
            baseline = {r[4] for r in original or [] if len(r) == 5}
            guard_revert(draft, [previous], baseline, retained=rows)
        pending = [{"logical": LOGICAL, "reason": "五列台词；交付时复核主页两态与音频"}]
        if formal:
            for voice in sorted({row[4] for row in rows} - {"(None)"}):
                logical = voice_logical(code, voice)
                if read_root(bound.source, "common", logical) is not None:
                    raise DraftError(f"正式草稿的私有语音路径已占用：{logical}")
                pending.append({"logical": logical, "reason": "正式草稿私有语音"})
        built = {"title": f"新增台词（{len(rows)} 行）", "target": {"character": cid},
                 "params": {"rows": rows, "beforeSha256": digest}, "files": [],
                 "pending": pending, "checks": coverage((original or []) + rows)}
        return bound._commit(cid, code, "speech_rows", built)


def compile_speech(source, store, draft):
    result = MediaResult()
    change = additions(draft)
    formal = "characterCreate" in draft
    if not change:
        if formal:
            raise DraftError(f"{LOGICAL} 角色 {draft['characterId']} 缺少正式草稿台词")
        return result
    validate(change, "change")
    cid, code = draft["characterId"], draft["code"]
    if change["target"]["character"] != cid:
        raise DraftError("台词目标与角色不一致")
    raw = read_root(source, "common", LOGICAL)
    digest = sha256(raw) if raw is not None else None
    if digest != change["params"]["beforeSha256"]:
        raise DraftError("台词表旧值断言失败")
    original = baseline_rows(source, cid)
    added = change["params"]["rows"]
    _check_rows(cid, original, added, formal=formal)
    rows = (original or []) + added
    validate_speech(rows)
    # Audio additions must be provided by the ordinary voice compiler (same format gate).
    audio = {c["target"]["voice"] for c in draft["changes"] if c["kind"] == "voice_line"}
    for number, row in enumerate(added, len(original or []) + 1):
        voice = row[4]
        if voice == "(None)":
            continue
        logical = voice_logical(code, voice)
        before = read_root(source, "common", logical)
        if formal and before is not None:
            raise DraftError(f"{LOGICAL} 角色 {cid} 第 {number} 行的私有语音路径已占用：{logical}")
        if voice not in audio and before is None:
            raise DraftError(f"{LOGICAL} 角色 {cid} 第 {number} 行缺少音频：{logical}；请上传或使用 (None)")
    if raw is None:
        from pathlib import Path
        table = core.OrderedMap(LOGICAL, [], [], Path("speech"))
    else:
        table = core.read_orderedmap_raw_rows_from_bytes(raw, LOGICAL)
    if cid in table.keys:
        table.rows[table.keys.index(cid)] = leaf(rows)
    else:
        table.keys.append(cid)
        table.rows.append(leaf(rows))
    compiled = core.build_orderedmap_raw_rows(table)
    result.members["common", LOGICAL] = compiled
    result.assertions.append({"kind": "speech_rows", "character": cid,
                              "before_sha256": digest, "sha256": sha256(compiled)})
    result.checks.append({"state": "满足", "code": "studio.speech.home_states",
                          "message": "新增台词五列、单路径、主页两态、入队、一级进化台词及音频引用复核通过"})
    return result
