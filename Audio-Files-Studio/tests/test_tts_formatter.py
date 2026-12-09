"""Tests for the TTS formatter (Batch 9.2).

Pure functions only: no models, no audio, no ffmpeg.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from bookforge.process.tts_formatter import (  # noqa: E402
    format_for_tts,
    is_heading_line,
    split_leading_heading,
)


def test_strips_markdown_heading_markers():
    assert format_for_tts("# Chapter One\n\nBody text.") == "Chapter One\n\nBody text."
    assert format_for_tts("### Section") == "Section"


def test_collapses_soft_wraps_but_keeps_paragraph_breaks():
    out = format_for_tts("A line\nwrapped here.\n\nNew paragraph.")
    assert out == "A line wrapped here.\n\nNew paragraph."


def test_adds_space_after_sentence_punctuation():
    assert format_for_tts("Hello.World.") == "Hello. World."


def test_double_hyphen_becomes_em_dash():
    assert format_for_tts("Hello -- world.") == "Hello \u2014 world."
    # Unsplittable word compounds are left alone.
    assert format_for_tts("well--known") == "well--known"


def test_format_is_idempotent():
    once = format_for_tts("# Title\n\nSome  text.\n\nMore.")
    assert format_for_tts(once) == once


def test_empty_input():
    assert format_for_tts("") == ""


def test_heading_detection_accepts_titles():
    for line in ("Chapter One", "Chapter One.", "CHAPTER TWELVE", "Part II",
                 "# Chapter 3", "The Long Road Home"):
        assert is_heading_line(line), line


def test_heading_detection_rejects_prose():
    for line in (
        "Chapter One. It was a dark night.",
        "It was late",
        "A plain sentence, with commas",
    ):
        assert not is_heading_line(line), line


def test_split_leading_heading_separates_title_from_body():
    heading, body = split_leading_heading("Chapter One\n\nIt was a dark night.")
    assert heading == "Chapter One"
    assert body == "It was a dark night."


def test_split_leading_heading_keeps_prose_intact():
    text = "It was a dark night. The wind blew."
    heading, body = split_leading_heading(text)
    assert heading == ""
    assert body == text
