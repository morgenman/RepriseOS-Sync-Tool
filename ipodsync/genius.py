"""Native Genius for the iPod Classic, built from the library's own tags.

The firmware's Genius engine (see docs/genius.md) needs:
  - a 64-bit Genius ID on every track (iTunesDB mhit 0x1E4; 0 = no Genius),
  - three tables in iPod_Control/iTunes/Extras.itdb:
      genius_config        one row of rules (spacing, skip filter, randomness),
      genius_metadata      per track: u64 keys the rules look at (artist, album ...),
      genius_similarities  per track: the tracks that may follow it,
  - Genius Mixes: iTunesDB playlists of kind 32 whose members are the mix's seeds.

Similarity comes from the tags this library carries: the major genre, three
moods (first = strongest), a region in the grouping field (Japan/Korea) and the
release year. Tracks are grouped into "profiles" (identical values) and profiles are
compared with numpy, so 50k tracks take seconds.
"""
from __future__ import annotations

import hashlib
import os
import random
import shutil
import sqlite3
import struct
from collections import Counter, defaultdict
from dataclasses import dataclass, field

EXTRAS = "iPod_Control/iTunes/Extras.itdb"
SIMILAR = 40                 # candidates stored per track
POOL = 600                   # candidate tracks gathered per profile before sampling
PER_ARTIST = 4               # at most this many candidates by the seed's own artist
MAX_MIXES = 12               # the Genius Mixes screen shows 12
MIX_SEEDS = 60               # seeds per mix (the firmware samples up to 100)
MIN_MIX_TRACKS = 150         # smallest group that becomes a mix
REGIONS = ("Japan", "Korea")
MOOD_WEIGHTS = (3.0, 2.0, 1.0)
# Release years: the full era bonus within ERA_YEARS of the seed, easing from
# ERA_BONUS to ERA_EDGE across that span, then falling ERA_FALLOFF per year down
# to ERA_FLOOR. Genre (4) and moods (up to ~4.7) still outweigh it.
ERA_YEARS, ERA_BONUS, ERA_EDGE, ERA_FALLOFF, ERA_FLOOR = 10, 2.0, 1.5, 0.075, -1.0

CONFIG_VERSION, METADATA_VERSION, SIMILARITIES_VERSION = 2, 1, 1   # firmware accepts 1..20
DEFAULT_RESULTS, MIN_RESULTS = 25, 10


@dataclass
class GTrack:
    id: int
    artist: str
    album: str
    album_artist: str
    genre: str
    moods: list[str]
    region: str
    year: int
    playcount: int = 0
    genius_id: int = 0


@dataclass
class GeniusData:
    ids: dict[int, int] = field(default_factory=dict)              # track id -> genius id
    metadata: list[tuple[int, bytes]] = field(default_factory=list)
    similarities: list[tuple[int, bytes]] = field(default_factory=list)
    mixes: list[tuple[str, list[int]]] = field(default_factory=list)  # (name, seed track ids)


# ---------------------------------------------------------------- blobs
def key(text: str) -> int:
    """Stable non-zero 63-bit key for a string (artist, album ...); 0 for empty."""
    t = (text or "").strip().casefold()
    if not t:
        return 0
    return int.from_bytes(hashlib.sha1(t.encode()).digest()[:8], "little") & (2**63 - 1) or 1


def metadata_blob(keys: list[int]) -> bytes:
    return struct.pack(f"<{len(keys)}Q", *keys)


def similarities_blob(ids: list[int]) -> bytes:
    return struct.pack(f"<III{len(ids)}Q", 0, 4 + 8 * len(ids), len(ids), *ids)


def config_blob() -> bytes:
    """Apple's rules minus its genre table and its field-20 rule: our similarity
    lists already stay within related genres.
      op 3 spacing: (field, floor, distance, jitter) over metadata slots
           1 artist, 2 album, 3 album artist (Apple: 1/2/6/6, 2/2/10/6, 3/3/10/6)
      op 4 skip filter: reject tracks skipped more than played, >2 times this week
      op 5 jitter: some randomness in the first round
    then the control tail Apple writes: u64 0 (OR loop), u32 10, u32 20."""
    entries = [
        (3, 1, 2, 6, 6),
        (3, 2, 2, 10, 6),
        (3, 3, 3, 10, 6),
        (4, 2, 604800, 0, 50),
        (5, 70, 100),
    ]
    out = struct.pack("<I", len(entries))
    for e in entries:
        out += struct.pack(f"<{len(e)}I", *e)
    return out + struct.pack("<QII", 0, 10, 20)


# ---------------------------------------------------------------- similarity
def _profile(t: GTrack):
    return (t.genre, tuple(t.moods[:3]), t.region, t.year if 1000 < t.year < 3000 else 0)


def era_bonus(years_apart):
    """Score for two known release years this far apart (scalar or numpy array)."""
    import numpy as np

    d = np.abs(np.asarray(years_apart, dtype=np.float32))
    near = ERA_BONUS - (ERA_BONUS - ERA_EDGE) * d / ERA_YEARS
    far = np.maximum(ERA_EDGE - ERA_FALLOFF * (d - ERA_YEARS), ERA_FLOOR)
    return np.where(d <= ERA_YEARS, near, far)


def _profile_scores(profiles: list[tuple]):
    """Yields (profile index, score row over all profiles), in chunks."""
    import numpy as np

    genres = {g: i for i, g in enumerate(sorted({p[0] for p in profiles}))}
    moods = {m: i for i, m in enumerate(sorted({m for p in profiles for m in p[1]}))}
    n = len(profiles)
    g = np.array([genres[p[0]] for p in profiles])
    has_g = np.array([bool(p[0]) for p in profiles])
    r = np.array([REGIONS.index(p[2]) + 1 if p[2] in REGIONS else 0 for p in profiles])
    year = np.array([p[3] for p in profiles], dtype=np.int32)
    span = int(year.max()) + 1 if n else 1
    era = era_bonus(np.arange(span)).astype(np.float32)   # by years apart
    mw = np.zeros((n, max(1, len(moods))), dtype=np.float32)
    for i, p in enumerate(profiles):
        for w, m in zip(MOOD_WEIGHTS, p[1]):
            mw[i, moods[m]] = w
    for start in range(0, n, 512):
        sl = slice(start, min(n, start + 512))
        f = np.float32
        s = (mw[sl] @ mw.T) / f(3.0)                                    # shared moods
        s += f(4.0) * ((g[sl, None] == g[None, :]) & has_g[sl, None])
        s += f(1.5) * ((r[sl, None] == r[None, :]) & (r[sl, None] > 0))
        s -= f(0.75) * ((r[sl, None] > 0) != (r[None, :] > 0))           # region vs none
        known = (year[sl, None] > 0) & (year[None, :] > 0)
        s += np.where(known, era[np.abs(year[sl, None] - year[None, :])], f(0))
        for k, i in enumerate(range(sl.start, sl.stop)):
            yield i, s[k]


def _mix_name(genre: str, mood: str) -> str:
    g = genre.replace(" · ", "/").replace("Folk, World, & Country", "World")
    return mood if g in ("Other", "") else f"{mood} {g}"


def _best_first(row, sizes):
    """Profile indices by descending score, at least far enough to hold POOL
    tracks. Sorting only the best few hundred keeps 20k+ profiles fast; ties
    keep index order, as a full stable sort would."""
    import numpy as np

    n = len(row)
    k = min(n, 256)
    while True:
        if k >= n:
            return np.argsort(-row, kind="stable")
        part = np.argpartition(-row, k - 1)[:k]
        # include every profile tied with the k-th score so ties stay stable
        cut = row[part].min()
        part = np.flatnonzero(row >= cut)
        order = part[np.argsort(-row[part], kind="stable")]
        if sizes[order].sum() >= POOL or len(order) >= n:
            return order
        k *= 4


def build(tracks: list[GTrack], seed: int = 0) -> GeniusData:
    import numpy as np

    out = GeniusData()
    usable = [t for t in tracks if t.genre or t.moods]
    for t in usable:
        t.genius_id = t.id                    # track ids are stable and unique
        out.ids[t.id] = t.genius_id
    if not usable:
        return out

    by_profile: dict[tuple, list[GTrack]] = defaultdict(list)
    for t in usable:
        by_profile[_profile(t)].append(t)
    profiles = list(by_profile)
    sizes = np.array([len(by_profile[p]) for p in profiles])

    for i, row in _profile_scores(profiles):
        # Gather the best profiles until there are enough candidate tracks.
        order = _best_first(row, sizes)
        cum = np.cumsum(sizes[order])
        take = order[: int(np.searchsorted(cum, POOL)) + 1]
        pool = [t for j in take for t in by_profile[profiles[j]]]
        scores = np.repeat(row[take], sizes[take])
        weights = 1.0 + scores - scores.min()
        for t in by_profile[profiles[i]]:
            # Weighted sample without replacement (Efraimidis-Spirakis keys),
            # seeded per track so neighbours in one profile get different lists.
            rng = np.random.default_rng(seed * 1000003 + t.id)
            ranked = np.argsort(-(rng.random(len(pool)) ** (1.0 / weights)))
            chosen, per_artist = [], Counter()
            for c in (pool[k] for k in ranked):
                if c.id == t.id or (c.album and c.album == t.album):
                    continue
                a = c.artist.casefold()
                if a == t.artist.casefold() and per_artist[a] >= PER_ARTIST:
                    continue
                per_artist[a] += 1
                chosen.append(c.genius_id)
                if len(chosen) == SIMILAR:
                    break
            out.similarities.append((t.genius_id, similarities_blob(chosen)))
            out.metadata.append((t.genius_id, metadata_blob(
                [key(t.genre), key(t.artist), key(t.album), key(t.album_artist or t.artist)])))

    out.mixes = _mixes(usable, seed)
    return out


def _mixes(tracks: list[GTrack], seed: int) -> list[tuple[str, list[int]]]:
    """Up to 12 mixes from the biggest (genre, strongest mood) groups, at most
    two per genre so one genre does not take every slot."""
    groups: dict[tuple[str, str], list[GTrack]] = defaultdict(list)
    for t in tracks:
        if t.genre and t.moods:
            groups[(t.genre, t.moods[0])].append(t)
    per_genre, mixes = Counter(), []
    for (genre, mood), members in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        if len(members) < MIN_MIX_TRACKS or per_genre[genre] >= 2:
            continue
        per_genre[genre] += 1
        rnd = random.Random(seed * 7919 + len(mixes))
        # Favour tracks that get played, but keep variety across albums.
        members = sorted(members, key=lambda t: (-min(t.playcount, 5), rnd.random()))
        seeds, albums = [], Counter()
        for t in members:
            if albums[t.album] < 2:
                albums[t.album] += 1
                seeds.append(t.id)
            if len(seeds) == MIX_SEEDS:
                break
        name = _mix_name(genre, mood)
        if any(n == name for n, _ in mixes):
            continue
        mixes.append((name, seeds))
        if len(mixes) == MAX_MIXES:
            break
    return mixes


# ---------------------------------------------------------------- Extras.itdb
SCHEMA = """
CREATE TABLE IF NOT EXISTS genius_metadata (genius_id INTEGER NOT NULL, version INTEGER, data BLOB, PRIMARY KEY (genius_id));
CREATE TABLE IF NOT EXISTS genius_similarities (genius_id INTEGER NOT NULL, version INTEGER, data BLOB, PRIMARY KEY (genius_id));
CREATE TABLE IF NOT EXISTS genius_config (id INTEGER NOT NULL, version INTEGER, default_num_results INTEGER DEFAULT 0, min_num_results INTEGER DEFAULT 0, data BLOB, PRIMARY KEY (id), UNIQUE (version));
"""


def write_extras(root: str, data: GeniusData) -> None:
    """Replace the Genius tables in Extras.itdb (other tables are kept), via a
    copy that replaces the original only once it is complete."""
    path = os.path.join(root, EXTRAS)
    tmp = path + ".ipodsync-new"
    if os.path.exists(tmp):
        os.remove(tmp)
    if os.path.exists(path):
        shutil.copyfile(path, tmp)
    db = sqlite3.connect(tmp)
    try:
        db.executescript(SCHEMA)
        if not os.path.exists(path):
            db.execute("PRAGMA user_version = 2")
        with db:
            db.execute("DELETE FROM genius_config")
            db.execute("DELETE FROM genius_metadata")
            db.execute("DELETE FROM genius_similarities")
            if data.metadata:
                db.execute("INSERT INTO genius_config VALUES (1, ?, ?, ?, ?)",
                           (CONFIG_VERSION, DEFAULT_RESULTS, MIN_RESULTS, config_blob()))
                db.executemany("INSERT INTO genius_metadata VALUES (?, ?, ?)",
                               [(g, METADATA_VERSION, b) for g, b in data.metadata])
                db.executemany("INSERT INTO genius_similarities VALUES (?, ?, ?)",
                               [(g, SIMILARITIES_VERSION, b) for g, b in data.similarities])
        db.execute("VACUUM")
    finally:
        db.close()
    with open(tmp, "rb") as f:
        os.fsync(f.fileno())
    os.replace(tmp, path)
