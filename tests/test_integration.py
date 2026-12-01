"""End-to-end tests that run the real FFmpeg.

They create tiny test files with FFmpeg's built-in generators, so no media
needs to be stored in the repository. Skipped when FFmpeg is not installed.
"""

import shutil
import struct
import subprocess

import pytest

from umc.cli import main
from umc.core.encoders import available_encoders


def has_encoder(name):
    encoders = available_encoders(shutil.which("ffmpeg") or "ffmpeg")
    return encoders is None or name in encoders


pytestmark = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="FFmpeg is not installed",
)


TIMEOUT = 120  # seconds; turns a hang into a clear failure


def run(command):
    return subprocess.run(
        [str(part) for part in command],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=True,
        timeout=TIMEOUT,
    )


def ffmpeg(*args):
    run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y", *args])


def decoded_md5(path, stream):
    """MD5 of the decoded audio/video, to prove two files hold identical content."""
    result = run(
        [
            "ffmpeg",
            "-nostdin",
            "-loglevel",
            "error",
            "-i",
            path,
            "-map",
            f"0:{stream}",
            "-f",
            "md5",
            "-",
        ]
    )
    return result.stdout.strip()


def streams(path):
    result = run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "stream=codec_type",
            "-of",
            "csv=p=0",
            path,
        ]
    )
    return result.stdout.split()


@pytest.fixture(scope="module")
def media(tmp_path_factory):
    # Every generated input has a fixed duration plus "-t". Avoid "-shortest":
    # combined with a subtitle input it hung on the macOS CI runner's FFmpeg.
    folder = tmp_path_factory.mktemp("media")
    ffmpeg(
        "-f", "lavfi", "-i", "testsrc2=duration=3:size=320x240:rate=25",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
        "-c:v", "libx264", "-c:a", "aac", "-t", "3", folder / "clip.mov",
    )  # fmt: skip
    ffmpeg(
        "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
        "-c:a", "pcm_s16le", folder / "tone.wav",
    )  # fmt: skip
    ffmpeg(
        "-f", "lavfi", "-i", "color=c=red@0.5:size=64x64,format=rgba",
        "-frames:v", "1", folder / "logo.png",
    )  # fmt: skip
    (folder / "subs.srt").write_text("1\n00:00:00,500 --> 00:00:01,500\nHello\n")
    ffmpeg(
        "-f", "lavfi", "-i", "testsrc2=duration=2:size=320x240",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
        "-f", "lavfi", "-i", "sine=frequency=880:duration=2",
        "-i", folder / "subs.srt",
        "-map", "0", "-map", "1", "-map", "2", "-map", "3",
        "-c:v", "libx264", "-c:a", "aac", "-c:s", "mov_text", "-t", "2",
        folder / "two_languages.mp4",
    )  # fmt: skip
    return folder


def test_mov_to_mp4_is_identical(media, tmp_path):
    output = tmp_path / "clip.mp4"

    assert main(["convert", str(media / "clip.mov"), str(output)]) == 0
    assert decoded_md5(output, "v") == decoded_md5(media / "clip.mov", "v")
    assert decoded_md5(output, "a") == decoded_md5(media / "clip.mov", "a")


def test_wav_to_flac_is_lossless(media, tmp_path):
    output = tmp_path / "tone.flac"

    assert main(["convert", str(media / "tone.wav"), str(output)]) == 0
    assert decoded_md5(output, "a") == decoded_md5(media / "tone.wav", "a")


@pytest.mark.parametrize("extension", ["mp3", "m4a", "ogg", "opus", "wav", "aac"])
def test_extract_audio(media, tmp_path, extension):
    output = tmp_path / f"sound.{extension}"

    assert main(["convert", str(media / "clip.mov"), str(output)]) == 0
    assert streams(output) == ["audio"]


@pytest.mark.parametrize("extension", ["mkv", "webm"])
def test_other_video_formats(media, tmp_path, extension):
    output = tmp_path / f"clip.{extension}"

    assert main(["convert", str(media / "clip.mov"), str(output)]) == 0
    assert "video" in streams(output)


def test_small_preset_shrinks_video(media, tmp_path):
    output = tmp_path / "small.mp4"

    assert main(["convert", str(media / "clip.mov"), str(output), "--preset", "small"]) == 0
    assert output.stat().st_size < (media / "clip.mov").stat().st_size


@pytest.mark.parametrize("extension", ["jpg", "png", "webp", "bmp"])
def test_thumbnail_at_time(media, tmp_path, extension, capsys):
    output = tmp_path / f"thumb.{extension}"
    result = main(["convert", str(media / "clip.mov"), str(output), "--at", "0:01.5"])

    if extension == "webp" and not has_encoder("libwebp"):
        # Some FFmpeg builds (e.g. Homebrew on macOS) cannot write WebP.
        assert result == 1
        assert "cannot create WebP images" in capsys.readouterr().err
        return

    assert result == 0
    assert output.stat().st_size > 0


def test_png_to_webp_is_pixel_identical(media, tmp_path, capsys):
    output = tmp_path / "logo.webp"
    result = main(["convert", str(media / "logo.png"), str(output)])

    if not has_encoder("libwebp"):
        assert result == 1
        assert "cannot create WebP images" in capsys.readouterr().err
        assert not output.exists()
        return

    assert result == 0

    def pixels(path):
        return run(
            [
                "ffmpeg",
                "-nostdin",
                "-loglevel",
                "error",
                "-i",
                path,
                "-pix_fmt",
                "rgba",
                "-f",
                "md5",
                "-",
            ]
        ).stdout

    assert pixels(output) == pixels(media / "logo.png")


def test_ogg_works_with_or_without_vorbis(media, tmp_path, capsys):
    output = tmp_path / "sound.ogg"

    assert main(["convert", str(media / "clip.mov"), str(output)]) == 0
    assert streams(output) == ["audio"]

    if not has_encoder("libvorbis"):
        assert "uses Opus audio" in capsys.readouterr().out


def test_mkv_keeps_every_track(media, tmp_path):
    output = tmp_path / "movie.mkv"

    assert main(["convert", str(media / "two_languages.mp4"), str(output)]) == 0
    assert streams(output) == ["video", "audio", "audio", "subtitle"]


def test_batch_folder(media, tmp_path):
    folder = tmp_path / "in"
    folder.mkdir()
    shutil.copy(media / "clip.mov", folder)
    shutil.copy(media / "tone.wav", folder)

    assert main(["batch", str(folder), "--to", "mp3"]) == 0
    assert (folder / "clip.mp3").is_file()
    assert (folder / "tone.mp3").is_file()


def test_no_partial_files_left_after_error(media, tmp_path):
    broken = tmp_path / "broken.mov"
    broken.write_bytes(b"not a video")

    assert main(["convert", str(broken), str(tmp_path / "out.mp4")]) == 1
    assert list(tmp_path.iterdir()) == [broken]


def add_exif_orientation(source, destination, orientation):
    """Write a copy of a JPEG with an EXIF orientation tag, like phone cameras do."""
    data = source.read_bytes()
    entry = struct.pack("<HHIHH", 0x0112, 3, 1, orientation, 0)
    tiff = b"II*\x00" + struct.pack("<IH", 8, 1) + entry + struct.pack("<I", 0)
    payload = b"Exif\x00\x00" + tiff
    segment = b"\xff\xe1" + struct.pack(">H", len(payload) + 2) + payload
    destination.write_bytes(data[:2] + segment + data[2:])


def raw_pixels(path, video_filter=None):
    command = ["ffmpeg", "-nostdin", "-loglevel", "error", "-noautorotate", "-i", path]
    if video_filter:
        command += ["-vf", video_filter]
    return run([*command, "-pix_fmt", "rgb24", "-f", "md5", "-"]).stdout


@pytest.mark.parametrize(
    ("orientation", "upright_filter"),
    [(6, "transpose=1"), (3, "hflip,vflip"), (8, "transpose=2")],
)
def test_phone_photos_are_saved_upright(tmp_path, orientation, upright_filter):
    plain = tmp_path / "plain.jpg"
    ffmpeg("-f", "lavfi", "-i", "testsrc=size=320x240", "-frames:v", "1", plain)
    photo = tmp_path / "photo.jpg"
    add_exif_orientation(plain, photo, orientation)
    output = tmp_path / "photo.png"

    assert main(["convert", str(photo), str(output)]) == 0
    assert raw_pixels(output) == raw_pixels(plain, upright_filter)


def test_jpg_copy_keeps_orientation_tag(tmp_path):
    plain = tmp_path / "plain.jpg"
    ffmpeg("-f", "lavfi", "-i", "testsrc=size=320x240", "-frames:v", "1", plain)
    photo = tmp_path / "photo.jpg"
    add_exif_orientation(plain, photo, 6)
    output = tmp_path / "copy.jpeg"

    assert main(["convert", str(photo), str(output)]) == 0
    assert output.read_bytes() == photo.read_bytes()


def duration_of(path):
    result = run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path]
    )
    return float(result.stdout.strip())


def dimensions(path):
    result = run(
        [
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=width,height", "-of", "csv=p=0", path,
        ]
    )  # fmt: skip
    return tuple(int(part) for part in result.stdout.strip().split(","))


def test_resize_video(media, tmp_path):
    output = tmp_path / "small.mp4"

    assert main(["convert", str(media / "clip.mov"), str(output), "--resize", "50%"]) == 0
    assert dimensions(output) == (160, 120)


def test_resize_never_enlarges(media, tmp_path):
    output = tmp_path / "same.mp4"

    assert main(["convert", str(media / "clip.mov"), str(output), "--resize", "1080p"]) == 0
    assert dimensions(output) == (320, 240)


def test_trim_video(media, tmp_path):
    output = tmp_path / "part.mp4"

    assert (
        main(["convert", str(media / "clip.mov"), str(output), "--start", "1", "--end", "2.5"]) == 0
    )
    assert duration_of(output) == pytest.approx(1.5, abs=0.1)


def test_trim_audio(media, tmp_path):
    output = tmp_path / "part.flac"

    assert main(["convert", str(media / "tone.wav"), str(output), "--end", "0:01"]) == 0
    assert duration_of(output) == pytest.approx(1.0, abs=0.05)


def test_size_fits_video(media, tmp_path):
    output = tmp_path / "fit.mp4"

    assert main(["convert", str(media / "clip.mov"), str(output), "--size", "150KB"]) == 0
    assert 0 < output.stat().st_size <= 150_000


def test_size_fits_audio(media, tmp_path):
    output = tmp_path / "fit.m4a"

    assert main(["convert", str(media / "clip.mov"), str(output), "--size", "100KB"]) == 0
    assert 0 < output.stat().st_size <= 100_000


def test_unicode_and_spaces_in_file_names(media, tmp_path):
    folder = tmp_path / "Vidéos de l'été 🎬"
    folder.mkdir()
    source = folder / "Mein Urlaub — día 1.mov"
    shutil.copy(media / "clip.mov", source)
    output = folder / "शादी 2026 copy.mp4"

    assert main(["convert", str(source), str(output)]) == 0
    assert output.stat().st_size > 0
    assert main(["batch", str(folder), "--to", "mp3"]) == 0
    assert (folder / "Mein Urlaub — día 1.mp3").is_file()
