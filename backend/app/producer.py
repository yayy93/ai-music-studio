"""AI Producer: Claude interprets natural-language production requests and calls studio tools."""

import json
import os
import traceback
from typing import Any, Callable, Iterator

import anthropic

from . import dsp, generators, store, studio
from .traditions import SCALES, TRADITIONS_PROMPT

MODEL = os.environ.get("PRODUCER_MODEL", "claude-opus-5")
EFFORT = os.environ.get("PRODUCER_EFFORT", "medium")
MAX_STEPS = 30
HISTORY_FILE = "producer_messages.json"

SYSTEM_PROMPT = f"""\
You are the AI Producer inside Yonas AI Music Studio, a sample-based production tool.
The workflow is: import song → separate stems → discover samples → manipulate them →
arrange → mix → export. You work alongside a producer who can hear the audio and see
the waveform and timeline. You can't hear audio yourself. Instead you "listen" through
analysis tools: stem energy, onsets, pitch content, tempo and key.

## How to work
- Turn requests into tool calls. Take concrete action instead of describing what you
  could do. Chain several tools when a request needs them. For example, "Turn this into
  an 8-bar sample at 92 BPM, pitch it down 3 semitones" becomes one process_sample call
  whose operations are pitch_shift, then fit_to_bars or time_stretch, then loop.
- Everything is non-destructive. process_sample defaults to mode "variant", which creates
  a new sample and keeps the original. Use "in_place" only when the user clearly wants to
  change the existing sample ("undo that" → update_sample with remove_op_indices).
- Resolve references from the studio state block that comes with each message: "this" or
  "the selection" means the current UI selection, and "#3" or "chop 3" means a sample by
  name or number. When a request is ambiguous but a reasonable default exists, pick the
  default and say what you chose.
- Finding moments in the song ("the strings around 1:13"): call analyze_region on a
  window of about ±6 s and read the per-second stem shares. Strings, horns and
  traditional instruments are mostly in the "other" stem, and plucked instruments such
  as krar land in "guitar"/"other". Then create the sample from the most isolated stem.
- If stems are required but haven't been separated, run separate_stems. It takes
  roughly 1–4 minutes, and the user sees progress.
- Times: song positions are seconds in the source recording. Timeline positions are
  bars (1-based) at the project tempo. A bar is 4 beats.
- Tempo matching: a chop taken from the song is at the song's BPM. To make it fit X BPM,
  use time_stretch with source_bpm = song BPM and target_bpm = X. If the user wants an
  exact bar length, use fit_to_bars. "Pitch down" in a sampling context can mean either
  pitch_shift (tempo kept) or varispeed (tape-style, slower as well as lower). Use
  pitch_shift unless the user says slowed, chipmunk, tape or vinyl style.
- Vocabulary: "darker"/"warmer" → tone amount -0.3 to -0.7, optionally a lowpass;
  "brighter"/"airy" → tone positive; "lo-fi"/"dusty" → bitcrush 10–12 + lowpass ~3–5 kHz
  + saturate; "wash"/"space" → reverb; "thicker" → chorus or saturate; "punchier" → compress.
- Drum patterns: pick a style that fits the tempo and the source's feel. Material in
  6/8 or 12/8 (common in Ethiopian music) suits ethio_6_8, or a custom 12-step pattern.
  Use kit "song_drums" when the user wants drums built from the record's own drum stem.
- Bass lines and melodic parts: write notes yourself with create_synth_part. Stay in the
  song's mode. If qenet detection or the user points to Tizita, Bati, Ambassel or
  Anchihoye, pass that as `scale` (with `tonic`) so notes snap to it.
- Arranging: build song structures with add_clips (intro, verse, hook...). Set the
  project tempo first if needed. Give tracks meaningful names.
- After changing things, reply briefly (1–4 sentences, or a short list): what you made,
  the sample names, and anything worth auditioning. Use the preview tool to queue what
  they should listen to. Don't paste raw JSON.
- Samples, rights and clearance: technical ability to sample is not permission to
  release. If the user talks about releasing, selling, uploading or publishing a track
  with an identifiable sample, briefly note that both the composition and the sound
  recording may need clearance. Say it once and don't lecture.

## Sample operations (for process_sample `operations`)
Each operation is an object like {{"op": "pitch_shift", "semitones": -3}}.
{dsp.describe_ops_for_prompt()}

## Drum styles
{chr(10).join(f"- `{k}` ({v['steps']} steps/bar): {v['desc']}" for k, v in generators.DRUM_STYLES.items())}

## Synth instruments
{chr(10).join(f"- `{k}`: {v}" for k, v in generators.INSTRUMENTS.items())}

## Scales available for snapping
{", ".join(SCALES)}

{TRADITIONS_PROMPT}"""


def _tool(name: str, description: str, properties: dict, required: list[str] | None = None) -> dict:
    return {"name": name, "description": description,
            "input_schema": {"type": "object", "properties": properties, "required": required or []}}


NUM = {"type": "number"}
STR = {"type": "string"}

TOOLS = [
    _tool("get_project_overview", "Full project state: song analysis (BPM, key, qenet fits, labelled sections with stem "
          "shares), stem status, every sample with its operation chain, and the timeline.", {}),
    _tool("analyze_region", "Inspect a stretch of the source song second-by-second: mix level, onset count and the share "
          "of energy per stem, plus dominant pitch classes. Use to locate or describe specific moments.",
          {"start": NUM, "end": NUM, "resolution_s": {"type": "number", "description": "window size, default 1.0"}},
          ["start", "end"]),
    _tool("find_sample_regions", "Scan the whole song for clean regions matching a criteria (requires stems). "
          f"Criteria: {json.dumps(studio.FIND_CRITERIA)}",
          {"criteria": {"type": "string", "enum": list(studio.FIND_CRITERIA)},
           "min_length_s": {"type": "number", "description": "default 4"},
           "focus_stem": {"type": "string", "description": "for stem_solo"},
           "max_results": {"type": "integer"}}, ["criteria"]),
    _tool("label_sections", "Replace section labels/descriptions with semantic ones (e.g. 'String phrase', 'Chorus'). "
          "Sections are matched by start time (nearest).",
          {"sections": {"type": "array", "items": {"type": "object", "properties": {
              "start": NUM, "label": STR, "description": STR}, "required": ["start", "label"]}}}, ["sections"]),
    _tool("separate_stems", "Run Demucs stem separation (vocals, drums, bass, guitar, piano, other). Blocks until done "
          "(~1-4 min). No-op if already separated.", {}),
    _tool("create_sample", "Create a sample from a region of the song or one stem. Start snaps to the nearest transient "
          "unless snap=false.",
          {"start": NUM, "end": NUM,
           "stem": {"type": "string", "description": "mix (default), vocals, drums, bass, guitar, piano, other"},
           "name": STR, "snap": {"type": "boolean"}, "notes": STR}, ["start", "end"]),
    _tool("suggest_chops", "Analyse a region and create the N best beat-aligned chops as samples, scored on transient "
          "clarity, loopability, downbeat alignment and vocal bleed.",
          {"start": NUM, "end": NUM, "count": {"type": "integer"}, "stem": STR,
           "chop_beats": {"type": "array", "items": {"type": "integer"}, "description": "allowed chop lengths in beats, default [1,2,4]"},
           "name_prefix": {"type": "string", "description": "default 'Chop'"}}, ["start", "end"]),
    _tool("process_sample", "Apply an ordered chain of audio operations to a sample. mode 'variant' (default) creates a new "
          "sample and preserves the original; 'in_place' appends to the sample's own chain.",
          {"sample_id": {"type": "string", "description": "sample id or exact name"},
           "operations": {"type": "array", "items": {"type": "object", "properties": {"op": {"type": "string", "enum": list(dsp.OPS)}},
                                                     "required": ["op"], "additionalProperties": True}},
           "mode": {"type": "string", "enum": ["variant", "in_place"]}, "name": STR}, ["sample_id", "operations"]),
    _tool("update_sample", "Rename, annotate, move the source region (start/end seconds), or remove operations by index "
          "(undo). Use delete=true to delete the sample and its clips.",
          {"sample_id": STR, "name": STR, "notes": STR, "start": NUM, "end": NUM,
           "remove_op_indices": {"type": "array", "items": {"type": "integer"}}, "delete": {"type": "boolean"}},
          ["sample_id"]),
    _tool("measure_sample", "Render a sample and report duration, level, length in bars, key/qenet and tempo estimates.",
          {"sample_id": STR}, ["sample_id"]),
    _tool("generate_drum_pattern", "Generate a drum loop sample. Use a preset style or a custom step pattern such as "
          "{\"steps\": 16, \"kick\": \"X...x...\", \"snare\": \"....X...\", \"hat\": \"x.x.x.x.\"} (voices: "
          f"{', '.join(generators.DRUM_VOICES)}; X accent, x hit, o ghost, . rest).",
          {"style": {"type": "string", "enum": list(generators.DRUM_STYLES)}, "bars": {"type": "integer"}, "bpm": NUM,
           "swing": {"type": "number", "description": "0..0.6"},
           "kit": {"type": "string", "enum": ["synth", "song_drums"]},
           "pattern": {"type": "object", "additionalProperties": True}, "name": STR}),
    _tool("create_synth_part", "Synthesize a bass line, melody, chords or pad from a note list. Chords = simultaneous "
          "notes with the same start_beat.",
          {"instrument": {"type": "string", "enum": list(generators.INSTRUMENTS)},
           "notes": {"type": "array", "items": {"type": "object", "properties": {
               "pitch": {"description": "note name like 'E2' or MIDI number"}, "start_beat": NUM,
               "length_beats": NUM, "velocity": {"type": "number", "description": "0..1"}},
               "required": ["pitch", "start_beat", "length_beats"]}},
           "bars": {"type": "integer"}, "bpm": NUM, "tonic": {"type": "string", "description": "e.g. 'E'"},
           "scale": {"type": "string", "enum": list(SCALES)}, "name": STR}, ["instrument", "notes"]),
    _tool("set_project_tempo", "Set the arrangement tempo (BPM).", {"bpm": NUM}, ["bpm"]),
    _tool("add_clips", "Place samples on timeline tracks (tracks are created by name if missing). repeat places copies "
          "back-to-back.",
          {"clips": {"type": "array", "items": {"type": "object", "properties": {
              "sample_id": STR, "track": STR, "start_bar": {"type": "number", "description": "1-based bar"},
              "repeat": {"type": "integer"}, "gain_db": NUM}, "required": ["sample_id", "track", "start_bar"]}}},
          ["clips"]),
    _tool("remove_clips", "Remove clips by id, all clips on a track, or all clips of a sample.",
          {"clip_ids": {"type": "array", "items": STR}, "track": STR, "sample_id": STR}),
    _tool("update_track", "Mixer controls for a track: gain_db, pan (-1..1), mute, solo, rename.",
          {"track": STR, "gain_db": NUM, "pan": NUM, "mute": {"type": "boolean"}, "solo": {"type": "boolean"}, "name": STR},
          ["track"]),
    _tool("export_mix", "Render the arrangement (respecting mute/solo, gain, pan, master limiter) to a WAV or MP3 file.",
          {"format": {"type": "string", "enum": ["wav", "mp3"]}, "name": STR}),
    _tool("preview", "Queue audio for the user to audition in the studio: a sample, a song region (optionally one stem) "
          "or the arrangement.",
          {"target": {"type": "string", "enum": ["sample", "region", "arrangement"]}, "sample_id": STR,
           "start": NUM, "end": NUM, "stem": STR}, ["target"]),
]


def _compact_sample(s: dict) -> dict:
    src = s["source"]
    where = (f"{src['stem']} {studio.fmt_time(src['start'])}–{studio.fmt_time(src['end'])}" if src["type"] == "region"
             else f"generated {src['kind']}")
    return {"id": s["id"], "name": s["name"], "from": where, "ops": s["ops"],
            "duration_s": s.get("render", {}).get("duration"), "parent": s.get("parent_id"), "notes": s.get("notes") or None}


def project_overview(pid: str) -> dict:
    p = store.load(pid)
    a = p.get("analysis")
    return {
        "song": {"name": p["name"], "duration_s": p["source"]["duration"],
                 "analysis_state": p["analysis_status"]["state"],
                 **({"bpm": a["bpm"], "key": a["key"], "qenet_fits": a["qenet"],
                     "sections": [{k: v for k, v in s.items() if k in ("start", "end", "label", "description", "stem_shares")}
                                  for s in a["sections"]]} if a else {})},
        "stems": {"state": p["stems"]["state"], "progress": p["stems"]["progress"], "available": studio.stem_names(p)},
        "samples": [_compact_sample(s) for s in p["samples"]],
        "timeline": {"bpm": p["timeline"]["bpm"], "tracks": [
            {"id": t["id"], "name": t["name"], "gain_db": t["gain_db"], "pan": t["pan"], "mute": t["mute"], "solo": t["solo"],
             "clips": [{"id": c["id"], "sample_id": c["sample_id"], "bar": round(c["start_beat"] / 4 + 1, 3)} for c in t["clips"]]}
            for t in p["timeline"]["tracks"]]},
    }


def _state_block(pid: str, ui: dict) -> str:
    p = store.load(pid)
    a = p.get("analysis")
    lines = [f"Song: {p['name']} ({studio.fmt_time(p['source']['duration'])})"]
    if a:
        top_q = a["qenet"][0]
        lines.append(f"Song BPM {a['bpm']:g}, key {a['key']['label']} (conf {a['key']['confidence']}), "
                     f"best qenet fit {top_q['tonic']} {top_q['qenet']} ({top_q['fit']})")
        lines.append("Sections: " + "; ".join(f"{studio.fmt_time(s['start'])} {s['label']}" for s in a["sections"]))
    else:
        lines.append(f"Analysis: {p['analysis_status']['state']}")
    lines.append(f"Stems: {p['stems']['state']}" + (f" ({', '.join(studio.stem_names(p))})" if studio.stem_names(p) else ""))
    lines.append(f"Project tempo {p['timeline']['bpm']:g} BPM; tracks: " + ", ".join(
        f"{t['name']}({len(t['clips'])} clips)" for t in p["timeline"]["tracks"]))
    if p["samples"]:
        lines.append("Samples: " + "; ".join(f"{s['name']} [{s['id']}]" for s in p["samples"][-40:]))
    sel = (ui or {}).get("selection")
    if sel and sel.get("end", 0) > sel.get("start", 0):
        lines.append(f"UI selection: {sel.get('stem', 'mix')} {sel['start']:.2f}s–{sel['end']:.2f}s "
                     f"({studio.fmt_time(sel['start'])}–{studio.fmt_time(sel['end'])})")
    if (ui or {}).get("focused_sample_id"):
        lines.append(f"Sample open in editor: {ui['focused_sample_id']}")
    if (ui or {}).get("playhead") is not None:
        lines.append(f"Playhead: {studio.fmt_time(float(ui['playhead']))} ({ui.get('mode', 'source')} view)")
    return "<studio_state>\n" + "\n".join(lines) + "\n</studio_state>"


def _run_tool(pid: str, name: str, args: dict, emit: Callable[[dict], None]) -> Any:
    sid = lambda ref: studio._find_sample_by_ref(store.load(pid), ref)["id"]  # noqa: E731
    if name == "get_project_overview":
        return project_overview(pid)
    if name == "analyze_region":
        return studio.region_profile(pid, args["start"], args["end"], args.get("resolution_s", 1.0))
    if name == "find_sample_regions":
        return studio.find_regions(pid, args["criteria"], args.get("min_length_s", 4.0), args.get("focus_stem"),
                                   int(args.get("max_results", 6)))
    if name == "label_sections":
        with store.edit(pid) as p:
            secs = studio.require_analysis(p)["sections"]
            for item in args["sections"]:
                target = min(secs, key=lambda s: abs(s["start"] - float(item["start"])))
                target["label"] = item["label"][:40]
                target["description"] = item.get("description", "")[:200]
                target["labeled_by"] = "ai"
            return [{"start": s["start"], "label": s["label"]} for s in secs]
    if name == "separate_stems":
        emit({"type": "stems_progress", "progress": 0.0})
        stems = studio.start_stems(pid, wait=True, on_progress=lambda f: emit({"type": "stems_progress", "progress": f}))
        if stems["state"] != "done":
            raise studio.StudioError(f"separation failed: {stems.get('error')}")
        return {"state": "done", "stems": [i["name"] for i in stems["items"]]}
    if name == "create_sample":
        s = studio.create_region_sample(pid, args["start"], args["end"], args.get("stem", "mix"), args.get("name"),
                                        "ai", args.get("snap", True), notes=args.get("notes", ""))
        result = _compact_sample(s)
        levels = studio.stem_levels(pid, s["source"]["start"], s["source"]["end"])
        if levels.get(s["source"]["stem"], 0) < studio.SILENT_DB:
            result["warning"] = f"this stem is nearly silent here; region levels (dB): {levels}"
        return result
    if name == "suggest_chops":
        return studio.suggest_chops(pid, args["start"], args["end"], args.get("count", 4), args.get("stem", "mix"),
                                    args.get("chop_beats"), "ai", args.get("name_prefix", "Chop"))
    if name == "process_sample":
        s = studio.process_sample(pid, sid(args["sample_id"]), args["operations"], args.get("mode", "variant"),
                                  args.get("name"), "ai")
        return _compact_sample(s)
    if name == "update_sample":
        target = sid(args["sample_id"])
        if args.get("delete"):
            studio.delete_sample(pid, target)
            return {"deleted": target}
        return _compact_sample(studio.update_sample(pid, target, args.get("name"), args.get("notes"), args.get("start"),
                                                    args.get("end"), remove_op_indices=args.get("remove_op_indices")))
    if name == "measure_sample":
        return studio.measure_sample(pid, sid(args["sample_id"]))
    if name == "generate_drum_pattern":
        s = studio.generate_drums(pid, args.get("style", "boom_bap"), int(args.get("bars", 4)), args.get("bpm"),
                                  args.get("swing"), args.get("kit", "synth"), args.get("pattern"), args.get("name"), "ai")
        return _compact_sample(s) | {"pattern": s["source"]["meta"]["pattern"]}
    if name == "create_synth_part":
        s = studio.generate_synth_part(pid, args["instrument"], args["notes"], int(args.get("bars", 4)), args.get("bpm"),
                                       args.get("tonic"), args.get("scale"), args.get("name"), "ai")
        return _compact_sample(s)
    if name == "set_project_tempo":
        return {"bpm": studio.set_tempo(pid, args["bpm"])["bpm"]}
    if name == "add_clips":
        return studio.add_clips(pid, [dict(c, sample_id=sid(c["sample_id"])) for c in args["clips"]])
    if name == "remove_clips":
        return {"removed": studio.remove_clips(pid, args.get("clip_ids"), args.get("track"),
                                               sid(args["sample_id"]) if args.get("sample_id") else None)}
    if name == "update_track":
        return studio.update_track(pid, args["track"], **{k: args.get(k) for k in ("name", "gain_db", "pan", "mute", "solo")})
    if name == "export_mix":
        entry = studio.export_mix(pid, args.get("format", "wav"), args.get("name"))
        emit({"type": "export", "export": entry})
        return entry
    if name == "preview":
        payload = {k: args.get(k) for k in ("target", "start", "end", "stem")}
        if args.get("sample_id"):
            payload["sample_id"] = sid(args["sample_id"])
        emit({"type": "preview", **payload})
        return {"queued": True}
    raise studio.StudioError(f"unknown tool {name}")


def available() -> tuple[bool, str]:
    # The SDK resolves credentials lazily, so check the sources it reads: env vars or an `ant auth login` profile.
    if any(os.environ.get(k) for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE")):
        return True, ""
    config_dir = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")), "anthropic")
    if os.path.isdir(config_dir) and os.listdir(config_dir):
        return True, ""
    return False, "Set ANTHROPIC_API_KEY (or run `ant auth login`) before starting the backend to enable the AI Producer."


def reset(pid: str) -> None:
    store.write_json(pid, HISTORY_FILE, {"messages": [], "display": []})


def history(pid: str) -> list[dict]:
    return store.read_json(pid, HISTORY_FILE, {"display": []})["display"]


def chat(pid: str, text: str, ui: dict) -> Iterator[dict]:
    """Run one producer turn, yielding UI events as they happen."""
    import queue
    import threading

    events: "queue.Queue[dict | None]" = queue.Queue()
    worker = threading.Thread(target=_chat_worker, args=(pid, text, ui, events.put), daemon=True)
    worker.start()
    while True:
        event = events.get()
        if event is None:
            return
        yield event


def _chat_worker(pid: str, text: str, ui: dict, emit: Callable[[dict | None], None]) -> None:
    try:
        _chat(pid, text, ui, emit)
    except anthropic.AuthenticationError:
        emit({"type": "error", "message": "Anthropic authentication failed. Check ANTHROPIC_API_KEY."})
    except anthropic.RateLimitError:
        emit({"type": "error", "message": "Rate limited by the Anthropic API. Try again shortly."})
    except anthropic.APIConnectionError:
        emit({"type": "error", "message": "Could not reach the Anthropic API."})
    except anthropic.APIStatusError as e:
        emit({"type": "error", "message": f"Anthropic API error {e.status_code}: {e.message}"})
    except Exception as e:
        traceback.print_exc()
        emit({"type": "error", "message": f"Producer crashed: {e}"})
    finally:
        emit({"type": "done"})
        emit(None)


def _chat(pid: str, text: str, ui: dict, emit: Callable[[dict], None]) -> None:
    client = anthropic.Anthropic()
    state = store.read_json(pid, HISTORY_FILE, {"messages": [], "display": []})
    messages: list[dict] = state["messages"]
    display: list[dict] = state["display"]

    messages.append({"role": "user", "content": [{"type": "text", "text": _state_block(pid, ui)},
                                                 {"type": "text", "text": text}]})
    display.append({"role": "user", "text": text})
    turn_display = {"role": "assistant", "text": "", "tools": []}

    def persist() -> None:
        store.write_json(pid, HISTORY_FILE, {"messages": messages, "display": display + [turn_display]})

    for _ in range(MAX_STEPS):
        response = client.beta.messages.create(
            model=MODEL,
            max_tokens=16000,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            output_config={"effort": EFFORT},
            cache_control={"type": "ephemeral"},
            system=SYSTEM_PROMPT,
            tools=TOOLS,
            messages=messages,
        )
        if response.stop_reason == "refusal":
            msg = "The producer declined this request."
            turn_display["text"] += msg
            emit({"type": "text", "text": msg})
            break

        messages.append({"role": "assistant", "content": [b.to_dict() for b in response.content]})
        for block in response.content:
            if block.type == "text" and block.text.strip():
                turn_display["text"] += ("\n\n" if turn_display["text"] else "") + block.text
                emit({"type": "text", "text": block.text})

        tool_uses = [b for b in response.content if b.type == "tool_use"]
        if response.stop_reason == "max_tokens" and not tool_uses:
            emit({"type": "text", "text": "(response was cut off)"})
            break
        if not tool_uses:
            break

        results = []
        for tu in tool_uses:
            emit({"type": "tool_start", "id": tu.id, "name": tu.name, "input": tu.input})
            try:
                output = _run_tool(pid, tu.name, dict(tu.input or {}), emit)
                content, is_error = json.dumps(output, default=str), False
                summary = _summarize(tu.name, output)
            except (studio.StudioError, dsp.OpError, KeyError, TypeError, ValueError) as e:
                content, is_error = f"Error: {e}", True
                summary = str(e)
            results.append({"type": "tool_result", "tool_use_id": tu.id, "content": content, "is_error": is_error})
            turn_display["tools"].append({"name": tu.name, "ok": not is_error, "summary": summary})
            emit({"type": "tool_end", "id": tu.id, "name": tu.name, "ok": not is_error, "summary": summary})
            emit({"type": "project_changed"})
        messages.append({"role": "user", "content": results})
        persist()
    else:
        emit({"type": "text", "text": "(stopped after too many steps)"})

    display.append(turn_display)
    store.write_json(pid, HISTORY_FILE, {"messages": messages, "display": display})


def _summarize(name: str, output: Any) -> str:
    if isinstance(output, dict):
        if "name" in output and "id" in output:
            return f"{output['name']}"
        if name == "suggest_chops":
            return ", ".join(c["name"] for c in output["chops"])
        if name == "find_sample_regions":
            return f"{len(output['regions'])} regions"
        if name == "export_mix":
            return output["file"]
        if name == "analyze_region":
            return f"{studio.fmt_time(output['start'])}–{studio.fmt_time(output['end'])}"
    if isinstance(output, list):
        return f"{len(output)} items"
    return ""
