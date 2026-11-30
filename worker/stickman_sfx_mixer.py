"""
Stickman Free — Lemo-Opuscar Sound Palette & Voice Mixer
Follows styles/stick-explainer/STYLE.md §7 ("Sound palette"):
  - Kalimba / celesta / glockenspiel / marimba / harp / pizzicato bass / soft vibraphone
  - Procedural foley via Lemo-Opuscar core/audio/sfx.py
  - Kokoro WAVs resampled to 48 kHz, compressed, placed ~10 dB RMS above music
  - Music bus dips 300 Hz–4 kHz and ducks gently under each spoken line
"""
import json
import os
import sys
import numpy as np
import soundfile as sf
import soxr

LIB = os.environ.get("LIB") or os.path.expanduser("~/lemo-opuscar")
if LIB not in sys.path:
    sys.path.insert(0, LIB)

from core.audio.sfx import SR, bp, lp, hp, add, compress, limit, click, whoosh, pop, thump


def midi_to_hz(m):
    return 440.0 * (2.0 ** ((m - 69.0) / 12.0))


def synth_kalimba(midi, dur=0.75, vel=0.55):
    f = midi_to_hz(midi)
    n = max(1, int(round(dur * SR)))
    tt = np.arange(n) / SR
    sig = (
        1.0 * np.sin(2 * np.pi * f * tt) * np.exp(-tt / 0.22)
        + 0.35 * np.sin(2 * np.pi * f * 2.98 * tt) * np.exp(-tt / 0.06)
        + 0.12 * np.sin(2 * np.pi * f * 5.8 * tt) * np.exp(-tt / 0.025)
    )
    att = np.minimum(1.0, tt / 0.004)
    return (sig * att * vel * 0.45).astype(np.float32)


def synth_marimba(midi, dur=0.45, vel=0.45):
    f = midi_to_hz(midi)
    n = max(1, int(round(dur * SR)))
    tt = np.arange(n) / SR
    sig = (
        1.0 * np.sin(2 * np.pi * f * tt) * np.exp(-tt / 0.14)
        + 0.28 * np.sin(2 * np.pi * f * 3.98 * tt) * np.exp(-tt / 0.035)
    )
    att = np.minimum(1.0, tt / 0.003)
    return (sig * att * vel * 0.42).astype(np.float32)


def synth_glock(midi, dur=0.9, vel=0.35):
    f = midi_to_hz(midi)
    n = max(1, int(round(dur * SR)))
    tt = np.arange(n) / SR
    sig = (
        1.0 * np.sin(2 * np.pi * f * tt) * np.exp(-tt / 0.38)
        + 0.4 * np.sin(2 * np.pi * f * 2.756 * tt) * np.exp(-tt / 0.18)
        + 0.18 * np.sin(2 * np.pi * f * 5.404 * tt) * np.exp(-tt / 0.08)
    )
    att = np.minimum(1.0, tt / 0.002)
    return (sig * att * vel * 0.28).astype(np.float32)


def synth_vibraphone(midi, dur=1.8, vel=0.42):
    f = midi_to_hz(midi)
    n = max(1, int(round(dur * SR)))
    tt = np.arange(n) / SR
    trem = 1.0 + 0.08 * np.sin(2 * np.pi * 5.2 * tt)
    sig = (
        1.0 * np.sin(2 * np.pi * f * tt) * np.exp(-tt / 0.72) * trem
        + 0.22 * np.sin(2 * np.pi * f * 3.99 * tt) * np.exp(-tt / 0.16)
    )
    att = np.minimum(1.0, tt / 0.006)
    return (sig * att * vel * 0.32).astype(np.float32)


def synth_harp(midi, dur=1.4, vel=0.45):
    f = midi_to_hz(midi)
    n = max(1, int(round(dur * SR)))
    tt = np.arange(n) / SR
    sig = (
        1.0 * np.sin(2 * np.pi * f * tt) * np.exp(-tt / 0.48)
        + 0.45 * np.sin(2 * np.pi * f * 2.0 * tt) * np.exp(-tt / 0.28)
        + 0.20 * np.sin(2 * np.pi * f * 3.0 * tt) * np.exp(-tt / 0.14)
        + 0.08 * np.sin(2 * np.pi * f * 4.0 * tt) * np.exp(-tt / 0.07)
    )
    att = np.minimum(1.0, tt / 0.005)
    return (sig * att * vel * 0.34).astype(np.float32)


def synth_pizz(midi, dur=0.55, vel=0.55):
    f = midi_to_hz(midi)
    n = max(1, int(round(dur * SR)))
    tt = np.arange(n) / SR
    sig = (
        1.0 * np.sin(2 * np.pi * f * tt) * np.exp(-tt / 0.18)
        + 0.55 * np.sin(2 * np.pi * f * 2.0 * tt) * np.exp(-tt / 0.11)
        + 0.28 * np.sin(2 * np.pi * f * 3.0 * tt) * np.exp(-tt / 0.06)
    )
    att = np.minimum(1.0, tt / 0.005)
    return (sig * att * vel * 0.38).astype(np.float32)


def synth_pad(midi, dur=3.0, vel=0.22):
    f = midi_to_hz(midi)
    n = max(1, int(round(dur * SR)))
    tt = np.arange(n) / SR
    sig = (
        0.7 * np.sin(2 * np.pi * f * tt)
        + 0.3 * np.sin(2 * np.pi * (f * 1.003) * tt)
        + 0.15 * np.sin(2 * np.pi * (f * 2.0) * tt)
    )
    env = np.minimum(1.0, tt / 0.55) * np.minimum(1.0, np.maximum(0.0, (dur - tt) / 0.65))
    return (lp(sig, 1800) * env * vel * 0.22).astype(np.float32)


def mix_project(project_dir: str):
    events_path = os.path.join(project_dir, "events.json")
    data = json.load(open(events_path, encoding="utf-8"))
    dur = float(data["dur"])
    ev = data["ev"]
    n_samples = int(round(dur * SR))
    rng = np.random.default_rng(11)

    music = np.zeros((n_samples, 2), dtype=np.float64)
    fx = np.zeros((n_samples, 2), dtype=np.float64)

    chords = [
        (50, [62, 66, 69]),
        (47, [62, 66, 71]),
        (55, [62, 67, 71]),
        (57, [61, 64, 69]),
    ]
    n_bars = int(dur // 2.0)
    for b in range(n_bars):
        t0 = b * 2.0
        if b > 0 and b % 12 == 11:
            continue
        root, tri = chords[b % len(chords)]
        add(music, synth_pizz(root, 0.7, 0.42), t0, 0.55, -0.08)
        add(music, synth_pizz(root + 7, 0.6, 0.34), t0 + 1.0, 0.45, -0.05)
        if b >= 1:
            for i, k in enumerate([0, 1, 2, 1, 0, 2, 1, 2]):
                note = tri[k] + (12 if i % 4 == 2 else 0)
                add(music, synth_marimba(note, 0.32, 0.24 + 0.04 * (i % 2 == 0)), t0 + i * 0.25, 0.36, 0.18)
        if b % 4 == 0:
            for p_idx, p_midi in enumerate(tri):
                add(music, synth_pad(p_midi, 4.2, 0.18), t0, 0.28, -0.25 + 0.25 * p_idx)

    clasp_scale = [74, 76, 78, 81, 83, 86]
    node_scale = [86, 88, 90, 93, 95, 98]
    for e in ev:
        t = float(e.get("t", 0.0))
        typ = e.get("type", "")
        pan = float(e.get("pan", 0.0)) * 0.7

        if typ == "pop":
            add(fx, lp(pop(1.0), 3500) * 0.10, t, 1.0, pan)
            add(fx, hp(click(pitch=0.7), 1200) * 0.025, t + 0.03, 1.0, pan)
        elif typ == "reach":
            add(fx, lp(whoosh(0.28), 2200) * 0.035, t, 1.0, pan)
        elif typ in ("clasp", "clasp4"):
            k = int(e.get("k", 1))
            add(fx, lp(click(pitch=0.42), 2600) * (0.12 if typ == "clasp" else 0.07), t, 1.0, pan)
            add(music, synth_kalimba(clasp_scale[(k - 1) % 6], 0.85, 0.55), t, 0.65, pan * 0.6)
        elif typ == "node":
            k = int(e.get("k", 1))
            add(music, synth_glock(node_scale[(k - 1) % 6], 0.65, 0.34), t, 0.35, pan * 0.6)
        elif typ in ("pulse", "pulse4", "pulse5"):
            d = float(e.get("d", 0.5)) + 0.15
            ns = max(480, int(d * SR))
            sweep = bp(rng.standard_normal(ns), 1500, 5000) * np.sin(np.pi * np.arange(ns) / ns) ** 2 * 0.03
            blocks = max(1, ns // 480)
            for i in range(blocks):
                add(fx, sweep[i * 480:(i + 1) * 480], t + i * 480 / SR, 1.0, -0.8 + 1.6 * i / blocks)
        elif typ in ("arrive", "val"):
            for i, p_m in enumerate([74, 78, 81]):
                add(music, synth_vibraphone(p_m, 1.5, 0.40), t + i * 0.03, 0.45, 0.35)
        elif typ in ("lift", "lift5"):
            add(fx, lp(whoosh(0.55), 3000) * 0.07, t - 0.18, 1.0, 0.0)
            for i, p_m in enumerate([62, 66, 69, 74, 78]):
                add(music, synth_harp(p_m, 1.2, 0.45), t + i * 0.035, 0.55, -0.3 + i * 0.15)
        elif typ == "line":
            ns = max(480, int(float(e.get("d", 0.7)) * SR))
            add(fx, bp(rng.standard_normal(ns), 2500, 7000) * np.sin(np.pi * np.arange(ns) / ns) * 0.012, t, 1.0, -0.3)
        elif typ == "hand":
            k = int(e.get("k", 1))
            add(music, synth_kalimba(clasp_scale[(k - 1) % 6], 0.65, 0.38), t, 0.45, pan * 0.5)
        elif typ == "drop":
            add(fx, lp(thump(1.0, 110), 900) * 0.08, t + 0.45, 1.0, pan)
            add(music, synth_marimba(69, 0.4, 0.4), t + 0.05, 0.45, pan)
            add(music, synth_marimba(66, 0.6, 0.35), t + 0.22, 0.40, pan)
        elif typ == "ring":
            d = float(e.get("d", 0.7))
            for i, p_m in enumerate([62, 66, 69, 74, 78, 81]):
                add(music, synth_harp(p_m, 0.9, 0.38), t + i * d / 6, 0.42, -0.5 + i * 0.2)
        elif typ == "ringclose":
            add(music, synth_glock(86 + 2 * int(e.get("k", 0)), 0.8, 0.35), t, 0.35, 0.2)
        elif typ == "tally":
            k = int(e.get("k", 1))
            add(music, synth_marimba([74, 76, 78, 81, 86][(k - 1) % 5], 0.5, 0.45), t, 0.48, 0.4)
        elif typ == "zip":
            for i in range(6):
                add(fx, lp(click(pitch=0.6 + 0.05 * i), 3000) * 0.03, t + i * 0.07, 1.0, -0.5 + 0.2 * i)
        elif typ == "grow":
            j = int(e.get("j", 1))
            notes = [62, 64, 66, 69, 71, 74, 76, 78, 81, 83, 86, 88, 90, 93, 95, 98, 100]
            add(music, synth_harp(notes[(j - 1) % len(notes)] - 12, 0.55, 0.34), t, 0.34, 0.45)
            add(fx, lp(click(pitch=0.5), 2600) * 0.04, t, 1.0, 0.4)
        elif typ == "close":
            add(fx, lp(click(pitch=0.38), 2200) * 0.15, t, 1.0, 0.0)
            for i, p_m in enumerate([50, 57, 62, 66, 69, 74, 78]):
                add(music, synth_harp(p_m, 2.4, 0.50), t + i * 0.03, 0.60, -0.35 + i * 0.12)
                add(music, synth_pad(p_m, max(2.5, dur - t), 0.22), t, 0.32, -0.25 + i * 0.08)

    room = lp(rng.standard_normal(n_samples), 400, 2) * 0.0025
    fx += np.stack([room, np.roll(room, 977)], 1)

    voice = np.zeros((n_samples, 2), dtype=np.float64)
    vmask = np.zeros(n_samples, dtype=np.float64)
    voice_dir = os.path.join(project_dir, "voice")
    for e in [x for x in ev if x.get("type") == "vo"]:
        wav_path = os.path.join(voice_dir, f"{e['id']}.wav")
        if not os.path.exists(wav_path):
            continue
        x, sr = sf.read(wav_path, dtype="float32")
        if x.ndim > 1:
            x = x.mean(axis=1)
        if sr != SR:
            x = soxr.resample(x, sr, SR)
        x = hp(x, 80)
        x = compress(x / (np.abs(x).max() + 1e-9) * 0.8, thr=0.25, ratio=3.0, att=0.003, rel=0.12)
        s = int(round(float(e["t"]) * SR))
        if s >= n_samples or s + len(x) <= 0:
            continue
        a0 = max(0, -s)
        s = max(0, s)
        e_ = min(n_samples, s + len(x) - a0)
        voice[s:e_, 0] += x[a0:a0 + e_ - s]
        voice[s:e_, 1] += x[a0:a0 + e_ - s]
        vmask[s:e_] = 1.0

    bus = music * 0.85 + fx
    dip = np.stack([bp(bus[:, 0], 300, 4000), bp(bus[:, 1], 300, 4000)], 1)
    k = int(0.25 * SR)
    duck = np.convolve(vmask, np.ones(k) / k, "same")
    bus = bus - dip * (0.30 + 0.30 * duck[:, None])
    bus = bus * (1.0 - 0.30 * duck[:, None])

    if vmask.any():
        rv = np.sqrt(np.mean(voice[vmask > 0] ** 2))
        rm = np.sqrt(np.mean(bus[vmask > 0] ** 2)) + 1e-9
        voice *= (rm * (10.0 ** (10.0 / 20.0))) / (rv + 1e-9)

    mix = bus + voice
    tt = np.arange(n_samples) / SR
    fade = np.clip((dur - tt) / 1.4, 0.0, 1.0) ** 1.3
    mix *= fade[:, None]
    mix = np.stack([compress(mix[:, 0], thr=0.35, ratio=2.2), compress(mix[:, 1], thr=0.35, ratio=2.2)], 1)
    mix = np.stack([limit(mix[:, 0]), limit(mix[:, 1])], 1)

    out_dir = os.path.join(project_dir, "out")
    os.makedirs(out_dir, exist_ok=True)
    out_wav = os.path.join(out_dir, "mix.wav")
    sf.write(out_wav, mix.astype(np.float32), SR)
    print(f"[mixer] wrote {out_wav} ({dur:.2f}s, peak={float(np.abs(mix).max()):.3f})")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("Usage: python stickman_sfx_mixer.py <project_dir>")
    mix_project(sys.argv[1])
