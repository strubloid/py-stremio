import { useEffect, useState } from 'react'
import { Check, Copy, Puzzle, Search, ShieldCheck, Trash2 } from 'lucide-react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'

type Manifest = {
  id: string
  version?: string
  name: string
  description?: string | null
  logo?: string | null
  background?: string | null
  types: string[]
  resources: (string | { name: string; types?: string[] })[]
  behaviorHints?: { configurable: boolean; configurationRequired: boolean }
}
type Addon = { instance_id: string; url: string; source: string; managed?: boolean; manifest: Manifest; preview_id?: string; already_installed?: boolean }

export function AddonsPage({ token }: { token: string }) {
  const [addons, setAddons] = useState<Addon[]>([])
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [query, setQuery] = useState('')
  const [typeFilter, setTypeFilter] = useState('all')
  const [sourceFilter, setSourceFilter] = useState('installed')
  const [selected, setSelected] = useState<Addon | null>(null)
  const [dialogMode, setDialogMode] = useState<'details' | 'add'>('details')
  const [manifestUrl, setManifestUrl] = useState('')
  const [busy, setBusy] = useState(false)
  const [validating, setValidating] = useState(false)
  const [dialogError, setDialogError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  useEffect(() => {
    const controller = new AbortController()
    const headers = token ? { Authorization: `Bearer ${token}` } : undefined
    void fetch('/api/addons/installed', { headers, signal: controller.signal })
      .then(async (response) => {
        if (!response.ok) throw new Error('Could not load installed add-ons.')
        const result = await response.json() as { addons: Addon[] }
        if (!controller.signal.aborted) setAddons(result.addons)
      })
      .catch((error: unknown) => {
        if (!controller.signal.aborted) setLoadError(error instanceof Error ? error.message : 'Could not load installed add-ons.')
      })
      .finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [token])

  const visible = addons.filter((addon) => {
    const searchable = [addon.manifest.name, addon.manifest.description ?? '', addon.manifest.id, ...addon.manifest.types].join(' ').toLocaleLowerCase()
    return (!query || searchable.includes(query.toLocaleLowerCase()))
      && (typeFilter === 'all' || (typeFilter === 'other' ? !addon.manifest.types.some((type) => type === 'movie' || type === 'series') : addon.manifest.types.includes(typeFilter)))
      && sourceFilter === 'installed'
  })
  const headers = (json = false) => {
    const result = new Headers()
    if (token) result.set('Authorization', `Bearer ${token}`)
    if (json) result.set('Content-Type', 'application/json')
    return result
  }
  const validateAddons = async () => {
    setValidating(true)
    setLoadError(null)
    try {
      const response = await fetch('/api/jobs/validate-addons', { method: 'POST', headers: headers() })
      const result = await response.json() as { detail?: string }
      if (!response.ok) throw new Error(result.detail ?? 'Could not start add-on validation.')
      let running = true
      while (running) {
        await new Promise((resolve) => window.setTimeout(resolve, 1000))
        const jobsResponse = await fetch('/api/jobs', { headers: headers() })
        if (!jobsResponse.ok) throw new Error('Could not check add-on validation progress.')
        const jobs = await jobsResponse.json() as {
          active: { job: string }[]
          history: { job: string; status: string; detail?: string | null }[]
        }
        running = jobs.active.some((job) => job.job === 'validate-addons')
        if (!running) {
          const latest = jobs.history.find((job) => job.job === 'validate-addons')
          if (latest?.status === 'failed' || latest?.status === 'interrupted') {
            throw new Error(latest.detail || 'Add-on validation did not finish successfully.')
          }
        }
      }
      const addonsResponse = await fetch('/api/addons/installed', { headers: headers() })
      if (!addonsResponse.ok) throw new Error('Validation finished, but the add-on list could not be refreshed.')
      setAddons((await addonsResponse.json() as { addons: Addon[] }).addons)
      setNotice('Validation finished. Unavailable add-ons were removed from the active list.')
    } catch (error) {
      setLoadError(error instanceof Error ? error.message : 'Could not validate add-ons.')
    } finally {
      setValidating(false)
    }
  }
  const openAdd = () => {
    setDialogMode('add')
    setSelected(null)
    setManifestUrl('')
    setDialogError(null)
  }
  const openDetails = (addon: Addon) => {
    setDialogMode('details')
    setSelected(addon)
    setDialogError(null)
  }
  const preview = async () => {
    setBusy(true)
    setDialogError(null)
    try {
      const response = await fetch('/api/addons/preview', { method: 'POST', headers: headers(true), body: JSON.stringify({ url: manifestUrl }) })
      const result = await response.json() as { detail?: string; preview_id: string; url: string; manifest: Manifest; already_installed: boolean }
      if (!response.ok) throw new Error(result.detail ?? 'Could not preview this manifest.')
      setSelected({ instance_id: '', url: result.url, source: 'manual', manifest: result.manifest, preview_id: result.preview_id, already_installed: result.already_installed })
      setDialogMode('details')
    } catch (error) {
      setDialogError(error instanceof Error ? error.message : 'Could not preview this manifest.')
    } finally {
      setBusy(false)
    }
  }
  const install = async () => {
    if (!selected?.preview_id) return
    setBusy(true)
    setDialogError(null)
    try {
      const response = await fetch('/api/addons/install', { method: 'POST', headers: headers(true), body: JSON.stringify({ preview_id: selected.preview_id }) })
      const result = await response.json() as { detail?: string; instance_id: string; manifest: Manifest; url: string; already_installed: boolean }
      if (!response.ok) throw new Error(result.detail ?? 'Could not install this add-on.')
      if (!result.already_installed) setAddons((current) => [...current, { instance_id: result.instance_id, manifest: result.manifest, source: 'manual', url: result.url }])
      setNotice(result.already_installed ? 'This add-on is already installed.' : `${result.manifest.name} installed.`)
      setSelected(null)
    } catch (error) {
      setDialogError(error instanceof Error ? error.message : 'Could not install this add-on.')
    } finally {
      setBusy(false)
    }
  }
  const uninstall = async (addon: Addon) => {
    if (!window.confirm(`Uninstall ${addon.manifest.name}?`)) return
    setBusy(true)
    setDialogError(null)
    try {
      const endpoint = addon.managed
        ? `/api/addons/installed/${encodeURIComponent(addon.instance_id)}`
        : `/api/addons/active/${encodeURIComponent(addon.instance_id)}`
      const response = await fetch(endpoint, { method: 'DELETE', headers: headers() })
      const result = await response.json() as { detail?: string }
      if (!response.ok) throw new Error(result.detail ?? 'Could not uninstall this add-on.')
      setAddons((current) => current.filter((item) => item.instance_id !== addon.instance_id))
      setSelected(null)
      setNotice(`${addon.manifest.name} uninstalled.`)
    } catch (error) {
      setDialogError(error instanceof Error ? error.message : 'Could not uninstall this add-on.')
    } finally {
      setBusy(false)
    }
  }
  return <section className="addons-page">
    <div className="addons-toolbar">
      <div className="addons-filters">
        <Select value={sourceFilter} onValueChange={(value) => setSourceFilter(value ?? 'installed')}>
          <SelectTrigger aria-label="Filter add-on source"><SelectValue /></SelectTrigger>
          <SelectContent><SelectItem value="installed">Installed</SelectItem></SelectContent>
        </Select>
        <Select value={typeFilter} onValueChange={(value) => setTypeFilter(value ?? 'all')}>
          <SelectTrigger aria-label="Filter supported media type"><SelectValue /></SelectTrigger>
          <SelectContent><SelectItem value="all">All types</SelectItem><SelectItem value="movie">Movies</SelectItem><SelectItem value="series">Series</SelectItem><SelectItem value="other">Other</SelectItem></SelectContent>
        </Select>
      </div>
      <div className="addons-toolbar-actions">
        <Button className="addons-add-button" disabled={validating} onClick={openAdd}><span aria-hidden="true">＋</span> Add addon</Button>
        <Button className="addons-validate-button" disabled={validating || busy} onClick={() => void validateAddons()}><ShieldCheck size={16} />{validating ? 'Validating…' : 'Validate'}</Button>
        <label className="addons-search"><Search size={17} aria-hidden="true" /><Input aria-label="Search add-ons" placeholder="Search addons" value={query} onChange={(event) => setQuery(event.target.value)} /></label>
      </div>
    </div>
    {notice && <p className="addons-notice" role="status">{notice}<Button variant="ghost" size="sm" onClick={() => setNotice(null)}>Dismiss</Button></p>}
    {loadError && <p className="addons-error" role="alert">{loadError}</p>}
    {loading ? <div className="addons-empty" aria-label="Loading add-ons">Loading installed add-ons…</div>
      : addons.length === 0 ? <div className="addons-empty"><Puzzle size={32} /><h2>No installed add-ons</h2><p>Add a trusted HTTPS manifest to connect its supported resources.</p><Button className="addons-add-button" disabled={validating} onClick={openAdd}>Add addon</Button></div>
        : visible.length === 0 ? <div className="addons-empty"><h2>No add-ons match your filters</h2><Button variant="outline" onClick={() => { setQuery(''); setTypeFilter('all'); setSourceFilter('installed') }}>Clear filters</Button></div>
          : <div className="addons-list">{visible.map((addon) => <article className="addon-card" key={addon.instance_id}>
            <button className="addon-identity" onClick={() => openDetails(addon)} aria-label={`View ${addon.manifest.name} details`}>
              {addon.manifest.logo?.startsWith('https://') ? <span className="addon-logo-wrap"><img className="addon-logo" src={addon.manifest.logo} alt="" loading="lazy" onError={(event) => { event.currentTarget.parentElement?.setAttribute('data-image-error', 'true') }} /><span className="addon-logo addon-logo-fallback"><Puzzle size={34} /></span></span> : <span className="addon-logo addon-logo-fallback"><Puzzle size={34} /></span>}
              <span className="addon-info"><span className="addon-name-line"><strong>{addon.manifest.name}</strong>{addon.manifest.version && <small>v{addon.manifest.version}</small>}</span><span className="addon-types">{addon.manifest.types.join(' · ')}</span><span className="addon-description">{addon.manifest.description || 'No description provided.'}</span><span className="addon-capabilities">{addon.manifest.resources.map((resource) => typeof resource === 'string' ? resource : resource.name).join(' · ')}</span></span>
            </button>
            <div className="addon-card-actions"><Button variant="outline" disabled={busy} onClick={() => void uninstall(addon)}><Trash2 size={15} /> Uninstall</Button><Button variant="ghost" disabled aria-label="No verified public share link"><Copy size={15} /> Share unavailable</Button></div>
          </article>)}</div>}

    <Dialog open={dialogMode === 'add' || selected !== null} onOpenChange={(open) => { if (!open) { setSelected(null); setDialogError(null) } }}>
      <DialogContent className="addon-dialog">
        {selected?.manifest.background?.startsWith('https://') && <div className="addon-dialog-art"><img src={selected.manifest.background} alt="" aria-hidden="true" onError={(event) => { event.currentTarget.hidden = true }} /></div>}
        {dialogMode === 'add' && !selected ? <>
          <DialogHeader><DialogTitle>Add an add-on</DialogTitle><DialogDescription>Enter a direct Stremio manifest URL. The add-on is previewed before anything is installed.</DialogDescription></DialogHeader>
          <label className="addon-url-label" htmlFor="addon-manifest-url">Manifest URL</label>
          <Input id="addon-manifest-url" type="url" autoComplete="url" placeholder="https://example.com/manifest.json" value={manifestUrl} onChange={(event) => setManifestUrl(event.target.value)} onPaste={(event) => { const pasted = event.clipboardData.getData('text').trim(); if (pasted) setManifestUrl(pasted) }} />
          {dialogError && <p className="addons-error" role="alert">{dialogError}</p>}
          <DialogFooter><Button variant="outline" onClick={() => setDialogMode('details')}>Cancel</Button><Button className="addons-add-button" disabled={!manifestUrl.trim() || busy} onClick={() => void preview()}>{busy ? 'Checking…' : 'Continue'}</Button></DialogFooter>
        </> : selected && <>
          <DialogHeader><DialogTitle>Add-on details</DialogTitle><DialogDescription>Review this manifest before using the provider.</DialogDescription></DialogHeader>
          <div className="addon-dialog-identity"><span className="addon-dialog-logo">{selected.manifest.logo?.startsWith('https://') ? <><img src={selected.manifest.logo} alt="" onError={(event) => { event.currentTarget.parentElement?.setAttribute('data-image-error', 'true') }} /><Puzzle className="addon-dialog-logo-fallback" size={28} /></> : <Puzzle size={28} />}</span>
            <div><h2>{selected.manifest.name}</h2>{selected.manifest.version && <span>Version {selected.manifest.version}</span>}</div></div>
          <p className="addon-dialog-description">{selected.manifest.description || 'No description provided.'}</p>
          <dl className="addon-detail-list"><div><dt>Manifest URL</dt><dd>{selected.url}</dd></div><div><dt>Types</dt><dd>{selected.manifest.types.join(', ')}</dd></div><div><dt>Resources</dt><dd>{selected.manifest.resources.map((resource) => typeof resource === 'string' ? resource : resource.name).join(', ')}</dd></div></dl>
          {selected.preview_id && <p className="addon-third-party-notice">Third-party add-ons are operated independently. Only install providers you trust and use them in accordance with applicable law. Provider requests may disclose your IP address and requested media identifiers.</p>}
          {selected.manifest.behaviorHints?.configurationRequired && <p className="addons-error">This add-on requires configuration. Configuration pages are not supported by this dashboard yet.</p>}
          {dialogError && <p className="addons-error" role="alert">{dialogError}</p>}
          <DialogFooter><Button variant="outline" onClick={() => setSelected(null)}>Cancel</Button>{selected.preview_id && !selected.already_installed && <Button className="addons-add-button" disabled={busy || selected.manifest.behaviorHints?.configurationRequired === true} onClick={() => void install()}>{busy ? 'Installing…' : <><Check size={15} /> Install</>}</Button>}{selected.preview_id && selected.already_installed && <Badge variant="secondary">Already installed</Badge>}{!selected.preview_id && <><Button variant="ghost" disabled title="No verified public link is available"><Copy size={15} /> Share unavailable</Button><Button variant="destructive" disabled={busy} onClick={() => void uninstall(selected)}><Trash2 size={15} /> Uninstall</Button></>}</DialogFooter>
        </>}
      </DialogContent>
    </Dialog>
  </section>
}
