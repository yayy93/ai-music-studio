import { useEffect, useRef, useState } from 'react'
import type { Clip, Project, Sample, Timeline as TL, Track } from '../api'
import { sampleDuration, urls } from '../api'
import { drawPeaks, engine } from '../audio'

const HEAD = 150

type Props = {
  project: Project
  updateTimeline: (fn: (tl: TL) => TL) => void
  onOpenSample: (sid: string) => void
  selectedClipId: string | null
  setSelectedClipId: (id: string | null) => void
  cursorBeat: number
  setCursorBeat: (b: number) => void
}

let clipCounter = 0
const newClipId = () => `clip_local${Date.now().toString(16)}${(clipCounter++).toString(16)}`

export function Timeline({ project, updateTimeline, onOpenSample, selectedClipId, setSelectedClipId, cursorBeat, setCursorBeat }: Props) {
  const tl = project.timeline
  const beatSec = 60 / tl.bpm
  const [ppb, setPpb] = useState(22) // pixels per beat
  const [dropTrack, setDropTrack] = useState<string | null>(null)
  const scrollRef = useRef<HTMLDivElement>(null)
  const playheadRef = useRef<HTMLDivElement>(null)
  const samples = new Map(project.samples.map((s) => [s.id, s]))

  const contentBeats = Math.max(
    64,
    ...tl.tracks.flatMap((t) => t.clips.filter((c) => samples.has(c.sample_id)).map((c) => c.start_beat + sampleDuration(samples.get(c.sample_id)!) / beatSec))
      .map((b) => Math.ceil(b / 16) * 16 + 16),
  )
  const widthPx = contentBeats * ppb

  useEffect(() => {
    let raf = 0
    const tick = () => {
      const el = playheadRef.current
      if (el) {
        const beat = engine.mode === 'arrangement' ? engine.position() / beatSec : null
        el.style.display = beat === null ? 'none' : 'block'
        if (beat !== null) el.style.left = `${HEAD + beat * ppb}px`
      }
      raf = requestAnimationFrame(tick)
    }
    raf = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(raf)
  }, [beatSec, ppb])

  const snap = (beat: number, free: boolean) => Math.max(0, free ? Math.round(beat * 4) / 4 : Math.round(beat))

  const beatAt = (clientX: number) => {
    const el = scrollRef.current!
    const rect = el.getBoundingClientRect()
    return (clientX - rect.left + el.scrollLeft - HEAD) / ppb
  }

  const dragClip = (e: React.MouseEvent, track: Track, clip: Clip) => {
    if (e.button !== 0) return
    e.stopPropagation()
    setSelectedClipId(clip.id)
    const startX = e.clientX
    const startY = e.clientY
    const origin = clip.start_beat
    let moved = false
    const move = (ev: MouseEvent) => {
      const dx = ev.clientX - startX
      if (!moved && Math.abs(dx) < 3 && Math.abs(ev.clientY - startY) < 3) return
      moved = true
      const newBeat = snap(origin + dx / ppb, ev.shiftKey)
      const overTrack = document.elementsFromPoint(ev.clientX, ev.clientY)
        .map((n) => (n as HTMLElement).dataset?.trackId).find(Boolean)
      updateTimeline((cur) => {
        let moving: Clip | undefined
        const tracks = cur.tracks.map((t) => {
          const found = t.clips.find((c) => c.id === clip.id)
          if (found) moving = found
          return found ? { ...t, clips: t.clips.filter((c) => c.id !== clip.id) } : t
        })
        if (!moving) return cur
        const targetId = overTrack ?? cur.tracks.find((t) => t.clips.some((c) => c.id === clip.id))?.id ?? track.id
        return {
          ...cur,
          tracks: tracks.map((t) => (t.id === targetId ? { ...t, clips: [...t.clips, { ...moving!, start_beat: newBeat }] } : t)),
        }
      })
    }
    const up = () => {
      window.removeEventListener('mousemove', move)
      window.removeEventListener('mouseup', up)
    }
    window.addEventListener('mousemove', move)
    window.addEventListener('mouseup', up)
  }

  const onDrop = (e: React.DragEvent, track: Track) => {
    e.preventDefault()
    setDropTrack(null)
    const sid = e.dataTransfer.getData('application/x-sample-id')
    if (!sid) return
    const beat = snap(beatAt(e.clientX), e.shiftKey)
    updateTimeline((cur) => ({
      ...cur,
      tracks: cur.tracks.map((t) => (t.id === track.id ? { ...t, clips: [...t.clips, { id: newClipId(), sample_id: sid, start_beat: beat, gain_db: 0 }] } : t)),
    }))
  }

  const setTrack = (id: string, patch: Partial<Track>) =>
    updateTimeline((cur) => ({ ...cur, tracks: cur.tracks.map((t) => (t.id === id ? { ...t, ...patch } : t)) }))

  const addTrack = () =>
    updateTimeline((cur) => ({
      ...cur,
      tracks: [...cur.tracks, { id: `trk_local${Date.now().toString(16)}`, name: `Track ${cur.tracks.length + 1}`, color: '#7b61ff', gain_db: 0, pan: 0, mute: false, solo: false, clips: [] }],
    }))

  const bars = Math.ceil(contentBeats / tl.beats_per_bar)
  const barStep = ppb * tl.beats_per_bar < 28 ? 4 : 1

  return (
    <div className="timeline">
      <div className="view-toolbar">
        <span className="panel-title" style={{ border: 'none', padding: 0, height: 'auto', background: 'none' }}>Arrangement</span>
        <span className="chip">Tempo <b className="mono">{tl.bpm}</b></span>
        <span className="faint">Drag samples from the browser onto a track · Shift = ¼-beat snap · Del removes · double-click opens editor</span>
        <div className="spacer" />
        <button className="btn sm" onClick={addTrack}>+ Track</button>
        <button className="btn sm icon" onClick={() => setPpb((p) => Math.max(4, p / 1.4))}>−</button>
        <button className="btn sm icon" onClick={() => setPpb((p) => Math.min(160, p * 1.4))}>+</button>
      </div>
      <div className="tl-scroll" ref={scrollRef}>
        <div className="tl-inner" style={{ width: HEAD + widthPx }}>
          <div className="tl-ruler">
            <div className="tl-corner" />
            <div className="tl-bars" onMouseDown={(e) => setCursorBeat(snap(beatAt(e.clientX), true))}>
              {Array.from({ length: Math.ceil(bars / barStep) }, (_, i) => i * barStep).map((b) => (
                <div key={b} className="bar-num" style={{ left: b * tl.beats_per_bar * ppb }}>{b + 1}</div>
              ))}
            </div>
          </div>
          {tl.tracks.map((track) => (
            <div key={track.id} className="tl-track">
              <div className="tl-track-head" style={{ borderLeft: `3px solid ${track.color}` }}>
                <input className="track-name" value={track.name} onChange={(e) => setTrack(track.id, { name: e.target.value })} />
                <div className="row" style={{ gap: 4 }}>
                  <button className={`toggle solo ${track.solo ? 'on' : ''}`} onClick={() => setTrack(track.id, { solo: !track.solo })}>S</button>
                  <button className={`toggle mute ${track.mute ? 'on' : ''}`} onClick={() => setTrack(track.id, { mute: !track.mute })}>M</button>
                  <input type="range" min={-30} max={6} step={0.5} value={track.gain_db} style={{ width: 70 }}
                    title={`${track.gain_db} dB`} onChange={(e) => setTrack(track.id, { gain_db: +e.target.value })} />
                </div>
              </div>
              <div
                className={`tl-lane ${dropTrack === track.id ? 'drop' : ''}`}
                data-track-id={track.id}
                onDragOver={(e) => {
                  if (e.dataTransfer.types.includes('application/x-sample-id')) {
                    e.preventDefault()
                    setDropTrack(track.id)
                  }
                }}
                onDragLeave={() => setDropTrack(null)}
                onDrop={(e) => onDrop(e, track)}
                onMouseDown={(e) => {
                  setSelectedClipId(null)
                  setCursorBeat(snap(beatAt(e.clientX), true))
                }}
              >
                {Array.from({ length: bars }, (_, b) => (
                  <div key={b} className="grid-line" style={{ left: b * tl.beats_per_bar * ppb, background: b % 4 === 0 ? '#ffffff14' : '#ffffff08' }} />
                ))}
                {track.clips.map((clip) => {
                  const sample = samples.get(clip.sample_id)
                  if (!sample) return null
                  return (
                    <ClipView key={clip.id} pid={project.id} sample={sample} clip={clip} left={clip.start_beat * ppb}
                      width={Math.max(6, (sampleDuration(sample) / beatSec) * ppb)} selected={selectedClipId === clip.id}
                      muted={track.mute} onMouseDown={(e) => dragClip(e, track, clip)} onDoubleClick={() => onOpenSample(sample.id)} />
                  )
                })}
              </div>
            </div>
          ))}
          <div className="overlay cursor-line" style={{ left: HEAD + cursorBeat * ppb }} />
          <div ref={playheadRef} className="overlay playhead" style={{ display: 'none' }} />
        </div>
      </div>
    </div>
  )
}

function ClipView(props: { pid: string; sample: Sample; clip: Clip; left: number; width: number; selected: boolean; muted: boolean
  onMouseDown: (e: React.MouseEvent) => void; onDoubleClick: () => void }) {
  const { sample } = props
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const url = urls.sample(props.pid, sample)
  const [ready, setReady] = useState(!!engine.peaksIfReady(url))
  useEffect(() => {
    let alive = true
    engine.getPeaks(url).then(() => alive && setReady(true)).catch(() => {})
    return () => {
      alive = false
    }
  }, [url])
  useEffect(() => {
    const p = engine.peaksIfReady(url)
    if (canvasRef.current && p) drawPeaks(canvasRef.current, p, 0, p.duration, '#0008', 1.2)
  }, [ready, url, props.width])
  return (
    <div
      className={`clip ${props.selected ? 'selected' : ''}`}
      style={{ left: props.left, width: props.width, background: sample.color, opacity: props.muted ? 0.4 : 1 }}
      onMouseDown={props.onMouseDown}
      onDoubleClick={props.onDoubleClick}
      title={sample.name}
    >
      <div className="clip-name">{sample.created_by === 'ai' ? '✦ ' : ''}{sample.name}</div>
      <canvas ref={canvasRef} />
    </div>
  )
}
