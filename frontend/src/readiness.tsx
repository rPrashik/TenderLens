import { useEffect, useState } from 'react'
import type { FormEvent } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useSearchParams } from 'react-router-dom'
import { request, useApi, useWrite } from './api'
import type { DocumentRecord, Tender } from './api'
import { CompanyPdf, UploadEvidence } from './company-evidence'
import { ReassessmentNotice } from './amendment-impact'
import type { Version } from './amendment-impact'
import type { CompanyDocument } from './company-data'
import { Badge, Citation, Empty, human, label, Modal, PageHeading, Problem, Section, Skeleton, useToast } from './ui'

type Source = {page: number; quote: string; method: string; table_row?: string | null; document_id?: number}
type Requirement = {
  id: number; name: string; key: string; category: string; stage: string; mandatory: string; periods: string[]
  period_condition: string | null; wording: string; clause_reference: string | null; alternatives: string[]
  authority: string | null; signature: boolean | null; attestation: boolean | null; certification: boolean | null
  validity_required: boolean | null; validity_condition: string | null; format: string | null; standard: string | null
  scope: string | null; conditions: string[]; exemptions: string[]; citations: Source[]
  context_required?: boolean
  amendment_source?: {amendment_id: number; filename: string} | null
  alternative_mode?: 'all' | 'any' | 'unresolved' | null
  verification_status: string; review_reason: string | null
}
type Match = {
  id: number; name: string; status: string; periods: string[]; verification_status: string; manual: boolean
  source_page: number | null; option: string; issues: string[]
}
type Result = {requirement_id: number; status: string; explanation: string; requirement: Requirement; matches: Match[];
  missing_periods: string[]; unverified_periods?: string[]; issues: string[]; option?: string | null}
type Extraction = {id: number; document_id: number; original_filename: string; status: string; created_at: string;
  diagnostics: {notices: string[]; unresolved: number}; requirements?: Requirement[]}
type Summary = {
  id: number; requirement_run_id: number; counts: Record<string, number>; created_at: string
  percentage: number | null; provisional: boolean; applicable: number; mandatory: number; mandatory_ready: number
  reference_date: string | null; reference_basis: string; missing_mandatory: number
}
type ReadinessRun = Summary & {results: Result[]; outdated: boolean; document_id: number; filename: string; requirement_versions?: Version[]}
type Job = {id: string; status: 'queued' | 'running' | 'partial' | 'complete' | 'failed' | 'cancelled';
  stage: string; requirement_run_id: number | null; error: string | null; cancellation_requested: boolean; elapsed_seconds: number}
type Detail = Requirement & {document_id: number; suggestions: (CompanyDocument & {matching_keys: string[]; manual: boolean})[];
  tasks: {id: number; title: string; status: string; can_complete: boolean}[];
  decisions: {id: number; evidence_id: number | null; action: string; created_at: string; payload: {note?: string}}[]
}

const tone = (status: string) => status === 'ready' || status === 'verified' ? 'green' :
  status === 'missing' || status === 'expired' ? 'red' : status === 'not_applicable' ? 'neutral' : 'amber'
const running = (job?: Job) => job?.status === 'queued' || job?.status === 'running'

export function DocumentReadiness({tenderId}: {tenderId?: number}) {
  const tenders = useApi<Tender[]>('/tenders', !tenderId)
  const [params, setParams] = useSearchParams()
  const selected = params.get('tender')
  const active = tenderId ?? Number(selected || tenders.data?.[0]?.id)
  return <>
    {!tenderId && <PageHeading title="Document Readiness" subtitle="Review the evidence needed to prepare a tender submission." />}
    <div className="stack">
      {!tenderId && (tenders.isPending ? <Skeleton /> : tenders.error ? <Problem error={tenders.error} /> :
        tenders.data?.length ? <div className="panel toolbar"><label className="assessment-control">Tender
          <select aria-label="Tender" value={active} onChange={event => setParams({tender: event.target.value})}>
            {tenders.data.map(item => <option key={item.id} value={item.id}>{item.tender_id} · {item.title || 'Untitled tender'}</option>)}
          </select></label></div> : <Empty title="No registered tenders" />)}
      {!!active && <ReadinessWorkspace key={active} tenderId={active} />}
    </div>
  </>
}

function ReadinessWorkspace({tenderId}: {tenderId: number}) {
  const root = `/document-readiness/tenders/${tenderId}`
  const [source, setSource] = useState('')
  const [extractionId, setExtraction] = useState('')
  const [assessmentId, setAssessment] = useState('')
  const [useModel, setModel] = useState(true)
  const [selected, setSelected] = useState<Requirement>()
  const [upload, setUpload] = useState(false)
  const cache = useQueryClient()
  const toast = useToast()
  const storageKey = `readiness-job-${tenderId}`
  const [jobId, setJobId] = useState(() => sessionStorage.getItem(storageKey) || '')
  const docs = useApi<DocumentRecord[]>(`/documents?tender_id=${tenderId}`)
  const originals = docs.data?.filter(item => item.document_type === 'tender' && item.latest_analysis_id) ?? []
  const documentId = Number(source || originals[0]?.id)
  const extractions = useApi<Extraction[]>(`${root}/extractions`)
  const history = useApi<Summary[]>(`${root}/assessments`)
  const selectedExtraction = Number(extractionId || extractions.data?.[0]?.id)
  const selectedAssessment = Number(assessmentId || history.data?.find(row => row.requirement_run_id === selectedExtraction)?.id)
  const extraction = useApi<Extraction>(`${root}/extractions/${selectedExtraction}`, !!selectedExtraction)
  const assessment = useApi<ReadinessRun>(`${root}/assessments/${selectedAssessment}`, !!selectedAssessment)
  const job = useQuery({queryKey: ['readiness-job', jobId], enabled: !!jobId,
    queryFn: () => request<Job>(`/document-readiness/jobs/${jobId}`),
    refetchInterval: query => !query.state.data && !query.state.error || running(query.state.data) ? 750 : false, retry: false})
  const start = useWrite<Job, {use_model: boolean}>(`${root}/documents/${documentId}/jobs`)
  const cancel = useWrite<Job, undefined>(`/document-readiness/jobs/${jobId}/cancel`)
  const check = useWrite<{id: number}, {extraction_id: number; request_id: string; force_reassessment: boolean}>(`${root}/assessments`)
  const tasks = useWrite<{created: number; task_ids: number[]}, {requirement_id?: number}>(`${root}/assessments/${selectedAssessment}/tasks`)
  const state = job.data
  useEffect(() => {
    if (!jobId || (!state && !job.error) || running(state)) return
    sessionStorage.removeItem(storageKey)
    if (state?.requirement_run_id) {
      setExtraction(String(state.requirement_run_id))
      setAssessment('')
      void cache.invalidateQueries({queryKey: ['api', `${root}/extractions`]})
    }
  }, [cache, job.error, jobId, root, state, storageKey])
  const pending = !!jobId && !state && !job.error || running(state)
  const rows = assessment.data?.requirement_run_id === selectedExtraction ? assessment.data?.results : undefined
  const active = rows ? assessment.data : undefined
  const generate = (id?: number) => tasks.mutate(id ? {requirement_id: id} : {}, {onSuccess: result =>
    toast(result.created ? `Added ${result.created} preparation task(s).` : 'Existing preparation tasks were retained.')})
  const doCheck = (force: boolean) => check.mutate({extraction_id: selectedExtraction, request_id: crypto.randomUUID(), force_reassessment: force}, {
    onSuccess: row => setAssessment(String(row.id)),
  })
  return <div className="stack">
    <ReassessmentNotice tenderId={tenderId} />
    <Section title="Submission evidence">
      <div className="panel-body stack">
        {docs.isPending ? <Skeleton /> : docs.error ? <Problem error={docs.error} /> : originals.length ?
          <label className="assessment-control">Original source document<select aria-label="Original source document" value={documentId}
            onChange={event => setSource(event.target.value)}>
            {originals.map(doc => <option key={doc.id} value={doc.id}>{doc.original_filename}</option>)}
          </select></label> : <p>Register an analyzed original tender before extracting requirements.</p>}
        {originals.length > 0 && <label><input type="checkbox" checked={useModel} onChange={event => setModel(event.target.checked)} /> Use local AI for ambiguous wording</label>}
        <div className="actions">
          <button className="button primary" disabled={!documentId || pending || start.isPending} onClick={() => start.mutate({use_model: useModel}, {
            onSuccess: result => {sessionStorage.setItem(storageKey, result.id); setJobId(result.id)},
          })}>Extract Requirements</button>
          <button className="button" disabled={!selectedExtraction || check.isPending || pending} onClick={() => doCheck(false)}>Check Readiness</button>
          {!!selectedAssessment && <button className="button" disabled={check.isPending || pending} onClick={() => doCheck(true)}>Save New Readiness Run</button>}
          <button className="button" disabled={!active || active.outdated || tasks.isPending} onClick={() => generate()}>Generate Preparation Tasks</button>
          <button className="button" onClick={() => setUpload(true)}>Upload Supporting PDF</button>
        </div>
        {pending && <div className="review-note">
          <p role="status">{state?.stage || 'Starting extraction'} · {Math.round(state?.elapsed_seconds ?? 0)} s</p>
          <progress aria-label="Extracting document requirements" />
          <button className="button" disabled={!state || state.cancellation_requested || cancel.isPending}
            onClick={() => cancel.mutate(undefined)}>Cancel extraction</button>
        </div>}
        {state?.status === 'cancelled' && <p role="status">Extraction cancelled.</p>}
        {state?.error && <Problem error={new Error(state.error)} />}
        {[start.error, cancel.error, check.error, tasks.error, job.error, extractions.error, assessment.error, extraction.error, history.error]
          .filter(Boolean).map((error, index) => <Problem error={error} key={index} />)}
      </div>
    </Section>
    {!!extractions.data?.length && <div className="panel toolbar">
      <label className="assessment-control">Requirements extraction<select aria-label="Requirements extraction" value={selectedExtraction}
        onChange={event => {setExtraction(event.target.value); setAssessment('')}}>
        {!extractions.data.some(run => run.id === selectedExtraction) && <option value={selectedExtraction}>Loading extraction</option>}
        {extractions.data.map(run => <option key={run.id} value={run.id}>#{run.id} · {run.original_filename} · {label(run.status)}</option>)}
      </select></label>
      {!!history.data?.some(row => row.requirement_run_id === selectedExtraction) && <label className="assessment-control">Readiness history
        <select aria-label="Readiness history" value={selectedAssessment} onChange={event => setAssessment(event.target.value)}>
          {!history.data.some(run => run.id === selectedAssessment) && <option value={selectedAssessment}>Loading assessment</option>}
          {history.data.filter(run => run.requirement_run_id === selectedExtraction).map(run =>
            <option key={run.id} value={run.id}>#{run.id} · {human(run.created_at, true)}</option>)}
        </select></label>}
    </div>}
    {active && <ReadinessSummary run={active} />}
    {(extractions.isPending || (selectedExtraction > 0 && extraction.isPending)) ? <Skeleton /> :
      extraction.data ? <RequirementsTable key={selectedExtraction} rows={rows} input={extraction.data} open={setSelected} /> :
        <Empty title="No document requirements extracted" />}
    {selected && <RequirementDrawer key={selected.id} root={root} item={selected} result={rows?.find(row => row.requirement_id === selected.id)}
      close={() => setSelected(undefined)} generate={active && !active.outdated ? () => generate(selected.id) : undefined} />}
    {upload && <UploadEvidence close={() => setUpload(false)} />}
  </div>
}

export function ReadinessSummary({run}: {run: ReadinessRun}) {
  const counts = [
    ['Applicable documents', run.applicable], ['Mandatory documents', run.mandatory], ['Ready', run.counts.ready],
    ['Missing', run.counts.missing], ['Expired', run.counts.expired], ['Incomplete', run.counts.incomplete],
    ['Pending verification', run.counts.available_unverified], ['Needs preparation', run.counts.preparation_required],
    ['Needs review', run.counts.requires_review], ['Readiness', run.percentage == null ? 'Pending' : `${run.percentage}%`],
  ]
  return <Section title="Submission readiness" action={<Badge tone={run.provisional ? 'amber' : 'green'}>{run.provisional ? 'Provisional' : 'Reviewed coverage'}</Badge>}>
    <div className="panel-body stack">
      {run.outdated && <p role="status" className="review-note">Inputs changed. Check readiness again before using this assessment for preparation.</p>}
      {!!run.requirement_versions?.length && <p className="muted">Saved requirement revision #{run.requirement_versions.at(-1)?.id}</p>}
      <p>{run.mandatory_ready} of {run.mandatory} applicable mandatory requirements are ready. This metric covers the extracted document requirements.</p>
      {run.percentage != null && <progress aria-label="Mandatory document readiness" value={run.percentage} max={100} />}
      <p className="muted">{run.reference_date ? human(run.reference_date) : 'Reference date unresolved'} · {run.reference_basis}</p>
      <div className="summary-grid">{counts.map(([title, value]) => <div className="metric" key={title}><span className="metric-top">{title}</span><strong>{value}</strong></div>)}</div>
    </div>
  </Section>
}

function RequirementsTable({rows, input, open}: {rows?: Result[]; input: Extraction; open: (item: Requirement) => void}) {
  const [filters, setFilters] = useState<Record<string, string>>({})
  const options: [string, string][] = [['category', 'Category'], ['status', 'Readiness'], ['mandatory', 'Mandatory status'], ['stage', 'Submission stage']]
  const all = rows ? rows.map(row => row.requirement) : input.requirements ?? []
  const results = new Map(rows?.map(row => [row.requirement_id, row]))
  const field = (item: Requirement, key: string) => key === 'status' ? results.get(item.id)?.status ?? 'unchecked' :
    key === 'category' ? item.category : key === 'stage' ? item.stage : item.mandatory
  const visible = all.filter(item => options.every(([key]) => !filters[key] || filters[key] === field(item, key)))
  return <Section title="Required documents" action={<Badge tone={input.status === 'partial' ? 'amber' : 'green'}>{label(input.status)} extraction</Badge>}>
    {input.diagnostics.notices.map(note => <p key={note} className="panel-body muted">{note}</p>)}
    <div className="toolbar">{options.map(([key, title]) => <select key={key} aria-label={title} value={filters[key] ?? ''}
      onChange={event => setFilters(before => ({...before, [key]: event.target.value}))}>
      <option value="">{title}</option>{[...new Set(all.map(item => field(item, key)))].sort().map(value =>
        <option key={value} value={value}>{label(value)}</option>)}
    </select>)}</div>
    {visible.length ? <div className="table-scroll" tabIndex={0} role="region" aria-label="Required documents table"><table>
      <thead><tr>{['Required document', 'Category', 'Submission stage', 'Required period', 'Mandatory status', 'Matched company document', 'Readiness', 'Source', 'Actions']
        .map(title => <th key={title} scope="col">{title}</th>)}</tr></thead>
      <tbody>{visible.map(item => {
        const row = results.get(item.id)
        const periods = row?.requirement.periods ?? item.periods
        return <tr key={item.id}><td>{item.name}{item.alternatives.length > 1 && <p className="muted">
          {item.alternative_mode === 'unresolved' ? 'Review document options' : 'Alternative proofs accepted'}</p>}</td>
          <td>{label(item.category)}</td><td>{label(item.stage)}</td><td>{periods.length ? periods.join(', ') : item.period_condition || '—'}</td>
          <td>{label(item.mandatory)}</td><td>{row ? [...new Set(row.matches.map(match => match.name))].join(', ') || '—' : '—'}</td>
          <td><Badge tone={tone(row?.status || 'unchecked')}>{label(row?.status || 'unchecked')}</Badge></td>
          <td>{item.citations.filter((ref, index, sources) => sources.findIndex(source => source.page === ref.page && source.document_id === ref.document_id) === index)
            .map(ref => <div key={`${ref.document_id || input.document_id}-${ref.page}`}><Citation documentId={ref.document_id || input.document_id}
              page={ref.page} filename={ref.document_id ? 'Corrigendum' : 'Tender'} /></div>)}</td>
          <td><button className="text-link" aria-label={`Review ${item.name}`} onClick={() => open(item)}>Review</button></td></tr>
      })}</tbody>
    </table></div> : <Empty title={all.length ? 'No matching requirements' : 'No document requirements found'} />}
  </Section>
}

const checks = ['signature', 'attestation', 'certification', 'format', 'validity', 'scope'] as const

function RequirementDrawer({root, item, result, close, generate}: {
  root: string; item: Requirement; result?: Result; close: () => void; generate?: () => void
}) {
  const detailRoot = `${root}/requirements/${item.id}`
  const detail = useApi<Detail>(detailRoot)
  const files = useApi<CompanyDocument[]>('/company/documents')
  const link = useWrite<{id: number}, Record<string, unknown>>(`${detailRoot}/links`)
  const unlink = useWrite<{id: number}, {evidence_id: number}>(`${detailRoot}/unlink`)
  const review = useWrite<{id: number}, {note: string; mandatory: string | null; alternative_mode: string | null}>(`${detailRoot}/review`)
  const periods = result?.requirement.periods ?? item.periods
  const [document, setDocument] = useState('')
  const [reviewing, setReviewing] = useState(false)
  function attach(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = event.currentTarget
    const data = new FormData(form)
    link.mutate({evidence_id: Number(document), option: String(data.get('option')), source_page: Number(data.get('page')) || null,
      periods: String(data.get('periods') ?? '').split(',').map(value => value.trim()).filter(Boolean),
      note: String(data.get('note') ?? ''), ...Object.fromEntries(checks.map(key => [key + '_confirmed', data.has(key)]))},
    {onSuccess: () => {form.reset(); setDocument('')}})
  }
  return <Modal open drawer title={item.name} description={`${label(item.stage)} · ${label(item.mandatory)}`} onOpenChange={open => {if (!open) close()}}>
    <div className="stack">
      <div className="actions"><Badge tone={tone(item.verification_status)}>{label(item.verification_status)}</Badge>
        {result && <Badge tone={tone(result.status)}>{label(result.status)}</Badge>}</div>
      {item.review_reason && <p>{item.review_reason}</p>}
      <div><h3>Original tender evidence</h3>{item.citations.map((ref, index) => <div key={index}>
        <Citation documentId={ref.document_id || detail.data?.document_id} page={ref.page} filename={ref.document_id ? item.amendment_source?.filename || 'Corrigendum' : 'Original tender'} />
        <blockquote>{ref.quote}</blockquote>{ref.method === 'table' && <p className="muted">Table row · {ref.table_row}</p>}
      </div>)}{item.amendment_source && <Link className="text-link" to={`/amendments/${item.amendment_source.amendment_id}`}>View source amendment</Link>}</div>
      <div><h3>Required conditions</h3><ul>{[
        periods.length ? 'Financial periods: ' + periods.join(', ') : item.period_condition,
        item.authority && 'Issuing authority: ' + item.authority, item.signature && 'Signature required',
        item.certification && 'Certification required', item.attestation && 'Attestation required',
        item.validity_required && (item.validity_condition || 'Valid at the tender reference date'), item.standard, item.scope, item.format,
        item.alternatives.length > 1 && (item.alternative_mode === 'unresolved' ? 'Document options: ' : 'Alternatives: ') +
          item.alternatives.map(label).join(item.alternative_mode === 'unresolved' ? ', ' : ' or '), ...item.conditions, ...item.exemptions,
      ].filter(Boolean).map((condition, index) => <li key={index}>{condition}</li>)}</ul></div>
      {result && <div><h3>Readiness explanation</h3><p>{result.explanation}</p>
        {!!result.missing_periods.length && <p>Missing periods: {result.missing_periods.join(', ')}</p>}
        {!!result.unverified_periods?.length && <p>Periods pending verification: {result.unverified_periods.join(', ')}</p>}
        <ul>{result.issues.map(issue => <li key={issue}>{issue}</li>)}</ul>
        {result.matches.map((match, index) => <p key={`${match.id}-${index}`}><CompanyPdf id={match.id} page={match.source_page}>{match.name}</CompanyPdf>
          {' '}<Badge tone={tone(match.status)}>{label(match.status)}</Badge></p>)}
      </div>}
      <div><h3>Suggested or linked evidence</h3>
        {detail.isPending ? <Skeleton /> : detail.error ? <Problem error={detail.error} /> :
          detail.data?.suggestions.length ? <ul>{detail.data.suggestions.map(doc => <li key={doc.id}>
            <CompanyPdf id={doc.id}>{doc.original_filename}</CompanyPdf> · {label(doc.verification_status)}
            <button className="text-link" disabled={unlink.isPending} onClick={() => unlink.mutate({evidence_id: doc.id})}>Remove match</button>
          </li>)}</ul> : <p>No proposed evidence matches.</p>}
      </div>
      {files.isPending ? <Skeleton /> : files.error ? <Problem error={files.error} /> : files.data?.length ? <form className="form" onSubmit={attach}>
        <h3>Link company evidence</h3>
        <label>Company PDF<select required value={document} onChange={event => setDocument(event.target.value)}>
          <option value="">Select a company PDF</option>{files.data.map(file => <option key={file.id} value={file.id}>{file.original_filename}</option>)}
        </select></label>
        <label>Evidence option<select name="option">{item.alternatives.map(option => <option key={option} value={option}>{label(option)}</option>)}</select></label>
        <label>Source page<input name="page" type="number" min="1" /></label>
        {!!periods.length && <label>Confirmed financial years<input name="periods" placeholder="2014-2015, 2015-2016" /></label>}
        {checks.filter(key => key === 'validity' ? item.validity_condition : key === 'scope' ? item.context_required : item[key]).map(key =>
          <label key={key}><span><input name={key} type="checkbox" /> Confirm {key} after inspecting the PDF</span></label>)}
        <label>Review note<input name="note" maxLength={1000} /></label>
        <button type="submit" className="button primary" disabled={link.isPending}>Link company PDF</button>
      </form> : <p><Link to="/company?tab=documents" className="text-link">Open company documents</Link> to add supporting evidence.</p>}
      <div className="actions">
        <button className="button" onClick={() => setReviewing(!reviewing)}>Confirm manual review</button>
        {generate && <button className="button" onClick={generate}>Generate preparation task</button>}
      </div>
      {reviewing && <form className="form" onSubmit={event => {
        event.preventDefault()
        const values = new FormData(event.currentTarget)
        review.mutate({note: String(values.get('review') ?? ''), mandatory: String(values.get('mandatory') ?? '') || null,
          alternative_mode: String(values.get('alternative_mode') ?? '') || null}, {onSuccess: () => setReviewing(false)})
      }}>
        <label>Review rationale<textarea name="review" required maxLength={1000} rows={3} /></label>
        {item.mandatory === 'unknown' && <label>Confirmed mandatory status<select name="mandatory"><option value="">Keep unknown</option>
          <option value="mandatory">Mandatory</option><option value="optional">Optional</option></select></label>}
        {item.alternative_mode === 'unresolved' && <label>Document relationship<select name="alternative_mode"><option value="">Keep unresolved</option>
          <option value="any">Any one option is sufficient</option><option value="all">All listed documents are required</option></select></label>}
        <button className="button primary" type="submit" disabled={review.isPending}>Save review decision</button>
      </form>}
      {[link.error, unlink.error, review.error].filter(Boolean).map((error, index) => <Problem error={error} key={index} />)}
      {!!detail.data?.tasks.length && <div><h3>Preparation tasks</h3><ul>{detail.data.tasks.map(task => <li key={task.id}>
        <Link to="/checklist" className="text-link">{task.title}</Link> · {task.can_complete ? 'Can be completed' : label(task.status)}
      </li>)}</ul></div>}
      {!!detail.data?.decisions.length && <details><summary>Evidence and review history</summary><ul>{detail.data.decisions.map(decision =>
        <li key={decision.id}>{label(decision.action)} · {human(decision.created_at, true)} {decision.payload.note && `· ${decision.payload.note}`}</li>)}</ul></details>}
    </div>
  </Modal>
}
