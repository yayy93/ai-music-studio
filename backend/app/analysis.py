"""Song analysis: tempo, beat grid, key, qenet, sections and energy envelopes."""

from pathlib import Path

import librosa
import numpy as np

from .traditions import NOTE_NAMES, QENET, SCALES

ANALYSIS_SR = 22050
HOP = 512
ENVELOPE_HOP_S = 0.25

_KS_MAJOR = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])
_KS_MINOR = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17])


def _corr(a: np.ndarray, b: np.ndarray) -> float:
    a = a - a.mean()
    b = b - b.mean()
    denom = np.linalg.norm(a) * np.linalg.norm(b)
    return float(a @ b / denom) if denom else 0.0


def estimate_key(chroma_profile: np.ndarray) -> dict:
    scores = []
    for tonic in range(12):
        rolled = np.roll(chroma_profile, -tonic)
        scores.append((_corr(rolled, _KS_MAJOR), NOTE_NAMES[tonic], "major"))
        scores.append((_corr(rolled, _KS_MINOR), NOTE_NAMES[tonic], "minor"))
    scores.sort(reverse=True)
    best = scores[0]
    return {
        "tonic": best[1],
        "mode": best[2],
        "label": f"{best[1]} {best[2]}",
        "confidence": round(best[0], 3),
        "alternatives": [f"{s[1]} {s[2]} ({s[0]:.2f})" for s in scores[1:4]],
    }


def estimate_qenet(chroma_profile: np.ndarray) -> list[dict]:
    """Rank Ethiopian qenet candidates by how well a weighted pitch-set template fits the chroma."""
    results = []
    for name in QENET:
        template = np.full(12, -0.3)
        for i, step in enumerate(SCALES[name]):
            template[step] = 1.5 if i == 0 else 1.0
        best = max((_corr(np.roll(chroma_profile, -t), template), t) for t in range(12))
        results.append({"qenet": name, "tonic": NOTE_NAMES[best[1]], "fit": round(best[0], 3)})
    return sorted(results, key=lambda r: -r["fit"])


def rms_envelope_db(y: np.ndarray, sr: int, hop_s: float = ENVELOPE_HOP_S) -> list[float]:
    hop = int(sr * hop_s)
    rms = librosa.feature.rms(y=y, frame_length=hop * 2, hop_length=hop, center=True)[0]
    return [round(float(v), 1) for v in librosa.amplitude_to_db(rms, ref=1.0, top_db=None).clip(-90, 6)]


def analyze_file(path: Path) -> tuple[dict, dict]:
    """Returns (analysis summary for project.json, bulky extras: onsets + mix envelope)."""
    y, sr = librosa.load(str(path), sr=ANALYSIS_SR, mono=True)
    duration = len(y) / sr

    onset_env = librosa.onset.onset_strength(y=y, sr=sr, hop_length=HOP)
    tempo, beat_frames = librosa.beat.beat_track(onset_envelope=onset_env, sr=sr, hop_length=HOP)
    bpm = float(np.atleast_1d(tempo)[0])
    beat_times = librosa.frames_to_time(beat_frames, sr=sr, hop_length=HOP)

    # Downbeat phase: which of the 4 beat positions carries the most low-frequency attack.
    low_env = librosa.onset.onset_strength(y=y, sr=sr, hop_length=HOP, n_mels=32, fmax=200)
    downbeat_offset = 0
    if len(beat_frames) >= 8:
        phase_strength = [low_env[beat_frames[p::4]].mean() for p in range(4)]
        downbeat_offset = int(np.argmax(phase_strength))

    onset_frames = librosa.onset.onset_detect(onset_envelope=onset_env, sr=sr, hop_length=HOP, backtrack=True)
    onset_times = librosa.frames_to_time(onset_frames, sr=sr, hop_length=HOP)

    y_harm = librosa.effects.harmonic(y, margin=3)
    chroma = librosa.feature.chroma_cqt(y=y_harm, sr=sr, hop_length=HOP)
    profile = chroma.mean(axis=1)
    key = estimate_key(profile)
    qenet = estimate_qenet(profile)

    sections = _segment(y, sr, chroma, beat_frames, duration)

    analysis = {
        "bpm": round(bpm, 2),
        "duration": round(duration, 3),
        "beats": [round(float(t), 3) for t in beat_times],
        "downbeat_offset": downbeat_offset,
        "key": key,
        "qenet": qenet[:3],
        "sections": sections,
    }
    extras = {
        "onsets": [round(float(t), 3) for t in onset_times],
        "envelopes": {"hop_s": ENVELOPE_HOP_S, "mix": rms_envelope_db(y, sr)},
    }
    return analysis, extras


def _segment(y: np.ndarray, sr: int, chroma: np.ndarray, beat_frames: np.ndarray, duration: float) -> list[dict]:
    if len(beat_frames) < 16:
        return [{"start": 0.0, "end": round(duration, 2), "label": "Full song", "description": ""}]
    mfcc = librosa.feature.mfcc(y=y, sr=sr, hop_length=HOP, n_mfcc=13)
    n = min(chroma.shape[1], mfcc.shape[1])
    mfcc_n = (mfcc[:, :n] - mfcc[:, :n].mean(axis=1, keepdims=True)) / (mfcc[:, :n].std(axis=1, keepdims=True) + 1e-6)
    feats = np.vstack([chroma[:, :n] * 2.0, mfcc_n])
    beats = librosa.util.fix_frames(beat_frames, x_min=0)
    synced = librosa.util.sync(feats, beats, aggregate=np.median)
    k = int(np.clip(round(duration / 18), 3, 14))
    k = min(k, synced.shape[1] - 1)
    bound_idx = librosa.segment.agglomerative(synced, k)
    bound_frames = beats[np.clip(bound_idx, 0, len(beats) - 1)]
    times = sorted(set([0.0] + [float(t) for t in librosa.frames_to_time(bound_frames, sr=sr, hop_length=HOP)]))
    times.append(duration)

    # Merge sections shorter than 8 seconds into their predecessor.
    merged = [times[0]]
    for t in times[1:-1]:
        if t - merged[-1] >= 8.0:
            merged.append(t)
    if duration - merged[-1] < 8.0 and len(merged) > 1:
        merged.pop()
    merged.append(duration)

    return [
        {"start": round(a, 2), "end": round(b, 2), "label": f"Section {i + 1}", "description": ""}
        for i, (a, b) in enumerate(zip(merged[:-1], merged[1:]))
    ]


def stem_shares(envelopes: dict, start: float, end: float, stems: list[str]) -> dict[str, float]:
    """Fraction of total stem power contributed by each stem within [start, end)."""
    hop = envelopes["hop_s"]
    a, b = int(start / hop), max(int(start / hop) + 1, int(np.ceil(end / hop)))
    power = {s: float(np.mean(10 ** (np.array(envelopes[s][a:b] or [-90]) / 10))) for s in stems if s in envelopes}
    total = sum(power.values()) or 1e-12
    return {s: p / total for s, p in power.items()}


def label_sections_from_stems(sections: list[dict], envelopes: dict, stems: list[str]) -> None:
    """Heuristic first-pass labels once stems exist. The AI producer can relabel later."""
    mix = np.array(envelopes["mix"])
    hop = envelopes["hop_s"]
    song_level = float(np.percentile(mix, 75))
    for i, sec in enumerate(sections):
        shares = stem_shares(envelopes, sec["start"], sec["end"], stems)
        seg = mix[int(sec["start"] / hop): int(sec["end"] / hop) + 1]
        level = float(np.mean(seg)) if len(seg) else -90.0
        sec["stem_shares"] = {s: round(v, 2) for s, v in shares.items()}
        sec["level_db"] = round(level, 1)
        if sec.get("labeled_by") == "ai":
            continue
        vocal, drums = shares.get("vocals", 0), shares.get("drums", 0)
        if i == 0 and level < song_level - 4:
            label = "Intro"
        elif i == len(sections) - 1 and level < song_level - 4:
            label = "Outro"
        elif vocal > 0.3:
            label = "Vocal section"
        elif drums > 0.55:
            label = "Drum break"
        elif vocal < 0.08:
            label = "Instrumental passage"
        else:
            label = "Mixed section"
        sec["label"] = label
