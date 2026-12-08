import { useState } from 'react'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { ToggleGroup, ToggleGroupItem } from '@/components/ui/toggle-group'
import { AppleTVLayout } from './layouts/AppleTVLayout'
import { DisneyPlusLayout } from './layouts/DisneyPlusLayout'
import { NetflixLayout } from './layouts/NetflixLayout'
import { PlexLayout } from './layouts/PlexLayout'
import { PrimeVideoLayout } from './layouts/PrimeVideoLayout'
import { StremioLayout } from './layouts/StremioLayout'
import { BrowsePosterCard } from './layouts/shared'
import type { FeaturedTitle, LayoutProps } from './layouts/shared'
import type { LibraryEntry, Section, SeriesSummary, LibraryLayout, SpotlightItem } from './types'

type Props = {
  section: Section
  series: SeriesSummary[]
  movies: LibraryEntry[]
  spotlight: SpotlightItem[]
  search: string
  layout: LibraryLayout
  onOpenSeries: (seriesId: number) => void
  onOpenMovie: (movie: LibraryEntry) => void
  onOpenSpotlight: (item: SpotlightItem) => void
  onRefreshSpotlight: () => void
}

export function LibraryHome({ section, series, movies, spotlight, search, layout, onOpenSeries, onOpenMovie, onOpenSpotlight, onRefreshSpotlight }: Props) {
  const [featuredIndex, setFeaturedIndex] = useState(0)
  const query = search.trim().toLocaleLowerCase()
  const inSection = (kind: 'series' | 'movie') => section === 'home' || (section === 'series' && kind === 'series') || (section === 'movies' && kind === 'movie')
  const visibleSeries = inSection('series') ? series.filter((item) => item.title.toLocaleLowerCase().includes(query)) : []
  const visibleMovies = inSection('movie') ? movies.filter((item) => item.title.toLocaleLowerCase().includes(query)) : []
  if (section === 'series' || section === 'movies') {
    return <CatalogBrowse section={section} series={visibleSeries} movies={visibleMovies} onOpenSeries={onOpenSeries} onOpenMovie={onOpenMovie} />
  }
  const recent = spotlight.filter((item) => inSection(item.kind) && item.title.toLocaleLowerCase().includes(query))
  const featuredItems: FeaturedTitle[] = recent.map((item) => ({
    key: `${item.kind}-${item.id}-${item.season ?? 0}`,
    kind: item.kind,
    title: item.title,
    posterUrl: item.episode_image_url || item.poster_url || null,
    backdropUrl: item.background_url || item.poster_url || item.episode_image_url || null,
    label: item.kind === 'series' ? 'NEW EPISODE' : 'RECENTLY RELEASED',
    detail: item.kind === 'series'
      ? `S${String(item.season).padStart(2, '0')}E${String(item.episode).padStart(2, '0')}${item.episode_title ? ` · ${item.episode_title}` : ''}`
      : `Released ${new Date(`${item.release_at.slice(0, 10)}T00:00:00`).toLocaleDateString()}`,
    onOpen: () => onOpenSpotlight(item),
  }))
  if (featuredItems.length === 0) {
    const fallbackSeries = visibleSeries[0]
    const fallbackMovie = visibleMovies[0]
    if (fallbackSeries) featuredItems.push({
      key: `series-${fallbackSeries.id}`,
      kind: 'series',
      title: fallbackSeries.title,
      posterUrl: fallbackSeries.poster_url || null,
      backdropUrl: fallbackSeries.background_url || fallbackSeries.poster_url || null,
      label: 'IN YOUR LIBRARY',
      detail: `${fallbackSeries.seasons.length} ${fallbackSeries.seasons.length === 1 ? 'season' : 'seasons'} · ${fallbackSeries.missing} episodes missing`,
      onOpen: () => onOpenSeries(fallbackSeries.id),
    })
    else if (fallbackMovie) featuredItems.push({
      key: `movie-${fallbackMovie.id}`,
      kind: 'movie',
      title: fallbackMovie.title,
      posterUrl: fallbackMovie.poster_url || null,
      backdropUrl: fallbackMovie.background_url || fallbackMovie.poster_url || null,
      label: 'IN YOUR LIBRARY',
      detail: fallbackMovie.watched ? 'Watched' : fallbackMovie.downloaded ? 'Available to watch' : 'Not downloaded',
      onOpen: () => onOpenMovie(fallbackMovie),
    })
  }
  const activeFeaturedIndex = featuredItems.length ? featuredIndex % featuredItems.length : 0
  const featured = featuredItems[activeFeaturedIndex] ?? null
  const moveFeatured = (direction: -1 | 1) => setFeaturedIndex((index) => featuredItems.length
    ? (index + direction + featuredItems.length) % featuredItems.length
    : 0)

  const props: LayoutProps = {
    section: 'home',
    title: 'Your library',
    description: 'Your series and films, ready when you are.',
    series: visibleSeries,
    movies: visibleMovies,
    recent: featuredItems.length > 0 && recent.length > 0 ? featuredItems : [],
    featured,
    featuredItems,
    featuredIndex: activeFeaturedIndex,
    onPreviousFeatured: () => moveFeatured(-1),
    onNextFeatured: () => moveFeatured(1),
    onSelectFeatured: (index) => setFeaturedIndex(index),
    onOpenSeries,
    onOpenMovie,
    onRefreshSpotlight,
  }

  if (layout === 'netflix') return <NetflixLayout {...props} />
  if (layout === 'apple-tv') return <AppleTVLayout {...props} />
  if (layout === 'plex') return <PlexLayout {...props} />
  if (layout === 'disney-plus') return <DisneyPlusLayout {...props} />
  if (layout === 'prime-video') return <PrimeVideoLayout {...props} />
  return <StremioLayout {...props} />
}

function CatalogBrowse({ section, series, movies, onOpenSeries, onOpenMovie }: {
  section: Extract<Section, 'series' | 'movies'>
  series: SeriesSummary[]
  movies: LibraryEntry[]
  onOpenSeries: (seriesId: number) => void
  onOpenMovie: (movie: LibraryEntry) => void
}) {
  type BrowseMode = 'last-watched' | 'az' | 'za' | 'most-watched' | 'watched' | 'not-watched'
  type Availability = 'all' | 'downloaded' | 'missing'
  const [mode, setMode] = useState<BrowseMode>('last-watched')
  const [availability, setAvailability] = useState<Availability>('all')

  const watchedEpisodeCount = (item: SeriesSummary) => item.seasons.reduce((count, season) => count + (season.watched_episodes?.length ?? 0), 0)
  const isSeriesWatched = (item: SeriesSummary) => item.downloaded > 0 && item.unwatchedDownloaded === 0
  const isMovieWatched = (item: LibraryEntry) => Boolean(item.watched)
  const compareTitles = (left: string, right: string) => left.localeCompare(right)
  const direction = mode === 'za' ? -1 : 1
  const visibleSeries = series
    .filter((item) => availability === 'all' || (availability === 'downloaded' ? item.missing === 0 : item.missing > 0))
    .filter((item) => mode !== 'watched' || isSeriesWatched(item))
    .filter((item) => mode !== 'not-watched' || !isSeriesWatched(item))
    .toSorted((left, right) => mode === 'most-watched' || mode === 'last-watched'
      ? watchedEpisodeCount(right) - watchedEpisodeCount(left) || compareTitles(left.title, right.title)
      : compareTitles(left.title, right.title) * direction)
  const visibleMovies = movies
    .filter((item) => availability === 'all' || (availability === 'downloaded' ? item.missing === 0 : item.missing > 0))
    .filter((item) => mode !== 'watched' || isMovieWatched(item))
    .filter((item) => mode !== 'not-watched' || !isMovieWatched(item))
    .toSorted((left, right) => mode === 'most-watched' || mode === 'last-watched'
      ? Number(isMovieWatched(right)) - Number(isMovieWatched(left)) || compareTitles(left.title, right.title)
      : compareTitles(left.title, right.title) * direction)
  const modeOptions: { value: BrowseMode; label: string }[] = [
    { value: 'last-watched', label: 'Last Watched' },
    { value: 'az', label: 'A–Z' },
    { value: 'za', label: 'Z–A' },
    { value: 'most-watched', label: 'Most Watched' },
    { value: 'watched', label: 'Watched' },
    { value: 'not-watched', label: 'Not Watched' },
  ]

  return <section className="catalog-browse">
    <div className="catalog-browse-toolbar">
      <Select value={availability} onValueChange={(value) => {
        if (value === 'all' || value === 'downloaded' || value === 'missing') setAvailability(value)
      }}>
        <SelectTrigger aria-label="Filter titles by download status" className="catalog-availability"><SelectValue /></SelectTrigger>
        <SelectContent>
          <SelectItem value="all">All</SelectItem>
          <SelectItem value="downloaded">Downloaded</SelectItem>
          <SelectItem value="missing">Missing downloads</SelectItem>
        </SelectContent>
      </Select>
      <ToggleGroup multiple={false} value={[mode]} onValueChange={(values) => {
        const value = values[0]
        if (value === 'last-watched' || value === 'az' || value === 'za' || value === 'most-watched' || value === 'watched' || value === 'not-watched') setMode(value)
      }} className="catalog-browse-modes" variant="default" aria-label="Sort and filter titles">
        {modeOptions.map((option) => <ToggleGroupItem key={option.value} value={option.value}>{option.label}</ToggleGroupItem>)}
      </ToggleGroup>
    </div>
    {section === 'series' ? visibleSeries.length > 0 ? <div className="catalog-poster-grid">{visibleSeries.map((item) => {
      const extraSeasons = Math.max(0, (item.known_seasons?.length ?? 0) - item.seasons.length)
      return <BrowsePosterCard key={item.id} title={item.title} posterUrl={item.poster_url} watched={isSeriesWatched(item)} badge={extraSeasons > 0 ? `+${extraSeasons}` : undefined} progress={item.total ? Math.round(item.downloaded / item.total * 100) : 0} onOpen={() => onOpenSeries(item.id)} />
    })}</div> : <p className="catalog-empty">No series match these filters.</p>
      : visibleMovies.length > 0 ? <div className="catalog-poster-grid">{visibleMovies.map((item) => <BrowsePosterCard key={item.id} title={item.title} posterUrl={item.poster_url} watched={isMovieWatched(item)} badge={item.release_date?.slice(0, 4)} progress={item.downloaded ? 100 : 0} onOpen={() => onOpenMovie(item)} />)}</div>
        : <p className="catalog-empty">No films match these filters.</p>}
  </section>
}
