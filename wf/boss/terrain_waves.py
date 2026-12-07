"""Wave/zone linkage and terrain validation shared by the stage compilers."""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
import re

from .terrain_mechanisms import mechanism_info
from .terrain_objects import (bounds, coordinate, fresh_objects, geometry, groups,
                              move_to_bounds, next_id, objects, require_within_bounds)

_EXITS = ("GATE", "TRANSIT")
_CLONEABLE = {"BOUNDS", "RETURN_LANE_GUIDE", "CUSTOM_POSITION", "COFFIN", *_EXITS}


class PositionReferenceError(ValueError):
    def __init__(self, index, reference):
        self.index = index
        super().__init__(f"{reference['source']}: wave {reference['wave']} references missing "
                         f"CUSTOM_POSITION {reference['name']}")


def wave_groups(tree):
    named = {}
    for group in groups(tree):
        name = group.get("name")
        if not isinstance(name, str) or name in named or not isinstance(group.get("objects"), list):
            raise ValueError(f"invalid or duplicate terrain wave: {name}")
        named[name] = group
    if not named or named.keys() != {str(index) for index in range(len(named))}:
        raise ValueError("terrain wave names must be contiguous from 0")
    return named


def _copy_layer(tree, group):
    added = deepcopy(group)
    used = {obj.get("id") for wave in groups(tree) for obj in wave["objects"] if type(obj.get("id")) is int}
    reassign = []
    for obj in added["objects"]:
        if type(obj.get("id")) is not int:
            continue
        if obj["id"] not in used:
            used.add(obj["id"])
            continue
        token = obj.get("type", "")
        if not (token in _CLONEABLE or re.fullmatch(r"WALL\d*", token) or mechanism_info(obj)):
            raise ValueError(f"cannot reassign object ID of unsupported terrain kind {token}")
        reassign.append(obj)
    tree["nextobjectid"] = max(next_id(tree), max(used, default=0) + 1, tree.get("nextobjectid", 1))
    for obj, replacement in zip(reassign, fresh_objects(tree, reassign, respect_next_id=True)):
        obj["id"] = replacement["id"]
    if "id" in added:
        ids = [entry["id"] for entry in tree["layers"] if type(entry.get("id")) is int]
        if added["id"] in ids:
            added["id"] = max(max(ids, default=0) + 1, tree.get("nextlayerid", 1))
        tree["nextlayerid"] = max(added["id"] + 1, tree.get("nextlayerid", 1))
    return added


def project_waves(tree, order, *, append=(), transition=None):
    """Project terrain waves in new zone order. Return the tree and old-to-new wave keys.

    S02 supplies the selected original wave names and any new donor objectgroups, then
    uses the same mapping for zone rows and S03 references. Omitted waves are deleted.
    A transition donor supplies proven GATE/TRANSIT objects when a former final wave
    becomes a nonfinal wave.
    """
    tree = deepcopy(tree)
    known = wave_groups(tree)
    if (not isinstance(order, list) or any(not isinstance(name, str) or name not in known for name in order)
            or len(set(order)) != len(order) or not (order or append)):
        raise ValueError("waveOrder must select distinct existing wave names and leave at least one wave")
    transition = transition if transition is not None else next(
        (wave for wave in known.values() if all(objects(wave, kind) for kind in _EXITS)), None)
    projected = [known[name] for name in order]
    spare = iter(projected)
    layers = []
    for entry in tree["layers"]:
        replacement = next(spare, None) if entry.get("type") == "objectgroup" else entry
        if replacement is not None:
            layers.append(replacement)
    tree["layers"] = layers
    for donor in append:
        group = _copy_layer(tree, donor)
        projected.append(group)
        tree["layers"].append(group)
    for index, group in enumerate(projected):
        group["name"] = str(index)
        if index == len(projected) - 1:
            group["objects"] = [obj for obj in group["objects"] if obj.get("type") not in _EXITS]
            continue
        for kind in _EXITS:
            if objects(group, kind):
                continue
            candidates = objects(transition, kind) if transition is not None else []
            if not candidates:
                raise ValueError(f"wave {index} needs {kind} from a native transition donor")
            copied = [move_to_bounds(obj, bounds(transition), bounds(group)) for obj in candidates]
            for obj in copied:
                require_within_bounds(obj, bounds(group), layer_name=str(index))
            group["objects"].extend(fresh_objects(tree, copied, respect_next_id=True))
    return tree, {name: str(index) for index, name in enumerate(order)}


def validate_layout(tree, *, zone_waves=None, references=(), cooperative=False):
    """Validate candidate wave structure and resolve references in projected numbering."""
    waves = wave_groups(tree)
    if zone_waves is not None and set(zone_waves) != waves.keys():
        raise ValueError(f"zone/terrain wave mismatch: zone={sorted(zone_waves)}, terrain={sorted(waves)}")
    names_by_wave = {}
    for name, wave in waves.items():
        counts = Counter(obj.get("type") for obj in wave["objects"])
        boundary = geometry(bounds(wave))
        for key, value in boundary.items():
            coordinate(value, size=key in {"width", "height"})
        if min(boundary["width"], boundary["height"]) <= 0:
            raise ValueError(f"wave {name} BOUNDS must have positive width and height")
        if not any(isinstance(token, str) and re.fullmatch(r"WALL\d*", token) for token in counts):
            raise ValueError(f"wave {name} is missing WALL")
        if not counts["RETURN_LANE_GUIDE"]:
            raise ValueError(f"wave {name} is missing RETURN_LANE_GUIDE")
        positions = [obj.get("name") for obj in objects(wave, "CUSTOM_POSITION")]
        valid_names = all(isinstance(label, str) and label for label in positions)
        if not positions or not valid_names or len(set(positions)) != len(positions):
            raise ValueError(f"wave {name} has missing, empty or duplicate CUSTOM_POSITION names")
        names_by_wave[name] = set(positions)
        if cooperative and counts["COFFIN"] != 9:
            raise ValueError(f"wave {name} requires 9 cooperative COFFIN objects, got {counts['COFFIN']}")
        if len(waves) > 1:
            for kind in _EXITS:
                final = name == str(len(waves) - 1)
                if final and counts[kind]:
                    raise ValueError(f"wave {name} requires 0 {kind}, got {counts[kind]}")
                if not final and not counts[kind]:
                    raise ValueError(f"wave {name} needs {kind}")
    for index, ref in enumerate(references):
        if ref["name"] not in names_by_wave.get(ref["wave"], ()):
            raise PositionReferenceError(index, ref)
