"""Private, session-lifetime PTY output, independent of screen replay."""

import os
import tempfile
from typing import BinaryIO


def open_history() -> BinaryIO | None:
    try:
        # Anonymous file, removed by the OS once the relay and server let go.
        return tempfile.TemporaryFile(mode="w+b", buffering=0)
    except OSError:
        return None


def append_history(file: BinaryIO, data: bytes) -> bool:
    try:
        # Long-running agents repaint constantly. Leave headroom for the system
        # even when a terminal stays open for days. Check once per MiB.
        offset = file.tell()
        if offset == 0 or offset // 1048576 != (offset + len(data)) // 1048576:
            fs = os.fstatvfs(file.fileno())
            if fs.f_bavail * fs.f_frsize < 256 * 1024 * 1024:
                file.write(b"\r\n[History stopped: low disk space]\r\n")
                return False
        while data:
            n = file.write(data)
            if not n:
                return False
            data = data[n:]
        return True
    except OSError:
        # History storage failure must never disconnect an interactive terminal.
        return False


def read_page(file: BinaryIO, end: int, limit: int) -> tuple[int, bytes]:
    """Read backwards without moving the relay's shared append position."""
    start = max(0, end - limit)
    offset = max(0, start - 1)
    data = os.pread(file.fileno(), end - offset, offset)
    if not start:
        return 0, data
    # Prefer a whole line. Avoid dropping the start of a giant unbroken line.
    if data[:1] != b"\n":
        newline = data.find(b"\n", 1, min(len(data) - 1, 8192, limit // 2))
        if newline >= 0:
            return start + newline, data[newline + 1:]
    index = 1
    while index < len(data) and data[index] & 0xc0 == 0x80:
        index += 1
    return offset + index, data[index:]
