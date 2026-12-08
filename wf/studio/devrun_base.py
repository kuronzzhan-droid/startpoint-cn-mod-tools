"""Read Unity assets in P3 order and expose raw P5 export preimages."""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass
import json
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from wf.deliver.changeset import relative_path, sha256
from wf_mod_tool import sha1_path

from .devrun import DevRunConfigError
from .devrun_tables import UnityTables
from .drafts import DraftError


BUNDLE_LAYERS = ("bundle", "android_bundle", "ios_bundle", "medium_bundle",
                 "small_bundle", "android_medium_bundle", "android_small_bundle")
OVERLAY = "Assets/Spike/FullFlow/AssetSys/Resources/WfDataOverlay/client-data-overlay.bytes"


def _default_store(repo: Path) -> Path | None:
    # Match the default priority in wfcheck.discover_default_store.
    builds = repo / "ws/ws0/Builds"
    preferred = [builds / f"PC-175-c{v}" for v in ("13.11", "13.10", "13.9", "13.8.1")]
    fallback = sorted(builds.iterdir(), reverse=True) if builds.is_dir() else []
    for build in (*preferred, *fallback):
        store = build / "runtime/cdn/store"
        if (store / "production").is_dir():
            return store
    return None


def unity_tree(config):
    repo = config.repo or (config.unity_gate.parent.parent if config.unity_gate else None)
    return config.unity_tree or (repo / "UnityProject-ws0" if repo else None)


def _store_layers(logical: str) -> tuple[str, ...]:
    # AssetPaths.StoreKey / ReleasePathRules.g.cs, then FindStoreKey PNG fallbacks.
    if logical.startswith("character/") and "/ui/skill_cutin_" in logical:
        preferred = "android_upload"
    elif logical.endswith(".png") and (
        (logical.startswith("character/") and "/ui/" in logical)
        or logical.startswith(("scene/title_bundled/key_visual/sprite_sheet",
                                "scene/title_bundled/key_visual/separate/",
                                "dynamic/gacha_banner/", "dynamic/home_banner/"))
    ):
        preferred = "medium_upload"
    else:
        preferred = "upload"
    png_layers = ("upload", "medium_upload") if logical.endswith(".png") else ()
    return tuple(dict.fromkeys((preferred, *png_layers)))


def _hashed(logical):
    digest = sha1_path(relative_path(logical))
    return digest[:2] + "/" + digest[2:]


def _members(archive, keys, layer):
    if archive is not None:
        for key in keys:
            if key in archive.NameToInfo:
                yield layer, key, archive.read(key)


@dataclass(frozen=True)
class BaseMatch:
    layer: str
    key: str
    sha256: str


@dataclass(frozen=True)
class BaseAsset:
    raw: bytes
    match: BaseMatch


class UnityAssetBase:
    def __init__(self, store, bundle, supplement, corridor=None, overlay=None, *, version=None):
        self.store, self.bundle, self.supplement = store, bundle, supplement
        self.corridor, self.overlay = corridor, overlay
        self.version = version
        self.tables = UnityTables(self)
        content = next((raw for _, _, raw in _members(
            supplement, ("compat/cn-bundle-override-hashes.txt",), "supplement")), b"")
        lines = (line.strip() for line in content.decode("utf-8-sig").splitlines())
        self.bundle_priority = {line for line in lines if line and not line.startswith("#")}
        self._overrides = {}
        if overlay is not None and "index.tsv" in overlay.NameToInfo:
            for line in overlay.read("index.tsv").decode("utf-8-sig").splitlines()[1:]:
                fields = line.split("\t")
                if line.startswith("#") or len(fields) != 7:
                    continue
                entry_id, version, logical, accepted, new_sha, _, _ = fields
                key = "data/" + new_sha
                if key in overlay.NameToInfo:
                    self._overrides[relative_path(logical)] = (entry_id, version, accepted.split(","), key)

    def matches(self, logical: str) -> list[BaseMatch]:
        """Raw preimages for P5, including platform alternatives."""
        return [BaseMatch(layer, key, sha256(raw)) for layer, key, raw in self._sources(logical)]

    def read(self, logical: str) -> bytes | None:
        asset = self.resolve(logical)
        return None if asset is None else asset.raw

    def read_raw(self, logical: str) -> tuple[bytes, str]:
        """Versioned effective file protocol used by S01 stage drafts."""
        asset = self.resolve(logical)
        if asset is None:
            raise FileNotFoundError(logical)
        return asset.raw, f"{asset.match.layer}:{asset.match.key}"

    def resolve(self, logical: str) -> BaseAsset | None:
        """P3 effective whole-file bytes and their provenance."""
        return self._resolve(logical, next(self._sources(logical), None))

    def _resolve(self, logical, source):
        if source is None:
            return None
        layer, key, raw = source
        digest = sha256(raw)
        override = self._overrides.get(logical)
        if override is not None:
            entry_id, version, accepted, replacement = override
            if digest in accepted:
                preimage = digest
                raw = self.overlay.read(replacement)
                digest = sha256(raw)
                if digest != replacement.removeprefix("data/"):
                    raise DraftError(f"Unity 基底覆盖层内容 SHA 不符：{logical}")
                layer = f"overlay:{entry_id}@{version}|{layer}"
                key = f"{replacement}|{key}@{preimage}"
        return BaseAsset(raw, BaseMatch(layer, key, digest))

    def snapshot(self, logicals) -> dict[str, BaseMatch | None]:
        """Capture effective input identities, including paths currently absent."""
        result = {}
        for logical in sorted(set(logicals)):
            asset = (self.corridor_asset(logical.removeprefix("sr005:"))
                     if logical.startswith("sr005:") else self.resolve(logical))
            result[logical] = asset.match if asset else None
        return result

    def require_snapshot(self, expected: dict[str, BaseMatch | None]) -> None:
        for logical, current in self.snapshot(expected).items():
            if current != expected[logical]:
                before = expected[logical]
                old = "缺席" if before is None else f"{before.layer}/{before.key} SHA-256 {before.sha256}"
                new = "缺席" if current is None else f"{current.layer}/{current.key} SHA-256 {current.sha256}"
                from .devrun_candidate import DevRunInputError

                raise DevRunInputError(f"Unity 基底已变化：{logical}（原 {old}，现 {new}）",
                                       logical=logical, code="devrun_base_drift")

    def corridor_asset(self, logical):
        source = next(_members(self.corridor, self._store_keys(logical), "sr005"), None)
        if source is None:
            return None
        layer, key, raw = source
        return BaseAsset(raw, BaseMatch(layer, key, sha256(raw)))

    @staticmethod
    def _store_keys(logical):
        hashed = _hashed(logical)
        return [f"production/{layer}/{hashed}" for layer in _store_layers(logical)]

    def _sources(self, logical):
        hashed = _hashed(logical)
        if self.store is not None and not logical.startswith("compat/"):
            for key in self._store_keys(logical):
                candidate = self.store / key
                if candidate.is_file():
                    yield "store", key, candidate.read_bytes()

        bundle_keys = [f"production/{layer}/{hashed}" for layer in BUNDLE_LAYERS]
        bundle_keys.extend(f"production_en/{layer}/{hashed}" for layer in BUNDLE_LAYERS[:2])
        if hashed not in self.bundle_priority:
            primary = _store_layers(logical)[0].replace("upload", "bundle")
            bundle_keys = list(dict.fromkeys((f"production/{primary}/{hashed}", *bundle_keys)))
        yield from _members(self.bundle, bundle_keys, "bundle")

        compat = logical if logical.startswith("compat/") else "compat/" + logical
        yield from _members(self.supplement, ("logical/" + logical, compat), "supplement")
        if not logical.endswith(".orderedmap"):
            yield from _members(self.corridor, self._store_keys(logical), "sr005")


def snapshot_digest(snapshot) -> str:
    """Stable, path-independent digest for a candidate's declared base inputs."""
    document = {logical: asdict(match) if match else None for logical, match in snapshot.items()}
    return sha256(json.dumps(document, sort_keys=True, separators=(",", ":")).encode("utf-8"))


@contextmanager
def open_unity_base(config, *, version: str | None = None, require_export_layers=False):
    tree = unity_tree(config)
    repo = config.repo or (config.unity_gate.parent.parent if config.unity_gate else None)
    repo = repo or (tree.parent if tree else None)
    store = config.store_dir if config.store_dir is not None else (_default_store(repo) if repo else None)
    if store is not None and not (store / "production").is_dir():
        raise DevRunConfigError("待验证：PC store 缺少 production 目录", code="devrun_export_store_missing",
                                config_key="devrun.store_dir", path=str(store))
    if tree is None and store is None:
        raise DevRunConfigError("待验证：请配置 devrun.repo、devrun.unity_tree 或 devrun.store_dir",
                                code="devrun_export_base_unconfigured", config_key="devrun.unity_tree")
    streaming = tree / "Assets/StreamingAssets" if tree else None
    with ExitStack() as stack:
        def archive(path):
            if path is not None and path.exists():
                return stack.enter_context(ZipFile(path))
            return None

        try:
            bundle, supplement, corridor = (
                archive(streaming / name if streaming else None)
                for name in ("bundle.zip", "wf-fullflow-supplement.zip", "sr005-store-v1.zip"))
            if require_export_layers and (bundle is None or supplement is None):
                raise FileNotFoundError("导出基底需要 bundle.zip 与 wf-fullflow-supplement.zip")
            overlay = archive(tree / OVERLAY if tree else None)
            if store is None and not any((bundle, supplement, corridor)):
                raise FileNotFoundError("缺少 Unity StreamingAssets 资源归档")
            baseline = UnityAssetBase(store, bundle, supplement, corridor, overlay, version=version)
        except (OSError, BadZipFile, ValueError) as exc:
            raise DevRunConfigError(f"待验证：无法读取 Unity 基底：{exc}", code="devrun_export_base_unreadable",
                                    config_key="devrun.unity_tree", path=str(streaming) if streaming else None) from exc
        yield baseline
