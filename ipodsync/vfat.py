"""Read FAT 8.3 short-name aliases on a mounted Linux vfat filesystem.

Uses VFAT_IOCTL_READDIR_BOTH, which returns the short and long name of each
directory entry. Works as a normal user on a mounted volume.
"""
import fcntl
import os
import struct

_DIRENT = struct.Struct("@qqH256s")       # struct __fat_dirent (x86_64 / aarch64)
_DIRENT_SIZE = (_DIRENT.size + 7) // 8 * 8
VFAT_IOCTL_READDIR_BOTH = (2 << 30) | ((2 * _DIRENT_SIZE) << 16) | (ord("r") << 8) | 1


def short_names(directory: str) -> dict[str, str]:
    """Map long name -> 8.3 short name for every entry in `directory`."""
    out = {}
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        while True:
            buf = bytearray(2 * _DIRENT_SIZE)
            n = fcntl.ioctl(fd, VFAT_IOCTL_READDIR_BOTH, buf)
            if n <= 0:
                break
            _, _, slen, sname = _DIRENT.unpack_from(buf, 0)
            _, _, llen, lname = _DIRENT.unpack_from(buf, _DIRENT_SIZE)
            short = sname[:slen].decode("cp437")
            long_ = lname[:llen].decode("utf-8", "surrogateescape") if llen else short
            out[long_] = short
    finally:
        os.close(fd)
    return out


def short_path(root: str, relpath: str) -> str:
    """Translate 'Music/Long Name/file.mp3' into its 8.3 alias path."""
    parts, cur = [], root
    for comp in relpath.strip("/").split("/"):
        parts.append(short_names(cur).get(comp, comp))
        cur = os.path.join(cur, comp)
    return "/".join(parts)
