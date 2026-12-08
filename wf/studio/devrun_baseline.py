"""Resolve a simulation comparison before invoking P3."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from hashlib import file_digest
from pathlib import Path
import re
from zipfile import BadZipFile, ZipFile

from wf.boss.scene_types import AQ
from wf.boss.schema import QUEST_TABLES

from .devrun_candidate import has_unity_base, manifest_hash
from .drafts import DraftError

QUEST_TABLE = {
    2: (QUEST_TABLES["boss_battle"], "BossBattleQuestTable"),
    7: (AQ, "AdventEventQuestTable"),
    15: (QUEST_TABLES["practice"], "PracticeQuestTable"),
}
QUEST_ALIASES = {"boss": 2, "bossbattle": 2, "bossbattlequest": 2,
                 "advent": 7, "adventevent": 7, "adventeventquest": 7,
                 "practice": 15, "practicequest": 15, "hardmulti": 26, "hardmultievent": 26,
                 "hardmultieventquest": 26}


def quest_category(value):
    text = str(value).strip()
    if re.fullmatch(r"[0-9]{1,10}", text):
        return int(text)
    key = re.sub(r"[-_]", "", text).lower()
    return QUEST_ALIASES.get(key, value)


@dataclass(frozen=True)
class QuestBaseline:
    label: dict
    directory: str | None = None
    reference: dict | None = None
    inputs: dict = field(default_factory=dict)
    directory_sha256: str | None = None

    def cache_identity(self):
        return {**self.label, "directory": self.directory, "directorySha256": self.directory_sha256,
                "inputs": {key: asdict(match) if match else None
                           for key, match in self.inputs.items()}}


def directory_digest(directory):
    """Track bytes in an explicitly supplied P3 comparison directory."""
    root = Path(directory)
    files = {}
    try:
        for path in sorted(root.rglob("*")):
            if path.is_file():
                if not path.resolve().is_relative_to(root):
                    raise DraftError(f"对照基底文件越界：{path.relative_to(root)}")
                with path.open("rb") as stream:
                    files[path.relative_to(root).as_posix()] = file_digest(stream, "sha256").hexdigest()
    except OSError as exc:
        raise DraftError(f"无法读取对照基底目录：{root}") from exc
    bundle = root / "bundle.zip"
    if bundle.exists():
        try:
            with ZipFile(bundle) as archive:
                if not any(name.startswith(("production/", "production_en/")) and not name.endswith("/")
                           for name in archive.namelist()):
                    raise DraftError(f"对照基底归档缺少数据：{bundle}")
        except BadZipFile as exc:
            raise DraftError(f"对照基底归档无效：{bundle}") from exc
    elif (root / "production").is_dir():
        if not any(path.startswith("production/") for path in files):
            raise DraftError(f"对照基底 store 缺少数据：{root}")
    elif not any(path.startswith(("master/", "battle/", "character/", "action/")) for path in files):
        raise DraftError(f"对照基底目录缺少逻辑数据：{root}")
    return manifest_hash(files)


def resolve_baseline(config, spec, baseline_dir, baseline_quest):
    category = quest_category(spec["quest_category"])
    qid = spec["quest_id"]
    directory = (baseline_dir if baseline_dir is not None else "default").strip()
    if directory.lower() in ("", "none"):
        if baseline_quest is not None:
            raise DraftError("指定参考关时须使用默认对照基底")
        return QuestBaseline({"kind": "disabled", "questCategory": category, "questId": qid})

    if directory.lower() != "default":
        if baseline_quest is not None:
            raise DraftError("参考关当前使用默认对照基底")
        path = Path(directory).resolve()
        if not path.is_dir():
            raise DraftError(f"对照基底目录不存在：{path}")
        # P3 also accepts an overlay of loose logical files. Its run must succeed.
        return QuestBaseline({"kind": "explicit", "questCategory": category, "questId": qid,
                              "directory": str(path)}, str(path),
                             directory_sha256=directory_digest(path))

    selected = spec if baseline_quest is None else baseline_quest
    ref_category = quest_category(selected["quest_category"])
    ref_id = selected["quest_id"]
    label = {"kind": "same" if baseline_quest is None else "reference",
             "questCategory": ref_category, "questId": ref_id}
    inputs = {}
    if ref_category in QUEST_TABLE and has_unity_base(config):
        from .devrun_base import open_unity_base

        logical, compat = QUEST_TABLE[ref_category]
        with open_unity_base(config) as base:
            inputs = base.tables.snapshot(logical, compat_name=compat)
            table = base.tables.read(logical, compat_name=compat)
            base.require_snapshot(inputs)
        if table is None or not table.rows and table.leaf is not None:
            raise DraftError(f"对照基底缺少有效关卡表：{logical}")
        if str(ref_id) not in table.rows:
            if baseline_quest is not None:
                raise DraftError(f"对照基底缺少参考关：{logical}#{ref_id}")
            return QuestBaseline({**label, "kind": "absent"}, inputs=inputs)
    if baseline_quest is not None:
        return QuestBaseline(label, reference=baseline_quest, inputs=inputs)
    return QuestBaseline(label, "default", inputs=inputs)


def require_baseline_current(config, baseline):
    if baseline.inputs:
        from .devrun_base import open_unity_base

        with open_unity_base(config) as base:
            base.require_snapshot(baseline.inputs)
    if baseline.directory_sha256 and directory_digest(baseline.directory) != baseline.directory_sha256:
        raise DraftError("对照基底目录内容已变化，请重新预演")


_COMPARISON = {
    "clearRateDelta": ("clearRate", None),
    "clearTimeMeanDelta": ("clearTime", "mean"),
    "clearTimeMedianDelta": ("clearTime", "median"),
    "clearTimeWorstDelta": ("clearTime", "worst"),
    "totalDamageMeanDelta": ("totalDamage", "mean"),
    "damageTakenMeanDelta": ("damageTaken", "mean"),
    "deathCountMeanDelta": ("deathCount", "mean"),
}


def compare_reference(payload, reference):
    after, before = payload.get("summary") or {}, reference.get("summary") or {}

    def delta(metric, stat):
        current, previous = after.get(metric), before.get(metric)
        if stat is not None:
            current = current.get(stat) if isinstance(current, dict) else None
            previous = previous.get(stat) if isinstance(previous, dict) else None
        if isinstance(current, (int, float)) and isinstance(previous, (int, float)):
            return current - previous
        return None

    payload.update(ok=bool(payload.get("ok") and reference.get("ok")),
                   baseline_runs=reference.get("runs"), baseline_summary=reference.get("summary"),
                   comparison={key: delta(*value) for key, value in _COMPARISON.items()})
    if not reference.get("ok"):
        payload["baselineError"] = reference.get("message") or reference.get("error")


def annotate_baseline(payload, baseline):
    """Keep diagnostics and candidate results, without deltas against failed reference runs."""
    payload["baseline"] = dict(baseline.label)
    failed = next((run["exception"] for run in payload.get("baseline_runs") or []
                   if run.get("exception")), None)
    if failed or payload.get("baselineError"):
        payload["baseline"]["kind"] = "invalid"
        payload["baselineError"] = str(failed or payload["baselineError"]).splitlines()[0]
        payload["baseline_summary"] = None
        payload["comparison"] = None
        payload["ok"] = False
