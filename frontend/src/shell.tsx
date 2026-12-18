import { Bell, Building2, CalendarCheck, ChevronRight, CircleGauge, CircleHelp, ClipboardList, Clock3, FileSearch, Files, GitPullRequest, LayoutGrid, Menu, Moon, PanelLeftClose, PanelLeftOpen, Plus, Search, Sun, X } from 'lucide-react'
import { Suspense, useEffect, useRef, useState } from 'react'
import { Link, NavLink, Outlet, useLocation } from 'react-router-dom'
import { useApi } from './api'
import type { DashboardData, DocumentRecord, LocalHealth, Tender } from './api'
import { Modal, Skeleton } from './ui'
import { Onboarding } from './onboarding'

const groups = [
  { title: 'Overview', items: [
    { to: '/', label: 'Dashboard', icon: LayoutGrid }, { to: '/watchlist', label: 'Watchlist', icon: CalendarCheck },
  ] },
  { title: 'Tender management', items: [
    { to: '/analyze', label: 'Analyze Document', icon: FileSearch }, { to: '/tenders', label: 'Registered Tenders', icon: Files },
    { to: '/amendments', label: 'Amendments', icon: GitPullRequest, count: 'pending' },
  ] },
  { title: 'Bid intelligence', items: [
    { to: '/eligibility', label: 'Eligibility', icon: ClipboardList },
    { to: '/assessment', label: 'Assessment', icon: CircleGauge },
    { to: '/document-readiness', label: 'Document Readiness', icon: Files },
  ] },
  { title: 'Workspace', items: [
    { to: '/company', label: 'Company Profile', icon: Building2 },
    { to: '/checklist', label: 'Checklist', icon: ClipboardList, count: 'open_tasks' },
    { to: '/alerts', label: 'Alerts', icon: Bell, count: 'unread' },
  ] },
  { title: 'History', items: [
    { to: '/history', label: 'Amendment History', icon: Clock3 },
    { to: '/documents', label: 'Document History', icon: Files },
    { to: '/help', label: 'Help Center', icon: CircleHelp },
  ] },
] as const

type Theme = 'light' | 'dark' | 'system'
function startingTheme(): Theme {
  const value = localStorage.getItem('tenderlens-theme')
  return value === 'dark' || value === 'light' ? value : 'system'
}

export function Shell() {
  const [theme, setTheme] = useState<Theme>(startingTheme)
  const [dark, setDark] = useState(false)
  const [collapsed, setCollapsed] = useState(() => localStorage.getItem('tenderlens-sidebar') === 'collapsed')
  const [mobile, setMobile] = useState(false)
  const menuTrigger = useRef<HTMLButtonElement>(null)
  const closeMenu = useRef<HTMLButtonElement>(null)
  const mobileWasOpen = useRef(false)
  const [search, setSearch] = useState(false)
  const [query, setQuery] = useState('')
  const location = useLocation()
  const stats = useApi<DashboardData>('/dashboard').data
  const ai = useApi<LocalHealth>('/health').data
  const tenderSearch = useApi<Tender[]>('/tenders', search)
  const documentSearch = useApi<DocumentRecord[]>('/documents', search)
  const nav = groups.flatMap(group => [...group.items])
  const current = nav.find(item => item.to !== '/' && location.pathname.startsWith(item.to)) ?? nav[0]
  const term = query.trim().toLowerCase()
  const matchingTenders = (tenderSearch.data ?? []).filter(row => `${row.tender_id} ${row.title || ''} ${row.issuing_organization || ''}`.toLowerCase().includes(term)).slice(0, 6)
  const matchingDocuments = (documentSearch.data ?? []).filter(row => row.original_filename.toLowerCase().includes(term)).slice(0, 6)

  useEffect(() => {
    document.title = `${current.label} · TenderLens`
  }, [current.label])

  useEffect(() => {
    const preference = matchMedia('(prefers-color-scheme: dark)')
    const apply = () => {
      const next = theme === 'dark' || (theme === 'system' && preference.matches)
      document.documentElement.dataset.theme = next ? 'dark' : 'light'
      setDark(next)
    }
    localStorage.setItem('tenderlens-theme', theme)
    apply()
    preference.addEventListener('change', apply)
    return () => preference.removeEventListener('change', apply)
  }, [theme])
  useEffect(() => {
    const shortcut = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault()
        setSearch(open => !open)
      }
    }
    window.addEventListener('keydown', shortcut)
    return () => window.removeEventListener('keydown', shortcut)
  }, [])
  useEffect(() => {
    if (!mobile) {
      if (mobileWasOpen.current) menuTrigger.current?.focus()
      mobileWasOpen.current = false
      return
    }
    mobileWasOpen.current = true
    closeMenu.current?.focus()
    const dismiss = (event: KeyboardEvent) => { if (event.key === 'Escape') setMobile(false) }
    window.addEventListener('keydown', dismiss)
    return () => window.removeEventListener('keydown', dismiss)
  }, [mobile])

  return <div className={`shell ${collapsed ? 'collapsed' : ''} ${mobile ? 'mobile-open' : ''}`}>
    <a className="skip-link" href="#workspace">Skip to content</a>
    {mobile && <button className="mobile-scrim" aria-label="Close navigation" onClick={() => setMobile(false)} />}
    <aside id="workspace-sidebar" className="sidebar" aria-label="Workspace">
      <div className="brand-row">
        <Link to="/" className="brand" onClick={() => setMobile(false)} aria-label="TenderLens dashboard">
          <img className="brand-mark" src="/tenderlens.svg" alt="" width="36" height="36" />
          <span className="brand-copy">TenderLens</span>
        </Link>
        <button className="icon-button desktop-collapse" aria-label={collapsed ? 'Expand sidebar' : 'Collapse sidebar'} onClick={() => {
          localStorage.setItem('tenderlens-sidebar', collapsed ? 'expanded' : 'collapsed')
          setCollapsed(!collapsed)
        }}>{collapsed ? <PanelLeftOpen size={17} /> : <PanelLeftClose size={17} />}</button>
        <button ref={closeMenu} className="icon-button mobile-close" aria-label="Close sidebar" onClick={() => setMobile(false)}><X size={18} /></button>
      </div>
      <nav aria-label="Main navigation">{groups.map(group => <div className="nav-group" key={group.title}>
        <h2>{group.title}</h2>
        {group.items.map(item => <NavLink end={item.to === '/'} key={item.to} to={item.to} title={item.label} aria-label={item.label} onClick={() => setMobile(false)}>
          <item.icon size={18} strokeWidth={1.75} /><span className="nav-text">{item.label}</span>
          {'count' in item && !!stats?.[item.count] && <span className="nav-count">{stats[item.count]}</span>}
        </NavLink>)}
      </div>)}</nav>
      <div className="sidebar-footer">
        <div className="ai-status" title={ai?.model_ready ? 'Local Ollama model is ready' : 'Local model unavailable'}>
          <CircleGauge size={17} /><span><strong>{ai?.demo ? 'Demo AI' : 'Local AI'}</strong><small>{!ai ? 'Checking model…' : ai.model_ready ? ai.model : ai.demo ? 'Saved sample results' : ai.available ? 'Model not installed' : 'Ollama offline'}</small></span>
          <i className={ai?.model_ready ? 'online' : ''} />
        </div>
        <label className="theme-control"><Sun size={15} /><span>Theme</span>
          <select aria-label="Theme preference" value={theme} onChange={event => setTheme(event.target.value as Theme)}>
            <option value="system">System</option><option value="light">Light</option><option value="dark">Dark</option>
          </select>
        </label>
      </div>
    </aside>
    <div className="workspace" inert={mobile || undefined}>
      <header className="topbar">
        <button ref={menuTrigger} className="icon-button mobile-menu" aria-label="Open navigation" aria-expanded={mobile} aria-controls="workspace-sidebar" onClick={() => setMobile(true)}><Menu size={20} /></button>
        <nav aria-label="Breadcrumb" className="breadcrumbs"><Link to="/">Workspace</Link><ChevronRight size={14} /><span>{current.label}</span></nav>
        <div className="top-actions">
          <button className="global-search" onClick={() => setSearch(true)} aria-label="Search tenders and documents"><Search size={16} /><span>Search workspace</span><kbd>Ctrl K</kbd></button>
          <button className="icon-button" aria-label={dark ? 'Switch to light theme' : 'Switch to dark theme'} onClick={() => setTheme(dark ? 'light' : 'dark')}>{dark ? <Sun size={18} /> : <Moon size={18} />}</button>
          <Link to="/alerts" className="icon-button bell" aria-label={`Alerts, ${stats?.unread || 0} unread`}><Bell size={18} />{!!stats?.unread && <i />}</Link>
          {!ai?.demo && current.to !== '/' && current.to !== '/analyze' && <Link to="/analyze" className="button primary upload-link" aria-label="Upload PDF"><Plus size={17} /><span>Upload PDF</span></Link>}
        </div>
      </header>
      <main id="workspace" tabIndex={-1}>
        {ai?.demo && <div className="demo-banner"><strong>Fictional workspace</strong> <span>Read-only demo. Use localhost to upload, edit or approve.</span></div>}
        <Onboarding demo={!!ai?.demo} />
        <Suspense fallback={<Skeleton />}><Outlet /></Suspense>
      </main>
    </div>
    <Modal open={search} onOpenChange={setSearch} title="Search workspace" description="Find a registered tender or saved PDF.">
      <input className="search-modal-input" aria-label="Search term" placeholder="Tender title, ID, organization or filename" value={query} onChange={event => setQuery(event.target.value)} />
      <div className="search-results">
        {matchingTenders.map(row => <Link key={row.id} to={`/tenders/${row.id}`} onClick={() => setSearch(false)}><CalendarCheck size={16} /><span>{row.title || row.tender_id}<small>{row.tender_id}</small></span></Link>)}
        {matchingDocuments.map(row => <Link key={row.id} to={`/analyze/${row.id}`} onClick={() => setSearch(false)}><FileSearch size={16} /><span>{row.original_filename}<small>Saved PDF</small></span></Link>)}
        {(tenderSearch.isPending || documentSearch.isPending) ? <Skeleton /> :
          tenderSearch.error || documentSearch.error ? <p role="alert" className="muted">Some search results are unavailable. Try reopening search.</p> :
          !matchingTenders.length && !matchingDocuments.length && <p className="muted">No matching tenders or documents.</p>}
      </div>
    </Modal>
  </div>
}
