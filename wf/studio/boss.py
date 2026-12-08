"""Boss drafts share the existing delivery bridge in a separate namespace."""
from __future__ import annotations

import copy
import threading
from contextlib import contextmanager

from wf.boss.edit_state import BossEditState, digest
from wf.boss.parameters import edit_parameters
from wf.boss.parameter_semantics import parameter_report
from wf.boss.template import create_shared, REWARD_FILES
from wf.rules.catalog import result
import wf_quest_lib as codec

from .drafts import DraftError, new_change_id, now, status, validate
from .boss_store import BossDraftStore
from wf.boss.identity import safe_id


class BossRulesRejected(ValueError):
    """Blocking rule results; preview still shows every five-state result."""

    def __init__(self, message, checks, allocation=None, parameters=None):
        super().__init__(message)
        self.checks, self.allocation = checks, allocation
        self.parameters = parameters or {}


def _check_revision(draft, expected):
    if draft is None or type(expected) is not int or draft["revision"] != expected:
        raise DraftError("副本草稿修订已变更，请重新打开草稿")


def _identity(draft, quest, version):
    if draft and (draft.get("subjectKind") != "boss" or draft["characterId"] != quest
                  or draft["code"] != f"boss_{safe_id(quest)}" or draft["baseView"] != version):
        raise ValueError("boss draft identity or source version mismatch")
    if draft and any(change["kind"] != "boss" or change["target"]["quest"] != quest
                     for change in draft["changes"]):
        raise ValueError("boss draft has a mixed or foreign target")


def _requests(draft):
    changes = (draft or {}).get("changes", [])
    if len(changes) > 1:
        raise ValueError("boss draft must contain one replayable operation sequence")
    return copy.deepcopy(changes[0]["params"]["requests"]) if changes else []


def _context(state, created, document, baseline, requests, acknowledgment=False):
    from wf.boss.atlas import encounter_budget
    new_ids, existing_ids = {}, {}
    def paths(node, prefix=()):
        if isinstance(node, dict):
            for key, value in node.items():
                yield "/".join((*prefix, key))
                yield from paths(value, (*prefix, key))
    for change in state.changes:
        if change.get("resource"):
            continue
        if change["old"] is None:
            logical = change["table"]
            new_ids.setdefault(logical, []).append("/".join(change["path"]))
            existing_ids[logical] = list(paths(codec.parse_node(state.original[logical]))) if logical in state.original else []
    supplied = next((req["atlasBudget"] for req in reversed(requests) if "atlasBudget" in req), None)
    return {"custom_content": created, "new_ids": new_ids, "existing_ids": existing_ids,
            "acknowledgePreload": acknowledgment,
            "atlas_budget": encounter_budget(state, document,
                source_quest=baseline.get("quest", {}).get("id"), supplied=supplied)}


def _replay(source, quest, requests, *, server_dir=None, reserved=(), client_profile=None, provides=None,
            include_multiplayer=True):
    from wf.boss.reader import BossReader
    from wf.rules.boss import check_boss
    from .source import StudioSource
    state = BossEditState(source, server_dir=server_dir)
    state.client_profile, state.client_provides = client_profile, provides
    affected, created, allocation = [], False, None
    preload_approvals = {}
    for index, request in enumerate(requests):
        validate(request, "bossRequest")
        if request["operation"] == "create_shared":
            if index or quest not in ("new", str(int(request.get("ids", {}).get("event", "0")) * 1000 + 1)):
                raise ValueError("create_shared must be the first operation in a new boss draft")
            allocation = create_shared(state, request, reserved=reserved)
            quest, touched, created = allocation["quest"], [allocation["quest"]], True
            request["ids"] = {key: allocation[key] for key in ("event", "node")}
        elif request["operation"] == "edit":
            touched = edit_parameters(state, quest, request)
        else:
            from .boss_dispatch import apply_operation
            touched = apply_operation(state, quest, request, reserved=reserved)
        affected.extend(touched)
        for identifier in touched:
            current = BossReader(StudioSource(state)).show(identifier)
            # Confirmations belong to the same element and enemy resource rows.
            # HP/BGM edits preserve that scope; changed attributes/tiers do not.
            scope = (current["quest"]["fields"].get("recommended_element"),
                     [(e.get("table"), e.get("code"), e.get("path"), e.get("row"))
                      for e in current.get("enemies", [])])
            key = current["quest"]["selector"]
            previous_scope, approved = preload_approvals.get(key, (None, False))
            if scope != previous_scope:
                approved = False
            if "acknowledgePreload" in request:
                approved = request["acknowledgePreload"] is True
            preload_approvals[key] = (scope, approved)
    if not requests:
        return state, quest, [], None
    # Reward checks use all four server baselines, and the actual candidate tables.
    if server_dir is not None:
        for target in (*REWARD_FILES, "assets/boss_coin_shop.json", "assets/boss_coin_shop_item_category_map.json"):
            state.server(target, required=False)
    candidate = BossReader(StudioSource(state))
    before = BossReader(source)
    from wf.rules.multiplayer import MultiplayerScanner
    scanner = MultiplayerScanner(state) if include_multiplayer else None
    checks = []
    for identifier in dict.fromkeys(affected):
        document = candidate.show(identifier)
        baseline = before.show(requests[0].get("sourceQuest", "hard_multi:1006/1")) if created else before.show(identifier)
        results = check_boss(document, view=state, baseline=baseline,
                             server_changes=state.servers, server_before=state.server_original,
                             multiplayer_scanner=scanner, include_multiplayer=include_multiplayer,
                             context=_context(state, created, document, baseline, requests,
                                              preload_approvals[document["quest"]["selector"]][1]))
        results.extend(getattr(state, "shop_checks", []))
        if any(req["operation"].startswith(("terrain_", "behavior_")) for req in requests):
            from wf.boss.behavior_guards import check_behavior_positions
            results.append(check_behavior_positions(state, document))
        if any(req["operation"].startswith("behavior_") for req in requests):
            from wf.boss.behavior_loading import check_behavior_loading
            results.append(check_behavior_loading(state))
        # Five-tier edits check five quests; each result names the quest it belongs to.
        checks.extend({**entry, "quest": document["quest"]["selector"]} for entry in results)
    checks.extend(getattr(state, "parameter_checks", []))
    checks.extend(getattr(state, "weapon_checks", []))
    blocking = [entry for entry in checks if entry.get("blocking")]
    if blocking:
        raise BossRulesRejected("boss rules rejected the candidate: " + "; ".join(entry["message"] for entry in blocking),
                                checks, allocation, parameter_report(state))
    return state, quest, checks, allocation


@contextmanager
def stage_source(source):
    if getattr(source, "stage_base", None) is not None:
        yield source
        return
    from types import SimpleNamespace
    from .devrun import load_devrun_config
    from .devrun_base import open_unity_base

    with open_unity_base(load_devrun_config(), version=source.version) as base:
        yield SimpleNamespace(stage_base=base, version=source.version)


def compile_stage_replay(base, store, draft, *, server_dir, capture_base_inputs=False):
    from .boss_dispatch import replay_stage

    validate(draft)
    quest = draft["characterId"]
    _identity(draft, quest, base.version)
    state, _, checks, ids = replay_stage(base, quest, _requests(draft), server_dir=server_dir,
                                         reserved=store.stage_reservations(quest),
                                         capture_base_inputs=capture_base_inputs)
    state.verify_snapshot(draft["changes"][0]["params"]["inputs"])
    return state, checks, ids


def compile_boss(source, store, draft, *, server_dir=None, client_profile=None, provides=None):
    quest = draft["characterId"]
    if quest.startswith("stage:"):
        from wf.boss.stage_draft import stage_base

        with stage_source(source) as bound:
            state, checks, _ = compile_stage_replay(stage_base(bound), store, draft, server_dir=server_dir)
    else:
        validate(draft)
        _identity(draft, quest, source.version)
        reserved = BossEditor(source, store=store, server_dir=server_dir)._reservations(quest)
        state, _, checks, _ = _replay(source, quest, _requests(draft), server_dir=server_dir, reserved=reserved,
                                    client_profile=client_profile, provides=provides)
        state.verify_snapshot(draft["changes"][0]["params"]["inputs"])
    return {"client": state.client, "servers": state.servers,
            "server_before": {key: digest(state.server_original[key]) for key in state.servers},
            "changes": state.changes, "checks": checks, **parameter_report(state)}


class BossEditor:
    def __init__(self, source, *, store=None, server_dir=None, client_profile=None):
        self.source, self.store, self.server_dir = source, store or BossDraftStore(), server_dir
        self.client_profile = client_profile
        from .read_cache import BossReadMemo
        self._read_memo = BossReadMemo(self.source, self.store)
        self._memo_lock = threading.Lock()

    def _reservations(self, except_quest):
        from wf.boss.stage_shop import added_product_ids

        quests, nodes = [], []
        products, weapons, enhancement_products = [], [], []
        codes = []
        for entry in self.store.characters():
            identifier = entry["characterId"]
            if identifier == except_quest:
                continue
            for request in _requests(self.store.load(identifier)):
                if request["operation"] == "create_shared":
                    quests.append(identifier)
                    nodes.append(request["ids"]["node"])
                elif request["operation"] == "create_stage":
                    quests.append(request["questId"])
                if request["operation"] == "shop_add":
                    products.append(request["shop"]["productId"])
                elif request["operation"] == "stage_shop":
                    products.extend(added_product_ids(request["spec"]))
                if request["operation"] == "weapon_clone":
                    weapons.append(request["weapon"]["id"])
                    spec = request["weapon"]
                    codes.extend([spec.get("code", "boss_workshop_" + spec["id"]),
                                  spec["code"] + "_soul" if "code" in spec else "boss_workshop_soul_" + spec["id"]])
                    enhancement_products.extend(request["weapon"].get("enhancementProducts", []))
                elif request["operation"] == "weapon_materials":
                    weapons.append(request["weapon"]["id"])
                    enhancement_products.extend(stage["productId"] for stage in request["weapon"]["stages"])
        from .weapon_store import WeaponDraftStore, reservations
        standalone = reservations(WeaponDraftStore(self.store.root.parent / "weapons"))
        weapons.extend(standalone["weapons"])
        enhancement_products.extend(standalone["enhancementProducts"])
        codes.extend(standalone.get("codes", []))
        return {"quests": quests, "nodes": nodes, "products": products,
                "weapons": weapons, "enhancementProducts": enhancement_products,
                **({"codes": codes} if codes else {})}

    def canonical(self, quest):
        """One identity for every existing quest; newly allocated drafts keep IDs."""
        if quest == "new":
            return quest
        safe_id(quest)
        if quest.startswith("stage:"):
            if not _requests(self.store.load(quest)):
                raise DraftError(f"stage draft does not exist: {quest}")
            return quest
        from wf.boss.reader import BossReader
        reader = BossReader(self.source)
        try:
            selected = reader.find(quest)
        except ValueError:
            identity = quest
            if quest.startswith("hard_multi:"):
                path = quest.split(":", 1)[1].split("/")
                if len(path) == 2:
                    if path[1] != "1":
                        raise
                    identity = str(int(path[0]) * 1000 + 1)
                else:
                    identity = str(int(path[0]))
            elif not quest.isdigit():
                raise
            # An ambiguous or other-kind baseline ID cannot become a new draft.
            if any(item["id"] == identity for item in reader.list()["items"]):
                raise
            draft = self.store.load(identity)
            requests = _requests(draft)
            if requests and requests[0]["operation"] == "create_shared":
                event = requests[0].get("ids", {}).get("event")
                if event is not None and str(int(event) * 1000 + 1) == identity:
                    return identity
            raise
        canonical = selected["selector"]
        # Preserve an old ID-named draft while routing both spellings to it.
        if selected["id"] != canonical and self.store.load(selected["id"]) is not None:
            if self.store.load(canonical) is not None:
                raise DraftError(f"副本 {canonical} 已有两份别名草稿，请先解决重复草稿")
            return selected["id"]
        return canonical

    def _stage_state(self, quest, extra):
        from .boss_dispatch import apply_stage_operation, replay_stage
        from wf.boss.stage_draft import stage_base

        if quest != "new":
            quest = self.canonical(quest)
        draft = None if quest == "new" else self.store.load(quest)
        if extra is not None:
            if quest == "new":
                validate(extra, "stageCreateRequest")
            else:
                validate(extra, "stageOperationRequest")
                _check_revision(draft, extra["expectedRevision"])
        base = stage_base(self.source)
        _identity(draft, quest, base.version)
        requests = [copy.deepcopy(extra)] if draft is None else _requests(draft)
        state, identity, checks, ids = replay_stage(base, quest, requests, server_dir=self.server_dir,
                                                    reserved=self.store.stage_reservations(quest),
                                                    segments=self.store.stage_segments() if quest == "new" else None)
        if draft is not None:
            state.verify_snapshot(draft["changes"][0]["params"]["inputs"])
            if extra is not None:
                operation = copy.deepcopy(extra)
                apply_stage_operation(state, ids, operation, checks)
                requests.append(operation)
        return state, identity, requests, checks, ids

    def _state(self, quest, extra=None):
        operation = (extra or {}).get("operation", "")
        if quest.startswith("stage:") or operation == "create_stage" or operation.startswith("stage_"):
            return self._stage_state(quest, extra)
        quest = self.canonical(quest)
        draft = None if quest == "new" else self.store.load(quest)
        _identity(draft, quest, self.source.version)
        requests = _requests(draft)
        if draft and requests:
            old, _, _, _ = _replay(self.source, quest, copy.deepcopy(requests), server_dir=self.server_dir,
                                  client_profile=self.client_profile, include_multiplayer=False)
            old.verify_snapshot(draft["changes"][0]["params"]["inputs"])
        if extra is not None:
            requests.append(copy.deepcopy(extra))
        state, identity, checks, allocation = _replay(self.source, quest, requests,
            server_dir=self.server_dir, reserved=self._reservations(quest), client_profile=self.client_profile)
        return state, identity, requests, checks, allocation

    def read(self, quest):
        return self._cached_read(quest)

    def _cached_read(self, quest, section=None):
        if quest.startswith("stage:"):
            with self.store.write_transaction():
                return self._read_current(quest, section)
        from .read_cache import BossReadMemo
        with self._memo_lock:
            if (self._read_memo.source is not self.source or self._read_memo.store is not self.store):
                self._read_memo = BossReadMemo(self.source, self.store)
            memo = self._read_memo
        def compute(source):
            editor = BossEditor(source, store=self.store, server_dir=self.server_dir,
                                client_profile=self.client_profile)
            return editor._read_current(quest, section)
        try:
            return memo.get((quest, section, self.client_profile, str(self.server_dir)), compute)
        except (ValueError, KeyError, OSError, TypeError) as exc:
            raise DraftError(str(exc)) from exc

    def _read_current(self, quest, section=None):
        from wf.boss.reader import BossReader
        from .source import StudioSource
        try:
            state, identity, requests, checks, allocation = self._state(quest)
            if identity.startswith("stage:"):
                from wf.boss.stage_activity import latest_activity
                from wf.boss.stage_draft import StageInputs
                from wf.boss.stage_encounter import latest_encounter, read_encounter
                from wf.boss.stage_shop import latest_shop

                if section not in (None, "encounter", "activity", "shops"):
                    raise DraftError("stage detail sections are provided by their domain editors")
                inputs = StageInputs(state.raw, state.readonly_table, state.server)
                encounter = read_encounter(inputs, allocation, latest_encounter(checks))
                response = {"questId": identity, "checks": checks, "runtime": "未执行"}
                if section == "encounter":
                    return {**response, "section": section, "data": encounter}
                activity = latest_activity(checks)
                if section == "activity":
                    return {**response, "section": section, "data": activity}
                shop = latest_shop(checks) or (activity["shop"] if activity else None)
                if section == "shops":
                    return {**response, "section": section, "data": shop}
                from wf.boss.stage_practice import latest_practice
                from wf.boss.stage_rewards import GROUPS

                rewards = {name: inputs.table(logical).get(allocation["reward"], {})
                           for name, (logical, _) in GROUPS.items()} if activity else {}
                return {**response, "boss": None, "allocation": allocation, "encounter": encounter,
                        "practice": latest_practice(checks), "activity": activity,
                        "shop": shop, "rewards": rewards, "changeset": self.store.load(identity)}
            from .boss_dispatch import draft_weapons
            reader = BossReader(StudioSource(state))
            document = reader.show(identity)
            if not requests:
                from wf.rules.multiplayer import check_multiplayer
                checks.extend(check_multiplayer(document, state))
            if section is not None:
                from .boss_dispatch import inspect_section
                result = {"questId": identity, "section": section,
                          "data": inspect_section(state, document, section, requests),
                          "checks": checks, "runtime": "未执行"}
            else:
                from .boss_hp import add_quest_hp
                add_quest_hp(document, reader)
                result = {"questId": identity, "boss": document,
                          "draftWeapons": draft_weapons(state, requests),
                          "changeset": self.store.load(identity), "checks": checks,
                          **parameter_report(state), "runtime": "未执行"}
            if hasattr(self.source, "note_server"):
                self.source.note_server(state)
            return result
        except (ValueError, KeyError, OSError, TypeError) as exc:
            raise DraftError(str(exc)) from exc

    def preview(self, quest, request):
        try:
            validate(request, "bossRequest")
            state, identity, _, checks, allocation = self._state(quest, request)
            return {"ok": True, "questId": identity, "allocation": allocation,
                    "changes": state.changes, "serverTargets": sorted(state.servers),
                    "checks": checks, **parameter_report(state), "runtime": "未执行"}
        except (ValueError, KeyError, OSError, TypeError) as exc:
            # The summary stays first; rule rejections also carry every result
            # so the editor can show which rule blocks and what still passes.
            rules = exc.checks if isinstance(exc, BossRulesRejected) else []
            allocation = exc.allocation if isinstance(exc, BossRulesRejected) else None
            parameters = exc.parameters if isinstance(exc, BossRulesRejected) else {}
            return {"ok": False, "questId": quest, "allocation": allocation, "checks": [
                result("boss.inputs", "问题", str(exc), blocking=True), *rules], **parameters, "runtime": "未执行"}

    def inspect(self, quest, section):
        return self._cached_read(quest, section)

    def save(self, quest, expected_revision=None):
        if not quest.startswith("stage:"):
            return self.store.save(quest)
        with self.store.write_transaction():
            _check_revision(self.store.load(quest), expected_revision)
            try:
                self._state(quest)
            except (ValueError, KeyError, OSError, TypeError) as exc:
                raise DraftError(str(exc)) from exc
            return self.store.save(quest)

    def apply(self, quest, request):
        try:
            validate(request, "bossRequest")
            creating_stage = quest == "new" and request["operation"] == "create_stage"
            with (self.store.write_transaction(), self.store._lock,
                  self.store.stage_numbering_transaction(creating_stage)):
                state, identity, requests, checks, allocation = self._state(quest, request)
                if not state.client and not identity.startswith("stage:"):
                    raise ValueError("boss request produces no changes")
                change = {"id": new_change_id(), "kind": "boss", "title": "副本草稿",
                          "createdAt": now(), "target": {"quest": identity},
                          "params": {"requests": requests, "inputs": state.snapshot()},
                          "files": [], "pending": [],
                          "checks": [{"level": "warn" if c.get("category") != "联机风险"
                                      and c["status"] in {"待验证", "问题"} else "info",
                                      "code": c["rule"], "message": c["message"]} for c in checks]}
                with self.store.reserve_segments(getattr(state, "next_segments", None)):
                    draft = self.store.put_change(identity, f"boss_{safe_id(identity)}",
                                                  str(state.version) if identity.startswith("stage:") else self.source.version,
                                                  change)
            return {"ok": True, "questId": identity, "allocation": allocation,
                    "change": change, "changeset": draft, "status": status(draft), "checks": checks,
                    **parameter_report(state), "runtime": "未执行"}
        except (ValueError, KeyError, OSError, TypeError) as exc:
            raise DraftError(str(exc)) from exc
