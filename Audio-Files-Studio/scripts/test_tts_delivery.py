"""Standalone evidence harness: how much silence do the TTS engines insert?

This script bypasses the UI, the chunker and the cleaner: it hands each test
string straight to ``TTSBackend.synthesize_chunk`` and measures the resulting
audio. It exists to answer one question with data instead of guesses:

    Does F5-TTS / StyleTTS2 turn punctuation and newlines into audible pauses?

Run inside the container (models + CUDA are available there):

    docker compose run --rm studio python scripts/test_tts_delivery.py

Run locally with a different reference clip (CPU-only, and F5 needs CUDA):

    python scripts/test_tts_delivery.py --ref voices/DavidQuickBrownFox.wav

Nothing in the application is modified. Output WAVs are kept in ``temp/`` so
they can be listened to after the table is printed.
"""

from __future__ import annotations

import argparse
import gc
import json
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

# ---------------------------------------------------------------------------
# EDIT ME: reference clip used for zero-shot cloning.
#
# Default is the in-container path. For a local (non-container) run, use:
#     --ref voices/DavidQuickBrownFox.wav
# ---------------------------------------------------------------------------
REFERENCE_WAV = Path("/app/voices/DavidQuickBrownFox.wav")

# Repository root = parent of this script's directory.
ROOT = Path(__file__).resolve().parents[1]
TEMP_DIR = ROOT / "temp"

# Make ``bookforge`` importable when the package is not pip-installed.
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from bookforge.config import PresetConfig  # noqa: E402
from bookforge.process.chunker import Chunk  # noqa: E402
from bookforge.tts.factory import get_backend  # noqa: E402
from bookforge.voice_profile import VoiceProfile  # noqa: E402

ENGINES = ("f5", "styletts2")

# Each entry is (test string, what to measure).
#   "internal" -> the silence between the two speech groups
#   "trailing" -> the silence after the final word (lone heading has no pair)
TESTS: list[tuple[str, str]] = [
    ("Hello. World.", "internal"),
    ("Hello, world.", "internal"),
    ("Hello... world.", "internal"),
    ("Hello \u2014 world.", "internal"),
    ("Hello\n\nWorld.", "internal"),
    ("# Chapter One", "trailing"),
    ("Chapter One. It was a dark night.", "internal"),
]

# Silence detection thresholds. -35 dB is below speech but above room noise;
# 50 ms is long enough to ignore inter-word coarticulation.
SILENCE_NOISE_DB = -35
SILENCE_MIN_D = 0.05


@dataclass
class Result:
    text: str
    engine: str
    gap_ms: float | None
    kind: str  # "internal" | "trailing" | "none" | "error"
    detail: str = ""


# ---------------------------------------------------------------------------
# Audio measurement (ffmpeg/ffprobe only -- no extra Python deps)
# ---------------------------------------------------------------------------
def _duration_secs(path: Path) -> float:
    proc = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return float(json.loads(proc.stdout)["format"]["duration"])


def _silences(path: Path, duration: float) -> list[tuple[float, float]]:
    """Return [(start, end)] seconds for every silence ffmpeg can find."""
    proc = subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-nostats",
            "-i",
            str(path),
            "-af",
            f"silencedetect=noise={SILENCE_NOISE_DB}dB:d={SILENCE_MIN_D}",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
    )
    log = proc.stderr  # silencedetect writes to stderr

    starts = [float(v) for v in re.findall(r"silence_start:\s*(-?[\d.]+)", log)]
    ends = [float(v) for v in re.findall(r"silence_end:\s*([\d.]+)", log)]

    # A file that ends in silence emits silence_start but no silence_end.
    if len(starts) > len(ends):
        starts = starts[: len(ends)] + [starts[-1]]
        ends = ends + [duration]

    return [(s, e) for s, e in zip(starts, ends) if e > s]


def measure_gap(path: Path, mode: str) -> tuple[float | None, str]:
    """Measure the pause the engine produced, in milliseconds.

    Returns (gap_ms, kind). ``kind`` is "none" when the engine ran the words
    together with no measurable pause, which is itself a useful result.
    """
    duration = _duration_secs(path)
    silences = _silences(path, duration)

    internal = [(s, e) for s, e in silences if s > 0.05 and e < duration - 0.05]
    trailing = [(s, e) for s, e in silences if e >= duration - 0.05]

    if mode == "trailing":
        if not trailing:
            return 0.0, "none"
        s, e = max(trailing, key=lambda p: p[1] - p[0])
        return (e - s) * 1000.0, "trailing"

    if not internal:
        return 0.0, "none"

    # The longest internal silence is the one between the two speech groups.
    s, e = max(internal, key=lambda p: p[1] - p[0])
    return (e - s) * 1000.0, "internal"


# ---------------------------------------------------------------------------
# Synthesis
# ---------------------------------------------------------------------------
def _make_chunk(index: int, text: str) -> Chunk:
    words = len(text.split())
    return Chunk(
        id=index,
        chapter_index=0,
        relative_index=index,
        text=text,
        estimated_seconds=(words / 160.0) * 60.0,
    )


def _load_config() -> PresetConfig:
    try:
        return PresetConfig.load("calm_longform")
    except Exception:
        return PresetConfig(voice="default")


def _release(backend) -> None:
    """Drop the model and reclaim VRAM before the next engine loads."""
    try:
        backend.unload()
    except Exception:
        pass
    del backend
    gc.collect()
    try:
        import torch

        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:
        pass


def _cuda_report() -> None:
    try:
        import torch
    except Exception as exc:  # torch is required by both engines
        print(f"[cuda] torch import failed: {exc}")
        return
    if torch.cuda.is_available():
        print(
            f"[cuda] device 0: {torch.cuda.get_device_name(0)} "
            f"(torch {torch.__version__})"
        )
    else:
        print("[cuda] no CUDA device visible -- F5-TTS will fail to initialise.")


def run_engine(engine: str, ref_wav: Path, config: PresetConfig) -> list[Result]:
    results: list[Result] = []
    print(f"[{engine}] loading backend...")

    backend = get_backend(
        VoiceProfile(backend_type=engine, reference_wav=ref_wav)
    )
    try:
        backend.load_model()
        print(f"[{engine}] model loaded")

        for i, (text, mode) in enumerate(TESTS):
            out_path = TEMP_DIR / f"test_{engine}_{i}.wav"
            label = text.replace("\n", "\\n")
            try:
                backend.synthesize_chunk(_make_chunk(i, text), config, out_path)
            except Exception as exc:
                print(f"[{engine}] test {i} FAILED: {exc}")
                results.append(
                    Result(label, engine, None, "error", f"{type(exc).__name__}: {exc}")
                )
                continue

            try:
                gap_ms, kind = measure_gap(out_path, mode)
                results.append(Result(label, engine, gap_ms, kind))
                print(f"[{engine}] test {i}: {kind} gap {gap_ms:.0f} ms")
            except Exception as exc:
                results.append(
                    Result(label, engine, None, "error", f"measure: {exc}")
                )
    finally:
        _release(backend)

    return results


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------
def print_table(results: list[Result]) -> None:
    col_text, col_engine, col_gap = 38, 11, 24
    header = (
        f"{'Test String'.ljust(col_text)} | "
        f"{'Engine'.ljust(col_engine)} | "
        f"{'Silence Gap in ms'}"
    )
    print()
    print(header)
    print("-" * len(header))
    for r in results:
        if r.kind == "error":
            gap = f"ERROR: {r.detail}"
        else:
            gap = f"{r.gap_ms:.0f} ({r.kind})"
        print(
            f"{r.text.ljust(col_text)} | "
            f"{r.engine.ljust(col_engine)} | {gap}"
        )
    print()
    print("Files written to:", TEMP_DIR)
    print(
        "Legend: internal = pause between the two speech groups, "
        "trailing = pause after the last word, "
        "none = words ran together with no measurable gap."
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--ref",
        type=Path,
        default=REFERENCE_WAV,
        help=f"reference WAV for zero-shot cloning (default: {REFERENCE_WAV})",
    )
    parser.add_argument(
        "--engines",
        nargs="+",
        choices=ENGINES,
        default=list(ENGINES),
        help="engines to test (default: both)",
    )
    args = parser.parse_args()

    ref_wav: Path = args.ref
    if not ref_wav.exists():
        print(f"ERROR: reference WAV not found: {ref_wav}", file=sys.stderr)
        print("Edit REFERENCE_WAV at the top of this script, or pass --ref.", file=sys.stderr)
        return 2

    TEMP_DIR.mkdir(parents=True, exist_ok=True)

    _cuda_report()
    config = _load_config()

    results: list[Result] = []
    for engine in args.engines:
        try:
            results.extend(run_engine(engine, ref_wav, config))
        except Exception as exc:
            # Keep going: one engine failing (e.g. missing CUDA) should not
            # hide the results of the other.
            print(f"[{engine}] engine failed: {type(exc).__name__}: {exc}")
            results.append(Result("<engine>", engine, None, "error", str(exc)))

    print_table(results)
    return 0


if __name__ == "__main__":
    # The main guard matters for F5-TTS: its stack imports torch and may spawn
    # worker processes. Without it, a spawned child would re-run the harness.
    raise SystemExit(main())
