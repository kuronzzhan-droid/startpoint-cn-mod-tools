"""Carry v1 event mutations into their explicitly locked runtime inputs."""
from copy import deepcopy

from .event_content import EditError


def _patch(target, key, before, after):
    if before == after:
        return
    if target.get(key) != before and target.get(key) != after:
        raise EditError(f"锁定事件资料与旧草稿不同：{key}")
    if after is None:
        target.pop(key, None)
    else:
        target[key] = deepcopy(after)


def project_legacy(before, after, ids):
    inputs = after["data"].get("effective_inputs", {})
    if not inputs:
        return
    old, new = before["data"], after["data"]
    old_events = {row["event_id"]: row for row in old["events"]}
    new_events = {row["event_id"]: row for row in new["events"]}
    locked = inputs.get("legacy_events")
    if isinstance(locked, dict):
        locked = locked.get("events")
    old_policy, new_policy = before["policy"], after["policy"]
    for eid in ids:
        previous, current = old_events.get(eid), new_events.get(eid)
        if isinstance(locked, list) and previous != current:
            index = next((i for i, row in enumerate(locked) if row.get("event_id") == eid), None)
            actual = locked[index] if index is not None else None
            if actual != previous and actual != current:
                raise EditError(f"锁定旧事件与草稿的编辑前版本不同：{eid}")
            if current is None and index is not None:
                locked.pop(index)
            elif current is not None and index is None:
                locked.append(deepcopy(current))
            elif index is not None:
                locked[index] = deepcopy(current)
        for lang, table in inputs.get("locales", {}).items():
            if lang not in ("zh", "en"):
                continue
            old_text = old["locales"].get(lang, {})
            new_text = new["locales"].get(lang, {})
            for key in dict.fromkeys((*old_text, *new_text)):
                if key.startswith(f"rogue.event.{eid}."):
                    _patch(table, key, old_text.get(key), new_text.get(key))
        policy = inputs.get("pool_policy", {}).get("policy")
        if isinstance(policy, dict):
            previous_rules = old_policy["events"].get(eid, {})
            current_rules = new_policy["events"].get(eid, {})
            if previous_rules != current_rules:
                policies = policy.setdefault("events", {})
                row = policies.setdefault(eid, {})
                for key in dict.fromkeys((*previous_rules, *current_rules)):
                    before = previous_rules.get(key, row.get(key))
                    _patch(row, key, before, current_rules.get(key))
                if not row or current is None:
                    policies.pop(eid, None)

            previous_ids = old_policy["event_option_ids"].get(eid)
            current_ids = new_policy["event_option_ids"].get(eid)
            if previous_ids != current_ids:
                entries = policy.setdefault("event_option_ids", {})
                runtime = entries.get(eid)
                if runtime is not None and previous_ids is not None and len(runtime) != len(previous_ids):
                    raise EditError(f"锁定旧事件的选项 ID 数量与草稿不同：{eid}")
                by_editor_id = dict(zip(previous_ids or [], runtime or []))
                projected = [by_editor_id.get(oid, oid) for oid in current_ids] if current_ids is not None else None
                _patch(entries, eid, runtime, projected)
