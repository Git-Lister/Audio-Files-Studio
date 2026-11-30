"""Reusable in-browser microphone recorder.

Records audio with the browser's ``MediaRecorder`` API, POSTs the blob to
``/api/record`` (which converts it to a 24 kHz mono WAV), then shows an audio
preview with Confirm/Discard controls. Only on Confirm is the saved WAV path
handed to the calling view via ``on_saved``.

Each call to :func:`record_audio_ui` renders its own controls and registers a
*unique* event name, so recording in one view never triggers the handlers of a
different (stale) view.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Callable

from nicegui import ui

_RECORDER_SCRIPT = """
<script>
(function () {
    if (window.__bookforgeRecorder) return;
    var rec = {
        stream: null,
        mediaRecorder: null,
        chunks: [],
        statusElId: null,
        eventName: 'recording_saved',
    };
    window.__bookforgeRecorder = rec;

    function setStatus(text) {
        var el = rec.statusElId ? document.getElementById(rec.statusElId) : null;
        if (el) el.textContent = text;
    }

    window.startRecord = async function (statusElId, eventName) {
        if (rec.mediaRecorder && rec.mediaRecorder.state === 'recording') return;
        rec.statusElId = statusElId;
        if (eventName) rec.eventName = eventName;
        try {
            rec.stream = await navigator.mediaDevices.getUserMedia({ audio: true });
            var mimeType = '';
            if (MediaRecorder.isTypeSupported('audio/webm;codecs=opus')) {
                mimeType = 'audio/webm;codecs=opus';
            }
            rec.mediaRecorder = mimeType
                ? new MediaRecorder(rec.stream, { mimeType: mimeType })
                : new MediaRecorder(rec.stream);
            rec.chunks = [];
            rec.mediaRecorder.ondataavailable = function (e) {
                if (e.data && e.data.size > 0) rec.chunks.push(e.data);
            };
            rec.mediaRecorder.onstop = async function () {
                setStatus('Processing...');
                var blob = new Blob(rec.chunks, {
                    type: rec.mediaRecorder.mimeType || 'audio/webm',
                });
                if (rec.stream) {
                    rec.stream.getTracks().forEach(function (t) { t.stop(); });
                    rec.stream = null;
                }
                try {
                    var resp = await fetch('/api/record', { method: 'POST', body: blob });
                    var data = await resp.json();
                    if (!resp.ok) throw new Error(data.detail || 'Upload failed');
                    if (window.emitEvent) emitEvent(rec.eventName, { path: data.path });
                    setStatus('Recorded successfully');
                } catch (err) {
                    console.error('BookForge recorder upload failed:', err);
                    setStatus('Error');
                }
            };
            rec.mediaRecorder.start();
            setStatus('Recording...');
        } catch (err) {
            console.error('BookForge microphone access failed:', err);
            setStatus('Mic blocked');
        }
    };

    window.stopRecord = function () {
        if (rec.mediaRecorder && rec.mediaRecorder.state !== 'inactive') {
            rec.mediaRecorder.stop();
        }
    };
})();
</script>
"""

# Inject the recorder script once, into the body of every page.
ui.add_body_html(_RECORDER_SCRIPT, shared=True)


def _to_audio_url(path: str) -> str:
    """Map a ``temp/...`` path to its ``/temp/...`` static URL."""
    p = Path(path)
    try:
        rel = p.resolve().relative_to(Path("temp").resolve())
    except ValueError:
        rel = p
    return "/temp/" + rel.as_posix()


def record_audio_ui(on_saved: Callable[[str], None]) -> None:
    """Render Record/Stop controls plus a preview player with Confirm/Discard.

    ``on_saved`` receives the WAV path returned by ``/api/record`` (e.g.
    ``temp/rec_xxxxxxxx.wav``) only when the user confirms the take.
    """
    event_name = f"recording_saved_{uuid.uuid4().hex[:8]}"
    status_id = f"rec_status_{uuid.uuid4().hex[:8]}"

    pending_path: dict[str, str | None] = {"path": None}

    def _handler(e) -> None:
        args = e.args if isinstance(e.args, dict) else {}
        path = args.get("path")
        if not path:
            return
        pending_path["path"] = path
        preview.set_source(_to_audio_url(path))
        preview.visible = True
        confirm_btn.visible = True
        discard_btn.visible = True
        _set_status("Recorded successfully", done=True)

    def _set_status(text: str, done: bool = False) -> None:
        status_label.set_text(text)
        if done:
            status_label.classes(remove="text-grey", add="text-positive")
        else:
            status_label.classes(remove="text-positive", add="text-grey")

    def _reset_controls() -> None:
        pending_path["path"] = None
        preview.visible = False
        confirm_btn.visible = False
        discard_btn.visible = False
        _set_status("Ready")

    def _confirm() -> None:
        path = pending_path["path"]
        if path:
            on_saved(path)
        _reset_controls()

    def _discard() -> None:
        path = pending_path["path"]
        if path:
            Path(path).unlink(missing_ok=True)
        _reset_controls()

    ui.on(event_name, _handler)

    with ui.column().classes("gap-2 w-full"):
        with ui.row().classes("items-center gap-2"):
            ui.button(
                "Record", icon="mic",
                on_click=lambda: ui.run_javascript(
                    f"window.startRecord && window.startRecord('{status_id}', '{event_name}')"
                ),
            ).props("color=primary")
            ui.button(
                "Stop", icon="stop",
                on_click=lambda: ui.run_javascript(
                    "window.stopRecord && window.stopRecord()"
                ),
            ).props("color=negative")
            status_label = ui.label("Ready").props(f'id="{status_id}"').classes("text-caption text-grey")

        preview = ui.audio("").classes("w-full q-mt-sm")
        preview.visible = False
        with ui.row().classes("gap-2"):
            confirm_btn = ui.button("Confirm", icon="check", on_click=_confirm).props("color=positive")
            discard_btn = ui.button("Discard", icon="delete", on_click=_discard).props("color=negative")
            confirm_btn.visible = False
            discard_btn.visible = False
