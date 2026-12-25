"""Portrait assets and assertion-backed geometry leaves for local delivery."""
from __future__ import annotations

import re
import zlib
from pathlib import Path

from PIL import Image

import wf_atf
import wf_assets
import wf_mod_tool as core
import wf_ui_derive_gate as gate
from wf.chars.support import images

from .clone_assets import portrait_texture_sizes
from .deliver_media import MediaResult, draft_file, encode_png, encode_tree, png, read_root, require_raw, tree
from .drafts import DraftError, sha256
from .icon_alpha import inspect_icons
from .portrait import CANVAS, CUTIN, CUTIN_ATF, FULL_SHOT, PortraitService, png_bytes, table_rows

TABLES = {
    "character_image": "master/generated/character_image.orderedmap",
    "trimmed_image": "master/generated/trimmed_image.orderedmap",
    "full_shot_image_attribute": "master/character/full_shot_image_attribute.orderedmap",
}
SHEET = "ui/illustration_setting_sprite_sheet.png"
ATLAS = "ui/illustration_setting_sprite_sheet.atlas.amf3.deflate"
FORMS = ("0", "1")


def geometry_key(table: str, cid: str, code: str, form: str) -> tuple[str, ...]:
    if table == "trimmed_image":
        return (f"character/{code}/ui/full_shot_1440_1920_{form}",)
    return cid, form


def leaf_value(raw: bytes | None, keys: tuple[str, ...]) -> str | None:
    if raw is None:
        return None
    for depth, key in enumerate(keys):
        ordered = core.read_orderedmap_raw_rows_from_bytes(raw)
        if key not in ordered.keys:
            return None
        raw = ordered.rows[ordered.keys.index(key)]
        if depth == len(keys) - 1:
            return zlib.decompress(raw).decode("utf-8") if raw else ""
    raise AssertionError("empty geometry key")


def replace_leaf(raw: bytes, keys: tuple[str, ...], old: str | None, value: str) -> bytes:
    if leaf_value(raw, keys) != old:
        raise DraftError(f"问题：定位表旧值断言失败：{'/'.join(keys)}")
    ordered = core.read_orderedmap_raw_rows_from_bytes(raw)
    key = keys[0]
    if key not in ordered.keys:
        raise DraftError(f"问题：不能通过立绘替换新增定位表键 {key}")
    position = ordered.keys.index(key)
    if len(keys) > 1:
        ordered.rows[position] = replace_leaf(ordered.rows[position], keys[1:], old, value)
    else:
        ordered.rows[position] = zlib.compress(value.encode("utf-8")) if value else b""
    return core.build_orderedmap_raw_rows(ordered)


def snapshot_geometry(source, cid: str, code: str, form: str) -> dict:
    """Capture preimages at draft editing time, rather than at build time."""
    result = {}
    for name, logical in TABLES.items():
        raw = source.raw(logical)
        result[name] = {"value": leaf_value(raw, geometry_key(name, cid, code, form)),
                        "sha256": sha256(raw) if raw is not None else None}
    return result


def _geometry(source, result, change, cid, code):
    form = change["target"]["form"]
    before = change["params"].get("tableBefore")
    if not before or set(before) != set(TABLES):
        raise DraftError("问题：旧立绘草稿缺三张定位表旧值断言，请重新保存立绘裁剪")
    for table, logical in TABLES.items():
        raw = require_raw(source, "common", logical)
        keys = geometry_key(table, cid, code, form)
        expected = before[table]
        if sha256(raw) != expected["sha256"] or leaf_value(raw, keys) != expected["value"]:
            raise DraftError(f"问题：定位表旧值断言失败：{table}/{'/'.join(keys)}")
        value = change["params"]["tableRows"].get(table, expected["value"])
        if value is None:
            raise DraftError(f"问题：定位表缺少目标行：{table}/{'/'.join(keys)}")
        current = result.members.get(("common", logical), raw)
        if value != expected["value"]:
            current = replace_leaf(current, keys, expected["value"], value)
        if current != raw:
            result.members["common", logical] = current
        else:
            result.members.pop(("common", logical), None)
        result.assertions.append({"kind": "portrait_geometry", "logical": logical,
                                  "key": list(keys), "old": expected["value"], "value": value,
                                  "before_sha256": expected["sha256"]})


def _draw_form(sheet, atlas, form, master):
    touched = 0
    for entry in atlas:
        if not str(entry.get("n", "")).endswith("_" + form):
            continue
        x, y, w, h = (int(entry[k]) for k in ("x", "y", "w", "h"))
        if min(x, y) < 0 or min(w, h) < 1 or x + w > sheet.width or y + h > sheet.height:
            raise DraftError("问题：立绘切换 atlas 格子越界")
        size = (h, w) if entry.get("r") else (w, h)
        tile = images.fit_rgba(master, size)
        if entry.get("r"):
            tile = tile.transpose(Image.Transpose.ROTATE_270)
        sheet.paste(tile, (x, y))
        touched += 1
    if not touched:
        raise DraftError(f"问题：立绘切换 atlas 缺少 _{form} 格子")


def validate_unity_portrait_textures(code: str, members: dict[tuple[str, str], bytes]) -> None:
    """Check the required texture paths and payloads, including Unity's preferred cut-in ATF."""
    expected = portrait_texture_sizes(code)
    missing = sorted(expected.keys() - members.keys())
    if missing:
        raise DraftError("缺少 Unity 立绘纹理：" + ", ".join(f"{root}/{path}" for root, path in missing))
    for (root, logical), dimensions in expected.items():
        try:
            raw = members[root, logical]
            if root == "android":
                decoded = wf_atf.inflate(raw)
                if len(decoded) < 16 or decoded[7] != 3 or decoded[12] != 0x05:
                    raise DraftError("Unity cutin 需要 ATF v3 ETC1 RGBA")
                atf = wf_atf.parse_atf(decoded)
                size = atf["w"], atf["h"]
            else:
                texture = png(raw)
                size = texture.size
                if max(size) > 32768 or size[0] * size[1] > 33554432:
                    raise DraftError(f"PNG 尺寸 {size} 超过 Unity 纹理解码上限")
                if not texture.getchannel("A").getbbox():
                    raise DraftError("纹理全透明")
            if dimensions is not None and size != dimensions:
                raise DraftError(f"尺寸 {size} 应为 {dimensions}")
        except (ValueError, OSError, zlib.error) as exc:
            raise DraftError(f"{root}/{logical}：{exc}") from exc


def _new_geometry(source, cid, code, rows_by_form, result):
    for table, logical in TABLES.items():
        raw = require_raw(source, "common", logical)
        ordered = core.read_orderedmap_raw_rows_from_bytes(raw, logical)
        keys = [geometry_key(table, cid, code, form) for form in FORMS]
        values = [rows_by_form[form][table] for form in FORMS]
        if table == "trimmed_image":
            width, height = gate.OFFICIAL_ICON_SIZES["skill_cutin"]
            keys.extend((f"character/{code}/" + CUTIN.format(form=form).removesuffix(".png"),)
                        for form in FORMS)
            values.extend(f"0,0,{width},{height}" for _ in FORMS)
        for key in keys:
            if key[0] in ordered.keys:
                raise DraftError(f"定位键已占用：{logical}/{'/'.join(key)}")
        if table == "trimmed_image":
            ordered.keys.extend(key[0] for key in keys)
            ordered.rows.extend(zlib.compress(value.encode("utf-8")) for value in values)
        else:
            nested = core.OrderedMap(logical, list(FORMS),
                                     [value.encode("utf-8") for value in values], Path(logical))
            ordered.keys.append(cid)
            ordered.rows.append(core.build_orderedmap(nested))
        result.members["common", logical] = core.build_orderedmap_raw_rows(ordered)
        result.assertions.extend(
            {"kind": "portrait_geometry", "logical": logical, "key": list(key),
             "old": None, "value": value, "before_sha256": sha256(raw)}
            for key, value in zip(keys, values)
        )


def _new_illustration_sheet(source, layout_code, prefix, masters):
    donor_prefix = f"character/{layout_code}/"
    atlas_path = donor_prefix + ATLAS
    sheet_path = donor_prefix + SHEET
    sheet_raw = read_root(source, "medium", sheet_path)
    if sheet_raw is None:
        sheet_raw = read_root(source, "common", sheet_path)
    if sheet_raw is None:
        raise DraftError(f"基线缺少布局纹理：{sheet_path}（medium/common）")
    try:
        sheet = Image.new("RGBA", png(sheet_raw).size)
    except DraftError as exc:
        raise DraftError(f"{sheet_path}：{exc}") from exc
    try:
        donor_atlas = tree(require_raw(source, "common", atlas_path))
        atlas = []
        for form in FORMS:
            name = f"ui/full_shot_illustration_setting_{form}"
            matches = [entry for entry in donor_atlas if entry.get("n") == donor_prefix + name]
            if len(matches) != 1:
                raise DraftError(f"需要唯一图集条目：{donor_prefix}{name}")
            entry = {**matches[0], "n": prefix + name}
            if any(type(entry[key]) is not int for key in ("x", "y", "w", "h")):
                raise DraftError(f"{entry['n']} 图集坐标须为整数")
            _draw_form(sheet, [entry], form, masters[form])
            atlas.append(entry)
    except (ValueError, TypeError, AttributeError, KeyError, zlib.error) as exc:
        raise DraftError(f"{atlas_path}：{exc}") from exc
    first, second = atlas
    if all(max(first[axis], second[axis]) < min(first[axis] + first[size], second[axis] + second[size])
           for axis, size in (("x", "w"), ("y", "h"))):
        raise DraftError(f"{atlas_path}：_0/_1 图集区域重叠")
    return encode_png(sheet), encode_tree(atlas)


def compile_new_portraits(service: PortraitService, *, cid: str, code: str, templates: dict,
                          masks: dict, layout_code: str) -> MediaResult:
    """Compile new, C01-owned paths from two uploads and a read-only atlas layout."""
    if not re.fullmatch(r"[0-9]{1,9}", cid):
        raise DraftError(f"角色 ID 无效：{cid}")
    for value in (code, layout_code):
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,79}", value):
            raise DraftError(f"角色 code 无效：{value}")
    source = service.source
    prefix = f"character/{code}/"
    paths = {*portrait_texture_sizes(code), ("common", prefix + ATLAS)}
    for _, logical in sorted(paths):
        for root in ("common", "medium", "android"):
            if read_root(source, root, logical) is not None:
                raise DraftError(f"立绘路径已占用：{root}/{logical}")
    for slot in sorted(gate.SHAPE_SLOTS):
        if slot not in masks or masks[slot].shape != gate.OFFICIAL_ICON_SIZES[slot][::-1]:
            raise DraftError(f"立绘形状蒙版缺失或尺寸错误：{slot}")

    result = MediaResult()
    masters, rows = {}, {}
    for form in FORMS:
        master = service.uploaded_master(cid, form)
        if form not in templates:
            raise DraftError(f"缺少立绘裁剪模板：_{form}")
        template = templates[form]
        try:
            x, y = template["face"]
            if not (0 <= x < master.width and 0 <= y < master.height):
                raise DraftError("脸锚在立绘之外")
            if max(master.size) > CANVAS:
                raise DraftError(f"立绘超过虚拟画布 {CANVAS}×{CANVAS}")
            rows[form] = table_rows(master.size, template["face"])
        except (ValueError, KeyError, TypeError) as exc:
            raise DraftError(f"立绘 _{form}：{exc}") from exc
        masters[form] = master
    _new_geometry(source, cid, code, rows, result)
    sheet, atlas = _new_illustration_sheet(source, layout_code, prefix, masters)
    result.members["medium", prefix + SHEET] = sheet
    result.members["common", prefix + ATLAS] = atlas
    for form, master in masters.items():
        template = templates[form]
        try:
            icons = service.render(master, template, masks, role=f"studio:{cid}")
            result.checks.extend(inspect_icons(master, template, icons, masks, form=form))
        except (ValueError, KeyError, TypeError) as exc:
            raise DraftError(f"立绘 _{form} 裁剪：{exc}") from exc
        result.members["medium", prefix + FULL_SHOT.format(form=form)] = encode_png(master)
        for slot, icon in icons.items():
            result.members["medium", f"{prefix}ui/{slot}_{form}.png"] = encode_png(icon)
        atf_logical = prefix + CUTIN_ATF.format(form=form)
        try:
            result.members["android", atf_logical] = wf_atf.deflate(
                wf_atf.build_cutin_atf(png_bytes(icons["skill_cutin"])))
        except (ValueError, KeyError) as exc:
            raise DraftError(f"android/{atf_logical}：{exc}") from exc
    validate_unity_portrait_textures(code, result.members)
    return result


def compile_portraits(source, store, changeset: dict) -> MediaResult:
    result = MediaResult()
    changes = [c for c in changeset["changes"] if c["kind"] == "portrait"]
    if not changes:
        return result
    cid, code = changeset["characterId"], changeset["code"]
    prefix = f"character/{code}/"
    atlas_raw = require_raw(source, "common", prefix + ATLAS)
    atlas = tree(atlas_raw)
    sheet = png(require_raw(source, "medium", prefix + SHEET))
    for change in changes:
        form = change["target"]["form"]
        _geometry(source, result, change, cid, code)
        expected = {prefix + f"ui/{slot}_{form}.png" for slot in gate.OFFICIAL_ICON_SIZES}
        expected.add(prefix + f"ui/skill_cutin_{form}.png")
        full = prefix + f"ui/full_shot_1440_1920_{form}.png"
        atf_logical = prefix + f"ui/skill_cutin_{form}.atf.deflate"
        reference = wf_atf.inflate(require_raw(source, "android", atf_logical))
        reference_info = wf_atf.parse_atf(reference)
        permitted = expected | {full, atf_logical, prefix + SHEET}
        seen = set()
        for entry in change["files"]:
            logical = entry["logical"]
            wanted_root = "android" if logical == atf_logical else "medium"
            if logical not in permitted or entry["root"] != wanted_root or logical in seen:
                raise DraftError(f"问题：立绘草稿含非目标成员、错误根或重复成员：{logical}")
            require_raw(source, wanted_root, logical)
            stored = draft_file(source, store, cid, entry)
            if logical == full and change["params"]["source"] == "current":
                original = require_raw(source, "medium", full)
                if wf_assets.png_decode(stored) != wf_assets.png_decode(original):
                    raise DraftError("问题：重新裁剪草稿不能改动原 full_shot")
                stored = original
            if logical in expected:
                slot = logical.rsplit("/", 1)[1][:-6]
                if png(stored).size != gate.OFFICIAL_ICON_SIZES[slot]:
                    raise DraftError(f"问题：图标 {slot} 尺寸不符合官方槽")
            seen.add(logical)
            if logical != prefix + SHEET:
                result.members[entry["root"], logical] = stored
        if not expected.issubset(seen):
            raise DraftError(f"问题：立绘草稿缺少图标或 cutin：{sorted(expected - seen)}")
        if ("medium", full) not in result.members:
            result.members["medium", full] = require_raw(source, "medium", full)
        master = png(result.members["medium", full])
        if change["params"]["source"] == "current":
            from .portrait import trim_transparent
            master = trim_transparent(master)[0]
        from .icon_alpha import check_portrait_delivery
        icons = {slot: png(result.members["medium", prefix + f"ui/{slot}_{form}.png"])
                 for slot in gate.OFFICIAL_ICON_SIZES if slot != "skill_cutin"}
        result.checks.extend(check_portrait_delivery(store, change, master, icons))
        _draw_form(sheet, atlas, form, master)
        cutin = result.members["medium", prefix + f"ui/skill_cutin_{form}.png"]
        if ("android", atf_logical) not in result.members:
            result.members["android", atf_logical] = wf_atf.deflate(wf_atf.build_cutin_atf(
                wf_assets.png_decode(cutin), reference))
        atf_raw = wf_atf.inflate(result.members["android", atf_logical])
        atf = wf_atf.parse_atf(atf_raw)
        if (atf["w"], atf["h"]) != png(cutin).size:
            raise DraftError("问题：cutin PNG 与 Android ATF 尺寸不一致")
        if (atf["w"], atf["h"], atf["mips"], atf_raw[12]) != (
                reference_info["w"], reference_info["h"], reference_info["mips"], reference[12]):
            raise DraftError("问题：Android ATF 尺寸、mip 数或格式与基线参考 ATF 不一致")
    result.members["medium", prefix + SHEET] = encode_png(sheet)
    result.members = {key: raw for key, raw in result.members.items()
                      if raw != read_root(source, *key)}
    result.checks.append({"state": "满足", "code": "studio.portrait.assets",
                          "message": "立绘、十图标、cutin PNG/Android ATF、切换 atlas 与三表旧值断言已编译"})
    return result
