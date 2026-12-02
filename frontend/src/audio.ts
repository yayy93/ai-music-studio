/** Web Audio playback engine: synced stem playback, sample auditioning and arrangement playback. */

export type StemVoice = { name: string; url: string; gain: number }
export type ArrangementClip = { url: string; startSec: number; gainDb: number; trackId: string }
export type TrackMix = { id: string; gain: number; pan: number }
export type Mode = 'source' | 'arrangement' | 'sample'

type Session = {
  mode: Mode
  startedAt: number
  offset: number
  loop: { start: number; end: number } | null
  nodes: AudioScheduledSourceNode[]
  length: number
  sampleUrl?: string
}

export class AudioEngine {
  ctx: AudioContext
  private master: GainNode
  private buffers = new Map<string, Promise<AudioBuffer>>()
  private peaks = new Map<string, Peaks>()
  private stemGains = new Map<string, GainNode>()
  private trackNodes = new Map<string, { gain: GainNode; pan: StereoPannerNode }>()
  private session: Session | null = null
  private listeners = new Set<() => void>()

  constructor() {
    this.ctx = new AudioContext({ latencyHint: 'interactive' })
    this.master = this.ctx.createGain()
    this.master.connect(this.ctx.destination)
  }

  onChange(fn: () => void): () => void {
    this.listeners.add(fn)
    return () => this.listeners.delete(fn)
  }

  private notify() {
    this.listeners.forEach((fn) => fn())
  }

  load(url: string): Promise<AudioBuffer> {
    let p = this.buffers.get(url)
    if (!p) {
      p = fetch(url)
        .then((r) => {
          if (!r.ok) throw new Error(`failed to load audio (${r.status})`)
          return r.arrayBuffer()
        })
        .then((data) => this.ctx.decodeAudioData(data))
      p.catch(() => this.buffers.delete(url))
      this.buffers.set(url, p)
      if (this.buffers.size > 80) this.buffers.delete(this.buffers.keys().next().value!)
    }
    return p
  }

  async getPeaks(url: string): Promise<Peaks> {
    const cached = this.peaks.get(url)
    if (cached) return cached
    const buffer = await this.load(url)
    const peaks = computePeaks(buffer)
    this.peaks.set(url, peaks)
    return peaks
  }

  peaksIfReady(url: string): Peaks | undefined {
    return this.peaks.get(url)
  }

  setMasterVolume(v: number) {
    this.master.gain.setTargetAtTime(v, this.ctx.currentTime, 0.02)
  }

  get mode(): Mode | null {
    return this.session?.mode ?? null
  }

  get playing(): boolean {
    return this.session !== null
  }

  get currentSampleUrl(): string | undefined {
    return this.session?.sampleUrl
  }

  /** Current position in seconds within the active mode's timeline. */
  position(): number {
    const s = this.session
    if (!s) return 0
    let t = s.offset + (this.ctx.currentTime - s.startedAt)
    if (s.loop) {
      const len = s.loop.end - s.loop.start
      if (t >= s.loop.end && len > 0) t = s.loop.start + ((t - s.loop.start) % len)
    }
    return t
  }

  stop() {
    const s = this.session
    if (!s) return
    s.nodes.forEach((n) => {
      n.onended = null
      try {
        n.stop()
      } catch {
        /* already stopped */
      }
      n.disconnect()
    })
    this.session = null
    this.stemGains.forEach((g) => g.disconnect())
    this.stemGains.clear()
    this.trackNodes.forEach(({ gain, pan }) => {
      gain.disconnect()
      pan.disconnect()
    })
    this.trackNodes.clear()
    this.notify()
  }

  private async resume() {
    if (this.ctx.state !== 'running') await this.ctx.resume()
  }

  async playSource(voices: StemVoice[], offset: number, loop: { start: number; end: number } | null) {
    await this.resume()
    const buffers = await Promise.all(voices.map((v) => this.load(v.url)))
    this.stop()
    const when = this.ctx.currentTime + 0.05
    const nodes: AudioBufferSourceNode[] = []
    const length = Math.max(...buffers.map((b) => b.duration))
    if (loop && (offset < loop.start || offset >= loop.end)) offset = loop.start
    voices.forEach((v, i) => {
      const gain = this.ctx.createGain()
      gain.gain.value = v.gain
      gain.connect(this.master)
      this.stemGains.set(v.name, gain)
      const src = this.ctx.createBufferSource()
      src.buffer = buffers[i]
      if (loop) {
        src.loop = true
        src.loopStart = loop.start
        src.loopEnd = loop.end
      }
      src.connect(gain)
      src.start(when, Math.min(offset, buffers[i].duration))
      nodes.push(src)
    })
    if (nodes[0] && !loop) nodes[0].onended = () => this.stop()
    this.session = { mode: 'source', startedAt: when, offset, loop, nodes, length }
    this.notify()
  }

  setStemGain(name: string, gain: number) {
    this.stemGains.get(name)?.gain.setTargetAtTime(gain, this.ctx.currentTime, 0.015)
  }

  async playSample(url: string, loop: boolean) {
    await this.resume()
    const buffer = await this.load(url)
    this.stop()
    const when = this.ctx.currentTime + 0.03
    const src = this.ctx.createBufferSource()
    src.buffer = buffer
    src.loop = loop
    src.connect(this.master)
    src.start(when)
    if (!loop) src.onended = () => this.stop()
    this.session = {
      mode: 'sample', startedAt: when, offset: 0, nodes: [src], length: buffer.duration, sampleUrl: url,
      loop: loop ? { start: 0, end: buffer.duration } : null,
    }
    this.notify()
  }

  async playArrangement(clips: ArrangementClip[], tracks: TrackMix[], offset: number, loopEnd?: number) {
    await this.resume()
    const buffers = await Promise.all(clips.map((c) => this.load(c.url)))
    this.stop()
    const when = this.ctx.currentTime + 0.08
    tracks.forEach((t) => {
      const gain = this.ctx.createGain()
      const pan = this.ctx.createStereoPanner()
      gain.gain.value = t.gain
      pan.pan.value = t.pan
      gain.connect(pan).connect(this.master)
      this.trackNodes.set(t.id, { gain, pan })
    })
    const nodes: AudioScheduledSourceNode[] = []
    let length = 0
    clips.forEach((c, i) => {
      const buf = buffers[i]
      const end = c.startSec + buf.duration
      length = Math.max(length, end)
      if (end <= offset) return
      const track = this.trackNodes.get(c.trackId)
      if (!track) return
      const clipGain = this.ctx.createGain()
      clipGain.gain.value = Math.pow(10, c.gainDb / 20)
      clipGain.connect(track.gain)
      const src = this.ctx.createBufferSource()
      src.buffer = buf
      src.connect(clipGain)
      src.start(when + Math.max(0, c.startSec - offset), Math.max(0, offset - c.startSec))
      nodes.push(src)
    })
    const endAt = loopEnd ?? length
    const stopper = this.ctx.createConstantSource()
    stopper.start(when)
    stopper.stop(when + Math.max(0.05, endAt - offset))
    stopper.onended = () => {
      if (this.session?.nodes.includes(stopper)) this.stop()
    }
    nodes.push(stopper)
    this.session = { mode: 'arrangement', startedAt: when, offset, loop: null, nodes, length }
    this.notify()
  }

  setTrackMix(id: string, gain: number, pan: number) {
    const t = this.trackNodes.get(id)
    if (!t) return
    t.gain.gain.setTargetAtTime(gain, this.ctx.currentTime, 0.015)
    t.pan.pan.setTargetAtTime(pan, this.ctx.currentTime, 0.015)
  }
}

/** Min/max pairs per bucket of BUCKET samples, channels averaged. */
export type Peaks = { min: Float32Array; max: Float32Array; bucketSec: number; duration: number }
const BUCKET = 256

export function computePeaks(buffer: AudioBuffer): Peaks {
  const n = Math.ceil(buffer.length / BUCKET)
  const min = new Float32Array(n)
  const max = new Float32Array(n)
  const chans = Array.from({ length: Math.min(2, buffer.numberOfChannels) }, (_, i) => buffer.getChannelData(i))
  const scale = 1 / chans.length
  for (let b = 0; b < n; b++) {
    let lo = 1
    let hi = -1
    const end = Math.min(buffer.length, (b + 1) * BUCKET)
    for (let i = b * BUCKET; i < end; i++) {
      let v = 0
      for (const c of chans) v += c[i]
      v *= scale
      if (v < lo) lo = v
      if (v > hi) hi = v
    }
    min[b] = lo
    max[b] = hi
  }
  return { min, max, bucketSec: BUCKET / buffer.sampleRate, duration: buffer.duration }
}

/** Draw peaks for the time window [t0, t1] into the full canvas. */
export function drawPeaks(canvas: HTMLCanvasElement, peaks: Peaks | undefined, t0: number, t1: number, color: string, gain = 1) {
  const dpr = window.devicePixelRatio || 1
  const w = Math.max(1, Math.round(canvas.clientWidth * dpr))
  const h = Math.max(1, Math.round(canvas.clientHeight * dpr))
  if (canvas.width !== w || canvas.height !== h) {
    canvas.width = w
    canvas.height = h
  }
  const g = canvas.getContext('2d')!
  g.clearRect(0, 0, w, h)
  if (!peaks || t1 <= t0) return
  const mid = h / 2
  g.fillStyle = color
  const secPerPx = (t1 - t0) / w
  for (let x = 0; x < w; x++) {
    const a = Math.floor((t0 + x * secPerPx) / peaks.bucketSec)
    const b = Math.max(a + 1, Math.floor((t0 + (x + 1) * secPerPx) / peaks.bucketSec))
    if (a >= peaks.min.length || b <= 0) continue
    let lo = 0
    let hi = 0
    for (let i = Math.max(0, a); i < Math.min(b, peaks.min.length); i++) {
      if (peaks.min[i] < lo) lo = peaks.min[i]
      if (peaks.max[i] > hi) hi = peaks.max[i]
    }
    const top = mid - Math.min(1, hi * gain) * mid * 0.95
    const bottom = mid - Math.max(-1, lo * gain) * mid * 0.95
    g.fillRect(x, top, 1, Math.max(1, bottom - top))
  }
}

export const engine = new AudioEngine()
