"""Generated parts: step-sequenced drum patterns and simple synth parts from note lists."""

from pathlib import Path

import librosa
import numpy as np
import pedalboard as pb
from scipy.signal import lfilter

from .audio_io import SR, read
from .traditions import SCALES, midi_to_name, name_to_midi, snap_to_scale

# Step strings: X = accent, x = normal hit, o = ghost note, . = rest. Every bar spans 4 beats;
# 16 steps = sixteenth notes, 12 steps = eighth-note triplets (a 12/8 feel over 4/4).
DRUM_STYLES: dict[str, dict] = {
    "boom_bap": {"steps": 16, "swing": 0.12, "desc": "classic 90s hip-hop, 85-95 BPM",
                 "kick": "X.........x..x..", "snare": "....X.......X...", "hat": "x.x.x.x.x.x.x.xo"},
    "lofi": {"steps": 16, "swing": 0.28, "desc": "laid-back swung beat, 70-90 BPM",
             "kick": "X.....x...x.....", "snare": "....X.......X..o", "hat": "x.xox.x.x.xox.x."},
    "trap": {"steps": 16, "swing": 0.0, "desc": "half-time trap, 130-150 BPM",
             "kick": "X......x..x.....", "snare": "........X.......", "hat": "xxxxxxxxxxxxxoxo", "open_hat": "..............x."},
    "four_on_floor": {"steps": 16, "swing": 0.0, "desc": "house/disco, 118-128 BPM",
                      "kick": "X...X...X...X...", "clap": "....X.......X...", "hat": "..x...x...x...x.", "shaker": "xoxoxoxoxoxoxoxo"},
    "afrobeat": {"steps": 16, "swing": 0.06, "desc": "syncopated afrobeat pocket, 100-120 BPM",
                 "kick": "X.....x...X..x..", "snare": "....x..o....X..o", "hat": "x.xxx.xxx.xxx.xx", "rim": "..x...x..x....x."},
    "ethio_6_8": {"steps": 12, "swing": 0.0, "desc": "12/8 compound triplet groove in the spirit of the "
                  "Ethiopian chik-chika/eskista feel (an approximation), 80-110 BPM",
                  "kick": "X.....x..x..", "clap": "...X.....X..", "hat": "x.xx.xx.xx.x", "shaker": "XoxXoxXoxXox"},
    "halftime": {"steps": 16, "swing": 0.08, "desc": "sparse half-time, 70-90 BPM",
                 "kick": "X.......x.....x.", "snare": "........X.......", "hat": "x...x...x...x..."},
}

DRUM_VOICES = ["kick", "snare", "clap", "hat", "open_hat", "rim", "shaker"]
INSTRUMENTS = {
    "sub_bass": "clean sine sub with a little 2nd harmonic",
    "bass": "warm filtered saw bass",
    "pluck": "Karplus-Strong plucked string (krar/guitar-like)",
    "keys": "soft electric-piano-like tone",
    "pad": "slow detuned saw pad",
    "lead": "bright square-ish lead",
}


# ---------------------------------------------------------------- drum one-shots


def _env(n: int, decay: float) -> np.ndarray:
    return np.exp(-np.arange(n) / SR * decay).astype(np.float32)


def _noise(n: int, rng: np.random.Generator) -> np.ndarray:
    return rng.uniform(-1, 1, n).astype(np.float32)


def synth_kit(seed: int = 7) -> dict[str, np.ndarray]:
    rng = np.random.default_rng(seed)

    def hp(x, hz):
        return pb.Pedalboard([pb.HighpassFilter(cutoff_frequency_hz=hz)])(x[None], SR)[0]

    def bp(x, lo, hi):
        return pb.Pedalboard([pb.HighpassFilter(cutoff_frequency_hz=lo), pb.LowpassFilter(cutoff_frequency_hz=hi)])(x[None], SR)[0]

    t = np.arange(int(0.5 * SR)) / SR
    freq = 45 + 95 * np.exp(-t * 32)
    kick = np.sin(2 * np.pi * np.cumsum(freq) / SR) * _env(len(t), 7)
    kick[:120] += _noise(120, rng) * np.linspace(0.5, 0, 120)

    n = int(0.28 * SR)
    snare = bp(_noise(n, rng), 900, 9000) * _env(n, 16) * 0.8 + np.sin(2 * np.pi * 185 * np.arange(n) / SR) * _env(n, 30) * 0.6

    n = int(0.35 * SR)
    clap = np.zeros(n, np.float32)
    for k, off in enumerate([0, 0.011, 0.023]):
        s = int(off * SR)
        burst = int(0.012 * SR) if k < 2 else n - s
        clap[s:s + burst] += _noise(burst, rng) * _env(burst, 60 if k < 2 else 13)
    clap = bp(clap, 900, 4500) * 1.4

    n = int(0.07 * SR)
    hat = hp(_noise(n, rng), 7000) * _env(n, 70)
    n = int(0.4 * SR)
    open_hat = hp(_noise(n, rng), 6500) * _env(n, 11) * 0.7
    n = int(0.05 * SR)
    rim = (np.sin(2 * np.pi * 1700 * np.arange(n) / SR) * 0.6 + bp(_noise(n, rng), 2000, 6000) * 0.4) * _env(n, 90)
    n = int(0.09 * SR)
    shaker = hp(_noise(n, rng), 5000) * np.sin(np.linspace(0, np.pi, n)) ** 2 * 0.5

    kit = {"kick": kick, "snare": snare, "clap": clap, "hat": hat, "open_hat": open_hat, "rim": rim, "shaker": shaker}
    return {k: (v / (np.max(np.abs(v)) + 1e-9) * 0.9).astype(np.float32) for k, v in kit.items()}


def kit_from_drum_stem(drum_stem: Path) -> dict[str, np.ndarray]:
    """Harvest one-shots from the song's own separated drum stem, falling back to synth voices."""
    kit = synth_kit()
    audio = read(drum_stem).mean(axis=0)
    y = librosa.resample(audio, orig_sr=SR, target_sr=22050)
    onset_frames = librosa.onset.onset_detect(y=y, sr=22050, backtrack=True, units="samples")
    if len(onset_frames) < 6:
        return kit
    length = int(0.25 * SR)
    candidates = []
    for s in (onset_frames * 2)[:800]:
        hit = audio[s:s + length]
        if len(hit) < length or np.max(np.abs(hit)) < 0.05:
            continue
        spec = np.abs(np.fft.rfft(hit * np.hanning(length)))
        freqs = np.fft.rfftfreq(length, 1 / SR)
        total = spec.sum() + 1e-9
        candidates.append({
            "hit": hit, "peak": float(np.max(np.abs(hit))),
            "low": float(spec[freqs < 150].sum() / total),
            "centroid": float((spec * freqs).sum() / total),
            "decay": float(np.abs(hit[length // 2:]).mean() / (np.abs(hit[:length // 4]).mean() + 1e-9)),
        })
    if len(candidates) < 6:
        return kit

    def best(score):
        c = max(candidates, key=score)
        hit = c["hit"] * np.linspace(1, 0, length, dtype=np.float32) ** 1.5
        return (hit / (np.max(np.abs(hit)) + 1e-9) * 0.9).astype(np.float32)

    kit["kick"] = best(lambda c: c["low"] * 2 + c["peak"] - c["centroid"] / 4000)
    kit["snare"] = best(lambda c: c["peak"] - abs(c["centroid"] - 2500) / 2500 - c["low"] * 2)
    kit["clap"] = kit["snare"]
    kit["hat"] = best(lambda c: c["centroid"] / 6000 - c["low"] * 3 - c["decay"])
    kit["shaker"] = kit["hat"] * 0.6
    return kit


def render_drums(bpm: float, bars: int, pattern: dict[str, str], steps: int, swing: float,
                 kit: dict[str, np.ndarray], humanize: float = 0.05, seed: int = 1) -> np.ndarray:
    rng = np.random.default_rng(seed)
    bar_s = 4 * 60.0 / bpm
    step_s = bar_s / steps
    total = int(round(bars * bar_s * SR))
    out = np.zeros(total + SR, np.float32)
    levels = {"X": 1.0, "x": 0.78, "o": 0.42}
    mix_gain = {"kick": 1.0, "snare": 0.85, "clap": 0.8, "hat": 0.45, "open_hat": 0.45, "rim": 0.5, "shaker": 0.35}
    for voice, line in pattern.items():
        if voice not in kit or not line:
            continue
        line = line.replace(" ", "").replace("|", "")
        for bar in range(bars):
            for i, ch in enumerate(line):
                if ch not in levels:
                    continue
                step_index = i % max(1, len(line))
                # Sixteenth swing: delay every off-beat sixteenth.
                offset = swing * step_s if steps == 16 and step_index % 2 == 1 else 0.0
                bar_pos = (i / len(line)) * bar_s if len(line) != steps else i * step_s
                start = int(round((bar * bar_s + bar_pos + offset) * SR))
                vel = levels[ch] * mix_gain.get(voice, 0.7) * (1 + rng.uniform(-humanize, humanize))
                hit = kit[voice]
                end = min(len(out), start + len(hit))
                out[start:end] += hit[: end - start] * vel
    out = out[:total]
    peak = float(np.max(np.abs(out))) or 1.0
    return np.repeat((out / peak * 0.89)[None], 2, axis=0)


# ---------------------------------------------------------------- synth parts


def _voice(instrument: str, freq: float, n: int, velocity: float, rng: np.random.Generator) -> np.ndarray:
    t = np.arange(n) / SR
    if instrument == "sub_bass":
        tone = np.sin(2 * np.pi * freq * t) + 0.15 * np.sin(4 * np.pi * freq * t)
        env = np.minimum(1, t / 0.005) * np.minimum(1, (n / SR - t) / 0.03)
    elif instrument == "bass":
        saw = 2 * ((freq * t) % 1) - 1
        tone = pb.Pedalboard([pb.LadderFilter(mode=pb.LadderFilter.Mode.LPF24, cutoff_hz=min(900, freq * 6), resonance=0.2)])(
            saw.astype(np.float32)[None], SR)[0] * 1.6
        env = np.minimum(1, t / 0.004) * np.exp(-t * 1.5) * np.minimum(1, (n / SR - t) / 0.02)
    elif instrument == "pluck":
        period = max(2, int(round(SR / freq)))
        burst = np.zeros(n, np.float32)
        burst[:period] = rng.uniform(-1, 1, min(period, n))
        a = np.zeros(period + 2)
        a[0], a[period], a[period + 1] = 1.0, -0.498, -0.498
        tone = lfilter([1.0], a, burst)
        env = np.minimum(1, (n / SR - t) / 0.02)
    elif instrument == "keys":
        tone = np.sin(2 * np.pi * freq * t) + 0.35 * np.sin(4 * np.pi * freq * t) * np.exp(-t * 6) + 0.1 * np.sin(6 * np.pi * freq * t)
        env = np.minimum(1, t / 0.003) * np.exp(-t * 2.2) * np.minimum(1, (n / SR - t) / 0.05)
    elif instrument == "pad":
        tone = sum(2 * ((freq * d * t + ph) % 1) - 1 for d, ph in [(1, 0), (1.006, 0.3), (0.994, 0.6)]) / 3
        tone = pb.Pedalboard([pb.LadderFilter(mode=pb.LadderFilter.Mode.LPF12, cutoff_hz=1800, resonance=0.1)])(
            tone.astype(np.float32)[None], SR)[0]
        env = np.minimum(1, t / 0.35) * np.minimum(1, (n / SR - t) / 0.4)
    elif instrument == "lead":
        tone = np.tanh(3 * np.sin(2 * np.pi * freq * t)) * 0.7
        env = np.minimum(1, t / 0.01) * np.minimum(1, (n / SR - t) / 0.05)
    else:
        raise ValueError(f"unknown instrument {instrument!r}; choose from {', '.join(INSTRUMENTS)}")
    return (tone * env * velocity).astype(np.float32)


def render_synth_part(instrument: str, bpm: float, bars: int, notes: list[dict],
                      tonic: str | None = None, scale: str | None = None) -> tuple[np.ndarray, list[dict]]:
    rng = np.random.default_rng(3)
    beat_s = 60.0 / bpm
    total = int(round(bars * 4 * beat_s * SR))
    tail = SR if instrument in ("pad", "pluck", "keys") else int(0.1 * SR)
    out = np.zeros(total + tail, np.float32)
    used = []
    for note in notes:
        pitch = note.get("pitch")
        midi = name_to_midi(pitch) if isinstance(pitch, str) else int(pitch)
        if tonic and scale:
            if scale not in SCALES:
                raise ValueError(f"unknown scale {scale!r}")
            midi = snap_to_scale(midi, tonic, scale)
        start_beat = float(note.get("start_beat", 0))
        length = max(0.05, float(note.get("length_beats", 1)))
        if start_beat >= bars * 4:
            continue
        s = int(start_beat * beat_s * SR)
        n = int(length * beat_s * SR) + (int(0.3 * SR) if instrument == "pluck" else 0)
        voice = _voice(instrument, 440.0 * 2 ** ((midi - 69) / 12), n, float(note.get("velocity", 0.8)), rng)
        e = min(len(out), s + len(voice))
        out[s:e] += voice[: e - s]
        used.append({"pitch": midi_to_name(midi), "start_beat": start_beat, "length_beats": length})
    out = out[:total]
    peak = float(np.max(np.abs(out))) or 1.0
    return np.repeat((out / peak * 0.8)[None], 2, axis=0), used
