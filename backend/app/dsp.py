"""Non-destructive sample operations.

A sample is (source region + ordered list of operations). Rendering replays the chain on the
original audio, so the source is never modified and any step can be removed later.
"""

from typing import Any, Callable

import librosa
import numpy as np
import pedalboard as pb

from .audio_io import SR

# name -> (description, {param: (type, default, description)}, fn)
OPS: dict[str, tuple[str, dict[str, tuple[type, Any, str]], Callable]] = {}

REQUIRED = object()


def op(name: str, description: str, **params: tuple[type, Any, str]):
    def register(fn):
        OPS[name] = (description, params, fn)
        return fn

    return register


class OpError(ValueError):
    pass


def validate(operations: list[dict]) -> list[dict]:
    """Normalise [{"op": name, ...params}] and reject unknown ops or bad params."""
    clean = []
    for i, raw in enumerate(operations):
        raw = dict(raw)
        name = raw.pop("op", None)
        if isinstance(raw.get("params"), dict):
            raw = {**raw.pop("params"), **raw}
        if name not in OPS:
            raise OpError(f"operation {i}: unknown op {name!r}. Valid: {', '.join(OPS)}")
        _, spec, _ = OPS[name]
        unknown = set(raw) - set(spec)
        if unknown:
            raise OpError(f"operation {i} ({name}): unknown params {sorted(unknown)}. Valid: {sorted(spec)}")
        params = {}
        for p, (typ, default, _) in spec.items():
            if p in raw and raw[p] is not None:
                try:
                    params[p] = typ(raw[p])
                except (TypeError, ValueError):
                    raise OpError(f"operation {i} ({name}): param {p} must be {typ.__name__}")
            elif default is REQUIRED:
                raise OpError(f"operation {i} ({name}): missing required param {p}")
            elif default is not None:
                params[p] = default
        clean.append({"op": name, **params})
    return clean


def apply_chain(audio: np.ndarray, operations: list[dict]) -> np.ndarray:
    for step in operations:
        params = {k: v for k, v in step.items() if k != "op"}
        audio = OPS[step["op"]][2](audio, **params)
        audio = np.nan_to_num(audio.astype(np.float32, copy=False))
        if audio.shape[1] == 0:
            raise OpError(f"{step['op']} produced empty audio")
    return audio


def describe_ops_for_prompt() -> str:
    lines = []
    for name, (desc, spec, _) in OPS.items():
        params = ", ".join(
            f"{p}: {t.__name__}{'' if d is REQUIRED else f' = {d}'} ({pd})" for p, (t, d, pd) in spec.items()
        )
        lines.append(f"- `{name}`: {desc}" + (f" Params: {params}" if params else ""))
    return "\n".join(lines)


def _board(audio: np.ndarray, *plugins) -> np.ndarray:
    return pb.Pedalboard(list(plugins))(audio, SR)


def _stretch(audio: np.ndarray, speed: float, semitones: float = 0.0) -> np.ndarray:
    return pb.time_stretch(
        np.ascontiguousarray(audio), SR, stretch_factor=float(speed), pitch_shift_in_semitones=float(semitones)
    )


def _xfade_join(a: np.ndarray, b: np.ndarray, fade: int) -> np.ndarray:
    fade = min(fade, a.shape[1], b.shape[1])
    if fade <= 0:
        return np.concatenate([a, b], axis=1)
    ramp = np.linspace(0, 1, fade, dtype=np.float32)
    mid = a[:, -fade:] * (1 - ramp) + b[:, :fade] * ramp
    return np.concatenate([a[:, :-fade], mid, b[:, fade:]], axis=1)


def bars_to_seconds(bars: float, bpm: float, beats_per_bar: int = 4) -> float:
    return bars * beats_per_bar * 60.0 / bpm


# ---------------------------------------------------------------- time & pitch


@op("trim", "Keep only [start, end] seconds of the current audio.",
    start=(float, 0.0, "seconds"), end=(float, None, "seconds; omit for the end"))
def _trim(audio, start, end=None):
    a = int(max(0.0, start) * SR)
    b = audio.shape[1] if end is None else int(end * SR)
    if b <= a:
        raise OpError("trim: end must be after start")
    return audio[:, a:b]


@op("pitch_shift", "Change pitch while keeping tempo/length (Rubber Band, formant-preserving).",
    semitones=(float, REQUIRED, "-24..24; negative = down"))
def _pitch_shift(audio, semitones):
    return _stretch(audio, 1.0, float(np.clip(semitones, -24, 24)))


@op("varispeed", "Tape/turntable-style speed change: pitch and tempo move together, like classic "
    "hip-hop sampling (slowing a record down makes it lower and slower).",
    semitones=(float, REQUIRED, "-24..24; negative = slower and lower"))
def _varispeed(audio, semitones):
    rate = 2 ** (float(np.clip(semitones, -24, 24)) / 12)
    return librosa.resample(audio, orig_sr=SR, target_sr=int(round(SR / rate)), res_type="soxr_hq")


@op("time_stretch", "Change tempo without changing pitch. Give either speed, or source_bpm and target_bpm.",
    speed=(float, None, ">1 faster/shorter, <1 slower/longer"),
    source_bpm=(float, None, "tempo the audio is currently at"),
    target_bpm=(float, None, "tempo to stretch to"))
def _time_stretch(audio, speed=None, source_bpm=None, target_bpm=None):
    if speed is None:
        if not (source_bpm and target_bpm):
            raise OpError("time_stretch: give speed, or both source_bpm and target_bpm")
        speed = target_bpm / source_bpm
    return _stretch(audio, float(np.clip(speed, 0.25, 4.0)))


@op("fit_to_bars", "Time-stretch (pitch preserved) so the audio lasts exactly N bars at a tempo.",
    bars=(float, REQUIRED, "number of bars, e.g. 1, 2, 4"),
    bpm=(float, REQUIRED, "target tempo"),
    beats_per_bar=(int, 4, "beats per bar"))
def _fit_to_bars(audio, bars, bpm, beats_per_bar=4):
    target = bars_to_seconds(bars, bpm, beats_per_bar)
    speed = (audio.shape[1] / SR) / target
    out = _stretch(audio, float(np.clip(speed, 0.25, 4.0)))
    n = int(round(target * SR))
    return out[:, :n] if out.shape[1] >= n else np.pad(out, ((0, 0), (0, n - out.shape[1])))


@op("loop", "Repeat the audio. Give times, or bars+bpm to fill an exact length (truncating the last repeat).",
    times=(int, None, "number of total repetitions"),
    bars=(float, None, "total length in bars"),
    bpm=(float, None, "tempo used with bars"),
    crossfade_ms=(float, 8.0, "tiny crossfade at each seam to avoid clicks"))
def _loop(audio, times=None, bars=None, bpm=None, crossfade_ms=8.0):
    fade = int(crossfade_ms / 1000 * SR)
    if bars is not None:
        if not bpm:
            raise OpError("loop: bars requires bpm")
        n = int(round(bars_to_seconds(bars, bpm) * SR))
        times = int(np.ceil(n / audio.shape[1])) + 1
    elif times is None:
        times = 2
    times = int(np.clip(times, 1, 256))
    out = audio
    for _ in range(times - 1):
        out = _xfade_join(out, audio, fade)
    if bars is not None:
        out = out[:, :n] if out.shape[1] >= n else np.pad(out, ((0, 0), (0, n - out.shape[1])))
    return out


@op("reverse", "Play the audio backwards.")
def _reverse(audio):
    return audio[:, ::-1].copy()


@op("chop_beats", "Keep one slice of an evenly divided sample, e.g. slice 3 of 8.",
    slices=(int, REQUIRED, "number of equal slices"), index=(int, REQUIRED, "1-based slice to keep"))
def _chop_beats(audio, slices, index):
    slices = max(1, slices)
    size = audio.shape[1] // slices
    i = int(np.clip(index, 1, slices)) - 1
    return audio[:, i * size:(i + 1) * size]


# ---------------------------------------------------------------- level & envelope


@op("fade", "Fade in and/or out.", fade_in=(float, 0.0, "seconds"), fade_out=(float, 0.0, "seconds"))
def _fade(audio, fade_in=0.0, fade_out=0.0):
    out = audio.copy()
    n = out.shape[1]
    fi, fo = min(n, int(fade_in * SR)), min(n, int(fade_out * SR))
    if fi:
        out[:, :fi] *= np.linspace(0, 1, fi, dtype=np.float32) ** 2
    if fo:
        out[:, n - fo:] *= np.linspace(1, 0, fo, dtype=np.float32) ** 2
    return out


@op("normalize", "Scale so the loudest peak hits peak_db.", peak_db=(float, -1.0, "dBFS"))
def _normalize(audio, peak_db=-1.0):
    peak = float(np.max(np.abs(audio))) or 1.0
    return audio * (10 ** (peak_db / 20) / peak)


@op("gain", "Change volume.", db=(float, REQUIRED, "decibels, negative = quieter"))
def _gain(audio, db):
    return audio * (10 ** (np.clip(db, -60, 24) / 20))


# ---------------------------------------------------------------- tone


@op("filter", "Resonant 24 dB/oct ladder filter.",
    type=(str, "lowpass", "lowpass | highpass | bandpass"),
    cutoff_hz=(float, REQUIRED, "20..20000"),
    resonance=(float, 0.1, "0..1"))
def _filter(audio, type="lowpass", cutoff_hz=1000.0, resonance=0.1):
    modes = {"lowpass": pb.LadderFilter.Mode.LPF24, "highpass": pb.LadderFilter.Mode.HPF24,
             "bandpass": pb.LadderFilter.Mode.BPF24}
    if type not in modes:
        raise OpError("filter: type must be lowpass, highpass or bandpass")
    return _board(audio, pb.LadderFilter(mode=modes[type], cutoff_hz=float(np.clip(cutoff_hz, 20, 20000)),
                                         resonance=float(np.clip(resonance, 0, 0.95))))


@op("eq", "Three-band EQ: low shelf, mid peak, high shelf.",
    low_db=(float, 0.0, "low shelf gain"), low_hz=(float, 200.0, "low shelf frequency"),
    mid_db=(float, 0.0, "mid peak gain"), mid_hz=(float, 1000.0, "mid frequency"), mid_q=(float, 1.0, "mid Q"),
    high_db=(float, 0.0, "high shelf gain"), high_hz=(float, 5000.0, "high shelf frequency"))
def _eq(audio, low_db=0.0, low_hz=200.0, mid_db=0.0, mid_hz=1000.0, mid_q=1.0, high_db=0.0, high_hz=5000.0):
    return _board(audio,
                  pb.LowShelfFilter(cutoff_frequency_hz=low_hz, gain_db=low_db),
                  pb.PeakFilter(cutoff_frequency_hz=mid_hz, gain_db=mid_db, q=mid_q),
                  pb.HighShelfFilter(cutoff_frequency_hz=high_hz, gain_db=high_db))


@op("tone", "Macro: make audio darker (negative) or brighter (positive).",
    amount=(float, REQUIRED, "-1 (very dark) .. 1 (very bright)"))
def _tone(audio, amount):
    amount = float(np.clip(amount, -1, 1))
    if amount < 0:
        cutoff = 16000 * (1 + amount) + 1500 * -amount  # -1 -> 1.5 kHz
        return _board(audio, pb.HighShelfFilter(cutoff_frequency_hz=3000, gain_db=9 * amount),
                      pb.LowShelfFilter(cutoff_frequency_hz=180, gain_db=-3 * amount),
                      pb.LadderFilter(mode=pb.LadderFilter.Mode.LPF12, cutoff_hz=cutoff, resonance=0.05))
    return _board(audio, pb.HighShelfFilter(cutoff_frequency_hz=4000, gain_db=8 * amount),
                  pb.LowShelfFilter(cutoff_frequency_hz=150, gain_db=-4 * amount))


# ---------------------------------------------------------------- effects


@op("reverb", "Algorithmic reverb.",
    room_size=(float, 0.5, "0..1"), wet=(float, 0.25, "0..1"), damping=(float, 0.5, "0..1"),
    tail_s=(float, 0.0, "seconds of silence appended so the tail can ring out"))
def _reverb(audio, room_size=0.5, wet=0.25, damping=0.5, tail_s=0.0):
    if tail_s > 0:
        audio = np.pad(audio, ((0, 0), (0, int(tail_s * SR))))
    return _board(audio, pb.Reverb(room_size=float(np.clip(room_size, 0, 1)), wet_level=float(np.clip(wet, 0, 1)),
                                   dry_level=float(1 - 0.5 * np.clip(wet, 0, 1)), damping=float(np.clip(damping, 0, 1))))


@op("delay", "Echo. Give time_s, or beats+bpm for a tempo-synced delay.",
    time_s=(float, None, "delay seconds"), beats=(float, None, "delay in beats, e.g. 0.75 = dotted eighth"),
    bpm=(float, None, "tempo for beats"), feedback=(float, 0.35, "0..0.95"), mix=(float, 0.3, "0..1"))
def _delay(audio, time_s=None, beats=None, bpm=None, feedback=0.35, mix=0.3):
    if time_s is None:
        if beats is None or not bpm:
            raise OpError("delay: give time_s, or beats and bpm")
        time_s = beats * 60 / bpm
    return _board(audio, pb.Delay(delay_seconds=float(np.clip(time_s, 0.001, 4)),
                                  feedback=float(np.clip(feedback, 0, 0.95)), mix=float(np.clip(mix, 0, 1))))


@op("compress", "Dynamic range compression.",
    threshold_db=(float, -18.0, "dBFS"), ratio=(float, 4.0, ">=1"),
    attack_ms=(float, 5.0, "ms"), release_ms=(float, 120.0, "ms"), makeup_db=(float, 0.0, "dB"))
def _compress(audio, threshold_db=-18.0, ratio=4.0, attack_ms=5.0, release_ms=120.0, makeup_db=0.0):
    return _board(audio, pb.Compressor(threshold_db=threshold_db, ratio=max(1.0, ratio),
                                       attack_ms=attack_ms, release_ms=release_ms), pb.Gain(gain_db=makeup_db))


@op("saturate", "Warm drive / tape-style distortion.", drive_db=(float, 6.0, "0..40"), mix=(float, 1.0, "0..1"))
def _saturate(audio, drive_db=6.0, mix=1.0):
    wet = _board(audio, pb.Distortion(drive_db=float(np.clip(drive_db, 0, 40))))
    wet *= (float(np.max(np.abs(audio))) or 1) / (float(np.max(np.abs(wet))) or 1)
    return audio * (1 - mix) + wet * mix


@op("bitcrush", "Reduce bit depth for lo-fi grit.", bit_depth=(float, 10.0, "4..16"))
def _bitcrush(audio, bit_depth=10.0):
    return _board(audio, pb.Bitcrush(bit_depth=float(np.clip(bit_depth, 2, 16))))


@op("chorus", "Chorus / ensemble widening.",
    rate_hz=(float, 0.8, "LFO rate"), depth=(float, 0.25, "0..1"), mix=(float, 0.4, "0..1"))
def _chorus(audio, rate_hz=0.8, depth=0.25, mix=0.4):
    return _board(audio, pb.Chorus(rate_hz=rate_hz, depth=float(np.clip(depth, 0, 1)), mix=float(np.clip(mix, 0, 1))))


@op("mono", "Collapse to mono (centred).")
def _mono(audio):
    m = audio.mean(axis=0, keepdims=True)
    return np.repeat(m, 2, axis=0)
