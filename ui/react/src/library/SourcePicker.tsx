import { useEffect, useState } from 'react'
import { ArrowDownToLine, ChevronLeft } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { consumeSourceSearch } from './sourceSearch'
import type { SourceGroup } from './types'

type Props = {
  token?: string
  url: string
  title: string
  busy: boolean
  onBack: () => void
  onDownload: (source: string) => void
}

export function SourcePicker({ token, url, title, busy, onBack, onDownload }: Props) {
  const [filter, setFilter] = useState('all')
  const [sources, setSources] = useState<SourceGroup[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  useEffect(() => {
    const controller = new AbortController()
    const headers = new Headers()
    if (token) headers.set('Authorization', `Bearer ${token}`)
    void consumeSourceSearch(url, headers, controller.signal, event => {
      if (controller.signal.aborted) return
      if (event.type === 'search_started') {
        setSources(event.providers.map(provider => ({ ...provider, status: 'pending', streams: [] })))
      } else if (event.type === 'provider_result') {
        setSources(current => current.map(source => source.addon_url === event.addon_url
          ? { ...source, status: event.status, streams: event.streams } : source))
      } else if (event.type === 'search_error') setError(event.message)
    }).catch((caught: unknown) => {
      if (!controller.signal.aborted) setError(caught instanceof Error ? caught.message : 'Could not find sources.')
    }).finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [url, token])

  const available = sources.filter(source => source.streams.length)
  const visible = available.filter(source => filter === 'all' || source.addon_url === filter)
  const pending = sources.filter(source => source.status === 'pending').length
  const failed = sources.filter(source => source.status === 'error').length
  return <>
    <div className="source-browser-heading">
      <Button variant="ghost" size="icon-sm" aria-label="Back to list" onClick={onBack}><ChevronLeft /></Button>
      <strong>{title}</strong>
      <span>{available.length} sources{loading ? ` · ${pending} searching` : failed ? ` · ${failed} failed` : ''}</span>
    </div>
    <div className="source-browser-filter">
      <Select value={filter} onValueChange={value => setFilter(value || 'all')}>
        <SelectTrigger aria-label="Filter sources by add-on"><SelectValue>{available.find(source => source.addon_url === filter)?.name || 'All sources'}</SelectValue></SelectTrigger>
        <SelectContent><SelectItem value="all">All sources</SelectItem>{available.map(source => <SelectItem key={source.addon_url} value={source.addon_url}>{source.name}</SelectItem>)}</SelectContent>
      </Select>
    </div>
    {error && <p className="source-browser-message" role="alert">{error}</p>}
    {!error && !visible.length && <p className="source-browser-message" role="status">{loading ? 'Searching enabled add-ons…' : sources.length ? 'No sources found for this title.' : 'Enable a compatible stream provider in Add-ons.'}</p>}
    <div className="episode-source-results">
      {visible.map(source => <section className="episode-source-group" key={source.addon_url}>
        <div className="episode-source-provider"><strong>{source.name} · {source.streams.length}</strong>
          <Button size="sm" aria-label={`Download from ${source.name}`} disabled={busy} onClick={() => onDownload(source.addon_url)}><ArrowDownToLine />Download</Button>
        </div>
        {source.streams.map((stream, index) => <article className="episode-source-row" key={`${source.addon_url}-${stream.title}-${index}`}>
          <div className="episode-source-copy"><strong>{stream.quality}</strong><span>{stream.title}</span><small>{[stream.seeders != null ? `${stream.seeders} seeders` : '', stream.audio_tracks.length ? `Audio ${stream.audio_tracks.map(track => track.language ?? track.lang ?? 'unknown').join(', ')}` : '', stream.subtitle_tracks.length ? `Subtitles ${stream.subtitle_tracks.map(track => track.language ?? track.lang ?? 'unknown').join(', ')}` : ''].filter(Boolean).join(' · ')}</small></div>
        </article>)}
      </section>)}
    </div>
  </>
}
