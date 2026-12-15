import { useEffect, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { ScanLine } from 'lucide-react'
import { request, useApi, useWrite } from './api'
import type { DocumentRecord, Job, Tender } from './api'
import { Badge, Citation, Empty, human, label, Modal, PageHeading, Problem, Skeleton } from './ui'
import { formatThreshold } from './threshold'

type EligibilityRun = { id: number; document_id: number; original_filename: string; created_at: string
  status: 'complete' | 'partial' | 'failed'; notices: string[]; model_name: string; diagnostics: Record<string, unknown> }
type Criterion = { criterion_id: string; criterion_name: string; category: string; original_requirement: string
  normalized_requirement: string; numeric_value: string | null; numeric_upper_bound: string | null; unit: string | null
  currency: string | null; text_value: string | null; measurement_period: string | null; aggregation_method: string | null
  mandatory_status: string; verification_status: string; source_pages: number[]; clause_reference: string | null
  applicability_conditions: string[]; exemptions: string[]; evidence_quotes: { page: number; quote: string; source: string }[]
  review_reason: string | null; logical_group: {group_id: string; operator: string; parent_group_id: string | null} | null
  section_heading: string | null; subject: string | null; operator: string; original_numeric_value: string | null }
type ClassifiedCriterion = Criterion & {requirement_type?: string; frequency?: string | null; provenance?: string}
type EligibilityJob = Omit<Job, 'status'> & {
  status: Job['status'] | 'partial' | 'cancelled'; eligibility_run_id: number | null; state?: string
  elapsed_seconds?: number; completed_batches?: number; total_batches?: number; current_pages?: number[]
  retry_count?: number; rules_candidates?: number; llm_candidates?: number; fallback_candidates?: number
  cancellation_requested?: boolean
}

const stages = [
  ['reading_document', 'Read PDF'], ['selecting_sections', 'Identify relevant sections'],
  ['extracting_rules', 'Extract explicit criteria'], ['segmenting_clauses', 'Identify complex clauses'],
  ['extracting_llm', 'Analyze complex clauses'], ['validating_evidence', 'Verify evidence'], ['saving_results', 'Save results'],
]

function elapsed(seconds: number) {
  const whole = Math.max(0, Math.floor(seconds))
  return `${String(Math.floor(whole / 60)).padStart(2, '0')}:${String(whole % 60).padStart(2, '0')}`
}

function EligibilityProgress({job, active, cancelling, cancel}: {
  job: EligibilityJob; active: boolean; cancelling: boolean; cancel: () => void
}) {
  const state = job.state || job.status
  const index = stages.findIndex(([key]) => key === (state === 'retrying' ? 'extracting_llm' : state))
  const finished = job.status === 'complete' || job.status === 'partial'
  return <section className="panel panel-body stack" aria-label="Eligibility progress">
    <div className="spread"><h3>{active ? 'Extracting eligibility criteria' : 'Eligibility extraction'}</h3>
      <Badge tone={finished ? (job.status === 'partial' ? 'amber' : 'green') : job.status === 'failed' ? 'red' : 'blue'}>{label(state)}</Badge>
    </div>
    <p className="muted" role="status">{job.stage}{job.elapsed_seconds != null && ` · Elapsed ${elapsed(job.elapsed_seconds)}`}</p>
    {(active || finished) && <ol className="details">
      {stages.map(([key, title], i) => <li className="detail-pair" key={key}>
        <span>{title}</span><span className="muted">{finished || i < index ? 'Complete' : i === index ? 'In progress' : 'Pending'}</span>
      </li>)}
    </ol>}
    {Boolean(job.total_batches) && <p className="muted">{job.completed_batches || 0} of {job.total_batches} batches completed
      {job.current_pages?.length ? ` · Pages ${job.current_pages.join(', ')}` : ''}
      {job.retry_count ? ` · ${job.retry_count} retry batches queued` : ''}</p>}
    {job.cancellation_requested && active && <p className="muted">Cancelling after the current local operation finishes.</p>}
    {active && state !== 'saving_results' && <div><button className="button" disabled={cancelling || job.cancellation_requested}
      onClick={cancel}>Cancel extraction</button></div>}
  </section>
}

export function EligibilityAction({documentId, onActivity}: {documentId: number; onActivity: (active: boolean) => void}) {
  const [id, setId] = useState<string | null>(() => sessionStorage.getItem(`eligibility-job-${documentId}`))
  const cache = useQueryClient()
  const write = useWrite<EligibilityJob, undefined>(`/eligibility/documents/${documentId}/jobs`)
  const cancel = useWrite<EligibilityJob, undefined>(`/eligibility/jobs/${id}/cancel`)
  const job = useQuery({
    queryKey: ['eligibility-job', id], enabled: !!id,
    queryFn: () => request<EligibilityJob>(`/eligibility/jobs/${id}`), retry: 2,
    refetchIntervalInBackground: true,
    refetchInterval: query => ['queued', 'running'].includes(query.state.data?.status || 'queued') && !query.state.error ? 900 : false,
  })
  const status = job.data?.status
  const fetching = !!id && !job.error && (!status || status === 'queued' || status === 'running')
  useEffect(() => { onActivity(fetching || write.isPending) }, [fetching, write.isPending, onActivity])
  useEffect(() => {
    if (status === 'complete' || status === 'partial' || status === 'cancelled' || status === 'failed' || job.error) {
      sessionStorage.removeItem(`eligibility-job-${documentId}`)
      void cache.invalidateQueries({predicate: query => String(query.queryKey[1]).startsWith('/eligibility/tenders/')})
    }
  }, [cache, documentId, status, job.error])
  return <div className="stack">
    <div className="actions"><button className="button primary" disabled={fetching || write.isPending} onClick={() =>
      write.mutate(undefined, {onSuccess: result => {
        setId(result.id)
        sessionStorage.setItem(`eligibility-job-${documentId}`, result.id)
      }})}><ScanLine size={16} />Extract eligibility criteria</button>
      {id && !job.data && !job.error && <span role="status" className="muted">Starting local extraction…</span>}
    </div>
    {job.data && <EligibilityProgress job={job.data} active={fetching} cancelling={cancel.isPending}
      cancel={() => cancel.mutate(undefined, {onSuccess: result => cache.setQueryData(['eligibility-job', id], result)})} />}
    {(job.data?.error || job.error || write.error || cancel.error) && <Problem error={job.data?.error || job.error || write.error || cancel.error} />}
  </div>
}

export function Eligibility({tenderId}: {tenderId?: number}) {
  const tenders = useApi<Tender[]>('/tenders')
  const [selected, setSelected] = useState('')
  const active = tenderId || Number(selected || tenders.data?.[0]?.id)
  return <>{!tenderId && <PageHeading title="Eligibility" subtitle="Inspect tender requirements and their source evidence." />}
    {tenders.error ? <Problem error={tenders.error} /> : tenders.isPending ? <Skeleton /> :
      <div className="stack">
        {!tenderId && <label className="actions">Tender <select aria-label="Tender" value={active || ''} onChange={event => setSelected(event.target.value)}>
          {!tenders.data?.length && <option value="">No registered tenders</option>}
          {tenders.data?.map(tender => <option value={tender.id} key={tender.id}>{tender.tender_id} · {tender.title || 'Untitled tender'}</option>)}
        </select></label>}
        {active ? <TenderEligibility key={active} tenderId={active} /> : <div className="panel"><Empty title="No registered tenders"
          description="Register an analyzed original tender to extract its eligibility criteria." /></div>}
      </div>}
  </>
}

function TenderEligibility({tenderId}: {tenderId: number}) {
  const docs = useApi<DocumentRecord[]>(`/documents?tender_id=${tenderId}`)
  const runs = useApi<EligibilityRun[]>(`/eligibility/tenders/${tenderId}/runs`)
  const [documentId, setDocumentId] = useState('')
  const [runId, setRunId] = useState('')
  const [category, setCategory] = useState('')
  const [mandatory, setMandatory] = useState('')
  const [verification, setVerification] = useState('')
  const [search, setSearch] = useState('')
  const [detail, setDetail] = useState<ClassifiedCriterion | null>(null)
  const [running, setRunning] = useState(false)
  const [view, setView] = useState('criteria')
  const original = docs.data?.filter(doc => doc.document_type === 'tender' && doc.latest_analysis_id) || []
  const selectedDocument = Number(documentId || original[0]?.id)
  const latestCompleted = runs.data?.find(item => item.status === 'complete')
  const run = runs.data?.find(item => item.id === Number(runId)) || runs.data?.find(item => item.status !== 'failed') || runs.data?.[0]
  const criteria = useApi<ClassifiedCriterion[]>(`/eligibility/tenders/${tenderId}/runs/${run?.id}/criteria`, !!run)
  const all = criteria.data || []
  const primary = all.filter(item => !item.requirement_type || item.requirement_type === 'eligibility_criterion')
  const other = all.filter(item => item.requirement_type && item.requirement_type !== 'eligibility_criterion')
  const supporting = other.filter(item => item.requirement_type === 'supporting_document')
  const informational = other.filter(item => item.requirement_type !== 'supporting_document')
  const unresolved = run?.diagnostics?.unresolved_clause_ids
  const row = (criterion: Criterion) => [criterion.criterion_name, criterion.original_requirement, criterion.clause_reference].join(' ').toLowerCase()
  const filtered = (view === 'criteria' ? primary : view === 'supporting' ? supporting : informational).filter(item => (!category || item.category === category) && (!mandatory || item.mandatory_status === mandatory)
    && (!verification || item.verification_status === verification) && row(item).includes(search.trim().toLowerCase()))
  const counts = [
    ['Total criteria', primary.length], ['Mandatory', primary.filter(c => c.mandatory_status === 'mandatory').length],
    ['Conditional', primary.filter(c => c.mandatory_status === 'conditional').length],
    ['Verified', primary.filter(c => c.verification_status === 'verified').length],
    ['Requires review', primary.filter(c => c.verification_status === 'manual_review').length],
  ] as const
  const filters = [
    {name: 'Category', value: category, set: setCategory, options: [...new Set(all.map(item => item.category))]},
    {name: 'Mandatory status', value: mandatory, set: setMandatory, options: ['mandatory', 'conditional', 'optional', 'unknown']},
    {name: 'Verification status', value: verification, set: setVerification, options: ['verified', 'manual_review']},
  ]
  return <div className="stack">
    <section className="panel panel-body stack">
      <div className="spread"><h2>Original tender document</h2>
        {!!original.length && <select aria-label="Original tender document" value={selectedDocument} onChange={event => setDocumentId(event.target.value)}>
          {original.map(doc => <option key={doc.id} value={doc.id}>{doc.original_filename}</option>)}
        </select>}
      </div>
      {docs.error ? <Problem error={docs.error} /> : docs.isPending ? <Skeleton /> : selectedDocument ?
        <EligibilityAction key={selectedDocument} documentId={selectedDocument} onActivity={setRunning} /> :
        <p className="muted">This tender needs a registered original PDF before eligibility extraction can run.</p>}
    </section>
    {runs.isPending || (running && !run) ? <Skeleton /> : runs.error ? <Problem error={runs.error} /> : !run ?
      <div className="panel"><Empty title="No eligibility runs yet" description="Extract the original tender, then review the criteria against its PDF." /></div> :
      <section className="panel">
        <div className="toolbar"><label className="assessment-control">Extraction run{' '}<select aria-label="Extraction run" value={run.id}
          onChange={event => {setRunId(event.target.value); setDetail(null)}}>
          {runs.data?.map(item => <option key={item.id} value={item.id}>{human(item.created_at, true)} · {item.original_filename} · {label(item.status)}{item.id === latestCompleted?.id ? ' · Latest completed' : ''}</option>)}
        </select></label><Badge tone={run.status === 'complete' ? 'green' : 'amber'}>{label(run.status)}</Badge></div>
        {run.status === 'partial' && <p className="panel-body review-note">
          Verification applies to the criteria shown. A partial run still has source coverage or classification that needs review.
        </p>}
        {Array.isArray(unresolved) && unresolved.length > 0 && <details className="panel-body">
          <summary>Unresolved source clauses ({unresolved.length})</summary>
          <ul>{unresolved.map(id => <li key={String(id)}>{String(id)}</li>)}</ul>
        </details>}
        <details className="panel-body"><summary>Extraction diagnostics</summary>
          <dl className="details">{Object.entries({
            rules_candidates: 'Rules-extracted candidates', structured_candidates: 'LLM-extracted candidates',
            fallback_candidates: 'Fallback candidates', llm_calls: 'LLM calls', output_tokens: 'Output tokens',
            processing_seconds: 'Processing duration', pdf_extraction_seconds: 'Read PDF',
            table_extraction_seconds: 'Reconstruct tables', selecting_sections_seconds: 'Select sections',
            table_cache_hits: 'Table cache hits', table_pages_processed: 'Pages reconstructed',
            extracting_rules_seconds: 'Extract explicit criteria', segmenting_clauses_seconds: 'Segment clauses',
            eligibility_seconds: 'Local model requests', validating_evidence_seconds: 'Verify evidence',
            verified_criteria: 'Verified requirements', manual_review_criteria: 'Requires review',
            unresolved_clause_ids: 'Unresolved source clauses',
          }).map(([key, title]) => {
            const value = run.diagnostics?.[key]
            return <div className="detail-pair" key={key}><dt>{title}</dt><dd>{typeof value === 'number' ?
              (key.endsWith('_seconds') ? `${value.toFixed(2)} s` : value) : Array.isArray(value) ? value.length : '—'}</dd></div>
          })}</dl>
          <details><summary>Advanced JSON</summary><pre className="json">{JSON.stringify(run.diagnostics, null, 2)}</pre></details>
        </details>
        {run.notices.map(notice => <p className="panel-body muted" key={notice}>{notice}</p>)}
        {criteria.isPending ? <Skeleton /> : criteria.error ? <Problem error={criteria.error} /> : <>
          <div className="toolbar">{counts.map(([name, count]) => <Badge key={name}>{name} · {count}</Badge>)}</div>
          {!!other.length && <div className="toolbar"><button className="button" aria-pressed={view === 'criteria'} onClick={() => setView('criteria')}>Eligibility criteria</button>
            <button className="button" aria-pressed={view === 'supporting'} onClick={() => setView('supporting')}>Supporting documents ({supporting.length})</button>
            <button className="button" aria-pressed={view === 'information'} onClick={() => setView('information')}>Informational and form content ({informational.length})</button></div>}
          <div className="toolbar"><input aria-label="Search eligibility criteria" placeholder="Search requirements" value={search} onChange={event => setSearch(event.target.value)} />
            {filters.map(filter => <select aria-label={filter.name} key={filter.name} value={filter.value} onChange={event => filter.set(event.target.value)}>
              <option value="">{filter.name}</option>{filter.options.map(option => <option key={option} value={option}>{label(option)}</option>)}
            </select>)}</div>
          {!filtered.length ? <Empty title={all.length ? 'No criteria match these filters' : 'No criteria extracted'}
              description={all.length ? 'Adjust the filters to see more results.' : 'Review the original PDF for eligibility requirements.'} /> :
            <div className="table-scroll" tabIndex={0} role="region" aria-label="Eligibility criteria"><table>
              <thead><tr>{['Requirement', 'Category', 'Threshold', 'Measurement period', 'Mandatory status', 'Verification', 'Source'].map(text => <th scope="col" key={text}>{text}</th>)}</tr></thead>
              <tbody>{filtered.map(item => {
                const threshold = formatThreshold(item)
                return <tr key={item.criterion_id}><td><button className="text-link" onClick={() => setDetail(item)}>{item.criterion_name}</button></td>
                <td>{label(view === 'criteria' ? item.category : item.requirement_type)}</td><td><span aria-hidden="true">{threshold.text}</span><span className="sr-only">{threshold.description}</span></td><td>{item.measurement_period || '—'}</td>
                <td>{label(item.mandatory_status)}</td><td><Badge tone={item.verification_status === 'verified' ? 'green' : 'amber'}>{label(item.verification_status)}</Badge></td>
                <td>{item.source_pages.join(', ') || '—'}</td></tr>
              })}</tbody>
            </table></div>}
        </>}
      </section>}
    {detail && run && <Modal open drawer onOpenChange={open => {if (!open) setDetail(null)}} title={detail.criterion_name}
      description={[detail.section_heading, detail.clause_reference, label(detail.category)].filter(Boolean).join(' · ')}>
      <div className="stack"><div><h3>Original requirement</h3><p>{detail.original_requirement}</p></div>
        <div><h3>Normalized requirement</h3><p>{detail.normalized_requirement}</p></div>
        <dl className="details"><dt>Subject</dt><dd>{detail.subject || '—'}</dd><dt>Comparison</dt><dd>{label(detail.operator)}</dd>
          <dt>Measurement period</dt><dd>{detail.measurement_period || '—'}</dd><dt>Frequency</dt><dd>{label(detail.frequency)}</dd><dt>Aggregation</dt><dd>{detail.aggregation_method || '—'}</dd>
          <dt>Extraction provenance</dt><dd>{label(detail.provenance)}</dd>
          <dt>Conditions</dt><dd>{detail.applicability_conditions.join(' · ') || '—'}</dd><dt>Exemptions</dt><dd>{detail.exemptions.join(' · ') || '—'}</dd></dl>
        {detail.review_reason && <p className="review-note">{detail.review_reason}</p>}
        {detail.logical_group && <div><h3>Related criteria · {detail.logical_group.operator}</h3><p className="muted">{detail.logical_group.group_id}{detail.logical_group.parent_group_id && ` · Parent ${detail.logical_group.parent_group_id}`}</p>
          {all.filter(item => item !== detail && item.logical_group?.group_id === detail.logical_group?.group_id).map(item =>
            <button key={item.criterion_id} className="button" onClick={() => setDetail(item)}>{item.criterion_name}</button>)}</div>}
        <div><h3>Supporting evidence</h3>{detail.evidence_quotes.map((reference, i) => <div key={i}>
          <Citation documentId={run.document_id} page={reference.page} filename={run.original_filename} /> <small>{label(reference.source)}</small>
          <blockquote>{reference.quote}</blockquote></div>)}</div>
      </div>
    </Modal>}
  </div>
}
