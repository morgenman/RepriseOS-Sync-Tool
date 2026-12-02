# ipodsync

Build an iPod Classic library from the files on the iPod itself. You copy music
onto the iPod however you like, run `ipodsync`, and it writes Apple's database.
There's no iTunes and no `iPod_Control/Music/F00` folders.

It's written for [repriseos-with-more-codecs](https://github.com/morgenman/repriseos-with-more-codecs),
a RepriseOS fork of Apple's 2.0.5 firmware that also plays Opus, FLAC, Ogg Vorbis
and high-resolution WAV. MP3, AAC, ALAC and 16-bit WAV play on stock firmware as well.

## What it does

- **Tracks anywhere.** It indexes `Music/` and `Podcasts/` (or the folders you
  name) and points each track at the file where it is.
  - Locations use FAT 8.3 short names, because Apple's FAT driver fails to open
    some long names.
- **Opus, FLAC, Vorbis and hi-res WAV.** These are described as the 16-bit PCM the
  firmware decodes them to: WAV type, PCM bitrate, size and sample rate. Apple's
  player sizes its read-ahead from these fields.
- **Incremental.** Tags are cached in `/.ipodsync/cache.sqlite` on the iPod, keyed
  by path, size and modification time.
  - Track IDs stay stable between syncs.
  - Play counts, skips, ratings and bookmarks are merged back from Apple's
    `Play Counts` file.
- **Album artwork.** It uses a cover file in the album folder or embedded art,
  rendered to the Classic's five artwork formats. Images are shared per album and
  only re-rendered when they change.
- **Playlists** from `Playlists/*.m3u` and `*.m3u8` on the iPod.
- **Genius and Genius Mixes** built from your own tags. This expects Discogs-style
  genres (`Major; Style`) and mood tags. See [docs/genius.md](docs/genius.md).
- **Videos** from `Videos/`: movies, TV shows and music videos in the iPod's Videos
  menus. The iTunes media kind and TV tags are used when the file has them;
  otherwise the folder decides: `Videos/Movies/`, `Videos/Music Videos/`, or
  `Videos/TV Shows/<Show>/[Season N/]` with `S01E02` or `1x02` in the file name.
  Anything else is a music video. Each video's thumbnail is its embedded cover
  (e.g. a movie poster), else the frame halfway through it (needs `ffmpeg`). The Classic plays H.264 Baseline (up to level
  3.0) or MPEG-4 at up to 640x480 in `.m4v`, `.mp4` or `.mov`; other videos are left
  out and listed with an ffmpeg command that converts them.
- **Podcasts** from `Podcasts/<show>/`. A `[YYYY-MM-DD]` prefix on the file name
  sets the release date, and they show up as podcasts on the iPod.
- **Safe writes.** It keeps every database entry and file it didn't create, such
  as games and other data. It signs the database with hash58 for the iPod's
  FireWire GUID, and keeps the previous database as `iTunesDB.prev`.
  - If more than 10% of the library would disappear in one sync (a pulled cable,
    say), it refuses unless you pass `--allow-mass-removal`.

## Requirements

- Linux. It reads 8.3 names through the vfat driver (`VFAT_IOCTL_READDIR_BOTH`), so
  mount the iPod with the kernel's `vfat` driver. Other systems are untested.
- Python 3.11 or newer, with `mutagen`, `pillow` and `numpy`.
- An iPod Classic (6G, 6.5G or 7G) formatted FAT32, in disk mode.

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

## Usage

1. Back up the iPod's disk, at least `iPod_Control/`, the first time you use it.
2. Copy music onto the iPod in any folder layout under `Music/`, podcasts under
   `Podcasts/<show>/`, and playlists into `Playlists/`.
3. Run:

   ```sh
   .venv/bin/python -m ipodsync /run/media/$USER/IPOD
   ```

   Use `--dry-run` first to see what it would do; it writes no database.
4. Eject the iPod before unplugging it.

The first sync reads every file's tags and renders artwork, which takes a while on
a large library. Later syncs only read new or changed files.

| Option | |
|---|---|
| `--dry-run` | Scan and report; don't write the database. |
| `--folder DIR` | Index this folder (repeatable). Default: `Music`, plus `Podcasts` if present. |
| `--jobs N` | Parallel tag readers (default 16). |
| `--no-art` / `--no-genius` | Skip artwork or Genius. |
| `--guid HEX` | The iPod's FireWire GUID (16 hex digits). Normally detected from SysInfo or the USB serial. |
| `--allow-mass-removal` | Allow removing more than 10% of the library in one sync. |
| `--long-folder-names` | Write full names instead of 8.3 short names. |

`ipod_inspect.py` is a separate, read-only tool that prints what is in an iPod's
database.

## Tests

```sh
.venv/bin/pip install pytest
.venv/bin/python -m pytest -q tests
```

## Credits

- [libgpod](https://sourceforge.net/projects/gtkpod/): hash58 is a port of
  `itdb_hash58.c` by Christophe Fergeau, based on wtbw's proof of concept (BSD
  licence, notice in `ipodsync/hash58.py`). The iTunesDB, ArtworkDB and Play
  Counts layouts follow libgpod.
- [Genius-Mix-Research](https://github.com/dotm5/Genius-Mix-Research): the Genius
  table and blob layouts.
- [mutagen](https://github.com/quodlibet/mutagen), [Pillow](https://python-pillow.org)
  and [NumPy](https://numpy.org).

## Licence

GPL-3.0 (see `COPYING`).
