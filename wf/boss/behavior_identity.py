"""Candidate-only reverse identity references that prevent isolated renaming."""
from __future__ import annotations

import zlib
import wf_mod_tool as maps
import wf_quest_lib as codec

from . import schema as s
from .behavior_wire import decode_wire_tree

GENERAL_FUNNEL = 'master/battle/boss/funnel/general_funnel.orderedmap'
STANDARD_FUNNEL = 'master/battle/boss/funnel/standard_funnel.orderedmap'
WATCH = 'master/battle/boss/general_enemy_watch.orderedmap'
STATES = 'master/battle/boss/general_boss_state.orderedmap'
VARIABLES = 'master/battle/boss/general_boss_variable.orderedmap'


def _table(state, logical):
    raw = state.raw(logical)
    if raw is None:
        raise ValueError(f'missing identity reference table: {logical}')
    # The legacy recursive codec cannot represent a valid zero-key map.
    index = maps.read_orderedmap_raw_rows_from_bytes(raw, logical)
    if not index.keys:
        return {}
    read_table = getattr(state, 'readonly_table', None)
    return read_table(logical) if read_table is not None else codec.parse_node(raw)


def standard_boss_identity_links(tree):
    """Read the shared EnemyDsl wire fields containing fixed Boss identities."""
    from wf.rules.boss_preload import walk
    from wf.rules.rogue_lineage import standard_funnel_boss_references

    links = standard_funnel_boss_references("esdl", lambda value: [value], lambda _: tree)
    target = tree.get("damage_share_target_boss_id")
    if s.present(target):
        if not isinstance(target, str):
            raise ValueError("malformed ESDL damage-share target")
        links.add(("damage_share", target))
    for node in walk(tree):
        # EnemyDsl NextState.GeneralBossAlive packs as TG with the Boss ID last.
        if isinstance(node, list) and len(node) == 5 and node[0] in ("TG", "GeneralBossAlive"):
            if not isinstance(node[4], str):
                raise ValueError("malformed ESDL GeneralBossAlive target")
            links.add(("GeneralBossAlive", node[4]))
    return sorted((kind, code) for kind, code in links if s.present(code))


def identity_references(state, *, include_general=False):
    """Scan every current tier and ESDL, retaining concrete incoming links.

    Mirrors the established rogue-builder identity lock, without its cached
    external-store loader. A malformed/missing source prevents certification.
    """
    evidence = []

    def add(code, kind, logical, path):
        if code not in ('', '(None)', None):
            evidence.append({'target': code, 'kind': kind, 'logical': logical,
                             'path': list(path)})

    for path, text in s.iter_leaves(_table(state, GENERAL_FUNNEL)):
        for index, row in enumerate(s.parse_rows(text)):
            add(s.cell(row, 32), 'damage_share c32', GENERAL_FUNNEL, (*path, str(index)))
    for path, _ in s.iter_leaves(_table(state, WATCH)):
        if len(path) < 5:
            raise ValueError(f'malformed identity watch path: {path}')
        if path[3] == '1':
            add(path[4], 'enemy_watch partner', WATCH, path)
    for path, text in s.iter_leaves(_table(state, STATES)):
        for index, row in enumerate(s.parse_rows(text)):
            if s.cell(row, 29) == '15':
                add(s.cell(row, 30), 'GeneralBossAlive c29=15/c30', STATES, (*path, str(index)))
    if include_general:
        for path, text in s.iter_leaves(_table(state, s.GENERAL_BOSS)):
            for index, row in enumerate(s.parse_rows(text)):
                add(s.cell(row, 40), 'GeneralBoss damage_share c40', s.GENERAL_BOSS, (*path, str(index)))
    decoded = {}
    from wf.rules.rogue_lineage import standard_funnel_boss_references

    def load(logical):
        if logical not in decoded:
            raw = state.raw(logical)
            if raw is None:
                raise ValueError(f'missing EnemyDsl identity resource: {logical}')
            decoded[logical] = decode_wire_tree(raw)
        return decoded[logical]

    for path, text in s.iter_leaves(_table(state, STANDARD_FUNNEL)):
        if include_general:
            logical = s.cell(s.parse_rows(text)[0], 0).removesuffix('.esdl.amf3.deflate') + '.esdl.amf3.deflate'
            links = standard_boss_identity_links(load(logical))
        else:
            links = standard_funnel_boss_references(
                {'entry': text}, lambda value: s.parse_rows(value)[0], load)
        for kind, code in links:
            add(code, 'StandardFunnel ' + kind, STANDARD_FUNNEL, path)
    if include_general and state.raw(s.STANDARD_BOSS) is not None:
        for path, text in s.iter_leaves(_table(state, s.STANDARD_BOSS)):
            for index, row in enumerate(s.parse_rows(text)):
                logical = s.cell(row, 1).removesuffix('.esdl.amf3.deflate') + '.esdl.amf3.deflate'
                for kind, code in standard_boss_identity_links(load(logical)):
                    add(code, 'StandardBoss ' + kind, s.STANDARD_BOSS, (*path, str(index)))
    return evidence


def require_rename_safe(state, code, *, include_general=False):
    try:
        links = identity_references(state, include_general=include_general)
    except (ValueError, TypeError, IndexError, KeyError, zlib.error) as error:
        raise ValueError(f'identity-locked scan degraded; cannot rename {code}: {error}') from error
    hits = [item for item in links if item['target'] == code]
    if hits:
        chain = '; '.join(f"{item['kind']} {item['logical']}/{'/'.join(item['path'])} -> {code}"
                          for item in hits)
        raise ValueError(f'identity-locked boss {code}; isolated rename would break: {chain}')


def clone_self_watches(state, code, alias):
    """Copy the complete GeneralBoss self subtree, retaining every routine."""
    node = _table(state, WATCH).get('1', {}).get(code)
    if node is not None:
        if not isinstance(node, dict):
            raise ValueError(f'malformed GeneralBoss self watch: {code}')
        # These keys identify routines, not enemy identities. A routine whose
        # name happens to equal the old enemy code must keep that name too.
        state.set_leaf(WATCH, ['1', alias], node, new=True)


def clone_routine_watches(state, code, routine, target):
    """Keep the client's watch[1][code][routine] lookup reachable after rename."""
    if routine == target:
        return
    node = _table(state, WATCH).get('1', {}).get(code, {})
    if routine in node:
        state.set_leaf(WATCH, ['1', code, target], node[routine], new=True)
