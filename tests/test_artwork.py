import json
import io
import sqlite3
import struct

from PIL import Image

from ipodsync import artwork


def _walk(b, o=0):
    """Parse an ArtworkDB record tree; return (tag, children) checking lengths."""
    tag, hlen = b[o:o + 4], struct.unpack_from("<I", b, o + 4)[0]
    if tag in (b"mhli", b"mhla", b"mhlf"):
        n = struct.unpack_from("<I", b, o + 8)[0]
        p, kids = o + hlen, []
        for _ in range(n):
            k, p = _walk(b, p)
            kids.append(k)
        return (tag, kids), p
    total = struct.unpack_from("<I", b, o + 8)[0]
    p, kids = o + hlen, []
    if tag == b"mhod" and struct.unpack_from("<H", b, o + 12)[0] == 3:
        n = struct.unpack_from("<I", b, o + 0x18)[0]
        return (tag, b[o + 0x24:o + 0x24 + n].decode("utf-16-le")), o + total
    if tag == b"mhod" and struct.unpack_from("<H", b, o + 12)[0] == 6:
        assert b[p:p + 4] == b"mhaf"            # opaque body, as iTunes writes it
        return (tag, "mhaf"), o + total
    while p < o + total:
        k, p = _walk(b, p)
        kids.append(k)
    assert p == o + total, (tag, p, o + total)
    return (tag, kids), p


def _jpeg(color, size=(500, 400)):
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "JPEG")
    return buf.getvalue()


def test_artwork_build(tmp_path):
    from mutagen.flac import FLAC, Picture
    import shutil, subprocess
    (tmp_path / "Music/A/X").mkdir(parents=True)
    (tmp_path / "Music/B/Y").mkdir(parents=True)
    (tmp_path / "Music/A/X/cover.jpg").write_bytes(_jpeg((255, 0, 0)))
    for n in ("1.mp3", "2.mp3"):
        (tmp_path / "Music/A/X" / n).write_bytes(b"not really audio")
    flac = tmp_path / "Music/B/Y/1.flac"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
                    "-t", "0.2", str(flac)], check=True)
    f = FLAC(flac)
    pic = Picture()
    pic.type, pic.mime, pic.data = 3, "image/jpeg", _jpeg((0, 0, 255), (300, 300))
    f.add_picture(pic)
    f.save()

    tracks = [artwork.ArtTrack(1001, 11, "Music/A/X/1.mp3"),
              artwork.ArtTrack(1002, 12, "Music/A/X/2.mp3"),
              artwork.ArtTrack(1003, 13, "Music/B/Y/1.flac")]
    db = sqlite3.connect(":memory:")
    logs = []
    links = artwork.build(str(tmp_path), tracks, db, logs.append, jobs=2)
    assert links[1001] == links[1002] and links[1001][0] != links[1003][0]
    assert {links[1001][0], links[1003][0]} == {0x64, 0x65}

    art = tmp_path / artwork.ARTWORK
    raw = (art / "ArtworkDB").read_bytes()
    (tag, sections), end = _walk(raw)
    assert tag == b"mhfd" and end == len(raw) and len(sections) == 3
    mhli = sections[0][1][0]
    assert mhli[0] == b"mhli" and len(mhli[1]) == 2
    names = {mhni[1][0][1] for mhii in mhli[1] for mhod in mhii[1] if mhod[1] != "mhaf"
             for mhni in mhod[1]}
    assert names == {f":F{fid}_1.ithmb" for fid in artwork.ALBUM_FORMATS}
    assert all(mhii[1][-1] == (b"mhod", "mhaf") for mhii in mhli[1])
    for fid in artwork.ALBUM_FORMATS:
        assert (art / f"F{fid}_1.ithmb").stat().st_size == 2 * artwork.slot_bytes(fid)
    assert artwork.slot_bytes(1061) == 6160 and not (art / "F1068_1.ithmb").exists()
    o = raw.find(b"mhni")
    while o >= 0:                                    # size repeated at 0x28, as iTunes does
        assert struct.unpack_from("<I", raw, o + 0x28) == struct.unpack_from("<I", raw, o + 0x18)
        o = raw.find(b"mhni", o + 4)

    logs.clear()
    again = artwork.build(str(tmp_path), tracks, db, logs.append, jobs=2)
    assert again == links and "0 images to render" in " ".join(logs)
    assert (art / "F1060_1.ithmb").stat().st_size == 2 * 320 * 320 * 2

    # a cache missing one format gets just that format, appended
    for h, nb, thumbs in db.execute("SELECT hash, bytes, thumbs FROM art_images").fetchall():
        kept = [t for t in json.loads(thumbs) if t[0] != 1055]
        db.execute("UPDATE art_images SET thumbs=? WHERE hash=?", (json.dumps(kept), h))
    (art / "F1055_1.ithmb").unlink()
    logs.clear()
    third = artwork.build(str(tmp_path), tracks, db, logs.append, jobs=2)
    assert third == links and "2 images to render" in " ".join(logs)
    assert (art / "F1055_1.ithmb").stat().st_size == 2 * 128 * 128 * 2
    assert (art / "F1060_1.ithmb").stat().st_size == 2 * 320 * 320 * 2   # untouched

    # a playlist cover: a mosaic image whose record names the playlist id
    logs.clear()
    with_cover = artwork.build(str(tmp_path), tracks, db, logs.append, jobs=2,
                               playlists=[(0xABCDEF, [1001, 1003])])
    assert with_cover == links and "1 playlist covers" in " ".join(logs)
    raw = (art / "ArtworkDB").read_bytes()
    (tag, sections), end = _walk(raw)
    mhiis = sections[0][1][0][1]
    assert len(mhiis) == 3
    import struct as _s
    assert [_s.unpack_from("<Q", raw, 0)[0] for _ in [0]]  # walk sanity
    pos = raw.find(b"mhii")
    songs = []
    while pos != -1:
        songs.append(_s.unpack_from("<Q", raw, pos + 0x14)[0])
        pos = raw.find(b"mhii", pos + 4)
    assert songs[-1] == 0xABCDEF and songs[:2] == [11, 13]
    assert (art / "F1069_1.ithmb").stat().st_size == artwork.slot_bytes(1069)   # mix list cover

    # dropping the playlist and an album leaves dead space; compaction keeps
    # only live thumbnails, byte for byte, and the cache follows them
    blue = artwork._thumb(str(art), artwork.ArtCache(db).image(
        db.execute("SELECT hash FROM art_sources WHERE dir='Music/B/Y'").fetchone()[0]), 1060)
    monkey_min, monkey_share = artwork.COMPACT_MIN_BYTES, artwork.COMPACT_SHARE
    artwork.COMPACT_MIN_BYTES, artwork.COMPACT_SHARE = 0, 0.0
    try:
        logs.clear()
        only_b = artwork.build(str(tmp_path), tracks[2:], db, logs.append, jobs=2)
    finally:
        artwork.COMPACT_MIN_BYTES, artwork.COMPACT_SHARE = monkey_min, monkey_share
    assert "compacting" in " ".join(logs) and list(only_b) == [1003]
    assert db.execute("SELECT COUNT(*) FROM art_images").fetchone()[0] == 1
    for fid in artwork.ALBUM_FORMATS:
        assert (art / f"F{fid}_1.ithmb").stat().st_size == artwork.slot_bytes(fid)
    assert not (art / "F1069_1.ithmb").exists() and not (art / ".compact").exists()
    placed = artwork.ArtCache(db).image(
        db.execute("SELECT hash FROM art_sources WHERE dir='Music/B/Y'").fetchone()[0])
    assert artwork._thumb(str(art), placed, 1060).tobytes() == blue.tobytes()
    _walk((art / "ArtworkDB").read_bytes())
