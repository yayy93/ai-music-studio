# Yonas AI Music Studio — AI Sample Studio v1

A focused producer tool built around one workflow:

**Import song → separate stems → discover samples → manipulate them → arrange → mix → export**

It also has an AI Producer that turns plain-language requests ("pitch chop 3 down and make it
darker") into real audio operations.

## Run it

```bash
export ANTHROPIC_API_KEY=sk-ant-...   # optional. Without it, everything except the AI panel works
./run.sh                              # backend :8000 + frontend :5173
open http://127.0.0.1:5173
```

Requirements: macOS/Linux, `ffmpeg`, `uv` (for Python 3.12) and Node 20+. The first run creates
`backend/.venv` and installs PyTorch, Demucs, librosa and pedalboard. The first stem separation
downloads the Demucs `htdemucs_6s` weights (~80 MB). On an Apple M4, a 60-second song separates
in about 15 seconds using the GPU (MPS).

## What v1 does

| Stage | What you get |
|---|---|
| **Import** | MP3 / WAV / FLAC / M4A (anything ffmpeg can decode) |
| **Analysis** | BPM, beat grid and downbeat, Western key (Krumhansl), **Ethiopian qenet fit** (Tizita major/minor, Bati major/minor, Ambassel, Anchihoye), sections |
| **Stems** | Demucs 6-source: Vocals · Drums & Percussion · Bass · Guitar/Plucked · Keys/Piano · Strings, Horns & Traditional. Each lane has solo/mute and plays in sync |
| **Samples** | Drag-select on any lane → sample. Automatic beat-aligned chops, scored for transient clarity, loopability, downbeat alignment and vocal bleed |
| **Manipulate** | Non-destructive operation chains: pitch shift, varispeed (tape style), time-stretch to BPM, fit to N bars, loop, reverse, fade, normalize, filter, EQ, tone (darker/brighter), reverb, delay, compression, saturation, bitcrush, chorus. Each step can be removed. Variants keep the original |
| **Generate** | Drum patterns (boom bap, lo-fi, trap, house, afrobeat, `ethio_6_8`, half-time) from a synth kit **or one-shots harvested from the song's own drum stem**. Synth parts (sub, bass, Karplus-Strong pluck, keys, pad, lead) that snap to any scale or qenet |
| **Arrange** | Multitrack timeline in bars, drag-and-drop from the browser, snap, duplicate (⌘D), delete |
| **Mix** | Per-track gain/pan/mute/solo, a master limiter on export |
| **Export** | 24-bit WAV or 320 kbps MP3 |

Keyboard shortcuts: `Space` play/stop · `Esc` close editor / clear selection · `Delete` removes the
selected clip · `⌘/Ctrl + scroll` zooms the waveform · `Shift` gives ¼-beat snap while dragging.

## The AI Producer

The model never touches audio directly. `backend/app/producer.py` gives Claude (`claude-opus-5`)
18 studio tools, and each one maps to a real function in `studio.py`:

```
get_project_overview   analyze_region      find_sample_regions   label_sections
separate_stems         create_sample       suggest_chops         process_sample
update_sample          measure_sample      generate_drum_pattern create_synth_part
set_project_tempo      add_clips           remove_clips          update_track
export_mix             preview
```

- **It "listens" through analysis.** `analyze_region` returns per-second stem energy shares, onset
  density and dominant pitch classes. That lets it find "that string phrase around 1:13", or say
  that a region is clean enough to sample.
- **Every message carries the UI state:** the current selection, the sample open in the editor,
  the playhead and the project tempo. "This", "the selection" and "#3" resolve correctly.
- **Music vocabulary is mapped in the system prompt.** For example, darker = tone −0.5,
  lo-fi = bitcrush + lowpass + saturate, and "pitch down" means pitch shift unless you say
  tape/vinyl.
- **Knowledge of traditions** (qenet, 6/8 and 12/8 feels, other modal systems) lives in
  `traditions.py`. The producer won't force a Tizita melody into E major.
- Tool errors go back to the model so it can recover. For example, if it asks for a chop from a
  stem that's silent there, it receives the per-stem levels and tries another stem.
- The conversation history is saved per project (`producer_messages.json`). Use "New chat" to
  reset it.
- Config via environment variables: `PRODUCER_MODEL` (default `claude-opus-5`) and
  `PRODUCER_EFFORT` (default `medium`, which keeps the chat responsive; use `high` for complex
  arrangement requests). Server-side refusal fallback is enabled (`fallbacks: "default"`).

## Layout

```
backend/app/
  main.py        FastAPI routes (REST + NDJSON streaming for the producer)
  studio.py      service layer used by both the UI and the AI tools
  analysis.py    librosa: tempo, beats, key, qenet, sections, energy envelopes
  stems.py       Demucs separation (MPS → CPU fallback)
  dsp.py         operation registry + validation (pedalboard / Rubber Band)
  generators.py  drum sequencer, song-drum-kit harvesting, synth voices
  traditions.py  scales, qenet, rhythm & tradition knowledge for the producer
  producer.py    tool schemas, system prompt, agent loop
  store.py       per-project JSON + audio files in backend/data/projects/
frontend/src/
  App.tsx        state, playback wiring, timeline autosave, keyboard shortcuts
  audio.ts       Web Audio engine (synced stems, loops, arrangement scheduling) + waveform peaks
  components/    SourceView, Timeline, SampleEditor, ProducerPanel, Browser, Shell (top bar, transport, mixer)
```

## Honest limitations

- **There is no dedicated "strings" or "traditional instruments" stem.** No open model separates
  those yet. Bowed strings, horns, washint and masinko mostly land in *Strings, Horns &
  Traditional* (Demucs `other`). Krar and other plucked instruments split between
  *Guitar/Plucked* and *other*. The producer knows this and checks stem energy before chopping.
- Qenet detection uses a 12-tone chroma, and real performances bend intervals. Treat it as a hint
  (the UI says "fit", not "is").
- Section boundaries come from feature clustering and heuristic labels. Ask the producer to
  "label the sections" for semantic names.
- Arrangement clips don't auto-stretch when you change the project tempo. Stretch samples to the
  new BPM in the editor, or ask the producer to.

## Sample clearance

Being able to sample a recording isn't permission to release it. An old recording can still carry
rights in both the **composition** and the **sound recording**. Private experimentation and
learning are fine. Before commercially releasing a track that contains an identifiable sample,
work out the rights and clear them. The export menu shows this note, and the producer mentions it
once if you talk about releasing a track.

## Roadmap (after v1)

Piano roll and MIDI instruments · step drum sequencer UI · effects rack with automation ·
mastering chain · chord detection · clip time-stretch that follows the project tempo · generated
instruments · plugin hosting · recording.
