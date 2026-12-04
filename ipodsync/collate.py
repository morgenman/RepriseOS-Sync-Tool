"""Apple's text order on the iPod Classic (firmware 2.0.5), reproduced exactly.

The music menus sort, group and binary-search with one comparison (the
firmware's text compare at 0x0803a574): leading characters up to U+0020 are
skipped, then each character gets a primary weight and the sequences of
non-zero weights are compared; when one is a prefix of the other, the one with
fewer weighted characters comes first. Weights for U+0000..U+00FF come from a
table in the firmware (case- and accent-insensitive: A, a and À share one);
every other character weighs its own code point. So Greek, Cyrillic and Latin
Extended letters (U+0100 and up, e.g. Ł, Œ) sort before '0' and 'A', and
kana, kanji, hangul and full-width forms sort after 'z', in code point order.
"""
from __future__ import annotations

import struct
from pathlib import Path

# Primary weights of U+0000..U+00FF: the upper 16 bits of the firmware's
# table at 0x089070c4 (256 entries, collator object at 0x08aed440).
_PRIMARY: tuple[int, ...] | None = None
_TABLE_FILE = Path(__file__).with_name("collate_table.bin")


def _primary_table() -> tuple[int, ...]:
    global _PRIMARY
    if _PRIMARY is None:
        raw = _TABLE_FILE.read_bytes()
        _PRIMARY = tuple(w >> 16 for w in struct.unpack("<256I", raw))
    return _PRIMARY


def weights(text: str) -> tuple[int, ...] | None:
    """The non-zero primary weights the firmware compares, in order; None when
    nothing is left after the leading characters up to U+0020."""
    units = text.encode("utf-16-le")
    codes = struct.unpack(f"<{len(units) // 2}H", units)   # UTF-16 code units
    i = 0
    while i < len(codes) and codes[i] <= 0x20:
        i += 1
    if i == len(codes):
        return None
    table = _primary_table()
    out = []
    for c in codes[i:]:
        w = table[c] if c < 0x100 else c
        if w:
            out.append(w)
    return tuple(out)


def key(text: str) -> tuple:
    """Sort key: keys compare exactly as the firmware compares the strings
    (lexicographic, a prefix first). An empty string (or only spaces and
    control characters) sorts after every other one."""
    w = weights(text or "")
    return (1,) if w is None else (0, w)


def compare(a: str, b: str) -> int:
    ka, kb = key(a), key(b)
    return (ka > kb) - (ka < kb)


# ---------------------------------------------------------------- jump letters
# Letters for the scroll index. Each must cover one contiguous run of the
# order, so letters follow the weights: everything before 'A' (punctuation,
# digits, Latin Extended, Greek, Cyrillic) is '#', A-Z by primary weight,
# kana by gojuon row (hiragana and katakana are separate runs in code point
# order), hangul by initial consonant, other CJK ideographs by their first
# character, and anything else '#'.
_KANA_ROWS = ((0x41, "あ"), (0x4B, "か"), (0x55, "さ"), (0x5F, "た"), (0x6A, "な"),
              (0x6F, "は"), (0x7E, "ま"), (0x83, "や"), (0x89, "ら"), (0x8E, "わ"))
_HANGUL_INITIALS = "ㄱㄱㄴㄷㄷㄹㅁㅂㅂㅅㅅㅇㅈㅈㅊㅋㅌㅍㅎ"     # doubles join their base


def _letters() -> list[tuple[int, str]]:
    table = _primary_table()
    return [(table[ord(c)], c) for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"]


def jump_letter(k: tuple) -> int:
    """UTF-16 code of the scroll letter for a collate.key()."""
    if k[0] or not k[1]:
        return ord("#")
    w = k[1][0]
    letters = _letters()
    if w < letters[0][0]:
        return ord("#")
    if w <= letters[-1][0]:
        return ord([c for lw, c in letters if lw <= w][-1])
    if 0x3041 <= w <= 0x3096 or 0x30A1 <= w <= 0x30F6:
        katakana = w >= 0x30A1
        off = w - (0x60 if katakana else 0) - 0x3000
        row = [ch for start, ch in _KANA_ROWS if start <= off][-1]
        return ord(row) + (0x60 if katakana else 0)
    if 0xAC00 <= w <= 0xD7A3:
        return ord(_HANGUL_INITIALS[(w - 0xAC00) // 588])
    if 0x3400 <= w <= 0x9FFF or 0xF900 <= w <= 0xFAFF:
        return w
    return ord("#")
