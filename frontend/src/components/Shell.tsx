import { useEffect, useRef, useState } from 'react'
import type { ExportEntry, Project, Timeline, Track } from '../api'
import { api, fmtTime } from '../api'

export function Logo() {
  return (
    <svg width="22" height="22" viewBox="0 0 32 32" aria-hidden>
      <rect width="32" height="32" rx="7" fill="#1d2029" />
      <path d="M5 16h3l2-7 3 14 3-18 3 20 3-13 2 4h3" fill="none" stroke="#f5a524" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  )
}

// ---------------------------------------------------------------- import screen

export function ImportScreen({ onImport, onOpen, busy }: { onImport: (f: File) => void; onOpen: (id: string) => void; busy: boolean }) {
  const [over, setOver] = useState(false)
  const [projects, setProjects] = useState<{ id: string; name: string; updated_at: number }[]>([])
  const inputRef = useRef<HTMLInputElement>(null)
  useEffect(() => {
    api.listProjects().then(setProjects).catch(() => {})
  }, [])
  return (
    <div className="import-screen">
      <div className="import-card">
        <div className="brand" style={{ fontSize: 15, justifyContent: 'center' }}>
          <Logo /> YONAS <span className="sub">AI MUSIC STUDIO</span>
        </div>
        <div className="pipeline">
          {['Import song', 'Separate stems', 'Discover samples', 'Manipulate', 'Arrange', 'Mix', 'Export'].map((s, i, arr) => (
            <span key={s}>{s}{i < arr.length - 1 && <span className="arrow"> →</span>}</span>
          ))}
        </div>
        <div
          className={`dropzone ${over ? 'over' : ''}`}
          onClick={() => inputRef.current?.click()}
          onDragOver={(e) => { e.preventDefault(); setOver(true) }}
          onDragLeave={() => setOver(false)}
          onDrop={(e) => {
            e.preventDefault()
            setOver(false)
            const f = e.dataTransfer.files[0]
            if (f) onImport(f)
          }}
        >
          {busy ? (
            <div className="col" style={{ alignItems: 'center' }}><span className="spin" style={{ width: 22, height: 22 }} /> Importing…</div>
          ) : (
            <>
              <div style={{ fontSize: 17, fontWeight: 700, marginBottom: 6 }}>Drop a song here</div>
              <div className="muted">MP3 · WAV · FLAC · M4A — analysis starts immediately</div>
            </>
          )}
          <input ref={inputRef} type="file" accept="audio/*,.mp3,.wav,.flac,.m4a,.aiff,.ogg" hidden
            onChange={(e) => e.target.files?.[0] && onImport(e.target.files[0])} />
        </div>
        {projects.length > 0 && (
          <div className="recent">
            <div className="faint" style={{ fontSize: 11, letterSpacing: '0.1em' }}>RECENT PROJECTS</div>
            {projects.slice(0, 8).map((p) => (
              <button key={p.id} onClick={() => onOpen(p.id)}>
                <span>{p.name}</span>
                <span className="faint">{new Date(p.updated_at * 1000).toLocaleString()}</span>
              </button>
            ))}
          </div>
        )}
      </div>
    </div>
  )
}

// ---------------------------------------------------------------- top bar

type TopBarProps = {
  project: Project
  onRename: (name: string) => void
  onNew: () => void
  onSeparate: () => void
  onExport: (fmt: 'wav' | 'mp3') => Promise<ExportEntry | undefined>
}

export function TopBar({ project, onRename, onNew, onSeparate, onExport }: TopBarProps) {
  const [name, setName] = useState(project.name)
  const [menu, setMenu] = useState(false)
  const [exporting, setExporting] = useState<string | null>(null)
  useEffect(() => setName(project.name), [project.name])
  const last = project.exports[project.exports.length - 1]
  const hasClips = project.timeline.tracks.some((t) => t.clips.length)

  return (
    <header className="topbar">
      <div className="brand"><Logo /> YONAS <span className="sub">AI MUSIC STUDIO</span></div>
      <span className="faint">/</span>
      <input className="project-name" value={name} onChange={(e) => setName(e.target.value)}
        onBlur={() => name.trim() && name !== project.name && onRename(name.trim())}
        onKeyDown={(e) => { e.stopPropagation(); if (e.key === 'Enter') (e.target as HTMLInputElement).blur() }} />
      <button className="btn sm" onClick={onNew}>Open / Import…</button>
      <div className="spacer" />
      {project.stems.state === 'none' && <button className="btn sm primary" onClick={onSeparate}>Separate stems</button>}
      {project.stems.state === 'running' && (
        <span className="status-pill"><span className="spin" /> Stems {Math.round(project.stems.progress * 100)}%</span>
      )}
      {project.stems.state === 'done' && <span className="status-pill">● {project.stems.items.length} stems</span>}
      <div style={{ position: 'relative' }}>
        <button className="btn sm" onClick={() => setMenu((m) => !m)}>Export ▾</button>
        {menu && (
          <div className="menu" onMouseLeave={() => setMenu(false)}>
            <div className="note">Renders the arrangement (mute/solo, gain, pan) through a master limiter.</div>
            <div className="row">
              {(['wav', 'mp3'] as const).map((fmt) => (
                <button key={fmt} className="btn sm primary" style={{ flex: 1 }} disabled={!hasClips || !!exporting}
                  onClick={async () => {
                    setExporting(fmt)
                    const entry = await onExport(fmt)
                    setExporting(null)
                    if (entry) window.open(entry.url, '_blank')
                  }}>
                  {exporting === fmt && <span className="spin" />}{fmt.toUpperCase()}
                </button>
              ))}
            </div>
            {!hasClips && <div className="note">Add clips to the arrangement first.</div>}
            {last && <a className="note" href={last.url} target="_blank" rel="noreferrer">Last export: {last.file} ({fmtTime(last.duration, 0)})</a>}
            <div className="note" style={{ borderTop: '1px solid var(--border)', paddingTop: 6 }}>
              <b>Sample clearance:</b> being able to sample a recording isn’t permission to release it. Before commercially
              releasing a track with an identifiable sample, check the rights to both the composition and the sound recording.
            </div>
          </div>
        )}
      </div>
    </header>
  )
}

// ---------------------------------------------------------------- transport

type TransportProps = {
  project: Project
  mode: 'source' | 'arrangement'
  setMode: (m: 'source' | 'arrangement') => void
  playing: boolean
  onPlay: () => void
  onStop: () => void
  position: () => number
  loop: boolean
  setLoop: (v: boolean) => void
  volume: number
  setVolume: (v: number) => void
  setBpm: (bpm: number) => void
}

export function Transport(p: TransportProps) {
  const timeRef = useRef<HTMLDivElement>(null)
  const [bpm, setBpmText] = useState(String(p.project.timeline.bpm))
  useEffect(() => setBpmText(String(p.project.timeline.bpm)), [p.project.timeline.bpm])

  useEffect(() => {
    let raf = 0
    const tick = () => {
      if (timeRef.current) {
        const t = p.position()
        if (p.mode === 'arrangement') {
          const beats = t / (60 / p.project.timeline.bpm)
          const bar = Math.floor(beats / 4) + 1
          const beat = Math.floor(beats % 4) + 1
          timeRef.current.textContent = `${String(bar).padStart(3, ' ')}.${beat} · ${fmtTime(t)}`
        } else timeRef.current.textContent = fmtTime(t, 2)
      }
      raf = requestAnimationFrame(tick)
    }
    raf = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(raf)
  })

  const a = p.project.analysis
  return (
    <footer className="transport">
      <button className="play-btn" onClick={p.playing ? p.onStop : p.onPlay} title="Play / stop (Space)">
        {p.playing ? '■' : '▶'}
      </button>
      <div className="time-display" ref={timeRef}>0:00.00</div>
      <div className="seg" title="What the transport plays">
        <button className={p.mode === 'source' ? 'on' : ''} onClick={() => p.setMode('source')}>Source</button>
        <button className={p.mode === 'arrangement' ? 'on' : ''} onClick={() => p.setMode('arrangement')}>Arrangement</button>
      </div>
      {p.mode === 'source' && (
        <label className="row muted" style={{ gap: 5 }} title="Loop the selected region">
          <input type="checkbox" checked={p.loop} onChange={(e) => p.setLoop(e.target.checked)} /> Loop selection
        </label>
      )}
      <div className="spacer" />
      {a && <span className="muted">Song <b className="mono" style={{ color: 'var(--text)' }}>{a.bpm.toFixed(1)}</b> BPM · {a.key.label}</span>}
      <label className="row muted" style={{ gap: 6 }}>
        Project BPM
        <input className="field mono" style={{ width: 70 }} value={bpm} onChange={(e) => setBpmText(e.target.value)}
          onKeyDown={(e) => { e.stopPropagation(); if (e.key === 'Enter') (e.target as HTMLInputElement).blur() }}
          onBlur={() => {
            const v = parseFloat(bpm)
            if (v >= 30 && v <= 300 && v !== p.project.timeline.bpm) p.setBpm(v)
            else setBpmText(String(p.project.timeline.bpm))
          }} />
      </label>
      <label className="row muted" style={{ gap: 6 }}>
        Vol
        <input type="range" min={0} max={1.2} step={0.01} value={p.volume} onChange={(e) => p.setVolume(+e.target.value)} style={{ width: 90 }} />
      </label>
    </footer>
  )
}

// ---------------------------------------------------------------- mixer

export function Mixer({ timeline, updateTimeline }: { timeline: Timeline; updateTimeline: (fn: (tl: Timeline) => Timeline) => void }) {
  const set = (id: string, patch: Partial<Track>) =>
    updateTimeline((cur) => ({ ...cur, tracks: cur.tracks.map((t) => (t.id === id ? { ...t, ...patch } : t)) }))
  return (
    <div className="mixer">
      {timeline.tracks.map((t) => (
        <div key={t.id} className="strip">
          <div className="color-bar" style={{ background: t.color }} />
          <div className="strip-name" title={t.name}>{t.name}</div>
          <input className="fader" type="range" min={-30} max={6} step={0.5} value={t.gain_db}
            onChange={(e) => set(t.id, { gain_db: +e.target.value })} />
          <span className="mono faint" style={{ fontSize: 11 }}>{t.gain_db > 0 ? '+' : ''}{t.gain_db.toFixed(1)}</span>
          <input type="range" min={-1} max={1} step={0.05} value={t.pan} style={{ width: 54 }} title={`Pan ${t.pan}`}
            onChange={(e) => set(t.id, { pan: +e.target.value })} onDoubleClick={() => set(t.id, { pan: 0 })} />
          <span className="faint" style={{ fontSize: 10 }}>{t.pan === 0 ? 'C' : t.pan < 0 ? `L${Math.round(-t.pan * 100)}` : `R${Math.round(t.pan * 100)}`}</span>
          <div className="row" style={{ gap: 3 }}>
            <button className={`toggle solo ${t.solo ? 'on' : ''}`} onClick={() => set(t.id, { solo: !t.solo })}>S</button>
            <button className={`toggle mute ${t.mute ? 'on' : ''}`} onClick={() => set(t.id, { mute: !t.mute })}>M</button>
          </div>
          <span className="faint" style={{ fontSize: 10 }}>{t.clips.length} clips</span>
        </div>
      ))}
      <div className="strip" style={{ borderColor: '#f5a52455' }}>
        <div className="color-bar" style={{ background: 'var(--accent)' }} />
        <div className="strip-name">Master</div>
        <div className="faint" style={{ fontSize: 10.5, textAlign: 'center', lineHeight: 1.4, marginTop: 20 }}>Limiter<br />−1 dBTP<br />on export</div>
      </div>
    </div>
  )
}
