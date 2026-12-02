import { useEffect, useRef, useState } from 'react'
import type { Op, Project, Sample } from '../api'
import { api, describeOp, fmtTime, sampleDuration, stemLabel, urls } from '../api'
import { drawPeaks, engine } from '../audio'
import { STEM_COLORS } from './SourceView'

type Props = {
  project: Project
  sample: Sample
  onClose: () => void
  onChanged: (focusSampleId?: string) => Promise<void> | void
  onError: (msg: string) => void
  onAskAI: (sample: Sample) => void
}

export function SampleEditor({ project, sample, onClose, onChanged, onError, onAskAI }: Props) {
  const pid = project.id
  const url = urls.sample(pid, sample)
  const [busy, setBusy] = useState<string | null>(null)
  const [inPlace, setInPlace] = useState(false)
  const [loopPreview, setLoopPreview] = useState(true)
  const [name, setName] = useState(sample.name)
  const [semis, setSemis] = useState(-3)
  const [targetBpm, setTargetBpm] = useState(project.timeline.bpm)
  const [track, setTrack] = useState(project.timeline.tracks.find((t) => t.name === 'Sample')?.id ?? project.timeline.tracks[0]?.id)
  const [bar, setBar] = useState(1)
  const [, tick] = useState(0)
  const waveRef = useRef<HTMLCanvasElement>(null)
  const [playing, setPlaying] = useState(false)

  useEffect(() => setName(sample.name), [sample.id, sample.name])
  useEffect(() => engine.onChange(() => setPlaying(engine.playing && engine.currentSampleUrl === url)), [url])

  useEffect(() => {
    let alive = true
    engine.getPeaks(url).then(() => alive && tick((n) => n + 1)).catch((e) => onError(String(e.message ?? e)))
    return () => {
      alive = false
    }
  }, [url, onError])

  useEffect(() => {
    const p = engine.peaksIfReady(url)
    if (waveRef.current) drawPeaks(waveRef.current, p, 0, p?.duration ?? 1, sample.color, 1)
  })

  const songBpm = project.analysis?.bpm
  const lineage: Sample[] = []
  let parent = sample.parent_id ? project.samples.find((s) => s.id === sample.parent_id) : undefined
  while (parent) {
    lineage.unshift(parent)
    parent = parent.parent_id ? project.samples.find((s) => s.id === parent!.parent_id) : undefined
  }

  // Tempo the sample is currently at: generated parts know theirs; region samples start at song BPM
  // and follow any stretch operations in the chain.
  const currentBpm = (() => {
    let bpm = sample.source.type === 'generated' ? Number(sample.source.meta.bpm) : songBpm
    for (const op of sample.ops) {
      if (op.op === 'time_stretch' && op.target_bpm) bpm = Number(op.target_bpm)
      else if (op.op === 'time_stretch' && op.speed && bpm) bpm = bpm * Number(op.speed)
      else if (op.op === 'fit_to_bars') bpm = Number(op.bpm)
      else if (op.op === 'varispeed' && bpm) bpm = bpm * Math.pow(2, Number(op.semitones) / 12)
    }
    return bpm
  })()

  const run = async (label: string, ops: Op[]) => {
    setBusy(label)
    try {
      const result = await api.process(pid, sample.id, ops, inPlace ? 'in_place' : 'variant')
      await onChanged(result.id)
    } catch (e) {
      onError((e as Error).message)
    } finally {
      setBusy(null)
    }
  }

  const patch = async (label: string, body: Parameters<typeof api.updateSample>[2]) => {
    setBusy(label)
    try {
      await api.updateSample(pid, sample.id, body)
      await onChanged(sample.id)
    } catch (e) {
      onError((e as Error).message)
    } finally {
      setBusy(null)
    }
  }

  const togglePlay = () => {
    if (playing) engine.stop()
    else engine.playSample(url, loopPreview).catch((e) => onError(String(e)))
  }

  const bpm = project.timeline.bpm
  const dur = sampleDuration(sample)
  const Q = (label: string, ops: Op[], title?: string) => (
    <button key={label} className="btn sm" disabled={!!busy} title={title} onClick={() => run(label, ops)}>
      {busy === label ? <span className="spin" /> : null}{label}
    </button>
  )

  return (
    <div className="editor">
      <div className="editor-head">
        <span className="swatch" style={{ width: 10, height: 22, borderRadius: 3, background: sample.color }} />
        <input className="name" value={name} onChange={(e) => setName(e.target.value)}
          onBlur={() => name.trim() && name !== sample.name && patch('rename', { name: name.trim() })}
          onKeyDown={(e) => e.key === 'Enter' && (e.target as HTMLInputElement).blur()} />
        {sample.created_by === 'ai' && <span className="chip ai">✦ made by producer</span>}
        <span className="muted mono">{dur.toFixed(2)}s · {(dur / ((4 * 60) / bpm)).toFixed(2)} bars @ {bpm}</span>
        {currentBpm && <span className="chip">at <b className="mono">{currentBpm.toFixed(1)}</b> BPM</span>}
        <div className="spacer" />
        <button className="btn ai sm" onClick={() => onAskAI(sample)}>✦ Ask producer</button>
        <a className="btn sm" href={urls.sampleDownload(pid, sample)}>⤓ WAV</a>
        <button className="btn sm danger" onClick={async () => {
          if (!confirm(`Delete “${sample.name}” and its clips?`)) return
          await api.deleteSample(pid, sample.id).catch((e) => onError(e.message))
          engine.stop()
          onClose()
          onChanged()
        }}>Delete</button>
        <button className="btn sm ghost icon" onClick={onClose} title="Close (Esc)">✕</button>
      </div>

      <div className="editor-body">
        <div className="editor-main">
          <div className="row">
            <button className="play-btn" onClick={togglePlay} title="Preview">{playing ? '■' : '▶'}</button>
            <label className="row muted" style={{ gap: 4 }}>
              <input type="checkbox" checked={loopPreview} onChange={(e) => setLoopPreview(e.target.checked)} /> loop preview
            </label>
            <div className="spacer" />
            {lineage.length > 0 && (
              <span className="faint">Lineage: {lineage.map((l) => l.name).join(' → ')} → <b className="muted">this</b></span>
            )}
          </div>
          <div className="wave-box"><canvas ref={waveRef} /></div>

          {sample.source.type === 'region' ? (
            <RegionTrimmer project={project} sample={sample} busy={!!busy}
              onCommit={(start, end) => patch('trim', { start, end })} />
          ) : (
            <div className="muted">
              Generated {sample.source.kind}: {Object.entries(sample.source.meta)
                .filter(([k]) => !['pattern', 'notes'].includes(k))
                .map(([k, v]) => `${k} ${v}`).join(' · ')}
            </div>
          )}

          <div>
            <div className="tool-group"><h5>Operation chain (non-destructive — original audio untouched)</h5></div>
            <div className="op-chain">
              <span className="chip">{sample.source.type === 'region'
                ? `${stemLabel(project, sample.source.stem)} ${fmtTime(sample.source.start, 2)}–${fmtTime(sample.source.end, 2)}`
                : `generated ${sample.source.kind}`}</span>
              {sample.ops.map((op, i) => (
                <span key={i} className="op-chip">
                  <span className="faint mono">{i + 1}</span> {describeOp(op)}
                  <button title="Remove this step" disabled={!!busy} onClick={() => patch(`rm${i}`, { remove_op_indices: [i] })}>×</button>
                </span>
              ))}
              {sample.ops.length === 0 && <span className="faint">no operations yet</span>}
            </div>
            {sample.notes && <div className="faint" style={{ marginTop: 6 }}>{sample.notes}</div>}
          </div>

          <div className="row" style={{ marginTop: 'auto', paddingTop: 6, borderTop: '1px solid var(--border)' }}>
            <span className="muted">Place on</span>
            <select className="field" value={track} onChange={(e) => setTrack(e.target.value)}>
              {project.timeline.tracks.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
            </select>
            <span className="muted">at bar</span>
            <input className="field mono" type="number" min={1} value={bar} style={{ width: 64 }} onChange={(e) => setBar(Math.max(1, +e.target.value))} />
            <button className="btn sm primary" onClick={async () => {
              try {
                await api.addClips(pid, [{ sample_id: sample.id, track: track!, start_bar: bar }])
                await onChanged(sample.id)
              } catch (e) {
                onError((e as Error).message)
              }
            }}>Add to arrangement</button>
          </div>
        </div>

        <div className="editor-side">
          <label className="row muted" style={{ gap: 6 }} title="Variants keep the original sample; in-place appends to this sample's chain">
            <input type="checkbox" checked={inPlace} onChange={(e) => setInPlace(e.target.checked)} />
            Apply in place (default: create a variant)
          </label>

          <div className="tool-group">
            <h5>Pitch</h5>
            <div className="grid">
              {[-12, -5, -3, -1, 1, 3, 5, 12].map((s) => Q(`${s > 0 ? '+' : ''}${s}`, [{ op: 'pitch_shift', semitones: s }], 'Pitch shift, tempo kept'))}
            </div>
            <div className="row" style={{ marginTop: 6 }}>
              <input className="field mono" type="number" value={semis} step={0.5} style={{ width: 64 }} onChange={(e) => setSemis(+e.target.value)} />
              {Q('Pitch', [{ op: 'pitch_shift', semitones: semis }])}
              {Q('Varispeed', [{ op: 'varispeed', semitones: semis }], 'Tape-style: pitch and speed change together')}
            </div>
          </div>

          <div className="tool-group">
            <h5>Time</h5>
            <div className="row">
              <input className="field mono" type="number" value={targetBpm} style={{ width: 70 }} onChange={(e) => setTargetBpm(+e.target.value)} />
              <button className="btn sm" disabled={!!busy || !currentBpm} title={currentBpm ? `From ${currentBpm.toFixed(1)} BPM` : 'Unknown source tempo'}
                onClick={() => run('stretch', [{ op: 'time_stretch', source_bpm: currentBpm!, target_bpm: targetBpm }])}>
                {busy === 'stretch' && <span className="spin" />}Stretch to BPM
              </button>
            </div>
            <div className="grid" style={{ marginTop: 6 }}>
              {[1, 2, 4, 8].map((b) => Q(`Fit ${b} bar${b > 1 ? 's' : ''}`, [{ op: 'fit_to_bars', bars: b, bpm }], `Stretch to exactly ${b} bars at ${bpm} BPM`))}
              {Q('Loop ×2', [{ op: 'loop', times: 2 }])}
              {Q('Loop to 8 bars', [{ op: 'loop', bars: 8, bpm }])}
              {Q('Reverse', [{ op: 'reverse' }])}
            </div>
          </div>

          <div className="tool-group">
            <h5>Shape & tone</h5>
            <div className="grid">
              {Q('Fade', [{ op: 'fade', fade_in: 0.01, fade_out: 0.08 }])}
              {Q('Normalize', [{ op: 'normalize', peak_db: -1 }])}
              {Q('Darker', [{ op: 'tone', amount: -0.5 }])}
              {Q('Brighter', [{ op: 'tone', amount: 0.4 }])}
              {Q('Lo-fi', [{ op: 'bitcrush', bit_depth: 11 }, { op: 'filter', type: 'lowpass', cutoff_hz: 4200, resonance: 0.1 }, { op: 'saturate', drive_db: 8, mix: 0.6 }])}
              {Q('Low cut', [{ op: 'filter', type: 'highpass', cutoff_hz: 250, resonance: 0.1 }])}
              {Q('High cut', [{ op: 'filter', type: 'lowpass', cutoff_hz: 2200, resonance: 0.15 }])}
              {Q('Mono', [{ op: 'mono' }])}
            </div>
          </div>

          <div className="tool-group">
            <h5>Effects</h5>
            <div className="grid">
              {Q('Reverb', [{ op: 'reverb', room_size: 0.6, wet: 0.25 }])}
              {Q('Delay ⅜', [{ op: 'delay', beats: 0.75, bpm, feedback: 0.35, mix: 0.25 }], 'Dotted-eighth delay synced to project tempo')}
              {Q('Chorus', [{ op: 'chorus' }])}
              {Q('Saturate', [{ op: 'saturate', drive_db: 10, mix: 0.7 }])}
              {Q('Compress', [{ op: 'compress', threshold_db: -20, ratio: 4, makeup_db: 3 }])}
            </div>
          </div>
        </div>
      </div>
    </div>
  )
}

function RegionTrimmer({ project, sample, busy, onCommit }: { project: Project; sample: Sample; busy: boolean; onCommit: (s: number, e: number) => void }) {
  const src = sample.source as { stem: string; start: number; end: number }
  const [range, setRange] = useState({ start: src.start, end: src.end })
  useEffect(() => setRange({ start: src.start, end: src.end }), [src.start, src.end])
  const pad = Math.max(1.5, (src.end - src.start) * 0.6)
  const w0 = Math.max(0, src.start - pad)
  const w1 = Math.min(project.source.duration, src.end + pad)
  const boxRef = useRef<HTMLDivElement>(null)
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const stemUrl = urls.stem(project, src.stem)
  const [, tick] = useState(0)

  useEffect(() => {
    let alive = true
    engine.getPeaks(stemUrl).then(() => alive && tick((n) => n + 1)).catch(() => {})
    return () => {
      alive = false
    }
  }, [stemUrl])
  useEffect(() => {
    if (canvasRef.current) drawPeaks(canvasRef.current, engine.peaksIfReady(stemUrl), w0, w1, STEM_COLORS[src.stem] ?? '#aaa', 1.4)
  })

  const pct = (t: number) => `${((t - w0) / (w1 - w0)) * 100}%`
  const drag = (edge: 'start' | 'end') => (e: React.MouseEvent) => {
    e.preventDefault()
    const rect = boxRef.current!.getBoundingClientRect()
    let latest = { ...range }
    const move = (ev: MouseEvent) => {
      const t = w0 + ((ev.clientX - rect.left) / rect.width) * (w1 - w0)
      latest = edge === 'start'
        ? { ...latest, start: Math.min(Math.max(0, t), latest.end - 0.05) }
        : { ...latest, end: Math.max(Math.min(project.source.duration, t), latest.start + 0.05) }
      setRange(latest)
    }
    const up = () => {
      window.removeEventListener('mousemove', move)
      window.removeEventListener('mouseup', up)
      if (latest.start !== src.start || latest.end !== src.end) onCommit(latest.start, latest.end)
    }
    window.addEventListener('mousemove', move)
    window.addEventListener('mouseup', up)
  }

  return (
    <div>
      <div className="row" style={{ marginBottom: 4 }}>
        <span className="faint" style={{ fontSize: 11 }}>SOURCE REGION · {stemLabel(project, src.stem)} · drag the handles to re-trim</span>
        <div className="spacer" />
        <span className="mono muted">{fmtTime(range.start, 2)} – {fmtTime(range.end, 2)}</span>
        {busy && <span className="spin" />}
      </div>
      <div className="region-box" ref={boxRef}>
        <canvas ref={canvasRef} />
        <div className="region-shade" style={{ left: 0, width: pct(range.start) }} />
        <div className="region-shade" style={{ left: pct(range.end), right: 0 }} />
        <div className="handle" style={{ left: pct(range.start) }} onMouseDown={drag('start')} />
        <div className="handle" style={{ left: pct(range.end) }} onMouseDown={drag('end')} />
      </div>
    </div>
  )
}
