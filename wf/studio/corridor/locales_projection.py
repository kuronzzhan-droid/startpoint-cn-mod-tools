"""Pure projections for the corridor locale assets and AbyssI18n input."""

import json
import re
from collections import Counter
from copy import deepcopy
from dataclasses import dataclass

from .workspace import option_key, replace_option_keys

_LANGS = {"zh", "en"}
_PLACEHOLDER = re.compile(r"\{(?:[0-9]+|[A-Za-z_][A-Za-z0-9_]*)\}")
_CONTROL = re.compile(r"</?[A-Za-z][^<>\r\n]*>|[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_LEGACY_CLIENT_KEY = re.compile(r"rogue\.(?:relic\.[^.]+\.(?:name|desc)|event\.[^.]+\.(?:title|text|option\.[0-9]+))")


@dataclass(frozen=True)
class Issue:
    code: str
    key: str
    sources: tuple[str, ...]


@dataclass(frozen=True)
class Projection:
    legacy: bytes
    stories: bytes
    client: bytes
    issues: tuple[Issue, ...]
    unmapped: tuple[str, ...]


def _json_bytes(data):
    return (json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


def _check_pair(pair, key, source, issues, *, allow_empty=False):
    start = len(issues)
    if not isinstance(pair, dict) or set(pair) != _LANGS:
        issues.append(Issue("language_keys", key, (source,)))
        return False
    zh, en = pair["zh"], pair["en"]
    if not isinstance(zh, str) or not isinstance(en, str):
        issues.append(Issue("invalid_text", key, (source,)))
        return False
    if (not zh.strip() or not en.strip()) and not (allow_empty and zh == en == ""):
        issues.append(Issue("empty_text", key, (source,)))
    if Counter(_PLACEHOLDER.findall(zh)) != Counter(_PLACEHOLDER.findall(en)):
        issues.append(Issue("placeholders", key, (source,)))
    if _CONTROL.findall(zh) != _CONTROL.findall(en):
        issues.append(Issue("control_markers", key, (source,)))
    return start == len(issues)


def _checked_stories(stories, story_order, issues):
    projected = deepcopy(stories)
    for missing in sorted(story_order.keys() - projected.keys()):
        issues.append(Issue("unknown_story", missing, ("stories-v3m.zh-en.json",)))
    for story_key, story in sorted(projected.items()):
        source = f"stories-v3m.zh-en.json:{story_key}"
        for field in ("title", "body"):
            _check_pair(story.get(field, {}), f"{story_key}.{field}", f"{source}/{field}", issues)

        by_key = {}
        options = story.get("options", [])
        for index, option in enumerate(options):
            option_source = f"{source}/options/{index}"
            key = option["key"]
            if key in by_key:
                issues.append(Issue("key_conflict", key, (by_key[key][0], option_source)))
            by_key[key] = (option_source, option)
            for field in ("label", "result"):
                _check_pair(option.get(field, {}), f"{key}.{field}", f"{option_source}/{field}",
                            issues, allow_empty=field == "result")

        if story_key in story_order:
            order = story_order[story_key]
            if len(order) != len(by_key) or set(order) != by_key.keys() or len(by_key) != len(options):
                issues.append(Issue("invalid_option_order", story_key, (source,)))
            else:
                story["options"] = [by_key[key][1] for key in order]
    return projected


def project(legacy, *, stories=None, client_bindings=None, story_order=None) -> Projection:
    """Serialize independent output assets and return blocking diagnostics.

    Client aliases outside the legacy relic/event table come from the caller's
    locked source mapping. Explicit aliases also support C11 fixture targets.
    Legacy and story bytes are available for diagnostics even on errors.
    """
    bindings = client_bindings or {}
    issues = []
    unmapped = []
    candidates = {}
    client = {}
    keys = set().union(*(table.keys() for table in legacy.values()))
    for key in sorted(keys):
        pair = {lang: table[key] for lang, table in legacy.items() if key in table}
        source = f"locales_v3.json:{key}"
        valid = _check_pair(pair, key, source, issues)
        client_key = bindings.get(key)
        if client_key is None and _LEGACY_CLIENT_KEY.fullmatch(key):
            client_key = key.removeprefix("rogue.")
        if client_key is None:
            unmapped.append(key)
        else:
            candidates.setdefault(client_key, []).append((source, pair, valid))

    for key, rows in sorted(candidates.items()):
        if len(rows) > 1:
            issues.append(Issue("key_conflict", key, tuple(source for source, _, _ in rows)))
        elif rows[0][2]:
            _, pair, _ = rows[0]
            client[key] = [pair["zh"], pair["en"]]

    story_output = _checked_stories(stories or {}, story_order or {}, issues)
    return Projection(_json_bytes(legacy), _json_bytes(story_output), _json_bytes(client),
                      tuple(issues), tuple(unmapped))


def reorder_legacy_options(legacy, event_id, previous_ids, ordered_ids):
    """Move indexed translations using the draft's stable option IDs."""
    if Counter(previous_ids) != Counter(ordered_ids) or len(set(previous_ids)) != len(previous_ids):
        raise ValueError("option order must be a permutation of unique stable option IDs")
    pairs = {}
    for index, stable_id in enumerate(previous_ids):
        key = option_key(event_id, index)
        pairs[stable_id] = {lang: table[key] for lang, table in legacy.items() if key in table}
    prefix = option_key(event_id, "")
    reordered = deepcopy(legacy)
    valid_keys = {option_key(event_id, index) for index in range(len(previous_ids))}
    if any(key.startswith(prefix) and key not in valid_keys for table in legacy.values() for key in table):
        raise ValueError("option text indices must match the previous stable option order")
    replace_option_keys(reordered, event_id, [pairs[stable_id] for stable_id in ordered_ids])
    # The existing writer fills missing translations with empty strings. Keep
    # missing keys absent so projection can still report a language-key mismatch.
    for index, stable_id in enumerate(ordered_ids):
        for lang in _LANGS - pairs[stable_id].keys():
            reordered[lang].pop(option_key(event_id, index), None)
    return reordered


def lookup_client(table, key, language, args=()):
    """Offline model of AbyssI18n.t for a supplied effective table."""
    pair = table.get(key)
    value = key if pair is None else pair[1 if language == "en" else 0]
    for index, arg in enumerate(args):
        value = value.replace(f"{{{index}}}", str(arg))
    return value
