"""Bounded pure-Python ISO BMFF box inspector (zero ffprobe dependency).

Used to detect ``fLaC`` sample entries so MP4 edit lists are disabled only for
FLAC tracks (preserving tail packets with zero duration) while leaving AAC
encoder-delay priming edit lists intact.
"""

from __future__ import annotations

import struct
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO, Optional

_CONTAINER_BOXES = frozenset({b"moov", b"trak", b"mdia", b"minf", b"stbl"})


def iter_boxes(stream: BinaryIO, start: int, end: int) -> Iterator[tuple[bytes, int, int]]:
    """Yield ``(fourcc, payload_start, box_end)`` within ``[start, end)``."""
    pos = start
    while pos + 8 <= end:
        stream.seek(pos)
        header = stream.read(8)
        if len(header) != 8:
            return
        size, kind = struct.unpack(">I4s", header)
        header_size = 8
        if size == 1:
            large = stream.read(8)
            if len(large) != 8:
                return
            size = struct.unpack(">Q", large)[0]
            header_size = 16
        elif size == 0:
            size = end - pos
        if size < header_size or pos + size > end:
            return
        yield kind, pos + header_size, pos + size
        pos += size


def audio_sample_entries(path: Path) -> set[bytes]:
    """Return sample-entry fourccs found inside ``stsd`` boxes (e.g. ``b'fLaC'``, ``b'mp4a'``)."""
    found: set[bytes] = set()
    try:
        file_size = path.stat().st_size
        with path.open("rb") as stream:
            pending = [(0, file_size)]
            while pending:
                start, end = pending.pop()
                for kind, payload, box_end in iter_boxes(stream, start, end):
                    if kind in _CONTAINER_BOXES:
                        pending.append((payload, box_end))
                    elif kind == b"stsd":
                        # FullBox version/flags (4B) + entry_count (4B).
                        for tag, _, _ in iter_boxes(stream, payload + 8, box_end):
                            found.add(tag)
    except OSError:
        return set()
    return found


def has_flac_sample_entry(path: Path) -> bool:
    """Return True if *path* is an ISO BMFF file containing an ``fLaC`` sample entry."""
    return b"fLaC" in audio_sample_entries(path)


def has_audio_track(path: Path) -> Optional[bool]:
    """Return ``True``/``False`` if *path* is an ISO BMFF container, or ``None`` if unknown."""
    try:
        file_size = path.stat().st_size
        saw_hdlr = False
        with path.open("rb") as stream:
            pending = [(0, file_size)]
            while pending:
                start, end = pending.pop()
                for kind, payload, box_end in iter_boxes(stream, start, end):
                    if kind in {b"moov", b"trak", b"mdia"}:
                        pending.append((payload, box_end))
                    elif kind == b"hdlr" and payload + 12 <= box_end:
                        stream.seek(payload + 8)
                        handler_type = stream.read(4)
                        if len(handler_type) == 4:
                            saw_hdlr = True
                            if handler_type == b"soun":
                                return True
        return False if saw_hdlr else None
    except OSError:
        return None


def top_level_boxes(path: Path) -> list[bytes]:
    """Return the sequence of top-level box fourccs (e.g. to verify faststart)."""
    try:
        file_size = path.stat().st_size
        with path.open("rb") as stream:
            return [kind for kind, _, _ in iter_boxes(stream, 0, file_size)]
    except OSError:
        return []
