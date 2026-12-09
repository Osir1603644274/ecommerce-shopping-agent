import { ApiError } from './api'
import { withEventStream, type EventStreamResponse } from './eventStreamRequest'
import type { Snapshot } from './searchAgentView'

type Progress = Pick<Snapshot, 'jobId' | 'events' | 'draft' | 'traceRevision'>

// The Agent sends a comment heartbeat every ten seconds.
export const TURN_IDLE_MS = 35_000
export const MAX_FRAME_CHARS = 4 * 1024 * 1024
export function turnRetryDelay(attempt: number) {
  return Math.min(8000, 750 * 2 ** Math.min(attempt, 4))
}

export async function readTurnEvents(job: string, csrf: string, signal: AbortSignal,
  progress: (value: Progress) => void): Promise<Snapshot> {
  const idle = new AbortController()
  const active = AbortSignal.any([signal, idle.signal])
  let timer: ReturnType<typeof setTimeout>
  const touch = () => {
    clearTimeout(timer)
    timer = setTimeout(() => idle.abort(new Error('回答连接长时间未收到数据')), TURN_IDLE_MS)
  }
  touch()
  try {
    return await withEventStream('/api/commerce-demo/search-agent-v2/events/' + encodeURIComponent(job),
      csrf, active, response => readProgress(response, job, active, progress, touch))
  } finally {
    clearTimeout(timer!)
  }
}

async function readProgress(response: EventStreamResponse, job: string, signal: AbortSignal,
  progress: (value: Progress) => void, touch: () => void): Promise<Snapshot> {
  if (response.status < 200 || response.status >= 300) throw new ApiError('无法订阅本轮回答', response.status, null,
    response.status === 403 ? 'csrf validation failed' : null)
  if (!response.data || !String(response.headers['content-type']).includes('text/event-stream'))
    throw new Error('服务未返回事件流')
  const reader = response.data.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  const separator = /\r?\n\r?\n/g
  try {
    while (!signal.aborted) {
      const chunk = await reader.read()
      if (chunk.done) break
      if (chunk.value.length) touch()
      separator.lastIndex = Math.max(0, buffer.length - 3)
      buffer += decoder.decode(chunk.value, { stream: true })
      let boundary
      while ((boundary = separator.exec(buffer))) {
        if (boundary.index > MAX_FRAME_CHARS) throw new Error('单条进度事件过大')
        const lines = buffer.slice(0, boundary.index).split(/\r?\n/)
        buffer = buffer.slice(boundary.index + boundary[0].length)
        separator.lastIndex = 0
        const data = lines.filter(line => line.startsWith('data:')).map(line => line.slice(5)).join('\n')
        if (!data.trim()) continue
        const type = lines.find(line => line.startsWith('event:'))?.slice(6).trim()
        const value = JSON.parse(data)
        if (value.jobId !== job || type === 'superseded') throw new ApiError('当前对话已切换', 409)
        if (type === 'settled' && value.status !== 'running') return value as Snapshot
        if (type === 'progress') progress(value)
      }
      if (buffer.length > MAX_FRAME_CHARS) throw new Error('未结束的进度事件过大')
    }
    throw new Error('回答连接已中断')
  } finally {
    reader.releaseLock()
  }
}
