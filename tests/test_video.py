import shutil
import struct
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from ipodsync import video  # noqa: E402
from ipodsync.build import Track, mhit  # noqa: E402

FFMPEG = shutil.which("ffmpeg")


def make(path: Path, *args: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([FFMPEG, "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    "testsrc=size=320x240:rate=30", "-f", "lavfi", "-i", "sine", "-t", "1",
                    *args, str(path)], check=True)
    return path


@pytest.mark.skipif(not FFMPEG, reason="needs ffmpeg")
def test_probe_and_playability(tmp_path):
    ok = video.probe(make(tmp_path / "a.m4v", "-c:v", "libx264", "-profile:v", "baseline",
                          "-level", "3.0", "-pix_fmt", "yuv420p", "-c:a", "aac"))
    assert ok == {"codec": "avc1", "width": 320, "height": 240, "profile": 66, "level": 30}
    assert video.problem(ok, 1000) is None
    high = video.probe(make(tmp_path / "b.mp4", "-c:v", "libx264", "-profile:v", "high",
                            "-pix_fmt", "yuv420p", "-c:a", "aac"))
    assert "High" in video.problem(high, 1000)
    mov = video.probe(make(tmp_path / "c.mov", "-c:v", "mpeg4", "-c:a", "aac"))
    assert mov["codec"] == "mp4v" and video.problem(mov, 1000) is None
    assert video.problem({"codec": "hvc1", "width": 320, "height": 240}, 1000)
    assert video.problem({"codec": "avc1", "width": 1280, "height": 720,
                          "profile": 66, "level": 30}, 1000)


@pytest.mark.skipif(not FFMPEG, reason="needs ffmpeg")
def test_audio_only_mp4_has_no_video(tmp_path):
    p = tmp_path / "x.mp4"
    subprocess.run([FFMPEG, "-loglevel", "error", "-y", "-f", "lavfi", "-i", "sine", "-t", "1",
                    "-c:a", "aac", str(p)], check=True)
    assert video.probe(str(p)) == {}


def test_media_type_and_tv_fields():
    assert video.media_type("Videos/Movies/x.m4v", {}) == video.MOVIE
    assert video.media_type("Videos/Music Videos/x.m4v", {}) == video.MUSIC_VIDEO
    assert video.media_type("Videos/whatever.m4v", {}) == video.MUSIC_VIDEO
    assert video.media_type("Videos/Movies/x.m4v", {"media_kind": 10}) == video.TV_SHOW
    rel = "Videos/TV Shows/Some Show/Season 2/Pilot S02E05.m4v"
    assert video.media_type(rel, {}) == video.TV_SHOW
    assert video.tv_fields(rel, {}) == ("Some Show", 2, 5)
    assert video.tv_fields("Videos/TV Shows/Show/3x07 Name.m4v", {}) == ("Show", 3, 7)
    assert video.tv_fields(rel, {"tv_show": "Tagged", "season": 1, "episode": 9}) == ("Tagged", 1, 9)


def test_mhit_video_fields():
    t = Track(location="Videos/TV/x.m4v", title="Pilot", filetype=b"M4V ",
              kind="MPEG-4 video file", mediatype=video.TV_SHOW, season=2, episode=5,
              tv_show="Some Show", tv_episode="S02E05")
    h = mhit(t, bytes(8)).header
    assert struct.unpack_from("<III", h, 0xD0) == (video.TV_SHOW, 2, 5)
    assert h[0xB1] == 1 and h[0xA5] == 1 and h[0xA6] == 1
    assert h[0x18:0x1C] == b" V4M"
    kinds = {c.get_u32(12) for c in mhit(t, bytes(8)).children}
    assert {19, 20} <= kinds
    audio = mhit(Track(location="Music/a.mp3", title="a"), bytes(8)).header
    assert struct.unpack_from("<I", audio, 0xD0)[0] == 1 and audio[0xB1] == 0


@pytest.mark.skipif(not FFMPEG, reason="needs ffmpeg")
def test_video_frame_thumbnail(tmp_path):
    from ipodsync import artwork
    p = make(tmp_path / "t.m4v", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac")
    png = artwork.video_frame(str(p))
    assert png and png[:8] == b"\x89PNG\r\n\x1a\n"
    rendered = artwork.render(png, artwork.VIDEO_FORMATS)
    assert sorted(r[0] for r in rendered) == sorted(artwork.VIDEO_FORMATS)

