"""Read and reconcile an explicit, read-only corridor rule target."""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import file_digest
import json
import re

from . import jsonio
from .diff import pointer_diff
from .layout import RuleTarget
from .source_fields import CONSUMERS, DATA_FILES, FIELDS

_SHA256 = re.compile(r"[0-9a-f]{64}")


class RuleSourceError(ValueError):
    def __init__(self, code: str, message: str, pointer: str = "/source/rule_target"):
        super().__init__(message)
        self.code = code
        self.pointer = pointer


@dataclass(frozen=True)
class LoadedRuleTarget:
    pin: dict
    files: dict[str, str]
    data: dict
    raw_data: dict[str, bytes]


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"JSON 键重复：{key}")
        result[key] = value
    return result


def _reject_constant(value):
    raise ValueError(f"非法 JSON 数值：{value}")


def _parse(raw, label):
    try:
        return json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_object, parse_constant=_reject_constant)
    except ValueError as exc:
        raise RuleSourceError("invalid_json", f"{label}：{exc}") from exc


def _read_document(path, label):
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise RuleSourceError("missing_input", f"无法读取 {label}") from exc
    return _parse(raw, label)


def _valid_key(key):
    return (not re.search(r'[\\:\x00-\x1f]', key)
            and all(part and part not in (".", "..") and not part.endswith((".", " ")) for part in key.split("/")))


def _locked_bytes(source, files, data_keys):
    raw_data = {}
    for key, expected in sorted(files.items()):
        try:
            path = source.resolve_input(key)
            with path.open("rb") as handle:
                if key in data_keys:
                    raw = handle.read()
                    actual = jsonio.sha256(raw)
                    raw_data[data_keys[key]] = raw
                else:
                    actual = file_digest(handle, "sha256").hexdigest()
        except (LookupError, OSError) as exc:
            kind = "missing_module" if key.endswith((".js", ".cjs", ".mjs")) else "missing_input"
            raise RuleSourceError(kind, f"缺少锁定输入：{key}") from exc
        if actual != expected:
            raise RuleSourceError("hash_mismatch", f"SHA-256 不符：{key}（期望 {expected}，读到 {actual}）")
    return raw_data


def load_rule_target(source: RuleTarget) -> LoadedRuleTarget:
    """Consume rule_inputs.py's flat lock and the corresponding reviewed metadata.

    All files are rechecked on each read. In particular, the bytes retained for
    editing are the very bytes hashed in this call.
    """
    from .validate import contract_errors

    files = _read_document(source.rules_lock, "规则输入锁")
    if not isinstance(files, dict) or not files or any(
        not _valid_key(key) or not isinstance(value, str) or not _SHA256.fullmatch(value)
        for key, value in files.items()
    ):
        raise RuleSourceError("invalid_lock", "规则输入锁必须是非空的相对逻辑路径到 SHA-256 的映射")
    # rule_inputs.lock_id uses Python's default ensure_ascii=True.
    rules_id = jsonio.sha256(json.dumps(files, sort_keys=True, separators=(",", ":")).encode("utf-8"))
    metadata = _read_document(source.metadata, "规则目标元数据")
    errors = contract_errors(metadata, "ruleTargetMetadata")
    if errors:
        raise RuleSourceError("invalid_metadata", f"规则目标元数据：{errors[0]['pointer']} {errors[0]['message']}")
    if metadata["rules_id"] != rules_id:
        raise RuleSourceError("rules_id_mismatch", "规则目标的 rules_id 与输入锁不符")
    for consumer, package in metadata["consumers"].items():
        if package["rules_id"] != rules_id:
            raise RuleSourceError("rules_id_mismatch", f"{consumer} 包的 rules_id 与输入锁不符")

    data_keys = {}
    for role, key in metadata["data_files"].items():
        suffix = DATA_FILES.get(role)
        if suffix is None or (key != suffix and not key.endswith("/" + suffix)):
            raise RuleSourceError("invalid_metadata", f"数据角色 {role} 的路径不符：{key}")
        if key not in files:
            raise RuleSourceError("missing_input", f"有效数据未锁定：{key}")
        if key in data_keys:
            raise RuleSourceError("invalid_metadata", f"有效数据重复登记：{key}")
        data_keys[key] = role
    js = {name: digest for name, digest in files.items() if name.endswith((".js", ".cjs", ".mjs"))}
    if not js:
        raise RuleSourceError("missing_module", "输入锁缺少源 JS 模块")
    raw_data = _locked_bytes(source, files, data_keys)
    data = {role: _parse(raw, metadata["data_files"][role]) for role, raw in raw_data.items()}
    manifest = data.get("content_manifest")
    if "content_manifest" in data and (
        not isinstance(manifest, dict) or manifest.get("content_version") != metadata["content_version"]
    ):
        raise RuleSourceError("content_version_mismatch", "内容清单的 content_version 与规则目标不符")

    pin = {**metadata, "source_js_sha256": js,
           "effective_data_sha256": {role: files[key] for key, role in data_keys.items()}}
    return LoadedRuleTarget({**pin, "identity": jsonio.digest(pin)}, files, data, raw_data)


def check_workspace_target(workspace: dict, target: LoadedRuleTarget) -> dict:
    pin = workspace["source"].get("rule_target")
    if pin != target.pin:
        raise RuleSourceError("stale_base", "草稿规则基底与重新校验的目标不符，需要重新导入基底")
    draft = workspace["data"].get("effective_inputs")
    if not isinstance(draft, dict) or draft.keys() != target.data.keys():
        raise RuleSourceError("stale_base", "草稿有效数据的文件集合与目标不符", "/data/effective_inputs")
    return draft


def project_effective_inputs(workspace: dict, source: RuleTarget) -> dict[str, bytes]:
    """Return prospective JSON bytes for C02/C12, including blocked diagnostic drafts."""
    return project_loaded_inputs(workspace, load_rule_target(source))


def project_loaded_inputs(workspace: dict, target: LoadedRuleTarget) -> dict[str, bytes]:
    """Project using the same checked bytes for paired baseline and draft runs."""
    draft = check_workspace_target(workspace, target)
    result = {}
    for role, raw in target.raw_data.items():
        base, edited = target.data[role], draft[role]
        result[target.pin["data_files"][role]] = (
            raw if jsonio.canonical(edited) == jsonio.canonical(base)
            else jsonio.dumps(edited, jsonio.detect_style(raw, base))
        )
    return result


def _consumer_status(field, field_id, consumer, reader, target):
    if reader is None:
        return "unavailable", "该路径不消费此字段"
    if target is None:
        return "candidate", "等待审定目标输入锁与读取证据"
    pin = target.pin
    missing = [role for role in (field.role, *field.related_roles) if role not in pin["data_files"]]
    if missing:
        return "unavailable", "目标未锁定数据：" + "、".join(missing)
    if field.profile and pin["profile"] != field.profile:
        return "candidate", f"需要 profile={field.profile}"
    if consumer != "client" and field.module not in target.files:
        return "candidate", f"目标缺少模块 {field.module}"
    package = pin["consumers"].get(consumer)
    if package is None:
        return "candidate", "缺少此消费者的包证据"
    if consumer != "client":
        for key, value in field.flags.items():
            actual = package["flags"].get(key)
            if type(actual) is not type(value) or actual != value:
                return "candidate", f"目标未启用 {key}={value}"
    absent_caps = sorted(set(field.capabilities) - set(package["capabilities"]))
    if absent_caps:
        return "candidate", "缺少能力：" + "、".join(absent_caps)
    if field_id not in package["verified_fields"]:
        return "candidate", "缺少此字段的消费证据"
    return "verified", None


def field_matrix(target: LoadedRuleTarget | None = None) -> list[dict]:
    """All fields and their four consumer states. Static references alone confer no capability."""
    files = target.pin["data_files"] if target else {}
    result = []
    for field in FIELDS:
        engine_readers = {
            "node": f"{field.module}::{field.function}",
            "solo_vm": f"runtime.js → {field.module}::{field.function}",
            "room_vm": f"room-runtime.cjs → {field.module}::{field.function}",
        }
        readers = {name: engine_readers[name] for name in field.engines} | {"client": field.client}
        for pointer in field.pointers:
            # Every registered pointer needs its own evidence. For example, a
            # verified shop price override says nothing about a disable switch.
            field_id = f"{field.id}#{pointer}"
            consumers = {}
            for name in CONSUMERS:
                reader = readers.get(name)
                status, reason = _consumer_status(field, field_id, name, reader, target)
                consumers[name] = {"reader": reader, "status": status, "reason": reason}
            active = {row["status"] for row in consumers.values() if row["reader"]}
            status = "unavailable" if "unavailable" in active or not active else (
                "candidate" if "candidate" in active else "verified"
            )
            result.append({
                "id": field_id, "group": field.id, "domain": field.domain, "role": field.role, "pointer": pointer,
                "file": files.get(field.role), "source_suffix": DATA_FILES[field.role],
                "related_files": {role: files.get(role, DATA_FILES[role]) for role in field.related_roles},
                "precedence": field.precedence, "modes": list(field.modes), "profile": field.profile,
                "flags": dict(field.flags), "capabilities": list(field.capabilities),
                "entry_kind": field.entry_kind, "status": status, "consumers": consumers,
            })
    return result


def _child_paths(pointer, value):
    if isinstance(value, dict) and value:
        for key, child in value.items():
            escaped = key.replace("~", "~0").replace("/", "~1")
            yield from _child_paths(f"{pointer}/{escaped}", child)
    elif isinstance(value, list) and value:
        for index, child in enumerate(value):
            yield from _child_paths(f"{pointer}/{index}", child)
    else:
        yield pointer


def _matches(pattern, pointer):
    if pattern == "/":
        return True
    prefixes, parts = pattern.split("/"), pointer.split("/")
    return len(prefixes) <= len(parts) and all(want == "*" or want == part for want, part in zip(prefixes, parts))


def _entry_kind(value, index):
    entries = value.get("entries") if isinstance(value, dict) else None
    if isinstance(entries, list) and index < len(entries) and isinstance(entries[index], dict):
        return entries[index].get("kind")
    return None


def capability_gaps(workspace: dict, target: LoadedRuleTarget):
    """Yield pointer, field IDs and reason for edited values without target evidence."""
    draft = check_workspace_target(workspace, target)
    by_role = {}
    for row in field_matrix(target):
        by_role.setdefault(row["role"], []).append(row)
    for role, base in target.data.items():
        edited = draft[role]
        if type(base) is not type(edited):
            yield f"/data/effective_inputs/{role}", [], "有效数据的根类型与锁定输入不符"
            continue
        for change in pointer_diff(base, edited, limit=float("inf")):
            pointer = change["path"]
            if change["op"] == "replace":
                paths = (pointer,)
            else:
                paths = _child_paths(pointer, change["after"] if change["op"] == "add" else change["before"])
            for path in paths:
                parts = path.split("/")
                kinds = set()
                if role == "effects_v6" and len(parts) > 2 and parts[1] == "entries" and parts[2].isascii() and parts[2].isdigit():
                    index = int(parts[2])
                    for value in (base, edited):
                        kind = _entry_kind(value, index)
                        if isinstance(kind, str):
                            kinds.add(kind)
                rows = [row for row in by_role.get(role, ()) if
                        (row["entry_kind"] is None or row["entry_kind"] in kinds)
                        and _matches(row["pointer"], path)]
                blocked = [row for row in rows if row["status"] != "verified"]
                full_path = f"/data/effective_inputs/{role}{path}"
                if blocked:
                    reasons = [f"{name}：{status['reason']}" for row in blocked
                               for name, status in row["consumers"].items() if status["reader"] and status["reason"]]
                    yield full_path, [row["id"] for row in blocked], "；".join(dict.fromkeys(reasons))
                elif not rows:
                    yield full_path, [], "目标未登记此字段的消费能力"
