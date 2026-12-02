"""Videos: what an MP4/QuickTime file holds, whether an iPod Classic plays it,
and which Videos menu it belongs in.

The Classic (firmware 2.0.5) plays, per Apple's specification:
  - H.264 up to 640x480, 30 fps, Baseline Profile up to Level 3.0,
  - MPEG-4 Part 2 up to 640x480, 30 fps, Simple Profile,
both with AAC-LC audio, at up to about 2.5 Mbps, in .m4v, .mp4 or .mov.
The probe reads only box headers and the video sample description, so it
seeks past the media data instead of reading it.
"""
from __future__ import annotations

import os
import re
import struct

MAX_WIDTH, MAX_HEIGHT = 640, 480
MAX_H264_LEVEL = 30            # level 3.0
MAX_KBPS = 2500                # above this playback may stutter; reported, not refused
BASELINE = 66

# iTunesDB media types (libgpod ITDB_MEDIATYPE_*)
MOVIE, PODCAST, MUSIC_VIDEO, TV_SHOW = 0x02, 0x04, 0x20, 0x40
VIDEO_PODCAST = PODCAST | MOVIE

# MP4 'stik' media kinds (iTunes)
STIK = {6: MUSIC_VIDEO, 9: MOVIE, 10: TV_SHOW}
FOLDERS = {"movies": MOVIE, "music videos": MUSIC_VIDEO, "tv shows": TV_SHOW, "tv": TV_SHOW}

_CONTAINERS = {b"moov", b"trak", b"mdia", b"minf", b"stbl"}
_EPISODE = re.compile(r"(?i)\bS(\d{1,2})\s*E(\d{1,3})\b|\b(\d{1,2})x(\d{2,3})\b")
_SEASON_DIR = re.compile(r"(?i)^season\s*(\d+)$")


def _boxes(f, start: int, end: int):
    """(type, payload offset, payload end) for each box in [start, end)."""
    pos = start
    while pos + 8 <= end:
        f.seek(pos)
        head = f.read(16)
        if len(head) < 8:
            return
        size, kind = struct.unpack(">I4s", head[:8])
        hdr = 8
        if size == 1 and len(head) == 16:
            size, hdr = struct.unpack(">Q", head[8:16])[0], 16
        elif size == 0:
            size = end - pos
        if size < hdr:
            return
        yield kind, pos + hdr, min(pos + size, end)
        pos += size


def probe(path: str) -> dict:
    """Video codec, H.264 profile/level and frame size of the first video track.
    Empty dict when the file has no video track (an audio-only .mp4)."""
    with open(path, "rb") as f:
        return _walk(f, 0, os.fstat(f.fileno()).st_size, None, b"") or {}


def _walk(f, start: int, stop: int, handler, parent: bytes):
    """Depth-first through the container boxes. The track's handler is the
    'hdlr' in 'mdia', which comes before its 'minf'; QuickTime files also have
    a data-handler 'hdlr' inside 'minf', which is not the track type."""
    for k, x, y in _boxes(f, start, stop):
        if k == b"hdlr" and parent == b"mdia":
            f.seek(x + 8)
            handler = f.read(4)
        elif k == b"stsd" and handler == b"vide":
            info = _sample_entry(f, x, y)
            if info:
                return info
        elif k in _CONTAINERS:
            info = _walk(f, x, y, None if k == b"trak" else handler, k)
            if info:
                return info
    return None


def _sample_entry(f, a: int, b: int) -> dict | None:
    f.seek(a + 8)                                   # version/flags, entry count
    head = f.read(8 + 78)
    if len(head) < 86:
        return None
    size, codec = struct.unpack(">I4s", head[:8])
    width, height = struct.unpack(">HH", head[8 + 24:8 + 28])
    info = {"codec": codec.decode("latin1"), "width": width, "height": height,
            "profile": 0, "level": 0}
    if codec in (b"avc1", b"avc3"):
        for k, x, y in _boxes(f, a + 8 + 86, min(b, a + 8 + size)):
            if k == b"avcC":
                f.seek(x)
                c = f.read(4)
                if len(c) == 4:
                    info["profile"], info["level"] = c[1], c[3]
    return info


def problem(info: dict, kbps: int) -> str | None:
    """Why the Classic cannot play this video, or None if it can."""
    codec = info.get("codec", "")
    w, h = info.get("width", 0), info.get("height", 0)
    if codec not in ("avc1", "avc3", "mp4v"):
        return f"{codec or 'unknown'} video (needs H.264 or MPEG-4)"
    if w > MAX_WIDTH or h > MAX_HEIGHT:
        return f"{w}x{h} (at most {MAX_WIDTH}x{MAX_HEIGHT})"
    if codec.startswith("avc"):
        if info.get("profile") not in (0, BASELINE):
            names = {77: "Main", 88: "Extended", 100: "High"}
            p = info["profile"]
            return f"H.264 {names.get(p, p)} profile (needs Baseline)"
        if info.get("level", 0) > MAX_H264_LEVEL:
            return f"H.264 level {info['level'] / 10:.1f} (at most 3.0)"
    return None


def media_type(rel: str, tags: dict) -> int:
    """Movie, TV show or music video: the file's iTunes media kind if it has
    one, else its folder under Videos/ (Movies, TV Shows, Music Videos). Any
    other video is a music video."""
    stik = tags.get("media_kind", 0)
    if stik in STIK:
        return STIK[stik]
    if tags.get("tv_show"):
        return TV_SHOW
    parts = rel.split("/")
    if len(parts) > 2 and parts[1].casefold() in FOLDERS:
        return FOLDERS[parts[1].casefold()]
    return MUSIC_VIDEO


def tv_fields(rel: str, tags: dict) -> tuple[str, int, int]:
    """(show, season, episode): the file's TV tags, else Videos/TV Shows/<Show>/
    [Season N/] and an S01E02 or 1x02 in the file name."""
    parts = rel.split("/")
    show, season, episode = tags.get("tv_show", ""), tags.get("season", 0), tags.get("episode", 0)
    folders = parts[2:-1] if len(parts) > 3 and parts[1].casefold() in ("tv shows", "tv") else []
    if not show and folders:
        show = folders[0]
    if not season:
        for d in folders[1:]:
            m = _SEASON_DIR.match(d.strip())
            if m:
                season = int(m[1])
    m = _EPISODE.search(os.path.splitext(parts[-1])[0])
    if m:
        season = season or int(m[1] or m[3])
        episode = episode or int(m[2] or m[4])
    return show, season, episode
