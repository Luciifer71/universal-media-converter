"""Tests for resize, trim and file-size options."""

import pytest

from umc.core.edits import (
    Edits,
    Resize,
    format_bytes,
    parse_file_size,
    parse_resize,
    scale_filter,
)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("720p", Resize(short_side=720)),
        ("1080P", Resize(short_side=1080)),
        ("4k", Resize(short_side=2160)),
        ("50%", Resize(percent=50.0)),
        ("33.5%", Resize(percent=33.5)),
        ("1280x720", Resize(box=(1280, 720))),
        ("1280 x 720", Resize(box=(1280, 720))),
    ],
)
def test_parse_resize(value, expected):
    assert parse_resize(value) == expected


@pytest.mark.parametrize("value", ["", "big", "0%", "100%", "150%", "10p", "8x8", "720"])
def test_parse_resize_rejects_invalid(value):
    with pytest.raises(ValueError, match="Invalid size"):
        parse_resize(value)


@pytest.mark.parametrize(
    ("value", "size"),
    [
        ("25MB", 25_000_000),
        ("25 mb", 25_000_000),
        ("8M", 8_000_000),
        ("1.5GB", 1_500_000_000),
        ("500KB", 500_000),
        ("750k", 750_000),
    ],
)
def test_parse_file_size(value, size):
    assert parse_file_size(value) == size


@pytest.mark.parametrize("value", ["25", "lots", "MB", "-5MB", "25TB"])
def test_parse_file_size_rejects_invalid(value):
    with pytest.raises(ValueError, match="Invalid file size"):
        parse_file_size(value)


def test_parse_file_size_rejects_tiny_targets():
    with pytest.raises(ValueError, match="too small"):
        parse_file_size("50KB")


def test_format_bytes():
    assert format_bytes(25_000_000) == "25 MB"
    assert format_bytes(1_500_000_000) == "1.5 GB"
    assert format_bytes(500_000) == "500 KB"


def test_edits_flags():
    assert not Edits().any
    assert Edits(start=5).trims
    assert Edits(end=5).trims
    assert Edits(size=1_000_000).any
    assert not Edits(resize=Resize(percent=50)).trims


def test_scale_filters_keep_video_dimensions_even():
    assert "-2" in scale_filter(Resize(short_side=720), even=True)
    assert "trunc" in scale_filter(Resize(percent=50), even=True)
    assert "force_divisible_by=2" in scale_filter(Resize(box=(1280, 720)), even=True)


def test_scale_filters_never_enlarge():
    assert "min(720" in scale_filter(Resize(short_side=720), even=False)
    assert "min(1280\\,iw)" in scale_filter(Resize(box=(1280, 720)), even=False)
    assert "force_original_aspect_ratio=decrease" in scale_filter(Resize(box=(1, 2)), even=False)


def test_resize_describe():
    assert Resize(short_side=720).describe() == "720p"
    assert Resize(percent=50).describe() == "50%"
    assert Resize(box=(640, 480)).describe() == "640x480"
