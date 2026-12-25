"""Content fingerprints for actual client artifacts used by kind checks.

The lightweight requirements query does not inspect SWFs. Kind checks do:
their cache must also bind the path profile and every possible artifact,
including absent candidates whose later appearance changes selection.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
import re
from pathlib import Path


def _read(path):
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _document(raw):
    if raw is None:
        return {}
    try:
        value = json.loads(raw.decode("utf-8-sig"))
        return value if isinstance(value, dict) else {}
    except (ValueError, UnicodeError):
        # The digest still includes the invalid bytes; the real reader reports
        # their validation error instead of reusing a previously valid result.
        return {}


def _mapping(value):
    return value if isinstance(value, dict) else {}


def artifact_digest(root):
    """Hash live artifact bytes; never trust their size or modification time."""
    from wf.apk.local_registry import BUILTIN, REVIEWED, LOCAL

    root = Path(root)
    profile_value = os.environ.get("WF_PATHS_PROFILE")
    location = Path(os.path.expandvars(profile_value)).expanduser() if profile_value else root / "profiles/local.json"
    if not location.is_absolute():
        location = root / location
    profile_raw = _read(location)
    config = _document(profile_raw)
    raw_root = os.environ.get("WF_ROOT", config.get("wf_root", config.get("WF_ROOT")))
    if isinstance(raw_root, (str, Path)) and str(raw_root).strip():
        wf_root = Path(os.path.expandvars(str(raw_root))).expanduser()
        if not wf_root.is_absolute():
            wf_root = location.parent / wf_root
    else:
        wf_root = root / "work/external"

    def evidence_path(name):
        name = str(name)
        if name.startswith("${WF_ROOT}/"):
            return wf_root / name[len("${WF_ROOT}/"):]
        path = Path(name)
        return path if path.is_absolute() else root / path

    records = dict(_mapping(_document(_read(root / "client_profiles.json")).get("profiles")))
    registration_paths = [root / BUILTIN, root / REVIEWED, *sorted((root / LOCAL).glob("*/registration.json"))]
    for path in registration_paths:
        record = _document(_read(path))
        if isinstance(record.get("profile"), dict):
            records.setdefault(record.get("profile_id", str(path)), record["profile"])

    paths = set()
    apks = config.get("client_apks", {})
    for profile_id, record in records.items():
        record = _mapping(record)
        evidence = _mapping(record.get("evidence"))
        for key in ("swf_path", "swf"):
            if evidence.get(key):
                paths.add(evidence_path(evidence[key]))
        configured = apks.get(profile_id, []) if isinstance(apks, dict) else []
        for name in configured if isinstance(configured, list) else []:
            if not isinstance(name, str) or not name.strip():
                continue
            path = Path(os.path.expandvars(name)).expanduser()
            paths.add(path if path.is_absolute() else wf_root / path)
        for key in ("provides", "provides_fallback"):
            if not record.get(key):
                continue
            path = Path(record[key])
            source = _mapping(_document(_read(path if path.is_absolute() else root / path)).get("source"))
            name = source.get("path")
            if name and Path(str(name)).suffix.lower() in {".swf", ".apk"}:
                paths.add(evidence_path(name))

    digest = hashlib.sha256()
    digest.update(json.dumps([profile_value, os.environ.get("WF_ROOT"), str(location), str(wf_root)],
                             ensure_ascii=False).encode("utf-8"))
    digest.update(b"\0missing\0" if profile_raw is None else hashlib.sha256(profile_raw).digest())
    for path in sorted({p.resolve() for p in paths}, key=str):
        digest.update(str(path).encode("utf-8"))
        try:
            with path.open("rb") as stream:
                digest.update(b"\0" + hashlib.file_digest(stream, "sha256").digest())
        except FileNotFoundError:
            digest.update(b"\0missing\0")
        except OSError as exc:
            # A non-file or unreadable alternative must not hide an earlier
            # valid candidate. Becoming readable produces a new content key;
            # actual selection still reports errors for a required artifact.
            digest.update(f"\0unreadable:{type(exc).__name__}:{exc.errno}\0".encode())
    return digest.hexdigest()

# Scope source evidence to the generated parser actually used by the table.
_UNITY_MASTER = "Assets/Spike/FullFlow/UiAssemblies/WfFullFlowCore/Generated/pinball/master/generated"
_UNITY_VALUES = {
    "ability": "AbilityValues",
    "leader_ability": "LeaderAbilityValues",
    "ability_soul": "AbilitySoulValues",
    "equipment_enhancement_ability": "EquipmentEnhancementAbilityValues",
}
_UNITY_BLOCKS = {
    "instant_content": "InstantAbilityContentMasterValue",
    "during_content": "CommonAbilityContentMasterValue",
}


@dataclass(frozen=True)
class UnityKindEvidence:
    state: str
    source: str | None = None
    sha256: str | None = None
    line: int | None = None
    method: str | None = None
    runtime: str = "未执行"


class UnityKindSource:
    """Source-level kind evidence for one Unity tree, with no AIR fallback."""

    def __init__(self, tree):
        self.tree = tree
        self._sources = {}

    def _load(self, table):
        from wf_describe import layout

        source = f"{_UNITY_MASTER}/{_UNITY_VALUES[table]}.cs"
        raw = (Path(self.tree) / source).read_bytes()
        content = raw.decode("utf-8-sig")
        content = re.sub(r"//[^\n]*|/\*.*?\*/", lambda m: "\n" * m[0].count("\n"), content, flags=re.S)
        blocks = {}
        for block, value_type in _UNITY_BLOCKS.items():
            column = layout(table)["blocks"][block]
            method = f"parseAt{column}"
            # Require the table constructor to delegate this field to the method.
            call = rf'"{block}",\s+[^,\n]+\.@{method}\(@param1\)'
            declaration = rf"(?m)^public static [\w.:]+\.{value_type} @{method}\("
            match = re.search(declaration, content)
            if match is None or re.search(call, content[:match.start()]) is None:
                continue
            start = match.end()
            end = re.search(r"(?m)^public (?:static |virtual )?", content[start:])
            body = content[start:start + end.start()] if end else content[start:]
            selector = rf'(@\w+)\s*=\s*AS3\.ToStringValue\(AS3\.ArrayGet\([^;]+?AS3\.ToInt\({column}d\)\)\)'
            selected = re.search(selector, body)
            if selected is None:
                continue
            branch = rf'if \(AS3\.Truthy\(\({re.escape(selected[1])} == "([0-9]+)"\)\)\)\s*\{{\s*return ([^;]+);'
            for case in re.finditer(branch, body):
                if re.search(rf"\.{value_type}(?:\.@\w+\(|\()", case[2]):
                    blocks[block, case[1]] = (method, content.count("\n", 0, start + case.start()) + 1)
        return source, hashlib.sha256(raw).hexdigest(), blocks

    def check(self, table, block, kind):
        if self.tree is None or table not in _UNITY_VALUES or block not in _UNITY_BLOCKS:
            return UnityKindEvidence("待验证")
        if table not in self._sources:
            try:
                self._sources[table] = self._load(table)
            except (OSError, UnicodeError):
                self._sources[table] = (f"{_UNITY_MASTER}/{_UNITY_VALUES[table]}.cs", None, {})
        source, digest, blocks = self._sources[table]
        evidence = blocks.get((block, str(kind)))
        if evidence is None:
            return UnityKindEvidence("待验证", source, digest)
        method, line = evidence
        return UnityKindEvidence("源码已验证", source, digest, line, method)
