import axios, { type AxiosResponse } from 'axios'

export type EventStreamResponse = AxiosResponse<ReadableStream<Uint8Array> | null>

/** Keep the network request alive while the caller reads each SSE frame. */
export async function withEventStream<T>(
  url: string,
  csrf: string,
  signal: AbortSignal,
  consume: (response: EventStreamResponse) => Promise<T>,
  data?: { message: string; requestId: string },
): Promise<T> {
  const connection = new AbortController()
  let response: EventStreamResponse | undefined
  try {
    response = await axios.request<ReadableStream<Uint8Array> | null>({
      url,
      method: data ? 'POST' : 'GET',
      data,
      adapter: 'fetch',
      responseType: 'stream',
      withXSRFToken: false,
      signal: AbortSignal.any([signal, connection.signal]),
      headers: { Accept: 'text/event-stream', 'X-CSRF-Token': csrf },
      fetchOptions: { cache: 'no-store' },
      validateStatus: () => true,
    })
    return await consume(response)
  } finally {
    // A terminal event can arrive while the server still has the connection open.
    connection.abort()
    void response?.data?.cancel().catch(() => {})
  }
}
