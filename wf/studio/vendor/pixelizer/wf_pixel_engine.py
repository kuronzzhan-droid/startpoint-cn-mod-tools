#!/usr/bin/env python3
"""
Deterministic World Flipper Pixel Engine CLI (Zero-Dependency Stdlib Engine).

Supports both 5-layer pure-content v2 JSON and flat v1 Palette+Grid JSON.
Subcommands:
  render   <input.json>   Post-process, validate QC, and render PNG (1x & HD), SVG,
                          optional animated GIFs (idle + walk_front), and QA contact sheet.
  validate <input.json>   Validate schema, 5-layer chibi hygiene, and WF statistical QC.
  colors   <image_path>   Extract dominant + vibrant chromatic accent hex colors from a
                          character reference image (with WF +10% sat/val suggestions).
  ascii    <input.json>   Print a compact terminal preview of the sprite.

For backward compatibility, passing `<input.json>` directly without a subcommand
automatically invokes `render`.
"""

import argparse
import colorsys
import hashlib
from pathlib import Path
import io
import json
import math
import os
import re
import struct
import subprocess
import sys
import tempfile
import time
import zipfile
import zlib

LAYER_ORDER = [
    "back_hair_cape",
    "limbs",
    "body_torso",
    "head_face",
    "front_hair_headgear",
]

HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}([0-9a-fA-F]{2})?$")

ARCHETYPE_QC_BOUNDS = {
    "humanoid_standard": (10, 20, 11, 21, "10-20w x 11-21h (standard)"),
    "humanoid_wide_hair_hat": (12, 22, 12, 22, "12-22w x 12-22h (wide hair/hat)"),
    "humanoid_tall_or_armored": (11, 21, 12, 22, "11-21w x 12-22h (tall/armored)"),
    "humanoid_masked_or_mecha": (10, 20, 11, 21, "10-20w x 11-21h (masked/mecha)"),
    "beast_muzzle": (11, 24, 9, 23, "11-24w x 9-23h (beast muzzle, ears included)"),
    "creature_non_human": (11, 24, 9, 23, "11-24w x 9-23h (creature/non-human)"),
}

DEFAULT_STYLE_PARAMS = {
    "outlineMode": "original",
    "outlineColor": "#000000",
    "saturationBoost": 0.0,
    "valueBoost": 0.0,
    "hueShiftStrength": 0.0,
    "maxColors": 24,
    "cleanOrphans": True,
    "groundShadow": "wf_classic",
    "enforceSymmetry": False,
}


# ---------------------------------------------------------------------------
# Color & Matrix Utilities
# ---------------------------------------------------------------------------

def parse_hex(hx):
    if not hx or not isinstance(hx, str):
        return None
    s = hx.strip().lstrip("#")
    if len(s) == 6:
        try:
            return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16), 255)
        except ValueError:
            return None
    if len(s) == 8:
        try:
            return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16), int(s[6:8], 16))
        except ValueError:
            return None
    return None


def rgba_to_hex(px):
    r, g, b, a = px
    r = max(0, min(255, int(round(r))))
    g = max(0, min(255, int(round(g))))
    b = max(0, min(255, int(round(b))))
    a = max(0, min(255, int(round(a))))
    if a >= 255:
        return f"#{r:02x}{g:02x}{b:02x}"
    return f"#{r:02x}{g:02x}{b:02x}{a:02x}"


def lum(px):
    return 0.299 * px[0] + 0.587 * px[1] + 0.114 * px[2]


def is_opaque(px):
    return px is not None and px[3] >= 200


def is_semi_shadow(px):
    return px is not None and 0 < px[3] < 200


def is_black_outline(px):
    return is_opaque(px) and max(px[0], px[1], px[2]) < 30


def clone_matrix(mat):
    return [list(row) for row in mat]


def is_layered(data: dict) -> bool:
    layers = data.get("layers")
    return isinstance(layers, dict) and any(isinstance(layers.get(k), list) for k in LAYER_ORDER)


def get_json_dimensions(data: dict):
    if is_layered(data):
        layers = data["layers"]
        w = int(data.get("meta", {}).get("width") or 1)
        h = int(data.get("meta", {}).get("height") or 1)
        for k in LAYER_ORDER:
            g = layers.get(k)
            if isinstance(g, list):
                h = max(h, len(g))
                for r in g:
                    w = max(w, len(r or ""))
        return w, h
    grid = data.get("grid")
    if not isinstance(grid, list) or not grid:
        return 1, 1
    w = max((len(r or "") for r in grid), default=1)
    return max(1, w), len(grid)


def decode_single_grid(grid, palette, target_w=None, target_h=None):
    if not isinstance(grid, list) or not grid:
        return [[None] * (target_w or 1) for _ in range(target_h or 1)]
    h = target_h or len(grid)
    w = target_w or max((len(r or "") for r in grid), default=1)
    mat = []
    for y in range(h):
        row_str = grid[y] if y < len(grid) and isinstance(grid[y], str) else ""
        row = []
        for x in range(w):
            ch = row_str[x] if x < len(row_str) else "."
            hx = palette.get(ch)
            row.append(parse_hex(hx) if hx else None)
        mat.append(row)
    return mat


def composite_layers(data: dict, visible_layers=None, walk_phase: int = 0):
    w, h = get_json_dimensions(data)
    palette = data.get("palette", {})
    is_walking = walk_phase in (1, 3)
    out_h = h + 1 if walk_phase > 0 else h
    out = [[None] * w for _ in range(out_h)]

    cx = w // 2
    chibi_layout = data.get("meta", {}).get("chibi_layout") or {}
    leg_rows = chibi_layout.get("leg_rows")
    if isinstance(leg_rows, list) and len(leg_rows) >= 1:
        leg_start = int(leg_rows[0])
    else:
        leg_start = max(0, h - 2)
    if isinstance(leg_rows, list) and len(leg_rows) >= 2:
        leg_end = int(leg_rows[1])
    else:
        leg_end = h - 1

    is_left_step = walk_phase == 1
    is_right_step = walk_phase == 3

    for layer_name in LAYER_ORDER:
        if visible_layers is not None and not visible_layers.get(layer_name, True):
            continue
        grid = data["layers"].get(layer_name)
        if not isinstance(grid, list):
            continue
        mat = decode_single_grid(grid, palette, w, h)
        for y in range(h):
            for x in range(w):
                px = mat[y][x]
                if not px or px[3] == 0:
                    continue
                ny = y + 1 if is_walking else y
                nx = x
                if layer_name == "limbs" and is_walking:
                    is_leg = y >= leg_start
                    is_left_side = x < cx
                    is_right_side = x > cx
                    if is_leg:
                        is_trailing = (is_left_step and is_right_side) or (is_right_step and is_left_side)
                        if is_trailing:
                            if y >= leg_end:
                                continue
                            ny = y
                        else:
                            ny = y + 1
                    else:
                        is_same_side_arm = (is_left_step and is_left_side) or (is_right_step and is_right_side)
                        ny = y if is_same_side_arm else y + 1
                if 0 <= ny < out_h and 0 <= nx < w:
                    out[ny][nx] = px
    return out


def decode_to_matrix(data: dict, visible_layers=None, walk_phase: int = 0):
    if is_layered(data):
        return composite_layers(data, visible_layers=visible_layers, walk_phase=walk_phase)
    palette = data.get("palette", {})
    w, h = get_json_dimensions(data)
    return decode_single_grid(data.get("grid", []), palette, w, h)


# ---------------------------------------------------------------------------
# Deterministic Post-Processing Pipeline (Parity with packages/core/pixelEngine.js)
# ---------------------------------------------------------------------------

def trim_matrix(mat):
    h = len(mat)
    w = len(mat[0]) if h else 0
    xs = [x for y in range(h) for x in range(w) if mat[y][x] and mat[y][x][3] > 0]
    ys = [y for y in range(h) for x in range(w) if mat[y][x] and mat[y][x][3] > 0]
    if not xs:
        return mat
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    return [row[min_x : max_x + 1] for row in mat[min_y : max_y + 1]]


def strip_outer_dark(mat):
    h = len(mat)
    w = len(mat[0]) if h else 0
    out = clone_matrix(mat)
    for y in range(h):
        for x in range(w):
            px = mat[y][x]
            if not is_black_outline(px):
                continue
            for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                ny, nx = y + dy, x + dx
                if ny < 0 or ny >= h or nx < 0 or nx >= w or not is_opaque(mat[ny][nx]):
                    out[y][x] = None
                    break
    return out


def remove_orphan_pixels(mat):
    h = len(mat)
    w = len(mat[0]) if h else 0
    out = clone_matrix(mat)
    for y in range(h):
        for x in range(w):
            if not is_opaque(mat[y][x]):
                continue
            neighbors = 0
            for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                ny, nx = y + dy, x + dx
                if 0 <= ny < h and 0 <= nx < w and is_opaque(mat[ny][nx]):
                    neighbors += 1
            if neighbors == 0:
                out[y][x] = None
    return out


def apply_symmetry(mat):
    h = len(mat)
    w = len(mat[0]) if h else 0
    out = clone_matrix(mat)
    for y in range(h):
        for x in range(w // 2):
            out[y][w - 1 - x] = out[y][x]
    return out


def apply_color_calibration(mat, sat_boost=0.0, val_boost=0.0, hue_shift=0.0):
    if sat_boost == 0.0 and val_boost == 0.0 and hue_shift == 0.0:
        return mat
    out = []
    for row in mat:
        nrow = []
        for px in row:
            if not is_opaque(px) or lum(px) < 35:
                nrow.append(px)
                continue
            h, s, v = colorsys.rgb_to_hsv(px[0] / 255.0, px[1] / 255.0, px[2] / 255.0)
            if s > 0.04:
                s = max(0.0, min(1.0, s + sat_boost))
            v = max(0.05, min(1.0, v + val_boost))
            if hue_shift > 0.0 and s > 0.06:
                target_hue = 0.72 if v < 0.55 else 0.14
                weight = abs(v - 0.55) * 0.22 * hue_shift
                diff = target_hue - h
                if diff > 0.5:
                    diff -= 1.0
                if diff < -0.5:
                    diff += 1.0
                h = (h + diff * weight + 1.0) % 1.0
            r, g, b = colorsys.hsv_to_rgb(h, s, v)
            nrow.append((int(round(r * 255)), int(round(g * 255)), int(round(b * 255)), px[3]))
        out.append(nrow)
    return out


def quantize_colors(mat, max_colors: int):
    if max_colors <= 0:
        return mat
    counts = {}
    for row in mat:
        for px in row:
            if not is_opaque(px):
                continue
            hx = rgba_to_hex(px)
            counts[hx] = counts.get(hx, 0) + 1
    if len(counts) <= max_colors:
        return mat

    entries = []
    for hx, count in counts.items():
        rgb = parse_hex(hx)
        entries.append({"hx": hx, "rgb": rgb, "count": count, "locked": lum(rgb) < 30})

    remap = {}
    while len(entries) > max_colors:
        best_dist = float("inf")
        bi = bj = -1
        n = len(entries)
        for i in range(n):
            for j in range(i + 1, n):
                if entries[i]["locked"] and entries[j]["locked"]:
                    continue
                a = entries[i]["rgb"]
                b = entries[j]["rgb"]
                dr = a[0] - b[0]
                dg = a[1] - b[1]
                db = a[2] - b[2]
                dist = 2 * dr * dr + 4 * dg * dg + 3 * db * db
                if dist < best_dist:
                    best_dist = dist
                    bi, bj = i, j
        if bi < 0:
            break
        keep, drop = bi, bj
        if entries[bj]["locked"] or (not entries[bi]["locked"] and entries[bj]["count"] > entries[bi]["count"]):
            keep, drop = bj, bi
        keep_hx = entries[keep]["hx"]
        drop_hx = entries[drop]["hx"]
        remap[drop_hx] = keep_hx
        for k, v in list(remap.items()):
            if v == drop_hx:
                remap[k] = keep_hx
        entries[keep]["count"] += entries[drop]["count"]
        entries.pop(drop)

    out = []
    for row in mat:
        nrow = []
        for px in row:
            if not is_opaque(px):
                nrow.append(px)
            else:
                target = remap.get(rgba_to_hex(px))
                nrow.append(parse_hex(target) if target else px)
        out.append(nrow)
    return out


def add_outline(mat, mode="wf_4neighbor", outline_hex="#000000"):
    h = len(mat)
    w = len(mat[0]) if h else 0
    needs_pad = False
    for x in range(w):
        if is_opaque(mat[0][x]) or is_opaque(mat[h - 1][x]):
            needs_pad = True
    for y in range(h):
        if is_opaque(mat[y][0]) or is_opaque(mat[y][w - 1]):
            needs_pad = True

    if needs_pad:
        work = [[None] * (w + 2) for _ in range(h + 2)]
        for y in range(h):
            for x in range(w):
                work[y + 1][x + 1] = mat[y][x]
    else:
        work = clone_matrix(mat)

    wh = len(work)
    ww = len(work[0]) if wh else 0
    out = clone_matrix(work)
    if mode == "wf_8neighbor":
        dirs = ((-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (-1, 1), (1, -1), (1, 1))
    else:
        dirs = ((-1, 0), (1, 0), (0, -1), (0, 1))
    base_outline = parse_hex(outline_hex) or (0, 0, 0, 255)
    base_outline = (base_outline[0], base_outline[1], base_outline[2], 255)

    for y in range(wh):
        for x in range(ww):
            if is_opaque(work[y][x]):
                continue
            neighbor = None
            for dy, dx in dirs:
                ny, nx = y + dy, x + dx
                if 0 <= ny < wh and 0 <= nx < ww and is_opaque(work[ny][nx]):
                    neighbor = work[ny][nx]
                    break
            if neighbor:
                if mode == "tinted_4neighbor":
                    hv, sv, vv = colorsys.rgb_to_hsv(
                        neighbor[0] / 255.0, neighbor[1] / 255.0, neighbor[2] / 255.0
                    )
                    r, g, b = colorsys.hsv_to_rgb(hv, min(1.0, sv + 0.15), max(0.12, vv * 0.28))
                    out[y][x] = (int(round(r * 255)), int(round(g * 255)), int(round(b * 255)), 255)
                else:
                    out[y][x] = base_outline
    return trim_matrix(out)


def apply_ground_shadow(mat, mode="wf_classic"):
    if mode == "keep":
        return mat
    cleaned = [[None if is_semi_shadow(px) else px for px in row] for row in mat]
    cleaned = trim_matrix(cleaned)
    if mode == "none":
        return cleaned
    h = len(cleaned)
    w = len(cleaned[0]) if h else 0
    shadow = (0, 0, 0, 51)  # #00000033
    xs = [x for x in range(w) if is_opaque(cleaned[h - 1][x])]
    if not xs:
        return cleaned
    out = clone_matrix(cleaned)
    min_x, max_x = min(xs), max(xs)
    for x in range(max(0, min_x - 2), min(w, max_x + 3)):
        if out[h - 1][x] is None:
            out[h - 1][x] = shadow
    extra = [shadow if max(0, min_x - 1) <= x <= min(w - 1, max_x + 1) else None for x in range(w)]
    out.append(extra)
    return out


def process_sprite(data: dict, params=None, visible_layers=None, walk_phase: int = 0):
    p = dict(DEFAULT_STYLE_PARAMS)
    if params:
        p.update(params)

    layered = is_layered(data)
    work = decode_to_matrix(data, visible_layers=visible_layers, walk_phase=walk_phase)

    outline_mode = p["outlineMode"]
    if outline_mode == "auto":
        effective_outline = "wf_4neighbor" if layered else "original"
    elif layered and outline_mode == "original":
        effective_outline = "wf_4neighbor"
    else:
        effective_outline = outline_mode

    had_semi_shadow = any(is_semi_shadow(px) for row in work for px in row)
    if not layered and effective_outline != "original":
        work = [[None if is_semi_shadow(px) else px for px in row] for row in work]
        work = trim_matrix(work)
        work = strip_outer_dark(work)

    if p["cleanOrphans"]:
        work = remove_orphan_pixels(work)

    if p["enforceSymmetry"]:
        work = apply_symmetry(work)

    work = apply_color_calibration(
        work,
        sat_boost=float(p["saturationBoost"]),
        val_boost=float(p["valueBoost"]),
        hue_shift=float(p["hueShiftStrength"]),
    )
    work = quantize_colors(work, int(p["maxColors"]))

    if effective_outline in ("wf_4neighbor", "wf_8neighbor", "tinted_4neighbor"):
        work = add_outline(work, effective_outline, p["outlineColor"])

    g_shadow = p["groundShadow"]
    if g_shadow == "wf_classic" or (g_shadow == "keep" and had_semi_shadow and effective_outline != "original"):
        work = apply_ground_shadow(work, "wf_classic")
    elif g_shadow == "none":
        work = apply_ground_shadow(work, "none")

    return work


# ---------------------------------------------------------------------------
# Animation Generators (Idle Bounce & Official 4-Frame WF walk_front)
# ---------------------------------------------------------------------------

def pad_matrix_aligned(mat, target_w: int, target_h: int, offset_y: int = 0):
    h = len(mat)
    w = len(mat[0]) if h else 0
    offset_x = (target_w - w) // 2
    out = [[None] * target_w for _ in range(target_h)]
    for y in range(h):
        for x in range(w):
            ny = y + offset_y
            nx = x + offset_x
            if 0 <= ny < target_h and 0 <= nx < target_w:
                out[ny][nx] = mat[y][x]
    return out


def apply_fixed_walk_shadow(frames):
    f0 = frames[0]
    h = len(f0)
    w = len(f0[0]) if h else 0
    foot_row = h - 1
    while foot_row > 0 and not any(is_opaque(px) for px in f0[foot_row]):
        foot_row -= 1
    xs = [x for x in range(w) if is_opaque(f0[foot_row][x])]
    if not xs:
        return frames
    min_x, max_x = min(xs), max(xs)
    shadow = (0, 0, 0, 51)
    s_left = max(0, min_x - 2)
    s_right = min(w - 1, max_x + 2)
    b_left = max(0, min_x - 1)
    b_right = min(w - 1, max_x + 1)

    result = []
    for m in frames:
        out = clone_matrix(m)
        bot = len(out) - 1
        for x in range(s_left, s_right + 1):
            if bot - 1 >= 0 and out[bot - 1][x] is None:
                out[bot - 1][x] = shadow
            if out[bot][x] is None:
                out[bot][x] = shadow
        extra = [shadow if b_left <= x <= b_right else None for x in range(w)]
        out.append(extra)
        result.append(out)
    return result


def generate_idle_bounce_frame(mat):
    h = len(mat)
    w = len(mat[0]) if h else 0
    if h < 6:
        return clone_matrix(mat)
    split_y = int(math.floor(h * 0.72))
    frame2 = [[None] * w for _ in range(h)]
    for y in range(split_y, h):
        for x in range(w):
            frame2[y][x] = mat[y][x]
    for y in range(split_y):
        ny = min(h - 1, y + 1)
        for x in range(w):
            if mat[y][x] is not None:
                frame2[ny][x] = mat[y][x]
    return frame2


def generate_walk_front_frames(data: dict, params=None, visible_layers=None):
    p = dict(DEFAULT_STYLE_PARAMS)
    if params:
        p.update(params)

    no_shadow = dict(p)
    no_shadow["groundShadow"] = "none"

    if is_layered(data):
        raw_frames = [
            process_sprite(data, no_shadow, visible_layers=visible_layers, walk_phase=phase)
            for phase in (0, 1, 2, 3)
        ]
        max_w = max((len(m[0]) if m else 1) for m in raw_frames)
        f0_h = len(raw_frames[0])
        f1_h = len(raw_frames[1])
        target_h = max(f0_h + 1, f1_h)
        aligned = []
        for idx, m in enumerate(raw_frames):
            is_step = idx in (1, 3)
            offset_y = max(0, target_h - len(m)) if is_step else 0
            aligned.append(pad_matrix_aligned(m, max_w, target_h, offset_y))
        if p["groundShadow"] == "wf_classic":
            return apply_fixed_walk_shadow(aligned)
        return aligned

    base_no_shadow = process_sprite(data, no_shadow)
    h = len(base_no_shadow)
    w = len(base_no_shadow[0]) if h else 1
    target_h = h + 1
    cx = w // 2

    def make_flat_step(side):
        m = pad_matrix_aligned(base_no_shadow, w, target_h, 1)
        foot_y = target_h - 1
        above_y = target_h - 2
        for x in range(w):
            is_trailing = x > cx if side == "left" else x < cx
            if not is_trailing:
                continue
            if is_opaque(m[foot_y][x]):
                m[foot_y][x] = None
                if above_y >= 0 and is_opaque(m[above_y][x]):
                    m[above_y][x] = (0, 0, 0, 255)
        return m

    f0 = pad_matrix_aligned(base_no_shadow, w, target_h, 0)
    f1 = make_flat_step("left")
    f3 = make_flat_step("right")
    frames = [f0, f1, f0, f3]
    if p["groundShadow"] in ("wf_classic", "keep"):
        had_shadow = any(is_semi_shadow(px) for row in decode_to_matrix(data) for px in row)
        if p["groundShadow"] == "wf_classic" or had_shadow:
            return apply_fixed_walk_shadow(frames)
    return frames


# ---------------------------------------------------------------------------
# Schema Validation & WF Statistical QC Diagnostics
# ---------------------------------------------------------------------------

def validate_sprite_json(data: dict):
    errors = []
    warnings = []

    if not isinstance(data, dict):
        return {"ok": False, "errors": ["Root JSON must be an object."], "warnings": []}

    palette = data.get("palette")
    if not isinstance(palette, dict) or not palette:
        errors.append("Missing or empty `palette` object.")
        palette = {}
    else:
        for sym, val in palette.items():
            if not isinstance(sym, str) or len(sym) != 1:
                errors.append(f"Palette key {sym!r} must be a single character.")
            elif sym == ".":
                if val is not None:
                    warnings.append("Palette key '.' should map to null (transparent).")
            else:
                if not isinstance(val, str) or not HEX_COLOR_RE.match(val.strip()):
                    errors.append(f"Palette color for {sym!r} ({val!r}) is not a valid #rrggbb or #rrggbbaa hex string.")

    layered = is_layered(data)
    if not layered and not isinstance(data.get("grid"), list):
        errors.append("Sprite must contain either 5 semantic `layers` or a flat `grid` array.")

    meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
    non_empty = 0
    unknown_syms = set()

    if layered:
        layers = data["layers"]
        dims = set()
        for layer_name in LAYER_ORDER:
            g = layers.get(layer_name)
            if not isinstance(g, list):
                warnings.append(f"Layer `{layer_name}` is missing or not a list.")
                continue
            h = len(g)
            row_lens = {len(r) for r in g if isinstance(r, str)}
            if len(row_lens) > 1:
                errors.append(f"Layer `{layer_name}` has inconsistent row lengths: {sorted(row_lens)}.")
            w = max(row_lens) if row_lens else 0
            dims.add((w, h))
            for r in g:
                if not isinstance(r, str):
                    errors.append(f"Layer `{layer_name}` contains non-string row.")
                    continue
                for ch in r:
                    if ch == ".":
                        continue
                    if ch not in palette:
                        unknown_syms.add(ch)
                    elif palette.get(ch):
                        non_empty += 1

        if len(dims) > 1:
            errors.append(f"All 5 layers must share the exact same width x height, found: {sorted(dims)}.")
        elif dims:
            lw, lh = next(iter(dims))
            mw, mh = meta.get("width"), meta.get("height")
            if mw is not None and int(mw) != lw:
                warnings.append(f"meta.width ({mw}) differs from actual layer width ({lw}).")
            if mh is not None and int(mh) != lh:
                warnings.append(f"meta.height ({mh}) differs from actual layer height ({lh}).")

        # 5-layer chibi hygiene checks
        chibi = meta.get("chibi_layout") if isinstance(meta.get("chibi_layout"), dict) else {}
        leg_rows = chibi.get("leg_rows")
        if isinstance(leg_rows, list) and len(leg_rows) >= 2:
            leg_span = int(leg_rows[1]) - int(leg_rows[0]) + 1
            if leg_span > 2:
                warnings.append(f"chibi_layout.leg_rows spans {leg_span} rows (WF rule: legs+boots STRICTLY 1-2 rows!).")

        # Check if pure-content composite accidentally drew an outer #000000 border
        raw_comp = composite_layers(data)
        rh = len(raw_comp)
        rw = len(raw_comp[0]) if rh else 0
        border_px = 0
        border_black = 0
        for y in range(rh):
            for x in range(rw):
                px = raw_comp[y][x]
                if not is_opaque(px):
                    continue
                touches_bg = any(
                    ny < 0 or ny >= rh or nx < 0 or nx >= rw or not is_opaque(raw_comp[ny][nx])
                    for ny, nx in ((y - 1, x), (y + 1, x), (y, x - 1), (y, x + 1))
                )
                if touches_bg:
                    border_px += 1
                    if is_black_outline(px):
                        border_black += 1
        if meta.get("archetype") != "beast_muzzle" and border_px >= 8 and (border_black / border_px) > 0.35:
            warnings.append(
                f"5-layer sprite has {round(100 * border_black / border_px)}% near-black pixels on its outer boundary. "
                "Do NOT manually draw outer #000000 outline in 5-layer mode — the engine adds it automatically!"
            )

        # Check for boxy shoulders: limbs pixels placed on upper chest row (torso_rows[0])
        torso_rows = chibi.get("torso_rows")
        if isinstance(torso_rows, list) and len(torso_rows) >= 1 and isinstance(layers.get("limbs"), list):
            upper_chest_y = int(torso_rows[0])
            limbs_grid = layers["limbs"]
            if 0 <= upper_chest_y < len(limbs_grid):
                row_s = limbs_grid[upper_chest_y]
                if any(ch != "." and palette.get(ch) for ch in row_s):
                    arch = meta.get("archetype", "humanoid_standard")
                    if arch in ("humanoid_standard", "humanoid_wide_hair_hat"):
                        warnings.append(
                            f"`limbs` has pixels on upper chest row {upper_chest_y} (torso_rows[0]). "
                            "For slim A-shape 3->5->7 shoulders, place sleeves/hands on lower torso rows instead."
                        )

    else:
        grid = data.get("grid") or []
        row_lens = {len(r) for r in grid if isinstance(r, str)}
        if len(row_lens) > 1:
            errors.append(f"`grid` has inconsistent row lengths: {sorted(row_lens)}.")
        for r in grid:
            if not isinstance(r, str):
                errors.append("`grid` contains non-string row.")
                continue
            for ch in r:
                if ch == ".":
                    continue
                if ch not in palette:
                    unknown_syms.add(ch)
                elif palette.get(ch):
                    non_empty += 1

    # Check for unused palette keys (other than ".")
    used_syms = set()
    if layered:
        for lname in LAYER_ORDER:
            g = data["layers"].get(lname)
            if isinstance(g, list):
                for r in g:
                    if isinstance(r, str):
                        used_syms.update(r)
    else:
        for r in (data.get("grid") or []):
            if isinstance(r, str):
                used_syms.update(r)
    unused_syms = sorted(sym for sym in palette if sym != "." and sym not in used_syms)
    if unused_syms:
        warnings.append(f"Unused palette symbols (consider removing): {unused_syms}.")

    if unknown_syms:
        errors.append(f"Grid/layers reference undefined palette symbols: {sorted(unknown_syms)}.")
    if non_empty < 4:
        errors.append(f"Sprite appears empty ({non_empty} non-transparent pixels).")

    return {
        "ok": len(errors) == 0,
        "layered": layered,
        "non_empty_pixels": non_empty,
        "errors": errors,
        "warnings": warnings,
    }


def analyze_processed_matrix(mat, archetype="humanoid_standard"):
    h = len(mat)
    w = len(mat[0]) if h else 0
    min_x, min_y, max_x, max_y = w, h, -1, -1
    opaque_colors = set()
    outline_total = 0
    outline_black = 0
    rounded_corners = 0
    has_shadow = False

    for y in range(h):
        for x in range(w):
            px = mat[y][x]
            if is_semi_shadow(px):
                has_shadow = True
            if not is_opaque(px):
                continue
            min_x = min(min_x, x)
            min_y = min(min_y, y)
            max_x = max(max_x, x)
            max_y = max(max_y, y)
            opaque_colors.add(rgba_to_hex(px))

            is_border = any(
                ny < 0 or ny >= h or nx < 0 or nx >= w or not is_opaque(mat[ny][nx])
                for ny, nx in ((y - 1, x), (y + 1, x), (y, x - 1), (y, x + 1))
            )
            if is_border:
                outline_total += 1
                if lum(px) < 45:
                    outline_black += 1

    for y in range(h):
        for x in range(w):
            if is_opaque(mat[y][x]):
                continue
            has_v = has_h = False
            for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                ny, nx = y + dy, x + dx
                if 0 <= ny < h and 0 <= nx < w and is_black_outline(mat[ny][nx]):
                    if dy != 0:
                        has_v = True
                    if dx != 0:
                        has_h = True
            if has_v and has_h:
                rounded_corners += 1

    ow = max_x - min_x + 1 if max_x >= min_x else 0
    oh = max_y - min_y + 1 if max_y >= min_y else 0
    sym_match = 0
    sym_total = max(1, ow * oh)
    if ow > 0 and oh > 0:
        for y in range(oh):
            for x in range(ow):
                a = is_opaque(mat[min_y + y][min_x + x])
                b = is_opaque(mat[min_y + y][min_x + (ow - 1 - x)])
                if a == b:
                    sym_match += 1

    outline_purity = outline_black / outline_total if outline_total > 0 else 0.0
    symmetry = sym_match / sym_total
    color_count = len(opaque_colors)

    min_w, max_w, min_h, max_h, bound_label = ARCHETYPE_QC_BOUNDS.get(
        archetype, ARCHETYPE_QC_BOUNDS["humanoid_standard"]
    )
    checks = [
        {
            "metric": "effective_size",
            "value": f"{ow}x{oh} px",
            "target": bound_label,
            "status": "pass" if (min_w <= ow <= max_w and min_h <= oh <= max_h) else "warn",
        },
        {
            "metric": "opaque_colors",
            "value": f"{color_count}",
            "target": "10-26 (official P10-P90: 15-23)",
            "status": "pass" if 10 <= color_count <= 26 else "warn",
        },
        {
            "metric": "black_outline_purity",
            "value": f"{round(outline_purity * 100)}%",
            "target": ">=85% (official 99.8%)",
            "status": "pass" if outline_purity >= 0.85 else "warn",
        },
        {
            "metric": "rounded_4n_corners",
            "value": f"{rounded_corners}",
            "target": ">=8 (official avg 20.4)",
            "status": "pass" if rounded_corners >= 8 else "warn",
        },
        {
            "metric": "silhouette_symmetry",
            "value": f"{round(symmetry * 100)}%",
            "target": ">=78% (official median 97%)",
            "status": "pass" if symmetry >= 0.78 else "warn",
        },
    ]

    return {
        "width": w,
        "height": h,
        "opaque_width": ow,
        "opaque_height": oh,
        "color_count": color_count,
        "outline_purity": round(outline_purity, 4),
        "rounded_corners": rounded_corners,
        "symmetry": round(symmetry, 4),
        "has_shadow": has_shadow,
        "checks": checks,
    }


# ---------------------------------------------------------------------------
# Zero-Dependency Encoders: PNG, SVG, Animated GIF89a, and QA Contact Sheet
# ---------------------------------------------------------------------------

def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type)
    crc = zlib.crc32(data, crc) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def encode_matrix_to_png(mat, scale: int = 1) -> bytes:
    h = len(mat)
    w = len(mat[0]) if h else 0
    s = max(1, int(scale))
    out_w = w * s
    out_h = h * s

    raw = bytearray()
    for y in range(h):
        scanline = bytearray()
        scanline.append(0)  # filter type 0 (None)
        for x in range(w):
            px = mat[y][x]
            if px and px[3] > 0:
                rgba = bytes((px[0], px[1], px[2], px[3]))
            else:
                rgba = b"\x00\x00\x00\x00"
            scanline.extend(rgba * s)
        for _ in range(s):
            raw.extend(scanline)

    ihdr = struct.pack(">IIBBBBB", out_w, out_h, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(raw), level=9)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )


def matrix_to_svg(mat, cell: int = 1) -> str:
    h = len(mat)
    w = len(mat[0]) if h else 0
    c = max(1, int(cell))
    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w * c}" height="{h * c}" '
        f'viewBox="0 0 {w * c} {h * c}" shape-rendering="crispEdges">'
    ]
    for y in range(h):
        for x in range(w):
            px = mat[y][x]
            if not px or px[3] == 0:
                continue
            hx = f"#{px[0]:02x}{px[1]:02x}{px[2]:02x}"
            op = f' fill-opacity="{px[3] / 255:.3f}"' if px[3] < 255 else ""
            lines.append(f'  <rect x="{x * c}" y="{y * c}" width="{c}" height="{c}" fill="{hx}"{op}/>')
    lines.append("</svg>")
    return "\n".join(lines)


def _lzw_encode(indices, min_code_size: int) -> bytearray:
    clear_code = 1 << min_code_size
    eoi_code = clear_code + 1
    out = bytearray()
    sub = bytearray()

    bit_buf = 0
    bit_count = 0

    def push_byte(b):
        sub.append(b & 0xFF)
        if len(sub) == 255:
            out.append(255)
            out.extend(sub)
            sub.clear()

    def emit(code, code_size):
        nonlocal bit_buf, bit_count
        bit_buf |= code << bit_count
        bit_count += code_size
        while bit_count >= 8:
            push_byte(bit_buf & 0xFF)
            bit_buf >>= 8
            bit_count -= 8

    code_size = min_code_size + 1
    next_code = eoi_code + 1
    dictionary = {}

    emit(clear_code, code_size)
    if indices:
        prefix = indices[0]
        for k in indices[1:]:
            key = (prefix << 8) | k
            found = dictionary.get(key)
            if found is not None:
                prefix = found
            else:
                emit(prefix, code_size)
                if next_code < 4096:
                    dictionary[key] = next_code
                    next_code += 1
                    if next_code > (1 << code_size) and code_size < 12:
                        code_size += 1
                else:
                    emit(clear_code, code_size)
                    dictionary.clear()
                    code_size = min_code_size + 1
                    next_code = eoi_code + 1
                prefix = k
        emit(prefix, code_size)

    emit(eoi_code, code_size)
    if bit_count > 0:
        push_byte(bit_buf & 0xFF)
    if sub:
        out.append(len(sub))
        out.extend(sub)
    out.append(0x00)
    return out


def encode_matrices_to_gif(frames, scale: int = 16, delay_ms: int = 140) -> bytes:
    if not frames:
        raise ValueError("No frames provided for GIF encoding.")
    base_h = max((len(m) for m in frames), default=1)
    base_w = max((len(m[0]) if m else 1 for m in frames), default=1)
    s = max(1, int(round(scale)))
    width = base_w * s
    height = base_h * s

    color_to_idx = {}
    palette = [(0, 0, 0)]  # index 0 = transparent

    def get_index(px):
        if not px or px[3] < 24:
            return 0
        r, g, b = px[0], px[1], px[2]
        if px[3] < 180:
            # Clean 1-bit GIF approximation for WF semi-transparent ground shadow
            r, g, b = 34, 34, 38
        key = (r << 16) | (g << 8) | b
        idx = color_to_idx.get(key)
        if idx is not None:
            return idx
        if len(palette) < 256:
            idx = len(palette)
            palette.append((r, g, b))
            color_to_idx[key] = idx
            return idx
        best = 1
        best_dist = float("inf")
        for i in range(1, len(palette)):
            pr, pg, pb = palette[i]
            d = (r - pr) ** 2 + (g - pg) ** 2 + (b - pb) ** 2
            if d < best_dist:
                best_dist = d
                best = i
        return best

    for mat in frames:
        for row in mat:
            for px in row:
                get_index(px)

    color_bits = 2
    while (1 << color_bits) < len(palette) and color_bits < 8:
        color_bits += 1
    table_size = 1 << color_bits

    out = bytearray()
    out.extend(b"GIF89a")
    out.extend(struct.pack("<HH", width, height))
    out.append(0x80 | 0x70 | ((color_bits - 1) & 0x07))
    out.append(0)
    out.append(0)

    for i in range(table_size):
        r, g, b = palette[i] if i < len(palette) else (0, 0, 0)
        out.extend((r, g, b))

    # Netscape 2.0 infinite loop
    out.extend(b"\x21\xff\x0bNETSCAPE2.0\x03\x01\x00\x00\x00")

    delay_cs = max(2, int(round(delay_ms / 10.0)))
    min_code_size = max(2, color_bits)

    for mat in frames:
        out.extend(b"\x21\xf9\x04\x09")
        out.extend(struct.pack("<H", delay_cs))
        out.extend(b"\x00\x00")

        out.append(0x2C)
        out.extend(struct.pack("<HHHHB", 0, 0, width, height, 0))

        mh = len(mat)
        mw = len(mat[0]) if mh else 0
        ox = (base_w - mw) // 2
        oy = base_h - mh

        indices = bytearray(width * height)
        for by in range(mh):
            for bx in range(mw):
                idx = get_index(mat[by][bx])
                if idx == 0:
                    continue
                dx0 = (bx + ox) * s
                dy0 = (by + oy) * s
                fill_chunk = bytes([idx]) * s
                for sy in range(s):
                    start = (dy0 + sy) * width + dx0
                    indices[start : start + s] = fill_chunk

        out.append(min_code_size)
        out.extend(_lzw_encode(indices, min_code_size))

    out.append(0x3B)
    return bytes(out)


def _blend_over(bg, fg):
    if not fg or fg[3] == 0:
        return bg
    if fg[3] >= 255:
        return fg
    a = fg[3] / 255.0
    inv = 1.0 - a
    return (
        int(round(fg[0] * a + bg[0] * inv)),
        int(round(fg[1] * a + bg[1] * inv)),
        int(round(fg[2] * a + bg[2] * inv)),
        255,
    )


def build_qa_sheet_png(data: dict, params=None, scale: int = 12) -> bytes:
    """Build a crisp visual QA contact sheet PNG (neutral + walk frames + idle + individual layers)."""
    neutral = process_sprite(data, params)
    walk_frames = generate_walk_front_frames(data, params)
    idle_f2 = generate_idle_bounce_frame(neutral)

    top_row = [neutral, walk_frames[0], walk_frames[1], walk_frames[2], walk_frames[3], idle_f2]
    rows = [top_row]

    if is_layered(data):
        layer_mats = []
        w, h = get_json_dimensions(data)
        palette = data.get("palette", {})
        for lname in LAYER_ORDER:
            g = data["layers"].get(lname, [])
            layer_mats.append(decode_single_grid(g, palette, w, h))
        rows.append(layer_mats)

    cell_w = max(max((len(m[0]) if m else 1) for m in r) for r in rows) + 4
    cell_h = max(max(len(m) for m in r) for r in rows) + 4
    cols = max(len(r) for r in rows)
    pad = 2

    canvas_w = cols * cell_w + (cols + 1) * pad
    canvas_h = len(rows) * cell_h + (len(rows) + 1) * pad

    bg_outer = (28, 31, 40, 255)
    chk_a = (116, 122, 134, 255)
    chk_b = (136, 142, 154, 255)
    border = (72, 78, 96, 255)
    accent_border = (96, 168, 250, 255)

    canvas = [[bg_outer] * canvas_w for _ in range(canvas_h)]

    for r_idx, row_mats in enumerate(rows):
        for c_idx, mat in enumerate(row_mats):
            x0 = pad + c_idx * (cell_w + pad)
            y0 = pad + r_idx * (cell_h + pad)
            b_col = accent_border if (r_idx == 0 and c_idx == 0) else border
            for cy in range(cell_h):
                for cx in range(cell_w):
                    if cy == 0 or cy == cell_h - 1 or cx == 0 or cx == cell_w - 1:
                        canvas[y0 + cy][x0 + cx] = b_col
                    else:
                        canvas[y0 + cy][x0 + cx] = chk_a if ((cx + cy) % 2 == 0) else chk_b

            mh = len(mat)
            mw = len(mat[0]) if mh else 0
            ox = x0 + (cell_w - mw) // 2
            oy = y0 + cell_h - 2 - mh  # bottom-aligned
            for y in range(mh):
                for x in range(mw):
                    px = mat[y][x]
                    if px and px[3] > 0:
                        py_dst = oy + y
                        px_dst = ox + x
                        if 0 <= py_dst < canvas_h and 0 <= px_dst < canvas_w:
                            canvas[py_dst][px_dst] = _blend_over(canvas[py_dst][px_dst], px)

    sheet_scale = max(4, min(int(scale), 16))
    return encode_matrix_to_png(canvas, scale=sheet_scale)


# ---------------------------------------------------------------------------
# Reference Image Dominant + Chromatic Accent Color Extraction
# ---------------------------------------------------------------------------

def _decode_png_rgba_stdlib(path: str):
    """Minimal pure-Python RGBA/RGB PNG decoder fallback (non-interlaced 8-bit)."""
    with open(path, "rb") as f:
        raw = f.read()
    if raw[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("Not a PNG file.")
    pos = 8
    w = h = bit_depth = color_type = interlace = 0
    idat = bytearray()
    palette = []
    trns = b""
    while pos < len(raw):
        length = struct.unpack(">I", raw[pos : pos + 4])[0]
        ctype = raw[pos + 4 : pos + 8]
        cdata = raw[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR":
            w, h, bit_depth, color_type, _, _, interlace = struct.unpack(">IIBBBBB", cdata)
        elif ctype == b"PLTE":
            palette = [(cdata[i], cdata[i + 1], cdata[i + 2]) for i in range(0, len(cdata), 3)]
        elif ctype == b"tRNS":
            trns = cdata
        elif ctype == b"IDAT":
            idat.extend(cdata)
        elif ctype == b"IEND":
            break
    if bit_depth != 8 or interlace != 0:
        raise ValueError(f"Unsupported PNG format (bit_depth={bit_depth}, interlace={interlace}).")
    bpp_map = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
    if color_type not in bpp_map:
        raise ValueError(f"Unsupported PNG color_type={color_type}.")
    bpp = bpp_map[color_type]
    stride = w * bpp
    data = zlib.decompress(bytes(idat))

    def paeth(a, b, c):
        p = a + b - c
        pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
        if pa <= pb and pa <= pc:
            return a
        return b if pb <= pc else c

    recon = bytearray(h * stride)
    in_pos = 0
    for y in range(h):
        ftype = data[in_pos]
        in_pos += 1
        row_start = y * stride
        for i in range(stride):
            x = data[in_pos + i]
            a = recon[row_start + i - bpp] if i >= bpp else 0
            b = recon[row_start - stride + i] if y > 0 else 0
            c = recon[row_start - stride + i - bpp] if (y > 0 and i >= bpp) else 0
            if ftype == 0:
                v = x
            elif ftype == 1:
                v = (x + a) & 0xFF
            elif ftype == 2:
                v = (x + b) & 0xFF
            elif ftype == 3:
                v = (x + ((a + b) >> 1)) & 0xFF
            elif ftype == 4:
                v = (x + paeth(a, b, c)) & 0xFF
            else:
                raise ValueError(f"Unknown PNG filter {ftype}")
            recon[row_start + i] = v
        in_pos += stride

    pixels = []
    step = max(1, int(math.ceil(max(w, h) / 160.0)))
    for y in range(0, h, step):
        row_start = y * stride
        for x in range(0, w, step):
            idx = row_start + x * bpp
            if color_type == 6:
                pixels.append((recon[idx], recon[idx + 1], recon[idx + 2], recon[idx + 3]))
            elif color_type == 2:
                pixels.append((recon[idx], recon[idx + 1], recon[idx + 2], 255))
            elif color_type == 3:
                ci = recon[idx]
                r, g, b = palette[ci] if ci < len(palette) else (0, 0, 0)
                a = trns[ci] if ci < len(trns) else 255
                pixels.append((r, g, b, a))
            elif color_type == 4:
                v, a = recon[idx], recon[idx + 1]
                pixels.append((v, v, v, a))
            else:
                v = recon[idx]
                pixels.append((v, v, v, 255))
    return pixels


def _load_sampled_rgba_pixels(image_path: str):
    # 1) Try Pillow if available (handles PNG/JPG/WebP/GIF cleanly)
    try:
        from PIL import Image  # type: ignore

        with Image.open(image_path) as im:
            im = im.convert("RGBA")
            max_side = 160
            ratio = min(max_side / max(1, im.width), max_side / max(1, im.height), 1.0)
            nw = max(1, int(round(im.width * ratio)))
            nh = max(1, int(round(im.height * ratio)))
            if (nw, nh) != (im.width, im.height):
                im = im.resize((nw, nh), Image.Resampling.BILINEAR)
            return list(im.getdata())
    except ImportError:
        pass

    # 2) Pure-Python PNG fallback
    if image_path.lower().endswith(".png"):
        return _decode_png_rgba_stdlib(image_path)

    # 3) macOS sips conversion to temp PNG fallback
    if sys.platform == "darwin":
        with tempfile.TemporaryDirectory() as tmp:
            tmp_png = os.path.join(tmp, "converted.png")
            res = subprocess.run(
                ["sips", "-Z", "160", "-s", "format", "png", image_path, "--out", tmp_png],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            if res.returncode == 0 and os.path.exists(tmp_png):
                return _decode_png_rgba_stdlib(tmp_png)

    raise RuntimeError(
        "Reading non-PNG images requires Pillow (`pip install pillow`) when macOS `sips` is unavailable."
    )


def extract_dominant_colors(image_path: str, count: int = 8):
    pixels = _load_sampled_rgba_pixels(image_path)
    buckets = {}
    for r, g, b, a in pixels:
        if a < 180:
            continue
        l = 0.299 * r + 0.587 * g + 0.114 * b
        if l < 20 or l > 252:
            continue
        qr = min(255, (r // 16) * 16 + 8)
        qg = min(255, (g // 16) * 16 + 8)
        qb = min(255, (b // 16) * 16 + 8)
        key = (qr, qg, qb)
        entry = buckets.get(key)
        if entry is None:
            buckets[key] = [r, g, b, 1]
        else:
            entry[0] += r
            entry[1] += g
            entry[2] += b
            entry[3] += 1

    candidates = []
    for sr, sg, sb, cnt in buckets.values():
        r = int(round(sr / cnt))
        g = int(round(sg / cnt))
        b = int(round(sb / cnt))
        hv, sv, vv = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
        wf_s = min(1.0, sv + 0.10) if sv > 0.04 else sv
        wf_v = min(1.0, vv + 0.10)
        wr, wg, wb = colorsys.hsv_to_rgb(hv, wf_s, wf_v)
        candidates.append(
            {
                "r": r,
                "g": g,
                "b": b,
                "hex": f"#{r:02x}{g:02x}{b:02x}",
                "wf_boosted": f"#{int(round(wr * 255)):02x}{int(round(wg * 255)):02x}{int(round(wb * 255)):02x}",
                "count": cnt,
                "sat": round(sv, 3),
                "val": round(vv, 3),
                "chroma_score": cnt * (max(0.05, sv) ** 1.9) * (0.3 + vv),
            }
        )

    def color_dist(a, b):
        return math.sqrt((a["r"] - b["r"]) ** 2 + (a["g"] - b["g"]) ** 2 + (a["b"] - b["b"]) ** 2)

    picked = []

    def try_add(cand, min_dist=42.0):
        if len(picked) >= count:
            return
        if all(color_dist(p, cand) >= min_dist for p in picked):
            picked.append(cand)

    by_chroma = sorted(
        [c for c in candidates if c["sat"] >= 0.16 and c["count"] >= 4],
        key=lambda x: x["chroma_score"],
        reverse=True,
    )
    for cand in by_chroma:
        if len(picked) >= math.ceil(count * 0.65):
            break
        try_add(cand, 46.0)

    by_area = sorted(candidates, key=lambda x: x["count"], reverse=True)
    for cand in by_area:
        try_add(cand, 44.0)
    for cand in by_area:
        try_add(cand, 24.0)

    return [
        {
            "hex": p["hex"],
            "wf_boosted": p["wf_boosted"],
            "sat": p["sat"],
            "val": p["val"],
            "pixels": p["count"],
        }
        for p in picked
    ]


# ---------------------------------------------------------------------------
# .wfpixel Workspace Archive Builder (Compatible with https://wf-pixelized.fenx.work/)
# ---------------------------------------------------------------------------

def _guess_image_mime_and_ext(image_path: str):
    ext = os.path.splitext(image_path)[1].lower().lstrip(".")
    if ext == "png":
        return "image/png", "png"
    if ext == "webp":
        return "image/webp", "webp"
    if ext == "gif":
        return "image/gif", "gif"
    return "image/jpeg", "jpg"


def build_wfpixel_archive(
    data: dict,
    params=None,
    *,
    title: str = "",
    model_id: str = "",
    source_image_path: str = "",
    custom_notes: str = "",
) -> bytes:
    """Build a `.wfpixel` ZIP archive loadable on https://wf-pixelized.fenx.work/."""
    p = dict(DEFAULT_STYLE_PARAMS)
    if params:
        p.update(params)

    layered = is_layered(data)
    outline_mode = p.get("outlineMode", "original")
    if outline_mode == "auto":
        outline_mode = "wf_4neighbor" if layered else "original"
    p["outlineMode"] = outline_mode

    meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
    resolved_title = (title or str(meta.get("name") or meta.get("id") or "Untitled Sprite")).strip()
    resolved_model = (
        model_id or str(meta.get("model") or meta.get("modelId") or meta.get("model_id") or "")
    ).strip()[:120]

    pixel_json = json.loads(json.dumps(data))
    if not isinstance(pixel_json.get("meta"), dict):
        pixel_json["meta"] = {}
    if resolved_model:
        pixel_json["meta"]["model"] = resolved_model

    now_ms = int(time.time() * 1000)
    version_id = "v1"
    visible_layers = {k: True for k in LAYER_ORDER}
    version_entry = {
        "id": version_id,
        "label": "v1",
        "createdAt": now_ms,
        "source": "ai",
        "pixelJson": pixel_json,
        "styleParams": p,
        "visibleLayers": visible_layers,
    }
    if resolved_model:
        version_entry["modelId"] = resolved_model

    source_image_meta = None
    source_image_bytes = None
    dominant_colors = []
    if source_image_path and os.path.isfile(source_image_path):
        mime, ext = _guess_image_mime_and_ext(source_image_path)
        with open(source_image_path, "rb") as img_f:
            source_image_bytes = img_f.read()
        source_image_meta = {"path": f"source/reference.{ext}", "mime": mime}
        try:
            dominant_colors = [c["hex"] for c in extract_dominant_colors(source_image_path, count=8)]
        except Exception:
            dominant_colors = []

    w, h = get_json_dimensions(data)
    semantic = {
        "detected": {
            "archetype": str(meta.get("archetype") or "humanoid_standard"),
            "recommendedWidth": w,
            "recommendedHeight": h,
            "keyFeatures": str(meta.get("notes") or ""),
        },
        "semanticText": "",
        "dominantColors": dominant_colors,
    }

    version_meta = {
        "id": version_id,
        "label": "v1",
        "source": "ai",
        "createdAt": now_ms,
    }
    if resolved_model:
        version_meta["model"] = resolved_model

    manifest = {
        "formatVersion": 1,
        "app": "wf-pixelized",
        "savedAt": now_ms,
        "title": resolved_title,
        "authorName": "",
        "customNotes": custom_notes or "",
        "activeVersionId": version_id,
        "versionIds": [version_id],
        "versionsMeta": [version_meta],
        "sourceImage": source_image_meta,
        "gallery": None,
    }

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
        if source_image_meta and source_image_bytes is not None:
            zf.writestr(source_image_meta["path"], source_image_bytes)
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"))
        zf.writestr("semantic/analysis.json", json.dumps(semantic, ensure_ascii=False, indent=2).encode("utf-8"))
        zf.writestr(
            f"versions/{version_id}.json",
            json.dumps(version_entry, ensure_ascii=False, indent=2).encode("utf-8"),
        )
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Terminal ASCII / ANSI Preview
# ---------------------------------------------------------------------------

def render_ascii_preview(mat, use_ansi: bool = True) -> str:
    lines = []
    for row in mat:
        parts = []
        for px in row:
            if not px or px[3] < 24:
                parts.append("  ")
            elif px[3] < 180:
                parts.append("\x1b[48;2;40;42;50m..\x1b[0m" if use_ansi else "..")
            else:
                if use_ansi:
                    parts.append(f"\x1b[48;2;{px[0]};{px[1]};{px[2]}m  \x1b[0m")
                else:
                    parts.append("##" if lum(px) < 45 else "[]")
        lines.append("".join(parts))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CLI Commands
# ---------------------------------------------------------------------------

def _params_from_args(args):
    outline_mode = args.outline
    if getattr(args, "enforce_outline", False) and outline_mode == "auto":
        outline_mode = "wf_4neighbor"
    return {
        "outlineMode": outline_mode,
        "outlineColor": args.outline_color,
        "saturationBoost": args.sat_boost,
        "valueBoost": args.val_boost,
        "hueShiftStrength": args.hue_shift,
        "maxColors": args.max_colors,
        "cleanOrphans": not args.no_clean_orphans,
        "groundShadow": args.shadow,
        "enforceSymmetry": args.symmetry,
    }


def _add_style_flags(parser):
    parser.add_argument(
        "--outline",
        default="auto",
        choices=["auto", "original", "wf_4neighbor", "wf_8neighbor", "tinted_4neighbor", "none"],
        help="Outline mode (default: auto -> wf_4neighbor for 5-layer, original for flat)",
    )
    parser.add_argument("--enforce-outline", action="store_true", help="Alias for --outline wf_4neighbor")
    parser.add_argument("--outline-color", default="#000000", help="Outline hex color (default: #000000)")
    parser.add_argument(
        "--shadow",
        nargs="?",
        const="wf_classic",
        default="wf_classic",
        choices=["wf_classic", "keep", "none"],
        help="Ground shadow mode (default: wf_classic)",
    )
    parser.add_argument("--sat-boost", type=float, default=0.0, help="HSV saturation delta (-0.35..+0.35)")
    parser.add_argument("--val-boost", type=float, default=0.0, help="HSV value delta (-0.35..+0.35)")
    parser.add_argument("--hue-shift", type=float, default=0.0, help="Pixel-art shadow/highlight hue shift (0..1)")
    parser.add_argument("--max-colors", type=int, default=24, help="Max opaque palette colors (default: 24)")
    parser.add_argument("--no-clean-orphans", action="store_true", help="Keep isolated 1px orphan pixels")
    parser.add_argument("--symmetry", action="store_true", help="Enforce strict horizontal symmetry")


def _print_qc_report(validation, qc, as_json=False):
    report = {"validation": validation, "qc": qc}
    if as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return
    status_str = "PASS" if validation["ok"] else "FAIL"
    print(f"Schema: {status_str} ({'5-layer' if validation['layered'] else 'flat'}, {validation['non_empty_pixels']} content px)")
    for err in validation["errors"]:
        print(f"  [ERROR] {err}")
    for warn in validation["warnings"]:
        print(f"  [WARN]  {warn}")
    if qc:
        print(f"Final canvas: {qc['width']}x{qc['height']} (opaque bbox {qc['opaque_width']}x{qc['opaque_height']})")
        for chk in qc["checks"]:
            tag = "PASS" if chk["status"] == "pass" else "WARN"
            print(f"  [{tag}] {chk['metric']}: {chk['value']} (target: {chk['target']})")


def cmd_render(args):
    with open(args.input_json, encoding="utf-8") as f:
        data = json.load(f)

    validation = validate_sprite_json(data)
    if not validation["ok"]:
        _print_qc_report(validation, None, as_json=args.qc_json)
        sys.exit(1)

    params = _params_from_args(args)
    mat = process_sprite(data, params)
    archetype = data.get("meta", {}).get("archetype", "humanoid_standard")
    qc = analyze_processed_matrix(mat, archetype)

    os.makedirs(args.out_dir, exist_ok=True)
    stem = args.name or os.path.splitext(os.path.basename(args.input_json))[0]

    outputs = {}
    png_1x = os.path.join(args.out_dir, f"{stem}_neutral_1x.png")
    with open(png_1x, "wb") as f:
        f.write(encode_matrix_to_png(mat, scale=1))
    outputs["png_1x"] = png_1x

    png_hd = os.path.join(args.out_dir, f"{stem}_neutral_x{args.scale}.png")
    with open(png_hd, "wb") as f:
        f.write(encode_matrix_to_png(mat, scale=args.scale))
    outputs["png_hd"] = png_hd

    svg_path = os.path.join(args.out_dir, f"{stem}_neutral.svg")
    with open(svg_path, "w", encoding="utf-8") as f:
        f.write(matrix_to_svg(mat, cell=args.svg_cell))
    outputs["svg"] = svg_path

    if args.gif:
        idle_f2 = generate_idle_bounce_frame(mat)
        idle_gif = os.path.join(args.out_dir, f"{stem}_idle_x{args.scale}.gif")
        with open(idle_gif, "wb") as f:
            f.write(encode_matrices_to_gif([mat, idle_f2], scale=args.scale, delay_ms=420))
        outputs["idle_gif"] = idle_gif

        walk_frames = generate_walk_front_frames(data, params)
        walk_gif = os.path.join(args.out_dir, f"{stem}_walk_x{args.scale}.gif")
        with open(walk_gif, "wb") as f:
            f.write(encode_matrices_to_gif(walk_frames, scale=args.scale, delay_ms=120))
        outputs["walk_gif"] = walk_gif

    if args.sheet:
        sheet_path = os.path.join(args.out_dir, f"{stem}_sheet_x{min(args.scale, 16)}.png")
        with open(sheet_path, "wb") as f:
            f.write(build_qa_sheet_png(data, params, scale=min(args.scale, 16)))
        outputs["qa_sheet"] = sheet_path

    if not args.no_wfpixel:
        wfpixel_path = os.path.join(args.out_dir, f"{stem}.wfpixel")
        with open(wfpixel_path, "wb") as f:
            f.write(
                build_wfpixel_archive(
                    data,
                    params,
                    title=args.title,
                    model_id=args.model,
                    source_image_path=args.source_image,
                )
            )
        outputs["wfpixel"] = wfpixel_path

    if args.qc_json:
        print(json.dumps({"outputs": outputs, "validation": validation, "qc": qc}, ensure_ascii=False, indent=2))
    else:
        print(f"Rendered {stem} ({qc['width']}x{qc['height']}) -> {args.out_dir}")
        for k, v in outputs.items():
            print(f"  - {k}: {v}")
        if "wfpixel" in outputs:
            print("Tip: Load the .wfpixel file at https://wf-pixelized.fenx.work/ to edit or share.")
        _print_qc_report(validation, qc, as_json=False)


def cmd_validate(args):
    with open(args.input_json, encoding="utf-8") as f:
        data = json.load(f)
    validation = validate_sprite_json(data)
    qc = None
    if validation["ok"]:
        params = _params_from_args(args)
        mat = process_sprite(data, params)
        archetype = data.get("meta", {}).get("archetype", "humanoid_standard")
        qc = analyze_processed_matrix(mat, archetype)
    _print_qc_report(validation, qc, as_json=args.qc_json)
    if not validation["ok"]:
        sys.exit(1)


def cmd_colors(args):
    colors = extract_dominant_colors(args.image_path, count=args.count)
    if args.json:
        print(json.dumps({"image": args.image_path, "colors": colors}, ensure_ascii=False, indent=2))
        return
    print(f"Extracted {len(colors)} key colors from {args.image_path}:")
    print("  raw_hex    -> wf_boosted (+10% sat/val) | sat   | val   | weight")
    for c in colors:
        print(f"  {c['hex']}    -> {c['wf_boosted']}                 | {c['sat']:.2f}  | {c['val']:.2f}  | {c['pixels']}")


def cmd_ascii(args):
    with open(args.input_json, encoding="utf-8") as f:
        data = json.load(f)
    params = _params_from_args(args)
    mat = process_sprite(data, params)
    print(render_ascii_preview(mat, use_ansi=not args.plain))


def render_base(raw: bytes, shadow="none"):
    """Decode original artwork without style processing, cropping or resampling."""
    try:
        data = json.loads(raw.decode("utf-8-sig"))
        if not isinstance(data, dict) or not isinstance(data.get("meta", {}), dict):
            raise ValueError("JSON root and meta must be objects")
        # Check dimensions before the layered validator allocates a canvas.
        w, h = get_json_dimensions(data)
        if not (1 <= w <= 256 and 1 <= h <= 256):
            raise ValueError("Canvas must fit the 256 x 256 game frame")
        meta = data.get("meta", {})
        if "center_x" in meta and (type(meta["center_x"]) is not int or not 0 <= meta["center_x"] < w):
            raise ValueError("meta.center_x must be a zero-based column inside the canvas")
        report = validate_sprite_json(data)
        if not report["ok"]:
            raise ValueError(" ".join(report["errors"]))
        mat = decode_to_matrix(data)
    except (TypeError, AttributeError, IndexError, OverflowError, RecursionError) as exc:
        raise ValueError(f"Invalid pixel JSON structure: {exc}") from None
    if shadow not in ("none", "keep"):
        raise ValueError("shadow must be none or keep")
    if shadow == "none":
        mat = [[None if is_semi_shadow(px) and px[:3] == (0, 0, 0) else px
                for px in row] for row in mat]
    visible = [(y, px) for y, row in enumerate(mat) for px in row if px and px[3]]
    if not visible:
        raise ValueError("No visible pixels after removing shadow")
    return encode_matrix_to_png(mat), {
        **({"center_x": meta["center_x"]} if "center_x" in meta else {}),
        "width": w, "height": h, "baseline": max(y for y, _ in visible) + 1,
        "colors": len({px for _, px in visible}), "sha256": hashlib.sha256(raw).hexdigest(),
        "warnings": report["warnings"],
    }


def read_bases(front, back, liedown=None, shadow="none"):
    bases = {}
    for name, path in (("front", front), ("back", back), ("liedown", liedown)):
        if name == "liedown" and path is None:
            continue
        try:
            bases[name] = render_base(Path(path).read_bytes(), shadow)
        except (ValueError, OSError) as exc:
            raise ValueError(f"{name} ({path}): {exc}") from None
    return bases


def cmd_export_bases(args):
    try:
        bases = read_bases(args.front, args.back, args.liedown, args.shadow)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    args.out_dir.mkdir(parents=True, exist_ok=True)
    manifest = {"shadow": args.shadow, "bases": {}}
    for name, (png, info) in bases.items():
        filename = name + ".png"
        (args.out_dir / filename).write_bytes(png)
        manifest["bases"][name] = {"file": filename, **info}
    result = json.dumps(manifest, indent=2)
    (args.out_dir / "manifest.json").write_text(result + "\n", encoding="utf-8")
    print(result)


def main():
    argv = sys.argv[1:]
    known_cmds = {"export-bases", "render", "validate", "colors", "ascii", "-h", "--help"}
    if argv and argv[0] not in known_cmds and not argv[0].startswith("-"):
        argv = ["render"] + argv

    parser = argparse.ArgumentParser(
        description="Deterministic World Flipper Pixel Engine CLI (Zero-Dependency)."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    export = sub.add_parser("export-bases", help="Export native game bases and manifest.json")
    export.add_argument("--front", required=True)
    export.add_argument("--back", required=True)
    export.add_argument("--liedown")
    export.add_argument("--shadow", choices=("none", "keep"), default="none")
    export.add_argument("--out-dir", type=Path, default=Path("."))
    export.set_defaults(func=cmd_export_bases)

    p_render = sub.add_parser("render", help="Post-process & render PNG, SVG, GIFs, and QA sheet")
    p_render.add_argument("input_json", help="Path to 5-layer or flat Palette+Grid JSON")
    p_render.add_argument("--out-dir", default=".", help="Output directory")
    p_render.add_argument("--name", default="", help="Override output filename stem")
    p_render.add_argument("--scale", type=int, default=16, help="Upscale factor for HD PNG & GIF (default: 16)")
    p_render.add_argument("--svg-cell", type=int, default=1, help="SVG pixel unit size (default: 1 native unit)")
    p_render.add_argument("--gif", action="store_true", help="Export 2-frame idle GIF + 4-frame walk_front GIF")
    p_render.add_argument("--sheet", action="store_true", help="Export visual QA contact sheet PNG")
    p_render.add_argument("--source-image", default="", help="Optional reference image to embed in the .wfpixel workspace")
    p_render.add_argument("--title", default="", help="Optional display title stored in the .wfpixel workspace")
    p_render.add_argument("--model", default="", help="Optional model ID recorded in the .wfpixel workspace")
    p_render.add_argument("--no-wfpixel", action="store_true", help="Skip generating the .wfpixel Studio workspace archive")
    p_render.add_argument("--qc-json", action="store_true", help="Print machine-readable JSON output")
    _add_style_flags(p_render)
    p_render.set_defaults(func=cmd_render)

    p_val = sub.add_parser("validate", help="Validate schema, 5-layer chibi hygiene, and WF QC metrics")
    p_val.add_argument("input_json", help="Path to Palette+Grid JSON")
    p_val.add_argument("--qc-json", action="store_true", help="Print machine-readable JSON output")
    _add_style_flags(p_val)
    p_val.set_defaults(func=cmd_validate)

    p_col = sub.add_parser("colors", help="Extract dominant + chromatic accent hex colors from an image")
    p_col.add_argument("image_path", help="Path to reference character image (PNG, JPG, WebP)")
    p_col.add_argument("--count", type=int, default=8, help="Number of colors to extract (default: 8)")
    p_col.add_argument("--json", action="store_true", help="Print machine-readable JSON output")
    p_col.set_defaults(func=cmd_colors)

    p_asc = sub.add_parser("ascii", help="Print a terminal preview of the rendered sprite")
    p_asc.add_argument("input_json", help="Path to Palette+Grid JSON")
    p_asc.add_argument("--plain", action="store_true", help="Use plain ASCII without ANSI colors")
    _add_style_flags(p_asc)
    p_asc.set_defaults(func=cmd_ascii)

    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
