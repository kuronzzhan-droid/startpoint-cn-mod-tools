"""Rebuild a client-local rules pack from an existing one, changing only named server assets.

The Unity client settles gacha and character routes from its own WFVFS1 pack. A
server JSON export therefore needs a matching pack and a new rules ID, which the
server must accept. This module only builds and compares bytes in memory.
"""
from __future__ import annotations

import gzip
import json
import struct

from wf.deliver.changeset import sha256

from .drafts import DraftError

MAGIC = b"WFVFS1\0\0"
ALIASES = "__wf_aliases.json"
RUNTIME = "local/corridor-runtime.js"
PENDING = ("还缺：客户端规则包 SemiOfflineRules.bytes 未重建，服务端也未登记新的规则版本。"
           "完成这两步前，新角色、新卡池和单人关卡在客户端本机结算时不认，不能抽取、点玛纳、兑换或领取通关奖励。")


def read_pack(raw: bytes) -> dict[str, bytes]:
    data = gzip.decompress(raw)
    if data[:8] != MAGIC:
        raise DraftError("规则包：文件头不是 WFVFS1")
    count, = struct.unpack_from("<I", data, 8)
    cursor, entries = 12, {}

    def field():
        nonlocal cursor
        size, = struct.unpack_from("<I", data, cursor)
        cursor += 4 + size
        if cursor > len(data):
            raise DraftError("规则包：内容被截断")
        return data[cursor - size:cursor]

    for _ in range(count):
        name = field().decode("utf-8")
        if name in entries:
            raise DraftError(f"规则包：重复文件 {name}")
        entries[name] = field()
    if cursor != len(data):
        raise DraftError("规则包：结尾有多余内容")
    aliases = json.loads(entries.pop(ALIASES, b"{}"))
    entries.update({name: entries[target] for name, target in aliases.items()})
    return entries


def write_pack(entries: dict[str, bytes]) -> bytes:
    """Same layout, content aliases and gzip settings as the corridor bundle builder."""
    first, unique, aliases = {}, {}, {}
    for name in sorted(entries):
        digest = sha256(entries[name])
        if digest in first:
            aliases[name] = first[digest]
        else:
            first[digest] = name
            unique[name] = entries[name]
    if aliases:
        unique[ALIASES] = json.dumps(aliases, separators=(",", ":"), sort_keys=True).encode("utf-8")
    chunks = [MAGIC, struct.pack("<I", len(unique))]
    for name, value in sorted((name.encode("utf-8"), value) for name, value in unique.items()):
        chunks += [struct.pack("<I", len(name)), name, struct.pack("<I", len(value)), value]
    return gzip.compress(b"".join(chunks), compresslevel=9, mtime=0)


def lock_id(lock: dict[str, str]) -> str:
    """The server's semi-offline-version.js lockId."""
    ordered = {name: lock[name] for name in sorted(lock)}
    return sha256(json.dumps(ordered, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))


def _added_keys(name, before, after):
    old, new = json.loads(before.decode("utf-8-sig")), json.loads(after.decode("utf-8-sig"))
    if not isinstance(old, dict) or not isinstance(new, dict):
        raise DraftError(f"规则包：{name} 不是按键存放的 JSON")
    changed = [key for key in old if key not in new or new[key] != old[key]]
    if changed:
        raise DraftError(f"规则包：{name} 改动了已有的键 {'、'.join(changed[:5])}")
    return [key for key in new if key not in old]


def rebuild(pack: bytes, version: str, lock: dict[str, str], updates: dict[str, bytes]):
    """Return ``(pack, version, lock, difference)``; only additive JSON updates are accepted."""
    if lock_id(lock) != version:
        raise DraftError("规则包：锁文件与当前版本号不对应")
    entries = read_pack(pack)
    if write_pack(entries) != pack:
        raise DraftError("规则包：现有包无法逐字节还原，停止生成")
    files, after, new_lock = {}, dict(entries), dict(lock)
    for name, raw in sorted(updates.items()):
        if name not in entries or name not in lock:
            raise DraftError(f"规则包：原包或锁文件没有 {name}")
        if sha256(entries[name]) != lock[name]:
            raise DraftError(f"规则包：{name} 在原包里已和锁文件不同")
        files[name] = _added_keys(name, entries[name], raw)
        after[name], new_lock[name] = raw, sha256(raw)
    target = lock_id(new_lock)
    if target == version:
        raise DraftError("规则包：没有改动")
    # The corridor runtime reports the rules ID and must match SemiOfflineVersion.txt.
    old_id = version.encode("ascii")
    if entries.get(RUNTIME, b"").count(old_id) < 1:
        raise DraftError(f"规则包：{RUNTIME} 里找不到当前版本号")
    after[RUNTIME] = entries[RUNTIME].replace(old_id, target.encode("ascii"))
    result = write_pack(after)
    decoded = read_pack(result)
    differs = sorted(name for name in entries.keys() | decoded.keys() if entries.get(name) != decoded.get(name))
    if differs != sorted([*files, RUNTIME]):
        raise DraftError("规则包：出现计划之外的改动 " + "、".join(differs))
    return result, target, new_lock, {
        "before": {"version": version, "sha256": sha256(pack), "bytes": len(pack)},
        "after": {"version": target, "sha256": sha256(result), "bytes": len(result)},
        "changedFiles": differs, "addedKeys": files, "unchangedFiles": len(entries) - len(differs)}
