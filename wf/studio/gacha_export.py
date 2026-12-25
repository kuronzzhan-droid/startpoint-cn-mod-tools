"""Export a gacha draft: ``python -m wf.studio.gacha_export --draft pool.json --server-dir DIR``.

Writes one new directory under ``work/studio-exports``. Unity sources, the server mirror and any character
export are read-only inputs.
"""
from __future__ import annotations

import argparse
from dataclasses import replace
from datetime import datetime
import json
from pathlib import Path
import secrets
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from wf.deliver.changeset import relative_path, sha256, write_json
from wf.view.safety import local_output

from .devrun import load_devrun_config
from .devrun_base import open_unity_base
from .devrun_export import EXPORT_ROOT, LABELS, _client_entries
from .drafts import DraftError
from .gacha_pool import SERVER_LAYERS, compile_pool
from .rules_pack import PENDING, rebuild

CHARACTER_FILES = ("assets/character.json",)


def load_character_export(directory):
    """Effective client members and server files from a finished Studio character export."""
    root = Path(directory).resolve()
    document = json.loads((root / "export.json").read_text(encoding="utf-8"))
    client, server = {}, {}
    for item in document["files"]:
        path = (root / relative_path(item["source"])).resolve()
        raw = path.read_bytes() if path.is_relative_to(root) else b""
        if sha256(raw) != item["sha256"]:
            raise DraftError(f"角色导出文件已变化：{item['source']}")
        (server if item["destination"] == "server" else client)[item["logicalPath"]] = raw
    return client, server


def _report(document):
    pool = document["pool"]
    lines = [f"# 卡池导出：{pool['name']}（{pool['id']}）", "", f"> **{document['pending'][0]}**", "",
             "两端名单、权重和星级概率已从导出文件重新解码并逐项比对，一致。", "",
             "| UP 角色 | 星级 | 普通抽位概率 | 权重 |", "| --- | --- | --- | --- |"]
    lines += [f"| {item['name']}（{item['id']}） | {item['rarity']} | {item['rate']} | {item['weight']} |"
              for item in pool["featured"]]
    lines += ["", "| 逻辑路径 | 去向 | 导出文件 |", "| --- | --- | --- |"]
    lines += [f"| `{item['logicalPath']}` | {LABELS[item['destination']]} | `{item['source']}` |"
              for item in document["files"]]
    if rules := document.get("rulesPack"):
        lines += ["", "## 规则包候选", "", f"版本 `{rules['before']['version']}` → `{rules['after']['version']}`。",
                  f"大小 {rules['before']['bytes']} → {rules['after']['bytes']} 字节，"
                  f"另有 {rules['unchangedFiles']} 个文件逐字节未变。", ""]
        lines += [f"- `{name}`：新增键 {'、'.join(keys)}" for name, keys in rules["addedKeys"].items()]
        lines += ["- `local/corridor-runtime.js`：只替换版本号",
                  "", "合入前须检查客户端源码里按旧版本号开关的逻辑，并让服务端接受新版本号。"]
    return "\n".join(lines) + "\n"


def export_pool(draft_path, config, server_dir, *, character_export=None, rules=None):
    draft_path, server_dir = Path(draft_path).resolve(), Path(server_dir).resolve()
    draft = json.loads(draft_path.read_text(encoding="utf-8"))
    client, character_server = load_character_export(character_export) if character_export else ({}, {})
    servers = {name: (server_dir / name).read_bytes() for name in (*SERVER_LAYERS, *CHARACTER_FILES)
               if (server_dir / name).is_file()}
    prior = servers.copy()
    servers.update({name: raw for name, raw in character_server.items() if name in CHARACTER_FILES})
    with open_unity_base(config, require_export_layers=True) as base:
        members, changed, summary = compile_pool(
            draft, lambda logical: client.get(logical) or base.read(logical), servers,
            lambda name: (draft_path.parent / name).read_bytes())
        preimages = {logical: base.matches(logical) for logical in members}
        before = {logical: matches[0].sha256 if matches else None for logical, matches in preimages.items()}
    root = local_output(EXPORT_ROOT)
    root.mkdir(parents=True, exist_ok=True)
    out = root / f"gacha-{summary['id']}-{datetime.now():%Y%m%d-%H%M%S-%f}-{secrets.token_hex(6)}"
    with TemporaryDirectory(prefix=".gacha-", dir=root) as staging:
        stage = Path(staging)
        files = _client_entries(SimpleNamespace(members=members, unity_preimages=preimages, member_before=before,
                                               name=f"gacha-{summary['id']}"), stage)
        for name, raw in changed.items():
            target = stage / "server" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw)
            files.append({"logicalPath": name, "destination": "server", "flags": [], "source": f"server/{name}",
                          "sha256": sha256(raw), "beforeSha256": sha256(prior[name])})
        document = {"schema": "wf-studio-gacha-export/1", "exportId": out.name, "output": str(out),
                    "pool": summary, "files": files, "pending": [PENDING]}
        if rules:
            pack, version, lock = (Path(path) for path in rules)
            raw, target, new_lock, difference = rebuild(
                pack.read_bytes(), version.read_text(encoding="ascii").strip(),
                json.loads(lock.read_text(encoding="utf-8")), {**character_server, **changed})
            folder = stage / "rules-candidate"
            folder.mkdir()
            (folder / pack.name).write_bytes(raw)
            (folder / version.name).write_bytes((target + "\n").encode("ascii"))
            write_json(folder / "rules-lock.json", new_lock)
            document["rulesPack"] = difference
            document["pending"] = ["规则包只生成了候选，未放进客户端；服务端也未登记新的规则版本。"
                                   "完成这两步前，新角色、新卡池和单人关卡在客户端本机结算时不认，不能抽取、点玛纳、兑换或领取通关奖励。"]
        write_json(stage / "export.json", document)
        (stage / "EXPORT.md").write_text(_report(document), encoding="utf-8", newline="\n")
        stage.rename(out)
    return document


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m wf.studio.gacha_export", description=__doc__.splitlines()[0])
    parser.add_argument("--draft", type=Path, required=True)
    parser.add_argument("--server-dir", type=Path, required=True, help="含 assets/ 的只读服务端镜像")
    parser.add_argument("--unity-tree", type=Path, help="覆盖 profile 里的 Unity 工程")
    parser.add_argument("--repo", type=Path, help="覆盖 profile 里的 Unity 工作目录")
    parser.add_argument("--character-export", type=Path, help="同批新角色的编辑台导出目录")
    parser.add_argument("--rules", type=Path, nargs=3, metavar=("PACK", "VERSION", "LOCK"),
                        help="同时生成规则包候选：现有包、版本文件、对应锁文件")
    args = parser.parse_args(argv)
    config = load_devrun_config()
    config = replace(config, unity_tree=args.unity_tree or config.unity_tree, repo=args.repo or config.repo)
    try:
        document = export_pool(args.draft, config, args.server_dir,
                               character_export=args.character_export, rules=args.rules)
    except (DraftError, OSError, ValueError) as exc:
        print(f"导出失败：{exc}", file=sys.stderr)
        return 1
    print(f"已导出 {len(document['files'])} 个文件：{document['output']}")
    print(document["pending"][0])
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
