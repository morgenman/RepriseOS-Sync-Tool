"""Index the audio files on a mounted iPod and write its iTunesDB."""
from __future__ import annotations

import argparse
import calendar
import html
import os
import re
import random
import shutil
import subprocess
import sys
import time
import unicodedata
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from . import artwork, genius, hash58, playcounts, tags, video
from .build import apply_tracks, genius_mix_id, track_from_tags
from .itunesdb import ITunesDB
from .library import Cache, Row, now
from .vfat import short_names

ITUNES = "iPod_Control/iTunes"
CACHE = ".ipodsync/cache.sqlite"
PATH_MAX_UTF8 = 257      # RepriseOS builds paths in a 258-byte buffer
PATH_MAX_UTF16 = 256     # and reads at most 256 UTF-16 units back from the DB


def log(*a):
    print(*a, file=sys.stderr, flush=True)


# ---------------------------------------------------------------- device
def detect_guid(root: str) -> str | None:
    for name in ("SysInfoExtended", "SysInfo"):
        p = os.path.join(root, "iPod_Control/Device", name)
        try:
            text = open(p, errors="replace").read()
        except OSError:
            continue
        for line in text.splitlines():
            if "FirewireGuid" in line:
                v = line.split(":", 1)[-1].strip().removeprefix("0x")
                if len(v) == 16:
                    return v
    try:
        dev = subprocess.run(["findmnt", "-no", "SOURCE", "--target", root],
                             capture_output=True, text=True).stdout.strip()
        props = subprocess.run(["udevadm", "info", "-q", "property", "-n", dev],
                               capture_output=True, text=True).stdout
        for line in props.splitlines():
            if line.startswith("ID_SERIAL_SHORT="):
                v = line.split("=", 1)[1].strip()
                if len(v) == 16:
                    return v
    except OSError:
        pass
    return None


# ---------------------------------------------------------------- scanning
def scan(root: str, folders: list[str]) -> dict[str, tuple[int, int]]:
    found = {}
    for folder in folders:
        base = os.path.join(root, folder)
        for dp, dns, fns in os.walk(base):
            dns[:] = [d for d in dns if not d.startswith(".")]
            for fn in fns:
                if fn.startswith(".") or os.path.splitext(fn)[1].lower() not in tags.MEDIA_EXTS:
                    continue
                full = os.path.join(dp, fn)
                st = os.stat(full)
                found[os.path.relpath(full, root).replace(os.sep, "/")] = (st.st_size, int(st.st_mtime))
    return found


def unchanged(row: Row, size: int, mtime: int) -> bool:
    """FAT stores local time, so a timezone/DST change shifts every mtime by whole hours."""
    d = abs(row.mtime - mtime)
    return row.size == size and (d <= 2 or (d % 3600 <= 2 and d <= 14 * 3600))


def fits(rel: str) -> bool:
    p = "/" + rel
    return len(p.encode()) <= PATH_MAX_UTF8 and len(p.encode("utf-16-le")) // 2 <= PATH_MAX_UTF16


class Shortener:
    """Swap the longest path components for their FAT 8.3 aliases until it fits."""

    def __init__(self, root: str):
        self.root, self.dirs = root, {}

    def alias(self, parent: str, name: str) -> str:
        """The 8.3 alias of `name`, or `name` itself when the alias is unusable.

        Some tools wrote aliases containing raw OEM-codepage bytes (e.g.
        "BGM&&\u0393\u00f2\u00fb~1"); Apple cannot match those, so only plain
        printable-ASCII aliases are used."""
        if parent not in self.dirs:
            self.dirs[parent] = short_names(os.path.join(self.root, parent))
        a = self.dirs[parent].get(name, name)
        return a if a.isascii() and a.isprintable() else name

    def folders(self, rel: str) -> str | None:
        """Every component below the top folder by its 8.3 alias, file name included.

        Apple's FAT driver cannot find some entries by their long names that
        Linux reads fine: an artist folder and a FLAC file on this card, both
        with long-name slots straddling a 1 KB boundary in their directory. It
        always finds the 8.3 alias, so locations avoid long names altogether
        (the firmware takes .FLA/.OPU for .flac/.opus)."""
        parts = rel.split("/")
        for i in range(1, len(parts)):
            parts[i] = self.alias("/".join(rel.split("/")[:i]), rel.split("/")[i])
        out = "/".join(parts)
        return out if fits(out) else self(out)

    def __call__(self, rel: str) -> str | None:
        parts = rel.split("/")
        order = sorted(range(len(parts)), key=lambda i: -len(parts[i].encode()))
        # An 8.3 alias keeps only 3 extension characters (x.opus -> X~1.OPU); the
        # firmware accepts .OPU/.FLA, but keep such file names long unless nothing
        # else makes the path fit.
        if len(os.path.splitext(parts[-1])[1]) > 4:
            order.remove(len(parts) - 1)
            order.append(len(parts) - 1)
        for i in order:
            if fits("/".join(parts)):
                break
            parts[i] = self.alias("/".join(rel.split("/")[:i]), rel.split("/")[i])
        return "/".join(parts) if fits("/".join(parts)) else None


# ---------------------------------------------------------------- podcasts
PODCASTS = "Podcasts"
_DATED = re.compile(r"^\[(\d{4})-(\d{2})-(\d{2})\]\s*")
_HTML = re.compile(r"<[^>]+>")


def make_podcast(t, rel: str, row: Row) -> None:
    """Episodes live in Podcasts/<show>/; the folder names the show."""
    parts = rel.split("/")
    show = parts[1] if len(parts) > 2 else (t.album or "Podcasts")
    t.podcast, t.album, t.bookmark_ms = True, show, row.bookmark
    t.compilation = False
    if len(t.artist) > 80:  # some feeds put a copyright notice in the artist field
        t.artist = show
    if len(t.album_artist) > 80:
        t.album_artist = ""
    m = _DATED.match(parts[-1])  # "[2026-06-12] Title.mp3", as podcast downloaders name them
    if m:
        t.released = calendar.timegm((int(m[1]), int(m[2]), int(m[3]), 12, 0, 0))
    else:
        t.released = row.mtime
    text = (row.tags or {}).get("description") or (row.tags or {}).get("comment") or ""
    text = html.unescape(_HTML.sub("", text)).strip()
    t.description = text[:2000]


# ---------------------------------------------------------------- videos
VIDEOS = "Videos"
CONVERT = ('ffmpeg -i IN -c:v libx264 -profile:v baseline -level 3.0 '
           '-vf "scale=\'min(640,iw)\':-2" -b:v 1500k -c:a aac -b:a 160k -ac 2 OUT.m4v')


def make_video(t, rel: str, tg: dict) -> None:
    """Movies, TV shows and music videos for the Videos menus."""
    t.mediatype = video.media_type(rel, tg)
    if t.mediatype == video.TV_SHOW:
        show, t.season, t.episode = video.tv_fields(rel, tg)
        t.tv_show = show
        t.album = t.album or show
        t.artist = t.artist or show
        t.tv_episode = tg.get("episode_id", "") or (
            f"S{t.season:02d}E{t.episode:02d}" if t.episode else "")
        t.tv_network = tg.get("network", "")
        t.track_nr = t.track_nr or t.episode
    t.compilation = False
    text = tg.get("description") or ""
    t.description = text[:2000]


# ---------------------------------------------------------------- spellings
def _fold(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold().strip()


def unify_spellings(tracks) -> int:
    """One spelling per name. The firmware sorts case-insensitively but lists
    each distinct string as its own entry, so 'System Of A Down' and 'System
    of a Down' became two entries whose tracks interleaved in the Artists,
    Album Artists and Albums menus. Each name takes the spelling most of its
    tracks use (albums: per album artist). Returns the number of tracks changed."""
    def canonical(values):
        counts: dict[str, Counter] = {}
        for key, v in values:
            if v:
                counts.setdefault(key, Counter())[v] += 1
        return {k: max(c.items(), key=lambda kv: (kv[1], kv[0]))[0] for k, c in counts.items()}

    names = canonical((_fold(v), v) for t in tracks for v in (t.artist, t.album_artist))
    genres = canonical((_fold(t.genre), t.genre) for t in tracks)
    composers = canonical((_fold(t.composer), t.composer) for t in tracks)
    changed = set()
    for t in tracks:
        before = (t.artist, t.album_artist, t.genre, t.composer)
        t.artist = names.get(_fold(t.artist), t.artist) if t.artist else t.artist
        t.album_artist = names.get(_fold(t.album_artist), t.album_artist) if t.album_artist else ""
        t.genre = genres.get(_fold(t.genre), t.genre) if t.genre else ""
        t.composer = composers.get(_fold(t.composer), t.composer) if t.composer else ""
        if before != (t.artist, t.album_artist, t.genre, t.composer):
            changed.add(id(t))
    albums = canonical(((_fold(t.album_artist or t.artist), _fold(t.album)), t.album) for t in tracks)
    for t in tracks:
        if t.album:
            new = albums.get((_fold(t.album_artist or t.artist), _fold(t.album)), t.album)
            if new != t.album:
                changed.add(id(t))
            t.album = new
    return len(changed)


# ---------------------------------------------------------------- playlists
PLAYLISTS = "Playlists"


def read_playlists(root: str, ids: dict[str, int]) -> list[tuple[str, list[int]]] | None:
    """Playlists from <root>/Playlists/*.m3u(8). Entries may be relative to the
    playlist file, relative to the iPod root, or absolute from the root ("/Music/...").
    Returns None when the folder does not exist (existing playlists are then kept)."""
    folder = os.path.join(root, PLAYLISTS)
    if not os.path.isdir(folder):
        return None
    # FAT32 is case-insensitive, so playlist paths may differ from the disk in case.
    # Exported playlists may also use typographic dashes where the files have '-'.
    dashes = str.maketrans({c: "-" for c in "\u2010\u2011\u2012\u2013\u2014\u2015\u2212"})
    key = lambda p: unicodedata.normalize("NFC", p).casefold().translate(dashes)
    by_key = {key(p): i for p, i in ids.items()}
    out = []
    for fn in sorted(os.listdir(folder)):
        if fn.startswith(".") or os.path.splitext(fn)[1].lower() not in (".m3u", ".m3u8"):
            continue
        name = os.path.splitext(fn)[0]
        members, missing = [], []
        text = open(os.path.join(folder, fn), encoding="utf-8-sig", errors="replace").read()
        for line in text.splitlines():
            entry = line.strip().replace("\\", "/")
            if not entry or entry.startswith("#"):
                continue
            candidates = [entry.lstrip("/")] if entry.startswith("/") else [
                os.path.normpath(os.path.join(PLAYLISTS, entry)).replace(os.sep, "/"), entry]
            hit = next((by_key[c] for c in map(key, candidates) if c in by_key), None)
            (members.append(hit) if hit is not None else missing.append(entry))
        out.append((name, members))
        log(f"  playlist {name!r}: {len(members)} tracks" + (f", {len(missing)} not found" if missing else ""))
        for m in missing[:5]:
            log(f"    not found: {m}")
    return out


# ---------------------------------------------------------------- sync
def sync(root: str, folders: list[str], guid: str | None, dry_run: bool, jobs: int,
         experimental: dict[str, int] | None = None, art: bool = True,
         short_folders: bool = True, allow_mass_removal: bool = False,
         use_genius: bool = True) -> int:
    experimental = experimental or {}
    t0 = time.time()
    itunes = os.path.join(root, ITUNES)
    db_path = os.path.join(itunes, "iTunesDB")
    if not os.path.isfile(db_path):
        log(f"!! {db_path} not found: is {root} an iPod?")
        return 2

    # The tag cache is always kept (it only speeds up later runs); a dry run
    # never touches the iTunesDB or the device's Play Counts.
    cache = Cache(os.path.join(root, CACHE))

    guid = guid or cache.get_meta("guid") or detect_guid(root)
    if not guid:
        log("!! Could not find the iPod's FireWire GUID; pass --guid (USB serial, 16 hex digits)")
        return 2
    fwid = hash58.parse_guid(guid)
    cache.set_meta("guid", guid)

    current = open(db_path, "rb").read()
    if not hash58.verify(current, fwid):
        log("!! The iTunesDB on the iPod is not signed for this GUID; refusing to continue")
        return 2
    template = ITunesDB.from_bytes(current)
    rows = cache.rows()
    by_id = {r.id: r for r in rows.values()}

    # 1. merge plays/skips/ratings recorded on the device since the last sync
    pc_path = os.path.join(itunes, "Play Counts")
    merged = 0
    if os.path.exists(pc_path) and not dry_run:
        entries = playcounts.parse(open(pc_path, "rb").read())
        mhits = template.sections()[1].children[0].children
        if len(entries) != len(mhits):
            log(f"!! Play Counts has {len(entries)} entries but the iTunesDB has {len(mhits)} tracks; ignoring it")
            entries = []
        for pc, mhit in zip(entries, mhits):
            row = by_id.get(mhit.get_u32(0x10))
            if not row:
                continue
            if pc.plays or pc.skips or (pc.rating is not None and pc.rating != row.rating):
                merged += 1
            row.playcount += pc.plays
            row.skipcount += pc.skips
            row.last_played = max(row.last_played, pc.last_played)
            row.last_skipped = max(row.last_skipped, pc.last_skipped)
            if pc.rating is not None:
                row.rating = pc.rating
            # Resume positions: the device records one for tracks flagged to
            # remember it; a finished episode counts a play and starts over.
            if pc.bookmark_ms:
                row.bookmark = pc.bookmark_ms
            elif pc.plays:
                row.bookmark = 0
            cache.put(row)

    # 2. scan the disk and work out what changed
    log(f"Scanning {', '.join(folders)} ...")
    found = scan(root, folders)
    todo = [p for p, (s, m) in found.items() if p not in rows or not unchanged(rows[p], s, m)]
    log(f"  {len(found)} files, {len(todo)} new or changed")

    def read_one(p):
        try:
            return p, tags.read(os.path.join(root, p)), None
        except Exception as e:  # noqa: BLE001 - report and keep going
            return p, None, f"{type(e).__name__}: {e}"

    results = {}
    t_read = time.time()
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        for n, (p, t, err) in enumerate(pool.map(read_one, todo), 1):
            results[p] = (t, err)
            if n % 500 == 0 or n == len(todo):
                rate = n / max(time.time() - t_read, 1e-6)
                eta = (len(todo) - n) / rate
                log(f"  read tags {n}/{len(todo)} ({100 * n / len(todo):.0f}%, "
                    f"{rate:.0f} files/s, ~{eta / 60:.0f} min left)")

    # 3. update the cache: changed files keep their identity; vanished files may have moved
    gone = {p: r for p, r in rows.items() if p not in found}
    # A drive that vanishes or remounts mid-scan looks like mass deletion; never
    # act on that without being told to.
    if len(gone) > max(200, len(rows) // 10) and not allow_mass_removal:
        log(f"!! {len(gone)} of {len(rows)} known tracks are missing from {root}; refusing to "
            "remove them (was the iPod unplugged?). Re-run, or pass --allow-mass-removal.")
        cache.close()
        return 2
    moved_from = {r.content_key(): r for r in gone.values() if r.tags}
    next_id = max([r.id for r in rows.values()] + [cache.get_meta("next_id", 1000) - 1]) + 1
    rnd = random.Random()
    added = moved = updated = 0
    for p in todo:
        size, mtime = found[p]
        t, err = results[p]
        old = rows.get(p)
        if old is None:
            probe = Row(p, size, mtime, 0, 0, 0, t, err)
            src = moved_from.pop(probe.content_key(), None) if t else None
            if src:
                old = src
                gone.pop(src.path, None)
                cache.delete(src.path)
                moved += 1
            else:
                old = Row(p, size, mtime, next_id, rnd.getrandbits(63), now(), None, None)
                next_id += 1
                added += 1
        else:
            updated += 1
        old.path, old.size, old.mtime, old.tags, old.error = p, size, mtime, t, err
        rows[p] = old
        cache.put(old)
    for p in gone:
        rows.pop(p, None)
        cache.delete(p)
    cache.set_meta("next_id", next_id)

    # 4. build the track list
    rows_by_id = {r.id: r for r in rows.values()}
    shorten = Shortener(root)
    tracks, skipped_fmt, errors, too_long, shortened = [], {}, [], [], 0
    unplayable, heavy = [], []
    included = set()
    art_tracks = []
    for p in sorted(found):
        r = rows[p]
        ext = os.path.splitext(p)[1].lower()
        if not tags.FORMATS[ext][2]:
            if experimental.get(ext, 0) > 0:
                experimental[ext] -= 1
            else:
                skipped_fmt[ext] = skipped_fmt.get(ext, 0) + 1
                continue
        if r.tags is None:
            errors.append((p, r.error))
            continue
        vinfo = r.tags.get("video") if ext in tags.VIDEO_EXTS else None
        if vinfo:
            kbps = r.size * 8 // max(1, r.tags.get("length_ms", 0))
            why = video.problem(vinfo, kbps)
            if why:
                unplayable.append((p, why))
                continue
            if kbps > video.MAX_KBPS:
                heavy.append((p, kbps))
        loc = shorten.folders(p) if short_folders else (p if fits(p) else shorten(p))
        if loc is None:
            too_long.append(p)
            continue
        shortened += loc != p and not short_folders
        # an .mp4 or .mov without a video track is AAC audio
        t = track_from_tags(loc, r.tags, r.size, r.mtime,
                            ext=ext if vinfo or ext not in tags.VIDEO_EXTS else ".m4a")
        if not r.tags.get("title"):  # the location's name is an 8.3 alias
            t.title = os.path.splitext(os.path.basename(p))[0]
        t.id, t.dbid, t.added = r.id, r.dbid, r.added
        t.playcount, t.skipcount, t.rating = r.playcount, r.skipcount, r.rating
        t.last_played, t.last_skipped = r.last_played, r.last_skipped
        if vinfo:
            make_video(t, p, r.tags)
        if p.split("/", 1)[0].casefold() == PODCASTS.casefold():
            make_podcast(t, p, r)
        tracks.append(t)
        included.add(r.id)
        art_tracks.append(artwork.ArtTrack(r.id, r.dbid, p, video=bool(vinfo)))

    respelled = unify_spellings([t for t in tracks if not t.podcast])
    playlists = read_playlists(root, {r: rows[r].id for r in found if rows[r].id in included})
    gdata = None
    if use_genius:
        t_g = time.time()
        gtracks = []
        for t in tracks:
            if t.podcast or t.mediatype:
                continue
            tg = rows_by_id[t.id].tags or {}
            region = tg.get("grouping", "")
            gtracks.append(genius.GTrack(
                t.id, t.artist, t.album, t.album_artist, t.genre, tg.get("moods") or [],
                region if region in genius.REGIONS else "", t.year, t.playcount))
        gdata = genius.build(gtracks)
        for t in tracks:
            t.genius_id = gdata.ids.get(t.id, 0)
        log(f"  genius: {len(gdata.ids)} tracks, {len(gdata.mixes)} mixes "
            f"({', '.join(n for n, _ in gdata.mixes)}), {time.time() - t_g:.0f} s")
    if art:
        covers = [(genius_mix_id(name), ids) for name, ids in gdata.mixes] if gdata else None
        links = artwork.build(root, art_tracks, cache.db, log, jobs, write=not dry_run,
                              playlists=covers)
        for t in tracks:
            t.art_id, t.art_size, t.art_dbid = links.get(t.id, (0, 0, 0))
    db = apply_tracks(template, tracks, playlists=playlists,
                      genius_mixes=gdata.mixes if gdata else None)
    out = hash58.sign(db.to_bytes(), fwid)
    if ITunesDB.from_bytes(out).to_bytes() != out or not hash58.verify(out, fwid):
        log("!! internal error: the new iTunesDB does not round-trip; nothing written")
        return 1

    # 5. report and write
    log(f"\nTracks in database: {len(tracks)}  (added {added}, moved {moved}, "
        f"re-read {updated}, removed {len(gone)}; play stats merged for {merged})")
    if respelled:
        log(f"  {respelled} tracks use another spelling of their artist, album or genre "
            f"(names that differ only in case)")
    if shortened:
        log(f"  {shortened} paths written with FAT short names to fit the 257-byte limit")
    if skipped_fmt:
        log("  not playable yet, left out: " + ", ".join(f"{n} {e}" for e, n in sorted(skipped_fmt.items())))
    for p, err in errors[:20]:
        log(f"  unreadable: {p}: {err}")
    if len(errors) > 20:
        log(f"  ... and {len(errors) - 20} more unreadable files")
    for p in too_long:
        log(f"  path too long even with short names, left out: {p}")
    videos = sum(1 for t in tracks if t.mediatype)
    if videos or unplayable:
        log(f"  videos: {videos} added to the Videos menus")
    for p, why in unplayable:
        log(f"  video the iPod cannot play, left out: {p}: {why}")
    for p, kbps in heavy:
        log(f"  video at {kbps} kbps may stutter (the iPod is rated for {video.MAX_KBPS}): {p}")
    if unplayable:
        log(f"  convert with: {CONVERT}")
    log(f"  iTunesDB size {len(out) / 1e6:.1f} MB, {time.time() - t0:.0f} s")

    if dry_run:
        cache.close()
        log("\nDry run: iTunesDB not written (the tag cache in /.ipodsync was updated).")
        return 0

    if not os.path.isdir(os.path.join(root, ITUNES)) or not os.path.ismount(root):
        log(f"!! {root} is no longer mounted; nothing written")
        return 2
    tmp = db_path + ".ipodsync-new"
    with open(tmp, "wb") as f:
        f.write(out)
        f.flush()
        os.fsync(f.fileno())
    if not os.path.exists(db_path + ".bak"):
        shutil.copy2(db_path, db_path + ".bak")
    shutil.copy2(db_path, db_path + ".prev")
    os.replace(tmp, db_path)
    if gdata is not None:
        genius.write_extras(root, gdata)
        log(f"  genius: wrote {genius.EXTRAS}")
    if os.path.exists(pc_path):
        os.remove(pc_path)  # merged above; the device starts a fresh one
    cache.close()
    os.sync()
    log(f"\nWrote {db_path} (previous copy: iTunesDB.prev). Eject the iPod before unplugging.")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="ipodsync", description=__doc__)
    ap.add_argument("root", help="mount point of the iPod")
    ap.add_argument("--folder", action="append", dest="folders",
                    help="folder (relative to the root) to index; repeatable "
                         "(default: Music, plus Podcasts and Videos if present)")
    ap.add_argument("--guid", help="FireWire GUID / USB serial (auto-detected)")
    ap.add_argument("--dry-run", action="store_true", help="scan and report, write nothing")
    ap.add_argument("--jobs", type=int, default=16, help="parallel tag readers (default 16)")
    ap.add_argument("--no-art", action="store_true", help="skip album artwork")
    ap.add_argument("--no-genius", action="store_true", help="skip Genius data and mixes")
    ap.add_argument("--allow-mass-removal", action="store_true",
                    help="allow removing more than 10%% of the library in one sync")
    ap.add_argument("--long-folder-names", action="store_true",
                    help="write folder and file names in full instead of their 8.3 aliases")
    ap.add_argument("--experimental", action="append", default=[], metavar="EXT:N",
                    help="include up to N files of a not-yet-playable format, e.g. .opus:5")
    a = ap.parse_args(argv)
    exp = {}
    for item in a.experimental:
        ext, _, n = item.partition(":")
        exp[ext.lower() if ext.startswith(".") else "." + ext.lower()] = int(n or 1_000_000)
    folders = a.folders or ["Music"] + [
        d for d in (PODCASTS, VIDEOS) if os.path.isdir(os.path.join(a.root, d))]
    return sync(a.root, folders, a.guid, a.dry_run, a.jobs, exp, art=not a.no_art,
                short_folders=not a.long_folder_names, allow_mass_removal=a.allow_mass_removal,
                use_genius=not a.no_genius)
