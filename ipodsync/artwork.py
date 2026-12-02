"""Album art for the iPod Classic: iPod_Control/Artwork/ArtworkDB + F<fmt>_<n>.ithmb.

One image per album folder: the folder's cover image if there is one, else the
art embedded in the folder's first audio file. Identical images are stored once
(the Classic supports "sparse" artwork: many tracks may link to one image).

Rendering is incremental. Each distinct source image (by SHA-1) is rendered once
into the four Classic thumbnail formats and appended to the .ithmb files; the
cache remembers where. The ArtworkDB itself is rewritten on every sync.

Layout reference: libgpod db-artwork-writer.c, ithumb-writer.c, itdb_device.c.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import sqlite3
import struct
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass

ARTWORK = "iPod_Control/Artwork"
# iPod Classic cover-art formats, RGB565 LE: format -> (width, height, row pixels).
# What iTunes writes for music on a Classic: 1061 (lists; 55x55 drawn in 56-pixel
# rows, 6160 bytes), 1055 (Now Playing, 128) and 1060 (Cover Flow, 320). 1068 is
# the video-poster slot (media type 2) and 1069 (142) the Genius Mix list cover,
# so neither is written for albums. Sizes from the firmware descriptor FUN_080fad38.
FORMATS = {1061: (55, 55, 56), 1055: (128, 128, 128), 1060: (320, 320, 320),
           1068: (128, 128, 128), 1069: (142, 142, 142)}
ALBUM_FORMATS = (1061, 1055, 1060)
VIDEO_FORMATS = ALBUM_FORMATS + (1068,)   # 1068: the video poster (128, as 1055)
PLAYLIST_FORMATS = (1069, 1055)     # Genius Mix covers (FUN_081ab23c / FUN_081ab6cc)


def slot_bytes(fid: int) -> int:
    _, H, row = FORMATS[fid]
    return H * row * 2


ITHMB_MAX = 500 * 1024 * 1024          # iTunes rolls .ithmb files over at 500 MiB
FIRST_IMAGE_ID = 0x64
RENDER_VERSION = 3   # bump when render() changes: every image is redone once
COVER_NAMES = ("cover", "folder", "front", "album", "albumart", "albumartlarge")
IMAGE_EXTS = (".jpg", ".jpeg", ".png")


# ---------------------------------------------------------------- sources
def folder_image(abs_dir: str) -> str | None:
    """The best cover image file in a folder, by name, else the largest image."""
    try:
        images = [e for e in os.scandir(abs_dir)
                  if e.is_file() and os.path.splitext(e.name)[1].lower() in IMAGE_EXTS
                  and not e.name.startswith(".")]
    except OSError:
        return None
    if not images:
        return None

    def rank(e):
        stem = os.path.splitext(e.name)[0].lower()
        named = next((i for i, n in enumerate(COVER_NAMES) if stem == n or stem.startswith(n)), 99)
        return (named, -e.stat().st_size)
    return min(images, key=rank).path


def embedded_image(path: str) -> bytes | None:
    """Front cover (or the first picture) embedded in an audio file."""
    import mutagen
    from mutagen.flac import Picture

    try:
        m = mutagen.File(path)
    except Exception:  # noqa: BLE001 - unreadable file: no art
        return None
    if m is None:
        return None
    pics: list[tuple[int, bytes]] = []
    for p in getattr(m, "pictures", []) or []:                    # FLAC
        pics.append((p.type, p.data))
    tags = m.tags
    if tags is not None:
        if hasattr(tags, "getall"):                                # ID3
            pics += [(f.type, f.data) for f in tags.getall("APIC")]
        try:
            for b64 in tags.get("metadata_block_picture", []) or []:   # Ogg
                try:
                    p = Picture(base64.b64decode(b64))
                    pics.append((p.type, p.data))
                except Exception:  # noqa: BLE001
                    pass
            for c in tags.get("covr", []) or []:                  # MP4
                pics.append((3, bytes(c)))
        except (AttributeError, TypeError, ValueError):
            pass
    if not pics:
        return None
    return sorted(pics, key=lambda p: p[0] != 3)[0][1]


# ---------------------------------------------------------------- rendering
def render(data: bytes, fids=None) -> list[tuple[int, bytes, int, int, int, int]] | None:
    """Image bytes -> [(format_id, rgb565, width, height, hpad, vpad)] or None.
    `fids` limits the formats rendered (default: all)."""
    import numpy as np
    from PIL import Image

    try:
        img = Image.open(io.BytesIO(data))
        img.draft("RGB", (640, 640))           # fast JPEG downscale on decode
        img = img.convert("RGB")
    except Exception:  # noqa: BLE001 - not an image we can read
        return None
    out = []
    for fid in (fids if fids is not None else ALBUM_FORMATS):
        W, H, row = FORMATS[fid]
        # Fill the square and crop the overhang evenly (no letterbox bars).
        scale = max(W / img.width, H / img.height)
        w, h = max(W, round(img.width * scale)), max(H, round(img.height * scale))
        left, top = (w - W) // 2, (h - H) // 2
        thumb = img.resize((w, h), Image.LANCZOS).crop((left, top, left + W, top + H))
        a = np.asarray(thumb, dtype=np.uint16)
        px = (a[..., 0] >> 3) << 11 | (a[..., 1] >> 2) << 5 | (a[..., 2] >> 3)
        if row > W:  # pad each row out to the format's stride
            px = np.pad(px, ((0, 0), (0, row - W)))
        out.append((fid, px.astype("<u2").tobytes(), W, H, 0, 0))
    return out


# ---------------------------------------------------------------- cache
SCHEMA = """
CREATE TABLE IF NOT EXISTS art_sources (
    dir TEXT PRIMARY KEY, source TEXT, size INTEGER, mtime INTEGER, hash TEXT, bytes INTEGER);
CREATE TABLE IF NOT EXISTS art_images (
    hash TEXT PRIMARY KEY, bytes INTEGER, thumbs TEXT);
"""


@dataclass
class Placed:
    format_id: int
    file_index: int
    offset: int
    width: int
    height: int
    hpad: int
    vpad: int


class ArtCache:
    def __init__(self, db: sqlite3.Connection):
        self.db = db
        db.executescript(SCHEMA)

    def source(self, d):
        return self.db.execute("SELECT source, size, mtime, hash, bytes FROM art_sources WHERE dir=?",
                               (d,)).fetchone()

    def put_source(self, d, source, size, mtime, h, nbytes):
        self.db.execute("INSERT OR REPLACE INTO art_sources VALUES (?,?,?,?,?,?)",
                        (d, source, size, mtime, h, nbytes))

    def image(self, h) -> list[Placed] | None:
        r = self.db.execute("SELECT thumbs FROM art_images WHERE hash=?", (h,)).fetchone()
        return [Placed(*t) for t in json.loads(r[0])] if r else None

    def put_image(self, h, nbytes, placed: list[Placed]):
        self.db.execute("INSERT OR REPLACE INTO art_images VALUES (?,?,?)",
                        (h, nbytes, json.dumps([list(p.__dict__.values()) for p in placed])))

    def forget_images(self):
        self.db.execute("DELETE FROM art_images")

    def commit(self):
        self.db.commit()


# ---------------------------------------------------------------- .ithmb files
class Ithmb:
    """Appends thumbnails to F<format>_<n>.ithmb, starting new files at ITHMB_MAX."""

    def __init__(self, art_dir: str):
        self.dir = art_dir
        os.makedirs(art_dir, exist_ok=True)
        self.files: dict[int, tuple[int, object]] = {}

    def name(self, fid, index):
        return f"F{fid}_{index}.ithmb"

    def last_index(self, fid):
        i = 1
        while os.path.exists(os.path.join(self.dir, self.name(fid, i + 1))):
            i += 1
        return i

    def append(self, fid, data: bytes) -> tuple[int, int]:
        if fid not in self.files:
            i = self.last_index(fid)
            self.files[fid] = (i, open(os.path.join(self.dir, self.name(fid, i)), "ab"))
        i, f = self.files[fid]
        if f.tell() + len(data) > ITHMB_MAX:
            f.close()
            i += 1
            f = open(os.path.join(self.dir, self.name(fid, i)), "ab")
            self.files[fid] = (i, f)
        offset = f.tell()
        f.write(data)
        return i, offset

    def close(self):
        for _, f in self.files.values():
            f.flush()
            os.fsync(f.fileno())
            f.close()
        self.files.clear()

    def sizes(self) -> dict[str, int]:
        return {n: os.path.getsize(os.path.join(self.dir, n))
                for n in os.listdir(self.dir) if n.endswith(".ithmb")}

    def wipe(self):
        for n in self.sizes():
            os.remove(os.path.join(self.dir, n))


# ---------------------------------------------------------------- ArtworkDB
def _hdr(tag: bytes, header_len: int) -> bytearray:
    h = bytearray(header_len)
    h[0:4] = tag
    struct.pack_into("<I", h, 4, header_len)
    return h


def _mhod_string(text: str) -> bytes:
    data = text.encode("utf-16-le")
    pad = (4 - (0x24 + len(data)) % 4) % 4
    h = bytearray(0x24)
    h[0:4] = b"mhod"
    struct.pack_into("<IIHBB", h, 4, 0x18, 0x24 + len(data) + pad, 3, 0, pad)
    struct.pack_into("<I", h, 0x18, len(data))
    h[0x1C] = 2                                          # UTF-16LE
    return bytes(h) + data + bytes(pad)


def _mhni(p: Placed) -> bytes:
    child = _mhod_string(f":F{p.format_id}_{p.file_index}.ithmb")
    h = _hdr(b"mhni", 0x4C)
    struct.pack_into("<IIIIIHHHH", h, 8, 0x4C + len(child), 1, p.format_id, p.offset,
                     slot_bytes(p.format_id), p.vpad, p.hpad, p.vpad + p.height, p.hpad + p.width)
    # 0x24: display time in ms (0: from the start). 0x28: the size again; iTunes
    # always repeats it here (suspected cause of Now Playing showing the note).
    struct.pack_into("<II", h, 0x24, 0, slot_bytes(p.format_id))
    return bytes(h) + child


def _mhod_container(child: bytes, typ: int = 2) -> bytes:
    h = _hdr(b"mhod", 0x18)
    struct.pack_into("<IH", h, 8, 0x18 + len(child), typ)
    return bytes(h) + child


# iTunes ends every image record with a type-6 mhod holding an empty mhaf.
EMPTY_MHAF = bytes.fromhex("6d686166 60000000 3c000000") + bytes(84)


def _mhii(image_id: int, song_dbid: int, nbytes: int, placed: list[Placed]) -> bytes:
    kids = b"".join(_mhod_container(_mhni(p)) for p in placed)
    kids += _mhod_container(EMPTY_MHAF, 6)
    h = _hdr(b"mhii", 0x98)
    struct.pack_into("<IIIQ", h, 8, 0x98 + len(kids), len(placed) + 1, image_id, song_dbid)
    struct.pack_into("<I", h, 0x30, nbytes)
    return bytes(h) + kids


def _mhsd(index: int, child: bytes) -> bytes:
    h = _hdr(b"mhsd", 0x60)
    struct.pack_into("<IH", h, 8, 0x60 + len(child), index)
    return bytes(h) + child


def _mhl(tag: bytes, children: list[bytes]) -> bytes:
    h = _hdr(tag, 0x5C)
    struct.pack_into("<I", h, 8, len(children))
    return bytes(h) + b"".join(children)


def artwork_db(images: list[tuple[int, int, int, list[Placed]]]) -> bytes:
    """images: [(image_id, song_dbid, original_bytes, placed thumbnails)]."""
    mhli = _mhl(b"mhli", [_mhii(*i) for i in images])
    mhla = _mhl(b"mhla", [])
    mhifs = []
    for fid in FORMATS:
        h = _hdr(b"mhif", 0x7C)
        struct.pack_into("<IIII", h, 8, 0x7C, 0, fid, slot_bytes(fid))
        mhifs.append(bytes(h))
    mhlf = _mhl(b"mhlf", mhifs)
    body = _mhsd(1, mhli) + _mhsd(2, mhla) + _mhsd(3, mhlf)
    h = _hdr(b"mhfd", 0x84)
    next_id = max([i[0] for i in images] + [FIRST_IMAGE_ID - 1])
    struct.pack_into("<IIIIII", h, 8, 0x84 + len(body), 0, 6, 3, 0, next_id)   # 6: as iTunes
    h[0x30] = 2                                          # unknown_flag1, as libgpod
    return bytes(h) + body


# ---------------------------------------------------------------- planning
@dataclass
class ArtTrack:
    id: int
    dbid: int
    path: str            # relative to the iPod root, '/'-separated
    video: bool = False  # its own image: its cover, else the frame halfway through


def video_frame(full: str) -> bytes | None:
    """A PNG of the frame halfway through a video (needs ffmpeg)."""
    import shutil
    import subprocess

    import mutagen

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None
    try:
        length = getattr(mutagen.File(full).info, "length", 0) or 0
        r = subprocess.run([ffmpeg, "-loglevel", "error", "-ss", f"{length / 2:.2f}", "-i", full,
                            "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"],
                           capture_output=True, timeout=120)
    except Exception:  # noqa: BLE001 - no thumbnail is not an error
        return None
    return r.stdout or None


def _source_bytes(root: str, src: str) -> bytes | None:
    """src is 'file:<rel>', 'embedded:<rel>' or 'frame:<rel>' (a video)."""
    kind, rel = src.split(":", 1)
    full = os.path.join(root, rel)
    if kind == "frame":  # a video: its embedded cover (a poster), else a frame
        return embedded_image(full) or video_frame(full)
    if kind == "file":
        try:
            return open(full, "rb").read()
        except OSError:
            return None
    return embedded_image(full)


def _render_job(args):
    h, data, fids = args
    return h, render(data, fids)


def _missing(placed: list[Placed] | None, wanted=ALBUM_FORMATS) -> set[int]:
    """Formats an image still needs."""
    return set(wanted) - {p.format_id for p in placed or []}


def _thumb(art_dir: str, placed: list[Placed], fid: int):
    """A rendered thumbnail read back from its .ithmb file, as a PIL image."""
    import numpy as np
    from PIL import Image

    p = next((p for p in placed if p.format_id == fid), None)
    if p is None:
        return None
    W, H, row = FORMATS[fid]
    try:
        with open(os.path.join(art_dir, f"F{fid}_{p.file_index}.ithmb"), "rb") as f:
            f.seek(p.offset)
            a = np.frombuffer(f.read(slot_bytes(fid)), "<u2").reshape(H, row)[:, :W]
    except (OSError, ValueError):
        return None
    rgb = np.dstack([(a >> 11 & 31) << 3, (a >> 5 & 63) << 2, (a & 31) << 3]).astype(np.uint8)
    return Image.fromarray(rgb)


def _mosaic(tiles) -> bytes:
    """Four covers in a 2x2 grid (fewer repeat), as iTunes drew Genius Mixes."""
    from PIL import Image

    out = Image.new("RGB", (640, 640))
    for i in range(4):
        out.paste(tiles[i % len(tiles)].resize((320, 320)), ((i % 2) * 320, (i // 2) * 320))
    buf = io.BytesIO()
    out.save(buf, "PNG")
    return buf.getvalue()


COMPACT_MIN_BYTES = 64 * 1024 * 1024   # dead space worth a compaction pass
COMPACT_SHARE = 0.10                    # ... and at least this share of the files


def _collect_garbage(art_dir: str, cache: ArtCache, live: set[str], log) -> None:
    """Drop cache rows for images outside `live`; when the .ithmb files hold
    enough dead space, copy the live thumbnails into fresh files (no
    re-rendering) and point the cache at their new places."""
    rows = cache.db.execute("SELECT hash, bytes, thumbs FROM art_images").fetchall()
    dead = [h for h, _, _ in rows if h not in live]
    if dead:
        cache.db.executemany("DELETE FROM art_images WHERE hash=?", [(h,) for h in dead])
        cache.commit()
    keep = [(h, n, [Placed(*p) for p in json.loads(t)]) for h, n, t in rows if h in live]
    used = sum(slot_bytes(p.format_id) for _, _, placed in keep for p in placed)
    total = sum(Ithmb(art_dir).sizes().values())
    waste = total - used
    if waste < COMPACT_MIN_BYTES or waste < COMPACT_SHARE * total:
        return
    log(f"  artwork: compacting ({waste / 2**20:.0f} MB of {total / 2**20:.0f} MB unused)")
    tmp = os.path.join(art_dir, ".compact")
    if os.path.isdir(tmp):
        for n in os.listdir(tmp):
            os.remove(os.path.join(tmp, n))
    out = Ithmb(tmp)
    moved = []
    for h, n, placed in keep:
        new = []
        for p in placed:
            with open(os.path.join(art_dir, f"F{p.format_id}_{p.file_index}.ithmb"), "rb") as f:
                f.seek(p.offset)
                data = f.read(slot_bytes(p.format_id))
            idx, off = out.append(p.format_id, data)
            new.append(Placed(p.format_id, idx, off, p.width, p.height, p.hpad, p.vpad))
        moved.append((h, n, new))
    out.close()
    # Swap the files in, then the cache. An interruption here leaves files the
    # cache does not match, which the next sync detects and rebuilds.
    Ithmb(art_dir).wipe()
    for name in os.listdir(tmp):
        os.replace(os.path.join(tmp, name), os.path.join(art_dir, name))
    os.rmdir(tmp)
    for h, n, new in moved:
        cache.put_image(h, n, new)
    cache.commit()


def build(root: str, tracks: list[ArtTrack], db: sqlite3.Connection, log, jobs: int = 16,
          write: bool = True, playlists: list[tuple[int, list[int]]] | None = None
          ) -> dict[int, tuple[int, int, int]]:
    """Make sure every track's album art is in the .ithmb files and write the
    ArtworkDB. Returns {track id: (image id, original image bytes, image's song dbid)};
    the song dbid is the one track the image record names (mhii 0x14).

    `playlists` (playlist id, track ids) get a cover of their own: a mosaic of up
    to four of their tracks' album covers, in an image record whose song dbid is
    the playlist id. That is how the firmware finds Genius Mix covers (by the
    mix's persistent id, FUN_081ab6cc), in formats 1069 (list) and 1055."""
    cache = ArtCache(db)
    art_dir = os.path.join(root, ARTWORK)
    ithmb = Ithmb(art_dir) if write else None

    # images rendered by an older render() are redone
    if write:
        row = db.execute("SELECT value FROM meta WHERE key='art_render_version'").fetchone() \
            if db.execute("SELECT name FROM sqlite_master WHERE name='meta'").fetchone() else None
        if (json.loads(row[0]) if row else 1) != RENDER_VERSION:
            if db.execute("SELECT COUNT(*) FROM art_images").fetchone()[0]:
                log(f"  artwork: image style changed, re-rendering everything")
            cache.forget_images()
            Ithmb(art_dir).wipe()
            db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
            db.execute("INSERT OR REPLACE INTO meta VALUES ('art_render_version', ?)",
                       (json.dumps(RENDER_VERSION),))

    # the .ithmb files must still hold everything the cache says they do
    if write:
        known = db.execute("SELECT thumbs FROM art_images").fetchall()
        need: dict[str, int] = {}
        for (t,) in known:
            for fid, idx, off, *_ in json.loads(t):
                n = f"F{fid}_{idx}.ithmb"
                need[n] = max(need.get(n, 0), off + slot_bytes(fid))
        have = ithmb.sizes()
        if not known and have:
            log("  artwork: starting fresh (removing .ithmb files this tool did not write)")
            ithmb.wipe()
        elif any(have.get(n, 0) < size for n, size in need.items()):
            log("  artwork files are missing or truncated: rebuilding all artwork")
            cache.forget_images()
            ithmb.wipe()

    # 1. one source per album folder, and one per video (keyed by its path)
    by_dir: dict[str, list[ArtTrack]] = {}
    for t in tracks:
        by_dir.setdefault(t.path if t.video else os.path.dirname(t.path), []).append(t)
    dir_hash: dict[str, tuple[str, int] | None] = {}
    todo: dict[str, bytes] = {}          # image hash -> source bytes, for missing formats
    wanted: dict[str, tuple[int, ...]] = {}   # image hash -> formats it needs
    read = 0
    for d, members in sorted(by_dir.items()):
        video = members[0].video
        img = None if video else folder_image(os.path.join(root, d))
        if video:
            src = "frame:" + d
        elif img:
            src = "file:" + os.path.relpath(img, root).replace(os.sep, "/")
        else:
            src = "embedded:" + sorted(m.path for m in members)[0]
        formats = VIDEO_FORMATS if video else ALBUM_FORMATS
        st = os.stat(os.path.join(root, src.split(":", 1)[1]))
        cached = cache.source(d)
        if cached and cached[0] == src and cached[1] == st.st_size and cached[2] == int(st.st_mtime):
            h, nbytes = cached[3], cached[4]
        else:
            data = _source_bytes(root, src)
            read += 1
            h = hashlib.sha1(data).hexdigest() if data else None
            nbytes = len(data) if data else 0
            cache.put_source(d, src, st.st_size, int(st.st_mtime), h, nbytes)
            if h and _missing(cache.image(h), formats) != set():
                todo[h] = data
        dir_hash[d] = (h, nbytes) if h else None
        if h:
            wanted[h] = tuple(sorted(set(wanted.get(h, ())) | set(formats)))
        if h and _missing(cache.image(h), formats) != set() and h not in todo:
            data = _source_bytes(root, src)
            if data:
                todo[h] = data
    with_art = sum(1 for v in dir_hash.values() if v)
    log(f"  artwork: {with_art} of {len(by_dir)} album folders and videos have art "
        f"({read} sources read, {len(todo)} images to render)")

    # 2. render new images (in parallel) and append them
    if todo and write:
        done = 0
        with ProcessPoolExecutor(max_workers=jobs) as pool:
            jobs_in = ((h, data, sorted(_missing(cache.image(h), wanted.get(h, ALBUM_FORMATS))))
                       for h, data in todo.items())
            for h, rendered in pool.map(_render_job, jobs_in, chunksize=8):
                done += 1
                if rendered is None:
                    log(f"  artwork: unreadable image {h[:12]}")
                    continue
                placed = cache.image(h) or []   # keep formats rendered earlier
                for fid, px, w, hh, hp, vp in rendered:
                    idx, off = ithmb.append(fid, px)
                    placed.append(Placed(fid, idx, off, w, hh, hp, vp))
                cache.put_image(h, len(todo[h]), placed)
                if done % 200 == 0:
                    log(f"  artwork: rendered {done}/{len(todo)}")
        ithmb.close()
    cache.commit()

    # 3. playlist covers, composed from the album covers rendered above
    mix_art: list[tuple[int, str, int]] = []          # (playlist id, image hash, bytes)
    if playlists and write:
        dir_of = {t.id: os.path.dirname(t.path) for t in tracks}
        for pid, ids_ in playlists:
            # The four covers are picked by image hash, not by the mix's order
            # (which follows play counts), so the mosaic only changes when the
            # mix's albums do.
            hashes = sorted({hv[0] for tid in ids_
                             if (hv := dir_hash.get(dir_of.get(tid, "")))})
            tiles = []
            for h in hashes:
                placed = cache.image(h)
                img = _thumb(art_dir, placed, 1060) if placed else None
                if img is not None:
                    tiles.append(img)
                if len(tiles) == 4:
                    break
            if not tiles:
                continue
            data = _mosaic(tiles)
            h = hashlib.sha1(data).hexdigest()
            need = _missing(cache.image(h), PLAYLIST_FORMATS)
            if need:
                placed = cache.image(h) or []
                for fid, px, w, hh, hp, vp in render(data, sorted(need)) or []:
                    idx, off = ithmb.append(fid, px)
                    placed.append(Placed(fid, idx, off, w, hh, hp, vp))
                cache.put_image(h, len(data), placed)
            mix_art.append((pid, h, len(data)))
        ithmb.close()
        cache.commit()

    # 3b. forget images nothing uses any more (removed albums, old mix covers),
    # and compact the .ithmb files once enough of them is dead space
    if write:
        live = {hv[0] for hv in dir_hash.values() if hv} | {h for _, h, _ in mix_art}
        _collect_garbage(art_dir, cache, live, log)

    # 4. image ids, the ArtworkDB, and the track links
    ids: dict[str, int] = {}
    owner: dict[str, int] = {}
    images, links = [], {}
    for d, members in sorted(by_dir.items()):
        hv = dir_hash.get(d)
        placed = cache.image(hv[0]) if hv else None
        if not placed:
            continue
        h, nbytes = hv
        if h not in ids:
            ids[h] = FIRST_IMAGE_ID + len(ids)
            images.append((ids[h], members[0].dbid, nbytes, placed))
            owner[h] = members[0].dbid
        for m in members:
            links[m.id] = (ids[h], nbytes, owner[h])
    next_id = FIRST_IMAGE_ID + len(ids)
    for pid, h, nbytes in mix_art:
        placed = cache.image(h)
        if placed:
            images.append((next_id, pid, nbytes, placed))
            next_id += 1
    if write:
        data = artwork_db(images)
        tmp = os.path.join(art_dir, "ArtworkDB.ipodsync-new")
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, os.path.join(art_dir, "ArtworkDB"))
        log(f"  artwork: {len(images)} images linked to {len(links)} tracks"
            + (f", {len(mix_art)} playlist covers" if mix_art else ""))
    return links
