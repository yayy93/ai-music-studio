"""Studio service layer. Both the REST API and the AI producer call these functions."""

import hashlib
import json
import re
import shutil
import threading
import time
from pathlib import Path

import librosa
import numpy as np
import pedalboard as pb

from . import analysis, dsp, generators, store
from . import stems as stems_mod
from .audio_io import SR, duration, encode_mp3, import_to_wav, read, write

COLORS = ["#f5a524", "#17c3b2", "#ef476f", "#7b61ff", "#06d6a0", "#ff8c42", "#4cc9f0", "#e76f51", "#c77dff", "#90be6d"]
DEFAULT_TRACKS = ["Drums", "Sample", "Bass", "Vocal", "FX"]


class StudioError(ValueError):
    """A user-facing error: bad input or an operation that cannot run in the current state."""


# ---------------------------------------------------------------- helpers


def _pdir(pid: str) -> Path:
    return store.project_dir(pid)


def fmt_time(t: float) -> str:
    return f"{int(t // 60)}:{t % 60:04.1f}"


def find_sample(project: dict, sid: str) -> dict:
    for s in project["samples"]:
        if s["id"] == sid:
            return s
    raise StudioError(f"sample {sid} not found")


def _find_sample_by_ref(project: dict, ref: str) -> dict:
    """Accept a sample id or an exact (case-insensitive) name; the newest sample wins on name clashes."""
    for s in reversed(project["samples"]):
        if s["id"] == ref or s["name"].lower() == str(ref).lower():
            return s
    raise StudioError(f"sample {ref!r} not found")


def _next_color(project: dict) -> str:
    return COLORS[len(project["samples"]) % len(COLORS)]


def _extras(pid: str) -> dict:
    return store.read_json(pid, "analysis_extras.json", {"onsets": [], "envelopes": None})


def require_analysis(project: dict) -> dict:
    if not project.get("analysis"):
        state = project["analysis_status"]["state"]
        raise StudioError("song analysis is still running, try again in a few seconds" if state == "running"
                          else f"song analysis unavailable ({project['analysis_status'].get('error')})")
    return project["analysis"]


def wait_for_analysis(pid: str, timeout: float = 120) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        p = store.load(pid)
        if p["analysis_status"]["state"] != "running":
            return p
        time.sleep(0.5)
    return store.load(pid)


def stem_names(project: dict) -> list[str]:
    return [i["name"] for i in project["stems"]["items"]] if project["stems"]["state"] == "done" else []


def source_path(pid: str, project: dict, stem: str) -> Path:
    if stem in (None, "", "mix", "original"):
        return _pdir(pid) / "source.wav"
    if project["stems"]["state"] != "done":
        raise StudioError(f"stem {stem!r} needs stem separation first (current state: {project['stems']['state']})")
    if stem not in stem_names(project):
        raise StudioError(f"unknown stem {stem!r}; available: mix, {', '.join(stem_names(project))}")
    return _pdir(pid) / "stems" / f"{stem}.wav"


# ---------------------------------------------------------------- projects & analysis


def default_timeline(bpm: float | None = None) -> dict:
    return {
        "bpm": round(bpm or 90.0, 2),
        "beats_per_bar": 4,
        "tracks": [_new_track(name, i) for i, name in enumerate(DEFAULT_TRACKS)],
    }


def _new_track(name: str, index: int) -> dict:
    return {"id": store.new_id("trk"), "name": name, "color": COLORS[(index * 3) % len(COLORS)],
            "gain_db": 0.0, "pan": 0.0, "mute": False, "solo": False, "clips": []}


def create_project(upload: Path, filename: str) -> dict:
    pid = store.new_id("proj")
    d = _pdir(pid)
    d.mkdir(parents=True)
    try:
        import_to_wav(upload, d / "source.wav")
    except Exception:
        shutil.rmtree(d, ignore_errors=True)
        raise
    project = {
        "id": pid,
        "name": Path(filename).stem[:80] or "Untitled",
        "created_at": time.time(),
        "source": {"file": "source.wav", "filename": filename, "duration": round(duration(d / "source.wav"), 3)},
        "analysis": None,
        "analysis_status": {"state": "running", "error": None},
        "stems": {"state": "none", "progress": 0.0, "items": [], "error": None, "model": stems_mod.MODEL, "version": 0},
        "samples": [],
        "timeline": default_timeline(),
        "exports": [],
    }
    store.save(project)
    threading.Thread(target=_run_analysis, args=(pid,), daemon=True).start()
    return project


def _run_analysis(pid: str) -> None:
    try:
        summary, extras = analysis.analyze_file(_pdir(pid) / "source.wav")
        with store.edit(pid) as p:
            existing = _extras(pid).get("envelopes") or {}
            extras["envelopes"] = {**existing, **extras["envelopes"]}
            store.write_json(pid, "analysis_extras.json", extras)
            p["analysis"] = summary
            p["analysis_status"] = {"state": "done", "error": None}
            if stem_names(p):
                analysis.label_sections_from_stems(summary["sections"], extras["envelopes"], stem_names(p))
            if not any(t["clips"] for t in p["timeline"]["tracks"]):
                p["timeline"]["bpm"] = round(summary["bpm"], 2)
    except Exception as e:
        with store.edit(pid) as p:
            p["analysis_status"] = {"state": "error", "error": str(e)[:300]}


_stem_jobs: dict[str, threading.Thread] = {}
_stem_jobs_guard = threading.Lock()


def start_stems(pid: str, wait: bool = False, on_progress=None) -> dict:
    with _stem_jobs_guard:
        job = _stem_jobs.get(pid)
        if job is None or not job.is_alive():
            p = store.load(pid)
            if p["stems"]["state"] == "done":
                return p["stems"]
            with store.edit(pid) as p:
                p["stems"].update(state="running", progress=0.0, error=None)
            job = threading.Thread(target=_run_stems, args=(pid, on_progress), daemon=True)
            _stem_jobs[pid] = job
            job.start()
    if wait:
        while job.is_alive():
            job.join(timeout=1.0)
            if on_progress:
                on_progress(store.load(pid)["stems"]["progress"])
    return store.load(pid)["stems"]


def _run_stems(pid: str, on_progress=None) -> None:
    last = [0.0]

    def progress(frac: float) -> None:
        if frac - last[0] >= 0.02 or frac >= 1.0:
            last[0] = frac
            with store.edit(pid) as p:
                p["stems"]["progress"] = round(frac, 3)

    try:
        items = stems_mod.separate(_pdir(pid) / "source.wav", _pdir(pid) / "stems", progress)
        stem_env = {"hop_s": analysis.ENVELOPE_HOP_S}
        for item in [{"name": "mix", "file": "source.wav"}] + items:
            y, sr = librosa.load(str(_pdir(pid) / item["file"]), sr=analysis.ANALYSIS_SR, mono=True)
            stem_env[item["name"]] = analysis.rms_envelope_db(y, sr)
        with store.edit(pid) as p:
            extras = _extras(pid)
            extras["envelopes"] = {**(extras.get("envelopes") or {}), **stem_env}
            store.write_json(pid, "analysis_extras.json", extras)
            p["stems"].update(state="done", progress=1.0, items=items, error=None,
                              version=p["stems"].get("version", 0) + 1)
            if p.get("analysis"):
                analysis.label_sections_from_stems(p["analysis"]["sections"], extras["envelopes"],
                                                   [i["name"] for i in items])
    except Exception as e:
        with store.edit(pid) as p:
            p["stems"].update(state="error", error=str(e)[:300])


# ---------------------------------------------------------------- samples


def _render_key(project: dict, sample: dict) -> str:
    payload = {"source": sample["source"], "ops": sample["ops"],
               "stems": project["stems"].get("version", 0) if sample["source"].get("stem") not in (None, "mix") else 0}
    return hashlib.sha1(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:16]


def _render_audio(pid: str, project: dict, sample: dict) -> np.ndarray:
    src = sample["source"]
    if src["type"] == "region":
        audio = read(source_path(pid, project, src.get("stem")), src["start"], src["end"])
    elif src["type"] == "generated":
        audio = read(_pdir(pid) / src["file"])
    else:
        raise StudioError(f"unknown sample source type {src['type']}")
    try:
        return dsp.apply_chain(audio, sample["ops"])
    except dsp.OpError as e:
        raise StudioError(str(e))


_render_locks: dict[str, threading.Lock] = {}


def render_sample(pid: str, sid: str) -> tuple[Path, float]:
    """Render (or fetch from cache) the sample's audio. Returns (wav path, duration seconds)."""
    project = store.load(pid)
    sample = find_sample(project, sid)
    key = _render_key(project, sample)
    path = _pdir(pid) / "cache" / f"{sid}_{key}.wav"
    lock = _render_locks.setdefault(f"{pid}:{sid}:{key}", threading.Lock())
    with lock:
        if not path.exists():
            audio = _render_audio(pid, project, sample)
            _write_cache(pid, sid, key, audio)
    dur = duration(path)
    if sample.get("render", {}).get("key") != key:
        with store.edit(pid) as p:
            try:
                s = find_sample(p, sid)
            except StudioError:
                return path, dur
            if _render_key(p, s) == key:
                s["render"] = {"key": key, "duration": round(dur, 4)}
    return path, dur


def _write_cache(pid: str, sid: str, key: str, audio: np.ndarray) -> Path:
    cache = _pdir(pid) / "cache"
    cache.mkdir(exist_ok=True)
    for old in cache.glob(f"{sid}_*.wav"):
        if not old.name.endswith(f"{key}.wav"):
            old.unlink(missing_ok=True)
    path = cache / f"{sid}_{key}.wav"
    tmp = cache / f"{sid}_{key}.tmp.wav"
    write(tmp, audio, subtype="FLOAT")
    tmp.replace(path)
    return path


def _add_sample(pid: str, sample: dict, audio: np.ndarray | None = None) -> dict:
    """Validate by rendering, then persist. Nothing is saved if rendering fails."""
    project = store.load(pid)
    if audio is None:
        audio = _render_audio(pid, project, sample)
    key = _render_key(project, sample)
    _write_cache(pid, sample["id"], key, audio)
    sample["render"] = {"key": key, "duration": round(audio.shape[1] / SR, 4)}
    with store.edit(pid) as p:
        sample.setdefault("color", _next_color(p))
        p["samples"].append(sample)
    return sample


def _snap_to_onset(t: float, onsets: list[float], window: float = 0.06) -> float:
    if not onsets:
        return t
    arr = np.asarray(onsets)
    i = int(np.argmin(np.abs(arr - t)))
    return float(arr[i]) if abs(arr[i] - t) <= window else t


def create_region_sample(pid: str, start: float, end: float, stem: str = "mix", name: str | None = None,
                         created_by: str = "user", snap: bool = True, ops: list[dict] | None = None,
                         notes: str = "", parent_id: str | None = None, tags: list[str] | None = None) -> dict:
    project = store.load(pid)
    total = project["source"]["duration"]
    start, end = max(0.0, float(start)), min(total, float(end))
    if snap:
        start = _snap_to_onset(start, _extras(pid).get("onsets", []))
    if end - start < 0.03:
        raise StudioError("selection is too short (minimum 30 ms)")
    source_path(pid, project, stem)  # validates stem availability
    stem = "mix" if stem in (None, "", "original") else stem
    sample = {
        "id": store.new_id("smp"),
        "name": (name or f"{stem.title()} {fmt_time(start)}")[:60],
        "source": {"type": "region", "stem": stem, "start": round(start, 4), "end": round(end, 4)},
        "ops": dsp.validate(ops or []),
        "parent_id": parent_id,
        "created_by": created_by,
        "created_at": time.time(),
        "notes": notes,
        "tags": tags or [],
    }
    return _add_sample(pid, sample)


def _ops_summary(ops: list[dict]) -> str:
    parts = []
    for o in ops:
        n = o["op"]
        if n in ("pitch_shift", "varispeed"):
            parts.append(f"{'+' if o['semitones'] > 0 else ''}{o['semitones']:g}st")
        elif n == "fit_to_bars":
            parts.append(f"{o['bars']:g}bar@{o['bpm']:g}")
        elif n == "time_stretch" and o.get("target_bpm"):
            parts.append(f"{o['target_bpm']:g}bpm")
        elif n == "tone":
            parts.append("dark" if o["amount"] < 0 else "bright")
        else:
            parts.append(n.replace("_", " "))
    return " ".join(parts)[:40]


def process_sample(pid: str, sid: str, operations: list[dict], mode: str = "variant",
                   name: str | None = None, created_by: str = "user") -> dict:
    ops = dsp.validate(operations)
    if not ops:
        raise StudioError("no operations given")
    project = store.load(pid)
    base = find_sample(project, sid)
    if mode == "variant":
        variant = {
            "id": store.new_id("smp"),
            "name": (name or f"{base['name']} › {_ops_summary(ops)}")[:60],
            "source": dict(base["source"]),
            "ops": base["ops"] + ops,
            "parent_id": base["id"],
            "created_by": created_by,
            "created_at": time.time(),
            "notes": "",
            "tags": list(base.get("tags", [])),
            "color": base.get("color"),
        }
        return _add_sample(pid, variant)
    if mode != "in_place":
        raise StudioError("mode must be 'variant' or 'in_place'")
    candidate = dict(base, ops=base["ops"] + ops)
    audio = _render_audio(pid, project, candidate)
    key = _render_key(project, candidate)
    _write_cache(pid, sid, key, audio)
    with store.edit(pid) as p:
        s = find_sample(p, sid)
        s["ops"] = candidate["ops"]
        if name:
            s["name"] = name[:60]
        s["render"] = {"key": key, "duration": round(audio.shape[1] / SR, 4)}
        return dict(s)


def update_sample(pid: str, sid: str, name: str | None = None, notes: str | None = None,
                  start: float | None = None, end: float | None = None, ops: list[dict] | None = None,
                  remove_op_indices: list[int] | None = None, color: str | None = None) -> dict:
    project = store.load(pid)
    s = dict(find_sample(project, sid))
    s["source"] = dict(s["source"])
    if start is not None or end is not None:
        if s["source"]["type"] != "region":
            raise StudioError("only region samples have start/end")
        new_start = float(start) if start is not None else s["source"]["start"]
        new_end = float(end) if end is not None else s["source"]["end"]
        new_start, new_end = max(0.0, new_start), min(project["source"]["duration"], new_end)
        if new_end - new_start < 0.03:
            raise StudioError("region too short")
        s["source"]["start"], s["source"]["end"] = round(new_start, 4), round(new_end, 4)
    if ops is not None:
        s["ops"] = dsp.validate(ops)
    if remove_op_indices:
        drop = set(int(i) for i in remove_op_indices)
        s["ops"] = [o for i, o in enumerate(s["ops"]) if i not in drop]
    changed_audio = _render_key(project, s) != _render_key(project, find_sample(project, sid))
    if changed_audio:
        audio = _render_audio(pid, project, s)
        key = _render_key(project, s)
        _write_cache(pid, sid, key, audio)
        s["render"] = {"key": key, "duration": round(audio.shape[1] / SR, 4)}
    with store.edit(pid) as p:
        target = find_sample(p, sid)
        target["source"], target["ops"] = s["source"], s["ops"]
        if changed_audio:
            target["render"] = s["render"]
        if name is not None:
            target["name"] = name[:60]
        if notes is not None:
            target["notes"] = notes
        if color is not None:
            target["color"] = color
        return dict(target)


def delete_sample(pid: str, sid: str) -> None:
    with store.edit(pid) as p:
        find_sample(p, sid)
        p["samples"] = [s for s in p["samples"] if s["id"] != sid]
        for t in p["timeline"]["tracks"]:
            t["clips"] = [c for c in t["clips"] if c["sample_id"] != sid]
    for f in (_pdir(pid) / "cache").glob(f"{sid}_*.wav"):
        f.unlink(missing_ok=True)


def measure_sample(pid: str, sid: str) -> dict:
    path, dur = render_sample(pid, sid)
    project = store.load(pid)
    audio = read(path)
    mono = audio.mean(axis=0)
    y = librosa.resample(mono, orig_sr=SR, target_sr=analysis.ANALYSIS_SR)
    out = {
        "sample_id": sid,
        "duration_s": round(dur, 3),
        "peak_db": round(float(20 * np.log10(np.max(np.abs(audio)) + 1e-9)), 1),
        "rms_db": round(float(20 * np.log10(np.sqrt(np.mean(mono ** 2)) + 1e-9)), 1),
        "length_in_bars_at_project_bpm": round(dur / (4 * 60 / project["timeline"]["bpm"]), 3),
    }
    if project.get("analysis"):
        out["length_in_bars_at_song_bpm"] = round(dur / (4 * 60 / project["analysis"]["bpm"]), 3)
    if dur > 1.0:
        chroma = librosa.feature.chroma_cqt(y=y, sr=analysis.ANALYSIS_SR)
        out["key_estimate"] = analysis.estimate_key(chroma.mean(axis=1))["label"]
        out["qenet_estimate"] = analysis.estimate_qenet(chroma.mean(axis=1))[:2]
    if dur > 3.0:
        tempo, _ = librosa.beat.beat_track(y=y, sr=analysis.ANALYSIS_SR)
        out["tempo_estimate_bpm"] = round(float(np.atleast_1d(tempo)[0]), 1)
    return out


# ---------------------------------------------------------------- discovery


SILENT_DB = -48.0


def stem_levels(pid: str, start: float, end: float) -> dict[str, float]:
    """Mean level (dB) of the mix and each stem over a region, from the cached envelopes."""
    env = _extras(pid).get("envelopes")
    if not env:
        return {}
    hop = env["hop_s"]
    a, b = int(start / hop), max(int(start / hop) + 1, int(np.ceil(end / hop)))
    return {name: round(float(10 * np.log10(np.mean(10 ** (np.asarray(vals[a:b] or [-90]) / 10)) + 1e-12)), 1)
            for name, vals in env.items() if name != "hop_s"}


def region_profile(pid: str, start: float, end: float, resolution_s: float = 1.0) -> dict:
    project = store.load(pid)
    require_analysis(project)
    extras = _extras(pid)
    env = extras["envelopes"]
    total = project["source"]["duration"]
    start, end = max(0.0, float(start)), min(total, float(end))
    if end <= start:
        raise StudioError("end must be after start")
    resolution_s = max(float(resolution_s), (end - start) / 60, env["hop_s"])
    hop = env["hop_s"]
    stems = stem_names(project)
    onsets = np.asarray(extras.get("onsets", []))
    windows = []
    t = start
    while t < end - 1e-6:
        t2 = min(end, t + resolution_s)
        a, b = int(t / hop), max(int(t / hop) + 1, int(np.ceil(t2 / hop)))
        row = {"t": fmt_time(t), "start": round(t, 2),
               "mix_db": round(float(np.mean(env["mix"][a:b] or [-90])), 1),
               "onsets": int(((onsets >= t) & (onsets < t2)).sum())}
        if stems:
            shares = analysis.stem_shares(env, t, t2, stems)
            row["stem_share"] = {s: round(v, 2) for s, v in shares.items() if v >= 0.03}
        windows.append(row)
        t = t2
    y = read(source_path(pid, project, "mix"), start, end).mean(axis=0)
    y = librosa.resample(y, orig_sr=SR, target_sr=analysis.ANALYSIS_SR)
    chroma = librosa.feature.chroma_cqt(y=y, sr=analysis.ANALYSIS_SR).mean(axis=1)
    top = np.argsort(chroma)[::-1][:6]
    from .traditions import NOTE_NAMES
    return {
        "start": round(start, 2), "end": round(end, 2), "resolution_s": round(resolution_s, 2),
        "stems_available": bool(stems),
        "sections": [s for s in project["analysis"]["sections"] if s["end"] > start and s["start"] < end],
        "dominant_pitch_classes": [NOTE_NAMES[i] for i in top],
        "windows": windows,
    }


FIND_CRITERIA = {
    "instrumental": "no vocals, instruments audible",
    "vocals_only": "a cappella / exposed vocal",
    "drums_only": "drum break, little else",
    "no_drums": "no percussion (melodic/ambient material)",
    "melodic": "guitar/keys/strings/traditional instruments dominate, no vocals, light drums",
    "stem_solo": "a chosen stem (focus_stem) dominates the mix",
}


def find_regions(pid: str, criteria: str, min_length_s: float = 4.0, focus_stem: str | None = None,
                 max_results: int = 6) -> dict:
    project = store.load(pid)
    a = require_analysis(project)
    stems = stem_names(project)
    if not stems:
        raise StudioError("finding clean regions needs stems; run separate_stems first")
    if criteria not in FIND_CRITERIA:
        raise StudioError(f"criteria must be one of {', '.join(FIND_CRITERIA)}")
    env = _extras(pid)["envelopes"]
    hop = env["hop_s"]
    n = min(len(env[s]) for s in stems + ["mix"])
    power = {s: 10 ** (np.asarray(env[s][:n]) / 10) for s in stems}
    total = sum(power.values()) + 1e-12
    share = {s: power[s] / total for s in stems}
    mix_db = np.asarray(env["mix"][:n])
    audible = mix_db > np.percentile(mix_db, 15) - 3
    zero = np.zeros(n)
    voc, dru = share.get("vocals", zero), share.get("drums", zero)
    melodic = share.get("guitar", zero) + share.get("piano", zero) + share.get("other", zero)
    if criteria == "instrumental":
        good, purity = (voc < 0.06) & audible, 1 - voc
    elif criteria == "vocals_only":
        good, purity = (voc > 0.72) & audible, voc
    elif criteria == "drums_only":
        good, purity = (dru > 0.72) & audible, dru
    elif criteria == "no_drums":
        good, purity = (dru < 0.06) & audible, 1 - dru
    elif criteria == "melodic":
        good, purity = (melodic > 0.55) & (voc < 0.08) & (dru < 0.2) & audible, melodic
    else:
        if focus_stem not in share:
            raise StudioError(f"stem_solo needs focus_stem, one of {', '.join(stems)}")
        good, purity = (share[focus_stem] > 0.6) & audible, share[focus_stem]

    # Bridge single-window dropouts, then collect runs.
    g = good.copy()
    g[1:-1] |= good[:-2] & good[2:]
    runs, i = [], 0
    while i < n:
        if g[i]:
            j = i
            while j < n and g[j]:
                j += 1
            if (j - i) * hop >= min_length_s:
                runs.append((i, j))
            i = j
        else:
            i += 1

    beats = np.asarray(a["beats"])
    results = []
    for i, j in runs:
        s, e = i * hop, j * hop
        if len(beats):
            after = beats[beats >= s - 0.05]
            before = beats[beats <= e + 0.05]
            if len(after) and len(before) and before[-1] - after[0] >= min_length_s * 0.8:
                s, e = float(after[0]), float(before[-1])
        p = float(np.mean(purity[i:j]))
        sec = next((x["label"] for x in a["sections"] if x["start"] <= s < x["end"]), None)
        results.append({"start": round(s, 2), "end": round(e, 2), "time": f"{fmt_time(s)}–{fmt_time(e)}",
                        "length_s": round(e - s, 1), "purity": round(p, 3), "section": sec,
                        "score": round(p * np.sqrt(e - s), 3)})
    results.sort(key=lambda r: -r["score"])
    return {"criteria": criteria, "description": FIND_CRITERIA[criteria], "regions": results[:max_results],
            "note": "purity = share of stem energy matching the criteria (1.0 = perfectly clean)"}


def suggest_chops(pid: str, start: float, end: float, count: int = 4, stem: str = "mix",
                  chop_beats: list[int] | None = None, created_by: str = "ai", name_prefix: str = "Chop") -> dict:
    project = store.load(pid)
    a = require_analysis(project)
    src = source_path(pid, project, stem)
    start, end = max(0.0, float(start)), min(project["source"]["duration"], float(end))
    if end - start < 60 / a["bpm"]:
        raise StudioError("region must be at least one beat long")
    levels = stem_levels(pid, start, end)
    if levels.get(stem or "mix", 0) < SILENT_DB:
        raise StudioError(f"the {stem} stem is nearly silent in this region; levels (dB): {levels}")
    count = int(np.clip(count, 1, 16))
    chop_beats = [int(b) for b in (chop_beats or [1, 2, 4]) if 1 <= int(b) <= 32]

    sr = analysis.ANALYSIS_SR
    y = librosa.resample(read(src, start, end).mean(axis=0), orig_sr=SR, target_sr=sr)
    onset_env = librosa.onset.onset_strength(y=y, sr=sr, hop_length=analysis.HOP)
    onset_env = onset_env / (onset_env.max() + 1e-9)
    chroma = librosa.feature.chroma_stft(y=y, sr=sr, hop_length=analysis.HOP)
    rms = librosa.feature.rms(y=y, hop_length=analysis.HOP)[0]
    rms_db = librosa.amplitude_to_db(rms + 1e-9)

    beat_len = 60 / a["bpm"]
    all_beats = list(a["beats"])
    region_beats = [b for b in all_beats if start - 0.02 <= b < end]
    if not region_beats:
        region_beats = list(np.arange(start, end, beat_len))
    env = _extras(pid)["envelopes"]
    stems = stem_names(project)

    def frame(t: float) -> int:
        return int(np.clip(librosa.time_to_frames(t - start, sr=sr, hop_length=analysis.HOP), 0, len(onset_env) - 1))

    candidates = []
    for bi, b in enumerate(region_beats):
        global_index = all_beats.index(b) if b in all_beats else None
        for length in chop_beats:
            e = region_beats[bi + length] if bi + length < len(region_beats) else b + length * beat_len
            if e > end + 0.02:
                continue
            fs, fe = frame(b), frame(e)
            if fe - fs < 4:
                continue
            attack = float(onset_env[max(0, fs - 1): fs + 3].max())
            c1, c2 = chroma[:, fs: fs + 4].mean(axis=1), chroma[:, max(fs, fe - 4): fe].mean(axis=1)
            loopability = float(c1 @ c2 / (np.linalg.norm(c1) * np.linalg.norm(c2) + 1e-9))
            level = float(np.mean(rms_db[fs:fe]))
            bleed = 0.0
            if stems and stem != "vocals":
                bleed = analysis.stem_shares(env, b, e, stems).get("vocals", 0.0)
            score = attack + 0.7 * loopability - 1.8 * bleed + {1: 0.0, 2: 0.2, 4: 0.15}.get(length, 0.05)
            score -= max(0.0, (-35 - level) / 10)
            on_downbeat = global_index is not None and (global_index - a["downbeat_offset"]) % 4 == 0
            score += 0.15 if on_downbeat else 0.0
            candidates.append({"start": b, "end": e, "beats": length, "score": score, "attack": attack,
                               "loopability": loopability, "vocal_bleed": bleed, "downbeat": on_downbeat})

    candidates.sort(key=lambda c: -c["score"])
    chosen = []
    for c in candidates:
        if all(min(c["end"], o["end"]) - max(c["start"], o["start"]) < 0.25 * (c["end"] - c["start"]) for o in chosen):
            chosen.append(c)
        if len(chosen) == count:
            break
    chosen.sort(key=lambda c: c["start"])
    set_tag = store.new_id("chopset")
    created = []
    for i, c in enumerate(chosen, 1):
        reasons = []
        if c["attack"] > 0.5:
            reasons.append("clean transient at the start")
        if c["loopability"] > 0.85:
            reasons.append("loops smoothly (start/end harmony match)")
        if c["downbeat"]:
            reasons.append("starts on a downbeat")
        if stems and stem != "vocals":
            reasons.append("minimal vocal bleed" if c["vocal_bleed"] < 0.05 else f"some vocal bleed ({c['vocal_bleed']:.0%})")
        s = create_region_sample(pid, c["start"], c["end"], stem=stem, name=f"{name_prefix} {i}", created_by=created_by,
                                 snap=False, notes="; ".join(reasons), tags=[set_tag])
        created.append({"sample_id": s["id"], "name": s["name"], "time": f"{fmt_time(c['start'])}–{fmt_time(c['end'])}",
                        "beats": c["beats"], "duration_s": round(c["end"] - c["start"], 3),
                        "score": round(c["score"], 2), "why": reasons})
    return {"stem": stem, "song_bpm": a["bpm"], "chops": created}


# ---------------------------------------------------------------- generators


def generate_drums(pid: str, style: str = "boom_bap", bars: int = 4, bpm: float | None = None,
                   swing: float | None = None, kit: str = "synth", pattern: dict | None = None,
                   name: str | None = None, created_by: str = "user") -> dict:
    project = store.load(pid)
    bpm = float(bpm or project["timeline"]["bpm"])
    bars = int(np.clip(bars, 1, 64))
    if pattern:
        steps = int(pattern.pop("steps", 16)) if isinstance(pattern.get("steps"), (int, float, str)) else 16
        lines = {k: v for k, v in pattern.items() if k in generators.DRUM_VOICES and isinstance(v, str)}
        if not lines:
            raise StudioError(f"pattern needs at least one voice among {generators.DRUM_VOICES}")
        base_swing = 0.0
        label = "Custom"
    else:
        if style not in generators.DRUM_STYLES:
            raise StudioError(f"style must be one of {', '.join(generators.DRUM_STYLES)}")
        preset = generators.DRUM_STYLES[style]
        steps, base_swing = preset["steps"], preset["swing"]
        lines = {k: v for k, v in preset.items() if k in generators.DRUM_VOICES}
        label = style.replace("_", " ").title()
    if kit == "song_drums":
        if "drums" not in stem_names(project):
            raise StudioError("kit 'song_drums' needs stem separation first")
        drum_kit = generators.kit_from_drum_stem(_pdir(pid) / "stems" / "drums.wav")
    elif kit == "synth":
        drum_kit = generators.synth_kit()
    else:
        raise StudioError("kit must be 'synth' or 'song_drums'")
    swing_value = float(np.clip(base_swing if swing is None else swing, 0, 0.6))
    audio = generators.render_drums(bpm, bars, lines, steps, swing_value, drum_kit)
    sid = store.new_id("smp")
    rel = f"generated/{sid}.wav"
    write(_pdir(pid) / rel, audio)
    sample = {
        "id": sid, "name": (name or f"{label} Drums {bpm:g}")[:60],
        "source": {"type": "generated", "file": rel, "kind": "drums",
                   "meta": {"style": style if not pattern else "custom", "bars": bars, "bpm": bpm, "steps": steps,
                            "swing": swing_value, "kit": kit, "pattern": lines}},
        "ops": [], "parent_id": None, "created_by": created_by, "created_at": time.time(), "notes": "", "tags": ["drums"],
    }
    return _add_sample(pid, sample, audio)


def generate_synth_part(pid: str, instrument: str, notes: list[dict], bars: int = 4, bpm: float | None = None,
                        tonic: str | None = None, scale: str | None = None, name: str | None = None,
                        created_by: str = "user") -> dict:
    project = store.load(pid)
    bpm = float(bpm or project["timeline"]["bpm"])
    if not notes:
        raise StudioError("notes list is empty")
    try:
        audio, used = generators.render_synth_part(instrument, bpm, int(np.clip(bars, 1, 64)), notes, tonic, scale)
    except (ValueError, KeyError) as e:
        raise StudioError(str(e))
    sid = store.new_id("smp")
    rel = f"generated/{sid}.wav"
    write(_pdir(pid) / rel, audio)
    sample = {
        "id": sid, "name": (name or f"{instrument.replace('_', ' ').title()} {bpm:g}")[:60],
        "source": {"type": "generated", "file": rel, "kind": "synth",
                   "meta": {"instrument": instrument, "bars": bars, "bpm": bpm, "tonic": tonic, "scale": scale, "notes": used}},
        "ops": [], "parent_id": None, "created_by": created_by, "created_at": time.time(), "notes": "", "tags": [instrument],
    }
    return _add_sample(pid, sample, audio)


# ---------------------------------------------------------------- timeline


def _find_track(timeline: dict, ref: str, create: bool = False) -> dict:
    for t in timeline["tracks"]:
        if t["id"] == ref or t["name"].lower() == str(ref).lower():
            return t
    if not create:
        raise StudioError(f"track {ref!r} not found")
    t = _new_track(str(ref)[:30], len(timeline["tracks"]))
    timeline["tracks"].append(t)
    return t


def set_tempo(pid: str, bpm: float) -> dict:
    bpm = float(bpm)
    if not 30 <= bpm <= 300:
        raise StudioError("bpm must be between 30 and 300")
    with store.edit(pid) as p:
        p["timeline"]["bpm"] = round(bpm, 2)
        return p["timeline"]


def add_clips(pid: str, clips: list[dict]) -> list[dict]:
    durations = {}
    project = store.load(pid)
    for c in clips:
        sample = _find_sample_by_ref(project, c["sample_id"])
        if sample["id"] not in durations:
            durations[sample["id"]] = render_sample(pid, sample["id"])[1]
    placed = []
    with store.edit(pid) as p:
        tl = p["timeline"]
        beat_s = 60 / tl["bpm"]
        for c in clips:
            sample = _find_sample_by_ref(p, c["sample_id"])
            track = _find_track(tl, c.get("track") or "Sample", create=True)
            if "start_beat" in c and c["start_beat"] is not None:
                start_beat = max(0.0, float(c["start_beat"]))
            else:
                start_beat = max(0.0, (float(c.get("start_bar", 1)) - 1) * tl["beats_per_bar"])
            length_beats = durations[sample["id"]] / beat_s
            spacing = max(1.0, round(length_beats * 4) / 4)
            for r in range(int(np.clip(c.get("repeat", 1) or 1, 1, 64))):
                clip = {"id": store.new_id("clip"), "sample_id": sample["id"], "start_beat": round(start_beat + r * spacing, 4),
                        "gain_db": float(c.get("gain_db", 0.0) or 0.0)}
                track["clips"].append(clip)
                placed.append({**clip, "track": track["name"], "length_beats": round(length_beats, 3)})
    return placed


def update_track(pid: str, track: str, **changes) -> dict:
    with store.edit(pid) as p:
        t = _find_track(p["timeline"], track, create=changes.pop("create", False))
        for k in ("name", "gain_db", "pan", "mute", "solo", "color"):
            if changes.get(k) is not None:
                t[k] = changes[k]
        t["gain_db"] = float(np.clip(t["gain_db"], -60, 12))
        t["pan"] = float(np.clip(t["pan"], -1, 1))
        return {k: v for k, v in t.items() if k != "clips"} | {"clip_count": len(t["clips"])}


def remove_clips(pid: str, clip_ids: list[str] | None = None, track: str | None = None,
                 sample_id: str | None = None) -> int:
    removed = 0
    with store.edit(pid) as p:
        tracks = [_find_track(p["timeline"], track)] if track else p["timeline"]["tracks"]
        for t in tracks:
            keep = [c for c in t["clips"]
                    if not ((clip_ids is None or c["id"] in clip_ids) and (sample_id is None or c["sample_id"] == sample_id))]
            removed += len(t["clips"]) - len(keep)
            t["clips"] = keep
    return removed


def replace_timeline(pid: str, timeline: dict) -> dict:
    with store.edit(pid) as p:
        ids = {s["id"] for s in p["samples"]}
        clean = {"bpm": float(np.clip(float(timeline.get("bpm", p["timeline"]["bpm"])), 30, 300)),
                 "beats_per_bar": int(timeline.get("beats_per_bar", 4)), "tracks": []}
        for i, t in enumerate(timeline.get("tracks", [])):
            track = _new_track(str(t.get("name", f"Track {i + 1}"))[:30], i)
            track.update({k: t[k] for k in ("id", "color", "gain_db", "pan", "mute", "solo") if k in t})
            track["clips"] = [
                {"id": c.get("id") or store.new_id("clip"), "sample_id": c["sample_id"],
                 "start_beat": max(0.0, float(c["start_beat"])), "gain_db": float(c.get("gain_db", 0))}
                for c in t.get("clips", []) if c.get("sample_id") in ids
            ]
            clean["tracks"].append(track)
        p["timeline"] = clean
        return clean


def render_timeline(pid: str) -> np.ndarray:
    project = store.load(pid)
    tl = project["timeline"]
    beat_s = 60 / tl["bpm"]
    any_solo = any(t["solo"] for t in tl["tracks"])
    buffers: list[tuple[int, np.ndarray]] = []
    for t in tl["tracks"]:
        if t["mute"] or (any_solo and not t["solo"]):
            continue
        theta = (t["pan"] + 1) * np.pi / 4
        pan = np.array([[np.cos(theta)], [np.sin(theta)]], dtype=np.float32) * np.sqrt(2)
        for c in t["clips"]:
            path, _ = render_sample(pid, c["sample_id"])
            audio = read(path) * (10 ** ((t["gain_db"] + c.get("gain_db", 0)) / 20)) * pan
            buffers.append((int(round(c["start_beat"] * beat_s * SR)), audio))
    if not buffers:
        raise StudioError("the arrangement is empty; add clips to the timeline first")
    length = max(s + a.shape[1] for s, a in buffers)
    mix = np.zeros((2, length), np.float32)
    for s, a in buffers:
        mix[:, s:s + a.shape[1]] += a
    mix = pb.Pedalboard([pb.Limiter(threshold_db=-1.0, release_ms=150)])(mix, SR)
    peak = float(np.max(np.abs(mix)))
    if peak > 0.97:
        mix *= 0.97 / peak
    return mix


def export_mix(pid: str, fmt: str = "wav", name: str | None = None) -> dict:
    if fmt not in ("wav", "mp3"):
        raise StudioError("format must be wav or mp3")
    project = store.load(pid)
    mix = render_timeline(pid)
    safe = re.sub(r"[^A-Za-z0-9_-]+", "_", name or project["name"]).strip("_")[:40] or "mix"
    stamp = time.strftime("%Y%m%d-%H%M%S")
    exports = _pdir(pid) / "exports"
    wav = exports / f"{safe}_{stamp}.wav"
    write(wav, mix, subtype="PCM_24")
    final = wav
    if fmt == "mp3":
        final = wav.with_suffix(".mp3")
        encode_mp3(wav, final)
        wav.unlink()
    entry = {"file": final.name, "format": fmt, "duration": round(mix.shape[1] / SR, 2), "created_at": time.time(),
             "url": f"/api/projects/{pid}/exports/{final.name}"}
    with store.edit(pid) as p:
        p["exports"].append(entry)
    return entry
