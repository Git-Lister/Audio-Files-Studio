"""Centralized audiobook export (MP3 / FLAC / M4B) via FFmpeg.

MP3 and M4B support embedded chapter markers (ID3v2 / MP4 chapters
respectively). FLAC uses Vorbis comments for tags and has no native chapter
timeline, so chapter markers are simply omitted for FLAC.
"""

from __future__ import annotations

import logging
import os
import subprocess
import uuid
from pathlib import Path

logger = logging.getLogger("bookforge.audio.export")

# Use BOOKFORGE_FFMPEG env var if set, otherwise just "ffmpeg" (works in Docker and on PATH).
FFMPEG_BIN = os.environ.get("BOOKFORGE_FFMPEG", "ffmpeg")
FFPROBE_BIN = "ffprobe"

_SUPPORTED_FORMATS = ("mp3", "flac", "m4b")


def _probe_duration(path: Path) -> float | None:
    """Return the duration of an audio file in seconds, or None on failure."""
    try:
        result = subprocess.run(
            [
                FFPROBE_BIN,
                "-v", "error",
                "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1",
                str(path),
            ],
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        )
        return float(result.stdout.strip())
    except Exception:  # noqa: BLE001 - probing is best-effort
        return None


def _chapter_spans(book_wav: Path, titles: list[str]) -> list[tuple[int, int]]:
    """Return ``(start_ms, end_ms)`` for each chapter title.

    Chapter boundaries are derived from the per-chapter WAVs in the sibling
    ``chapters/`` directory. If they are missing or their count does not match
    the titles, the book is divided evenly instead.
    """
    chapters_dir = book_wav.parent / "chapters"
    chapter_files = (
        sorted(chapters_dir.glob("chapter_*.wav")) if chapters_dir.exists() else []
    )
    total_duration = _probe_duration(book_wav)

    if len(chapter_files) != len(titles):
        if total_duration is None:
            raise RuntimeError("Cannot determine book duration for chapter metadata.")
        per = total_duration / max(len(titles), 1)
        return [
            (int(i * per * 1000), int((i + 1) * per * 1000)) for i in range(len(titles))
        ]

    times = [0.0]
    for cf in chapter_files[:-1]:
        duration = _probe_duration(cf)
        times.append(times[-1] + (duration if duration is not None else 60.0))

    if total_duration is None:
        total_duration = times[-1] + 60.0

    spans: list[tuple[int, int]] = []
    for i in range(len(titles)):
        start_ms = int(times[i] * 1000)
        if i + 1 < len(times):
            end_ms = int(times[i + 1] * 1000)
        else:
            end_ms = int(total_duration * 1000)
        if i + 1 == len(titles):
            end_ms = min(end_ms, int(total_duration * 1000))
        spans.append((start_ms, end_ms))
    return spans


def _write_ffmetadata(meta_file: Path, spans: list[tuple[int, int]], titles: list[str]) -> None:
    """Write an FFMETADATA chapter file."""
    with meta_file.open("w", encoding="utf-8") as f:
        f.write(";FFMETADATA1\n")
        for (start_ms, end_ms), title in zip(spans, titles):
            f.write("[CHAPTER]\n")
            f.write("TIMEBASE=1/1000\n")
            f.write(f"START={start_ms}\n")
            f.write(f"END={end_ms}\n")
            f.write(f"title={title}\n")
            f.write("\n")


def _build_command(book_wav: Path, out_path: Path, fmt: str, meta_file: Path | None) -> list[str]:
    """Build the FFmpeg command for the requested format."""
    cmd = [FFMPEG_BIN, "-i", str(book_wav)]
    if meta_file is not None:
        cmd += ["-f", "ffmetadata", "-i", str(meta_file)]

    cmd += ["-map", "0:a"]
    if fmt == "m4b":
        cmd += ["-c:a", "aac", "-b:a", "128k"]
    elif fmt == "mp3":
        cmd += ["-c:a", "libmp3lame", "-b:a", "128k", "-id3v2_version", "3"]
    elif fmt == "flac":
        cmd += ["-c:a", "flac"]

    if meta_file is not None:
        cmd += ["-map_metadata", "1"]
        if fmt in ("mp3", "m4b"):
            cmd += ["-map_chapters", "1"]

    if fmt == "m4b":
        cmd += ["-shortest"]
    cmd += [str(out_path), "-y"]
    return cmd


def export_book(
    book_wav: Path,
    out_path: Path,
    fmt: str,
    chapter_titles: list[str] | None = None,
) -> None:
    """Export ``book_wav`` to ``out_path`` in the requested format.

    ``fmt`` must be one of ``"mp3"``, ``"flac"`` or ``"m4b"``. When
    ``chapter_titles`` is provided, an FFMETADATA chapter file is generated and
    embedded (M4B/MP3 chapters; FLAC only maps global metadata).

    Raises ``RuntimeError`` with the tail of ffmpeg's stderr if encoding fails.
    """
    fmt = fmt.lower()
    if fmt not in _SUPPORTED_FORMATS:
        raise ValueError(f"Unsupported export format: {fmt}")
    if not book_wav.exists():
        raise FileNotFoundError(f"book.wav not found: {book_wav}")

    out_path.parent.mkdir(parents=True, exist_ok=True)

    meta_file: Path | None = None
    try:
        if chapter_titles:
            spans = _chapter_spans(book_wav, chapter_titles)
            meta_file = out_path.parent / f".export_{uuid.uuid4().hex[:8]}.ffmeta.txt"
            _write_ffmetadata(meta_file, spans, chapter_titles)

        cmd = _build_command(book_wav, out_path, fmt, meta_file)
        try:
            subprocess.run(cmd, check=True, capture_output=True)
        except subprocess.CalledProcessError as e:
            stderr = e.stderr.decode(errors="ignore") if e.stderr else "(no stderr)"
            raise RuntimeError(f"Export to {fmt} failed: {stderr[-300:]}") from e
    finally:
        if meta_file is not None and meta_file.exists():
            meta_file.unlink()
