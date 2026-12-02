import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import type { Project, Selection } from '../api'
import { fmtTime, stemLabel, urls } from '../api'
import { drawPeaks, engine } from '../audio'

export const STEM_COLORS: Record<string, string> = {
  mix: '#9aa0b0', vocals: '#ef476f', drums: '#f5a524', bass: '#8f7bff',
  guitar: '#06d6a0', piano: '#4cc9f0', other: '#ff8c42',
}
const SECTION_COLORS = ['#f5a524', '#17c3b2', '#ef8fa8', '#a78bfa', '#7dd3fc', '#bef264', '#fdba74']
const HEAD = 150

export type LaneState = Record<string, { solo: boolean; mute: boolean }>

type Props = {
  project: Project
  lanes: string[]
  laneState: LaneState
  setLaneState: (s: LaneState) => void
  selection: Selection | null
  setSelection: (s: Selection | null) => void
  cursor: number
  setCursor: (t: number) => void
  onCreateSample: (s: Selection) => void
  onChops: (s: Selection) => void
  onAskAI: (s: Selection) => void
  onLoopSelection: (s: Selection) => void
}

export function SourceView(props: Props) {
  const { project, lanes, laneState, setLaneState, selection, setSelection, cursor, setCursor } = props
  const duration = project.source.duration
  const lanesRef = useRef<HTMLDivElement>(null)
  const [width, setWidth] = useState(800)
  const [view, setView] = useState<{ start: number; pps: number } | null>(null)
  const [, setPeaksTick] = useState(0)
  const playheadRef = useRef<HTMLDivElement>(null)

  useLayoutEffect(() => {
    const el = lanesRef.current
    if (!el) return
    const ro = new ResizeObserver(() => setWidth(Math.max(200, el.clientWidth - HEAD)))
    ro.observe(el)
    return () => ro.disconnect()
  }, [])

  const fitPps = width / Math.max(1, duration)
  const v = view ?? { start: 0, pps: fitPps }
  const pps = Math.max(fitPps, v.pps)
  const visible = width / pps
  const start = Math.min(Math.max(0, v.start), Math.max(0, duration - visible))
  const end = start + visible
  const xOf = (t: number) => (t - start) * pps
  const tOf = (x: number) => Math.min(duration, Math.max(0, start + x / pps))

  // Load peaks for every lane.
  const laneUrls = lanes.map((l) => urls.stem(project, l))
  useEffect(() => {
    let alive = true
    laneUrls.forEach((u) => engine.getPeaks(u).then(() => alive && setPeaksTick((n) => n + 1)).catch(() => {}))
    return () => {
      alive = false
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [laneUrls.join('|')])

  const canvasRefs = useRef<Record<string, HTMLCanvasElement | null>>({})
  useEffect(() => {
    lanes.forEach((lane, i) => {
      const c = canvasRefs.current[lane]
      if (!c) return
      const st = laneState[lane]
      const anySolo = lanes.some((l) => laneState[l]?.solo)
      const audible = anySolo ? st?.solo : !st?.mute
      drawPeaks(c, engine.peaksIfReady(laneUrls[i]), start, end, audible ? STEM_COLORS[lane] ?? '#aaa' : '#3a3f4b', lane === 'mix' ? 1 : 1.6)
    })
  })

  // Playhead animation.
  useEffect(() => {
    let raf = 0
    const tick = () => {
      const el = playheadRef.current
      if (el) {
        const t = engine.mode === 'source' ? engine.position() : null
        if (t === null || t < start || t > end) el.style.display = 'none'
        else {
          el.style.display = 'block'
          el.style.left = `${HEAD + xOf(t)}px`
        }
      }
      raf = requestAnimationFrame(tick)
    }
    raf = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(raf)
  })

  const zoom = useCallback(
    (factor: number, anchorT?: number) => {
      const anchor = anchorT ?? (selection ? (selection.start + selection.end) / 2 : cursor)
      const newPps = Math.min(4000, Math.max(fitPps, pps * factor))
      const frac = (anchor - start) / visible
      const newVisible = width / newPps
      setView({ pps: newPps, start: anchor - frac * newVisible })
    },
    [selection, cursor, fitPps, pps, start, visible, width],
  )

  // Native non-passive listener so Ctrl/⌘+scroll zooms the waveform instead of the page.
  const rootRef = useRef<HTMLDivElement>(null)
  const wheelRef = useRef<(e: WheelEvent) => void>(() => {})
  wheelRef.current = (e: WheelEvent) => {
    const lanesEl = lanesRef.current
    if (!lanesEl) return
    if (e.ctrlKey || e.metaKey) {
      e.preventDefault()
      const rect = lanesEl.getBoundingClientRect()
      zoom(e.deltaY < 0 ? 1.2 : 1 / 1.2, tOf(e.clientX - rect.left - HEAD))
    } else if (Math.abs(e.deltaX) > Math.abs(e.deltaY) || e.shiftKey) {
      e.preventDefault()
      const d = (e.shiftKey ? e.deltaY : e.deltaX) / pps
      setView({ pps, start: start + d })
    }
  }
  useEffect(() => {
    const el = rootRef.current
    if (!el) return
    const handler = (e: WheelEvent) => wheelRef.current(e)
    el.addEventListener('wheel', handler, { passive: false })
    return () => el.removeEventListener('wheel', handler)
  }, [])

  const beginDrag = (e: React.MouseEvent, lane: string) => {
    if (e.button !== 0) return
    const rect = (e.currentTarget as HTMLElement).getBoundingClientRect()
    const x0 = e.clientX
    const t0 = e.shiftKey && selection ? selection.start : tOf(e.clientX - rect.left)
    let moved = false
    const move = (ev: MouseEvent) => {
      if (Math.abs(ev.clientX - x0) > 3) moved = true
      if (!moved) return
      const t1 = tOf(ev.clientX - rect.left)
      setSelection({ start: Math.min(t0, t1), end: Math.max(t0, t1), stem: lane })
    }
    const up = (ev: MouseEvent) => {
      window.removeEventListener('mousemove', move)
      window.removeEventListener('mouseup', up)
      if (!moved) {
        setCursor(tOf(ev.clientX - rect.left))
        setSelection(null)
      }
    }
    window.addEventListener('mousemove', move)
    window.addEventListener('mouseup', up)
  }

  // Ruler ticks.
  const step = [0.25, 0.5, 1, 2, 5, 10, 15, 30, 60, 120].find((s) => s * pps >= 70) ?? 120
  const ticks: number[] = []
  for (let t = Math.ceil(start / step) * step; t < end; t += step) ticks.push(t)

  const a = project.analysis
  const beatLines: { x: number; down: boolean }[] = []
  if (a && (60 / a.bpm) * pps > 14) {
    a.beats.forEach((b, i) => {
      if (b >= start && b <= end) beatLines.push({ x: xOf(b), down: (i - a.downbeat_offset) % 4 === 0 })
    })
  }

  const toggle = (lane: string, key: 'solo' | 'mute') => {
    const cur = laneState[lane] ?? { solo: false, mute: false }
    setLaneState({ ...laneState, [lane]: { ...cur, [key]: !cur[key] } })
  }

  const sel = selection && selection.end > selection.start ? selection : null

  return (
    <div className="source-view" ref={rootRef}>
      <div className="view-toolbar">
        <span className="panel-title" style={{ border: 'none', padding: 0, height: 'auto', background: 'none' }}>Source</span>
        <span className="muted">{project.source.filename}</span>
        {a && (
          <>
            <span className="chip">BPM <b className="mono">{a.bpm.toFixed(1)}</b></span>
            <span className="chip" title={`Alternatives: ${a.key.alternatives.join(', ')}`}>Key <b>{a.key.label}</b></span>
            <span className="chip ai" title={a.qenet.map((q) => `${q.tonic} ${q.qenet} (${q.fit})`).join('\n')}>
              Qenet fit <b>{a.qenet[0].tonic} {a.qenet[0].qenet.replace('_', ' ')}</b>
            </span>
          </>
        )}
        {project.analysis_status.state === 'running' && <span className="status-pill"><span className="spin" /> analyzing…</span>}
        <div className="spacer" />
        <button className="btn sm icon" title="Zoom out" onClick={() => zoom(0.66)}>−</button>
        <button className="btn sm icon" title="Zoom in (⌘/Ctrl + scroll)" onClick={() => zoom(1.5)}>+</button>
        <button className="btn sm" onClick={() => setView(null)}>Fit</button>
      </div>

      <div className="ruler">
        <div className="lane-head"><span className="faint" style={{ fontSize: 10.5 }}>SECTIONS / TIME</span></div>
        <div
          className="ruler-body"
          onMouseDown={(e) => {
            const rect = e.currentTarget.getBoundingClientRect()
            setCursor(tOf(e.clientX - rect.left))
          }}
        >
          {a?.sections.map((s, i) =>
            s.end < start || s.start > end ? null : (
              <div
                key={i}
                className="section-block"
                title={`${s.label}${s.description ? ` — ${s.description}` : ''}\n${fmtTime(s.start)}–${fmtTime(s.end)}${
                  s.stem_shares ? '\n' + Object.entries(s.stem_shares).map(([k, v]) => `${k} ${Math.round(v * 100)}%`).join(' · ') : ''}`}
                style={{
                  left: Math.max(0, xOf(s.start)) + 1,
                  width: Math.max(2, xOf(Math.min(s.end, end)) - Math.max(0, xOf(s.start)) - 2),
                  background: SECTION_COLORS[i % SECTION_COLORS.length],
                }}
                onMouseDown={(e) => {
                  e.stopPropagation()
                  setSelection({ start: s.start, end: s.end, stem: selection?.stem ?? 'mix' })
                  setCursor(s.start)
                }}
              >
                {fmtTime(s.start, 0)} {s.label}
              </div>
            ),
          )}
          {ticks.map((t) => (
            <div key={t} className="tick" style={{ left: xOf(t) }}>{fmtTime(t, step < 1 ? 2 : 0)}</div>
          ))}
        </div>
      </div>

      <div className="lanes" ref={lanesRef}>
        {lanes.map((lane) => {
          const st = laneState[lane] ?? { solo: false, mute: false }
          return (
            <div key={lane} className={`lane-row ${sel?.stem === lane ? 'sel-stem' : ''}`}>
              <div className="lane-head">
                <div className="label" style={{ color: STEM_COLORS[lane] }}>{stemLabel(project, lane)}</div>
                <div className="row" style={{ gap: 4 }}>
                  <button className={`toggle solo ${st.solo ? 'on' : ''}`} onClick={() => toggle(lane, 'solo')} title="Solo">S</button>
                  <button className={`toggle mute ${st.mute ? 'on' : ''}`} onClick={() => toggle(lane, 'mute')} title="Mute">M</button>
                </div>
              </div>
              <div className="lane-canvas-wrap" onMouseDown={(e) => beginDrag(e, lane)}>
                <canvas ref={(c) => { canvasRefs.current[lane] = c }} />
              </div>
            </div>
          )
        })}
        {project.stems.state !== 'done' && (
          <div className="empty-hint" style={{ padding: '10px 12px 10px 162px' }}>
            {project.stems.state === 'running'
              ? `Separating stems with Demucs… ${Math.round(project.stems.progress * 100)}%`
              : project.stems.state === 'error'
                ? `Stem separation failed: ${project.stems.error}`
                : 'Separate stems to get Vocals, Drums, Bass, Guitar/Plucked, Keys and Strings/Horns/Traditional lanes.'}
          </div>
        )}

        <div className="overlay" style={{ left: HEAD, right: 0 }}>
          {beatLines.map((b, i) => (
            <div key={i} className="grid-line" style={{ left: b.x, background: b.down ? '#ffffff1c' : '#ffffff0a' }} />
          ))}
        </div>
        {sel && sel.end > start && sel.start < end && (
          <div className="overlay selection-overlay" style={{ left: HEAD + Math.max(0, xOf(sel.start)), width: Math.max(1, xOf(Math.min(sel.end, end)) - Math.max(0, xOf(sel.start))) }} />
        )}
        {cursor >= start && cursor <= end && <div className="overlay cursor-line" style={{ left: HEAD + xOf(cursor) }} />}
        <div ref={playheadRef} className="overlay playhead" style={{ display: 'none' }} />
      </div>

      {pps > fitPps * 1.01 && (
        <input
          type="range" min={0} max={Math.max(0, duration - visible)} step={0.01} value={start}
          onChange={(e) => setView({ pps, start: +e.target.value })}
          style={{ margin: '0 0 0 150px', height: 12 }}
        />
      )}

      {sel && (
        <div style={{ position: 'relative' }}>
          <div className="selection-bar">
            <span className="mono">{fmtTime(sel.start, 2)} – {fmtTime(sel.end, 2)}</span>
            <span className="muted">{(sel.end - sel.start).toFixed(2)}s · {stemLabel(project, sel.stem)}</span>
            <button className="btn sm" onClick={() => props.onLoopSelection(sel)}>▶ Loop</button>
            <button className="btn sm primary" onClick={() => props.onCreateSample(sel)}>+ Sample</button>
            <button className="btn sm" onClick={() => props.onChops(sel)} disabled={!a}>✂ 4 chops</button>
            <button className="btn sm ai" onClick={() => props.onAskAI(sel)}>✦ Ask producer</button>
            <button className="btn sm ghost icon" onClick={() => setSelection(null)} title="Clear selection">✕</button>
          </div>
        </div>
      )}
    </div>
  )
}
