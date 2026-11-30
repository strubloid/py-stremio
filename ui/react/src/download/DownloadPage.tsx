import { useEffect, useRef, useState } from 'react'
import { Activity, AlertCircle, ArrowDownToLine, Check, ChevronDown, ChevronUp, Circle, HardDrive, LoaderCircle, Play, Plus, Search, Square, Wifi, X, Minus } from 'lucide-react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Drawer, DrawerClose, DrawerContent, DrawerDescription, DrawerHeader, DrawerTitle } from '@/components/ui/drawer'
import { Input } from '@/components/ui/input'
import { Progress } from '@/components/ui/progress'
import { ResizableHandle, ResizablePanel, ResizablePanelGroup } from '@/components/ui/resizable'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import type { LibraryEntry, LibraryMetadataRow } from '@/library/types'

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
  updating: boolean
  downloadRunning: boolean
  stopping: boolean
  onStopDownloads: () => void
}

export function DownloadPage({ entries, events, jobOutput, running, busy, downloadThreads, onDownloadThreadsChange, activeWorkers, onActiveWorkersChange, updating, downloadRunning, stopping, onStopDownloads, onStart }: DownloadPageProps) {
  const [selectedId, setSelectedId] = useState<number | null>(null)
  const [filter, setFilter] = useState('')
  const [activeTab, setActiveTab] = useState<'queue' | 'completed'>('queue')
  const [logOpen, setLogOpen] = useState(false)
  const [logDismissed, setLogDismissed] = useState(false)
  const [savingThreads, setSavingThreads] = useState(false)
  const logViewport = useRef<HTMLDivElement>(null)
  const availableEntries = entries.filter((entry) => entry.enabled)
  const queue = availableEntries.filter((entry) => entry.missing > 0
    && !(entry.kind === 'season' && entry.season_watched))
    .filter((entry) => entry.title.toLowerCase().includes(filter.toLowerCase()))
  const completed = availableEntries.filter((entry) => entry.missing === 0)
  const selected = queue.find((entry) => entry.id === selectedId) ?? queue[0]
  const current = events.filter((event) => event.type !== 'episode_done')
    .toSorted((left, right) => (right.updated_at ?? '').localeCompare(left.updated_at ?? ''))[0] ?? events.at(-1)
  const activeTransfers = events.filter((event) => event.type !== 'episode_done')
  const working = running || updating || busy
  const metadataRows = new Map<string, LibraryMetadataRow>()
  for (const line of jobOutput) {
    if (line.item) metadataRows.set(`${line.item.title}\0${line.item.season}`, line.item)
  }
  const drawerDescription = events.length
    ? `Live transfer progress · ${activeTransfers.length} active download(s). You can close this drawer and the job will continue.`
    : working
      ? `Live library activity · ${metadataRows.size} folder(s) checked so far. You can close this drawer and the job will continue.`
      : `Activity from the most recent job · ${metadataRows.size} folder(s) checked.`
  const downloadSummary = jobOutput.find((line) => line.message.startsWith('Download report:'))
  const downloadReportItems = jobOutput.filter((line) => line.message.startsWith('✓ Downloaded:') || line.message.startsWith('✗ Failed:'))
  const recentActivity = jobOutput.filter((line) => !line.item
    && !line.message.startsWith('Submitting ')
    && !line.message.startsWith('API accepted the job')
    && !line.message.startsWith('Starting download')
    && !line.message.startsWith('Download report:')
    && !line.message.startsWith('✓ Downloaded:')
    && !line.message.startsWith('✗ Failed:'))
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

  useEffect(() => {
    if (logViewport.current) logViewport.current.scrollTop = logViewport.current.scrollHeight
  }, [jobOutput])

  const startJob = (job: 'configs' | 'download-quick') => {
    setLogDismissed(false)
    if (job !== 'configs') setLogOpen(true)
    onStart(job)
  }

  const changeThreads = async (threads: number) => {
    setSavingThreads(true)
    await onDownloadThreadsChange(threads)
    setSavingThreads(false)
  }

  return <section className="download-page">
    <header className="download-heading">
      <div><p className="download-eyebrow"><ArrowDownToLine size={14} /> DOWNLOAD MANAGER</p><h1>Your library, ready to download.</h1><p>The library is the source of truth for missing episodes and movies.</p></div>
      <div className="download-actions">
        <Button variant="outline" onClick={() => startJob('configs')} disabled={busy || updating}><ArrowDownToLine data-icon="inline-start" size={15} />{updating ? 'Updating library…' : 'Update library'}</Button>
        <Button variant="outline" onClick={() => { setLogDismissed(false); setLogOpen(true) }}><Activity data-icon="inline-start" size={15} />View activity</Button>
        <Button className="download-start" onClick={() => startJob('download-quick')} disabled={busy || running}><Play data-icon="inline-start" size={15} />{running ? 'Downloads running' : busy ? 'Starting…' : 'Download'}</Button>
        {downloadRunning && <Button variant="destructive" onClick={onStopDownloads} disabled={stopping}><Square data-icon="inline-start" size={14} />{stopping ? 'Stopping…' : 'Stop downloads'}</Button>}
      </div>
    </header>
      <div className="download-summary"><div><span className="download-summary-icon is-live"><Wifi size={16} /></span><span><strong>{running ? 'Downloads running in background' : updating ? 'Library update running' : 'Ready when you are'}</strong><small>{current?.message ?? (updating ? 'The library list refreshes as the update completes.' : 'Downloads keep running if you leave this page.')}</small></span></div><div><strong>{queue.length}</strong><span>missing library items</span></div><div><strong>{(totalSpeed / 1_000_000).toFixed(1)}<small> MB/s</small></strong><span>live speed</span></div><div><strong>{queue.reduce((sum, item) => sum + item.missing, 0)}</strong><span>episodes left</span></div><div className="download-thread-control"><span><strong>Simultaneous downloads</strong><small>{running ? 'Applies to this session' : 'Default for new jobs'}</small></span><div><Button variant="outline" size="icon-sm" aria-label="Decrease simultaneous downloads" disabled={threadCount <= 1 || (running ? activeWorkers === null : savingThreads)} onClick={() => running ? onActiveWorkersChange(Math.max(1, threadCount - 1)) : void changeThreads(Math.max(1, threadCount - 1))}><Minus /></Button><strong>{threadCount}</strong><Button variant="outline" size="icon-sm" aria-label="Increase simultaneous downloads" disabled={threadCount >= 16 || (running ? activeWorkers === null : savingThreads)} onClick={() => running ? onActiveWorkersChange(Math.min(16, threadCount + 1)) : void changeThreads(Math.min(16, threadCount + 1))}><Plus /></Button></div></div></div>
    <div className="download-layout">
      <aside className="download-queue-panel">
        <div className="download-panel-heading"><div><h2>Library queue</h2><Badge variant="outline">{queue.length}</Badge></div></div>
        <div className="download-tabs"><button className={activeTab === 'queue' ? 'is-active' : ''} onClick={() => setActiveTab('queue')}>Missing <span>{queue.length}</span></button><button className={activeTab === 'completed' ? 'is-active' : ''} onClick={() => setActiveTab('completed')}>Complete <span>{completed.length}</span></button></div>
        <label className="download-search"><Search size={15} /><Input aria-label="Filter downloads" placeholder="Find in downloads" value={filter} onChange={(event) => setFilter(event.target.value)} /></label>
        <div className="download-queue-list">{(activeTab === 'queue' ? queue : completed).map((item) => <button key={`${item.kind}-${item.id}`} className={`download-queue-item ${selected?.id === item.id && activeTab === 'queue' ? 'is-selected' : ''}`} onClick={() => { setSelectedId(item.id); setActiveTab('queue') }}>
          <span className={`download-queue-status ${running && current?.title === item.title ? 'is-active' : ''}`}>{running && current?.title === item.title ? <ArrowDownToLine size={14} /> : activeTab === 'completed' ? <Check size={14} /> : <Circle size={9} />}</span><span className="download-queue-copy"><strong>{item.title}</strong><small>{item.kind === 'movie' ? 'Movie' : `Season ${String(item.season ?? 1).padStart(2, '0')}`} · {activeTab === 'completed' ? 'Complete' : `${item.missing} episodes remaining`}</small></span><span className="download-queue-trailing">{!item.enabled && activeTab === 'queue' ? <Badge variant="outline">Disabled</Badge> : `${item.downloaded}/${item.total}`}</span>
        </button>)}{(activeTab === 'queue' ? queue : completed).length === 0 && <p className="download-queue-empty">{activeTab === 'queue' ? 'No missing items in the library.' : 'No fully downloaded items yet.'}</p>}</div>
        <div className="queue-footer"><HardDrive size={15} /><span>Library storage</span><strong>{entries.reduce((sum, entry) => sum + entry.downloaded, 0)} files</strong></div>
      </aside>
      <div className="download-detail-column">
        <section className="download-sources-panel download-items-panel">
          <div className="download-sources-heading"><div><p className="download-eyebrow"><ArrowDownToLine size={14} /> DOWNLOADS</p><h2>{running ? 'Downloading your library' : 'Ready to download'}</h2><p>{running ? 'Live progress for each item. Expand an item for transfer details.' : 'Start a download to see item-by-item progress here.'}</p></div></div>
          <div className="download-items-list">{(activeTab === 'queue' ? queue : completed).map((item) => {
            const itemEvents = events.filter((event) => event.title === item.title)
            const latest = itemEvents.at(-1)
            const itemProgress = latest?.bytes_total && latest.bytes_total > 0
              ? Math.min(100, Math.round((latest.downloaded ?? 0) / latest.bytes_total * 100))
              : latest?.type === 'episode_done' && latest.success ? 100 : 0
            const episode = latest?.season != null && latest.episode != null
              ? `S${String(latest.season).padStart(2, '0')}E${String(latest.episode).padStart(2, '0')}`
              : item.kind === 'movie' ? 'Movie' : `${item.missing} episodes remaining`
            return <article className="download-item-card" key={`${item.kind}-${item.id}`}>
              <div className="download-item-copy"><span className={`download-queue-status ${latest && latest.type !== 'episode_done' ? 'is-active' : ''}`}>{latest && latest.type !== 'episode_done' ? <ArrowDownToLine size={14} /> : activeTab === 'completed' ? <Check size={14} /> : <Circle size={9} />}</span><div><strong>{item.title}</strong><small>{episode}{latest ? ` · ${transferStatus(latest)}` : ''}</small></div></div>
              <div className="download-item-progress"><Progress value={itemProgress} aria-label={`${item.title} progress`} /><span>{latest ? `${itemProgress}%` : activeTab === 'completed' ? 'Complete' : `${item.downloaded}/${item.total}`}</span></div>
              <Button variant="outline" size="sm" onClick={() => { setSelectedId(item.id); setLogDismissed(false); setLogOpen(true) }} aria-label={`Expand ${item.title} download details`}>{logOpen && selected?.id === item.id ? <ChevronUp data-icon="inline-start" /> : <ChevronDown data-icon="inline-start" />}Details</Button>
            </article>
          })}{(activeTab === 'queue' ? queue : completed).length === 0 && <p className="download-queue-empty">{activeTab === 'queue' ? updating ? 'Updating the library…' : 'No missing items in the library.' : 'No fully downloaded items yet.'}</p>}</div>
          <div className="source-note">Library updates and downloads run independently. Downloads can be stopped while an update continues.</div>
        </section>
      </div>
    </div>
    <Drawer open={logOpen || (running && !logDismissed)} onOpenChange={(open) => {
      setLogOpen(open)
      if (!open) setLogDismissed(true)
    }}>
      <DrawerContent className={`download-job-drawer ${activeTransfers.length >= 4 ? 'has-many-transfers' : ''}`}>
        <DrawerHeader className="download-job-header">
          <div><span className={`download-job-indicator ${working ? 'is-running' : ''}`} />
            <DrawerTitle>{working ? 'Job in progress' : 'Job activity'}</DrawerTitle>
            <DrawerDescription>{jobOutput.at(-1)?.message ?? drawerDescription}</DrawerDescription>
          </div>
          <div className="download-job-header-actions">
            {downloadRunning && <Button variant="destructive" size="sm" onClick={onStopDownloads} disabled={stopping}><Square data-icon="inline-start" size={14} />{stopping ? 'Stopping…' : 'Stop downloads'}</Button>}
            <DrawerClose render={<Button variant="ghost" size="icon" aria-label="Close job output"><X /></Button>} />
          </div>
        </DrawerHeader>
        <ResizablePanelGroup key={activeTransfers.length >= 4 ? 'expanded-transfers' : 'standard-transfers'} orientation="vertical" className="download-job-panels">
        <ResizablePanel defaultSize={activeTransfers.length >= 4 ? '72%' : '60%'} minSize="30%" className="download-job-transfer-panel">
          {events.length > 0 && <section className="download-live-transfers" aria-label="Episode download progress">
            <header><strong>Episode transfers</strong><Badge variant="outline">{activeTransfers.length} active · {events.length} total</Badge></header>
            <div className="download-live-transfer-list">{events.map((event) => {
              const episode = event.season !== null && event.season !== undefined && event.episode !== null && event.episode !== undefined
                ? `S${String(event.season).padStart(2, '0')}E${String(event.episode).padStart(2, '0')}`
                : 'Movie'
              const percentage = event.bytes_total && event.bytes_total > 0
                ? Math.min(100, Math.round((event.downloaded ?? 0) / event.bytes_total * 100))
                : event.type === 'episode_done' && event.success ? 100 : null
              const transferStatusText = transferStatus(event)
              const failed = transferStatusText === 'Failed' || transferStatusText === 'Cancelled'
              return <article className="download-live-transfer" key={event.id}>
                <div className="download-live-transfer-heading"><strong>{event.title} · {episode}</strong><Badge variant={failed ? 'destructive' : event.type === 'episode_done' ? 'secondary' : 'outline'}>{transferStatusText}</Badge></div>
                <Progress value={percentage} aria-label={`${event.title} ${episode} progress`} className="download-transfer-progress" />
                <div className="download-live-transfer-stats"><span>{percentage === null ? 'Progress sizing' : `${percentage}%`}</span><span>{event.downloaded ? formatBytes(event.downloaded) : 'Waiting for data'}{event.bytes_total ? ` / ${formatBytes(event.bytes_total)}` : ''}</span><span>{event.rate_bps ? `${(event.rate_bps / 1_000_000).toFixed(1)} MB/s` : '—'}</span></div>
              </article>
            })}</div>
          </section>}
          {!events.length && <div className="download-job-empty">{working && <LoaderCircle className="is-working" size={20} />}<span>{working ? jobOutput.at(-1)?.message ?? 'Waiting for transfer updates…' : 'No active transfers.'}</span></div>}
        </ResizablePanel>
        <ResizableHandle withHandle />
        <ResizablePanel defaultSize={activeTransfers.length >= 4 ? '28%' : '40%'} minSize="15%" className="download-job-activity-panel">
        <div className="download-job-activity" ref={logViewport} role="log" aria-live="polite" aria-label="Background job activity">
          {metadataRows.size > 0 && <Table className="download-job-table">
            <TableHeader><TableRow><TableHead>Series</TableHead><TableHead>Season</TableHead><TableHead>Episodes</TableHead><TableHead>IMDb</TableHead><TableHead>Status</TableHead></TableRow></TableHeader>
            <TableBody>{[...metadataRows].map(([key, item]) => <TableRow key={key}>
              <TableCell className="download-job-cell-title">{item.title}</TableCell>
              <TableCell>{item.season}</TableCell>
              <TableCell>{item.episodes}</TableCell>
              <TableCell>{item.imdb_id}</TableCell>
              <TableCell><Badge variant={item.status === 'Failed' ? 'destructive' : item.status === 'Checking' ? 'outline' : 'secondary'}>{item.status}</Badge></TableCell>
            </TableRow>)}</TableBody>
          </Table>}
          {recentActivity.length > 0
            ? <ol className="download-activity-list">{recentActivity.map((line, index) => {
              const isCurrent = working && index === recentActivity.length - 1
              const isFailed = line.message.startsWith('✗')
              const isComplete = !isCurrent && !isFailed
              return <li className={`download-activity-item ${isCurrent ? 'is-current' : ''} ${isComplete ? 'is-complete' : ''} ${isFailed ? 'is-failed' : ''}`} key={line.id}>
                <span className="download-activity-icon">{isFailed ? <AlertCircle size={16} /> : isCurrent ? <LoaderCircle size={16} /> : isComplete ? <Check size={16} /> : <Circle size={12} />}</span>
                <span className="download-activity-copy"><strong>{line.message}</strong><time>{new Date(line.timestamp).toLocaleTimeString()}</time></span>
              </li>
            })}</ol>
            : !metadataRows.size && !events.length && <div className="download-job-empty">{working && <LoaderCircle className="is-working" size={20} />}<span>{working ? 'Waiting for the first scan or transfer update…' : 'No activity was returned for this job.'}</span></div>}
          {downloadSummary && <section className="download-job-report" aria-label="Download summary">
            <header><h3>Download summary</h3><Badge variant="outline">{downloadReportItems.length} item(s)</Badge></header>
            <p>{downloadSummary.message.replace('Download report: ', '')}</p>
            {downloadReportItems.length > 0 && <ul>{downloadReportItems.map((line) => <li className={line.message.startsWith('✗') ? 'is-failed' : ''} key={line.id}>{line.message.slice(2)}</li>)}</ul>}
          </section>}
        </div>
        </ResizablePanel>
        </ResizablePanelGroup>
      </DrawerContent>
    </Drawer>
  </section>
}
