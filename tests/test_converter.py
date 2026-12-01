"""Tests for the media conversion engine."""

import os
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from umc.core.converter import (
    ConversionError,
    convert_media,
    find_ffmpeg,
    get_duration,
    partial_path,
)
from umc.core.edits import Edits, Resize

VIDEO_AND_AUDIO = {
    "format": {"duration": "3.0"},
    "streams": [{"codec_type": "video"}, {"codec_type": "audio"}],
}
AUDIO_ONLY = {"format": {"duration": "3.0"}, "streams": [{"codec_type": "audio"}]}
IMAGE_ONLY = {"format": {}, "streams": [{"codec_type": "video"}]}
AUDIO_WITH_COVER = {
    "format": {"duration": "3.0"},
    "streams": [
        {"codec_type": "audio"},
        {"codec_type": "video", "disposition": {"attached_pic": 1}},
    ],
}


@pytest.fixture(autouse=True)
def all_encoders_available():
    """Unit tests don't depend on which encoders the local FFmpeg has."""
    with patch("umc.core.converter.available_encoders", return_value=None):
        yield


def create_mock_process(lines=None, return_code=0):
    """Create a simulated FFmpeg process."""

    process = MagicMock()
    process.stdout = iter(lines or [])
    process.wait.return_value = return_code
    process.__enter__.return_value = process

    return process


def fake_ffmpeg(lines=None, return_codes=(0,), output=b"converted", outputs=None):
    """Return a Popen replacement that writes FFmpeg's output file.

    return_codes lists the exit code of each FFmpeg run, to test fallbacks.
    outputs lists the bytes written by each real (non-analysis) run, to test --size retries.
    """
    codes = list(return_codes)
    written = list(outputs) if outputs else None
    calls = []

    def popen(command, **kwargs):
        code = codes.pop(0) if len(codes) > 1 else codes[0]
        calls.append(command)
        target = command[-1]

        if code == 0 and target != os.devnull:
            data = (written.pop(0) if len(written) > 1 else written[0]) if written else output
            if data:
                Path(target).write_bytes(data)

        return create_mock_process(lines, code)

    popen.calls = calls
    return popen


def run_conversion(
    tmp_path, output_name, preset="balanced", metadata=VIDEO_AND_AUDIO, at=None, edits=None
):
    """Run convert_media with FFmpeg mocked out and return the FFmpeg command."""
    source = tmp_path / "input.mov"
    source.write_bytes(b"test")
    destination = tmp_path / output_name
    popen = fake_ffmpeg()

    with (
        patch("umc.core.converter.read_metadata", return_value=metadata),
        patch("umc.core.converter.shutil.which", return_value="ffmpeg"),
        patch("umc.core.converter.subprocess.Popen", side_effect=popen),
    ):
        convert_media(str(source), str(destination), preset=preset, at=at, edits=edits)

    assert destination.read_bytes() == b"converted"
    assert not partial_path(destination.resolve()).exists()
    return popen.calls[-1]


def test_ffmpeg_not_found():
    with (
        patch("umc.core.converter.shutil.which", return_value=None),
        pytest.raises(ConversionError, match="FFmpeg was not found"),
    ):
        find_ffmpeg()


def test_ffmpeg_not_found_shows_install_help():
    with (
        patch("umc.core.converter.shutil.which", return_value=None),
        pytest.raises(ConversionError, match="winget install"),
    ):
        find_ffmpeg()


def test_missing_input(tmp_path):
    source = tmp_path / "missing.mov"
    destination = tmp_path / "output.mp4"

    with pytest.raises(ConversionError, match="Input file does not exist"):
        convert_media(str(source), str(destination))


def test_same_input_and_output(tmp_path):
    source = tmp_path / "video.mov"
    source.write_bytes(b"test")

    with pytest.raises(ConversionError, match="must be different"):
        convert_media(str(source), str(source))


def test_existing_output(tmp_path):
    source = tmp_path / "input.mov"
    destination = tmp_path / "output.mp4"

    source.write_bytes(b"input")
    destination.write_bytes(b"existing")

    with pytest.raises(ConversionError, match="already exists"):
        convert_media(str(source), str(destination))


def test_existing_output_with_overwrite(tmp_path):
    source = tmp_path / "input.mov"
    destination = tmp_path / "output.mp4"

    source.write_bytes(b"input")
    destination.write_bytes(b"existing")

    with (
        patch("umc.core.converter.read_metadata", return_value=VIDEO_AND_AUDIO),
        patch("umc.core.converter.shutil.which", return_value="ffmpeg"),
        patch("umc.core.converter.subprocess.Popen", side_effect=fake_ffmpeg()),
    ):
        convert_media(str(source), str(destination), overwrite=True)

    assert destination.read_bytes() == b"converted"


def test_missing_output_directory(tmp_path):
    source = tmp_path / "input.mov"
    destination = tmp_path / "missing" / "output.mp4"

    source.write_bytes(b"input")

    with pytest.raises(ConversionError, match="Output directory does not exist"):
        convert_media(str(source), str(destination))


def test_successful_conversion(tmp_path):
    source = tmp_path / "input.mov"
    destination = tmp_path / "output.mp4"

    source.write_bytes(b"test")

    popen = fake_ffmpeg(
        lines=[
            "out_time_us=1500000\n",
            "progress=continue\n",
            "out_time_us=3000000\n",
            "progress=end\n",
        ]
    )

    with (
        patch("umc.core.converter.read_metadata", return_value=VIDEO_AND_AUDIO),
        patch("umc.core.converter.shutil.which", return_value="ffmpeg"),
        patch("umc.core.converter.subprocess.Popen", side_effect=popen),
    ):
        result = convert_media(str(source), str(destination))

    assert result == destination.resolve()
    assert result.read_bytes() == b"converted"
    assert len(popen.calls) == 1

    command = popen.calls[0]

    assert command[0] == "ffmpeg"
    assert "-progress" in command
    assert "pipe:1" in command
    assert "-nostdin" in command
    assert str(source.resolve()) in command
    # FFmpeg writes to a temporary file that is renamed when finished.
    assert command[-1] == str(partial_path(destination.resolve()))


def test_ffmpeg_process_failure(tmp_path):
    source = tmp_path / "input.mov"
    destination = tmp_path / "output.mp4"

    source.write_bytes(b"test")

    with (
        patch("umc.core.converter.read_metadata", return_value=VIDEO_AND_AUDIO),
        patch("umc.core.converter.shutil.which", return_value="ffmpeg"),
        patch(
            "umc.core.converter.subprocess.Popen",
            side_effect=fake_ffmpeg(return_codes=(1,)),
        ),
        pytest.raises(ConversionError, match="FFmpeg exited with code 1"),
    ):
        convert_media(str(source), str(destination))

    assert not destination.exists()


def test_failed_conversion_removes_partial_file(tmp_path):
    source = tmp_path / "input.mov"
    destination = tmp_path / "output.mp4"
    source.write_bytes(b"test")
    partial = partial_path(destination.resolve())
    partial.write_bytes(b"half written")

    with (
        patch("umc.core.converter.read_metadata", return_value=VIDEO_AND_AUDIO),
        patch("umc.core.converter.shutil.which", return_value="ffmpeg"),
        patch("umc.core.converter.subprocess.Popen", side_effect=fake_ffmpeg(return_codes=(1,))),
        pytest.raises(ConversionError),
    ):
        convert_media(str(source), str(destination))

    assert not partial.exists()


def test_cancelled_conversion(tmp_path):
    source = tmp_path / "input.mov"
    destination = tmp_path / "output.mp4"
    source.write_bytes(b"test")

    process = create_mock_process()
    process.stdout = MagicMock()
    process.stdout.__iter__.side_effect = KeyboardInterrupt

    with (
        patch("umc.core.converter.read_metadata", return_value=VIDEO_AND_AUDIO),
        patch("umc.core.converter.shutil.which", return_value="ffmpeg"),
        patch("umc.core.converter.subprocess.Popen", return_value=process),
        pytest.raises(ConversionError, match="cancelled"),
    ):
        convert_media(str(source), str(destination))

    process.kill.assert_called_once()


def test_ffmpeg_execution_error(tmp_path):
    source = tmp_path / "input.mov"
    destination = tmp_path / "output.mp4"

    source.write_bytes(b"test")

    with (
        patch("umc.core.converter.read_metadata", return_value=VIDEO_AND_AUDIO),
        patch("umc.core.converter.shutil.which", return_value="ffmpeg"),
        patch(
            "umc.core.converter.subprocess.Popen",
            side_effect=OSError("Execution failed"),
        ),
        pytest.raises(ConversionError, match="Unable to execute FFmpeg"),
    ):
        convert_media(str(source), str(destination))


@pytest.mark.parametrize(
    ("preset", "expected_crf"),
    [
        ("high", "18"),
        ("balanced", "23"),
        ("small", "28"),
    ],
)
def test_conversion_uses_video_preset(tmp_path, preset, expected_crf):
    command = run_conversion(tmp_path, "output.mp4", preset)

    assert command[command.index("-c:v") + 1] == "libx264"
    assert command[command.index("-crf") + 1] == expected_crf


def test_conversion_uses_copy_preset(tmp_path):
    command = run_conversion(tmp_path, "output.mp4", "copy")

    assert command[command.index("-c") + 1] == "copy"
    assert "-crf" not in command


@pytest.mark.parametrize("extension", [".mp4", ".mkv", ".mov"])
def test_h264_video_formats(tmp_path, extension):
    command = run_conversion(tmp_path, f"output{extension}")

    assert command[command.index("-c:v") + 1] == "libx264"


def test_webm_uses_vp9(tmp_path):
    command = run_conversion(tmp_path, "output.webm")

    assert command[command.index("-c:v") + 1] == "libvpx-vp9"
    assert command[command.index("-c:a") + 1] == "libopus"


@pytest.mark.parametrize(
    ("extension", "codec"),
    [
        (".mp3", "libmp3lame"),
        (".wav", "pcm_s16le"),
        (".flac", "flac"),
        (".aac", "aac"),
        (".m4a", "aac"),
        (".ogg", "libvorbis"),
        (".opus", "libopus"),
    ],
)
def test_audio_output_formats(tmp_path, extension, codec):
    command = run_conversion(tmp_path, f"output{extension}")

    assert "-vn" in command
    assert command[command.index("-c:a") + 1] == codec
    assert "libx264" not in command


@pytest.mark.parametrize(
    ("preset", "bitrate"),
    [("high", "320k"), ("balanced", "192k"), ("small", "128k")],
)
def test_audio_presets_change_quality(tmp_path, preset, bitrate):
    command = run_conversion(tmp_path, "output.mp3", preset)

    assert command[command.index("-b:a") + 1] == bitrate


def test_audio_copy_preset_rejected(tmp_path):
    with pytest.raises(ConversionError, match="copy preset is not supported for audio"):
        run_conversion(tmp_path, "output.mp3", "copy")


@pytest.mark.parametrize("extension", [".jpg", ".jpeg", ".png", ".webp", ".bmp"])
def test_image_output_formats(tmp_path, extension):
    command = run_conversion(tmp_path, f"output{extension}")

    assert command[command.index("-frames:v") + 1] == "1"
    assert command[command.index("-map") + 1] == "0:v:0"
    assert "-an" in command
    assert "libx264" not in command


def test_image_copy_preset_rejected(tmp_path):
    with pytest.raises(ConversionError, match="copy preset is not supported for image"):
        run_conversion(tmp_path, "output.png", "copy")


def test_image_to_image(tmp_path):
    command = run_conversion(tmp_path, "output.webp", metadata=IMAGE_ONLY)

    assert "libwebp" in command


def test_cover_art_can_become_image(tmp_path):
    command = run_conversion(tmp_path, "cover.jpg", metadata=AUDIO_WITH_COVER)

    assert "-frames:v" in command


def test_audio_input_rejected_for_video_output(tmp_path):
    with pytest.raises(ConversionError, match="has no video"):
        run_conversion(tmp_path, "output.mp4", metadata=AUDIO_ONLY)


def test_cover_art_is_not_a_video(tmp_path):
    with pytest.raises(ConversionError, match="has no video"):
        run_conversion(tmp_path, "output.mp4", metadata=AUDIO_WITH_COVER)


def test_audio_input_rejected_for_image_output(tmp_path):
    with pytest.raises(ConversionError, match="no video or picture"):
        run_conversion(tmp_path, "output.png", metadata=AUDIO_ONLY)


def test_image_input_rejected_for_audio_output(tmp_path):
    with pytest.raises(ConversionError, match="has no audio"):
        run_conversion(tmp_path, "output.mp3", metadata=IMAGE_ONLY)


def test_unreadable_metadata_skips_stream_check(tmp_path):
    command = run_conversion(tmp_path, "output.mp3", metadata=None)

    assert "-vn" in command


def test_get_duration():
    assert get_duration({"format": {"duration": "12.5"}}) == 12.5
    assert get_duration({"format": {"duration": "N/A"}}) is None
    assert get_duration({"format": {}}) is None
    assert get_duration(None) is None


def test_unsupported_preset(tmp_path):
    source = tmp_path / "input.mov"
    destination = tmp_path / "output.mp4"
    source.write_bytes(b"test")

    with pytest.raises(ConversionError, match="Unsupported preset"):
        convert_media(str(source), str(destination), preset="invalid")


def test_unsupported_output_format(tmp_path):
    source = tmp_path / "input.mov"
    destination = tmp_path / "output.avi"
    source.write_bytes(b"test")

    with pytest.raises(ConversionError, match="Unsupported output format: .avi"):
        convert_media(str(source), str(destination))


PHONE_VIDEO = {
    "format": {"format_name": "mov,mp4,m4a,3gp,3g2,mj2", "duration": "10.0"},
    "streams": [
        {"codec_type": "video", "codec_name": "h264", "pix_fmt": "yuv420p"},
        {"codec_type": "audio", "codec_name": "aac"},
    ],
}
PNG_IMAGE = {
    "format": {"format_name": "png_pipe"},
    "streams": [{"codec_type": "video", "codec_name": "png", "pix_fmt": "rgba"}],
}


def test_original_is_the_default(tmp_path):
    command = run_conversion(tmp_path, "output.mp4", preset="original", metadata=PHONE_VIDEO)

    assert command[command.index("-c:v") + 1] == "copy"
    assert command[command.index("-c:a") + 1] == "copy"


def test_default_preset_copies_without_loss(tmp_path, capsys):
    source = tmp_path / "input.mov"
    source.write_bytes(b"test")

    with (
        patch("umc.core.converter.read_metadata", return_value=PHONE_VIDEO),
        patch("umc.core.converter.shutil.which", return_value="ffmpeg"),
        patch("umc.core.converter.subprocess.Popen", side_effect=fake_ffmpeg()) as popen,
    ):
        convert_media(str(source), str(tmp_path / "out.mp4"))

    command = popen.call_args.args[0]
    assert command[command.index("-c:v") + 1] == "copy"
    assert "identical to the original" in capsys.readouterr().out


def test_failed_copy_falls_back_to_reencoding(tmp_path, capsys):
    source = tmp_path / "input.avi"
    source.write_bytes(b"test")
    destination = tmp_path / "out.mp4"
    popen = fake_ffmpeg(return_codes=(1, 0))

    with (
        patch("umc.core.converter.read_metadata", return_value=PHONE_VIDEO),
        patch("umc.core.converter.shutil.which", return_value="ffmpeg"),
        patch("umc.core.converter.subprocess.Popen", side_effect=popen),
    ):
        convert_media(str(source), str(destination))

    first, second = popen.calls
    assert first[first.index("-c:v") + 1] == "copy"
    assert second[second.index("-c:v") + 1] == "libx264"
    assert destination.read_bytes() == b"converted"
    assert "re-encoding at maximum quality" in capsys.readouterr().out


def test_failure_without_fallback_is_reported(tmp_path):
    with pytest.raises(ConversionError, match="FFmpeg"):
        source = tmp_path / "input.mov"
        source.write_bytes(b"test")

        with (
            patch("umc.core.converter.read_metadata", return_value=PHONE_VIDEO),
            patch("umc.core.converter.shutil.which", return_value="ffmpeg"),
            patch(
                "umc.core.converter.subprocess.Popen",
                side_effect=fake_ffmpeg(return_codes=(1,)),
            ),
        ):
            convert_media(str(source), str(tmp_path / "out.mp4"), preset="balanced")


def test_empty_output_is_an_error(tmp_path):
    source = tmp_path / "input.mov"
    source.write_bytes(b"test")

    with (
        patch("umc.core.converter.read_metadata", return_value=PHONE_VIDEO),
        patch("umc.core.converter.shutil.which", return_value="ffmpeg"),
        patch("umc.core.converter.subprocess.Popen", side_effect=fake_ffmpeg(output=b"")),
        pytest.raises(ConversionError, match="produced no output"),
    ):
        convert_media(str(source), str(tmp_path / "out.mp4"), preset="balanced")

    assert not (tmp_path / "out.mp4").exists()


def test_at_seeks_before_input(tmp_path):
    command = run_conversion(tmp_path, "thumb.jpg", metadata=PHONE_VIDEO, at=5.5)

    assert command[command.index("-ss") + 1] == "5.500"
    assert command.index("-ss") < command.index("-i")


def test_at_past_the_end(tmp_path):
    with pytest.raises(ConversionError, match="past the end of the video"):
        run_conversion(tmp_path, "thumb.jpg", metadata=PHONE_VIDEO, at=30)


def test_at_rejected_for_video_output(tmp_path):
    with pytest.raises(ConversionError, match="--at only works when saving an image"):
        run_conversion(tmp_path, "out.mp4", metadata=PHONE_VIDEO, at=2)


def test_at_ignored_for_still_images(tmp_path, capsys):
    command = run_conversion(tmp_path, "out.png", preset="original", metadata=PNG_IMAGE, at=5)

    assert "-ss" not in command
    assert "--at was ignored" in capsys.readouterr().out


def test_at_ignored_for_album_art(tmp_path, capsys):
    command = run_conversion(tmp_path, "cover.jpg", metadata=AUDIO_WITH_COVER, at=30)

    assert "-ss" not in command
    assert "--at was ignored" in capsys.readouterr().out


def test_first_frame_hint(tmp_path, capsys):
    run_conversion(tmp_path, "thumb.jpg", metadata=PHONE_VIDEO)

    assert "Add --at" in capsys.readouterr().out


def test_transparency_warning_for_jpg(tmp_path, capsys):
    run_conversion(tmp_path, "out.jpg", metadata=PNG_IMAGE)

    assert "cannot store transparency" in capsys.readouterr().out


MULTI_TRACK = {
    "format": {"format_name": "matroska,webm", "duration": "10.0"},
    "streams": [
        {"codec_type": "video", "codec_name": "h264"},
        {"codec_type": "audio", "codec_name": "aac"},
        {"codec_type": "audio", "codec_name": "opus"},
        {"codec_type": "subtitle", "codec_name": "subrip"},
    ],
}


def test_mkv_output_keeps_all_tracks(tmp_path):
    command = run_conversion(tmp_path, "out.mkv", preset="original", metadata=MULTI_TRACK)

    assert "0:a?" in command
    assert "0:s:0" in command


def test_mkv_keeps_all_tracks_with_presets_too(tmp_path):
    command = run_conversion(tmp_path, "out.mkv", preset="small", metadata=MULTI_TRACK)

    assert "0:a?" in command
    assert command[command.index("-crf") + 1] == "28"


def test_mp4_output_explains_dropped_tracks(tmp_path, capsys):
    run_conversion(tmp_path, "out.mp4", preset="original", metadata=MULTI_TRACK)

    assert "Save as .mkv to keep every track" in capsys.readouterr().out


def test_ffmpeg_never_reads_keyboard_input(tmp_path):
    source = tmp_path / "input.mov"
    source.write_bytes(b"test")
    popen = fake_ffmpeg()

    with (
        patch("umc.core.converter.read_metadata", return_value=VIDEO_AND_AUDIO),
        patch("umc.core.converter.shutil.which", return_value="ffmpeg"),
        patch("umc.core.converter.subprocess.Popen", side_effect=popen) as mock_popen,
    ):
        convert_media(str(source), str(tmp_path / "out.mp4"))

    assert mock_popen.call_args.kwargs["stdin"] == subprocess.DEVNULL
    assert "-nostdin" in popen.calls[0]


def test_missing_encoder_gives_a_clear_error(tmp_path):
    with (
        patch(
            "umc.core.converter.available_encoders",
            return_value=frozenset({"libx264", "aac", "png"}),
        ),
        pytest.raises(ConversionError, match="cannot create WebP images.*Try .png"),
    ):
        run_conversion(tmp_path, "out.webp", preset="original", metadata=PNG_IMAGE)


def test_ogg_uses_opus_when_vorbis_is_missing(tmp_path, capsys):
    with patch(
        "umc.core.converter.available_encoders",
        return_value=frozenset({"libopus", "aac"}),
    ):
        command = run_conversion(tmp_path, "out.ogg", preset="original", metadata=PHONE_VIDEO)

    assert command[command.index("-c:a") + 1] == "libopus"
    assert "libvorbis" not in command
    assert "uses Opus audio" in capsys.readouterr().out


LONG_VIDEO = {
    "format": {"format_name": "mov,mp4,m4a,3gp,3g2,mj2", "duration": "60.0"},
    "streams": [
        {
            "codec_type": "video",
            "codec_name": "h264",
            "width": 1920,
            "height": 1080,
            "avg_frame_rate": "30/1",
        },
        {"codec_type": "audio", "codec_name": "aac"},
    ],
}


def test_resize_reencodes_video_and_keeps_audio(tmp_path):
    edits = Edits(resize=Resize(short_side=720))
    command = run_conversion(tmp_path, "out.mp4", "original", PHONE_VIDEO, edits=edits)

    assert command[command.index("-c:v") + 1] == "libx264"
    assert command[command.index("-c:a") + 1] == "copy"
    assert "scale=" in command[command.index("-vf") + 1]


def test_resize_image_never_copies(tmp_path):
    cover = {
        "format": {"format_name": "png_pipe"},
        "streams": [{"codec_type": "video", "codec_name": "png"}],
    }
    command = run_conversion(
        tmp_path, "out.png", "original", cover, edits=Edits(resize=Resize(percent=50))
    )

    assert "copy" not in command
    assert "-vf" in command


def test_trim_seeks_and_limits_length(tmp_path):
    command = run_conversion(
        tmp_path, "out.mp4", "original", PHONE_VIDEO, edits=Edits(start=2.5, end=7.5)
    )

    assert command[command.index("-ss") + 1] == "2.500"
    assert command.index("-ss") < command.index("-i")
    assert command[command.index("-t") + 1] == "5.000"
    assert command[command.index("-c:v") + 1] == "libx264"  # exact cut needs re-encoding


def test_trim_end_only(tmp_path):
    command = run_conversion(tmp_path, "out.mp3", "original", PHONE_VIDEO, edits=Edits(end=4))

    assert "-ss" not in command
    assert command[command.index("-t") + 1] == "4.000"


def test_trim_end_after_the_file_keeps_everything(tmp_path, capsys):
    command = run_conversion(
        tmp_path, "out.mp4", "original", PHONE_VIDEO, edits=Edits(start=1, end=99)
    )

    assert "-t" not in command
    assert "everything up to the end was kept" in capsys.readouterr().out


def test_trim_start_after_the_file(tmp_path):
    with pytest.raises(ConversionError, match="past the end of the file"):
        run_conversion(tmp_path, "out.mp4", "original", PHONE_VIDEO, edits=Edits(start=30))


def test_trim_end_before_start(tmp_path):
    with pytest.raises(ConversionError, match="must be after --start"):
        run_conversion(tmp_path, "out.mp4", "original", PHONE_VIDEO, edits=Edits(start=5, end=2))


def test_copy_preset_cannot_edit(tmp_path):
    with pytest.raises(ConversionError, match="copy preset cannot"):
        run_conversion(tmp_path, "out.mp4", "copy", PHONE_VIDEO, edits=Edits(end=5))


def run_sized(tmp_path, outputs, size=1_000_000, metadata=LONG_VIDEO, output_name="out.mp4"):
    source = tmp_path / "input.mov"
    source.write_bytes(b"test")
    popen = fake_ffmpeg(outputs=outputs)

    with (
        patch("umc.core.converter.read_metadata", return_value=metadata),
        patch("umc.core.converter.shutil.which", return_value="ffmpeg"),
        patch("umc.core.converter.subprocess.Popen", side_effect=popen),
    ):
        convert_media(str(source), str(tmp_path / output_name), edits=Edits(size=size))

    return popen.calls


def test_size_runs_two_passes(tmp_path):
    first, second = run_sized(tmp_path, [b"x" * 900_000])

    assert first[first.index("-pass") + 1] == "1"
    assert first[-3:] == ["-f", "null", os.devnull]
    assert second[second.index("-pass") + 1] == "2"
    assert first[first.index("-passlogfile") + 1] == second[second.index("-passlogfile") + 1]
    assert (tmp_path / "out.mp4").stat().st_size == 900_000


def test_size_retries_when_the_result_is_too_big(tmp_path, capsys):
    calls = run_sized(tmp_path, [b"x" * 1_100_000, b"x" * 950_000])

    assert len(calls) == 4  # two passes, twice
    first_rate = int(calls[1][calls[1].index("-b:v") + 1].rstrip("k"))
    second_rate = int(calls[3][calls[3].index("-b:v") + 1].rstrip("k"))
    assert second_rate < first_rate
    assert "slightly too big" in capsys.readouterr().out


def test_size_gives_up_after_three_attempts(tmp_path):
    with pytest.raises(ConversionError, match="Could not fit"):
        run_sized(tmp_path, [b"x" * 1_200_000])

    assert not (tmp_path / "out.mp4").exists()


def test_audio_size_is_single_pass(tmp_path):
    calls = run_sized(tmp_path, [b"x" * 500_000], output_name="out.mp3")

    assert len(calls) == 1
    assert "-pass" not in calls[0]


def test_size_needs_a_known_duration(tmp_path):
    with pytest.raises(ConversionError, match="could not read how long"):
        run_sized(tmp_path, [b"x"], metadata=None)


def test_verbose_prints_ffmpeg_command(tmp_path, capsys):
    source = tmp_path / "input.mov"
    source.write_bytes(b"test")

    with (
        patch("umc.core.converter.read_metadata", return_value=PHONE_VIDEO),
        patch("umc.core.converter.shutil.which", return_value="ffmpeg"),
        patch("umc.core.converter.subprocess.Popen", side_effect=fake_ffmpeg()),
    ):
        convert_media(str(source), str(tmp_path / "out.mp4"), verbose=True)

    assert "FFmpeg command: ffmpeg -hide_banner" in capsys.readouterr().out


def test_size_summary_compares_same_kind_only(tmp_path, capsys):
    run_conversion(tmp_path, "out.mp4", "original", PHONE_VIDEO)
    assert "→" in capsys.readouterr().out

    run_conversion(tmp_path, "frame.jpg", "original", PHONE_VIDEO)
    size_line = [line for line in capsys.readouterr().out.splitlines() if line.startswith("Size:")]
    assert size_line == ["Size: 9 B"]
