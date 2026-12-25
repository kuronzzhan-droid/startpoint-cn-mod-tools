"""Persistent numeric namespaces for independent editor stages."""
from __future__ import annotations

from bisect import bisect_right


# Stage selectors and their stored request schema currently accept nine digits.
LIMITS = {"quest": 999_999_999, "reward": 2_147_483_647}
STEP = 100_000
FALLBACK_SIZE = 10_000


def numeric_keys(values):
    return {int(key) for key in values if isinstance(key, str) and key.isascii() and key.isdecimal()}


def start_segment(used, limit, reserved=()):
    """Use the next hundred-thousand multiple plus one step, or the highest gap."""
    start = (max(used, default=0) // STEP + 2) * STEP
    if start <= limit:
        return {"start": start, "end": limit, "next": start}
    end = limit
    for key in sorted((key for key in used.union(reserved) if 0 < key <= limit), reverse=True):
        if end - key >= FALLBACK_SIZE:
            break
        end = key - 1
    start = end - FALLBACK_SIZE + 1
    if start <= 0:
        raise ValueError("no free contiguous 10,000-ID stage segment")
    return {"start": start, "end": end, "next": start}


def parse_segments(value):
    if (not isinstance(value, dict) or set(value) != {"version", "segments"}
            or type(value["version"]) is not int or value["version"] != 1):
        raise ValueError("invalid stage allocation file")
    segments = value["segments"]
    if not isinstance(segments, dict) or set(segments) != LIMITS.keys():
        raise ValueError("invalid stage allocation namespaces")
    for name, segment in segments.items():
        if (not isinstance(segment, dict) or set(segment) != {"start", "end", "next"}
                or any(type(number) is not int for number in segment.values())
                or not 1 <= segment["start"] <= segment["end"] <= LIMITS[name]
                or not segment["start"] <= segment["next"] <= segment["end"] + 1):
            raise ValueError(f"invalid stage allocation segment: {name}")
    return segments


def next_id(segment, occupied):
    candidate = segment["next"]
    for key in occupied[bisect_right(occupied, candidate - 1):]:
        if key != candidate:
            break
        candidate += 1
    if candidate > segment["end"]:
        raise ValueError("stage allocation segment exhausted")
    return candidate
