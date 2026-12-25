"""PF donor rows and three-level DSL programs from Unity or a legacy view."""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
import copy
import json
import struct
import zipfile
import zlib

import wf_mod_tool as core
from wf.caps.profiles import load_profiles
from wf.deliver.changeset import relative_path
from wf.rules.dsl_signature import validate_action_dsl
from .bundle_index import bundled_logical
from .deliver_media import read_root, tree as decode_tree
from .delivery_safety import resolve_apks
from .devrun import DevRunConfigError, load_devrun_config
from .devrun_base import open_unity_base, unity_tree
from .drafts import DraftError
from .pf_bundle import PfBundle, UnityPfBundle, digest

PF_TABLE = "master/skill/power_flip_action.orderedmap"
DSL_SUFFIX = ".action.dsl.amf3.deflate"
STANDARD_TYPES = {"knight", "fighter", "ranged", "special", "supporter"}


def _rows(raw, logical):
    try:
        table = core.read_orderedmap_raw_rows_from_bytes(raw, logical)
        return dict(zip(table.keys, table.rows))
    except (ValueError, TypeError, IndexError, KeyError, struct.error, zlib.error) as exc:
        raise DraftError(f"PF 母本表无效：{logical}：{exc}") from exc


def _decode_row(raw, key):
    try:
        values = core.read_csv_lines(zlib.decompress(raw).decode("utf-8"))
        if len(values) != 1 or len(values[0]) != 3:
            raise ValueError("expected exactly three level paths")
        for path in values[0]:
            relative_path(path)
            if not path.startswith("battle/action/"):
                raise ValueError("expected battle/action logical paths")
        return values[0]
    except (ValueError, UnicodeError, zlib.error) as exc:
        raise DraftError(f"PF 母本 {key} 的三档行无效：{exc}") from exc


def _type(key, row):
    if key in STANDARD_TYPES:
        return key
    # Variant keys usually retain the native action family's program stem.
    stem = row[0].rsplit("/", 1)[-1].split("$", 1)[0]
    return stem if stem in STANDARD_TYPES else "custom"


def decode_program(raw, logical):
    """Reject malformed donor programs with the same public draft error shape."""
    try:
        value = json.loads(raw) if logical.endswith(".json") else decode_tree(raw)
        validate_action_dsl(value)
        return value
    except (ValueError, TypeError, IndexError, KeyError, struct.error, zlib.error) as exc:
        raise DraftError(f"PF 母本 DSL 无效：{logical}：{exc}") from exc


@contextmanager
def open_pf_catalog(source, *, config=None, apks=None, **options):
    """Select the Unity base when configured; explicit APKs select legacy diagnostics."""
    config = config or load_devrun_config()
    baseline, problem = None, None
    with ExitStack() as stack:
        if apks is None and (unity_tree(config) is not None or config.store_dir is not None):
            try:
                baseline = stack.enter_context(open_unity_base(config))
            except DevRunConfigError as exc:
                problem = str(exc)
                apks = []
        yield PfCatalog(source, apks=apks, unity=baseline, unity_problem=problem, **options)


class PfCatalog:
    """Read-only donor catalog; invalid configured APKs fail closed."""

    def __init__(self, source, client_profile=None, apks=None, cache_dir=None, *, unity=None, unity_problem=None):
        self.source = source
        self.inputs = {}
        self.warnings = []
        self._rows, self._sources, self._conflicts = {}, {}, {}
        self._origins = {}
        self._unity = None
        self._unity_problem = unity_problem
        self.cdn_raw = None
        if unity is not None:
            self._unity = UnityPfBundle(unity, PF_TABLE, self.inputs)
            self.bundled_available = False
            try:
                for path, raw, origin in self._unity.tables():
                    if origin == "unity-cdn":
                        self.cdn_raw = raw
                    else:
                        self.bundled_available = True
                    for key, row in _rows(raw, path).items():
                        self._add(key, row, origin)
            except (OSError, ValueError, zipfile.BadZipFile) as exc:
                raise DraftError(f"Unity PF 基底读取失败：{exc}") from exc
            if not self.bundled_available:
                self.warnings.append("待验证：Unity 基底缺少可读的 PF 内置表，内置键查重待验证。")
            return
        try:
            if apks is None and client_profile is None:
                client_profile = load_profiles()[0]
            self._bundles = [PfBundle(apk, PF_TABLE, cache_dir)
                             for apk in resolve_apks(client_profile, apks)]
        except (OSError, ValueError, TypeError, KeyError, zipfile.BadZipFile, RuntimeError, zlib.error) as exc:
            raise DraftError(f"目标 APK 内置 PF 目录读取失败：{exc}") from exc
        self.bundled_available = bool(self._bundles)
        if not self._bundles:
            self.warnings.append(unity_problem or "待验证：只能读取当前 CDN 视图，PF 内置键查重待验证。")
        try:
            raw = source.raw(PF_TABLE)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            raise DraftError(f"PF 当前视图表读取失败：{exc}") from exc
        self.cdn_raw = raw
        if raw is not None:
            self.inputs["cdn:common:" + PF_TABLE] = digest(raw)
            for key, row in _rows(raw, PF_TABLE).items():
                self._add(key, row, "cdn")
        logical = bundled_logical(PF_TABLE)
        for bundle in self._bundles:
            self.inputs["apk:" + bundle.sha256] = bundle.sha256
            raw = bundle.read(logical)
            if raw is None:
                continue
            self.inputs["bundled:" + bundle.sha256 + ":" + logical] = digest(raw)
            rows = _rows(raw, logical)
            if sorted(rows) != bundle.index["tables"].get(PF_TABLE, []):
                raise DraftError("APK PF 三档表与内置键索引不一致")
            for key, row in rows.items():
                self._add(key, row, "bundled")

    @property
    def keys(self):
        """All occupied CDN/bundled keys, including donors that cannot resolve."""
        return set(self._rows)

    def origins(self, key):
        return tuple(self._origins[key])

    def require_usable(self):
        if self._unity_problem or (self._unity is not None and not self.bundled_available):
            raise DraftError(self.warnings[0])

    @property
    def builtin_target(self):
        return "Unity" if self._unity is not None else "APK"

    def _add(self, key, raw, origin):
        self._origins.setdefault(key, {})[origin] = None
        if key in self._rows:
            if self._sources[key] != origin:
                self._conflicts[key] = f"母本键同时存在于 CDN 与 {self.builtin_target} 内置表，违反内置键约束"
            else:
                try:
                    if _decode_row(self._rows[key], key) != _decode_row(raw, key):
                        target = "Unity 内置表" if self._unity is not None else "多个目标 APK"
                        self._conflicts[key] = f"{target}的同名 PF 三档行不一致"
                except DraftError as exc:
                    self._conflicts[key] = str(exc)
            return
        self._rows[key], self._sources[key] = raw, origin

    def read(self, logical, root="common"):
        """Read the exact view root first, then a compatible APK bundled asset."""
        relative_path(logical)
        if root not in {"common", "android", "medium", "small", "ios"}:
            raise DraftError("无效 PF 资源根：" + str(root))
        if self._unity is not None:
            return self._unity.read(logical) if root in {"common", "android"} else None
        try:
            raw = read_root(self.source, root, logical)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            raise DraftError(f"PF 当前视图资源读取失败：{root}/{logical}：{exc}") from exc
        if raw is not None:
            self.inputs[f"cdn:{root}:{logical}"] = digest(raw)
            return raw
        if root not in {"common", "android"}:
            return None
        found = [(bundle, value) for bundle in self._bundles
                 if (value := bundle.read(logical)) is not None]
        if not found:
            return None
        if len(found) != len(self._bundles):
            raise DraftError("部分目标 APK 缺少 PF 资源，不能由另一 APK 代替：" + logical)
        hashes = {digest(value) for _, value in found}
        if len(hashes) != 1:
            raise DraftError("多个目标 APK 的同名 PF 资源内容不一致：" + logical)
        for bundle, value in found:
            self.inputs[f"bundled:{bundle.sha256}:{root}:{logical}"] = digest(value)
        return found[0][1]

    def _program_bytes(self, logical):
        raw = self.read(logical)
        if raw is None and self._unity is not None:
            logical = logical.removesuffix(DSL_SUFFIX) + ".action.dsl.json"
            raw = self.read(logical)
        return logical, raw

    def program_exists(self, logical):
        return self._program_bytes(logical)[1] is not None

    def program(self, logical):
        path, raw = self._program_bytes(logical)
        return None if raw is None else decode_program(raw, path)

    def resolve(self, key):
        if key not in self._rows:
            raise DraftError("PF 母本不存在：" + str(key))
        if key in self._conflicts:
            raise DraftError(self._conflicts[key] + "：" + key)
        row = _decode_row(self._rows[key], key)
        trees, closures = [], []
        for path in row:
            logical = path if path.endswith(DSL_SUFFIX) else path + DSL_SUFFIX
            value = self.program(logical)
            if value is None:
                raise DraftError("PF 母本缺少三档 DSL：" + logical)
            trees.append(value)
            from .pf_closure import closure
            closures.append(closure(self, logical, trees[-1]))
        return {"key": key, "source": self._sources[key], "row": row,
                "trees": trees, "closures": closures, "inputs": dict(self.inputs)}

    def detail(self, key):
        from .pf_dsl import closure_summary
        try:
            donor = self.resolve(key)
        except DraftError as exc:
            return {"key": key, "source": self._sources.get(key), "type": key if key in STANDARD_TYPES else "custom",
                    "levels": [], "warnings": list(self.warnings), "selectable": False, "error": str(exc)}
        levels = [{"level": number, "path": path, **closure_summary(value.values())}
                  for number, (path, value) in enumerate(zip(donor["row"], donor["closures"]), 1)]
        return {"key": key, "source": donor["source"], "type": _type(key, donor["row"]),
                "levels": levels, "warnings": list(self.warnings), "selectable": True}

    def list(self, q=""):
        if not isinstance(q, str):
            raise DraftError("PF 搜索 q 必须为字符串")
        items = []
        for key in sorted(self._rows):
            if q.casefold() not in key.casefold():
                continue
            item = {"key": key, "source": self._sources[key]}
            try:
                detail = self.detail(key)
                if not detail["selectable"]:
                    raise DraftError(detail["error"])
                item.update(type=detail["type"], selectable=True,
                            levels=[{"level": level["level"],
                                     "nominalMultiplier": copy.deepcopy(level["nominalMultiplier"])}
                                    for level in detail["levels"]])
            except (DraftError, ValueError, TypeError, KeyError, zlib.error) as exc:
                item.update(type=key if key in STANDARD_TYPES else "custom", selectable=False,
                            levels=[], error=str(exc))
            items.append(item)
        return {"items": items, "warnings": list(self.warnings),
                "bundledAvailable": self.bundled_available}
