import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def test_unify_spellings():
    from ipodsync.build import Track
    from ipodsync.sync import unify_spellings
    ts = [Track(location=f"Music/{i}.mp3", title=str(i), artist=a, album_artist=aa, album=al)
          for i, (a, aa, al) in enumerate([
              ("System Of A Down", "System Of A Down", "Toxicity"),
              ("System of a Down", "System of a Down", "toxicity"),
              ("System of a Down", "System of a Down", "Toxicity"),
              ("Other", "Other", "toxicity"),
          ])]
    assert unify_spellings(ts) == 2
    assert {t.artist for t in ts[:3]} == {"System of a Down"}
    assert {t.album for t in ts[:3]} == {"Toxicity"}
    assert ts[3].album == "toxicity"   # another artist's album keeps its own spelling
