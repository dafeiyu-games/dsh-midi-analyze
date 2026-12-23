#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Extended assessment for the midi_analyze DSH tool and CLI.

The low-level Standard MIDI File parser lives in ``analyzer.py``.  This module
turns its note/chord data into the compact engineering-health assessment:
melody, harmony, rhythm, structure, closure, evidence-bearing risks, a 1-10
score, batch grouping, manifest merging, and compact summaries.

The score is deliberately called engineering health.  It describes structural
and data-quality issues; it is not a claim about how good the music sounds.
"""

import datetime
import json
import math
import os
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

import analyzer as A


SCORE_WEIGHTS = {
    "rhythm": 0.15,
    "melody": 0.22,
    "harmony": 0.18,
    "structure": 0.20,
    "dynamics": 0.10,
    "closure": 0.15,
}

SCORE_LABELS = {
    "rhythm": "节奏",
    "melody": "旋律",
    "harmony": "和声",
    "structure": "结构",
    "dynamics": "力度",
    "closure": "收束",
}

RISK_LABELS = {
    "parse_warning": "解析警告",
    "empty_bars": "空小节",
    "melody_range_narrow": "旋律音域过挤",
    "melody_range_wide": "旋律音域过散",
    "excessive_leaps": "跳进偏多",
    "excessive_repetition": "重复偏多",
    "monotonous_rhythm": "节奏型重复偏高",
    "flat_dynamics": "力度过平",
    "key_ambiguous": "调性不明确",
    "key_sway": "调性摇摆",
    "out_of_key_melody": "旋律调外音偏多",
    "dissonance_high": "不协和偏高",
    "unresolved_suspensions": "未解决挂留偏多",
    "weak_cadence": "收束未落主音",
    "long_trailing_silence": "末尾空白偏长",
    "manifest_mismatch": "manifest 与实测不一致",
    "no_pitched_notes": "无有音高音符",
}

MAJORITY_VELOCITY_SHARE = 0.90
EXTREME_DENSITY_PER_SEC = 60.0
MIN_REST_SECONDS = 0.05


def now_iso():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def clamp(value, lo, hi):
    return max(lo, min(hi, value))


def _round(value, digits=2):
    if value is None:
        return None
    return round(float(value), digits)


def _pct(value, digits=1):
    if value is None:
        return None
    return round(float(value) * 100.0, digits)


def _norm_path(path):
    return os.path.normcase(os.path.abspath(path))


def _compact_list(items, limit=8):
    return list(items)[:limit]


def _intervals(notes):
    ordered = sorted(notes, key=lambda n: (n["start"], n["pitch"]))
    return [b["pitch"] - a["pitch"] for a, b in zip(ordered, ordered[1:])]


def _merge_gaps(notes, min_gap=MIN_REST_SECONDS, span=None):
    """Return silent-gap statistics within the note span.

    Gaps between consecutive sounding notes are time intervals in seconds.
    The trailing silence after the last note is intentionally excluded here;
    closure reports it separately.
    """
    result = {
        "span_sec": 0.0,
        "rest_sec": 0.0,
        "rest_ratio": 0.0,
        "rest_count": 0,
        "longest_rest_sec": 0.0,
    }
    if not notes:
        return result
    intervals = sorted((float(n["start_sec"]), float(n["end_sec"])) for n in notes)
    merged = []
    for start, end in intervals:
        if not merged or start > merged[-1][1]:
            merged.append([start, end])
        else:
            merged[-1][1] = max(merged[-1][1], end)
    if span:
        lo, hi = span
    else:
        lo, hi = merged[0][0], merged[-1][1]
    total_rest = 0.0
    longest = 0.0
    count = 0
    for left, right in zip(merged, merged[1:]):
        gap = right[0] - left[1]
        if gap > min_gap:
            total_rest += gap
            longest = max(longest, gap)
            count += 1
    span_sec = max(0.0, hi - lo)
    result.update({
        "span_sec": _round(span_sec, 2),
        "rest_sec": _round(total_rest, 2),
        "rest_ratio": _round(total_rest / span_sec, 4) if span_sec > 0 else 0.0,
        "rest_count": count,
        "longest_rest_sec": _round(longest, 2),
    })
    return result


def _sounding_seconds(notes):
    intervals = sorted((float(n["start_sec"]), float(n["end_sec"])) for n in notes)
    if not intervals:
        return 0.0
    total = 0.0
    cur_start, cur_end = intervals[0]
    for start, end in intervals[1:]:
        if start > cur_end:
            total += cur_end - cur_start
            cur_start, cur_end = start, end
        else:
            cur_end = max(cur_end, end)
    total += cur_end - cur_start
    return total


def _skyline_notes(notes):
    by_start = defaultdict(list)
    for note in notes:
        by_start[note["start"]].append(note)
    picked = []
    for start in sorted(by_start):
        picked.append(max(by_start[start], key=lambda n: (n["pitch"], n["dur"])))
    picked.sort(key=lambda n: (n["start"], n["pitch"]))
    return picked


def _melody_group_score(ns, duration, earliest_start):
    poly = A.polyphony_series(ns)
    pitches = sorted(n["pitch"] for n in ns)
    median_pitch = pitches[len(pitches) // 2]
    mean_poly = poly["mean"]
    first_start = min(n["start_sec"] for n in ns)
    last_end = max(n["end_sec"] for n in ns)
    coverage = clamp((last_end - first_start) / max(duration, 0.01), 0.0, 1.0)
    pitch_score = clamp((median_pitch - 36.0) / 48.0, 0.0, 1.0)
    if mean_poly <= 1.15:
        mono_score = 1.0
    elif mean_poly <= 1.5:
        mono_score = 0.8
    elif mean_poly <= 2.2:
        mono_score = 0.5
    elif mean_poly <= 3.2:
        mono_score = 0.25
    else:
        mono_score = 0.1
    early_score = 1.0 if first_start <= earliest_start + max(0.5, duration * 0.05) else 0.5
    score = 0.45 * pitch_score + 0.35 * mono_score + 0.15 * coverage + 0.05 * early_score
    return {
        "score": score,
        "median_pitch": median_pitch,
        "mean_polyphony": mean_poly,
        "note_count": len(ns),
        "first_start_sec": _round(first_start, 2),
        "coverage": coverage,
        "mono_score": mono_score,
    }


def choose_melody(res, manifest_entry=None):
    """Pick a lead line and return the private note list plus provenance."""
    pitched = list(res.get("_pitched_notes") or [])
    if not pitched:
        return {
            "available": False,
            "note_count": 0,
            "source": None,
            "method": None,
            "confidence": None,
            "candidates": [],
            "_notes": [],
        }

    duration = float(res.get("duration_sec") or 0.0)
    entry = manifest_entry or {}
    tool = str(entry.get("tool") or "")
    fmt = str(entry.get("format") or "")
    params = entry.get("params") or {}
    notes = []
    source = None
    method = None
    confidence = None
    hint_used = False

    if tool == "piano_piece_generate" or fmt.startswith("piano-pieces/"):
        notes = [n for n in pitched if n["track"] == 0]
        if notes:
            method = "manifest: right-hand track 0"
            confidence = "high"
            hint_used = True
    elif tool == "piano_map_generate" or fmt.startswith("piano-parkour-maps/"):
        pmin = params.get("pitch_min")
        if isinstance(pmin, (int, float)):
            notes = [n for n in pitched if n["pitch"] >= float(pmin)]
            if notes:
                method = "manifest: melody pitch >= pitch_min (%s)" % pmin
                confidence = "high"
                hint_used = True

    if not notes:
        groups = defaultdict(list)
        for note in pitched:
            groups[(note["track"], note["ch"])].append(note)
        earliest_start = min(n["start_sec"] for n in pitched)
        scored = []
        for (track, ch), ns in groups.items():
            scored.append((_melody_group_score(ns, duration, earliest_start), track, ch, ns))
        scored.sort(key=lambda item: item[0]["score"], reverse=True)
        best, track, ch, ns = scored[0]
        all_same_start = len({n["start"] for n in ns}) == len(ns)
        mean_poly = best["mean_polyphony"]
        if mean_poly > 1.25 and not all_same_start:
            notes = _skyline_notes(ns)
            method = "generic: skyline of selected voice"
            confidence = "low" if mean_poly > 2.0 else ("medium" if len(scored) == 1 else "low")
        else:
            notes = list(ns)
            method = "generic: selected monophonic voice"
            if len(scored) == 1:
                confidence = "high" if mean_poly <= 1.2 else "medium"
            else:
                margin = best["score"] - scored[1][0]["score"]
                confidence = "high" if margin >= 0.12 and mean_poly <= 1.2 else (
                    "medium" if margin >= 0.05 else "low")
        source = {"track": track + 1, "channel": ch + 1}
        candidates = [
            {
                "track": item[1] + 1,
                "channel": item[2] + 1,
                "score": _round(item[0]["score"], 3),
                "note_count": item[0]["note_count"],
                "median_pitch": item[0]["median_pitch"],
                "mean_polyphony": _round(item[0]["mean_polyphony"], 2),
            }
            for item in scored[:3]
        ]
    else:
        first = min(notes, key=lambda n: (n["start"], n["pitch"]))
        source = {"track": first["track"] + 1, "channel": first["ch"] + 1}
        candidates = []

    if not notes:
        return {
            "available": False,
            "note_count": 0,
            "source": None,
            "method": None,
            "confidence": None,
            "candidates": [],
            "_notes": [],
        }
    notes = sorted(notes, key=lambda n: (n["start"], n["pitch"]))
    return {
        "available": True,
        "note_count": len(notes),
        "source": source,
        "method": method,
        "confidence": confidence,
        "manifest_hint_used": hint_used,
        "candidates": candidates,
        "_notes": notes,
    }


def _quantize_durations(notes, ppq):
    return [max(1, int(round(n["dur"] / ppq * 4.0))) for n in notes]


def _motif_stats(notes, ppq, window=4):
    result = {
        "window_notes": window,
        "window_count": 0,
        "interval_repeat_rate": 0.0,
        "full_repeat_rate": 0.0,
        "top_motif": None,
    }
    if len(notes) < window:
        return result
    ordered = sorted(notes, key=lambda n: (n["start"], n["pitch"]))
    durations = _quantize_durations(ordered, ppq)
    interval_sigs = []
    full_sigs = []
    for i in range(0, len(ordered) - window + 1):
        chunk = ordered[i:i + window]
        pitches = [n["pitch"] for n in chunk]
        interval_sig = tuple(b - a for a, b in zip(pitches, pitches[1:]))
        rhy_sig = tuple(durations[i:i + window])
        interval_sigs.append(interval_sig)
        full_sigs.append((interval_sig, rhy_sig))
    if not interval_sigs:
        return result
    interval_counts = Counter(interval_sigs)
    full_counts = Counter(full_sigs)
    result["window_count"] = len(interval_sigs)
    result["interval_repeat_rate"] = _round(
        (len(interval_sigs) - len(interval_counts)) / len(interval_sigs), 4)
    result["full_repeat_rate"] = _round(
        (len(full_sigs) - len(full_counts)) / len(full_sigs), 4)
    top_sig, top_count = interval_counts.most_common(1)[0]
    result["top_motif"] = {"intervals": list(top_sig), "count": top_count}
    return result


def _duration_entropy(notes, ppq):
    if not notes:
        return 0.0
    values = _quantize_durations(notes, ppq)
    counts = Counter(values)
    total = sum(counts.values())
    if len(counts) <= 1:
        return 0.0
    entropy = -sum((c / total) * math.log(c / total) for c in counts.values())
    return _round(entropy / math.log(len(counts)), 4)


def _syncopation_stats(notes, ppq):
    if not notes:
        return {"syncopation_count": 0, "syncopation_rate": 0.0}
    count = 0
    for note in notes:
        off_beat = note["start"] % ppq != 0
        next_quarter = (note["start"] // ppq + 1) * ppq
        if off_beat and note["end"] > next_quarter:
            count += 1
    return {
        "syncopation_count": count,
        "syncopation_rate": _round(count / len(notes), 4),
    }


def _rhythm_repetition(notes, ppq, bar_ticks):
    if not notes or not bar_ticks:
        return {"rhythm_repetition_rate": 0.0, "top_rhythm_pattern": None}
    sixteenth = max(1.0, ppq / 4.0)
    by_bar = defaultdict(list)
    for note in notes:
        bar = note["start"] // bar_ticks
        offset = int(round((note["start"] % bar_ticks) / sixteenth))
        dur = max(1, int(round(note["dur"] / sixteenth)))
        by_bar[bar].append((offset, dur))
    patterns = []
    for bar in sorted(by_bar):
        patterns.append(tuple(sorted(by_bar[bar])))
    if not patterns:
        return {"rhythm_repetition_rate": 0.0, "top_rhythm_pattern": None}
    counts = Counter(patterns)
    top_pattern, top_count = counts.most_common(1)[0]
    return {
        "rhythm_repetition_rate": _round((len(patterns) - len(counts)) / len(patterns), 4),
        "top_rhythm_pattern": {
            "notes": [list(item) for item in top_pattern],
            "count": top_count,
            "bar_count": len(patterns),
        },
    }


def _in_key_rate(notes, key):
    if not notes or not key:
        return None
    scale = set(key.get("scale_pcs") or [])
    if not scale:
        return None
    total = sum(n["dur"] for n in notes) or 1
    inside = sum(n["dur"] for n in notes if n["pitch"] % 12 in scale)
    return _round(inside / total, 4)


def _contour(notes):
    if len(notes) < 3:
        return {"label": "insufficient", "net_semitones": 0, "slope": 0.0}
    ordered = sorted(notes, key=lambda n: (n["start"], n["pitch"]))
    pitches = [n["pitch"] for n in ordered]
    count = len(pitches)
    start, end = pitches[0], pitches[-1]
    peak = max(range(count), key=lambda i: pitches[i])
    trough = min(range(count), key=lambda i: pitches[i])
    mean_x = (count - 1) / 2.0
    mean_y = sum(pitches) / count
    denom = sum((i - mean_x) ** 2 for i in range(count)) or 1.0
    slope = sum((i - mean_x) * (pitches[i] - mean_y) for i in range(count)) / denom
    pitch_range = max(pitches) - min(pitches)
    peak_pos = peak / max(1, count - 1)
    trough_pos = trough / max(1, count - 1)
    net = end - start
    if count < 4 or pitch_range < 3:
        label = "narrow"
    elif 0.2 <= peak_pos <= 0.8 and start <= pitches[peak] - 3 and end <= pitches[peak] - 3:
        label = "arch"
    elif 0.2 <= trough_pos <= 0.8 and start >= pitches[trough] + 3 and end >= pitches[trough] + 3:
        label = "valley"
    elif slope > 0.15 and net >= 4:
        label = "rising"
    elif slope < -0.15 and net <= -4:
        label = "falling"
    else:
        label = "wave"
    return {
        "label": label,
        "net_semitones": net,
        "slope": _round(slope, 3),
        "peak_pos": _round(peak_pos, 3),
        "trough_pos": _round(trough_pos, 3),
        "range_semitones": pitch_range,
    }


def analyze_melody(melody_notes, key, res):
    if not melody_notes:
        return {
            "available": False,
            "note_count": 0,
            "reason": "no pitched melody notes",
        }
    ppq = res.get("ppq") or 480
    ordered = sorted(melody_notes, key=lambda n: (n["start"], n["pitch"]))
    intervals = _intervals(ordered)
    step = sum(1 for x in intervals if abs(x) <= 2)
    leaps = [x for x in intervals if abs(x) > 2]
    repeated = sum(1 for x in intervals if x == 0)
    up = sum(1 for x in intervals if x > 0)
    down = sum(1 for x in intervals if x < 0)
    pitches = [n["pitch"] for n in ordered]
    lo, hi = min(pitches), max(pitches)
    last_end = max(n["end_sec"] for n in ordered)
    first_start = min(n["start_sec"] for n in ordered)
    bar_ticks = res.get("_bar_ticks")
    rest = _merge_gaps(ordered, min_gap=MIN_REST_SECONDS,
                       span=(first_start, last_end))
    syncopation = _syncopation_stats(ordered, ppq)
    rhythm_rep = _rhythm_repetition(ordered, ppq, bar_ticks)
    motif = _motif_stats(ordered, ppq, window=4)
    quant_durations = _quantize_durations(ordered, ppq)
    return {
        "available": True,
        "note_count": len(ordered),
        "first_onset_sec": _round(first_start, 2),
        "last_end_sec": _round(last_end, 2),
        "span_sec": _round(max(0.0, last_end - first_start), 2),
        "density_per_sec": _round(len(ordered) / max(last_end - first_start, 0.01), 2),
        "interval_count": len(intervals),
        "step_ratio": _round(step / len(intervals), 4) if intervals else None,
        "leap_ratio": _round(len(leaps) / len(intervals), 4) if intervals else None,
        "repeated_note_ratio": _round(repeated / len(intervals), 4) if intervals else None,
        "up_ratio": _round(up / len(intervals), 4) if intervals else None,
        "down_ratio": _round(down / len(intervals), 4) if intervals else None,
        "max_leap_semitones": max((abs(x) for x in intervals), default=0),
        "leaps_over_octave": sum(1 for x in intervals if abs(x) > 12),
        "range_semitones": hi - lo,
        "lowest_midi": lo,
        "highest_midi": hi,
        "lowest_name": A.fmt_pitch(lo),
        "highest_name": A.fmt_pitch(hi),
        "contour": _contour(ordered),
        "in_key_rate": _in_key_rate(ordered, key),
        "motif": motif,
        "rest": rest,
        "syncopation": syncopation,
        "rhythm_repetition": rhythm_rep,
        "duration_classes": len(set(quant_durations)),
        "duration_entropy": _duration_entropy(ordered, ppq),
        "swing": A.detect_swing(ordered, ppq),
    }


def key_stability(pitched_notes, key, duration):
    if not pitched_notes or not key:
        return {"available": False, "reason": "no pitched notes or key"}
    if len(pitched_notes) < 32 or duration < 4.0:
        return {"available": False, "reason": "too little material for segmented key check"}
    start = min(n["start_sec"] for n in pitched_notes)
    end = max(n["end_sec"] for n in pitched_notes)
    if end - start < 1.0:
        return {"available": False, "reason": "too short for segmented key check"}
    segments = []
    for index in range(4):
        lo = start + (end - start) * index / 4.0
        hi = start + (end - start) * (index + 1) / 4.0
        seg_notes = [n for n in pitched_notes if lo <= n["start_sec"] < hi]
        if len(seg_notes) < 12:
            continue
        est = A.estimate_key_extended(seg_notes, None, final_bonus=False)
        in_key = _in_key_rate(seg_notes, key)
        est_scale = set(est.get("scale_pcs") or [])
        global_scale = set(key.get("scale_pcs") or [])
        segments.append({
            "index": index + 1,
            "start_sec": _round(lo, 2),
            "end_sec": _round(hi, 2),
            "note_count": len(seg_notes),
            "root": est["root"],
            "mode": est["mode"],
            "name": est["name"],
            "confidence_label": est["confidence_label"],
            "in_key_rate": in_key,
            "scale_matches_global": bool(est_scale == global_scale),
        })
    if len(segments) < 2:
        return {"available": False, "reason": "fewer than two usable time segments"}
    root_agree = sum(1 for seg in segments if seg["root"] == key["root"]) / len(segments)
    mode_agree = sum(1 for seg in segments if seg["mode"] == key["mode"]) / len(segments)
    scale_agree = sum(1 for seg in segments if seg["scale_matches_global"]) / len(segments)
    in_key_values = [seg["in_key_rate"] for seg in segments if seg["in_key_rate"] is not None]
    in_key_mean = sum(in_key_values) / len(in_key_values) if in_key_values else None
    sway = bool(
        (in_key_mean is not None and in_key_mean < 0.75) or
        (scale_agree < 0.75 and root_agree < 0.5)
    )
    return {
        "available": True,
        "segment_count": len(segments),
        "root_agreement": _round(root_agree, 4),
        "mode_agreement": _round(mode_agree, 4),
        "scale_agreement": _round(scale_agree, 4),
        "in_key_rate_mean": _round(in_key_mean, 4) if in_key_mean is not None else None,
        "sway": sway,
        "segments": segments,
        "method": "four time-quartile key fits plus in-key agreement with the global scale",
    }


def _density_windows(notes, duration):
    if not notes:
        return {"window_count": 0, "densest": None, "sparsest": None}
    start = min(n["start_sec"] for n in notes)
    end = max(n["end_sec"] for n in notes)
    span = max(end - start, 0.01)
    count = 8 if span >= 12.0 else 4
    width = span / count
    windows = []
    for index in range(count):
        lo = start + index * width
        hi = lo + width
        hits = sum(1 for n in notes if lo <= n["start_sec"] < hi)
        windows.append({
            "index": index + 1,
            "start_sec": _round(lo, 2),
            "end_sec": _round(hi, 2),
            "notes": hits,
            "density_per_sec": _round(hits / max(width, 0.01), 2),
        })
    densest = max(windows, key=lambda w: w["density_per_sec"])
    sparsest = min(windows, key=lambda w: w["density_per_sec"])
    return {
        "window_count": count,
        "window_sec": _round(width, 2),
        "windows": windows,
        "densest": densest,
        "sparsest": sparsest,
    }


def _grid_feel(rhythm):
    value = rhythm.get("grid_16th_pct")
    if value is None:
        return None
    if value >= 90.0:
        return "quantized-16th"
    if value >= 70.0:
        return "mostly-gridded"
    if value >= 50.0:
        return "loosely-gridded"
    return "loose/rubato-like"


def analyze_rhythm_ext(res, key, melody_notes):
    all_notes = list(res.get("_notes") or [])
    rhythm = res.get("rhythm") or {}
    if not all_notes:
        return rhythm
    duration = float(res.get("duration_sec") or 0.0)
    first_start = min(n["start_sec"] for n in all_notes)
    last_end = max(n["end_sec"] for n in all_notes)
    rest_all = _merge_gaps(all_notes, span=(first_start, last_end))
    rest_melody = None
    if melody_notes:
        rest_melody = _merge_gaps(
            melody_notes,
            span=(min(n["start_sec"] for n in melody_notes),
                  max(n["end_sec"] for n in melody_notes)),
        )
    windows = _density_windows(all_notes, duration)
    in_key_all = _in_key_rate(all_notes, key)
    rhythm.update({
        "rest": rest_all,
        "melody_rest": rest_melody,
        "leading_silence_sec": _round(max(0.0, first_start), 2),
        "trailing_silence_sec": _round(max(0.0, duration - last_end), 2),
        "sounding_seconds": _round(_sounding_seconds(all_notes), 2),
        "in_key_rate": in_key_all,
        "density_windows": windows,
        "grid_feel": _grid_feel(rhythm),
    })
    if melody_notes:
        melody_stats = analyze_melody(melody_notes, key, res)
        rhythm["melody_syncopation"] = melody_stats.get("syncopation")
        rhythm["melody_swing"] = melody_stats.get("swing")
        rhythm["melody_rhythm_repetition"] = melody_stats.get("rhythm_repetition")
        rhythm["melody_duration_classes"] = melody_stats.get("duration_classes")
        rhythm["melody_duration_entropy"] = melody_stats.get("duration_entropy")
    return rhythm


def _named_slots(slots):
    return [slot for slot in slots if slot.get("chord")]


def _collapsed_slots(slots):
    seq = []
    for slot in slots:
        if not slot.get("chord"):
            continue
        if not seq or seq[-1].get("chord") != slot.get("chord"):
            seq.append(slot)
    return seq


def _chord_template(quality):
    for name, template in A.CHORD_TEMPLATES:
        if name == quality:
            return tuple(template)
    return (0, 4, 7)


def _is_strong_beat(start_tick, bar_ticks, ppq, time_sig):
    if not bar_ticks:
        return False
    den = 4
    num = 4
    try:
        num, den = (int(x) for x in str(time_sig or "4/4").split("/"))
    except Exception:
        pass
    rel = start_tick % bar_ticks
    positions = [0.0]
    if den == 4 and num >= 4:
        positions.append(2.0 * ppq)
    elif den == 8 and num >= 6:
        positions.append(1.5 * ppq)
    tolerance = max(1.0, ppq / 32.0)
    return any(abs(rel - pos) <= tolerance for pos in positions)


def _matching_chord_template(slot):
    quality = slot.get("quality")
    return set(_chord_template(quality))


def analyze_harmony_ext(res, key, melody_notes):
    slots = list(res.get("_chord_slots") or [])
    named = _named_slots(slots)
    seq = _collapsed_slots(slots)
    pitched = list(res.get("_pitched_notes") or [])
    grid = res.get("_grid")
    ppq = res.get("ppq") or 480
    bars = int((res.get("structure") or {}).get("bars") or 0)
    arrangement = res.get("texture") or {}
    existing_chords = res.get("chords") or {}
    harmony = {
        "available": bool(named),
        "chord_slot_count": len(slots),
        "named_chord_slots": len(named),
        "chord_slot_coverage": _round(len(named) / len(slots), 4) if slots else None,
        "progression_count": len(seq),
        "progression": [
            {
                "slot": slot.get("slot"),
                "bar": _round(
                    ((slot.get("slot") or 0) * (grid or 0)) /
                    max(1, (res.get("_bar_ticks") or 1)) + 1, 2),
                "chord": slot.get("chord"),
                "roman": slot.get("roman"),
            }
            for slot in seq[:64]
        ],
        "top_chords": existing_chords.get("top"),
        "top_roman": existing_chords.get("top_roman"),
    }
    changes = max(0, len(seq) - 1)
    harmony["changes"] = changes
    harmony["changes_per_bar"] = _round(changes / max(1, bars), 3)
    if seq and grid:
        durations = []
        for index, slot in enumerate(seq):
            start = (slot.get("slot") or 0) * grid
            if index + 1 < len(seq):
                end = (seq[index + 1].get("slot") or 0) * grid
            else:
                end = start + grid
            durations.append(max(grid, end - start))
        mean_beats = (sum(durations) / len(durations)) / ppq
        harmony["mean_chord_duration_beats"] = _round(mean_beats, 2)
        if harmony["changes_per_bar"] > 0:
            harmony["harmonic_rhythm"] = (
                "slow" if harmony["changes_per_bar"] < 0.4 else
                "moderate" if harmony["changes_per_bar"] < 1.2 else "fast"
            )
        else:
            harmony["harmonic_rhythm"] = "slow"
    else:
        harmony["mean_chord_duration_beats"] = None
        harmony["harmonic_rhythm"] = None

    time_sig = ((res.get("time_signatures") or [{}])[0] or {}).get("sig", "4/4")
    bar_ticks = res.get("_bar_ticks")
    eligible = 0
    strong_hits = 0
    for note in melody_notes or []:
        if not _is_strong_beat(note["start"], bar_ticks, ppq, time_sig):
            continue
        if not grid:
            continue
        slot_index = note["start"] // grid
        if slot_index < 0 or slot_index >= len(slots):
            continue
        slot = slots[slot_index]
        if not slot.get("chord"):
            continue
        eligible += 1
        tones = _matching_chord_template(slot)
        if (note["pitch"] - slot.get("root", 0)) % 12 in tones:
            strong_hits += 1
    harmony["strong_beat_chord_tone"] = {
        "available": eligible > 0,
        "eligible_notes": eligible,
        "chord_tone_hits": strong_hits,
        "ratio": _round(strong_hits / eligible, 4) if eligible else None,
    }

    all_melody_eligible = 0
    all_melody_hits = 0
    if grid:
        for note in melody_notes or []:
            slot_index = note["start"] // grid
            if slot_index < 0 or slot_index >= len(slots):
                continue
            slot = slots[slot_index]
            if not slot.get("chord"):
                continue
            all_melody_eligible += 1
            if (note["pitch"] - slot.get("root", 0)) % 12 in _matching_chord_template(slot):
                all_melody_hits += 1
    harmony["melody_chord_tone"] = {
        "available": all_melody_eligible > 0,
        "eligible_notes": all_melody_eligible,
        "chord_tone_hits": all_melody_hits,
        "ratio": _round(all_melody_hits / all_melody_eligible, 4) if all_melody_eligible else None,
    }

    mean_poly = float(arrangement.get("mean_polyphony") or 0.0)
    can_judge_vertical = bool(named) and mean_poly >= 1.2
    if can_judge_vertical and grid:
        total_mass = 0.0
        non_chord_mass = 0.0
        harsh_mass = 0.0
        harsh_examples = []
        harsh_events = 0
        harsh_intervals = {1, 2, 6, 10, 11}
        for slot in named:
            start = (slot.get("slot") or 0) * grid
            end = start + grid
            tones = _matching_chord_template(slot)
            root = slot.get("root", 0)
            chord_pcs = {(root + interval) % 12 for interval in tones}
            for note in pitched:
                overlap = min(float(note["end"]), float(end)) - max(float(note["start"]), float(start))
                if overlap <= 0:
                    continue
                total_mass += overlap
                pc = note["pitch"] % 12
                if pc in chord_pcs:
                    continue
                non_chord_mass += overlap
                if any((pc - tone) % 12 in harsh_intervals for tone in chord_pcs):
                    harsh_mass += overlap
                    harsh_events += 1
                    if len(harsh_examples) < 5:
                        harsh_examples.append({
                            "time_sec": _round(note["start_sec"], 2),
                            "pitch": A.fmt_pitch(note["pitch"]),
                            "chord": slot.get("chord"),
                        })
        harmony["dissonance"] = {
            "available": True,
            "harsh_events": harsh_events,
            "harsh_mass_ratio": _round(harsh_mass / total_mass, 4) if total_mass else 0.0,
            "non_chord_mass_ratio": _round(non_chord_mass / total_mass, 4) if total_mass else 0.0,
            "examples": harsh_examples,
            "method": "sounding-note duration outside the detected chord; harsh = semitone/second/tritone/seventh against a chord tone",
        }
    else:
        harmony["dissonance"] = {
            "available": False,
            "reason": "no reliable vertical harmony (monophonic or too little chord coverage)",
        }

    suspensions = []
    if can_judge_vertical and grid and len(slots) >= 2:
        suspension_source = list(melody_notes or [])
        by_voice = defaultdict(list)
        for note in suspension_source:
            by_voice[(note["track"], note["ch"])].append(note)
        for ns in by_voice.values():
            ns.sort(key=lambda n: (n["start"], n["pitch"]))
        for index in range(1, len(slots)):
            prev = slots[index - 1]
            cur = slots[index]
            if not prev.get("chord") or not cur.get("chord"):
                continue
            if prev.get("chord") == cur.get("chord"):
                continue
            boundary = index * grid
            prev_pcs = {
                (prev.get("root", 0) + interval) % 12
                for interval in _matching_chord_template(prev)
            }
            cur_pcs = {
                (cur.get("root", 0) + interval) % 12
                for interval in _matching_chord_template(cur)
            }
            for note in suspension_source:
                if not (note["start"] < boundary <= note["end"]):
                    continue
                pc = note["pitch"] % 12
                if pc not in prev_pcs or pc in cur_pcs:
                    continue
                resolved = False
                next_note = None
                for candidate in by_voice[(note["track"], note["ch"])]:
                    if candidate is note:
                        continue
                    if candidate["start"] < note["end"] - 1:
                        continue
                    if candidate["start"] > note["end"] + 2 * ppq:
                        continue
                    next_note = candidate
                    break
                if next_note is not None and abs(next_note["pitch"] - note["pitch"]) <= 2:
                    resolved = True
                mf = res.get("_mf")
                boundary_sec = mf.tick_to_sec(boundary) if mf is not None else None
                suspensions.append({
                    "time_sec": _round(boundary_sec, 2) if boundary_sec is not None else None,
                    "bar": _round(boundary / max(1, bar_ticks or 1) + 1, 2),
                    "pitch": A.fmt_pitch(note["pitch"]),
                    "from_chord": prev.get("chord"),
                    "to_chord": cur.get("chord"),
                    "resolved_by_step": resolved,
                })
    if can_judge_vertical:
        resolved_count = sum(1 for item in suspensions if item["resolved_by_step"])
        harmony["suspensions"] = {
            "available": True,
            "count": len(suspensions),
            "resolved_by_step": resolved_count,
            "resolution_rate": _round(resolved_count / len(suspensions), 4) if suspensions else None,
            "examples": suspensions[:8],
            "method": "a note held across a chord change, consonant with the old chord and foreign to the new one",
        }
    else:
        harmony["suspensions"] = {
            "available": False,
            "reason": "no reliable vertical harmony",
        }
    if existing_chords:
        harmony["detection_note"] = (
            "Chords are inferred from simultaneous notes; monophonic material has low confidence."
            if mean_poly < 1.35 else
            "Chords are detected on a half-bar/beat grid."
        )
    return harmony


def _cosine(a, b):
    if not a or not b:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


def _mean_vector(vectors):
    if not vectors:
        return []
    width = len(vectors[0])
    return [sum(v[i] for v in vectors) / len(vectors) for i in range(width)]


def _bar_features(res, bars, bar_ticks, ppq):
    pitched = list(res.get("_pitched_notes") or [])
    all_notes = list(res.get("_notes") or [])
    features = []
    for bar in range(bars):
        lo = bar * bar_ticks
        hi = (bar + 1) * bar_ticks
        chroma = [0.0] * 12
        onset = [0.0] * 16
        energies = []
        for note in pitched:
            overlap = min(note["end"], hi) - max(note["start"], lo)
            if overlap <= 0:
                continue
            chroma[note["pitch"] % 12] += overlap * (note["vel"] / 127.0)
            bin_index = min(15, int((note["start"] % bar_ticks) / max(1, bar_ticks) * 16))
            onset[bin_index] += 1.0
        for note in all_notes:
            if note["start"] < hi and note["end"] > lo:
                energies.append(note["vel"] / 127.0)
        chroma_total = sum(chroma)
        onset_total = sum(onset)
        if chroma_total:
            chroma = [x / chroma_total for x in chroma]
        if onset_total:
            onset = [x / onset_total for x in onset]
        energy = (sum(energies) / len(energies)) if energies else 0.0
        features.append(chroma + onset + [energy * 0.5])
    return features


def _section_label(index):
    letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    if index < len(letters):
        return letters[index]
    return letters[index % len(letters)] + str(index // len(letters))


def analyze_structure_ext(res, key):
    existing = dict(res.get("structure") or {})
    notes = list(res.get("_notes") or [])
    bars = int(existing.get("bars") or 0)
    bar_ticks = res.get("_bar_ticks")
    ppq = res.get("ppq") or 480
    if not notes or not bars or not bar_ticks:
        existing.update({
            "section_count": 0,
            "sections": [],
            "section_labels": [],
            "section_lengths": [],
            "section_length_cv": None,
            "section_length_balanced": False,
            "repetition_rate": None,
            "novelty_rate": None,
            "novelty_mean": None,
            "empty_bars": [],
            "empty_bar_count": 0,
        })
        return existing

    used_bars = [False] * bars
    for note in notes:
        bar = min(bars - 1, max(0, int(note["start"] // bar_ticks)))
        if 0 <= bar < bars:
            used_bars[bar] = True
        end_bar = min(bars - 1, max(0, int((max(note["end"] - 1, note["start"])) // bar_ticks)))
        if 0 <= end_bar < bars:
            used_bars[end_bar] = True
    empty_bars = [index + 1 for index, used in enumerate(used_bars) if not used]
    features = _bar_features(res, bars, bar_ticks, ppq)
    novelty = [0.0] * bars
    window = 3 if bars >= 12 else 2
    for boundary in range(1, bars):
        left = features[max(0, boundary - window):boundary]
        right = features[boundary:min(bars, boundary + window)]
        if not left or not right:
            continue
        novelty[boundary] = 1.0 - _cosine(_mean_vector(left), _mean_vector(right))
    values = [novelty[i] for i in range(1, bars)]
    mean_novelty = sum(values) / len(values) if values else 0.0
    variance = sum((x - mean_novelty) ** 2 for x in values) / len(values) if values else 0.0
    threshold = max(0.08, mean_novelty + 0.5 * math.sqrt(variance))
    min_length = max(2, min(4, bars // 3))
    candidates = []
    for boundary in range(min_length, bars - min_length + 1):
        if boundary <= 0 or boundary >= bars:
            continue
        if novelty[boundary] < threshold:
            continue
        if novelty[boundary] >= novelty[boundary - 1] and novelty[boundary] >= novelty[boundary + 1]:
            candidates.append((novelty[boundary], boundary))
    candidates.sort(reverse=True)
    selected = []
    for _, boundary in candidates:
        if all(abs(boundary - other) >= min_length for other in selected):
            selected.append(boundary)
    selected.sort()
    fallback_used = False
    if not selected and bars >= 8:
        block = 8 if bars >= 16 else 4
        selected = list(range(block, bars, block))
        fallback_used = True
    edges = [0] + selected + [bars]
    sections = []
    labels = []
    centroids = []
    section_lengths = []
    for index, (start, end) in enumerate(zip(edges, edges[1:])):
        centroid = _mean_vector(features[start:end])
        best_index = None
        best_similarity = 0.0
        for previous_index, previous_centroid in enumerate(centroids):
            similarity = _cosine(centroid, previous_centroid)
            if similarity > best_similarity:
                best_similarity = similarity
                best_index = previous_index
        repeated = best_similarity >= 0.80
        if repeated:
            label = labels[best_index]
        else:
            existing_labels = set(labels)
            next_index = 0
            while _section_label(next_index) in existing_labels:
                next_index += 1
            label = _section_label(next_index)
        labels.append(label)
        centroids.append(centroid)
        length = end - start
        section_lengths.append(length)
        sections.append({
            "index": index + 1,
            "label": label,
            "start_bar": start + 1,
            "end_bar": end,
            "bars": length,
            "repeat_of": (best_index + 1) if repeated else None,
            "similarity": _round(best_similarity, 3) if best_index is not None else None,
            "novelty_at_start": _round(novelty[start], 3) if start > 0 else None,
        })
    later = sections[1:]
    repeated_later = sum(1 for section in later if section["repeat_of"] is not None)
    repetition_rate = repeated_later / len(later) if later else 0.0
    novelty_rate = 1.0 - repetition_rate if later else 1.0
    mean_length = sum(section_lengths) / len(section_lengths) if section_lengths else 0.0
    length_cv = (
        math.sqrt(sum((x - mean_length) ** 2 for x in section_lengths) / len(section_lengths)) /
        mean_length if mean_length else 0.0
    )
    existing.update({
        "section_count": len(sections),
        "sections": sections,
        "section_labels": labels,
        "section_lengths": section_lengths,
        "section_length_cv": _round(length_cv, 3),
        "section_length_balanced": bool(length_cv <= 0.35),
        "repetition_rate": _round(repetition_rate, 4),
        "novelty_rate": _round(novelty_rate, 4),
        "novelty_mean": _round(mean_novelty, 3),
        "novelty_threshold": _round(threshold, 3),
        "section_method": (
            "fallback: equal %d-bar blocks because no strong novelty peak was found" %
            (8 if bars >= 16 else 4)
            if fallback_used else
            "bar-feature novelty peaks; repeated sections are centroid matches"
        ),
        "section_source": "inferred",
        "section_confidence": "low" if fallback_used else "medium",
        "fallback_used": fallback_used,
        "empty_bars": empty_bars[:40],
        "empty_bar_count": len(empty_bars),
    })
    return existing


def _apply_declared_form(structure, form, bars, total_bars):
    """Overlay a generator-declared form when it can be mapped to bars.

    The generator's form is a declaration, not a new measurement.  The inferred
    segmentation is kept under ``inferred`` so both stay visible.
    """
    if not isinstance(form, str) or not form.strip() or not bars:
        return False
    tokens = [token for token in re.split(r"[\s,;|]+", form.strip()) if token]
    if not tokens or len(tokens) > 128 or bars % len(tokens) != 0:
        return False
    inferred_keys = [
        "section_count", "sections", "section_labels", "section_lengths",
        "section_length_cv", "section_length_balanced", "repetition_rate",
        "novelty_rate", "novelty_mean", "section_method", "section_source",
    ]
    structure["inferred"] = {
        key: structure.get(key) for key in inferred_keys if key in structure
    }
    length = bars // len(tokens)
    sections = []
    labels = []
    lengths = []
    seen = {}
    later = 0
    repeated_later = 0
    for index, token in enumerate(tokens):
        base = re.sub(r"['’`*]+$", "", token) or token
        repeat_of = seen.get(base)
        if index > 0:
            later += 1
            if repeat_of is not None:
                repeated_later += 1
        if repeat_of is None:
            seen[base] = index + 1
        sections.append({
            "index": index + 1,
            "label": token,
            "start_bar": index * length + 1,
            "end_bar": (index + 1) * length,
            "bars": length,
            "repeat_of": repeat_of,
            "similarity": None,
            "novelty_at_start": None,
        })
        labels.append(token)
        lengths.append(length)
    repetition_rate = repeated_later / later if later else 0.0
    structure.update({
        "section_count": len(sections),
        "sections": sections,
        "section_labels": labels,
        "section_lengths": lengths,
        "section_length_cv": 0.0,
        "section_length_balanced": True,
        "repetition_rate": _round(repetition_rate, 4),
        "novelty_rate": _round(1.0 - repetition_rate, 4),
        "section_source": "manifest.form",
        "section_confidence": "high",
        "fallback_used": False,
        "section_method": "declared form tokens with uniform section lengths; inferred segmentation kept under 'inferred'",
        "declared_form": form,
        "declared_section_bars": length,
        "total_bars": total_bars,
    })
    return True


def analyze_closure(res, key, melody_notes, pitched_notes):
    slots = list(res.get("_chord_slots") or [])
    seq = _collapsed_slots(slots)
    ppq = res.get("ppq") or 480
    duration = float(res.get("duration_sec") or 0.0)
    all_notes = list(res.get("_notes") or [])
    if not key or not pitched_notes:
        return {
            "available": False,
            "reason": "no pitched material or key",
            "trailing_silence_sec": _round(max(0.0, duration - max((n["end_sec"] for n in all_notes), default=0.0)), 2),
        }
    final_note = None
    if melody_notes:
        final_note = max(melody_notes, key=lambda n: (n.get("end", 0), n.get("start", 0), n.get("pitch", 0)))
    elif pitched_notes:
        final_note = max(pitched_notes, key=lambda n: (n.get("end", 0), n.get("start", 0), n.get("pitch", 0)))
    final_chord = seq[-1] if seq else None
    last_two = seq[-2:] if seq else []
    final_is_tonic = bool(final_chord and final_chord.get("root") == key["root"])
    final_note_pc = final_note["pitch"] % 12 if final_note else None
    ends_on_tonic = bool(final_note_pc == key["root"]) if final_note_pc is not None else False
    cadence = "unknown"
    if final_chord and len(seq) >= 2:
        prev_root = seq[-2].get("root")
        last_root = final_chord.get("root")
        dominant = (key["root"] + 7) % 12
        subdominant = (key["root"] + 5) % 12
        if last_root == key["root"]:
            if prev_root == dominant:
                cadence = "authentic"
            elif prev_root == subdominant:
                cadence = "plagal"
            else:
                cadence = "tonic-arrival"
        elif last_root == dominant:
            cadence = "half"
        elif prev_root == dominant and last_root == (key["root"] + 9) % 12:
            cadence = "deceptive"
        else:
            cadence = "other"
    last_chord_text = final_chord.get("chord") if final_chord else None
    final_note_dur_beats = final_note["dur"] / ppq if final_note else None
    closure = {
        "available": True,
        "final_note": {
            "pitch": final_note["pitch"],
            "name": A.fmt_pitch(final_note["pitch"]),
            "pitch_class": final_note_pc,
            "duration_beats": _round(final_note_dur_beats, 2),
            "sustained": bool(final_note_dur_beats and final_note_dur_beats >= 2.0),
        },
        "ends_on_tonic": ends_on_tonic,
        "final_chord": {
            "available": bool(final_chord),
            "chord": last_chord_text,
            "roman": final_chord.get("roman") if final_chord else None,
            "root": final_chord.get("root") if final_chord else None,
            "quality": final_chord.get("quality") if final_chord else None,
            "is_tonic": final_is_tonic,
        },
        "last_two_chords": [
            {"chord": slot.get("chord"), "roman": slot.get("roman")}
            for slot in last_two
        ],
        "cadence_type": cadence,
        "closure_ok": bool(ends_on_tonic and (final_is_tonic if final_chord else True)),
        "trailing_silence_sec": _round(max(0.0, duration - max((n["end_sec"] for n in all_notes), default=0.0)), 2),
        "method": "last melody/lead note versus the estimated tonic; final detected chord",
    }
    return closure


def _load_manifest_file(path):
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            data = json.load(handle)
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    pieces = data.get("pieces")
    if not isinstance(pieces, list):
        return None
    return data


def _manifest_paths_for_source(source, recursive):
    source = os.path.abspath(source)
    if os.path.isfile(source):
        start = os.path.dirname(source)
        paths = []
        current = start
        for _ in range(6):
            candidate = os.path.join(current, "manifest.json")
            if os.path.isfile(candidate):
                paths.append(candidate)
            parent = os.path.dirname(current)
            if parent == current:
                break
            current = parent
        return paths
    paths = []
    if recursive:
        for root, _, files in os.walk(source):
            if "manifest.json" in files:
                paths.append(os.path.join(root, "manifest.json"))
    else:
        candidate = os.path.join(source, "manifest.json")
        if os.path.isfile(candidate):
            paths.append(candidate)
    paths.sort()
    return paths


def build_manifest_index(source, recursive=True):
    """Map absolute MIDI paths to their nearest generator manifest entry."""
    index = {}
    for manifest_path in _manifest_paths_for_source(source, recursive):
        data = _load_manifest_file(manifest_path)
        if not data:
            continue
        base = os.path.dirname(manifest_path)
        for entry in data.get("pieces") or []:
            if not isinstance(entry, dict):
                continue
            midi_name = entry.get("midi") or entry.get("file") or entry.get("path")
            if not isinstance(midi_name, str) or not midi_name.strip():
                continue
            midi_path = os.path.abspath(os.path.join(base, midi_name))
            key = _norm_path(midi_path)
            info = {
                "manifest_path": os.path.abspath(manifest_path),
                "manifest_dir": base,
                "format": data.get("format"),
                "tool": data.get("tool"),
                "batch_seed": data.get("batch_seed"),
                "params": data.get("params") if isinstance(data.get("params"), dict) else {},
                "rules": data.get("rules") if isinstance(data.get("rules"), dict) else {},
                "entry": entry,
            }
            previous = index.get(key)
            if previous is None:
                index[key] = info
                continue
            prev_depth = len(Path(previous["manifest_dir"]).parts)
            cur_depth = len(Path(base).parts)
            midi_depth = len(Path(midi_path).parts)
            if abs(cur_depth - midi_depth) < abs(prev_depth - midi_depth):
                index[key] = info
    return index


def _manifest_title(info, path):
    if info:
        entry = info.get("entry") or {}
        for field in ("title", "name", "id"):
            value = entry.get(field)
            if isinstance(value, str) and value.strip():
                return value.strip(), "manifest.%s" % field
    return Path(path).stem, "filename"


def _declared_root(mode_text, key_text):
    if not isinstance(key_text, str):
        return None
    match = re.match(r"^([A-Ga-g])([#b]?)$", key_text.strip())
    if not match:
        return None
    name = match.group(1).upper() + match.group(2)
    return A.NOTE_PC.get(name)


def attach_manifest(res, info, file_abs):
    title, title_source = _manifest_title(info, file_abs)
    res["title"] = title
    res["title_source"] = title_source
    if not info:
        res["manifest"] = {
            "found": False,
            "title_source": title_source,
        }
        return
    entry = info.get("entry") or {}
    declared = {}
    for field in (
        "title", "name", "id", "key", "mode", "tempo", "meter", "bars",
        "durationSeconds", "form", "noteCount", "leftHandCount", "bassCount",
        "wallCount", "restCount", "sectionCount", "trackCount",
        "leftHandTextures",
    ):
        if field in entry:
            declared[field] = entry[field]
    checks = []

    def add_check(field, declared_value, measured_value, status):
        checks.append({
            "field": field,
            "declared": declared_value,
            "measured": measured_value,
            "status": status,
        })

    if "tempo" in declared and isinstance(declared["tempo"], (int, float)):
        measured = (res.get("tempo") or {}).get("initial_bpm")
        add_check(
            "tempo", declared["tempo"], measured,
            "match" if measured is not None and abs(float(measured) - float(declared["tempo"])) <= 0.5 else "mismatch",
        )
    if "meter" in declared:
        measured = ((res.get("time_signatures") or [{}])[0] or {}).get("sig")
        add_check("meter", declared["meter"], measured,
                  "match" if measured == declared["meter"] else "mismatch")
    if "bars" in declared:
        measured = (res.get("structure") or {}).get("bars")
        add_check("bars", declared["bars"], measured,
                  "match" if measured == declared["bars"] else "mismatch")
    if "durationSeconds" in declared and isinstance(declared["durationSeconds"], (int, float)):
        measured = res.get("duration_sec")
        tolerance = max(0.2, abs(float(declared["durationSeconds"])) * 0.005)
        add_check(
            "durationSeconds", declared["durationSeconds"], measured,
            "match" if measured is not None and abs(float(measured) - float(declared["durationSeconds"])) <= tolerance else "mismatch",
        )
    if "noteCount" in declared:
        known_melody_tool = info.get("tool") in ("piano_map_generate", "piano_piece_generate")
        measured = (res.get("melody") or {}).get("note_count") if known_melody_tool else res.get("note_count")
        add_check("noteCount", declared["noteCount"], measured,
                  "match" if measured == declared["noteCount"] else "mismatch")
    if "leftHandCount" in declared:
        measured = None
        if info.get("tool") == "piano_piece_generate":
            measured = sum(1 for n in (res.get("_pitched_notes") or []) if n["track"] == 1)
        elif info.get("tool") == "piano_map_generate":
            pmin = (info.get("params") or {}).get("pitch_min")
            if isinstance(pmin, (int, float)):
                measured = sum(1 for n in (res.get("_pitched_notes") or []) if n["pitch"] < float(pmin))
        if measured is not None:
            add_check("leftHandCount", declared["leftHandCount"], measured,
                      "match" if measured == declared["leftHandCount"] else "mismatch")
    if "key" in declared and "mode" in declared:
        declared_root = _declared_root(None, declared.get("key"))
        measured_key = res.get("key") or {}
        declared_mode = str(declared.get("mode") or "")
        measured_mode = measured_key.get("mode")
        if declared_root is not None and measured_mode:
            if measured_key.get("root") == declared_root and measured_mode == declared_mode:
                status = "match"
            elif set((declared_root + offset) % 12 for offset in A.MODE_SCALES.get(declared_mode, ()))\
                    == set(measured_key.get("scale_pcs") or []):
                status = "compatible-scale"
            else:
                status = "differs"
            add_check(
                "key/mode",
                "%s %s" % (declared.get("key"), declared.get("mode")),
                measured_key.get("name"),
                status,
            )
    mismatches = [check["field"] for check in checks if check["status"] == "mismatch"]
    form = entry.get("form")
    if form and isinstance(res.get("structure"), dict):
        structure = res["structure"]
        total_bars = structure.get("bars")
        applied = _apply_declared_form(structure, form, total_bars, total_bars)
        if not applied:
            structure["declared_form"] = form
    res["manifest"] = {
        "found": True,
        "path": info.get("manifest_path"),
        "format": info.get("format"),
        "tool": info.get("tool"),
        "batch_seed": info.get("batch_seed"),
        "id": entry.get("id"),
        "title": title,
        "title_source": title_source,
        "declared": declared,
        "checks": checks,
        "mismatches": mismatches,
        "stated_form_applied": bool(form and (res.get("structure") or {}).get("section_source") == "manifest.form"),
        "note": "key/mode is an estimate check, not a generated-file structural mismatch",
    }


def _risk(code, severity, message, evidence, penalties=None, dimension=None):
    return {
        "code": code,
        "severity": severity,
        "dimension": dimension,
        "message": message,
        "evidence": evidence,
        "penalties": penalties or [],
    }


def _score_penalty(dimension, points):
    return [{"dimension": dimension, "points": points}]


def evaluate_risks(res):
    risks = []
    all_notes = list(res.get("_notes") or [])
    pitched = list(res.get("_pitched_notes") or [])
    melody = res.get("melody") or {}
    key = res.get("key")
    harmony = res.get("harmony") or {}
    structure = res.get("structure") or {}
    closure = res.get("closure") or {}
    rhythm = res.get("rhythm") or {}
    dynamics = res.get("dynamics") or {}
    texture = res.get("texture") or {}
    duration = float(res.get("duration_sec") or 0.0)
    max_vel = max((n["vel"] for n in all_notes), default=0)
    mean_vel = (sum(n["vel"] for n in all_notes) / len(all_notes)) if all_notes else 0.0
    share_127 = (
        sum(1 for n in all_notes if n["vel"] == 127) / len(all_notes)
        if all_notes else 0.0
    )
    density = float(texture.get("note_density_per_sec") or 0.0)
    gate_reasons = []
    if not all_notes or duration < 0.25 or _sounding_seconds(all_notes) < 0.1:
        gate_reasons.append("empty")
        risks.append(_risk(
            "empty", "fail", "没有可用音符或时长为空",
            {
                "note_count": len(all_notes),
                "duration_sec": _round(duration, 3),
                "sounding_seconds": _round(_sounding_seconds(all_notes), 3),
            },
        ))
    if all_notes and max_vel <= 8:
        gate_reasons.append("near_silent")
        risks.append(_risk(
            "near_silent", "fail", "全部力度极低，听感上接近静音",
            {"max_velocity": max_vel, "mean_velocity": _round(mean_vel, 2)},
        ))
    if all_notes and share_127 >= 0.98 and mean_vel >= 126.0:
        gate_reasons.append("velocity_saturation")
        risks.append(_risk(
            "velocity_saturation", "fail", "MIDI 没有音频削波；这里按满力度饱和度作为削波风险代理",
            {
                "share_velocity_127": _round(share_127, 4),
                "mean_velocity": _round(mean_vel, 2),
                "threshold": ">=98% at 127 and mean>=126",
            },
        ))
    if all_notes and density >= EXTREME_DENSITY_PER_SEC:
        gate_reasons.append("extreme_density")
        risks.append(_risk(
            "extreme_density", "fail", "音符密度极端，超出常规作品体检范围",
            {
                "note_density_per_sec": _round(density, 2),
                "threshold": EXTREME_DENSITY_PER_SEC,
                "note_count": len(all_notes),
            },
        ))

    warnings = []

    def warn(risk):
        warnings.append(risk)
        risks.append(risk)

    if res.get("warnings"):
        warn(_risk(
            "parse_warning", "warn", "解析器给出了配对/文件结构警告",
            {"warnings": res.get("warnings")[:10]},
        ))
    if all_notes and not pitched:
        warn(_risk(
            "no_pitched_notes", "warn", "只有鼓/打击乐或未分配音高的音符，旋律与和声维度不适用",
            {"note_count": len(all_notes), "drum_hits": texture.get("drum_hits")},
        ))
    if structure.get("empty_bar_count", 0) > 0:
        warn(_risk(
            "empty_bars", "warn", "存在没有任何音符发声的小节",
            {
                "count": structure.get("empty_bar_count"),
                "bars": structure.get("empty_bars"),
            },
            _score_penalty("structure", 1.5),
            "structure",
        ))

    melody_reliable = bool(
        melody.get("available") and melody.get("confidence") != "low")
    if melody_reliable:
        note_count = melody.get("note_count") or 0
        range_semitones = melody.get("range_semitones")
        if note_count >= 16 and range_semitones is not None:
            if range_semitones <= 4:
                warn(_risk(
                    "melody_range_narrow", "warn", "主旋律音域过挤",
                    {"range_semitones": range_semitones, "note_count": note_count},
                    _score_penalty("melody", 1.5),
                    "melody",
                ))
            elif range_semitones >= 30:
                warn(_risk(
                    "melody_range_wide", "warn", "主旋律音域过散",
                    {"range_semitones": range_semitones, "note_count": note_count},
                    _score_penalty("melody", 1.5),
                    "melody",
                ))
        interval_count = melody.get("interval_count") or 0
        if interval_count >= 12 and (melody.get("leap_ratio") or 0.0) >= 0.40:
            warn(_risk(
                "excessive_leaps", "warn", "跳进比例偏高",
                {
                    "leap_ratio": melody.get("leap_ratio"),
                    "step_ratio": melody.get("step_ratio"),
                    "max_leap_semitones": melody.get("max_leap_semitones"),
                    "threshold_leap_ratio": 0.40,
                },
                _score_penalty("melody", 2.0),
                "melody",
            ))
        motif = melody.get("motif") or {}
        motif_repeated = (
            (motif.get("full_repeat_rate") or 0.0) >= 0.55 and
            (motif.get("window_count") or 0) >= 8
        )
        section_repeated = (
            (structure.get("repetition_rate") or 0.0) >= 0.75 and
            (structure.get("section_count") or 0) >= 4
        )
        if motif_repeated or section_repeated:
            warn(_risk(
                "excessive_repetition", "warn", "动机或段落重复度偏高",
                {
                    "motif_full_repeat_rate": motif.get("full_repeat_rate"),
                    "motif_window_count": motif.get("window_count"),
                    "section_repetition_rate": structure.get("repetition_rate"),
                    "section_count": structure.get("section_count"),
                },
                _score_penalty("melody", 1.0) + _score_penalty("structure", 1.5),
                "melody",
            ))
        rhythm_rep = (melody.get("rhythm_repetition") or {}).get("rhythm_repetition_rate")
        if (rhythm_rep or 0.0) >= 0.85 and note_count >= 24:
            warn(_risk(
                "monotonous_rhythm", "warn", "节奏型跨小节重复度偏高",
                {
                    "rhythm_repetition_rate": rhythm_rep,
                    "note_count": note_count,
                    "threshold": 0.85,
                },
                _score_penalty("rhythm", 1.5),
                "rhythm",
            ))
    elif (structure.get("repetition_rate") or 0.0) >= 0.75 and (structure.get("section_count") or 0) >= 4:
        warn(_risk(
            "excessive_repetition", "warn", "段落重复度偏高",
            {
                "section_repetition_rate": structure.get("repetition_rate"),
                "section_count": structure.get("section_count"),
                "melody_confidence": melody.get("confidence"),
            },
            _score_penalty("structure", 1.5),
            "structure",
        ))

    if all_notes:
        distinct = dynamics.get("distinct")
        spread = dynamics.get("spread")
        velocity_counts = Counter(n["vel"] for n in all_notes)
        majority_share = (
            velocity_counts.most_common(1)[0][1] / len(all_notes)
            if all_notes else 0.0
        )
        if (spread is not None and spread < 8) or majority_share >= MAJORITY_VELOCITY_SHARE:
            warn(_risk(
                "flat_dynamics", "warn", "力度变化过平或几乎所有音都在同一个力度",
                {
                    "spread": spread,
                    "distinct_velocities": distinct,
                    "majority_velocity_share": _round(majority_share, 4),
                },
                _score_penalty("dynamics", 2.0),
                "dynamics",
            ))

    if key:
        if key.get("confidence_label") == "low":
            warn(_risk(
                "key_ambiguous", "warn", "调性/调式拟合偏弱，存在多个接近的候选",
                {
                    "key": key.get("name"),
                    "confidence_label": key.get("confidence_label"),
                    "margin": key.get("margin"),
                    "runners_up": [item.get("name") for item in (key.get("runners_up") or [])[:3]],
                },
                _score_penalty("harmony", 1.5),
                "harmony",
            ))
        stability = harmony.get("key_stability") or {}
        if stability.get("available") and stability.get("sway"):
            warn(_risk(
                "key_sway", "warn", "分段调性判断不一致，主调可能摇摆",
                {
                    "root_agreement": stability.get("root_agreement"),
                    "mode_agreement": stability.get("mode_agreement"),
                    "segment_count": stability.get("segment_count"),
                },
                _score_penalty("harmony", 2.0),
                "harmony",
            ))
        if (melody.get("confidence") != "low" and
                melody.get("in_key_rate") is not None and
                melody.get("note_count", 0) >= 16 and
                melody.get("in_key_rate") < 0.70):
            warn(_risk(
                "out_of_key_melody", "warn", "主旋律在调外音比例偏高",
                {"in_key_rate": melody.get("in_key_rate"), "key": key.get("name")},
                _score_penalty("harmony", 1.5),
                "harmony",
            ))
    dissonance = harmony.get("dissonance") or {}
    if dissonance.get("available") and (dissonance.get("harsh_mass_ratio") or 0.0) >= 0.12:
        warn(_risk(
            "dissonance_high", "warn", "不协和音程占比偏高",
            {
                "harsh_mass_ratio": dissonance.get("harsh_mass_ratio"),
                "non_chord_mass_ratio": dissonance.get("non_chord_mass_ratio"),
                "examples": dissonance.get("examples"),
            },
            _score_penalty("harmony", 2.0),
            "harmony",
        ))
    suspensions = harmony.get("suspensions") or {}
    if (suspensions.get("available") and
            melody.get("confidence") != "low" and
            (suspensions.get("count") or 0) >= 10 and
            (suspensions.get("resolution_rate") is not None and
             suspensions.get("resolution_rate") < 0.15)):
        warn(_risk(
            "unresolved_suspensions", "warn", "跨和弦的挂留音没有被级进解决的比例偏高",
            {
                "count": suspensions.get("count"),
                "resolution_rate": suspensions.get("resolution_rate"),
                "examples": suspensions.get("examples"),
            },
            _score_penalty("harmony", 1.0),
            "harmony",
        ))
    if closure.get("available"):
        if not closure.get("closure_ok"):
            warn(_risk(
                "weak_cadence", "warn", "结尾没有明确落回主音/主和弦",
                {
                    "ends_on_tonic": closure.get("ends_on_tonic"),
                    "final_chord": closure.get("final_chord"),
                    "cadence_type": closure.get("cadence_type"),
                },
                _score_penalty("closure", 2.5),
                "closure",
            ))
        trailing = closure.get("trailing_silence_sec") or 0.0
        if trailing > 2.0 and trailing > max(0.5, duration * 0.05):
            warn(_risk(
                "long_trailing_silence", "warn", "末尾空白偏长，收束拖尾",
                {"trailing_silence_sec": trailing, "threshold_sec": 2.0},
                _score_penalty("closure", 1.5),
                "closure",
            ))
    mismatches = (res.get("manifest") or {}).get("mismatches") or []
    if mismatches:
        warn(_risk(
            "manifest_mismatch", "warn", "manifest 的声明值与 MIDI 实测不一致",
            {"mismatched_fields": mismatches, "checks": (res.get("manifest") or {}).get("checks")},
        ))

    status = "fail" if gate_reasons else ("warn" if warnings else "ok")
    priorities = {"fail": 0, "warn": 1, "ok": 2}
    risks.sort(key=lambda item: priorities.get(item["severity"], 3))
    res["risks"] = risks
    res["gate"] = {
        "passed": not gate_reasons,
        "reasons": gate_reasons,
        "note": "fail files are excluded from ranking; 'clipping' is checked as MIDI velocity saturation because MIDI has no audio waveform",
    }
    res["status"] = status
    res["rankable"] = status != "fail"
    compute_score(res)
    return risks


def _unit(value, low, high, floor=0.0):
    if value is None:
        return floor
    if high == low:
        return 1.0 if value >= high else 0.0
    return clamp((float(value) - low) / (high - low), 0.0, 1.0)


def _range_fit(value, low, high, soft_span):
    if value is None:
        return 0.5
    value = float(value)
    if low <= value <= high:
        return 1.0
    if value < low:
        return clamp(1.0 - (low - value) / max(soft_span, 0.001), 0.0, 1.0)
    return clamp(1.0 - (value - high) / max(soft_span, 0.001), 0.0, 1.0)


def _base_health_scores(res):
    melody = res.get("melody") or {}
    rhythm = res.get("rhythm") or {}
    harmony = res.get("harmony") or {}
    structure = res.get("structure") or {}
    dynamics = res.get("dynamics") or {}
    closure = res.get("closure") or {}
    key = res.get("key") or {}
    all_notes = list(res.get("_notes") or [])

    melody_available = bool(melody.get("available"))
    duration_entropy = melody.get("duration_entropy") if melody_available else None
    variety = clamp(0.25 + 0.75 * float(duration_entropy or 0.0), 0.0, 1.0)
    grid_tol = rhythm.get("grid_16th_tol_pct")
    grid = 0.70 + 0.30 * _unit(grid_tol, 50.0, 100.0)
    rest_ratio = ((melody.get("rest") or {}).get("rest_ratio")
                  if melody_available else (rhythm.get("rest") or {}).get("rest_ratio"))
    if rest_ratio is None:
        rest = 0.8
    elif rest_ratio <= 0.25:
        rest = 0.90 + 0.10 * clamp(rest_ratio / 0.08, 0.0, 1.0)
    elif rest_ratio <= 0.50:
        rest = 1.0 - 0.60 * clamp((rest_ratio - 0.25) / 0.25, 0.0, 1.0)
    else:
        rest = 0.4
    sync_rate = ((melody.get("syncopation") or {}).get("syncopation_rate")
                 if melody_available else None)
    sync = 1.0 - 0.5 * _unit(sync_rate, 0.25, 0.50)
    rhythm_rep = ((melody.get("rhythm_repetition") or {}).get("rhythm_repetition_rate")
                  if melody_available else None)
    rhythm_rep_score = 1.0 - 0.6 * _unit(rhythm_rep, 0.75, 1.0)
    rhythm_score = 10.0 * (
        0.35 * variety + 0.15 * grid + 0.15 * rest +
        0.15 * sync + 0.20 * rhythm_rep_score
    )

    melody_score = 5.0
    if melody_available:
        step_score = _unit(melody.get("step_ratio"), 0.20, 0.65)
        range_score = _range_fit(melody.get("range_semitones"), 8.0, 24.0, 18.0)
        if melody.get("range_semitones") is None:
            range_score = 0.5
        elif melody.get("range_semitones") < 8:
            range_score = clamp(0.4 + 0.6 * float(melody.get("range_semitones")) / 8.0, 0.4, 1.0)
        motif_score = 1.0 - 0.8 * _unit((melody.get("motif") or {}).get("full_repeat_rate"), 0.40, 0.80)
        repeat_score = 1.0 - 0.5 * _unit(melody.get("repeated_note_ratio"), 0.25, 0.65)
        melody_score = 10.0 * (
            0.45 * step_score + 0.25 * range_score +
            0.15 * motif_score + 0.15 * repeat_score
        )
        if melody.get("confidence") == "low":
            melody_score = 0.5 * melody_score + 0.5 * 6.0
        elif melody.get("confidence") == "medium":
            melody_score = 0.8 * melody_score + 0.2 * 6.0

    if key and (res.get("_pitched_notes") or []):
        conf_score = {"high": 1.0, "medium": 0.8, "low": 0.55}.get(
            key.get("confidence_label"), 0.55)
        stability = harmony.get("key_stability") or {}
        stable_score = 0.5 if stability.get("sway") else 1.0
        in_key = melody.get("in_key_rate") if melody_available else rhythm.get("in_key_rate")
        in_key_score = _unit(in_key, 0.60, 1.0, floor=0.2)
        strong = (harmony.get("strong_beat_chord_tone") or {}).get("ratio")
        strong_score = _unit(strong, 0.40, 0.95, floor=0.3)
        dissonance = harmony.get("dissonance") or {}
        if dissonance.get("available"):
            dissonance_score = 1.0 - 0.8 * _unit(dissonance.get("harsh_mass_ratio"), 0.02, 0.12)
        else:
            dissonance_score = 0.6
        harmony_score = 10.0 * (
            0.18 * conf_score + 0.15 * stable_score + 0.22 * in_key_score +
            0.25 * strong_score + 0.20 * dissonance_score
        )
    else:
        harmony_score = 5.0

    repetition = structure.get("repetition_rate")
    if repetition is None:
        repetition_score = 0.5
    elif repetition > 0.65:
        repetition_score = 1.0 - 0.5 * _unit(repetition, 0.65, 1.0)
    elif repetition < 0.15:
        repetition_score = 0.85 + 0.15 * _unit(repetition, 0.0, 0.15)
    else:
        repetition_score = 1.0
    length_cv = structure.get("section_length_cv")
    length_score = 1.0 - 0.6 * _unit(length_cv, 0.0, 0.8) if length_cv is not None else 0.6
    novelty_mean = structure.get("novelty_mean")
    novelty_score = clamp((float(novelty_mean or 0.0) / 0.35), 0.35, 1.0)
    section_count = structure.get("section_count") or 0
    duration = float(res.get("duration_sec") or 0.0)
    expected_sections = max(2.0, duration / 45.0)
    section_count_score = clamp(section_count / expected_sections, 0.35, 1.0)
    structure_score = 10.0 * (
        0.45 * repetition_score + 0.20 * length_score +
        0.20 * novelty_score + 0.15 * section_count_score
    )

    spread = dynamics.get("spread")
    distinct = dynamics.get("distinct")
    majority_share = (
        Counter(n["vel"] for n in all_notes).most_common(1)[0][1] / len(all_notes)
        if all_notes else 0.0
    )
    dynamics_score = 10.0 * (
        0.45 * _unit(spread, 0.0, 30.0) +
        0.25 * _unit(distinct, 0.0, 10.0) +
        0.30 * (1.0 - 0.7 * _unit(majority_share, 0.50, 0.90))
    )

    if closure.get("available"):
        final_chord = closure.get("final_chord") or {}
        final_note = closure.get("final_note") or {}
        cadence = closure.get("cadence_type")
        cadence_points = 1.5 if cadence in ("authentic", "plagal", "tonic-arrival") else (
            0.7 if cadence in ("half", "deceptive") else (0.5 if cadence == "unknown" else 0.3)
        )
        trailing = float(closure.get("trailing_silence_sec") or 0.0)
        trailing_points = 0.5 if trailing <= max(2.0, duration * 0.05) else 0.0
        closure_score = (
            (4.0 if closure.get("ends_on_tonic") else 0.0) +
            (2.0 if final_chord.get("is_tonic") else 0.0) +
            (0.5 if final_chord.get("available") else 0.0) +
            (1.5 if final_note.get("sustained") else 0.0) +
            cadence_points + trailing_points
        )
    else:
        closure_score = 5.0

    return {
        "rhythm": rhythm_score,
        "melody": melody_score,
        "harmony": harmony_score,
        "structure": structure_score,
        "dynamics": dynamics_score,
        "closure": closure_score,
    }


def compute_score(res):
    status = res.get("status") or "ok"
    if status == "fail":
        res["score"] = {
            "kind": "engineering_health",
            "scale": "1-10",
            "overall": None,
            "components": {name: None for name in SCORE_WEIGHTS},
            "weights": {},
            "penalties": {},
            "method": "excluded by gate; no health score assigned",
            "note": "工程健康分；不是听感评分",
        }
        return
    base = _base_health_scores(res)
    available = {
        "rhythm": bool(res.get("_notes")),
        "melody": bool((res.get("melody") or {}).get("available")),
        "harmony": bool((res.get("key") and (res.get("_pitched_notes") or []))),
        "structure": bool(res.get("_notes")),
        "dynamics": bool(res.get("_notes")),
        "closure": bool((res.get("closure") or {}).get("available")),
    }
    penalties_by_dim = defaultdict(float)
    penalty_log = defaultdict(list)
    for risk in res.get("risks") or []:
        if risk.get("severity") != "warn":
            continue
        for penalty in risk.get("penalties") or []:
            dim = penalty.get("dimension")
            points = float(penalty.get("points") or 0.0)
            if dim in base:
                penalties_by_dim[dim] += points
                penalty_log[dim].append({"code": risk.get("code"), "points": points})
    usable = {}
    for name, weight in SCORE_WEIGHTS.items():
        if available.get(name):
            usable[name] = max(1.0, base[name] - penalties_by_dim.get(name, 0.0))
    total_weight = sum(SCORE_WEIGHTS[name] for name in usable)
    if usable and total_weight > 0:
        overall = sum(usable[name] * SCORE_WEIGHTS[name] for name in usable) / total_weight
    else:
        overall = None
    res["score"] = {
        "kind": "engineering_health",
        "scale": "1-10",
        "overall": _round(overall, 1) if overall is not None else None,
        "raw_components": {
            name: (_round(base[name], 1) if available.get(name) else None)
            for name in SCORE_WEIGHTS
        },
        "components": {
            name: (_round(usable[name], 1) if name in usable else None)
            for name in SCORE_WEIGHTS
        },
        "weights": {name: SCORE_WEIGHTS[name] for name in usable},
        "penalties": {
            name: penalty_log.get(name, []) for name in SCORE_WEIGHTS if penalty_log.get(name)
        },
        "rubric": "midi-analyze-health/v1",
        "method": "dimension rubrics over measured features (rhythm variety/grid/rest/syncopation, melody step/range/motif, harmonic fit/strong-beat chord tones/dissonance, section balance/repetition/novelty, dynamics spread, cadence closure), then subtract evidence-linked warning penalties and average over available dimensions",
        "note": "工程健康分；同批内排序参考，不是听感评分。",
    }


def analyze_extended(path, manifest_entry=None):
    """Run the parser plus the extended assessment for one MIDI file."""
    res = A.analyze(path)
    file_abs = os.path.abspath(path)
    res["file_path"] = file_abs
    res["schema"] = "midi-analyze-full/v1"
    pitched = list(res.get("_pitched_notes") or [])
    all_notes = list(res.get("_notes") or [])

    if pitched:
        keysig_meta = None
        if res.get("key_signatures"):
            first = res["key_signatures"][0]
            keysig_meta = (first.get("sf"), first.get("mi"))
        key = A.estimate_key_extended(pitched, keysig_meta, final_bonus=True)
        res["key"] = key
        if res.get("chords"):
            for item in res["chords"].get("progression") or []:
                if item.get("root") is not None:
                    item["roman"] = A.roman_numeral(
                        item["root"], item.get("quality"), key["root"], key["mode"])
            roman_counts = Counter()
            for slot in res.get("_chord_slots") or []:
                if not slot.get("chord"):
                    continue
                slot["roman"] = A.roman_numeral(
                    slot["root"], slot.get("quality"), key["root"], key["mode"])
                roman_counts[slot["roman"]] += 1
            res["chords"]["top_roman"] = roman_counts.most_common(12)
    else:
        res["key"] = None

    melody_info = choose_melody(res, manifest_entry)
    melody_notes = list(melody_info.get("_notes") or [])
    melody_stats = analyze_melody(melody_notes, res.get("key"), res)
    melody_public = dict(melody_stats)
    melody_public.update({
        "source": melody_info.get("source"),
        "method": melody_info.get("method"),
        "confidence": melody_info.get("confidence"),
        "manifest_hint_used": melody_info.get("manifest_hint_used", False),
        "candidates": melody_info.get("candidates") or [],
    })
    if not melody_info.get("available"):
        melody_public.setdefault("reason", "no pitched melody notes")
    res["melody"] = melody_public

    res["rhythm"] = analyze_rhythm_ext(res, res.get("key"), melody_notes)
    harmony = analyze_harmony_ext(res, res.get("key"), melody_notes)
    if res.get("key"):
        harmony["key_stability"] = key_stability(
            pitched, res.get("key"), float(res.get("duration_sec") or 0.0))
    res["harmony"] = harmony
    res["structure"] = analyze_structure_ext(res, res.get("key"))
    res["closure"] = analyze_closure(
        res, res.get("key"), melody_notes, pitched)
    attach_manifest(res, manifest_entry, file_abs)
    evaluate_risks(res)
    res["ok"] = res.get("status") != "fail"
    return res


def iter_midi_files(source, recursive=True):
    source = os.path.abspath(source)
    if os.path.isfile(source):
        if os.path.splitext(source)[1].lower() not in (".mid", ".midi"):
            raise ValueError("input file is not .mid or .midi: %s" % source)
        return [source]
    if not os.path.isdir(source):
        raise FileNotFoundError("input path does not exist: %s" % source)
    files = []
    for root, dirs, names in os.walk(source):
        if not recursive:
            dirs[:] = []
        for name in names:
            if os.path.splitext(name)[1].lower() in (".mid", ".midi"):
                files.append(os.path.abspath(os.path.join(root, name)))
    files.sort(key=lambda item: item.lower())
    if not files:
        raise ValueError("no .mid/.midi files found under: %s" % source)
    return files


def _public(value):
    if isinstance(value, dict):
        return {
            key: _public(item) for key, item in value.items()
            if not str(key).startswith("_")
        }
    if isinstance(value, list):
        return [_public(item) for item in value]
    return value


def _prepare_out_dir(target, overwrite=False):
    target = os.path.abspath(target)
    if os.path.exists(target) and not os.path.isdir(target):
        raise ValueError("out_dir is not a directory: %s" % target)
    used_suffix = 1
    candidate = target
    while True:
        if not os.path.exists(candidate):
            os.makedirs(candidate, exist_ok=True)
            return candidate
        if not os.listdir(candidate):
            return candidate
        if overwrite:
            return candidate
        used_suffix += 1
        candidate = "%s_%d" % (target, used_suffix)


def _group_for_record(file_abs, source, source_is_file, info):
    if info:
        base = os.path.basename(info.get("manifest_dir") or "") or "(manifest)"
        tool = info.get("tool") or info.get("format") or "manifest"
        label = "%s · %s" % (base, tool)
        return (
            "manifest:" + _norm_path(info["manifest_path"]),
            {
                "label": label,
                "manifest": info.get("manifest_path"),
                "tool": info.get("tool"),
                "kind": "manifest",
            },
        )
    parent = os.path.dirname(file_abs)
    if source_is_file:
        relative_dir = os.path.basename(parent)
    else:
        relative_dir = os.path.relpath(parent, source)
    if relative_dir in ("", "."):
        relative_dir = os.path.basename(source)
    return (
        "dir:" + _norm_path(parent),
        {
            "label": relative_dir,
            "manifest": None,
            "tool": None,
            "kind": "directory",
        },
    )


def _card_features(r):
    key = r.get("key") or {}
    melody = r.get("melody") or {}
    structure = r.get("structure") or {}
    closure = r.get("closure") or {}
    texture = r.get("texture") or {}
    dynamics = r.get("dynamics") or {}
    parts = []
    if key:
        conf = {"high": "高", "medium": "中", "low": "低"}.get(
            key.get("confidence_label"), "?")
        parts.append("%s(%s)" % (key.get("name"), conf))
    else:
        parts.append("调性未知")
    tempo = (r.get("tempo") or {}).get("initial_bpm")
    if tempo is not None:
        parts.append("%s BPM" % _fmt_number(tempo, 1))
    meter = ((r.get("time_signatures") or [{}])[0] or {}).get("sig")
    if meter:
        parts.append(meter)
    if r.get("duration_sec") is not None:
        parts.append("%ss" % _fmt_number(r.get("duration_sec"), 1))
    if r.get("note_count") is not None:
        parts.append("%d notes" % int(r.get("note_count")))
    density = texture.get("note_density_per_sec")
    if density is not None:
        parts.append("%s/s" % _fmt_number(density, 2))
    section_count = structure.get("section_count")
    if section_count:
        source_text = "声明" if structure.get("section_source") == "manifest.form" else "推断"
        parts.append("段%s(%s)" % (section_count, source_text))
    if melody.get("available"):
        if melody.get("confidence") == "low":
            parts.append("主线条低置信")
        if melody.get("step_ratio") is not None:
            parts.append("步进%s%%" % _fmt_number(melody.get("step_ratio") * 100.0, 0))
        if melody.get("leap_ratio") is not None:
            parts.append("跳进%s%%" % _fmt_number(melody.get("leap_ratio") * 100.0, 0))
        if melody.get("range_semitones") is not None:
            parts.append("音域%sst" % melody.get("range_semitones"))
    spread = dynamics.get("spread")
    if spread is not None:
        parts.append("力度跨度%s" % _fmt_number(spread, 0))
    if closure.get("available"):
        if closure.get("closure_ok"):
            parts.append("尾音落主音")
        elif closure.get("ends_on_tonic"):
            parts.append("尾音主音但末和弦非主和弦")
        else:
            parts.append("尾音未落主音")
    return " · ".join(parts)


def _fmt_number(value, digits=1):
    if value is None:
        return "?"
    value = float(value)
    if abs(value - round(value)) < 0.05:
        return str(int(round(value)))
    return ("%." + str(digits) + "f") % value


def _score_breakdown_text(r):
    score = r.get("score") or {}
    components = score.get("components") or {}
    labels = [
        ("节奏", "rhythm"), ("旋律", "melody"), ("和声", "harmony"),
        ("结构", "structure"), ("力度", "dynamics"), ("收束", "closure"),
    ]
    return " ".join(
        "%s%s" % (label, _fmt_number(components.get(key), 1))
        for label, key in labels
        if components.get(key) is not None
    )


def _risk_codes(r):
    return [
        item.get("code") for item in (r.get("risks") or [])
        if item.get("severity") == "warn"
    ]


def _make_card(record, rank):
    r = record["result"]
    return {
        "rank": rank,
        "file": r.get("file_path") or record["file"],
        "relative": record["relative"],
        "title": r.get("title") or Path(record["file"]).stem,
        "status": r.get("status"),
        "score": (r.get("score") or {}).get("overall"),
        "scores": (r.get("score") or {}).get("components"),
        "key": (r.get("key") or {}).get("name"),
        "key_confidence": (r.get("key") or {}).get("confidence_label"),
        "tempo": (r.get("tempo") or {}).get("initial_bpm"),
        "meter": ((r.get("time_signatures") or [{}])[0] or {}).get("sig"),
        "duration_sec": r.get("duration_sec"),
        "note_count": r.get("note_count"),
        "section_count": (r.get("structure") or {}).get("section_count"),
        "section_source": (r.get("structure") or {}).get("section_source"),
        "risks": _risk_codes(r),
        "features": _card_features(r),
        "report_json": record.get("report_json"),
        "report_md": record.get("report_md"),
    }


def _write_json(path, value):
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2)
        handle.write("\n")


def _write_text(path, value):
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(value)
        if not value.endswith("\n"):
            handle.write("\n")


def _rel_link(path, base):
    if not path:
        return ""
    try:
        relative = os.path.relpath(path, base)
    except ValueError:
        relative = path
    return relative.replace("\\", "/")


def run_batch(source, out_dir=None, overwrite=False, recursive=True):
    """Analyze a file/directory, optionally writing per-file reports.

    Returns ``(summary, records)``.  Records hold the full in-memory result so
    the CLI can print a "full" report for a single file, while the summary
    contains only compact ranking cards and failure evidence.
    """
    source = os.path.abspath(source)
    source_is_file = os.path.isfile(source)
    if not os.path.exists(source):
        raise FileNotFoundError("input path does not exist: %s" % source)
    files = iter_midi_files(source, recursive=recursive)
    manifest_index = build_manifest_index(source, recursive=recursive)
    actual_out = _prepare_out_dir(out_dir, overwrite) if out_dir else None
    records = []
    groups = {}

    for file_abs in files:
        info = manifest_index.get(_norm_path(file_abs))
        group_id, group_meta = _group_for_record(
            file_abs, source, source_is_file, info)
        existing = groups.setdefault(group_id, {
            **group_meta,
            "id": group_id,
            "files": [],
        })
        existing["files"].append(file_abs)
        relative = (os.path.basename(file_abs) if source_is_file
                    else os.path.relpath(file_abs, source))
        record = {
            "file": file_abs,
            "relative": relative.replace("\\", "/"),
            "group_id": group_id,
            "kind": "result",
        }
        try:
            result = analyze_extended(file_abs, info)
            record["result"] = result
            if result.get("status") == "fail":
                record["kind"] = "gate_fail"
                reasons = (result.get("gate") or {}).get("reasons") or []
                record["error"] = "风险闸门未通过: " + (", ".join(reasons) or "fail")
        except Exception as error:
            record["kind"] = "parse_failure"
            record["error"] = "%s: %s" % (type(error).__name__, error)
        records.append(record)

    if actual_out:
        reports_dir = os.path.join(actual_out, "reports")
        os.makedirs(reports_dir, exist_ok=True)
        used = set()
        for record in records:
            relative_path = Path(record["relative"])
            stem = relative_path.with_suffix("").as_posix()
            candidate = stem + ".json"
            suffix = 2
            while candidate.lower() in used:
                candidate = "%s__%d.json" % (stem, suffix)
                suffix += 1
            used.add(candidate.lower())
            report_json = os.path.join(reports_dir, candidate)
            report_md = os.path.join(reports_dir, candidate[:-5] + ".md")
            os.makedirs(os.path.dirname(report_json), exist_ok=True)
            record["report_json"] = report_json
            record["report_md"] = report_md
            if record.get("result") is not None:
                payload = _public(record["result"])
                payload["generated_at"] = now_iso()
                _write_json(report_json, payload)
                _write_text(report_md, format_full_report(record["result"]))
            else:
                payload = {
                    "format": "midi-analyze-failure/v1",
                    "generated_at": now_iso(),
                    "file": record["file"],
                    "relative": record["relative"],
                    "ok": False,
                    "error": record.get("error"),
                }
                _write_json(report_json, payload)
                _write_text(
                    report_md,
                    "# MIDI 体检失败 — %s\n\n- 文件: `%s`\n- 错误: %s\n" % (
                        Path(record["file"]).stem, record["file"], record.get("error")),
                )

    summary_groups = []
    failures = []
    for group_id, meta in sorted(groups.items(), key=lambda item: item[1]["label"].lower()):
        valid = [
            record for record in records
            if record["group_id"] == group_id and record["kind"] == "result"
        ]
        failed_records = [
            record for record in records
            if record["group_id"] == group_id and record["kind"] != "result"
        ]
        valid.sort(key=lambda record: (
            -float((record["result"].get("score") or {}).get("overall") or 0.0),
            len(_risk_codes(record["result"])),
            record["relative"].lower(),
        ))
        cards = [_make_card(record, index + 1) for index, record in enumerate(valid)]
        summary_groups.append({
            "id": group_id,
            "label": meta["label"],
            "manifest": meta.get("manifest"),
            "tool": meta.get("tool"),
            "kind": meta.get("kind"),
            "count": len(meta["files"]),
            "passed": len(valid),
            "failed": len(failed_records),
            "ranking": cards,
        })
        for record in failed_records:
            failures.append({
                "file": record["file"],
                "relative": record["relative"],
                "error": record.get("error"),
                "group": group_id,
                "report_json": record.get("report_json"),
                "report_md": record.get("report_md"),
            })

    passed = sum(group["passed"] for group in summary_groups)
    failed = sum(group["failed"] for group in summary_groups)
    summary = {
        "format": "midi-analyze-summary/v1",
        "generated_at": now_iso(),
        "input": source,
        "input_kind": "file" if source_is_file else "directory",
        "recursive": bool(recursive),
        "count": len(records),
        "passed": passed,
        "failed": failed,
        "group_count": len(summary_groups),
        "out_dir": actual_out,
        "summary_json": os.path.join(actual_out, "summary.json") if actual_out else None,
        "summary_md": os.path.join(actual_out, "summary.md") if actual_out else None,
        "groups": summary_groups,
        "failures": failures,
        "note": "同组内排序；跨组不直接比较。工程健康分不是听感评分。",
    }
    if actual_out:
        _write_json(summary["summary_json"], summary)
        _write_text(summary["summary_md"], format_summary_markdown(summary))
    return summary, records


def _risk_labels(codes):
    return "、".join(RISK_LABELS.get(code, code) for code in (codes or [])) or "无"


def limit_summary(summary, top):
    """Return a copy with each group's ranking cut to top N."""
    if top is None:
        return summary
    top = max(1, int(top))
    groups = []
    for group in summary.get("groups") or []:
        copy_group = dict(group)
        full_ranking = group.get("ranking") or []
        copy_group["total_ranked"] = len(full_ranking)
        copy_group["ranking"] = full_ranking[:top]
        groups.append(copy_group)
    copy_summary = dict(summary)
    copy_summary["groups"] = groups
    copy_summary["top_per_group"] = top
    return copy_summary


def _brief_features(card):
    parts = []
    if card.get("key"):
        parts.append(card["key"])
    if card.get("tempo") is not None:
        parts.append("%s BPM" % _fmt_number(card["tempo"], 1))
    if card.get("duration_sec") is not None:
        parts.append("%ss" % _fmt_number(card["duration_sec"], 1))
    if card.get("section_count"):
        parts.append("段%s" % card["section_count"])
    return " · ".join(parts) or "—"


def _card_text_lines(card, base_dir=None, include_paths=False, brief=False):
    score = card.get("score")
    score_text = _fmt_number(score, 1) if score is not None else "未评分"
    title = card.get("title") or card.get("relative") or "?"
    status = card.get("status") or "?"
    lines = [
        "%s. %s — %s/10 — %s — %s" % (
            card.get("rank"), title, score_text, status,
            _brief_features(card) if brief else card.get("features"),
        )
    ]
    if brief:
        lines[0] += " — 风险: %s" % _risk_labels(card.get("risks"))
        return lines
    breakdown = []
    for label, key in (
        ("节奏", "rhythm"), ("旋律", "melody"), ("和声", "harmony"),
        ("结构", "structure"), ("力度", "dynamics"), ("收束", "closure"),
    ):
        value = (card.get("scores") or {}).get(key)
        if value is not None:
            breakdown.append("%s%s" % (label, _fmt_number(value, 1)))
    lines.append("   分项: %s · 风险: %s" % (
        " ".join(breakdown) or "—", _risk_labels(card.get("risks"))))
    if include_paths and base_dir:
        links = []
        if card.get("report_json"):
            links.append("JSON " + _rel_link(card["report_json"], base_dir))
        if card.get("report_md"):
            links.append("MD " + _rel_link(card["report_md"], base_dir))
        if links:
            lines.append("   报告: " + " | ".join(links))
    return lines


def format_summary_text(summary, brief=False, top=None, base_dir=None,
                        include_paths=None):
    base_dir = base_dir or summary.get("out_dir")
    if include_paths is None:
        include_paths = bool(base_dir)
    limited = limit_summary(summary, top) if top is not None else summary
    lines = [
        "MIDI 体检：%s 个文件 | 通过 %s | 失败 %s | %s 组" % (
            limited.get("count"), limited.get("passed"), limited.get("failed"),
            limited.get("group_count")),
        "输入: %s" % limited.get("input"),
    ]
    if limited.get("out_dir"):
        lines.append("报告目录: %s" % limited["out_dir"])
        lines.append("摘要: %s | %s" % (
            limited.get("summary_md") or "-", limited.get("summary_json") or "-"))
    lines.append("（只在同组内排序；跨组不比较。分数是工程健康分，不是听感评分。）")
    for group in limited.get("groups") or []:
        lines.append("")
        lines.append("[%s] %s 首 | 通过 %s | 失败 %s" % (
            group.get("label"), group.get("count"), group.get("passed"),
            group.get("failed")))
        for card in group.get("ranking") or []:
            lines.extend(_card_text_lines(
                card, base_dir=base_dir, include_paths=include_paths, brief=brief))
        total_ranked = group.get("total_ranked")
        shown = len(group.get("ranking") or [])
        if total_ranked is not None and total_ranked > shown:
            if limited.get("summary_json"):
                lines.append("  ... 还有 %d 首，完整内容见 %s" % (
                    total_ranked - shown, limited["summary_json"]))
            else:
                lines.append("  ... 还有 %d 首（提高 --top 或加 --json 查看）" % (
                    total_ranked - shown))
    failures = limited.get("failures") or []
    if failures:
        lines.append("")
        lines.append("闸门/解析失败 (%d):" % len(failures))
        for failure in failures[:12]:
            line = "- %s: %s" % (failure.get("relative"), failure.get("error"))
            if include_paths and base_dir and failure.get("report_md"):
                line += "（报告: %s）" % _rel_link(failure["report_md"], base_dir)
            lines.append(line)
        if len(failures) > 12:
            if limited.get("summary_json"):
                lines.append("... 还有 %d 条失败记录，见 %s" % (
                    len(failures) - 12, limited["summary_json"]))
            else:
                lines.append("... 还有 %d 条失败记录（加 --json 查看）" % (
                    len(failures) - 12))
    return "\n".join(lines)


def format_summary_markdown(summary):
    base_dir = summary.get("out_dir")
    lines = [
        "# MIDI 体检摘要",
        "",
        "- 输入: `%s`" % summary.get("input"),
        "- 文件: %s 个；通过 %s；失败 %s；%s 组" % (
            summary.get("count"), summary.get("passed"), summary.get("failed"),
            summary.get("group_count")),
        "- 生成时间: %s" % summary.get("generated_at"),
        "- 排序口径: 只在同组内排序，跨组不直接比较。",
        "- 分数口径: 工程健康分，不是听感评分。",
    ]
    if summary.get("out_dir"):
        lines.append("- 报告目录: `%s`" % summary["out_dir"])
    for group in summary.get("groups") or []:
        lines.extend([
            "",
            "## %s" % group.get("label"),
            "",
            "- %s 首；通过 %s；失败 %s" % (
                group.get("count"), group.get("passed"), group.get("failed")),
        ])
        if group.get("manifest"):
            lines.append("- manifest: `%s`" % group["manifest"])
        cards = group.get("ranking") or []
        if not cards:
            lines.append("- 无通过闸门的候选。")
        for card in cards:
            score = card.get("score")
            score_text = _fmt_number(score, 1) if score is not None else "未评分"
            lines.append("")
            lines.append("%s. **%s** — %s/10 — %s" % (
                card.get("rank"), card.get("title"), score_text, card.get("status")))
            lines.append("   - %s" % card.get("features"))
            lines.append("   - 分项: %s" % _score_breakdown_text({
                "score": {"components": card.get("scores") or {}}
            }))
            lines.append("   - 风险: %s" % _risk_labels(card.get("risks")))
            links = []
            if base_dir and card.get("report_json"):
                links.append("[JSON](<%s>)" % _rel_link(card["report_json"], base_dir))
            if base_dir and card.get("report_md"):
                links.append("[Markdown](<%s>)" % _rel_link(card["report_md"], base_dir))
            if links:
                lines.append("   - 报告: %s" % " · ".join(links))
        if not cards and group.get("total_ranked"):
            lines.append("- 排序被截断；见 summary.json。")
    failures = summary.get("failures") or []
    if failures:
        lines.extend(["", "## 闸门/解析失败", ""])
        for failure in failures:
            line = "- `%s`: %s" % (failure.get("relative"), failure.get("error"))
            if base_dir and failure.get("report_md"):
                line += " [报告](<%s>)" % _rel_link(failure["report_md"], base_dir)
            lines.append(line)
    return "\n".join(lines) + "\n"


def tool_payload(summary, top=10, brief=False):
    limited = limit_summary(summary, top)
    groups = []
    for group in limited.get("groups") or []:
        ranking = []
        for card in group.get("ranking") or []:
            ranking.append({
                "rank": card.get("rank"),
                "file": card.get("file") or "",
                "title": card.get("title") or "",
                "status": card.get("status") or "",
                "score": card.get("score") if card.get("score") is not None else 0.0,
                "risks": list(card.get("risks") or []),
                "features": card.get("features") or "",
                "report_json": card.get("report_json") or "",
                "report_md": card.get("report_md") or "",
            })
        groups.append({
            "label": group.get("label") or "",
            "tool": group.get("tool") or "",
            "manifest": group.get("manifest") or "",
            "count": group.get("count") or 0,
            "passed": group.get("passed") or 0,
            "failed": group.get("failed") or 0,
            "total_ranked": group.get("total_ranked") or len(ranking),
            "ranking": ranking,
        })
    failures = []
    for failure in limited.get("failures") or []:
        failures.append({
            "file": failure.get("file") or "",
            "relative": failure.get("relative") or "",
            "error": failure.get("error") or "",
            "report_json": failure.get("report_json") or "",
            "report_md": failure.get("report_md") or "",
        })
    return {
        "format": "midi-analyze-tool/v1",
        "input": summary.get("input") or "",
        "out_dir": summary.get("out_dir") or "",
        "summary_json": summary.get("summary_json") or "",
        "summary_md": summary.get("summary_md") or "",
        "count": summary.get("count") or 0,
        "passed": summary.get("passed") or 0,
        "failed": summary.get("failed") or 0,
        "group_count": summary.get("group_count") or 0,
        "groups": groups,
        "failures": failures,
        "text": format_summary_text(summary, brief=brief, top=top),
    }


def _evidence_text(value, limit=1200):
    text = json.dumps(value, ensure_ascii=False, sort_keys=True)
    if len(text) > limit:
        return text[:limit] + "..."
    return text


def format_full_report(r):
    title = r.get("title") or r.get("file") or "MIDI"
    lines = [
        "# MIDI 体检报告 — %s" % title,
        "",
        "- 文件: `%s`" % r.get("file_path", r.get("file")),
        "- 标题来源: %s" % r.get("title_source"),
        "- 状态: %s" % r.get("status"),
        "- 工程健康分: %s / 10" % (
            _fmt_number((r.get("score") or {}).get("overall"), 1)
            if (r.get("score") or {}).get("overall") is not None else "未评分"),
    ]
    if (r.get("manifest") or {}).get("found"):
        lines.append("- manifest: `%s`" % r["manifest"].get("path"))
    gate = r.get("gate") or {}
    if gate and not gate.get("passed"):
        lines.append("- 闸门: FAIL — %s" % ", ".join(gate.get("reasons") or []))
    else:
        lines.append("- 闸门: PASS")
    if r.get("_pitched_notes") and r.get("key") and r.get("_notes"):
        lines.extend(["", A.fmt_report(r)])
    else:
        lines.extend([
            "",
            "## 基础",
            "- 时长: %s 秒；音符: %s；轨道: %s" % (
                _fmt_number(r.get("duration_sec"), 1),
                r.get("note_count"), r.get("ntrks")),
        ])

    melody = r.get("melody") or {}
    lines.extend(["", "## 旋律与主线条"])
    if melody.get("available"):
        source = melody.get("source") or {}
        lines.extend([
            "- 来源: track %s / channel %s；方法: %s；置信: %s" % (
                source.get("track"), source.get("channel"),
                melody.get("method"), melody.get("confidence")),
            "- 音符 %s；步进 %s；跳进 %s；重复音 %s；轮廓 %s；音域 %s 半音" % (
                melody.get("note_count"), _pct(melody.get("step_ratio")),
                _pct(melody.get("leap_ratio")), _pct(melody.get("repeated_note_ratio")),
                (melody.get("contour") or {}).get("label"),
                melody.get("range_semitones")),
            "- 动机重复: 音程窗 %s；音程+节奏窗 %s；最高频动机 %s" % (
                _pct((melody.get("motif") or {}).get("interval_repeat_rate")),
                _pct((melody.get("motif") or {}).get("full_repeat_rate")),
                _evidence_text((melody.get("motif") or {}).get("top_motif"), 160)),
            "- 休止: 比例 %s；最长 %s 秒；切分率 %s；节奏型跨小节重复 %s；时值熵 %s" % (
                _pct((melody.get("rest") or {}).get("rest_ratio")),
                _fmt_number((melody.get("rest") or {}).get("longest_rest_sec"), 2),
                _pct((melody.get("syncopation") or {}).get("syncopation_rate")),
                _pct((melody.get("rhythm_repetition") or {}).get("rhythm_repetition_rate")),
                _fmt_number(melody.get("duration_entropy"), 2)),
        ])
        if melody.get("candidates"):
            lines.append("- 候选主线条: %s" % _evidence_text(melody["candidates"]))
    else:
        lines.append("- 不可用: %s" % melody.get("reason"))
    lines.extend([
        "",
        "## 和声体检",
        "- 调性: %s；置信: %s；拟合值 %s；与次选差距 %s" % (
            (r.get("key") or {}).get("name"),
            (r.get("key") or {}).get("confidence_label"),
            (r.get("key") or {}).get("confidence"),
            (r.get("key") or {}).get("margin")),
    ])
    if r.get("key"):
        lines.append("- 次选: %s" % ", ".join(
            "%s %.3f" % (item.get("name"), item.get("score"))
            for item in (r["key"].get("runners_up") or [])))
    harmony = r.get("harmony") or {}
    stability = harmony.get("key_stability") or {}
    if stability.get("available"):
        lines.append(
            "- 分段调性: 根音一致 %s；调式一致 %s；音阶一致 %s；调内率均值 %s；摇摆 %s" % (
                _pct(stability.get("root_agreement")),
                _pct(stability.get("mode_agreement")),
                _pct(stability.get("scale_agreement")),
                _pct(stability.get("in_key_rate_mean")),
                "是" if stability.get("sway") else "否",
            ))
    lines.extend([
        "- 和声节奏: 每小节 %s 次变化；平均和弦 %s 拍；标签 %s" % (
            _fmt_number(harmony.get("changes_per_bar"), 2),
            _fmt_number(harmony.get("mean_chord_duration_beats"), 2),
            harmony.get("harmonic_rhythm")),
        "- 强拍和弦音: %s（%s/%s）；旋律和弦音: %s" % (
            _pct((harmony.get("strong_beat_chord_tone") or {}).get("ratio")),
            (harmony.get("strong_beat_chord_tone") or {}).get("chord_tone_hits"),
            (harmony.get("strong_beat_chord_tone") or {}).get("eligible_notes"),
            _pct((harmony.get("melody_chord_tone") or {}).get("ratio"))),
    ])
    dissonance = harmony.get("dissonance") or {}
    if dissonance.get("available"):
        lines.append(
            "- 不协和: 强冲突时长占比 %s；非和弦音时长占比 %s；事件 %s" % (
                _pct(dissonance.get("harsh_mass_ratio")),
                _pct(dissonance.get("non_chord_mass_ratio")),
                dissonance.get("harsh_events"),
            ))
    suspensions = harmony.get("suspensions") or {}
    if suspensions.get("available"):
        lines.append(
            "- 挂留候选: %s；级进解决 %s（%s）" % (
                suspensions.get("count"), suspensions.get("resolved_by_step"),
                _pct(suspensions.get("resolution_rate")),
            ))
    rhythm = r.get("rhythm") or {}
    lines.extend([
        "",
        "## 节奏与时间",
        "- 全曲休止: 比例 %s；最长 %s 秒；旋律休止: 比例 %s" % (
            _pct((rhythm.get("rest") or {}).get("rest_ratio")),
            _fmt_number((rhythm.get("rest") or {}).get("longest_rest_sec"), 2),
            _pct((rhythm.get("melody_rest") or {}).get("rest_ratio"))),
        "- 网格感: %s；16 分对齐 %s%%；切分率 %s；尾部空白 %s 秒" % (
            rhythm.get("grid_feel"), rhythm.get("grid_16th_pct"),
            _pct((rhythm.get("melody_syncopation") or {}).get("syncopation_rate")),
            _fmt_number((r.get("closure") or {}).get("trailing_silence_sec"), 2)),
    ])
    windows = rhythm.get("density_windows") or {}
    if windows.get("densest"):
        lines.append(
            "- 密度窗: 最密 %s 个/秒（%s–%s 秒）；最疏 %s 个/秒（%s–%s 秒）" % (
                _fmt_number(windows["densest"].get("density_per_sec"), 2),
                windows["densest"].get("start_sec"), windows["densest"].get("end_sec"),
                _fmt_number(windows["sparsest"].get("density_per_sec"), 2),
                windows["sparsest"].get("start_sec"), windows["sparsest"].get("end_sec"),
            ))
    structure = r.get("structure") or {}
    lines.extend([
        "",
        "## 结构",
        "- 段落: %s（来源 %s，置信 %s）；标签 %s" % (
            structure.get("section_count"), structure.get("section_source"),
            structure.get("section_confidence"),
            " ".join(structure.get("section_labels") or []) or "-"),
        "- 重复度 %s；新颖度 %s；段长 CV %s；长度平衡 %s；空小节 %s" % (
            _pct(structure.get("repetition_rate")),
            _pct(structure.get("novelty_rate")),
            _fmt_number(structure.get("section_length_cv"), 3),
            "是" if structure.get("section_length_balanced") else "否",
            structure.get("empty_bar_count")),
        "- 方法: %s" % structure.get("section_method"),
    ])
    if structure.get("declared_form"):
        lines.append("- 声明 form: %s" % structure["declared_form"])
    if structure.get("empty_bars"):
        lines.append("- 空小节位置: %s" % structure["empty_bars"])
    lines.extend(["", "## 风险与证据"])
    risks = r.get("risks") or []
    if not risks:
        lines.append("- 无")
    for risk in risks:
        lines.append(
            "- [%s] %s — %s; 证据 `%s`" % (
                risk.get("severity"), risk.get("code"), risk.get("message"),
                _evidence_text(risk.get("evidence")),
            ))
    score = r.get("score") or {}
    lines.extend([
        "",
        "## 工程健康分",
        "- 总体: %s / 10（%s）" % (
            _fmt_number(score.get("overall"), 1), score.get("rubric")),
        "- 分项: %s" % _score_breakdown_text(r),
    ])
    if score.get("raw_components"):
        lines.append("- 未扣风险分: %s" % " ".join(
            "%s%s" % (SCORE_LABELS[name], _fmt_number(value, 1))
            for name, value in score["raw_components"].items()
            if value is not None
        ))
    if score.get("penalties"):
        lines.append("- 风险扣分: %s" % _evidence_text(score["penalties"]))
    lines.append("- 口径: %s" % score.get("method"))
    manifest = r.get("manifest") or {}
    if manifest.get("found"):
        lines.extend([
            "",
            "## Manifest",
            "- path: `%s`；format: %s；tool: %s；id: %s" % (
                manifest.get("path"), manifest.get("format"),
                manifest.get("tool"), manifest.get("id")),
            "- 标题: %s（%s）" % (manifest.get("title"), manifest.get("title_source")),
            "- 声明与实测: %s" % _evidence_text(manifest.get("checks")),
            "- 不一致字段: %s" % (manifest.get("mismatches") or "无"),
        ])
    lines.extend([
        "",
        "> 工程健康分与风险证据是启发式检查，同批内排序用，不是听感评分，也不要求真人复核。",
    ])
    return "\n".join(lines) + "\n"
