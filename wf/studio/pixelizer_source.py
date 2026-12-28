"""离线像素 JSON → 底图 → 现有 pixel_action 草稿。"""
from __future__ import annotations

import base64
import io
import json
from pathlib import Path, PureWindowsPath

from PIL import Image

from .drafts import DraftError
from .pixel_generate import BOX, ORIGIN, RECIPES, generate, place, trim
from .pixel_workshop_ops import PixelWorkshop, png_b64
from .vendor.pixelizer.wf_pixel_engine import read_bases, render_base

PRESERVED = {"skill_ready": "pixelart", "special_land": "special", "special_pose": "special"}
GENERATED = ("neutral", *RECIPES)


def _sprite(base):
    raw, info = base
    image = Image.open(io.BytesIO(raw))
    if "center_x" in info:
        image.info["wf_center_x"] = info["center_x"]
    return trim(image)


def read_frames(path: Path):
    """Resolve and validate the full manifest before opening a draft."""
    root = path.resolve().parent
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise DraftError("frames.json 必须是动作到帧列表的映射")
    manual = {}
    cache = {}
    for name, entries in data.items():
        if name not in GENERATED and name not in PRESERVED:
            raise DraftError(f"未知动作：{name}")
        if not isinstance(entries, list) or not entries:
            raise DraftError(f"{name} 需要非空帧列表")
        manual[name] = []
        for index, entry in enumerate(entries):
            label = f"{name}[{index}]"
            if not isinstance(entry, dict) or set(entry) != {"path", "duration", "dy"}:
                raise DraftError(f"{label} 需要 path、duration、dy")
            rel, duration, dy = entry["path"], entry["duration"], entry["dy"]
            if type(duration) is not int or duration < 1 or type(dy) is not int:
                raise DraftError(f"{label} duration 必须为正整数，dy 必须为整数")
            if not isinstance(rel, str) or not rel or PureWindowsPath(rel).anchor or ":" in rel:
                raise DraftError(f"{label} 需要相对路径")
            source = (root / rel).resolve()
            if not source.is_relative_to(root) or not source.is_file():
                raise DraftError(f"{label} 必须是清单目录内的文件：{rel}")
            if source not in cache:
                try:
                    cache[source] = _sprite(render_base(source.read_bytes()))
                except (ValueError, OSError) as exc:
                    raise DraftError(f"{label} ({rel})：{exc}") from None
            manual[name].append({"image": cache[source], "duration": duration, "dy": dy})
    return manual


def from_bases(ops, cid, bases, *, manual=None, actions=None, save=False, out_dir=None):
    """Accept read_bases output. The caller binds ops to the character/scratch view."""
    manual = manual or {}
    if isinstance(actions, str):
        actions = [actions]
    selected = {a.strip() for item in actions for a in item.split(",")} if actions else set(GENERATED).union(manual)
    unknown = selected.difference(GENERATED, PRESERVED)
    if unknown:
        raise DraftError("未知动作：" + ", ".join(sorted(unknown)))
    images = {name: _sprite(base) for name, base in bases.items()}
    data = PixelWorkshop(ops).analyze(cid, draft=True)
    slots = {(f["family"], a["name"]): a for f in data["families"] for a in f["actions"]}
    neutral = slots.get(("pixelart", "neutral"), {})
    dys = sorted(c["dy"] for c in neutral.get("cells", [])) or [0]
    ground = round(dys[len(dys) // 2])
    overridden = selected.intersection(manual)
    result = {
        "characterId": cid, "saved": False, "ground": ground, "anchor": list(ORIGIN),
        "frameBox": [BOX, BOX], "bases": {k: info for k, (_, info) in bases.items()},
        "actions": [], "preserved": [
            {"family": family, "action": name, "present": (family, name) in slots,
             "message": "沿用原有，未重画" if (family, name) in slots else "原动作缺失，未重画"}
            for name, family in PRESERVED.items() if name not in overridden],
    }
    special_totals = {name: sum(f["duration"] for f in manual[name])
                      for name in overridden if PRESERVED.get(name) == "special"}
    requests = []
    for name in (*GENERATED, *PRESERVED):
        if name not in selected or (name in PRESERVED and name not in manual):
            continue
        family = PRESERVED.get(name, "pixelart")
        slot = slots.get((family, name))
        if not slot:
            if actions or name in manual:
                raise DraftError(f"当前角色缺少动作槽：{name}")
            result["actions"].append({"action": name, "message": "原动作缺失，跳过"})
            continue
        total = slot["totalFrames"]
        if name in manual:
            frames = [{**f, "image": place(f["image"], f["dy"])} for f in manual[name]]
            total = sum(f["duration"] for f in frames)
        elif name == "neutral":
            frames = [{"image": place(images["front"], ground), "duration": total, "dy": ground}]
        else:
            frames = generate(name, images, total, ground=ground)
        preview = [{"duration": f["duration"], "dy": f["dy"], "png": png_b64(f["image"])}
                   for f in frames]
        request = {"family": family, "action": name,
                   "frames": [{"png": f["png"], "duration": f["duration"], "anchor": list(ORIGIN)}
                              for f in preview]}
        checked = ops.pixel_save(cid, {**request, "dryRun": True}, special_totals=special_totals)
        errors = [c["message"] for c in checked["checks"] if c["level"] == "error"]
        if errors:
            raise DraftError(f"{name}：" + "；".join(errors))
        item = {"family": family, "action": name, "totalFrames": total, "frames": preview, "checks": checked["checks"]}
        result["actions"].append(item)
        requests.append((request, item))

    if save:
        for request, item in requests:
            item["changeId"] = ops.pixel_save(cid, request, special_totals=special_totals)["change"]["id"]
        result["saved"] = bool(requests)
    if out_dir:
        out_dir.mkdir(parents=True, exist_ok=True)
        for name, (raw, info) in bases.items():
            filename = name + ".png"
            (out_dir / filename).write_bytes(raw)
            result["bases"][name] = {**info, "file": filename}
        for item in result["actions"]:
            for index, frame in enumerate(item.get("frames", [])):
                filename = f"{item['action']}_{index:02d}.png"
                (out_dir / filename).write_bytes(base64.b64decode(frame.pop("png")))
                frame["file"] = filename
        (out_dir / "manifest.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n",
                                               encoding="utf-8")
    return result
