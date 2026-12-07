"""Raw Unity baselines in wfcheck AssetProvider order, before runtime overlays."""
from __future__ import annotations

from contextlib import contextmanager, ExitStack
from dataclasses import dataclass
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from wf.deliver.changeset import sha256
from wf_mod_tool import sha1_path

from .devrun import DevRunConfigError


BUNDLE_LAYERS = ("bundle", "android_bundle", "ios_bundle", "medium_bundle",
                 "small_bundle", "android_medium_bundle", "android_small_bundle")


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


@dataclass(frozen=True)
class BaseMatch:
    layer: str
    key: str
    sha256: str


class UnityAssetBase:
    def __init__(self, store: Path | None, bundle: ZipFile, supplement: ZipFile):
        self.store = store
        self.bundle = bundle
        self.supplement = supplement
        try:
            content = supplement.read("compat/cn-bundle-override-hashes.txt").decode("utf-8-sig")
        except KeyError:
            content = ""
        self.bundle_priority = {line.strip() for line in content.splitlines()}

    def matches(self, logical: str) -> list[BaseMatch]:
        return [BaseMatch(layer, key, sha256(raw)) for layer, key, raw in self._sources(logical)]

    def read(self, logical: str) -> bytes | None:
        return next((raw for _, _, raw in self._sources(logical)), None)

    def _sources(self, logical: str):
        digest = sha1_path(logical)
        hashed = digest[:2] + "/" + digest[2:]
        if self.store is not None and not logical.startswith("compat/"):
            for layer in _store_layers(logical):
                key = f"production/{layer}/{hashed}"
                candidate = self.store / key
                if candidate.is_file():
                    yield "store", key, candidate.read_bytes()
        bundle_keys = [f"production/{layer}/{hashed}" for layer in BUNDLE_LAYERS]
        # The headless provider can fall back to the imported English bundle.
        bundle_keys.extend(f"production_en/{layer}/{hashed}" for layer in BUNDLE_LAYERS[:2])
        if hashed not in self.bundle_priority:
            primary = _store_layers(logical)[0].replace("upload", "bundle")
            bundle_keys = list(dict.fromkeys((f"production/{primary}/{hashed}", *bundle_keys)))
        supplement_keys = (
            "logical/" + logical,
            logical if logical.startswith("compat/") else "compat/" + logical,
        )
        for layer, archive, keys in (("bundle", self.bundle, bundle_keys),
                                     ("supplement", self.supplement, supplement_keys)):
            for key in keys:
                try:
                    raw = archive.read(key)
                except KeyError:
                    continue
                yield layer, key, raw


@contextmanager
def open_unity_base(config):
    repo = config.repo
    if repo is None and config.unity_gate is not None:
        repo = config.unity_gate.parent.parent
    if repo is None and config.unity_tree is not None:
        repo = config.unity_tree.parent
    tree = config.unity_tree or (repo / "UnityProject-ws0" if repo else None)
    store = config.store_dir if config.store_dir is not None else (_default_store(repo) if repo else None)
    if store is not None and not (store / "production").is_dir():
        raise DevRunConfigError("PC store 缺少 production 目录", code="devrun_export_store_missing",
                                config_key="devrun.store_dir", path=str(store))
    if tree is None:
        raise DevRunConfigError("导出需要配置 devrun.repo 或 devrun.unity_tree",
                                code="devrun_export_base_unconfigured", config_key="devrun.unity_tree")
    streaming = tree / "Assets/StreamingAssets"
    with ExitStack() as stack:
        try:
            bundle = stack.enter_context(ZipFile(streaming / "bundle.zip"))
            supplement = stack.enter_context(ZipFile(streaming / "wf-fullflow-supplement.zip"))
        except (OSError, BadZipFile) as exc:
            raise DevRunConfigError(f"无法读取 Unity 基底：{exc}", code="devrun_export_base_unreadable",
                                    config_key="devrun.unity_tree", path=str(streaming)) from exc
        yield UnityAssetBase(store, bundle, supplement)
