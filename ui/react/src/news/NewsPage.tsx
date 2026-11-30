import { Check, Clapperboard, Film, Newspaper } from 'lucide-react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent } from '@/components/ui/card'

export type NewsItem = {
  kind: 'season' | 'movie'
  owner_id: number
  title: string
  season: number | null
  episode: number
  downloaded_at: string
  poster_url: string | null
}

type Props = {
  items: NewsItem[]
  loading: boolean
  error: string | null
  busyKey: string | null
  onMarkWatched: (group: { kind: 'season' | 'movie'; owner_id: number; episodes: number[]; key: string }) => void
}

export function NewsPage({ items, loading, error, busyKey, onMarkWatched }: Props) {
  const monthLabel = (key: string) => new Date(`${key}-01T12:00:00`).toLocaleDateString(undefined, {
    month: 'long',
    year: 'numeric',
  })
  type MonthGroup = {
    key: string
    month: string
    kind: NewsItem['kind']
    owner_id: number
    title: string
    season: number | null
    poster_url: string | null
    episodes: number[]
    downloaded_at: string
  }
  const groups = new Map<string, MonthGroup>()

  for (const item of items) {
    const month = item.downloaded_at.slice(0, 7)
    const key = `${month}:${item.kind}:${item.owner_id}`
    const group = groups.get(key) ?? {
      key,
      month,
      kind: item.kind,
      owner_id: item.owner_id,
      title: item.title,
      season: item.season,
      poster_url: item.poster_url,
      episodes: [],
      downloaded_at: item.downloaded_at,
    }
    if (item.kind === 'season') group.episodes.push(item.episode)
    group.downloaded_at = item.downloaded_at > group.downloaded_at ? item.downloaded_at : group.downloaded_at
    groups.set(key, group)
  }

  const groupedByMonth = new Map<string, MonthGroup[]>()
  for (const group of groups.values()) {
    groupedByMonth.set(group.month, [...(groupedByMonth.get(group.month) ?? []), group])
  }

  return <section className="news-page" aria-labelledby="news-title">
    <header className="news-heading">
      <span className="news-heading-icon"><Newspaper size={19} /></span>
      <h1 id="news-title">News</h1>
      <Badge variant="outline">{items.length} new {items.length === 1 ? 'download' : 'downloads'}</Badge>
    </header>
    <p className="news-intro">Recent additions to your library, grouped by the month they arrived. Mark a season bundle or film watched when you’re done with it.</p>
    {error && <p className="news-state" role="alert">{error}</p>}
    {loading && items.length === 0 ? <p className="news-state" role="status">Loading your downloads…</p>
      : !error && groupedByMonth.size === 0 ? <div className="news-empty">
        <span><Clapperboard size={21} /></span><h2>You’re all caught up</h2>
        <p>New downloads will stay here until you mark them watched.</p>
      </div>
        : [...groupedByMonth.entries()].toSorted(([left], [right]) => right.localeCompare(left)).map(([month, monthGroups]) => <section className="news-month" key={month}>
          <header><h2>{monthLabel(month)}</h2><span>{monthGroups.reduce((count, group) => count + (group.kind === 'movie' ? 1 : group.episodes.length), 0)} unwatched</span></header>
          <div className="news-items">{monthGroups.toSorted((left, right) => right.downloaded_at.localeCompare(left.downloaded_at)).map((group) => {
            const episodes = group.kind === 'movie' ? [0] : group.episodes.toSorted((left, right) => left - right)
            return <Card className="news-item" key={group.key}>
              <div className="news-poster">
                {group.poster_url ? <img src={group.poster_url} alt="" /> : group.kind === 'movie' ? <Film size={20} /> : <Clapperboard size={20} />}
              </div>
              <CardContent className="news-item-content">
                <div className="news-item-copy">
                  <span className="news-item-kind">{group.kind === 'movie' ? 'FILM' : `SEASON ${String(group.season ?? 0).padStart(2, '0')}`}</span>
                  <h3>{group.title}</h3>
                  <p>{group.kind === 'movie'
                    ? 'Added to your library'
                    : `${episodes.length} new ${episodes.length === 1 ? 'episode' : 'episodes'} · ${episodes.map((episode) => `E${String(episode).padStart(2, '0')}`).join(', ')}`}</p>
                </div>
                <div className="news-item-action">
                  <time dateTime={group.downloaded_at}>{new Date(group.downloaded_at).toLocaleDateString(undefined, { month: 'short', day: 'numeric' })}</time>
                  <Button size="sm" variant="outline" aria-label={`Mark ${group.title}${group.kind === 'season' ? ` season ${group.season}` : ''} watched`} disabled={busyKey !== null} onClick={() => onMarkWatched({
                    kind: group.kind,
                    owner_id: group.owner_id,
                    episodes,
                    key: group.key,
                  })}><Check data-icon="inline-start" size={15} />Watched</Button>
                </div>
              </CardContent>
            </Card>
          })}</div>
        </section>)}
  </section>
}
