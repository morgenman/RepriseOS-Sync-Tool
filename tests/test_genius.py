import sqlite3
import struct

from ipodsync import genius, hash58
from ipodsync.build import Track, apply_tracks, genius_mix_id
from ipodsync.itunesdb import ITunesDB

from test_roundtrip import GUID, ORIG


def _tracks():
    out = []
    for i in range(400):
        genre = ("Electronic", "Jazz")[i % 2]
        moods = [("Energetic", "Relaxing")[i % 3 == 0], "Melodic", "Deep"]
        out.append(genius.GTrack(1000 + i, f"Artist {i % 37}", f"Album {i // 10}", "",
                                 genre, moods, "Japan" if i % 5 == 0 else "", 1990 + i % 30))
    out.append(genius.GTrack(2000, "Untagged", "X", "", "", [], "", 0))
    return out


def test_blobs():
    assert genius.similarities_blob([5, 6]) == struct.pack("<IIIQQ", 0, 20, 2, 5, 6)
    cfg = genius.config_blob()
    n, = struct.unpack_from("<I", cfg)
    assert n == 5 and len(cfg) == 4 + 3 * 20 + 20 + 12 + 16
    assert genius.key("") == 0 and genius.key("ABC") == genius.key("abc") != 0


def test_build_and_write(tmp_path, monkeypatch):
    monkeypatch.setattr(genius, "MIN_MIX_TRACKS", 50)
    tracks = _tracks()
    data = genius.build(tracks)
    assert 2000 not in data.ids and len(data.ids) == 400
    sims = dict(data.similarities)
    for t in tracks[:400]:
        flag, size, n = struct.unpack_from("<III", sims[t.id])
        ids = struct.unpack_from(f"<{n}Q", sims[t.id], 12)
        assert flag == 0 and size == 4 + 8 * n and n == genius.SIMILAR
        assert t.id not in ids and len(set(ids)) == n
        assert all(i in data.ids for i in ids)
        assert sum(1 for i in ids if tracks[i - 1000].album == t.album) == 0
    assert data.mixes and all(len(s) == genius.MIX_SEEDS or len(s) > 0 for _, s in data.mixes)

    (tmp_path / "iPod_Control/iTunes").mkdir(parents=True)
    genius.write_extras(str(tmp_path), data)
    db = sqlite3.connect(tmp_path / genius.EXTRAS)
    assert db.execute("SELECT id, version, default_num_results, min_num_results FROM genius_config"
                      ).fetchall() == [(1, 2, 25, 10)]
    assert db.execute("SELECT COUNT(*) FROM genius_metadata").fetchone()[0] == 400
    row = db.execute("SELECT data FROM genius_metadata WHERE genius_id = 1000").fetchone()[0]
    assert len(row) == 32

    lib = [Track(location=f"Music/{t.id}.mp3", title=str(t.id), id=t.id, dbid=t.id * 7,
                 art_id=0x64 + (t.id - 1000) // 10, art_dbid=(t.id - t.id % 10) * 7) for t in tracks]
    for t in lib:
        t.genius_id = data.ids.get(t.id, 0)
    out = apply_tracks(ITunesDB.from_bytes(ORIG), lib, seed=0, playlists=[],
                       genius_mixes=data.mixes)
    mhits = {m.get_u32(0x10): m for m in out.sections()[1].children[0].children}
    assert struct.unpack_from("<Q", mhits[1003].header, 0x1E4)[0] == 1003
    assert struct.unpack_from("<Q", mhits[2000].header, 0x1E4)[0] == 0
    for st in (2, 3):
        pls = out.sections()[st].children[0].children
        mixes = [p for p in pls if p.header[0x52] == 32]
        assert len(mixes) == len(data.mixes)
        assert [c.get_u32(0x18) for c in mixes[0].find(b"mhip")] == data.mixes[0][1]
        assert struct.unpack_from("<Q", mixes[0].header, 0x1C)[0] == \
            genius_mix_id(data.mixes[0][0])
    signed = hash58.sign(out.to_bytes(), GUID)
    assert ITunesDB.from_bytes(signed).to_bytes() == signed
