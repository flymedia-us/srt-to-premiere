"""CLI for cached-model discovery and audio/video-to-Premiere transcription."""

import argparse
import json
from pathlib import Path
import subprocess
import sys
import time

from model_cache import (BACKENDS, DEFAULT_MODEL, MODEL_NAMES, cache_roots, discover_models,
                         macwhisper_models, model_cache_dir, resolve_model)
from transcription import PREMIERE_LANGUAGES, premiere_transcript, render_srt, render_txt, transcribe, validate_media


def _model_options(parser):
    parser.add_argument("--model-dir", action="append", default=[], help="Additional model cache root; can be repeated")
    parser.add_argument("--cache-dir", type=Path, default=model_cache_dir(), help="Download cache directory")
    parser.add_argument("--mw-bin", help="Path to MacWhisper's mw CLI")


def cmd_models(args):
    parser = argparse.ArgumentParser(prog="captions.py models", description="List reusable installed Whisper models")
    parser.add_argument("--model", help="Filter by model name or Hugging Face repository")
    _model_options(parser)
    opts = parser.parse_args(args)
    roots = cache_roots([str(opts.cache_dir)] + opts.model_dir)
    app_models = macwhisper_models(opts.mw_bin)
    found = []
    for name in [opts.model] if opts.model else MODEL_NAMES:
        found.extend(discover_models(name, roots, app_models))
    if not found:
        print("No compatible cached models found.")
    else:
        print(f"Cached model files ({len(found)}):\n")
    formats = {"whisper": "Original Whisper / PyTorch (.pt)", "mlx": "Apple MLX",
               "faster-whisper": "CTranslate2", "whisper-cpp": "whisper.cpp (GGML)",
               "macwhisper": "MacWhisper app engine"}
    for source in found:
        location = Path(source.location)
        weight_files = [location] if location.is_file() else [location / filename for filename in
                        ("weights.safetensors", "weights.npz", "model.bin") if (location / filename).is_file()]
        size = f" ({sum(path.stat().st_size for path in weight_files) / 1024 ** 3:.2f} GiB)" if weight_files else ""
        print(f"  Model:  {source.name}\n  From:   {source.origin}\n  Format: {formats[source.backend]}{size}\n  Path:   {source.location}\n")
    try:
        selected = resolve_model(opts.model or DEFAULT_MODEL, roots=roots, app_models=app_models)
        print(f"Default selection: {selected.name} → {selected.backend}"
              f" ({'reuse cached weights' if selected.cached else 'download on first use'})")
        if selected.backend == "mlx":
            print("Device: Apple GPU (Metal). Cached .pt weights are converted locally once; no model redownload.")
        elif selected.backend == "whisper":
            print("Device: CPU on macOS; CPU/CUDA elsewhere. Use --backend whisper to select this engine explicitly.")
        elif selected.backend == "faster-whisper":
            print("Device: CPU (INT8) or NVIDIA GPU (CUDA), selected automatically.")
        elif selected.backend == "whisper-cpp":
            print("Device: Metal on supported Macs; CPU elsewhere.")
    except ValueError as error:
        print(f"Default selection unavailable: {error}")


def _export_paths(output, opts):
    outputs = [output, output.with_suffix(".srt")]
    if opts.txt:
        outputs.append(output.with_suffix(".txt"))
    if opts.word_srt:
        outputs.append(output.with_name(output.stem + "_words.srt"))
    if opts.client_txt:
        outputs.append(output.with_name(output.stem + "_client.txt"))
    return outputs


def _write_exports(output, data, opts):
    exports = [(output, json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n"),
               (output.with_suffix(".srt"), render_srt(data, word_level=False))]
    if opts.txt:
        exports.append((output.with_suffix(".txt"), render_txt(data)))
    if opts.word_srt:
        exports.append((output.with_name(output.stem + "_words.srt"), render_srt(data)))
    if opts.client_txt:
        exports.append((output.with_name(output.stem + "_client.txt"), render_srt(data, word_level=False)))
    for target, content in exports:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")


def cmd_transcribe(args):
    parser = argparse.ArgumentParser(prog="captions.py transcribe", description="Transcribe audio or video to standard SRT and word-timed Premiere JSON, with optional plain-text TXT")
    parser.add_argument("media", nargs="+", help="One or more audio or video files (MTS, M2TS, MP4, MOV, MKV, WAV, MP3, etc.)")
    parser.add_argument("--model", default=DEFAULT_MODEL, help="Model name, Hugging Face repository, or local model path (default: large-v3-turbo)")
    parser.add_argument("--backend", choices=BACKENDS, default="auto", help="Inference engine (default: auto, reuse compatible caches first)")
    parser.add_argument("--language", default="auto", help="Whisper language code, or auto (default)")
    parser.add_argument("--premiere-language", help="Override Premiere language metadata; default is the detected language")
    parser.add_argument("--device", choices=("auto", "cpu", "cuda", "metal"), default="auto")
    parser.add_argument("--compute-type", default="auto", help="auto, int8 (faster-whisper), float16, float32, etc.")
    parser.add_argument("--prompt", help="Optional transcription vocabulary/context prompt")
    parser.add_argument("--threads", type=int, default=0, help="CPU threads (0: engine default)")
    parser.add_argument("--beam-size", type=int, help="Decoding beam size (default: 1 for MLX, 5 for other engines)")
    parser.add_argument("--no-vad", action="store_true", help="Disable faster-whisper voice activity filtering")
    parser.add_argument("--offline", action="store_true", help="Use cached models only; never download")
    parser.add_argument("--whisper-cpp-bin", help="Path to whisper-cli")
    parser.add_argument("--speaker-name", default="Speaker 1")
    parser.add_argument("--txt", action="store_true", help="Also write a plain-text .txt with paragraph breaks and no timings")
    parser.add_argument("--word-srt", action="store_true", help="Also write a separate _words.srt with one cue per word")
    parser.add_argument("--client-txt", action="store_true", help="Also write the legacy SRT-style client TXT")
    parser.add_argument("--overwrite", action="store_true", help="Replace existing output files")
    parser.add_argument("-o", "--output", help="Output directory, or JSON path for a single input (default: next to each input)")
    _model_options(parser)
    opts = parser.parse_args(args)
    try:
        started = time.monotonic()
        if opts.threads < 0 or (opts.beam_size is not None and opts.beam_size < 1):
            raise ValueError("--threads must be nonnegative and --beam-size must be positive")
        if opts.premiere_language and opts.premiere_language not in PREMIERE_LANGUAGES:
            raise ValueError(f"Unsupported Premiere language code: {opts.premiere_language}")
        inputs = [Path(name.replace("comappleCloudDocs", "com~apple~CloudDocs")).expanduser().resolve()
                  for name in opts.media]
        input_paths = set(inputs)
        target = None
        if opts.output:
            target = Path(opts.output.replace("comappleCloudDocs", "com~apple~CloudDocs")).expanduser()
            if len(inputs) > 1 and target.suffix.lower() == ".json" and not target.is_dir():
                raise ValueError("With multiple inputs, --output must be a directory, not a JSON filename")
            if target.exists() and not target.is_dir() and target.suffix.lower() != ".json":
                raise ValueError(f"Output directory is a file: {target}")
        jobs = []
        planned_outputs = set()
        for media in inputs:
            if not media.is_file():
                raise ValueError(f"Media file not found: {media}")
            if target is None:
                output = media.with_suffix(".json")
            else:
                output = target if target.suffix.lower() == ".json" and not target.is_dir() else target / f"{media.stem}.json"
            outputs = _export_paths(output, opts)
            for export in outputs:
                resolved = export.resolve()
                if resolved in input_paths:
                    raise ValueError("Output cannot overwrite the input media file")
                if resolved in planned_outputs:
                    raise ValueError(f"Multiple inputs would write the same output: {export}. Use distinct input basenames or separate output directories.")
                planned_outputs.add(resolved)
                if export.is_dir():
                    raise ValueError(f"Output is a directory: {export}")
                if export.exists() and not opts.overwrite:
                    raise ValueError(f"Output already exists: {export}. Use --overwrite to replace it.")
            jobs.append((media, output, outputs))
        # Check the entire batch before downloading/loading models or writing exports.
        for media in inputs:
            validate_media(media)
        roots = cache_roots([str(opts.cache_dir.expanduser())] + opts.model_dir)
        app_models = macwhisper_models(opts.mw_bin) if opts.backend in ("auto", "macwhisper") else []
        source = resolve_model(opts.model, opts.backend, offline=opts.offline, roots=roots,
                               cpp_executable=opts.whisper_cpp_bin, app_models=app_models, device=opts.device)
        print(f"{'Reusing' if source.cached else 'Downloading'} {source.name} ({source.backend}, {source.origin}): {source.location}", flush=True)
        failures = 0
        for index, (media, output, outputs) in enumerate(jobs, 1):
            file_started = time.monotonic()
            print(f"Transcribing [{index}/{len(jobs)}] {media}", flush=True)
            try:
                result = transcribe(source, media, language=None if opts.language == "auto" else opts.language,
                                    prompt=opts.prompt, device=opts.device, compute_type=opts.compute_type,
                                    threads=opts.threads, beam_size=opts.beam_size, vad=not opts.no_vad,
                                    cache_dir=opts.cache_dir.expanduser(), offline=opts.offline,
                                    cpp_executable=opts.whisper_cpp_bin, mw_executable=opts.mw_bin)
                data = premiere_transcript(result, opts.premiere_language, opts.speaker_name)
                _write_exports(output, data, opts)
                count = sum(len(segment["words"]) for segment in data["segments"])
                print(f"Wrote {output} ({count} words, language={data['language']}, {time.monotonic() - file_started:.1f}s)")
                for export in outputs[1:]:
                    print(f"Wrote {export}")
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
                print(f"Error transcribing {media}: {error}", file=sys.stderr)
                failures += 1
        if len(jobs) > 1:
            print(f"Finished: {len(jobs) - failures}/{len(jobs)} files succeeded, {failures} failed ({time.monotonic() - started:.1f}s total)")
        if failures:
            sys.exit(2)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"Error: {error}", file=sys.stderr)
        sys.exit(2)
