# iPod Classic 7G custom firmware: project handoff

## Hardware / current state
- iPod Classic 7G, SD-card mod, Windows-formatted (FAT32).
- Currently dual-boots Rockbox + stock Apple firmware. Stock side holds ALL 54 clickwheel games, already set up. **Must not lose these.**

## Goals (priority order)
1. **Opus playback inside Apple's OS** (not via Rockbox).
2. **Files organized however I like** on the drive, no iTunes. Workflow: copy files onto the iPod, run an indexer on the computer, done.
3. **Genius-like similarity built from my own tags.** My metadata is very particular, so ask me for the tag schema before designing this.

## Plan agreed so far
- Base: fork **RepriseOS** (github.com/lgreitis/osos-lab). It patches Apple firmware 2.0.5 for the 6G/6.5G/7G, is GPL-3, ships Ghidra tooling, and triple-boots RepriseOS / Apple OS (Menu) / Rockbox (Play/Pause). Uses the wInd3x BootROM exploit + Rockbox bootloader.
- Test bed: the community QEMU emulator for the Classic 6G (S5L8702) that boots unmodified retailOS (rough: no audio yet).
- **Indexer (computer side, Python):** walk the drive, read tags (mutagen), write iTunesDB entries whose location points at files *wherever they are* (not iPod_Control/Music/F**), incremental via path+size+mtime cache, sign with hash58 (port from libgpod/pygpod). **Must preserve every entry/file it did not create** (games, auth data, iTunes-written data).
- **Opus:** reuse Rockbox's fixed-point Opus codec (GPL-compatible). In Ghidra, find (a) the DB-load file-type check, (b) the decoder dispatch / common decoder interface, (c) duration/seek handling. Start with a short spike on decoder dispatch; fallback = indexer transcodes Opus to AAC.
- **Genius:** indexer builds a similarity table from tags (+ optionally MusicBrainz IDs via Picard and an offline artist-similarity table from ListenBrainz/MusicBrainz dumps). First output plain playlists, later a RepriseOS menu (or Apple's native Genius format if it's easy to reverse).

## Build order
1. Full SD card image backup + run `ipod_inspect.py` (read-only) to learn where games/auth live and how the DB is signed.
2. Indexer v1 (MP3/AAC, custom paths). First test: one entry pointing outside iPod_Control and confirm it plays on stock 2.0.5.
3. Opus spike -> implementation in RepriseOS fork.
4. Indexer v2 (Opus entries).
5. Genius.

## Files
- `ipod_inspect.py`: read-only iTunesDB/iPod_Control inspector. `python ipod_inspect.py E:\ --backup D:\ipod-backup`
