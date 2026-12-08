"""Frozen formal-character development inputs and same-seed result comparison."""
from dataclasses import dataclass
import json
from pathlib import Path
import re

from .drafts import DraftError, sha256


@dataclass(frozen=True)
class TrialBaseline:
    label: dict
    character: dict | None = None
    data_dir: Path | None = None


def frozen_root(config, draft_hash):
    if not re.fullmatch(r"[0-9a-f]{64}", draft_hash):
        raise DraftError("baselineDraftHash 必须是 SHA-256")
    root = (config.dev_data_root / "r").resolve()
    candidate = root / draft_hash[:24]
    if candidate.resolve() != candidate:
        raise DraftError("冻结候选目录越界")
    return candidate


def open_frozen(config, draft, draft_hash):
    from .devrun_candidate import manifest_hash

    root = frozen_root(config, draft_hash)
    data = root / "d"
    try:
        manifest = json.loads((root / "candidate.json").read_bytes())
        files = {path.relative_to(data).as_posix(): sha256(path.read_bytes())
                 for path in data.rglob("*") if path.is_file()}
    except (OSError, ValueError) as exc:
        raise DraftError("找不到可用的同角色冻结修订") from exc
    if (manifest_hash(manifest) != draft_hash or manifest["draft"] != draft.name
            or manifest["members"] != files or manifest["version"] != draft.base_version):
        raise DraftError("冻结修订的字节或基底版本已变化")
    if manifest["revision"] >= draft.revision:
        raise DraftError("对照需要同角色较早的冻结修订")
    # Shared release paths must still have the same K01 targets.
    current = draft.manifest()
    for key in ("unityPreimages", "baseInputs"):
        previous, latest = manifest[key], current[key]
        if any(previous[name] != latest[name] for name in previous.keys() & latest.keys()):
            raise DraftError("冻结修订的基底前像已变化")
    return TrialBaseline({"kind": "draft", "draftHash": draft_hash, "revision": manifest["revision"],
                          "characterId": draft.subject_id}, manifest["trial"]["character"], data)


def formal_baseline(app, cfg, draft, spec, baseline_dir, baseline_hash, baseline_character):
    from .devrun_character import baseline_spec, reference_character, require_character

    cid = draft.subject_id
    require_character(spec, cid)
    if baseline_hash and baseline_character:
        raise DraftError("只能指定一个对照基线")
    if baseline_dir not in (None, "", "default"):
        raise DraftError("正式角色请用冻结修订或指定母本作为基线")
    if baseline_hash:
        return open_frozen(cfg, draft, baseline_hash)
    if baseline_character:
        if baseline_character == cid:
            raise DraftError("请选择已经存在的母本角色")
        reference = reference_character(app, cfg, baseline_character)
        # The explicit donor may only occupy the selected candidate's slot.
        require_character(baseline_spec(spec, draft.trial["character"], reference), baseline_character)
        return TrialBaseline({"kind": "reference", "characterId": baseline_character}, reference)
    return TrialBaseline({"kind": "absent", "characterId": cid})


def compare_runs(payload, baseline):
    def delta(metric, stat):
        after = (payload.get("summary") or {}).get(metric)
        before = (baseline.get("summary") or {}).get(metric)
        if stat is not None:
            after = after.get(stat) if isinstance(after, dict) else None
            before = before.get(stat) if isinstance(before, dict) else None
        return after - before if isinstance(after, (int, float)) and isinstance(before, (int, float)) else None

    payload.update(
        ok=bool(payload.get("ok") and baseline.get("ok")),
        baseline_runs=baseline.get("runs"),
        baseline_summary=baseline.get("summary"),
        comparison={
            "clearRateDelta": delta("clearRate", None),
            "clearTimeMeanDelta": delta("clearTime", "mean"),
            "clearTimeMedianDelta": delta("clearTime", "median"),
            "clearTimeWorstDelta": delta("clearTime", "worst"),
            "totalDamageMeanDelta": delta("totalDamage", "mean"),
            "damageTakenMeanDelta": delta("damageTaken", "mean"),
            "deathCountMeanDelta": delta("deathCount", "mean"),
        },
    )
    if not baseline.get("runs") and not baseline.get("ok"):
        payload["baselineError"] = baseline.get("message") or baseline.get("error")
