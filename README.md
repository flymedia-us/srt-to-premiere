# Anything to Premiere Transcript

A local CLI (`captions.py`) for generating **Adobe Premiere Pro word-timed transcript JSON** and **standard SRT captions** from audio/video files or existing timestamped transcripts—with optional plain-text transcripts and text-edit alignment.

## Commands at a glance

| Command | What it does | Dependencies |
|---|---|---|
| `transcribe` | Transcribe one or more audio/video files locally into `.srt` + Premiere `.json` (and optionally `.txt`) | `uv sync` (or `pip install -r requirements.txt`) |
| `models` | Inspect locally cached Whisper models (Buzz, MacWhisper, Hugging Face, Whisper, project cache) and show the default engine/device | `uv sync` (optional; runs with `python3` too, though MLX detection needs the venv) |
| `to-premiere` | Convert an existing `.srt`, `.vtt`, frame-based timeline `.txt`, or `.json` file into Premiere transcript JSON (`from-srt` is a legacy alias) | Python 3 standard library only |
| `apply-edits` | Merge client corrections from an edited `.srt`, `.vtt`, timeline `.txt`, or plain `.txt` back into an original Premiere `.json` while preserving exact word-level timings | Python 3 standard library only |

Run `python3 captions.py <command> --help` (or `uv run captions.py <command> --help`) for any command's full flag list.

---

## Setup

### For local transcription (`transcribe`, `models`)

Requires **Python 3.14+** and [`uv`](https://docs.astral.sh/uv/):

```bash
uv sync
```

Alternatively, install into your own virtual environment with:

```bash
pip install -r requirements.txt
```

> **Tip:** Before running your first transcription, run `uv run captions.py models` to see which local Whisper models were already found (for example from Buzz or MacWhisper) and which engine/device will be selected.

### For conversion and edit-alignment only (`to-premiere`, `apply-edits`)

No installation is needed—just `python3` (standard library only).

---

## Quick start

```bash
# 1. Transcribe a video or audio file → creates interview.srt + interview.json next to the input
uv run captions.py transcribe "/path/to/interview.mp4"

# 2. Also export a readable plain-text transcript with paragraph breaks and no timestamps
uv run captions.py transcribe "/path/to/interview.mp4" --txt

# 3. Batch-transcribe multiple camera clips (supports MTS/M2TS with AC-3 audio directly)
uv run captions.py transcribe "/path/to/00089.MTS" "/path/to/00088.MTS" "/path/to/00087.MTS"

# 4. Write all outputs into a dedicated folder instead of next to the source media
uv run captions.py transcribe "/path/to/clip1.mov" "/path/to/clip2.mov" --txt -o "/path/to/exports"

# 5. Merge client corrections from an edited SRT (or TXT) back into your word-timed JSON
python3 captions.py apply-edits interview.json interview_client_corrected.srt --premiere-language de-de

# 6. Convert a standalone SRT, VTT, timeline export, or JSON file → Premiere transcript JSON
python3 captions.py to-premiere transcript.srt -o transcript.json

# 7. Check which cached models and GPU/CPU backend will be used
uv run captions.py models
```

---

## Common end-to-end workflow: Transcribe → Client review → Premiere Pro

This is the standard workflow when a client needs to proofread or fix spelling, names, or dialect-to-standard-language wording (for example, Swiss German → High German) before bringing captions/transcripts into Premiere:

1. **Transcribe the source clip** (generates both `interview.json` with exact word timings and `interview.srt` for review; add `--txt` if the client prefers plain text without timecodes):
   ```bash
   uv run captions.py transcribe "/path/to/interview.mp4" --txt
   ```
   *(For Swiss German, see the Swiss German example under `transcribe` below.)*
2. **Send `interview.srt` (or `interview.txt`) to the client** and keep `interview.json` safe as your timing master.
3. **Merge the client's corrections back into `interview.json`'s word timings** using `apply-edits` (works with corrected `.srt`, `_client.txt`, `.vtt`, timeline `.txt`, or plain `.txt`—cue numbers and timestamps are stripped automatically):
   ```bash
   python3 captions.py apply-edits interview.json client_corrected.srt
   ```
   - This writes `interview_updated.json` next to `interview.json` (pass `-o final.json` to choose a custom path, `--premiere-language de-de` to set/fix the Premiere language tag, or `--srt` to also regenerate a clean `.srt`).
   - **Don't have the original `interview.json`?** You have two options:
     - **Quickest:** Convert the corrected `.srt` directly with `python3 captions.py to-premiere client_corrected.srt -o final.json --premiere-language de-de` (word timings are evenly estimated inside each cue).
     - **Exact word timings:** Re-run `transcribe` on the original audio/video to recreate `interview.json`, then run `apply-edits interview.json client_corrected.srt`.
4. **Import `interview_updated.json` into Premiere Pro** (see below).

---

## Importing into Adobe Premiere Pro

### Option A: Import as a word-timed transcript (`.json`)

1. Open your clip or sequence in Premiere Pro and open **Window → Text** (the **Transcript** tab).
2. Click the **`•••`** menu in the top-right corner of the Transcript panel.
3. Choose **Import → Import corrected transcript** (or **Import transcript**, depending on your Premiere version) and select the generated `.json` file.
4. Once imported, you can search text, do text-based editing, or click **Create captions** to generate timed caption tracks directly from the word-timed transcript.

### Option B: Import as captions (`.srt`)

Drag the generated `.srt` file into the Project panel (or use **Window → Text → Captions → Import captions from file**) and drop it onto a caption track in your timeline.

---

## `transcribe`

```bash
uv run captions.py transcribe INPUT_AUDIO_OR_VIDEO [MORE_INPUTS ...] [--txt] [-o OUTPUT]
```

The default model is **Whisper `large-v3-turbo`**, automatically reusing compatible cached weights when available. Language detection is automatic, and the detected language populates Premiere's language metadata.

The command reads the audio stream directly from audio and video containers (MP4, MOV, MKV, WAV, MP3, MTS, M2TS including AC-3 audio, etc.—no manual transcoding needed) and transcribes once per file to produce:

- `<name>.srt`: standard numbered SRT captions grouped by sentence boundaries (at most 15 words per cue), rather than one cue per word.
- `<name>.json`: Premiere transcript JSON built directly from the engine's measured word timestamps (not derived from the `.srt`, and short words are not artificially padded).
- `<name>.txt` *(with `--txt`)*: clean plain text with blank lines between paragraphs and no timestamps, cue numbers, or speaker labels. Paragraphs break at pauses of at least 2 seconds or speaker changes; longer passages break at a sentence ending after 80 words, with a 120-word fallback for unpunctuated speech.
- `<name>_words.srt` *(with `--word-srt`)*: optional one-word-per-cue SRT with the same word timestamps.
- `<name>_client.txt` *(with `--client-txt`)*: optional legacy SRT-style text export.

### Batch processing and output paths

- Quote paths containing spaces.
- Outputs are written next to each input file by default.
- `-o exports/` writes all outputs to that directory using each input's basename.
- For a single input, `-o exports/custom.json` writes `exports/custom.json` and `exports/custom.srt` (plus `exports/custom.txt` when `--txt` is set). Multiple inputs require a directory for `-o`, not a `.json` filename.
- Files are processed sequentially in the order provided, with timestamps starting independently for each clip. Optional export flags (`--txt`, `--word-srt`, `--client-txt`) apply to every input.
- All inputs (including checking for audio tracks) and output paths are validated **before** loading models or transcribing.
- Existing output files stop the command unless `--overwrite` is passed. Duplicate output paths (such as two inputs with the same basename writing to a shared `-o` directory) are rejected even with `--overwrite`.
- If transcription fails for one clip in a batch, remaining clips are still processed and the command exits with status `2` after reporting failures.

### Reusing cached models & hardware acceleration

Before downloading anything, `transcribe` searches known **Buzz**, **MacWhisper**, **Whisper**, **Hugging Face**, and **project cache** directories for the **exact requested model**. A cached smaller model is never silently substituted for `large-v3-turbo`. Other applications' caches are read-only; Buzz and MacWhisper do not need to be running.

On **Apple Silicon**, cached Buzz/original Whisper `.pt` weights automatically run on the **Apple GPU via MLX**. On the first run, local weights are converted once to FP16 MLX format and saved into the project cache (~1.5 GiB for `large-v3-turbo`) with no model download; subsequent runs reuse that converted cache directly. MLX uses greedy decoding (`--beam-size 1`) and the official Whisper alignment heads for word timestamps; wording can differ slightly from beam-search decoding.

| Cached format | Engine | Requirements |
|---|---|---|
| Buzz / original Whisper `.pt` on Apple Silicon | MLX (Metal GPU) | Included in `uv sync`; one-time local conversion |
| MLX model directory | MLX (Metal GPU) | Included in `uv sync` on Apple Silicon |
| Buzz / original Whisper `.pt` on other platforms, or `--backend whisper` | Original Whisper (PyTorch) | Included in `uv sync` |
| Buzz / Hugging Face CTranslate2 directory | Faster Whisper | Included in `uv sync` |
| Buzz / MacWhisper whisper.cpp `.bin` (including quantized) | whisper.cpp | `whisper-cli` and `ffmpeg` on `PATH` (macOS: `brew install whisper-cpp ffmpeg`) |
| MacWhisper WhisperKit or whisper.cpp model | MacWhisper `mw` CLI | Install via MacWhisper Settings → Advanced → Command-Line Tool; word-timed JSON export requires MacWhisper Pro |

Engine selection order:

- **Apple Silicon:** `mlx` → `whisper-cpp` → `macwhisper` → `faster-whisper` → `whisper`
- **Other platforms:** `faster-whisper` → `whisper-cpp` → `whisper` → `macwhisper`

Additional notes:

- CUDA is used automatically when available; PyTorch and CTranslate2 engines fall back to CPU on CUDA errors.
- `--backend whisper` forces the original PyTorch engine (runs on CPU on macOS for word alignment).
- If no compatible cached model is found, Apple Silicon downloads original Whisper weights once and converts them locally for MLX; other platforms download Faster Whisper's format.
- If cached `.bin` weights exist but `whisper-cli` is missing, the command explains how to install `whisper-cli` instead of downloading duplicate weights.
- `--offline` permits local `.pt` → MLX conversion but forbids network downloads.
- MacWhisper's [official CLI](https://docs.macwhisper.com/article/57-macwhisper-command-line-tool) is queried only for installed local Whisper models (cloud model IDs are excluded). If an engine returns only segment timestamps, transcription fails cleanly instead of fabricating word timing.
- Cache discovery honors `BUZZ_MODEL_ROOT`, `HF_HUB_CACHE`, `HUGGINGFACE_HUB_CACHE`, `HF_HOME`, and `XDG_CACHE_HOME`. Buzz's macOS/Windows/Linux caches and both sandboxed and nonsandboxed MacWhisper locations are checked. The project download/conversion cache defaults to `~/.cache/srt-to-premiere/models` (or `$XDG_CACHE_HOME/srt-to-premiere/models`).

Inspect discovered models or point at custom model locations:

```bash
uv run captions.py models
uv run captions.py models --model large-v3-turbo
uv run captions.py transcribe video.mov --model-dir "/external/Buzz/models"
uv run captions.py transcribe video.mov --model "/external/custom-model.pt"
```

### `transcribe` options

| Option | Default | Description |
|---|---|---|
| `--model` | `large-v3-turbo` | Model name, CTranslate2 Hugging Face repository, local `.pt`/`.bin` file, or MLX/CTranslate2 directory |
| `--backend` | `auto` | `mlx`, `faster-whisper`, `whisper`, `whisper-cpp`, or `macwhisper` |
| `--language` | `auto` | Source language code, e.g. `en` or `de` |
| `--premiere-language` | Detected language | Override Premiere language metadata, e.g. `en-gb`, `de-de`, `pt-br`; unsupported source languages use `??-??` |
| `--device` | `auto` | `cpu`, `cuda` (PyTorch/CTranslate2), or `metal` (MLX/whisper.cpp) |
| `--compute-type` | `auto` | MLX: FP16; Faster Whisper: INT8 on CPU / FP16 on CUDA; original Whisper: FP32 on CPU / FP16 on CUDA |
| `--threads` | Engine default | CPU thread count |
| `--beam-size` | Engine default | `1` (greedy) for MLX; `5` for other engines (MLX does not support beam search) |
| `--prompt` | None | Optional vocabulary or context prompt |
| `--no-vad` | VAD enabled for Faster Whisper | Disable Faster Whisper's silence filtering |
| `--offline` | Off | Require a matching installed model and prohibit model downloads |
| `--model-dir` | Known caches | Add an extra model search root (repeatable) |
| `--cache-dir` | Project cache | Override the download/conversion cache directory |
| `--whisper-cpp-bin` / `--mw-bin` | `PATH` | Override the `whisper-cli` or `mw` executable path |
| `--txt` | Off | Also write a plain-text `.txt` with paragraph breaks and no timings |
| `--word-srt` | Off | Also write `_words.srt` with one cue per word (standard `.srt` is always written) |
| `--client-txt` | Off | Also write the legacy SRT-style `_client.txt` |
| `--speaker-name` | `Speaker 1` | Label for speech without speaker attribution |
| `-o` / `--output` | Next to each input | Output directory for a batch, or a `.json` filename for a single input |
| `--overwrite` | Off | Allow replacing existing output files |

Inference overrides (`--device`, `--compute-type`, `--prompt`, `--threads`, `--beam-size`, `--no-vad`) apply to the standalone engines; MacWhisper manages inference settings inside its app and rejects these overrides. Speaker diarization is not run (`mw` is invoked with `--no-speakers`).

### `transcribe` examples

```bash
# Reuse a cached model offline and generate SRT + Premiere JSON + plain TXT
uv run captions.py transcribe video.mp4 --offline --txt

# Also write a one-word-per-cue SRT alongside the standard SRT and JSON
uv run captions.py transcribe video.mp4 --offline --word-srt

# Explicitly use Faster Whisper with fast greedy decoding
uv run captions.py transcribe video.mp4 --backend faster-whisper --beam-size 1

# Swiss German fine-tuned model with a context prompt
uv run captions.py transcribe interview.mp3 \
  --model nebi/whisper-large-v3-turbo-swiss-german-ct2-int8 \
  --language de --prompt "Schweizerdeutsch. Transkription auf Hochdeutsch." \
  --client-txt
```

---

## `to-premiere`

Converts an existing timestamped transcript into Premiere Pro's transcript JSON format (no extra dependencies required). `from-srt` is kept as a legacy alias.

```bash
python3 captions.py to-premiere INPUT [-o OUTPUT.json]
```

### Supported input formats

- Standard SRT timestamps (`00:00:01,200 --> 00:00:03,400`)
- WebVTT-style millisecond timestamps (`00:00:01.200 --> 00:00:03.400`)
- Frame-based timeline timestamps (`00:00:01:12 - 00:00:03:05`)
- Premiere transcript JSON (`language`, `segments`, `speakers`, and word arrays)
- Simple JSON arrays or objects containing `start`/`startTime`, `end`/`endTime`, and `text`/`content`

### `to-premiere` options

| Option | Default | Description |
|---|---|---|
| `-o` / `--output` | `<input_stem>.json` next to input | Output `.json` file path or destination directory |
| `--premiere-language` | Input JSON language, or `en-us` | Premiere language metadata, e.g. `de-de` |
| `--fps` | Auto / `30` | Frame rate for `HH:MM:SS:FF` inputs (auto-detects `60` if any frame ≥ 30; pass `24`, `25`, etc. explicitly when needed) |
| `--overlap-policy` | `sequential` | `sequential` clips earlier cues at the later cue's start; `preserve` keeps overlapping timings unchanged |
| `--speaker-name` | `Speaker 1` | Speaker name for timestamped text without speaker labels |

### `to-premiere` examples

```bash
# Standard SRT
python3 captions.py to-premiere captions.srt -o transcript.json --premiere-language de-de

# Frame-based timeline export (30 fps)
python3 captions.py to-premiere timeline.txt -o transcript.json --fps 30 --premiere-language de-de

# European 25 fps timeline export
python3 captions.py to-premiere timeline.txt -o transcript.json --fps 25 --premiere-language de-de

# Normalize an existing Premiere JSON while preserving its language and speaker metadata
python3 captions.py to-premiere existing-transcript.json -o normalized.json
```

### How word-level timing and overlaps are handled

- **One word per SRT cue:** each word keeps its supplied start and end time, including short words and gaps. Numeric speech (e.g. `100`) is preserved and not confused with SRT cue numbers.
- **Zero-duration words:** words with identical start and end timestamps are retained in source order, and their count is reported. Adobe's [transcript schema](https://github.com/AdobeDocs/uxp-premiere-pro-samples/blob/main/sample-panels/premiere-api/assets/transcript_format_spec.json) permits zero-duration words and segments.
- **Several words per cue:** the cue's duration is distributed evenly across its words (estimated timing). True word-level accuracy requires a word-timed source or running `transcribe`.
- **Premiere transcript JSON:** existing word timings, confidence scores, tags, and speaker metadata are preserved (subject to `--overlap-policy`).
- **Speaker lines & normalization:** timeline lines like `Speaker 1` become speaker metadata rather than spoken text. Empty cues and reversed time ranges are dropped. With the default `sequential` policy, overlapping positive-duration cues clip the earlier cue at the later cue's start (if two start together, the later cue wins); zero-duration cues never clip other cues. Clips, dropped entries, and retained zero-duration words are reported when conversion finishes.

---

## Merging client corrections (`apply-edits`)

When a client or editor sends back a corrected transcript—whether as a **corrected `.srt`**, **legacy `_client.txt`**, **`.vtt`**, **frame-based timeline `.txt`**, or **plain `.txt`**—`apply-edits` strips any cue numbers, timecodes, speaker labels, and HTML tags, then fuzzy-aligns the corrected words onto your original Premiere `.json` so unchanged words keep their exact word-level timestamps.

```bash
python3 captions.py apply-edits ORIGINAL.json EDITED_FILE [-o OUTPUT.json] [--premiere-language CODE] [--srt]
```

### `apply-edits` options

| Option | Default | Description |
|---|---|---|
| `-o` / `--output` | `<original_stem>_updated.json` next to `ORIGINAL.json` | Output `.json` file path or destination directory |
| `--premiere-language` | Original JSON's `language` | Override Premiere language metadata (e.g. `de-de`—handy if older transcripts were tagged `en-us`) |
| `--srt` | Off | Also write a matching standard `.srt` next to the updated JSON |

### `apply-edits` examples

```bash
# Merge a client-corrected SRT into the original word-timed JSON (auto-strips SRT numbers/timecodes)
python3 captions.py apply-edits interview.json interview_corrected.srt

# Override Premiere language to German, save to a specific file, and also regenerate an .srt
python3 captions.py apply-edits interview.json interview_corrected.srt \
  --premiere-language de-de -o exports/interview_final.json --srt

# Merge edits from a plain-text file (e.g. generated with `transcribe --txt`)
python3 captions.py apply-edits interview.json interview_edited.txt
```

How timings are merged:

- **Cue-anchored alignment (for timestamped `.srt`/`.vtt`/timeline edits):** each edited cue is aligned against the original words inside its time window, so even heavy rewrites (such as Swiss German → High German) never bleed across silence gaps into neighboring cues. Emptied cues cleanly delete their original words, and extra blank lines from Google Docs/Word copy-pastes (even if cue number `1` was deleted) are handled automatically.
- **Unchanged words** keep their exact original start/duration timestamps while adopting the client's updated capitalization and punctuation (including updated sentence boundaries).
- **Replaced words** evenly share the exact time span of the original words they replaced.
- **Deleted words** are removed.
- **Inserted words** are placed cleanly into the surrounding silence gap without overlapping neighboring words.
- Original speaker metadata is preserved, and the command prints a summary (`unchanged`, `replaced`, `inserted`, `deleted`) so you can verify the alignment at a glance.

> **When to use `apply-edits` vs `to-premiere`:**
> - Use **`apply-edits`** whenever you have the original word-timed `.json` + a client-edited `.srt`/`.txt` → **keeps exact per-word timings**.
> - Use **`to-premiere`** when you *only* have a standalone `.srt`/`.vtt`/timeline file (no original `.json`) → **estimates word timings evenly within each cue**.

---

## Project layout

| File | Purpose |
|---|---|
| `captions.py` | Main CLI entry point (`transcribe`, `models`, `to-premiere` / `from-srt`, `apply-edits`) |
| `transcribe_cli.py` | Argument parsing, batch validation, model listing, and export orchestration |
| `transcription.py` | Transcription engines (`faster-whisper`, `openai-whisper`, `whisper.cpp`, MacWhisper) and `.json`/`.srt`/`.txt` rendering |
| `mlx_backend.py` | Apple Silicon MLX inference and one-time local `.pt` → MLX weight conversion |
| `model_cache.py` | Local model discovery across Buzz, MacWhisper, Whisper, Hugging Face, and project caches |
| `transcript_io.py` | Standalone parser/normalizer for SRT, VTT, frame-based timeline text, and JSON → Premiere JSON |
| `test_transcript_io.py` | Unit tests for transcript parsing, overlap handling, and Premiere JSON conversion |
| `test_transcription.py` | Unit tests for model cache discovery, CLI batch safety, and backend integration |

---

## Tests

Run the full test suite (including MTS/AC-3 audio decoding and NumPy tests) via `uv`:

```bash
uv run python -m unittest discover -v
```

Or run the standard-library regression tests without `uv`:

```bash
python3 -m unittest discover -v
```
