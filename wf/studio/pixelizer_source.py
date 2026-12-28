"""离线像素 JSON → 底图 → 现有 pixel_action 草稿。"""
from __future__ import annotations

import base64
import io
import json

from PIL import Image

from .drafts import DraftError
from .pixel_generate import BOX, ORIGIN, RECIPES, generate, place, trim
from .pixel_workshop_ops import PixelWorkshop, png_b64
from .vendor.pixelizer.wf_pixel_engine import read_bases

PRESERVED = {"skill_ready": "pixelart", "special_land": "special", "special_pose": "special"}
GENERATED = ("neutral", *RECIPES)


def from_bases(ops, cid, bases, *, actions=None, save=False, out_dir=None):
    """Accept read_bases output. The caller binds ops to the character/scratch view."""
    if isinstance(actions, str):
        actions = [actions]
    selected = {a.strip() for item in actions for a in item.split(",")} if actions else set(GENERATED)
    unknown = selected.difference(GENERATED, PRESERVED)
    if unknown:
        raise DraftError("未知动作：" + ", ".join(sorted(unknown)))
    images = {name: trim(Image.open(io.BytesIO(raw))) for name, (raw, _) in bases.items()}
    data = PixelWorkshop(ops).analyze(cid, draft=True)
    slots = {(f["family"], a["name"]): a for f in data["families"] for a in f["actions"]}
    neutral = slots.get(("pixelart", "neutral"), {})
    dys = sorted(c["dy"] for c in neutral.get("cells", [])) or [0]
    ground = round(dys[len(dys) // 2])
    result = {
        "characterId": cid, "saved": False, "ground": ground, "anchor": list(ORIGIN),
        "frameBox": [BOX, BOX], "bases": {k: info for k, (_, info) in bases.items()},
        "actions": [], "preserved": [
            {"family": family, "action": name, "present": (family, name) in slots,
             "message": "沿用原有，未重画" if (family, name) in slots else "原动作缺失，未重画"}
            for name, family in PRESERVED.items()],
    }
    requests = []
    for name in GENERATED:
        if name not in selected:
            continue
        slot = slots.get(("pixelart", name))
        if not slot:
            if actions:
                raise DraftError(f"当前角色缺少动作槽：{name}")
            result["actions"].append({"action": name, "message": "原动作缺失，跳过"})
            continue
        total = slot["totalFrames"]
        if name == "neutral":
            frames = [{"image": place(images["front"], ground), "duration": total, "dy": ground}]
        else:
            frames = generate(name, images, total, ground=ground)
        preview = [{"duration": f["duration"], "dy": f["dy"], "png": png_b64(f["image"])}
                   for f in frames]
        request = {"family": "pixelart", "action": name,
                   "frames": [{"png": f["png"], "duration": f["duration"], "anchor": list(ORIGIN)}
                              for f in preview]}
        checked = ops.pixel_save(cid, {**request, "dryRun": True})
        errors = [c["message"] for c in checked["checks"] if c["level"] == "error"]
        if errors:
            raise DraftError(f"{name}：" + "；".join(errors))
        item = {"action": name, "totalFrames": total, "frames": preview, "checks": checked["checks"]}
        result["actions"].append(item)
        requests.append((request, item))

    if save:
        for request, item in requests:
            item["changeId"] = ops.pixel_save(cid, request)["change"]["id"]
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
