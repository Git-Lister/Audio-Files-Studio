"""Tests for deterministic cleanup rules and chapter detection."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from bookforge.process.chapter_detector import ChapterDetector  # noqa: E402

# Load cleanup.py directly so importing the package __init__ does not pull in
# the document extractors (which need python-docx, pdfplumber, etc.).
_MODULE_NAME = "bookforge_cleanup_under_test"
_SPEC = importlib.util.spec_from_file_location(
    _MODULE_NAME, _SRC / "bookforge" / "text_extract" / "cleanup.py"
)
if _SPEC is None or _SPEC.loader is None:
    raise RuntimeError("Could not load cleanup.py for testing")

cleanup = importlib.util.module_from_spec(_SPEC)
sys.modules[_MODULE_NAME] = cleanup
_SPEC.loader.exec_module(cleanup)

_strip_isbn_block = cleanup._strip_isbn_block
_strip_copyright_block = cleanup._strip_copyright_block
_strip_toc_block = cleanup._strip_toc_block
_strip_junk_blocks = cleanup._strip_junk_blocks


# ---------------------------------------------------------------------------
# Block-scoped junk stripping
# ---------------------------------------------------------------------------


def test_strip_isbn_block():
    text = "A Book\n\nISBN 12345\n\nChapter 1\n\nProse."

    result = _strip_isbn_block(text)

    assert "ISBN" not in result
    assert "12345" not in result
    assert "A Book" in result
    assert "Chapter 1" in result


def test_strip_isbn_block_keeps_following_heading():
    text = "A Book\nISBN 12345\nChapter 1\n\nProse."

    result = _strip_isbn_block(text)

    assert "ISBN" not in result
    assert "Chapter 1" in result


def test_strip_copyright_block():
    text = (
        "A Book\n"
        "\n"
        "Copyright \u00a9 2020 by A. Writer\n"
        "All rights reserved.\n"
        "\n"
        "Chapter 1"
    )

    result = _strip_copyright_block(text)

    assert "Copyright" not in result
    assert "All rights reserved" not in result
    assert "A Book" in result
    assert "Chapter 1" in result


def test_strip_copyright_block_keeps_following_heading():
    text = "A Book\nCopyright \u00a9 2020\nChapter 1\n\nProse."

    result = _strip_copyright_block(text)

    assert "Copyright" not in result
    assert "Chapter 1" in result


def test_strip_toc_block():
    text = "Contents\nChapter 1 ... 1\nChapter 2 ... 2\n\nChapter 1\n\nProse."

    result = _strip_toc_block(text)

    assert "Contents" not in result
    assert "Chapter 1 ... 1" not in result
    assert "Chapter 2 ... 2" not in result
    assert result.strip() == "Chapter 1\n\nProse."


def test_strip_toc_block_accepts_table_of_contents_heading():
    text = "Table of Contents\nChapter 1 .... 1\n\nChapter 1"

    result = _strip_toc_block(text)

    assert "Table of Contents" not in result
    assert result.strip() == "Chapter 1"


def test_strip_junk_blocks_protects_foreword():
    text = "Foreword\nContents\nChapter 1 ... 1\n\nChapter 1"

    assert _strip_junk_blocks(text) == text


def test_strip_junk_blocks_protects_introduction():
    text = "A Book\n\nIntroduction\n\nISBN 12345\n\nProse."

    assert _strip_junk_blocks(text) == text


def test_strip_junk_blocks_chains_blocks():
    text = (
        "THE GREAT GATSBY\n"
        "by F. Scott Fitzgerald\n"
        "\n"
        "ISBN 978-1-234-56789-0\n"
        "\n"
        "Copyright \u00a9 1925\n"
        "\n"
        "Contents\n"
        "Chapter 1 ... 1\n"
        "Chapter 2 ... 25\n"
        "\n"
        "Chapter 1\n"
        "\n"
        "It was the best of times.\n"
    )

    result = _strip_junk_blocks(text)

    assert result.startswith("THE GREAT GATSBY\nby F. Scott Fitzgerald")
    assert "ISBN" not in result
    assert "Copyright" not in result
    assert "Contents" not in result
    assert "Chapter 1 ... 1" not in result
    assert "Chapter 1\n\nIt was the best of times." in result


def test_junk_blocks_keep_title_and_author():
    text = "THE GREAT GATSBY\nby F. Scott Fitzgerald\n\nChapter 1\n\nProse."

    assert _strip_junk_blocks(text) == text


# ---------------------------------------------------------------------------
# Registry / defaults
# ---------------------------------------------------------------------------


def test_junk_rule_registered_after_normalise():
    phase_names = [name for name, _ in cleanup.PHASES]
    assert phase_names[0] == "normalise"
    assert phase_names[1] == "strip_junk_blocks"
    assert dict(cleanup.PHASES)["strip_junk_blocks"] == ["strip_junk_blocks"]

    rule = next(r for r in cleanup.ALL_RULES if r.key == "strip_junk_blocks")
    assert rule.default_on is True
    assert rule.tier == 1


def test_aggressive_rules_are_off_by_default():
    defaults = cleanup.default_enabled_keys()

    assert "strip_junk_blocks" in defaults
    assert "reflow_paragraphs" not in defaults
    assert "detect_and_mark_chapters" not in defaults


def test_clean_defaults_keep_title_and_strip_junk():
    text = (
        "THE GREAT GATSBY\n"
        "by F. Scott Fitzgerald\n"
        "\n"
        "ISBN 12345\n"
        "\n"
        "Contents\n"
        "Chapter 1 ... 1\n"
        "\n"
        "Chapter 1\n"
        "\n"
        "Prose."
    )

    result = cleanup.clean(text, cleanup.default_enabled_keys())

    assert result.startswith("THE GREAT GATSBY\nby F. Scott Fitzgerald")
    assert "ISBN" not in result
    assert "Contents" not in result
    assert "Chapter 1\n\nProse." in result
    assert "# " not in result


# ---------------------------------------------------------------------------
# ChapterDetector regression: case-sensitive caps_title / standalone_number
# ---------------------------------------------------------------------------


def _detect_structured(line: str):
    filler = "\n".join(
        f"filler line {i} with enough words to avoid matching" for i in range(12)
    )
    text = f"{filler}\n\n{line}\n\nMore text"
    return ChapterDetector().detect(text, strategy="structured", min_confidence=0.7)


def test_detector_ignores_lowercase_roman_numeral_page_numbers():
    assert not any(b.title == "ix" for b in _detect_structured("ix"))


def test_detector_ignores_capitalised_words_as_caps_titles():
    assert not any(b.title == "Rhizome" for b in _detect_structured("Rhizome"))


def test_detector_still_finds_real_chapter_headings():
    titles = [b.title for b in _detect_structured("Chapter 1")]

    assert "Chapter 1" in titles


def test_detector_still_accepts_uppercase_roman_numeral_headings():
    assert any(b.title == "IX" for b in _detect_structured("IX"))
