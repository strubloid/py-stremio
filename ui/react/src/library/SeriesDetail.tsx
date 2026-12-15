import { useEffect, useState } from 'react'
import { ArrowLeft, ArrowDownToLine, Check, ChevronLeft, ChevronRight, Eye, EyeOff, Play, RotateCcw, Trash2 } from 'lucide-react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Progress } from '@/components/ui/progress'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Checkbox } from '@/components/ui/checkbox'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { consumeSourceSearch } from './sourceSearch'
import type { EpisodeDetails, EpisodeHistory, LibraryEntry, SeriesSummary, SourceGroup } from './types'

type Props = {
  series: SeriesSummary
  selectedSeason: LibraryEntry | null
  history: EpisodeHistory | null
  loading: boolean
  busyEpisode: number | null
  initialEpisode?: number | null
  onBack: () => void
  onSelectSeason: (season: LibraryEntry) => void
  onSetWatched: (episodes: number[], watched: boolean) => void
  onRedownload: (season: LibraryEntry, episode: number) => void
  onDownloadFromSource: (season: LibraryEntry, episode: number, addonUrl: string) => void
  onDeleteFile: (season: LibraryEntry, episode: number) => void
  sourceDownloadBusy: boolean
  token?: string
}

export function SeriesDetail({
  series,
  selectedSeason,
  history,
  loading,
  busyEpisode,
  initialEpisode,
  onBack,
  onSelectSeason,
  onSetWatched,
  onRedownload,
  onDownloadFromSource,
  onDeleteFile,
  sourceDownloadBusy,
  token,
}: Props) {
  const [episodeSearch, setEpisodeSearch] = useState('')
  const [selectedEpisodeNumber, setSelectedEpisodeNumber] = useState<number | null>(initialEpisode ?? null)
  const [sourceEpisode, setSourceEpisode] = useState<number | null>(initialEpisode ?? null)
  const [sourceFilter, setSourceFilter] = useState('all')
  const [selectedAddon, setSelectedAddon] = useState<string | null>(null)
  const [sources, setSources] = useState<SourceGroup[]>([])
  const [sourcesLoading, setSourcesLoading] = useState(false)
  const [sourcesError, setSourcesError] = useState<string | null>(null)
  const [episodeDetailsState, setEpisodeDetailsState] = useState<{ seasonId: number; episodes: EpisodeDetails[] } | null>(null)
  const [audioLanguage, setAudioLanguage] = useState('')
  const [subtitleLanguages, setSubtitleLanguages] = useState<string[] | null>(null)
  const [savingLanguagePreferences, setSavingLanguagePreferences] = useState(false)
  const languageOptions = ['english', 'french', 'spanish', 'portuguese', 'german', 'italian', 'japanese', 'korean', 'chinese', 'russian', 'hindi', 'arabic', 'dutch', 'polish', 'turkish']
  const selectedSeasonId = selectedSeason?.id
  useEffect(() => {
    const headers = token ? { Authorization: `Bearer ${token}` } : undefined
    void fetch(`/api/library/series/${series.id}/preferences`, { headers }).then((response) => response.ok ? response.json() : null).then((value) => {
      if (value) { setAudioLanguage(value.audio_language ?? ''); setSubtitleLanguages(value.subtitle_languages ?? null) }
    }).catch(() => {})
  }, [series.id, token])
  useEffect(() => {
    if (selectedSeasonId == null) return
    const controller = new AbortController()
    const headers = token ? { Authorization: `Bearer ${token}` } : undefined
    void fetch(`/api/library/season/${selectedSeasonId}/episodes`, { headers, signal: controller.signal })
      .then(async (response) => response.ok ? response.json() as Promise<{ episodes: EpisodeDetails[] }> : { episodes: [] })
      .then((result) => setEpisodeDetailsState({ seasonId: selectedSeasonId, episodes: result.episodes }))
      .catch(() => { if (!controller.signal.aborted) setEpisodeDetailsState({ seasonId: selectedSeasonId, episodes: [] }) })
    return () => controller.abort()
  }, [selectedSeasonId, token])
  useEffect(() => {
    if (selectedSeasonId == null || sourceEpisode == null) return
    const controller = new AbortController()
    const headers = new Headers()
    if (token) headers.set('Authorization', `Bearer ${token}`)
    setSources([])
    setSourcesError(null)
    setSourceFilter('all')
    setSelectedAddon(null)
    setSourcesLoading(true)
    void consumeSourceSearch(
      `/api/library/season/${selectedSeasonId}/sources/stream?episode=${sourceEpisode}`,
      headers,
      controller.signal,
      (event) => {
        if (event.type === 'search_started') {
          setSources(event.providers.map((provider) => ({ ...provider, status: 'pending', streams: [] })))
        } else if (event.type === 'provider_result') {
          setSources((current) => current.map((source) => source.addon_url === event.addon_url
            ? { ...source, status: event.status, streams: event.streams }
            : source))
        } else if (event.type === 'search_error') {
          setSourcesError(event.message)
        }
      },
    ).catch((error: unknown) => {
      if (!controller.signal.aborted) setSourcesError(error instanceof Error ? error.message : 'Could not find available sources.')
    }).finally(() => {
      if (!controller.signal.aborted) setSourcesLoading(false)
    })
    return () => controller.abort()
  }, [selectedSeasonId, sourceEpisode, token])
  const saveLanguagePreferences = async () => {
    setSavingLanguagePreferences(true)
    try {
      const headers = new Headers({ 'Content-Type': 'application/json' })
      if (token) headers.set('Authorization', `Bearer ${token}`)
      await fetch(`/api/library/series/${series.id}/preferences`, { method: 'PUT', headers, body: JSON.stringify({ audio_language: audioLanguage || null, subtitle_languages: subtitleLanguages }) })
    } finally { setSavingLanguagePreferences(false) }
  }
  const orderedSeasons = [...series.seasons].sort((left, right) => (left.season ?? 0) - (right.season ?? 0))
  const episodeDetails = episodeDetailsState && episodeDetailsState.seasonId === selectedSeasonId ? episodeDetailsState.episodes : []
  const episodeNumbers = [...new Set([...(selectedSeason?.episode_numbers ?? []), ...episodeDetails.map((item) => item.episode)])].sort((left, right) => left - right)
  const selectedSeasonCatalogTotal = selectedSeason?.catalog_total ?? selectedSeason?.total ?? 0
  const additionalCatalogEpisodes = Math.max(0, episodeNumbers.length - selectedSeasonCatalogTotal)
  const detailTotal = series.total + additionalCatalogEpisodes
  const isUpcomingEpisode = (episode: number) => {
    if (selectedSeason?.upcoming_episodes?.includes(episode)) return true
    return episodeDetails.find((item) => item.episode === episode)?.upcoming ?? false
  }
  const selectedSeasonUpcomingCount = episodeNumbers.filter(isUpcomingEpisode).length
  const upcomingEpisodeKeys = new Set(series.seasons.flatMap((season) => (season.upcoming_episodes ?? []).map((episode) => `${season.id}:${episode}`)))
  if (selectedSeason) {
    for (const detail of episodeDetails) {
      if (isUpcomingEpisode(detail.episode)) upcomingEpisodeKeys.add(`${selectedSeason.id}:${detail.episode}`)
    }
  }
  const selectedEpisode = episodeNumbers.includes(selectedEpisodeNumber ?? -1)
    ? selectedEpisodeNumber
    : episodeNumbers[0] ?? null
  const visibleEpisodes = episodeNumbers.filter((episode) =>
    `episode ${episode} e${String(episode).padStart(2, '0')}`.includes(episodeSearch.toLowerCase()),
  )
  const releasedEpisodes = visibleEpisodes.filter((episode) => !isUpcomingEpisode(episode))
  const upcomingEpisodes = visibleEpisodes.filter(isUpcomingEpisode)
  const progress = detailTotal ? Math.round(series.downloaded / detailTotal * 100) : 0
  const releasedMissing = orderedSeasons.reduce((count, season) => count + season.missing, 0)
  const upcomingCount = upcomingEpisodeKeys.size
  const activeFile = selectedEpisode === null
    ? undefined
    : history?.files.find((file) => file.episode === selectedEpisode && !file.is_part)
  const activeAttempt = selectedEpisode === null
    ? undefined
    : history?.attempts.find((attempt) => attempt.episode === selectedEpisode)
  const activeCompletedAt = selectedEpisode === null
    ? undefined
    : history?.attempts.find((attempt) => attempt.episode === selectedEpisode && attempt.success === 1)?.completed_at
  const activeWatched = selectedEpisode !== null && (history?.watched_episodes.includes(selectedEpisode)
    ?? selectedSeason?.watched_episodes?.includes(selectedEpisode)
    ?? false)

  const chooseSeason = (seasonId: string) => {
    const season = orderedSeasons.find((item) => String(item.id) === seasonId)
    if (season) {
      setSelectedEpisodeNumber(null)
      setSourceEpisode(null)
      setEpisodeSearch('')
      onSelectSeason(season)
    }
  }

  const showEpisodeSources = (episode: number) => {
    setSelectedEpisodeNumber(episode)
    setSourceEpisode(isUpcomingEpisode(episode) ? null : episode)
  }

  const activeEpisodeDetails = episodeDetails.find((item) => item.episode === selectedEpisode)
  const fallbackEpisodeArtwork = selectedSeason?.poster_url || series.poster_url
  const selectedEpisodeArtwork = activeEpisodeDetails?.thumbnail_url || fallbackEpisodeArtwork
  const activeEpisodeUpcoming = selectedEpisode !== null && isUpcomingEpisode(selectedEpisode)
  const selectedSourceEpisode = sourceEpisode == null ? null : episodeDetails.find((item) => item.episode === sourceEpisode)
  const selectedSeasonIndex = orderedSeasons.findIndex((season) => season.id === selectedSeason?.id)
  const sourceProviders = sourceFilter === 'all' ? sources.filter((source) => source.streams.length > 0) : sources.filter((source) => source.addon_url === sourceFilter)
  const sourceCount = sourceProviders.reduce((count, source) => count + source.streams.length, 0)
  const pendingSourceCount = sources.filter((source) => source.status === 'pending').length
  const failedSourceCount = sources.filter((source) => source.status === 'error').length
  const renderEpisodeRow = (episode: number, season: LibraryEntry) => {
    const file = history?.files.find((item) => item.episode === episode && !item.is_part)
    const failed = !file && history?.attempts.some((attempt) => attempt.episode === episode && attempt.success === 0)
    const watched = history?.watched_episodes.includes(episode) ?? season.watched_episodes?.includes(episode) ?? false
    const detail = episodeDetails.find((item) => item.episode === episode)
    const fallbackThumbnail = season.poster_url || series.poster_url
    const thumbnail = detail?.thumbnail_url || fallbackThumbnail
    return <Button className={`episode-browser-row${selectedEpisode === episode ? ' episode-browser-row--active' : ''}`} variant="ghost" key={episode} onClick={() => showEpisodeSources(episode)}>
      <span className={`episode-state${file ? ' episode-state--downloaded' : failed ? ' episode-state--failed' : ''}`} />
      <span className="episode-row-art">{thumbnail && <img src={thumbnail} alt="" onError={(event) => {
        if (fallbackThumbnail && thumbnail !== fallbackThumbnail) event.currentTarget.src = fallbackThumbnail
        else event.currentTarget.hidden = true
      }} />}<strong>{String(episode).padStart(2, '0')}</strong></span>
      <span className="episode-row-name"><span>{detail?.title || `Episode ${episode}`}<small>{detail?.release_at ? new Date(detail.release_at).toLocaleDateString() : ''}</small></span></span>
      {isUpcomingEpisode(episode) ? <Badge className="episode-upcoming-badge" variant="outline">UPCOMING</Badge> : watched && <Check size={14} className="episode-watched-mark" />}
      {busyEpisode === episode && <span className="episode-queued">Queued</span>}
    </Button>
  }

  return (
    <div className="series-screen series-detail-page">
      {series.background_url && <img className="series-backdrop" src={series.background_url} alt="" onError={(event) => { event.currentTarget.hidden = true }} />}
      <div className="series-screen-shade" />
      <div className="series-screen-layout">
        <section className="series-story">
          <Button className="back-link" variant="ghost" onClick={onBack}><ArrowLeft data-icon="inline-start" size={16} /> All series</Button>
          <div className="series-story-copy">
            <p className="detail-kicker">SERIES <span>·</span> {orderedSeasons.length} {orderedSeasons.length === 1 ? 'season' : 'seasons'}</p>
            <h1>{series.title}</h1>
            <p className="detail-stats">{series.downloaded} of {detailTotal} episodes downloaded <span>·</span> {releasedMissing} missing <span>·</span> {upcomingCount} upcoming</p>
            <Progress className="series-progress" value={progress} aria-label={`${series.title} ${progress}% downloaded`} />
            <div className="series-language-preferences">
              <label><span>Audio language</span><Select value={audioLanguage || 'default'} onValueChange={(value) => setAudioLanguage(value === 'default' || !value ? '' : value)}><SelectTrigger><SelectValue /></SelectTrigger><SelectContent><SelectItem value="default">Use global default</SelectItem>{languageOptions.map((language) => <SelectItem key={language} value={language}>{language}</SelectItem>)}</SelectContent></Select></label>
              <div><span>Subtitle languages</span><Popover><PopoverTrigger render={<Button variant="outline" className="subtitle-language-trigger">{subtitleLanguages === null ? 'Use global defaults' : subtitleLanguages.length ? subtitleLanguages.join(', ') : 'No subtitles selected'}</Button>} /><PopoverContent align="start" className="subtitle-language-picker"><Button variant="ghost" size="sm" onClick={() => setSubtitleLanguages(null)}>Use global defaults</Button><div className="subtitle-language-options">{languageOptions.map((language) => <label key={language}><Checkbox checked={subtitleLanguages?.includes(language) ?? false} onCheckedChange={(checked) => setSubtitleLanguages((current) => checked ? [...(current ?? []), language] : (current ?? []).filter((item) => item !== language))} />{language}</label>)}</div></PopoverContent></Popover></div>
              <Button size="sm" variant="outline" disabled={savingLanguagePreferences} onClick={() => void saveLanguagePreferences()}>{savingLanguagePreferences ? 'Saving…' : 'Save language preferences'}</Button>
            </div>
          </div>

          <section className="selected-episode-card" aria-live="polite">
            {selectedSeason && selectedEpisode !== null ? <>
              <div className="selected-episode-art">{selectedEpisodeArtwork && <img src={selectedEpisodeArtwork} alt="" onError={(event) => {
                if (fallbackEpisodeArtwork && selectedEpisodeArtwork !== fallbackEpisodeArtwork) event.currentTarget.src = fallbackEpisodeArtwork
                else event.currentTarget.hidden = true
              }} />}<span>S{String(selectedSeason.season).padStart(2, '0')}E{String(selectedEpisode).padStart(2, '0')}</span></div>
              <div className="selected-episode-copy">
                <p className="detail-kicker">SELECTED EPISODE</p>
                 <h2>{activeEpisodeDetails?.title || `Episode ${selectedEpisode}`}</h2>
                <Badge variant={activeEpisodeUpcoming ? 'outline' : activeFile ? 'outline' : activeAttempt?.success === 0 ? 'destructive' : 'secondary'}>{activeEpisodeUpcoming ? 'Upcoming' : activeFile ? 'Downloaded' : activeAttempt?.success === 0 ? 'Failed' : 'Missing'}</Badge>
                {activeFile ? <>
                  <p className="episode-file-name">{activeFile.rel_path}</p>
                  <small>{activeFile.size ? `${(activeFile.size / 1_000_000_000).toFixed(2)} GB` : 'File present'}{activeCompletedAt && ` · Downloaded ${new Date(activeCompletedAt).toLocaleDateString()}`}</small>
                  {activeAttempt?.server_url && <small>Source · {activeAttempt.server_url}</small>}
                </> : <p className="episode-file-name">{activeEpisodeUpcoming
                  ? `Scheduled for ${activeEpisodeDetails?.release_at ? new Date(activeEpisodeDetails.release_at).toLocaleDateString() : 'a future date'}. Sources will be available after release.`
                  : 'No completed file yet. Search the configured add-ons to download this episode.'}</p>}
                <div className="selected-episode-actions">
                  <Button variant="outline" size="sm" disabled={selectedEpisode === null || activeEpisodeUpcoming} onClick={() => onSetWatched([selectedEpisode], !activeWatched)}>{activeWatched ? <EyeOff data-icon="inline-start" size={14} /> : <Eye data-icon="inline-start" size={14} />}{activeWatched ? 'Mark unwatched' : 'Mark watched'}</Button>
                  {activeEpisodeUpcoming ? <Button size="sm" disabled>Upcoming</Button> : <Button size="sm" disabled={busyEpisode === selectedEpisode || sourceDownloadBusy} onClick={() => activeFile ? onRedownload(selectedSeason, selectedEpisode) : showEpisodeSources(selectedEpisode)}>{activeFile ? <RotateCcw data-icon="inline-start" size={14} /> : <Play data-icon="inline-start" size={14} />}{busyEpisode === selectedEpisode ? 'Queued…' : activeFile ? 'Re-download' : 'Find a source'}</Button>}
                  {activeFile && <Button variant="destructive" size="sm" disabled={busyEpisode === selectedEpisode} onClick={() => onDeleteFile(selectedSeason, selectedEpisode)}><Trash2 data-icon="inline-start" size={14} />Delete file</Button>}
                </div>
              </div>
            </> : <div className="selected-empty"><p className="detail-kicker">EPISODE DETAILS</p><h2>Choose a season and episode</h2><p>Files, source history, and watched controls will appear here.</p></div>}
          </section>
        </section>

        <aside className={`series-episode-browser${sourceEpisode !== null ? ' is-source-picker' : ''}`} aria-label={sourceEpisode === null ? 'Season and episode browser' : 'Episode sources'}>
          {sourceEpisode !== null && selectedSeason ? <>
            <div className="source-browser-heading">
              <Button variant="ghost" size="icon-sm" aria-label="Back to episode list" onClick={() => setSourceEpisode(null)}><ChevronLeft /></Button>
              <strong>S{String(selectedSeason.season).padStart(2, '0')}E{String(sourceEpisode).padStart(2, '0')} · {selectedSourceEpisode?.title || `Episode ${sourceEpisode}`}</strong>
              <span>{sourcesLoading ? `${pendingSourceCount} add-ons are still loading` : `${sourceCount} streams${failedSourceCount ? ` · ${failedSourceCount} failed` : ''}`}</span>
            </div>
            <div className="source-browser-filter">
              <Select value={sourceFilter} onValueChange={(value) => setSourceFilter(value || 'all')}>
                <SelectTrigger aria-label="Filter sources by add-on"><SelectValue /></SelectTrigger>
                <SelectContent>
                  <SelectItem value="all">All</SelectItem>
                  {sources.filter((source) => source.streams.length > 0 || source.status === 'pending').map((source) => <SelectItem key={source.addon_url} value={source.addon_url}>{source.name}</SelectItem>)}
                </SelectContent>
              </Select>
            </div>
            {sourcesError && <p className="source-browser-message" role="alert">{sourcesError}</p>}
            {!sourcesError && sourceCount === 0 && <p className="source-browser-message">{sourceFilter === 'all'
              ? sourcesLoading ? 'Searching available add-ons…' : 'No sources found for this episode.'
              : sources.find((source) => source.addon_url === sourceFilter)?.status === 'pending' ? 'Searching this add-on…' : 'No streams from this add-on.'}</p>}
            <div className="episode-source-results">
              {sourceProviders.map((source) => <section className={`episode-source-group${selectedAddon === source.addon_url ? ' is-selected' : ''}`} key={source.addon_url}>
                <div className="episode-source-provider"><strong>{source.name}</strong><Badge variant="outline">{source.streams.length} {source.streams.length === 1 ? 'stream' : 'streams'}</Badge></div>
                {source.streams.map((stream, index) => <article className="episode-source-row" key={`${source.addon_url}-${stream.title}-${index}`}>
                  <div className="episode-source-copy"><strong>{stream.quality}</strong><span>{stream.title}</span><small>{[stream.seeders != null ? `${stream.seeders} seeders` : '', stream.audio_tracks.length ? `Audio ${stream.audio_tracks.map((track) => track.language ?? track.lang ?? 'unknown').join(', ')}` : '', stream.subtitle_tracks.length ? `Subtitles ${stream.subtitle_tracks.map((track) => track.language ?? track.lang ?? 'unknown').join(', ')}` : ''].filter(Boolean).join(' · ')}</small></div>
                  <Button className="episode-source-download" size="icon-sm" aria-label={`Download from ${source.name}`} disabled={sourceDownloadBusy || busyEpisode === sourceEpisode} onClick={() => { setSelectedAddon(source.addon_url); onDownloadFromSource(selectedSeason, sourceEpisode, source.addon_url) }}><ArrowDownToLine size={15} /></Button>
                </article>)}
              </section>)}
            </div>
          </> : <>
            <div className="browser-topline"><span>EPISODES</span><Badge variant="outline">{series.seasons.length} seasons</Badge></div>
            {orderedSeasons.length > 0 ? <div className="season-picker">
              <Button variant="ghost" size="icon-sm" aria-label="Previous season" disabled={selectedSeasonIndex <= 0} onClick={() => chooseSeason(String(orderedSeasons[selectedSeasonIndex - 1]?.id))}><ChevronLeft /></Button>
              <Select value={selectedSeason ? String(selectedSeason.id) : ''} onValueChange={(value) => { if (value) chooseSeason(value) }}>
                <SelectTrigger aria-label="Select season"><SelectValue>{selectedSeason ? `Season ${selectedSeason.season}` : 'Choose season'}</SelectValue></SelectTrigger>
                <SelectContent>{orderedSeasons.map((season) => <SelectItem value={String(season.id)} key={season.id}>Season {season.season}</SelectItem>)}</SelectContent>
              </Select>
              <Button variant="ghost" size="icon-sm" aria-label="Next season" disabled={selectedSeasonIndex < 0 || selectedSeasonIndex >= orderedSeasons.length - 1} onClick={() => chooseSeason(String(orderedSeasons[selectedSeasonIndex + 1]?.id))}><ChevronRight /></Button>
            </div> : <p className="browser-empty">No seasons are cataloged for this series.</p>}
            {selectedSeason && <>
              <label className="episode-search"><Input aria-label="Search episodes" placeholder="Search episodes" value={episodeSearch} onChange={(event) => setEpisodeSearch(event.target.value)} /></label>
              <div className="browser-season-actions"><span>{selectedSeason.downloaded}/{Math.max(selectedSeasonCatalogTotal, episodeNumbers.length)} downloaded{selectedSeasonUpcomingCount ? ` · ${selectedSeasonUpcomingCount} upcoming` : ''}</span><div><Button variant="ghost" size="sm" onClick={() => onSetWatched(selectedSeason.episode_numbers ?? [], true)}>All watched</Button><Button variant="ghost" size="sm" onClick={() => onSetWatched(selectedSeason.episode_numbers ?? [], false)}>All unwatched</Button></div></div>
              <div className="episode-browser-list">
                {loading ? <div className="episode-list-loading"><span /><span /><span /></div> : <>
                  {releasedEpisodes.length > 0 && <section className="episode-browser-group"><h3>Released</h3>{releasedEpisodes.map((episode) => renderEpisodeRow(episode, selectedSeason))}</section>}
                  {upcomingEpisodes.length > 0 && <section className="episode-browser-group"><h3>Upcoming</h3>{upcomingEpisodes.map((episode) => renderEpisodeRow(episode, selectedSeason))}</section>}
                  {visibleEpisodes.length === 0 && <p className="browser-empty">No episodes match your search.</p>}
                </>}
              </div>
            </>}
            {!selectedSeason && orderedSeasons.length > 0 && <p className="browser-empty">Choose a season to see its episodes.</p>}
          </>}
        </aside>
      </div>
    </div>
  )
}
