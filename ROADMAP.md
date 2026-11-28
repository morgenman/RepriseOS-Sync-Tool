# Roadmap

Status as of 2026-11-26. Goals: (1) Opus/FLAC in Apple's OS, (2) files anywhere,
indexed by a computer-side tool, (3) Genius from the user's own tags,
(4) podcasts that behave like podcasts.

## Done
- iTunesDB reader/writer that keeps unknown bytes; hash58 signing (`ipodsync/`).
- RepriseOS fork (osos-lab), branch `custom-track-paths`:
  tracks can live anywhere, long and UTF-8 paths work, and `.MP3` is accepted.
- **Opus plays natively** (commit `3fa917b`): the reader factory (0x08200064) hands
  `.opus` to Apple's WAV reader over a virtual file that serves PCM decoded by
  Rockbox's libopus (`payload/codecs/`). Seeking and gapless work.
- **FLAC and hi-res/24-bit WAV** (uncommitted): Rockbox's libffmpegFLAC; 24-bit is
  rounded to 16; above 48 kHz is halved through half-band filters (bit-exact vs a
  numpy model). WAVs Apple can play stay on Apple's reader.
- **Decode-ahead thread** (uncommitted): `CodecDecodeTask` (native priority 60, like
  StreamCacheReadTask) fills a ~1.4 s ring per stream; Apple's reads are copies.
- Indexer (`ipodsync`): incremental scan with a cache, stable track IDs, Play Counts
  merge, safe writes; 47k tracks (MP3, M4A, WAV, Opus, FLAC).
- Tracks are written in ascending ID order: the firmware binary-searches them by ID.
  No mhod 52/53 sort indexes are written; the firmware sorts the library itself.
- **Album art**: ArtworkDB + .ithmb (5 Classic formats incl. 1069 = 142x142 for Now Playing, centre-cropped), one image per
  album folder (cover file or embedded art), incremental by image hash.
- **Playlists** from `Playlists/*.m3u(8)` on the iPod (case- and dash-insensitive).
- **Ogg Vorbis** through Rockbox's Tremor, same pipeline as Opus.
- **Podcasts** from `Podcasts/<show>/` on the iPod: mediatype podcast, remember
  position, skip when shuffling, unplayed dot, release date from the "[YYYY-MM-DD]"
  file name prefix, description from TDES/comment; the Podcasts playlist (flag 1) is
  flat in mhsd 2 and grouped by show in mhsd 3. Bookmarks are merged from Play Counts
  into the cache. Scrobbling: deferred.
- **Locations use 8.3 folder aliases** (long file names): Apple's FAT driver could not
  open some folders by long name (the Concerto album) though Linux reads them fine.

## Known issues
- 96 kHz FLAC is marginal: "Blinded" (Out of the Vein) skips; 176.4 kHz (Takemitsu,
  How Slow the Wind) cannot keep up on this CPU. Next: check disk vs CPU in the log,
  faster 24-bit LPC (ARM asm), and prioritising the stream being played.
- Faint pops on 24-bit WAV (Wingspan); artwork sometimes slow to appear while hi-res
  plays.
- 96 kHz tracks: the 16.16 sample-rate field in mhit 0x3C overflows (cosmetic).
- Albums with the same name by different artists ("THE ALBUM") interleave in the
  firmware's own sort. Needs Apple's collation or sort fields.

## Next
1. **Genius.** Similarity from genre (3 values, first = major) and mood (3 values,
   first = strongest, from sonic analysis), region grouping, and year. Native
   Genius is data-only (no firmware patch): Genius ID in mhit 0x1E4, the three
   genius tables in `Extras.itdb`, Genius Mixes as kind-32 playlists. Formats and
   plan in `docs/genius.md`. Done (2026-11-26): per-track Genius works well on the
   device; 12 Genius Mixes are written. Their covers come from mhod 54 (untested).
   Later: weight similarity by the years between two tracks; generated mix covers
   (name on a gradient, like Apple's default playlist art) if mhod 54 is not enough.
2. **Sorting like iTunes**: write sort fields (mhod 27-31) that ignore "The/A/An";
   look up how the Japanese-language index (kana jump letters) worked on the Classic.

## Later / nice to have
- On-The-Go playlists and on-device playlist edits written back.
- Upstream the path and extension fixes to RepriseOS.
- Remove the decoder diagnostics (trace log, factory probe) once things are stable.
