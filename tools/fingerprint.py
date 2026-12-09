"""Name-independent fingerprint of an Opus Magnum .solution file.

The file sha256 changes when someone renames a solution or the game rewrites its cached score, so it cannot
tell a leaderboard "this is the same machine". layout_sha256 hashes only the puzzle id plus the parts section
(every part, its position, rotation and instruction tape), skipping the solution name and the score block.
Purpose: let a submission be matched against other copies of the same machine, whatever the file is named.

File layout (version 7): u32 version, str puzzle, str name, u32 solved (0, or 4 then 4x (u32 key, u32 value)),
then the parts section to EOF. Strings are a 7-bit varint length then UTF-8 bytes.
"""
from __future__ import annotations

import hashlib
import struct

VERSION = 7
MAX_STRING = 4096  # real puzzle ids/names are < 100 bytes; a huge length means a corrupt or hostile file
SCORE_PAIRS = 4


class FingerprintError(ValueError):
    pass


def _u32(b: bytes, i: int) -> tuple[int, int]:
    if i + 4 > len(b):
        raise FingerprintError(f"truncated u32 at {i}")
    return struct.unpack_from("<I", b, i)[0], i + 4


def _string(b: bytes, i: int) -> tuple[bytes, int]:
    n, shift = 0, 0
    while True:
        if i >= len(b):
            raise FingerprintError("truncated string length")
        byte = b[i]
        i += 1
        n |= (byte & 0x7F) << shift
        if not byte & 0x80:
            break
        shift += 7
        if shift > 28:
            raise FingerprintError("string length varint too long")
    if n > MAX_STRING or i + n > len(b):
        raise FingerprintError(f"bad string length {n} at {i}")
    return b[i:i + n], i + n


def layout_sha256(data: bytes) -> str:
    """sha256 over (puzzle id, parts section). Raises FingerprintError on anything malformed."""
    version, i = _u32(data, 0)
    if version != VERSION:
        raise FingerprintError(f"unsupported solution version {version}")
    puzzle, i = _string(data, i)
    _name, i = _string(data, i)
    solved, i = _u32(data, i)
    if solved == SCORE_PAIRS:
        i += 8 * SCORE_PAIRS
    elif solved != 0:
        raise FingerprintError(f"bad solved field {solved}")
    if i + 4 > len(data):
        raise FingerprintError("missing parts section")
    h = hashlib.sha256()
    h.update(len(puzzle).to_bytes(4, "little") + puzzle)
    h.update(data[i:])
    return h.hexdigest()
