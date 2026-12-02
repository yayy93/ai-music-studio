import { Fragment, useEffect, useRef, useState } from 'react'
import type { ChatEntry, Meta, Project, ProducerEvent, Sample, Selection } from '../api'
import { api, fmtTime, producerStream, stemLabel } from '../api'

type Props = {
  project: Project
  meta: Meta | null
  selection: Selection | null
  focusedSample: Sample | null
  mode: string
  cursor: number
  draft: { text: string; nonce: number } | null
  onEvent: (e: ProducerEvent) => void
}

const TOOL_LABELS: Record<string, string> = {
  get_project_overview: 'Reading project', analyze_region: 'Listening to region', find_sample_regions: 'Scanning for clean regions',
  label_sections: 'Labelling sections', separate_stems: 'Separating stems', create_sample: 'Creating sample',
  suggest_chops: 'Chopping', process_sample: 'Processing sample', update_sample: 'Updating sample', measure_sample: 'Measuring',
  generate_drum_pattern: 'Programming drums', create_synth_part: 'Writing part', set_project_tempo: 'Setting tempo',
  add_clips: 'Arranging', remove_clips: 'Removing clips', update_track: 'Mixing', export_mix: 'Exporting', preview: 'Queueing preview',
}

export function ProducerPanel({ project, meta, selection, focusedSample, mode, cursor, draft, onEvent }: Props) {
  const [entries, setEntries] = useState<ChatEntry[]>([])
  const [input, setInput] = useState('')
  const [busy, setBusy] = useState(false)
  const [stemProgress, setStemProgress] = useState<number | null>(null)
  const scrollRef = useRef<HTMLDivElement>(null)
  const inputRef = useRef<HTMLTextAreaElement>(null)

  useEffect(() => {
    let alive = true
    api.producerHistory(project.id)
      .then((history) => alive && setEntries((cur) => (cur.length ? cur : history)))
      .catch(() => {})
    return () => {
      alive = false
    }
  }, [project.id])

  useEffect(() => {
    if (!draft) return
    setInput(draft.text)
    inputRef.current?.focus()
  }, [draft])

  useEffect(() => {
    scrollRef.current?.scrollTo({ top: scrollRef.current.scrollHeight, behavior: 'smooth' })
  }, [entries, stemProgress])

  const send = async (text: string) => {
    text = text.trim()
    if (!text || busy) return
    setInput('')
    setBusy(true)
    const ui = {
      selection: selection && selection.end > selection.start ? selection : null,
      focused_sample_id: focusedSample?.id ?? null,
      playhead: cursor,
      mode,
    }
    setEntries((e) => [...e, { role: 'user', text }, { role: 'assistant', text: '', tools: [] }])
    const patchLast = (fn: (m: ChatEntry) => ChatEntry) =>
      setEntries((e) => {
        const last = e[e.length - 1]
        return last?.role === 'assistant' ? [...e.slice(0, -1), fn(last)] : [...e, fn({ role: 'assistant', text: '', tools: [] })]
      })
    try {
      for await (const ev of producerStream(project.id, text, ui)) {
        if (ev.type === 'text') patchLast((m) => ({ ...m, text: m.text ? `${m.text}\n\n${ev.text}` : ev.text }))
        else if (ev.type === 'tool_start')
          patchLast((m) => ({ ...m, tools: [...(m.tools ?? []), { name: ev.name, ok: true, summary: '', running: true }] }))
        else if (ev.type === 'tool_end')
          patchLast((m) => {
            const tools = [...(m.tools ?? [])]
            const i = tools.findLastIndex((t) => t.name === ev.name && t.running)
            if (i >= 0) tools[i] = { name: ev.name, ok: ev.ok, summary: ev.summary }
            return { ...m, tools }
          })
        else if (ev.type === 'stems_progress') setStemProgress(ev.progress)
        else if (ev.type === 'error') patchLast((m) => ({ ...m, text: `${m.text}${m.text ? '\n\n' : ''}⚠️ ${ev.message}` }))
        if (ev.type === 'tool_end' && ev.name === 'separate_stems') setStemProgress(null)
        onEvent(ev)
      }
    } catch (err) {
      patchLast((m) => ({ ...m, text: `⚠️ ${(err as Error).message}` }))
    } finally {
      setBusy(false)
      setStemProgress(null)
      onEvent({ type: 'project_changed' })
    }
  }

  const aiOff = meta && !meta.ai_available
  const sel = selection && selection.end > selection.start ? selection : null
  const suggestions = [
    project.stems.state === 'done' ? 'Where are the best clean instrumental sections I could sample?' : 'Separate the stems and tell me what instruments are prominent.',
    'Label the song’s sections — intro, vocal entries, instrumental passages, breaks.',
    sel ? 'Give me four different chops from my selection that could work for a hip-hop beat.' : 'Find a string or traditional-instrument phrase and chop it into four samples.',
    'Which qenet does this feel closest to — Tizita, Bati, Ambassel or Anchihoye? Explain what you hear.',
    focusedSample ? `Turn “${focusedSample.name}” into an 8-bar loop at 92 BPM, pitched down 3 semitones, and put a drum pattern under it.` : 'Build me a 16-bar arrangement from my samples at 92 BPM with drums and a bass line.',
  ]

  return (
    <>
      <div className="chat" ref={scrollRef}>
        {aiOff && (
          <div className="toast error" style={{ maxWidth: 'none' }}>
            <b>AI Producer offline.</b> {meta!.ai_unavailable_reason}
            <div className="faint" style={{ marginTop: 4 }}>Everything else in the studio still works.</div>
          </div>
        )}
        {entries.length === 0 && !aiOff && (
          <div className="col">
            <div className="msg assistant">
              <div className="who">✦ AI Producer</div>
              <div className="text">
                Tell me what you hear and what you want. I can find moments in the song, separate stems, chop,
                pitch, stretch, loop, program drums, write bass lines in the song’s mode, arrange and export.
              </div>
            </div>
            <div className="suggestions">
              {suggestions.map((s) => (
                <button key={s} className="suggestion" onClick={() => send(s)}>{s}</button>
              ))}
            </div>
          </div>
        )}
        {entries.map((m, i) =>
          m.role === 'user' ? (
            <div key={i} className="msg user">{m.text}</div>
          ) : (
            <div key={i} className="msg assistant">
              <div className="who">✦ Producer {busy && i === entries.length - 1 && <span className="spin" />}</div>
              {!!m.tools?.length && (
                <div className="tool-steps">
                  {m.tools.map((t, j) => (
                    <div key={j} className={`tool-step ${t.running ? '' : t.ok ? 'ok' : 'err'}`}>
                      <span className="status">{t.running ? <span className="spin" /> : t.ok ? '✓' : '✕'}</span>
                      <span>{TOOL_LABELS[t.name] ?? t.name}</span>
                      {t.summary && <span className="summary" title={t.summary}>· {t.summary}</span>}
                    </div>
                  ))}
                </div>
              )}
              {i === entries.length - 1 && stemProgress !== null && (
                <div className="col" style={{ gap: 4, margin: '4px 0 8px' }}>
                  <span className="faint">Demucs separation {Math.round(stemProgress * 100)}%</span>
                  <div className="progress"><div style={{ width: `${stemProgress * 100}%` }} /></div>
                </div>
              )}
              <div className="text"><RichText text={m.text} /></div>
            </div>
          ),
        )}
      </div>
      <div className="composer">
        <div className="context-chips">
          {sel && <span className="chip">Selection <b>{stemLabel(project, sel.stem)} {fmtTime(sel.start)}–{fmtTime(sel.end)}</b></span>}
          {focusedSample && <span className="chip">Editing <b>{focusedSample.name}</b></span>}
          <span className="chip">Playhead <b className="mono">{fmtTime(cursor)}</b></span>
          <div className="spacer" />
          {entries.length > 0 && (
            <button className="btn sm ghost" disabled={busy} onClick={async () => {
              await api.resetProducer(project.id)
              setEntries([])
            }}>New chat</button>
          )}
        </div>
        <textarea
          ref={inputRef}
          className="field"
          placeholder={aiOff ? 'AI Producer unavailable' : '“That string section around 1:13 — sample it, separate it from the vocals…”'}
          value={input}
          disabled={!!aiOff}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.shiftKey) {
              e.preventDefault()
              send(input)
            }
            e.stopPropagation()
          }}
        />
        <div className="row">
          <span className="faint" style={{ fontSize: 11 }}>{meta?.model} · Enter to send, Shift+Enter for newline</span>
          <div className="spacer" />
          <button className="btn ai" disabled={busy || !input.trim() || !!aiOff} onClick={() => send(input)}>
            {busy ? <span className="spin" /> : '✦'} Send
          </button>
        </div>
      </div>
    </>
  )
}

/** Minimal markdown: paragraphs, bullet/numbered lists, **bold**, `code`. */
function RichText({ text }: { text: string }) {
  const blocks = text.split(/\n{2,}/)
  return (
    <>
      {blocks.map((block, i) => {
        const lines = block.split('\n')
        if (lines.every((l) => /^\s*([-*]|\d+\.)\s+/.test(l))) {
          const ordered = /^\s*\d+\./.test(lines[0])
          const items = lines.map((l, j) => <li key={j}>{inline(l.replace(/^\s*([-*]|\d+\.)\s+/, ''))}</li>)
          return ordered ? <ol key={i}>{items}</ol> : <ul key={i}>{items}</ul>
        }
        return <p key={i}>{lines.map((l, j) => <Fragment key={j}>{j > 0 && <br />}{inline(l)}</Fragment>)}</p>
      })}
    </>
  )
}

function inline(s: string) {
  return s.split(/(\*\*[^*]+\*\*|`[^`]+`)/g).map((part, i) =>
    part.startsWith('**') && part.endsWith('**') ? <b key={i}>{part.slice(2, -2)}</b>
      : part.startsWith('`') && part.endsWith('`') ? <code key={i} className="mono">{part.slice(1, -1)}</code>
        : part.replace(/^#+\s*/, ''),
  )
}
