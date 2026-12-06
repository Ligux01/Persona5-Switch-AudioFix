"""Edit sound-category parameters in a CRI .acf (global mixer config), in place, on a copy.

A category's parameters are a CRI command stream: big-endian [u16 opcode][u8 size][payload].
Opcode 0x0057 carries a u16 that, in P5R's data, looks like volume in percent: categories
use 24 (bgm) / 30 (se, voice) and BGM tracks use 31-80. Only same-size edits are made,
so every @UTF offset stays valid.
"""
from __future__ import annotations

import struct

from .criformats import parse_utf

VOLUME_OPCODE = 0x0057


def iter_commands(blob: bytes):
    pos = 0
    while pos + 3 <= len(blob):
        op, size = struct.unpack_from(">HB", blob, pos)
        yield pos, op, blob[pos + 3:pos + 3 + size]
        pos += 3 + size


def category_commands(acf: bytes) -> dict:
    """{category name: (command index, command bytes)}"""
    h = parse_utf(acf)[1][0]
    names = {r["Index"]: r["Name"] for r in h["CategoryNameTable"]["rows"]}
    cmds = [r["Command"] for r in h["CommandTable"]["rows"]]
    out = {}
    for i, r in enumerate(h["CategoryTable"]["rows"]):
        ci = r["CommandIndex"]
        out[names.get(i, str(i))] = (ci, cmds[ci] if ci != 0xFFFF else b"")
    return out


def get_category_volume(acf: bytes, category: str) -> int | None:
    _, blob = category_commands(acf)[category]
    for _, op, data in iter_commands(blob):
        if op == VOLUME_OPCODE and len(data) == 2:
            return struct.unpack(">H", data)[0]
    return None


def set_category_volume(acf: bytes, category: str, value: int) -> bytes:
    cats = category_commands(acf)
    ci, blob = cats[category]
    shared = [n for n, (c, _) in cats.items() if c == ci and n != category]
    if shared:
        raise ValueError(f"category '{category}' shares its command with {shared}; editing it would change those too")
    for pos, op, data in iter_commands(blob):
        if op == VOLUME_OPCODE and len(data) == 2:
            break
    else:
        raise ValueError(f"category '{category}' has no 0x0057 parameter")
    if acf.count(blob) != 1:
        raise ValueError("command bytes are not unique in the file; refusing to patch")
    new_blob = blob[:pos + 3] + struct.pack(">H", value) + blob[pos + 5:]
    out = acf.replace(blob, new_blob)
    # verify: only this one command changed, everything else parses identically
    before, after = parse_utf(acf)[1][0], parse_utf(out)[1][0]
    for k in before:
        if k == "CommandTable":
            rb, ra = before[k]["rows"], after[k]["rows"]
            diff = [i for i, (x, y) in enumerate(zip(rb, ra)) if x != y]
            if diff != [ci] or len(rb) != len(ra):
                raise AssertionError(f"unexpected CommandTable change: {diff}")
        elif before[k] != after[k]:
            raise AssertionError(f"table {k} changed unexpectedly")
    if get_category_volume(out, category) != value:
        raise AssertionError("value not written")
    return out
