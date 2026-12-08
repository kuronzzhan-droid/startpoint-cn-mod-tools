"""Boss-only draft storage; kind-qualified selectors never become directory paths."""
from contextlib import contextmanager
import json
import os
from pathlib import Path

from wf.boss.identity import safe_id, from_directory
from wf.paths import REPOSITORY

from .cache_locks import KeyedLocks
from .drafts import DraftStore, DraftError, default_root, validate


_WRITES = KeyedLocks()


class BossDraftStore(DraftStore):
    def __init__(self, root=None, *, delivery_roots=None):
        super().__init__(root if root is not None else default_root() / "boss")
        self.delivery_roots = tuple(delivery_roots) if delivery_roots is not None else (
            REPOSITORY / "work/studio-deliveries/boss",
            REPOSITORY / "work/studio-deliveries/scenes",
            REPOSITORY / "work/studio-exports",
        )

    def write_transaction(self):
        return _WRITES.hold(self.root.resolve())

    @property
    def stage_allocation_file(self):
        return self.root.parent / "stage-allocation.json"

    def stage_segments(self):
        from wf.boss.stage_numbering import parse_segments

        try:
            raw = self.stage_allocation_file.read_bytes()
        except FileNotFoundError:
            return None
        return parse_segments(json.loads(raw))

    @contextmanager
    def stage_numbering_transaction(self, creating):
        if not creating:
            yield
            return
        lock = self.stage_allocation_file.with_suffix(".lock")
        lock.parent.mkdir(parents=True, exist_ok=True)
        # Hold a byte-range lock across allocation and draft save. The OS
        # releases it when the process exits, including after an interruption.
        with lock.open("a+b") as stream:
            stream.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
            yield

    @contextmanager
    def reserve_segments(self, segments):
        """Advance before saving the draft. An interrupted write cannot reuse a number."""
        if segments is None:
            yield
            return
        target = self.stage_allocation_file
        previous = target.read_bytes() if target.exists() else None
        raw = json.dumps({"version": 1, "segments": segments}, indent=2).encode("utf-8") + b"\n"
        _write_allocation(target, raw)
        try:
            yield
        except Exception:
            if previous is None:
                target.unlink()
            else:
                _write_allocation(target, previous)
            raise

    def stage_reservations(self, except_quest):
        from wf.boss.stage_shop import added_product_ids

        used = {"quests": set(), "rewards": set(), "products": set()}

        def reserve(quest, request):
            if request["operation"] == "create_stage":
                used["quests"].add(request["questId"])
                used["rewards"].add(request.get("rewardId", request["questId"]))
            elif request["operation"] == "create_shared":
                used["quests"].add(quest)
                used["rewards"].add(str(12_200_000 + int(request["ids"]["event"])))
            elif request["operation"] == "shop_add":
                used["products"].add(request["shop"]["productId"])
            elif request["operation"] == "stage_shop":
                used["products"].update(added_product_ids(request["spec"]))

        def reserve_draft(draft):
            quest = draft.get("characterId")
            for change in draft.get("changes", []):
                if change.get("kind") == "boss":
                    for request in change["params"]["requests"]:
                        reserve(quest, request)

        def reserve_scene(draft):
            from wf.boss.schema import SCORE_REWARD, RARE_SCORE_REWARD

            payload = draft.get("payload", {})
            if payload.get("creation"):
                used["quests"].update(tier["quest"] for tier in payload["tiers"])
                used["rewards"].update(entry["path"][0] for entry in payload["creation"]["tableTargets"]
                                       if entry["logical"] in (SCORE_REWARD, RARE_SCORE_REWARD))
                used["products"].update(item["id"] for item in payload.get("shops", ()))

        for entry in self.characters():
            quest = entry["characterId"]
            if quest != except_quest:
                draft = self.load(quest)
                if draft is not None:
                    reserve_draft(draft)
        for filename in sorted((self.root.parent / "scenes").glob("*/changeset.json")):
            reserve_scene(_read_reservation(filename))
        for root in self.delivery_roots:
            root = Path(root)
            for filename in sorted(root.glob("*/inputs/draft.json")):
                draft = _read_reservation(filename)
                if draft.get("subjectKind") == "boss" and draft.get("characterId") != except_quest:
                    reserve_draft(draft)
                reserve_scene(draft)
            for filename in sorted(root.glob("*/export.json")):
                exported = _read_reservation(filename)
                quest = exported.get("subjectId", "")
                if exported.get("kind") == "boss" and quest.startswith("stage:") and quest != except_quest:
                    safe_id(quest)
                    legacy_id = quest.split(":")[1]
                    used["quests"].add(legacy_id)
                    # P5 Stage exports predating numeric segments used the same
                    # number for quest and reward. Current segments also keep
                    # their own durable reward cursor.
                    used["rewards"].add(legacy_id)
        return used

    def directory(self, cid):
        try:
            directory = self.root / safe_id(cid)
        except ValueError as exc:
            raise DraftError(str(exc)) from exc
        if not directory.resolve().is_relative_to(self.root.resolve()):
            raise DraftError("boss draft directory escapes its namespace")
        return directory

    def load(self, cid):
        try:
            draft = super().load(cid)
        except (ValueError, OSError, TypeError) as exc:
            raise DraftError(f"无法读取副本草稿：{exc}") from exc
        if draft is not None:
            validate(draft)
            if (draft.get("subjectKind") != "boss" or draft.get("characterId") != cid
                    or draft.get("code") != f"boss_{safe_id(cid)}"):
                raise DraftError("boss draft identity / namespace mismatch")
            if any(change["kind"] != "boss" or change["target"]["quest"] != cid for change in draft["changes"]):
                raise DraftError("boss draft contains a foreign change target")
            _validate_stage_identity(cid, draft)
        return draft

    def load_or_new(self, cid, code, base_view):
        if code != f"boss_{safe_id(cid)}":
            raise DraftError("boss draft code / identity mismatch")
        draft = super().load_or_new(cid, code, base_view)
        if draft.get("subjectKind", "boss") != "boss":
            raise DraftError("boss and character draft namespaces cannot be mixed")
        draft["subjectKind"] = "boss"
        if cid.startswith("stage:") and not draft["changes"]:
            draft["baseView"] = base_view
        return draft

    def _write(self, cid, changeset):
        if (changeset.get("subjectKind") != "boss" or changeset.get("characterId") != cid
                or changeset.get("code") != f"boss_{safe_id(cid)}"
                or any(c.get("kind") != "boss" or c.get("target", {}).get("quest") != cid
                       for c in changeset.get("changes", []))):
            raise DraftError("boss draft identity / namespace mismatch")
        _validate_stage_identity(cid, changeset)
        if not cid.startswith("stage:"):
            return super()._write(cid, changeset)
        directory = self.directory(cid)
        existed = directory.exists()
        try:
            super()._write(cid, changeset)
        except OSError:
            (directory / "changeset.json.tmp").unlink(missing_ok=True)
            if not existed and directory.is_dir() and not any(directory.iterdir()):
                directory.rmdir()
            raise

    def characters(self):
        result = []
        for folder in sorted(self.root.iterdir()) if self.root.is_dir() else []:
            if not folder.is_dir():
                continue
            try:
                cid = from_directory(folder.name)
            except ValueError:
                continue
            draft = self.load(cid)
            if draft:
                result.append({"characterId": cid, "code": draft["code"], "changes": len(draft["changes"]),
                               "updatedAt": draft["updatedAt"], "savedAt": draft["savedAt"]})
        return result


def _read_reservation(filename):
    try:
        return json.loads(filename.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}  # A concurrently removed local delivery no longer reserves an ID.


def _write_allocation(target, raw):
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".json.tmp")
    try:
        temporary.write_bytes(raw)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def _validate_stage_identity(cid, draft):
    changes = draft["changes"]
    if not changes:
        return
    if cid.startswith("stage:") and len(changes) != 1:
        raise DraftError("stage draft must have one replay sequence")
    for change in changes:
        first, *tail = change["params"]["requests"]
        if cid.startswith("stage:"):
            if (first["operation"] != "create_stage" or "stage:" + first.get("questId", "") != cid
                    or any(not req["operation"].startswith("stage_") for req in tail)):
                raise DraftError("stage draft replay identity mismatch")
        elif any(req["operation"] == "create_stage" or req["operation"].startswith("stage_")
                 for req in (first, *tail)):
            raise DraftError("stage operations require an independent stage identity")
