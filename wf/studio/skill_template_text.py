"""Keep the skill rows, client text and existing server mirrors consistent."""
import json
from pathlib import Path

import wf_quest_lib as codec
from wf.balance.rows import split_leaf, join_leaf
from wf.boss.edit_state import merge_keys
from wf.text.edit import _encode
from wf.text.json_patch import parse_mirror, patch_columns
from wf.text.model import CHARACTER as CHAR, CHARACTER_TEXT as TEXT, SERVER_TARGETS
from .drafts import DraftError, sha256


def client_text(inputs, cid, skills):
    raw = inputs.require(TEXT)
    table = codec.parse_node(raw)
    if cid not in table:
        raise DraftError("技能模板缺少角色文案行")
    rows = split_leaf(table[cid], "character_text")
    if len(rows) != 1 or len(rows[0]) < 10:
        raise DraftError("角色文案行不足 c0..c9")
    if set(skills) - {"1", "2", "3"}:
        raise DraftError("技能模板文案镜像仅支持原生 1..3 档位")
    sync_skill_columns(rows[0], skills)
    return _encode(raw, table, {**table, cid: join_leaf(table[cid], rows)})


def sync_skill_columns(row, skills):
    """Copy exact native skill text without touching identity or leader columns."""
    if len(row) < 10:
        raise DraftError("角色文案行不足 c0..c9")
    for level in ("1", "2", "3"):
        start = 2 + 2 * int(level)
        if level in skills:
            rows = split_leaf(skills[level], "action_skill")
            if len(rows) != 1 or len(rows[0]) < 2:
                raise DraftError(f"action_skill/{level}: 缺少唯一一行的 c0/c1")
            row[start:start + 2] = rows[0][:2]
        else:
            row[start:start + 2] = ["" if not value else "(None)" for value in row[start:start + 2]]


def mirror_location(server_dir, target):
    return target if (Path(server_dir) / "assets").is_dir() else target.removeprefix("assets/")


def project_template_text(servers, cid, row):
    """A template owns skill columns only. Rank membership comes from the input."""
    documents = {target: parse_mirror(servers[target]) for target in SERVER_TARGETS}
    applicable = [target for target in SERVER_TARGETS if cid in documents[target]]
    if not applicable:
        primary = SERVER_TARGETS[0]
        servers[primary] = merge_keys(servers[primary], {cid: [row]})
        return
    for target in applicable:
        raw = servers[target]
        current = documents[target][cid]
        if not (isinstance(current, list) and current and isinstance(current[0], list)
                and len(current[0]) == len(row) and all(isinstance(value, str) for value in current[0])):
            raise DraftError(f"技能模板服务端文案列与客户端不一致：{target}/{cid}")
        servers[target] = patch_columns(raw, cid, {column: row[column] for column in range(4, 10)
                                                   if row[column] != current[0][column]})


def check_template_ability_request(request):
    from .ability_text import split_operations
    numeric, _ = split_operations(request.get("operations", []))
    if any(operation["table"] == "action_skill" for operation in numeric):
        raise DraftError("技能模板的结构和参数在技能模板页修改，技能名和描述可在文案页编辑")


def template_edit_state(source, draft, inputs, before_template):
    """Replay the second ability phase against the compiled template and sparse mirrors."""
    from .ability import AFTER_TEMPLATE, _guard_inputs, _replay_into, _requests
    from .ability_engine import EditState
    from .ability_text import load_mirrors
    from wf.text.model import cells

    cid = draft["characterId"]
    state = EditState(source)
    requests = _requests(draft, AFTER_TEMPLATE)
    if any(value is not None for value in inputs.values()):
        load_mirrors(state, **inputs)
        state.servers.update(before_template)
        project_template_text(state.servers, cid, cells(state.table(TEXT)[cid]))
    for request in requests:
        check_template_ability_request(request)
    _replay_into(state, cid, requests, inputs)
    _guard_inputs(state, draft, AFTER_TEMPLATE)
    return state


def finish_template_edits(source, draft, server_dir, members, servers, before, changes, checks):
    """Use the same post-template state for editor reads and final compilation."""
    from .ability import AFTER_TEMPLATE, _finish, _requests
    from .character_clone import overlay_source

    if server_dir is None:
        raise DraftError("技能模板交付需要 server_dir 核对角色与两层文案镜像")
    inputs = dict(server_dir=server_dir, server_text=None, server_rank=None)
    replayed = template_edit_state(overlay_source(source, members), draft, inputs,
                                  {target: servers[target] for target in SERVER_TARGETS if target in servers})
    state = _finish(replayed, _requests(draft, AFTER_TEMPLATE))
    members.update({("common", logical): raw for logical, raw in state.client.items()})
    for target in SERVER_TARGETS:
        servers.pop(target, None)
        before.pop(target, None)
        if target in state.servers:
            path = mirror_location(server_dir, target)
            servers[path] = state.servers[target]
            before[path] = sha256(state.server_original[target])
    changes.extend(state.changes)
    checks.extend(state.checks)


def server_character_mirror(members, cid, server_dir, servers, before):
    """Synchronize the legacy CDN character row from the final template candidate."""
    target = mirror_location(server_dir, "assets/cdndata/character.json")
    path = Path(server_dir) / target
    if not path.is_file():
        raise DraftError("技能模板缺少服务端镜像基线：" + target)
    raw = path.read_bytes()
    current = servers.get(target, raw)
    if not isinstance(json.loads(current), dict):
        raise DraftError("服务端镜像必须是对象：" + target)
    row = split_leaf(codec.parse_node(members["common", CHAR])[cid], CHAR)
    servers[target] = merge_keys(current, {cid: row})
    before.setdefault(target, sha256(raw))
