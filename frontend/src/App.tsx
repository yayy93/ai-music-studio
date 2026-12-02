import { useCallback, useEffect, useRef, useState } from 'react'
import type { Meta, Project, ProducerEvent, Sample, Selection, Timeline as TL, Track } from './api'
import { api, fmtTime, stemLabel, urls } from './api'
import { engine } from './audio'
import { Browser } from './components/Browser'
import { ProducerPanel } from './components/ProducerPanel'
import { SampleEditor } from './components/SampleEditor'
import { ImportScreen, Mixer, TopBar, Transport } from './components/Shell'
import type { LaneState } from './components/SourceView'
import { SourceView } from './components/SourceView'
import { Timeline } from './components/Timeline'

type Toast = { id: number; text: string; kind: 'info' | 'error'; href?: string }

const projectIdFromHash = () => window.location.hash.match(/#\/p\/(proj_[0-9a-f]{8})/)?.[1] ?? null

export default function App() {
  const [meta, setMeta] = useState<Meta | null>(null)
  const [project, setProject] = useState<Project | null>(null)
  const [showImport, setShowImport] = useState(false)
  const [importing, setImporting] = useState(false)
  const [laneState, setLaneState] = useState<LaneState>({})
  const [selection, setSelection] = useState<Selection | null>(null)
  const [sourceCursor, setSourceCursor] = useState(0)
  const [cursorBeat, setCursorBeat] = useState(0)
  const [mode, setMode] = useState<'source' | 'arrangement'>('source')
  const [loop, setLoop] = useState(true)
  const [playing, setPlaying] = useState(false)
  const [volume, setVolume] = useState(0.9)
  const [editorId, setEditorId] = useState<string | null>(null)
  const [selectedClipId, setSelectedClipId] = useState<string | null>(null)
  const [rightTab, setRightTab] = useState<'producer' | 'mixer'>('producer')
  const [rightOpen, setRightOpen] = useState(true)
  const [draft, setDraft] = useState<{ text: string; nonce: number } | null>(null)
  const [toasts, setToasts] = useState<Toast[]>([])

  const projectRef = useRef<Project | null>(null)
  projectRef.current = project
  const pendingTimeline = useRef<TL | null>(null)
  const saveTimer = useRef<number | undefined>(undefined)

  const toast = useCallback((text: string, kind: Toast['kind'] = 'info', href?: string) => {
    const id = Date.now() + Math.random()
    setToasts((t) => [...t.slice(-3), { id, text, kind, href }])
    setTimeout(() => setToasts((t) => t.filter((x) => x.id !== id)), kind === 'error' ? 7000 : 4000)
  }, [])
  const showError = useCallback((msg: string) => toast(msg, 'error'), [toast])

  // ------------------------------------------------------------ loading

  const refresh = useCallback(async () => {
    const pid = projectRef.current?.id
    if (!pid) return
    try {
      const p = await api.project(pid)
      if (pendingTimeline.current) p.timeline = pendingTimeline.current
      setProject(p)
    } catch (e) {
      showError((e as Error).message)
    }
  }, [showError])

  const openProject = useCallback(async (pid: string) => {
    try {
      const p = await api.project(pid)
      engine.stop()
      pendingTimeline.current = null
      setProject(p)
      setSelection(null)
      setEditorId(null)
      setSourceCursor(0)
      setCursorBeat(0)
      setLaneState({})
      setShowImport(false)
      window.location.hash = `#/p/${pid}`
    } catch (e) {
      showError((e as Error).message)
      setShowImport(true)
    }
  }, [showError])

  useEffect(() => {
    api.meta().then(setMeta).catch(() => showError('Backend not reachable — start it with ./run.sh'))
    const pid = projectIdFromHash()
    if (pid) openProject(pid)
    else setShowImport(true)
    const onHash = () => {
      const next = projectIdFromHash()
      if (next && next !== projectRef.current?.id) openProject(next)
    }
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
  }, [openProject, showError])

  const importSong = async (file: File) => {
    setImporting(true)
    try {
      const p = await api.importSong(file)
      await openProject(p.id)
      toast(`Imported “${p.name}” — analyzing tempo, key, qenet and sections…`)
    } catch (e) {
      showError((e as Error).message)
    } finally {
      setImporting(false)
    }
  }

  // Poll while background jobs run.
  const analysisState = project?.analysis_status.state
  const stemState = project?.stems.state
  useEffect(() => {
    if (analysisState !== 'running' && stemState !== 'running') return
    const t = setInterval(refresh, 1500)
    return () => clearInterval(t)
  }, [analysisState, stemState, refresh])

  // Once stems exist, monitor the stems rather than doubling them with the original mix.
  useEffect(() => {
    if (stemState === 'done') setLaneState((s) => (s.mix ? s : { ...s, mix: { solo: false, mute: true } }))
  }, [stemState])

  // ------------------------------------------------------------ timeline persistence

  const updateTimeline = useCallback((fn: (tl: TL) => TL) => {
    const p = projectRef.current
    if (!p) return
    const tl = fn(p.timeline)
    const next = { ...p, timeline: tl }
    projectRef.current = next
    pendingTimeline.current = tl
    setProject(next)
    clearTimeout(saveTimer.current)
    saveTimer.current = window.setTimeout(async () => {
      const toSave = pendingTimeline.current
      if (!toSave) return
      try {
        const saved = await api.putTimeline(p.id, toSave)
        if (pendingTimeline.current === toSave) {
          pendingTimeline.current = null
          setProject((cur) => (cur ? { ...cur, timeline: saved } : cur))
        }
      } catch (e) {
        showError(`Could not save arrangement: ${(e as Error).message}`)
      }
    }, 400)
  }, [showError])

  // ------------------------------------------------------------ playback

  useEffect(() => engine.onChange(() => setPlaying(engine.playing)), [])
  useEffect(() => engine.setMasterVolume(volume), [volume])

  const lanes = project ? ['mix', ...project.stems.items.map((i) => i.name)] : []
  const laneGain = (lane: string) => {
    const anySolo = lanes.some((l) => laneState[l]?.solo)
    const st = laneState[lane]
    return anySolo ? (st?.solo ? 1 : 0) : st?.mute ? 0 : 1
  }
  const trackGain = (t: Track, tracks: Track[]) => {
    const anySolo = tracks.some((x) => x.solo)
    if (t.mute || (anySolo && !t.solo)) return 0
    return Math.pow(10, t.gain_db / 20)
  }

  useEffect(() => {
    lanes.forEach((l) => engine.setStemGain(l, laneGain(l)))
  })
  useEffect(() => {
    project?.timeline.tracks.forEach((t) => engine.setTrackMix(t.id, trackGain(t, project.timeline.tracks), t.pan))
  })

  const playSource = async (offset: number, region: Selection | null) => {
    const p = projectRef.current
    if (!p) return
    const voices = lanes.map((l) => ({ name: l, url: urls.stem(p, l), gain: laneGain(l) }))
    await engine.playSource(voices, offset, region && region.end - region.start > 0.05 ? { start: region.start, end: region.end } : null)
  }

  const playArrangement = async (fromBeat: number) => {
    const p = projectRef.current
    if (!p) return
    const byId = new Map(p.samples.map((s) => [s.id, s]))
    const beatSec = 60 / p.timeline.bpm
    const clips = p.timeline.tracks.flatMap((t) =>
      t.clips.filter((c) => byId.has(c.sample_id)).map((c) => ({
        url: urls.sample(p.id, byId.get(c.sample_id)!), startSec: c.start_beat * beatSec, gainDb: c.gain_db, trackId: t.id,
      })),
    )
    if (!clips.length) {
      toast('The arrangement is empty. Drag samples onto a track first.')
      return
    }
    const tracks = p.timeline.tracks.map((t) => ({ id: t.id, gain: trackGain(t, p.timeline.tracks), pan: t.pan }))
    await engine.playArrangement(clips, tracks, fromBeat * beatSec)
  }

  const play = async () => {
    try {
      if (mode === 'source') {
        const region = loop && selection && selection.end > selection.start ? selection : null
        await playSource(region ? region.start : sourceCursor, region)
      } else await playArrangement(cursorBeat)
    } catch (e) {
      showError((e as Error).message)
    }
  }

  const position = () => {
    if (engine.playing && ((mode === 'source' && engine.mode === 'source') || (mode === 'arrangement' && engine.mode === 'arrangement')))
      return engine.position()
    return mode === 'source' ? sourceCursor : cursorBeat * (60 / (project?.timeline.bpm ?? 120))
  }

  // ------------------------------------------------------------ keyboard

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement).tagName
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return
      if (e.code === 'Space') {
        e.preventDefault()
        if (engine.playing) engine.stop()
        else play()
      } else if (e.key === 'Escape') {
        if (editorId) setEditorId(null)
        else setSelection(null)
      } else if ((e.key === 'Delete' || e.key === 'Backspace') && selectedClipId) {
        updateTimeline((tl) => ({ ...tl, tracks: tl.tracks.map((t) => ({ ...t, clips: t.clips.filter((c) => c.id !== selectedClipId) })) }))
        setSelectedClipId(null)
      } else if ((e.metaKey || e.ctrlKey) && e.key === 'd' && selectedClipId) {
        e.preventDefault()
        updateTimeline((tl) => ({
          ...tl,
          tracks: tl.tracks.map((t) => {
            const c = t.clips.find((x) => x.id === selectedClipId)
            if (!c) return t
            const s = projectRef.current?.samples.find((x) => x.id === c.sample_id)
            const len = Math.max(1, Math.round(((s?.render?.duration ?? 1) / (60 / tl.bpm)) * 4) / 4)
            return { ...t, clips: [...t.clips, { ...c, id: `clip_local${Date.now().toString(16)}`, start_beat: c.start_beat + len }] }
          }),
        }))
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  })

  // ------------------------------------------------------------ producer events

  const refreshTimer = useRef<number | undefined>(undefined)
  const onProducerEvent = async (ev: ProducerEvent) => {
    if (ev.type === 'project_changed') {
      clearTimeout(refreshTimer.current)
      refreshTimer.current = window.setTimeout(refresh, 250)
    } else if (ev.type === 'preview') {
      const p = projectRef.current
      if (!p) return
      try {
        const fresh = await api.project(p.id)
        if (pendingTimeline.current) fresh.timeline = pendingTimeline.current
        setProject(fresh)
        projectRef.current = fresh
        if (ev.target === 'sample' && ev.sample_id) {
          const s = fresh.samples.find((x) => x.id === ev.sample_id)
          if (s) {
            setEditorId(s.id)
            await engine.playSample(urls.sample(fresh.id, s), false)
          }
        } else if (ev.target === 'region' && ev.start != null && ev.end != null) {
          setMode('source')
          const stem = ev.stem ?? 'mix'
          setSelection({ start: ev.start, end: ev.end, stem })
          setSourceCursor(ev.start)
          await playSource(ev.start, { start: ev.start, end: ev.end, stem })
        } else if (ev.target === 'arrangement') {
          setMode('arrangement')
          setCursorBeat(0)
          await playArrangement(0)
        }
      } catch {
        toast('The producer queued a preview. Press play to hear it.')
      }
    } else if (ev.type === 'export') {
      toast(`Exported ${ev.export.file}`, 'info', ev.export.url)
    }
  }

  // ------------------------------------------------------------ actions

  const withRefresh = async (fn: () => Promise<unknown>, success?: string) => {
    try {
      const result = await fn()
      await refresh()
      if (success) toast(success)
      return result
    } catch (e) {
      showError((e as Error).message)
    }
  }

  if (showImport || !project) {
    return (
      <>
        <ImportScreen onImport={importSong} onOpen={openProject} busy={importing} />
        <Toasts toasts={toasts} />
      </>
    )
  }

  const editorSample = editorId ? project.samples.find((s) => s.id === editorId) ?? null : null

  return (
    <div className={`app ${rightOpen ? '' : 'right-collapsed'}`}>
      <TopBar
        project={project}
        onRename={(name) => withRefresh(() => api.rename(project.id, name))}
        onNew={() => { engine.stop(); setShowImport(true) }}
        onSeparate={() => withRefresh(() => api.separate(project.id), 'Stem separation started (Demucs htdemucs_6s)')}
        onExport={async (fmt) => {
          const entry = await withRefresh(() => api.exportMix(project.id, fmt))
          return entry as Awaited<ReturnType<typeof api.exportMix>> | undefined
        }}
      />

      <Browser
        project={project}
        meta={meta}
        laneState={laneState}
        setLaneState={setLaneState}
        openSampleId={editorId}
        onOpenSample={setEditorId}
        onPreviewSample={(s: Sample) => engine.playSample(urls.sample(project.id, s), false).catch((e) => showError(String(e)))}
        onSeparate={() => withRefresh(() => api.separate(project.id), 'Stem separation started')}
        onGenerateDrums={async (style, kit) => {
          const s = (await withRefresh(() => api.drums(project.id, { style, bars: 4, kit }))) as Sample | undefined
          if (s) setEditorId(s.id)
        }}
      />

      <main className="center">
        <SourceView
          project={project}
          lanes={lanes}
          laneState={laneState}
          setLaneState={setLaneState}
          selection={selection}
          setSelection={setSelection}
          cursor={sourceCursor}
          setCursor={(t) => {
            setSourceCursor(t)
            setMode('source')
            if (engine.mode === 'source') playSource(t, null)
          }}
          onLoopSelection={(sel) => {
            setMode('source')
            setLoop(true)
            playSource(sel.start, sel).catch((e) => showError(String(e)))
          }}
          onCreateSample={async (sel) => {
            const s = (await withRefresh(() => api.createSample(project.id, { start: sel.start, end: sel.end, stem: sel.stem }),
              `Sample created from ${stemLabel(project, sel.stem)}`)) as Sample | undefined
            if (s) setEditorId(s.id)
            const warning = (s as (Sample & { warning?: string }) | undefined)?.warning
            if (warning) toast(warning, 'error')
          }}
          onChops={(sel) => withRefresh(() => api.chops(project.id, { start: sel.start, end: sel.end, stem: sel.stem, count: 4 }), 'Created 4 chops')}
          onAskAI={(sel) => {
            setRightOpen(true)
            setRightTab('producer')
            setDraft({ text: `About my selection (${stemLabel(project, sel.stem)}, ${fmtTime(sel.start)}–${fmtTime(sel.end)}): `, nonce: Date.now() })
          }}
        />
        <Timeline
          project={project}
          updateTimeline={updateTimeline}
          onOpenSample={setEditorId}
          selectedClipId={selectedClipId}
          setSelectedClipId={setSelectedClipId}
          cursorBeat={cursorBeat}
          setCursorBeat={(b) => {
            setCursorBeat(b)
            setMode('arrangement')
            if (engine.mode === 'arrangement') playArrangement(b)
          }}
        />
        {editorSample && (
          <SampleEditor
            project={project}
            sample={editorSample}
            onClose={() => setEditorId(null)}
            onError={showError}
            onChanged={async (focus) => {
              await refresh()
              if (focus) setEditorId(focus)
            }}
            onAskAI={(s) => {
              setRightOpen(true)
              setRightTab('producer')
              setDraft({ text: `For “${s.name}”: `, nonce: Date.now() })
            }}
          />
        )}
      </main>

      <aside className="right">
        {rightOpen ? (
          <div className="tabs">
            <button className={`tab ${rightTab === 'producer' ? 'active' : ''}`} onClick={() => setRightTab('producer')}>✦ AI Producer</button>
            <button className={`tab ${rightTab === 'mixer' ? 'active' : ''}`} onClick={() => setRightTab('mixer')}>Mixer</button>
            <button className="btn ghost icon" style={{ height: 'auto' }} title="Collapse panel" onClick={() => setRightOpen(false)}>»</button>
          </div>
        ) : (
          <div className="collapsed-rail">
            <button className="btn ai icon" title="AI Producer" onClick={() => { setRightOpen(true); setRightTab('producer') }}>✦</button>
            <button className="btn icon" title="Mixer" onClick={() => { setRightOpen(true); setRightTab('mixer') }}>☰</button>
          </div>
        )}
        <div style={{ display: rightOpen && rightTab === 'producer' ? 'flex' : 'none', flexDirection: 'column', flex: 1, minHeight: 0 }}>
          <ProducerPanel
            project={project}
            meta={meta}
            selection={selection}
            focusedSample={editorSample}
            mode={mode}
            cursor={mode === 'source' ? sourceCursor : cursorBeat * (60 / project.timeline.bpm)}
            draft={draft}
            onEvent={onProducerEvent}
          />
        </div>
        {rightOpen && rightTab === 'mixer' && <Mixer timeline={project.timeline} updateTimeline={updateTimeline} />}
      </aside>

      <Transport
        project={project}
        mode={mode}
        setMode={(m) => { engine.stop(); setMode(m) }}
        playing={playing}
        onPlay={play}
        onStop={() => engine.stop()}
        position={position}
        loop={loop}
        setLoop={setLoop}
        volume={volume}
        setVolume={setVolume}
        setBpm={(bpm) => updateTimeline((tl) => ({ ...tl, bpm }))}
      />
      <Toasts toasts={toasts} />
    </div>
  )
}

function Toasts({ toasts }: { toasts: Toast[] }) {
  return (
    <div className="toasts">
      {toasts.map((t) => (
        <div key={t.id} className={`toast ${t.kind}`}>
          {t.text}
          {t.href && <> · <a href={t.href} target="_blank" rel="noreferrer" style={{ color: 'var(--accent)' }}>download</a></>}
        </div>
      ))}
    </div>
  )
}
