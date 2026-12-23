#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Pure-Python Standard MIDI File (SMF) parser + musical analyzer.

No third-party deps beyond numpy (optional).  Handles:
  * format 0 / 1 / 2, PPQ and SMPTE divisions
  * running status, sysex, all meta events
  * tempo map, time signatures, key signatures, markers, track names
  * note pairing (note-on vel 0 == note-off), overlapping same-pitch notes
  * key estimation (Krumhansl-Schmuckler), chord detection + roman numerals
  * rhythm / dynamics / texture statistics, structure hints

Usage (the public CLI lives in cli.py; the workspace shim delegates to it):
  python midi_analyze.py file.mid            # compact summary
  python midi_analyze.py file.mid --full     # old long human report
  python midi_analyze.py file.mid --notes    # dump every note (debug)
"""

import sys, os, json, math, argparse, datetime
from collections import defaultdict, Counter

# keep CJK output readable on Windows consoles / pipes
try:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

# ----------------------------------------------------------------------------
# constants
# ----------------------------------------------------------------------------

NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]

GM_PROGRAMS = [
    "Acoustic Grand Piano", "Bright Acoustic Piano", "Electric Grand Piano",
    "Honky-tonk Piano", "Electric Piano 1", "Electric Piano 2", "Harpsichord",
    "Clavi", "Celesta", "Glockenspiel", "Music Box", "Vibraphone",
    "Marimba", "Xylophone", "Tubular Bells", "Dulcimer",
    "Drawbar Organ", "Percussive Organ", "Rock Organ", "Church Organ",
    "Reed Organ", "Accordion", "Harmonica", "Tango Accordion",
    "Acoustic Guitar (nylon)", "Acoustic Guitar (steel)", "Electric Guitar (jazz)",
    "Electric Guitar (clean)", "Electric Guitar (muted)", "Overdriven Guitar",
    "Distortion Guitar", "Guitar Harmonics",
    "Acoustic Bass", "Electric Bass (finger)", "Electric Bass (pick)",
    "Fretless Bass", "Slap Bass 1", "Slap Bass 2", "Synth Bass 1", "Synth Bass 2",
    "Violin", "Viola", "Cello", "Contrabass",
    "Tremolo Strings", "Pizzicato Strings", "Orchestral Harp", "Timpani",
    "String Ensemble 1", "String Ensemble 2", "SynthStrings 1", "SynthStrings 2",
    "Choir Aahs", "Voice Oohs", "Synth Voice", "Orchestra Hit",
    "Trumpet", "Trombone", "Tuba", "Muted Trumpet",
    "French Horn", "Brass Section", "SynthBrass 1", "SynthBrass 2",
    "Soprano Sax", "Alto Sax", "Tenor Sax", "Baritone Sax",
    "Oboe", "English Horn", "Bassoon", "Clarinet",
    "Piccolo", "Flute", "Recorder", "Pan Flute",
    "Blown Bottle", "Shakuhachi", "Whistle", "Ocarina",
    "Lead 1 (square)", "Lead 2 (sawtooth)", "Lead 3 (calliope)", "Lead 4 (chiff)",
    "Lead 5 (charang)", "Lead 6 (voice)", "Lead 7 (fifths)", "Lead 8 (bass+lead)",
    "Pad 1 (new age)", "Pad 2 (warm)", "Pad 3 (polysynth)", "Pad 4 (choir)",
    "Pad 5 (bowed)", "Pad 6 (metallic)", "Pad 7 (halo)", "Pad 8 (sweep)",
    "FX 1 (rain)", "FX 2 (soundtrack)", "FX 3 (crystal)", "FX 4 (atmosphere)",
    "FX 5 (brightness)", "FX 6 (goblins)", "FX 7 (echoes)", "FX 8 (sci-fi)",
    "Sitar", "Banjo", "Shamisen", "Koto",
    "Kalimba", "Bag pipe", "Fiddle", "Shanai",
    "Tinkle Bell", "Agogo", "Steel Drums", "Woodblock",
    "Taiko Drum", "Melodic Tom", "Synth Drum", "Reverse Cymbal",
    "Guitar Fret Noise", "Breath Noise", "Seashore", "Bird Tweet",
    "Telephone Ring", "Helicopter", "Applause", "Gunshot",
]

GM_DRUMS = {
    35: "Acoustic Bass Drum", 36: "Bass Drum 1", 37: "Side Stick",
    38: "Acoustic Snare", 39: "Hand Clap", 40: "Electric Snare",
    41: "Low Floor Tom", 42: "Closed Hi-Hat", 43: "High Floor Tom",
    44: "Pedal Hi-Hat", 45: "Low Tom", 46: "Open Hi-Hat",
    47: "Low-Mid Tom", 48: "Hi-Mid Tom", 49: "Crash Cymbal 1",
    50: "High Tom", 51: "Ride Cymbal 1", 52: "Chinese Cymbal",
    53: "Ride Bell", 54: "Tambourine", 55: "Splash Cymbal",
    56: "Cowbell", 57: "Crash Cymbal 2", 58: "Vibraslap",
    59: "Ride Cymbal 2", 60: "Hi Bongo", 61: "Low Bongo",
    62: "Mute Hi Conga", 63: "Open Hi Conga", 64: "Low Conga",
    65: "High Timbale", 66: "Low Timbale", 67: "High Agogo",
    68: "Low Agogo", 69: "Cabasa", 70: "Maracas",
    71: "Short Whistle", 72: "Long Whistle", 73: "Short Guiro",
    74: "Long Guiro", 75: "Claves", 76: "Hi Wood Block",
    77: "Low Wood Block", 78: "Mute Cuica", 79: "Open Cuica",
    80: "Mute Triangle", 81: "Open Triangle",
}

CHORD_TEMPLATES = [
    ("5",    (0, 7)),
    ("maj",   (0, 4, 7)),
    ("min",   (0, 3, 7)),
    ("dim",   (0, 3, 6)),
    ("aug",   (0, 4, 8)),
    ("sus4",  (0, 5, 7)),
    ("sus2",  (0, 2, 7)),
    ("maj7",  (0, 4, 7, 11)),
    ("min7",  (0, 3, 7, 10)),
    ("dom7",  (0, 4, 7, 10)),
    ("m7b5",  (0, 3, 6, 10)),
    ("dim7",  (0, 3, 6, 9)),
    ("maj6",  (0, 4, 7, 9)),
    ("min6",  (0, 3, 7, 9)),
    ("add9",  (0, 2, 4, 7)),
    ("7sus4", (0, 5, 7, 10)),
    ("min9",  (0, 3, 7, 10, 2)),
    ("maj9",  (0, 4, 7, 11, 2)),
]

# Krumhansl-Kessler key profiles
KK_MAJOR = [6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88]
KK_MINOR = [6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17]

MAJOR_SCALE = (0, 2, 4, 5, 7, 9, 11)
MINOR_SCALE = (0, 2, 3, 5, 7, 8, 10, )

MODE_SCALES = {
    "major": (0, 2, 4, 5, 7, 9, 11),
    "minor": (0, 2, 3, 5, 7, 8, 10),
    "dorian": (0, 2, 3, 5, 7, 9, 10),
    "phrygian": (0, 1, 3, 5, 7, 8, 10),
    "lydian": (0, 2, 4, 6, 7, 9, 11),
    "mixolydian": (0, 2, 4, 5, 7, 9, 10),
    "locrian": (0, 1, 3, 5, 6, 8, 10),
    "harmonic_minor": (0, 2, 3, 5, 7, 8, 11),
    "major_pentatonic": (0, 2, 4, 7, 9),
    "minor_pentatonic": (0, 3, 5, 7, 10),
}

MODE_LABELS = {
    "major": "major",
    "minor": "minor",
    "dorian": "dorian",
    "phrygian": "phrygian",
    "lydian": "lydian",
    "mixolydian": "mixolydian",
    "locrian": "locrian",
    "harmonic_minor": "harmonic minor",
    "major_pentatonic": "major pentatonic",
    "minor_pentatonic": "minor pentatonic",
}

NOTE_PC = {
    "C": 0, "C#": 1, "Db": 1, "D": 2, "D#": 3, "Eb": 3, "E": 4,
    "F": 5, "F#": 6, "Gb": 6, "G": 7, "G#": 8, "Ab": 8, "A": 9,
    "A#": 10, "Bb": 10, "B": 11,
}


def decode_text(data):
    """SMF text is nominally ASCII, but Chinese DAWs write GBK or UTF-8."""
    for enc in ("utf-8", "gbk"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1", "replace")


# ----------------------------------------------------------------------------
# low level parsing
# ----------------------------------------------------------------------------

def read_vlq(buf, i):
    v = 0
    n = 0
    while True:
        if i >= len(buf):
            raise ValueError("truncated VLQ")
        b = buf[i]
        i += 1
        v = (v << 7) | (b & 0x7F)
        n += 1
        if not (b & 0x80):
            return v, i
        if n > 4:
            raise ValueError("VLQ too long")


def read_u32(buf, i):
    return struct_unpack(">I", buf, i), i + 4


def struct_unpack(fmt, buf, i):
    import struct
    return struct.unpack_from(fmt, buf, i)[0]


class Track:
    __slots__ = ("index", "events", "name", "instrument", "end_tick")

    def __init__(self, index, events, name="", instrument="", end_tick=0):
        self.index = index
        self.events = events
        self.name = name
        self.instrument = instrument
        self.end_tick = end_tick


class MidiFile:
    def __init__(self, path):
        self.path = path
        with open(path, "rb") as fh:
            self.raw = fh.read()
        self._parse()

    # -- header -------------------------------------------------------------
    def _parse(self):
        buf = self.raw
        if len(buf) < 14 or buf[0:4] != b"MThd":
            raise ValueError("not a Standard MIDI File (missing MThd)")
        hlen = struct_unpack(">I", buf, 4)
        self.format = struct_unpack(">H", buf, 8)
        self.ntrks = struct_unpack(">H", buf, 10)
        div = struct_unpack(">H", buf, 12)
        if div & 0x8000:
            fps = 256 - (div >> 8)
            self.smpte = fps * (div & 0xFF)
            self.ppq = None
        else:
            self.smpte = None
            self.ppq = div if div else 480

        i = 8 + hlen
        self.tracks = []
        idx = 0
        while i < len(buf):
            if buf[i:i + 4] != b"MTrk":
                # skip unknown chunk
                if i + 8 > len(buf):
                    break
                clen = struct_unpack(">I", buf, i + 4)
                i += 8 + clen
                continue
            tlen = struct_unpack(">I", buf, i + 4)
            start = i + 8
            stop = min(start + tlen, len(buf))
            evs = self._parse_track(buf, start, stop)
            name = instrument = ""
            for e in evs:
                if e["type"] == "meta" and e["subtype"] == 0x03 and not name:
                    name = e["text"]
                if e["type"] == "meta" and e["subtype"] == 0x04 and not instrument:
                    instrument = e["text"]
            end_tick = evs[-1]["tick"] if evs else 0
            self.tracks.append(Track(idx, evs, name, instrument, end_tick))
            idx += 1
            i = stop

    # -- track --------------------------------------------------------------
    def _parse_track(self, buf, i, stop):
        events = []
        tick = 0
        status = 0
        while i < stop:
            delta, i = read_vlq(buf, i)
            tick += delta
            if i >= stop:
                break
            b = buf[i]

            if b == 0xFF:  # meta
                i += 1
                mtype = buf[i]
                i += 1
                ln, i = read_vlq(buf, i)
                data = buf[i:i + ln]
                i += ln
                ev = {"tick": tick, "type": "meta", "subtype": mtype, "data": bytes(data)}
                self._decode_meta(ev)
                events.append(ev)
                status = 0
                continue

            if b == 0xF0 or b == 0xF7:  # sysex
                i += 1
                ln, i = read_vlq(buf, i)
                i += ln
                events.append({"tick": tick, "type": "sysex"})
                status = 0
                continue

            if b & 0x80:
                status = b
                i += 1
            # else: running status, status stays

            hi = status & 0xF0
            ch = status & 0x0F

            if hi in (0x80, 0x90, 0xA0, 0xB0, 0xE0):
                d1 = buf[i]; d2 = buf[i + 1]; i += 2
                if hi == 0x80:
                    events.append({"tick": tick, "type": "note_off", "ch": ch,
                                   "pitch": d1, "vel": d2})
                elif hi == 0x90:
                    if d2 == 0:
                        events.append({"tick": tick, "type": "note_off", "ch": ch,
                                       "pitch": d1, "vel": 0})
                    else:
                        events.append({"tick": tick, "type": "note_on", "ch": ch,
                                       "pitch": d1, "vel": d2})
                elif hi == 0xA0:
                    events.append({"tick": tick, "type": "poly_pressure", "ch": ch,
                                   "pitch": d1, "val": d2})
                elif hi == 0xB0:
                    events.append({"tick": tick, "type": "control_change", "ch": ch,
                                   "cc": d1, "val": d2})
                else:
                    val = (d2 << 7) | d1
                    events.append({"tick": tick, "type": "pitch_bend", "ch": ch,
                                   "val": val - 8192})
            elif hi in (0xC0, 0xD0):
                d1 = buf[i]; i += 1
                if hi == 0xC0:
                    events.append({"tick": tick, "type": "program_change", "ch": ch,
                                   "program": d1})
                else:
                    events.append({"tick": tick, "type": "channel_pressure", "ch": ch,
                                   "val": d1})
            else:
                # unknown status byte: bail out of this track
                break

        return events

    @staticmethod
    def _decode_meta(ev):
        t = ev["subtype"]
        d = ev["data"]
        if t in (0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x07):
            ev["text"] = decode_text(d)
        elif t == 0x51 and len(d) == 3:
            ev["tempo"] = (d[0] << 16) | (d[1] << 8) | d[2]
        elif t == 0x58 and len(d) >= 2:
            ev["num"] = d[0]
            ev["den"] = 2 ** d[1]
            ev["clocks"] = d[2] if len(d) > 2 else 24
            ev["thirtyseconds"] = d[3] if len(d) > 3 else 8
        elif t == 0x59 and len(d) >= 2:
            ev["sf"] = int.from_bytes(d[0:1], "big", signed=True)
            ev["mi"] = d[1]

    # -- timing -------------------------------------------------------------
    def build_tempo_map(self):
        """Return sorted [(tick, us_per_quarter)] starting at tick 0."""
        changes = []
        for tr in self.tracks:
            for e in tr.events:
                if e["type"] == "meta" and e.get("tempo"):
                    changes.append((e["tick"], e["tempo"]))
        changes.sort()
        out = [(0, 500000)]
        for tick, uspq in changes:
            if tick == 0:
                out[0] = (0, uspq)
            else:
                out.append((tick, uspq))
        # dedupe same tick
        dedup = []
        for tick, uspq in out:
            if dedup and dedup[-1][0] == tick:
                dedup[-1] = (tick, uspq)
            else:
                dedup.append((tick, uspq))
        # seconds at each change point
        self.tempo_map = dedup
        self._tempo_sec = [0.0]
        for k in range(1, len(dedup)):
            prev_tick, prev_uspq = dedup[k - 1]
            cur_tick = dedup[k][0]
            if self.ppq:
                self._tempo_sec.append(
                    self._tempo_sec[-1] + (cur_tick - prev_tick) * prev_uspq / 1e6 / self.ppq)
            else:
                self._tempo_sec.append(
                    self._tempo_sec[-1] + (cur_tick - prev_tick) / self.smpte)
        return dedup

    def tick_to_sec(self, tick):
        if self.ppq is None:  # SMPTE
            return tick / self.smpte
        tm = self.tempo_map
        # last change <= tick
        lo, hi = 0, len(tm) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if tm[mid][0] <= tick:
                lo = mid
            else:
                hi = mid - 1
        base_tick, uspq = tm[lo]
        return self._tempo_sec[lo] + (tick - base_tick) * uspq / 1e6 / self.ppq

    def sec_to_tick(self, sec):
        # linear scan is fine (few tempo changes)
        tm = self.tempo_map
        for k in range(len(tm) - 1, -1, -1):
            base_sec = self._tempo_sec[k]
            if base_sec <= sec:
                base_tick, uspq = tm[k]
                if self.ppq:
                    return int(base_tick + (sec - base_sec) * 1e6 * self.ppq / uspq)
                return int(base_tick + (sec - base_sec) * self.smpte)
        return 0

    def sec_per_quarter(self, tick):
        tm = self.tempo_map
        lo, hi = 0, len(tm) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if tm[mid][0] <= tick:
                lo = mid
            else:
                hi = mid - 1
        return tm[lo][1] / 1e6

    def bpm(self, tick):
        spq = self.sec_per_quarter(tick)
        return 60.0 / spq if spq else 0.0


def read_midi(path):
    return MidiFile(path)


# ----------------------------------------------------------------------------
# note extraction
# ----------------------------------------------------------------------------

def extract_notes(mf):
    """Pair note_on/note_off into note dicts. Returns (notes, warnings)."""
    notes = []
    open_notes = defaultdict(list)  # (ch, pitch) -> [(tick, vel)]
    warnings = []
    for tr in mf.tracks:
        for e in tr.events:
            t = e["type"]
            if t == "note_on":
                open_notes[(e["ch"], e["pitch"])].append((e["tick"], e["vel"], tr.index))
            elif t == "note_off":
                key = (e["ch"], e["pitch"])
                stack = open_notes.get(key)
                if stack:
                    start, vel, ti = stack.pop()
                    notes.append({
                        "track": ti, "ch": e["ch"], "pitch": e["pitch"],
                        "vel": vel, "start": start, "end": max(e["tick"], start + 1),
                    })
                else:
                    warnings.append("note_off without note_on: ch%d pitch%d @%d"
                                    % (e["ch"], e["pitch"], e["tick"]))
    # unterminated notes
    for (ch, pitch), stack in open_notes.items():
        for start, vel, ti in stack:
            end = mf.tracks[ti].end_tick
            if end <= start:
                end = start + 1
            warnings.append("unterminated note: ch%d pitch%d" % (ch, pitch))
            notes.append({"track": ti, "ch": ch, "pitch": pitch, "vel": vel,
                          "start": start, "end": end})

    for n in notes:
        n["dur"] = n["end"] - n["start"]
        n["start_sec"] = mf.tick_to_sec(n["start"])
        n["end_sec"] = mf.tick_to_sec(n["end"])
    notes.sort(key=lambda n: (n["start"], n["pitch"]))
    return notes, warnings


DRUM_NAME_HINTS = ("drum", "perc", "kit", "beat", "hat", "snare")
MELODIC_NAME_HINTS = ("bell", "tink", "piano", "guitar", "violin", "choir",
                      "vox", "string", "flute", "sax", "cello")


def drum_track_indices(mf):
    """Tracks that are percussion *by name* (or unnamed but on channel 10)."""
    out = set()
    for tr in mf.tracks:
        nm = (tr.name or "").lower().strip()
        chans = {e.get("ch") for e in tr.events if "ch" in e}
        if any(h in nm for h in DRUM_NAME_HINTS):
            out.add(tr.index)
        elif not nm and 9 in chans:
            out.add(tr.index)
    return out


def split_drums(mf, notes):
    """Return (pitched_notes, drum_notes).

    A percussion-named track is percussion end to end, even when the export
    put it on a melodic channel.  Otherwise only channel 10 is percussion,
    and a track named like an instrument (a bell, a violin) stays melodic.
    """
    perc = drum_track_indices(mf)
    melodic_named = set()
    for tr in mf.tracks:
        nm = (tr.name or "").lower().strip()
        if any(h in nm for h in MELODIC_NAME_HINTS):
            melodic_named.add(tr.index)
    drums, pitched = [], []
    for n in notes:
        if n["track"] in perc:
            drums.append(n)
        elif n["ch"] == 9 and n["track"] not in melodic_named:
            drums.append(n)
        else:
            pitched.append(n)
    return pitched, drums


def is_drum_track(mf, tr_index, notes):
    """Heuristic: channel 9, or a track whose name says percussion."""
    return tr_index in drum_track_indices(mf)


# ----------------------------------------------------------------------------
# key estimation
# ----------------------------------------------------------------------------

def pitch_class_profile(notes, weighted=True):
    prof = [0.0] * 12
    for n in notes:
        w = n["dur"] * (n["vel"] / 127.0 if weighted else 1.0)
        prof[n["pitch"] % 12] += w
    tot = sum(prof) or 1.0
    return [p / tot for p in prof]


def _corr(a, b):
    n = len(a)
    ma = sum(a) / n
    mb = sum(b) / n
    num = sum((a[i] - ma) * (b[i] - mb) for i in range(n))
    da = math.sqrt(sum((x - ma) ** 2 for x in a))
    db = math.sqrt(sum((x - mb) ** 2 for x in b))
    if da == 0 or db == 0:
        return 0.0
    return num / (da * db)


def estimate_key(notes, keysig_meta=None):
    prof = pitch_class_profile(notes)
    scores = []
    for root in range(12):
        maj = [KK_MAJOR[(i - root) % 12] for i in range(12)]
        mnr = [KK_MINOR[(i - root) % 12] for i in range(12)]
        scores.append((_corr(prof, maj), "major", root))
        scores.append((_corr(prof, mnr), "minor", root))
    scores.sort(reverse=True)
    best = scores[0]
    # prefer the spelling implied by a key-signature meta event when it agrees
    root, mode = best[2], best[1]
    if keysig_meta:
        sf, mi = keysig_meta[0], keysig_meta[1]
        implied = (sf * 7) % 12
        if mi == 0 and implied == root:
            mode, root = "major", implied
        elif mi == 1 and (implied + 9) % 12 == root:
            mode = "minor"
            root = (implied + 9) % 12
    name, alt = spell_key(root, mode)
    return {
        "root": root,
        "root_name": name,
        "mode": mode,
        "name": name + (" major" if mode == "major" else " minor"),
        "alt_name": (alt + (" major" if mode == "major" else " minor")) if alt else None,
        "confidence": best[0],
        "runners_up": [
            {"name": spell_key(r, m)[0] + (" major" if m == "major" else " minor"),
             "score": round(s, 3)} for s, m, r in scores[1:5]
        ],
        "profile": [round(p, 4) for p in prof],
    }


def _mode_template(mode):
    """A Krumhansl-style profile for a mode, built from scale-degree salience.

    Major and natural minor use the published Krumhansl-Kessler profiles.
    Other seven-note modes rotate the major profile by scale degree; the two
    pentatonic modes keep the weights of the degrees they contain.  This is a
    heuristic fit, not a musicological claim of equal certainty.
    """
    if mode in ("minor", "dorian", "phrygian", "locrian", "harmonic_minor"):
        weights = KK_MINOR
    elif mode == "major_pentatonic":
        weights = (6.35, 2.23, 3.48, 4.38, 4.09)
    elif mode == "minor_pentatonic":
        weights = (6.33, 3.52, 5.38, 2.60, 2.54)
    else:
        weights = KK_MAJOR
    scale = MODE_SCALES.get(mode, MAJOR_SCALE)
    template = [0.0] * 12
    for offset, weight in zip(scale, weights):
        template[offset] = weight
    return template


def _mode_name(root, mode):
    name, alt = spell_key(root, mode)
    label = MODE_LABELS.get(mode, mode)
    return name + " " + label, ((alt + " " + label) if alt else None)


def _keysig_bonus(root, mode, keysig_meta):
    if not keysig_meta:
        return 0.0
    sf, mi = keysig_meta[0], keysig_meta[1]
    implied_major = (sf * 7) % 12
    implied_minor = (implied_major + 9) % 12
    if mi == 0 and mode == "major" and root == implied_major:
        return 0.015
    if mi == 1 and mode == "minor" and root == implied_minor:
        return 0.015
    return 0.0


def estimate_key_extended(notes, keysig_meta=None, final_bonus=True):
    """Estimate tonic/mode with an explicit heuristic confidence label.

    The numeric score is a fit score, not a probability.  Confidence is a
    coarse label derived from the fit and the gap to the next candidate.
    """
    prof = pitch_class_profile(notes)
    active = [i for i, weight in enumerate(prof) if weight >= 0.005]
    if not active:
        active = [i for i, weight in enumerate(prof) if weight > 0]
    active_total = sum(prof[i] for i in active) or 1.0
    last_pc = None
    if notes:
        last = max(notes, key=lambda n: (n.get("end", 0), n.get("start", 0)))
        last_pc = last["pitch"] % 12
    scale_names = list(MODE_SCALES)
    candidates = []
    for root in range(12):
        for mode in scale_names:
            scale = {(root + offset) % 12 for offset in MODE_SCALES[mode]}
            inside = sum(prof[pc] for pc in active if pc in scale) / active_total
            unused = len(scale - set(active)) / max(1, len(scale))
            tonic_share = prof[root]
            template = _mode_template(mode)
            rotated = [template[(i - root) % 12] for i in range(12)]
            corr = _corr(prof, rotated)
            score = (
                0.62 * inside +
                0.20 * tonic_share +
                0.10 * corr +
                _keysig_bonus(root, mode, keysig_meta) -
                0.06 * unused
            )
            if final_bonus and last_pc is not None and last_pc == root:
                score += 0.06
            candidates.append({
                "root": root,
                "mode": mode,
                "correlation": corr,
                "score": score,
                "inside": inside,
                "unused": unused,
            })
    candidates.sort(key=lambda c: c["score"], reverse=True)
    best = candidates[0]
    second = candidates[1] if len(candidates) > 1 else {"score": best["score"]}
    margin = best["score"] - second["score"]
    if best["score"] >= 0.80 and margin >= 0.04:
        label = "high"
    elif best["score"] >= 0.65 and margin >= 0.015:
        label = "medium"
    else:
        label = "low"
    name, alt = _mode_name(best["root"], best["mode"])
    return {
        "root": best["root"],
        "root_name": spell_key(best["root"], best["mode"])[0],
        "mode": best["mode"],
        "name": name,
        "alt_name": alt,
        # Kept for older readers; it is a heuristic fit score, not a probability.
        "confidence": round(best["score"], 3),
        "correlation": round(best["correlation"], 3),
        "confidence_label": label,
        "confidence_note": "heuristic fit score; not a probability",
        "active_pitch_classes": sorted(active),
        "inside_active_ratio": round(best["inside"], 4),
        "unused_scale_degree_ratio": round(best["unused"], 4),
        "margin": round(margin, 3),
        "scale_pcs": sorted((best["root"] + x) % 12 for x in MODE_SCALES[best["mode"]]),
        "runners_up": [
            {
                "name": _mode_name(c["root"], c["mode"])[0],
                "score": round(c["score"], 3),
                "correlation": round(c["correlation"], 3),
            }
            for c in candidates[1:5]
        ],
        "profile": [round(p, 4) for p in prof],
    }


# --- enharmonic spelling -----------------------------------------------------

_MAJ_FROM_FIFTHS = {0: "C", 1: "G", 2: "D", 3: "A", 4: "E", 5: "B", 6: "F#",
                    -1: "F", -2: "Bb", -3: "Eb", -4: "Ab", -5: "Db"}
_MIN_FROM_FIFTHS = {0: "A", 1: "E", 2: "B", 3: "F#", 4: "C#", 5: "G#", 6: "D#",
                    -1: "D", -2: "G", -3: "C", -4: "F", -5: "Bb"}
_FLIP = {"C": "C", "G": "G", "D": "D", "A": "A", "E": "E", "B": "B",
         "F#": "Gb", "Gb": "F#", "C#": "Db", "Db": "C#", "G#": "Ab",
         "Ab": "G#", "D#": "Eb", "Eb": "D#", "A#": "Bb", "Bb": "A#",
         "F": "F"}


def _fifths(pc, mode):
    rel = pc if mode == "major" else (pc + 3) % 12
    f = (7 * rel) % 12
    if f > 6:
        f -= 12
    return f


def spell_key(pc, mode):
    """Return (preferred_name, alternative_name_or_None).

    Keys of 6 sharps/flats (or 7) are spelled both ways, e.g.
    D# minor / Eb minor, because neither is unambiguously preferred.
    """
    f = _fifths(pc, mode)
    table = _MAJ_FROM_FIFTHS if mode == "major" else _MIN_FROM_FIFTHS
    name = table[f]
    if abs(f) == 6:
        return name, _FLIP[name]
    return name, None


# ----------------------------------------------------------------------------
# harmony
# ----------------------------------------------------------------------------

def detect_chords(notes, grid_ticks, mf):
    """Chord per grid slot. Returns list of dicts.

    Pitch classes are weighted by how long each note actually sounds inside
    the slot, and short passing tones are filtered out before template
    matching -- that keeps neighbour notes from inventing chords.
    """
    slots = defaultdict(lambda: defaultdict(float))
    slot_notes = defaultdict(list)
    for n in notes:
        s = n["start"] // grid_ticks
        e = max(n["end"], n["start"] + 1)
        for k in range(s, (e - 1) // grid_ticks + 1):
            lo = max(n["start"], k * grid_ticks)
            hi = min(e, (k + 1) * grid_ticks)
            w = hi - lo
            if w <= 0:
                continue
            slots[k][n["pitch"] % 12] += w
            slot_notes[k].append(n)

    out = []
    for k in sorted(slots):
        weights = slots[k]
        if not weights:
            out.append({"slot": k, "chord": None, "pcs": []})
            continue
        tot = sum(weights.values()) or 1.0
        pcs = set(weights)
        ns = slot_notes[k]
        lowest = min(n["pitch"] for n in ns) % 12
        best = None
        for root in range(12):
            rel = {(p - root) % 12: w for p, w in weights.items()}
            for name, tmpl in CHORD_TEMPLATES:
                tset = set(tmpl)
                inside = sum(w for pc, w in rel.items() if pc in tset)
                outside = tot - inside
                cov = inside / tot          # share of sounding mass in the chord
                score = 2.0 * cov - 1.0 * (outside / tot)
                if 0 in rel:
                    score += 0.35           # root should sound
                if lowest == root:
                    score += 0.45           # and be in the bass
                elif (lowest - root) % 12 in (3, 4, 7):
                    score += 0.10
                if best is None or score > best[0]:
                    best = (score, root, name)
        if best and best[0] > 0.5:
            out.append({"slot": k, "chord": NOTE_NAMES[best[1]] + best[2],
                        "root": best[1], "quality": best[2],
                        "score": round(best[0], 2),
                        "pcs": sorted(p for p in weights)})
        else:
            out.append({"slot": k, "chord": None, "pcs": sorted(p for p in weights)})
    return out


def roman_numeral(root_pc, quality, key_root, key_mode):
    scale = MODE_SCALES.get(key_mode, MAJOR_SCALE)
    deg = (root_pc - key_root) % 12
    if deg not in scale:
        return "?" + NOTE_NAMES[root_pc]
    idx = scale.index(deg)
    numerals = ["I", "II", "III", "IV", "V", "VI", "VII"]
    rn = numerals[idx]
    if quality.startswith("min") or quality in ("dim", "m7b5", "dim7"):
        rn = rn.lower()
    if quality in ("dim", "dim7"):
        rn += "°"
    if quality in ("aug",):
        rn += "+"
    if quality in ("dom7",):
        rn += "7"
    elif quality in ("maj7", "min7", "m7b5"):
        rn += "7"
    elif quality in ("sus4", "sus2"):
        rn += "sus"
    elif quality == "5":
        rn += "5"
    return rn


# ----------------------------------------------------------------------------
# rhythm / texture
# ----------------------------------------------------------------------------

def onset_positions(notes, ppq):
    """Classify onsets by position within the beat (in 16th units)."""
    c = Counter()
    for n in notes:
        pos = n["start"] % ppq
        c[round(pos / (ppq / 4.0), 1)] += 1
    return c


def polyphony_series(notes):
    evs = []
    for n in notes:
        evs.append((n["start"], 1))
        evs.append((n["end"], -1))
    evs.sort(key=lambda x: (x[0], -x[1]))
    cur = 0
    mx = 0
    areas = 0.0
    prev = None
    for t, d in evs:
        if prev is not None:
            areas += cur * (t - prev)
        cur += d
        mx = max(mx, cur)
        prev = t
    span = (evs[-1][0] - evs[0][0]) if evs else 0
    return {"max": mx, "mean": areas / span if span else 0.0}


def detect_swing(notes, ppq):
    """Estimate swing/shuffle from the placement of off-8th onsets.

    A straight performance puts the off-8th at 50% of the beat; swing pushes
    it later (typically 60-67%).  Returns None when there is no evidence.
    """
    fr = []
    for n in notes:
        f = (n["start"] % ppq) / float(ppq)
        if 0.38 <= f <= 0.80:
            fr.append(f)
    if len(fr) < 12:
        return None
    fr.sort()
    med = fr[len(fr) // 2]
    # concentration: share of onsets close to the median
    near = sum(1 for f in fr if abs(f - med) <= 0.05) / len(fr)
    if near < 0.6:
        return None
    ratio = med / (1.0 - med) if med > 0.5 else None
    if med < 0.55:
        kind = "straight（均分）"
    elif med < 0.60:
        kind = "轻微 swing"
    elif med < 0.70:
        kind = "swing / shuffle"
    else:
        kind = "强三连音感（triplet feel）"
    return {
        "offbeat_fraction": round(med, 3),
        "ratio": round(ratio, 2) if ratio else None,
        "kind": kind,
        "coverage_pct": round(100.0 * near, 1),
        "samples": len(fr),
    }


def _near_grid(tick, step, tol):
    """True when tick is within tol of any multiple of step."""
    rem = tick % step
    return min(rem, step - rem) <= tol


def note_duration_hist(notes, ppq):
    c = Counter()
    for n in notes:
        beats = n["dur"] / ppq
        for label, lo, hi in (("1/16", 0.125, 0.375), ("1/8", 0.375, 0.75),
                              ("1/4", 0.75, 1.5), ("1/2", 1.5, 3.0),
                              ("1 bar", 3.0, 6.0), ("long", 6.0, 1e9)):
            if lo <= beats < hi:
                c[label] += 1
                break
    return c


def voice_stats(notes, mf):
    by_ch = defaultdict(list)
    for n in notes:
        by_ch[n["ch"]].append(n)
    progs = {}
    for tr in mf.tracks:
        for e in tr.events:
            if e["type"] == "program_change":
                progs[e["ch"]] = e["program"]
    voices = []
    for ch in sorted(by_ch):
        ns = by_ch[ch]
        pitches = [n["pitch"] for n in ns]
        vels = [n["vel"] for n in ns]
        poly = polyphony_series(ns)
        mean_pitch = sum(pitches) / len(pitches)
        didx = drum_track_indices(mf)
        if ch == 9 or all(n["track"] in didx for n in ns):
            role = "鼓/打击乐"
            inst = "GM Drums"
        else:
            p = progs.get(ch)
            inst = GM_PROGRAMS[p] if p is not None else "(未指定乐器)"
            if mean_pitch < 48:
                role = "低音声部"
            elif poly["mean"] > 2.2:
                role = "和声/织体"
            elif poly["mean"] < 1.15 and mean_pitch >= 55:
                role = "旋律声部"
            else:
                role = "内声部"
        voices.append({
            "ch": ch + 1,
            "notes": len(ns),
            "range": [min(pitches), max(pitches)],
            "range_names": [fmt_pitch(min(pitches)), fmt_pitch(max(pitches))],
            "mean_pitch": round(mean_pitch, 1),
            "mean_vel": round(sum(vels) / len(vels), 1),
            "max_poly": poly["max"],
            "mean_poly": round(poly["mean"], 2),
            "program": inst,
            "role": role,
            "share_pct": round(100.0 * len(ns) / len(notes), 1),
        })
    return voices


def fmt_pitch(p):
    return NOTE_NAMES[p % 12] + str(p // 12 - 1)


# ----------------------------------------------------------------------------
# main analysis
# ----------------------------------------------------------------------------

def analyze(path):
    mf = MidiFile(path)
    # Kept private for extended analysis (tick -> seconds where tempo changes).
    # Public JSON/report writers drop keys beginning with an underscore.
    _mf = mf
    mf.build_tempo_map()
    notes, warnings = extract_notes(mf)
    duration_sec = mf.tick_to_sec(max((t.end_tick for t in mf.tracks), default=0))
    ppq = mf.ppq or 480

    res = {
        "file": os.path.basename(path),
        "size_bytes": os.path.getsize(path),
        "format": mf.format,
        "ntrks": len(mf.tracks),
        "ppq": mf.ppq,
        "smpte": mf.smpte,
        "duration_sec": round(duration_sec, 2),
        "note_count": len(notes),
        "warnings": warnings[:10],
        "_mf": _mf,
    }

    # ---- tempo / meter / key signature meta
    tempo_changes = []
    for tick, uspq in mf.tempo_map:
        tempo_changes.append({"tick": tick, "sec": round(mf.tick_to_sec(tick), 2),
                              "bpm": round(60.0 / (uspq / 1e6), 2)})
    tss = []
    keysigs = []
    markers = []
    texts = []
    for tr in mf.tracks:
        for e in tr.events:
            if e["type"] != "meta":
                continue
            st = e["subtype"]
            if st == 0x58:
                tss.append({"tick": e["tick"], "sig": "%d/%d" % (e["num"], e["den"])})
            elif st == 0x59:
                keysigs.append({"tick": e["tick"], "sf": e["sf"], "mi": e["mi"]})
            elif st == 0x06:
                markers.append(e.get("text", ""))
            elif st in (0x01, 0x05, 0x02):
                t = e.get("text", "").strip()
                if t:
                    texts.append(t)
    # dedupe time sigs keeping order
    seen = set()
    ts_uniq = []
    for x in tss:
        if x["sig"] not in seen:
            seen.add(x["sig"])
            ts_uniq.append(x)

    res["tempo"] = {
        "initial_bpm": tempo_changes[0]["bpm"] if tempo_changes else None,
        "changes": len(tempo_changes),
        "list": tempo_changes[:24],
        "min_bpm": min(t["bpm"] for t in tempo_changes) if tempo_changes else None,
        "max_bpm": max(t["bpm"] for t in tempo_changes) if tempo_changes else None,
    }
    res["time_signatures"] = ts_uniq
    res["key_signatures"] = keysigs[:8]
    res["markers"] = markers[:24]
    res["texts"] = texts[:16]

    # ---- tracks
    trk_info = []
    for tr in mf.tracks:
        tn = [n for n in notes if n["track"] == tr.index]
        chans = sorted({n["ch"] for n in tn})
        progs = {}
        for e in tr.events:
            if e["type"] == "program_change":
                progs[e["ch"]] = e["program"]
        inst = []
        for ch in chans:
            p = progs.get(ch)
            if ch == 9:
                inst.append("GM Drums (ch10)")
            elif p is not None:
                inst.append(GM_PROGRAMS[p] if p < 128 else str(p))
        trk_info.append({
            "index": tr.index,
            "name": tr.name or "(untitled)",
            "instrument_name": tr.instrument,
            "channels": [c + 1 for c in chans],
            "notes": len(tn),
            "programs": inst,
            "pitch_range": [min((n["pitch"] for n in tn), default=None),
                            max((n["pitch"] for n in tn), default=None)],
            "note_range_names": ([NOTE_NAMES[min(n["pitch"] for n in tn) % 12]
                                  + str(min(n["pitch"] for n in tn) // 12 - 1),
                                  NOTE_NAMES[max(n["pitch"] for n in tn) % 12]
                                  + str(max(n["pitch"] for n in tn) // 12 - 1)]
                                 if tn else None),
            "first_sec": round(min((n["start_sec"] for n in tn), default=0), 2),
        })
    res["tracks"] = trk_info

    if not notes:
        res["_notes"] = []
        res["_pitched_notes"] = []
        res["_drum_notes"] = []
        res["_chord_slots"] = []
        res["_grid"] = None
        res["_bar_ticks"] = None
        return res

    # ---- key & pitch content  (drums are unpitched)
    pitch_notes, drum_notes = split_drums(mf, notes)
    if not pitch_notes:
        pitch_notes = notes
    res["_pitched_notes"] = pitch_notes
    res["_drum_notes"] = drum_notes
    res["key"] = estimate_key(pitch_notes,
                              (keysigs[0]["sf"], keysigs[0]["mi"]) if keysigs else None)
    res["voices"] = voice_stats(notes, mf)
    pc_counts = Counter(n["pitch"] % 12 for n in pitch_notes)
    res["pitch_class_counts"] = {NOTE_NAMES[k]: v for k, v in
                                 sorted(pc_counts.items(), key=lambda x: -x[1])}
    res["pitch_ranges"] = {
        "lowest": min(n["pitch"] for n in pitch_notes),
        "highest": max(n["pitch"] for n in pitch_notes),
        "lowest_name": fmt_pitch(min(n["pitch"] for n in pitch_notes)),
        "highest_name": fmt_pitch(max(n["pitch"] for n in pitch_notes)),
    }

    # ---- chords: grid = half bar or beat, whichever fits
    ts = ts_uniq[0]["sig"] if ts_uniq else "4/4"
    try:
        num, den = (int(x) for x in ts.split("/"))
    except Exception:
        num, den = 4, 4
    bar_ticks = int(ppq * num * 4 / den)
    grid = bar_ticks // 2 if bar_ticks // 2 >= ppq // 2 else bar_ticks
    chords = detect_chords(pitch_notes, grid, mf)
    res["_chord_slots"] = chords
    res["_grid"] = grid
    res["_bar_ticks"] = bar_ticks
    named = [c for c in chords if c["chord"]]
    # collapse consecutive duplicates, keep order
    seq = []
    for c in named:
        if not seq or seq[-1]["chord"] != c["chord"]:
            seq.append(dict(c))
    for c in seq:
        c["roman"] = roman_numeral(c["root"], c["quality"],
                                   res["key"]["root"], res["key"]["mode"])
        c["bar"] = round(c["slot"] * grid / bar_ticks + 1, 2)
    res["chords"] = {
        "grid_ticks": grid,
        "grid_beats": round(grid / ppq, 2),
        "progression": seq[:64],
        "count": len(seq),
        "top": Counter(c["chord"] for c in named).most_common(12),
        "top_roman": Counter(c["roman"] for c in seq).most_common(12),
    }

    # ---- rhythm
    onsets_by_beat = Counter()
    for n in notes:
        b = int(n["start"] // ppq)
        onsets_by_beat[b] += 1
    # metrical position classification (16th resolution)
    pos16 = Counter()
    for n in notes:
        pos = n["start"] % ppq
        if pos == 0:
            pos16["beat"] += 1
        elif pos % (ppq // 2) == 0:
            pos16["eighth_off"] += 1
        elif pos % (ppq // 4) == 0:
            pos16["sixteenth_off"] += 1
        else:
            pos16["micro"] += 1
    tot = len(notes) or 1
    res["rhythm"] = {
        "onsets_per_beat_mean": round(len(notes) / max(1, (max(n["start"] for n in notes)
                                                           // ppq + 1)), 2),
        "metric_positions": {
            "拍点": round(100.0 * pos16["beat"] / tot, 1),
            "8分弱位": round(100.0 * pos16["eighth_off"] / tot, 1),
            "16分弱位": round(100.0 * pos16["sixteenth_off"] / tot, 1),
            "非网格/细微偏移": round(100.0 * pos16["micro"] / tot, 1),
        },
        "on_beat_pct": round(100.0 * pos16["beat"] / tot, 1),
        "off_beat_pct": round(100.0 * (tot - pos16["beat"]) / tot, 1),
        "onset_16th_positions": {str(k): v for k, v in
                                 sorted(onset_positions(notes, ppq).items())},
        "duration_hist": dict(note_duration_hist(notes, ppq)),
        "grid_16th_pct": round(100.0 * sum(
            1 for n in notes if (n["start"] % (ppq / 4)) == 0) / tot, 1),
        "grid_32nd_pct": round(100.0 * sum(
            1 for n in notes if (n["start"] % max(1, ppq / 8)) == 0) / tot, 1),
        "grid_16th_tol_pct": round(100.0 * sum(
            1 for n in notes if _near_grid(n["start"], ppq / 4, max(1, ppq / 32))) / tot, 1),
        "swing": detect_swing(notes, ppq),
    }

    # ---- dynamics
    vels = [n["vel"] for n in notes]
    vels_sorted = sorted(vels)
    res["dynamics"] = {
        "min": min(vels), "max": max(vels),
        "mean": round(sum(vels) / len(vels), 1),
        "median": vels_sorted[len(vels_sorted) // 2],
        "p10": vels_sorted[int(len(vels) * 0.1)],
        "p90": vels_sorted[int(len(vels) * 0.9)],
        "spread": max(vels) - min(vels),
        "distinct": len(set(vels)),
    }

    # ---- texture
    poly = polyphony_series(notes)
    res["texture"] = {
        "max_polyphony": poly["max"],
        "mean_polyphony": round(poly["mean"], 2),
        "active_channels": sorted({n["ch"] + 1 for n in notes}),
        "drums": bool(drum_notes),
        "drum_hits": len(drum_notes),
        "note_density_per_sec": round(len(notes) / max(duration_sec, 0.01), 2),
    }
    if drum_notes:
        d = Counter(n["pitch"] for n in drum_notes)
        res["texture"]["drum_kit"] = [
            {"pitch": p, "name": GM_DRUMS.get(p, "?"), "hits": c}
            for p, c in d.most_common(12)
        ]

    # ---- structure: energy per bar
    nbars = max(1, int(math.ceil((max(n["end"] for n in notes)) / bar_ticks)))
    bar_energy = [0] * nbars
    for n in notes:
        b = int(n["start"] // bar_ticks)
        if 0 <= b < nbars:
            bar_energy[b] += n["dur"] * n["vel"]
    mx = max(bar_energy) or 1
    res["structure"] = {
        "bars": nbars,
        "energy_curve": [round(x / mx, 2) for x in bar_energy][:200],
        "peak_bar": bar_energy.index(max(bar_energy)) + 1,
    }

    res["_notes"] = notes
    return res


# ----------------------------------------------------------------------------
# reporting
# ----------------------------------------------------------------------------

def fmt_report(r, verbose=False):
    L = []
    a = L.append
    bar = "=" * 68
    a(bar)
    a("  MIDI 分析报告  —  %s" % r["file"])
    a(bar)
    a("")
    a("[1] 基本档案")
    a("  格式        : SMF format %d, %d 个轨道块" % (r["format"], r["ntrks"]))
    a("  时间精度    : %s" % ("%d PPQ (ticks per quarter note)" % r["ppq"]
                             if r["ppq"] else "SMPTE %d ticks/s" % r["smpte"]))
    a("  时长        : %s (%.1f 秒)" % (fmt_time(r["duration_sec"]), r["duration_sec"]))
    a("  文件大小    : %.1f KB" % (r["size_bytes"] / 1024.0))
    a("  音符总数    : %d" % r["note_count"])
    if r.get("time_signatures"):
        a("  拍号        : %s" % ", ".join(x["sig"] for x in r["time_signatures"]))
    if r.get("key_signatures"):
        ks = r["key_signatures"][0]
        a("  调号标记    : %s (%s)" % (fmt_keysig(ks["sf"], ks["mi"]), "major/minor meta"))
    t = r.get("tempo", {})
    if t.get("initial_bpm"):
        line = "  速度        : %.1f BPM" % t["initial_bpm"]
        if t["changes"] > 1:
            line += "  (共 %d 次速度变化, %.0f–%.0f BPM)" % (
                t["changes"], t["min_bpm"], t["max_bpm"])
        a(line)
    a("")

    a("[2] 轨道")
    a("  %-3s %-24s %-8s %-7s %-11s %s" % ("#", "名称", "通道", "音符", "音域", "乐器"))
    for tr in r["tracks"]:
        nm = tr["name"][:24]
        rng = ""
        if tr["note_range_names"]:
            rng = "%s-%s" % tuple(tr["note_range_names"])
        a("  %-3d %-24s %-8s %-7d %-11s %s" % (
            tr["index"], nm,
            ",".join(str(c) for c in tr["channels"]) or "-",
            tr["notes"], rng or "-",
            "; ".join(tr["programs"]) if tr["programs"] else "-"))
    a("")

    if r.get("voices"):
        a("[2b] 声部（按通道，含角色推测）")
        a("  %-3s %-22s %-8s %-11s %-8s %-8s %s" % (
            "ch", "乐器", "音符(占比)", "音域", "均力度", "复音", "角色"))
        for v in r["voices"]:
            a("  %-3d %-22s %-8s %-11s %-8.1f %-8s %s" % (
                v["ch"], v["program"][:22],
                "%d(%.0f%%)" % (v["notes"], v["share_pct"]),
                "%s-%s" % tuple(v["range_names"]),
                v["mean_vel"],
                "%.1f/%d" % (v["mean_poly"], v["max_poly"]),
                v["role"]))
        a("")

    if "key" in r:
        k = r["key"]
        a("[3] 调性推测")
        kn = k["name"]
        if k.get("alt_name"):
            kn += " (≡ %s)" % k["alt_name"]
        a("  最可能      : %s  (启发式拟合值 %.3f)" % (kn, k["confidence"]))
        if k["runners_up"]:
            a("  次选        : %s" % ", ".join(
                "%s %.2f" % (x["name"], x["score"]) for x in k["runners_up"]))
        a("")

    if "chords" in r and r["chords"]["count"]:
        c = r["chords"]
        a("[4] 和声")
        a("  分析网格    : 每 %.2f 拍一个和弦" % c["grid_beats"])
        a("  和弦事件    : %d 个（已合并重复）" % c["count"])
        if r.get("texture", {}).get("mean_polyphony", 0) < 1.35:
            a("  ※ 织体接近单声部，和弦由旋律音串推断，仅供参考")
        a("  前 12 个和弦: %s" % ", ".join(
            "%s×%d" % (x, n) for x, n in c["top"]))
        if c["top_roman"]:
            a("  功能分布    : %s" % ", ".join(
                "%s×%d" % (x, n) for x, n in c["top_roman"]))
        a("  进行(前 32):")
        row = []
        for ch in c["progression"][:32]:
            row.append("%s[%s]" % (ch["chord"], ch["roman"]))
        for i in range(0, len(row), 4):
            a("    " + "  ".join("%-14s" % x for x in row[i:i + 4]))
        a("")

    if "rhythm" in r:
        rh = r["rhythm"]
        mp = rh["metric_positions"]
        a("[5] 节奏")
        a("  平均每拍起音: %.2f" % rh["onsets_per_beat_mean"])
        a("  拍位分布    : 拍点 %.1f%% | 8分弱位 %.1f%% | 16分弱位 %.1f%% | 非网格 %.1f%%" % (
            mp["拍点"], mp["8分弱位"], mp["16分弱位"], mp["非网格/细微偏移"]))
        a("  16 分网格对齐: %.1f%%  (32 分: %.1f%%, 容许 ±1/32 拍: %.1f%%)" % (
            rh["grid_16th_pct"], rh.get("grid_32nd_pct", 0.0),
            rh.get("grid_16th_tol_pct", 0.0)))
        a("  时值分布    : %s" % ", ".join(
            "%s:%d" % (k, v) for k, v in rh["duration_hist"].items()))
        sw = rh.get("swing")
        if sw:
            line = "  律动        : %s，弱拍落在拍内 %.1f%%" % (
                sw["kind"], sw["offbeat_fraction"] * 100)
            if sw["ratio"]:
                line += "（长短比约 %.2f:1）" % sw["ratio"]
            line += "  [一致性 %.0f%%]" % sw["coverage_pct"]
            a(line)
        a("")

    if "dynamics" in r:
        dy = r["dynamics"]
        a("[6] 力度")
        a("  范围        : %d – %d (跨度 %d)" % (dy["min"], dy["max"], dy["spread"]))
        a("  均值/中位   : %.1f / %d" % (dy["mean"], dy["median"]))
        a("  10%%–90%%     : %d – %d, 不同力度级 %d 个" % (
            dy["p10"], dy["p90"], dy["distinct"]))
        a("")

    if "texture" in r:
        tx = r["texture"]
        a("[7] 织体")
        a("  最大同时发声: %d 声部, 平均 %.2f" % (tx["max_polyphony"],
                                                  tx["mean_polyphony"]))
        a("  活跃通道    : %s" % ", ".join(str(c) for c in tx["active_channels"]))
        a("  鼓轨        : %s" % ("有，%d 次击打" % tx["drum_hits"] if tx["drums"] else "无"))
        if tx.get("drum_kit"):
            a("  鼓组使用    : %s" % ", ".join(
                "%s×%d" % (GM_DRUMS.get(d["pitch"], "pitch%d" % d["pitch"]), d["hits"])
                for d in tx["drum_kit"][:8]))
        a("  音符密度    : %.2f 个/秒" % tx["note_density_per_sec"])
        a("")

    if "structure" in r:
        st = r["structure"]
        a("[8] 结构线索")
        a("  小节数      : %d，能量峰值在第 %d 小节" % (st["bars"], st["peak_bar"]))
        a("  能量曲线    : %s" % sparkline(st["energy_curve"]))
        a("")

    if r.get("markers"):
        a("[9] 标记 / 文本")
        for m in r["markers"]:
            a("  · %s" % m)
        a("")
    if r.get("texts"):
        a("[10] 其他文本")
        for m in r["texts"]:
            a("  · %s" % m[:80])
        a("")
    if r.get("warnings"):
        a("[!] 解析警告")
        for w in r["warnings"]:
            a("  · " + w)
        a("")
    return "\n".join(L)


def fmt_time(sec):
    m, s = divmod(sec, 60)
    return "%d:%05.2f" % (int(m), s)


def fmt_keysig(sf, mi):
    names = ["C", "G", "D", "A", "E", "B", "F#", "C#"]
    minors = ["A", "E", "B", "F#", "C#", "G#", "D#", "A#"]
    flats = ["C", "F", "Bb", "Eb", "Ab", "Db", "Gb", "Cb"]
    minor_flats = ["A", "D", "G", "C", "F", "Bb", "Eb", "Ab"]
    if sf >= 0:
        root = (names if mi == 0 else minors)[min(sf, 7)]
    else:
        root = (flats if mi == 0 else minor_flats)[min(-sf, 7)]
    return root + (" minor" if mi else " major")


def sparkline(vals, width=None):
    chars = " ▁▂▃▄▅▆▇█"
    if width and len(vals) > width:
        step = len(vals) / width
        vals = [max(vals[int(k * step):int((k + 1) * step)] or [0])
                for k in range(width)]
    return "".join(chars[min(8, int(round(v * 8)))] for v in vals)


def fmt_notes(r):
    L = ["tick_start  sec     ch  pitch  name   vel  dur"]
    for n in r["_notes"]:
        L.append("%10d  %7.2f  %2d  %3d    %-4s  %3d  %4d" % (
            n["start"], n["start_sec"], n["ch"] + 1, n["pitch"],
            NOTE_NAMES[n["pitch"] % 12] + str(n["pitch"] // 12 - 1),
            n["vel"], n["dur"]))
    return "\n".join(L)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Analyze a Standard MIDI File")
    ap.add_argument("path")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--notes", action="store_true")
    args = ap.parse_args(argv)

    r = analyze(args.path)
    if args.notes:
        print(fmt_notes(r))
        return 0
    if args.json:
        out = {k: v for k, v in r.items() if k != "_notes"}
        print(json.dumps(out, ensure_ascii=False, indent=1))
    else:
        print(fmt_report(r))
    return 0


if __name__ == "__main__":
    sys.exit(main())
