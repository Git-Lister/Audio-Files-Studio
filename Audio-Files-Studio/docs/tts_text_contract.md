# TTS Text Ingestion Contract

This document is the **contract between the text pipeline and the TTS engines**.
Every stage that produces text destined for synthesis must obey it. It exists
because the engines do not read documents: they read a flat stream of characters
or phonemes, and they cannot see paragraph breaks, headings, or page structure.

Scope: `text_extract/cleanup.py` (rules + `apply_llm_verdicts`),
`process/cleaner.py`, `process/chunker.py`, `ui/views/import_prepare.py` (save),
and the backends in `tts/`.

## F5-TTS (Baseline)

| Property | Behaviour | Evidence |
|---|---|---|
| Tokenizer | Character-level, trained on Emilia | UNVERIFIED locally (`f5_tts` not installed); upstream architecture |
| Punctuation | `.`, `,`, `...` drive pauses and prosody | Same caveat; punctuation is the *only* pacing signal passed to `infer()` |
| Em dash (`--`) | Preserved by `cleaner.py`, never rewritten | `cleaner.py:36-42` only normalises quotes/spacing; no dash rule. Whether F5 uses it for prosody is **UNVERIFIED** |
| Structure | Ignores `\n\n` entirely | `f5.py:52-63` passes `chunk.text` verbatim to `F5TTS.infer(gen_text=...)` |
| Markdown (`#`) | Out-of-vocabulary; dropped or glitched, never spoken as "hash" | Char-level tokenizer has no `#` token |
| Digits | Must already be words | `cleaner.py:45-53` (`inflect`), abbreviations `:56-74`, ellipsis `:76-80` |

`f5.py` performs **no** text preprocessing of its own. Whatever reaches
`chunk.text` is what the model sees.

## StyleTTS2 (Comparator)

| Property | Behaviour | Evidence |
|---|---|---|
| Tokenizer | Phoneme-level | `styletts2.py:30-35` |
| Phonemizer | `phoneme_converter="gruut"` | `styletts2.py:34` |
| Punctuation | Preserved through phonemisation, used for prosody | `styletts2.py:50-54` passes raw `chunk.text` |
| Structure | Ignores newlines and markdown | No structural handling in the backend |
| Digits | Raw digits phonemise unreliably -> must be words | Same `cleaner.py` step as F5 |

**Correction to the common assumption:** the image installs `espeak-ng` and
`phonemizer` (`Dockerfile:27-28`), but *this* StyleTTS2 package is configured
with **gruut**, not eSpeak. eSpeak is a fallback dependency, not the active
phonemiser for this backend.

## Design Implications (The Contract)

1. **No Markdown.** No stage may emit `#`, `##`, `*`, or other markup into
   synthesised text.
   - Current violation: `cleanup.py:338`, `:346`, `:578-580` insert `# ` into
     the book text.
   - `sanitize.py:22` can strip heading markers, but **`sanitise_for_tts()` is
     not called anywhere in `src/`** (no call sites). The guard exists as dead
     code, so markdown currently reaches the backends unchecked.
2. **Punctuation is prosody.** Never delete `.`, `,`, `?`, `!`, `...`, or
   dialogue quotes as "noise". `cleaner.py:76-80` normalises ellipses to `...`
   (prosody-preserving) and must stay that way.
3. **Structural pauses are a pipeline responsibility.** Because TTS ignores
   newlines, a chapter heading or paragraph break can only become silence if
   the pipeline creates it. Today it does not:
   - `chunker.py:60` splits on `\n\n` but `:94-105` flattens paragraphs into
     one sentence stream and discards the boundaries.
   - `audio/concat.py:15-90` concatenates chunk WAVs with no inserted silence.
   - Net effect: a heading is read inline, immediately followed by the first
     body sentence (`"Chapter One It was the best of times"`).
4. **One chunk = one inference.** `chunk_chapter` sizes chunks by estimated
   duration (`chunker.py:33-38`, `target_chunk_secs` default `30` at
   `config.py:23`), not by character count. A single sentence longer than the
   target is never split (`chunker.py:100` guards on `current_sentences`), so an
   oversized chunk is legal today. Contract: caps must be enforced in
   characters/sentences, not only in estimated seconds.
5. **Digits and abbreviations are expanded before chunking**, so no backend ever
   sees `42`, `Dr.`, or `etc.`. This is the one contract point already enforced
   everywhere (`incremental_processor.prepare_text` -> `clean_text`).
6. **Chapter titles are content, not markup.** If a title should be a separate
   clip, the chunker must emit it as its own `Chunk`; a `#` prefix cannot do
   that job for any current backend.

## Enforcement Status

| Rule | Enforced? | Where |
|---|---|---|
| Digits -> words | Yes | `cleaner.py:45-53` |
| Abbreviations -> words | Yes | `cleaner.py:56-74` |
| No markdown reaches TTS | **No** | sanitizer not wired (`sanitize.py` unused) |
| Paragraph break -> audible pause | **No** | `chunker.py` discards, `concat.py` adds no silence |
| Chapter title as standalone clip | **No** | merged into first chunk |
| Hard max chunk length | **No** | duration estimate only |
| Sentence boundary preserved when chunking | Yes | `chunker.py:41-49`, `:94-105` |

## Open Questions

- Does F5 actually treat `--` and `...` as prosody, or only `.`/`,`? Requires a
  listening A/B on the golden baseline before any change.
- Should heading pauses come from a dedicated silent chunk (deterministic) or
  from a punctuation marker in the text (model-dependent)?
- Is `sanitise_for_tts()` intended to run per-backend or once at chunk creation?
  Wiring it globally would change the F5 golden baseline; A/B required.
