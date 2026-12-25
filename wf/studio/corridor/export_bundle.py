"""Project locked data into the existing C34 Node/QuickJS inputs."""
from dataclasses import dataclass, replace
import gzip
import json
from pathlib import PurePosixPath
import posixpath
import struct
import zlib

from . import jsonio, release
from .layout import MANIFEST_FILE
from .runner.inputs import InputError, LockedBundle


def canonical_bytes(document):
    return jsonio.dumps(document, jsonio.Style(sort_keys=True))


def release_manifest(key, before, after, locked, *, base_members=None):
    """Rehash a release's declared members without copying its unchanged files."""
    manifest = jsonio.parse(before)
    if not isinstance(manifest, dict) or manifest.get("manifest_version") != 1:
        raise InputError("INVALID_CONTENT_MANIFEST", f"/inputs/{key}")
    directory = PurePosixPath(key).parent
    rows = {}
    versions = {}
    rows_in_manifest = manifest.get("files")
    if not isinstance(rows_in_manifest, list) or not rows_in_manifest:
        raise InputError("INVALID_CONTENT_MANIFEST", f"/inputs/{key}")
    for row in rows_in_manifest:
        name = row["name"]
        member = (directory / name).as_posix()
        if (PurePosixPath(name).as_posix() != name or ".." in PurePosixPath(name).parts
                or member not in locked or name in rows or name == MANIFEST_FILE
                or row["sha256"] != locked[member] or type(row["size"]) is not int or row["size"] < 0):
            raise InputError("INVALID_CONTENT_MEMBER", f"/inputs/{member}")
        if base_members is not None:
            base_raw = base_members.get(member)
            if base_raw is None or len(base_raw) != row["size"] or jsonio.sha256(base_raw) != row["sha256"]:
                raise InputError("VFS_PREIMAGE_MISMATCH", f"/inputs/{member}", expected=row["sha256"],
                                 actual=None if base_raw is None else jsonio.sha256(base_raw))
        raw = after.get(member)
        if raw is not None:
            digest = jsonio.sha256(raw)
            if digest != row["sha256"]:
                row = {k: v for k, v in row.items() if k != "count"}
                row.update(sha256=digest, size=len(raw))
        rows[name] = row
        versions[name] = row["sha256"]
    if not rows:
        raise InputError("INVALID_CONTENT_MANIFEST", f"/inputs/{key}")
    if release.version_from_hashes({name: locked[(directory / name).as_posix()] for name in rows}) != manifest["content_version"]:
        raise InputError("CONTENT_VERSION_MISMATCH", f"/inputs/{key}")
    new_version = release.version_from_hashes(versions)
    if new_version == manifest["content_version"]:
        return before, new_version
    # Optional entry-count metadata belongs to the previous release.
    header = {k: v for k, v in manifest.items() if k not in ("counts", "entry_counts", "created_at", "message")}
    return canonical_bytes({**header, "content_version": new_version,
                            "files": [rows[name] for name in sorted(rows)]}), new_version


def vfs_entries(bundle):
    """Read the wire format and resolve the product shim's one-level alias table."""
    try:
        raw = gzip.decompress(bundle.vfs_gzip)
        if raw[:8] != b"WFVFS1\0\0":
            raise ValueError("header")
        count, = struct.unpack_from("<I", raw, 8)
        offset = 12

        def field():
            nonlocal offset
            size, = struct.unpack_from("<I", raw, offset)
            offset += 4
            end = offset + size
            if end > len(raw):
                raise ValueError("entry size")
            value = raw[offset:end]
            offset = end
            return value

        entries = {}
        for _ in range(count):
            key, value = field().decode("utf-8"), field()
            if not key or key in entries:
                raise ValueError("duplicate or empty key")
            entries[key] = value
        if offset != len(raw):
            raise ValueError("trailing bytes")
        aliases = json.loads(entries.pop("__wf_aliases.json", b"{}"))
        if not isinstance(aliases, dict) or any(
                key in entries or target not in entries for key, target in aliases.items()):
            raise ValueError("invalid alias index")
        return entries | {key: entries[target] for key, target in aliases.items()}
    except (EOFError, OSError, ValueError, TypeError, struct.error, zlib.error) as error:
        raise InputError("INVALID_VFS", "/bundle/vfs") from error


def _pack(entries):
    chunks = [b"WFVFS1\0\0", struct.pack("<I", len(entries))]
    for key, value in sorted(entries.items()):
        encoded = key.encode("utf-8")
        chunks.extend((struct.pack("<I", len(encoded)), encoded, struct.pack("<I", len(value)), value))
    return gzip.compress(b"".join(chunks), mtime=0)


@dataclass(frozen=True)
class BundleProjection:
    """C07/C08 callback over C02 bundles identified by the C01 target metadata."""
    bundles: dict[str, LockedBundle]
    locked: dict[str, str]

    def bundle_for_inputs(self, *, lane, revision, rule_target, inputs):
        bundle, _ = self.project(lane, rule_target, inputs)
        return bundle

    def project(self, lane, pin, inputs):
        bundle = self.bundles.get(lane)
        if lane not in ("solo", "room") or bundle is None or bundle.lane != lane:
            raise InputError("MISSING_BUNDLE", f"/bundle/{lane}")
        consumer = pin["consumers"].get(f"{lane}_vm", {})
        if (bundle.rules_id != pin["rules_id"] or bundle.identity["content_version"] != pin["content_version"]
                or bundle.identity["profile"] != pin["profile"] or bundle.identity["flags"] != consumer.get("flags")
                or bundle.manifest_sha256 != consumer.get("package_sha256")):
            raise InputError("BUNDLE_IDENTITY_MISMATCH", f"/bundle/{lane}")
        if any(self.locked.get(key) != sha for key, sha in pin["source_js_sha256"].items()) or any(
                self.locked.get(key) != pin["effective_data_sha256"][role] for role, key in pin["data_files"].items()):
            raise InputError("BUNDLE_LOCK_MISMATCH", f"/bundle/{lane}/inputs")
        if set(inputs) != set(pin["data_files"].values()):
            raise InputError("BUNDLE_INPUT_SET_MISMATCH", f"/bundle/{lane}/inputs")

        entries = vfs_entries(bundle)
        changes = {}
        for key, raw in sorted(inputs.items()):
            expected = self.locked[key]
            digest = jsonio.sha256(raw)
            if key not in entries:
                if digest != expected:
                    raise InputError("MISSING_VFS_INPUT", f"/bundle/{lane}/vfs/{key}")
                continue
            actual = jsonio.sha256(entries[key])
            if actual != expected:
                raise InputError("VFS_PREIMAGE_MISMATCH", f"/bundle/{lane}/vfs/{key}", expected=expected, actual=actual)
            if actual != digest:
                changes[key] = raw

        key = pin["data_files"].get("content_manifest")
        version = bundle.identity["content_version"]
        if key and key not in entries:
            raise InputError("MISSING_VFS_INPUT", f"/bundle/{lane}/vfs/{key}")
        if key:
            if key in changes:
                raise InputError("EDITED_CONTENT_MANIFEST", f"/inputs/{key}")
            manifest, new_version = release_manifest(key, entries[key], changes, self.locked, base_members=entries)
            if new_version != version:
                active = bundle.identity["flags"].get("ROGUE_CORRIDOR_CONTENT_ACTIVE", "")
                active_key = active.removeprefix("/wf/")
                try:
                    pointer_raw = entries[active_key]
                    pointer = jsonio.parse(pointer_raw)
                    parent = posixpath.normpath(posixpath.join(posixpath.dirname(active_key), pointer["content_dir"]))
                    if (not active.startswith("/wf/") or parent != posixpath.dirname(key)
                            or pointer.get("content_version") != version
                            or self.locked.get(active_key) != jsonio.sha256(pointer_raw)):
                        raise ValueError("active pointer differs from the locked release")
                except (KeyError, TypeError, ValueError) as exc:
                    raise InputError("INVALID_ACTIVE_POINTER", f"/bundle/{lane}/identity/content_version") from exc
                changes.update({key: manifest, active_key: canonical_bytes({**pointer, "content_version": new_version})})
                version = new_version
        if not changes:
            return bundle, changes
        # Preview runs keep the locked runtime JS and its rules ID. The input
        # manifest separately records a candidate lock; the real build is external.
        return replace(bundle, identity={**bundle.identity, "content_version": version},
                       vfs_gzip=_pack(entries | changes)), changes
