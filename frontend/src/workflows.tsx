import { useState } from 'react'
import { ArrowRight, Bell, Check, CircleAlert, FileText } from 'lucide-react'
import { Link, useParams, useSearchParams } from 'react-router-dom'
import { format, formatDistanceToNow, isValid, parseISO } from 'date-fns'
import { useApi, useWrite } from './api'
import { AmendmentReassessment, ImpactPanel } from './amendment-impact'
import type { Impact } from './amendment-impact'
import type { Alert, Amendment, Decision, LocalHealth, Task, Tender } from './api'
import { Badge, Citation, Empty, FilterTabs, human, label, Modal, PageHeading, Problem, Section, Skeleton, statusTone, useFilter, useToast } from './ui'

const amendmentFilters = {
  all: 'All pending', ready_to_apply: 'Ready to apply', review: 'Requires review',
  conflict: 'Conflicts', unsupported_field: 'Unsupported', unmatched_tender: 'Unmatched',
}

function AcceptDecision({row, decision, close, preview}: {row: Amendment; decision: 'apply' | 'reject'; close: () => void; preview?: Impact}) {
  const [reason, setReason] = useState('')
  const write = useWrite<{changed: boolean}, {action: string; reason: string | null; preview_token?: string | null}>(`/amendments/${row.id}/decision`)
  const toast = useToast()
  const apply = decision === 'apply'
  return <Modal open onOpenChange={open => {if (!open) close()}} title={apply ? 'Apply amendment' : 'Reject amendment'}
    description={apply ? row.canonical_field === 'submission_deadline' ? `Update the registered submission deadline for ${row.registered_tender_id} to ${human(row.revised_value)}?` :
      'Approve the proposed effective requirement change and queue deterministic reassessment.' :
      'The rejection will be recorded in the audit history.'}>
    <form className="form" onSubmit={event => {
      event.preventDefault()
      write.mutate({action: decision, reason: reason.trim() || null, preview_token: apply ? preview?.preview_token : null}, {onSuccess: result => {
        toast(result.changed ? (apply ? row.canonical_field === 'submission_deadline' ? 'Deadline applied. Alert and checklist created.' : 'Requirement amendment approved.' : 'Amendment rejected.') : 'The decision was already recorded.')
        close()
      }})
    }}>
      {!apply && <label>Reason (optional)<textarea rows={3} maxLength={4000} value={reason} onChange={event => setReason(event.target.value)} /></label>}
      {write.error && <Problem error={write.error} />}
      <div className="actions"><button type="submit" className={`button ${apply ? 'primary' : 'danger'}`} disabled={write.isPending}>{apply ? 'Confirm application' : 'Confirm rejection'}</button>
        <button type="button" className="button" onClick={close}>Cancel</button></div>
    </form>
  </Modal>
}

function impact(seconds: number | null) {
  if (!seconds) return null
  const minutes = Math.round(Math.abs(seconds) / 60)
  const days = Math.floor(minutes / 1440)
  const hours = Math.floor((minutes % 1440) / 60)
  const rest = minutes % 60
  const duration = [days && `${days} day${days === 1 ? '' : 's'}`, hours && `${hours} hr`, rest && `${rest} min`].filter(Boolean).join(' ')
  return `${seconds > 0 ? 'Extended' : 'Shortened'} by ${duration || 'less than one minute'}`
}

function AmendmentCard({row}: {row: Amendment}) {
  const demo = useApi<LocalHealth>('/health').data?.demo
  const [decision, setDecision] = useState<'apply' | 'reject' | null>(null)
  const [expanded, setExpanded] = useState(false)
  const preview = useApi<Impact>(`/amendments/${row.id}/impact`, expanded)
  const actionable = preview.data ? preview.data.outcome === 'ready_to_apply' :
    row.canonical_field === 'submission_deadline' && row.outcome === 'ready_to_apply'
  const pending = row.application_status === 'pending' && !row.superseded_by_analysis_id
  const movement = impact(row.shift_seconds)
  return <article className="panel amendment-card">
    <div className="panel-body stack">
      <div className="spread"><div><h2>{label(row.canonical_field || row.field_name)}</h2><p className="mono muted">{row.registered_tender_id || 'Unmatched'}{row.tender_title ? ` · ${row.tender_title}` : ''}</p></div>
        <div className="actions"><Badge tone={statusTone(row.verification_status)}>{label(row.verification_status)}</Badge>
          <Badge tone={statusTone(pending ? preview.data?.outcome || row.outcome : row.application_status)}>{label(pending ? preview.data?.outcome || row.outcome : row.application_status)}</Badge></div>
      </div>
      <div className="comparison"><div><small>Previous value</small><strong>{human(row.previous_value)}</strong></div><ArrowRight size={19} className="muted" />
        <div><small>Proposed value</small><strong>{human(row.revised_value)}</strong></div></div>
      <div className="spread"><span className="muted">Current registered value <strong>{human(row.current_value)}</strong></span>
        {movement && <Badge tone={row.shift_seconds && row.shift_seconds < 0 ? 'red' : 'blue'}>{movement}</Badge>}</div>
      {pending && <div className={`review-note ${actionable ? 'review-ready' : ''}`}><CircleAlert size={16} /><div>{preview.data?.reason || row.reason}
        {row.issues.map((issue, index) => <p key={index}>{issue}</p>)}</div></div>}
      <details className="source-details" open={actionable}><summary>Source evidence and field details</summary>
        <dl className="details"><dt>Original label</dt><dd>{row.field_name || '—'}</dd><dt>Canonical field</dt><dd className="mono">{row.canonical_field || '—'}</dd>
        <dt>Category</dt><dd>{label(row.change_type)}</dd></dl>
        <Citation documentId={row.document_id} page={row.source_page} filename={row.original_filename} />
        {row.evidence_quote && <blockquote>{row.evidence_quote}</blockquote>}
      </details>
      <details className="source-details" onToggle={event => setExpanded(event.currentTarget.open)}>
        <summary>Impact analysis</summary>
        {expanded && (preview.isPending ? <Skeleton /> : preview.error ? <Problem error={preview.error} /> :
          preview.data && <ImpactPanel amendmentId={row.id} data={preview.data} pending={pending && !demo} />)}
        {expanded && row.application_status === 'applied' && <AmendmentReassessment amendmentId={row.id} />}
      </details>
      {pending && <div className="actions"><Link className="button" to={`/analyze/${row.document_id}?page=${row.source_page || 1}`}>View source</Link>
        {demo ? <span className="muted">Approval and rejection are available in the local workspace.</span> : <>
          <button className="button" onClick={() => setDecision('reject')}>Reject</button>
          <button className="button primary" disabled={!actionable} onClick={() => setDecision('apply')}><Check size={15} />Apply amendment</button>
        </>}</div>}
    </div>
    {decision && <AcceptDecision row={row} decision={decision} preview={preview.data} close={() => setDecision(null)} />}
  </article>
}

export function Amendments({tenderId}: {tenderId?: number}) {
  const rows = useApi<Amendment[]>(`/amendments${tenderId ? `?tender_id=${tenderId}` : ''}`)
  const [filter, setFilter] = useFilter('all')
  const filtered = (rows.data || []).filter(row => filter === 'all' || row.outcome === filter ||
    (filter === 'review' && ['insufficient_evidence', 'missing_current_value', 'already_reflected', 'ambiguous_match', 'missing_requirement',
      'requires_review', 'outdated'].includes(row.outcome)))
  return <>{!tenderId && <PageHeading title="Amendments" subtitle="Compare proposed changes with the registered tender and review the source before taking action." />}
    <div className="stack">
      <FilterTabs options={amendmentFilters} value={filter} onChange={setFilter} />
      {rows.isPending ? <Skeleton /> : rows.error ? <Problem error={rows.error} /> : filtered.length ?
        filtered.map(row => <AmendmentCard key={row.id} row={row} />) :
        <div className="panel"><Empty title="No amendments to review" description="Verified and manual-review candidates appear after document analysis."
          actions={<Link to="/analyze" className="button">Analyze a PDF</Link>} /></div>}
    </div>
  </>
}

export function AmendmentDetail() {
  const {id} = useParams()
  const row = useApi<Amendment>(`/amendments/${id}`)
  return <><PageHeading title="Amendment details" action={<Link className="button" to="/amendments">Review center</Link>} />
    {row.isPending ? <Skeleton /> : row.error ? <Problem error={row.error} /> : row.data && <AmendmentCard row={row.data} />}</>
}

function TaskRow({task, today}: {task: Task; today: string}) {
  const [due, setDue] = useState(task.due_date || '')
  const change = useWrite<{changed: boolean}, {status: string; due_date: string | null}>(`/checklist/${task.id}`, 'PATCH')
  const toast = useToast()
  const save = (status: Task['status']) => change.mutate({status, due_date: due || null}, {onSuccess: () => toast('Checklist task updated.')})
  const overdue = task.due_date && task.due_date < today && task.status !== 'completed' && !task.superseded_at
  const readOnly = task.superseded_at || (task.status === 'completed' && task.newer_deadline)
  return <div className="task-row">
    <div className="spread"><div><h3>{task.title}</h3><p className="muted">{task.description}</p></div>
      <div className="actions"><Badge tone={statusTone(task.status)}>{task.superseded_at ? 'Superseded' : label(task.status)}</Badge>{overdue && <Badge tone="red">Overdue</Badge>}</div>
    </div>
    <details className="source-details"><summary>Source evidence</summary>
      {task.amendment_id && <Link className="text-link" to={`/amendments/${task.amendment_id}`}>View linked amendment</Link>}
      <Citation documentId={task.document_id} page={task.source_page} filename={task.original_filename} />
      {task.evidence_quote && <blockquote>{task.evidence_quote}</blockquote>}
    </details>
    {readOnly ? <p className="muted">{task.superseded_at ? 'Superseded by a later amendment.' : 'Completed work from an earlier deadline.'} {task.due_date && `Due ${human(task.due_date)}.`}</p> :
      <div className="actions">
        <label className="compact">Due date <input type="date" aria-label={`Due date for ${task.title}`} value={due} onChange={event => setDue(event.target.value)} /></label>
        <button className="button" disabled={change.isPending || due === (task.due_date || '')} onClick={() => save(task.status)}>Save due date</button>
        {task.status === 'pending' && <button className="button" disabled={change.isPending} onClick={() => save('in_progress')}>Start task</button>}
        <button className="button" disabled={change.isPending} onClick={() => save(task.status === 'completed' ? 'pending' : 'completed')}>
          {task.status === 'completed' ? 'Reopen task' : 'Mark complete'}
        </button>
      </div>}
    {change.error && <Problem error={change.error} />}
  </div>
}

export function Checklist({tenderId}: {tenderId?: number}) {
  const rows = useApi<Task[]>(`/checklist${tenderId ? `?tender_id=${tenderId}` : ''}`)
  const [filter, setFilter] = useFilter('open')
  const today = format(new Date(), 'yyyy-MM-dd')
  const open = (rows.data || []).filter(row => row.status !== 'completed' && !row.superseded_at).length
  const groups = new Map<string, Task[]>()
  for (const row of rows.data || []) {
    if (!(filter === 'superseded' ? row.superseded_at : !row.superseded_at &&
      (filter === row.status || filter === 'open' && row.status !== 'completed' ||
        filter === 'overdue' && row.status !== 'completed' && row.due_date && row.due_date < today))) continue
    groups.set(row.tender_code, [...(groups.get(row.tender_code) || []), row])
  }
  return <>{!tenderId && <PageHeading title="Checklist" subtitle={`${open} open tasks across registered tenders.`} />}
    <div className="stack">
      <FilterTabs options={{open: 'Open', pending: 'Pending', in_progress: 'In progress', completed: 'Completed', overdue: 'Overdue', superseded: 'Superseded'}} value={filter} onChange={setFilter} />
      {rows.isPending ? <Skeleton /> : rows.error ? <Problem error={rows.error} /> : groups.size ?
        [...groups].map(([key, tasks]) => <Section key={key} title={key} action={<Badge>{tasks.length} tasks</Badge>}>
          {tasks.map(task => <TaskRow key={`${task.id}:${task.due_date}`} task={task} today={today} />)}
        </Section>) : <div className="panel"><Empty title="No tasks in this view" description="Tasks can come from amendment decisions and submission preparation." /></div>}
    </div>
  </>
}

function AlertItem({row}: {row: Alert}) {
  const write = useWrite<{changed: boolean}, undefined>(`/alerts/${row.id}/read`)
  const timestamp = parseISO(row.created_at.replace(' ', 'T') + (/(Z|[+-]\d{2}:?\d{2})$/i.test(row.created_at) ? '' : 'Z'))
  return <article className={`task-row alert-row${row.is_read ? '' : ' alert-unread'}`}><div className={`feed-icon ${row.severity === 'high' ? 'high' : ''}`}><Bell size={17} /></div><div className="stack">
    <div className="spread"><div><h3>{row.title} <span className="mono muted">{row.tender_code}</span></h3>
      {isValid(timestamp) ? <time className="muted compact" dateTime={timestamp.toISOString()}>{formatDistanceToNow(timestamp, {addSuffix: true})} · {human(row.created_at, true)}</time> :
        <small className="muted">{human(row.created_at, true)}</small>}</div>
      <div className="actions"><Badge tone={row.severity === 'high' ? 'red' : 'blue'}>{row.severity === 'high' ? 'High severity' : 'Informational'}</Badge>{!row.is_read && <Badge tone="blue">Unread</Badge>}</div></div>
    <p>{row.message}</p><div className="comparison"><div><small>Previous</small><strong>{human(row.previous_value)}</strong></div>
      <ArrowRight size={16} /><div><small>Revised</small><strong>{human(row.revised_value)}</strong></div></div>
    <details><summary>Supporting evidence</summary><Citation documentId={row.document_id} page={row.source_page} filename={row.original_filename} />
      {row.amendment_id && <Link className="text-link" to={`/amendments/${row.amendment_id}`}>View amendment</Link>}<blockquote>{row.evidence_quote}</blockquote></details>
    {!row.is_read && <div><button className="button" disabled={write.isPending} onClick={() => write.mutate(undefined)}>Mark as read</button></div>}
    {write.error && <Problem error={write.error} />}
  </div></article>
}

export function Alerts() {
  const alerts = useApi<Alert[]>('/alerts')
  const tenders = useApi<Tender[]>('/tenders')
  const write = useWrite<{changed: boolean}, undefined>('/alerts/read')
  const [params, setParams] = useSearchParams()
  const unread = params.has('unread'), severity = params.get('severity') || '', tender = params.get('tender') || ''
  const all = alerts.data || []
  const count = all.filter(row => !row.is_read).length
  const filtered = all.filter(row => (!unread || !row.is_read) && (!severity || row.severity === severity) && (!tender || row.tender_code === tender))
  function filter(key: string, value: string) {
    const next = new URLSearchParams(params)
    if (value) next.set(key, value); else next.delete(key)
    setParams(next)
  }
  return <><PageHeading title="Alerts" subtitle={`${count} unread · Local notifications for applied deadline changes.`}
    action={<button className="button" onClick={() => write.mutate(undefined)} disabled={!count || write.isPending}><Check size={15} />Mark all as read</button>} />
    {write.error && <Problem error={write.error} />}
    <section className="panel"><div className="toolbar">
      <label> Tender <select aria-label="Filter alerts by tender" value={tender} onChange={event => filter('tender', event.target.value)}><option value="">All tenders</option>
        {tenders.data?.map(row => <option key={row.id} value={row.tender_id}>{row.tender_id}</option>)}</select></label>
      <label> Severity <select aria-label="Filter alerts by severity" value={severity} onChange={event => filter('severity', event.target.value)}><option value="">All severities</option><option value="high">High severity</option><option value="info">Informational</option></select></label>
      <label className="check-filter"><input type="checkbox" checked={unread} onChange={event => filter('unread', event.target.checked ? '1' : '')} />Unread only</label>
    </div>{alerts.isPending ? <Skeleton /> : alerts.error ? <Problem error={alerts.error} /> : filtered.length ?
      filtered.map(row => <AlertItem key={row.id} row={row} />) : <Empty title="No alerts in this view" description="Applied deadline changes appear in this feed." />}</section>
  </>
}

export function History({tenderId}: {tenderId?: number}) {
  const rows = useApi<Decision[]>(`/history${tenderId ? `?tender_id=${tenderId}` : ''}`)
  const [filter, setFilter] = useFilter('all')
  const filtered = (rows.data || []).filter(row => filter === 'all' || filter === row.action)
  return <>{!tenderId && <PageHeading title="Amendment History" subtitle="The immutable record of applied and rejected amendments." />}
    <div className="stack"><FilterTabs options={{all: 'All decisions', applied: 'Applied', rejected: 'Rejected'}} value={filter} onChange={setFilter} />
      <div className="panel">{rows.isPending ? <Skeleton /> : rows.error ? <Problem error={rows.error} /> : filtered.length ?
        filtered.map(row => <article className="task-row" key={row.id} id={String(row.id)}>
          <div className="spread"><div className="actions"><FileText size={17} className="muted" /><h3>{row.field_name || 'Unmapped field'}</h3><Badge tone={statusTone(row.action)}>{label(row.action)}</Badge></div><small className="muted">{human(row.action_timestamp, true)}</small></div>
          <div className="mono muted">{row.registered_tender_id || 'Unmatched tender'}</div>
          <div className="comparison"><div><small>Previous</small><strong>{human(row.previous_value)}</strong></div><ArrowRight size={16} /><div><small>Revised</small><strong>{human(row.revised_value)}</strong></div></div>
          {row.rejection_reason && <p>Rejection reason: {row.rejection_reason}</p>}
          <details><summary>Source evidence</summary><Citation documentId={row.document_id} page={row.source_page} filename={row.original_filename} />
            {row.evidence_quote && <blockquote>{row.evidence_quote}</blockquote>}</details>
        </article>) : <Empty title="No decisions recorded" description="Applied and rejected amendments will appear here." />}</div>
    </div>
  </>
}
