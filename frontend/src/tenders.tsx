import { useState } from 'react'
import { ArrowDown, ArrowDownUp, ArrowUp, CalendarClock, ChevronLeft, ChevronRight, ClipboardCheck, FileText, GitPullRequest, ListFilter, Plus, Search, ShieldAlert } from 'lucide-react'
import { flexRender, getCoreRowModel, getPaginationRowModel, getSortedRowModel, useReactTable } from '@tanstack/react-table'
import type { ColumnDef, SortingState, VisibilityState } from '@tanstack/react-table'
import { Link, useSearchParams } from 'react-router-dom'
import { format } from 'date-fns'
import { useApi } from './api'
import type { DashboardData, LocalHealth, Tender } from './api'
import { RegisterDialog } from './registration'
import { Badge, Empty, human, label, PageHeading, Problem, Section, Skeleton, TextLink } from './ui'
import type { AssessmentSummary } from './assessment'

export function Deadline({row}: {row: Tender}) {
  return <><div>{human(row.submission_deadline)}</div><small className={row.expired ? 'deadline-expired' : 'muted'}>{row.remaining}</small></>
}

function AssessmentOverviewRow({row}: {row: Tender}) {
  const history = useApi<AssessmentSummary[]>(`/assessments/tenders/${row.id}/runs`)
  const latest = history.data?.[0]
  return <Link className="list-row" to={`/tenders/${row.id}?tab=assessment`}>
    <ClipboardCheck className="muted" size={16} />
    <div><strong>{row.title || row.tender_id}</strong><small className="mono">{row.tender_id}</small></div>
    <Badge tone={latest ? 'blue' : 'neutral'}>{latest ? label(latest.overall) :
      history.isPending ? 'Loading' : history.error ? 'Unavailable' : 'No assessment'}</Badge>
    <ChevronRight size={15} className="muted" />
  </Link>
}

const columns: ColumnDef<Tender>[] = [
  { id: 'tender', accessorFn: row => row.title || row.tender_id, header: 'Tender',
    cell: ({row: {original: row}}) => <Link className="tender-name" to={`/tenders/${row.id}`}><strong>{row.title || 'Untitled tender'}</strong><small className="mono muted">{row.tender_id}</small></Link> },
  { accessorKey: 'issuing_organization', header: 'Organization', cell: ({getValue}) => String(getValue() ?? '—') },
  { id: 'deadline', accessorFn: row => row.deadline_sort ?? undefined, sortUndefined: 'last', header: 'Submission deadline', cell: ({row}) => <Deadline row={row.original} /> },
  { accessorKey: 'pending_count', header: 'Pending', cell: ({getValue}) => <Badge tone={getValue() ? 'amber' : 'neutral'}>{Number(getValue())}</Badge> },
  { accessorKey: 'applied_count', header: 'Applied' },
  { accessorKey: 'open_task_count', header: 'Open tasks' },
  { accessorKey: 'unread_count', header: 'Unread alerts' },
  { id: 'document_readiness', header: 'Document readiness', cell: ({row: {original: row}}) => row.document_readiness ?
    <div><TextLink to={`/tenders/${row.id}?tab=readiness`}>{row.document_readiness.percentage == null ? 'Review readiness' : `${row.document_readiness.percentage}% ready`}</TextLink>
      <small className="muted">{row.document_readiness.provisional ? 'Provisional · ' : ''}{row.document_readiness.missing_mandatory} missing · {row.document_readiness.expired} expired · {row.document_readiness.pending_tasks} tasks</small></div> : '—' },
  { id: 'actions', header: 'Actions', cell: ({row}) => <TextLink to={`/tenders/${row.original.id}`}>Open</TextLink> },
]

function TenderTable({rows, simple = false}: {rows: Tender[]; simple?: boolean}) {
  const [sorting, setSorting] = useState<SortingState>([])
  const [columnVisibility, setColumnVisibility] = useState<VisibilityState>(simple ? {applied_count: false, unread_count: false} : {})
  const table = useReactTable({
    columns, data: rows, state: {sorting, columnVisibility}, onSortingChange: setSorting, onColumnVisibilityChange: setColumnVisibility,
    getCoreRowModel: getCoreRowModel(), getSortedRowModel: getSortedRowModel(), getPaginationRowModel: getPaginationRowModel(),
    initialState: {pagination: {pageIndex: 0, pageSize: simple ? 6 : 12}},
  })
  if (!rows.length) return <Empty title="No tenders to show" description="Register a tender or clear the current filters." />
  return <>
    {!simple && <div className="toolbar columns-toolbar"><details><summary><ListFilter size={14} /> Columns</summary>
      <div className="column-menu">{table.getAllLeafColumns().filter(column => !['tender', 'actions'].includes(column.id)).map(column =>
        <label key={column.id}><input type="checkbox" checked={column.getIsVisible()} onChange={column.getToggleVisibilityHandler()} />{String(column.columnDef.header)}</label>)}</div>
    </details></div>}
    <div className="table-scroll" tabIndex={0} role="region" aria-label="Tender table"><table className="tender-table">
      <thead>{table.getHeaderGroups().map(group => <tr key={group.id}>{group.headers.map(header => <th key={header.id} scope="col"
        aria-sort={header.column.getIsSorted() === 'asc' ? 'ascending' : header.column.getIsSorted() === 'desc' ? 'descending' : undefined}>
        {header.column.getCanSort() ? <button onClick={header.column.getToggleSortingHandler()}>{flexRender(header.column.columnDef.header, header.getContext())}
          {header.column.getIsSorted() === 'asc' ? <ArrowUp size={12} /> : header.column.getIsSorted() === 'desc' ? <ArrowDown size={12} /> : <ArrowDownUp size={12} />}
        </button> : flexRender(header.column.columnDef.header, header.getContext())}
      </th>)}</tr>)}</thead>
      <tbody>{table.getRowModel().rows.map(row => <tr key={row.id}>{row.getVisibleCells().map(cell =>
        <td key={cell.id} data-label={String(cell.column.columnDef.header)}>{flexRender(cell.column.columnDef.cell, cell.getContext())}</td>)}</tr>)}</tbody>
    </table></div>
    {table.getPageCount() > 1 && <div className="pagination">
      <button className="icon-button" aria-label="Previous page" disabled={!table.getCanPreviousPage()} onClick={() => table.previousPage()}><ChevronLeft size={16} /></button>
      Page {table.getState().pagination.pageIndex + 1} of {table.getPageCount()}
      <button className="icon-button" aria-label="Next page" disabled={!table.getCanNextPage()} onClick={() => table.nextPage()}><ChevronRight size={16} /></button>
    </div>}
  </>
}

export function Dashboard() {
  const data = useApi<DashboardData>('/dashboard')
  const stats = data.data
  const metrics = stats && [
    { name: 'Active tenders', value: stats.active, description: 'Registered and not known to be expired', path: '/watchlist?active=1', icon: FileText },
    { name: 'Amendments awaiting review', value: stats.pending, description: 'Pending human decision', path: '/amendments', icon: GitPullRequest },
    { name: 'Upcoming deadlines', value: stats.upcoming_count, description: 'Next 30 days · known time zones', path: '/watchlist?upcoming=1', icon: CalendarClock },
    { name: 'Open checklist tasks', value: stats.open_tasks, description: 'Pending or in progress', path: '/checklist?filter=open', icon: ClipboardCheck },
  ]
  const priorities = stats && [
    { name: 'Shortened deadlines', detail: 'Unread high-severity deadline alerts', count: stats.shortened, path: '/alerts?severity=high&unread=1', icon: ShieldAlert, tone: 'red' },
    { name: 'Ready for approval', detail: 'Verified changes matching the registered value', count: stats.ready, path: '/amendments?filter=ready_to_apply', icon: GitPullRequest, tone: 'green' },
    { name: 'Conflicting amendments', detail: 'Extracted previous values differ from the tender', count: stats.conflicts, path: '/amendments?filter=conflict', icon: ShieldAlert, tone: 'amber' },
    { name: 'Overdue checklist tasks', detail: 'Open tasks with a past due date', count: stats.overdue, path: '/checklist?filter=overdue', icon: ClipboardCheck, tone: 'amber' },
  ]
  return <><PageHeading title="Dashboard" subtitle={format(new Date(), 'EEEE, dd MMMM yyyy')}
    action={<Link className="button primary" to="/analyze"><Plus size={16} />Analyze Document</Link>} />
    {data.isPending ? <Skeleton /> : data.error ? <Problem error={data.error} /> : stats && <div className="stack">
      <div className="summary-grid">{metrics?.map(item => <Link to={item.path} key={item.name} className="panel metric">
        <div className="metric-top">{item.name}<span className="metric-icon"><item.icon size={16} /></span></div>
        <strong>{item.value}</strong><small>{item.description}</small>
      </Link>)}</div>
      <div className="dashboard-grid">
        <Section title="Priority actions" action={<TextLink to="/amendments">Review center</TextLink>}>
          {priorities?.map(item => <Link className="list-row" to={item.path} key={item.name}>
            <span className={`badge badge-${item.tone}`}><item.icon size={15} /></span>
            <div><strong>{item.name}</strong><small>{item.detail}</small></div><Badge tone={item.count ? item.tone : 'neutral'}>{item.count}</Badge><ChevronRight size={15} className="muted" />
          </Link>)}
        </Section>
        <Section title="Upcoming deadlines" action={<TextLink to="/watchlist?upcoming=1">Watchlist</TextLink>}>
          {stats.upcoming.length ? stats.upcoming.map(row => <Link to={`/tenders/${row.id}`} key={row.id} className="list-row">
            <CalendarClock size={16} className="muted" /><div><strong>{row.title || row.tender_id}</strong><small>{row.tender_id} · {human(row.submission_deadline)}</small></div><Badge tone="amber">{row.remaining.split(',')[0]}</Badge>
          </Link>) : <Empty title="No upcoming timed deadlines" description="Deadlines with explicit time zones appear here for the next 30 days." />}
        </Section>
      </div>
      <div className="dashboard-grid">
        <Section title="Eligibility assessment" action={<TextLink to="/assessment">View assessments</TextLink>}>
          {stats.tenders.length ? stats.tenders.slice(0, 4).map(row => <AssessmentOverviewRow key={row.id} row={row} />) :
            <Empty title="No registered tenders" description="Register a tender to assess its eligibility." />}
        </Section>
        <Section title="Document readiness" action={<TextLink to="/document-readiness">View readiness</TextLink>}>
          {stats.tenders.some(row => row.document_readiness) ? stats.tenders.filter(row => row.document_readiness).slice(0, 4).map(row => {
            const readiness = row.document_readiness
            if (!readiness) return null
            return <Link key={row.id} className="list-row" to={`/tenders/${row.id}?tab=readiness`}>
              <FileText className="muted" size={16} /><div><strong>{row.title || row.tender_id}</strong><small>{readiness.missing_mandatory} missing · {readiness.expired} expired</small></div>
              <Badge tone={readiness.provisional ? 'amber' : 'blue'}>{readiness.percentage == null ? 'Review' : `${readiness.percentage}% ready`}</Badge>
            </Link>
          }) : <Empty title="No readiness checks recorded" description="Check the tender’s submission requirements to identify missing proof." />}
        </Section>
      </div>
      <Section title="Recent tenders" action={<TextLink to="/watchlist">View all tenders</TextLink>}>
        {stats.tenders.length ? <TenderTable simple rows={stats.tenders} /> : <Empty title="Register your first tender"
          description="Start with the current bid details or extract them from a PDF."
          actions={<><Link className="button primary" to="/tenders?register=1">Register tender</Link><Link className="button" to="/analyze">Analyze a document</Link></>} />}
      </Section>
      <Section title="Recent activity">{stats.recent.length ? stats.recent.map(item => <Link key={item.path + item.at + item.label + item.detail} className="list-row" to={item.path}>
        <span className="activity-dot" /><div><strong>{item.label}</strong><small>{item.detail}</small></div><small>{human(item.at, true)}</small>
      </Link>) : <Empty title="No recorded activity yet" description="Completed local actions will appear here." />}</Section>
    </div>}
  </>
}

export function Watchlist({registered = false}: {registered?: boolean}) {
  const rows = useApi<Tender[]>('/tenders')
  const demo = useApi<LocalHealth>('/health').data?.demo
  const [params, setParams] = useSearchParams()
  const [query, setQuery] = useState('')
  const [register, setRegister] = useState(params.has('register'))
  const active = params.has('active'), upcoming = params.has('upcoming'), pending = params.has('pending'), tasks = params.has('tasks')
  const filtered = (rows.data || []).filter(row => `${row.tender_id} ${row.title || ''}`.toLowerCase().includes(query.trim().toLowerCase())
    && (!active || !row.expired) && (!upcoming || row.upcoming) && (!pending || row.pending_count > 0) && (!tasks || row.open_task_count > 0))
  function toggle(key: string) {
    const next = new URLSearchParams(params)
    if (next.has(key)) next.delete(key)
    else next.set(key, '1')
    setParams(next)
  }
  return <><PageHeading title={registered ? 'Registered Tenders' : 'Watchlist'}
    subtitle={registered ? 'Review and maintain the local tender register.' : 'Monitor submission deadlines, amendments and outstanding work.'}
    action={!demo && <button className="button primary" onClick={() => setRegister(true)}><Plus size={16} />Register tender</button>} />
    <section className="panel">
      <div className="toolbar">
        <label className="search-field"><Search size={15} /><input aria-label="Search tenders" placeholder="Tender ID or title" value={query} onChange={event => setQuery(event.target.value)} /></label>
        {Object.entries({active: 'Active', upcoming: 'Upcoming', pending: 'Pending amendments', tasks: 'Open tasks'}).map(([key, text]) =>
          <label className="check-filter" key={key}><input type="checkbox" checked={params.has(key)} onChange={() => toggle(key)} />{text}</label>)}
        {(query || active || upcoming || pending || tasks) && <button className="button" onClick={() => {setQuery(''); setParams({})}}>Reset filters</button>}
      </div>
      {rows.isPending ? <Skeleton /> : rows.error ? <Problem error={rows.error} /> : <TenderTable rows={filtered} />}
    </section>
    {register && !demo && <RegisterDialog open={register} onOpenChange={setRegister} />}
  </>
}

