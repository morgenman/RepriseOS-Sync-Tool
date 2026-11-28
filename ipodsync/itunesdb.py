"""Lossless iTunesDB chunk tree.

Every iTunesDB record ("mh??" chunk) starts with:
    +0  tag (4 ASCII bytes)
    +4  header length
    +8  either total length (record + children) or, for list chunks, child count
Parsing keeps every header byte verbatim, so anything we don't understand
(games-related fields, iTunes-written data, unknown section types) survives a
rewrite untouched. Serializing only recomputes lengths and child counts.

Layout reference: libgpod's iTunesDB documentation / itdb_itunesdb.c.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field

# Chunks whose +8 field is a child count; their children follow the header.
LIST_TAGS = {b"mhlt", b"mhlp", b"mhla", b"mhli"}
# Chunks with no chunk children: the bytes after the header are opaque body.
LEAF_TAGS = {b"mhod"}


def u32(b, o):
    return struct.unpack_from("<I", b, o)[0]


@dataclass
class Chunk:
    tag: bytes
    header: bytearray                      # full header, including tag/len fields
    children: list[Chunk] = field(default_factory=list)
    body: bytes = b""                      # leaf payload, or unparsed trailing bytes

    # ------------------------------------------------------------ helpers
    def find(self, tag: bytes) -> list[Chunk]:
        return [c for c in self.children if c.tag == tag]

    def get_u32(self, off: int) -> int:
        return u32(self.header, off)

    def set_u32(self, off: int, val: int) -> None:
        struct.pack_into("<I", self.header, off, val)

    def __repr__(self):
        return f"<{self.tag.decode()} hlen={len(self.header)} children={len(self.children)} body={len(self.body)}>"

    # ------------------------------------------------------------ parse
    @classmethod
    def parse(cls, b: bytes, o: int = 0) -> tuple[Chunk, int]:
        """Parse the chunk at offset o; return (chunk, offset just past it)."""
        tag = bytes(b[o:o + 4])
        hlen = u32(b, o + 4)
        header = bytearray(b[o:o + hlen])
        if tag in LIST_TAGS:
            count = u32(b, o + 8)
            p = o + hlen
            kids = []
            for _ in range(count):
                c, p = cls.parse(b, p)
                kids.append(c)
            return cls(tag, header, kids), p
        total = u32(b, o + 8)
        end = o + total
        if tag in LEAF_TAGS:
            return cls(tag, header, body=bytes(b[o + hlen:end])), end
        kids, p = [], o + hlen
        while p + 12 <= end and b[p:p + 2] == b"mh":
            c, p = cls.parse(b, p)
            kids.append(c)
        return cls(tag, header, kids, body=bytes(b[p:end])), end

    # ------------------------------------------------------------ serialize
    def to_bytes(self) -> bytes:
        kids = b"".join(c.to_bytes() for c in self.children)
        h = self.header
        if self.tag in LIST_TAGS:
            self.set_u32(8, len(self.children))
            return bytes(h) + kids
        self.set_u32(8, len(h) + len(kids) + len(self.body))
        t = self.tag
        if t == b"mhbd":
            self.set_u32(0x14, len(self.children))
        elif t in (b"mhit", b"mhia", b"mhii", b"mhip"):
            self.set_u32(12, len(self.children))
        elif t == b"mhyp":
            self.set_u32(12, len(self.find(b"mhod")))
            self.set_u32(16, len(self.find(b"mhip")))
        return bytes(h) + kids + self.body


class ITunesDB:
    def __init__(self, root: Chunk):
        if root.tag != b"mhbd":
            raise ValueError(f"not an iTunesDB: starts with {root.tag!r}")
        self.root = root

    @classmethod
    def from_bytes(cls, b: bytes) -> ITunesDB:
        root, end = Chunk.parse(b, 0)
        if end != len(b):
            raise ValueError(f"mhbd claims {end} bytes but file has {len(b)}")
        return cls(root)

    @classmethod
    def load(cls, path) -> ITunesDB:
        with open(path, "rb") as f:
            return cls.from_bytes(f.read())

    def to_bytes(self) -> bytes:
        return self.root.to_bytes()

    @property
    def version(self) -> int:
        return self.root.get_u32(0x10)

    def sections(self) -> dict[int, Chunk]:
        """mhsd type -> section chunk."""
        return {s.get_u32(12): s for s in self.root.find(b"mhsd")}
