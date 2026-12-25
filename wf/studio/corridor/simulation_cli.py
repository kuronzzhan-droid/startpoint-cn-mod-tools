"""Local simulate-run entry point with explicit, pinned input artifacts."""
from argparse import ArgumentParser
from pathlib import Path
from subprocess import TimeoutExpired
import sys

from . import jsonio
from .layout import RuleTarget
from .runner.inputs import InputError, read_bundle
from .simulation import BattleEvidence, Simulation, _canonical
from .simulation_validation import UnityChanges
from .source_map import RuleSourceError
from .store import ConflictError


def _engine(config, root):
    def local(name):
        return root / name

    source = config["target"]
    target_root = local(source["root"]).resolve()

    def resolve_input(key):
        file = (target_root / key).resolve()
        if not file.is_relative_to(target_root):
            raise LookupError(key)
        return file

    target = RuleTarget(local(source["rules_lock"]), local(source["metadata"]), resolve_input)
    baseline, draft = (read_bundle(lane="solo", **{**config[side], "manifest_path": local(config[side]["manifest_path"])})
                       for side in ("baseline", "draft"))

    def unity_for_inputs(**_):
        unity = config.get("unity")
        if unity is None:
            return None
        changes = {key: local(filename).read_bytes() for key, filename in unity["files"].items()}
        return UnityChanges(unity["base_sha256"], changes, tuple(unity["wfcheck_command"]), local(unity["scratch"]))

    adapter = config.get("battle_adapter")
    evidence = BattleEvidence(adapter["sha256"], jsonio.read_json(local(adapter["results"]))) if adapter else None
    return Simulation(target, lambda **_: draft, baseline_for_inputs=lambda **_: baseline,
                      unity_for_inputs=unity_for_inputs, battle_evidence=evidence)


def main(argv=None):
    parser = ArgumentParser(prog="python -m wf.studio.corridor.simulation")
    command = parser.add_subparsers(dest="command", required=True).add_parser("simulate-run")
    for name in ("lock", "workspace", "request"):
        command.add_argument(f"--{name}", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        service = _engine(jsonio.read_json(args.lock), args.lock.resolve().parent)
        report, _ = service.run(jsonio.read_json(args.workspace), jsonio.read_json(args.request))
    except InputError as error:
        sys.stderr.buffer.write(_canonical(error.as_dict()) + b"\n")
        return 2
    except (ConflictError, KeyError, OSError, RuleSourceError, RuntimeError, TimeoutExpired, TypeError, ValueError) as error:
        sys.stderr.buffer.write(_canonical({"error": str(error)}) + b"\n")
        return 2
    sys.stdout.buffer.write(_canonical(report) + b"\n")
    stopped = {"rule_rejected", "rule_state_missing", "no_action", "choices_exhausted", "battle_adapter_required"}
    return int(report["unity_validation"]["status"] == "blocked" or any(
        pair[side]["stop"] in stopped for pair in report["pairs"] for side in ("baseline", "draft")
    ))
