"""Read native values for the character authoring controls."""
import re

import wf_mod_tool as core
from wf.tools.character.character_pack import derive_server_mana_board

from .character_values import LEVEL_CAP
from .clone_tables import T


def growth_caps(source):
    caps = {}
    for rarity, text in core.read_orderedmap_file_from_bytes(source.raw(LEVEL_CAP)).items():
        base, steps, increment, *_ = core.read_csv_lines(text)[0]
        caps[rarity] = int(base) + int(steps) * int(increment)
    return caps


def mana_paths(source):
    try:
        raw = source.raw(T.MANA_BOARD)
    except FileNotFoundError:
        return []
    if raw is None:
        return []
    return sorted({
        row[3]
        for boards in derive_server_mana_board(raw).values()
        for slots in boards.values()
        for lines in slots.values()
        for row in lines
        if len(row) > 3 and re.fullmatch(r"[qwas]*", row[3])
    })
