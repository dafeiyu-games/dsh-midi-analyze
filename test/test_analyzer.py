#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unit and integration tests for the midi-analyze plugin engine."""

import json
import os
import shutil
import sys
import unittest
import uuid
from pathlib import Path


LIB = Path(__file__).resolve().parents[1] / "lib"
sys.path.insert(0, str(LIB))

import analyzer as A  # noqa: E402
import assessment as S  # noqa: E402


def vlq(value):
    out = [value & 0x7F]
    value >>= 7
    while value:
        out.append((value & 0x7F) | 0x80)
        value >>= 7
    return bytes(reversed(out))


def smf(notes, tempo=500000, ppq=480):
    events = [
        (0, 0, b"\xff\x51\x03" + tempo.to_bytes(3, "big")),
        (0, 0, b"\xff\x58\x04\x04\x02\x18\x08"),
        (0, 0, b"\xc0\x00"),
    ]
    for index, (start, duration, pitch, velocity) in enumerate(notes):
        events.append((start, 2, bytes([0x90, pitch, velocity])))
        events.append((start + duration, 1, bytes([0x80, pitch, 0])))
    events.sort(key=lambda item: (item[0], item[1]))
    track = b""
    previous = 0
    for tick, _, payload in events:
        track += vlq(tick - previous) + payload
        previous = tick
    track += vlq(0) + b"\xff\x2f\x00"
    header = b"MThd" + (6).to_bytes(4, "big") + (0).to_bytes(2, "big") + (1).to_bytes(2, "big") + ppq.to_bytes(2, "big")
    return header + b"MTrk" + len(track).to_bytes(4, "big") + track


def write(path, data):
    Path(path).write_bytes(data)


def c_major_scale(velocity=None, duration=480):
    pitches = [60, 62, 64, 65, 67, 69, 71, 72, 74, 76, 77, 79, 81, 83, 84]
    if velocity is None:
        velocities = [56 + (i * 7) % 55 for i in range(len(pitches))]
    else:
        velocities = [velocity] * len(pitches)
    return [
        (i * duration, duration, pitch, velocities[i])
        for i, pitch in enumerate(pitches)
    ]


class EngineTests(unittest.TestCase):
    def setUp(self):
        # Keep fixtures inside the workspace and create the directory in the
        # ordinary way.  tempfile.TemporaryDirectory applies a restrictive
        # mode and is not writable from the DSH Windows sandbox.
        self.root = Path(__file__).resolve().parent / ("_tmp_" + uuid.uuid4().hex[:10])
        self.root.mkdir()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def path(self, name, notes, **kwargs):
        destination = self.root / name
        write(destination, smf(notes, **kwargs))
        return destination

    def test_compact_and_full_payloads_have_no_private_note_dump(self):
        source = self.path("scale.mid", c_major_scale())
        result = S.analyze_extended(str(source))
        self.assertNotEqual(result["status"], "fail")
        self.assertEqual(result["key"]["mode"], "major")
        self.assertEqual(result["key"]["root"], 0)
        self.assertGreater(result["melody"]["step_ratio"], 0.7)
        self.assertTrue(result["closure"]["ends_on_tonic"])
        self.assertNotIn("_notes", S._public(result))
        self.assertNotIn("_pitched_notes", S._public(result))
        self.assertNotIn("_mf", S._public(result))
        self.assertNotIn("humanReview", json.dumps(S._public(result)))
        self.assertNotIn("human_review", json.dumps(S._public(result)))
        self.assertIn("engineering_health", result["score"]["kind"])
        self.assertIsNotNone(result["score"]["overall"])

    def test_empty_file_is_a_gate_failure(self):
        source = self.path("empty.mid", [])
        result = S.analyze_extended(str(source))
        self.assertEqual(result["status"], "fail")
        self.assertIn("empty", result["gate"]["reasons"])
        self.assertFalse(result["rankable"])
        self.assertIsNone(result["score"]["overall"])
        report = S.format_full_report(result)
        self.assertIn("闸门", report)
        self.assertIn("empty", report)

    def test_velocity_gate_and_flat_dynamics_warning(self):
        saturated = S.analyze_extended(str(self.path("saturated.mid", c_major_scale(velocity=127))))
        self.assertEqual(saturated["status"], "fail")
        self.assertIn("velocity_saturation", saturated["gate"]["reasons"])
        near_silent = S.analyze_extended(str(self.path("silent.mid", c_major_scale(velocity=5))))
        self.assertEqual(near_silent["status"], "fail")
        self.assertIn("near_silent", near_silent["gate"]["reasons"])
        flat = S.analyze_extended(str(self.path("flat.mid", c_major_scale(velocity=80))))
        self.assertNotEqual(flat["status"], "fail")
        self.assertIn("flat_dynamics", [risk["code"] for risk in flat["risks"]])

    def test_extreme_density_gate(self):
        notes = [(0, 480, 60 + (i % 12), 70) for i in range(160)]
        source = self.path("dense.mid", notes)
        result = S.analyze_extended(str(source))
        self.assertIn("extreme_density", result["gate"]["reasons"])
        self.assertEqual(result["status"], "fail")

    def test_parse_failure_is_isolated_and_reported(self):
        folder = self.root / "broken-batch"
        folder.mkdir()
        write(folder / "good.mid", smf(c_major_scale()))
        (folder / "broken.mid").write_bytes(b"this is not a MIDI file")
        out = self.root / "broken-out"
        summary, records = S.run_batch(str(folder), out_dir=str(out))
        self.assertEqual(summary["count"], 2)
        self.assertEqual(summary["passed"], 1)
        self.assertEqual(summary["failed"], 1)
        self.assertTrue(summary["failures"][0]["error"])
        self.assertTrue((out / "reports" / "broken.json").is_file())
        broken = json.loads((out / "reports" / "broken.json").read_text(encoding="utf-8"))
        self.assertFalse(broken["ok"])
        good = json.loads((out / "reports" / "good.json").read_text(encoding="utf-8"))
        self.assertTrue(good["ok"])

    def test_batch_writes_all_reports_and_rankings(self):
        folder = self.root / "batch"
        folder.mkdir()
        write(folder / "a.mid", smf(c_major_scale()))
        write(folder / "bad.mid", smf([]))
        out = self.root / "out"
        summary, records = S.run_batch(str(folder), out_dir=str(out), recursive=True)
        self.assertEqual(summary["count"], 2)
        self.assertEqual(summary["passed"], 1)
        self.assertEqual(summary["failed"], 1)
        self.assertTrue((out / "summary.json").is_file())
        self.assertTrue((out / "summary.md").is_file())
        self.assertTrue((out / "reports" / "a.json").is_file())
        self.assertTrue((out / "reports" / "a.md").is_file())
        self.assertTrue((out / "reports" / "bad.json").is_file())
        full = json.loads((out / "reports" / "a.json").read_text(encoding="utf-8"))
        self.assertEqual(full["schema"], "midi-analyze-full/v1")
        self.assertNotIn("_notes", full)
        self.assertNotIn("_pitched_notes", full)
        self.assertEqual(summary["groups"][0]["ranking"][0]["rank"], 1)
        self.assertEqual(summary["groups"][0]["failed"], 1)
        limited = S.limit_summary(summary, 1)
        self.assertEqual(len(limited["groups"][0]["ranking"]), 1)
        self.assertEqual(limited["groups"][0]["total_ranked"], 1)

    def test_manifest_title_fallback_order(self):
        path = self.root / "song.mid"
        info = {"entry": {"title": "T", "name": "N", "id": "I"}}
        self.assertEqual(S._manifest_title(info, path), ("T", "manifest.title"))
        info["entry"].pop("title")
        self.assertEqual(S._manifest_title(info, path), ("N", "manifest.name"))
        info["entry"].pop("name")
        self.assertEqual(S._manifest_title(info, path), ("I", "manifest.id"))
        info["entry"].pop("id")
        self.assertEqual(S._manifest_title(info, path), ("song", "filename"))

    def test_manifest_batch_group_and_declared_form(self):
        folder = self.root / "seed_demo"
        folder.mkdir(parents=True, exist_ok=True)
        scale = [60, 62, 64, 65, 67, 69, 71, 72, 74, 76, 77, 79, 81, 83, 84, 72]
        pieces = []
        for name in ("map_001", "map_002"):
            notes = [(i * 480, 480, pitch, 80 + i) for i, pitch in enumerate(scale)]
            write(folder / f"{name}.mid", smf(notes))
            pieces.append({
                "id": name,
                "midi": f"{name}.mid",
                "form": "A B",
                "tempo": 120,
                "meter": "4/4",
                "bars": 4,
                "durationSeconds": 8.0,
                "noteCount": len(notes),
            })
        manifest = {
            "format": "piano-parkour-maps/v2",
            "tool": "piano_map_generate",
            "params": {"pitch_min": 60},
            "pieces": pieces,
        }
        (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        summary, _ = S.run_batch(str(folder), recursive=True)
        self.assertEqual(summary["count"], 2)
        self.assertEqual(summary["failed"], 0)
        self.assertEqual(summary["groups"][0]["label"], "seed_demo · piano_map_generate")
        card = summary["groups"][0]["ranking"][0]
        self.assertEqual(card["section_source"], "manifest.form")
        self.assertTrue(card["title"].startswith("map_"))
        self.assertEqual(len(summary["groups"][0]["ranking"]), 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
