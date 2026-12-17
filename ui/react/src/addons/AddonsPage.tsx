import { useCallback, useEffect, useRef, useState } from 'react'
import { ClipboardPaste, Download, ExternalLink, Eye, LayoutGrid, List, Plus, Puzzle, RefreshCw, Search, ShieldCheck, Table2, Trash2, Upload } from 'lucide-react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { ScrollArea } from '@/components/ui/scroll-area'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { ToggleGroup, ToggleGroupItem } from '@/components/ui/toggle-group'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'

type Addon = {
  instance_id: string
  url: string
  configure_url?: string
  official?: boolean
  managed?: boolean
  removable?: boolean
  enabled?: boolean
  installed?: boolean
  runtime_note?: string
  preview_id?: string
  already_installed?: boolean
  manifest: {
    id: string
    version?: string
    name: string
    description?: string
    logo?: string
    types: string[]
    resources: (string | { name: string })[]
    behaviorHints?: { configurable?: boolean; configurationRequired?: boolean; adult?: boolean }
  }
}

export function AddonsPage({ token }: { token: string }) {
  const [addons, setAddons] = useState<Addon[]>([])
  const [loading, setLoading] = useState(true)
  const [query, setQuery] = useState('')
  const [filter, setFilter] = useState('all')
  const [tab, setTab] = useState('all')
  const [view, setView] = useState(() => {
    const saved = localStorage.getItem('addons-view')
    return saved === 'table' || saved === 'grid' ? saved : 'list'
  })
  const results = useRef<HTMLDivElement>(null)
  const resetScroll = () => results.current?.querySelector('[data-slot="scroll-area-viewport"]')?.scrollTo(0, 0)
  const [selected, setSelected] = useState<Addon | null>(null)
  const [adding, setAdding] = useState(false)
  const [configuring, setConfiguring] = useState<Addon | null>(null)
  const [manifestUrl, setManifestUrl] = useState('')
  const [revealedUrl, setRevealedUrl] = useState('')
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const importFileRef = useRef<HTMLInputElement>(null)
  const request = useCallback(async (url: string, method = 'GET', body?: unknown, signal?: AbortSignal) => {
    const auth = new Headers()
    if (token) auth.set('Authorization', `Bearer ${token}`)
    if (body !== undefined) auth.set('Content-Type', 'application/json')
    const response = await fetch(url, { method, headers: auth, body: JSON.stringify(body), signal })
    if (!response.ok) {
      if (response.status === 405 && method === 'PUT') throw new Error('The running API does not support add-on toggles. Restart the backend and reload Add-ons.')
      const result = await response.json().catch(() => null)
      throw new Error(typeof result?.detail === 'string' ? result.detail : `Add-on request failed (${response.status}).`)
    }
    return response
  }, [token])
  const loadAddons = useCallback(async (signal?: AbortSignal): Promise<Addon[]> => {
    const result: { addons: Addon[] } = await (await request('/api/addons/installed', 'GET', undefined, signal)).json()
    return result.addons
  }, [request])
  useEffect(() => {
    const controller = new AbortController()
    void loadAddons(controller.signal).then(data => {
      if (!controller.signal.aborted) setAddons(data)
    }).catch(() => {
      if (!controller.signal.aborted) setError('Could not load add-ons. Check your connection and retry.')
    }).finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [loadAddons])

  const close = () => {
    setSelected(null)
    setAdding(false)
    setConfiguring(null)
    setManifestUrl('')
    setRevealedUrl('')
    setError('')
  }
  const run = async (action: string, task: () => Promise<void>) => {
    setBusy(action)
    setError('')
    setNotice('')
    try { await task() }
    catch (caught) { setError(caught instanceof Error ? caught.message : 'Add-on request failed.') }
    finally { setBusy('') }
  }
  const change = async (url: string, method: string, message: string, data?: unknown) => {
    await request(url, method, data)
    close()
    setAddons(await loadAddons())
    setNotice(message)
  }
  const validate = () => run('validate', async () => {
    await request('/api/jobs/validate-addons', 'POST')
    for (;;) {
      await new Promise(resolve => window.setTimeout(resolve, 1000))
      const jobs: { active: { job: string }[]; history: { job: string; status: string; detail?: string }[] } = await (await request('/api/jobs')).json()
      if (jobs.active.some(job => job.job === 'validate-addons')) continue
      const result = jobs.history.find(job => job.job === 'validate-addons')
      setAddons(await loadAddons())
      if (result?.status === 'failed' || result?.status === 'interrupted') throw new Error(result.detail || 'Validation failed.')
      setNotice('Validation finished. Unavailable providers were removed from active searches.')
      break
    }
  })
  const exportAddons = () => run('export', async () => {
    if (!window.confirm('The backup can contain private configuration links. Download it?')) return
    const anchor = document.createElement('a')
    anchor.href = URL.createObjectURL(await (await request('/api/addons/export')).blob())
    anchor.download = 'py-stremio-addons.json'
    anchor.click()
    URL.revokeObjectURL(anchor.href)
  })
  const importAddons = (file: File) => run('import', async () => {
    if (!window.confirm('Replace your saved add-ons and enablement settings with this backup?')) return
    await change('/api/addons/import', 'POST', 'Add-ons restored.', JSON.parse(await file.text()))
  })
  const preview = (input?: string) => run('preview', async () => {
    let url = input?.trim()
    if (input === undefined) {
      try {
        url = (await navigator.clipboard.readText()).trim()
      } catch {
        throw new Error('Clipboard access is unavailable. Paste the link into the field and choose Preview.')
      }
    }
    if (!url || !/^(https|stremio):\/\/[^\s]+$/i.test(url)) {
      throw new Error('Copy the full HTTPS or stremio:// install link from the provider.')
    }
    if (adding && !/\/manifest\.json\/?$/i.test(new URL(url).pathname)) {
      throw new Error('Use Copy Link on the provider page. The install link should end in /manifest.json.')
    }
    const addon: Addon = await (await request('/api/addons/preview', 'POST', { url })).json()
    setManifestUrl('')
    setSelected(addon)
    setAdding(false)
  })
  const configure = (addon: Addon) => {
    close()
    setConfiguring(addon)
    setAdding(true)
  }
  const resources = (addon: Addon) => addon.manifest.resources.map(resource => typeof resource === 'string' ? resource : resource.name)
  const state = (addon: Addon) => !addon.installed ? 'Available' : !addon.enabled ? 'Disabled' : addon.manifest.behaviorHints?.configurationRequired ? 'Needs setup' : 'Enabled'
  const visible = addons.filter(addon => {
    const { name, description, id, types } = addon.manifest
    if (tab === 'installed' && !addon.installed || tab === 'available' && addon.installed || tab === 'disabled' && (!addon.installed || addon.enabled)) return false
    if (filter !== 'all' && !resources(addon).includes(filter) && !types.includes(filter)) return false
    return [name, description, id, addon.url, ...types, ...resources(addon)].join(' ').toLowerCase().includes(query.trim().toLowerCase())
  })
  const actions = (addon: Addon, details = false) => {
    const required = addon.manifest.behaviorHints?.configurationRequired
    const path = addon.official ? `/api/addons/stremio/${addon.instance_id.slice('stremio:'.length)}` : `/api/addons/installed/${addon.instance_id}`
    const name = addon.manifest.name
    const install = () => {
      if (!addon.official && !addon.preview_id) return preview(addon.url)
      return run('install', async () => {
        await change(addon.official ? path : '/api/addons/install', 'POST', `${name} installed in py-stremio.`,
          addon.preview_id ? { preview_id: addon.preview_id, collection: 'stremio' } : undefined)
        setTab('installed')
        setQuery('')
        setFilter('all')
        resetScroll()
      })
    }
    return <>
      {addon.configure_url && (!addon.preview_id || required) && <Button variant="outline" disabled={!!busy} onClick={() => configure(addon)}>Configure</Button>}
      {addon.already_installed ? <Badge>Already installed</Badge> : addon.installed ? <>
        <Button variant={addon.enabled ? 'outline' : 'default'} disabled={!!busy} onClick={() => void run('toggle', () => change(path, 'PUT', `${name} ${addon.enabled ? 'disabled' : 'enabled'}.`, { enabled: !addon.enabled }))}>{addon.enabled ? 'Disable' : 'Enable'}</Button>
        {details && addon.removable && <Button variant="destructive" disabled={!!busy} onClick={() => void run('remove', () => change(path, 'DELETE', `${name} uninstalled.`))}><Trash2 />Uninstall</Button>}
      </> : !required && <Button className="addons-add-button" disabled={!!busy} onClick={() => void install()}><Plus />{addon.preview_id ? 'Install in py-stremio' : 'Install'}</Button>}
    </>
  }
  const status = (addon: Addon) => <span className="addon-status" data-state={state(addon)}>{state(addon)}</span>
  const identity = (addon: Addon) => <Button variant="ghost" className="addon-identity" aria-label={`View ${addon.manifest.name} details`} onClick={() => { close(); setSelected(addon) }}>
    <span className="addon-logo-wrap">
      {addon.manifest.logo?.startsWith('https://') && !addon.manifest.behaviorHints?.adult && <img className="addon-logo" src={addon.manifest.logo} alt="" loading="lazy" referrerPolicy="no-referrer" onError={event => event.currentTarget.parentElement?.setAttribute('data-image-error', 'true')} />}
      <span className="addon-logo addon-logo-fallback"><Puzzle /></span>
    </span>
    <span className="addon-info">
      <span className="addon-name-line"><strong title={addon.manifest.name}>{addon.manifest.name}</strong>{addon.manifest.version && <small>v{addon.manifest.version}</small>}{addon.manifest.behaviorHints?.adult && <Badge>18+</Badge>}{view === 'list' && status(addon)}</span>
      {view !== 'table' && <>
        <span className="addon-types">{[...resources(addon), ...addon.manifest.types].join(' · ')}</span>
        <span className="addon-description">{addon.manifest.description || addon.runtime_note || addon.url}</span>
      </>}
      <span className="addon-host">{addon.url.split('/')[2]}</span>
    </span>
  </Button>
  const dialogOpen = adding || !!selected
  const alert = error && <p className="addons-error" role="alert">{error}</p>
  return <section className="addons-page">
    <header className="addons-heading">
      <div><h1>Stremio add-ons</h1><p>{addons.filter(addon => state(addon) === 'Enabled').length} enabled · {addons.length} sources</p></div>
      <div className="addons-toolbar-actions">
        <Button variant="ghost" disabled={!!busy} onClick={() => void exportAddons()}><Download />Export</Button>
        <Button variant="ghost" disabled={!!busy} onClick={() => importFileRef.current?.click()}><Upload />Import</Button>
        <Input ref={importFileRef} type="file" className="addons-import-file" accept=".json" aria-label="Import add-ons" onChange={event => {
          const file = event.target.files?.[0]
          event.target.value = ''
          if (file) void importAddons(file)
        }} />
        <Button variant="outline" disabled={!!busy} onClick={() => void run('refresh', () => change('/api/addons/refresh', 'POST', 'Stremio directory refreshed.'))}><RefreshCw />{busy === 'refresh' ? 'Refreshing…' : 'Refresh'}</Button>
        <Button variant="outline" disabled={!!busy} onClick={() => void validate()}><ShieldCheck />{busy === 'validate' ? 'Validating…' : 'Validate'}</Button>
        <Button className="addons-add-button" disabled={!!busy} onClick={() => { close(); setAdding(true) }}><Plus />Add add-on</Button>
      </div>
    </header>
    <div className="addons-toolbar">
      <Tabs value={tab} onValueChange={value => { setTab(String(value)); resetScroll() }}><TabsList variant="line" aria-label="Add-on status">
        <TabsTrigger value="all">All sources</TabsTrigger><TabsTrigger value="installed">Installed</TabsTrigger><TabsTrigger value="available">Available</TabsTrigger><TabsTrigger value="disabled">Disabled</TabsTrigger>
      </TabsList></Tabs>
      <div className="addons-filters">
        <ToggleGroup className="addons-views" aria-label="Add-on layout" spacing={1} value={[view]} onValueChange={([next]) => {
          if (!next) return
          setView(next)
          localStorage.setItem('addons-view', next)
          resetScroll()
        }}>
          <ToggleGroupItem value="table" aria-label="Table view" title="Table view"><Table2 /></ToggleGroupItem>
          <ToggleGroupItem value="grid" aria-label="Grid view" title="Grid view"><LayoutGrid /></ToggleGroupItem>
          <ToggleGroupItem value="list" aria-label="List view" title="List view"><List /></ToggleGroupItem>
        </ToggleGroup>
        <Select value={filter} onValueChange={value => { setFilter(value || 'all'); resetScroll() }}>
          <SelectTrigger aria-label="Filter by capability"><SelectValue /></SelectTrigger>
          <SelectContent>{Object.entries({ all: 'All types', stream: 'Streams', movie: 'Movies', series: 'Series', catalog: 'Catalogs', meta: 'Metadata', subtitles: 'Subtitles', tv: 'Live TV' }).map(([value, label]) => <SelectItem key={value} value={value}>{label}</SelectItem>)}</SelectContent>
        </Select>
        <label className="addons-search"><Search size={16} /><Input type="search" value={query} placeholder="Search by name or host" aria-label="Search add-ons" onChange={event => { setQuery(event.target.value); resetScroll() }} /></label>
      </div>
    </div>
    {!dialogOpen && alert}
    {notice && <div role="status" className="addons-notice">{notice}<Button variant="ghost" onClick={() => setNotice('')}>Dismiss</Button></div>}
    <ScrollArea ref={results} className="addons-results" role="region" aria-label="Add-on results">
      {loading ? <p role="status">Loading add-ons…</p> : !visible.length ? <div className="addons-empty"><Puzzle /><h2>No matching add-ons</h2><Button variant="outline" onClick={() => { setQuery(''); setTab('all'); setFilter('all') }}>Clear filters</Button></div> : view === 'table' ? (
        <Table className="addons-table" aria-label="Add-ons">
          <TableHeader><TableRow>
            <TableHead>Add-on</TableHead><TableHead>Resources</TableHead><TableHead>Types</TableHead><TableHead>Status</TableHead><TableHead>Actions</TableHead>
          </TableRow></TableHeader>
          <TableBody>{visible.map(addon => <TableRow key={addon.instance_id}>
            <TableCell>{identity(addon)}</TableCell>
            <TableCell>{resources(addon).join(', ') || '—'}</TableCell>
            <TableCell>{addon.manifest.types.join(', ') || '—'}</TableCell>
            <TableCell>{status(addon)}</TableCell>
            <TableCell><div className="addon-card-actions">{actions(addon)}</div></TableCell>
          </TableRow>)}</TableBody>
        </Table>
      ) : <div className={`addons-list addons-list--${view}`}>
        {visible.map(addon => <article className="addon-card" key={addon.instance_id}>
          {identity(addon)}
          {view === 'grid' && status(addon)}
          <div className="addon-card-actions">{actions(addon)}</div>
        </article>)}
      </div>}
    </ScrollArea>
    <Dialog open={dialogOpen} onOpenChange={open => { if (!open && !busy) close() }}>
      <DialogContent className="addon-dialog">
        {adding ? <>
          <DialogHeader>
            <DialogTitle>{configuring ? `Configure ${configuring.manifest.name} for py-stremio` : 'Add to py-stremio'}</DialogTitle>
            <DialogDescription>Use the provider’s Copy Link option. Its Install button opens the desktop app.</DialogDescription>
          </DialogHeader>
          {configuring?.configure_url?.startsWith('https://') && <>
            <Button variant="outline" onClick={() => window.open(configuring.configure_url, '_blank', 'noopener,noreferrer')}><ExternalLink />Open {configuring.manifest.name} settings</Button>
            <p className="addon-dialog-description">Choose your settings, then select <strong>Copy Link</strong> or right-click Install and choose <strong>Copy link address</strong>. Return here to preview your configuration.</p>
          </>}
          <label className="addon-url-label" htmlFor="manifest">Private install link</label>
          <Input id="manifest" type="password" autoComplete="off" spellCheck={false} value={manifestUrl} placeholder="HTTPS or stremio:// link" onChange={event => setManifestUrl(event.target.value)} onKeyDown={event => {
            if (event.key === 'Enter' && !busy && manifestUrl.trim()) void preview(manifestUrl)
          }} />
          {alert}
          <DialogFooter><Button variant="outline" disabled={!!busy} onClick={close}>Cancel</Button>
            <Button disabled={!!busy} onClick={() => void preview(manifestUrl.trim() || undefined)}>
              {busy ? 'Checking…' : manifestUrl.trim() ? 'Preview' : <><ClipboardPaste />Paste &amp; preview</>}
            </Button>
          </DialogFooter>
        </> : selected && <>
          <DialogHeader><DialogTitle>{selected.manifest.name} {selected.manifest.version && `v${selected.manifest.version}`}</DialogTitle><DialogDescription>{selected.manifest.description || selected.runtime_note || 'Stremio add-on'}</DialogDescription></DialogHeader>
          <dl className="addon-detail-list">{[['Manifest URL', revealedUrl || selected.url], ['Types', selected.manifest.types.join(', ')], ['Resources', resources(selected).join(', ')]].map(([key, value]) => <div key={key}><dt>{key}</dt><dd>{value || 'None listed'}</dd></div>)}</dl>
          {selected.managed && <Button variant="ghost" disabled={!!busy} onClick={() => void run('reveal', async () => {
            setRevealedUrl(revealedUrl ? '' : (await (await request(`/api/addons/installed/${selected.instance_id}/private-url`)).json()).url)
          })}><Eye />{revealedUrl ? 'Hide private link' : 'Reveal private link'}</Button>}
          {selected.preview_id && <p className="addon-third-party-notice">Only install providers you trust. They can see your IP address and media requests.</p>}
          {selected.manifest.behaviorHints?.configurationRequired && <p>Configure this add-on and paste its personal install link.</p>}
          {alert}
          <DialogFooter><Button variant="outline" disabled={!!busy} onClick={close}>Cancel</Button>{actions(selected, true)}</DialogFooter>
        </>}
      </DialogContent>
    </Dialog>
  </section>
}
