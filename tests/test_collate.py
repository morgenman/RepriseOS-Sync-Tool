"""collate.py against cases checked on the firmware's own compare (0x0803a574,
run in an emulator over 20k random pairs: 0 mismatches)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from ipodsync import collate  # noqa: E402


def test_firmware_order():
    c = collate.compare
    assert c("ABBA", "abba") == 0                 # case-insensitive
    assert c("Éric", "eric") == 0                 # accent-insensitive
    assert c("  abc", "abc") == 0                 # leading spaces skipped
    assert c("", "a") == 1 and c("a", "") == -1   # empty sorts last
    assert c("Łona", "0x") == -1                  # U+0100 and up before digits
    assert c("Z", "あ") == -1 and c("あ", "ア") == -1 and c("ア", "亜") == -1
    assert c("abc", "abcd") == -1                 # a prefix first


def test_jump_letters():
    j = lambda s: chr(collate.jump_letter(collate.key(s)))
    assert [j(s) for s in ("abba", "Éric", "9", "ぎ", "ヨルシカ", "米津", "환불", "")] == \
        ["A", "E", "#", "か", "ヤ", "米", "ㅎ", "#"]
