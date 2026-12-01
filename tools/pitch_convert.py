#!/usr/bin/env python3
"""
pitch_convert.py — turn a MIDI-dump JSON (or a standard pitch list) into the
clean, monophonic pitch.json the iMicobo singing game scores against.

Why this exists: AI/MIDI tools export the WHOLE performance — both hands, chords,
ornaments — as hundreds of overlapping notes. A singing game needs ONE note at a
time: the melody the singer follows. This does a best-effort "top-line" melody
extraction (drop the bass, take the highest voice, smooth out ornament spikes).

Usage:
    python3 pitch_convert.py INPUT.json OUTPUT-pitch.json [--song "Title"] \
        [--low 48] [--min-dur 0.09] [--frame 0.01]

For the BEST result, feed a melody-only / lead track instead of a full
transcription — then extraction has nothing to guess at.
"""
import json, sys, argparse

def load_notes(d):
    """Accept several shapes; return [(start, dur, midi, vel), ...]."""
    notes = []
    if isinstance(d, dict) and "tracks" in d:                 # MIDI-dump schema
        for tr in d["tracks"]:
            for n in tr.get("notes", []):
                t = n.get("startSeconds")
                dur = n.get("durationSeconds")
                p = n.get("pitch")
                if t is None or p is None:
                    continue
                notes.append((float(t), float(dur or 0.3), int(p), int(n.get("velocity", 80))))
    else:                                                     # already a note list
        arr = d.get("notes", d) if isinstance(d, dict) else d
        for n in arr:
            t = n.get("t", n.get("time", n.get("start")))
            dur = n.get("dur", n.get("duration", 0.3))
            p = n.get("midi", n.get("pitch", n.get("note")))
            if t is None or p is None:
                continue
            notes.append((float(t), float(dur), int(round(float(p))), int(n.get("velocity", 80))))
    notes.sort()
    return notes

def median(xs):
    xs = sorted(xs); n = len(xs)
    return xs[n//2] if n % 2 else (xs[n//2-1] + xs[n//2]) / 2

def extract_melody(notes, low_cut=48, frame=0.01, min_dur=0.09, smooth=9):
    if not notes:
        return []
    end_t = max(t + dur for t, dur, p, v in notes)
    # keep only notes that could be the sung line (drop left-hand bass)
    mel = [n for n in notes if n[2] >= low_cut]
    if not mel:
        mel = notes
    # frame sweep: at each instant take the HIGHEST sounding note (the top voice)
    nframes = int(end_t / frame) + 1
    seq = [None] * nframes
    for (t, dur, p, v) in mel:
        a = int(t / frame); b = max(a + 1, int((t + dur) / frame))
        for i in range(a, min(b, nframes)):
            if seq[i] is None or p > seq[i]:
                seq[i] = p
    # median-filter to kill single ornament spikes
    sm = seq[:]
    half = smooth // 2
    for i in range(nframes):
        window = [seq[j] for j in range(max(0, i-half), min(nframes, i+half+1)) if seq[j] is not None]
        sm[i] = int(round(median(window))) if window else None
    # group consecutive equal frames into notes
    out = []
    i = 0
    while i < nframes:
        if sm[i] is None:
            i += 1; continue
        j = i
        while j < nframes and sm[j] == sm[i]:
            j += 1
        t = i * frame; dur = (j - i) * frame
        if dur >= min_dur:
            out.append({"t": round(t, 3), "dur": round(dur, 3), "midi": sm[i]})
        i = j
    # merge adjacent same-pitch notes separated by a tiny gap
    merged = []
    for n in out:
        if merged and merged[-1]["midi"] == n["midi"] and n["t"] - (merged[-1]["t"] + merged[-1]["dur"]) < 0.08:
            merged[-1]["dur"] = round(n["t"] + n["dur"] - merged[-1]["t"], 3)
        else:
            merged.append(n)
    return merged

def snap_octaves(notes, window=6, maxdev=6):
    """Pull basic-pitch octave-jump errors back into the melody band.
    Harmless to scoring (which is octave-free) — this just tidies the visual lane
    so a stray note doesn't rocket to the top/bottom of the screen."""
    if not notes:
        return notes
    mids = [n["midi"] for n in notes]
    out = []
    for i, n in enumerate(notes):
        lo = max(0, i-window); hi = min(len(mids), i+window+1)
        center = sorted(mids[lo:hi])[(hi-lo)//2]       # robust local pitch
        m = n["midi"]
        while m - center > maxdev: m -= 12
        while center - m > maxdev: m += 12
        nn = dict(n); nn["midi"] = m
        out.append(nn)
    return out

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("inp"); ap.add_argument("out")
    ap.add_argument("--song", default=None)
    ap.add_argument("--low", type=int, default=48)
    ap.add_argument("--min-dur", type=float, default=0.09)
    ap.add_argument("--frame", type=float, default=0.01)
    ap.add_argument("--no-snap", action="store_true", help="skip octave-jump cleanup")
    a = ap.parse_args()
    d = json.load(open(a.inp, encoding="utf-8"))
    # If the input is already a clean note list (t/dur/midi), don't re-run melody
    # extraction — just load it. Only raw MIDI dumps ("tracks") need extraction.
    if isinstance(d, dict) and "tracks" in d:
        notes = extract_melody(load_notes(d), low_cut=a.low, frame=a.frame, min_dur=a.min_dur)
    else:
        # already a clean note list — just drop blips shorter than --min-dur
        notes = [{"t": t, "dur": dur, "midi": p}
                 for (t, dur, p, v) in load_notes(d) if dur >= a.min_dur]
    if not a.no_snap:
        notes = snap_octaves(notes)
    song = a.song or (d.get("song") if isinstance(d, dict) else None)
    out = {"offset": 0.0, "notes": notes}
    if song:
        out["song"] = song
    json.dump(out, open(a.out, "w", encoding="utf-8"), indent=2)
    ps = [n["midi"] for n in notes]
    print(f"wrote {len(notes)} melody notes -> {a.out}")
    if ps:
        print(f"melody range: midi {min(ps)}-{max(ps)}  "
              f"({max(ps)-min(ps)} semitones, {(max(ps)-min(ps))/12:.1f} octaves)  "
              f"snap={'off' if a.no_snap else 'on'}")

if __name__ == "__main__":
    main()
