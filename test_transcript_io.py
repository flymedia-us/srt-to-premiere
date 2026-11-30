import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

import captions
from transcript_io import (Cue, apply_edits, convert_cues, convert_file,
                           extract_edited_words, parse_timestamped_text, resolve_cue_overlaps)


class TranscriptIOTests(unittest.TestCase):
    @staticmethod
    def words(data):
        return [word for segment in data["segments"] for word in segment["words"]]

    def test_numeric_speech_is_not_confused_with_srt_cue_numbers(self):
        content = """1
00:00:01,000 --> 00:00:01,540
100

2
00:00:01,540 --> 00:00:02,000
percent
2026

3
00:00:02,000 --> 00:00:02,060
42
"""
        cues, report = parse_timestamped_text(content)
        self.assertEqual([cue.text for cue in cues], ["100", "percent 2026", "42"])
        self.assertEqual(report.entries_dropped, 0)

    def test_numeric_speech_in_unnumbered_timestamped_text(self):
        content = "00:00:01,000 --> 00:00:02,000\n100\n00:00:02,000 --> 00:00:03,000\n200\n"
        cues, _ = parse_timestamped_text(content)
        self.assertEqual([cue.text for cue in cues], ["100", "200"])

    def test_numbered_srt_without_blank_lines(self):
        content = "1\n00:00:01,000 --> 00:00:02,000\n100\n2\n00:00:02,000 --> 00:00:03,000\n200\n"
        cues, _ = parse_timestamped_text(content)
        self.assertEqual([cue.text for cue in cues], ["100", "200"])

    def test_word_level_sample_preserves_short_and_zero_duration_words(self):
        # Representative cases from the TEMPORARY SAMPLE: numbers, a 60 ms
        # word, repeated zero-length cues followed by speech at the same time,
        # a pause, and zero-length words at the end of the file.
        expected = [
            (53.6, 54.14, "100"),
            (54.14, 54.2, "percent."),
            (649.4, 649.4, "that"),
            (649.4, 649.4, "they"),
            (649.4, 649.48, "of"),
            (649.48, 649.48, "what"),
            (650.0, 650.2, "happened?"),
            (806.06, 806.06, "on"),
            (806.06, 806.06, "the"),
            (806.06, 806.06, "board?"),
        ]
        def timestamp(value):
            milliseconds = round(value * 1000)
            return f"00:{milliseconds // 60000:02d}:{milliseconds // 1000 % 60:02d},{milliseconds % 1000:03d}"
        content = "\n\n".join(
            f"{index}\n{timestamp(start)} --> {timestamp(end)}\n{text}"
            for index, (start, end, text) in enumerate(expected, 1)
        ) + "\n"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "word-timed.srt"
            # Also exercise the BOM and Windows line endings common in exports.
            path.write_bytes(("\ufeff" + content.replace("\n", "\r\n")).encode("utf-8"))
            for policy in ("sequential", "preserve"):
                with self.subTest(policy=policy):
                    data, report = convert_file(path, overlap_policy=policy)
                    words = self.words(data)
                    self.assertEqual(len(words), len(expected))
                    for word, (start, end, text) in zip(words, expected):
                        self.assertEqual(word["text"], text)
                        self.assertAlmostEqual(word["start"], start)
                        self.assertAlmostEqual(word["duration"], end - start)
                    self.assertEqual(report.entries_dropped, 0)
                    self.assertEqual(report.overlaps_clipped, 0)
                    self.assertEqual(report.zero_duration_words, 6)

    def test_zero_duration_cues_do_not_hide_positive_duration_overlaps(self):
        cues = [Cue(0, 2, "first"), Cue(1, 1, "point", source_index=1),
                Cue(1, 3, "second", source_index=2)]
        resolved, clipped, dropped = resolve_cue_overlaps(cues)
        self.assertEqual([(cue.text, cue.start, cue.end) for cue in resolved],
                         [("first", 0, 1), ("point", 1, 1), ("second", 1, 3)])
        self.assertEqual((clipped, dropped), (1, 0))
        self.assertEqual(cues[0].end, 2)  # Normalization must not change callers' input.

    def test_negative_duration_is_dropped_but_zero_duration_is_retained(self):
        cues, report = parse_timestamped_text(
            "1\n00:00:02,000 --> 00:00:01,000\ninvalid\n\n"
            "2\n00:00:02,000 --> 00:00:02,000\nvalid\n"
        )
        self.assertEqual([cue.text for cue in cues], ["valid"])
        self.assertEqual(report.entries_dropped, 1)

    def test_preserved_overlap_segment_encloses_every_word(self):
        data = convert_cues([Cue(0, 10, "long"), Cue(1, 2, "short")], overlap_policy="preserve")
        self.assertEqual(data["segments"][0]["duration"], 10)

    def test_cue_level_text_still_uses_estimated_word_timing(self):
        words = self.words(convert_cues([Cue(1, 3, "two words")]))
        self.assertEqual([(word["start"], word["duration"]) for word in words], [(1, 1), (2, 1)])

    def test_premiere_json_keeps_repeated_zero_duration_words(self):
        original = convert_cues([Cue(0, 0, "I"), Cue(0, 0, "spoke"), Cue(0, 0.06, "to")])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "input.json"
            path.write_text(json.dumps(original), encoding="utf-8")
            converted, report = convert_file(path)
        self.assertEqual(self.words(converted), self.words(original))
        self.assertEqual(report.entries_dropped, 0)
        self.assertEqual(report.zero_duration_words, 2)

    def test_premiere_json_overlap_clipping_looks_past_zero_duration_words(self):
        original = convert_cues([Cue(0, 2, "first"), Cue(1, 1, "point", source_index=1),
                                 Cue(1, 3, "second", source_index=2)], overlap_policy="preserve")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "input.json"
            path.write_text(json.dumps(original), encoding="utf-8")
            converted, report = convert_file(path)
        self.assertEqual([(word["text"], word["start"], word["duration"]) for word in self.words(converted)],
                         [("first", 0, 1), ("point", 1, 0), ("second", 1, 2)])
        self.assertEqual((report.overlaps_clipped, report.entries_dropped), (1, 0))

    def test_srt_timestamps_and_speaker_label(self):
        content = """1
00:00:00,000 --> 00:00:01,000
Speaker 1
Hallo Welt.

2
00:00:01,000 --> 00:00:02.500
Das ist ein Test.
"""
        entries, report = parse_timestamped_text(content)
        self.assertEqual(report.format_name, "srt/vtt")
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0].speaker, "Speaker 1")
        self.assertEqual(entries[0].text, "Hallo Welt.")
        self.assertAlmostEqual(entries[1].end, 2.5)

    def test_frame_based_timeline_auto_detects_60_fps(self):
        content = "00:00:00:00 - 00:00:00:59\n\nHallo.\n"
        entries, report = parse_timestamped_text(content)
        self.assertEqual(report.format_name, "timeline")
        self.assertEqual(report.fps, 60.0)
        self.assertAlmostEqual(entries[0].end, 59 / 60)

    def test_frame_based_timeline_supports_explicit_25_fps(self):
        content = "00:00:00:00 - 00:00:01:00\n\nHallo Europa.\n"
        entries, report = parse_timestamped_text(content, fps=25)
        self.assertEqual(report.format_name, "timeline")
        self.assertEqual(report.fps, 25)
        self.assertAlmostEqual(entries[0].end, 1.0)

    def test_sequential_overlap_policy_prefers_later_text(self):
        cues = [
            Cue(0.0, 2.0, "first", source_index=0),
            Cue(1.0, 3.0, "second", source_index=1),
            Cue(1.0, 4.0, "replacement", source_index=2),
        ]
        resolved, clipped, dropped = resolve_cue_overlaps(cues, "sequential")
        self.assertEqual([(cue.start, cue.end, cue.text) for cue in resolved], [
            (0.0, 1.0, "first"),
            (1.0, 4.0, "replacement"),
        ])
        self.assertEqual(clipped, 1)
        self.assertEqual(dropped, 1)

    def test_premiere_json_round_trip_preserves_schema_and_speaker(self):
        data = {
            "language": "de-de",
            "speakers": [{"id": "speaker-a", "name": "Speaker 1"}],
            "segments": [{
                "start": 0.0,
                "duration": 1.0,
                "language": "de-de",
                "speaker": "speaker-a",
                "words": [{
                    "confidence": 1,
                    "duration": 1.0,
                    "eos": True,
                    "start": 0.0,
                    "tags": [],
                    "text": "Hallo.",
                    "type": "word",
                }],
            }],
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "input.json"
            path.write_text(json.dumps(data), encoding="utf-8")
            converted, report = convert_file(path)

        self.assertEqual(report.format_name, "premiere-json")
        self.assertEqual(converted["language"], "de-de")
        self.assertEqual(converted["speakers"], data["speakers"])
        self.assertEqual(converted["segments"][0]["words"][0]["text"], "Hallo.")
        self.assertFalse(any(key.startswith("_") for segment in converted["segments"] for word in segment["words"] for key in word))


class ApplyEditsTests(unittest.TestCase):
    @staticmethod
    def sample_premiere_json():
        return {
            "language": "en-us",
            "speakers": [{"id": "spk-1", "name": "Interviewee"}],
            "segments": [{
                "start": 1.0,
                "duration": 4.0,
                "language": "en-us",
                "speaker": "spk-1",
                "words": [
                    {"confidence": 0.9, "duration": 0.4, "eos": False, "start": 1.0, "tags": [], "text": "Ich", "type": "word"},
                    {"confidence": 0.9, "duration": 0.5, "eos": False, "start": 1.5, "tags": [], "text": "habe", "type": "word"},
                    {"confidence": 0.7, "duration": 0.6, "eos": False, "start": 2.0, "tags": [], "text": "den", "type": "word"},
                    {"confidence": 0.6, "duration": 0.4, "eos": False, "start": 2.6, "tags": [], "text": "5", "type": "word"},
                    {"confidence": 0.5, "duration": 0.8, "eos": False, "start": 3.0, "tags": [], "text": "Becherin", "type": "word"},
                    {"confidence": 0.9, "duration": 0.8, "eos": True, "start": 4.2, "tags": [], "text": "mitgebracht.", "type": "word"},
                ],
            }],
        }

    @staticmethod
    def words(data):
        return [word for segment in data["segments"] for word in segment["words"]]

    def test_apply_edits_from_corrected_srt_preserves_word_timings_and_numbers(self):
        edited_srt = (
            "1\n"
            "00:00:01,000 --> 00:00:03,800\n"
            "Ich gestern habe die 5 Becher\n\n"
            "2\n"
            "00:00:04,200 --> 00:00:05,000\n"
            "<i>mitgebracht!</i>\n"
        )
        updated, report = apply_edits(self.sample_premiere_json(), edited_srt, language="de-de")
        words = self.words(updated)

        self.assertEqual(report.format_name, "srt/vtt")
        self.assertEqual(updated["language"], "de-de")
        self.assertEqual(updated["speakers"], [{"id": "spk-1", "name": "Interviewee"}])
        self.assertEqual([w["text"] for w in words], ["Ich", "gestern", "habe", "die", "5", "Becher", "mitgebracht!"])
        self.assertEqual((report.words_unchanged, report.words_replaced, report.words_inserted, report.words_deleted), (4, 2, 1, 0))

        # Unchanged words keep exact original timestamps.
        self.assertEqual((words[0]["start"], words[0]["duration"]), (1.0, 0.4))
        self.assertEqual((words[2]["start"], words[2]["duration"]), (1.5, 0.5))
        self.assertEqual((words[4]["start"], words[4]["duration"]), (2.6, 0.4))
        self.assertEqual((words[6]["start"], words[6]["duration"]), (4.2, 0.8))
        # Pure inserted word fits cleanly into the 1.4..1.5 gap without overlapping.
        self.assertEqual((words[1]["start"], words[1]["duration"]), (1.4, 0.1))
        # Replaced words inherit exact span of replaced originals.
        self.assertEqual((words[3]["start"], words[3]["duration"]), (2.0, 0.6))
        self.assertEqual((words[5]["start"], words[5]["duration"]), (3.0, 0.8))
        self.assertFalse(any(key.startswith("_") for w in words for key in w))

    def test_apply_edits_from_plain_text_and_legacy_bracket_timestamps(self):
        edited_txt = "[0:00:01]\nIch habe 5 Becher mitgebracht.\n"
        updated, report = apply_edits(self.sample_premiere_json(), edited_txt)
        words = self.words(updated)
        self.assertEqual(report.format_name, "plain-text")
        self.assertEqual([w["text"] for w in words], ["Ich", "habe", "5", "Becher", "mitgebracht."])
        self.assertEqual(report.words_deleted, 1)

    def test_apply_edits_updates_eos_and_avoids_overlap_on_short_replacement(self):
        original = {
            "language": "de-de",
            "speakers": [{"id": "s1", "name": "Speaker 1"}],
            "segments": [{
                "start": 0.0,
                "duration": 1.0,
                "language": "de-de",
                "speaker": "s1",
                "words": [
                    {"confidence": 1.0, "duration": 0.06, "eos": True, "start": 0.0, "tags": [], "text": "Hallo.", "type": "word"},
                    {"confidence": 1.0, "duration": 0.5, "eos": False, "start": 0.06, "tags": [], "text": "Welt", "type": "word"},
                ],
            }],
        }
        updated, _ = apply_edits(original, "Grüezi mitenand Welt.")
        words = self.words(updated)
        self.assertEqual([w["text"] for w in words], ["Grüezi", "mitenand", "Welt."])
        self.assertAlmostEqual(words[0]["duration"], 0.03)
        self.assertAlmostEqual(words[1]["start"], 0.03)
        self.assertAlmostEqual(words[1]["start"] + words[1]["duration"], 0.06)
        self.assertTrue(words[2]["eos"])

    def test_extract_edited_words_handles_timeline_and_speaker_lines(self):
        timeline = "00:00:00:00 - 00:00:01:15\nSpeaker 1\nGuten Tag\n\n00:00:01:15 - 00:00:02:00\n2026\n"
        words, fmt = extract_edited_words(timeline)
        self.assertEqual(fmt, "timeline")
        self.assertEqual(words, ["Guten", "Tag", "2026"])

    def test_cli_apply_edits_supports_srt_output_override_and_srt_export(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            orig_json = root / "interview.json"
            edited_srt = root / "interview_client.srt"
            out_json = root / "exports" / "final.json"
            orig_json.write_text(json.dumps(self.sample_premiere_json()), encoding="utf-8")
            edited_srt.write_bytes(
                ("\ufeff1\r\n00:00:01,000 --> 00:00:05,000\r\nIch habe die 5 Becher mitgebracht.\r\n").encode("utf-8")
            )

            buf = io.StringIO()
            with redirect_stdout(buf):
                captions.cmd_apply_edits([
                    str(orig_json),
                    str(edited_srt),
                    "-o", str(out_json),
                    "--premiere-language", "de-de",
                    "--srt",
                ])

            self.assertTrue(out_json.is_file())
            self.assertTrue(out_json.with_suffix(".srt").is_file())
            data = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertEqual(data["language"], "de-de")
            self.assertEqual([w["text"] for w in self.words(data)], ["Ich", "habe", "die", "5", "Becher", "mitgebracht."])
            self.assertIn("input=srt/vtt", buf.getvalue())

    def test_google_docs_style_srt_with_blank_lines_and_missing_first_cue_number(self):
        # Mirrors real-world client edits copied out of Google Docs/Word:
        # missing cue number 1, emptied cue 1, multiple blank lines between cue
        # numbers and timestamps, and numeric speech ("100") inside cue text.
        content = (
            "00:00:00,000 --> 00:00:00,160\n\n\n\n\n\n"
            "2\n\n\n\n"
            "00:00:06,400 --> 00:00:07,180\n\n\n\n"
            "Ciao zusammen.\n\n\n\n\n\n"
            "3\n\n\n\n"
            "00:00:07,500 --> 00:00:09,740\n\n\n\n"
            "100 Prozent.\n"
        )
        cues, report = parse_timestamped_text(content)
        self.assertEqual([(c.text, c.start, c.end) for c in cues], [
            ("Ciao zusammen.", 6.4, 7.18),
            ("100 Prozent.", 7.5, 9.74),
        ])
        self.assertEqual(report.entries_dropped, 1)

        words, fmt = extract_edited_words(content)
        self.assertEqual(fmt, "srt/vtt")
        self.assertEqual(words, ["Ciao", "zusammen.", "100", "Prozent."])

    def test_cue_anchored_alignment_does_not_bleed_rewrites_across_silence(self):
        original = {
            "language": "de-de",
            "speakers": [{"id": "s1", "name": "Speaker 1"}],
            "segments": [
                {
                    "start": 16.54, "duration": 0.44, "language": "de-de", "speaker": "s1",
                    "words": [{"confidence": 0.5, "duration": 0.44, "eos": True, "start": 16.54, "tags": [], "text": "Kleiner,", "type": "word"}],
                },
                {
                    "start": 17.06, "duration": 0.40, "language": "de-de", "speaker": "s1",
                    "words": [
                        {"confidence": 0.5, "duration": 0.14, "eos": False, "start": 17.06, "tags": [], "text": "aber", "type": "word"},
                        {"confidence": 0.5, "duration": 0.12, "eos": False, "start": 17.20, "tags": [], "text": "nicht", "type": "word"},
                        {"confidence": 0.5, "duration": 0.14, "eos": True, "start": 17.32, "tags": [], "text": "schnell.", "type": "word"},
                    ],
                },
                {
                    "start": 30.14, "duration": 0.64, "language": "de-de", "speaker": "s1",
                    "words": [
                        {"confidence": 0.8, "duration": 0.24, "eos": False, "start": 30.14, "tags": [], "text": "Schau", "type": "word"},
                        {"confidence": 0.8, "duration": 0.24, "eos": False, "start": 30.38, "tags": [], "text": "dir", "type": "word"},
                        {"confidence": 0.9, "duration": 0.16, "eos": True, "start": 30.62, "tags": [], "text": "mal,", "type": "word"},
                    ],
                },
            ],
        }
        edited_srt = (
            "1\n\n\n00:00:16,540 --> 00:00:16,980\n\n\nIch brauche\n\n\n"
            "2\n\n\n00:00:17,060 --> 00:00:17,460\n\n\nnur einen kurzen Moment.\n\n\n"
            "3\n\n\n00:00:30,140 --> 00:00:30,780\n\n\nSchauen wir mal,\n"
        )
        updated, _ = apply_edits(original, edited_srt)
        words = self.words(updated)
        by_text = {w["text"]: (w["start"], round(w["start"] + w["duration"], 3)) for w in words}
        # Heavy rewrites in cues 1 & 2 stay strictly inside 16.54..17.46 (never bleeding into the 17.46..30.14 silence).
        self.assertEqual(by_text["Ich"], (16.54, 16.76))
        self.assertEqual(by_text["brauche"], (16.76, 16.98))
        self.assertEqual(by_text["nur"], (17.06, 17.16))
        self.assertEqual(by_text["Moment."], (17.36, 17.46))
        # Cue 3 stays at 30.14..30.78 and unchanged "mal," keeps exact original timing.
        self.assertEqual(by_text["Schauen"], (30.14, 30.38))
        self.assertEqual(by_text["wir"], (30.38, 30.62))
        self.assertEqual(by_text["mal,"], (30.62, 30.78))


if __name__ == "__main__":
    unittest.main()
