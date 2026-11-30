# src/bookforge/ui/views/audio_studio.py
"""Audio Studio – single-file editing with waveform, playback, selection, and export."""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import uuid
import logging
from pathlib import Path

logger = logging.getLogger(__name__)

from nicegui import ui


def _audio_url(path: Path) -> str:
    """Convert an absolute filesystem path to a NiceGUI-servable URL path.

    NiceGUI serves files relative to the app root (CWD in the container).
    Absolute paths like /app/temp/... produce URLs like /app/temp/...
    which the static file server cannot resolve. We want URLs like
    /temp/... instead, so strip the app root prefix.
    """
    try:
        rel = path.relative_to(Path.cwd())
        return f"/{rel.as_posix()}"
    except ValueError:
        # Path is not under CWD; return as-is and hope NiceGUI can serve it.
        return path.as_posix()

from bookforge.audio.editor import (
    apply_fade,
    delete_range,
    new_working_copy,
    normalize_loudness,
    shift_pitch,
    snapshot,
    trim,
    trim_silence,
)
from bookforge.audio.peaks import TEMP_STUDIO_DIR, extract_peaks, get_metadata, get_duration
from bookforge.ui.components import safe_notify
from bookforge.ui.recorder import record_audio_ui

AUDIO_EDITS_DIR = Path("audio_edits")


ui.add_body_html("""
<script>
    // ============ Audio Studio waveform ============
    // All JS for the waveform canvas lives here. Functions called
    // from Python must be assigned to window.

    let studioPeaks = [];
    let studioDuration = 0;
    let studioSelectionStart = 0;
    let studioSelectionEnd = 0;
    let studioIsSelecting = false;
    let studioSelectStartX = 0;

    window.setStudioPeaks = function(peaks, duration) {
        studioPeaks = peaks;
        studioDuration = duration;
        studioSelectionStart = 0;
        studioSelectionEnd = 0;
        window.drawStudioWaveform();
    };

    // Emit event to Python via NiceGUI
    function emitEvent(eventName, payload) {
        if (typeof window.emitEvent === 'function') {
            window.emitEvent(eventName, payload);
        } else {
            console.warn('Audio Studio: emitEvent not available, falling back to hidden input');
            const input = document.getElementById('studio_selection');
            if (input) {
                input.value = JSON.stringify(payload);
                input.dispatchEvent(new Event('change'));
            }
        }
    }

    window.drawStudioWaveform = function() {
        const canvas = document.getElementById('studioWaveform');
        if (!canvas) return;
        const ctx = canvas.getContext('2d');
        const w = canvas.width;
        const h = canvas.height;

        const dark = window.matchMedia('(prefers-color-scheme: dark)').matches;
        const bg = dark ? '#1e1e1e' : '#f0f0f0';
        const wave = dark ? '#8888cc' : '#4a4a8a';
        const mid = dark ? '#444' : '#ccc';
        const playheadColor = '#e74c3c';

        ctx.clearRect(0, 0, w, h);
        ctx.fillStyle = bg;
        ctx.fillRect(0, 0, w, h);

        const midY = h / 2;
        const halfH = h / 2 - 6;

        // Centre line
        ctx.strokeStyle = mid;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(0, midY);
        ctx.lineTo(w, midY);
        ctx.stroke();

        if (!studioPeaks.length) return;

        // Selection overlay
        if (studioSelectionEnd > studioSelectionStart && studioDuration > 0) {
            const sx = (studioSelectionStart / studioDuration) * w;
            const ex = (studioSelectionEnd / studioDuration) * w;
            ctx.fillStyle = 'rgba(100, 150, 255, 0.3)';
            ctx.fillRect(sx, 0, ex - sx, h);
        }

        // Waveform
        ctx.strokeStyle = wave;
        ctx.lineWidth = 1;
        const step = w / studioPeaks.length;
        for (let i = 0; i < studioPeaks.length; i++) {
            const [mn, mx] = studioPeaks[i];
            const x = i * step;
            const y1 = midY - mx * halfH;
            const y2 = midY - mn * halfH;
            ctx.beginPath();
            ctx.moveTo(x, y1);
            ctx.lineTo(x, y2);
            ctx.stroke();
        }

        // Playhead
        const audio = document.getElementById('studio_audio');
        if (audio && studioDuration > 0) {
            const px = (audio.currentTime / studioDuration) * w;
            ctx.strokeStyle = playheadColor;
            ctx.lineWidth = 2;
            ctx.beginPath();
            ctx.moveTo(px, 0);
            ctx.lineTo(px, h);
            ctx.stroke();
        }
    };

    window.updateStudioPlayhead = function() {
        const audio = document.getElementById('studio_audio');
        if (audio) {
            const t = audio.currentTime;
            const total = studioDuration;
            const display = document.getElementById('studio_time_display');
            if (display) {
                display.textContent = formatTime(t) + ' / ' + formatTime(total);
            }
            window.drawStudioWaveform();
        }
        requestAnimationFrame(window.updateStudioPlayhead);
    };

    function formatTime(sec) {
        const m = Math.floor(sec / 60);
        const s = Math.floor(sec % 60);
        return m + ':' + (s < 10 ? '0' : '') + s;
    }

    function getMouseX(e, canvas) {
        const rect = canvas.getBoundingClientRect();
        const scaleX = canvas.width / rect.width;
        return (e.clientX - rect.left) * scaleX;
    }

    function sendSelection(startSec, endSec) {
        if (typeof emitEvent === 'function') {
            emitEvent('studio_selection', {start: startSec, end: endSec});
        } else {
            console.warn('Audio Studio: emitEvent not available, falling back to hidden input');
            const input = document.getElementById('studio_selection');
            if (input) {
                input.value = JSON.stringify({start: startSec, end: endSec});
                input.dispatchEvent(new Event('change'));
            }
        }
    }

    function attachStudioListeners() {
        const canvas = document.getElementById('studioWaveform');
        if (!canvas) {
            setTimeout(attachStudioListeners, 200);
            return;
        }

        canvas.addEventListener('mousedown', function(e) {
            const x = getMouseX(e, canvas);
            studioSelectStartX = x;
            studioIsSelecting = true;
            window.drawStudioWaveform();
        });

        canvas.addEventListener('mousemove', function(e) {
            if (!studioIsSelecting) return;
            const x = getMouseX(e, canvas);
            const w = canvas.width;
            const startPx = Math.min(studioSelectStartX, x);
            const endPx = Math.max(studioSelectStartX, x);
            if (studioDuration > 0) {
                studioSelectionStart = (startPx / w) * studioDuration;
                studioSelectionEnd = (endPx / w) * studioDuration;
                window.drawStudioWaveform();
            }
        });

        canvas.addEventListener('mouseup', function(e) {
            if (!studioIsSelecting) return;
            studioIsSelecting = false;
            const x = getMouseX(e, canvas);
            const w = canvas.width;
            const clickTol = 3;  // pixels — below this, treat as click, not drag
            if (Math.abs(x - studioSelectStartX) < clickTol) {
                // Single click -> seek
                if (studioDuration > 0) {
                    const t = (x / w) * studioDuration;
                    const audio = document.getElementById('studio_audio');
                    if (audio) audio.currentTime = t;
                }
                studioSelectionStart = 0;
                studioSelectionEnd = 0;
                sendSelection(0, 0);
            } else {
                sendSelection(studioSelectionStart, studioSelectionEnd);
            }
            window.drawStudioWaveform();
        });

        canvas.addEventListener('mouseleave', function() {
            studioIsSelecting = false;
        });

        requestAnimationFrame(window.updateStudioPlayhead);
    }

    // Retry until the canvas exists
    attachStudioListeners();
</script>
""", shared=True)


def _sanitise_filename(name: str) -> str:
    """Replace non-filename-safe characters with underscores."""
    return re.sub(r"[^a-zA-Z0-9 _.-]", "_", name)


def _audio_url(path: Path) -> str:
    """Map a filesystem path under temp/ to the /temp static URL.

    main.py serves the `temp/` directory at the `/temp` URL prefix via
    `app.add_static_files("/temp", Path("temp"))`. Working copies live
    under temp/studio/sessions/..., so we convert an absolute path back
    to a URL the browser can fetch.
    """
    try:
        rel = path.resolve().relative_to(Path("temp").resolve())
    except ValueError:
        rel = path
    return "/temp/" + rel.as_posix()


def view():
    container = ui.column().classes("w-full")

    # ---- View state ----
    state = {
        "source_path": None,
        "source_url": None,        # NEW: for NiceGUI serving
        "working_path": None,      # absolute, for editor operations
        "working_url": None,       # NEW: for NiceGUI serving
        "duration": 0.0,
        "peaks": [],               # list of (min, max) tuples
        "selection_start": 0.0,
        "selection_end": 0.0,
        "has_selection": False,
        "undo_stack": [],          # list of snapshot Paths
        "redo_stack": [],
        "session_dir": None,
        "playing": False,
    }

    # ---- UI elements (defined later) ----
    metadata_label: ui.label | None = None
    waveform_canvas_html: ui.html | None = None
    audio_player: ui.audio | None = None
    selection_label: ui.label | None = None
    play_btn: ui.button | None = None
    trim_btn: ui.button | None = None
    delete_btn: ui.button | None = None
    undo_btn: ui.button | None = None
    redo_btn: ui.button | None = None
    export_filename: ui.input | None = None
    export_btn: ui.button | None = None
    clear_btn: ui.button | None = None

    # ---- Helpers ----
    def update_ui_state():
        """Enable/disable buttons based on current state."""
        has_file = state["working_path"] is not None
        has_sel = state["has_selection"]

        if trim_btn:
            try:
                trim_btn.enabled = has_file and has_sel
            except RuntimeError:
                pass
        if delete_btn:
            try:
                delete_btn.enabled = has_file and has_sel
            except RuntimeError:
                pass
        if undo_btn:
            try:
                undo_btn.enabled = has_file and len(state["undo_stack"]) > 0
            except RuntimeError:
                pass
        if redo_btn:
            try:
                redo_btn.enabled = has_file and len(state["redo_stack"]) > 0
            except RuntimeError:
                pass
        if export_btn:
            try:
                export_btn.enabled = has_file
            except RuntimeError:
                pass
        if clear_btn:
            try:
                clear_btn.visible = has_file
            except RuntimeError:
                pass

        # Update selection label
        if selection_label:
            try:
                if has_sel:
                    sel_dur = state["selection_end"] - state["selection_start"]
                    selection_label.set_text(
                        f"Selection: {state['selection_start']:.1f}s – "
                        f"{state['selection_end']:.1f}s ({sel_dur:.1f}s)"
                    )
                else:
                    selection_label.set_text("No selection")
            except RuntimeError:
                pass

    def on_selection_received(e) -> None:
        """Handle a selection event emitted from the JS canvas."""
        payload = e.args if hasattr(e, "args") else {}
        try:
            start = float(payload.get("start", 0.0))
            end = float(payload.get("end", 0.0))
        except (TypeError, ValueError):
            return

        state["selection_start"] = start
        state["selection_end"] = end
        state["has_selection"] = end > start

        # Update the selection readout label if it exists
        if selection_label is not None:
            try:
                if end > start:
                    selection_label.set_text(
                        f"Selection: {start:.2f}s \u2013 {end:.2f}s ({end - start:.2f}s)"
                    )
                else:
                    selection_label.set_text("No selection")
            except RuntimeError:
                pass

        # Enable or disable the operation buttons
        has_selection = end > start
        for btn in (trim_btn, delete_btn):
            if btn is None:
                continue
            try:
                if has_selection:
                    btn.enable()
                else:
                    btn.disable()
            except RuntimeError:
                pass

    def do_play() -> None:
        """Start playback of the working file."""
        print("[AudioStudio] Play button clicked")
        if not state["working_path"]:
            safe_notify("No file loaded", type="warning")
            return
        ui.run_javascript("""
            (function() {
                const a = document.getElementById('studio_audio');
                if (!a) { console.warn('AudioStudio: no #studio_audio element found'); return; }
                console.log('AudioStudio: attempting play on', a.src);
                a.play().catch(function(err) { console.error('AudioStudio: play() rejected:', err); });
            })();
        """)

    def do_stop() -> None:
        """Stop playback and return to the start."""
        ui.run_javascript("""
            (function() {
                const a = document.getElementById('studio_audio');
                if (!a) return;
                a.pause();
                a.currentTime = 0;
                // Trigger a redraw of the waveform so the playhead resets
                if (typeof window.drawStudioWaveform === 'function') {
                    window.drawStudioWaveform();
                }
            })();
        """)

    def set_audio_source(path: Path):
        url = _audio_url(path) if path.is_absolute() else f"/{path.as_posix()}"
        # Append a cache-buster so the browser doesn't serve stale audio after an edit
        url = f"{url}?v={uuid.uuid4().hex[:8]}"
        print(f"[AudioStudio] set_audio_source: {path} -> URL {url}")
        if audio_player is not None:
            audio_player.set_source(url)
            audio_player.update()

    def push_peaks_to_js():
        """Send peaks data to JavaScript for waveform rendering."""
        try:
            peaks_json = json.dumps(state["peaks"])
            duration = state.get("duration", 0.0)
            ui.run_javascript(f"window.setStudioPeaks && window.setStudioPeaks({peaks_json}, {duration})")
        except Exception as e:
            print(f"Failed to push peaks to JS: {e}")

    def _load_source(filepath: Path, display_name: str) -> None:
        """Load an audio file into the studio: metadata, working copy, peaks."""
        meta = get_metadata(filepath)

        from bookforge.audio.editor import new_session_dir
        session_dir = new_session_dir()
        state["session_dir"] = session_dir

        working = new_working_copy(filepath, session_dir=session_dir)

        if not working.exists():
            safe_notify(f"Working file was not created: {working}", type="negative")
            return

        try:
            filepath.unlink(missing_ok=True)
        except Exception as e:
            logger.warning("Temp cleanup failed for %s: %s", filepath, e)

        peaks = extract_peaks(working)

        state["source_path"] = filepath.resolve()
        state["source_url"] = _audio_url(filepath.resolve())
        state["working_path"] = working
        state["working_url"] = _audio_url(working)
        state["duration"] = meta["duration"]
        state["peaks"] = peaks
        state["selection_start"] = 0.0
        state["selection_end"] = 0.0
        state["has_selection"] = False
        state["undo_stack"] = []
        state["redo_stack"] = []
        state["session_dir"] = str(session_dir)

        if metadata_label:
            metadata_label.set_text(
                f"{display_name} · {meta['duration']:.2f}s · "
                f"{meta['sample_rate']} Hz · {meta['channels']} ch · "
                f"{meta['size_mb']:.1f} MB"
            )
        if clear_btn:
            try:
                clear_btn.visible = True
            except RuntimeError:
                pass

        set_audio_source(working)
        push_peaks_to_js()
        update_ui_state()

        safe_notify(f"Loaded: {display_name}", type="positive")

    async def handle_upload(e) -> None:
        """Receive upload, save to temp, then hand off to the shared loader."""
        try:
            suffix = Path(e.file.name).suffix.lower()
            temp_name = f"upload_{uuid.uuid4().hex[:8]}{suffix}"
            temp_path = TEMP_STUDIO_DIR / temp_name
            TEMP_STUDIO_DIR.mkdir(parents=True, exist_ok=True)
            content = await e.file.read()
            with open(temp_path, "wb") as f:
                f.write(content)

            _load_source(temp_path, Path(e.file.name).name)
        except Exception as ex:
            safe_notify(f"Upload failed: {ex}", type="negative")

    def handle_recorded(path: str) -> None:
        """Load a microphone recording into the studio."""
        filepath = Path(path)
        if not filepath.exists():
            safe_notify("Recorded file was not saved.", type="negative")
            return
        try:
            _load_source(filepath, "Microphone Recording")
        except Exception as ex:
            safe_notify(f"Recording load failed: {ex}", type="negative")

    def do_trim() -> None:
        """Trim working file to current selection."""
        print(f"[AudioStudio.view] do_trim: working={state.get('working_path')}")
        print(f"[AudioStudio.view]   exists: {Path(state['working_path']).exists() if state.get('working_path') else 'no path'}")

        if not state["has_selection"] or not state["working_path"]:
            safe_notify("No selection to trim", type="warning")
            return

        start = max(0.0, float(state.get("selection_start", 0.0)))
        end = min(float(state.get("duration", 0.0)), float(state.get("selection_end", 0.0)))
        if end - start < 0.05:
            safe_notify("Selection is too small to operate on.", type="warning")
            return

        # Snapshot for undo
        session_dir = Path(state["session_dir"]) if state["session_dir"] else None
        if not session_dir or not session_dir.exists():
            from bookforge.audio.editor import _ensure_session_dir
            session_dir = _ensure_session_dir()
            state["session_dir"] = str(session_dir)

        print(f"[AudioStudio.view] do_trim about to snapshot {state.get('working_path')}")
        snap = snapshot(state["working_path"], session_dir)
        print(f"[AudioStudio.view] do_trim snapshot returned: {snap}")
        state["undo_stack"].append(str(snap))
        state["redo_stack"].clear()

        # Perform trim
        try:
            trim(state["working_path"], start, end)
        except Exception as ex:
            safe_notify(f"Trim failed: {ex}", type="negative")
            # Restore snapshot
            if state["undo_stack"]:
                last = Path(state["undo_stack"].pop())
                if last.exists():
                    last.replace(state["working_path"])
            return

        # Re-extract peaks
        state["peaks"] = extract_peaks(state["working_path"])
        state["duration"] = get_duration(state["working_path"])
        state["selection_start"] = 0.0
        state["selection_end"] = 0.0
        state["has_selection"] = False

        # Clear selection state and disable buttons
        try:
            if selection_label is not None:
                selection_label.set_text("No selection")
            if trim_btn is not None:
                trim_btn.disable()
            if delete_btn is not None:
                delete_btn.disable()
        except RuntimeError:
            pass

        set_audio_source(state["working_path"])
        push_peaks_to_js()
        update_ui_state()
        safe_notify("Trimmed", type="positive")
        print(f"[AudioStudio.view] do_trim complete: working={state.get('working_path')}")
        print(f"[AudioStudio.view]   exists: {Path(state['working_path']).exists() if state.get('working_path') else 'no path'}")

    def do_delete() -> None:
        """Delete the current selection."""
        print(f"[AudioStudio.view] do_delete: working={state.get('working_path')}")
        print(f"[AudioStudio.view]   exists: {Path(state['working_path']).exists() if state.get('working_path') else 'no path'}")

        if not state["has_selection"] or not state["working_path"]:
            safe_notify("No selection to delete", type="warning")
            return

        start = max(0.0, float(state.get("selection_start", 0.0)))
        end = min(float(state.get("duration", 0.0)), float(state.get("selection_end", 0.0)))
        if end - start < 0.05:
            safe_notify("Selection is too small to operate on.", type="warning")
            return

        # Snapshot for undo
        session_dir = Path(state["session_dir"]) if state["session_dir"] else None
        if not session_dir or not session_dir.exists():
            from bookforge.audio.editor import _ensure_session_dir
            session_dir = _ensure_session_dir()
            state["session_dir"] = str(session_dir)

        print(f"[AudioStudio.view] do_delete about to snapshot {state.get('working_path')}")
        snap = snapshot(state["working_path"], session_dir)
        print(f"[AudioStudio.view] do_delete snapshot returned: {snap}")
        state["undo_stack"].append(str(snap))
        state["redo_stack"].clear()

        # Perform delete
        try:
            delete_range(state["working_path"], start, end)
        except Exception as ex:
            safe_notify(f"Delete failed: {ex}", type="negative")
            if state["undo_stack"]:
                last = Path(state["undo_stack"].pop())
                if last.exists():
                    last.replace(state["working_path"])
            return

        # Re-extract peaks
        state["peaks"] = extract_peaks(state["working_path"])
        state["duration"] = get_duration(state["working_path"])
        state["selection_start"] = 0.0
        state["selection_end"] = 0.0
        state["has_selection"] = False

        # Clear selection state and disable buttons
        try:
            if selection_label is not None:
                selection_label.set_text("No selection")
            if trim_btn is not None:
                trim_btn.disable()
            if delete_btn is not None:
                delete_btn.disable()
        except RuntimeError:
            pass

        set_audio_source(state["working_path"])
        push_peaks_to_js()
        update_ui_state()
        safe_notify("Deleted", type="positive")
        print(f"[AudioStudio.view] do_delete complete: working={state.get('working_path')}")
        print(f"[AudioStudio.view]   exists: {Path(state['working_path']).exists() if state.get('working_path') else 'no path'}")

    def do_polish_op(op_name: str, op_func):
        """Generic wrapper for polish operations to handle snapshots and state."""
        if not state["working_path"]:
            safe_notify("No file loaded", type="warning")
            return

        session_dir = Path(state["session_dir"])
        snap = snapshot(state["working_path"], session_dir)
        state["undo_stack"].append(str(snap))
        state["redo_stack"].clear()

        try:
            op_func(state["working_path"])
        except Exception as e:
            safe_notify(f"{op_name} failed: {e}", type="negative")
            # Restore snapshot
            if state["undo_stack"]:
                last = Path(state["undo_stack"].pop())
                if last.exists(): last.replace(state["working_path"])
            return

        # Refresh UI
        state["peaks"] = extract_peaks(state["working_path"])
        state["duration"] = get_duration(state["working_path"])
        set_audio_source(state["working_path"])
        push_peaks_to_js()
        update_ui_state()
        safe_notify(f"{op_name} applied", type="positive")

    def do_normalize(): do_polish_op("Normalize", normalize_loudness)
    def do_trim_silence(): do_polish_op("Trim Silence", trim_silence)
    def do_fade(direction: str): do_polish_op("Fade", lambda p: apply_fade(p, direction, 1.0))

    def do_undo() -> None:
        """Restore previous snapshot."""
        if not state["undo_stack"] or not state["working_path"]:
            safe_notify("Nothing to undo", type="warning")
            return

        # Push current to redo stack
        session_dir = Path(state["session_dir"]) if state["session_dir"] else None
        if not session_dir or not session_dir.exists():
            from bookforge.audio.editor import _ensure_session_dir
            session_dir = _ensure_session_dir()
            state["session_dir"] = str(session_dir)

        snap = snapshot(state["working_path"], session_dir)
        state["redo_stack"].append(str(snap))

        # Restore from undo stack
        last_snap = Path(state["undo_stack"].pop())
        if last_snap.exists():
            last_snap.replace(state["working_path"])

        state["peaks"] = extract_peaks(state["working_path"])
        state["duration"] = get_duration(state["working_path"])
        state["selection_start"] = 0.0
        state["selection_end"] = 0.0
        state["has_selection"] = False

        set_audio_source(state["working_path"])
        push_peaks_to_js()
        update_ui_state()
        safe_notify("Undone", type="positive")

    def do_redo() -> None:
        """Reapply the last undone change."""
        if not state["redo_stack"] or not state["working_path"]:
            safe_notify("Nothing to redo", type="warning")
            return

        # Push current to undo stack
        session_dir = Path(state["session_dir"]) if state["session_dir"] else None
        if not session_dir or not session_dir.exists():
            from bookforge.audio.editor import _ensure_session_dir
            session_dir = _ensure_session_dir()
            state["session_dir"] = str(session_dir)

        snap = snapshot(state["working_path"], session_dir)
        state["undo_stack"].append(str(snap))

        # Restore from redo stack
        last_snap = Path(state["redo_stack"].pop())
        if last_snap.exists():
            last_snap.replace(state["working_path"])

        state["peaks"] = extract_peaks(state["working_path"])
        state["duration"] = get_duration(state["working_path"])
        state["selection_start"] = 0.0
        state["selection_end"] = 0.0
        state["has_selection"] = False

        set_audio_source(state["working_path"])
        push_peaks_to_js()
        update_ui_state()
        safe_notify("Redone", type="positive")

    def do_export() -> None:
        if not state["working_path"]: return

        fmt = export_format.value
        filename = export_filename.value or "exported_audio"
        if not filename.endswith(f".{fmt}"):
            # Strip old extension if present
            filename = filename.rsplit('.', 1)[0] + f".{fmt}"

        AUDIO_EDITS_DIR.mkdir(parents=True, exist_ok=True)
        target = AUDIO_EDITS_DIR / filename

        if fmt == "wav":
            import shutil
            shutil.copy2(state["working_path"], target)
        else:
            cmd = ["ffmpeg", "-y", "-i", str(state["working_path"]), str(target)]
            try:
                subprocess.run(cmd, check=True, capture_output=True)
            except Exception as ex:
                safe_notify(f"Export failed: {ex}", type="negative")
                return

        safe_notify(f"Exported to {target.name}", type="positive")

    async def do_save_to_voicebox() -> None:
        """Save the current working file as a new voice in the Voice Box."""
        if not state["working_path"]:
            return

        from bookforge.ui import voice_library as lib

        name_input = ui.input("Voice Name", value="New Studio Voice").classes("w-full")

        with ui.dialog() as dialog, ui.card():
            ui.label("Save as Reference Voice").classes("text-h6")
            ui.label("This will create a new voice in the Voice Box using the current audio file as the reference sample.").classes("text-caption")
            name_input
            with ui.row().classes("justify-end w-full q-mt-md"):
                ui.button("Cancel", on_click=dialog.close).props("flat")

                async def confirm():
                    name = name_input.value.strip() or "Studio Voice"
                    try:
                        # Create DB entry
                        voice_id = lib.add_voice({
                            "name": name,
                            "description": "Imported from Audio Studio",
                        })
                        # Copy audio to permanent reference path
                        dest = lib.persist_reference(voice_id, state["working_path"])
                        lib.update_voice(voice_id, {"reference_wav_path": str(dest)})

                        safe_notify(f"Saved '{name}' to Voice Box", type="positive")
                        dialog.close()
                    except Exception as ex:
                        safe_notify(f"Save failed: {ex}", type="negative")

                ui.button("Save", on_click=confirm).props("color=positive")

        dialog.open()

    def do_clear() -> None:
        """Clear the loaded file and reset state."""
        # Clean up temp files
        for key in ("source_path", "working_path"):
            p = Path(state[key]) if state[key] else None
            if p and p.exists():
                try:
                    p.unlink()
                except Exception as e:
                    logger.warning("Audio Studio cleanup failed: %s", e)

        # Clean up session dir
        if state["session_dir"] and Path(state["session_dir"]).exists():
            try:
                import shutil
                shutil.rmtree(state["session_dir"])
            except Exception as e:
                logger.warning("Audio Studio cleanup failed: %s", e)

        # Reset state
        state["source_path"] = None
        state["working_path"] = None
        state["duration"] = 0.0
        state["peaks"] = []
        state["selection_start"] = 0.0
        state["selection_end"] = 0.0
        state["has_selection"] = False
        state["undo_stack"] = []
        state["redo_stack"] = []
        state["session_dir"] = None

        # Reset UI
        if metadata_label:
            metadata_label.set_text("No file loaded")
        if clear_btn:
            try:
                clear_btn.visible = False
            except RuntimeError:
                pass
        if audio_player:
            try:
                audio_player.set_source("")
            except RuntimeError:
                pass
        ui.run_javascript("window.setStudioPeaks && window.setStudioPeaks([], 0)")

        update_ui_state()
        safe_notify("Cleared", type="info")

    # Register event handler after all nested functions are defined
    ui.on("studio_selection", on_selection_received)

    # ---- UI ----
    with container:
        ui.label("🎚 Audio Studio").classes("text-h5 q-mb-sm")
        ui.markdown("Edit reference audio, polish output, and combine clips.").classes("q-mb-md")

        # ---- Source card ----
        with ui.card().classes("w-full q-mb-md"):
            ui.label("Source").classes("text-h6")
            ui.upload(
                label="Load an audio file",
                on_upload=handle_upload,
                auto_upload=True,
            ).classes("w-full")

            record_audio_ui(handle_recorded)

            metadata_label = ui.label("No file loaded").classes("text-caption text-grey")

            clear_btn = ui.button("Clear", on_click=do_clear).props("flat color=negative")
            clear_btn.visible = False

        # ---- Waveform card ----
        with ui.card().classes("w-full q-mb-md"):
            ui.label("Waveform").classes("text-h6")

            # Canvas + audio player
            with ui.row().classes("w-full items-center"):
                ui.html("""
                <div style="position:relative; width:100%; max-width:1200px; margin:0 auto;">
                    <canvas id="studioWaveform" width="1200" height="180"
                            style="width:100%; height:180px; border-radius:8px; display:block;"></canvas>
                </div>
                """)

            # Hidden audio player for playback (kept in DOM for play())
            audio_player = ui.audio("").props('id="studio_audio"').classes("hidden")

            # Playback controls
            with ui.row().classes("items-center gap-2 q-mt-md"):
                play_btn = ui.button(
                    "Play", on_click=do_play
                ).props("icon=play_arrow")
                ui.button(
                    "Stop", on_click=do_stop
                ).props("icon=stop")
                ui.label("0:00 / 0:00").props('id="studio_time_display"').classes("text-caption font-mono")

            # Selection readout
            selection_label = ui.label("No selection").classes("text-caption q-mt-sm")

        # ---- Operations card ----
        with ui.card().classes("w-full q-mb-md"):
            ui.label("Operations").classes("text-h6")
            with ui.row().classes("q-my-sm"):
                trim_btn = ui.button("Trim to selection", on_click=do_trim).props("color=primary")
                trim_btn.disable()
                delete_btn = ui.button("Delete selection", on_click=do_delete).props("color=negative")
                delete_btn.disable()
            with ui.row().classes("q-my-sm"):
                undo_btn = ui.button("Undo", on_click=do_undo).props("flat color=primary")
                redo_btn = ui.button("Redo", on_click=do_redo).props("flat color=primary")
            with ui.row().classes("q-my-sm gap-2"):
                ui.button("Normalize Volume", icon="volume_up", on_click=do_normalize).props("flat color=secondary size=sm")
                ui.button("Trim Silence", icon="content_cut", on_click=do_trim_silence).props("flat color=secondary size=sm")
                ui.button("Fade In", icon="input", on_click=lambda: do_fade("in")).props("flat color=secondary size=sm")
                ui.button("Fade Out", icon="output", on_click=lambda: do_fade("out")).props("flat color=secondary size=sm")
            with ui.row().classes("q-my-sm items-center gap-2"):
                ui.label("Pitch (Semitones)").classes("text-caption")
                pitch_slider = ui.slider(min=-12, max=12, step=1, value=0).props("label-always").classes("w-40")

                def apply_pitch():
                    value = float(pitch_slider.value)
                    do_polish_op("Pitch", lambda p: shift_pitch(p, value))
                    pitch_slider.value = 0

                ui.button(
                    "Apply Pitch", icon="trending_up", on_click=apply_pitch
                ).props("flat color=secondary size=sm")

        # ---- Export card ----
        with ui.card().classes("w-full q-mb-md"):
            ui.label("Export").classes("text-h6")
            export_format = ui.select(
                options=["wav", "mp3", "flac"],
                value="wav",
                label="Format",
            ).classes("w-full q-mb-sm")
            export_filename = ui.input(label="Filename", value="").classes("w-full q-mb-sm")
            export_btn = ui.button("Export", on_click=do_export).props("color=positive")
            ui.button("Save to Voice Box", on_click=do_save_to_voicebox).props("color=primary")

        # Initial UI state
        update_ui_state()

    return container