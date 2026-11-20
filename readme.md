# Audio-Files Studio

A local, GPU-accelerated audiobook production studio with multi-engine voice cloning, document preparation, and optional LLM-assisted text cleanup.

* **License:** AGPL-3.0 (original source code; third-party models and dependencies use their own licenses)
* **Python:** 3.11
* **UI Framework:** NiceGUI 3.16
* **TTS Engines:** XTTS v2 (Legacy), F5-TTS (Speed), StyleTTS2 (Artistry)
* **LLM (Optional):** Qwen 2.5 3B Instruct via `llama-cpp-python`

---

## Table of Contents

1. [Overview](https://www.google.com/search?q=%23overview)
2. [Features](https://www.google.com/search?q=%23features)
3. [Technology Stack](https://www.google.com/search?q=%23technology-stack)
4. [Installation](https://www.google.com/search?q=%23installation)
5. [Usage Guide](https://www.google.com/search?q=%23usage-guide)
6. [Architecture](https://www.google.com/search?q=%23architecture)
7. [Project Structure](https://www.google.com/search?q=%23project-structure)
8. [Roadmap](https://www.google.com/search?q=%23roadmap)
9. [Development](https://www.google.com/search?q=%23development)
10. [License](https://www.google.com/search?q=%23license)
11. [Acknowledgements](https://www.google.com/search?q=%23acknowledgements)

---

## Overview

**Audio-Files Studio** (package: `bookforge`) is a self-contained, open-source desktop studio that turns plain text and documents into chaptered audiobooks using local voice cloning. Everything runs on your own hardware — no cloud APIs, no recurring subscriptions, and no voice or manuscript data leaving your machine. It is designed for individual artists, writers, educators, and shared community or institutional setups seeking independence from paid cloud narration platforms.

The application is organized around four core workspaces:

* **Voice Library** — Create, tune, preview, and store cloned voice profiles.
* **Text Preparation** — Import documents across common formats, clean and structure them for spoken narration (with optional local LLM classification), and save ready-to-narrate scripts.
* **Audio Studio** — Clean up reference voice clips, trim silence, normalize loudness, and edit generated audiobook outputs.
* **Audiobook Pipeline** — Process full texts into chapter-by-chapter audio and export finished `WAV` or `M4B` audiobooks with chapter markers.

An optional local language model layer (`Qwen 2.5 3B Instruct`) assists text preparation by classifying ambiguous lines (running headers, page numbers, metadata, boilerplate) for human review before synthesis.

---

## Features

### Voice Library & Vocalizer

| Feature | Description |
| --- | --- |
| **Multi-Engine Support** | Switch between **XTTS v2** (Legacy Cloning), **F5-TTS** (Fast, Stable Drafting), and **StyleTTS2** (Human-Level Prosody & Accent Retention). |
| **Voice Box (Gallery)** | Browse, search, play baked previews, edit, delete, export, and import saved voice presets. |
| **Vocalizer (Creator)** | Fine-tune voice parameters with sliders, presets, and a live interactive radar chart (automatically disabled for engines that do not expose style sliders, such as F5-TTS). |
| **Reference Audio** | Upload one or more reference `WAV` files and optionally merge them into a single composite reference clip. |
| **Baked Previews** | Each saved voice stores a pre-rendered preview file for instant playback in the Voice Box gallery. |

### Audio Studio

| Feature | Description |
| --- | --- |
| **Waveform Editing** | Load any audio file, inspect its waveform, drag to select regions, and trim or delete with undo/redo support. |
| **Polish Operations** | Normalize loudness to broadcast standard (**EBU R128**, `-16 LUFS`), auto-trim silence, and apply fade-in/fade-out envelopes. |
| **Format Conversion** | Export edited audio as `WAV`, `MP3`, or `FLAC`. |
| **Save to Voice Box** | Save a cleaned reference clip directly to the Gallery as a new `VoiceProfile`. |

### Text Preparation (Import & Prepare)

| Feature | Description |
| --- | --- |
| **Multi-Format Extraction** | Import `.txt`, `.md`, `.pdf`, `.docx`, `.epub`, and `.html` documents. |
| **Phased Cleanup Pipeline** | Deterministic rules applied sequentially: `normalise` → `strip lines` → `strip inline` → `reflow` → `expand` → `structure`. |
| **Document Context** | Select **Academic**, **Fiction**, or **Script** to tune cleanup rules and LLM prompts for genre-specific metadata. |
| **Smart Cleanup (LLM)** | Optional local LLM proposes line-level classifications (`keep`, `remove`, `heading`, `uncertain`) for review. |
| **Editable Review** | Fully editable workspace with side-by-side toggling between raw extracted text and cleaned output before saving. |

### Audiobook Pipeline & Projects

| Feature | Description |
| --- | --- |
| **Wizard** | Single-screen setup to select a prepared book, choose a voice profile, and initialize a project. |
| **Prepare** | Automated chapter and paragraph segmentation using configurable detection strategies. |
| **Synthesize** | Chapter-by-chapter audio generation with per-chunk progress tracking, retry, pause/resume, and abort controls. |
| **Re-synthesize** | Regenerate individual chunks or chapters without reprocessing the entire book. |
| **Finalize** | Assemble `book.wav` and export chapter-indexed `M4B` audiobook files. |
| **Projects View** | Three-state dashboard (**In Progress**, **Completed**, **Empty**) to resume active work, play finished audiobooks, or remove old projects. |

---

## Technology Stack

| Component | Technology |
| --- | --- |
| **Frontend / UI** | NiceGUI (Vue.js + Quasar + Python) |
| **TTS Backends** | XTTS v2 (Coqui), F5-TTS, StyleTTS2 |
| **Local LLM (Optional)** | Qwen 2.5 3B Instruct via `llama-cpp-python` |
| **Document Extraction** | `pdfminer.six`, `python-docx`, `ebooklib`, `BeautifulSoup4` |
| **Audio Processing** | `ffmpeg`, `librosa`, `soundfile`, `pydub` |
| **Database** | SQLite |
| **Containerization** | Docker + NVIDIA CUDA base image (`devel`) |
| **Language** | Python 3.11 |

---

## Installation

### Option 1: Docker (Recommended)

This project uses a multi-stage Docker build to keep rebuilds fast. The base image handles PyTorch and CUDA, while `Dockerfile.phase3` installs the TTS engines.

```bash
git clone https://github.com/Git-Lister/Audio-Files-Studio.git
cd Audio-Files-Studio
docker compose build
docker compose up

```

Open your browser at `http://localhost:8501`.

**Requirements:**

* NVIDIA Docker runtime (`nvidia-container-toolkit`)
* NVIDIA GPU with CUDA 12.1 support
* ~15 GB free disk space (model weights are cached under `/models` and `/root/.cache/huggingface` on first run)

> **Corporate / Institutional Firewall Note:** If an SSL-inspecting proxy or firewall (e.g., Kaspersky) blocks Hugging Face downloads inside the container, set `HF_HUB_DISABLE_SSL_VERIFY=1` and `PYTHONHTTPSVERIFY=0` in your `docker-compose.yml`.

### Option 2: Local (Python Virtual Environment)

> **Python Version Note:** This project requires **Python 3.11**. The Coqui `TTS` library does not support Python 3.12+.

1. **Create and activate a virtual environment:**
```bash
python3.11 -m venv venv
source venv/bin/activate

```


2. **Install dependencies:**
```bash
pip install -r requirements.txt

```


3. **Launch the application:**
```bash
python -m bookforge.ui.main

```



---

## Usage Guide

### Vocalizer (Creator)

* **Engine Selector:** Choose **XTTS v2** for legacy zero-shot cloning, **F5-TTS** for fast and stable generation, or **StyleTTS2** for expressive prosody and accent retention.
* **Voice Character Sliders:** Adjust the five sliders driving the radar chart (automatically disabled when using F5-TTS or StyleTTS2).
* **Reference WAV:** Upload one or more clean voice samples and click **Combine uploaded** to merge them if needed.
* **Generate Preview:** Synthesize a short test sample using the active engine and settings.
* **Save Voice:** Persist the voice profile, engine configuration, reference `WAV`, and baked audio preview to the Voice Box.

### Audio Studio

* Upload a raw voice recording or generated chapter file.
* **Trim / Delete:** Highlight any region on the waveform and click **Trim** or **Delete**.
* **Normalize:** Click **Normalize Volume** to level audio to `-16 LUFS`.
* **Trim Silence:** Automatically strip extended pauses and dead air.
* **Save to Voice Box:** Convert a cleaned 15–30 second clip directly into a reusable `VoiceProfile`.

### Import & Prepare Text

* Upload a source document (`.txt`, `.md`, `.pdf`, `.docx`, `.epub`, `.html`).
* **Document Type:** Select **Academic**, **Fiction**, or **Script** to prime cleanup rules and LLM classification.
* **Smart Cleanup:** Run the local LLM to flag running headers, page numbers, or boilerplate, then review and apply proposals in the modal.
* **Save to `books/`:** Export the cleaned `.txt` file for use in the Wizard.

### Wizard & Pipeline

1. **Wizard:** Select a prepared `.txt` file from `books/`, choose a voice from the Voice Box, and click **Create Project**.
2. **Prepare:** Review detected chapter boundaries and paragraph splits.
3. **Synthesize:** Generate chapter audio with live progress, pause/resume, and single-chunk retry controls.
4. **Finalize:** Render `book.wav` and export a chapter-marked `M4B` audiobook.

---

## Architecture

### Layered Text Pipeline

Text flows through single-responsibility stages before synthesis:

```text
[Source Document]
       │
       ▼
[Extraction] ────────────► PDF / DOCX / EPUB / HTML parsers
       │
       ▼
[Deterministic Cleanup] ─► Phased rules (Normalise → Strip → Reflow → Structure)
       │
       ▼
[Optional LLM Executor] ─► Line classification (Keep / Remove / Heading)
       │
       ▼
[Save to books/] ────────► Editable .txt ready for synthesis

```

### TTS Abstraction Layer

The `VoiceProfile` dataclass and `TTSBackend` abstract base class decouple voice definitions from inference engines:

* **`VoiceProfile`:** Stores engine selection, reference `WAV` path, and generation parameters.
* **`TTSBackend`:** Abstract interface implemented by `XTTSBackend`, `F5Backend`, and `StyleTTS2Backend`.
* **`factory.py`:** Reads `VoiceProfile.backend_type` and instantiates the corresponding backend on demand.

---

## Project Structure

```text
Audio-Files-Studio/
├── src/
│   └── bookforge/
│       ├── ui/                       # NiceGUI views and components
│       │   ├── main.py               # Entry point and navigation
│       │   ├── state.py              # Global application state
│       │   ├── voice_library.py      # Voice database and asset management
│       │   └── views/
│       │       ├── voice_box.py      # Voice gallery
│       │       ├── vocalizer.py      # Voice creator + radar chart
│       │       ├── audio_studio.py   # Waveform editor
│       │       ├── wizard.py         # Single-form project setup
│       │       ├── pipeline.py       # Prepare / Synthesize / Finalize
│       │       └── import_prepare.py # Document extraction and cleanup
│       ├── tts/                      # TTS engine backends
│       │   ├── backend.py            # Base ABC
│       │   ├── factory.py            # Backend dispatch via VoiceProfile
│       │   ├── xtts.py               # XTTS v2 backend
│       │   ├── f5.py                 # F5-TTS backend
│       │   └── styletts2.py          # StyleTTS2 backend
│       ├── llm/                      # Optional local LLM cleanup
│       │   ├── engine.py             # Model loading (llama-cpp-python)
│       │   ├── executor.py           # Line classification
│       │   └── reports.py            # SQLite persistence of LLM runs
│       ├── text_extract/             # Multi-format parsers and cleanup rules
│       ├── audio/                    # Audio processing utilities
│       │   ├── concat.py             # FFmpeg concatenation & normalization
│       │   ├── editor.py             # Trim, fade, and LUFS operations
│       │   └── peaks.py              # Waveform peak generation
│       └── incremental_processor.py  # Chapter/chunk pipeline orchestration
├── Dockerfile
├── Dockerfile.phase3                 # Installs F5-TTS, StyleTTS2, OpenVoice
├── docker-compose.yml
├── requirements.txt
├── LICENSE
└── README.md

```

---

## Roadmap

### Current (Completed)

* Voice Library and Vocalizer supporting XTTS v2, F5-TTS, and StyleTTS2.
* Audio Studio R1 & R2 (waveform editing, trim/delete, EBU R128 normalization, fades, multi-format export).
* Context-aware Import & Prepare pipeline with optional local LLM Smart Cleanup.
* Single-form project Wizard and three-state Projects dashboard.

### Next

* **Draft & Refine Workflow:** Hybrid pipeline using F5-TTS for rapid full-book drafting with selective chunk refinement via StyleTTS2.
* **In-Browser Recording:** Microphone capture directly inside Audio Studio and Vocalizer to record clean reference samples on the fly.

### Planned

* **Phase 4 — On-Device CPU/Low-VRAM Engine:** Add lightweight GGUF/ONNX backends (such as NeuTTS or Kokoro-82M) for systems without dedicated GPUs.
* **Timbre Modulation:** Pitch and formant shifting controls inside Audio Studio for post-generation voice tuning.

---

## Development

### Adding a TTS Backend

1. Create a backend class in `src/bookforge/tts/` inheriting from `TTSBackend` (implementing `load_model`, `synthesize_chunk`, and `unload`).
2. Register the backend in `src/bookforge/tts/factory.py`.
3. Add the engine identifier to `VoiceProfile.backend_type` and the engine selector in `src/bookforge/ui/views/vocalizer.py`.

### Contributing

Issues and pull requests are welcome on GitHub. By submitting a pull request, you agree that your contributions will be licensed under the same `AGPL-3.0` license as the project.

---

## License

The original source code in this repository is licensed under the **GNU Affero General Public License v3.0 (AGPL-3.0)** — see the [LICENSE](https://www.google.com/search?q=LICENSE) file for full terms.

### Third-Party Models & Dependencies

The `AGPL-3.0` license applies to the original code in this repository and does not supersede the licenses of external TTS engines, model weights, or libraries:

* **XTTS v2 (Coqui TTS):** Library code is licensed under `MPL-2.0`; pre-trained XTTS v2 weights are governed by the **Coqui Public Model License (CPML)** (non-commercial use only).
* **F5-TTS:** Source code is licensed under `MIT`; pre-trained model weights are licensed under **`CC-BY-NC-4.0`** (non-commercial use only).
* **StyleTTS2:** Source code and model weights are licensed under `MIT`.
* **Qwen 2.5 3B Instruct:** Model weights are governed by the **Apache License 2.0**.
* **NiceGUI, `llama-cpp-python`, `ffmpeg`, and Python packages:** Governed by their respective open-source licenses.

Users are responsible for complying with the license terms of any third-party models, weights, or tools they download and run.

---

## Acknowledgements

* [Coqui TTS](https://github.com/coqui-ai/TTS) — XTTS v2 voice cloning
* [F5-TTS](https://github.com/SWivid/F5-TTS) — Fast, non-autoregressive flow-matching TTS
* [StyleTTS2](https://github.com/yl4579/StyleTTS2) — Expressive prosody and style transfer
* [NiceGUI](https://nicegui.io/) — Python-native web UI framework
* [llama-cpp-python](https://github.com/abetlen/llama-cpp-python) — Local GGUF LLM inference
* [Qwen 2.5](https://github.com/QwenLM/Qwen2.5) — Instruction-tuned local language model
* [FFmpeg](https://ffmpeg.org/) — Audio processing and M4B chapter packaging
