"""Read tags from any supported audio file into one flat dict.

Multi-value fields (genre, mood) keep every value in order; values written as a
single "a; b; c" string are split on ';' only (genre names contain commas).
"""
from __future__ import annotations

import os

AUDIO_EXTS = {".mp3", ".m4a", ".m4b", ".aac", ".wav", ".opus", ".ogg", ".oga", ".flac"}
VIDEO_EXTS = {".m4v", ".mp4", ".mov"}
MEDIA_EXTS = AUDIO_EXTS | VIDEO_EXTS

# ext -> (iTunesDB filetype marker, kind string, playable on the device today)
FORMATS = {
    ".mp3": (b"MP3 ", "MPEG audio file", True),
    ".m4a": (b"M4A ", "AAC audio file", True),
    ".m4b": (b"M4B ", "AAC audio book file", True),
    ".aac": (b"M4A ", "AAC audio file", True),
    ".wav": (b"WAV ", "WAV audio file", True),
    ".opus": (b"WAV ", "Opus audio file", True),    # decoded by the RepriseOS fork
    ".ogg": (b"WAV ", "Ogg Vorbis audio file", True),   # decoded by the RepriseOS fork
    ".oga": (b"WAV ", "Ogg Vorbis audio file", True),
    ".flac": (b"WAV ", "FLAC audio file", True),    # decoded by the RepriseOS fork
    ".m4v": (b"M4V ", "MPEG-4 video file", True),
    ".mp4": (b"MP4 ", "MPEG-4 video file", True),   # audio-only .mp4 is written as AAC
    ".mov": (b"MOV ", "QuickTime movie file", True),
}

# canonical field -> keys per tag container
ID3 = {
    "title": ["TIT2"], "artist": ["TPE1"], "album": ["TALB"], "album_artist": ["TPE2"],
    "genre": ["TCON"], "composer": ["TCOM"], "grouping": ["TIT1", "GRP1"],
    "year": ["TDRC", "TYER", "TDOR"], "track": ["TRCK"], "disc": ["TPOS"],
    "compilation": ["TCMP"], "mood": ["TXXX:MOOD", "TMOO"], "comment": ["COMM"],
    "description": ["TDES"], "sort_artist": ["TSOP"], "sort_album": ["TSOA"], "sort_title": ["TSOT"],
    "sort_album_artist": ["TSO2"], "bpm": ["TBPM"],
}
MP4 = {
    "title": ["©nam"], "artist": ["©ART"], "album": ["©alb"], "album_artist": ["aART"],
    "genre": ["©gen"], "composer": ["©wrt"], "grouping": ["©grp"], "year": ["©day"],
    "track": ["trkn"], "disc": ["disk"], "compilation": ["cpil"],
    "mood": ["----:com.apple.iTunes:MOOD"], "comment": ["©cmt"],
    "description": ["ldes", "desc"], "sort_artist": ["soar"], "sort_album": ["soal"], "sort_title": ["sonm"],
    "sort_album_artist": ["soaa"], "bpm": ["tmpo"],
    "tv_show": ["tvsh"], "season": ["tvsn"], "episode": ["tves"], "episode_id": ["tven"],
    "network": ["tvnn"], "media_kind": ["stik"],
}
VORBIS = {
    "title": ["title"], "artist": ["artist"], "album": ["album"],
    "album_artist": ["albumartist", "album artist", "album_artist"], "genre": ["genre"],
    "composer": ["composer"], "grouping": ["grouping", "contentgroup"],
    "year": ["date", "year", "originaldate"], "track": ["tracknumber"],
    "tracktotal": ["tracktotal", "totaltracks"], "disc": ["discnumber"],
    "disctotal": ["disctotal", "totaldiscs"], "compilation": ["compilation"],
    "mood": ["mood"], "comment": ["comment", "description"],
    "sort_artist": ["artistsort"], "sort_album": ["albumsort"], "sort_title": ["titlesort"],
    "sort_album_artist": ["albumartistsort"], "bpm": ["bpm"],
}


def _values(v) -> list:
    if hasattr(v, "text"):
        v = v.text
    if not isinstance(v, (list, tuple)) or (isinstance(v, tuple) and len(v) == 2
                                            and all(isinstance(x, int) for x in v)):
        v = [v]
    out = []
    for x in v:
        if isinstance(x, (bytes, bytearray)):
            x = bytes(x).decode("utf-8", "replace")
        out.append(x)
    return out


def _split(values: list) -> list[str]:
    out = []
    for v in values:
        for part in str(v).split(";"):
            part = part.strip()
            if part and part not in out:
                out.append(part)
    return out


def _num_pair(v) -> tuple[int, int]:
    if isinstance(v, tuple):
        return int(v[0] or 0), int(v[1] or 0)
    a, _, b = str(v).partition("/")
    try:
        return int(a.strip() or 0), int(b.strip() or 0)
    except ValueError:
        return 0, 0


def _int(v) -> int:
    try:
        return int(str(v).strip()[:4]) if v not in (None, "") else 0
    except ValueError:
        return 0


def read(path: str) -> dict:
    """Return tags + stream info for `path`. Raises on unreadable files."""
    import mutagen

    ext = os.path.splitext(path)[1].lower()
    m = mutagen.File(path)
    if m is None:
        raise ValueError("unrecognised audio file")
    tags = m.tags or {}
    if ext in (".m4a", ".m4b", ".aac") or ext in VIDEO_EXTS:
        table = MP4
    elif ext == ".mp3" or ext == ".wav":
        table = ID3
    else:
        table = VORBIS

    def get(field):
        for key in table.get(field, []):
            if key == "COMM":
                hits = [k for k in tags.keys() if str(k).startswith("COMM") and "iTun" not in str(k)]
                if hits:
                    return _values(tags[hits[0]])
                continue
            if key in tags:
                vals = _values(tags[key])
                if vals:
                    return vals
        return []

    out: dict = {}
    for field in ("title", "album", "album_artist", "composer", "grouping", "comment", "description",
                  "sort_artist", "sort_album", "sort_title", "sort_album_artist"):
        vals = get(field)
        out[field] = str(vals[0]).strip() if vals else ""
    out["artists"] = [str(a).strip() for a in get("artist") if str(a).strip()]
    out["artist"] = " & ".join(out["artists"])
    out["genres"] = _split(get("genre"))
    out["moods"] = _split(get("mood"))
    tv, dv = get("track"), get("disc")
    out["track"], out["tracks"] = _num_pair(tv[0]) if tv else (0, 0)
    out["disc"], out["discs"] = _num_pair(dv[0]) if dv else (0, 0)
    if table is VORBIS:
        out["tracks"] = out["tracks"] or _int((get("tracktotal") or [0])[0])
        out["discs"] = out["discs"] or _int((get("disctotal") or [0])[0])
    yv = get("year")
    out["year"] = _int(yv[0]) if yv else 0
    cv = get("compilation")
    out["compilation"] = bool(cv) and str(cv[0]).strip().lower() in ("1", "true", "yes")
    bv = get("bpm")
    out["bpm"] = _int(bv[0]) if bv else 0

    if table is MP4:
        for field in ("tv_show", "episode_id", "network"):
            vals = get(field)
            out[field] = str(vals[0]).strip() if vals else ""
        for field in ("season", "episode", "media_kind"):
            vals = get(field)
            out[field] = _int(vals[0]) if vals else 0
    if ext in VIDEO_EXTS:
        from .video import probe
        out["video"] = probe(path)

    info = m.info
    out["length_ms"] = int(round((getattr(info, "length", 0) or 0) * 1000))
    out["bitrate"] = int((getattr(info, "bitrate", 0) or 0) // 1000)
    out["samplerate"] = int(getattr(info, "sample_rate", 0) or 0)
    if ext == ".opus":
        out["samplerate"] = 48000  # Opus always decodes at 48 kHz; mutagen reports none
    out["codec"] = str(getattr(info, "codec", "") or "")
    out["channels"] = int(getattr(info, "channels", 0) or 0)
    out["bits"] = int(getattr(info, "bits_per_sample", 0) or 0)
    vbr = False
    if ext == ".mp3":
        from mutagen.mp3 import BitrateMode
        vbr = getattr(info, "bitrate_mode", None) == BitrateMode.VBR
    out["vbr"] = vbr
    return out
