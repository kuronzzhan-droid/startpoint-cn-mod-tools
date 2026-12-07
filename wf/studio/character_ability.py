"""Author and replay one formal character's ability slots and text as a single change."""
from __future__ import annotations

from copy import deepcopy

from wf.balance.engine import _assert_equal
from wf.rules.catalog import with_metadata
from wf.text.model import ACTION_SKILL, CHARACTER, CHARACTER_TEXT, CUSTOM, LEADER, custom_text

from . import character_create
from .ability import _fingerprints, _finish, _guard_inputs, _identity, _requests, describe_state
from .ability_engine import EditState, apply_operation, leader_precedents, validate_formal_rows
from .ability_text import apply_character_text, seed_character_mirrors, split_operations, workspace_for
from .character_strings import EMPTY, bound_rows, private_references, validate_invokes
from .clone_ids import character_claims, character_collisions
from .drafts import DraftError, new_change_id, now, sha256, status, validate
from .ids import canonical


def _leader_name(state, cid, text):
    columns = text.get("character_text", {})
    if set(columns) - {"0", "3", "10"}:
        raise DraftError("Formal character text accepts name c0, title c3 and leader name c10")
    change = columns.get("10")
    if change:
        _assert_equal(state.character(cid)[18], change["old"], f"character/{cid} c18")
        if not change["new"].strip():
            raise DraftError(f"character_text/{cid} c10: leader name is empty")
    return change


def _operate(state, cid, operations, identity, authored, leader_name):
    for operation in operations:
        table, key = operation["table"], operation["key"]
        if table == "action_skill":
            raise DraftError("action_skill edits must be compiled before C06")
        canonical("character", key)
        if operation["op"] == "attach_key":
            slot = operation["slot"]
            if table == "ability" and not 1 <= slot <= 6:
                raise DraftError("ability slot must be 1..6")
            if table == "leader_ability" and not leader_name:
                raise DraftError("attaching leader_ability c17 requires a c18/c10 name assertion")
            if (table, operation["old_key"]) in authored:
                raise DraftError(f"{table}/{operation['old_key']}: edit private rows or revert the ability change")
            if "rows" in operation:
                private = identity["abilityKeys"][slot - 1] if table == "ability" else identity["leaderAbilityKey"]
                if key != private:
                    raise DraftError(f"{table}/{key}: slot {slot} requires private key {private}")
                authored.add((table, key))
            elif operation.get("shared_ok") is not True:
                raise DraftError(f"{table}/{key}: select an existing key explicitly with shared_ok")
        elif (table, key) not in authored:
            raise DraftError(f"{table}/{key}: only draft-owned rows may be edited")
        apply_operation(state, cid, operation, sync_leader=bool(leader_name))


def _replay(source, candidate, draft, requests, *, server_dir, rank_text, extra=None):
    cid = draft["characterId"]
    validate(draft)
    if "characterCreate" not in draft or source.version != draft["baseView"]:
        raise DraftError("Formal ability editing requires a formal character draft on the current baseView")
    _identity(candidate, cid, draft)
    state = EditState(candidate)
    character = state.character(cid)
    if any(key not in EMPTY for key in (character[17], *character[19:25])):
        raise DraftError(f"character/{cid}: Formal ability candidate must start with empty leader and ability slots")
    saved = next((c for c in draft["changes"] if c["kind"] == "ability_edit"), None)
    if saved and (saved["params"].get("rankText") is not rank_text or
                  sum(c["kind"] == "ability_edit" for c in draft["changes"]) != 1):
        raise DraftError("Formal ability saved ability change or rank mirror applicability differs")

    baseline = EditState(source)
    if cid in baseline.table(CHARACTER) or cid in baseline.table(CHARACTER_TEXT):
        raise DraftError(f"character/{cid}: formal character key already exists in the base")
    if type(rank_text) is not bool:
        raise DraftError("rank_text must describe whether the sparse rank row applies")
    from wf.balance.rows import join_leaf, split_leaf
    from .skill_template_text import sync_skill_columns
    table = state.table(CHARACTER_TEXT)
    leaf = table[cid]
    text_rows = split_leaf(leaf, "character_text")
    if len(text_rows) != 1:
        raise DraftError(f"character_text/{cid}: expected one native row")
    skills = state.table(ACTION_SKILL).get(character[8])
    if not isinstance(skills, dict) or character[8] != draft["code"]:
        raise DraftError(f"action_skill/{character[8]}: expected the formal character's private skill")
    sync_skill_columns(text_rows[0], skills)
    updated = join_leaf(leaf, text_rows)
    if updated != leaf:
        state.write_table(CHARACTER_TEXT, {**table, cid: updated})
    text_row = seed_character_mirrors(state, cid, server_dir=server_dir, rank_text=rank_text)
    _assert_equal(character[18], text_row[10], f"character/{cid} c18 / character_text c10")
    identity = character_claims(draft)
    precedents = leader_precedents(baseline.table(LEADER))
    baseline_strings = baseline.table(CUSTOM)
    # The authority for precedents and shared strings is the unmodified view.
    for logical in (LEADER, CUSTOM):
        _assert_equal(sha256(state.read_raw(logical)[0]), sha256(baseline.original[logical]),
                      f"Formal ability base {logical}")

    authored, owned, shared, reserved = set(), set(), set(), set()
    all_requests = [*requests, extra] if extra is not None else requests
    for index, request in enumerate(all_requests):
        if index == len(requests):
            _guard_inputs(state, draft)
        validate(request, "abilityRequest")
        text = dict(request.get("text", {}))
        operations, skill_text = split_operations(request.get("operations", []))
        if skill_text:
            if "action_skill" in text:
                raise DraftError("action_skill text must appear in operations or text, not both")
            if any(op["key"] != character[8] or op.get("character", cid) != cid
                   for op in request["operations"] if op["table"] == "action_skill"):
                raise DraftError(f"action_skill text must target {character[8]} on character {cid}")
            text["action_skill"] = skill_text
        leader_name = _leader_name(state, cid, text)
        _operate(state, cid, operations, identity, authored, leader_name)
        if leader_name and state.character(cid)[17] in EMPTY:
            raise DraftError(f"character/{cid}: leader name requires a bound leader key")
        shared.update(canonical("string_id", key) for key in request.get("shared_strings", ()))
        bound = list(bound_rows(state, cid))
        for table, key, rows in bound:
            validate_formal_rows(table, key, rows, precedents)
        names, references = private_references(bound, authored, shared)
        if text:
            try:
                apply_character_text(state, cid, text, references=references, private_names=names, owned=owned)
            except ValueError as exc:
                field, sep, detail = str(exc).partition(": ")
                if field.startswith("character_text.") and field.removeprefix("character_text.").isdigit():
                    raise DraftError(f"character_text/{cid}/c{field.rsplit('.', 1)[1]}{sep}{detail}") from exc
                if field.startswith("action_skill.") and field.count(".") == 2:
                    raise DraftError(f"action_skill/{draft['code']}/{field.split('.', 1)[1].replace('.', '/')}{sep}{detail}") from exc
                raise
        validate_invokes(state, bound, authored, owned=owned, shared=shared, baseline_strings=baseline_strings)
        reserved = names | owned
        if index + 1 == len(requests) and saved["params"].get("reservations", {}) != {
            "string_id": sorted(reserved)
        }:
            raise DraftError("Formal ability saved private string reservations differ from replay")

    if extra is None:
        _guard_inputs(state, draft)
    _finish(state, all_requests)
    return state, sorted(reserved)


def _check_claims(source, store, draft, server_dir):
    reasons = character_collisions(source, store, character_claims(draft), server_dir=server_dir,
                                   exclude=store.directory(draft["characterId"]))
    if reasons:
        raise DraftError("；".join(reasons))


def compile_character_abilities(source, candidate, store, draft, *, server_dir, rank_text=False):
    """Replay C06 over C02/C05 bytes, with a sparse rank row only when applicable."""
    state, _ = _replay(source, candidate, draft, _requests(draft),
                       server_dir=server_dir, rank_text=rank_text)
    _check_claims(source, store, draft, server_dir)
    return {"client": state.client, "servers": state.servers,
            "before": {key: sha256(state.original[key]) for key in state.client},
            "server_before": {key: sha256(state.server_original[key]) for key in state.servers},
            "changes": state.changes, "checks": state.checks}


class CharacterAbilityEditor:
    """C12A adapter. candidate_source(draft) builds the pre-C06 view for that draft."""

    def __init__(self, source, store, candidate_source, *, server_dir, rank_text=False, composed=False):
        self.source = source
        self.store = store
        self.candidate_source = candidate_source
        self.server_dir = server_dir
        self.rank_text = rank_text
        self.composed = composed

    def _edit(self, cid, draft, request=None):
        state, reserved = _replay(self.source, self.candidate_source(draft), draft, _requests(draft),
                                  server_dir=self.server_dir, rank_text=self.rank_text, extra=request)
        if draft["characterId"] != cid:
            raise DraftError("Formal ability editing draft characterId does not match the requested character")
        return state, reserved

    def read(self, cid):
        draft = self.store.load(cid)
        if not draft:
            raise DraftError(f"formal character draft is missing: {cid}")
        state, _ = self._edit(cid, draft)
        _check_claims(self.source, self.store, draft, self.server_dir)
        workspace = workspace_for(state)
        custom = workspace.table(CUSTOM)
        strings = {key: custom_text(custom[key]) for key in workspace.custom_keys(cid)}
        return {**describe_state(state, cid), "revision": draft["revision"], "strings": strings}

    def text_panel(self, cid, text=None, *, light=False):
        """Read or lint TextTab from the same revision and mirrors as formal ability replay."""
        from .text_panel import state_panel
        draft = self.store.load(cid)
        if not draft:
            raise DraftError(f"formal character draft is missing: {cid}")
        state, _ = self._edit(cid, draft)
        _check_claims(self.source, self.store, draft, self.server_dir)
        return {**state_panel(self.source, state, cid, text=text, light=light), "revision": draft["revision"]}

    def _prepare(self, cid, request, revision):
        draft = character_create._current(self.store, cid, revision)
        state, reserved = self._edit(cid, draft, request)
        hashes = _fingerprints(state)
        if self.composed:
            # The owning stages may change other columns on these rows. The
            # ability/text operations themselves assert every old value they edit.
            hashes = {key: digest for key, digest in hashes.items()
                      if key not in {CHARACTER, CHARACTER_TEXT, ACTION_SKILL}}
        change = {"id": new_change_id(), "kind": "ability_edit", "title": "词条、队长技与字符串",
                  "createdAt": now(), "target": {"character": cid},
                  "params": {"requests": [*_requests(draft), deepcopy(request)],
                             "inputSha256": hashes, "rankText": self.rank_text,
                             "reservations": {"string_id": reserved}},
                  "files": [], "pending": [], "checks": []}
        draft["changes"] = [c for c in draft["changes"] if c["kind"] != "ability_edit"] + [change]
        _check_claims(self.source, self.store, draft, self.server_dir)
        return draft, state, change

    def preview(self, cid, request, *, expected_revision):
        _, state, _ = self._prepare(cid, request, expected_revision)
        return {"characterId": cid, "revision": expected_revision, "changes": state.changes,
                "serverTargets": list(state.servers), "checks": with_metadata(state.checks, "balance"), "runtime": "未执行"}

    def apply(self, cid, request, *, expected_revision):
        with self.store.transaction():
            draft, state, change = self._prepare(cid, request, expected_revision)
            draft = self.store.put_change(cid, draft["code"], draft["baseView"], change)
        return {"change": change, "changeset": draft, "status": status(draft),
                "checks": with_metadata(state.checks, "balance"), "runtime": "未执行"}

    def save(self, cid, *, expected_revision):
        with self.store.transaction():
            draft = character_create._current(self.store, cid, expected_revision)
            self._edit(cid, draft)
            return character_create.save(self, {"characterId": cid, "code": draft["code"]},
                                         expected_revision=expected_revision, server_dir=self.server_dir)
