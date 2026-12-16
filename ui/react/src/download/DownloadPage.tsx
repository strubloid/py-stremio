import { useCallback, useEffect, useState } from 'react'
import { Activity, ArrowDownToLine, Check, Circle, HardDrive, Play, Plus, Search, Square, Wifi, Minus, X } from 'lucide-react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Progress } from '@/components/ui/progress'
import { Pagination, PaginationContent, PaginationItem, PaginationNext, PaginationPrevious } from '@/components/ui/pagination'
import { ScrollArea } from '@/components/ui/scroll-area'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Drawer, DrawerClose, DrawerContent, DrawerDescription, DrawerHeader, DrawerTitle } from '@/components/ui/drawer'
import { consumeSourceSearch } from '@/library/sourceSearch'
import type { LibraryEntry, LibraryMetadataRow, SourceGroup } from '@/library/types'

type DownloadEvent = {
  id: number
  message: string
  title?: string
  type?: string
  season?: number | null
  episode?: number | null
  current?: number
  total?: number
  downloaded?: number
  bytes_total?: number
  rate_bps?: number
  success?: boolean
  outcome?: string
  server_current?: number
  server_total?: number
  live_current?: number
  live_total?: number
  experimental_current?: number
  experimental_total?: number
  updated_at?: string
}

type DownloadPageProps = {
  entries: LibraryEntry[]
  events: DownloadEvent[]
  jobOutput: { id: number; message: string; timestamp: string; status?: string; item?: LibraryMetadataRow }[]
  running: boolean
  busy: boolean
  downloadThreads: number
  onDownloadThreadsChange: (threads: number) => Promise<boolean>
  activeWorkers: number | null
  onActiveWorkersChange: (threads: number) => void
  onStart: (job: 'configs' | 'download-quick') => void
  onStartItem: (item: Pick<LibraryEntry, 'kind' | 'id' | 'title'>, addonUrl?: string, episode?: number) => void
  token: string
  audioLanguage: string
  subtitleLanguages: string[]
  updating: boolean
  downloadRunning: boolean
  stopping: boolean
  onStopDownloads: () => void
}

export function DownloadPage({ entries, events, jobOutput, running, busy, downloadThreads, onDownloadThreadsChange, activeWorkers, onActiveWorkersChange, updating, downloadRunning, stopping, onStopDownloads, onStart, onStartItem, token, audioLanguage, subtitleLanguages }: DownloadPageProps) {
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [filter, setFilter] = useState('')
  const [activeTab, setActiveTab] = useState<'queue' | 'completed'>('queue')
  const [pageTab, setPageTab] = useState<'downloads' | 'library' | 'transfers'>('downloads')
  const [sourceDrawerOpen, setSourceDrawerOpen] = useState(false)
  const [sourcePage, setSourcePage] = useState(0)
  const [selectedEpisode, setSelectedEpisode] = useState<number | null>(null)
  const [selectedAddon, setSelectedAddon] = useState<string | null>(null)
  const [sources, setSources] = useState<SourceGroup[]>([])
  const [sourcesLoading, setSourcesLoading] = useState(false)
  const [sourcesError, setSourcesError] = useState<string | null>(null)
  const [sourceFilter, setSourceFilter] = useState('all')
  const [seriesPreferences, setSeriesPreferences] = useState<{ audio_language: string | null; subtitle_languages: string[] | null } | null>(null)
  const [savingThreads, setSavingThreads] = useState(false)
  const availableEntries = entries.filter((entry) => entry.enabled)
  const queue = availableEntries.filter((entry) => entry.missing > 0
    && !(entry.kind === 'season' && entry.season_watched))
    .filter((entry) => entry.title.toLowerCase().includes(filter.toLowerCase()))
  const completed = availableEntries.filter((entry) => entry.missing === 0)
  const displayedEntries = activeTab === 'queue' ? queue : completed
  const selected = displayedEntries.find((entry) => `${entry.kind}:${entry.id}` === selectedId)
  const selectedKind = selected?.kind
  const selectedItemId = selected?.id
  const selectedSeriesId = selected?.series_id
  const visibleSources = sourceFilter === 'all' ? sources.filter((source) => source.streams.length > 0) : sources.filter((source) => source.addon_url === sourceFilter)
  const sourceCount = visibleSources.reduce((count, source) => count + source.streams.length, 0)
  const sourcePageSize = 3
  const sourcePageCount = Math.ceil(visibleSources.length / sourcePageSize)
  const currentSourcePage = Math.min(sourcePage, Math.max(0, sourcePageCount - 1))
  const pageSources = visibleSources.slice(currentSourcePage * sourcePageSize, (currentSourcePage + 1) * sourcePageSize)
  const pendingSourceCount = sources.filter((source) => source.status === 'pending').length
  const failedSourceCount = sources.filter((source) => source.status === 'error').length
  const filteredSource = sources.find((source) => source.addon_url === sourceFilter)
  const sourceEmptyMessage = sourceFilter === 'all'
    ? sourcesLoading ? 'Searching providers…' : 'No sources found for this item.'
    : filteredSource?.status === 'pending' ? 'Searching this provider…'
      : filteredSource?.status === 'error' ? 'This provider could not be reached.'
        : 'No sources found from this provider.'
  const selectedEvents = selected ? events.filter((event) => event.title === selected.title
    && (selected.kind === 'movie' ? event.season == null : event.season === selected.season)) : []
  const selectedLatest = selectedEvents.at(-1)
  const selectedProgress = selectedLatest?.bytes_total && selectedLatest.bytes_total > 0
    ? Math.min(100, Math.round((selectedLatest.downloaded ?? 0) / selectedLatest.bytes_total * 100))
    : selectedLatest?.type === 'episode_done' && selectedLatest.success ? 100 : 0
  const current = events.filter((event) => event.type !== 'episode_done')
    .toSorted((left, right) => (right.updated_at ?? '').localeCompare(left.updated_at ?? ''))[0] ?? events.at(-1)
  const activeTransfers = events.filter((event) => event.type !== 'episode_done')
  const metadataRows = new Map<string, LibraryMetadataRow>()
  for (const line of jobOutput) {
    if (line.item) metadataRows.set(`${line.item.title}\0${line.item.season}`, line.item)
  }
  const downloadReportItems = jobOutput.filter((line) => line.message.startsWith('✓ Downloaded:') || line.message.startsWith('✗ Failed:'))
  const recentActivity = jobOutput.filter((line) => !line.item
    && !line.message.startsWith('Submitting ')
    && !line.message.startsWith('API accepted the job')
    && !line.message.startsWith('Starting download')
    && !line.message.startsWith('Download report:')
    && !line.message.startsWith('✓ Downloaded:')
    && !line.message.startsWith('✗ Failed:'))
  const libraryActivity = recentActivity.filter((line) => /library|metadata|scanning folders|managed folder|new season|series folder/i.test(line.message))
  const totalSpeed = activeTransfers.reduce((sum, event) => sum + (event.rate_bps ?? 0), 0)
  const threadCount = running && activeWorkers !== null ? activeWorkers : downloadThreads
  const formatBytes = (bytes: number) => bytes >= 1024 ** 3
    ? `${(bytes / 1024 ** 3).toFixed(1)} GB`
    : bytes >= 1024 ** 2 ? `${(bytes / 1024 ** 2).toFixed(1)} MB` : `${Math.round(bytes / 1024)} KB`
  const transferStatus = (event: DownloadEvent) => {
    if (event.outcome === 'cancelled') return 'Cancelled'
    if (event.type === 'episode_done') return event.success ? 'Complete' : 'Failed'
    if (event.type === 'bytes') return 'Downloading'
    if (event.server_total && event.server_current !== undefined && event.server_current < event.server_total) {
      return `Searching addons · ${event.server_current}/${event.server_total}`
    }
    if (event.live_total && event.live_current !== undefined && event.live_current < event.live_total) {
      return `Resolving streams · ${event.live_current}/${event.live_total}`
    }
    if (event.experimental_total && event.experimental_current !== undefined && event.experimental_current < event.experimental_total) {
      return `Searching extra sources · ${event.experimental_current}/${event.experimental_total}`
    }
    return 'Finding a source'
  }
  const targetEpisode = (item: LibraryEntry, latest?: DownloadEvent) => {
    if (item.kind !== 'season') return null
    const latestEvent = latest ?? events.filter((event) => event.title === item.title && event.season === item.season).at(-1)
    if (latestEvent?.episode != null
      && (latestEvent.type !== 'episode_done' || latestEvent.success === false)
      && !item.upcoming_episodes?.includes(latestEvent.episode)) {
      return latestEvent.episode
    }
    return item.missing_episodes?.find((episode) => !item.upcoming_episodes?.includes(episode))
      ?? item.episode_numbers?.find((episode) => !item.downloaded_episodes?.includes(episode) && !item.upcoming_episodes?.includes(episode))
      ?? null
  }

  const searchSources = useCallback(async (url: string, headers: Headers, signal: AbortSignal) => {
    setSourcesLoading(true)
    setSourcesError(null)
    setSources([])
    setSourceFilter('all')
    setSourcePage(0)
    try {
      await consumeSourceSearch(url, headers, signal, (event) => {
        if (event.type === 'search_started') {
          setSources(event.providers.map((provider) => ({ ...provider, status: 'pending', streams: [] })))
        } else if (event.type === 'provider_result') {
          setSources((current) => current.map((source) => source.addon_url === event.addon_url
            ? { ...source, status: event.status, streams: event.streams }
            : source))
        } else if (event.type === 'search_error') {
          setSourcesError(event.message)
        }
      })
    } catch (error) {
      if (!signal.aborted) setSourcesError(error instanceof Error ? error.message : 'Could not find available sources.')
    } finally {
      if (!signal.aborted) setSourcesLoading(false)
    }
  }, [])

  const startJob = (job: 'configs' | 'download-quick') => {
    setPageTab(job === 'configs' ? 'library' : 'downloads')
    onStart(job)
  }

  const startSelectedItem = (addonUrl = selectedAddon ?? undefined) => {
    if (!selected) return
    setSourceDrawerOpen(false)
    onStartItem({ kind: selected.kind, id: selected.id, title: selected.title }, addonUrl, selectedEpisode ?? undefined)
  }

  useEffect(() => {
    const controller = new AbortController()
    if (!sourceDrawerOpen || !selectedKind || selectedKind === 'season' || selectedItemId == null) return
    const headers = new Headers()
    if (token) headers.set('Authorization', `Bearer ${token}`)
    void searchSources(`/api/library/${selectedKind}/${selectedItemId}/sources/stream`, headers, controller.signal)
    return () => controller.abort()
  }, [searchSources, selectedKind, selectedItemId, sourceDrawerOpen, token])

  useEffect(() => {
    setSeriesPreferences(null)
    if (selectedKind !== 'season' || selectedSeriesId == null) return
    const headers = new Headers()
    if (token) headers.set('Authorization', `Bearer ${token}`)
    fetch(`/api/library/series/${selectedSeriesId}/preferences`, { headers })
      .then(async (response) => response.ok ? response.json() as Promise<{ audio_language: string | null; subtitle_languages: string[] | null }> : null)
      .then((preferences) => { if (preferences) setSeriesPreferences(preferences) })
      .catch(() => setSeriesPreferences(null))
  }, [selectedKind, selectedSeriesId, token])

  useEffect(() => {
    const controller = new AbortController()
    if (!sourceDrawerOpen || selectedKind !== 'season' || selectedItemId == null) return
    if (selectedEpisode == null) {
      setSources([])
      setSelectedAddon(null)
      setSourcesLoading(false)
      return
    }
    const headers = new Headers()
    if (token) headers.set('Authorization', `Bearer ${token}`)
    void searchSources(`/api/library/season/${selectedItemId}/sources/stream?episode=${selectedEpisode}`, headers, controller.signal)
    return () => controller.abort()
  }, [searchSources, selectedKind, selectedItemId, selectedEpisode, sourceDrawerOpen, token])

  const changeThreads = async (threads: number) => {
    setSavingThreads(true)
    await onDownloadThreadsChange(threads)
    setSavingThreads(false)
  }

  const showSources = (item: LibraryEntry) => {
    setActiveTab('queue')
    setSelectedId(`${item.kind}:${item.id}`)
    setSelectedEpisode(targetEpisode(item) ?? null)
    setSelectedAddon(null)
    setSources([])
    setSourcesError(null)
    setSourceFilter('all')
    setSourcePage(0)
    setSourceDrawerOpen(true)
  }

  const selectQueueItem = (itemId: string, toggleSelection = true) => {
    setSelectedId(toggleSelection && selectedId === itemId ? null : itemId)
    setSelectedEpisode(null)
    setSelectedAddon(null)
    setSources([])
    setSourcesError(null)
    setSourceFilter('all')
    setSourcePage(0)
  }

  return <section className="download-page">
    <header className="download-heading">
      <h1 className="download-title"><ArrowDownToLine size={17} />Download manager</h1>
      <div className="download-actions">
        <Button variant="outline" onClick={() => startJob('configs')} disabled={busy || updating}><ArrowDownToLine data-icon="inline-start" size={15} />{updating ? 'Updating library…' : 'Update library'}</Button>
        <Button className="download-start" onClick={() => startJob('download-quick')} disabled={busy || running}><Play data-icon="inline-start" size={15} />{running ? 'Downloads running' : busy ? 'Starting…' : 'Download all'}</Button>
        {downloadRunning && <Button variant="destructive" onClick={onStopDownloads} disabled={stopping}><Square data-icon="inline-start" size={14} />{stopping ? 'Stopping…' : 'Stop downloads'}</Button>}
      </div>
    </header>
      <div className="download-summary"><div><span className="download-summary-icon is-live"><Wifi size={16} /></span><span><strong>{running ? 'Downloads running' : updating ? 'Library update running' : 'Ready when you are'}</strong><small>{current?.message ?? (updating ? 'The library list refreshes as the update completes.' : 'Downloads keep running if you leave this page.')}</small></span></div><div><strong>{queue.length}</strong><span>missing library items</span></div><div><strong>{(totalSpeed / 1_000_000).toFixed(1)}<small> MB/s</small></strong><span>live speed</span></div><div><strong>{queue.reduce((sum, item) => sum + item.missing, 0)}</strong><span>episodes left</span></div><div className="download-thread-control"><span><strong>Simultaneous downloads</strong><small>{running ? 'Applies to this session' : 'Default for new jobs'}</small></span><div><Button variant="outline" size="icon-sm" aria-label="Decrease simultaneous downloads" disabled={threadCount <= 1 || (running ? activeWorkers === null : savingThreads)} onClick={() => running ? onActiveWorkersChange(Math.max(1, threadCount - 1)) : void changeThreads(Math.max(1, threadCount - 1))}><Minus /></Button><strong>{threadCount}</strong><Button variant="outline" size="icon-sm" aria-label="Increase simultaneous downloads" disabled={threadCount >= 16 || (running ? activeWorkers === null : savingThreads)} onClick={() => running ? onActiveWorkersChange(Math.min(16, threadCount + 1)) : void changeThreads(Math.min(16, threadCount + 1))}><Plus /></Button></div></div></div>
    <Tabs value={pageTab} onValueChange={(value) => setPageTab(value as typeof pageTab)} className="download-manager-tabs" orientation="vertical">
      <div className="download-rail">
      <TabsList className="download-page-tabs" variant="line" aria-label="Download manager sections">
        <TabsTrigger value="downloads">Downloads <span>{activeTransfers.length}</span></TabsTrigger>
        <TabsTrigger value="transfers">Transfers <span>{events.length}</span></TabsTrigger>
        <TabsTrigger value="library">Library <span>{metadataRows.size}</span></TabsTrigger>
      </TabsList>
      <aside className="download-queue-panel">
        <div className="download-panel-heading"><div><h2>Library queue</h2><Badge variant="outline">{queue.length}</Badge></div></div>
        <div className="download-tabs"><button className={activeTab === 'queue' ? 'is-active' : ''} onClick={() => setActiveTab('queue')}>Missing <span>{queue.length}</span></button><button className={activeTab === 'completed' ? 'is-active' : ''} onClick={() => setActiveTab('completed')}>Complete <span>{completed.length}</span></button></div>
        <label className="download-search"><Search size={15} /><Input aria-label="Filter downloads" placeholder="Find in downloads" value={filter} onChange={(event) => setFilter(event.target.value)} /></label>
        <div className="download-queue-list">{displayedEntries.map((item) => {
          const itemId = `${item.kind}:${item.id}`
          const isSelected = selectedId === itemId
           return <button key={itemId} className={`download-queue-item ${isSelected ? 'is-selected' : ''}`} aria-pressed={isSelected} onClick={() => selectQueueItem(itemId)}>
          <span className={`download-queue-status ${running && current?.title === item.title ? 'is-active' : ''}`}>{running && current?.title === item.title ? <ArrowDownToLine size={14} /> : activeTab === 'completed' ? <Check size={14} /> : <Circle size={9} />}</span><span className="download-queue-copy"><strong>{item.title}</strong><small>{item.kind === 'movie' ? 'Movie' : `Season ${String(item.season ?? 1).padStart(2, '0')}`} · {activeTab === 'completed' ? 'Complete' : `${item.missing} episodes remaining`}</small></span><span className="download-queue-trailing">{!item.enabled && activeTab === 'queue' ? <Badge variant="outline">Disabled</Badge> : `${item.downloaded}/${item.total}`}</span>
        </button>
        })}{displayedEntries.length === 0 && <p className="download-queue-empty">{activeTab === 'queue' ? 'No missing items in the library.' : 'No fully downloaded items yet.'}</p>}</div>
        <div className="queue-footer"><HardDrive size={15} /><span>Library storage</span><strong>{entries.reduce((sum, entry) => sum + entry.downloaded, 0)} files</strong></div>
      </aside>
      </div>
      <TabsContent value="downloads" className="download-workflow-content">
      <div className="download-detail-column">
        <section className="download-sources-panel download-items-panel">
          <div className="download-sources-heading"><div><p className="download-eyebrow"><ArrowDownToLine size={14} /> DOWNLOADS</p><h2>{running ? 'Downloads in progress' : 'Ready to download'}</h2><p>{running ? 'Live progress for each item. Expand an item for transfer details.' : 'Choose an item from the queue to start only that download.'}</p></div></div>
          {selected ? <div className="download-selected-item">
            <div className="download-selected-heading">
              <span className={`download-queue-status ${selectedLatest && selectedLatest.type !== 'episode_done' ? 'is-active' : ''}`}>
                {selectedLatest && selectedLatest.type !== 'episode_done' ? <ArrowDownToLine size={16} /> : activeTab === 'completed' ? <Check size={16} /> : <Circle size={10} />}
              </span>
              <div><p className="download-eyebrow">{activeTab === 'queue' ? 'SELECTED FROM QUEUE' : 'COMPLETED ITEM'}</p><div className="download-selected-title"><h3>{selected.title}</h3>{targetEpisode(selected, selectedLatest) != null && <Badge variant="outline">S{String(selected.season ?? 1).padStart(2, '0')}E{String(targetEpisode(selected, selectedLatest)).padStart(2, '0')}</Badge>}</div><p>{selected.kind === 'movie' ? 'Movie' : `Season ${String(selected.season ?? 1).padStart(2, '0')}`}{selectedLatest ? ` · ${transferStatus(selectedLatest)}` : ''}</p></div>
            </div>
            <div className="download-selected-stats"><div><strong>{selected.missing}</strong><span>{selected.kind === 'movie' ? 'movie to download' : 'episodes to download'}</span></div><div><strong>{selected.downloaded}/{selected.total}</strong><span>already in your library</span></div></div>
            {selectedLatest && <div className="download-selected-progress"><div><span>{selectedLatest.season != null && selectedLatest.episode != null ? `S${String(selectedLatest.season).padStart(2, '0')}E${String(selectedLatest.episode).padStart(2, '0')}` : 'Movie'}</span><span>{selectedLatest.type === 'episode_done' ? selectedLatest.success ? 'Complete' : 'Failed' : `${selectedProgress}%`}</span></div><Progress value={selectedProgress} aria-label={`${selected.title} progress`} /></div>}
              {activeTab === 'queue' && <div className="download-language-summary"><span>Audio <strong>{seriesPreferences?.audio_language ?? audioLanguage ?? 'Any'}</strong></span><span>Subtitles <strong>{(seriesPreferences?.subtitle_languages ?? subtitleLanguages).length ? (seriesPreferences?.subtitle_languages ?? subtitleLanguages).join(', ') : 'None selected'}</strong></span></div>}
              <p className="download-selected-note">{activeTab === 'queue' ? selected.kind === 'season' ? selectedLatest?.episode != null && (selectedLatest.type !== 'episode_done' || selectedLatest.success === false) ? `Open sources for S${String(selected.season ?? 1).padStart(2, '0')}E${String(selectedLatest.episode).padStart(2, '0')}.` : `Open sources for the next missing episode of ${selected.title}.` : `Open Sources to view streams for ${selected.title}.` : 'This item is already complete.'}</p>
              {activeTab === 'queue' && <Button size="sm" onClick={() => showSources(selected)} disabled={busy || running}><Wifi data-icon="inline-start" size={14} />View available sources</Button>}
          </div> : displayedEntries.length > 0 ? <div className="download-items-list">{displayedEntries.map((item) => {
            const itemEvents = events.filter((event) => event.title === item.title
              && (item.kind === 'movie' ? event.season == null : event.season === item.season))
            const latest = itemEvents.at(-1)
            const itemProgress = latest?.bytes_total && latest.bytes_total > 0
              ? Math.min(100, Math.round((latest.downloaded ?? 0) / latest.bytes_total * 100))
              : latest?.type === 'episode_done' && latest.success ? 100 : 0
            const episode = latest?.season != null && latest.episode != null
              ? `S${String(latest.season).padStart(2, '0')}E${String(latest.episode).padStart(2, '0')}`
              : item.kind === 'movie' ? 'Movie' : `${item.missing} episodes remaining`
            const target = targetEpisode(item, latest)
            const itemStatus = latest && (latest.type !== 'episode_done' || latest.success === false) ? ` · ${transferStatus(latest)}` : ''
            return <article className="download-item-card" key={`${item.kind}-${item.id}`}>
              <div className="download-item-copy"><span className={`download-queue-status ${latest && latest.type !== 'episode_done' ? 'is-active' : ''}`}>{latest && latest.type !== 'episode_done' ? <ArrowDownToLine size={14} /> : activeTab === 'completed' ? <Check size={14} /> : <Circle size={9} />}</span><div><span className="download-item-title"><strong>{item.title}</strong>{target != null && <Badge variant="outline">S{String(item.season ?? 1).padStart(2, '0')}E{String(target).padStart(2, '0')}</Badge>}</span><small>{episode}{itemStatus}</small></div></div>
              <div className="download-item-progress"><Progress value={itemProgress} aria-label={`${item.title} progress`} /><span>{latest ? `${itemProgress}%` : activeTab === 'completed' ? 'Complete' : `${item.downloaded}/${item.total}`}</span></div>
              {activeTab === 'queue' && <Button size="sm" onClick={() => showSources(item)} disabled={busy || running} aria-label={`Choose a source for ${item.title}`}>Sources</Button>}
              <Button variant="outline" size="sm" onClick={() => selectQueueItem(`${item.kind}:${item.id}`, false)} aria-label={`Show ${item.title} download details`}><Activity data-icon="inline-start" />Details</Button>
            </article>
          })}</div> : <p className="download-queue-empty">{activeTab === 'queue' ? updating ? 'Updating the library…' : 'No missing items in the library.' : 'No fully downloaded items yet.'}</p>}
          <div className="source-note">Library updates and downloads run independently. Downloads can be stopped while an update continues.</div>
        </section>
      </div>
      </TabsContent>
      <TabsContent value="transfers" className="download-workflow-content">
      <section className="download-inline-activity"><h2>Transfer activity</h2>
      {events.length > 0 ? <div className="download-live-transfer-list">{events.map((event) => {
        const episode = event.season != null && event.episode != null ? `S${String(event.season).padStart(2, '0')}E${String(event.episode).padStart(2, '0')}` : 'Movie'
        const percentage = event.bytes_total && event.bytes_total > 0 ? Math.min(100, Math.round((event.downloaded ?? 0) / event.bytes_total * 100)) : event.type === 'episode_done' && event.success ? 100 : null
        return <article className="download-live-transfer" key={event.id}><div className="download-live-transfer-heading"><strong>{event.title} · {episode}</strong><Badge variant={event.type === 'episode_done' ? event.success ? 'secondary' : 'destructive' : 'outline'}>{transferStatus(event)}</Badge></div><Progress value={percentage} aria-label={`${event.title} ${episode} progress`} className="download-transfer-progress" /><div className="download-live-transfer-stats"><span>{percentage === null ? 'Progress sizing' : `${percentage}%`}</span><span>{event.downloaded ? formatBytes(event.downloaded) : 'Waiting for data'}{event.bytes_total ? ` / ${formatBytes(event.bytes_total)}` : ''}</span><span>{event.rate_bps ? `${(event.rate_bps / 1_000_000).toFixed(1)} MB/s` : '—'}</span></div></article>
      })}</div> : <p className="download-queue-empty">{running ? 'Waiting for transfer updates…' : 'No download activity yet.'}</p>}
      {downloadRunning && <Button variant="destructive" onClick={onStopDownloads} disabled={stopping}><Square data-icon="inline-start" size={14} />{stopping ? 'Stopping…' : 'Stop downloads'}</Button>}
      {downloadReportItems.map((line) => <p className={line.message.startsWith('✗') ? 'is-failed' : ''} key={line.id}>{line.message.slice(2)}</p>)}
      </section>
      </TabsContent>
      <TabsContent value="library" className="download-workflow-content">
      <section className="download-inline-activity"><h2>Library update activity</h2>
      {metadataRows.size > 0 && <Table className="download-job-table"><TableHeader><TableRow><TableHead>Series</TableHead><TableHead>Season</TableHead><TableHead>Episodes</TableHead><TableHead>IMDb</TableHead><TableHead>Status</TableHead></TableRow></TableHeader><TableBody>{[...metadataRows].map(([key, item]) => <TableRow key={key}><TableCell className="download-job-cell-title">{item.title}</TableCell><TableCell>{item.season}</TableCell><TableCell>{item.episodes}</TableCell><TableCell>{item.imdb_id}</TableCell><TableCell><Badge variant={item.status === 'Failed' ? 'destructive' : item.status === 'Checking' ? 'outline' : 'secondary'}>{item.status}</Badge></TableCell></TableRow>)}</TableBody></Table>}
      {libraryActivity.map((line) => <p className={line.message.startsWith('✗') ? 'is-failed' : ''} key={line.id}><time>{new Date(line.timestamp).toLocaleTimeString()} </time>{line.message}</p>)}
      {!metadataRows.size && !libraryActivity.length && <p className="download-queue-empty">{updating ? jobOutput.at(-1)?.message ?? 'Library update in progress…' : 'No library update activity yet.'}</p>}
      </section>
      </TabsContent>
    </Tabs>
    <Drawer open={sourceDrawerOpen} onOpenChange={setSourceDrawerOpen} swipeDirection="right">
      <DrawerContent className="download-source-drawer">
        <DrawerHeader className="download-source-drawer-header">
          <div>
            <p className="download-eyebrow"><Wifi size={14} /> SOURCE PICKER</p>
            <DrawerTitle>{selected ? selected.kind === 'season' && selectedEpisode != null ? `S${String(selected.season ?? 1).padStart(2, '0')}E${String(selectedEpisode).padStart(2, '0')} · ${selected.title}` : selected.title : 'Choose an item'}</DrawerTitle>
            <DrawerDescription>{!selected ? 'Select a missing library item to find available streams.' : selected.kind === 'season' && selectedEpisode == null ? 'No missing episode number is available. Update the library to refresh its episode list.' : sourcesLoading ? `${pendingSourceCount} add-ons are still loading` : `${sourceCount} streams${failedSourceCount ? ` · ${failedSourceCount} failed` : ''}`}</DrawerDescription>
          </div>
          <DrawerClose render={<Button variant="ghost" size="icon" aria-label="Close source picker"><X /></Button>} />
        </DrawerHeader>
        <aside className="download-source-drawer-body" aria-label="Available download sources">
        {selected && activeTab === 'queue' ? <>
          {(selected.kind === 'movie' || selectedEpisode != null) && <div className="download-source-list"><div className="download-source-list-heading"><strong>Available streams</strong><div className="download-source-list-controls"><Select value={sourceFilter} onValueChange={(value) => { setSourceFilter(value || 'all'); setSourcePage(0) }}><SelectTrigger aria-label="Filter sources by provider"><SelectValue /></SelectTrigger><SelectContent><SelectItem value="all">All</SelectItem>{sources.filter((source) => source.streams.length > 0 || source.status === 'pending').map((source) => <SelectItem key={source.addon_url} value={source.addon_url}>{source.name}{source.streams.length ? ` · ${source.streams.length}` : source.status === 'pending' ? ' · searching' : ''}</SelectItem>)}</SelectContent></Select><span>{sourceCount} streams{sourcesLoading && pendingSourceCount ? ` · ${pendingSourceCount} searching` : ''}{failedSourceCount ? ` · ${failedSourceCount} failed` : ''}</span></div></div>
             {sourcesError && <p className="download-source-empty" role="alert">{sourcesError}</p>}
             {!sourcesError && sourceCount === 0 && <p className="download-source-empty">{sourceEmptyMessage}</p>}
              {sourceCount > 0 && <ScrollArea className="download-source-results" aria-label="Available source providers">
                <div className="download-source-result-groups">{pageSources.map((source) => <section className="download-source-group" key={source.addon_url}>
                  <div className="download-source-group-heading"><strong>{source.name}</strong><Badge variant="outline">{source.streams.length} {source.streams.length === 1 ? 'stream' : 'streams'}</Badge>{source.status === 'pending' && <small>Searching…</small>}</div>
                  <ScrollArea className="download-source-group-streams" aria-label={`${source.name} streams`}>
                    <div className="download-source-stream-list">{source.streams.map((stream, index) => {
                      const streamDetails = [
                        stream.seeders != null ? `${stream.seeders.toLocaleString()} seeders` : '',
                        stream.audio_tracks.length ? `Audio: ${stream.audio_tracks.map((track) => track.language ?? track.lang ?? 'unknown').join(', ')}` : '',
                        stream.subtitle_tracks.length ? `Subtitles: ${stream.subtitle_tracks.map((track) => track.language ?? track.lang ?? 'unknown').join(', ')}` : '',
                      ].filter(Boolean).join(' · ')
                      return <article className="download-source-stream" key={`${source.addon_url}-${index}`}>
                        <div><strong>{stream.quality}</strong><small>{stream.title}</small>{streamDetails && <small>{streamDetails}</small>}</div>
                        <Button variant="outline" size="icon-sm" aria-label={`Download using ${source.name}: ${stream.quality}`} title={`Download using ${source.name}`} onClick={() => { setSelectedAddon(source.addon_url); startSelectedItem(source.addon_url) }} disabled={busy || running}><ArrowDownToLine /></Button>
                      </article>
                    })}</div>
                  </ScrollArea>
                </section>)}</div>
              </ScrollArea>}
              {sourcePageCount > 1 && <Pagination className="download-source-pagination" aria-label="Source result pages"><PaginationContent>
                <PaginationItem><PaginationPrevious href="#source-page-previous" text="Previous" aria-disabled={currentSourcePage === 0} className={currentSourcePage === 0 ? 'pointer-events-none opacity-50' : ''} onClick={(event) => { event.preventDefault(); setSourcePage(Math.max(0, currentSourcePage - 1)) }} /></PaginationItem>
                <PaginationItem><span className="download-source-page-label">Page {currentSourcePage + 1} of {sourcePageCount}</span></PaginationItem>
                <PaginationItem><PaginationNext href="#source-page-next" text="Next" aria-disabled={currentSourcePage >= sourcePageCount - 1} className={currentSourcePage >= sourcePageCount - 1 ? 'pointer-events-none opacity-50' : ''} onClick={(event) => { event.preventDefault(); setSourcePage(Math.min(sourcePageCount - 1, currentSourcePage + 1)) }} /></PaginationItem>
              </PaginationContent></Pagination>}
          </div>}
          {selected.kind === 'season' && selectedEpisode == null && <p className="download-source-empty">No missing episode number is available. Update the library to refresh this season’s episode list.</p>}
        </> : <p className="download-source-empty">Select a missing item from the queue to find its available sources.</p>}
        <p className="source-note">Only the selected episode or movie will be sent to the provider you choose.</p>
        </aside>
      </DrawerContent>
    </Drawer>
  </section>
}
