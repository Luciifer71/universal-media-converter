"""Tests for fitting a target file size."""

import pytest

from umc.core.edits import Resize
from umc.core.target import (
    frame_rate,
    pick_resolution,
    plan_audio_size,
    plan_video_size,
)


def value_after(options, flag):
    return options[options.index(flag) + 1]


VIDEO_1080 = {
    "streams": [
        {
            "codec_type": "video",
            "width": 1920,
            "height": 1080,
            "avg_frame_rate": "30/1",
        }
    ]
}


def test_frame_rate():
    assert frame_rate({"avg_frame_rate": "30000/1001"}) == pytest.approx(29.97, abs=0.01)
    assert frame_rate({"avg_frame_rate": "0/0", "r_frame_rate": "25/1"}) == 25
    assert frame_rate(None) == 30


def test_audio_bitrate_fills_the_target():
    plan = plan_audio_size(".m4a", 1_000_000, 60, 1.0)  # 1 MB for one minute

    assert value_after(plan.options, "-c:a") == "aac"
    assert value_after(plan.options, "-b:a") == "128k"  # 1 MB * 8 * 0.96 / 60 s


def test_mp3_never_rounds_up():
    plan = plan_audio_size(".mp3", 300_000, 30, 1.0)  # 76.8 kbps available

    assert value_after(plan.options, "-b:a") == "64k"


def test_audio_is_capped_at_maximum_quality():
    plan = plan_audio_size(".mp3", 100_000_000, 60, 1.0)

    assert value_after(plan.options, "-b:a") == "320k"
    assert plan.notes


def test_lossless_audio_cannot_target_a_size():
    with pytest.raises(ValueError, match="lossless"):
        plan_audio_size(".flac", 10_000_000, 60, 1.0)


def test_audio_target_too_small():
    with pytest.raises(ValueError, match="too small.*at least about"):
        plan_audio_size(".mp3", 100_000, 3600, 1.0)


def test_video_uses_two_pass_bitrate_encoding():
    plan, resize = plan_video_size(".mp4", VIDEO_1080, 25_000_000, 60, 1.0, None, 1)

    assert value_after(plan.options, "-c:v") == "libx264"
    assert plan.first_pass is not None
    assert value_after(plan.first_pass, "-b:v") == value_after(plan.options, "-b:v")
    # 25 MB over 60 s leaves about 3.1 Mbps of video: enough for 1080p.
    assert resize is None


def test_resolution_is_lowered_when_the_budget_is_small():
    # 8 MB over five minutes leaves about 140 kbps for video: only enough for 240p.
    plan, resize = plan_video_size(".mp4", VIDEO_1080, 8_000_000, 300, 1.0, None, 1)

    assert resize == Resize(short_side=240)
    assert any("Lowered the resolution to 240p" in note for note in plan.notes)


def test_user_resize_is_respected():
    plan, resize = plan_video_size(
        ".mp4", VIDEO_1080, 8_000_000, 300, 1.0, Resize(short_side=720), 1
    )

    assert resize == Resize(short_side=720)
    assert not plan.notes


def test_webm_uses_vp9_and_opus():
    plan, _ = plan_video_size(".webm", VIDEO_1080, 25_000_000, 60, 1.0, None, 1)

    assert value_after(plan.options, "-c:v") == "libvpx-vp9"
    assert value_after(plan.options, "-c:a") == "libopus"


def test_every_audio_track_is_budgeted():
    one, _ = plan_video_size(".mkv", VIDEO_1080, 25_000_000, 60, 1.0, None, 1)
    three, _ = plan_video_size(".mkv", VIDEO_1080, 25_000_000, 60, 1.0, None, 3)

    one_rate = int(value_after(one.options, "-b:v").rstrip("k"))
    three_rate = int(value_after(three.options, "-b:v").rstrip("k"))
    assert three_rate < one_rate


def test_lower_factor_lowers_the_bitrate():
    normal, _ = plan_video_size(".mp4", VIDEO_1080, 25_000_000, 60, 1.0, None, 1)
    retry, _ = plan_video_size(".mp4", VIDEO_1080, 25_000_000, 60, 0.9, None, 1)

    assert int(value_after(retry.options, "-b:v")[:-1]) < int(
        value_after(normal.options, "-b:v")[:-1]
    )


def test_video_target_too_small():
    with pytest.raises(ValueError, match="too small"):
        plan_video_size(".mp4", VIDEO_1080, 1_000_000, 3600, 1.0, None, 1)


def test_pick_resolution_without_dimensions():
    assert pick_resolution({"codec_type": "video"}, 100) is None
