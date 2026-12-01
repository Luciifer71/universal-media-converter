"""Optional edits applied during conversion: resize, trim and target file size."""

import re
from dataclasses import dataclass

# Named resolutions refer to the shorter side, so "720p" works for both
# landscape (1280x720) and portrait phone videos (720x1280).
NAMED_RESOLUTIONS = {"4k": 2160, "2k": 1440}

SIZE_UNITS = {
    "b": 1,
    "kb": 1_000,
    "k": 1_000,
    "mb": 1_000_000,
    "m": 1_000_000,
    "gb": 1_000_000_000,
    "g": 1_000_000_000,
}


@dataclass(frozen=True)
class Resize:
    """How to resize: by shorter side (720p), by percent (50%) or into a box (1280x720)."""

    short_side: int | None = None
    percent: float | None = None
    box: tuple[int, int] | None = None

    def describe(self) -> str:
        if self.short_side is not None:
            return f"{self.short_side}p"
        if self.percent is not None:
            return f"{self.percent:g}%"
        assert self.box is not None
        return f"{self.box[0]}x{self.box[1]}"


@dataclass(frozen=True)
class Edits:
    """Everything the user asked to change besides the format and quality."""

    resize: Resize | None = None
    start: float | None = None
    end: float | None = None
    size: int | None = None  # target file size in bytes

    @property
    def trims(self) -> bool:
        return self.start is not None or self.end is not None

    @property
    def any(self) -> bool:
        return self.resize is not None or self.trims or self.size is not None


def parse_resize(value: str) -> Resize:
    """Read '720p', '1080p', '4k', '50%' or '1280x720'."""
    text = value.strip().lower()

    if text in NAMED_RESOLUTIONS:
        return Resize(short_side=NAMED_RESOLUTIONS[text])

    if match := re.fullmatch(r"(\d+)p", text):
        side = int(match.group(1))
        if side >= 16:
            return Resize(short_side=side)

    if match := re.fullmatch(r"(\d+(?:\.\d+)?)%", text):
        percent = float(match.group(1))
        if 0 < percent < 100:
            return Resize(percent=percent)
        raise ValueError(
            f"Invalid size: {value!r}. Use a percentage between 0 and 100, e.g. 50%. "
            "UMC never enlarges, because that cannot add detail."
        )

    if match := re.fullmatch(r"(\d+)\s*[x×]\s*(\d+)", text):
        width, height = int(match.group(1)), int(match.group(2))
        if width >= 16 and height >= 16:
            return Resize(box=(width, height))

    raise ValueError(
        f"Invalid size: {value!r}. Use a resolution (720p, 1080p, 4k), "
        "a percentage (50%) or a box (1280x720)."
    )


def parse_file_size(value: str) -> int:
    """Read '25MB', '8 MB', '1.5GB' or '500KB' as a number of bytes (1 MB = 1,000,000)."""
    text = value.strip().lower().replace(" ", "")
    match = re.fullmatch(r"(\d+(?:\.\d+)?)([kmg]?b?)", text)

    if not match or match.group(2) in ("", "b"):
        raise ValueError(f"Invalid file size: {value!r}. Use a size such as 25MB, 8MB or 1.5GB.")

    size = round(float(match.group(1)) * SIZE_UNITS[match.group(2)])

    if size < 100_000:
        raise ValueError(f"File size {value!r} is too small. Use at least 100KB.")

    return size


def format_bytes(size: int) -> str:
    """'25 MB' style text, using the same 1 MB = 1,000,000 bytes as --size."""

    def short(value: float) -> str:
        return f"{value:.1f}".rstrip("0").rstrip(".")

    if size >= 1_000_000_000:
        return f"{short(size / 1_000_000_000)} GB"
    if size >= 1_000_000:
        return f"{short(size / 1_000_000)} MB"
    return f"{short(size / 1_000)} KB"


def scale_filter(resize: Resize, even: bool) -> str:
    """FFmpeg scale filter for a resize request. Never enlarges or distorts.

    even=True keeps both sides divisible by 2, which H.264 and VP9 need.
    """
    if resize.short_side is not None:
        side = resize.short_side
        auto = "-2" if even else "-1"
        short = f"trunc(min({side}\\,ih)/2)*2" if even else f"min({side}\\,ih)"
        short_w = f"trunc(min({side}\\,iw)/2)*2" if even else f"min({side}\\,iw)"
        width = f"if(gt(iw\\,ih)\\,{auto}\\,{short_w})"
        height = f"if(gt(iw\\,ih)\\,{short}\\,{auto})"
        return f"scale=w='{width}':h='{height}':flags=lanczos"

    if resize.percent is not None:
        factor = resize.percent / 100
        if even:
            width = f"max(2\\,trunc(iw*{factor:g}/2)*2)"
            height = f"max(2\\,trunc(ih*{factor:g}/2)*2)"
        else:
            width = f"max(1\\,round(iw*{factor:g}))"
            height = f"max(1\\,round(ih*{factor:g}))"
        return f"scale=w='{width}':h='{height}':flags=lanczos"

    assert resize.box is not None
    box_w, box_h = resize.box
    divisible = ":force_divisible_by=2" if even else ""
    return (
        f"scale=w='min({box_w}\\,iw)':h='min({box_h}\\,ih)'"
        f":force_original_aspect_ratio=decrease{divisible}:flags=lanczos"
    )
