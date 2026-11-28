"""hash58: the iTunesDB signature checked by iPod Classic and nano 3G/4G firmware.

Port of libgpod's src/itdb_hash58.c (Christophe Fergeau, based on wtbw's
proof of concept; BSD-style license, notice reproduced below).

    Redistribution and use in source and binary forms, with or without
    modification, are permitted provided that the following conditions are met:
      1. Redistributions of source code must retain the above copyright
         notice, this list of conditions and the following disclaimer.
      2. Redistributions in binary form must reproduce the above copyright
         notice, this list of conditions and the following disclaimer in the
         documentation and/or other materials provided with the distribution.
      3. The name of the author may not be used to endorse or promote
         products derived from this software without specific prior written
         permission.
    THIS SOFTWARE IS PROVIDED BY THE AUTHOR ``AS IS'' AND ANY EXPRESS OR IMPLIED
    WARRANTIES ... ARE DISCLAIMED. (full text: libgpod src/itdb_hash58.c)

The signature is an HMAC-SHA1 over the whole file, keyed from the 8-byte
FireWire GUID, with a few mhbd header fields zeroed while hashing.
"""
import hashlib
import math

TABLE1 = bytes.fromhex(
    "637C777BF26B6FC53001672BFED7AB76CA82C97DFA5947F0ADD4A2AF9CA472C0"
    "B7FD9326363FF7CC34A5E5F171D8311504C723C31896059A071280E2EB27B275"
    "09832C1A1B6E5AA0523BD6B329E32F8453D100ED20FCB15B6ACBBE394A4C58CF"
    "D0EFAAFB434D338545F9027F503C9FA851A3408F929D38F5BCB6DA2110FFF3D2"
    "CD0C13EC5F974417C4A77E3D645D197360814FDC222A908846EEB814DE5E0BDB"
    "E0323A0A4906245CC2D3AC629195E479E7C8376D8DD54EA96C56F4EA657AAE08"
    "BA78252E1CA6B4C6E8DD741F4BBD8B8A703EB5664803F60E613557B986C11D9E"
    "E1F8981169D98E949B1E87E9CE5528DF8CA1890DBFE6426841992D0FB054BB16"
)
TABLE2 = bytes.fromhex(
    "52096AD53036A538BF40A39E81F3D7FB7CE339829B2FFF87348E4344C4DEE9CB"
    "547B9432A6C2233DEE4C950B42FAC34E082EA16628D924B2765BA2496D8BD125"
    "72F8F66486689816D4A45CCC5D65B6926C704850FDEDB9DA5E154657A78D9D84"
    "90D8AB008CBCD30AF7E45805B8B34506D02C1E8FCA3F0F02C1AFBD0301138A6B"
    "3A9111414F67DCEA97F2CFCEF0B4E67396AC7422E7AD3585E2F937E81C75DF6E"
    "47F11A711D29C5896FB7620EAA18BE1BFC563E4BC6D279209ADBC0FE78CD5AF4"
    "1FDDA8338807C731B11210592780EC5F60517FA919B54A0D2DE57A9F93C99CEF"
    "A0E03B4DAE2AF5B0C8EBBB3C83539961172B047EBA77D626E169146355210C7D"
)
FIXED = bytes([0x67, 0x23, 0xFE, 0x30, 0x45, 0x33, 0xF8, 0x90, 0x99,
               0x21, 0x07, 0xC1, 0xD0, 0x12, 0xB2, 0xA1, 0x07, 0x81])

assert len(TABLE1) == 256 and len(TABLE2) == 256

# mhbd header fields involved in signing
DB_ID = slice(0x18, 0x20)        # zeroed while hashing, then restored
HASH_SCHEME = slice(0x30, 0x32)  # set to 1 (hash58)
UNK_0X32 = slice(0x32, 0x46)     # zeroed while hashing, then restored
HASH58 = slice(0x58, 0x6C)       # the signature itself


def _lcm(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 1
    return a * b // math.gcd(a, b)


def parse_guid(guid: str) -> bytes:
    """'000A27001234ABCD' (USB serial / SysInfo FirewireGuid) -> 8 bytes."""
    g = guid.strip().lower().removeprefix("0x")
    raw = bytes.fromhex(g)
    if len(raw) != 8:
        raise ValueError(f"FireWire GUID must be 8 bytes, got {len(raw)}: {guid!r}")
    return raw


def _key(fwid: bytes) -> bytes:
    y = bytearray(16)
    for i in range(4):
        l = _lcm(fwid[i * 2], fwid[i * 2 + 1])
        hi, lo = (l >> 8) & 0xFF, l & 0xFF
        y[i * 4:i * 4 + 4] = (TABLE1[hi], TABLE2[hi], TABLE1[lo], TABLE2[lo])
    return hashlib.sha1(FIXED + bytes(y)).digest().ljust(64, b"\0")


def compute(db: bytes, fwid: bytes) -> bytes:
    """Signature for `db`, which must already have the signing fields prepared."""
    key = _key(fwid)
    inner = hashlib.sha1(bytes(k ^ 0x36 for k in key) + db).digest()
    return hashlib.sha1(bytes(k ^ 0x5C for k in key) + inner).digest()


def sign(db: bytes, fwid: bytes) -> bytes:
    """Return a copy of a serialized iTunesDB with a fresh hash58 signature."""
    if db[:4] != b"mhbd" or len(db) < 0x6C:
        raise ValueError("not an iTunesDB (mhbd) or too short to sign")
    b = bytearray(db)
    db_id, unk = bytes(b[DB_ID]), bytes(b[UNK_0X32])
    b[DB_ID] = bytes(8)
    b[UNK_0X32] = bytes(20)
    b[HASH58] = bytes(20)
    b[HASH_SCHEME] = (1).to_bytes(2, "little")
    b[HASH58] = compute(bytes(b), fwid)
    b[DB_ID] = db_id
    b[UNK_0X32] = unk
    return bytes(b)


def verify(db: bytes, fwid: bytes) -> bool:
    return sign(db, fwid)[HASH58] == db[HASH58]
