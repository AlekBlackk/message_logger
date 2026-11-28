from __future__ import annotations

from app.viewer import parse_range


def test_no_header_sends_whole_file():
    assert parse_range(None, 100) is None


def test_open_ended_range():
    assert parse_range("bytes=10-", 100) == (10, 99)


def test_closed_range_is_clamped_to_size():
    assert parse_range("bytes=0-500", 100) == (0, 99)


def test_suffix_range():
    assert parse_range("bytes=-20", 100) == (80, 99)


def test_invalid_ranges_fall_back_to_whole_file():
    assert parse_range("bytes=abc", 100) is None
    assert parse_range("bytes=0-1,5-6", 100) is None
    assert parse_range("bytes=200-", 100) is None
