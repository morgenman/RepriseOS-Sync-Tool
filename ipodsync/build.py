"""Build iTunesDB records (tracks, albums, master-playlist entries).

Field layouts follow libgpod's writer (itdb_itunesdb.c: mk_mhit, mk_mhod,
mk_mhia, mk_mhip, mhod 52/53). Everything we don't set stays zero, as libgpod
writes it.
"""
from __future__ import annotations

import hashlib
import os
import random
import struct
import unicodedata
from dataclasses import dataclass, field

from . import collate
from .itunesdb import Chunk, ITunesDB

MAC_EPOCH_OFFSET = 2082844800  # seconds from 1904-01-01 to 1970-01-01

# mhod string types
TITLE, LOCATION, ALBUM, ARTIST, GENRE, FILETYPE, COMMENT = 1, 2, 3, 4, 5, 6, 8
COMPOSER, GROUPING, DESCRIPTION, ALBUM_ARTIST = 12, 13, 14, 22
TV_SHOW, TV_EPISODE, TV_NETWORK = 19, 20, 21
ALBUM_ALBUM, ALBUM_ARTIST_MHIA = 200, 201
PLAYLIST_POS = 100
LIB_INDEX, LIB_JUMPTABLE = 52, 53


@dataclass
class Track:
    location: str               # path relative to the iPod root, '/'-separated
    title: str
    artist: str = ""
    album: str = ""
    album_artist: str = ""
    genre: str = ""
    composer: str = ""
    grouping: str = ""
    track_nr: int = 0
    tracks: int = 0
    disc_nr: int = 0
    discs: int = 0
    year: int = 0
    length_ms: int = 0
    bitrate: int = 0            # kbps
    samplerate: int = 0
    size: int = 0
    mtime: int = 0              # unix seconds
    filetype: bytes = b"MP3 "   # 4-char marker
    kind: str = "MPEG audio file"
    vbr: bool = False
    compilation: bool = False
    rating: int = 0             # 0..100 (stars * 20)
    playcount: int = 0
    skipcount: int = 0
    last_played: int = 0        # unix seconds
    last_skipped: int = 0
    added: int = 0              # unix seconds
    bpm: int = 0
    art_id: int = 0             # ArtworkDB image id (0 = no artwork)
    art_size: int = 0           # size of the original image, bytes
    art_dbid: int = 0           # dbid the ArtworkDB image record names (its album's first track)
    podcast: bool = False       # podcast episode: own menu, resumes, not shuffled
    bookmark_ms: int = 0        # resume position (podcasts)
    released: int = 0           # unix seconds (podcast episode date)
    description: str = ""
    genius_id: int = 0          # Extras.itdb Genius key (0 = no Genius for this track)
    stream_rate: int = 0        # decoded by the firmware: the 16-bit PCM it serves ...
    stream_channels: int = 0    # ... (0 = played natively)
    mediatype: int = 0          # iTunesDB media type for videos (0 = audio / podcast)
    tv_show: str = ""
    tv_episode: str = ""        # episode ID, e.g. "S01E02"
    tv_network: str = ""
    season: int = 0
    episode: int = 0
    # assigned at build time
    id: int = 0
    dbid: int = 0
    album_id: int = 0

    @property
    def ipod_path(self) -> str:
        """iTunesDB location string: ':Music:Artist:Album:file.mp3'."""
        return ":" + self.location.strip("/").replace("/", ":")


# ---------------------------------------------------------------- reading files
def track_from_tags(location: str, t: dict, size: int, mtime: int, ext: str | None = None) -> Track:
    """Build a Track from `tags.read()` output; `location` is relative to the root.

    `ext` is the real file's extension when `location` uses an 8.3 alias (.FLA)."""
    from .tags import FORMATS

    ext = ext or os.path.splitext(location)[1].lower()
    marker, kind, _ = FORMATS[ext]
    if ext in (".m4a", ".m4b") and t.get("codec", "").startswith("alac"):
        kind = "Apple Lossless audio file"
    stream_rate, stream_channels = decoded_stream(ext, t)
    genres = t.get("genres") or []
    return Track(
        location=location,
        title=t.get("title") or os.path.splitext(os.path.basename(location))[0],
        artist=t.get("artist", ""), album=t.get("album", ""),
        album_artist=t.get("album_artist", ""), genre=genres[0] if genres else "",
        composer=t.get("composer", ""), grouping=t.get("grouping", ""),
        track_nr=t.get("track", 0), tracks=t.get("tracks", 0),
        disc_nr=t.get("disc", 0), discs=t.get("discs", 0), year=t.get("year", 0),
        length_ms=t.get("length_ms", 0), bitrate=t.get("bitrate", 0),
        samplerate=t.get("samplerate", 0), size=size, mtime=mtime,
        filetype=marker, kind=kind, vbr=t.get("vbr", False),
        compilation=t.get("compilation", False), bpm=t.get("bpm", 0),
        stream_rate=stream_rate, stream_channels=stream_channels,
    )


def decoded_stream(ext: str, t: dict) -> tuple[int, int]:
    """(rate, channels) of the 16-bit PCM the firmware's decoders serve for this
    file as a virtual WAV, or (0, 0) if Apple's own decoders play it. Mirrors
    payload/codecs: Opus is 48 kHz; FLAC, Vorbis and WAV halve the rate until it
    is at most 48 kHz and keep at most two channels."""
    rate, channels, bits = t.get("samplerate", 0), t.get("channels", 0) or 2, t.get("bits", 0)
    if ext == ".wav" and not (bits > 16 or rate > 48000 or channels > 2):
        return 0, 0
    if ext not in (".opus", ".ogg", ".oga", ".flac", ".wav"):
        return 0, 0
    if ext == ".opus":
        rate = 48000
    while rate > 48000:
        rate //= 2
    return rate or 44100, min(channels, 2)


def track_from_file(root: str, relpath: str) -> Track:
    from .tags import read

    full = os.path.join(root, relpath)
    st = os.stat(full)
    return track_from_tags(relpath.replace(os.sep, "/"), read(full), st.st_size, int(st.st_mtime))


# ---------------------------------------------------------------- records
def _mac(t: int) -> int:
    return (t + MAC_EPOCH_OFFSET) & 0xFFFFFFFF if t else 0


def string_mhod(typ: int, s: str) -> Chunk:
    data = s.encode("utf-16-le")
    hdr = bytearray(24)
    hdr[0:4] = b"mhod"
    struct.pack_into("<III", hdr, 4, 24, 24 + 16 + len(data), typ)
    body = struct.pack("<IIII", 1, len(data), 1, 0) + data
    return Chunk(b"mhod", hdr, body=body)


def mhit(t: Track, id_0x24: bytes) -> Chunk:
    h = bytearray(0x248)
    h[0:4] = b"mhit"
    P = lambda fmt, off, *v: struct.pack_into("<" + fmt, h, off, *v)
    P("I", 4, 0x248)
    P("I", 0x10, t.id)
    P("I", 0x14, 1)                                  # visible
    h[0x18:0x1C] = t.filetype[::-1]                  # 'MP3 ' as LE u32
    h[0x1C] = 1 if t.vbr else 0                      # type1
    h[0x1D] = 1 if t.filetype == b"MP3 " else 0      # type2
    h[0x1E] = 1 if t.compilation else 0
    h[0x1F] = max(0, min(100, t.rating))
    # Apple's player sizes its read-ahead from these, so a decoded file must
    # describe the PCM it actually receives: with the source's bitrate (e.g.
    # 142 kbps Opus for 1536 kbps of PCM) it refilled too late and skipped.
    size, bitrate, rate = t.size, t.bitrate, t.samplerate
    if t.stream_rate:
        rate = t.stream_rate
        bitrate = rate * t.stream_channels * 16 // 1000
        size = 44 + t.length_ms * rate // 1000 * t.stream_channels * 2
    P("IIII", 0x20, _mac(t.mtime), size, t.length_ms, t.track_nr)
    P("IIII", 0x30, t.tracks, t.year, bitrate, (rate << 16) & 0xFFFFFFFF)
    P("II", 0x50, t.playcount, t.playcount)
    P("I", 0x58, _mac(t.last_played))
    P("I", 0x5C, t.disc_nr)
    P("I", 0x60, t.discs)
    P("I", 0x68, _mac(t.added or t.mtime))           # date added
    P("I", 0x6C, t.bookmark_ms)                      # resume position
    P("Q", 0x70, t.dbid)
    # 0x78 'checked': libgpod stores 0 = checkmark on, so leave it zero
    P("H", 0x7A, t.bpm & 0xFFFF)
    P("H", 0x7C, 1 if t.art_id else 0)              # artwork count
    P("I", 0x80, t.art_size if t.art_id else 0)     # original artwork size
    h[0xA4] = 1 if t.art_id else 2                   # has artwork: 1 yes, 2 no
    P("f", 0x88, float(rate))
    P("I", 0x8C, _mac(t.released))                   # release date
    P("II", 0x9C, t.skipcount, _mac(t.last_skipped))
    P("Q", 0xA8, t.dbid)                             # dbid2
    if t.podcast:
        h[0xA5] = 1                                  # skip when shuffling
        h[0xA6] = 1                                  # remember playback position
        h[0xA7] = 1                                  # podcast: Now Playing shows the show
        h[0xB2] = 1 if t.playcount else 2            # 2 = unplayed (blue dot)
    if t.mediatype:                                  # a video
        h[0x1C] = h[0x1D] = 0                        # type1/type2 are for audio
        h[0xB1] = 1                                  # movie flag
        if t.mediatype & 0x42:                       # movies and TV: resume, no shuffle
            h[0xA5] = h[0xA6] = 1
        P("II", 0xD4, t.season, t.episode)
    mediatype = t.mediatype or 1
    if t.podcast:
        mediatype = 6 if t.mediatype else 4          # video podcast / podcast
    P("I", 0xD0, mediatype)
    P("I", 0x120, t.album_id)
    h[0x124:0x12C] = id_0x24
    P("I", 0x12C, size)
    P("Q", 0x134, 0x808080808080)
    P("I", 0x160, t.art_id)                          # mhii link into the ArtworkDB
    P("Q", 0x1E4, t.genius_id)                       # Genius ID (firmware record +0x118)
    P("I", 0x168, 1)
    kids = [string_mhod(TITLE, t.title), string_mhod(LOCATION, t.ipod_path),
            string_mhod(FILETYPE, t.kind)]
    for typ, val in ((ARTIST, t.artist), (ALBUM, t.album), (GENRE, t.genre),
                     (COMPOSER, t.composer), (GROUPING, t.grouping),
                     (ALBUM_ARTIST, t.album_artist), (DESCRIPTION, t.description),
                     (TV_SHOW, t.tv_show), (TV_EPISODE, t.tv_episode), (TV_NETWORK, t.tv_network)):
        if val:
            kids.append(string_mhod(typ, val))
    return Chunk(b"mhit", h, kids)


def mhia(album_id: int, album: str, artist: str, sql_id: int) -> Chunk:
    h = bytearray(88)
    h[0:4] = b"mhia"
    struct.pack_into("<I", h, 4, 88)
    struct.pack_into("<IQI", h, 0x10, album_id, sql_id, 2)
    kids = []
    if album:
        kids.append(string_mhod(ALBUM_ALBUM, album))
    if artist:
        kids.append(string_mhod(ALBUM_ARTIST_MHIA, artist))
    return Chunk(b"mhia", h, kids)


def mhip(track_id: int, pos: int, item_id: int = 0, group_ref: int = 0) -> Chunk:
    h = bytearray(76)
    h[0:4] = b"mhip"
    struct.pack_into("<I", h, 4, 76)
    struct.pack_into("<II", h, 0x14, item_id, track_id)
    struct.pack_into("<I", h, 0x20, group_ref)        # podcast show header it belongs to
    pos_hdr = bytearray(24)
    pos_hdr[0:4] = b"mhod"
    struct.pack_into("<III", pos_hdr, 4, 24, 44, PLAYLIST_POS)
    pos_mhod = Chunk(b"mhod", pos_hdr, body=struct.pack("<I", pos) + bytes(16))
    return Chunk(b"mhip", h, [pos_mhod])


# ---------------------------------------------------------------- sort indexes
def _key(s: str) -> str:
    return unicodedata.normalize("NFKC", s or "").casefold()


def _jump_letter(s: str) -> int:
    for ch in s or "":
        if ch.isalnum():
            if ch.isdigit():
                return ord("0")
            u = ch.upper()
            return ord(u) if ord(u) <= 0xFFFF else ord("0")
    return ord("0")


def _album_key(t):
    return (_key(t.album), t.disc_nr, t.track_nr, _key(t.title))


# libgpod's mhod52 sort types; unknown types fall back to artist order.
SORTS = {
    0x03: (lambda t: _key(t.title), lambda t: t.title),
    0x04: (_album_key, lambda t: t.album),
    0x05: (lambda t: (_key(t.artist),) + _album_key(t), lambda t: t.artist),
    0x07: (lambda t: (_key(t.genre), _key(t.artist)) + _album_key(t), lambda t: t.genre),
    0x12: (lambda t: (_key(t.composer),) + _album_key(t), lambda t: t.composer),
}


def _index_mhods(sort_type: int, tracks: list[Track], with_jump: bool) -> list[Chunk]:
    keyf, letterf = SORTS.get(sort_type, SORTS[0x05])
    order = sorted(range(len(tracks)), key=lambda i: keyf(tracks[i]))
    h = bytearray(24)
    h[0:4] = b"mhod"
    struct.pack_into("<III", h, 4, 24, 72 + 4 * len(order), LIB_INDEX)
    body = struct.pack("<II", sort_type, len(order)) + bytes(40)
    body += b"".join(struct.pack("<I", i) for i in order)
    out = [Chunk(b"mhod", h, body=body)]
    if with_jump:
        entries = []
        for pos, i in enumerate(order):
            letter = _jump_letter(letterf(tracks[i]))
            if entries and entries[-1][0] == letter:
                entries[-1][2] += 1
            else:
                entries.append([letter, pos, 1])
        h53 = bytearray(24)
        h53[0:4] = b"mhod"
        struct.pack_into("<III", h53, 4, 24, 40 + 12 * len(entries), LIB_JUMPTABLE)
        b53 = struct.pack("<II", sort_type, len(entries)) + bytes(8)
        b53 += b"".join(struct.pack("<HHII", l, 0, s, c) for l, s, c in entries)
        out.append(Chunk(b"mhod", h53, body=b53))
    return out


# The firmware binary-searches these indexes with its own text comparison, so
# an index sorted any other way hides whole runs of artists and albums. Without
# them it sorts the library itself on first use (MediaList_BuildOrderIndex).
WRITE_SORT_INDEXES = False

# Jump tables (mhod 53) are separate: the importer files each under its order
# (0x0808a2fc) without an index, as (letter, first position) pairs, and the
# scroll letter comes from them. Without one the firmware makes only Latin
# letters. Positions count tracks in the firmware's own order, which is by the
# primary field first (fields from MediaList_GetOrderSortFields), so sorting
# by that field with collate.key gives the same group starts.
WRITE_JUMP_TABLES = True
JUMP_FIELDS = {
    0x03: lambda t: t.title,      # order 5, Songs
    0x04: lambda t: t.album,      # order 6, Albums
    0x05: lambda t: t.artist,     # order 7, Artists (artist first: RepriseOS album_order.c)
    0x07: lambda t: t.genre,      # order 9, Genres
    0x12: lambda t: t.composer,   # order 24, Composers
}


def _jump_mhod(sort_type: int, tracks: list[Track]) -> Chunk:
    field = JUMP_FIELDS[sort_type]
    keys = sorted(collate.key(field(t)) for t in tracks)
    entries: list[list[int]] = []
    for pos, k in enumerate(keys):
        letter = collate.jump_letter(k)
        if entries and entries[-1][0] == letter:
            entries[-1][2] += 1
        else:
            entries.append([letter, pos, 1])
    h = bytearray(24)
    h[0:4] = b"mhod"
    struct.pack_into("<III", h, 4, 24, 24 + 16 + 12 * len(entries), LIB_JUMPTABLE)
    body = struct.pack("<II", sort_type, len(entries)) + bytes(8)
    body += b"".join(struct.pack("<HHII", l, 0, s, c) for l, s, c in entries)
    return Chunk(b"mhod", h, body=body)


def _rebuild_master(pl: Chunk, tracks: list[Track]) -> None:
    """Refill a master playlist (mhyp) with every track (and, if enabled, fresh
    52/53 indexes), keeping its other mhods (name, view settings)."""
    kept, sort_types, has_jump = [], [], set()
    for c in pl.children:
        if c.tag != b"mhod":
            continue
        typ = c.get_u32(12)
        st = struct.unpack_from("<I", c.body, 0)[0] if typ in (LIB_INDEX, LIB_JUMPTABLE) else None
        if typ == LIB_INDEX:
            sort_types.append(st)
        elif typ == LIB_JUMPTABLE:
            has_jump.add(st)
        else:
            kept.append(c)
    if WRITE_SORT_INDEXES:
        idx = [m for st in sort_types for m in _index_mhods(st, tracks, st in has_jump)]
    elif WRITE_JUMP_TABLES:
        idx = [_jump_mhod(st, tracks) for st in JUMP_FIELDS]
    else:
        idx = []
    items = [mhip(t.id, pos) for pos, t in enumerate(tracks)]
    pl.children = kept + idx + items


# ---------------------------------------------------------------- whole DB
@dataclass
class BuildResult:
    db: ITunesDB
    tracks: list[Track] = field(default_factory=list)


def apply_tracks(db: ITunesDB, tracks: list[Track], seed: int | None = None,
                 playlists: list[tuple[str, list[int]]] | None = None,
                 genius_mixes: list[tuple[str, list[int]]] | None = None) -> ITunesDB:
    """Replace the library in `db` with `tracks`; every other record is kept.

    `playlists` (name, track ids), when given, replaces every non-master playlist.
    `genius_mixes` (name, seed track ids), when given, replaces the Genius Mixes."""
    rnd = random.Random(seed)
    id_0x24 = bytes(db.root.header[0x24:0x2C])
    albums: dict[tuple[str, str], int] = {}
    next_id = max([t.id for t in tracks] + [999]) + 1
    for t in tracks:
        if not t.id:
            t.id, next_id = next_id, next_id + 1
        t.dbid = t.dbid or rnd.getrandbits(64)
    # The firmware finds tracks by binary search on their ID (resolving playlist
    # entries, building every browse list), so records must be in ascending ID
    # order; any track out of order is silently left out of the library.
    tracks = sorted(tracks, key=lambda t: t.id)
    if any(a.id == b.id for a, b in zip(tracks, tracks[1:])):
        raise ValueError("duplicate track IDs")
    for t in tracks:
        key = (t.album, t.album_artist or t.artist)
        t.album_id = albums.setdefault(key, len(albums) + 1)

    secs = db.sections()
    secs[1].children[0].children = [mhit(t, id_0x24) for t in tracks]
    if 4 in secs:
        secs[4].children[0].children = [
            mhia(aid, alb, art, rnd.getrandbits(64)) for (alb, art), aid in albums.items()
        ]
    for st in (2, 3):
        if st in secs:
            lst = secs[st].children[0]
            master = next(pl for pl in lst.children if pl.header[0x14] == 1)
            _rebuild_master(master, tracks)
            podcasts = _podcasts(master, tracks, grouped=st == 3)
            if genius_mixes is not None:
                by_id = {t.id: t for t in tracks}
                mixes = [_genius_mix(master, name, ids, by_id) for name, ids in genius_mixes]
            else:
                mixes = [pl for pl in lst.children if pl.header[0x52] == GENIUS_MIX_KIND]
            if playlists is not None:  # the playlists given replace all others
                lst.children = [master] + [_playlist(master, name, ids)
                                           for name, ids in playlists] + mixes + podcasts
            else:  # keep user playlists, minus tracks that no longer exist
                ids = {t.id for t in tracks}
                lst.children = [pl for pl in lst.children if not _is_podcasts(pl)
                                and pl.header[0x52] != GENIUS_MIX_KIND] + mixes + podcasts
                for pl in lst.children:
                    if pl is not master:
                        pl.children = [c for c in pl.children
                                       if c.tag != b"mhip" or c.get_u32(24) in ids
                                       or c.get_u32(16)]  # podcast group headers
    return db


def _playlist(master: Chunk, name: str, track_ids: list[int]) -> Chunk:
    """A plain (non-smart) playlist, shaped like the master playlist."""
    h = bytearray(master.header)
    h[0x14] = 0                                      # not the master playlist
    pid = int.from_bytes(hashlib.sha1(name.encode()).digest()[:8], "little")
    struct.pack_into("<Q", h, 0x1C, pid)             # stable id per name
    view = [c for c in master.children if c.tag == b"mhod" and c.get_u32(12) == PLAYLIST_POS]
    return Chunk(b"mhyp", h, [string_mhod(TITLE, name)] + view
                 + [mhip(i, n) for n, i in enumerate(track_ids)])


PODCASTS_NAME = "Podcasts"


def _is_podcasts(pl: Chunk) -> bool:
    return struct.unpack_from("<H", pl.header, 0x2A)[0] == 1


def _podcasts(master: Chunk, tracks: list[Track], grouped: bool) -> list[Chunk]:
    """The Podcasts playlist (mhyp podcast flag 1), as iTunes writes it.

    In the playlist section (mhsd 2) it is a flat list of episodes; in the
    podcast section (mhsd 3), which the Podcasts menu reads, each show gets a
    header entry (flag 0x100 and the show name) and its episodes point at it,
    newest first. Shows are the episodes' album (the folder name)."""
    episodes = [t for t in tracks if t.podcast]
    if not episodes:
        return []
    shows: dict[str, list[Track]] = {}
    for t in sorted(episodes, key=lambda t: (_key(t.album), -(t.released or t.mtime), t.id)):
        shows.setdefault(t.album, []).append(t)
    pl = _playlist(master, PODCASTS_NAME, [])
    struct.pack_into("<H", pl.header, 0x2A, 1)       # podcast flag
    view = [c for c in pl.children if c.tag != b"mhip"]
    items, pos, next_id = [], 0, max(t.id for t in tracks) + 1
    for show, eps in shows.items():
        group = 0
        if grouped:
            group, next_id = next_id, next_id + 1
            head = bytearray(76)
            head[0:4] = b"mhip"
            struct.pack_into("<I", head, 4, 76)
            struct.pack_into("<HHI", head, 0x10, 0x100, 0, group)
            items.append(Chunk(b"mhip", head, [string_mhod(TITLE, show)]))
        for t in eps:
            item = 0
            if grouped:
                item, next_id = next_id, next_id + 1
            items.append(mhip(t.id, pos, item, group))
            pos += 1
    pl.children = view + items
    return [pl]


GENIUS_MIX_KIND = 32   # mhyp distinguished kind (u16 at 0x50 and 0x52) of a Genius Mix


def genius_mix_id(name: str) -> int:
    """Stable persistent id of a Genius Mix; the ArtworkDB cover is keyed by it."""
    return int.from_bytes(hashlib.sha1(b"genius mix:" + name.encode()).digest()[:8], "little")


def _genius_mix(master: Chunk, name: str, seed_ids: list[int],
                by_id: dict[int, Track] | None = None) -> Chunk:
    """A Genius Mix: the firmware lists kind-32 playlists under Genius Mixes and
    builds each mix from the Genius data of its member (seed) tracks. Its cover
    is the ArtworkDB image whose song dbid is the mix's persistent id
    (artwork.build(playlists=...))."""
    pl = _playlist(master, name, seed_ids)
    struct.pack_into("<Q", pl.header, 0x1C, genius_mix_id(name))
    struct.pack_into("<HH", pl.header, 0x50, GENIUS_MIX_KIND, GENIUS_MIX_KIND)
    return pl
