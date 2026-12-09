"""Formatting rules that turn cleaned document text into speakable text.

The TTS engines (F5-TTS, StyleTTS2) do not understand documents. They read a
character or phoneme stream and only infer pauses from punctuation. This module
is the single place where document markup is removed and text is flattened for
synthesis.

What it does NOT do is destroy paragraph structure: blank-line separated
paragraphs are preserved (``\\n\\n``) because the chunker uses them to isolate
headings and because the pipeline inserts explicit silences at those breaks.
A soft line wrap inside a paragraph is collapsed to a space.
"""

from __future__ import annotations

import re

# Markdown heading markers ("# Title", "### Section"). The heading *text* is
# kept; only the marker is removed.
_MARKDOWN_HEADING = re.compile(r"^#{1,6}\s+", re.MULTILINE)

# "Hello.World" -> "Hello. World" (cleaner.py already handles most of these,
# but the formatter must stand on its own).
_MISSING_SPACE = re.compile(r"([.!?])([A-Z])")

# A paragraph that contains a sentence boundary followed by more prose is
# body text, never a heading ("Chapter One. It was a dark night.").
_INNER_SENTENCE_BOUNDARY = re.compile(r"[.!?]\s+\S")

_HEADING_PREFIX = re.compile(
    r"^(chapter|part|book|volume|section|prologue|epilogue|introduction|"
    r"preface|foreword|afterword|appendix)\b",
    re.IGNORECASE,
)

# Characters that end prose rather than a title.
_TERMINAL_PUNCTUATION = ".!?,;:"


def format_for_tts(text: str) -> str:
    """Flatten document text into text a TTS engine can read naturally.

    - Removes markdown heading markers (``# Title`` -> ``Title``).
    - Collapses soft line wraps to a single space.
    - Preserves blank-line paragraph breaks (``\\n\\n``).
    - Ensures a space after sentence punctuation.
    - Turns a spaced `` -- `` into an em dash (a typographic pause cue).

    The function is idempotent: formatting already-formatted text is a no-op.
    """
    if not text:
        return ""

    text = _MARKDOWN_HEADING.sub("", text)

    # Rebuild paragraphs: all whitespace inside a paragraph becomes one space,
    # paragraph boundaries survive as "\n\n".
    paragraphs = []
    for block in re.split(r"\n\s*\n", text):
        flattened = " ".join(block.split())
        if flattened:
            paragraphs.append(flattened)
    text = "\n\n".join(paragraphs)

    text = _MISSING_SPACE.sub(r"\1 \2", text)

    # A spaced double hyphen is a typewriter em dash; the em dash is the pause
    # cue we keep. Only the spaced form is touched: "well--known" must survive.
    text = text.replace(" -- ", " \u2014 ")

    return text.strip()


def is_heading_line(text: str) -> bool:
    """Return True when a single line looks like a chapter/section heading.

    Conservative by design: a line with a sentence boundary followed by more
    prose is never a heading, so body text cannot be swallowed by the
    heading-isolation step.
    """
    line = _MARKDOWN_HEADING.sub("", text).strip()
    if not line or "\n" in line.strip():
        return False
    if len(line) > 80 or len(line.split()) > 10:
        return False
    # "Chapter One. It was a dark night." -> prose, not a heading.
    if _INNER_SENTENCE_BOUNDARY.search(line):
        return False
    if _HEADING_PREFIX.match(line):
        return True
    if line[-1] in _TERMINAL_PUNCTUATION:
        return False

    words = [w for w in line.split() if any(c.isalpha() for c in w)]
    if not words:
        return False
    capitalised = sum(1 for w in words if w[0].isupper())
    return capitalised / len(words) >= 0.6


def split_leading_heading(text: str) -> tuple[str, str]:
    """Split a leading heading paragraph off a chapter.

    Returns ``(heading, body)``. When the chapter does not start with a
    heading, returns ``("", text)`` unchanged.
    """
    parts = re.split(r"\n\s*\n", text.strip(), maxsplit=1)
    first = parts[0].strip()
    rest = parts[1].strip() if len(parts) > 1 else ""
    if first and is_heading_line(first):
        return first, rest
    return "", text
