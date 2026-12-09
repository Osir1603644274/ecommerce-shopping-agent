import axios from 'axios'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { readTurnEvents, TURN_IDLE_MS, MAX_FRAME_CHARS, turnRetryDelay } from './searchAgentStream'

const baseURL = axios.defaults.baseURL
beforeEach(() => { axios.defaults.baseURL = 'http://localhost' })
afterEach(() => { axios.defaults.baseURL = baseURL; vi.unstubAllGlobals(); vi.useRealTimers() })

it('renders UTF-8 drafts before completion and replaces a rejected draft', async () => {
  let pipe!: ReadableStreamDefaultController<Uint8Array>
  let request!: Request
  vi.stubGlobal('fetch', vi.fn(async (input: Request) => {
    request = input
    return new Response(new ReadableStream({ start(c) {
      pipe = c
      input.signal.addEventListener('abort', () => c.error(input.signal.reason), { once: true })
    } }), { headers: { 'Content-Type': 'text/event-stream' } })
  }))
  const seen: (string | null | undefined)[] = []
  const stream = readTurnEvents('job', 'csrf', new AbortController().signal, p => seen.push(p.draft))
  function emit(type: string, fields: object) {
    const bytes = new TextEncoder().encode(`event: ${type}\r\ndata: ${JSON.stringify({ jobId: 'job', ...fields })}\r\n\r\n`)
    for (const b of bytes) pipe.enqueue(Uint8Array.of(b))
  }
  await vi.waitFor(() => expect(pipe).toBeDefined())
  emit('progress', { draft: '先看这款', events: [] })
  await vi.waitFor(() => expect(seen).toEqual(['先看这款']))
  emit('progress', { draft: null, events: [] })
  emit('settled', { status: 'completed', draft: null })
  expect((await stream).status).toBe('completed')
  expect(seen).toEqual(['先看这款', null])
  expect(request.signal.aborted).toBe(true)
})

it('keeps comment heartbeats alive and aborts a silent connection', async () => {
  vi.useFakeTimers()
  let pipe!: ReadableStreamDefaultController<Uint8Array>
  let request!: Request
  vi.stubGlobal('fetch', vi.fn(async (input: Request) => {
    request = input
    return new Response(new ReadableStream({ start(c) {
      pipe = c
      input.signal.addEventListener('abort', () => c.error(input.signal.reason), { once: true })
    } }), { headers: { 'Content-Type': 'text/event-stream' } })
  }))
  const seen = vi.fn()
  const promise = readTurnEvents('job', 'csrf', new AbortController().signal, seen)
  const rejected = expect(promise).rejects.toThrow()
  await vi.advanceTimersByTimeAsync(TURN_IDLE_MS - 1000)
  pipe.enqueue(new TextEncoder().encode(':heartbeat\n\n'))
  await vi.advanceTimersByTimeAsync(TURN_IDLE_MS - 1000)
  expect(request.signal.aborted).toBe(false)
  await vi.advanceTimersByTimeAsync(1000)
  await rejected
  expect(request.signal.aborted).toBe(true)
  expect(seen).not.toHaveBeenCalled()
})

it.each(['', '\n\n'])('bounds a single event even if its separator arrives in the same chunk', async suffix => {
  vi.stubGlobal('fetch', vi.fn(async () => new Response('x'.repeat(MAX_FRAME_CHARS + 1) + suffix,
    { headers: { 'Content-Type': 'text/event-stream' } })))
  await expect(readTurnEvents('job', 'csrf', new AbortController().signal, vi.fn())).rejects.toThrow('过大')
})

it('backs off repeated transport failures and caps the delay', () => {
  expect([0, 1, 2, 3, 4, 99].map(turnRetryDelay)).toEqual([750, 1500, 3000, 6000, 8000, 8000])
})
