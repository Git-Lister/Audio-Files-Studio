# src/bookforge/ui/views/import_prepare.py
"""Import & Prepare Text – turn any document into clean, TTS-ready prose."""

from __future__ import annotations

import asyncio
import re
import time
import uuid
from pathlib import Path

from nicegui import ui

from bookforge.llm import Executor as LLMExecutor
from bookforge.llm import is_available as llm_is_available
from bookforge.llm import save_run, update_run_decisions
from bookforge.text_extract import (
    SUPPORTED_EXTENSIONS,
    ExtractionError,
    all_rules,
    apply_llm_verdicts,
    clean,
    default_enabled_keys,
    extract,
)
from bookforge.ui.components import safe_notify

BOOKS_DIR = Path("books")
TEMP_DIR = Path("temp")


def _sanitise_filename(name: str) -> str:
    """Replace non-filename-safe characters with underscores."""
    return re.sub(r"[^a-zA-Z0-9 _.-]", "_", name)


def _next_available_path(books_dir: Path, base_name: str) -> Path:
    """Return books/<base_name>.txt if free, else books/<base_name>_N.txt."""
    candidate = books_dir / f"{base_name}.txt"
    if not candidate.exists():
        return candidate
    counter = 1
    while True:
        candidate = books_dir / f"{base_name}_{counter}.txt"
        if not candidate.exists():
            return candidate
        counter += 1


def view():
    container = ui.column().classes("w-full")

    # ---- View state ----
    state = {
        "raw_extraction": "",  # text as extracted, pre-cleanup
        "source_name": None,  # original file name for display + save naming
        "dirty": False,  # True if textarea differs from last programmatic set
        "last_programmatic": "",  # last value we set programmatically
        # NEW: track the last applied LLM run for undo purposes
        "pre_llm_text": None,
        # NEW: track the current LLM run for later update
        "current_run_id": None,
        # NEW: LLM inference progress shared between executor thread and UI
        "llm_progress": 0.0,
        "llm_total": 0,
    }

    rule_checkboxes: dict[str, ui.checkbox] = {}
    text_area: ui.textarea | None = None
    status_label: ui.label | None = None
    review_card: ui.card | None = None
    action_row: ui.row | None = None
    smart_btn: ui.button | None = None
    instructions_input: ui.textarea | None = None
    preview_label: ui.label | None = None
    view_toggle = None
    doc_type_select = None
    progress_area = None
    progress_label = None
    progress_bar = None
    saved_list: ui.column | None = None

    # ---- Helpers ----
    def enabled_rule_keys() -> set[str]:
        return {key for key, cb in rule_checkboxes.items() if cb.value}

    def update_status(message: str, kind: str = "info") -> None:
        if status_label is None:
            return
        try:
            color = {
                "info": "text-grey",
                "positive": "text-positive",
                "warning": "text-warning",
                "negative": "text-negative",
            }.get(kind, "text-grey")
            status_label.set_text(message)
            status_label.classes(
                remove="text-grey text-positive text-warning text-negative", add=color
            )
        except RuntimeError:
            pass

    def set_textarea_programmatically(text: str) -> None:
        """Replace textarea content and reset the dirty baseline."""
        if text_area is None:
            return
        state["last_programmatic"] = text
        state["dirty"] = False
        try:
            text_area.value = text
        except RuntimeError:
            pass

    def on_textarea_change(e) -> None:
        if e.value != state["last_programmatic"]:
            state["dirty"] = True

    def on_view_toggle(e) -> None:
        if not text_area:
            return
        if e.value == "original":
            text_area.value = state["raw_extraction"]
            text_area.props("readonly")
            state["dirty"] = False
        else:
            text_area.value = state["last_programmatic"]
            text_area.props(remove="readonly")
            state["dirty"] = False

    def run_cleanup(text: str | None = None) -> str:
        source = state["raw_extraction"] if text is None else text
        return clean(source, enabled_rule_keys())

    def apply_document_presets(doc_type: str) -> None:
        """Enable the cleanup rules that suit the selected document type."""
        wanted: dict[str, bool] = {}
        if doc_type == "Academic":
            wanted["strip_references_section"] = True
            wanted["strip_footnote_markers"] = True
        elif doc_type == "Fiction":
            wanted["strip_junk_blocks"] = True
            wanted["strip_references_section"] = False

        changed: list[str] = []
        for key, value in wanted.items():
            cb = rule_checkboxes.get(key)
            if cb is not None and cb.value != value:
                cb.value = value
                changed.append(key)
        if changed:
            safe_notify(
                f"Applied {doc_type} preset: {', '.join(changed)}.",
                type="info",
            )

    def do_reclean() -> None:
        if not state["raw_extraction"]:
            safe_notify("No extraction to clean. Upload a file first.", type="warning")
            return
        cleaned = run_cleanup()
        set_textarea_programmatically(cleaned)
        update_status(
            f"Cleaned {len(state['raw_extraction']):,} chars → {len(cleaned):,} chars.",
            "positive",
        )

    def do_reset() -> None:
        if not state["raw_extraction"]:
            return
        set_textarea_programmatically(state["raw_extraction"])
        update_status(
            f"Reset to raw extraction ({len(state['raw_extraction']):,} chars).",
            "info",
        )

    def on_llm_progress(processed: int, total: int):
        """Called from the executor thread. Updates shared state only."""
        state["llm_total"] = total
        state["llm_progress"] = processed / total if total > 0 else 0.0

    def update_progress_ui():
        """Called by the UI timer. Updates the UI safely."""
        if not progress_area or not progress_area.visible:
            return
        processed = int(state["llm_progress"] * state["llm_total"])
        total = state["llm_total"]
        progress_bar.set_value(state["llm_progress"])
        progress_label.set_text(
            f"LLM classifying: {processed} / {total} lines ({state['llm_progress']*100:.1f}%)"
        )

    async def smart_cleanup() -> None:
        """Run LLM classification on the current review-pane text and show
        a modal for the user to accept or reject proposed changes."""
        if text_area is None:
            return

        doc_type = doc_type_select.value if doc_type_select else "Generic"
        apply_document_presets(doc_type)

        if state.get("dirty", False):
            try:
                edited_text = text_area.value or ""
            except RuntimeError:
                return
            # Apply the deterministic rules to the edited text first, so the
            # line indices the LLM returns match the text the review modal
            # will later apply verdicts to.
            current_text = run_cleanup(edited_text)
            set_textarea_programmatically(current_text)
            safe_notify(
                "Applied rule-based cleanup to your edits before analysis.",
                type="info",
            )
        else:
            current_text = state["last_programmatic"] or ""
        if not current_text.strip():
            safe_notify("Nothing to analyse — the review pane is empty.", type="warning")
            return

        if not llm_is_available():
            safe_notify(
                "Smart Cleanup is not available: the LLM library failed to load. "
                "See the README for setup notes.",
                type="negative",
            )
            return

        # Capture pre-state for undo
        state["pre_llm_text"] = current_text

        # Show progress
        safe_notify("Analysing text with LLM. First run may take a few minutes.", type="info")
        if smart_btn is not None:
            try:
                smart_btn.disable()
            except RuntimeError:
                pass

        if progress_area is not None:
            progress_area.visible = True
        state["llm_progress"] = 0.0
        state["llm_total"] = len(current_text.split("\n"))
        if progress_bar is not None:
            progress_bar.set_value(0.0)
        timer = ui.timer(0.5, update_progress_ui)

        _start = time.monotonic()
        try:
            executor = LLMExecutor()
            instructions = instructions_input.value if instructions_input else None
            result = await asyncio.to_thread(
                lambda: executor.classify_lines(
                    current_text,
                    user_instructions=instructions,
                    document_type=doc_type,
                    progress_callback=on_llm_progress,
                )
            )
        except Exception as ex:
            safe_notify(f"LLM classification failed: {ex}", type="negative")
            if smart_btn is not None:
                try:
                    smart_btn.enable()
                except RuntimeError:
                    pass
            return
        finally:
            timer.active = False
            if progress_area is not None:
                progress_area.visible = False
        _elapsed = time.monotonic() - _start

        # Persist the run
        try:
            verdicts_as_dicts = [
                {
                    "index": d.index,
                    "action": d.action,
                    "reason": d.reason,
                    "confidence": d.confidence,
                }
                for d in result.line_decisions
            ]
            run_id = save_run(
                input_text=current_text,
                verdicts=verdicts_as_dicts,
                model_name=result.model_name,
                source_name=state.get("source_name"),
                elapsed_seconds=_elapsed,
                user_instructions=instructions,
            )
            state["current_run_id"] = run_id
        except Exception as ex:
            # Persistence failing should not block the flow.
            safe_notify(f"Note: run could not be saved ({ex}).", type="warning")

        # Build modal from result
        show_llm_review_modal(current_text, result)

    def show_llm_review_modal(original_text: str, result) -> None:
        """Open a modal showing proposed changes using a virtualized table."""
        lines = original_text.split("\n")

        removals = [d for d in result.line_decisions if d.action == "remove"]
        headings = [d for d in result.line_decisions if d.action == "heading"]
        uncertain = [d for d in result.line_decisions if d.action == "uncertain"]

        # Guard: nothing to propose
        if not removals and not headings and not uncertain:
            safe_notify("LLM found nothing to change.", type="info")
            if smart_btn is not None:
                try:
                    smart_btn.enable()
                except RuntimeError:
                    pass
            return

        # Build rows for the table
        table_rows = []
        for d in removals + headings:
            if d.index < 0 or d.index >= len(lines):
                continue
            content = lines[d.index][:100] + ("…" if len(lines[d.index]) > 100 else "")
            table_rows.append({
                "line": d.index,
                "action": d.action,
                "content": content,
                "reason": f"{d.reason} ({d.confidence})"
            })

        with ui.dialog() as dialog, ui.card().classes("w-full max-w-5xl"):
            ui.label("Smart Cleanup — review proposed changes").classes("text-h6")
            ui.markdown(
                f"The LLM proposed **{len(removals)} removal(s)** and "
                f"**{len(headings)} heading(s)**, and flagged "
                f"**{len(uncertain)} line(s)** as uncertain."
            )

            # Actionable items table
            if table_rows:
                columns = [
                    {'name': 'line', 'label': 'Line', 'field': 'line', 'align': 'left', 'sortable': True},
                    {'name': 'action', 'label': 'Action', 'field': 'action', 'align': 'left'},
                    {'name': 'content', 'label': 'Content', 'field': 'content', 'align': 'left'},
                    {'name': 'reason', 'label': 'Reason', 'field': 'reason', 'align': 'left'},
                ]

                table = ui.table(
                    columns=columns,
                    rows=table_rows,
                    row_key='line',
                    selection='multiple',
                    pagination={'rowsPerPage': 15}
                ).classes("w-full q-mb-md")

                # Select all by default
                table.selected = table_rows

            # Uncertain items (just a text list, no checkboxes)
            if uncertain:
                with ui.expansion(f"Show {len(uncertain)} uncertain items", icon="help_outline").classes("w-full"):
                    with ui.scroll_area().classes("h-48 w-full bg-grey-2 rounded-borders q-pa-sm"):
                        for d in uncertain:
                            if d.index < 0 or d.index >= len(lines):
                                continue
                            content = lines[d.index][:100]
                            ui.label(f"Line {d.index}: {content}").classes("text-caption font-mono")
                            if d.reason:
                                ui.label(f"Note: {d.reason} ({d.confidence})").classes("text-caption text-grey-6 q-mb-sm")

            def apply_accepted() -> None:
                # Extract selected items from the table
                accepted: dict[int, str] = {}
                if table_rows:
                    for row in table.selected:
                        accepted[row['line']] = row['action']

                new_text = apply_llm_verdicts(original_text, accepted)
                set_textarea_programmatically(new_text)
                update_status(
                    f"Smart Cleanup applied: {len(accepted)} change(s).",
                    "positive",
                )
                dialog.close()
                if smart_btn is not None:
                    try:
                        smart_btn.enable()
                    except RuntimeError:
                        pass

            def cancel() -> None:
                state["pre_llm_text"] = None
                dialog.close()
                if smart_btn is not None:
                    try:
                        smart_btn.enable()
                    except RuntimeError:
                        pass

            with ui.row().classes("justify-end w-full q-mt-md gap-2"):
                ui.button("Cancel", on_click=cancel).props("flat")
                ui.button("Apply accepted", on_click=apply_accepted).props("color=primary")

        dialog.open()

    def confirm_if_dirty(action_label: str, on_confirm) -> None:
        if not state["dirty"]:
            on_confirm()
            return
        with ui.dialog() as dialog, ui.card().classes("max-w-md"):
            ui.label("Unsaved edits").classes("text-h6")
            ui.label(
                "You have made manual edits to the review pane. "
                f"Continuing will discard them and {action_label}."
            ).classes("text-caption")
            with ui.row().classes("justify-end w-full q-mt-md"):
                ui.button("Cancel", on_click=dialog.close).props("flat")
                ui.button(
                    "Continue",
                    on_click=lambda: (dialog.close(), on_confirm()),
                ).props("color=negative")
        dialog.open()

    async def handle_upload(e) -> None:
        # Save uploaded file to temp
        try:
            suffix = Path(e.file.name).suffix.lower()
            if suffix not in SUPPORTED_EXTENSIONS:
                safe_notify(
                    f"Unsupported file type: {suffix}. "
                    f"Supported: {', '.join(SUPPORTED_EXTENSIONS)}",
                    type="negative",
                )
                return

            temp_name = f"import_{uuid.uuid4().hex[:8]}_{e.file.name}"
            temp_path = TEMP_DIR / temp_name
            TEMP_DIR.mkdir(exist_ok=True)
            content = await e.file.read()
            with open(temp_path, "wb") as f:
                f.write(content)
        except Exception as ex:
            safe_notify(f"Upload failed: {ex}", type="negative")
            return

        # Run extraction
        try:
            raw = extract(temp_path)
        except ExtractionError as ex:
            safe_notify(f"Extraction failed: {ex}", type="negative")
            return

        if not raw.strip():
            safe_notify(
                "No text could be extracted from this file. "
                "It may be a scanned PDF or an image-only document.",
                type="warning",
            )
            return

        state["raw_extraction"] = raw
        state["source_name"] = e.file.name
        update_status(f"Extracted {len(raw):,} chars from {e.file.name}.", "positive")

        # Reset view toggle to the cleaned view on a new upload
        if view_toggle is not None:
            try:
                view_toggle.value = "cleaned"
            except RuntimeError:
                pass

        # PDF extraction breaks every visual line into its own line. Reflow is
        # left to the user (or the LLM) so a table of contents is not merged
        # into a single paragraph before junk stripping runs.

        # Auto-run cleanup once
        do_reclean()

        # Reveal review area
        if review_card is not None:
            try:
                review_card.visible = True
            except RuntimeError:
                pass
        if action_row is not None:
            try:
                action_row.visible = True
            except RuntimeError:
                pass

    def do_save() -> None:
        if text_area is None:
            return
        try:
            text = text_area.value or ""
        except RuntimeError:
            return
        if not text.strip():
            safe_notify("Nothing to save — review pane is empty.", type="warning")
            return
        if state["source_name"] is None:
            safe_notify("No source file recorded. Upload first.", type="warning")
            return

        base_name = _sanitise_filename(Path(state["source_name"]).stem)
        BOOKS_DIR.mkdir(exist_ok=True)
        target = _next_available_path(BOOKS_DIR, base_name)
        try:
            target.write_text(text, encoding="utf-8")
        except OSError as ex:
            safe_notify(f"Save failed: {ex}", type="negative")
            return
        safe_notify(f"Saved to books/{target.name}", type="positive")
        update_status(f"Saved to books/{target.name} ({len(text):,} chars).", "positive")

    def do_discard() -> None:
        state["raw_extraction"] = ""
        state["source_name"] = None
        state["dirty"] = False
        state["last_programmatic"] = ""
        state["pre_llm_text"] = None
        if text_area is not None:
            try:
                text_area.value = ""
            except RuntimeError:
                pass
        if instructions_input is not None:
            try:
                instructions_input.value = ""
            except RuntimeError:
                pass
        if review_card is not None:
            try:
                review_card.visible = False
            except RuntimeError:
                pass
        if action_row is not None:
            try:
                action_row.visible = False
            except RuntimeError:
                pass
            update_status("Discarded. Ready for a new file.", "info")

    def undo_llm() -> None:
        pre = state.get("pre_llm_text")
        if pre is None:
            return
        set_textarea_programmatically(pre)
        state["pre_llm_text"] = None
        update_status("Reverted Smart Cleanup.", "info")

    def _update_prompt_preview() -> None:
        if preview_label is None:
            return
        try:
            from bookforge.llm.prompts import build_system_prompt
            instructions = instructions_input.value if instructions_input else ""
            composed = build_system_prompt(instructions)
            preview_label.set_text(composed)
        except RuntimeError:
            pass

    def list_saved_files() -> list[Path]:
        if not BOOKS_DIR.exists():
            return []
        return sorted(BOOKS_DIR.glob("*.txt"), key=lambda p: p.name.lower())

    def load_saved(name: str) -> None:
        path = BOOKS_DIR / name
        if not path.exists():
            safe_notify(f"File not found: {name}", type="negative")
            return
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as ex:
            safe_notify(f"Load failed: {ex}", type="negative")
            return
        state["raw_extraction"] = text
        state["source_name"] = name
        set_textarea_programmatically(text)
        if view_toggle is not None:
            try:
                view_toggle.value = "cleaned"
            except RuntimeError:
                pass
        if review_card is not None:
            try:
                review_card.visible = True
            except RuntimeError:
                pass
        if action_row is not None:
            try:
                action_row.visible = True
            except RuntimeError:
                pass
        update_status(f"Loaded {name} ({len(text):,} chars).", "positive")
        safe_notify(f"Loaded {name}", type="positive")

    def delete_saved(name: str) -> None:
        path = BOOKS_DIR / name
        try:
            path.unlink(missing_ok=True)
        except OSError as ex:
            safe_notify(f"Delete failed: {ex}", type="negative")
            return
        safe_notify(f"Deleted {name}", type="positive")
        refresh_saved_list()

    def refresh_saved_list() -> None:
        if saved_list is None:
            return
        try:
            saved_list.clear()
        except RuntimeError:
            return
        with saved_list:
            files = list_saved_files()
            if not files:
                ui.label("No saved books yet.").classes("text-caption text-grey")
                return
            for f in files:
                with ui.row().classes("items-center gap-2 w-full"):
                    ui.label(f.name).classes("text-caption font-mono")
                    ui.button(
                        "Load", icon="open_in_new",
                        on_click=lambda n=f.name: load_saved(n),
                    ).props("flat size=sm")
                    ui.button(
                        "Delete", icon="delete",
                        on_click=lambda n=f.name: delete_saved(n),
                    ).props("flat size=sm color=negative")

    # ---- UI ----
    with container:
        ui.label("🧹 Import & Prepare Text").classes("text-h5 q-mb-md")
        ui.markdown(
            "Turn any document into clean, TTS-ready prose. "
            "The cleaned text is saved to **books/** and appears in the New Project wizard."
        )

        # --- Saved books card ---
        with ui.card().classes("w-full q-mb-md"):
            ui.label("Saved Books").classes("text-h6")
            ui.markdown("_Reload or delete previously saved texts._")
            saved_list = ui.column().classes("w-full gap-1")
        refresh_saved_list()

        # --- Upload card ---
        with ui.card().classes("w-full q-mb-md"):
            ui.label("1. Upload a document").classes("text-h6")
            ui.markdown("Supported formats: " + ", ".join(f"`{e}`" for e in SUPPORTED_EXTENSIONS))
            ui.upload(
                label="Drag a file here, or select",
                on_upload=handle_upload,
                auto_upload=True,
            ).classes("w-full")

        # --- Cleanup options card ---
        with ui.card().classes("w-full q-mb-md"):
            ui.label("2. Cleanup options").classes("text-h6")
            ui.markdown("_Defaults are a good starting point. Adjust and click Re-Clean to apply._")

            enabled_defaults = default_enabled_keys()
            rules = all_rules()
            tier1 = [r for r in rules if r.tier == 1]
            tier2 = [r for r in rules if r.tier == 2]

            with ui.expansion("Tier 1 — Cosmetic fixes", value=True).classes("w-full"):
                for rule in tier1:
                    cb = ui.checkbox(rule.label, value=rule.key in enabled_defaults)
                    with cb:
                        ui.tooltip(rule.description)
                    rule_checkboxes[rule.key] = cb

            with ui.expansion("Tier 2 — Structural fixes", value=True).classes("w-full"):
                for rule in tier2:
                    cb = ui.checkbox(rule.label, value=rule.key in enabled_defaults)
                    with cb:
                        ui.tooltip(rule.description)
                    rule_checkboxes[rule.key] = cb

        # --- Instructions card (optional, for Smart Cleanup) ---
        with ui.card().classes("w-full q-mb-md"):
            ui.label("Smart Cleanup instructions (optional)").classes("text-h6")
            ui.markdown(
                "_Tell the model what to look for. Leave blank for generic cleanup. "
                "Examples: 'remove running headers and page numbers', "
                "'strip stage directions and time markers', "
                "'remove footnotes but keep the bibliography'._"
            )
            ui.label("Document Type").classes("text-subtitle2")
            doc_type_select = ui.select(
                options={
                    "Generic": "Generic / Unknown",
                    "Academic": "Academic Paper",
                    "Fiction": "Novel / Fiction",
                    "Script": "Rehearsal Script"
                },
                value="Generic",
            ).classes("w-full q-mb-sm")
            doc_type_select.on_value_change(
                lambda e: apply_document_presets(e.value)
            )
            instructions_input = ui.textarea(
                placeholder="Leave blank for default behavior.",
            ).props("rows=3 outlined").classes("w-full")
            instructions_input.on_value_change(lambda _: _update_prompt_preview())

            with ui.expansion("Preview composed prompt", icon="preview") as preview_expansion:
                preview_label = ui.label("").classes(
                    "text-caption font-mono whitespace-pre-line"
                )

        # Call once so initial state shows
        _update_prompt_preview()

        # --- Progress area (hidden by default) ---
        progress_area = ui.column().classes("w-full q-mb-md")
        progress_area.visible = False
        with progress_area:
            progress_label = ui.label("Preparing...").classes("text-caption")
            progress_bar = ui.linear_progress(value=0.0).props(
                "size=15px color=primary rounded"
            )

        # --- Action row (hidden until upload) ---
        with ui.row().classes("q-mb-md gap-2") as action_row:
            action_row.visible = False
            ui.button("Re-Clean", on_click=lambda: confirm_if_dirty("re-clean", do_reclean)).props(
                "color=primary"
            )
            ui.button(
                "Reset to extraction", on_click=lambda: confirm_if_dirty("reset", do_reset)
            ).props("flat")
            smart_btn = ui.button("Smart Cleanup", on_click=smart_cleanup).props("color=secondary")
            with smart_btn:
                ui.tooltip(
                    "Run a local LLM pass to identify remaining artifacts "
                    "(running headers, metadata, boilerplate). Proposed changes "
                    "are shown for review before being applied. First run "
                    "downloads the model (~2 GB)."
                )

        # --- Review card (hidden until upload) ---
        with ui.card().classes("w-full q-mb-md") as review_card:
            review_card.visible = False
            ui.label("3. Review & edit").classes("text-h6")
            ui.markdown("_Edit freely. Your manual changes are what gets saved._")
            view_toggle = ui.toggle(
                {"cleaned": "View Cleaned", "original": "View Original"}
            ).props("no-caps").classes("q-mb-sm")
            view_toggle.on_value_change(on_view_toggle)
            text_area = ui.textarea().props("rows=30 outlined").classes("w-full font-mono")
            text_area.on_value_change(on_textarea_change)

        # --- Status label ---
        status_label = ui.label("Ready. Upload a document to begin.").classes(
            "text-caption text-grey"
        )

        # --- Save row (always present; hidden state managed via action_row) ---
        with ui.row().classes("q-mt-md gap-2"):
            ui.button("Save to books/", on_click=do_save).props("color=positive")
            undo_btn = ui.button("Undo Smart Cleanup", on_click=undo_llm)
            undo_btn.props("flat")
            undo_btn.visible = state.get("pre_llm_text") is not None
            ui.button("Discard", on_click=do_discard).props("flat")

    return container