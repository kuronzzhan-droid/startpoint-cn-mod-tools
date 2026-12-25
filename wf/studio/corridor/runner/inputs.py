"""Read the existing C34 solo and room bundle manifests without resolving live inputs."""
from dataclasses import dataclass
import gzip
import json
from pathlib import Path
import re
import struct
import zlib

from ..jsonio import sha256

_SHA256 = re.compile(r"[0-9a-f]{64}")


class InputError(ValueError):
    def __init__(self, code, path, *, expected=None, actual=None):
        self.code = code
        self.path = path
        self.expected = expected
        self.actual = actual
        super().__init__(f"{code} at {path}")

    def as_dict(self):
        return dict(code=self.code, path=self.path, expected=self.expected, actual=self.actual)


def checked_bytes(path, expected, pointer):
    if not isinstance(expected, str) or not _SHA256.fullmatch(expected):
        raise InputError("INVALID_SHA256", pointer)
    try:
        raw = path.read_bytes()
    except FileNotFoundError as error:
        raise InputError("MISSING_FILE", pointer, expected=expected) from error
    except OSError as error:
        raise InputError("UNREADABLE_FILE", pointer) from error
    actual = sha256(raw)
    if actual != expected:
        raise InputError("SHA256_MISMATCH", pointer, expected=expected, actual=actual)
    return raw


@dataclass(frozen=True)
class LockedBundle:
    lane: str
    manifest_sha256: str
    rules_id: str
    identity: dict
    source_gzip: bytes
    vfs_gzip: bytes


def read_bundle(manifest_path, *, manifest_sha256, lane, rules_id, profile, flags):
    """Use a caller-pinned manifest digest and the existing rule_inputs lock ID convention."""
    if lane not in ("solo", "room"):
        raise InputError("INVALID_LANE", "/lane")
    if not isinstance(profile, str) or not profile or not isinstance(flags, dict) or not flags:
        raise InputError("INVALID_ENVIRONMENT_LOCK", "/identity")
    if any(not isinstance(key, str) or not isinstance(value, str) for key, value in flags.items()):
        raise InputError("INVALID_ENVIRONMENT_LOCK", "/identity/flags")
    path = Path(manifest_path)
    raw = checked_bytes(path, manifest_sha256, "/manifest")
    try:
        manifest = json.loads(raw)
        if lane == "solo" or "candidate_union_rules_id" in manifest:
            actual_id = manifest["candidate_union_rules_id"]
        else:
            # The L1 manifest records the approved source hashes as a sorted map.
            sources = manifest["source_sha256"]
            if not isinstance(sources, dict) or not sources or any(
                    not isinstance(value, str) or not _SHA256.fullmatch(value) for value in sources.values()):
                raise ValueError("source_sha256")
            actual_id = sha256(json.dumps(sources, sort_keys=True, separators=(",", ":")).encode("ascii"))
        content_version = manifest["content_version"]
        artifacts = manifest["artifacts"]
        if not isinstance(content_version, str) or not content_version:
            raise ValueError("content_version")
    except (KeyError, TypeError, ValueError) as error:
        raise InputError("INVALID_MANIFEST", "/manifest") from error
    if rules_id != actual_id or not isinstance(rules_id, str) or not _SHA256.fullmatch(rules_id):
        raise InputError("RULES_ID_MISMATCH", "/identity/rules_id", expected=rules_id, actual=actual_id)

    packed = []
    for suffix in ("runtime.js.gz", "vfs.bin.gz"):
        filename = f"corridor-{lane}-{suffix}"
        pointer = f"/manifest/artifacts/{filename}"
        try:
            spec = artifacts[filename]
            checksum, size = spec["sha256"], spec["bytes"]
        except (KeyError, TypeError) as error:
            raise InputError("INVALID_MANIFEST", pointer) from error
        data = checked_bytes(path.parent / filename, checksum, pointer)
        if type(size) is not int or size != len(data):
            raise InputError("SIZE_MISMATCH", pointer, expected=size, actual=len(data))
        try:
            gzip.decompress(data)
        except (OSError, EOFError, zlib.error) as error:
            raise InputError("INVALID_GZIP", pointer) from error
        packed.append(data)
    return LockedBundle(lane, manifest_sha256, rules_id,
                        dict(content_version=content_version, profile=profile, flags=dict(flags)), *packed)


def vfs_member_hashes(bundle, keys):
    """Hash selected exact WFVFS1 members without resolving aliases."""
    try:
        raw = gzip.decompress(bundle.vfs_gzip)
        if raw[:8] != b"WFVFS1\0\0":
            raise ValueError("header")
        count, = struct.unpack_from("<I", raw, 8)
        i = 12
        pending = {key.encode("utf-8"): key for key in keys}
        digests = {}
        for _ in range(count):
            size, = struct.unpack_from("<I", raw, i)
            i += 4
            key = pending.get(raw[i:i + size])
            i += size
            size, = struct.unpack_from("<I", raw, i)
            i += 4
            if i + size > len(raw):
                raise ValueError("entry size")
            if key is not None:
                if key in digests:
                    raise ValueError("duplicate requested member")
                digests[key] = sha256(raw[i:i + size])
            i += size
        if i != len(raw):
            raise ValueError("trailing bytes")
    except (EOFError, OSError, ValueError, struct.error, zlib.error) as error:
        raise InputError("INVALID_VFS", "/bundle/vfs") from error
    return digests
