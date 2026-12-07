"""Native terrain mechanism parameters and their scene resource requirements."""
from __future__ import annotations

import re

from .schema import cell, present
from .terrain_objects import bounds, coordinate, fresh_objects, geometry, layer, point, require_within_bounds

# YakumonoParser and ObjectTypeTools read these from type, rather than Tiled properties.
_BUMPER = re.compile(r"BUMPER#(?i:(big|small)_(always|usual|fever))")
_BUMPER_ANIMATIONS = tuple(
    f"battle/field_object/common/yakumono/bumper/bumper_{size}/bumper_{size}"
    for size in ("big", "small")
)
_TRANSIT_ANIMATIONS = ("battle/common/layer0/transit_pod_open", "battle/common/layer0/transit_pod_absorb")
_COORDINATES = ("x", "y", "width", "height")
_ASSET_NAME = re.compile(r"battle/(?:[a-zA-Z0-9_-]+/)*[a-zA-Z0-9_-]+")


def mechanism_info(obj):
    token = obj.get("type")
    match = _BUMPER.fullmatch(token) if isinstance(token, str) else None
    if match is None:
        return None
    return {"object_id": obj.get("id"), "kind": "BUMPER", "size": match[1].lower(),
            "availableTime": match[2].lower(), "rect": geometry(obj), "runtime_point": point(obj)}


def edit_mechanism(tree, request):
    group = layer(tree, request["layer"])
    action = request["action"]
    if action not in ("add", "update", "delete"):
        raise ValueError(f"unknown mechanism action: {action}")
    obj = None
    fields = {"action", "layer", "kind", "objectId", "size", "availableTime", *_COORDINATES}
    if request.keys() - fields:
        raise ValueError("unsupported mechanism parameter")
    if action == "add":
        if request.keys() & {"objectId"} or request.get("kind") != "BUMPER":
            raise ValueError("unsupported mechanism kind or supplied object ID")
        if not {"size", "availableTime", "x", "y"} <= request.keys():
            raise ValueError("BUMPER add requires size, availableTime, x and y")
        edited = {"name": "", "visible": True, "width": 0, "height": 0, "rotation": 0}
        before = {}
    else:
        identifier = request["objectId"]
        matches = [obj for obj in group["objects"] if obj.get("id") == identifier]
        if type(identifier) is not int or len(matches) != 1:
            raise ValueError(f"expected one terrain object with ID {identifier}")
        obj = matches[0]
        token = obj.get("type", "")
        match = _BUMPER.fullmatch(token) if isinstance(token, str) else None
        if match is None or request.get("kind", "BUMPER") != "BUMPER":
            raise ValueError(f"unsupported mechanism kind: {token}")
        if action == "delete":
            if request.keys() & {"size", "availableTime", *_COORDINATES}:
                raise ValueError("BUMPER delete takes no geometry or parameters")
            group["objects"].remove(obj)
            return
        before = {"size": match[1].lower(), "availableTime": match[2].lower()}
        edited = dict(obj)
    size = request.get("size", before.get("size"))
    available = request.get("availableTime", before.get("availableTime"))
    if size not in ("big", "small") or available not in ("always", "usual", "fever"):
        raise ValueError("invalid BUMPER size or availableTime")
    if obj is None or {"size", "availableTime"} & request.keys():
        edited["type"] = f"BUMPER#{size.upper()}_{available.upper()}"
    for key in _COORDINATES:
        if key in request:
            edited[key] = coordinate(request[key], size=key in {"width", "height"})
    if obj is None or geometry(obj) != geometry(edited):
        require_within_bounds(edited, bounds(group), layer_name=str(group["name"]))
    if obj is None:
        group["objects"].extend(fresh_objects(tree, [edited], respect_next_id=True))
    else:
        obj.update(edited)


def _asset_variants(animation):
    if not _ASSET_NAME.fullmatch(animation) or "/" not in animation.removeprefix("battle/"):
        raise ValueError(f"invalid scene animation path: {animation}")
    if animation.startswith(("battle/common/layer0/", "battle/common/layer1/")):
        sheet = animation.rsplit("/", 1)[0]
    else:
        parent = animation.rsplit("/", 1)[0]
        sheet = parent + "/" + parent.rsplit("/", 1)[-1]
    return (
        (animation + ".parts.amf3.deflate", animation + ".parts.json",
         animation + ".frame.amf3.deflate", animation + ".frame.json"),
        (animation + ".timeline.amf3.deflate", animation + ".timeline.json"),
        (sheet + ".atlas.amf3.deflate", sheet + ".atlas.json"),
        (sheet + ".png", sheet + ".atf"),
    )


def scene_dependencies(raw, row, *, multiwave, has_bumper):
    """Resolve the field animations and standard bumper preloads in the candidate view."""
    required = (0, 7, 8, 9) if multiwave else (0, 9)
    for index in required:
        if not present(cell(row, index)):
            raise ValueError(f"field c{index} animation is missing")
    animations = {cell(row, index) for index in (range(10) if multiwave else (*range(7), 9))
                  if present(cell(row, index))}
    if multiwave:
        animations.update(_TRANSIT_ANIMATIONS)
    if has_bumper:
        animations.update(_BUMPER_ANIMATIONS)
    paths = set()
    for animation in sorted(animations):
        for variants in _asset_variants(animation):
            found = next((path for path in variants if raw(path) is not None), None)
            if found is None:
                raise ValueError(f"scene/atlas dependency is missing: {variants[0]}")
            paths.add(found)
    if has_bumper:
        sound = "sound_effect/yakumono/se_bumper.mp3"
        if raw(sound) is None:
            raise ValueError(f"scene sound dependency is missing: {sound}")
        paths.add(sound)
    return sorted(paths)
