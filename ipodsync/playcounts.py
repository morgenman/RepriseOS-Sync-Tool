"""Read the iPod's 'Play Counts' file (plays, skips and ratings since last sync).

Entries are in the same order as the tracks in the iTunesDB that was on the
device when they were recorded. Layout per libgpod (playcounts_read).
"""
from __future__ import annotations

import struct
from dataclasses import dataclass

from .build import MAC_EPOCH_OFFSET

NO_RATING = 0xFFFFFFFF


@dataclass
class PlayCount:
    plays: int = 0
    last_played: int = 0     # unix seconds, 0 = never
    bookmark_ms: int = 0
    rating: int | None = None  # 0..100, None = unchanged
    skips: int = 0
    last_skipped: int = 0


def _unix(mac: int) -> int:
    return mac - MAC_EPOCH_OFFSET if mac else 0


def parse(data: bytes) -> list[PlayCount]:
    if data[:4] != b"mhdp":
        raise ValueError("not a Play Counts file")
    hlen, elen, count = struct.unpack_from("<III", data, 4)
    if hlen < 0x60 or elen < 0x0C:
        raise ValueError("unexpected Play Counts layout")
    out = []
    for i in range(count):
        o = hlen + i * elen
        e = data[o:o + elen]
        if len(e) < elen:
            raise ValueError("truncated Play Counts file")
        pc = PlayCount()
        pc.plays, mac, pc.bookmark_ms = struct.unpack_from("<III", e, 0)
        pc.last_played = _unix(mac)
        if elen >= 0x10:
            r = struct.unpack_from("<I", e, 12)[0]
            pc.rating = None if r == NO_RATING else r
        if elen >= 0x1C:
            pc.skips, mac = struct.unpack_from("<II", e, 20)
            pc.last_skipped = _unix(mac)
        out.append(pc)
    return out
