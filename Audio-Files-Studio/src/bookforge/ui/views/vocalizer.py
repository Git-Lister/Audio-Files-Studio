# src/bookforge/ui/views/vocalizer.py
"""Vocalizer – voice editor with sliders, preview, waveform, and radar chart."""

from __future__ import annotations

import asyncio
import json
import struct
import uuid
import logging
import wave
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from nicegui import app, ui

from bookforge.audio.concat import concat_wavs
from bookforge.ui import voice_library as lib
from bookforge.ui.components import safe_notify
from bookforge.ui.recorder import record_audio_ui
from bookforge.voice_profile import VoiceProfile

# ---- Inject radar JavaScript globally (shared=True) ----
ui.add_body_html(
    """
<script>
console.log("Radar script loaded");
// ---- Radar chart JavaScript ----
(function() {
    const NUM_AXES = 5;
    const AXIS_LABELS = ["Expressiveness", "Speed", "Stability", "Warmth", "Pacing"];
    const COLOUR_GRID = (window.matchMedia('(prefers-color-scheme: dark)').matches) ? '#666' : '#ccc';
    const COLOUR_TEXT = (window.matchMedia('(prefers-color-scheme: dark)').matches) ? '#eee' : '#333';
    const COLOUR_POLYGON = 'rgba(201, 169, 89, 0.3)';
    const COLOUR_STROKE = '#c9a959';
    const COLOUR_VERTEX = '#c9a959';
    const RADIUS = 160;
    const CENTER_X = 300;
    const CENTER_Y = 200;
    const VERTEX_RADIUS = 6;

    let currentValues = [0.5, 0.5, 0.5, 0.5, 0.5];
    let isDragging = false;
    let dragAxisIndex = -1;
    let canvas, ctx;

    // ---- Expose drawRadarChart globally ----
    window.drawRadarChart = function(values) {
        console.log("drawRadarChart called with:", JSON.stringify(values));
        if (!canvas) {
            canvas = document.getElementById('radarChart');
            if (!canvas) {
                setTimeout(() => window.drawRadarChart(values), 100);
                return;
            }
            ctx = canvas.getContext('2d');
            canvas.addEventListener('mousedown', handleMouseDown);
            canvas.addEventListener('mousemove', handleMouseMove);
            canvas.addEventListener('mouseup', handleMouseUp);
            canvas.addEventListener('mouseleave', handleMouseUp);
        }
        currentValues = values.map(v => Math.max(0, Math.min(1, v)));
        console.log("currentValues after update:", JSON.stringify(currentValues));
        draw();
    };

    function draw() {
        if (!ctx || !canvas) return;
        ctx.clearRect(0, 0, canvas.width, canvas.height);
        // concentric rings
        for (let i = 1; i <= 5; i++) {
            const r = (i / 5) * RADIUS;
            ctx.beginPath();
            ctx.arc(CENTER_X, CENTER_Y, r, 0, 2 * Math.PI);
            ctx.strokeStyle = COLOUR_GRID;
            ctx.lineWidth = 0.5;
            ctx.stroke();
        }
        // axes
        for (let i = 0; i < NUM_AXES; i++) {
            const angle = (i / NUM_AXES) * 2 * Math.PI - Math.PI / 2;
            const x = CENTER_X + RADIUS * Math.cos(angle);
            const y = CENTER_Y + RADIUS * Math.sin(angle);
            ctx.beginPath();
            ctx.moveTo(CENTER_X, CENTER_Y);
            ctx.lineTo(x, y);
            ctx.strokeStyle = COLOUR_GRID;
            ctx.lineWidth = 1;
            ctx.stroke();
            const labelX = CENTER_X + (RADIUS + 20) * Math.cos(angle);
            const labelY = CENTER_Y + (RADIUS + 20) * Math.sin(angle);
            ctx.fillStyle = COLOUR_TEXT;
            ctx.font = '12px sans-serif';
            ctx.textAlign = 'center';
            ctx.textBaseline = 'middle';
            ctx.fillText(AXIS_LABELS[i], labelX, labelY);
        }
        // polygon
        const points = [];
        for (let i = 0; i < NUM_AXES; i++) {
            const angle = (i / NUM_AXES) * 2 * Math.PI - Math.PI / 2;
            const r = currentValues[i] * RADIUS;
            points.push({
                x: CENTER_X + r * Math.cos(angle),
                y: CENTER_Y + r * Math.sin(angle)
            });
        }
        ctx.beginPath();
        ctx.moveTo(points[0].x, points[0].y);
        for (let i = 1; i < points.length; i++) {
            ctx.lineTo(points[i].x, points[i].y);
        }
        ctx.closePath();
        ctx.fillStyle = COLOUR_POLYGON;
        ctx.fill();
        ctx.strokeStyle = COLOUR_STROKE;
        ctx.lineWidth = 2;
        ctx.stroke();
        // vertices
        for (let i = 0; i < points.length; i++) {
            ctx.beginPath();
            ctx.arc(points[i].x, points[i].y, VERTEX_RADIUS, 0, 2 * Math.PI);
            ctx.fillStyle = COLOUR_VERTEX;
            ctx.fill();
            ctx.strokeStyle = '#fff';
            ctx.lineWidth = 1;
            ctx.stroke();
        }
    }

    // ---- Mouse interaction ----
    function getMousePos(e) {
        const rect = canvas.getBoundingClientRect();
        const scaleX = canvas.width / rect.width;
        const scaleY = canvas.height / rect.height;
        return {
            x: (e.clientX - rect.left) * scaleX,
            y: (e.clientY - rect.top) * scaleY,
        };
    }

    function getClosestVertex(mx, my) {
        let minDist = 20;
        let idx = -1;
        for (let i = 0; i < NUM_AXES; i++) {
            const angle = (i / NUM_AXES) * 2 * Math.PI - Math.PI / 2;
            const r = currentValues[i] * RADIUS;
            const vx = CENTER_X + r * Math.cos(angle);
            const vy = CENTER_Y + r * Math.sin(angle);
            const dist = Math.hypot(mx - vx, my - vy);
            if (dist < minDist) {
                minDist = dist;
                idx = i;
            }
        }
        return idx;
    }

    function handleMouseDown(e) {
        const pos = getMousePos(e);
        const idx = getClosestVertex(pos.x, pos.y);
        if (idx !== -1) {
            isDragging = true;
            dragAxisIndex = idx;
            e.preventDefault();
        }
    }

    function handleMouseMove(e) {
        if (!isDragging || dragAxisIndex === -1) return;
        const pos = getMousePos(e);
        const dx = pos.x - CENTER_X;
        const dy = pos.y - CENTER_Y;
        const angle = Math.atan2(dy, dx);
        const expectedAngle = (dragAxisIndex / NUM_AXES) * 2 * Math.PI - Math.PI / 2;
        const projection = Math.cos(angle - expectedAngle);
        const distance = Math.hypot(dx, dy);
        let val = (distance * projection) / RADIUS;
        val = Math.max(0, Math.min(1, val));
        currentValues[dragAxisIndex] = val;
        draw();
        sendDragData(dragAxisIndex, val);
    }

    function handleMouseUp(e) {
        if (isDragging) {
            isDragging = false;
            dragAxisIndex = -1;
        }
    }

    function sendDragData(axisIndex, value) {
        if (typeof emitEvent === 'function') {
            emitEvent('radar_drag', {axis: axisIndex, value: value});
        } else {
            console.warn('Radar: emitEvent not available');
        }
    }

    // ---- Auto‑draw when canvas appears ----
    function checkCanvas() {
        const el = document.getElementById('radarChart');
        if (el) {
            window.drawRadarChart(currentValues);
        } else {
            setTimeout(checkCanvas, 200);
        }
    }
    if (document.readyState === 'complete' || document.readyState === 'interactive') {
        checkCanvas();
    } else {
        document.addEventListener('DOMContentLoaded', checkCanvas);
    }
})();
</script>
""",
    shared=True,
)

# ---- Debug flag ----
RADAR_DEBUG = False

# ---- Default preview texts ----
DEFAULT_PREVIEW = "This is a sample of my voice. It is clear, natural, and ready for narration."
POETIC_PREVIEW = "In th' olde dayes of the King Arthour, Of which that Britons speken greet honour, All was this land fulfild of fayerye."
SCIENTIFIC_PREVIEW = "The quantum entanglement of the phonon field underlies the emergent properties of the vocal tract's resonance, which we model as a coupled oscillator system."

# Text used when baking a permanent preview on save -- neutral audiobook prose
BAKED_PREVIEW_TEXT = (
    "The morning was still and quiet, and the last of the evening's rain glistened "
    "on the rooftops. She paused at the window, listening for a moment, before "
    "turning back into the room. There was much to be done, and little time in "
    "which to do it."
)

# ---- Radar axes ----
RADAR_AXES = [
    ("Expressiveness", "temperature", 0.1, 1.0),
    ("Speed", "length_penalty", 0.5, 2.0),
    ("Stability", "repetition_penalty", 1.0, 10.0),
    ("Warmth", "pitch", -5.0, 5.0),
    ("Pacing", "rate", 0.5, 2.0),
]

# Named starting points for non-technical users.
# Each preset sets the 5 character sliders.
SLIDER_PRESETS = {
    "match": {
        "label": "Match Original",
        "tooltip": "Closest to the uploaded reference. Calm, steady, faithful.",
        "values": {
            "temperature": 0.3,
            "length_penalty": 1.0,
            "repetition_penalty": 5.0,
            "pitch": 0.0,
            "rate": 1.0,
        },
    },
    "calm": {
        "label": "Calm Narration",
        "tooltip": "Slightly slower, more measured. Good for long-form narration.",
        "values": {
            "temperature": 0.5,
            "length_penalty": 1.2,
            "repetition_penalty": 6.0,
            "pitch": 0.0,
            "rate": 0.9,
        },
    },
    "dramatic": {
        "label": "Dramatic Reading",
        "tooltip": "More expressive, more varied. Good for fiction, poetry, character work.",
        "values": {
            "temperature": 0.85,
            "length_penalty": 0.8,
            "repetition_penalty": 4.0,
            "pitch": 0.0,
            "rate": 1.1,
        },
    },
}


def param_to_radar(param_name: str, value: float) -> float:
    for label, name, min_val, max_val in RADAR_AXES:
        if name == param_name:
            return (value - min_val) / (max_val - min_val)
    return 0.5


def radar_to_param(axis_index: int, value_0_1: float) -> float:
    _, _, min_val, max_val = RADAR_AXES[axis_index]
    return min_val + value_0_1 * (max_val - min_val)


def get_radar_values(temp, length_penalty, repetition_penalty, pitch, rate) -> list:
    return [
        param_to_radar("temperature", temp),
        param_to_radar("length_penalty", length_penalty),
        param_to_radar("repetition_penalty", repetition_penalty),
        param_to_radar("pitch", pitch),
        param_to_radar("rate", rate),
    ]


# Module-level registry for the currently active Vocalizer's sliders.
# Populated by view() on each render, so the drag-event handler can reach them.
_current_radar_sliders: dict | None = None


def _handle_radar_drag_event(e):
    """Handle a drag event from the radar chart's JavaScript."""
    global _current_radar_sliders
    if _current_radar_sliders is None:
        return
    try:
        payload = e.args if hasattr(e, "args") else {}
        axis_idx = int(payload.get("axis"))
        new_val_0_1 = float(payload.get("value"))
        new_val_0_1 = max(0.0, min(1.0, new_val_0_1))
        new_param = radar_to_param(axis_idx, new_val_0_1)
        param_name = RADAR_AXES[axis_idx][1]
        target = _current_radar_sliders.get(param_name)
        if target is not None:
            try:
                target.value = new_param
            except RuntimeError:
                # Slider has been deleted; ignore.
                pass
    except Exception as ex:
        try:
            safe_notify(f"Radar drag error: {ex}", type="warning")
        except RuntimeError:
            pass


def view(switch_to_gallery_callback=None):
    container = ui.column().classes("w-full")
    container.switch_to_gallery = switch_to_gallery_callback  # type: ignore

    # Register the radar drag event handler for this view session.
    ui.on("radar_drag", _handle_radar_drag_event)

    # ---- State ----
    state = {"engine": "xtts"}
    voice_id = None
    uploaded_ref_path: Optional[Path] = None
    uploaded_refs: list[Path] = []
    combine_ref_btn: ui.button | None = None
    clear_refs_btn: ui.button | None = None

    # ---- UI controls (initialised later) ----
    name_input = None
    desc_input = None
    tags_input = None
    preview_textarea = None

    temp_slider = None
    length_slider = None
    repeat_slider = None
    pitch_slider = None
    rate_slider = None

    top_p_slider = None
    top_k_slider = None

    normalize_check = None
    ref_status = None
    generate_btn = None
    preview_spinner = None
    audio_player = None
    engine_select = None
    engine_status = None

    # ---- Helper functions ----
    def set_preview_text(text):
        if preview_textarea is not None:
            preview_textarea.value = text

    def set_sliders_from_voice(voice):
        profile = VoiceProfile.from_dict(voice)

        # Sync the engine dropdown to the voice's saved backend type.
        backend = voice.get("backend_type", "xtts")
        if engine_select is not None:
            try:
                engine_select.value = backend
                _update_engine_ui(backend) # <--- Crucial: forces the sliders to disable
            except RuntimeError:
                pass

        temp_slider.value = profile.temperature
        length_slider.value = profile.length_penalty
        repeat_slider.value = profile.repetition_penalty
        top_p_slider.value = profile.top_p
        top_k_slider.value = profile.top_k
        pitch_slider.value = profile.pitch
        rate_slider.value = profile.rate
        normalize_check.value = bool(voice.get("normalize", False))
        name_input.value = voice.get("name", "My Voice")
        desc_input.value = voice.get("description", "")
        tags_input.value = voice.get("tags", "")
        preview_textarea.value = voice.get("preview_text", DEFAULT_PREVIEW)
        ref_path = profile.reference_wav
        if ref_path and Path(ref_path).exists():
            ref_status.set_text(f"Reference: {Path(ref_path).name}")
        else:
            ref_status.set_text("No reference uploaded")
        uploaded_refs.clear()
        update_radar_chart()

    def reset_to_loaded():
        if voice_id:
            voice = lib.get_voice(voice_id)
            if voice:
                set_sliders_from_voice(voice)
                safe_notify("Reset to loaded voice parameters.", type="info")
        else:
            safe_notify("No voice loaded.", type="warning")

    def reset_to_system_defaults(notify: bool = True):
        default_voice = {
            "temperature": 0.667,
            "length_penalty": 1.0,
            "repetition_penalty": 5.0,
            "top_p": 0.8,
            "top_k": 50,
            "pitch": 0.0,
            "rate": 1.0,
            "normalize": False,
        }
        set_sliders_from_voice(default_voice)
        if notify:
            safe_notify("Reset to system defaults.", type="info")

    def get_current_profile() -> VoiceProfile:
        return VoiceProfile(
            backend_type=state["engine"],
            reference_wav=uploaded_ref_path,
            temperature=float(temp_slider.value),
            length_penalty=float(length_slider.value),
            repetition_penalty=float(repeat_slider.value),
            top_p=float(top_p_slider.value),
            top_k=int(top_k_slider.value or 0),
            pitch=float(pitch_slider.value),
            rate=float(rate_slider.value),
            language="en",
            preset_name="calm_longform",
        )

    def on_engine_change(e):
        _update_engine_ui(e.value)

    def _update_engine_ui(val: str):
        state["engine"] = val
        if val in ("f5", "styletts2"):
            engine_status.set_text(f"{val.upper()}: Fast, non-autoregressive generation. Ignores Advanced Sampling sliders.")
            engine_status.classes(remove="text-grey", add="text-positive")
            for s in [temp_slider, length_slider, repeat_slider, top_p_slider, top_k_slider]:
                if s is not None: s.disable()
        else:
            engine_status.set_text("XTTS v2: Zero-shot cloning. Higher quality, slower generation.")
            engine_status.classes(remove="text-positive", add="text-grey")
            for s in [temp_slider, length_slider, repeat_slider, top_p_slider, top_k_slider]:
                if s is not None: s.enable()

    def apply_slider_preset(preset_key: str):
        preset = SLIDER_PRESETS.get(preset_key)
        if preset is None:
            return
        v = preset["values"]
        temp_slider.value = v["temperature"]
        length_slider.value = v["length_penalty"]
        repeat_slider.value = v["repetition_penalty"]
        pitch_slider.value = v["pitch"]
        rate_slider.value = v["rate"]
        update_radar_chart()
        safe_notify(f"Applied preset: {preset['label']}", type="info")

    def update_radar_chart():
        values = get_radar_values(
            temp_slider.value,
            length_slider.value,
            repeat_slider.value,
            pitch_slider.value,
            rate_slider.value,
        )
        # Call with a delay to ensure canvas is ready
        ui.run_javascript(f"setTimeout(() => drawRadarChart({values}), 100)")

    async def handle_upload(e):
        nonlocal uploaded_ref_path
        temp_dir = Path("temp")
        temp_dir.mkdir(exist_ok=True)
        unique_name = f"ref_{uuid.uuid4().hex[:8]}_{e.file.name}"
        ref_path = temp_dir / unique_name
        content = await e.file.read()
        with open(ref_path, "wb") as f:
            f.write(content)
        uploaded_refs.append(ref_path)
        # If not combined, the first uploaded file is the active reference.
        if uploaded_ref_path is None or len(uploaded_refs) == 1:
            uploaded_ref_path = uploaded_refs[0]
        update_ref_ui()
        safe_notify(f"Reference '{e.file.name}' uploaded.", type="positive")

    def handle_recorded(path: str):
        nonlocal uploaded_ref_path
        ref_path = Path(path)
        if not ref_path.exists():
            safe_notify("Recorded file was not saved.", type="negative")
            return
        uploaded_refs.append(ref_path)
        # If not combined, the first recorded file is the active reference.
        if uploaded_ref_path is None or len(uploaded_refs) == 1:
            uploaded_ref_path = uploaded_refs[0]
        update_ref_ui()
        safe_notify("Reference recorded via microphone.", type="positive")

    def update_ref_ui():
        """Refresh the Reference WAV status label and combine/clear button visibility."""
        n = len(uploaded_refs)
        if n == 0:
            ref_status.set_text("No reference uploaded")
        elif n == 1:
            ref_status.set_text(f"Reference: {uploaded_refs[0].name} (uploaded)")
        else:
            active = uploaded_ref_path.name if uploaded_ref_path else "(none)"
            ref_status.set_text(f"{n} files uploaded; active: {active}")
        try:
            if combine_ref_btn is not None:
                combine_ref_btn.visible = n > 1
            if clear_refs_btn is not None:
                clear_refs_btn.visible = n > 0
        except RuntimeError:
            pass

    async def combine_ref_wavs():
        """Concatenate all uploaded reference WAVs into one, set as active."""
        nonlocal uploaded_ref_path
        if len(uploaded_refs) < 2:
            safe_notify("Need at least two files to combine.", type="warning")
            return

        combined_path = Path("temp") / f"combined_ref_{uuid.uuid4().hex[:8]}.wav"
        try:
            await asyncio.to_thread(concat_wavs, uploaded_refs, combined_path)
        except (ValueError, RuntimeError) as ex:
            safe_notify(f"Combine failed: {ex}", type="negative")
            return

        uploaded_refs.clear()
        uploaded_refs.append(combined_path)
        uploaded_ref_path = combined_path
        update_ref_ui()
        safe_notify("Combined reference WAVs into one file.", type="positive")

    def clear_ref_wavs():
        """Remove all uploaded references (keeps the saved voice's reference untouched)."""
        nonlocal uploaded_ref_path
        uploaded_refs.clear()
        uploaded_ref_path = None
        update_ref_ui()
        safe_notify("Cleared uploaded references.", type="info")

    async def generate_preview_action():
        try:
            preview_spinner.visible = True
            generate_btn.disable()
        except RuntimeError:
            pass
        try:
            text = preview_textarea.value or DEFAULT_PREVIEW
            profile = get_current_profile()
            if profile.reference_wav is None and voice_id:
                voice = lib.get_voice(voice_id)
                if voice and voice.get("reference_wav_path"):
                    profile.reference_wav = Path(voice["reference_wav_path"])
            from bookforge.tts.exceptions import CudaDeviceAssertError
            wav_path = await generate_preview(text, profile)
            try:
                audio_player.set_source(str(wav_path))
            except RuntimeError:
                pass
            draw_waveform(wav_path)
            safe_notify("Preview generated!", type="positive")
        except CudaDeviceAssertError as e:
            safe_notify(str(e), type="negative")
        except Exception as e:
            safe_notify(f"Generation failed: {e}", type="negative")
        finally:
            try:
                preview_spinner.visible = False
                generate_btn.enable()
            except RuntimeError:
                pass

    def draw_waveform(wav_path):
        try:
            with wave.open(str(wav_path), "rb") as wav:
                nchannels, sampwidth, nframes, _, _, _ = wav.getparams()
                frames = wav.readframes(nframes)
                if sampwidth == 2:
                    samples = struct.unpack(f"{nframes * nchannels}h", frames)
                else:
                    samples = [0] * nframes
                if nchannels == 2:
                    samples = samples[::2]
                max_points = 600
                step = max(1, len(samples) // max_points)
                downsampled = samples[::step]
                max_val = max(abs(min(downsampled)), abs(max(downsampled)))
                normalized = (
                    [v / max_val for v in downsampled] if max_val > 0 else [0] * len(downsampled)
                )
                js = f"""
                var canvas = document.getElementById('waveformCanvas');
                if (!canvas) return;
                var ctx = canvas.getContext('2d');
                var w = canvas.width;
                var h = canvas.height;
                ctx.clearRect(0, 0, w, h);
                ctx.strokeStyle = '#4CAF50';
                ctx.lineWidth = 2;
                ctx.beginPath();
                var data = {normalized};
                var mid = h/2;
                var step = w / data.length;
                for (var i = 0; i < data.length; i++) {{
                    var x = i * step;
                    var y = mid - data[i] * mid;
                    if (i === 0) ctx.moveTo(x, y);
                    else ctx.lineTo(x, y);
                }}
                ctx.stroke();
                """
                ui.run_javascript(js)
        except Exception:
            ui.run_javascript("""
            var canvas = document.getElementById('waveformCanvas');
            if (!canvas) return;
            var ctx = canvas.getContext('2d');
            var w = canvas.width;
            var h = canvas.height;
            ctx.clearRect(0, 0, w, h);
            ctx.strokeStyle = '#4CAF50';
            ctx.lineWidth = 2;
            ctx.beginPath();
            var mid = h/2;
            for (var i = 0; i < 600; i++) {
                var x = i * (w / 600);
                var y = mid - Math.sin(i * 0.1) * mid * 0.8;
                if (i === 0) ctx.moveTo(x, y);
                else ctx.lineTo(x, y);
            }
            ctx.stroke();
            """)

    async def save_voice():
        nonlocal voice_id
        profile = get_current_profile()
        data = {
            "name": (name_input.value or "").strip() or "Unnamed Voice",
            "description": desc_input.value or "",
            "tags": tags_input.value or "",
            "preview_text": preview_textarea.value or DEFAULT_PREVIEW,
            "normalize": 1 if normalize_check.value else 0,
        }
        for key, value in profile.to_dict().items():
            if key == "reference_wav":
                continue
            data[key] = value
        # Only overwrite reference_wav_path when a new reference was uploaded this session.
        # Otherwise the existing DB value is preserved (fixes edit-without-reupload wipe).
        if uploaded_ref_path and uploaded_ref_path.exists():
            data["reference_wav_path"] = str(uploaded_ref_path)

        # Step 1: persist parameters (create or update)
        if voice_id:
            lib.update_voice(voice_id, data)
        else:
            voice_id = lib.add_voice(data)

        # Step 2: persist reference WAV if uploaded this session
        ref_for_bake: Optional[Path] = None
        if uploaded_ref_path and uploaded_ref_path.exists():
            persisted = lib.persist_reference(voice_id, uploaded_ref_path)
            lib.update_voice(voice_id, {"reference_wav_path": str(persisted)})
            ref_for_bake = persisted
        else:
            # Fall back to the voice's already-saved reference, if any
            voice = lib.get_voice(voice_id)
            if voice and voice.get("reference_wav_path"):
                candidate = Path(voice["reference_wav_path"])
                if candidate.exists():
                    ref_for_bake = candidate

        # Step 3: bake preview (best-effort -- do not fail the save)
        if ref_for_bake is not None:
            try:
                profile_for_bake = get_current_profile()
                baked_tmp = await generate_preview(
                    BAKED_PREVIEW_TEXT, profile_for_bake, ref_for_bake
                )
                import shutil

                target_dir = lib.get_voice_dir(voice_id)
                target_dir.mkdir(parents=True, exist_ok=True)
                target = target_dir / "preview.wav"
                shutil.copy(baked_tmp, target)
                try:
                    safe_notify(f"Voice '{data['name']}' saved with preview.", type="positive")
                except RuntimeError:
                    pass
            except Exception as e:
                try:
                    safe_notify(
                        f"Voice '{data['name']}' saved, but preview could not be baked: {e}",
                        type="warning",
                    )
                except RuntimeError:
                    pass
        else:
            try:
                safe_notify(
                    f"Voice '{data['name']}' saved (no reference WAV -- preview not baked).",
                    type="warning",
                )
            except RuntimeError:
                pass

        # Clear the edit flag so the next visit starts fresh
        app.storage.general["edit_voice_id"] = None
        app.storage.general["voice_box_dirty"] = True
        navigate_back()

    def navigate_back():
        if container.switch_to_gallery:  # type: ignore
            container.switch_to_gallery()  # type: ignore
        else:
            safe_notify("Return to Gallery not configured.", type="warning")

    # ---- Build UI ----
    with container:
        ui.label("🎤 Vocalizer").classes("text-h5 q-mb-md")
        ui.markdown(
            "Create and edit voices. Adjust sliders, see the radar chart, and preview the sound."
        )

        name_input = ui.input(label="Voice name", value="My Voice").classes("w-full")
        desc_input = ui.input(label="Description", value="").classes("w-full")
        tags_input = ui.input(label="Tags (comma separated)", value="").classes("w-full")
        preview_textarea = (
            ui.textarea(label="Preview text", value=DEFAULT_PREVIEW)
            .props("rows=3")
            .classes("w-full")
        )

        with ui.row().classes("w-full"):
            with ui.column().classes("w-1/3 q-pr-md"):
                ui.label("Quick Start").classes("text-subtitle2")
                with ui.row().classes("gap-2 q-mb-md"):
                    for key, preset in SLIDER_PRESETS.items():
                        btn = ui.button(
                            preset["label"],
                            on_click=lambda k=key: apply_slider_preset(k),
                        ).props("flat color=primary size=sm")
                        with btn:
                            ui.tooltip(preset["tooltip"])

                ui.label("TTS Engine").classes("text-subtitle2")
                engine_select = ui.select(
                    options={
                        "xtts": "XTTS v2 (Legacy)",
                        "f5": "F5-TTS (Speed & Stability)",
                        "styletts2": "StyleTTS2 (Artistry & Prosody)",
                    },
                    value="xtts",
                    on_change=lambda e: _update_engine_ui(e.value),
                ).classes("w-full q-mb-sm")

                engine_status = ui.label("XTTS v2: Zero-shot cloning. Higher quality, slower generation.").classes("text-caption text-grey q-mb-md")

                ui.label("Voice Character (Radar)").classes("text-h6 text-bold")
                ui.markdown("_These sliders control the overall personality of the voice._")

                temp_label = ui.label("Expressiveness (temp)").classes("text-caption")
                temp_slider = ui.slider(min=0.1, max=1.0, step=0.01, value=0.667).classes("w-full")
                with temp_slider:
                    ui.tooltip("Low = calm, steady reading. High = dramatic, varied. For a faithful match to the original sample, keep this low.")
                temp_label.bind_text_from(
                    temp_slider, "value", backward=lambda v: f"Expressiveness (temp): {v:.2f}"
                )
                temp_slider.on_value_change(update_radar_chart)

                length_label = ui.label("Speed (len pen)").classes("text-caption")
                length_slider = ui.slider(min=0.5, max=2.0, step=0.05, value=1.0).classes("w-full")
                with length_slider:
                    ui.tooltip("Affects phrasing length. Lower = drawn-out phrases; higher = tighter, faster phrasing. (Requires a moment of processing; the effect is subtle.)")
                length_label.bind_text_from(
                    length_slider, "value", backward=lambda v: f"Speed (len pen): {v:.2f}"
                )
                length_slider.on_value_change(update_radar_chart)

                repeat_label = ui.label("Stability (rep pen)").classes("text-caption")
                repeat_slider = ui.slider(min=1.0, max=10.0, step=0.5, value=5.0).classes("w-full")
                with repeat_slider:
                    ui.tooltip("Higher = stronger suppression of repeated words. Lower = more natural-sounding but with a risk of stutters.")
                repeat_label.bind_text_from(
                    repeat_slider, "value", backward=lambda v: f"Stability (rep pen): {v:.1f}"
                )
                repeat_slider.on_value_change(update_radar_chart)

                pitch_label = ui.label("Warmth (pitch)").classes("text-caption")
                pitch_slider = ui.slider(min=-5, max=5, step=0.5, value=0).classes("w-full")
                with pitch_slider:
                    ui.tooltip("Low = deeper tone. High = brighter tone. Applies a pitch shift to the generated audio.")
                pitch_label.bind_text_from(
                    pitch_slider, "value", backward=lambda v: f"Warmth (pitch): {v:.1f}"
                )
                pitch_slider.on_value_change(update_radar_chart)

                rate_label = ui.label("Pacing (rate)").classes("text-caption")
                rate_slider = ui.slider(min=0.5, max=2.0, step=0.05, value=1.0).classes("w-full")
                with rate_slider:
                    ui.tooltip("Overall speaking speed. Low = slower, High = faster.")
                rate_label.bind_text_from(
                    rate_slider, "value", backward=lambda v: f"Pacing (rate): {v:.2f}"
                )
                rate_slider.on_value_change(update_radar_chart)

                # Register the current sliders for the drag-event handler
                global _current_radar_sliders
                _current_radar_sliders = {
                    "temperature": temp_slider,
                    "length_penalty": length_slider,
                    "repetition_penalty": repeat_slider,
                    "pitch": pitch_slider,
                    "rate": rate_slider,
                }

                ui.separator().classes("q-mt-md")

                ui.label("Advanced Sampling").classes("text-h6 text-bold q-mt-md")
                ui.markdown("_Fine‑tune the sampling strategy. These are not shown on the radar._")

                top_p_label = ui.label("Top‑P (nucleus)").classes("text-caption")
                top_p_slider = ui.slider(min=0.1, max=1.0, step=0.01, value=0.8).classes("w-full")
                with top_p_slider:
                    ui.tooltip("Sampling diversity. Lower = conservative, picks the safest options. Higher = more varied output. Safe to leave at default.")
                top_p_label.bind_text_from(
                    top_p_slider, "value", backward=lambda v: f"Top‑P (nucleus): {v:.2f}"
                )

                top_k_label = ui.label("Top‑K (diversity)").classes("text-caption")
                top_k_slider = ui.slider(min=1, max=100, step=1, value=50).classes("w-full")
                with top_k_slider:
                    ui.tooltip("Candidate pool size at each generation step. Lower = more focused. Higher = more exploratory. Safe to leave at default.")
                top_k_label.bind_text_from(
                    top_k_slider, "value", backward=lambda v: f"Top‑K (diversity): {int(v)}"
                )

                normalize_check = ui.checkbox("Normalize volume", value=False)

                ui.label("Reference WAV").classes("text-h6 q-mt-md")
                ui.upload(
                    label="Upload reference WAV(s) -- multiple allowed",
                    auto_upload=True,
                    on_upload=handle_upload,
                    multiple=True,
                ).classes("w-full")
                record_audio_ui(handle_recorded)
                ref_status = ui.label("No reference uploaded").classes("text-caption text-grey")
                with ui.row().classes("gap-2"):
                    combine_ref_btn = ui.button(
                        "Combine uploaded", on_click=combine_ref_wavs
                    ).props("flat color=primary size=sm")
                    combine_ref_btn.visible = False
                    clear_refs_btn = ui.button(
                        "Clear", on_click=clear_ref_wavs
                    ).props("flat color=negative size=sm")
                    clear_refs_btn.visible = False

                with ui.row().classes("q-mt-md"):
                    ui.button("Reset to Loaded", on_click=reset_to_loaded).props("flat")
                    ui.button("System Defaults", on_click=lambda: reset_to_system_defaults()).props("flat")

            with ui.column().classes("w-2/3"):
                with ui.card().classes("w-full q-mb-md"):
                    ui.label("Voice Fingerprint").classes("text-h6")
                    ui.html("""
                    <div style="position:relative; width:100%; max-width:600px; margin:0 auto;">
                        <canvas id="radarChart" width="600" height="400"></canvas>
                    </div>
                    """)

                with ui.card().classes("w-full"):
                    ui.label("Preview").classes("text-h6")
                    with ui.row().classes("items-center gap-2"):
                        ui.button(
                            "Normal", on_click=lambda: set_preview_text(DEFAULT_PREVIEW)
                        ).props("flat")
                        ui.button(
                            "Poetic", on_click=lambda: set_preview_text(POETIC_PREVIEW)
                        ).props("flat")
                        ui.button(
                            "Scientific", on_click=lambda: set_preview_text(SCIENTIFIC_PREVIEW)
                        ).props("flat")
                    generate_btn = ui.button(
                        "Generate Preview", on_click=generate_preview_action
                    ).props("color=primary")
                    preview_spinner = ui.spinner(size="md").props("color=primary")
                    preview_spinner.visible = False
                    audio_player = ui.audio("").classes("w-full q-mt-sm")
                    ui.html(
                        "<canvas id='waveformCanvas' width='600' height='100' style='width:100%; height:100px; background:#f8f8f8;'></canvas>"
                    )

                with ui.row().classes("q-mt-md"):
                    ui.button("Save Voice", on_click=save_voice).props("color=positive")
                    ui.button("Discard Changes", on_click=navigate_back).props("flat")

        # ---- Load voice if editing ----
        voice_id_to_load = app.storage.general.get("edit_voice_id", None)
        if voice_id_to_load:
            voice = lib.get_voice(voice_id_to_load)
            if voice:
                voice_id = voice_id_to_load
                set_sliders_from_voice(voice)
            app.storage.general["edit_voice_id"] = None
        else:
            reset_to_system_defaults(notify=False)

    return container


async def generate_preview(text: str, profile: VoiceProfile, ref_wav_path: Optional[Path] = None) -> Path:
    """Generate a preview WAV and return its path."""
    from bookforge.config import PresetConfig
    from bookforge.process.chunker import Chunk
    from bookforge.tts.factory import get_backend

    temp_dir = Path("temp")
    temp_dir.mkdir(exist_ok=True)
    out_path = temp_dir / f"preview_{int(datetime.now(timezone.utc).timestamp())}.wav"

    data = profile.to_dict()
    if ref_wav_path is not None and ref_wav_path.exists():
        data["reference_wav"] = str(ref_wav_path)
    profile = VoiceProfile.from_dict(data)

    tts_backend = await asyncio.to_thread(get_backend, profile)

    config = PresetConfig.load(profile.preset_name)
    chunk = Chunk(id=9999, chapter_index=0, relative_index=0, text=text, estimated_seconds=10.0)
    await asyncio.to_thread(tts_backend.synthesize_chunk, chunk, config, out_path)
    return out_path
