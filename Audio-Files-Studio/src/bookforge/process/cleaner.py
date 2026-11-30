"""Text cleaning and normalization for audiobook processing."""

from __future__ import annotations

import re

import inflect  # add to requirements.txt

p = inflect.engine()


def clean_text(text: str) -> str:
    """
    Normalise text for TTS processing without deleting content.

    Handles:
    - OCR artifacts (weird spacing, broken words)
    - Excessive horizontal whitespace
    - Quote and punctuation normalisation
    - Number expansion
    - Abbreviation expansion

    Deletions (page numbers, running headers, citations) belong to the
    import-time cleanup rules in bookforge.text_extract.cleanup.
    """
    # Repair words broken across lines by layout ("hy- phen" -> "hyphen")
    text = re.sub(r"(\w)-\s+(\w)", r"\1\2", text)

    # Fix broken spacing from OCR (e.g., "T h e" -> "The")
    text = re.sub(r"\b([A-Z])\s+([a-z])\s+([a-z])\b", r"\1\2\3", text)

    # Normalise horizontal whitespace only; keep paragraph breaks intact.
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n\s*\n+", "\n\n", text)

    # Fix common punctuation issues
    text = re.sub(r"\s+([.,;:!?])", r"\1", text)  # Remove space before punctuation
    text = re.sub(r"([.,;:!?])([A-Za-z])", r"\1 \2", text)  # Add space after punctuation

    # Normalise smart quotes to straight quotes.
    text = text.replace("\u201c", '"').replace("\u201d", '"')
    text = text.replace("\u2018", "'").replace("\u2019", "'")

    # ---- New big wins ----
    # 1. Expand numbers (e.g., "42" -> "forty-two")
    def replace_number(match):
        num = match.group(0)
        try:
            return p.number_to_words(num)
        except:
            return num

    text = re.sub(r"\b\d+\b", replace_number, text)

    # 2. Expand common abbreviations
    abbrev_map = {
        r"\bDr\.\b": "Doctor",
        r"\bMr\.\b": "Mister",
        r"\bMrs\.\b": "Misses",
        r"\bMs\.\b": "Miss",
        r"\bSt\.\b": "Saint",
        r"\bAve\.\b": "Avenue",
        r"\bRd\.\b": "Road",
        r"\bBlvd\.\b": "Boulevard",
        r"\bSr\.\b": "Senior",
        r"\bJr\.\b": "Junior",
        r"\bvs\.\b": "versus",
        r"\betc\.\b": "et cetera",
        r"\bN\.B\.\b": "Note well",
        r"\bi\.e\.\b": "that is",
        r"\be\.g\.\b": "for example",
    }
    for pattern, replacement in abbrev_map.items():
        text = re.sub(pattern, replacement, text)

    # 3. Handle ellipsis (… or ...) – replace with three periods with a space after
    text = text.replace("\u2026", "...")
    # Only insert a space when the ellipsis is followed by a non-space,
    # non-dot character, so existing spacing is never doubled.
    text = re.sub(r"\.\.\.(?=[^\s.])", "... ", text)

    # 4. Ensure sentence boundaries have a space after them
    text = re.sub(r"([.!?])([A-Z])", r"\1 \2", text)

    # Final cleanup
    text = text.strip()
    return text
