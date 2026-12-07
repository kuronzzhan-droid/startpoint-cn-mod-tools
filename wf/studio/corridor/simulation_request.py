"""Wire request for a paired offline run."""
import re

from .oracle import _check_numbers
from .runner.inputs import InputError

DEFAULT_SEEDS = tuple(range(20))
DEFAULT_NOW_MS = 1764650000000
SHA256 = re.compile(r"[0-9a-f]{64}")
PARTY_SLOTS = ("main", "unison", "weapons", "souls")
PATH_OPS = {
    "choose_start": {"element"}, "choose_pack": {"index"}, "move": {"node_id"},
    "event_choose": {"option_id", "option_index", "index", "target_id", "character_id", "equipment_id",
                     "altar_index", "contract_ids"},
    "shop_buy": {"slot"},
    "shop_service": {"kind", "character_id", "equipment_id", "curse_instance_id"},
    "rest_choose": {"option", "character_id"},
    "reward_pick": {"index", "choice_id", "offer_id", "reward_claim_id"},
    "reward_reroll": {"offer_id", "reward_claim_id"},
    "resolve_supply": {"offer_id", "decline", "discard_instance_id"},
}


def _integer(value, minimum, maximum, field):
    if type(value) is not int or not minimum <= value <= maximum:
        raise InputError("INVALID_SIMULATION_REQUEST", field, actual=value)
    return value


def _choice(value, allowed, field):
    if value not in allowed:
        raise InputError("INVALID_SIMULATION_REQUEST", field, actual=value)
    return value


def _path(value, max_steps):
    if not isinstance(value, list) or len(value) >= max_steps:
        raise InputError("INVALID_SIMULATION_REQUEST", "/path")
    visited = set()
    for index, row in enumerate(value):
        pointer = f"/path/{index}"
        if not isinstance(row, dict) or set(row) != {"at", "op", "body"}:
            raise InputError("INVALID_SIMULATION_REQUEST", pointer)
        at = _integer(row["at"], 2, max_steps, pointer + "/at")
        op, body = row["op"], row["body"]
        if at in visited or not isinstance(op, str) or op not in PATH_OPS:
            raise InputError("INVALID_SIMULATION_REQUEST", pointer)
        visited.add(at)
        if not isinstance(body, dict) or body.keys() - PATH_OPS[op]:
            raise InputError("INVALID_SIMULATION_REQUEST", pointer + "/body")
        _check_numbers(body, pointer + "/body")
    return sorted(value, key=lambda row: row["at"])


def _party(value):
    if value is None:
        return None
    if not isinstance(value, dict) or value.keys() != set(PARTY_SLOTS):
        raise InputError("INVALID_SIMULATION_REQUEST", "/party")
    for slot in PARTY_SLOTS:
        entries = value[slot]
        if not isinstance(entries, list) or len(entries) != 3:
            raise InputError("INVALID_SIMULATION_REQUEST", f"/party/{slot}")
        for index, item in enumerate(entries):
            if item is not None:
                _integer(item, 1, 2**53 - 1, f"/party/{slot}/{index}")
    return value


def normalize(request):
    fields = {"revision", "seeds", "now_ms", "strategy", "path", "party", "ascension",
              "entry_mode", "element_mode", "max_steps", "stop_at", "battle_mode"}
    if not isinstance(request, dict) or "revision" not in request or request.keys() - fields:
        raise InputError("INVALID_SIMULATION_REQUEST", "/")
    seeds = request.get("seeds", list(DEFAULT_SEEDS))
    if not isinstance(seeds, list) or not 1 <= len(seeds) <= len(DEFAULT_SEEDS):
        raise InputError("INVALID_SIMULATION_REQUEST", "/seeds")
    for index, seed in enumerate(seeds):
        _integer(seed, 0, 2**32 - 1, f"/seeds/{index}")
    if len(set(seeds)) != len(seeds):
        raise InputError("INVALID_SIMULATION_REQUEST", "/seeds")
    max_steps = _integer(request.get("max_steps", 400), 1, 400, "/max_steps")
    ascension = _integer(request.get("ascension", 0), 0, 10, "/ascension")
    entry_mode = _choice(request.get("entry_mode", "main"), ("main", "endless"), "/entry_mode")
    if entry_mode == "endless" and ascension != 10:
        raise InputError("INVALID_SIMULATION_REQUEST", "/ascension", expected=10, actual=ascension)
    return {
        "revision": _integer(request["revision"], 0, 2**53 - 1, "/revision"),
        "seeds": seeds, "now_ms": _integer(request.get("now_ms", DEFAULT_NOW_MS), 1, 8640000000000000, "/now_ms"),
        "strategy": _choice(request.get("strategy", "fixed"), ("fixed",), "/strategy"),
        "path": _path(request.get("path", []), max_steps), "party": _party(request.get("party")),
        "ascension": ascension, "entry_mode": entry_mode, "max_steps": max_steps,
        "element_mode": _choice(request.get("element_mode", "fixed"), ("fixed", "all"), "/element_mode"),
        "stop_at": _choice(request.get("stop_at", "act_end"), ("act_end", "run_end"), "/stop_at"),
        "battle_mode": _choice(request.get("battle_mode", "script"), ("script", "real"), "/battle_mode"),
    }
