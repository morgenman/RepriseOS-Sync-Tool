import struct
from pathlib import Path

from ipodsync import hash58
from ipodsync.itunesdb import ITunesDB

DATA = Path(__file__).resolve().parent.parent / "testdata"
ORIG = (DATA / "iTunesDB.orig").read_bytes()
GUID = hash58.parse_guid("000A27001234ABCD")


def test_original_signature_verifies():
    assert hash58.verify(ORIG, GUID)


def test_roundtrip_is_byte_identical():
    assert ITunesDB.from_bytes(ORIG).to_bytes() == ORIG


def test_resign_reproduces_original():
    out = hash58.sign(ITunesDB.from_bytes(ORIG).to_bytes(), GUID)
    assert out == ORIG


def test_structure():
    db = ITunesDB.from_bytes(ORIG)
    assert db.version == 0x70
    secs = db.sections()
    assert sorted(secs) == [1, 2, 3, 4, 5]
    assert secs[1].children[0].tag == b"mhlt"
    assert len(secs[1].children[0].children) == 0  # no tracks yet


def test_apply_tracks_builds_consistent_db():
    from ipodsync.build import Track, apply_tracks

    tracks = [
        Track(location="Music/B/b.mp3", title="beta", artist="B", album="X", track_nr=2),
        Track(location="Music/A/a.mp3", title="Alpha", artist="A", album="X", track_nr=1),
        Track(location="Music/日本/c.m4a", title="ガンマ", artist="C", album="Y",
              filetype=b"M4A ", kind="AAC audio file"),
    ]
    db = apply_tracks(ITunesDB.from_bytes(ORIG), tracks, seed=0)
    out = hash58.sign(db.to_bytes(), GUID)
    again = ITunesDB.from_bytes(out)
    assert again.to_bytes() == out and hash58.verify(out, GUID)
    secs = again.sections()
    assert len(secs[1].children[0].children) == 3
    assert len(secs[4].children[0].children) == 3  # (X,B) (X,A) (Y,C)
    master = secs[2].children[0].children[0]
    assert len(master.find(b"mhip")) == 3
    # The firmware sorts the library itself; we must not ship our own order
    # (mhod 52), only jump tables (mhod 53) whose starts follow its order.
    assert not [m for m in master.find(b"mhod") if m.get_u32(12) == 52]
    jumps = {struct.unpack_from("<I", m.body, 0)[0]: m for m in master.find(b"mhod")
             if m.get_u32(12) == 53}
    assert set(jumps) == {3, 4, 5, 7, 18}
    songs = jumps[3].body
    n = struct.unpack_from("<I", songs, 4)[0]
    entries = [struct.unpack_from("<HHII", songs, 16 + 12 * i) for i in range(n)]
    # Alpha, beta (A, B), then the katakana title in its own row
    assert [(chr(l), s, c) for l, _, s, c in entries] == [("A", 0, 1), ("B", 1, 1), ("カ", 2, 1)]


def test_tracks_written_in_ascending_id_order():
    """The firmware binary-searches tracks by ID; out-of-order records vanish."""
    from ipodsync.build import Track, apply_tracks

    tracks = [Track(location=f"Music/{n}.mp3", title=str(n), id=i)
              for n, i in enumerate([38353, 1049, 0, 1014, 9000000, 0])]
    db = apply_tracks(ITunesDB.from_bytes(ORIG), tracks, seed=0)
    secs = db.sections()
    ids = [m.get_u32(0x10) for m in secs[1].children[0].children]
    assert ids == sorted(ids) and len(set(ids)) == 6
    assert ids[:4] == [1014, 1049, 38353, 9000000]  # new tracks follow the highest ID
    master = secs[2].children[0].children[0]
    assert [c.get_u32(24) for c in master.find(b"mhip")] == ids


def test_playlists_from_m3u(tmp_path):
    from ipodsync.build import Track, apply_tracks
    from ipodsync.sync import read_playlists

    (tmp_path / "Playlists").mkdir()
    (tmp_path / "Playlists" / "Codec Tests.m3u8").write_text(
        "#EXTM3U\n/music/a/B.flac\n../Music/A/a.opus\nMusic\\A\\c.wav\nMusic/missing.mp3\n",
        encoding="utf-8")
    ids = {"Music/A/a.opus": 1001, "Music/A/b.flac": 1002, "Music/A/c.wav": 1003}
    pls = read_playlists(str(tmp_path), ids)
    assert pls == [("Codec Tests", [1002, 1001, 1003])]
    tracks = [Track(location=p, title=p, id=i) for p, i in ids.items()]
    db = apply_tracks(ITunesDB.from_bytes(ORIG), tracks, seed=0, playlists=pls)
    for st in (2, 3):
        lst = db.sections()[st].children[0].children
        assert [p.header[0x14] for p in lst] == [1, 0]
        assert [c.get_u32(24) for c in lst[1].find(b"mhip")] == [1002, 1001, 1003]
    assert read_playlists(str(tmp_path / "nowhere"), ids) is None


def test_podcasts():
    from ipodsync.build import Track, apply_tracks
    from ipodsync.library import Row
    from ipodsync.sync import make_podcast

    row = Row("Podcasts/Show B/[2026-06-12] Ep 2.mp3", 1, 1, 1003, 0, 0,
              {"description": "<p>Hi &amp; bye</p>"}, None, bookmark=61000)
    ep2 = Track(location=row.path, title="Ep 2", artist="x" * 100, album="tag album", id=1003)
    make_podcast(ep2, row.path, row)
    assert (ep2.album, ep2.artist, ep2.description, ep2.bookmark_ms) == \
        ("Show B", "Show B", "Hi & bye", 61000)
    ep1 = Track(location="Podcasts/Show B/e1.mp3", title="Ep 1", album="Show B",
                podcast=True, released=ep2.released - 86400, id=1002)
    a = Track(location="Podcasts/Show A/a.mp3", title="A1", album="Show A", podcast=True, id=1004)
    song = Track(location="Music/s.mp3", title="song", id=1001)
    db = apply_tracks(ITunesDB.from_bytes(ORIG), [song, ep1, ep2, a], seed=0, playlists=[])
    mhits = {m.get_u32(0x10): m for m in db.sections()[1].children[0].children}
    assert mhits[1001].get_u32(0xD0) == 1 and mhits[1003].get_u32(0xD0) == 4
    assert bytes(mhits[1003].header[0xA5:0xA7]) == b"\x01\x01"
    assert mhits[1003].get_u32(0x6C) == 61000 and mhits[1003].header[0xB2] == 2
    flat = db.sections()[2].children[0].children
    assert len(flat) == 2 and struct.unpack_from("<H", flat[1].header, 0x2A)[0] == 1
    assert [c.get_u32(0x18) for c in flat[1].find(b"mhip")] == [1004, 1003, 1002]
    grouped = db.sections()[3].children[0].children[1].find(b"mhip")
    heads = [c for c in grouped if c.get_u32(0x10) == 0x100]
    assert [h.children[0].body[16:].decode("utf-16-le") for h in heads] == ["Show A", "Show B"]
    assert [(c.get_u32(0x18), c.get_u32(0x20)) for c in grouped if c.get_u32(0x10) == 0] == [
        (1004, heads[0].get_u32(0x14)), (1003, heads[1].get_u32(0x14)), (1002, heads[1].get_u32(0x14))]
    out = hash58.sign(db.to_bytes(), GUID)
    assert ITunesDB.from_bytes(out).to_bytes() == out
