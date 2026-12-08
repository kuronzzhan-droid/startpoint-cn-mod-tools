"""Bind the boss workshop's native quest and phase keys to a DevRun candidate."""
from __future__ import annotations

from wf.boss import schema as s
from wf.boss.behavior_identity import STATES
from wf.boss.edit_state import BossEditState, BossInputDrift, digest
from wf.boss.identity import safe_id
from wf.boss.reader import BossReader
from wf.boss.scene_types import AQ, advent_quest_path
from wf.boss.stage_activity import latest_activity
from wf.boss.stage_practice import latest_practice
from wf.boss.stage_numbering import LIMITS

from .boss import BossRulesRejected, compile_stage_replay
from .devrun_base import open_unity_base
from .devrun_candidate import CompiledDevDraft, DevRunInputError

CATEGORIES = {"boss_battle": 2, "advent_event": 7, "practice": 15, "hard_multi": 26}
ENTRY_TABLES = {**s.QUEST_TABLES, "advent_event": AQ}
SHARED_ONLY = "共同决战仅支持校验和导出"


def _entry(kind, quest_id, path, row, *, phase_refs=()):
    logical = ENTRY_TABLES[kind]
    numeric_id = int(quest_id) if quest_id.isascii() and quest_id.isdigit() and len(quest_id) <= 10 else 0
    if not 1 <= numeric_id <= 2_147_483_647:
        raise DevRunInputError("副本 ID 必须是有效正整数", logical=logical, path=path)
    expected = path[-1] if kind == "practice" else s.cell(row, 0)
    if quest_id != expected or (kind == "advent_event" and list(advent_quest_path(quest_id)) != path):
        raise DevRunInputError("原生关卡叶与 quest ID 不一致", logical=logical, path=path)
    return {"selector": f"{kind}:{'/'.join(path)}", "kind": kind, "category": CATEGORIES[kind],
            "questId": numeric_id, "logical": logical, "path": path,
            "group": row[0] if kind == "practice" else "/".join(path[:-1]),
            "phaseRefs": list(phase_refs)}


def _phase_refs(checks):
    phase = next((check for check in reversed(checks) if check["rule"] == "boss.stage-phases"), None)
    if phase is None:
        return []
    if phase["kind"] == "standard":
        return [{"logical": s.STANDARD_BOSS, "path": [phase["enemyCode"], phase["band"]],
                 "resource": phase["esdl"]}]
    return [{"state": state, "logical": STATES, "path": [phase["routine"], *state.split("/")]}
            for state in phase["states"]]


def _stage_entry(state, checks, ids):
    activity = latest_activity(checks)
    selected = activity or latest_practice(checks)
    if selected is None:
        return None
    kind = "advent_event" if activity else "practice"
    logical, path = ENTRY_TABLES[kind], selected["path"]
    text = s.get_leaf(state.readonly_table(logical), path)
    rows = s.parse_rows(text) if isinstance(text, str) else []
    if len(rows) != 1 or not rows[0] or selected["questId"] != ids["quest"]:
        raise DevRunInputError("编译候选缺少唯一的原生关卡叶", logical=logical, path=path)
    entry = _entry(kind, ids["quest"], path, rows[0], phase_refs=_phase_refs(checks))
    if (selected["category"], selected["selector"]) != (entry["category"], entry["selector"]):
        raise DevRunInputError("入口编译结果与原生关卡身份冲突", logical=logical, path=path)
    return entry


def _compile_error(exc, quest):
    if isinstance(exc, BossInputDrift):
        path = [quest]
        if exc.logical == AQ:
            try:
                path = list(advent_quest_path(quest))
            except ValueError:
                pass
        return DevRunInputError(str(exc), logical=exc.logical, path=path, code="devrun_base_drift")
    if isinstance(exc, BossRulesRejected):
        check = next(check for check in reversed(exc.checks) if check["blocking"])
        logical = check.get("logical") or check.get("location")
        return DevRunInputError(check["message"], logical=logical, path=check.get("path") or [quest])
    return DevRunInputError(str(exc), path=[quest])


def compile_stage_dev_draft(app, subject_id, config):
    """Replay once with the same S01 assertions used by the delivery bridge."""
    quest = subject_id.removeprefix("stage:")
    if (not quest.isascii() or not quest.isdigit() or len(quest) > 9
            or not 1 <= int(quest) <= LIMITS["quest"]):
        raise DevRunInputError("副本草稿 ID 无效", path=[quest], code="devrun_invalid_quest")
    store = app.boss.store
    try:
        changeset = store.load(subject_id)
        if not changeset or not changeset["changes"]:
            raise DevRunInputError("找不到副本草稿", path=[quest])
        with open_unity_base(config, version=app.source.version) as base:
            state, checks, ids = compile_stage_replay(
                base, store, changeset, server_dir=app.server_dir, capture_base_inputs=True)
            entry = _stage_entry(state, checks, ids)
            saved_inputs = changeset["changes"][0]["params"]["inputs"]["client"]
            base_inputs = base.snapshot(state.original.keys() | saved_inputs.keys())
            for logical, match in base_inputs.items():
                expected = digest(state.original[logical]) if logical in state.original else saved_inputs[logical]
                if (match.sha256 if match else None) != expected:
                    raise BossInputDrift(logical)
            # Bind both whole-file reads and the merged-table probes used by allocation and shop checks.
            base.require_snapshot(state.effective_inputs)
            state.effective_inputs.update(base_inputs)
            candidate = CompiledDevDraft(
                "boss", subject_id, f"boss-{safe_id(subject_id)}", changeset["revision"],
                state.client, state.servers, {path: digest(state.server_original[path]) for path in state.servers},
                {path: digest(state.original[path]) for path in state.client if state.original[path] is not None},
                base.version, state.effective_inputs, entry=entry,
                server_inputs=state.snapshot()["server"],
            )
        if store.load(subject_id) != changeset:
            raise DevRunInputError("编译期间副本草稿已更新", path=[quest])
    except (BossRulesRejected, BossInputDrift, KeyError, OSError, TypeError) as exc:
        raise _compile_error(exc, quest) from exc
    except ValueError as exc:
        from .drafts import DraftError

        if isinstance(exc, DraftError):
            raise
        raise _compile_error(exc, quest) from exc
    return candidate


def legacy_entry(source, draft):
    """Read native identity through the compiled files, including newly cloned shared quests."""
    overlay = BossEditState(source)
    overlay.client.update(draft.members)
    quest = BossReader(overlay).find(draft.subject_id)
    return _entry(quest["kind"], quest["id"], quest["path"], quest["row"])


def require_trial_entry(draft, spec):
    """A stage draft can run only its compiled single-player entry."""
    entry = draft.entry
    if entry is None:
        if draft.kind == "boss" and draft.subject_id.startswith("stage:"):
            raise DevRunInputError("请先挂载练习或 Advent 单人入口", path=[draft.subject_id.split(":")[1]])
        return
    location = {"logical": entry["logical"], "path": entry["path"]}
    if entry["category"] == 26:
        raise DevRunInputError(SHARED_ONLY, code="devrun_shared_quest", **location)
    if (spec["quest_category"] != entry["category"]
            or (draft.subject_id.startswith("stage:") and spec["quest_id"] != entry["questId"])):
        raise DevRunInputError(f"试战规格与原生入口 {entry['selector']} 不一致",
                               code="devrun_quest_mismatch", **location)
