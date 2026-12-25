"""Compare deterministic Corridor scripts in Node V8 and the PC QuickJS runtime."""
from dataclasses import asdict, dataclass
import math
from subprocess import TimeoutExpired

from .jsonio import sha256
from .runner import node
from .runner.inputs import InputError
from .runner.protocol import encode

_SAFE_INTEGER = 2**53 - 1
_MISSING = object()


@dataclass(frozen=True)
class Difference:
    path: str
    node: object
    quickjs: object
    missing: str | None = None


def _child(path, member):
    escaped = str(member).replace("~", "~0").replace("/", "~1")
    return f"{path}/{escaped}"


def first_difference(left, right, path=""):
    """Find the first canonical JSON mismatch. Object order and numeric spelling are immaterial."""
    if left is _MISSING:
        return Difference(path, None, right, "node")
    if right is _MISSING:
        return Difference(path, left, None, "quickjs")
    if isinstance(left, dict) and isinstance(right, dict):
        for key in sorted(left.keys() | right.keys(), key=lambda s: s.encode("utf-16-be", "surrogatepass")):
            diff = first_difference(left.get(key, _MISSING), right.get(key, _MISSING), _child(path, key))
            if diff is not None:
                return diff
        return None
    if isinstance(left, list) and isinstance(right, list):
        for index in range(max(len(left), len(right))):
            a = left[index] if index < len(left) else _MISSING
            b = right[index] if index < len(right) else _MISSING
            diff = first_difference(a, b, _child(path, index))
            if diff is not None:
                return diff
        return None
    numeric = type(left) in (int, float) and type(right) in (int, float)
    if (numeric or type(left) is type(right)) and left == right:
        return None
    return Difference(path, left, right)


def _check_numbers(value, path=""):
    if type(value) is int and abs(value) > _SAFE_INTEGER:
        raise InputError("USE_DECIMAL_STRING", path, actual=str(value))
    if isinstance(value, float) and (not math.isfinite(value) or
                                     (value.is_integer() and abs(value) > _SAFE_INTEGER)):
        raise InputError("USE_DECIMAL_STRING", path, actual=str(value))
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise InputError("INVALID_JSON_KEY", path)
            _check_numbers(item, _child(path, key))
    if isinstance(value, list):
        for index, item in enumerate(value):
            _check_numbers(item, _child(path, index))
    elif value is not None and not isinstance(value, (dict, str, bool, int, float)):
        raise InputError("INVALID_JSON", path)


def _validate(case, lane):
    if not isinstance(case, dict) or not isinstance(case.get("id"), str) or not case["id"]:
        raise InputError("INVALID_SCRIPT", "/case/id")
    for key, start, limit in (("seed", 0, 2**32 - 1), ("now_ms", 1, 8640000000000000)):
        if type(case.get(key)) is not int or not start <= case[key] <= limit:
            raise InputError("INVALID_SCRIPT", f"/case/{key}")
    if not isinstance(case.get("steps"), list) or not case["steps"]:
        raise InputError("INVALID_SCRIPT", "/case/steps")
    for index, step in enumerate(case["steps"]):
        pointer = f"/case/steps/{index}"
        if (not isinstance(step, dict) or not isinstance(step.get("op"), str) or not step["op"] or
                not isinstance(step.get("body", {}), dict)):
            raise InputError("INVALID_SCRIPT", pointer)
        op = step["op"]
        if (op in {"init", "oracle_run", "mem_stats"} or
                (lane == "solo" and op.startswith("room_")) or
                (lane == "room" and not op.startswith("room_"))):
            raise InputError("INVALID_OPERATION", pointer + "/op", actual=op)
        if "expect_error" in step and (not isinstance(step["expect_error"], str) or not step["expect_error"]):
            raise InputError("INVALID_SCRIPT", pointer + "/expect_error")
    _check_numbers(case, "/case")
    try:
        encode(case)
    except (TypeError, ValueError) as error:
        raise InputError("INVALID_JSON", "/case") from error


def _runtime_result(result, expected, engine):
    if not isinstance(result, dict):
        return dict(engine=engine, code="INVALID_RUNNER_RESPONSE", path="")
    diff = first_difference(expected, result.get("identity", _MISSING), "/identity")
    if diff is not None:
        return dict(engine=engine, code="ENVIRONMENT_MISMATCH", path=diff.path,
                    expected=diff.node, actual=diff.quickjs)
    if not isinstance(result.get("steps"), list):
        return dict(engine=engine, code="INVALID_RUNNER_RESPONSE", path="/steps")
    return None


def _check_errors(case, rows):
    for i, (step, row) in enumerate(zip(case["steps"], rows)):
        error = row.get("error")
        code = (error.get("code") or error.get("message")) if isinstance(error, dict) else error
        expected = step.get("expect_error")
        if code != expected or (error is not None and expected is None):
            yield dict(code="UNEXPECTED_RULE_OUTCOME", path=f"/steps/{i}/error", expected=expected, actual=error)


def compare_case(bundle, case, quickjs, *, node_runner=node.run):
    """Return a JSON-ready verdict and one trace on success; retain the first difference on drift."""
    _validate(case, bundle.lane)
    report = dict(case=case["id"], lane=bundle.lane, rules_id=bundle.rules_id,
                  manifest_sha256=bundle.manifest_sha256, matched=False)
    outputs = {}
    issues = []
    for name, run in (("node", node_runner), ("quickjs", quickjs.run)):
        try:
            outputs[name] = run(bundle, case)
            issue = _runtime_result(outputs[name], bundle.identity, name)
            if issue is not None:
                issues.append(issue)
        except (OSError, RuntimeError, TimeoutExpired, ValueError) as error:
            issues.append(dict(engine=name, code="RUNNER_FAILED", path="", message=str(error)))
    if issues:
        return dict(report, issues=issues)
    left, right = outputs["node"]["steps"], outputs["quickjs"]["steps"]
    diff = first_difference(left, right, "/steps")
    if diff is not None:
        return dict(report, difference=asdict(diff))
    if len(left) != len(case["steps"]) or any(not isinstance(row, dict) or row.get("op") != step["op"]
                                             for step, row in zip(case["steps"], left)):
        return dict(report, issues=[dict(code="INVALID_RUNNER_RESPONSE", path="/steps")])
    issues = list(_check_errors(case, left))
    return dict(report, matched=not issues, issues=issues, steps=left)


def compare_draft(workspace, target, case, quickjs, *, bundle_for_inputs, project_inputs=None,
                  node_runner=node.run):
    """Pass a single C01 projection to the caller's reviewed bundle adapter."""
    if project_inputs is None:
        from .source_map import project_effective_inputs
        project_inputs = project_effective_inputs

    revision = workspace["revision"]
    pin = workspace["source"]["rule_target"]
    identity = pin["identity"]
    raw = project_inputs(workspace, target)
    input_hashes = {key: sha256(data) for key, data in sorted(raw.items())}
    if workspace["revision"] != revision or workspace["source"]["rule_target"]["identity"] != identity:
        raise InputError("STALE_DRAFT", "/revision", expected=revision, actual=workspace["revision"])
    bundle = bundle_for_inputs(revision=revision, rule_target=pin, inputs=raw)
    for field, actual in (("rules_id", bundle.rules_id), ("profile", bundle.identity["profile"])):
        if actual != pin[field]:
            raise InputError("DRAFT_BUNDLE_MISMATCH", f"/identity/{field}", expected=pin[field], actual=actual)
    report = compare_case(bundle, case, quickjs, node_runner=node_runner)
    return dict(report, revision=revision, rule_target_identity=identity, effective_input_sha256=input_hashes)
