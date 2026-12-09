# src/bookforge/incremental_processor.py
"""Incremental Book Processing for UI – enhanced with retry, skip, memory efficiency, and backend_params storage."""

from __future__ import annotations

import json
import logging
import subprocess
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .audio.concat import concat_wavs
from .config import PresetConfig
from .ingest.txt_ingest import BookText, load_txt
from .process.chunker import Chunk, chunk_chapter
from .process.cleaner import clean_text
from .process.tts_formatter import (
    format_for_tts,
    is_heading_line,
    split_leading_heading,
)
from .project import BookProject
from .tts.backend import TTSBackend
from .voice_profile import VoiceProfile


class AbortException(Exception):
    pass


@dataclass
class ProcessingProgress:
    stage: str
    current_chapter: int
    total_chapters: int
    current_chunk: int
    total_chunks: int
    chapter_progress: float
    overall_progress: float
    estimated_time_remaining: str
    status_message: str
    start_time: datetime
    elapsed_time: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "stage": self.stage,
            "current_chapter": self.current_chapter,
            "total_chapters": self.total_chapters,
            "current_chunk": self.current_chunk,
            "total_chunks": self.total_chunks,
            "chapter_progress": self.chapter_progress,
            "overall_progress": self.overall_progress,
            "estimated_time_remaining": self.estimated_time_remaining,
            "status_message": self.status_message,
            "start_time": self.start_time.isoformat(),
            "elapsed_time": self.elapsed_time,
        }


@dataclass
class ChapterProgress:
    chapter_index: int
    cleaned_text: str
    chunks: list[Chunk] = field(default_factory=list)
    processed_chunks: int = 0
    chapter_audio_created: bool = False
    error_message: str | None = None


class IncrementalProcessor:
    def __init__(
        self,
        input_file: Path,
        output_dir: Path,
        backend: TTSBackend,
        voice: VoiceProfile | None = None,
        preset: str = "calm_longform",
        chapter_strategy: str = "auto",
        chapter_min_confidence: float = 0.5,
        normalize: bool = False,
        target_lufs: float = -16.0,
        skip_failed: bool = False,
        refine_backend: TTSBackend | None = None,
    ):
        self.input_file = input_file
        self.output_dir = output_dir
        self.backend = backend
        self.refine_backend = refine_backend
        self.backend_name = "unknown"
        self.preset = preset
        self.chapter_strategy = chapter_strategy
        self.chapter_min_confidence = chapter_min_confidence
        self.normalize = normalize
        self.target_lufs = target_lufs
        self.skip_failed = skip_failed

        self.voice = voice if voice is not None else VoiceProfile()
        # Backward-compat shims for code that reads these directly.
        self.speaker_wav = self.voice.reference_wav
        self.voice_model: Path | None = None
        self.backend_params = self.voice.to_dict()

        self.project = BookProject(output_dir)
        self.config = PresetConfig.load(preset)

        self.book_text: BookText | None = None
        self.chapter_progress: list[ChapterProgress] = []
        self.all_chunks: list[Chunk] = []
        self.start_time = datetime.now(timezone.utc)
        self.stop_requested = False
        self.graceful_stop_requested = False

        # Logging
        self.logger = logging.getLogger("bookforge.processor")
        self.logger.setLevel(logging.DEBUG)
        log_file = output_dir / "processing.log"
        log_file.unlink(missing_ok=True)
        fh = logging.FileHandler(log_file, encoding="utf-8")
        fh.setLevel(logging.DEBUG)
        formatter = logging.Formatter("%(asctime)s - %(levelname)s - %(message)s")
        fh.setFormatter(formatter)
        self.logger.addHandler(fh)
        self.logger.info(f"Processor initialised for {input_file}")

        self.progress_file = output_dir / "processing_progress.json"
        self.chunks_index_file = output_dir / "chunks_index.json"

        self._chunk_metadata: list[dict] = []
        self._reopened_from_index = False

        # Always load the chunk index if it exists. A completed project has
        # no progress file, but its chunk index is still the authoritative
        # map of chunk id -> text/file, which is needed to refine
        # (re-synthesise) individual chunks without re-parsing the book.
        if self.chunks_index_file.exists():
            try:
                with self.chunks_index_file.open("r") as f:
                    self._chunk_metadata = json.load(f)
            except (json.JSONDecodeError, OSError):
                self._chunk_metadata = []

        # Re-opening a completed project: no progress file, but meta.json and
        # a chunk index exist. Reconstruct chapter state from the index so the
        # pipeline sees a complete-but-re-openable book.
        meta_file = output_dir / "meta.json"
        if (
            not self.progress_file.exists()
            and self._chunk_metadata
            and meta_file.exists()
        ):
            self.chapter_progress = self._rebuild_chapter_progress_from_index()
            self._reopened_from_index = bool(self.chapter_progress)
            if self._reopened_from_index:
                self.logger.info(
                    f"Re-opened completed project from chunk index "
                    f"({len(self.chapter_progress)} chapters, "
                    f"{len(self._chunk_metadata)} chunks)"
                )

    def _rebuild_chapter_progress_from_index(self) -> list[ChapterProgress]:
        """Reconstruct chapter state from chunks_index.json.

        Used when a completed project (meta.json present, no progress file) is
        re-opened for refinement. Chunk text comes from the index; a chapter is
        considered rendered when its chapter WAV exists.
        """
        by_chapter: dict[int, list[dict]] = {}
        for meta in self._chunk_metadata:
            chapter_idx = meta.get("chapter_index")
            if chapter_idx is None:
                continue
            by_chapter.setdefault(int(chapter_idx), []).append(meta)

        if not by_chapter:
            return []

        chapters: list[ChapterProgress] = []
        for chapter_idx in range(max(by_chapter) + 1):
            metas = sorted(
                by_chapter.get(chapter_idx, []),
                key=lambda m: m.get("relative_index", 0),
            )
            chunks = [
                Chunk(
                    id=int(m["id"]),
                    chapter_index=chapter_idx,
                    relative_index=int(m.get("relative_index", 0)),
                    text=m.get("text", ""),
                    estimated_seconds=float(
                        m.get("actual_duration") or m.get("estimated_seconds") or 0.0
                    ),
                )
                for m in metas
                if "id" in m
            ]
            chapter_wav = self.project.chapters_dir / f"chapter_{chapter_idx + 1:02d}.wav"
            chapters.append(
                ChapterProgress(
                    chapter_index=chapter_idx,
                    cleaned_text="",
                    chunks=chunks,
                    processed_chunks=len(chunks),
                    chapter_audio_created=chapter_wav.exists(),
                    error_message=None,
                )
            )
        return chapters

    def _chunks_from_index(self, chapter_idx: int) -> list[Chunk]:
        """Reconstruct a chapter's chunks from chunks_index.json (authoritative IDs)."""
        metas = sorted(
            [
                m
                for m in self._chunk_metadata
                if m.get("chapter_index") is not None
                and int(m["chapter_index"]) == chapter_idx
            ],
            key=lambda m: int(m.get("relative_index", 0)),
        )
        return [
            Chunk(
                id=int(m["id"]),
                chapter_index=chapter_idx,
                relative_index=int(m.get("relative_index", 0)),
                text=m.get("text", ""),
                estimated_seconds=float(
                    m.get("actual_duration") or m.get("estimated_seconds") or 0.0
                ),
            )
            for m in metas
            if "id" in m
        ]

    @staticmethod
    def _prepare_chapter_text(raw: str) -> str:
        """Clean a chapter and flatten it for TTS, keeping a heading isolated."""
        text = clean_text(raw)
        heading, body = split_leading_heading(text)
        if not heading:
            return format_for_tts(text)
        parts = [format_for_tts(heading)]
        if body:
            parts.append(format_for_tts(body))
        return "\n\n".join(parts)

    def _chunk_chapter_text(
        self, chapter_idx: int, text: str, starting_id: int
    ) -> list[Chunk]:
        """Chunk a prepared chapter, giving a leading heading its own chunk.

        ``chunk_chapter`` is deliberately left untouched: it merges short
        paragraphs into the first chunk, which would swallow a heading. Here
        the heading is emitted as chunk 0 so the pipeline can insert a pause
        after it during concatenation.
        """
        heading, body = split_leading_heading(text)
        if not heading:
            return chunk_chapter(
                text, self.config, chapter_idx, starting_chunk_id=starting_id
            )

        head_chunk = Chunk(
            id=starting_id,
            chapter_index=chapter_idx,
            relative_index=0,
            text=heading,
            estimated_seconds=(len(heading.split()) / 160.0) * 60.0,
        )
        body_chunks = chunk_chapter(
            body, self.config, chapter_idx, starting_chunk_id=starting_id + 1
        )
        # chunk_chapter numbers body chunks from 0; shift them after the heading.
        for offset, chunk in enumerate(body_chunks, start=1):
            chunk.relative_index = offset
        return [head_chunk, *body_chunks]

    # ---- Public API ----
    def abort(self):
        self.stop_requested = True
        self.logger.warning("Abort requested by user")

    def request_graceful_stop(self):
        self.graceful_stop_requested = True
        self.logger.info("Graceful stop requested")

    def prepare_text(self) -> None:
        if self.book_text is not None:
            return
        if self._reopened_from_index:
            # A completed project was rebuilt from its chunk index; re-parsing
            # the book here would discard that reconstructed state.
            self.logger.info("Re-opened from chunk index; skipping text re-parse.")
            return
        self.logger.info("Preparing text...")
        self.book_text = load_txt(
            self.input_file,
            chapter_strategy=self.chapter_strategy,
            min_confidence=self.chapter_min_confidence,
        )
        self.chapter_progress = [
            ChapterProgress(chapter_index=i, cleaned_text=self._prepare_chapter_text(ch))
            for i, ch in enumerate(self.book_text.chapters)
        ]
        self.logger.info(f"Found {len(self.chapter_progress)} chapters")
        self._save_progress()

    def process_next_chapter(self) -> bool:
        if self.stop_requested:
            self.logger.info("Stop requested, skipping")
            raise AbortException("Processing aborted")
        if self.book_text is None and not self._reopened_from_index:
            raise ValueError("Must call prepare_text() first")

        for cp in self.chapter_progress:
            if not cp.chapter_audio_created and cp.error_message is None:
                self._process_chapter(cp)
                self._save_progress()
                return True
        return False

    def retry_failed_chapters(self) -> None:
        self.logger.info("Retrying failed chapters...")
        for cp in self.chapter_progress:
            if cp.error_message:
                cp.error_message = None
                cp.processed_chunks = 0
                cp.chapter_audio_created = False
                cp.chunks = []
        self._save_progress()
        self.logger.info("Failed chapters reset for retry.")

    def re_synthesize_chunk(self, chunk_id: int, backend: TTSBackend | None = None) -> None:
        """Re‑synthesize a single chunk by its ID.

        Uses ``backend`` when provided, else the configured refine backend,
        else the processor's draft backend.
        """
        synth_backend = backend or self.refine_backend or self.backend
        chunk_meta = None
        for meta in self._chunk_metadata:
            if meta.get("id") == chunk_id:
                chunk_meta = meta
                break

        if not chunk_meta:
            raise ValueError(f"Chunk {chunk_id} not found in metadata.")

        chapter_idx = chunk_meta.get("chapter_index")
        if chapter_idx is None or chapter_idx >= len(self.chapter_progress):
            raise ValueError(f"Chapter index {chapter_idx} out of range.")

        cp = self.chapter_progress[chapter_idx]

        chunk_obj = None
        for ch in cp.chunks:
            if ch.id == chunk_id:
                chunk_obj = ch
                break

        if not chunk_obj:
            from .process.chunker import Chunk

            chunk_obj = Chunk(
                id=chunk_id,
                chapter_index=chapter_idx,
                relative_index=chunk_meta.get("relative_index", 0),
                text=chunk_meta.get("text", ""),
                estimated_seconds=chunk_meta.get("estimated_seconds", 10.0),
            )
            cp.chunks.append(chunk_obj)

        # Remove old WAV file
        wav_path = self.project.chunks_dir / f"chunk_{chunk_id:05d}.wav"
        if wav_path.exists():
            wav_path.unlink()

        # Re‑synthesize with context (optional)
        synth_backend.synthesize_chunk(chunk_obj, self.config, wav_path)

        # Update metadata with actual duration
        duration = self._get_audio_duration(wav_path)
        for meta in self._chunk_metadata:
            if meta.get("id") == chunk_id:
                meta["actual_duration"] = duration

        # Reset chapter error and mark as incomplete for re-concatenation.
        # processed_chunks must be reset as well: otherwise _process_chapter
        # skips every chunk (processed_chunks > idx) and never re-concatenates
        # the chapter. Chunks whose WAV already exists are reused by the skip
        # branch, so only this chunk is actually re-synthesised.
        if cp.error_message:
            cp.error_message = None
        cp.processed_chunks = 0
        cp.chapter_audio_created = False

        # Chapter and book audio now contain stale audio for this chunk.
        # Remove them so the next processing loop / finalize regenerates them.
        stale_paths = [
            self.project.chapters_dir / f"chapter_{chapter_idx + 1:02d}.wav",
            self.output_dir / "book.wav",
        ]
        for stale in stale_paths:
            try:
                stale.unlink(missing_ok=True)
            except OSError as e:
                self.logger.warning(f"Could not remove stale audio {stale}: {e}")

        self._save_progress()
        self.logger.info(f"Re‑synthesized chunk {chunk_id}")

    def refine_chunk_and_rebuild(
        self,
        chunk_id: int,
        refine_backend: TTSBackend,
    ) -> None:
        """Re-synthesise one chunk with ``refine_backend`` and rebuild its audio chain.

        Rebuilds the owning chapter, then the book WAV when the book is
        complete (an in-progress book has no book WAV to rebuild yet).
        """
        self.re_synthesize_chunk(chunk_id, backend=refine_backend)

        chapter_idx = None
        for meta in self._chunk_metadata:
            if meta.get("id") == chunk_id:
                chapter_idx = meta.get("chapter_index")
                break
        if chapter_idx is None or chapter_idx >= len(self.chapter_progress):
            raise ValueError(f"Chapter index for chunk {chunk_id} not found.")

        self._process_chapter(self.chapter_progress[chapter_idx])
        self._save_progress()

        if self.is_complete():
            self.finalize_book()
        else:
            self.logger.info(
                f"Chunk {chunk_id} refined; book is not complete yet, "
                f"skipping book WAV rebuild."
            )

    def finalize_book(self) -> None:
        if not self.is_complete():
            raise ValueError("Cannot finalize: processing not complete")
        self.logger.info("Finalizing book...")
        chapter_wavs = [
            self.project.chapters_dir / f"chapter_{i + 1:02d}.wav"
            for i in range(len(self.chapter_progress))
        ]
        if chapter_wavs:
            book_wav = self.output_dir / "book.wav"
            concat_wavs(chapter_wavs, book_wav)
            self._trim_trailing_silence(book_wav)
            if self.normalize:
                from .audio.normalise import normalize_audio

                normalized_wav = self.output_dir / "book_normalized.wav"
                normalize_audio(book_wav, normalized_wav, target_lufs=self.target_lufs)
                book_wav.unlink()
                normalized_wav.rename(book_wav)

        if self._chunk_metadata:
            chunk_dicts = self._chunk_metadata
        else:
            chunk_dicts = [chunk.to_dict() for chunk in self.all_chunks]

        # Re-opened projects have no BookText; preserve chapter titles from the
        # existing meta.json instead of overwriting them with an empty list.
        existing_titles: list = []
        if self.book_text is None:
            meta_path = self.output_dir / "meta.json"
            try:
                if meta_path.exists():
                    with meta_path.open("r") as f:
                        existing_titles = json.load(f).get("chapter_titles", []) or []
            except (json.JSONDecodeError, OSError) as e:
                self.logger.warning(f"Could not preserve chapter titles: {e}")

        self.project.save_index(chunk_dicts)
        self.project.save_meta(
            {
                "backend": self.backend_name,
                "source_file": str(self.input_file.resolve()),
                "preset": self.preset,
                "chapter_strategy": self.chapter_strategy,
                "chapter_min_confidence": self.chapter_min_confidence,
                "normalize": self.normalize,
                "target_lufs": self.target_lufs,
                "chapter_titles": (
                    self.book_text.chapter_titles if self.book_text else existing_titles
                ),
                "version": "1.2.0",
                "processing_completed": datetime.now(timezone.utc).isoformat(),
                "backend_params": self.backend_params,
                # New: preserve voice reference for later lookup
                "speaker_wav": str(self.speaker_wav) if self.speaker_wav else None,
                "voice": self.voice.to_dict(),
            }
        )
        if self.progress_file.exists():
            self.progress_file.unlink()
        self.logger.info("Finalization complete")

    def is_complete(self) -> bool:
        if not self.chapter_progress:
            return False
        # Re-opened completed projects have no BookText (no re-parse), but are
        # complete if every chapter WAV is present.
        if self.book_text is None and not self._reopened_from_index:
            return False
        return all(cp.chapter_audio_created for cp in self.chapter_progress)

    # ---- Progress helpers ----
    def get_progress(self) -> ProcessingProgress:
        if not self.chapter_progress:
            return ProcessingProgress(
                stage="preparing_text",
                current_chapter=0,
                total_chapters=0,
                current_chunk=0,
                total_chunks=0,
                chapter_progress=0.0,
                overall_progress=0.0,
                estimated_time_remaining="Unknown",
                status_message="Preparing text...",
                start_time=self.start_time,
                elapsed_time=self._format_elapsed_time(),
            )

        total_chapters = len(self.chapter_progress)
        completed_chapters = sum(1 for cp in self.chapter_progress if cp.chapter_audio_created)
        current_chapter_idx = 0
        current_chunk_total = 0
        current_chunk_done = 0
        for i, cp in enumerate(self.chapter_progress):
            if not cp.chapter_audio_created and cp.error_message is None:
                current_chapter_idx = i
                current_chunk_total = len(cp.chunks)
                current_chunk_done = cp.processed_chunks
                break
        else:
            current_chapter_idx = total_chapters

        chapter_progress = (
            current_chunk_done / max(current_chunk_total, 1) if current_chunk_total else 1.0
        )
        overall_progress = (completed_chapters + chapter_progress) / max(total_chapters, 1)

        elapsed = (datetime.now(timezone.utc) - self.start_time).total_seconds()
        if overall_progress > 0:
            total_est = elapsed / overall_progress
            remaining = total_est - elapsed
            eta = self._format_time_remaining(remaining)
        else:
            eta = "Calculating..."

        if current_chapter_idx >= total_chapters:
            status = "All chapters processed"
        elif current_chunk_total == 0:
            status = f"Preparing chapter {current_chapter_idx + 1}/{total_chapters}"
        else:
            status = f"Synthesizing chunk {current_chunk_done + 1}/{current_chunk_total} in Chapter {current_chapter_idx + 1}"

        return ProcessingProgress(
            stage="processing_chapters",
            current_chapter=current_chapter_idx + 1,
            total_chapters=total_chapters,
            current_chunk=current_chunk_done + 1,
            total_chunks=current_chunk_total,
            chapter_progress=chapter_progress,
            overall_progress=overall_progress,
            estimated_time_remaining=eta,
            status_message=status,
            start_time=self.start_time,
            elapsed_time=self._format_elapsed_time(),
        )

    @property
    def chapter_statuses(self) -> list[dict[str, Any]]:
        if not self.chapter_progress:
            return []
        return [
            {
                "index": cp.chapter_index + 1,
                "processed": cp.chapter_audio_created,
                "error": cp.error_message or "",
                "chunks_done": cp.processed_chunks,
                "chunks_total": len(cp.chunks),
            }
            for cp in self.chapter_progress
        ]

    # ---- Resume support ----
    def load_progress(self) -> bool:
        if not self.progress_file.exists():
            return False
        with self.progress_file.open("r") as f:
            data = json.load(f)

        self.backend_name = data.get("backend_name", self.backend_name)

        # Reconstruct the VoiceProfile from the new 'voice' key, falling back
        # to legacy keys for older progress files.
        if data.get("voice"):
            self.voice = VoiceProfile.from_dict(data["voice"])
        else:
            legacy = dict(data.get("backend_params") or {})
            legacy["backend_type"] = data.get("backend_name") or "f5"
            if data.get("speaker_wav"):
                legacy["speaker_wav"] = data["speaker_wav"]
            self.voice = VoiceProfile.from_dict(legacy)
        self.speaker_wav = self.voice.reference_wav
        self.voice_model = Path(data["voice_model"]) if data.get("voice_model") else None
        self.backend_params = self.voice.to_dict()

        if self.book_text is None:
            self.prepare_text()

        # Load the chunk index FIRST so resumed chapters reuse the exact chunk
        # IDs from the authoritative index instead of guessing a starting ID.
        if self.chunks_index_file.exists():
            try:
                with self.chunks_index_file.open("r") as f:
                    self._chunk_metadata = json.load(f)
            except (json.JSONDecodeError, OSError):
                self._chunk_metadata = []

        saved_cp = data.get("chapter_progress", [])
        for i, cp in enumerate(self.chapter_progress):
            if i < len(saved_cp):
                cp.processed_chunks = saved_cp[i].get("processed_chunks", 0)
                cp.chapter_audio_created = saved_cp[i].get("chapter_audio_created", False)
                cp.error_message = saved_cp[i].get("error_message", None)
                if not cp.chunks and cp.cleaned_text:
                    cp.chunks = self._chunks_from_index(cp.chapter_index)
                    if not cp.chunks:
                        # Legacy project without a chunk index for this chapter:
                        # fall back to re-chunking textually.
                        starting_id = saved_cp[i].get("chunks_count", 0)
                        cp.chunks = self._chunk_chapter_text(
                            cp.chapter_index, cp.cleaned_text, starting_id
                        )
        self.logger.info("Resumed progress from previous session")
        return True

    # ---- Internals ----
    def _process_chapter(self, cp: ChapterProgress) -> None:
        chapter_idx = cp.chapter_index
        self.logger.info(f"Starting chapter {chapter_idx + 1}/{len(self.chapter_progress)}")

        if not cp.chunks:
            starting_chunk_id = len(self._chunk_metadata) if self._chunk_metadata else 0
            cp.chunks = self._chunk_chapter_text(
                chapter_idx, cp.cleaned_text, starting_chunk_id
            )

        # Pre-flight: if progress says chunks were processed but the WAV
        # files are missing, reset the chapter's progress counter so we
        # reprocess from scratch. This handles stale state from prior runs
        # (e.g. after a container was removed and its layer was discarded,
        # or after a manual cleanup of the chunks directory).
        if cp.processed_chunks > 0:
            missing_chunk_ids: list[int] = []
            for chunk in cp.chunks[: cp.processed_chunks]:
                expected = self.project.chunks_dir / f"chunk_{chunk.id:05d}.wav"
                if not expected.exists():
                    missing_chunk_ids.append(chunk.id)
            if missing_chunk_ids:
                self.logger.warning(
                    f"Chapter {chapter_idx + 1}: {len(missing_chunk_ids)} chunks "
                    f"marked processed but WAV files missing. Resetting chapter "
                    f"progress."
                )
                cp.processed_chunks = 0
                cp.chapter_audio_created = False

        chunk_wav_files = []
        max_retries = getattr(self.config, "retries", 3)
        retry_delay = getattr(self.config, "retry_delay", 1.0)

        for idx, chunk in enumerate(cp.chunks):
            if cp.processed_chunks > idx:
                # Chunk was already processed in a previous session. Include its
                # WAV in the concat list so a mid-chapter resume doesn't drop the
                # beginning of the chapter.
                out_wav = self.project.chunks_dir / f"chunk_{chunk.id:05d}.wav"
                if out_wav.exists():
                    chunk_wav_files.append(out_wav)
                continue
            if self.stop_requested:
                self.logger.warning(f"Aborting during chapter {chapter_idx + 1} chunk {chunk.id}")
                raise AbortException("Processing aborted")

            out_wav = self.project.chunks_dir / f"chunk_{chunk.id:05d}.wav"
            if out_wav.exists():
                self.logger.debug(f"Chunk {chunk.id} already exists, skipping.")
                chunk_wav_files.append(out_wav)
                cp.processed_chunks += 1
                self._append_chunk_metadata(chunk)
                self._save_progress()
                continue

            # Context-buffer prepending disabled: XTTS synthesised the prefix
            # as audio, but the prefix was never trimmed from the output, so
            # every chunk boundary repeated the previous chunk's last sentence.
            # Proper context buffering (prepend + trim-from-output) is a
            # future enhancement. For now, chunks are synthesised in isolation.
            context_chunk = chunk

            from bookforge.tts.exceptions import CudaDeviceAssertError

            for attempt in range(1, max_retries + 1):
                try:
                    self.backend.synthesize_chunk(context_chunk, self.config, out_wav)
                    chunk_wav_files.append(out_wav)
                    cp.processed_chunks += 1
                    # Store actual duration
                    duration = self._get_audio_duration(out_wav)
                    chunk.estimated_seconds = duration  # update estimate
                    self._append_chunk_metadata(chunk)
                    self._save_progress()
                    self.logger.debug(f"Chunk {chunk.id} done")
                    break
                except CudaDeviceAssertError as e:
                    cp.error_message = str(e)
                    self.logger.error(
                        f"Chapter {chapter_idx + 1} chunk {chunk.id} hit a fatal "
                        f"CUDA error: {e}"
                    )
                    raise  # Abort the whole chapter immediately
                except Exception as e:
                    self.logger.warning(
                        f"Chunk {chunk.id} attempt {attempt}/{max_retries} failed: {e}"
                    )
                    if attempt == max_retries:
                        cp.error_message = f"Chunk {chunk.id}: {e} after {max_retries} attempts"
                        self.logger.error(
                            f"Chapter {chapter_idx + 1} chunk {chunk.id} permanently failed."
                        )
                        if self.skip_failed:
                            self.logger.warning("Skipping this chapter due to skip_failed=True")
                            return
                        else:
                            raise
                    time.sleep(retry_delay * (2 ** (attempt - 1)))

            if self.graceful_stop_requested:
                self._save_progress()
                self.stop_requested = True
                raise AbortException("Processing stopped after current chunk")

        if chunk_wav_files and not cp.chapter_audio_created and cp.error_message is None:
            chapter_wav = self.project.chapters_dir / f"chapter_{chapter_idx + 1:02d}.wav"
            if len(chunk_wav_files) != len(cp.chunks):
                self.logger.error(
                    f"Chapter {chapter_idx} missing chunks in concat list. "
                    f"Expected {len(cp.chunks)}, got {len(chunk_wav_files)}"
                )
            # A heading chunk is read as its own clip; add a real pause after it
            # because the engines do not turn newlines into silence themselves.
            pause_after = (
                0
                if (
                    chunk_wav_files
                    and len(chunk_wav_files) == len(cp.chunks)
                    and is_heading_line(cp.chunks[0].text)
                )
                else None
            )
            concat_wavs(chunk_wav_files, chapter_wav, pause_after_index=pause_after)
            cp.chapter_audio_created = True
            self.logger.info(f"Chapter {chapter_idx + 1} complete")
        elif not chunk_wav_files and not cp.chapter_audio_created and cp.error_message is None:
            # No WAV files were produced. Either the chapter text was empty
            # (no chunks) or the chunk generation failed silently.
            if not cp.chunks:
                self.logger.warning(
                    f"Chapter {chapter_idx + 1} produced no chunks. "
                    f"Chapter text length: {len(cp.cleaned_text or '')}. "
                    f"Marking as errored."
                )
                cp.error_message = (
                    f"Chapter {chapter_idx + 1} produced no audio (empty text)"
                )
            else:
                # Chunks exist but no files were produced or found.
                # This should be caught by the pre-flight check, but log it
                # in case the pre-flight missed a case.
                self.logger.warning(
                    f"Chapter {chapter_idx + 1}: {len(cp.chunks)} chunks "
                    f"generated but no WAV files present. Chapter will remain "
                    f"in not-done state."
                )

    def _get_audio_duration(self, audio_path: Path) -> float:
        """Get duration in seconds using ffprobe."""
        try:
            result = subprocess.run(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-show_entries",
                    "format=duration",
                    "-of",
                    "default=noprint_wrappers=1:nokey=1",
                    str(audio_path),
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            return float(result.stdout.strip())
        except Exception as e:
            self.logger.warning(f"Failed to get duration for {audio_path}: {e}")
            return 0.0

    def _append_chunk_metadata(self, chunk: Chunk) -> None:
        data = chunk.to_dict()
        data["actual_duration"] = chunk.estimated_seconds  # we updated it
        # Upsert by chunk id: forcing a chapter rebuild re-walks chunks that
        # are already indexed, and duplicate entries would corrupt the index.
        for i, existing in enumerate(self._chunk_metadata):
            if existing.get("id") == chunk.id:
                self._chunk_metadata[i] = data
                break
        else:
            self._chunk_metadata.append(data)
        with self.chunks_index_file.open("w") as f:
            json.dump(self._chunk_metadata, f, indent=2)

    def _save_progress(self) -> None:
        progress_data = {
            "input_file": str(self.input_file),
            "output_dir": str(self.output_dir),
            "backend_name": self.backend_name,
            "speaker_wav": str(self.speaker_wav) if self.speaker_wav else None,
            "preset": self.preset,
            "chapter_strategy": self.chapter_strategy,
            "chapter_min_confidence": self.chapter_min_confidence,
            "normalize": self.normalize,
            "target_lufs": self.target_lufs,
            "skip_failed": self.skip_failed,
            "backend_params": self.backend_params,
            "voice": self.voice.to_dict(),
            "chapter_progress": [
                {
                    "chapter_index": cp.chapter_index,
                    "processed_chunks": cp.processed_chunks,
                    "chapter_audio_created": cp.chapter_audio_created,
                    "error_message": cp.error_message,
                    "chunks_count": len(cp.chunks),
                }
                for cp in self.chapter_progress
            ],
            "all_chunks_count": len(self._chunk_metadata),
            "start_time": self.start_time.isoformat(),
        }
        with self.progress_file.open("w") as f:
            json.dump(progress_data, f, indent=2)

    def _format_time_remaining(self, seconds: float) -> str:
        if seconds < 60:
            return f"{int(seconds)}s"
        elif seconds < 3600:
            mins = int(seconds // 60)
            secs = int(seconds % 60)
            return f"{mins}m {secs}s"
        else:
            hours = int(seconds // 3600)
            mins = int((seconds % 3600) // 60)
            return f"{hours}h {mins}m"

    def _format_elapsed_time(self) -> str:
        elapsed = (datetime.now(timezone.utc) - self.start_time).total_seconds()
        return self._format_time_remaining(elapsed)

    def _trim_trailing_silence(self, audio_path: Path) -> None:
        try:
            tmp = audio_path.parent / (audio_path.name + ".tmp.wav")
            subprocess.run(
                [
                    "ffmpeg",
                    "-i",
                    str(audio_path),
                    "-af",
                    "silenceremove=stop_periods=-1:stop_duration=1:stop_threshold=-40dB",
                    str(tmp),
                    "-y",
                ],
                check=True,
                capture_output=True,
            )
            tmp.rename(audio_path)
        except Exception as e:
            self.logger.warning(f"Silence trimming failed: {e}")
