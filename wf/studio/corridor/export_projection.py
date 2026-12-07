"""Deterministic corridor release inputs and the P5 Card D response."""
from copy import deepcopy
from dataclasses import dataclass
import json
import ntpath
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory
from uuid import uuid4

from wf.deliver.changeset import relative_path
from wf.view.safety import local_output

from .. import devrun_export as p5
from . import jsonio
from .export_bundle import BundleProjection, canonical_bytes, release_manifest
from .export_checks import (BATTLE_ROLES, CERTIFICATE_ROLES, certificate_impact, changed_fields,
                            check, check_legacy_inputs, client_locales, patch_legacy_locales)
from .runner.inputs import InputError
from .source_map import RuleSourceError, capability_gaps, load_rule_target, project_loaded_inputs
from .store import ConflictError


@dataclass(frozen=True)
class Projection:
    manifest: dict
    files: dict[str, bytes]


def _error(error):
    if isinstance(error, InputError):
        return check(error.code, error.path, expected=error.expected, actual=error.actual)
    return check(error.code, error.pointer, message=str(error))


def _is_reserved(part):
    if hasattr(ntpath, "isreserved"):
        return ntpath.isreserved(part)
    return PureWindowsPath(part).is_reserved()


def _logical_path(value):
    relative_path(value)
    if any(ord(char) < 32 for char in value) or any(
            _is_reserved(part) or part.endswith((".", " ")) for part in value.split("/")):
        raise ValueError(f"Unsafe export input: {value!r}")
    return value


def project(workspace, target, *, revision, validation, bundles=None, base_workspace=None,
            client_bindings=None, client_path=None, certificate_key=None):
    """Return canonical bytes, binding validation and every change to one draft revision."""
    workspace = deepcopy(workspace)
    if type(revision) is not int or revision != workspace["revision"]:
        raise ConflictError("草稿修订已变化，请重新校验并导出")
    digest = jsonio.digest(workspace)
    pin = workspace["source"].get("rule_target") or {}
    blockers = []
    if (validation is None or validation.get("revision") != revision or validation.get("input_digest") != digest):
        blockers.append(check("STALE_VALIDATION", "/revision"))
    else:
        blockers.extend(row for row in validation["findings"] if row["severity"] == "block")
        if validation["blockers"] and not blockers:
            blockers.append(check("VALIDATION_BLOCKED", "/validation"))

    def finish(payloads, files, changes, certificate, *, candidate_lock=None, embedded=None, content_version=None):
        lock_source = None
        candidate_id = None
        if candidate_lock is not None:
            lock_source = "diagnostics/rules-lock.json" if blockers else "rules-lock.json"
            payloads[lock_source] = candidate_lock
            candidate_id = jsonio.sha256(candidate_lock)
            files.append({"source": lock_source, "sha256": candidate_id, "size": len(candidate_lock)})
        if blockers:
            for row in files:
                source = row["source"]
                if "destination" in row:
                    row["source"] = f"diagnostics/{source}"
                    payloads[row["source"]] = payloads.pop(source)
        manifest = {"schema": "wf-studio-corridor-export/1", "revision": revision,
                    "inputDigest": digest, "status": "blocked" if blockers else "ready",
                    "contentId": workspace["content_id"], "targetIdentity": pin.get("identity"),
                    "rulesId": pin.get("rules_id"), "candidateRulesId": candidate_id, "candidateLock": lock_source,
                    "baseContentVersion": pin.get("content_version"), "contentVersion": content_version,
                    "profile": pin.get("profile"), "compilerVersion": pin.get("compiler_version"),
                    "basePackages": {key: package["package_sha256"]
                                     for key, package in pin.get("consumers", {}).items()},
                    "certificate": certificate, "embedded": embedded or {},
                    "files": sorted(files, key=lambda row: row["source"]), "changes": changes,
                    "blockers": sorted(blockers, key=jsonio.canonical)}
        return Projection(manifest, payloads)

    data = workspace["data"].get("effective_inputs") or {}
    try:
        if target is None:
            raise RuleSourceError("missing_target", "缺少审定的回廊规则锁")
        loaded = load_rule_target(target)
        if base_workspace:
            locales_before = deepcopy(data.get("locales"))
            blockers.extend(patch_legacy_locales(data, workspace, base_workspace))
            if locales_before != data.get("locales"):
                blockers.extend(check("B-014", pointer, fields=fields, message=reason)
                                for pointer, fields, reason in capability_gaps(workspace, loaded)
                                if pointer.startswith("/data/effective_inputs/locales/"))
        blockers.extend(check_legacy_inputs(workspace, base_workspace))
        inputs = project_loaded_inputs(workspace, loaded)
    except RuleSourceError as exc:
        blockers.append(_error(exc))
        raw = canonical_bytes(workspace)
        name = "diagnostics/workspace.json"
        return finish({name: raw}, [{"source": name, "sha256": jsonio.sha256(raw), "size": len(raw)}],
                      [], {"status": "unverified", "hosts": []})

    locked = loaded.files
    roles = {key: role for role, key in pin["data_files"].items()}
    payloads, files, changes = {}, [], []
    changed = {key: raw for key, raw in inputs.items() if jsonio.sha256(raw) != locked[key]}
    manifest_key = pin["data_files"].get("content_manifest")
    changed_roles = {roles[key] for key in changed}
    if manifest_key in changed:
        blockers.append(check("EDITED_CONTENT_MANIFEST", f"/inputs/{manifest_key}"))
    content_version = pin["content_version"]
    if manifest_key:
        try:
            manifest, content_version = release_manifest(manifest_key, inputs[manifest_key], changed, locked)
        except InputError as exc:
            blockers.append(_error(exc))
        except (ValueError, KeyError, TypeError):
            blockers.append(check("INVALID_CONTENT_MANIFEST", f"/inputs/{manifest_key}"))
        else:
            if manifest != inputs[manifest_key]:
                changed[manifest_key] = manifest
    if changed and ("node" not in pin["consumers"] or not manifest_key):
        blockers.append(check("SERVER_TARGET_UNVERIFIED", "/source/rule_target"))

    try:
        certificate = certificate_impact(loaded.data, data, changed_roles, certificate_key, locked)
    except (ValueError, KeyError, TypeError, AttributeError):
        certificate = {"status": "unverified", "hosts": [], "roles": sorted(changed_roles & CERTIFICATE_ROLES)}
    if certificate["status"] != "unaffected":
        blockers.append(check("CERTIFICATE_READBACK_REQUIRED", "/certificate"))
    certificate_roles = set(certificate["roles"])
    occupied_paths = set()

    def add(path, destination, raw, before=None, *, flags=(), consumers=(), prefix=None, display=None):
        _logical_path(path)
        source = f"{prefix or destination}/{path}"
        sha = jsonio.sha256(raw)
        if sha == before:
            return
        if source.casefold() in occupied_paths:
            blockers.append(check("EXPORT_PATH_COLLISION", f"/files/{source}"))
            return
        occupied_paths.add(source.casefold())
        payloads[source] = raw
        files.append({"logicalPath": display or path, "destination": destination, "source": source,
                      "flags": list(flags), "consumers": list(consumers), "sha256": sha, "size": len(raw),
                      "beforeSha256": before, "change": "add" if before is None else "replace"})

    for key, raw in sorted(changed.items()):
        role = roles[key]
        flags = (["certificate"] if role in certificate_roles else ["battle"] if role in BATTLE_ROLES else [])
        add(key, "server", raw, locked[key], flags=flags, consumers=("node",))
        changes.append({"logicalPath": key, "role": role, "beforeSha256": locked[key],
                        "sha256": jsonio.sha256(raw), **changed_fields(loaded.data[role], jsonio.parse(raw))})

    embedded = {}
    candidate_hashes = locked | {key: jsonio.sha256(raw) for key, raw in changed.items()}
    if changed:
        adapter = BundleProjection(bundles or {}, locked)
        for lane in ("solo", "room"):
            try:
                bundle, vfs = adapter.project(lane, pin, inputs)
                if bundle.identity["content_version"] != content_version:
                    raise InputError("BUNDLE_CONTENT_VERSION_MISMATCH", f"/bundle/{lane}/identity/content_version")
            except InputError as exc:
                blockers.append(_error(exc))
                continue
            except (ValueError, KeyError, TypeError):
                blockers.append(check("INVALID_BUNDLE_INPUT", f"/bundle/{lane}"))
                continue
            members = {key: jsonio.sha256(raw) for key, raw in sorted(vfs.items())}
            embedded[lane] = {"baseManifestSha256": bundle.manifest_sha256,
                              "runtimeSha256": jsonio.sha256(bundle.source_gzip),
                              "previewVfsSha256": jsonio.sha256(bundle.vfs_gzip), "members": members}
            for key, raw in sorted(vfs.items()):
                candidate_hashes[key] = members[key]
                flags = (["certificate"] if roles.get(key) in certificate_roles else
                         ["battle"] if roles.get(key) in BATTLE_ROLES else [])
                add(key, "full", raw, locked.get(key), flags=flags, consumers=(f"{lane}_vm",),
                    prefix=f"full/{lane}", display=f"{lane}/{key}")

    if changed_roles & {"locales", "stories", "story_extension"}:
        try:
            client_raw, issues = client_locales(loaded.data, data, bindings=client_bindings, changed_roles=changed_roles)
            blockers.extend(issues)
            if client_raw is not None:
                if client_path is None or "client" not in pin["consumers"]:
                    blockers.append(check("CLIENT_DESTINATION_UNVERIFIED", "/source/rule_target/consumers/client"))
                if client_path is None:
                    payloads["diagnostics/client-locales.json"] = client_raw
                    files.append({"source": "diagnostics/client-locales.json",
                                  "sha256": jsonio.sha256(client_raw), "size": len(client_raw)})
                else:
                    add(client_path, "full", client_raw, locked.get(client_path), consumers=("client",),
                        prefix="full/client")
        except (ValueError, KeyError, TypeError, AttributeError):
            blockers.append(check("INVALID_LOCALE_INPUT", "/data/effective_inputs/locales"))

    candidate_lock = json.dumps(candidate_hashes, sort_keys=True, separators=(",", ":")).encode("ascii")
    return finish(payloads, files, changes, certificate, candidate_lock=candidate_lock, embedded=embedded,
                  content_version=content_version)


def export(workspace, target, *, revision, validation, output_root=None, **options):
    """Write loose inputs and reports atomically. The canonical manifest omits run-local paths."""
    projection = project(workspace, target, revision=revision, validation=validation, **options)
    manifest = projection.manifest
    root = local_output(output_root if output_root is not None else p5.EXPORT_ROOT)
    root.mkdir(parents=True, exist_ok=True)
    export_id = f"corridor-{revision}-{uuid4().hex}"
    output = root / export_id
    files = [row for row in manifest["files"] if "destination" in row]
    counts = {key: sum(row["destination"] == key for row in files) for key in p5.LABELS}
    warnings = [label for flag, label in p5.WARNINGS.items() if any(flag in row["flags"] for row in files)]
    if manifest["status"] == "blocked":
        warnings.insert(0, "诊断导出，发布输入资格已阻断。")
    raw_manifest = canonical_bytes(manifest)
    response = {"schema": "wf-studio-devrun-export/1", "kind": "corridor", "revision": revision,
                "exportId": export_id, "output": str(output), "status": manifest["status"],
                "draftName": manifest["contentId"], "subjectId": manifest["contentId"],
                "manifest": "corridor-manifest.json", "manifestSha256": jsonio.sha256(raw_manifest),
                "files": files, "counts": counts, "warnings": warnings, "blockers": manifest["blockers"]}
    report = ["# 深渊回廊导出", "", f"修订 {revision} · " +
              ("发布输入资格已阻断" if manifest["status"] == "blocked" else "发布输入候选"), "",
              "文件、前像、差异及证书影响见 `corridor-manifest.json`。", ""]
    report.extend(f"- {row['code']} `{row['pointer']}`" for row in manifest["blockers"])
    with TemporaryDirectory(prefix=".corridor-export-", dir=root) as staging:
        stage = Path(staging)
        for path, raw in projection.files.items():
            p5._write_file(stage, path, raw)
        p5._write_file(stage, response["manifest"], raw_manifest)
        p5._write_file(stage, "export.json", canonical_bytes(response))
        (stage / "EXPORT.md").write_text("\n".join(report) + "\n", encoding="utf-8", newline="\n")
        stage.rename(output)
    return response
