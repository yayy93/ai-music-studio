"""Audio file I/O. Internal audio is float32 shaped (channels, frames) at 44.1 kHz stereo."""

import subprocess
from pathlib import Path

import numpy as np
import soundfile as sf

SR = 44100


def import_to_wav(src: Path, dst: Path) -> None:
    """Decode any ffmpeg-readable file (MP3/WAV/FLAC/M4A...) to 44.1k stereo 16-bit WAV."""
    result = subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", str(src), "-ac", "2", "-ar", str(SR), "-c:a", "pcm_s16le", str(dst)],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise ValueError(f"could not decode audio: {result.stderr.strip()[:300]}")


def duration(path: Path) -> float:
    info = sf.info(str(path))
    return info.frames / info.samplerate


def to_stereo(audio: np.ndarray) -> np.ndarray:
    if audio.ndim == 1:
        audio = audio[None, :]
    if audio.shape[0] == 1:
        audio = np.repeat(audio, 2, axis=0)
    return audio[:2].astype(np.float32, copy=False)


def read(path: Path, start: float = 0.0, end: float | None = None) -> np.ndarray:
    info = sf.info(str(path))
    a = max(0, int(round(start * info.samplerate)))
    b = info.frames if end is None else min(info.frames, int(round(end * info.samplerate)))
    data, _ = sf.read(str(path), start=a, stop=max(a, b), dtype="float32", always_2d=True)
    return to_stereo(data.T)


def write(path: Path, audio: np.ndarray, subtype: str = "PCM_16") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(path), np.clip(to_stereo(audio), -1.0, 1.0).T, SR, subtype=subtype)


def encode_mp3(wav: Path, mp3: Path) -> None:
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", str(wav), "-codec:a", "libmp3lame", "-b:a", "320k", str(mp3)],
        check=True,
        capture_output=True,
    )
