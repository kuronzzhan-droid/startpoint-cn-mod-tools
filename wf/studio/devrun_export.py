"""Write loose Unity release inputs and their review report from a Studio draft."""
from __future__ import annotations

from dataclasses import asdict
from datetime import datetime
import json
import os
from pathlib import Path
import re
import secrets
from tempfile import TemporaryDirectory

from wf.boss.edit_state import merge_keys
from wf.deliver.changeset import relative_path, sha256, write_json
from wf.paths import REPOSITORY
from wf.view.safety import local_output

from .clone_tables import server_entries
from .devrun import compile_dev_draft
from .devrun_base import open_unity_base
from .devrun_candidate import require_client_base, require_current_base
from .drafts import DraftError
from .rehearsal_server import key_diff
from .rules_pack import PENDING

EXPORT_ROOT = REPOSITORY / "work/studio-exports"
EXPORT_NAME = re.compile(r"[a-z][a-z0-9_-]*-[A-Za-z0-9._-]+-\d{8}-\d{6}-\d{6}(?:-[0-9a-f]{12})?|corridor-[0-9]+-[a-f0-9]{32}")
TSV_HEADER = "#wf-client-data-overlay-v1\n#id\tversion\tlogical_path\tbase_sha256\tnew_sha256\tstore_key\tsource\n"
LABELS = {"overlay": "客户端覆盖层", "full": "需整包", "server": "服务端"}
WARNINGS = {"certificate": "证书表：需更新联机证书清单",
            "battle": "战斗表：PC 与安卓需同版同发"}
CERTIFICATE_TABLES = {"boss_battle_quest", "boss_battle_stage_node"}
BATTLE_TABLES = {
    "ability", "leader_ability", "action_skill", "character_status", "power_flip_action",
    "practice_quest", "advent_event_quest", "hard_multi_event_quest", "boss_battle_stage_node_group",
} | CERTIFICATE_TABLES


def file_flags(logical: str) -> list[str]:
    path = logical.removeprefix("production_en/")
    name = path.rsplit("/", 1)[-1]
    table = name.removesuffix(".orderedmap").removesuffix(".json")
    table = table.removesuffix("_iosbundled").removesuffix("_bundled")
    flags = ["certificate"] if table in CERTIFICATE_TABLES else []
    if (table in BATTLE_TABLES or path.startswith(("master/battle/", "battle/terrain/"))
            or re.search(r"\.(?:action\.dsl|esdl)(?:\.|$)", name)):
        flags.append("battle")
    return flags


def _write_file(root: Path, relative: str, raw: bytes):
    target = root / relative_path(relative)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(raw)


def _client_entries(draft, root):
    rows, files = [], []
    for logical, raw in sorted(draft.members.items()):
        if any(ord(char) < 32 for char in logical):
            raise DraftError(f"导出逻辑路径包含控制字符：{logical!r}")
        flags = file_flags(logical)
        digest = sha256(raw)
        matches = draft.unity_preimages[logical]
        base_shas = sorted({m.sha256 for m in matches if m.sha256 != digest})
        if matches and not base_shas:
            continue
        # The builder refuses certificate paths. They go through the mod and certificate chain.
        destination = "overlay" if matches and "certificate" not in flags else "full"
        if destination == "overlay":
            source = f"entries/{logical}"
            key = next((m.key for m in matches if m.layer == "store"), "-")
            rows.append((f"{draft.name}-{len(rows) + 1}", "1", logical, ",".join(base_shas), digest, key, logical))
        else:
            source = f"full/{logical}"
        _write_file(root, source, raw)
        files.append({"logicalPath": logical, "destination": destination, "flags": flags,
                      "source": source, "sha256": digest, "base": [asdict(m) for m in matches],
                      "draftBeforeSha256": draft.member_before.get(logical)})
    _write_file(root, "entries/entries.tsv",
                (TSV_HEADER + "".join("\t".join(row) + "\n" for row in rows)).encode("utf-8"))
    return files


def _formal_mirror_rows(draft):
    if draft.trial is None:
        return {}
    rows = server_entries(draft.members, draft.subject_id)
    targets = {target.removeprefix("assets/"): target for target in draft.servers}
    if missing := rows.keys() - targets.keys():
        raise DraftError("Formal character export is missing mirrors: " + ", ".join(sorted(missing)))
    rank = "cdndata/character_text_rank_p5b.json"
    if rank in targets:
        rows[rank] = rows["cdndata/character_text.json"]
    return {targets[name]: row for name, row in rows.items()}


def _server_entries(draft, server_dir, root):
    files, diff = [], []
    formal_rows = _formal_mirror_rows(draft)
    for target, raw in sorted(draft.servers.items()):
        relative_path(target)
        digest = sha256(raw)
        before_sha = draft.server_before[target]
        if before_sha == digest and target not in formal_rows:
            continue
        prior_file = None
        if server_dir is not None:
            server_root = Path(server_dir).resolve()
            prior_file = (server_root / target).resolve()
            if not prior_file.is_relative_to(server_root):
                raise DraftError(f"服务端镜像目标越界：{target}")
        before = prior_file.read_bytes() if prior_file is not None and prior_file.is_file() else None
        if (sha256(before) if before is not None else None) != before_sha:
            raise DraftError(f"服务端镜像已变化，请重新导出：{target}")
        before_doc = json.loads(before.decode("utf-8-sig")) if before is not None else {}
        after_doc = json.loads(raw.decode("utf-8-sig"))
        added, replaced, removed = key_diff(before_doc, after_doc)
        if target in formal_rows:
            cid = draft.subject_id
            expected = formal_rows[target]
            if replaced or removed:
                raise DraftError(f"{target}{(replaced or removed)[0]}: formal mirror changes an old key")
            if (before is None or added != [f"/{cid}"] or after_doc[cid] != expected[cid]
                    or raw != merge_keys(before, expected)):
                raise DraftError(f"{target}/{cid}: formal mirror differs from the client row or preimage bytes")
        source = f"server/{target}"
        _write_file(root, source, raw)
        files.append({"logicalPath": target, "destination": "server", "flags": file_flags(target),
                      "source": source, "sha256": digest})
        diff.append({"target": target, "source": source, "before_sha256": before_sha,
                     "sha256": digest, "added": added, "replaced": replaced, "removed": removed})
    write_json(root / "server-diff.json", {"schema": "wf-studio-devrun-server-diff/1", "files": diff})
    return files


def _report(document):
    rows = ["# 编辑台导出", "", f"草稿 `{document['draftName']}`，修订 {document['revision']}。",
            f"候选 SHA-256 `{document['draftHash']}`。",
            "", "## 文件与去向", "", "| 逻辑路径 | 去向 | 标记 | 导出文件 |",
            "| --- | --- | --- | --- |"]
    if entry := document.get("entry"):
        rows[4:4] = [f"原生入口 `{entry['selector']}`，类别 {entry['category']}，"
                     f"quest ID {entry['questId']}，群组 `{entry['group']}`。"]
    for item in document["files"]:
        labels = "、".join(WARNINGS[flag] for flag in item["flags"]) or "—"
        rows.append(f"| `{item['logicalPath']}` | {LABELS[item['destination']]} | {labels} | `{item['source']}` |")
    rows += ["", "## 还没完成", "", *(f"- **{item}**" for item in document["pending"])] if document["pending"] else []
    rows += ["", "## 警告", ""]
    rows += [f"- {warning}" for warning in document["warnings"]] or ["- 本次没有证书表或战斗表标记。"]
    rows += ["- 覆盖层前像来自本机 Unity 基底。发版前须核对目标 PC、安卓、适用的语言包及整表差异。",
             "", "## 下一步", ""]
    counts = document["counts"]
    if counts["overlay"]:
        rows.append("- 客户端发版方复核 `entries/entries.tsv` 前像后合入数据覆盖层。")
    if counts["full"]:
        rows.append("- 客户端发版方将 `full/` 中的整文件纳入下次 mod 包或 supplement。")
    if counts["server"]:
        rows.append("- Claude PC 会话复核 `server-diff.json` 后按服务端发布流程处理 `server/`。")
    if WARNINGS["certificate"] in document["warnings"]:
        rows.append("- 联机发版方将证书表纳入 mod store 并更新联机证书清单。")
    return "\n".join(rows) + "\n"


def export_draft(app, config, kind: str, subject_id: str, *, revision: int | None = None,
                 draft_hash: str | None = None):
    draft = compile_dev_draft(app, kind, subject_id, config=config)
    draft.require_binding(revision, draft_hash)
    if not draft.members and not draft.servers:
        raise DraftError("当前草稿没有可导出的改动")

    root = local_output(EXPORT_ROOT)
    root.mkdir(parents=True, exist_ok=True)
    now = datetime.now().astimezone()
    target = root / f"{draft.name}-{now:%Y%m%d-%H%M%S-%f}-{secrets.token_hex(6)}"
    # A completed directory becomes visible only after all payloads and reports exist.
    with TemporaryDirectory(prefix=".export-", dir=root) as staging:
        stage = Path(staging)
        base_warnings = []
        if draft.members:
            with open_unity_base(config, version=draft.base_version, require_export_layers=True) as baseline:
                require_client_base(draft, baseline)
                if baseline.store is None:
                    base_warnings.append("本次基底未挂载 PC store。归类依据为 bundle 和 supplement。")
            files = _client_entries(draft, stage)
            mismatches = [item["logicalPath"] for item in files
                          if item["base"] and item["draftBeforeSha256"]
                          and item["draftBeforeSha256"] != item["base"][0]["sha256"]]
            if mismatches:
                base_warnings.append("草稿前像与优先命中的 Unity 基底不同，合入前请逐项比对："
                                     + "、".join(f"`{path}`" for path in mismatches))
        else:
            _write_file(stage, "entries/entries.tsv", TSV_HEADER.encode("utf-8"))
            files = []
        files += _server_entries(draft, app.server_dir, stage)
        if not files:
            raise DraftError("当前草稿与 Unity 基底及服务端镜像相同")
        counts = {dest: sum(file["destination"] == dest for file in files) for dest in LABELS}
        warnings = [message for flag, message in WARNINGS.items() if any(flag in file["flags"] for file in files)]
        document = {"schema": "wf-studio-devrun-export/1", "exportId": target.name, "output": str(target),
                    "createdAt": now.isoformat(), "kind": kind, "subjectId": draft.subject_id,
                    "draftName": draft.name, **draft.binding(), "files": files,
                    "candidate": draft.manifest(),
                    "counts": counts, "warnings": [*warnings, *base_warnings],
                    "pending": [PENDING] if counts["server"] else []}
        write_json(stage / "export.json", document)
        (stage / "EXPORT.md").write_text(_report(document), encoding="utf-8", newline="\n")
        require_current_base(draft, config, server_dir=app.server_dir)
        stage.rename(target)
    return document


def open_export_directory(export_id):
    if not isinstance(export_id, str) or not EXPORT_NAME.fullmatch(export_id) or ".." in export_id:
        raise DraftError("无效的导出目录标识")
    root = local_output(EXPORT_ROOT)
    directory = root / export_id
    if directory.resolve() != directory or not (directory / "export.json").is_file():
        raise DraftError("导出目录不存在")
    if os.name != "nt":
        raise DraftError("此系统请通过显示的路径打开导出目录")
    os.startfile(directory, operation="explore", show_cmd=4)
    return {"ok": True}
