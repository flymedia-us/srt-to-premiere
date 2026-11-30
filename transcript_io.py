"""Input normalization and Premiere Pro transcript JSON generation.

The input side intentionally accepts the formats commonly produced by
captioning and transcription tools:

* SRT/WebVTT-style millisecond timestamps
* frame-based timeline timestamps (``HH:MM:SS:FF``)
* Premiere transcript JSON and simple JSON cue/segment arrays

Inputs that only have cue-level timing are converted to word-level timing by
evenly distributing each cue's duration across its words.  That is an
approximation; true word timing can only come from a word-timed source.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
import difflib
import json
import re
import uuid
from pathlib import Path
from typing import Any, Iterable


DEFAULT_LANGUAGE = "en-us"
DEFAULT_FPS = 30.0
MAX_WORDS_PER_SEGMENT = 15

TIMECODE = r"\d{1,3}:\d{2}:\d{2}(?::\d{1,3}|[,.]\d{1,3})?"
TIMESTAMP_LINE_RE = re.compile(
    rf"^(?P<start>{TIMECODE})[ \t]*(?:-->|-)[ \t]*(?P<end>{TIMECODE})(?:[ \t]+[^\r\n]*)?$",
    re.MULTILINE,
)
SPEAKER_LINE_RE = re.compile(r"^\s*(?:speaker|spk)\s*[:#-]?\s*(.+?)\s*$", re.IGNORECASE)
MARKUP_RE = re.compile(r"</?(?:i|b|u|font)(?:\s[^>]*)?>", re.IGNORECASE)
CUE_NUMBER_RE = re.compile(r"(?:^|\n)[ \t]*(?P<num>\d+)[ \t]*(?:\r?\n[ \t]*)+\Z")


@dataclass
class Cue:
    start: float
    end: float
    text: str
    speaker: str | None = None
    source_index: int = 0


@dataclass
class ParseReport:
    format_name: str
    entries_read: int
    entries_dropped: int = 0
    overlaps_clipped: int = 0
    fps: float | None = None
    zero_duration_words: int = 0


def _timecode_has_frames(value: str) -> bool:
    return len(value.split(":")) == 4


def detect_frame_rate(timecodes: Iterable[str], requested_fps: float | None = None) -> float:
    """Choose a frame rate for ``HH:MM:SS:FF`` timecodes.

    30 fps is the least surprising default when all frame values are below 30.
    A value of 30 or more requires at least 60 fps, which lets the common 60
    fps timeline export work without an extra flag.  Ambiguous 24/25/30 fps
    files can always use ``--fps`` to override this choice.
    """
    if requested_fps is not None:
        if requested_fps <= 0:
            raise ValueError("--fps must be greater than zero")
        return requested_fps

    frame_values = [int(value.split(":")[-1]) for value in timecodes if _timecode_has_frames(value)]
    if not frame_values:
        return DEFAULT_FPS
    if max(frame_values) >= 30:
        return 60.0
    return DEFAULT_FPS


def parse_timecode(value: str, fps: float = DEFAULT_FPS) -> float:
    """Convert SRT/VTT milliseconds or timeline frames to seconds."""
    parts = value.split(":")
    if len(parts) == 4:
        hours, minutes, seconds, frames = map(int, parts)
        if frames >= fps:
            raise ValueError(f"Frame value {frames} is invalid for {fps:g} fps in {value}")
        return (hours * 3600) + (minutes * 60) + seconds + (frames / fps)

    if len(parts) != 3:
        raise ValueError(f"Unsupported timestamp: {value}")
    hours, minutes = map(int, parts[:2])
    seconds_part = parts[2]
    fraction = 0
    if "," in seconds_part or "." in seconds_part:
        seconds_part, fraction_part = re.split(r"[,.]", seconds_part, maxsplit=1)
        fraction = int(fraction_part.ljust(3, "0")[:3])
    seconds = int(seconds_part)
    return (hours * 3600) + (minutes * 60) + seconds + (fraction / 1000)


def _clean_cue_text(raw_body: str) -> tuple[str, str | None]:
    lines = [line.strip() for line in raw_body.splitlines()]
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()

    speaker = None
    text_lines = []
    for line in lines:
        if not line:
            continue
        speaker_match = SPEAKER_LINE_RE.fullmatch(line)
        if speaker_match and speaker is None:
            speaker_value = speaker_match.group(1).strip()
            speaker = f"Speaker {speaker_value}" if speaker_value.isdigit() else speaker_value
            continue
        text_lines.append(MARKUP_RE.sub("", line))
    return " ".join(text_lines).strip(), speaker


def _iter_timestamped_blocks(content: str, matches: list[re.Match[str]]) -> list[tuple[re.Match[str], str, str | None]]:
    """Slice timestamped cue bodies while stripping cue header numbers, never numeric speech.

    Handles standard SRT, multi-blank-line exports (e.g. copy-pasted from Google Docs
    or Word where blank lines appear between the cue number and timestamp), and files
    where the very first cue number was accidentally deleted.
    """
    numbered_input = bool(CUE_NUMBER_RE.search(content[:matches[0].start()]))
    if not numbered_input and len(matches) >= 2:
        # Detect numbered SRTs even when cue 1's header number was deleted:
        # check whether later cues have sequential header numbers before their timestamps.
        sequential_hits = 0
        for index in range(len(matches) - 1):
            raw_body = content[matches[index].end():matches[index + 1].start()]
            next_number = CUE_NUMBER_RE.search(raw_body)
            if next_number and raw_body[:next_number.start()].endswith(("\n", "\r")):
                if int(next_number.group("num")) == index + 2:
                    sequential_hits += 1
        numbered_input = sequential_hits >= 1

    blocks: list[tuple[re.Match[str], str, str | None]] = []
    for index, match in enumerate(matches):
        body_end = matches[index + 1].start() if index + 1 < len(matches) else len(content)
        if index + 1 < len(matches):
            raw_body = content[match.end():body_end]
            next_number = CUE_NUMBER_RE.search(raw_body)
            preceding = raw_body[:next_number.start()] if next_number else ""
            separated_header = bool(next_number and preceding.endswith(("\n", "\r")) and preceding.strip())
            if next_number and (numbered_input or separated_header):
                body_end = match.end() + next_number.start()
        text, speaker = _clean_cue_text(content[match.end():body_end])
        blocks.append((match, text, speaker))
    return blocks


def parse_timestamped_text(content: str, fps: float | None = None) -> tuple[list[Cue], ParseReport]:
    """Parse SRT/VTT or frame-based timeline text."""
    matches = list(TIMESTAMP_LINE_RE.finditer(content))
    if not matches:
        raise ValueError("No supported timestamp ranges found")

    timestamp_values = [value for match in matches for value in match.group("start", "end")]
    effective_fps = detect_frame_rate(timestamp_values, fps)
    frame_based = any(_timecode_has_frames(value) for value in timestamp_values)
    entries: list[Cue] = []
    dropped = 0

    for index, (match, text, speaker) in enumerate(_iter_timestamped_blocks(content, matches)):
        if not text:
            dropped += 1
            continue
        start = parse_timecode(match.group("start"), effective_fps)
        end = parse_timecode(match.group("end"), effective_fps)
        if end < start:
            dropped += 1
            continue
        entries.append(Cue(start, end, text, speaker=speaker, source_index=index))

    return entries, ParseReport(
        format_name="timeline" if frame_based else "srt/vtt",
        entries_read=len(matches),
        entries_dropped=dropped,
        fps=effective_fps if frame_based else None,
    )


def parse_srt(srt_file_path: str | Path, fps: float | None = None) -> list[dict[str, Any]]:
    """Backward-compatible wrapper returning the old cue-dictionary shape."""
    content = Path(srt_file_path).read_text(encoding="utf-8-sig")
    entries, _ = parse_timestamped_text(content, fps=fps)
    return [{"start": cue.start, "end": cue.end, "text": cue.text, "speaker": cue.speaker} for cue in entries]


def resolve_cue_overlaps(cues: list[Cue], policy: str = "sequential") -> tuple[list[Cue], int, int]:
    """Resolve overlapping cues while preserving their source order.

    ``sequential`` clips the earlier cue at the next cue's start. If two cues
    start together, the later positive-duration cue wins. Zero-duration cues
    are retained in source order without clipping other cues. This is
    the safest behavior for transcript import because Premiere gets one
    unambiguous text sequence instead of simultaneous words.
    """
    if policy not in {"sequential", "preserve"}:
        raise ValueError("overlap policy must be 'sequential' or 'preserve'")
    ordered = sorted(cues, key=lambda cue: (cue.start, cue.source_index))
    if policy == "preserve":
        return ordered, 0, 0

    resolved: list[Cue] = []
    last_positive_index: int | None = None
    clipped = 0
    dropped = 0
    for source_cue in ordered:
        cue = replace(source_cue)
        if cue.end < cue.start:
            dropped += 1
            continue
        if cue.end == cue.start:
            resolved.append(cue)
            continue
        if last_positive_index is not None and cue.start < resolved[last_positive_index].end:
            previous = resolved[last_positive_index]
            if cue.start <= previous.start:
                resolved.pop(last_positive_index)
                dropped += 1
            else:
                previous.end = cue.start
                clipped += 1
        resolved.append(cue)
        last_positive_index = len(resolved) - 1
    return resolved, clipped, dropped


def make_word_obj(text: str, start: float, duration: float, confidence: float = 1.0,
                  minimum_duration: float = 0.08) -> dict[str, Any]:
    return {
        "confidence": round(confidence, 3),
        "duration": round(max(duration, minimum_duration), 3),
        "eos": text.rstrip().endswith((".", "?", "!", ",")),
        "start": round(start, 3),
        "tags": [],
        "text": text,
        "type": "word",
    }


def _speaker_catalog(cues: list[Cue], speaker_name: str | None = None) -> tuple[list[dict[str, str]], dict[str, str]]:
    names = []
    for cue in cues:
        if cue.speaker and cue.speaker not in names:
            names.append(cue.speaker)
    if not names:
        names = [speaker_name or "Speaker 1"]
    ids = {name: str(uuid.uuid4()) for name in names}
    return ([{"id": ids[name], "name": name} for name in names], ids)


def cues_to_words(cues: list[Cue], speaker_ids: dict[str, str], default_speaker: str) -> list[dict[str, Any]]:
    words: list[dict[str, Any]] = []
    for cue in cues:
        cue_words = cue.text.split()
        if not cue_words:
            continue
        duration = (cue.end - cue.start) / len(cue_words)
        speaker_id = speaker_ids.get(cue.speaker or default_speaker, speaker_ids[default_speaker])
        for index, text in enumerate(cue_words):
            word = make_word_obj(
                text,
                cue.start + (index * duration),
                duration,
                minimum_duration=0.0,
            )
            word["_speaker"] = speaker_id
            words.append(word)
    return words


def _flush_segment(segments: list[dict[str, Any]], current: list[dict[str, Any]], language: str) -> None:
    if not current:
        return
    start = current[0]["start"]
    end = max(word["start"] + word["duration"] for word in current)
    speaker = current[0].get("_speaker")
    clean_words = []
    for word in current:
        clean_word = dict(word)
        clean_word.pop("_speaker", None)
        clean_words.append(clean_word)
    segments.append({
        "duration": round(end - start, 3),
        "language": language,
        "speaker": speaker,
        "start": round(start, 3),
        "words": clean_words,
    })


def words_to_segments(words: list[dict[str, Any]], language: str = DEFAULT_LANGUAGE) -> list[dict[str, Any]]:
    segments: list[dict[str, Any]] = []
    current: list[dict[str, Any]] = []
    current_speaker = None
    for word in words:
        speaker = word.get("_speaker")
        if current and speaker != current_speaker:
            _flush_segment(segments, current, language)
            current = []
        if not current:
            current_speaker = speaker
        current.append(word)
        if word["eos"] or len(current) >= MAX_WORDS_PER_SEGMENT:
            _flush_segment(segments, current, language)
            current = []
    _flush_segment(segments, current, language)
    return segments


def _normalize_words(words: list[dict[str, Any]], overlap_policy: str) -> tuple[list[dict[str, Any]], int, int]:
    ordered = sorted(enumerate(words), key=lambda item: (item[1]["start"], item[0]))
    if overlap_policy == "preserve":
        return [word for _, word in ordered], 0, 0
    if overlap_policy != "sequential":
        raise ValueError("overlap policy must be 'sequential' or 'preserve'")

    result: list[dict[str, Any]] = []
    last_positive_index: int | None = None
    clipped = 0
    dropped = 0
    for _, source_word in ordered:
        word = dict(source_word)
        word_end = word["start"] + word["duration"]
        if word_end < word["start"]:
            dropped += 1
            continue
        if word_end == word["start"]:
            result.append(word)
            continue
        if last_positive_index is not None:
            previous = result[last_positive_index]
            previous_end = previous["start"] + previous["duration"]
            if word["start"] <= previous["start"] + 1e-6:
                result.pop(last_positive_index)
                dropped += 1
            elif word["start"] < previous_end - 0.0011:
                previous["duration"] = word["start"] - previous["start"]
                clipped += 1
        result.append(word)
        last_positive_index = len(result) - 1
    return result, clipped, dropped


def _premiere_data_from_json(data: Any, language_override: str | None, overlap_policy: str) -> tuple[dict[str, Any], ParseReport]:
    if isinstance(data, dict) and "segments" in data and any("words" in segment for segment in data["segments"]):
        language = language_override or data.get("language", DEFAULT_LANGUAGE)
        speakers = data.get("speakers") or [{"id": str(uuid.uuid4()), "name": "Speaker 1"}]
        words = []
        for segment in data["segments"]:
            speaker = segment.get("speaker")
            for word in segment.get("words", []):
                copy = dict(word)
                copy["_speaker"] = speaker
                words.append(copy)
        words, clipped, dropped = _normalize_words(words, overlap_policy)
        segments = words_to_segments(words, language)
        return {"language": language, "segments": segments, "speakers": speakers}, ParseReport(
            format_name="premiere-json",
            entries_read=len(data["segments"]),
            entries_dropped=dropped,
            overlaps_clipped=clipped,
            zero_duration_words=sum(word["duration"] == 0 for word in words),
        )

    if isinstance(data, dict):
        raw_entries = data.get("segments") or data.get("cues") or data.get("entries")
        language = language_override or data.get("language", DEFAULT_LANGUAGE)
    elif isinstance(data, list):
        raw_entries = data
        language = language_override or DEFAULT_LANGUAGE
    else:
        raise ValueError("JSON must be an object or array")

    if not isinstance(raw_entries, list):
        raise ValueError("JSON does not contain segments, cues, or entries")
    cues = []
    for index, item in enumerate(raw_entries):
        if not isinstance(item, dict):
            continue
        start = item.get("start", item.get("startTime"))
        end = item.get("end", item.get("endTime"))
        text = item.get("text", item.get("content"))
        if start is None or end is None or text is None:
            continue
        cues.append(Cue(float(start), float(end), str(text), item.get("speaker"), index))
    return _convert_cues(cues, language, overlap_policy, format_name="json-cues")


def _convert_cues(cues: list[Cue], language: str, overlap_policy: str, format_name: str,
                  speaker_name: str | None = None) -> tuple[dict[str, Any], ParseReport]:
    resolved, clipped, dropped = resolve_cue_overlaps(cues, overlap_policy)
    speakers, speaker_ids = _speaker_catalog(resolved, speaker_name=speaker_name)
    default_speaker = speakers[0]["name"]
    words = cues_to_words(resolved, speaker_ids, default_speaker)
    segments = words_to_segments(words, language)
    return {"language": language, "segments": segments, "speakers": speakers}, ParseReport(
        format_name=format_name,
        entries_read=len(cues),
        entries_dropped=dropped,
        overlaps_clipped=clipped,
        zero_duration_words=sum(word["duration"] == 0 for word in words),
    )


def convert_cues(cues: list[Cue], language: str = DEFAULT_LANGUAGE,
                 overlap_policy: str = "sequential", speaker_name: str | None = None) -> dict[str, Any]:
    """Convert already-parsed cue objects to Premiere transcript JSON."""
    data, _ = _convert_cues(cues, language, overlap_policy, format_name="cues", speaker_name=speaker_name)
    return data


def convert_file(input_path: str | Path, language: str | None = None, fps: float | None = None,
                 overlap_policy: str = "sequential", speaker_name: str | None = None) -> tuple[dict[str, Any], ParseReport]:
    path = Path(input_path)
    content = path.read_text(encoding="utf-8-sig")
    if path.suffix.lower() == ".json" or content.lstrip().startswith(("{", "[")):
        return _premiere_data_from_json(json.loads(content), language, overlap_policy)

    cues, report = parse_timestamped_text(content, fps=fps)
    data, conversion_report = _convert_cues(
        cues,
        language or DEFAULT_LANGUAGE,
        overlap_policy,
        format_name=report.format_name,
        speaker_name=speaker_name,
    )
    conversion_report.entries_read = report.entries_read
    conversion_report.entries_dropped += report.entries_dropped
    conversion_report.fps = report.fps
    return data, conversion_report


# ---------------------------------------------------------------------------
# Fuzzy-align client edits (SRT, VTT, timeline TXT, or plain TXT) onto JSON
# ---------------------------------------------------------------------------

LEGACY_BRACKET_TIMESTAMP_RE = re.compile(r"^\[\d+:\d{2}:\d{2}\]$")


@dataclass
class EditReport:
    format_name: str
    words_total: int
    words_unchanged: int = 0
    words_replaced: int = 0
    words_inserted: int = 0
    words_deleted: int = 0


def _normalize_word(word: str) -> str:
    """Strip punctuation and lowercase for fuzzy alignment."""
    return re.sub(r"[^\w]", "", word.lower())


def extract_edited_words(content: str) -> tuple[list[str], str]:
    """Extract spoken words from SRT/VTT/timeline exports or plain text."""
    matches = list(TIMESTAMP_LINE_RE.finditer(content))
    if matches:
        frame_based = any(
            _timecode_has_frames(value)
            for match in matches
            for value in match.group("start", "end")
        )
        words: list[str] = []
        for _match, text, _speaker in _iter_timestamped_blocks(content, matches):
            if text:
                words.extend(text.split())
        return words, ("timeline" if frame_based else "srt/vtt")

    words = []
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or LEGACY_BRACKET_TIMESTAMP_RE.match(line):
            continue
        words.extend(line.split())
    return words, "plain-text"


def _parse_edited_cues(content: str) -> tuple[list[Cue], str] | None:
    """Parse all timestamped cues (including emptied ones) for cue-anchored edit alignment."""
    matches = list(TIMESTAMP_LINE_RE.finditer(content))
    if not matches:
        return None

    timestamp_values = [value for match in matches for value in match.group("start", "end")]
    frame_based = any(_timecode_has_frames(value) for value in timestamp_values)
    effective_fps = detect_frame_rate(timestamp_values)
    cues: list[Cue] = []
    for index, (match, text, speaker) in enumerate(_iter_timestamped_blocks(content, matches)):
        try:
            start = parse_timecode(match.group("start"), effective_fps)
            end = parse_timecode(match.group("end"), effective_fps)
        except ValueError:
            return None
        if end < start:
            end = start
        cues.append(Cue(start, end, text, speaker=speaker, source_index=index))
    return cues, ("timeline" if frame_based else "srt/vtt")


def _align_word_sequence(
    orig_words: list[dict[str, Any]],
    new_words_raw: list[str],
    default_speaker: str,
    window_start: float | None = None,
    window_end: float | None = None,
) -> tuple[list[dict[str, Any]], int, int, int, int]:
    """Fuzzy-align one original word sequence against one edited word sequence."""
    orig_keys = [_normalize_word(word["text"]) for word in orig_words]
    new_keys = [_normalize_word(word) for word in new_words_raw]

    matcher = difflib.SequenceMatcher(None, orig_keys, new_keys, autojunk=False)
    result_words: list[dict[str, Any]] = []
    unchanged = replaced = inserted = deleted = 0

    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        orig_block = orig_words[i1:i2]
        new_block = new_words_raw[j1:j2]

        if tag == "equal":
            for orig, new_text in zip(orig_block, new_block):
                updated = dict(orig)
                updated["text"] = new_text
                updated["eos"] = new_text.rstrip().endswith((".", "?", "!", ","))
                result_words.append(updated)
            unchanged += len(new_block)

        elif tag == "replace":
            total_start = orig_block[0]["start"]
            total_end = max(word["start"] + word["duration"] for word in orig_block)
            if total_end <= total_start and window_start is not None and window_end is not None and len(orig_block) == len(orig_words):
                total_start, total_end = window_start, window_end
            word_dur = max(total_end - total_start, 0.0) / len(new_block)
            speaker = orig_block[0].get("_speaker", default_speaker)
            for k, new_text in enumerate(new_block):
                word = make_word_obj(
                    new_text,
                    total_start + (k * word_dur),
                    word_dur,
                    minimum_duration=0.0,
                )
                word["_speaker"] = speaker
                result_words.append(word)
            replaced += len(new_block)

        elif tag == "delete":
            deleted += len(orig_block)

        elif tag == "insert":
            prev_end = (result_words[-1]["start"] + result_words[-1]["duration"]
                        if result_words else (window_start if window_start is not None else 0.0))
            if i2 < len(orig_words):
                next_start = orig_words[i2]["start"]
                gap = max(next_start - prev_end, 0.0)
                word_dur = min(gap / len(new_block), 0.3) if gap > 0 else 0.0
                start_at = max(prev_end, next_start - (word_dur * len(new_block))) if not result_words else prev_end
            elif window_end is not None:
                gap = max(window_end - prev_end, 0.0)
                word_dur = min(gap / len(new_block), 0.3) if gap > 0 else 0.0
                start_at = prev_end
            else:
                word_dur = 0.2
                start_at = prev_end
            speaker = (result_words[-1].get("_speaker") if result_words
                       else orig_words[i2].get("_speaker", default_speaker) if i2 < len(orig_words)
                       else default_speaker)
            for k, new_text in enumerate(new_block):
                word = make_word_obj(
                    new_text,
                    start_at + (k * word_dur),
                    word_dur,
                    minimum_duration=0.0,
                )
                word["_speaker"] = speaker
                result_words.append(word)
            inserted += len(new_block)

    return result_words, unchanged, replaced, inserted, deleted


def _assign_words_to_cues(orig_words: list[dict[str, Any]], cues: list[Cue], tolerance: float = 0.05) -> tuple[list[list[dict[str, Any]]], int]:
    """Assign each original word to the edited cue whose time window contains it best."""
    buckets: list[list[dict[str, Any]]] = [[] for _ in cues]
    unassigned = 0
    for word in orig_words:
        w_start = word["start"]
        w_end = w_start + word["duration"]
        mid = (w_start + w_end) / 2.0
        best_index: int | None = None
        best_score: tuple[float, float] | None = None
        for idx, cue in enumerate(cues):
            if cue.start - tolerance <= mid <= cue.end + tolerance:
                overlap = max(0.0, min(w_end, cue.end) - max(w_start, cue.start))
                cue_mid = (cue.start + cue.end) / 2.0
                # Prefer larger overlap, then proximity to cue bounds/center.
                dist = abs(mid - cue_mid)
                score = (overlap, -dist)
                if best_score is None or score > best_score:
                    best_score = score
                    best_index = idx
        if best_index is not None:
            buckets[best_index].append(word)
        else:
            unassigned += 1
    return buckets, unassigned


def apply_edits(original_data: dict[str, Any], edited_content: str,
                language: str | None = None) -> tuple[dict[str, Any], EditReport]:
    """Merge corrected text (SRT/VTT/timeline/plain text) into original Premiere JSON word timings.

    When the edited file contains timestamps (SRT/VTT/timeline) overlapping the original
    transcript's timeline, alignment is anchored per cue so heavy rewrites never bleed
    across silence gaps into neighboring cues, while unchanged words inside each cue keep
    their exact original word-level timestamps.
    """
    if not isinstance(original_data, dict) or "segments" not in original_data:
        raise ValueError("Original file is not a valid Premiere transcript JSON (missing 'segments')")

    speakers = original_data.get("speakers") or [{"id": str(uuid.uuid4()), "name": "Speaker 1"}]
    default_speaker = speakers[0]["id"]
    premiere_language = language or original_data.get("language", DEFAULT_LANGUAGE)

    orig_words: list[dict[str, Any]] = []
    for segment in original_data.get("segments", []):
        speaker = segment.get("speaker") or default_speaker
        for word in segment.get("words", []):
            copy = dict(word)
            copy["_speaker"] = speaker
            orig_words.append(copy)

    if not orig_words:
        raise ValueError("Original Premiere JSON contains no timed words")

    parsed_cues = _parse_edited_cues(edited_content)
    result_words: list[dict[str, Any]] = []
    unchanged = replaced = inserted = deleted = 0

    if parsed_cues is not None:
        cues, format_name = parsed_cues
        if not any(cue.text.strip() for cue in cues):
            raise ValueError("Edited transcript contains no words")
        buckets, unassigned = _assign_words_to_cues(orig_words, cues)
        matched_words = len(orig_words) - unassigned
        if matched_words > 0:
            deleted += unassigned
            last_speaker = default_speaker
            for cue, cue_orig in zip(cues, buckets):
                cue_new = cue.text.split()
                if not cue_new:
                    deleted += len(cue_orig)
                    continue
                if not cue_orig:
                    dur = max(cue.end - cue.start, 0.0) / len(cue_new)
                    for k, text in enumerate(cue_new):
                        word = make_word_obj(text, cue.start + (k * dur), dur, minimum_duration=0.0)
                        word["_speaker"] = last_speaker
                        result_words.append(word)
                    inserted += len(cue_new)
                    continue
                cue_words, u, r, i, d = _align_word_sequence(
                    cue_orig,
                    cue_new,
                    last_speaker,
                    window_start=cue.start,
                    window_end=cue.end,
                )
                result_words.extend(cue_words)
                if cue_words:
                    last_speaker = cue_words[-1].get("_speaker", last_speaker)
                unchanged += u
                replaced += r
                inserted += i
                deleted += d
        else:
            new_words_raw = [word for cue in cues for word in cue.text.split()]
            result_words, unchanged, replaced, inserted, deleted = _align_word_sequence(
                orig_words, new_words_raw, default_speaker
            )
    else:
        new_words_raw, format_name = extract_edited_words(edited_content)
        if not new_words_raw:
            raise ValueError("Edited transcript contains no words")
        result_words, unchanged, replaced, inserted, deleted = _align_word_sequence(
            orig_words, new_words_raw, default_speaker
        )

    segments = words_to_segments(result_words, premiere_language)
    updated_data = {
        "language": premiere_language,
        "segments": segments,
        "speakers": speakers,
    }
    report = EditReport(
        format_name=format_name,
        words_total=len(result_words),
        words_unchanged=unchanged,
        words_replaced=replaced,
        words_inserted=inserted,
        words_deleted=deleted,
    )
    return updated_data, report
