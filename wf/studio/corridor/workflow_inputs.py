"""Local, explicitly reviewed C01/C02 inputs for the Studio workflow."""
from dataclasses import dataclass

from wf.view.safety import local_output

from . import jsonio
from .export_bundle import BundleProjection
from .layout import RuleTarget
from .pool_rules import PreviewEngines
from .runner.inputs import read_bundle
from .runner.quickjs import QuickJs
from .simulation import Simulation
from .simulation_validation import UnityChanges
from .source_map import load_rule_target


@dataclass(frozen=True)
class WorkflowInputs:
    target: RuleTarget
    bundles: dict
    preview: PreviewEngines | None
    simulation: Simulation | None
    export_options: dict


def load_workflow(path):
    config = jsonio.read_json(path)
    source = config["target"]
    root = (path.parent / source["root"]).resolve()

    def input_path(key):
        path = (root / key).resolve()
        if not path.is_relative_to(root):
            raise LookupError(key)
        return path

    def local(name):
        return (path.parent / name).resolve()

    target = RuleTarget(local(source["rules_lock"]), local(source["metadata"]), input_path)
    locked = load_rule_target(target)
    bundles = {}
    for lane, name in config.get("bundles", {}).items():
        if lane not in ("solo", "room"):
            raise ValueError("bundles 只接受 solo 和 room")
        consumer = locked.pin["consumers"][f"{lane}_vm"]
        bundles[lane] = read_bundle(local(name), manifest_sha256=consumer["package_sha256"], lane=lane,
                                    rules_id=locked.pin["rules_id"], profile=locked.pin["profile"],
                                    flags=consumer["flags"])

    def projection(*, lane, revision, rule_target, inputs):
        return BundleProjection(bundles, locked.files).project(lane, rule_target, inputs)

    def bundle(**kwargs):
        return projection(**kwargs)[0]

    def unity_changes(**_):
        spec = config.get("unity")
        if spec is None:
            return None
        files = {key: local(filename).read_bytes() for key, filename in spec["files"].items()}
        scratch = local_output(local(spec["scratch"]))
        if files:
            scratch.mkdir(parents=True, exist_ok=True)
        return UnityChanges(spec["base_sha256"], files, tuple(spec["wfcheck_command"]), scratch)

    quickjs = config.get("quickjs")
    preview = (PreviewEngines(QuickJs(local(quickjs["dll_path"]), dll_sha256=quickjs["dll_sha256"]),
                              bundle, project_bundle=projection) if quickjs and bundles else None)
    simulation = (Simulation(target, bundle, unity_for_inputs=unity_changes, draft_projection=projection)
                  if "solo" in bundles else None)
    export_options = {key: config[key] for key in ("client_bindings", "client_path", "certificate_key")
                      if key in config}
    return WorkflowInputs(target, bundles, preview, simulation, export_options)
