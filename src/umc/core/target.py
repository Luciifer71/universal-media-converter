"""Plan a conversion that fits a target file size (--size 25MB).

The file size is (bitrate x duration), so UMC works out the bitrate that fits,
leaves room for the container, and encodes video in two passes so the result
lands close to the target. If the target is too small for the video's
resolution, the resolution is lowered so it still looks good.
"""

from umc.core.edits import Resize, format_bytes
from umc.core.original import EncodingPlan, find_stream
from umc.core.timecode import format_duration

# Keep 4% for the container (MP4/MKV structure, audio framing, ...).
SAFETY = 0.96

# Below this many bits per pixel, video gets visibly blocky; lower the resolution.
MIN_BITS_PER_PIXEL = 0.04
RESOLUTION_STEPS = (2160, 1440, 1080, 720, 540, 480, 360, 240)
MIN_VIDEO_KBPS = 60

MP3_BITRATES = (32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320)
AUDIO_LIMITS = {  # extension: (codec, minimum kbps, maximum kbps)
    ".mp3": ("libmp3lame", 32, 320),
    ".aac": ("aac", 32, 320),
    ".m4a": ("aac", 32, 320),
    ".ogg": ("libvorbis", 48, 320),
    ".opus": ("libopus", 16, 256),
}


def frame_rate(video: dict | None) -> float:
    """Frames per second of a video stream (30 when unknown)."""
    for key in ("avg_frame_rate", "r_frame_rate"):
        text = (video or {}).get(key, "")
        try:
            numerator, _, denominator = text.partition("/")
            value = float(numerator) / float(denominator or 1)
        except (ValueError, ZeroDivisionError):
            continue
        if 1 <= value <= 240:
            return value
    return 30.0


def audio_kbps_for(total_kbps: float) -> int:
    """A sensible audio bitrate for a given overall budget."""
    if total_kbps >= 1000:
        return 128
    if total_kbps >= 300:
        return 96
    if total_kbps >= 150:
        return 64
    return 48


def too_small_error(size: int, duration: float, needed_kbps: float) -> ValueError:
    needed = needed_kbps * 1000 * duration / 8 / SAFETY
    return ValueError(
        f"{format_bytes(size)} is too small for {format_duration(duration)} of media. "
        f"It needs at least about {format_bytes(int(needed) + 1)}. "
        "Use a larger --size, or --start/--end to keep a shorter part."
    )


def pick_resolution(video: dict | None, video_kbps: float) -> int | None:
    """Lower the resolution if the bitrate is too low for the source size."""
    try:
        width, height = int(video["width"]), int(video["height"])
    except (TypeError, KeyError, ValueError):
        return None

    fps = frame_rate(video)
    short = min(width, height)
    aspect = max(width, height) / short

    def bits_per_pixel(short_side: int) -> float:
        pixels = short_side * short_side * aspect
        return video_kbps * 1000 / (pixels * fps)

    if bits_per_pixel(short) >= MIN_BITS_PER_PIXEL:
        return None

    for step in RESOLUTION_STEPS:
        if step < short and bits_per_pixel(step) >= MIN_BITS_PER_PIXEL:
            return step

    return RESOLUTION_STEPS[-1] if short > RESOLUTION_STEPS[-1] else None


def plan_audio_size(extension: str, size: int, duration: float, factor: float) -> EncodingPlan:
    if extension not in AUDIO_LIMITS:
        raise ValueError(
            f"{extension.lstrip('.').upper()} is lossless, so its size depends only on the "
            "length of the audio. For a smaller file use .mp3, .m4a or .opus with --size."
        )

    codec, minimum, maximum = AUDIO_LIMITS[extension]
    kbps = size * 8 * SAFETY * factor / duration / 1000
    notes = []

    if kbps < minimum:
        raise too_small_error(size, duration, minimum)

    if kbps > maximum:
        kbps = maximum
        notes.append(
            f"Even at maximum quality this audio is smaller than {format_bytes(size)}, "
            "so the file is smaller than the target."
        )

    if codec == "libmp3lame":  # MP3 only allows fixed bitrates; never round up
        kbps = max(rate for rate in MP3_BITRATES if rate <= kbps)

    return EncodingPlan(
        options=["-vn", "-c:a", codec, "-b:a", f"{int(kbps)}k"],
        quality=f"sized to fit {format_bytes(size)} ({int(kbps)} kbps audio)",
        notes=notes,
    )


def plan_video_size(
    extension: str,
    metadata: dict | None,
    size: int,
    duration: float,
    factor: float,
    resize: Resize | None,
    audio_tracks: int,
) -> tuple[EncodingPlan, Resize | None]:
    """Plan a two-pass video encode that fits the size. Returns (plan, resize to apply)."""
    total_kbps = size * 8 * SAFETY * factor / duration / 1000
    audio_kbps = audio_kbps_for(total_kbps) if audio_tracks else 0
    video_kbps = total_kbps - audio_kbps * audio_tracks

    if video_kbps < MIN_VIDEO_KBPS:
        raise too_small_error(size, duration, MIN_VIDEO_KBPS + 48 * audio_tracks)

    notes = []

    if resize is None:
        step = pick_resolution(find_stream(metadata, "video"), video_kbps)
        if step is not None:
            resize = Resize(short_side=step)
            notes.append(
                f"Lowered the resolution to {step}p so the video still looks good at "
                f"{format_bytes(size)}. Use --resize to choose a resolution yourself."
            )

    video_rate = f"{int(video_kbps)}k"

    if extension == ".webm":
        video_options = ["-c:v", "libvpx-vp9", "-b:v", video_rate, "-row-mt", "1"]
        audio_options = ["-c:a", "libopus", "-b:a", f"{audio_kbps}k"]
    else:
        video_options = ["-c:v", "libx264", "-b:v", video_rate, "-preset", "medium"]
        audio_options = ["-c:a", "aac", "-b:a", f"{audio_kbps}k"]

    video_options += ["-pix_fmt", "yuv420p"]
    extra = ["-movflags", "+faststart"] if extension in (".mp4", ".mov") else []

    plan = EncodingPlan(
        options=[*video_options, *(audio_options if audio_tracks else []), *extra],
        quality=f"sized to fit {format_bytes(size)} ({int(video_kbps)} kbps video)",
        notes=notes,
        first_pass=video_options,
    )
    return plan, resize
