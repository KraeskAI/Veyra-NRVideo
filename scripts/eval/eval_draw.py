# SPDX-License-Identifier: GPL-3.0-only
"""Label text and PNG output for the review sheets, with numpy and the standard library only, so the harness
also runs under an isolated interpreter (python -I) that cannot see per-user packages."""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

import numpy as np

# The common 5x7 ASCII font, characters 0x20..0x7E: five column bytes each, least significant bit on top.
_FONT = bytes.fromhex(
    "0000000000 00005f0000 0007000700 147f147f14 242a7f2a12 2313086462 3649552250 0005030000"
    "001c224100 0041221c00 082a1c2a08 08083e0808 0050300000 0808080808 0060600000 2010080402"
    "3e5149453e 00427f4000 4261514946 2141454b31 1814127f10 2745454539 3c4a494930 0171090503"
    "3649494936 064949291e 0036360000 0056360000 0008142241 1414141414 4122140800 0201510906"
    "324979413e 7e1111117e 7f49494936 3e41414122 7f4141221c 7f49494941 7f09090101 3e41415132"
    "7f0808087f 00417f4100 2040413f01 7f08142241 7f40404040 7f0204027f 7f0408107f 3e4141413e"
    "7f09090906 3e4151215e 7f09192946 4649494931 01017f0101 3f4040403f 1f2040201f 7f2018207f"
    "6314081463 0304780403 6151494543 00007f4141 0204081020 41417f0000 0402010204 4040404040"
    "0001020400 2054545478 7f48444438 3844444420 384444487f 3854545418 087e090102 081454543c"
    "7f08040478 00447d4000 2040443d00 007f102844 00417f4000 7c04180478 7c08040478 3844444438"
    "7c14141408 081414187c 7c08040408 4854545420 043f444020 3c4040207c 1c2040201c 3c4030403c"
    "4428102844 0c5050503c 4464544c44 0008364100 00007f0000 0041360800 0201020402")
FIRST, LAST = 0x20, 0x7E
SCALE = 2
ADVANCE = 6 * SCALE
HEIGHT = 7 * SCALE


def glyph(character: str) -> np.ndarray:
    """7x5 booleans; a character outside printable ASCII is drawn as '?'."""
    code = ord(character)
    if not FIRST <= code <= LAST:
        code = ord("?")
    columns = np.frombuffer(_FONT, np.uint8, 5, (code - FIRST) * 5)
    return (columns[None, :] >> np.arange(7)[:, None]) & 1 != 0


def text_bar(width: int, height: int, text: str, ink: int = 235, paper: int = 24) -> np.ndarray:
    """A height x width x 3 grey bar with the text at the left; what does not fit is cut off."""
    bar = np.full((height, width, 3), paper, np.uint8)
    top = max(0, (height - HEIGHT) // 2)
    for index, character in enumerate(text):
        left = 8 + index * ADVANCE
        if left + 5 * SCALE > width:
            break
        mask = glyph(character).repeat(SCALE, 0).repeat(SCALE, 1)[:height - top]
        bar[top:top + mask.shape[0], left:left + mask.shape[1]][mask] = ink
    return bar


def save_png(path: Path, picture: np.ndarray):
    """8-bit RGB HxWx3 to a PNG file."""
    height, width, _ = picture.shape
    rows = np.zeros((height, 1 + width * 3), np.uint8)  # leading byte 0: no row filter
    rows[:, 1:] = picture.reshape(height, width * 3)

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    Path(path).write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
                           + chunk(b"IDAT", zlib.compress(rows.tobytes(), 6)) + chunk(b"IEND", b""))
