"""Paired Corridor runs using the C01 input lock and the C02 offline Node host."""
from collections import Counter, OrderedDict
from dataclasses import dataclass
import json
import threading

from . import jsonio
from .oracle import first_difference
from .runner import node
from .runner.inputs import InputError, vfs_member_hashes
from .simulation_process import RunProcess
from .simulation_request import SHA256, normalize
from .simulation_validation import validate_unity
from .source_map import load_rule_target, project_loaded_inputs
from .store import ConflictError


@dataclass(frozen=True)
class BattleEvidence:
    adapter_sha256: str
    # Trusted C11 results keyed by the exact ticket sha256 emitted by the rule host.
    results: dict[str, dict]


def _canonical(value):
    return json.dumps(value, sort_keys=True, allow_nan=False, ensure_ascii=True, separators=(",", ":")).encode("ascii")


def _hashes(inputs):
    return {key: jsonio.sha256(value) for key, value in sorted(inputs.items())}


def _checked_bundle(bundle, target, inputs, label, *, projected=None):
    expected = target.pin
    manifest = expected["data_files"].get("content_manifest")
    generated = {}
    version = expected["content_version"]
    if projected and manifest in projected:
        active = bundle.identity.get("flags", {}).get("ROGUE_CORRIDOR_CONTENT_ACTIVE", "").removeprefix("/wf/")
        generated = {key: projected[key] for key in (manifest, active) if key in projected}
        version = jsonio.parse(generated[manifest])["content_version"]
    if bundle.lane != "solo" or bundle.identity.get("profile") != expected["profile"] or (
        bundle.identity.get("content_version") != version
    ):
        raise InputError("SIMULATION_BUNDLE_IDENTITY", f"/{label}/identity")
    if label == "baseline" and bundle.rules_id != expected["rules_id"]:
        raise InputError("RULES_ID_MISMATCH", f"/{label}/rules_id",
                         expected=expected["rules_id"], actual=bundle.rules_id)
    for name, flag in expected["consumers"]["solo_vm"].get("flags", {}).items():
        if isinstance(flag, str) and bundle.identity.get("flags", {}).get(name) != flag:
            raise InputError("SIMULATION_BUNDLE_IDENTITY", f"/{label}/identity/flags/{name}")
    hashes = _hashes(inputs | generated)
    actual = vfs_member_hashes(bundle, hashes)
    for key, digest in hashes.items():
        if actual.get(key) != digest:
            raise InputError("SIMULATION_VFS_MISMATCH", f"/{label}/vfs/{key}", expected=digest, actual=actual.get(key))
    return {"rules_id": bundle.rules_id, "manifest_sha256": bundle.manifest_sha256,
            "content_version": bundle.identity["content_version"], "inputs_sha256": hashes,
            "runtime_sha256": jsonio.sha256(bundle.source_gzip), "vfs_sha256": jsonio.sha256(bundle.vfs_gzip),
            "profile": bundle.identity["profile"], "flags": bundle.identity["flags"]}


def _evidence(value):
    if not SHA256.fullmatch(value.adapter_sha256):
        raise InputError("INVALID_BATTLE_ADAPTER", "/battle_adapter")
    for key, row in value.results.items():
        if (not SHA256.fullmatch(key) or not isinstance(row, dict) or
                set(row) != {"is_accomplished", "reported_fallen", "statistics"} or
                type(row["is_accomplished"]) is not bool or type(row["reported_fallen"]) is not int or
                not isinstance(row["statistics"], dict)):
            raise InputError("INVALID_BATTLE_RESULT", f"/battle_adapter/{key}")
    return {"adapter_sha256": value.adapter_sha256, "results_sha256": jsonio.sha256(_canonical(value.results))}


def _run_seed(bundle, request, seed, evidence, process, runner):
    options = {key: value for key, value in request.items() if key not in ("revision", "seeds", "now_ms")}
    if evidence is not None:
        options["real_results"] = evidence.results
    case = {"id": f"simulate-run-{seed}", "seed": seed, "now_ms": request["now_ms"],
            "steps": [{"op": "simulate_run", "body": options}]}
    result = runner(bundle, case, execute=process.run)
    if result.get("identity") != bundle.identity:
        raise InputError("SIMULATION_RUNTIME_IDENTITY", "/runner/identity")
    row, = result["steps"]
    if "error" in row:
        raise InputError("SIMULATION_RULE_ERROR", "/runner", actual=row["error"])
    return row["value"]


def _chronology(run):
    steps = {row["step"]: {"operation": row} for row in run["steps"]}
    for group in ("path", "maps", "economy", "offers", "battles"):
        for row in run[group]:
            steps.setdefault(row["step"], {}).setdefault(group, []).append(row)
    return steps


def _difference(baseline, draft):
    left, right = _chronology(baseline), _chronology(draft)
    for step in sorted(left.keys() | right.keys()):
        diff = first_difference(left.get(step), right.get(step), f"/steps/{step}")
        if diff:
            return {"step": step, "pointer": diff.path, "baseline": diff.node, "draft": diff.quickjs}
    remaining = ("status", "stop", "floor", "cleared", "maps", "rejections", "unused_path")
    diff = first_difference({key: baseline[key] for key in remaining}, {key: draft[key] for key in remaining})
    return None if diff is None else {"step": None, "pointer": diff.path, "baseline": diff.node, "draft": diff.quickjs}


def _summary(runs, mode):
    frequencies = {key: Counter() for key in ("pool_frequency", "theme_frequency")}
    for run in runs:
        for key, counter in frequencies.items():
            counter.update(run[key])
    total = len(runs)
    cleared = sum(run["cleared"] for run in runs)
    result = {"seeds": total, "clears": cleared, "clear_rate": cleared / total if total else None,
              "floors": [run["floor"] for run in runs],
              "options_rejected": sum(len(run["rejections"]) for run in runs),
              **{key: dict(frequency) for key, frequency in frequencies.items()}}
    if mode == "real":
        stats = [battle["statistics"] for run in runs for battle in run["battles"] if "statistics" in battle]
        result["real_battle_statistics"] = {"count": len(stats),
                                             "clear_rate": sum(s["clear"] for s in stats) / len(stats) if stats else None}
    return result


class Simulation:
    def __init__(self, target, bundle_for_inputs, *, baseline_for_inputs=None, unity_for_inputs=None,
                 battle_evidence=None, runner=node.run, draft_projection=None):
        self.target = target
        self.bundle_for_inputs = bundle_for_inputs
        self.baseline_for_inputs = baseline_for_inputs or bundle_for_inputs
        self.unity_for_inputs = unity_for_inputs
        self.battle_evidence = battle_evidence
        self.runner = runner
        self.draft_projection = draft_projection
        self._cache = OrderedDict()
        self._lock = threading.Lock()

    def run(self, workspace, raw_request, *, process=None):
        request = normalize(raw_request)
        if workspace["revision"] != request["revision"]:
            raise ConflictError(f"工作区当前 revision {workspace['revision']}，请求基于 {request['revision']}")
        process = process or RunProcess()
        process.check()
        target = load_rule_target(self.target)
        draft_inputs = project_loaded_inputs(workspace, target)
        base_inputs = {key: target.raw_data[role] for role, key in target.pin["data_files"].items()}
        common = {"lane": "solo", "revision": request["revision"], "rule_target": target.pin}
        baseline = self.baseline_for_inputs(**common, inputs=base_inputs)
        process.check()
        if self.draft_projection:
            draft, projected = self.draft_projection(**common, inputs=draft_inputs)
        else:
            draft, projected = self.bundle_for_inputs(**common, inputs=draft_inputs), None
        bundles = {"baseline": _checked_bundle(baseline, target, base_inputs, "baseline"),
                   "draft": _checked_bundle(draft, target, draft_inputs, "draft", projected=projected)}
        shared = ("profile", "flags") if projected else ("profile", "flags", "content_version")
        if any(baseline.identity[key] != draft.identity[key] for key in shared) or (
            self.draft_projection and (baseline.rules_id != draft.rules_id or baseline.source_gzip != draft.source_gzip)
        ):
            raise InputError("SIMULATION_BUNDLE_IDENTITY", "/draft/identity")
        mode = request["battle_mode"]
        evidence = self.battle_evidence if mode == "real" else None
        unity = self.unity_for_inputs(**common, inputs=draft_inputs, baseline_inputs=base_inputs) if self.unity_for_inputs else None
        adapter = _evidence(evidence) if evidence is not None else None
        unity_key = None if unity is None else {"base": unity.base_sha256, "inputs": _hashes(unity.files),
                                              "validator": unity.wfcheck_command}
        key = jsonio.sha256(_canonical({"target": target.pin["identity"], "request": request, "bundles": bundles,
                                        "unity": unity_key, "adapter": adapter}))
        process.check()
        with self._lock:
            if key in self._cache:
                self._cache.move_to_end(key)
                return json.loads(self._cache[key]), True

        verification = validate_unity(unity, process)
        pairs = []
        if verification["status"] != "blocked":
            for seed in request["seeds"]:
                process.check()
                before = _run_seed(baseline, request, seed, evidence, process, self.runner)
                after = _run_seed(draft, request, seed, evidence, process, self.runner)
                pairs.append({"seed": seed, "baseline": before, "draft": after, "first_difference": _difference(before, after)})
        report = {"schema_version": 1, "revision": request["revision"], "target_identity": target.pin["identity"],
                  "request": request, "bundles": bundles, "cache_key": key, "engine": "c02_node",
                  "battle_source": mode, "battle_adapter": adapter, "unity_validation": verification, "pairs": pairs,
                  "summary": {side: _summary([pair[side] for pair in pairs], mode) for side in bundles}}
        process.check()
        with self._lock:
            self._cache[key] = _canonical(report)
            self._cache.move_to_end(key)
            if len(self._cache) > 8:
                self._cache.popitem(last=False)
        return report, False


if __name__ == "__main__":
    from .simulation_cli import main

    raise SystemExit(main())
