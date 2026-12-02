export type StemItem = { name: string; label: string; file: string }

export type Section = {
  start: number
  end: number
  label: string
  description: string
  stem_shares?: Record<string, number>
  level_db?: number
  labeled_by?: string
}

export type Analysis = {
  bpm: number
  duration: number
  beats: number[]
  downbeat_offset: number
  key: { tonic: string; mode: string; label: string; confidence: number; alternatives: string[] }
  qenet: { qenet: string; tonic: string; fit: number }[]
  sections: Section[]
}

export type Op = { op: string; [param: string]: unknown }

export type RegionSource = { type: 'region'; stem: string; start: number; end: number }
export type GeneratedSource = { type: 'generated'; file: string; kind: string; meta: Record<string, unknown> }

export type Sample = {
  id: string
  name: string
  color: string
  source: RegionSource | GeneratedSource
  ops: Op[]
  parent_id: string | null
  created_by: 'user' | 'ai'
  created_at: number
  notes: string
  tags: string[]
  render?: { key: string; duration: number }
}

export type Clip = { id: string; sample_id: string; start_beat: number; gain_db: number }

export type Track = {
  id: string
  name: string
  color: string
  gain_db: number
  pan: number
  mute: boolean
  solo: boolean
  clips: Clip[]
}

export type Timeline = { bpm: number; beats_per_bar: number; tracks: Track[] }

export type ExportEntry = { file: string; format: string; duration: number; url: string; created_at: number }

export type Project = {
  id: string
  name: string
  source: { duration: number; filename: string }
  analysis: Analysis | null
  analysis_status: { state: 'running' | 'done' | 'error'; error: string | null }
  stems: {
    state: 'none' | 'running' | 'done' | 'error'
    progress: number
    items: StemItem[]
    error: string | null
    version: number
    model: string
  }
  samples: Sample[]
  timeline: Timeline
  exports: ExportEntry[]
}

export type Meta = {
  ai_available: boolean
  ai_unavailable_reason: string
  model: string
  drum_styles: Record<string, string>
  instruments: Record<string, string>
  scales: string[]
}

export type Selection = { start: number; end: number; stem: string }

export type ProducerEvent =
  | { type: 'text'; text: string }
  | { type: 'tool_start'; id: string; name: string; input: unknown }
  | { type: 'tool_end'; id: string; name: string; ok: boolean; summary: string }
  | { type: 'stems_progress'; progress: number }
  | { type: 'project_changed' }
  | { type: 'preview'; target: 'sample' | 'region' | 'arrangement'; sample_id?: string; start?: number; end?: number; stem?: string }
  | { type: 'export'; export: ExportEntry }
  | { type: 'error'; message: string }
  | { type: 'done' }

export type ChatEntry = {
  role: 'user' | 'assistant'
  text: string
  tools?: { name: string; ok: boolean; summary: string; running?: boolean }[]
}

async function request<T>(method: string, url: string, body?: unknown): Promise<T> {
  const res = await fetch(url, {
    method,
    headers: body instanceof FormData || body === undefined ? undefined : { 'Content-Type': 'application/json' },
    body: body instanceof FormData ? body : body === undefined ? undefined : JSON.stringify(body),
  })
  if (!res.ok) {
    let detail = res.statusText
    try {
      detail = (await res.json()).detail ?? detail
    } catch {
      /* non-JSON error body */
    }
    throw new Error(typeof detail === 'string' ? detail : JSON.stringify(detail))
  }
  return res.json() as Promise<T>
}

const P = (pid: string) => `/api/projects/${pid}`

export const api = {
  meta: () => request<Meta>('GET', '/api/meta'),
  listProjects: () => request<{ id: string; name: string; updated_at: number }[]>('GET', '/api/projects'),
  importSong: (file: File) => {
    const form = new FormData()
    form.append('file', file)
    return request<Project>('POST', '/api/projects', form)
  },
  project: (pid: string) => request<Project>('GET', P(pid)),
  rename: (pid: string, name: string) => request<Project>('PATCH', P(pid), { name }),
  separate: (pid: string) => request<Project['stems']>('POST', `${P(pid)}/stems`),
  createSample: (pid: string, body: { start: number; end: number; stem: string; name?: string; snap?: boolean }) =>
    request<Sample>('POST', `${P(pid)}/samples`, body),
  process: (pid: string, sid: string, operations: Op[], mode: 'variant' | 'in_place' = 'variant', name?: string) =>
    request<Sample>('POST', `${P(pid)}/samples/${sid}/process`, { operations, mode, name }),
  updateSample: (pid: string, sid: string, body: Partial<{ name: string; notes: string; start: number; end: number; remove_op_indices: number[] }>) =>
    request<Sample>('PATCH', `${P(pid)}/samples/${sid}`, body),
  deleteSample: (pid: string, sid: string) => request('DELETE', `${P(pid)}/samples/${sid}`),
  chops: (pid: string, body: { start: number; end: number; stem: string; count: number }) =>
    request<{ chops: { sample_id: string; name: string }[] }>('POST', `${P(pid)}/chops`, body),
  drums: (pid: string, body: { style: string; bars: number; bpm?: number; kit: string }) =>
    request<Sample>('POST', `${P(pid)}/drums`, body),
  putTimeline: (pid: string, timeline: Timeline) => request<Timeline>('PUT', `${P(pid)}/timeline`, timeline),
  addClips: (pid: string, clips: { sample_id: string; track: string; start_bar?: number; start_beat?: number }[]) =>
    request('POST', `${P(pid)}/timeline/clips`, { clips }),
  exportMix: (pid: string, format: 'wav' | 'mp3') => request<ExportEntry>('POST', `${P(pid)}/export`, { format }),
  producerHistory: (pid: string) => request<ChatEntry[]>('GET', `${P(pid)}/producer`),
  resetProducer: (pid: string) => request('DELETE', `${P(pid)}/producer`),
}

export const urls = {
  stem: (p: Project, stem: string) =>
    `${P(p.id)}/audio/${stem}` + (stem === 'mix' ? '' : `?v=${p.stems.version}`),
  sample: (pid: string, s: Sample) => `${P(pid)}/samples/${s.id}/audio?k=${s.render?.key ?? 'new'}`,
  sampleDownload: (pid: string, s: Sample) => `${P(pid)}/samples/${s.id}/audio?download=1`,
}

export async function* producerStream(pid: string, message: string, ui: unknown): AsyncGenerator<ProducerEvent> {
  const res = await fetch(`${P(pid)}/producer`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ message, ui }),
  })
  if (!res.ok || !res.body) {
    let detail = res.statusText
    try {
      detail = (await res.json()).detail ?? detail
    } catch {
      /* ignore */
    }
    throw new Error(detail)
  }
  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  for (;;) {
    const { value, done } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })
    let nl: number
    while ((nl = buffer.indexOf('\n')) >= 0) {
      const line = buffer.slice(0, nl).trim()
      buffer = buffer.slice(nl + 1)
      if (line) yield JSON.parse(line) as ProducerEvent
    }
  }
}

export function fmtTime(t: number, decimals = 1): string {
  const m = Math.floor(t / 60)
  const s = t - m * 60
  return `${m}:${s.toFixed(decimals).padStart(decimals ? 3 + decimals : 2, '0')}`
}

export function stemLabel(p: Project, stem: string): string {
  if (stem === 'mix') return 'Original mix'
  return p.stems.items.find((i) => i.name === stem)?.label ?? stem
}

export function sampleDuration(s: Sample): number {
  if (s.render) return s.render.duration
  return s.source.type === 'region' ? s.source.end - s.source.start : 1
}

export function describeOp(op: Op): string {
  const { op: name, ...params } = op
  const parts = Object.entries(params).map(([k, v]) => `${k.replace(/_/g, ' ')} ${typeof v === 'number' ? +v.toFixed(2) : v}`)
  return `${name.replace(/_/g, ' ')}${parts.length ? ` · ${parts.join(', ')}` : ''}`
}
