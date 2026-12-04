import type { SourceGroup, SourceStream } from './types'

export type SourceSearchEvent =
  | { type: 'search_started'; providers: Pick<SourceGroup, 'addon_url' | 'name'>[] }
  | { type: 'provider_result'; addon_url: string; status: 'complete' | 'error'; streams: SourceStream[] }
  | { type: 'search_error'; message: string }
  | { type: 'search_complete' }

export async function consumeSourceSearch(
  url: string,
  headers: Headers,
  signal: AbortSignal,
  onEvent: (event: SourceSearchEvent) => void,
) {
  const response = await fetch(url, { headers, signal })
  if (!response.ok || !response.body) throw new Error('Could not find available sources.')

  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  let complete = false
  while (!complete) {
    const { value, done } = await reader.read()
    buffer += decoder.decode(value, { stream: !done })
    const chunks = buffer.split(/\r?\n\r?\n/)
    buffer = chunks.pop() ?? ''
    for (const chunk of chunks) {
      const data = chunk.split(/\r?\n/).find((line) => line.startsWith('data: '))?.slice(6)
      if (!data) continue
      const event = JSON.parse(data) as SourceSearchEvent
      onEvent(event)
      if (event.type === 'search_complete') complete = true
    }
    if (done) complete = true
  }
}
