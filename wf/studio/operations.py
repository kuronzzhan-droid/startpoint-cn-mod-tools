"""Draft operations shared by the HTTP API and ``python -m wf.studio.draft``.

Inputs are the JSON request bodies described in
``schemas/studio-draft.schema.json`` (``portraitRequest`` / ``pixelRequest`` /
``voiceRequest``); every resulting change is schema-validated by
:class:`~wf.studio.drafts.DraftStore` before it is written.
"""
from __future__ import annotations

import base64
import binascii
import io
import re

import wf_assets
import wf_ui_derive_gate as _gate

from . import voice as voice_mod
from .assets import AssetIndex
from .characters import list_characters
from .drafts import DraftError, DraftStore, new_change_id, now, sha256, status, validate
from .pixel_import import PixelImporter, request_frames
from .portrait import GROUP_LABEL as GROUP_LABELS, GROUPS as GROUP_SPECS, SHAPE_LABEL as SHAPE_LABELS
from .portrait import SLOT_USE as SLOT_USES, PortraitService

ROOT_DIR = {"common": "common", "medium": "medium", "android": "android"}


def b64(text: str, what: str) -> bytes:
    try:
        return base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError, TypeError):
        raise DraftError(f"{what} 不是合法的 base64") from None


class DraftOps:
    def __init__(self, source, *, store: DraftStore | None = None, assets: AssetIndex | None = None,
                 characters=None):
        self.source = source
        self.store = store or DraftStore()
        self.assets = assets or AssetIndex(source)
        self._characters = characters
        self.portraits = PortraitService(source, self.assets, self.store)
        self.pixels = PixelImporter(source)

    # -- character identity -------------------------------------------
    def character_list(self) -> list[dict]:
        if callable(self._characters):
            return self._characters()
        if self._characters is None:
            self._characters = list_characters(self.source)
        return self._characters

    def character(self, cid: str) -> dict:
        from .character_clone import ops_for
        bound = ops_for(self, cid)
        if bound is not self:
            return bound.character(cid)
        rows = self.source.table("character").get(cid)
        if not rows or not rows[0]:
            raise DraftError(f"角色 {cid} 不在当前视图")
        summary = next((c for c in self.character_list() if c["id"] == cid), {})
        if not summary and getattr(self.source, "_clone_cid", None) == cid:
            from wf_wiki_catalog import ELEMENTS
            text = self.source.table("text").get(cid, [[]])[0]
            summary = {"name": text[0] if text else rows[0][0], "element": ELEMENTS.get(rows[0][3], "")}
        return {"id": cid, "code": rows[0][0], "element": summary.get("element", ""),
                "name": summary.get("name", "")}

    def official_codes(self) -> list[str]:
        items = self.character_list()
        codes = [c["code"] for c in items if c.get("origin") == "official"]
        return codes or [c["code"] for c in items]

    # -- helpers ----------------------------------------------------------
    def _file_maker(self, cid: str, writer=None, *, directory="files"):
        """Draft file entries; ``writer(relative, data)`` stages a file instead of writing it now."""
        def make(logical: str, root: str, data: bytes, encoding: str, *, approximate: bool, note: str = "") -> dict:
            relative = f"{directory}/{ROOT_DIR[root]}/{logical}"
            (writer or (lambda rel, raw: self.store.write_file(cid, rel, raw)))(relative, data)
            from .deliver_media import read_root
            base_raw = read_root(self.source, root, logical)
            entry = {"logical": logical, "root": root, "draft": relative, "sha256": sha256(data), "size": len(data),
                     "encoding": encoding,
                     "base": {"sha256": sha256(base_raw) if base_raw is not None else None,
                              "layer": self.assets.locate(logical)},
                     "approximate": approximate}
            if encoding == "png":
                entry["storeSha256"] = sha256(wf_assets.png_encode(data))
            elif encoding == "mp3":
                entry["storeSha256"] = sha256(wf_assets.mp3_encode(data))
            if note:
                entry["note"] = note
            return entry
        return make

    def _commit(self, cid: str, code: str, kind: str, built: dict) -> dict:
        change = {"id": new_change_id(), "kind": kind, "title": built["title"], "createdAt": now(),
                  "target": built["target"], "params": built["params"], "files": built["files"],
                  "pending": built["pending"], "checks": built["checks"]}
        changeset = self.store.put_change(cid, code, self.source.version, change)
        return {"change": change, "changeset": changeset, "status": status(changeset)}

    # -- read -----------------------------------------------------------
    def draft(self, cid: str) -> dict:
        changeset = self.store.load(cid)
        return {"characterId": cid, "changeset": changeset, "status": status(changeset),
                "actions": ACTIONS}

    # -- portrait -------------------------------------------------------
    def portrait_info(self, cid: str, form: str) -> dict:
        from .character_clone import ops_for
        bound = ops_for(self, cid)
        if bound is not self:
            return bound.portrait_info(cid, form)
        info = self.character(cid)
        result = self.portraits.source_info(cid, info["code"], form, info["element"])
        result["groups"] = [{"name": name, "label": GROUP_LABELS[name], **spec} for name, spec in GROUP_SPECS.items()]
        result["slotSizes"] = SLOT_SIZES
        result["shapeSlots"] = list(SHAPE_SLOTS)
        result["shapeLabels"] = SHAPE_LABELS
        result["slotUse"] = SLOT_USES
        result["notes"] = PORTRAIT_NOTES
        return result

    def portrait_upload(self, cid: str, form: str, png_b64: str) -> dict:
        from .character_clone import ops_for
        bound = ops_for(self, cid)
        if bound is not self:
            return bound.portrait_upload(cid, form, png_b64)
        if form not in ("0", "1"):
            raise DraftError("立绘槽只有 _0 / _1")
        self.character(cid)
        uploaded = self.portraits.upload_source(cid, form, b64(png_b64, "PNG"))
        return {"upload": uploaded, "info": self.portrait_info(cid, form)}

    def portrait_save(self, cid: str, request: dict) -> dict:
        from .character_clone import ops_for
        bound = ops_for(self, cid)
        if bound is not self:
            return bound.portrait_save(cid, request)
        validate(request, "portraitRequest")
        info = self.character(cid)
        built = self.portraits.build_change(cid=cid, code=info["code"], element=info["element"], request=request,
                                            official_codes=self.official_codes(),
                                            make_file=self._file_maker(cid))
        return self._commit(cid, info["code"], "portrait", built)

    def mask_png(self, slot: str) -> bytes:
        return self.portraits.mask_png(slot, self.official_codes())

    # -- pixel ----------------------------------------------------------
    def pixel_save(self, cid: str, request: dict, *, special_totals=None) -> dict:
        from .character_clone import ops_for
        bound = ops_for(self, cid)
        if bound is not self:
            return bound.pixel_save(cid, request, special_totals=special_totals)
        validate(request, "pixelRequest")
        info = self.character(cid)
        frames = request_frames(request)
        durations = [int(item["duration"]) for item in request["frames"]]
        totals = {}
        if request["family"] == "special":
            totals = {c["target"]["action"]: c["params"]["totalFrames"]
                      for c in (self.store.load(cid) or {}).get("changes", [])
                      if c["kind"] == "pixel_action" and c["target"]["family"] == "special"}
            totals.update(special_totals or {})
        result = self._pixel_importer(cid, request["family"]).check(
            info["code"], request["family"], request["action"], frames, durations,
            anchors=[item["anchor"] for item in request["frames"]], totals=totals)
        for index, (image, item) in enumerate(zip(frames, request["frames"])):
            x, y = item["anchor"]
            if not (-image.width <= x <= image.width * 2 and -image.height <= y <= image.height * 2):
                result["checks"].append({"level": "warn", "code": "pixel.anchor_far",
                                         "message": f"第 {index + 1} 帧锚点远离帧图"})
        if request.get("dryRun"):
            return {"dryRun": True, **result}
        if any(c["level"] == "error" for c in result["checks"]):
            raise DraftError("检查未通过：" + "；".join(c["message"] for c in result["checks"] if c["level"] == "error"))
        family, action = request["family"], request["action"]
        stored = []
        for index, (image, item) in enumerate(zip(frames, request["frames"])):
            out = io.BytesIO()
            image.save(out, "PNG", optimize=True)
            data = out.getvalue()
            relative = f"files/pixel/{family}/{action}/frame_{index:03d}.png"
            self.store.write_file(cid, relative, data)
            stored.append({"file": relative, "sha256": sha256(data), "duration": int(item["duration"]),
                           "anchor": [round(float(v), 2) for v in item["anchor"]],
                           "width": image.width, "height": image.height})
        base = f"character/{info['code']}/pixelart/"
        sheet = "sprite_sheet" if family == "pixelart" else "special_sprite_sheet"
        reason = f"生成时编译 {action} 新帧与时间轴并保留其它动作槽（wf deliver）"
        built = {
            "title": f"像素 {family}/{action}（{len(stored)} 帧）",
            "target": {"family": family, "action": action},
            "params": {"frames": stored, "totalFrames": sum(f["duration"] for f in stored),
                       "originalTotalFrames": result["originalTotalFrames"], "budget": result["budget"],
                       **({"origin": request["origin"]} if isinstance(request.get("origin"), dict) else {})},
            "files": [],
            "pending": [{"logical": base + sheet + ".png", "reason": reason},
                        {"logical": base + sheet + ".atlas.amf3.deflate", "reason": reason},
                        {"logical": base + family + ".timeline.amf3.deflate", "reason": reason}],
            "checks": result["checks"],
        }
        return self._commit(cid, info["code"], "pixel_action", built)

    def _pixel_importer(self, cid: str, family: str) -> PixelImporter:
        """Check new frames against the draft's whole-family replacement when one exists."""
        changeset = self.store.load(cid)
        replaced = [c for c in (changeset or {}).get("changes", [])
                    if c["kind"] == "pixel_family" and c["target"]["family"] == family]
        if not replaced:
            return self.pixels
        from .deliver_pixel import compile_pixels
        from .pixel_workshop_ops import _Overlay
        members = compile_pixels(self.source, self.store, {**changeset, "changes": replaced}).members
        return PixelImporter(_Overlay(self.source, members))

    # -- voice ----------------------------------------------------------
    def voice_lines(self, cid: str) -> dict:
        from .character_clone import ops_for
        bound = ops_for(self, cid)
        if bound is not self:
            return bound.voice_lines(cid)
        from .speech import additions, coverage, effective_rows, speech_code
        changeset = self.store.load(cid) or {"changes": []}
        code = speech_code(self, cid, changeset)
        rows = effective_rows(self.source, cid, changeset)
        speech = additions(changeset)
        baseline_count = len(rows) - len(speech["params"]["rows"]) if speech else len(rows)
        lines, seen = [], set()
        for number, cells in enumerate(rows, 1):
            cells = cells + [""] * (5 - len(cells))
            voice = cells[4]
            entry = {"voice": voice if voice and voice != "(None)" else None, "speechRow": number,
                     "kind": cells[0], "constraint": cells[1], "evoLevel": cells[2], "subtitle": cells[3]}
            if number > baseline_count:
                entry["draftSpeechRow"] = number - baseline_count
            if entry["voice"]:
                seen.add(voice)
            lines.append(entry)
        for voice in voice_mod.FIXED_LINES:
            if voice not in seen and ("characterCreate" in changeset or
                                      self.assets.locate(f"character/{code}/voice/{voice}.mp3")):
                lines.append({"voice": voice, "speechRow": None, "kind": "", "subtitle": ""})
                seen.add(voice)
        drafts = {c["target"]["voice"]: c for c in changeset["changes"] if c["kind"] == "voice_line"}
        for voice, change in drafts.items():
            if voice not in seen:
                lines.append({"voice": voice, "speechRow": None, "kind": "",
                              "subtitle": change["params"].get("subtitle", ""),
                              "label": f"{voice_mod.label_for(voice)}（未登记语音，可撤销）"})
        result = []
        for entry in lines:
            voice = entry["voice"]
            item = {**entry, "label": entry.get("label") or (voice_mod.label_for(voice) if voice else "（无声字幕）")}
            if voice:
                logical = f"character/{code}/voice/{voice}.mp3"
                raw = self.assets.read(logical)
                item.update({"path": logical, "present": raw is not None, "layer": self.assets.locate(logical),
                             "durationSeconds": round(voice_mod.mp3_duration(raw), 2) if raw else None,
                             "loudness": voice_mod.LOUDNESS[voice_mod.category(voice)]})
                if voice in drafts:
                    change = drafts[voice]
                    item["draft"] = {"id": change["id"], "file": change["files"][0]["draft"],
                                     "durationSeconds": change["params"]["durationSeconds"],
                                     "checks": change["checks"], "sourceName": change["params"]["sourceName"]}
            result.append(item)
        return {"characterId": cid, "code": code, "lines": result,
                "checks": coverage(rows),
                "speechChangeId": speech["id"] if speech else None,
                "format": "44.1kHz · 单声道 · 96kbps CBR（官方 40/40 抽样）",
                "note": "台词来自 character_speech（主页/入队/觉醒）与固定名战斗语音；可追加五列台词或编辑草稿自有行，"
                        "主页必须覆盖未进化和进化两态，缺少会触发 2265。"}

    def voice_save(self, cid: str, request: dict) -> dict:
        from .character_clone import ops_for
        validate(request, "voiceRequest")
        from .deliver_media import read_root
        from .speech import speech_code, voice_logical
        voice = request["voice"]
        with self.store.transaction():
            bound = ops_for(self, cid)
            code = speech_code(bound, cid, self.store.load(cid))
            logical = voice_logical(code, voice)
            bound._registered_voice(cid, voice)
        audio = b64(request["audio"], "音频")
        if not audio:
            raise DraftError(f"{logical}：音频为空")
        loudness = float(request.get("loudness", voice_mod.LOUDNESS[voice_mod.category(voice)]))
        try:
            mp3, fmt = voice_mod.convert(audio, request["filename"], loudness)
        except (DraftError, ValueError) as exc:
            raise DraftError(f"{logical}：{exc}") from exc
        seconds = round(voice_mod.mp3_duration(mp3), 2)

        with self.store.transaction():
            bound = ops_for(self, cid)
            draft = self.store.load(cid)
            if speech_code(bound, cid, draft) != code:
                raise DraftError(f"{logical}：转码期间角色草稿身份已变化")
            line = bound._registered_voice(cid, voice)
            if draft and "characterCreate" in draft and read_root(bound.source, "common", logical) is not None:
                raise DraftError(f"正式草稿的私有语音路径已占用：{logical}")
            change_id = new_change_id()
            ext = re.sub(r"[^a-z0-9]", "", request["filename"].rsplit(".", 1)[-1].lower())[:5] or "bin"
            source_rel = f"sources/voice/{change_id}.{ext}"
            staged = {source_rel: audio}
            make = bound._file_maker(cid, staged.__setitem__, directory=f"files/voice/{change_id}")
            change = {
                "id": change_id, "kind": "voice_line", "createdAt": now(),
                "title": f"语音 {voice_mod.label_for(voice)}（{voice}）",
                "target": {"voice": voice},
                "params": {"sourceName": request["filename"][:120], "sourceFile": source_rel, "loudness": loudness,
                           "durationSeconds": seconds, "originalDurationSeconds": line.get("durationSeconds"),
                           "format": fmt, "subtitle": line["subtitle"]},
                "files": [make(logical, "common", mp3, "mp3", approximate=False,
                               note=f"ffmpeg 两遍 loudnorm → {loudness} LUFS，CBR 96k；已通过 mp3_encode 存储态校验")],
                "pending": [],
                "checks": voice_mod.duration_checks(voice, seconds),
            }
            validate(change, "change")
            try:
                for relative, data in staged.items():
                    self.store.write_file(cid, relative, data)
                changeset, dropped = self.store.put_changes(cid, code, bound.source.version, [change])
            except Exception:
                for relative in staged:
                    path = self.store.resolve(cid, relative)
                    path.unlink(missing_ok=True)
                    path.with_name(path.name + ".tmp").unlink(missing_ok=True)
                raise
            self.store.prune(cid, dropped)
        return {"change": change, "changeset": changeset, "status": status(changeset)}

    def _registered_voice(self, cid, voice):
        line = next((item for item in self.voice_lines(cid)["lines"] if item["voice"] == voice
                     and (item["speechRow"] is not None or voice in voice_mod.FIXED_LINES)), None)
        if line is None and voice in voice_mod.FIXED_LINES:
            from .character_clone import clone_change
            if clone_change(self.store.load(cid)):  # The donor may lack a fixed battle clip that the new character has.
                return {"subtitle": ""}
        if line is None:
            raise DraftError(f"{voice} 不是已登记的语音路径，请先新增台词")
        return line

    # -- lifecycle --------------------------------------------------------
    def revert(self, cid: str, change_id: str) -> dict:
        with self.store.transaction():
            draft = self.store.load(cid)
            baseline = None
            if any(c["id"] == change_id and c["kind"] == "speech_rows" for c in (draft or {}).get("changes", [])):
                from .character_clone import ops_for
                from .speech import LOGICAL
                bound = ops_for(self, cid)
                baseline = {r[4] for r in bound.source.table(LOGICAL).get(cid, []) if len(r) == 5}
            changeset = self.store.revert(cid, change_id, speech_baseline=baseline)
        return {"changeset": changeset, "status": status(changeset)}

    def save(self, cid: str) -> dict:
        changeset = self.store.save(cid)
        return {"changeset": changeset, "status": status(changeset)}


# Static descriptions handed to the frontend / agents.
SLOT_SIZES = {slot: list(size) for slot, size in _gate.OFFICIAL_ICON_SIZES.items()}
SHAPE_SLOTS = _gate.SHAPE_SLOTS
PORTRAIT_NOTES = [
    "脸锚 = 两眼连线中点（与 full_shot_image_attribute 的 faceX/faceY 同语义）；拖脸锚时所有框一起移动。",
    "每个框代表一组同构图图标：框高 = squareHeight × factor，脸锚在框内 (fx, fy)；与生产派生 make_icons 参数一一对应。",
    "带形状的槽在预览里套官方统计蒙版（逐像素中位数），保存时由后端用同一蒙版取 min。",
    "skill_cutin：真机战斗只读安卓根 ATF（ETC1），保存时用 wf_atf 按原 ATF 的 mip 数重编；本草稿未上真机。",
    "立绘切换需要 illustration_setting_sprite_sheet：保存时只重画本槽格子（fit 整图，近似）。",
    "三张定位表（character_image / trimmed_image / full_shot_image_attribute）只记目标行，生成时由 wf deliver 写。",
]
ACTIONS = [
    {"id": "save", "label": "保存", "enabled": True, "note": "整份草稿校验一遍、逐个文件核对后存好"},
    {"id": "generate", "label": "生成", "enabled": True,
     "note": "在本机打出测试补丁：编译草稿、分包、检查（在后台跑，可取消）"},
    {"id": "export", "label": "导出", "enabled": True,
     "note": "查看、下载已经生成的补丁包和检查结果"},
    {"id": "apply", "label": "应用", "enabled": False, "note": "不在编辑台：放到测试服要走发布流程"},
    {"id": "publish", "label": "发布", "enabled": False, "note": "编辑台不发布"},
]
