# Genius on the iPod Classic (firmware 2.0.5): research notes

Status 2026-11-26. Sources:
- Disassembly of OSOS 2.0.5: the Ghidra project in ~/tools/ghidra-projects/osos, with
  helper scripts in ~/tools/ghidra-scripts (StrRefs, Callers, Lookup).
- The iPod nano 5G/6G reverse engineering at https://github.com/dotm5/Genius-Mix-Research
  (docs in Chinese). The Classic runs the same Genius engine and the same three SQL
  queries, so its blob layouts apply here. Anything marked *nano* has not been
  checked on the Classic yet.

## Where the data lives

| Data | Location |
|---|---|
| Per-track Genius ID | iTunesDB mhit **0x1E4, u64** (in RAM at song record +0x118). Zero means "no Genius info for this track". |
| Genius tables | `iPod_Control/iTunes/Extras.itdb` (SQLite): `genius_config`, `genius_metadata`, `genius_similarities` |
| Genius Mixes | iTunesDB playlists (mhyp) whose distinguished kind is **32** (header byte 0x52; 0x50 holds the same value as a u16). Their mhip members are the mix's seed tracks. |
| Genius Mix cover | mhyp **mhod 54**: a list of u64 track dbids. The importer resolves each to a track (FUN_08045e2c) and keeps one at playlist+0x218; the mix shows that track's album art. iTunes showed a mosaic of four album covers. |
| Genius playlist length | iTunesDB mhbd **0xA4 = 25** (target) and **0xA6 = 10** (minimum), u16. iTunes already wrote these into our template header. |
| Saved Genius playlists | Files named `GeniusPlaylist_*`, handled next to `OTGPlaylistInfo_*` (FUN_08108580); still to look at. |

The firmware runs these queries (strings at 0x0822a00c and 0x083ecba0/0x083ecbec):

```sql
SELECT version, data FROM genius_config;
SELECT genius_id, version, data FROM genius_metadata WHERE genius_id = ?1;
SELECT genius_id, data FROM genius_similarities WHERE genius_id = ?1;
```

Table definitions. These are exactly what the Classic's own Extras.itdb holds: it has
only these three tables, all empty, with `PRAGMA user_version = 2`, 4096-byte pages and
UTF-8 encoding.

```sql
CREATE TABLE genius_config (id INTEGER NOT NULL, version INTEGER,
  default_num_results INTEGER DEFAULT 0, min_num_results INTEGER DEFAULT 0,
  data BLOB, PRIMARY KEY(id), UNIQUE(version));
CREATE TABLE genius_metadata (genius_id INTEGER NOT NULL, version INTEGER,
  data BLOB, PRIMARY KEY(genius_id));
CREATE TABLE genius_similarities (genius_id INTEGER NOT NULL, version INTEGER,
  data BLOB, PRIMARY KEY(genius_id));
```

Supported versions: 1 to 20 for config, metadata and similarities alike. These come
from FUN_082c1744 and are reported to iTunes in SysInfoExtended as
GeniusConfig/Metadata/SimilaritiesMin/MaxVersion.

## How it gets used

- **Is Genius available?** FUN_08191d9c opens Extras.itdb and reads the config row.
  A non-empty row sets the "Genius available" flag. No row means no Genius menus.
- **Genius from the current track** (FUN_08122088): reads the track's Genius ID
  (MediaItem vtable slot 0x164, i.e. FUN_0829acd8, which reads record+0x118). If it is
  zero, the firmware shows "no Genius info". Otherwise it builds a request with the
  mhbd 0xA4/0xA6 counts and runs the engine.
- **Genius Mix** (FUN_081abc00, then FUN_082c13c0): collects the Genius IDs of the mix
  playlist's members. It samples up to 100 seeds with an LCG and starts from the first
  seed that has metadata. Mix target is 10 tracks and the minimum is 2. The queue is
  refilled while playing.
- **At library load** (FUN_0805d6c8), playlists are sorted by their flags at
  playlist+0x1ac:
  - 0x40 (kind 32) go to the Genius Mix list (+0xf74).
  - 0x10 is the podcast playlist.
  - 0x20 (kind 34, apparently iTunes U) gets its own list.
  - Everything else is a normal playlist.

  The Genius Mixes screen shows at most **12** mixes.
- **Engine:**
  - FUN_0825f7d4 creates it, with a 1.5 MB working pool.
  - FUN_0825f3d0 parses the config.
  - FUN_0825ee10 fetches metadata. Its debug strings ("fetch metadata (track_id = %llu)")
    match the nano's engine.
  - zlib 1.2.3 is linked in for compressed similarity records.

## Blob formats (*nano*, matched by the Classic's config parser)

**genius_metadata.data**: an array of little-endian u64 constraint keys, with
count = len/8. Constraints pick a slot by "field"; an index past the end reads 0.
- Slot 0 is the cluster key that the genre whitelist (op 2) looks up.
- The other slots are keys used for spacing (artist, album, ...).
- 32 bytes (4 slots) is enough. Apple's own data uses 168 bytes (21 slots).

**genius_similarities.data**, uncompressed:
`u32 flag=0, u32 payload_size=4+8N, u32 N, N x u64 candidate genius_id`.
A non-zero flag means a zlib payload behind a 56-byte header. We would only write
uncompressed records.

**genius_config.data**: `u32 entry_count`, then entries `u32 op` + parameters, then an
optional tail of `u64` (loop mode, 0 = OR) and `u32` (default 50 on the Classic).

| op | Meaning | Parameters |
|---|---|---|
| 1, 3 | spacing: the same key may not repeat within `distance` tracks (relaxed down to `floor`) | field, floor, distance, jitter (4 x u32) |
| 2 | cluster adjacency whitelist on `metadata[field]` | field, count, then per cluster: u64 id, u32 n, n x u64 neighbours |
| 4 | skip filter (recently and often skipped tracks are rejected) | min_skips, window_s, play_gap, skip_pct |
| 5 | random jitter | first-round threshold, later threshold |

Apple's config (151,212 bytes) contains:
- a 591-cluster genre graph as op 2;
- spacing on fields 1, 2 and 3;
- a skip filter of (2, 604800, 0, 50);
- jitter of (70, 100);
- op 1 spacing on field 20.

A compact config without op 2 (108 bytes) was verified on the nano. Because op 2 is
just a graph over our own cluster ids, **we can build it from our own genre tags**.

## Plan for ipodsync

1. **Genius IDs.** Give every music track one (for example its dbid) and write it to
   mhit 0x1E4. Podcasts get 0.
2. **genius_metadata rows.** Slots:
   - 0: genre cluster (from "Major; Style");
   - 1: artist;
   - 2: album;
   - 3: album artist (or a region key).
3. **genius_similarities rows.** The 20 to 40 nearest tracks by genre (major, then
   style), mood (the first mood weighted highest), region and year. Exclude the same
   album, and cap how many come from the same artist.
4. **genius_config row.** Contents:
   - op 2 built from our genre graph: styles of one major genre are adjacent to each
     other, plus hand-picked links between majors;
   - op 3 spacing on artist and album;
   - op 4 skip filter;
   - op 5 jitter;
   - the tail.

   Store it as id 1, version 2, 25/10.
5. **Genius Mixes.** Up to 12 mhyp with kind 32 at 0x50/0x52. Each has 20 to 50 seed
   tracks drawn from a genre/mood cluster and is named after it. Regenerate them on
   every sync.
6. **Writing Extras.itdb.** Write the three tables in one transaction and leave other
   tables (chapters) alone.

## Still to check on the device

- Whether the firmware checks the version column against 1 to 20.
- Whether mixes need anything besides kind 32 (artwork, a smart-playlist mhod 50/51
  with `smart_is_genius`).
- The `GeniusPlaylist_*` file format, so saved Genius playlists can be read back
  like On-The-Go playlists.
- Payload space: the RepriseOS patch area has about 1 KB free. Native Genius needs no
  firmware patches, though, only data.
