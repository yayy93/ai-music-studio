import { useState } from 'react'
import type { Meta, Project, Sample } from '../api'
import { fmtTime, sampleDuration, stemLabel } from '../api'
import type { LaneState } from './SourceView'
import { STEM_COLORS } from './SourceView'

type Props = {
  project: Project
  meta: Meta | null
  laneState: LaneState
  setLaneState: (s: LaneState) => void
  openSampleId: string | null
  onOpenSample: (id: string) => void
  onPreviewSample: (s: Sample) => void
  onSeparate: () => void
  onGenerateDrums: (style: string, kit: string) => Promise<void>
}

export function Browser({ project, meta, laneState, setLaneState, openSampleId, onOpenSample, onPreviewSample, onSeparate, onGenerateDrums }: Props) {
  const [style, setStyle] = useState('boom_bap')
  const [kit, setKit] = useState('synth')
  const [busy, setBusy] = useState(false)
  const lanes = ['mix', ...project.stems.items.map((i) => i.name)]
  const children = new Map<string, Sample[]>()
  const roots: Sample[] = []
  const ids = new Set(project.samples.map((s) => s.id))
  project.samples.forEach((s) => {
    if (s.parent_id && ids.has(s.parent_id)) children.set(s.parent_id, [...(children.get(s.parent_id) ?? []), s])
    else roots.push(s)
  })

  const renderSample = (s: Sample, depth = 0) => (
    <div key={s.id}>
      <div
        className={`sample-item ${openSampleId === s.id ? 'active' : ''}`}
        draggable
        onDragStart={(e) => {
          e.dataTransfer.setData('application/x-sample-id', s.id)
          e.dataTransfer.effectAllowed = 'copy'
        }}
        onClick={() => onOpenSample(s.id)}
        title={`${s.name}${s.notes ? `\n${s.notes}` : ''}\nDrag onto the arrangement`}
      >
        <span className="swatch" style={{ background: s.color }} />
        <div style={{ flex: 1, minWidth: 0 }}>
          <div className="name">{s.created_by === 'ai' && <span className="ai-badge">✦ </span>}{s.name}</div>
          <div className="meta">
            {s.source.type === 'region' ? `${stemLabel(project, s.source.stem)} · ${fmtTime(s.source.start)}` : s.source.kind}
            {' · '}{sampleDuration(s).toFixed(1)}s{s.ops.length ? ` · ${s.ops.length} op${s.ops.length > 1 ? 's' : ''}` : ''}
          </div>
        </div>
        <button className="btn sm ghost icon" onClick={(e) => { e.stopPropagation(); onPreviewSample(s) }} title="Preview">▶</button>
      </div>
      {children.get(s.id) && <div className="sample-children">{children.get(s.id)!.map((c) => renderSample(c, depth + 1))}</div>}
    </div>
  )

  return (
    <aside className="left">
      <div className="panel-title">Browser</div>
      <div className="browser-scroll">
        <div className="browser-group">
          <h4>Stems {project.stems.state === 'done' && <span className="faint" style={{ letterSpacing: 0, textTransform: 'none' }}>· {project.stems.model}</span>}</h4>
          {lanes.map((lane) => {
            const st = laneState[lane] ?? { solo: false, mute: false }
            return (
              <div key={lane} className="stem-row">
                <span className="stem-dot" style={{ background: STEM_COLORS[lane] }} />
                <span className="name">{stemLabel(project, lane)}</span>
                <button className={`toggle solo ${st.solo ? 'on' : ''}`} onClick={() => setLaneState({ ...laneState, [lane]: { ...st, solo: !st.solo } })}>S</button>
                <button className={`toggle mute ${st.mute ? 'on' : ''}`} onClick={() => setLaneState({ ...laneState, [lane]: { ...st, mute: !st.mute } })}>M</button>
              </div>
            )
          })}
          {project.stems.state === 'none' && (
            <button className="btn primary sm" style={{ width: '100%', marginTop: 6 }} onClick={onSeparate}>Separate stems</button>
          )}
          {project.stems.state === 'running' && (
            <div className="col" style={{ gap: 4, padding: '6px 6px 0' }}>
              <span className="faint">Demucs… {Math.round(project.stems.progress * 100)}%</span>
              <div className="progress"><div style={{ width: `${project.stems.progress * 100}%` }} /></div>
            </div>
          )}
          {project.stems.state === 'error' && (
            <div className="empty-hint" style={{ color: 'var(--danger)' }}>
              {project.stems.error} <button className="btn sm" onClick={onSeparate}>Retry</button>
            </div>
          )}
        </div>

        <div className="browser-group">
          <h4>Samples <span className="faint">{project.samples.length}</span></h4>
          {roots.length === 0 && (
            <div className="empty-hint">Drag across a waveform to select, then “+ Sample” — or ask the producer for chops.</div>
          )}
          {roots.slice().reverse().map((s) => renderSample(s))}
        </div>

        <div className="browser-group">
          <h4>Drum generator</h4>
          <div className="col" style={{ gap: 6, padding: '0 4px' }}>
            <select className="field" value={style} onChange={(e) => setStyle(e.target.value)} title={meta?.drum_styles[style]}>
              {Object.keys(meta?.drum_styles ?? { boom_bap: '' }).map((k) => <option key={k} value={k}>{k.replace(/_/g, ' ')}</option>)}
            </select>
            <div className="faint" style={{ fontSize: 11 }}>{meta?.drum_styles[style]}</div>
            <select className="field" value={kit} onChange={(e) => setKit(e.target.value)}>
              <option value="synth">Synth kit</option>
              <option value="song_drums" disabled={project.stems.state !== 'done'}>Kit from the song’s drum stem</option>
            </select>
            <button className="btn sm" disabled={busy} onClick={async () => {
              setBusy(true)
              await onGenerateDrums(style, kit)
              setBusy(false)
            }}>{busy && <span className="spin" />}4 bars @ {project.timeline.bpm} BPM</button>
          </div>
        </div>
      </div>
    </aside>
  )
}
