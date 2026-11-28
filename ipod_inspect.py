#!/usr/bin/env python3
r"""
ipod_inspect.py - READ-ONLY inspector for an iPod Classic (6G/7G) drive.

Never writes to the iPod. Standard library only (Python 3.8+).

  python ipod_inspect.py E:\                      # Windows drive letter
  python ipod_inspect.py /Volumes/IPOD            # macOS
  python ipod_inspect.py E:\ --backup D:\ipod-backup   # also copies iPod_Control off the iPod first

Reports:
  - what lives under iPod_Control (to find where games / their auth data are stored)
  - iTunesDB header info (version, checksum scheme)
  - tracks grouped by media type + file type, with samples of every non-music entry
  - playlist names

Offsets follow libgpod's iTunesDB documentation. Unknown values are printed raw.
"""
import argparse
import os
import shutil
import struct
import sys
import time
from collections import Counter, defaultdict

MEDIA_TYPES = {
    0x00: "audio/video (legacy)",
    0x01: "audio",
    0x02: "movie",
    0x04: "podcast",
    0x06: "video podcast",
    0x08: "audiobook",
    0x20: "music video",
    0x40: "TV show",
}
STRING_MHODS = {1: "title", 2: "location", 3: "album", 4: "artist", 5: "genre",
                6: "filetype", 7: "eq", 8: "comment", 9: "category", 12: "composer",
                13: "grouping", 14: "description", 22: "album_artist", 27: "sort_artist"}


def u16(b, o): return struct.unpack_from("<H", b, o)[0]
def u32(b, o): return struct.unpack_from("<I", b, o)[0]


def human(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


# ---------------------------------------------------------------- filesystem
def survey_control(root):
    ctl = os.path.join(root, "iPod_Control")
    if not os.path.isdir(ctl):
        print(f"!! No iPod_Control folder at {root}")
        return None
    print(f"== iPod_Control survey ({ctl})")
    for entry in sorted(os.listdir(ctl)):
        p = os.path.join(ctl, entry)
        if os.path.isdir(p):
            files, size = 0, 0
            for dp, _, fns in os.walk(p):
                for fn in fns:
                    files += 1
                    try:
                        size += os.path.getsize(os.path.join(dp, fn))
                    except OSError:
                        pass
            print(f"  [dir]  {entry:<20} {files:>6} files  {human(size):>9}")
        else:
            print(f"  [file] {entry:<20} {human(os.path.getsize(p)):>22}")
    # Everything outside Music/F** is small and is where games/auth data would live: list it fully.
    print("\n== Non-music files under iPod_Control (full list)")
    for dp, dns, fns in os.walk(ctl):
        rel = os.path.relpath(dp, ctl)
        if rel.split(os.sep)[0] == "Music":
            continue
        for fn in sorted(fns):
            fp = os.path.join(dp, fn)
            print(f"  {os.path.join(rel, fn):<60} {human(os.path.getsize(fp)):>9}")
    for other in (".rockbox", "Games", "Music"):
        if os.path.exists(os.path.join(root, other)):
            print(f"\n  note: top-level '{other}' exists on the drive")
    return ctl


# ---------------------------------------------------------------- iTunesDB
def read_mhod(b, o):
    total = u32(b, o + 8)
    typ = u32(b, o + 12)
    val = None
    if typ in STRING_MHODS or typ < 32:
        try:
            enc, length = u32(b, o + 24), u32(b, o + 28)
            raw = b[o + 40:o + 40 + length]
            val = raw.decode("utf-8" if enc == 2 else "utf-16-le", errors="replace")
        except struct.error:
            pass
    return typ, val, total


def parse_mhit(b, o):
    hlen, total, nmhod = u32(b, o + 4), u32(b, o + 8), u32(b, o + 12)
    t = {
        "id": u32(b, o + 16),
        "filetype": b[o + 24:o + 28][::-1].decode("latin-1", "replace").strip(),
        "length_ms": u32(b, o + 40),
        "mediatype": u32(b, o + 0xD0) if hlen >= 0xD4 else None,
        "strings": {},
    }
    p = o + hlen
    for _ in range(nmhod):
        typ, val, mtotal = read_mhod(b, p)
        if val is not None:
            t["strings"][STRING_MHODS.get(typ, f"mhod{typ}")] = val
        p += mtotal
    return t, total


def parse_list(b, o, tag):
    """mhlt / mhlp style list: 'tag', header_len, count, then items each with total_len at +8."""
    assert b[o:o + 4] == tag, b[o:o + 4]
    hlen, count = u32(b, o + 4), u32(b, o + 8)
    return o + hlen, count


def inspect_db(ctl):
    path = os.path.join(ctl, "iTunes", "iTunesDB")
    if not os.path.isfile(path):
        print("\n!! No iTunes/iTunesDB found")
        return
    b = open(path, "rb").read()
    print(f"\n== iTunesDB ({human(len(b))}, modified {time.ctime(os.path.getmtime(path))})")
    if b[:4] != b"mhbd":
        print("!! Not an mhbd file - unexpected format, stopping")
        return
    hlen, nchild = u32(b, 4), u32(b, 20)
    print(f"  version 0x{u32(b, 16):x}, {nchild} sections, header {hlen} bytes")
    if hlen >= 0x58 + 20:
        scheme = u16(b, 0x30)
        h58 = b[0x58:0x58 + 20]
        print(f"  hashing scheme field: {scheme}   hash58 present: {any(h58)}")

    o = hlen
    for _ in range(nchild):
        if b[o:o + 4] != b"mhsd":
            print(f"!! expected mhsd at {o}, found {b[o:o+4]!r}")
            return
        shlen, stotal, stype = u32(b, o + 4), u32(b, o + 8), u32(b, o + 12)
        body = o + shlen
        if stype == 1:
            report_tracks(b, body)
        elif stype in (2, 3, 5):
            report_playlists(b, body, stype)
        else:
            print(f"\n  section type {stype}: {human(stotal)} (not decoded)")
        o += stotal


def report_tracks(b, o):
    p, count = parse_list(b, o, b"mhlt")
    groups = Counter()
    samples = defaultdict(list)
    locations = Counter()
    for _ in range(count):
        t, total = parse_mhit(b, p)
        mt = t["mediatype"]
        key = (MEDIA_TYPES.get(mt, f"UNKNOWN 0x{mt:x}") if mt is not None else "n/a", t["filetype"])
        groups[key] += 1
        loc = t["strings"].get("location", "")
        locations[":".join(loc.split(":")[:3])] += 1
        if mt != 0x01 and len(samples[key]) < 15:
            samples[key].append(t)
        p += total
    print(f"\n== Tracks: {count}")
    for (mt, ft), n in groups.most_common():
        print(f"  {n:>6}  media={mt:<22} filetype='{ft}'")
    print("\n  where files live (first path components):")
    for loc, n in locations.most_common(10):
        print(f"  {n:>6}  {loc or '(no location)'}")
    for key, items in samples.items():
        print(f"\n  -- samples for media={key[0]} filetype='{key[1]}'")
        for t in items:
            s = t["strings"]
            print(f"     #{t['id']}: {s.get('title', '?')} | {s.get('artist', '')} | {s.get('location', '')}")


def report_playlists(b, o, stype):
    p, count = parse_list(b, o, b"mhlp")
    names = []
    for _ in range(count):
        hlen, total, nmhod = u32(b, p + 4), u32(b, p + 8), u32(b, p + 12)
        nitems = u32(b, p + 16)
        q = p + hlen
        name = None
        for _ in range(nmhod):
            typ, val, mtotal = read_mhod(b, q)
            if typ == 1:
                name = val
            q += mtotal
        names.append(f"{name or '(unnamed)'} [{nitems}]")
        p += total
    print(f"\n== Playlists (section type {stype}): {count}")
    for n in names:
        print(f"  {n}")


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("ipod_root", help="mount point / drive letter of the iPod")
    ap.add_argument("--backup", metavar="DEST", help="copy iPod_Control here before inspecting (dest must not exist)")
    a = ap.parse_args()

    if a.backup:
        src = os.path.join(a.ipod_root, "iPod_Control")
        dest = os.path.join(a.backup, "iPod_Control")
        print(f"Backing up {src} -> {dest} ...")
        shutil.copytree(src, dest)
        print("Backup done.\n")

    ctl = survey_control(a.ipod_root)
    if ctl:
        inspect_db(ctl)


if __name__ == "__main__":
    sys.exit(main())
