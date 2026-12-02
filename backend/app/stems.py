"""Stem separation with Meta's Demucs (htdemucs_6s: six sources)."""

from pathlib import Path
from typing import Callable

import numpy as np
import soundfile as sf

MODEL = "htdemucs_6s"

# Demucs source name -> label shown in the studio. Demucs has no dedicated strings or
# traditional-instrument source: bowed strings, horns, washint and masinko mostly land in
# "other", and plucked instruments such as krar are split between "guitar" and "other".
STEMS: list[tuple[str, str]] = [
    ("vocals", "Vocals"),
    ("drums", "Drums & Percussion"),
    ("bass", "Bass"),
    ("guitar", "Guitar / Plucked"),
    ("piano", "Keys / Piano"),
    ("other", "Strings, Horns & Traditional"),
]


def separate(source_wav: Path, out_dir: Path, on_progress: Callable[[float], None]) -> list[dict]:
    import torch
    from demucs.api import Separator

    data, sr = sf.read(str(source_wav), dtype="float32", always_2d=True)
    wav = torch.from_numpy(np.ascontiguousarray(data.T))

    def callback(info: dict) -> None:
        if info.get("state") != "end" or not info.get("audio_length"):
            return
        models = info.get("models", 1) or 1
        frac = (info.get("model_idx_in_bag", 0) + info.get("segment_offset", 0) / info["audio_length"]) / models
        on_progress(min(0.99, frac))

    devices = ["mps", "cpu"] if torch.backends.mps.is_available() else ["cpu"]
    last_error: Exception | None = None
    for device in devices:
        try:
            separator = Separator(model=MODEL, device=device, shifts=1, overlap=0.25, callback=callback)
            _, separated = separator.separate_tensor(wav, sr)
            break
        except Exception as e:  # MPS lacks a few ops on some torch builds; retry on CPU
            last_error = e
    else:
        raise RuntimeError(f"stem separation failed: {last_error}")

    out_dir.mkdir(parents=True, exist_ok=True)
    labels = dict(STEMS)
    items = []
    for name, tensor in separated.items():
        audio = tensor.cpu().numpy()
        sf.write(str(out_dir / f"{name}.wav"), np.clip(audio, -1, 1).T, separator.samplerate, subtype="PCM_16")
        items.append({"name": name, "label": labels.get(name, name.title()), "file": f"stems/{name}.wav"})
    order = [s for s, _ in STEMS]
    items.sort(key=lambda i: order.index(i["name"]) if i["name"] in order else 99)
    on_progress(1.0)
    return items
