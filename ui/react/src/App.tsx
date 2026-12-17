import { useCallback, useEffect, useRef, useState } from 'react'
import { Activity, ArrowDownToLine, CalendarDays, Library, Newspaper, Puzzle, Search, Settings2, Trash2, Tv } from 'lucide-react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Skeleton } from '@/components/ui/skeleton'
import { ScrollArea } from '@/components/ui/scroll-area'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import {
  Sidebar,
  SidebarContent,
  SidebarGroup,
  SidebarGroupContent,
  SidebarGroupLabel,
  SidebarHeader,
  SidebarInset,
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
  SidebarProvider,
  SidebarRail,
  SidebarTrigger,
} from '@/components/ui/sidebar'
import { TooltipProvider } from '@/components/ui/tooltip'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { LibraryHome } from '@/library/LibraryHome'
import { MovieDetail } from '@/library/MovieDetail'
import { SeriesDetail } from '@/library/SeriesDetail'
import { LibraryManager } from '@/library/LibraryManager'
import type { EpisodeHistory, KnownSeason, LibraryEntry, LibraryMetadataRow, Section, SeriesSummary, SpotlightItem } from '@/library/types'
import { CalendarPage } from '@/calendar/CalendarPage'
import type { CalendarData } from '@/calendar/CalendarPage'
import { SettingsPage } from '@/settings/SettingsPage'
import type { SettingsUpdate, SettingsValues } from '@/settings/SettingsPage'
import { DownloadPage } from '@/download/DownloadPage'
import { NewsPage } from '@/news/NewsPage'
import type { NewsItem } from '@/news/NewsPage'
import { AddonsPage } from '@/addons/AddonsPage'
import './App.css'

type LibraryResponse = { entries: LibraryEntry[]; series_seasons: number; movies: number; missing: number; known_seasons?: { series_id: number; seasons: KnownSeason[] }[] }
type DownloadProgressSnapshot = {
  type?: string
  title?: string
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
type JobRun = { id?: number | string; job: string; started_at: string; status: string; detail?: string | null; output?: { message: string; timestamp: string; status?: string; item?: LibraryMetadataRow }[]; progress?: DownloadProgressSnapshot[] }
type JobsResponse = { active: JobRun[]; history: JobRun[] }
type ControlValues = { threads: number; speed_percent: number; allow_4k: boolean }
type AddonHealth = { id: number; url: string; status: string; downloads_completed: number; last_tested_at: string | null; last_error?: string | null }
type ProgressEvent = DownloadProgressSnapshot & { id: number; message: string }
type JobOutputLine = { id: number; message: string; timestamp: string; status?: string; item?: LibraryMetadataRow }

export function App() {
  const [token] = useState(() => sessionStorage.getItem('py-stremio-token') ?? '')
  const [library, setLibrary] = useState<LibraryResponse | null>(null)
  const [spotlight, setSpotlight] = useState<SpotlightItem[]>([])
  const [newsItems, setNewsItems] = useState<NewsItem[]>([])
  const [newsLoading, setNewsLoading] = useState(true)
  const [newsError, setNewsError] = useState<string | null>(null)
  const [jobs, setJobs] = useState<JobsResponse | null>(null)
  const [addons, setAddons] = useState<AddonHealth[]>([])
  const [controls, setControls] = useState<ControlValues | null>(null)
  const [settings, setSettings] = useState<SettingsValues | null>(null)
  const [savingSettings, setSavingSettings] = useState(false)
  const [removingAddonId, setRemovingAddonId] = useState<number | null>(null)
  const [savingLayout, setSavingLayout] = useState(false)
  const [layoutMenuOpen, setLayoutMenuOpen] = useState(false)
  const [calendar, setCalendar] = useState<CalendarData | null>(null)
  const [calendarLoading, setCalendarLoading] = useState(false)
  const [calendarMonth, setCalendarMonth] = useState(() => {
    const today = new Date()
    return `${today.getFullYear()}-${String(today.getMonth() + 1).padStart(2, '0')}`
  })
  const [calendarDate, setCalendarDate] = useState(() => {
    const today = new Date()
    return `${today.getFullYear()}-${String(today.getMonth() + 1).padStart(2, '0')}-${String(today.getDate()).padStart(2, '0')}`
  })
  const [history, setHistory] = useState<EpisodeHistory | null>(null)
  const [detailOwner, setDetailOwner] = useState<{ id: number; kind: 'season' | 'movie' } | null>(null)
  const [selectedSeriesId, setSelectedSeriesId] = useState<number | null>(null)
  const [selectedSeasonId, setSelectedSeasonId] = useState<number | null>(null)
  const [focusedEpisode, setFocusedEpisode] = useState<number | null>(null)
  const [selectedMovieId, setSelectedMovieId] = useState<number | null>(null)
  const [section, setSection] = useState<Section>(() => {
    const path = window.location.pathname
    if (path === '/series' || path.startsWith('/series/')) return 'series'
    if (path === '/films' || path === '/movies' || path.startsWith('/films/') || path.startsWith('/movies/')) return 'movies'
    if (path === '/settings') return 'settings'
    if (path === '/download') return 'download'
    if (path === '/news') return 'news'
    if (path === '/addons') return 'addons'
    if (path === '/libray' || path === '/library') return 'library'
    return 'home'
  })
  const [search, setSearch] = useState('')
  const [events, setEvents] = useState<ProgressEvent[]>([])
  const [jobOutput, setJobOutput] = useState<JobOutputLine[]>([])
  const [loading, setLoading] = useState(true)
  const [detailLoading, setDetailLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [busyAction, setBusyAction] = useState<string | null>(null)
  const nextEventId = useRef(0)

  const progressMessage = useCallback((event: DownloadProgressSnapshot) => {
    const episode = typeof event.season === 'number' && typeof event.episode === 'number'
      ? `S${String(event.season).padStart(2, '0')}E${String(event.episode).padStart(2, '0')}`
      : null
    const progress = typeof event.downloaded === 'number' && typeof event.bytes_total === 'number' && event.bytes_total > 0
      ? `${Math.round(event.downloaded / event.bytes_total * 100)}%`
      : null
    const speed = typeof event.rate_bps === 'number' && event.rate_bps > 0
      ? `${(event.rate_bps / 1_000_000).toFixed(1)} MB/s`
      : null
    const phase = event.outcome ?? (event.type === 'episode_done'
      ? event.success ? 'complete' : 'failed'
      : event.type === 'bytes' ? 'downloading' : 'searching')
    return [event.title, episode, phase, progress, speed].filter(Boolean).join(' · ') || 'Download progress update'
  }, [])

  const mergeJobOutput = useCallback((current: JobOutputLine[], incoming: JobOutputLine[]) => {
    const metadata = new Map<string, JobOutputLine>()
    const activity = new Map<string, JobOutputLine>()
    for (const line of [...current, ...incoming]) {
      if (line.item) {
        metadata.set(`${line.item.title}\0${line.item.season}`, line)
      } else {
        const key = `${line.timestamp}\0${line.message}`
        if (!activity.has(key)) activity.set(key, line)
      }
    }
    return [...metadata.values(), ...[...activity.values()].slice(-150)]
      .toSorted((left, right) => left.timestamp.localeCompare(right.timestamp))
  }, [])

  const applyJobsSnapshot = useCallback((jobsData: JobsResponse) => {
    setJobs(jobsData)
    const activeJob = jobsData.active.find((job) => job.job === 'download' || job.job === 'download-quick') ?? jobsData.active[0]
    const recentOperation = activeJob
      ? activeJob
      : jobsData.history.find((job) => ['configs', 'download', 'download-quick'].includes(job.job) && job.output?.length)
    const output = recentOperation?.output
    if (activeJob?.progress) {
      setEvents((current) => {
        const incoming = new Map(activeJob.progress?.map((event) => [
          `${event.title ?? ''}\0${event.season ?? ''}\0${event.episode ?? ''}`,
          event,
        ]))
        const merged = current.map((item) => {
          const key = `${item.title ?? ''}\0${item.season ?? ''}\0${item.episode ?? ''}`
          const latest = incoming.get(key)
          if (!latest) return item
          incoming.delete(key)
          return { ...latest, id: item.id, message: progressMessage(latest) }
        })
        for (const event of activeJob.progress ?? []) {
          const key = `${event.title ?? ''}\0${event.season ?? ''}\0${event.episode ?? ''}`
          if (incoming.has(key)) merged.push({ ...event, id: nextEventId.current++, message: progressMessage(event) })
        }
        return merged
      })
    }
    if (!output?.length) return

    const snapshot = output.map((line) => ({ ...line, id: nextEventId.current++ }))
    setJobOutput((current) => mergeJobOutput(current, snapshot))
  }, [mergeJobOutput, progressMessage])

  const refresh = useCallback(async () => {
    const headers = token ? { Authorization: `Bearer ${token}` } : undefined
    try {
      const [libraryResponse, jobsResponse, controlsResponse, addonsResponse, settingsResponse] = await Promise.all([
        fetch('/api/library', { headers }),
        fetch('/api/jobs', { headers }),
        fetch('/api/controls', { headers }),
        fetch('/api/addons', { headers }),
        fetch('/api/settings', { headers }),
      ])
      if (!libraryResponse.ok || !jobsResponse.ok) {
        throw new Error(libraryResponse.status === 401 || jobsResponse.status === 401
          ? 'The API token was rejected. Check it and try again.'
          : 'The dashboard API could not be reached.')
      }
      setError(null)
      const libraryData = await libraryResponse.json() as LibraryResponse
      setLibrary(libraryData)
      applyJobsSnapshot(await jobsResponse.json() as JobsResponse)
      setControls(controlsResponse.ok ? await controlsResponse.json() as ControlValues | null : null)
      if (addonsResponse.ok) setAddons((await addonsResponse.json() as { addons: AddonHealth[] }).addons)
      if (settingsResponse.ok) setSettings(await settingsResponse.json() as SettingsValues)

      const today = new Date().toISOString().slice(0, 10)
      const start = new Date(Date.now() - 14 * 24 * 60 * 60 * 1000).toISOString().slice(0, 10)
      const monthKeys = [...new Set([start.slice(0, 7), today.slice(0, 7)])]
      const calendarResponses = await Promise.all(monthKeys.map((month) => {
        const [year, monthNumber] = month.split('-')
        return fetch(`/api/calendar?year=${year}&month=${Number(monthNumber)}`, { headers })
      }))
      if (calendarResponses.some((response) => !response.ok)) {
        throw new Error('Could not load recent releases from the calendar.')
      }
      const calendarMonths = await Promise.all(calendarResponses.map((response) => response.json() as Promise<CalendarData>))
      const recentEpisodes = calendarMonths.flatMap((month) => month.events)
        .filter((event) => event.release_at.slice(0, 10) >= start && event.release_at.slice(0, 10) <= today)
        .toSorted((left, right) => right.release_at.localeCompare(left.release_at))
      const seenSeries = new Set<number>()
      const episodeSpotlight: SpotlightItem[] = recentEpisodes.flatMap((event) => {
        if (seenSeries.has(event.series_id)) return []
        seenSeries.add(event.series_id)
        return [{
          kind: 'series',
          id: event.series_id,
          series_id: event.series_id,
          title: event.series_title,
          poster_url: event.poster_url || event.image_url,
          episode_image_url: event.image_url,
          season: event.season,
          episode: event.episode,
          episode_title: event.title,
          release_at: event.release_at,
        }]
      })
      const movieSpotlight: SpotlightItem[] = libraryData.entries.flatMap((entry) => {
        if (entry.kind !== 'movie' || !entry.release_date || entry.release_date < start || entry.release_date > today) return []
        return [{
          kind: 'movie',
          id: entry.id,
          title: entry.title,
          poster_url: entry.poster_url,
          background_url: entry.background_url,
          release_at: entry.release_date,
        }]
      })
      setSpotlight([...episodeSpotlight, ...movieSpotlight].toSorted((left, right) => right.release_at.localeCompare(left.release_at)))
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'Unexpected dashboard error.')
    } finally {
      setLoading(false)
    }
  }, [applyJobsSnapshot, token])

  useEffect(() => {
    const frame = window.requestAnimationFrame(() => void refresh())
    const timer = window.setInterval(() => void refresh(), 15000)
    return () => {
      window.cancelAnimationFrame(frame)
      window.clearInterval(timer)
    }
  }, [refresh, token])

  useEffect(() => {
    const syncSectionFromPath = () => {
      const path = window.location.pathname
      setSection(path === '/series' || path.startsWith('/series/') ? 'series'
        : path === '/films' || path === '/movies' || path.startsWith('/films/') || path.startsWith('/movies/') ? 'movies'
          : path === '/settings' ? 'settings'
            : path === '/download' ? 'download'
              : path === '/news' ? 'news'
                : path === '/addons' ? 'addons'
                  : path === '/libray' || path === '/library' ? 'library'
                    : 'home')
    }
    window.addEventListener('popstate', syncSectionFromPath)
    return () => window.removeEventListener('popstate', syncSectionFromPath)
  }, [])

  const refreshNews = useCallback(async () => {
    const headers = token ? { Authorization: `Bearer ${token}` } : undefined
    try {
      const response = await fetch('/api/news', { headers })
      if (!response.ok) throw new Error(response.status === 401 ? 'The API token was rejected.' : 'Could not load download news.')
      setNewsItems((await response.json() as { items: NewsItem[] }).items)
      setNewsError(null)
    } catch (caught) {
      setNewsError(caught instanceof Error ? caught.message : 'Could not load download news.')
    } finally {
      setNewsLoading(false)
    }
  }, [token])

  useEffect(() => {
    if (section !== 'news') return
    void Promise.resolve().then(refreshNews)
    const timer = window.setInterval(() => void refreshNews(), 15000)
    return () => window.clearInterval(timer)
  }, [refreshNews, section])

  const activeJobNames = jobs?.active.map((job) => job.job).join('|') ?? ''

  useEffect(() => {
    if (section !== 'download' || (!busyAction && !activeJobNames)) return
    const pollJobOutput = async () => {
      const headers = token ? { Authorization: `Bearer ${token}` } : undefined
      const response = await fetch('/api/jobs', { headers })
      if (!response.ok) return
      const jobsData = await response.json() as JobsResponse
      applyJobsSnapshot(jobsData)
      const libraryUpdateWasActive = activeJobNames.split('|').includes('configs')
      const libraryUpdateIsActive = jobsData.active.some((job) => job.job === 'configs')
      if (libraryUpdateWasActive && !libraryUpdateIsActive) await refresh()
      if (activeJobNames && !jobsData.active.length) await refresh()
    }
    const timer = window.setInterval(() => {
      void pollJobOutput().catch((caught: unknown) => {
        setError(caught instanceof Error ? caught.message : 'Could not refresh job activity.')
      })
    }, 1000)
    return () => window.clearInterval(timer)
  }, [activeJobNames, applyJobsSnapshot, busyAction, refresh, section, token])

  useEffect(() => {
    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
    const auth = token ? `?token=${encodeURIComponent(token)}` : ''
    const socket = new WebSocket(`${protocol}//${window.location.host}/api/progress${auth}`)
    socket.onmessage = (message) => {
      const event = JSON.parse(message.data) as Record<string, unknown>
      if (event.type === 'keepalive') return
      const jobMessage = event.message
      if (event.type === 'job_output' && typeof jobMessage === 'string') {
        const outputItem = event.item
        const item = typeof outputItem === 'object' && outputItem !== null
          && 'title' in outputItem && typeof outputItem.title === 'string'
          && 'season' in outputItem && typeof outputItem.season === 'string'
          && 'episodes' in outputItem && typeof outputItem.episodes === 'string'
          && 'imdb_id' in outputItem && typeof outputItem.imdb_id === 'string'
          && 'status' in outputItem && typeof outputItem.status === 'string'
          ? {
              title: outputItem.title,
              season: outputItem.season,
              episodes: outputItem.episodes,
              imdb_id: outputItem.imdb_id,
              status: outputItem.status,
            }
          : undefined
        setJobOutput((current) => mergeJobOutput(current, [{
          id: nextEventId.current++,
          message: jobMessage,
          timestamp: typeof event.timestamp === 'string' ? event.timestamp : new Date().toISOString(),
          status: typeof event.status === 'string' ? event.status : undefined,
          item,
        }]))
        return
      }
      const progressEvent: DownloadProgressSnapshot = {
        type: typeof event.type === 'string' ? event.type : undefined,
        title: typeof event.title === 'string' ? event.title : undefined,
        season: typeof event.season === 'number' ? event.season : null,
        episode: typeof event.episode === 'number' ? event.episode : null,
        current: typeof event.current === 'number' ? event.current : undefined,
        total: typeof event.total === 'number' ? event.total : undefined,
        downloaded: typeof event.downloaded === 'number' ? event.downloaded : undefined,
        bytes_total: typeof event.bytes_total === 'number' ? event.bytes_total : undefined,
        rate_bps: typeof event.rate_bps === 'number' ? event.rate_bps : undefined,
        success: typeof event.success === 'boolean' ? event.success : undefined,
        outcome: typeof event.outcome === 'string' ? event.outcome : undefined,
        server_current: typeof event.server_current === 'number' ? event.server_current : undefined,
        server_total: typeof event.server_total === 'number' ? event.server_total : undefined,
        live_current: typeof event.live_current === 'number' ? event.live_current : undefined,
        live_total: typeof event.live_total === 'number' ? event.live_total : undefined,
        experimental_current: typeof event.experimental_current === 'number' ? event.experimental_current : undefined,
        experimental_total: typeof event.experimental_total === 'number' ? event.experimental_total : undefined,
        updated_at: typeof event.updated_at === 'string' ? event.updated_at : undefined,
      }
      const eventKey = `${progressEvent.title ?? ''}\0${progressEvent.season ?? ''}\0${progressEvent.episode ?? ''}`
      const entry: ProgressEvent = { ...progressEvent, id: nextEventId.current++, message: progressMessage(progressEvent) }
      setEvents((current) => {
        const existingIndex = current.findIndex((item) => `${item.title ?? ''}\0${item.season ?? ''}\0${item.episode ?? ''}` === eventKey)
        if (existingIndex < 0) return [...current, entry]
        return current.map((item, index) => index === existingIndex ? { ...entry, id: item.id } : item)
      })
    }
    return () => socket.close()
  }, [mergeJobOutput, progressMessage, token])

  useEffect(() => {
    if (section !== 'calendar') return
    let current = true
    const loadCalendar = async () => {
      setCalendarLoading(true)
      const headers = token ? { Authorization: `Bearer ${token}` } : undefined
      try {
        const response = await fetch(`/api/calendar?year=${calendarMonth.slice(0, 4)}&month=${Number(calendarMonth.slice(5, 7))}`, { headers })
        if (!response.ok) throw new Error(response.status === 401 ? 'The API token was rejected.' : 'Could not load the release calendar.')
        const data = await response.json() as CalendarData
        if (current) setCalendar(data)
      } catch (caught) {
        if (current) setError(caught instanceof Error ? caught.message : 'Could not load the release calendar.')
      } finally {
        if (current) setCalendarLoading(false)
      }
    }
    void loadCalendar()
    const timer = window.setInterval(() => void loadCalendar(), 15000)
    return () => {
      current = false
      window.clearInterval(timer)
    }
  }, [calendarMonth, section, token])

  const series = (() => {
    const grouped = new Map<number, SeriesSummary>()
    for (const entry of library?.entries ?? []) {
      if (entry.kind !== 'season') continue
      const id = entry.series_id ?? entry.id
      const item = grouped.get(id) ?? {
        id,
        title: entry.title,
        imdb_id: entry.imdb_id,
        poster_url: entry.poster_url,
        background_url: entry.background_url,
        seasons: [],
        known_seasons: library?.known_seasons?.find((catalog) => catalog.series_id === id)?.seasons ?? [],
        downloaded: 0,
        total: 0,
        missing: 0,
        unwatchedDownloaded: 0,
      }
      item.seasons.push(entry)
      item.poster_url ||= entry.poster_url
      item.background_url ||= entry.background_url
      item.downloaded += entry.downloaded
      item.total += entry.catalog_total ?? entry.total
      item.missing += Math.max(0, (entry.catalog_total ?? entry.total) - entry.downloaded)
      const watched = new Set(entry.watched_episodes ?? [])
      item.unwatchedDownloaded += (entry.downloaded_episodes ?? []).filter((episode) => !watched.has(episode)).length
      grouped.set(id, item)
    }
    return [...grouped.values()].sort((left, right) => left.title.localeCompare(right.title))
  })()

  const movies = (library?.entries ?? []).filter((entry) => entry.kind === 'movie')
  const selectedSeries = series.find((item) => item.id === selectedSeriesId) ?? null
  const selectedSeason = selectedSeries?.seasons.find((item) => item.id === selectedSeasonId) ?? null
  const selectedMovie = movies.find((item) => item.id === selectedMovieId) ?? null
  const slugify = (title: string) => title.normalize('NFKD').replace(/[\u0300-\u036f]/g, '').toLowerCase().trim().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '')

  useEffect(() => {
    const path = window.location.pathname
    const seriesSlug = path.match(/^\/series\/([^/]+)/)?.[1]
    const movieSlug = path.match(/^\/(?:films|movies)\/([^/]+)/)?.[1]
    if (seriesSlug) {
      const match = series.find((item) => slugify(item.title) === decodeURIComponent(seriesSlug))
      if (match && match.id !== selectedSeriesId) {
        const firstSeason = match.seasons.toSorted((left, right) => (left.season ?? 0) - (right.season ?? 0))[0]
        setSelectedSeriesId(match.id)
        setSelectedSeasonId(firstSeason?.id ?? null)
        setSelectedMovieId(null)
        setFocusedEpisode(null)
        setHistory(null)
        if (firstSeason) void loadEpisodeHistory({ id: firstSeason.id, kind: 'season' })
      }
    } else if (movieSlug) {
      const match = movies.find((item) => slugify(item.title) === decodeURIComponent(movieSlug))
      if (match && match.id !== selectedMovieId) {
        setSelectedMovieId(match.id)
        setSelectedSeriesId(null)
        setHistory(null)
        void loadEpisodeHistory({ id: match.id, kind: 'movie' })
      }
    } else if (path === '/series' || path === '/films' || path === '/movies') {
      setSelectedSeriesId(null)
      setSelectedMovieId(null)
      setSelectedSeasonId(null)
      setFocusedEpisode(null)
      setDetailOwner(null)
    }
  }, [series, movies, selectedSeriesId, selectedMovieId])

  const loadEpisodeHistory = async (owner: { id: number; kind: 'season' | 'movie' }) => {
    setDetailOwner(owner)
    setDetailLoading(true)
    setHistory(null)
    const headers = token ? { Authorization: `Bearer ${token}` } : undefined
    try {
      const response = await fetch(`/api/episodes/${owner.id}?kind=${owner.kind}`, { headers })
      if (!response.ok) throw new Error(response.status === 401 ? 'The API token was rejected.' : 'Could not load file details.')
      setHistory(await response.json() as EpisodeHistory)
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'Could not load file details.')
    } finally {
      setDetailLoading(false)
    }
  }

  const openSeries = (seriesId: number) => {
    const firstSeason = series.find((item) => item.id === seriesId)?.seasons
      .toSorted((left, right) => (left.season ?? 0) - (right.season ?? 0))[0]
    setSelectedSeriesId(seriesId)
    setSelectedSeasonId(firstSeason?.id ?? null)
    setFocusedEpisode(null)
    setSelectedMovieId(null)
    setHistory(null)
    setSection('series')
    window.history.pushState({}, '', `/series/${slugify(series.find((item) => item.id === seriesId)?.title ?? String(seriesId))}`)
    if (firstSeason) void loadEpisodeHistory({ id: firstSeason.id, kind: 'season' })
    window.scrollTo({ top: 0, behavior: 'smooth' })
  }

  const openMovie = (movie: LibraryEntry) => {
    setSelectedMovieId(movie.id)
    setSelectedSeriesId(null)
    setHistory(null)
    setSection('movies')
    window.history.pushState({}, '', `/films/${slugify(movie.title)}`)
    void loadEpisodeHistory({ id: movie.id, kind: 'movie' })
    window.scrollTo({ top: 0, behavior: 'smooth' })
  }

  const openSpotlight = (item: SpotlightItem) => {
    if (item.kind === 'movie') {
      const movie = movies.find((entry) => entry.id === item.id)
      if (movie) openMovie(movie)
      return
    }
    const seriesId = item.series_id ?? item.id
    const matchingSeason = series.find((entry) => entry.id === seriesId)?.seasons.find((season) => season.season === item.season)
    setSelectedSeriesId(seriesId)
    setSelectedSeasonId(matchingSeason?.id ?? null)
    setFocusedEpisode(item.episode ?? null)
    setSelectedMovieId(null)
    setHistory(null)
    setSection('series')
    window.history.pushState({}, '', `/series/${slugify(series.find((entry) => entry.id === seriesId)?.title ?? String(seriesId))}`)
    if (matchingSeason) void loadEpisodeHistory({ id: matchingSeason.id, kind: 'season' })
    window.scrollTo({ top: 0, behavior: 'smooth' })
  }

  const selectSeason = (season: LibraryEntry) => {
    setSelectedSeasonId(season.id)
    setFocusedEpisode(null)
    void loadEpisodeHistory({ id: season.id, kind: 'season' })
  }

  const setWatched = async (owner: { id: number; kind: 'season' | 'movie' }, episodes: number[], watched: boolean, reloadHistory = true) => {
    if (!episodes.length) return
    const headers = new Headers({ 'Content-Type': 'application/json' })
    if (token) headers.set('Authorization', `Bearer ${token}`)
    try {
      const response = await fetch(`/api/episodes/${owner.id}/watch`, {
        method: 'PUT',
        headers,
        body: JSON.stringify({ kind: owner.kind, episodes, watched }),
      })
      if (!response.ok) throw new Error(response.status === 401 ? 'The API token was rejected.' : 'Could not save watched status.')
      await Promise.all([
        refresh(),
        ...(section === 'news' ? [refreshNews()] : []),
        ...(reloadHistory ? [loadEpisodeHistory(owner)] : []),
      ])
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'Could not save watched status.')
    }
  }

  const redownload = async (owner: { id: number; kind: 'season' | 'movie' }, episode?: number, addonUrl?: string) => {
    const actionKey = `${owner.kind}-${owner.id}-${episode ?? 0}`
    setBusyAction(actionKey)
    const headers = new Headers({ 'Content-Type': 'application/json' })
    if (token) headers.set('Authorization', `Bearer ${token}`)
    try {
      const response = await fetch(`/api/episodes/${owner.id}/redownload`, {
        method: 'POST',
        headers,
        body: JSON.stringify({ kind: owner.kind, episode, addon_url: addonUrl }),
      })
      const body = await response.json() as { detail?: string }
      if (!response.ok) throw new Error(body.detail || (response.status === 401 ? 'The API token was rejected.' : 'Could not queue this re-download.'))
      setError(null)
      await refresh()
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'Could not queue this re-download.')
    } finally {
      setBusyAction(null)
    }
  }

  const deleteEpisodeFile = async (season: LibraryEntry, episode: number) => {
    if (!window.confirm(`Delete Episode ${episode} from disk and the library catalog?`)) return
    const headers = new Headers({ 'Content-Type': 'application/json' })
    if (token) headers.set('Authorization', `Bearer ${token}`)
    try {
      const response = await fetch(`/api/episodes/${season.id}/file`, { method: 'DELETE', headers, body: JSON.stringify({ episode }) })
      const body = await response.json() as { detail?: string }
      if (!response.ok) throw new Error(body.detail || 'Could not delete the episode file.')
      await Promise.all([refresh(), loadEpisodeHistory({ id: season.id, kind: 'season' })])
      setError(null)
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'Could not delete the episode file.')
    }
  }

  const removeLibrarySeason = async (entry: LibraryEntry) => {
    setBusyAction(`remove-season-${entry.id}`)
    const headers = token ? { Authorization: `Bearer ${token}` } : undefined
    try {
      const response = await fetch(`/api/library/season/${entry.id}`, { method: 'DELETE', headers })
      if (!response.ok) {
        const body = await response.json() as { detail?: string }
        throw new Error(body.detail || (response.status === 401 ? 'The API token was rejected.' : 'Could not delete this season folder.'))
      }
      if (selectedSeasonId === entry.id) {
        setSelectedSeasonId(null)
        setDetailOwner(null)
        setHistory(null)
      }
      setError(null)
      await refresh()
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'Could not delete this season folder.')
    } finally {
      setBusyAction(null)
    }
  }

  const removeLibrarySeries = async (item: SeriesSummary) => {
    setBusyAction(`remove-series-${item.id}`)
    const headers = token ? { Authorization: `Bearer ${token}` } : undefined
    try {
      const response = await fetch(`/api/library/series/${item.id}`, { method: 'DELETE', headers })
      if (!response.ok) {
        const body = await response.json() as { detail?: string }
        throw new Error(body.detail || (response.status === 401 ? 'The API token was rejected.' : 'Could not remove this series record.'))
      }
      setError(null)
      await refresh()
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'Could not remove this series record.')
    } finally {
      setBusyAction(null)
    }
  }

  const setLibraryEntryEnabled = async (entry: LibraryEntry, enabled: boolean) => {
    setBusyAction(`enable-${entry.kind}-${entry.id}`)
    const headers = new Headers({ 'Content-Type': 'application/json' })
    if (token) headers.set('Authorization', `Bearer ${token}`)
    try {
      const response = await fetch(`/api/library/${entry.kind}/${entry.id}/enabled`, {
        method: 'PUT',
        headers,
        body: JSON.stringify({ enabled }),
      })
      if (!response.ok) throw new Error(response.status === 401 ? 'The API token was rejected.' : 'Could not enable this library item.')
      setError(null)
      await refresh()
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'Could not enable this library item.')
    } finally {
      setBusyAction(null)
    }
  }

  const setSeasonWatched = async (entry: LibraryEntry, watched: boolean) => {
    setBusyAction(`watched-season-${entry.id}`)
    const headers = new Headers({ 'Content-Type': 'application/json' })
    if (token) headers.set('Authorization', `Bearer ${token}`)
    try {
      const response = await fetch(`/api/library/season/${entry.id}/watched`, {
        method: 'PUT',
        headers,
        body: JSON.stringify({ watched }),
      })
      if (!response.ok) throw new Error(response.status === 401 ? 'The API token was rejected.' : 'Could not update the season watch status.')
      setError(null)
      await refresh()
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'Could not update the season watch status.')
    } finally {
      setBusyAction(null)
    }
  }

  const setKnownSeasonWatched = async (seriesId: number, season: number, watched: boolean) => {
    setBusyAction(`watched-known-season-${seriesId}-${season}`)
    const headers = new Headers({ 'Content-Type': 'application/json' })
    if (token) headers.set('Authorization', `Bearer ${token}`)
    try {
      const response = await fetch(`/api/library/series/${seriesId}/seasons/${season}/watched`, {
        method: 'PUT',
        headers,
        body: JSON.stringify({ watched }),
      })
      if (!response.ok) throw new Error(response.status === 401 ? 'The API token was rejected.' : 'Could not save this season watch status.')
      setError(null)
      await refresh()
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'Could not save this season watch status.')
    } finally {
      setBusyAction(null)
    }
  }

  const addSeriesSeason = async (seriesId: number, season: number) => {
    setBusyAction(`add-season-${seriesId}-${season}`)
    const headers = new Headers({ 'Content-Type': 'application/json' })
    if (token) headers.set('Authorization', `Bearer ${token}`)
    try {
      const response = await fetch(`/api/library/series/${seriesId}/seasons`, {
        method: 'POST',
        headers,
        body: JSON.stringify({ season }),
      })
      if (!response.ok) {
        const body = await response.json() as { detail?: string }
        throw new Error(body.detail || (response.status === 401 ? 'The API token was rejected.' : 'Could not add this season.'))
      }
      setError(null)
      await refresh()
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'Could not add this season.')
    } finally {
      setBusyAction(null)
    }
  }

  const updateControls = async (values: Partial<ControlValues>) => {
    const headers = new Headers({ 'Content-Type': 'application/json' })
    if (token) headers.set('Authorization', `Bearer ${token}`)
    try {
      const response = await fetch('/api/controls', { method: 'POST', headers, body: JSON.stringify(values) })
      if (!response.ok) throw new Error(response.status === 409 ? 'Controls are available during an active download.' : 'Could not update download controls.')
      setControls(await response.json() as ControlValues)
      setError(null)
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'Could not update download controls.')
    }
  }

  const stopDownloads = async (): Promise<boolean> => {
    const headers = new Headers()
    if (token) headers.set('Authorization', `Bearer ${token}`)
    try {
      const response = await fetch('/api/jobs/download/stop', { method: 'POST', headers })
      if (!response.ok) {
        const body = await response.json() as { detail?: string }
        throw new Error(body.detail ?? 'Could not stop downloads.')
      }
      await refresh()
      setError(null)
      return true
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'Could not stop downloads.')
      return false
    }
  }

  const removeAddon = async (addonId: number) => {
    setRemovingAddonId(addonId)
    const headers = new Headers()
    if (token) headers.set('Authorization', `Bearer ${token}`)
    try {
      const response = await fetch(`/api/addons/${addonId}`, { method: 'DELETE', headers })
      if (!response.ok) throw new Error('Could not remove this failed add-on.')
      setAddons((current) => current.map((addon) => addon.id === addonId ? { ...addon, status: 'disabled' } : addon))
      setError(null)
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'Could not remove this failed add-on.')
    } finally {
      setRemovingAddonId(null)
    }
  }

  const runJob = useCallback(async (name: 'configs' | 'download' | 'download-quick' | 'validate-addons' | 'calendar-refresh', libraryItem?: Pick<LibraryEntry, 'kind' | 'id' | 'title'>, addonUrl?: string, episode?: number) => {
    setBusyAction(name)
    if (name === 'configs' || name === 'download' || name === 'download-quick') {
      setEvents([])
      const labels = { configs: 'Update library', download: 'Update and download', 'download-quick': libraryItem ? `Download ${libraryItem.title}` : 'Download only' }
      setJobOutput([{
        id: nextEventId.current++,
        message: `Submitting ${labels[name]} to the API worker`,
        timestamp: new Date().toISOString(),
        status: 'queued',
      }])
    }
    try {
      const headers = new Headers()
      if (libraryItem) headers.set('Content-Type', 'application/json')
      if (token) headers.set('Authorization', `Bearer ${token}`)
      const endpoint = libraryItem
        ? `/api/library/${libraryItem.kind}/${libraryItem.id}/download`
        : `/api/jobs/${name}`
      const response = await fetch(endpoint, {
        method: 'POST',
        headers,
        ...(libraryItem ? { body: JSON.stringify({ addon_url: addonUrl, episode }) } : {}),
      })
      if (!response.ok) {
        const body = await response.json().catch(() => ({})) as { detail?: string }
        if (response.status === 409) await refresh()
        throw new Error(body.detail ?? (response.status === 401
          ? 'The API token was rejected.'
          : libraryItem ? `Could not start a download for ${libraryItem.title}.` : 'Could not start this job.'))
      }
      if (name === 'configs' || name === 'download' || name === 'download-quick') {
        setJobOutput((current) => [...current, {
          id: nextEventId.current++,
          message: 'API accepted the job; waiting for its first work update',
          timestamp: new Date().toISOString(),
          status: 'queued',
        }])
      }
      await refresh()
      setError(null)
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'Could not start this job.')
    } finally {
      setBusyAction(null)
    }
  }, [refresh, token])

  const updateSettings = async (values: SettingsUpdate) => {
    setSavingSettings(true)
    const headers = new Headers({ 'Content-Type': 'application/json' })
    if (token) headers.set('Authorization', `Bearer ${token}`)
    try {
      const response = await fetch('/api/settings', { method: 'PUT', headers, body: JSON.stringify(values) })
      if (!response.ok) throw new Error(response.status === 401 ? 'The API token was rejected.' : 'Could not save settings.')
      setSettings(await response.json() as SettingsValues)
      setError(null)
      return true
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'Could not save settings.')
      return false
    } finally {
      setSavingSettings(false)
    }
  }

  const updateLayout = async (library_layout: SettingsValues['library_layout']): Promise<boolean> => {
    const previous = settings?.library_layout ?? 'stremio'
    setSettings((current) => current ? { ...current, library_layout } : current)
    setSavingLayout(true)
    const headers = new Headers({ 'Content-Type': 'application/json' })
    if (token) headers.set('Authorization', `Bearer ${token}`)
    try {
      const response = await fetch('/api/settings', { method: 'PUT', headers, body: JSON.stringify({ library_layout }) })
      if (!response.ok) throw new Error('Could not save the library layout.')
      setSettings(await response.json() as SettingsValues)
      setError(null)
      return true
    } catch (caught) {
      setSettings((current) => current ? { ...current, library_layout: previous } : current)
      setError(caught instanceof Error ? caught.message : 'Could not save the library layout.')
      return false
    } finally {
      setSavingLayout(false)
    }
  }

  const updateDownloadThreads = async (download_threads: number): Promise<boolean> => {
    const previous = settings?.download_threads ?? 2
    setSettings((current) => current ? { ...current, download_threads } : current)
    const headers = new Headers({ 'Content-Type': 'application/json' })
    if (token) headers.set('Authorization', `Bearer ${token}`)
    try {
      const response = await fetch('/api/settings', { method: 'PUT', headers, body: JSON.stringify({ download_threads }) })
      if (!response.ok) throw new Error('Could not save the download limit.')
      setSettings(await response.json() as SettingsValues)
      setError(null)
      return true
    } catch (caught) {
      setSettings((current) => current ? { ...current, download_threads: previous } : current)
      setError(caught instanceof Error ? caught.message : 'Could not save the download limit.')
      return false
    }
  }

  const changeCalendarMonth = (month: string) => {
    setCalendarMonth(month)
    setCalendarDate(`${month}-01`)
  }

  const handleSectionChange = (value: string) => {
    if (value === 'home' || value === 'series' || value === 'movies' || value === 'library' || value === 'calendar' || value === 'activity' || value === 'download' || value === 'news' || value === 'settings' || value === 'addons') {
      const path = value === 'series' ? '/series'
        : value === 'movies' ? '/films'
          : value === 'settings' ? '/settings'
            : value === 'download' ? '/download'
              : value === 'news' ? '/news'
                : value === 'addons' ? '/addons'
                  : value === 'library' ? '/libray'
                  : '/'
      window.history.pushState({}, '', path)
      setSection(value)
      setSelectedSeriesId(null)
      setSelectedMovieId(null)
      setSelectedSeasonId(null)
      setFocusedEpisode(null)
      setDetailOwner(null)
    }
  }

  const refreshCalendar = () => {
    void runJob('calendar-refresh')
  }

  return (
    <TooltipProvider>
    <SidebarProvider className="dark streaming-shell" defaultOpen={false}>
      <Sidebar collapsible="icon" className="streaming-sidebar">
        <SidebarHeader>
          <div className="sidebar-brand-row">
            <a className="streaming-brand" href="#home" onClick={(event) => { event.preventDefault(); handleSectionChange('home') }} aria-label="Rio home">
              <span className="brand-emblem"><Tv size={17} /></span><span>RIO</span>
            </a>
          </div>
        </SidebarHeader>
        <SidebarContent>
          <SidebarGroup>
            <SidebarGroupLabel className="streaming-sidebar-label">Workspace</SidebarGroupLabel>
            <SidebarGroupContent>
              <SidebarMenu>
                {([
                  { value: 'library', label: 'Library', icon: Library },
                  { value: 'calendar', label: 'Calendar', icon: CalendarDays },
                  { value: 'activity', label: 'Activity', icon: Activity },
                  { value: 'news', label: 'News', icon: Newspaper },
                  { value: 'addons', label: 'Add-ons', icon: Puzzle },
                  { value: 'settings', label: 'Settings', icon: Settings2 },
                ] as const).map(({ value, label, icon: Icon }) => (
                  <SidebarMenuItem key={value}>
                    <SidebarMenuButton isActive={section === value} onClick={() => handleSectionChange(value)} tooltip={label}>
                      <Icon />
                      <span>{label}</span>
                    </SidebarMenuButton>
                  </SidebarMenuItem>
                ))}
              </SidebarMenu>
            </SidebarGroupContent>
          </SidebarGroup>
        </SidebarContent>
        <SidebarRail />
      </Sidebar>

      <SidebarInset>
      <header className="streaming-nav">
        <SidebarTrigger className="streaming-sidebar-trigger" aria-label="Expand or collapse sidebar" />
        <Tabs className="top-tabs" value={section} onValueChange={handleSectionChange}>
          <TabsList variant="line" aria-label="Library sections">
            <TabsTrigger value="home">Home</TabsTrigger>
            <TabsTrigger value="series">Series</TabsTrigger>
            <TabsTrigger value="movies">Films</TabsTrigger>
            <TabsTrigger value="download"><ArrowDownToLine data-icon="inline-start" size={15} /> Downloads</TabsTrigger>
          </TabsList>
        </Tabs>
        <div className="nav-tools">
          <label className="nav-search"><Search size={16} /><Input aria-label="Search your library" placeholder="Search titles" value={search} onChange={(event) => setSearch(event.target.value)} /></label>
          <DropdownMenu open={layoutMenuOpen} onOpenChange={setLayoutMenuOpen}>
            <DropdownMenuTrigger render={<Button variant="ghost" size="icon" aria-label="Open settings menu"><Settings2 /></Button>} />
            <DropdownMenuContent align="end" className="layout-menu w-64">
              <p className="layout-menu-label">Library Layout</p>
              <DropdownMenuRadioGroup
                value={settings?.library_layout ?? 'stremio'}
                onValueChange={(value) => {
                  if (value === 'stremio' || value === 'netflix' || value === 'apple-tv' || value === 'plex' || value === 'disney-plus' || value === 'prime-video') {
                    void updateLayout(value)
                    setLayoutMenuOpen(false)
                  }
                }}
              >
                <DropdownMenuRadioItem value="stremio" disabled={savingLayout}>Stremio</DropdownMenuRadioItem>
                <DropdownMenuRadioItem value="netflix" disabled={savingLayout}>Netflix</DropdownMenuRadioItem>
                <DropdownMenuRadioItem value="apple-tv" disabled={savingLayout}>Apple TV</DropdownMenuRadioItem>
                <DropdownMenuRadioItem value="plex" disabled={savingLayout}>Plex</DropdownMenuRadioItem>
                <DropdownMenuRadioItem value="disney-plus" disabled={savingLayout}>Disney+</DropdownMenuRadioItem>
                <DropdownMenuRadioItem value="prime-video" disabled={savingLayout}>Prime Video</DropdownMenuRadioItem>
              </DropdownMenuRadioGroup>
              <DropdownMenuSeparator />
              <DropdownMenuItem onClick={() => handleSectionChange('settings')}>Open full settings...</DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
      </header>
      <div className={section === 'home' ? 'home-main' : selectedSeries || selectedMovie ? 'streaming-main detail-main' : 'streaming-main'}>
        <ScrollArea className="app-content-scroll">
        {error && <div className="error-banner" role="alert">{error}</div>}
        {loading && !library ? <LoadingLibrary /> : section === 'home' ? <LibraryHome section="home" series={series} movies={movies} spotlight={spotlight} search={search} layout={settings?.library_layout ?? 'stremio'} onOpenSeries={openSeries} onOpenMovie={openMovie} onOpenSpotlight={openSpotlight} onRefreshSpotlight={() => void runJob('calendar-refresh')} />
          : section === 'library' ? <LibraryManager
            series={series}
            movies={movies}
            busy={busyAction !== null || Boolean(jobs?.active.some((job) => job.job === 'download' || job.job === 'download-quick' || job.job === 'configs'))}
            onOpenMovie={openMovie}
            onSetEnabled={(entry, enabled) => void setLibraryEntryEnabled(entry, enabled)}
            onSetSeasonWatched={(entry, watched) => void setSeasonWatched(entry, watched)}
            onSetKnownSeasonWatched={(seriesId, season, watched) => void setKnownSeasonWatched(seriesId, season, watched)}
            onAddSeason={(seriesId, season) => void addSeriesSeason(seriesId, season)}
            onRemoveSeason={(entry) => void removeLibrarySeason(entry)}
            onRemoveSeries={(item) => void removeLibrarySeries(item)}
          />
          : section === 'series' ? selectedSeries ? <SeriesDetail
            key={`${selectedSeries.id}-${selectedSeasonId}-${focusedEpisode ?? ''}`}
            series={selectedSeries}
            token={token}
            selectedSeason={selectedSeason}
            history={detailOwner?.kind === 'season' ? history : null}
            loading={detailLoading && detailOwner?.kind === 'season'}
            busyEpisode={busyAction?.startsWith(`season-${selectedSeasonId}-`) ? Number(busyAction.split('-').at(-1)) : null}
            sourceDownloadBusy={busyAction === 'download-quick' || Boolean(jobs?.active.some((job) => job.job === 'download' || job.job === 'download-quick'))}
            initialEpisode={focusedEpisode}
            onBack={() => { window.history.pushState({}, '', '/series'); setSelectedSeriesId(null); setSelectedSeasonId(null); setDetailOwner(null) }}
            onSelectSeason={selectSeason}
            onSetWatched={(episodes, watched) => selectedSeason && void setWatched({ id: selectedSeason.id, kind: 'season' }, episodes, watched)}
            onRedownload={(season, episode, addonUrl) => void redownload({ id: season.id, kind: 'season' }, episode, addonUrl)}
            onDownloadFromSource={(season, episode, addonUrl) => void runJob('download-quick', { kind: 'season', id: season.id, title: selectedSeries.title }, addonUrl, episode)}
            onDeleteFile={(season, episode) => void deleteEpisodeFile(season, episode)}
          /> : <LibraryHome section="series" series={series} movies={movies} spotlight={spotlight} search={search} layout={settings?.library_layout ?? 'stremio'} onOpenSeries={openSeries} onOpenMovie={openMovie} onOpenSpotlight={openSpotlight} onRefreshSpotlight={() => void runJob('calendar-refresh')} />
            : section === 'movies' ? selectedMovie ? <MovieDetail
              movie={selectedMovie}
              history={detailOwner?.kind === 'movie' ? history : null}
              loading={detailLoading && detailOwner?.kind === 'movie'}
              token={token}
              busy={busyAction !== null || Boolean(jobs?.active.some(job => ['download', 'download-quick', 'redownload'].includes(job.job)))}
              onBack={() => { window.history.pushState({}, '', '/films'); setSelectedMovieId(null); setDetailOwner(null) }}
              onSetWatched={(watched) => void setWatched({ id: selectedMovie.id, kind: 'movie' }, [0], watched)}
              onDownload={(addonUrl, replace) => replace ? void redownload({ id: selectedMovie.id, kind: 'movie' }, undefined, addonUrl) : void runJob('download-quick', selectedMovie, addonUrl)}
               /> : <LibraryHome section="movies" series={series} movies={movies} spotlight={spotlight} search={search} layout={settings?.library_layout ?? 'stremio'} onOpenSeries={openSeries} onOpenMovie={openMovie} onOpenSpotlight={openSpotlight} onRefreshSpotlight={() => void runJob('calendar-refresh')} />
            : section === 'download' ? <DownloadPage entries={library?.entries ?? []} events={events} jobOutput={jobOutput} running={Boolean(jobs?.active.some((job) => job.job === 'download' || job.job === 'download-quick'))} updating={Boolean(jobs?.active.some((job) => job.job === 'configs'))} downloadRunning={Boolean(jobs?.active.some((job) => job.job === 'download' || job.job === 'download-quick'))} stopping={Boolean(jobs?.active.some((job) => (job.job === 'download' || job.job === 'download-quick') && job.status === 'stopping'))} onStopDownloads={() => void stopDownloads()} busy={busyAction !== null} downloadThreads={settings?.download_threads ?? 2} onDownloadThreadsChange={updateDownloadThreads} activeWorkers={controls?.threads ?? null} onActiveWorkersChange={(threads) => void updateControls({ threads })} onStart={(job) => void runJob(job)} onStartItem={(item, addonUrl, episode) => void runJob('download-quick', item, addonUrl, episode)} token={token} audioLanguage={settings?.preferred_audio_language ?? 'english'} subtitleLanguages={settings?.preferred_subtitle_languages ?? ['english']} />
                 : section === 'addons' ? <AddonsPage token={token} /> : section === 'news' ? <NewsPage
                  items={newsItems}
                  loading={newsLoading}
                  error={newsError}
                  busyKey={busyAction}
                  onMarkWatched={(group) => {
                    setBusyAction(group.key)
                    void setWatched({ id: group.owner_id, kind: group.kind }, group.episodes, true, false).finally(() => setBusyAction(null))
                  }}
                /> : section === 'calendar' ? <CalendarPage
                month={calendarMonth}
                selectedDate={calendarDate}
                data={calendar}
                loading={calendarLoading}
                refreshing={busyAction === 'calendar-refresh' || Boolean(jobs?.active.some((job) => job.job === 'calendar-refresh'))}
                onMonthChange={changeCalendarMonth}
                onSelectDate={setCalendarDate}
                onRefresh={refreshCalendar}
              /> : section === 'settings' ? settings ? <SettingsPage token={token} settings={settings} saving={savingSettings} savingLayout={savingLayout} onSave={updateSettings} onLayoutChange={updateLayout} /> : <LoadingLibrary />
                : <OperationsPanel jobs={jobs} addons={addons} events={events} controls={controls} updateControls={updateControls} runJob={runJob} busyAction={busyAction} removingAddonId={removingAddonId} onRemoveAddon={(addonId) => void removeAddon(addonId)} />}
        </ScrollArea>
      </div>
      </SidebarInset>
    </SidebarProvider>
    </TooltipProvider>
  )
}

function LoadingLibrary() {
  return <div className="loading-library" aria-label="Loading library"><Skeleton className="hero-skeleton" /><div className="loading-covers">{Array.from({ length: 6 }, (_, index) => <Skeleton key={index} className="cover-skeleton" />)}</div></div>
}

function OperationsPanel({
  jobs,
  addons,
  events,
  controls,
  updateControls,
  runJob,
  busyAction,
  removingAddonId,
  onRemoveAddon,
}: {
  jobs: JobsResponse | null
  addons: AddonHealth[]
  events: ProgressEvent[]
  controls: ControlValues | null
  updateControls: (values: Partial<ControlValues>) => void
  runJob: (name: 'configs' | 'download' | 'validate-addons') => void
  busyAction: string | null
  removingAddonId: number | null
  onRemoveAddon: (addonId: number) => void
}) {
  const failedAddons = addons.filter((addon) => addon.status === 'failed')
  const workingAddons = addons.filter((addon) => addon.status === 'working')
  const validatingAddons = jobs?.active.some((job) => job.job === 'validate-addons') ?? false
  const refreshingLibrary = jobs?.active.some((job) => job.job === 'configs') ?? false
  const recentRuns = [...(jobs?.active ?? []), ...(jobs?.history ?? [])]
    .toSorted((left, right) => right.started_at.localeCompare(left.started_at))
  return <section className="operations-page">
    <div className="browse-heading"><span className="browse-heading-icon"><Activity size={18} /></span><h1>Activity</h1></div>
    <div className="operations-actions"><Button variant="outline" onClick={() => void runJob('configs')} disabled={busyAction !== null || refreshingLibrary}>{refreshingLibrary ? 'Refreshing library…' : 'Refresh library'}</Button><Button variant="outline" onClick={() => void runJob('validate-addons')} disabled={busyAction !== null || validatingAddons}>{validatingAddons ? 'Validating add-ons…' : 'Validate add-ons'}</Button><Button onClick={() => void runJob('download')} disabled={busyAction !== null}>Download missing</Button></div>
    {controls && <section className="operation-block"><div className="section-title-line"><div><h2>Active download</h2><p>Changes apply to the running session.</p></div></div><div className="live-control-row"><div className="control-pair"><span>Workers</span><Button variant="outline" size="icon-sm" aria-label="Decrease workers" onClick={() => void updateControls({ threads: Math.max(1, controls.threads - 1) })}>−</Button><strong>{controls.threads}</strong><Button variant="outline" size="icon-sm" aria-label="Increase workers" onClick={() => void updateControls({ threads: Math.min(16, controls.threads + 1) })}>+</Button></div><div className="control-pair"><span>Speed</span><Button variant="outline" size="icon-sm" aria-label="Decrease speed" onClick={() => void updateControls({ speed_percent: Math.max(1, controls.speed_percent - 5) })}>−</Button><strong>{controls.speed_percent}%</strong><Button variant="outline" size="icon-sm" aria-label="Increase speed" onClick={() => void updateControls({ speed_percent: Math.min(100, controls.speed_percent + 5) })}>+</Button></div><Button variant={controls.allow_4k ? 'default' : 'outline'} onClick={() => void updateControls({ allow_4k: !controls.allow_4k })}>4K {controls.allow_4k ? 'enabled' : 'disabled'}</Button></div></section>}
    <div className="operations-grid">
      <section className="operation-block"><div className="section-title-line"><div><h2>Live activity</h2><p>Progress from the active downloader</p></div><span className="live-indicator"><i /> Live</span></div><div className="operations-list">{events.map((event) => <p className="live-event" key={event.id}><span className="activity-marker" />{event.message}</p>)}{events.length === 0 && <p className="quiet-empty">No active progress events.</p>}</div></section>
      <section className="operation-block"><div className="section-title-line"><div><h2>Recent runs</h2><p>Latest scheduled and manual jobs</p></div></div><div className="operations-list">{recentRuns.slice(0, 10).map((run) => <div className="operation-row" key={run.id ?? `${run.job}:${run.started_at}`}><span className={`run-status ${run.status}`} /><span>{run.job}<small>{new Date(run.started_at).toLocaleString()}</small>{run.status === 'failed' && run.detail && <small className="operation-error">{run.detail}</small>}</span><Badge variant={run.status === 'failed' ? 'destructive' : run.status === 'running' || run.status === 'queued' ? 'secondary' : 'outline'}>{run.status}</Badge></div>)}{!recentRuns.length && <p className="quiet-empty">No runs recorded yet.</p>}</div></section>
      <section className="operation-block"><div className="section-title-line"><div><h2>Sources</h2><p>Verified add-ons from completed downloads</p></div></div><div className="operations-list">{workingAddons.slice(0, 12).map((addon) => <div className="operation-row" key={addon.id}><span className="run-status ok" /><span className="operation-addon">{addon.url}<small>{addon.downloads_completed} completed downloads</small></span><Badge variant="outline">working</Badge></div>)}{!workingAddons.length && <p className="quiet-empty">Verified sources appear after a completed download.</p>}</div></section>
      {failedAddons.length > 0 && <section className="operation-block"><div className="section-title-line"><div><h2>Failed add-ons</h2><p>Remove broken add-ons to exclude them from future searches.</p></div><Badge variant="destructive">{failedAddons.length}</Badge></div><div className="operations-list">{failedAddons.map((addon) => <div className="operation-row" key={addon.id}><span className="run-status failed" /><span className="operation-addon">{addon.url}<small>{addon.last_error || 'Last validation failed'}</small></span><Button variant="destructive" size="sm" disabled={removingAddonId === addon.id} onClick={() => onRemoveAddon(addon.id)}><Trash2 data-icon="inline-start" size={14} />{removingAddonId === addon.id ? 'Removing…' : 'Remove'}</Button></div>)}</div></section>}
    </div>
  </section>
}
