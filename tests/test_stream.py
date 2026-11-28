import struct

from ipodsync.build import Track, decoded_stream, mhit


def test_decoded_stream():
    assert decoded_stream(".opus", {"samplerate": 48000}) == (48000, 2)
    assert decoded_stream(".flac", {"samplerate": 192000, "channels": 2}) == (48000, 2)
    assert decoded_stream(".flac", {"samplerate": 88200, "channels": 1}) == (44100, 1)
    assert decoded_stream(".wav", {"samplerate": 44100, "channels": 2, "bits": 16}) == (0, 0)
    assert decoded_stream(".wav", {"samplerate": 96000, "channels": 6, "bits": 24}) == (48000, 2)
    assert decoded_stream(".mp3", {"samplerate": 44100}) == (0, 0)


def test_mhit_describes_served_pcm():
    t = Track(location="Music/a.opus", title="a", length_ms=207047, bitrate=142,
              samplerate=48000, size=3692379, filetype=b"WAV ",
              stream_rate=48000, stream_channels=2)
    h = bytes(mhit(t, bytes(8)).header)
    size, length = struct.unpack_from("<II", h, 0x24)
    bitrate, rate = struct.unpack_from("<II", h, 0x38)
    assert bitrate == 1536 and rate >> 16 == 48000 and length == 207047
    assert size == 44 + 207047 * 48000 // 1000 * 4
    assert struct.unpack_from("<I", h, 0x12C)[0] == size
