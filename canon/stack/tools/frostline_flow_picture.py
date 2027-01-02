"""Pictures of a flow: `cropOn`, and `assertScreenshot`, which compares the screen with a saved picture by Maestro's rule. Two pixels are the
same when their colours are at most a tenth of the way from black to white apart, and the pictures match when at least `thresholdPercentage`
percent of the pixels are the same. Pictures of two sizes are never scaled to fit."""

import io
import math
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

    import numpy as np  # ty: ignore

THRESHOLD = 95.0
APART = (0.1**2) * 3 * 255**2  # the square of that tenth
FORMATS = ("PNG", "JPEG", "GIF", "BMP")
ENDINGS = (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tiff", ".wbmp", ".heic", ".heif")
MAX_BYTES = 64 << 20


class NoMatch(Exception):
    """the screen is not the saved picture; `same` is the percentage, or None when they could not be compared"""

    def __init__(self, message: str, same: float | None = None) -> None:
        super().__init__(message)
        self.same = same


def file_name(path: str) -> str:
    """the file that `assertScreenshot: PATH` names: a path without a picture's ending is a PNG"""
    return path if path.lower().endswith(ENDINGS) else path + ".png"


def threshold(value: object) -> float:
    """`thresholdPercentage` as a number from 0 to 100"""
    try:
        number = float(str(value))
    except ValueError:
        number = math.nan
    if isinstance(value, bool) or not 0 <= number <= 100:
        raise ValueError(
            f"thresholdPercentage is a number from 0 to 100, not {value!r}"
        )
    return number


def crop_box(
    frame: "Sequence[float]", scale: float, w: int, h: int
) -> tuple[int, int, int, int]:
    """(x, y, width, height) in pixels of the element with FRAME (points) in a picture of W x H. Maestro's rounding, to the pixel: its edges
    are cut to whole points first. A saved picture of the same element has the same size then."""
    x, y = int(frame[0]), int(frame[1])
    wide, high = int(frame[0] + frame[2]) - x, int(frame[1] + frame[3]) - y
    left, top = (min(max(int(at * scale), 0), most) for at, most in ((x, w), (y, h)))
    wide, high = min(int(wide * scale), w - left), min(int(high * scale), h - top)
    if wide <= 0 or high <= 0:
        raise ValueError(
            f"the element is {frame[2]:g} x {frame[3]:g} points at {frame[0]:g},{frame[1]:g}: nothing of it is on the screen"
        )
    return left, top, wide, high


def crop(rgba: bytes, w: int, box: tuple[int, int, int, int]) -> bytes:
    x, y, wide, high = box
    look = memoryview(rgba)
    return b"".join(
        look[(row * w + x) * 4 : (row * w + x + wide) * 4] for row in range(y, y + high)
    )


def compare(saved: bytes, rgba: bytes, w: int, h: int, least: float) -> float:
    """the percentage of the screen's pixels (RGBA, W x H) that are as in the picture file SAVED, or NoMatch"""
    import numpy as np  # ty: ignore

    there = _saved_pixels(saved, w, h)
    here = np.frombuffer(rgba, dtype=np.uint8).reshape(h, w, 4)[:, :, :3]
    same = 100.0 - 100.0 * int(_differ(there, here).sum()) / (w * h)
    if same < least:
        raise NoMatch(
            f"{percent(same, least)} of the pixels are as in the saved picture, and the flow wants {least:g}%",
            same,
        )
    return same


def percent(same: float, least: float) -> str:
    """SAME with two digits, and with more where two would say that LEAST was reached"""
    return (
        next(
            (
                text
                for digits in range(2, 9)
                if float(text := f"{same:.{digits}f}") < least
            ),
            str(same),
        )
        + "%"
    )


def difference(saved: bytes, rgba: bytes, w: int, h: int) -> bytes:
    """the screen, pale, with every pixel that differs in red (RGBA)"""
    import numpy as np  # ty: ignore

    here = np.frombuffer(rgba, dtype=np.uint8).reshape(h, w, 4)
    out = (here // 4 + 191).astype(np.uint8)
    out[_differ(_saved_pixels(saved, w, h), here[:, :, :3])] = (230, 0, 40, 255)
    out[:, :, 3] = 255
    return out.tobytes()


def _saved_pixels(saved: bytes, w: int, h: int) -> "np.ndarray":
    import numpy as np  # ty: ignore
    from PIL import Image  # ty: ignore

    try:
        picture = Image.open(io.BytesIO(saved), formats=FORMATS)
    except Exception as e:  # noqa: BLE001 - whatever a broken file makes Pillow say
        raise NoMatch(
            "the saved picture cannot be read: it has to be a PNG, JPEG, GIF or BMP file"
        ) from e
    if picture.size != (w, h):  # before a pixel is unpacked
        raise NoMatch(
            f"the saved picture is {picture.width} x {picture.height} pixels and this one is {w} x {h}. They have to be the same size: "
            "Frostline does not scale one to fit"
        )
    if picture.mode not in ("1", "L", "LA", "P", "PA", "RGB", "RGBA", "CMYK", "YCbCr"):
        raise NoMatch(
            f"the saved picture has pixels of a kind that is not compared ({picture.mode}): save it as a PNG with 8 bits per colour"
        )
    try:
        return np.asarray(picture.convert("RGBA").convert("RGB"))
    except Exception as e:  # noqa: BLE001
        raise NoMatch(
            "the saved picture is damaged: it cannot be read to its end"
        ) from e


def _differ(there: "np.ndarray", here: "np.ndarray") -> "np.ndarray":
    """which pixels differ by more than the tolerance"""
    import numpy as np  # ty: ignore

    out = (there != here).any(axis=2)
    apart = there[out].astype(np.int32) - here[out]
    out[out] = (apart * apart).sum(axis=1) > APART
    return out
