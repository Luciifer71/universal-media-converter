"""FFmpeg-based media conversion engine."""

import os
import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path

from umc.core.edits import Edits, format_bytes, scale_filter
from umc.core.encoders import adapt_to_encoders, available_encoders, missing_encoder_message
from umc.core.formats import detect_media_type
from umc.core.original import EncodingPlan, find_stream, plan_original
from umc.core.presets import (
    DEFAULT_PRESET,
    PresetName,
    get_audio_options,
    get_image_options,
    get_video_options,
    validate_preset,
)
from umc.core.probe import FFMPEG_INSTALL_HINT, ProbeError, inspect_media
from umc.core.target import plan_audio_size, plan_video_size
from umc.core.timecode import format_duration
from umc.core.tracks import dropped_tracks_note, keep_all_tracks, streams_of
from umc.core.units import format_size, size_change


class ConversionError(Exception):
    """Raised when media conversion fails."""


class ConversionCancelled(ConversionError):
    """Raised when the user stops a conversion with Ctrl+C."""


class IncompatibleInputError(ConversionError):
    """Raised when the input lacks the audio or video needed for the output."""


def find_ffmpeg() -> str:
    """Find FFmpeg on the system PATH."""
    executable = shutil.which("ffmpeg")

    if executable is None:
        raise ConversionError(f"FFmpeg was not found.\n{FFMPEG_INSTALL_HINT}")

    return executable


def read_metadata(source: Path) -> dict | None:
    """Read media metadata with FFprobe, or return None if that is not possible."""
    try:
        return inspect_media(str(source))
    except ProbeError:
        return None


def get_duration(metadata: dict | None) -> float | None:
    """Get media duration in seconds, if available."""
    if not metadata:
        return None

    try:
        duration = float(metadata.get("format", {}).get("duration", 0))
    except (ValueError, TypeError):
        return None

    return duration if duration > 0 else None


def has_real_video(metadata: dict | None) -> bool:
    """True when the input has a moving video stream (not just album art)."""
    return any(
        stream.get("codec_type") == "video"
        and not stream.get("disposition", {}).get("attached_pic")
        for stream in (metadata or {}).get("streams", [])
    )


def is_still_image(metadata: dict | None) -> bool:
    """True when the input is a single picture (PNG, JPG, ...) rather than a video."""
    format_name = (metadata or {}).get("format", {}).get("format_name", "")
    return format_name == "image2" or format_name.endswith("_pipe")


def has_transparency(metadata: dict | None) -> bool:
    """True when the first picture has an alpha (transparency) channel."""
    for stream in (metadata or {}).get("streams", []):
        if stream.get("codec_type") == "video":
            pixel_format = stream.get("pix_fmt", "")
            return pixel_format.startswith(("yuva", "gbrap", "ya")) or pixel_format in {
                "rgba",
                "bgra",
                "argb",
                "abgr",
                "rgba64le",
                "rgba64be",
            }

    return False


def image_notes(metadata: dict | None, extension: str, at: float | None) -> list[str]:
    """Helpful notes for image output."""
    notes = []

    if extension in (".jpg", ".jpeg") and has_transparency(metadata):
        notes.append("JPG cannot store transparency; use .png or .webp to keep it.")

    if at is None and has_real_video(metadata) and not is_still_image(metadata):
        notes.append(
            "Saved the first frame of the video. Add --at (e.g. --at 1:30) to pick another moment."
        )

    return notes


def check_input_streams(metadata: dict | None, media_type: str) -> None:
    """Give a clear error when the input cannot produce the requested output."""
    if not metadata:
        # FFprobe could not read the file; let FFmpeg report the problem.
        return

    streams = metadata.get("streams", [])
    has_audio = any(stream.get("codec_type") == "audio" for stream in streams)
    has_picture = any(stream.get("codec_type") == "video" for stream in streams)

    if media_type == "audio" and not has_audio:
        raise IncompatibleInputError(
            "The input file has no audio, so it cannot be converted to audio."
        )

    if media_type == "image" and not has_picture:
        raise IncompatibleInputError(
            "The input file has no video or picture, so it cannot be converted to an image."
        )

    if media_type == "video" and not has_real_video(metadata):
        raise IncompatibleInputError(
            "The input file has no video, so it cannot be converted to a video format. "
            "To convert audio, choose an audio format such as .mp3."
        )


def build_plan(
    media_type: str,
    extension: str,
    preset: PresetName,
    metadata: dict | None,
    at: float | None = None,
    changes_picture: bool = False,
) -> EncodingPlan:
    """Decide which FFmpeg settings to use for this conversion."""
    if preset == "original":
        return plan_original(media_type, extension, metadata, at, changes_picture)

    try:
        if media_type == "audio":
            options = get_audio_options(extension, preset)
        elif media_type == "image":
            options = get_image_options(extension, preset)
        else:
            options = get_video_options(extension, preset)

    except ValueError as exc:
        raise ConversionError(str(exc)) from exc

    if preset == "copy":
        return EncodingPlan(options, quality="identical to the original (copy preset)")

    return EncodingPlan(options, quality=f"'{preset}' preset (smaller file, some quality loss)")


def partial_path(destination: Path) -> Path:
    """Temporary file FFmpeg writes to before the result is moved into place."""
    return destination.with_name(f"{destination.stem}.umc-partial{destination.suffix}")


def show_progress(seconds: float, duration: float | None, label: str = "Converting") -> None:
    """Display conversion progress in the terminal."""
    if duration is None:
        print(f"\r{label}: {seconds:.1f}s processed", end="", flush=True)
        return

    percentage = min(100, max(0, seconds / duration * 100))
    filled = round(percentage / 5)
    bar = "#" * filled + "-" * (20 - filled)

    print(f"\r{label}: [{bar}] {percentage:5.1f}%", end="", flush=True)


def printable_command(command: list[str]) -> str:
    """The FFmpeg command as it would be typed in this system's terminal."""
    if os.name == "nt":
        return subprocess.list2cmdline(command)
    return shlex.join(command)


def run_ffmpeg(
    command: list[str],
    temporary: Path,
    duration: float | None,
    show_bar: bool,
    label: str = "Converting",
) -> None:
    """Run FFmpeg, show progress and raise ConversionError if it fails."""
    try:
        with tempfile.TemporaryFile(mode="w+t", encoding="utf-8") as error_log:
            with subprocess.Popen(
                command,
                # Never connect FFmpeg to the keyboard: it could wait for input.
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=error_log,
                text=True,
                encoding="utf-8",
                errors="replace",
            ) as process:
                assert process.stdout is not None

                try:
                    for line in process.stdout:
                        key, separator, value = line.strip().partition("=")

                        if not separator or not show_bar:
                            continue

                        if key == "out_time_us":
                            try:
                                show_progress(int(value) / 1_000_000, duration, label)
                            except ValueError:
                                continue

                        elif key == "progress" and value == "end" and duration is not None:
                            show_progress(duration, duration, label)

                    return_code = process.wait()

                except KeyboardInterrupt:
                    process.kill()
                    process.wait()
                    if show_bar:
                        print()
                    temporary.unlink(missing_ok=True)
                    raise ConversionCancelled("Conversion cancelled.") from None

            if show_bar:
                print()

            if return_code != 0:
                temporary.unlink(missing_ok=True)
                error_log.seek(0)
                details = error_log.read().strip()
                message = details or f"FFmpeg exited with code {return_code}"
                raise ConversionError(f"FFmpeg conversion failed: {message}")

    except OSError as exc:
        temporary.unlink(missing_ok=True)
        raise ConversionError(f"Unable to execute FFmpeg: {exc}") from exc


def check_edits(media_type: str, preset: str, edits: Edits) -> None:
    """Reject edits that cannot apply to this kind of output, with a clear reason."""
    if not edits.any:
        return

    if preset == "copy":
        raise ConversionError(
            "The copy preset cannot resize, trim or change the file size, because those "
            "need re-encoding. Leave out --preset copy; the default keeps the best quality."
        )

    if edits.size is not None and media_type == "image":
        raise ConversionError(
            "--size works for video and audio. For a smaller image, use --resize "
            "(e.g. --resize 50%) or --preset small."
        )

    if edits.resize is not None and media_type == "audio":
        raise ConversionError(
            "--resize changes the picture, so it works for video and images only."
        )

    if edits.trims and media_type == "image":
        raise ConversionError(
            "--start/--end trim videos and audio. To save one moment as an image, use --at."
        )


def trim_range(
    edits: Edits, duration: float | None, notes: list[str]
) -> tuple[float | None, float | None]:
    """Validate --start/--end. Returns (start seconds, length in seconds) for FFmpeg."""
    if not edits.trims:
        return None, None

    start = edits.start or 0.0
    end = edits.end

    if end is not None and end <= start:
        raise ConversionError(
            f"--end ({format_duration(end)}) must be after --start ({format_duration(start)})."
        )

    if duration is not None:
        if start >= duration:
            raise ConversionError(
                f"--start {format_duration(start)} is past the end of the file, which is only "
                f"{format_duration(duration)} ({duration:.2f} seconds) long."
            )

        if end is not None and end > duration:
            notes.append(
                f"--end is after the end of the file ({format_duration(duration)}), "
                "so everything up to the end was kept."
            )
            end = None

    length = end - start if end is not None else None
    return (start or None), length


def with_video_filter(plan: EncodingPlan, video_filter: str) -> EncodingPlan:
    """Add a video filter (such as resizing) to a plan and all of its fallbacks."""
    return EncodingPlan(
        options=[*plan.options, "-vf", video_filter],
        quality=plan.quality,
        notes=plan.notes,
        fallback=with_video_filter(plan.fallback, video_filter) if plan.fallback else None,
        first_pass=[*plan.first_pass, "-vf", video_filter] if plan.first_pass else None,
    )


def picture_size(metadata: dict | None) -> str | None:
    """'1920x1080' for the first picture stream, as it is displayed (rotation applied)."""
    stream = find_stream(metadata, "video", include_cover=True)

    try:
        width, height = int(stream["width"]), int(stream["height"])
    except (TypeError, KeyError, ValueError):
        return None

    rotation = 0
    for side_data in stream.get("side_data_list", []):
        rotation = int(side_data.get("rotation", rotation) or 0)

    if abs(rotation) % 180 == 90:
        width, height = height, width

    return f"{width}x{height}"


def convert_media(
    input_file: str,
    output_file: str,
    preset: PresetName = DEFAULT_PRESET,
    overwrite: bool = False,
    at: float | None = None,
    edits: Edits | None = None,
    verbose: bool = False,
) -> Path:
    """Convert a media file using FFmpeg.

    The output format is chosen from the output file extension. ``at`` is the
    time in seconds of the frame to save when the output is an image.
    ``edits`` can resize, trim or target a file size.
    """
    edits = edits or Edits()
    source = Path(input_file).expanduser().resolve()
    destination = Path(output_file).expanduser().resolve()

    if not source.is_file():
        raise ConversionError(f"Input file does not exist: {source}")

    if source == destination:
        raise ConversionError("Input and output paths must be different.")

    if not destination.parent.is_dir():
        raise ConversionError(f"Output directory does not exist: {destination.parent}")

    if destination.exists() and not overwrite:
        raise ConversionError(
            f"Output file already exists: {destination}\n"
            "Use --overwrite to replace it, or choose a different output name."
        )

    try:
        validate_preset(preset)
        media_type = detect_media_type(str(destination))
    except ValueError as exc:
        raise ConversionError(str(exc)) from exc

    if at is not None and media_type != "image":
        raise ConversionError(
            "--at only works when saving an image, for example: "
            "umc convert video.mp4 thumbnail.jpg --at 1:30"
        )

    check_edits(media_type, preset, edits)

    metadata = read_metadata(source)
    check_input_streams(metadata, media_type)
    duration = get_duration(metadata)
    notes: list[str] = []

    if at is not None and metadata and (is_still_image(metadata) or not has_real_video(metadata)):
        notes.append("--at was ignored because the input is a still picture, not a video.")
        at = None

    if at is not None and duration is not None and at >= duration:
        raise ConversionError(
            f"--at {at:g} is past the end of the video, which is only "
            f"{format_duration(duration)} ({duration:.2f} seconds) long."
        )

    start, length = trim_range(edits, duration, notes)
    output_duration = (
        length
        if length is not None
        else (duration - (start or 0) if duration is not None else None)
    )
    extension = destination.suffix.lower()
    is_mkv_video = media_type == "video" and extension == ".mkv"

    if edits.size is not None and output_duration is None:
        raise ConversionError(
            "UMC could not read how long this file is, so it cannot aim for a file size. "
            "Use --preset small or --resize instead."
        )

    def make_plan(size_factor: float) -> EncodingPlan:
        """Build the full plan; size_factor < 1 aims lower after an oversized attempt."""
        resize = edits.resize

        if edits.size is not None:
            assert output_duration is not None
            try:
                if media_type == "audio":
                    plan = plan_audio_size(extension, edits.size, output_duration, size_factor)
                else:
                    audio_streams = len(streams_of(metadata, "audio"))
                    tracks = audio_streams if is_mkv_video else min(audio_streams, 1)
                    plan, resize = plan_video_size(
                        extension,
                        metadata,
                        edits.size,
                        output_duration,
                        size_factor,
                        resize,
                        tracks,
                    )
            except ValueError as exc:
                raise ConversionError(str(exc)) from exc
        else:
            changes_picture = resize is not None or edits.trims
            plan = build_plan(media_type, extension, preset, metadata, at, changes_picture)

        if resize is not None:
            plan = with_video_filter(plan, scale_filter(resize, even=media_type == "video"))

        if is_mkv_video:
            plan = keep_all_tracks(plan, metadata)

        return plan

    plan = make_plan(1.0)

    if media_type == "video" and not is_mkv_video:
        dropped = dropped_tracks_note(metadata, extension)
        if dropped:
            notes.append(dropped)

    if media_type == "image":
        notes += image_notes(metadata, extension, at)

    ffmpeg = find_ffmpeg()
    encoders = available_encoders(ffmpeg)
    plan = adapt_to_encoders(plan, encoders)
    problem = missing_encoder_message(plan, encoders, extension)

    if problem:
        raise ConversionError(problem)

    show_bar = media_type != "image"
    temporary = partial_path(destination)
    seek_to = at if at is not None else start
    input_options = ["-ss", f"{seek_to:.3f}"] if seek_to else []
    output_options = ["-t", f"{length:.3f}"] if length is not None else []
    base = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-nostats"]
    base += ["-progress", "pipe:1", "-y", *input_options, "-i", str(source)]

    print(f"Input:  {source.name}")
    print(f"Output: {destination.name}")

    def run_plan(current: EncodingPlan) -> None:
        """Run one plan: an optional analysis pass, then the real conversion."""
        if not current.first_pass:
            command = [*base, *current.options, *output_options, str(temporary)]
            if verbose:
                print(f"FFmpeg command: {printable_command(command)}")
            run_ffmpeg(command, temporary, output_duration, show_bar)
            return

        with tempfile.TemporaryDirectory(prefix="umc-") as folder:
            log = str(Path(folder) / "pass")
            passes = ["-passlogfile", log]
            first = [*base, *current.first_pass, "-pass", "1", *passes, "-an", "-sn"]
            first += [*output_options, "-f", "null", os.devnull]
            second = [*base, *current.options, "-pass", "2", *passes, *output_options]
            second.append(str(temporary))

            for label, command in (("Analysing", first), ("Converting", second)):
                if verbose:
                    print(f"FFmpeg command: {printable_command(command)}")
                run_ffmpeg(command, temporary, output_duration, show_bar, label)

    attempts = 0
    size_factor = 1.0

    while True:
        try:
            run_plan(plan)
        except ConversionCancelled:
            raise
        except ConversionError:
            if plan.fallback is None:
                raise
            print("Direct copy was not possible; re-encoding at maximum quality instead.")
            plan = plan.fallback
            continue

        if not temporary.is_file() or temporary.stat().st_size == 0:
            temporary.unlink(missing_ok=True)
            raise ConversionError(
                "FFmpeg finished but produced no output. The input may be empty or damaged."
            )

        actual = temporary.stat().st_size

        if edits.size is not None and actual > edits.size:
            temporary.unlink(missing_ok=True)
            attempts += 1

            cannot_fit = ConversionError(
                f"Could not fit the file into {format_bytes(edits.size)} "
                f"(closest attempt: {format_size(actual)}). Try a slightly larger --size "
                "or a lower --resize."
            )

            if attempts > 2:
                raise cannot_fit

            print(f"The result was {format_size(actual)}, slightly too big; trying again smaller.")
            size_factor *= edits.size / actual * 0.97

            try:
                plan = adapt_to_encoders(make_plan(size_factor), encoders)
            except ConversionError:
                raise cannot_fit from None
            continue

        break

    try:
        os.replace(temporary, destination)
    except OSError as exc:
        temporary.unlink(missing_ok=True)
        raise ConversionError(f"Could not save the output file: {exc}") from exc

    print(f"Quality: {plan.quality}")
    same_kind = {
        "video": has_real_video(metadata),
        "audio": not has_real_video(metadata),
        "image": is_still_image(metadata),
    }[media_type]
    after = destination.stat().st_size
    size_text = size_change(source.stat().st_size, after) if same_kind else format_size(after)
    print(f"Size: {size_text}")

    if edits.resize is not None or any("Lowered the resolution" in n for n in plan.notes):
        before = picture_size(metadata)
        after = picture_size(read_metadata(destination))
        if before and after:
            print(f"Resolution: {before} → {after}")

    for note in [*notes, *plan.notes]:
        print(f"Note: {note}")

    return destination
