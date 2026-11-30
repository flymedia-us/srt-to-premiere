"""
captions.py — unified caption and Premiere Pro transcript tool

Commands:
  transcribe  <audio-or-video> [more-files ...] [--txt] [--model large-v3-turbo]
  models      [--model large-v3-turbo]
  to-premiere <transcript.srt|timeline.txt|transcript.json>
  apply-edits <original.json> <edited.srt|edited.txt> [-o OUTPUT] [--premiere-language de-de]

Run `captions.py <command> --help` for command-specific options.
"""

import difflib
import json
import os
import re
import sys
import uuid
from pathlib import Path

from transcript_io import Cue, apply_edits, convert_cues, convert_file, parse_srt

# Dynamically locate and load CUDA/cuDNN DLLs on Windows (from nvidia-* pip packages)
if os.name == "nt":
    import site
    try:
        site_dirs = sys.path + site.getsitepackages() + [site.getusersitepackages()]
    except Exception:
        site_dirs = sys.path
    seen_dirs = set()
    for s_dir in site_dirs:
        if not s_dir or s_dir in seen_dirs:
            continue
        seen_dirs.add(s_dir)
        for pkg in ["cublas", "cudnn"]:
            cuda_path = os.path.join(s_dir, "nvidia", pkg, "bin")
            if os.path.exists(cuda_path):
                try:
                    os.add_dll_directory(cuda_path)
                except Exception:
                    pass


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

def seconds_to_hms(seconds):
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    return f"{h}:{m:02d}:{s:02d}"


def seconds_to_srt_timestamp(seconds):
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    ms = int((seconds % 1) * 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def fix_icloud_path(path):
    if "comappleCloudDocs" in path:
        return path.replace("comappleCloudDocs", "com~apple~CloudDocs")
    return path


def make_word_obj(text, start, duration, confidence=1.0):
    is_eos = text.rstrip().endswith(('.', '?', '!', ','))
    return {
        "confidence": round(confidence, 3),
        "duration": round(max(duration, 0.08), 3),
        "eos": is_eos,
        "start": round(start, 3),
        "tags": [],
        "text": text,
        "type": "word",
    }


def words_to_segments(words, speaker_id, premiere_language="en-us"):
    """Group a flat word list into Premiere segments (max 15 words or EOS)."""
    segments = []
    current = []
    segment_start = 0.0

    for word in words:
        if not current:
            segment_start = word["start"]
        current.append(word)
        if word["eos"] or len(current) >= 15:
            seg_end = current[-1]["start"] + current[-1]["duration"]
            segments.append({
                "duration": round(seg_end - segment_start, 3),
                "language": premiere_language,
                "speaker": speaker_id,
                "start": round(segment_start, 3),
                "words": current,
            })
            current = []

    if current:
        seg_end = current[-1]["start"] + current[-1]["duration"]
        segments.append({
            "duration": round(seg_end - segment_start, 3),
            "language": premiere_language,
            "speaker": speaker_id,
            "start": round(segment_start, 3),
            "words": current,
        })

    return segments


def write_premiere_json(segments, speaker_id, premiere_language, output_path):
    data = {
        "language": premiere_language,
        "segments": segments,
        "speakers": [{"id": speaker_id, "name": "Speaker 1"}],
    }
    try:
        with open(output_path, "w", encoding="utf-8") as f:
            json.dump(data, f, separators=(",", ":"))
        return output_path
    except PermissionError:
        fallback_path = os.path.basename(output_path)
        print(f"Warning: Permission denied for {output_path}. Saving to current directory as {fallback_path}")
        with open(fallback_path, "w", encoding="utf-8") as f:
            json.dump(data, f, separators=(",", ":"))
        return fallback_path


# ---------------------------------------------------------------------------
# transcribe
# ---------------------------------------------------------------------------

def cmd_transcribe(args):
    from transcribe_cli import cmd_transcribe as transcribe
    transcribe(args)


def cmd_models(args):
    from transcribe_cli import cmd_models as models
    models(args)


# ---------------------------------------------------------------------------
# apply-edits
# ---------------------------------------------------------------------------

def normalize(word):
    """Strip punctuation and lowercase for fuzzy alignment."""
    return re.sub(r"[^\w]", "", word.lower())


def cmd_apply_edits(args):
    import argparse

    parser = argparse.ArgumentParser(
        prog="captions.py apply-edits",
        description="Merge client corrections from an edited SRT, VTT, timeline TXT, or plain TXT into an original Premiere JSON while keeping word-level timings.",
    )
    parser.add_argument("json_file", help="Original Premiere JSON (with word timings)")
    parser.add_argument("edited_file", help="Client-corrected SRT, VTT, timeline TXT, or plain TXT file")
    parser.add_argument("-o", "--output", help="Output JSON path or directory (default: <original>_updated.json)")
    parser.add_argument(
        "--premiere-language",
        default=None,
        help="Override Premiere language metadata, e.g. de-de (default: keep original JSON's language)",
    )
    parser.add_argument(
        "--srt",
        action="store_true",
        help="Also write a matching standard .srt file next to the updated JSON",
    )
    opts = parser.parse_args(args)

    json_path = Path(fix_icloud_path(opts.json_file))
    edited_path = Path(fix_icloud_path(opts.edited_file))

    if opts.output:
        requested_output = Path(fix_icloud_path(opts.output))
        is_directory = requested_output.is_dir() or opts.output.endswith(os.sep)
        default_name = json_path.name if json_path.stem.endswith("_updated") else f"{json_path.stem}_updated.json"
        out_path = requested_output / default_name if is_directory else requested_output
    else:
        out_path = (json_path if json_path.stem.endswith("_updated")
                    else json_path.with_name(f"{json_path.stem}_updated.json"))

    try:
        original_data = json.loads(json_path.read_text(encoding="utf-8-sig"))
        edited_content = edited_path.read_text(encoding="utf-8-sig")
        updated_data, report = apply_edits(original_data, edited_content, language=opts.premiere_language)
    except (OSError, ValueError, json.JSONDecodeError) as error:
        print(f"Error: {error}", file=sys.stderr)
        sys.exit(2)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    rendered_json = json.dumps(updated_data, ensure_ascii=False, indent=2) + "\n"
    try:
        out_path.write_text(rendered_json, encoding="utf-8")
        final_path = out_path
    except PermissionError:
        final_path = Path(out_path.name)
        print(f"Warning: Permission denied for {out_path}. Saving to current directory as {final_path}")
        final_path.write_text(rendered_json, encoding="utf-8")

    print(
        f"Wrote {final_path} "
        f"(input={report.format_name}, {report.words_total} words, {len(updated_data['segments'])} segments; "
        f"{report.words_unchanged} unchanged, {report.words_replaced} replaced, "
        f"{report.words_inserted} inserted, {report.words_deleted} deleted)"
    )

    if opts.srt:
        from transcription import render_srt
        srt_path = final_path.with_suffix(".srt")
        srt_path.write_text(render_srt(updated_data, word_level=False), encoding="utf-8")
        print(f"Wrote {srt_path}")


# ---------------------------------------------------------------------------
# to-premiere / from-srt
# ---------------------------------------------------------------------------

def convert_to_premiere_json(srt_entries, language="en-us", overlap_policy="sequential"):
    """Backward-compatible conversion for callers that already parsed cues."""
    cues = [
        Cue(item["start"], item["end"], item["text"], item.get("speaker"), index)
        for index, item in enumerate(srt_entries)
    ]
    return convert_cues(cues, language=language, overlap_policy=overlap_policy)


def cmd_to_premiere(args):
    import argparse

    parser = argparse.ArgumentParser(
        prog="captions.py to-premiere",
        description="Convert SRT, VTT, frame-based timeline text, or JSON to Premiere transcript JSON.",
    )
    parser.add_argument("transcript_file", help="Input SRT/VTT/TXT/JSON file")
    parser.add_argument("-o", "--output", help="Output JSON path or directory")
    parser.add_argument(
        "--premiere-language",
        default=None,
        help="Language metadata, e.g. de-de. JSON inputs keep their existing language by default.",
    )
    parser.add_argument(
        "--fps",
        type=float,
        default=None,
        help="Frame rate for HH:MM:SS:FF inputs (including European 25 fps); auto-detects 60 when needed, otherwise defaults to 30.",
    )
    parser.add_argument(
        "--overlap-policy",
        choices=("sequential", "preserve"),
        default="sequential",
        help="Resolve overlaps by clipping earlier text (default), or preserve them.",
    )
    parser.add_argument("--speaker-name", help="Speaker name for timestamped text without speaker labels")
    opts = parser.parse_args(args)

    input_path = Path(fix_icloud_path(opts.transcript_file))
    if opts.output:
        requested_output = Path(fix_icloud_path(opts.output))
        is_directory = requested_output.is_dir() or opts.output.endswith(os.sep)
        output_path = requested_output / f"{input_path.stem}.json" if is_directory else requested_output
    else:
        output_path = input_path.with_suffix(".json")

    print(f"Converting {input_path} → {output_path} …")
    try:
        premiere_json, report = convert_file(
            input_path,
            language=opts.premiere_language,
            fps=opts.fps,
            overlap_policy=opts.overlap_policy,
            speaker_name=opts.speaker_name,
        )
    except (OSError, ValueError, json.JSONDecodeError) as error:
        print(f"Error: {error}", file=sys.stderr)
        sys.exit(2)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        output_path.write_text(
            json.dumps(premiere_json, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        final_path = output_path
    except PermissionError:
        final_path = Path(output_path.name)
        print(f"Warning: Permission denied for {output_path}. Saving to current directory as {final_path}")
        final_path.write_text(
            json.dumps(premiere_json, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    word_count = sum(len(segment["words"]) for segment in premiere_json["segments"])
    details = [
        f"format={report.format_name}",
        f"{len(premiere_json['segments'])} segments",
        f"{word_count} words",
    ]
    if report.fps:
        details.append(f"fps={report.fps:g}")
    if report.overlaps_clipped:
        details.append(f"{report.overlaps_clipped} overlaps clipped")
    if report.entries_dropped:
        details.append(f"{report.entries_dropped} entries dropped")
    if report.zero_duration_words:
        details.append(f"{report.zero_duration_words} zero-duration words retained (source timing)")
    print(f"Done. Saved to {final_path} ({', '.join(details)})")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

COMMANDS = {
    "transcribe": cmd_transcribe,
    "models": cmd_models,
    "apply-edits": cmd_apply_edits,
    "to-premiere": cmd_to_premiere,
    "from-srt": cmd_to_premiere,  # Legacy alias
}

if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):
        print(__doc__.strip())
        sys.exit(0 if len(sys.argv) >= 2 else 1)
    if sys.argv[1] not in COMMANDS:
        print(f"Unknown command: {sys.argv[1]}\n", file=sys.stderr)
        print(__doc__.strip(), file=sys.stderr)
        sys.exit(1)

    COMMANDS[sys.argv[1]](sys.argv[2:])
