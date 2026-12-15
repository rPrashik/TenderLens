import { useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { useApi, useWrite } from './api'
import type { Tender } from './api'
import { CompanyPdf } from './company-evidence'
import { ReassessmentNotice } from './amendment-impact'
import type { Version } from './amendment-impact'
import { factName, present } from './company-data'
import type { CompanyFact, CompanyLink, Overview } from './company-data'
import { identityFields, sections } from './company-fields'
import { formatThreshold } from './threshold'
import { Badge, Citation, Empty, human, label, Modal, PageHeading, Problem, Section, Skeleton } from './ui'

type Extraction = {id: number; status: string; created_at: string; original_filename: string}
type Outcome = 'met' | 'not_met' | 'insufficient_information' | 'requires_review' | 'not_applicable'
type Result = Parameters<typeof formatThreshold>[0] & {
  criterion_id: string; criterion_name: string; category: string; mandatory_status: string
  outcome: Outcome; evidence_readiness: string; document_id: number; source_pages: number[]
  original_requirement: string; normalized_requirement: string; company_value: string | null
  explanation: string; missing: string[]; recommended_action: string; rule: string; rule_version: string
  reference_date: string | null; reference_basis: string | null; measurement_period?: string
  verification_status: string; clause_reference?: string
  amendment_source?: {amendment_id: number; filename: string} | null
  evidence_quotes: {page: number; quote: string; source: string}[]
  facts: CompanyFact[]; company_evidence: (CompanyLink & {verification_status: string; expiry_date: string | null})[]
  calculation: Record<string, string | number | boolean | null>[]
}
export type AssessmentSummary = {id: number; overall: string; created_at: string; eligibility_run_id: number}
type AssessmentRun = AssessmentSummary & {
  results: Result[]; counts: Record<Outcome, number>; evidence_gaps: number; outdated: boolean
  freshness_reasons: string[]; partial_coverage: boolean; unresolved_clauses: string[]
  reference_date: string | null; reference_basis: string; engine_version: string; source_filename: string
  groups: {reference: string; outcome: Outcome}[]
  requirement_versions?: Version[]
}

const tone = (value: string) => ['not_met', 'mandatory_requirements_not_met', 'expired'].includes(value) ? 'red' :
  ['met', 'verified', 'mandatory_requirements_met'].includes(value) ? 'green' :
    ['not_applicable', 'not_required'].includes(value) ? 'neutral' : 'amber'

export function Assessment({tenderId}: {tenderId?: number}) {
  const tenders = useApi<Tender[]>('/tenders', !tenderId)
  const [selected, setSelected] = useState('')
  const active = tenderId ?? Number(selected || tenders.data?.[0]?.id)
  return <>
    {!tenderId && <PageHeading title="Assessment" subtitle="Compare verified tender requirements with dated company facts." />}
    <div className="stack">
      {!tenderId && (tenders.isPending ? <Skeleton /> : tenders.error ? <Problem error={tenders.error} /> :
        !!tenders.data?.length && <div className="toolbar panel"><label className="assessment-control">Tender
          <select aria-label="Tender" value={active} onChange={event => setSelected(event.target.value)}>
            {tenders.data.map(row => <option key={row.id} value={row.id}>{row.tender_id} · {row.title || 'Untitled tender'}</option>)}
          </select></label></div>)}
      {active ? <TenderAssessment key={active} tenderId={active} /> :
        !tenders.isPending && !tenders.error && <Empty title="No registered tenders" actions={<Link to="/tenders" className="button">Registered tenders</Link>} />}
    </div>
  </>
}

function TenderAssessment({tenderId}: {tenderId: number}) {
  const root = `/assessments/tenders/${tenderId}`
  const company = useApi<Overview>('/company/overview')
  const extractions = useApi<Extraction[]>(`/eligibility/tenders/${tenderId}/runs`)
  const history = useApi<AssessmentSummary[]>(`${root}/runs`)
  const [extraction, setExtraction] = useState('')
  const [selectedRun, setSelectedRun] = useState('')
  const request = useRef<{id: string; extraction: number; force: boolean} | null>(null)
  const busy = useRef(false)
  const start = useWrite<{id: number}, {eligibility_run_id: number; request_id: string; force_reassessment: boolean}>(`${root}/runs`)
  const available = extractions.data?.filter(run => run.status !== 'failed') ?? []
  const chosen = Number(extraction || available[0]?.id)
  const runId = Number(selectedRun || history.data?.[0]?.id)
  const run = useApi<AssessmentRun>(`${root}/runs/${runId}`, !!runId)
  function submit(force: boolean) {
    if (!chosen || busy.current) return
    busy.current = true
    if (!request.current || request.current.extraction !== chosen || request.current.force !== force) {
      request.current = {id: crypto.randomUUID(), extraction: chosen, force}
    }
    start.mutate({eligibility_run_id: chosen, request_id: request.current.id, force_reassessment: force}, {
      onSuccess: value => {request.current = null; setSelectedRun(String(value.id))},
      onSettled: () => {busy.current = false},
    })
  }
  const identity = company.data?.identity
  const blocked = !chosen || !identity || start.isPending
  return <div className="stack">
    <ReassessmentNotice tenderId={tenderId} />
    <Section title="Assessment inputs">
      <div className="panel-body stack">
        {company.isPending ? <Skeleton /> : company.error ? <Problem error={company.error} /> :
          <div className="spread"><div><strong>{identity ? factName(identity) : 'Company profile required'}</strong>
            {identity && <p className="muted">{identity.demo ? 'Fictional company profile' : 'Company facts updated ' + human(company.data?.profile_updated_at, true)}</p>}
          </div><Link className="text-link" to="/company">Open company profile</Link></div>}
        {extractions.isPending ? <Skeleton /> : extractions.error ? <Problem error={extractions.error} /> : available.length ?
          <label className="assessment-control">Eligibility extraction run
            <select aria-label="Eligibility extraction run" value={chosen} onChange={event => setExtraction(event.target.value)}>
              {available.map(item => <option key={item.id} value={item.id}>{item.original_filename} · {label(item.status)} · {human(item.created_at, true)}</option>)}
            </select>
          </label> : <p className="muted">Extract eligibility criteria from the registered original tender first.</p>}
        {start.error && <Problem error={start.error} />}
        <div className="actions"><button className="button primary" disabled={blocked} onClick={() => submit(false)}>
          {start.isPending ? 'Running assessment…' : 'Run Assessment'}
        </button>{!!history.data?.length && <button className="button" disabled={blocked} onClick={() => submit(true)}>Save new assessment run</button>}</div>
      </div>
    </Section>
    {history.isPending ? <Skeleton /> : history.error ? <Problem error={history.error} /> : !runId ?
      <Empty title="No saved assessments" description="Choose a tender and extraction run to assess the current company facts." /> : <>
        <div className="toolbar panel"><label className="assessment-control">Assessment history
          <select aria-label="Assessment history" value={runId} onChange={event => setSelectedRun(event.target.value)}>
            {!history.data?.some(item => item.id === runId) && <option value={runId}>Loading assessment {runId}</option>}
            {history.data?.map(item => <option key={item.id} value={item.id}>#{item.id} · {human(item.created_at, true)} · {label(item.overall)}</option>)}
          </select></label></div>
        {run.isPending ? <Skeleton /> : run.error ? <Problem error={run.error} /> :
          run.data && <AssessmentResults key={run.data.id} run={run.data} />}
      </>}
  </div>
}

const companyTabs: Record<string, string> = {
  financial: 'financials', experience: 'projects', certification: 'certifications', legal: 'registrations',
  workforce: 'workforce', technical: 'capabilities', compliance: 'registrations',
}

function Threshold({row}: {row: Result}) {
  const value = formatThreshold(row)
  return <><span aria-hidden="true">{value.text}</span><span className="sr-only">{value.description}</span></>
}

export function AssessmentResults({run}: {run: AssessmentRun}) {
  const [selected, setSelected] = useState<Result>()
  const [filters, setFilters] = useState<Record<string, string>>({})
  const columns = {category: 'Category', mandatory_status: 'Mandatory status', outcome: 'Eligibility outcome', evidence_readiness: 'Evidence readiness'} as const
  const keys = Object.keys(columns) as (keyof typeof columns)[]
  const displayed = run.results.filter(row => keys.every(key => !filters[key] || row[key] === filters[key]))
  const mandatoryFailures = run.groups.filter(group => group.outcome === 'not_met')
  const gaps = run.results.filter(row => !['met', 'not_applicable'].includes(row.outcome) || !['verified', 'not_required'].includes(row.evidence_readiness))
  const metrics = [
    ['Applicable requirements', run.results.length - run.counts.not_applicable], ['Met', run.counts.met], ['Not met', run.counts.not_met],
    ['Missing information', run.counts.insufficient_information], ['Requires review', run.counts.requires_review], ['Evidence gaps', run.evidence_gaps],
  ]
  return <div className="stack">
    <Section title="Assessment summary" action={<Badge tone={tone(run.overall)}>{label(run.overall)}</Badge>}>
      <div className="panel-body stack">
        <div className="spread"><span>{run.reference_date ? human(run.reference_date) : 'Tender-wide reference date unresolved'} · {run.reference_basis}</span>
          <Badge tone={run.outdated ? 'amber' : 'green'}>{run.outdated ? 'Potentially outdated' : 'Current inputs'}</Badge></div>
        {run.outdated && <div className="review-note"><ul>{run.freshness_reasons.map(reason => <li key={reason}>{reason}</li>)}</ul></div>}
        {!!run.requirement_versions?.length && <p className="muted">Saved requirement revision #{run.requirement_versions.at(-1)?.id}</p>}
        {run.partial_coverage && <p role="status" className="review-note">Source coverage is incomplete. {run.unresolved_clauses.length} unresolved clauses are recorded for review.</p>}
        {!!mandatoryFailures.length && <div className="problem" role="status">
          <strong>Mandatory failures</strong><span>{mandatoryFailures.map(item => item.reference).join(', ')}</span>
        </div>}
        <div className="summary-grid">{metrics.map(([name, count]) => <div className="metric" key={name}>
          <span className="metric-top">{name}</span><strong>{count}</strong></div>)}</div>
      </div>
    </Section>
    <Section title="Criterion results">
      <div className="toolbar">{keys.map(key => <select key={key} aria-label={columns[key]} value={filters[key] || ''}
        onChange={event => setFilters(previous => ({...previous, [key]: event.target.value}))}>
        <option value="">{columns[key]}</option>
        {[...new Set(run.results.map(row => row[key]))].sort().map(value => <option key={value} value={value}>{label(value)}</option>)}</select>)}</div>
      {displayed.length ? <div className="table-scroll" role="region" tabIndex={0} aria-label="Assessment criterion results"><table>
        <thead><tr>{['Requirement', 'Required value', 'Company value', 'Eligibility outcome', 'Evidence readiness', 'Source', 'Details'].map(column =>
          <th key={column} scope="col">{column}</th>)}</tr></thead>
        <tbody>{displayed.map(row => <tr key={row.criterion_id}>
          <td>{row.criterion_name}<p className="muted">{row.criterion_id} · {label(row.mandatory_status)}</p></td>
          <td><Threshold row={row} /></td><td>{row.company_value ?? '—'}</td>
          <td><Badge tone={tone(row.outcome)}>{label(row.outcome)}</Badge></td>
          <td><Badge tone={tone(row.evidence_readiness)}>{label(row.evidence_readiness)}</Badge></td>
          <td>{row.source_pages.map(page => <div key={page}><Citation documentId={row.document_id} page={page} filename="Tender" /></div>)}</td>
          <td><button className="text-link" onClick={() => setSelected(row)} aria-label={`Explain ${row.criterion_name}`}>Explain</button></td>
        </tr>)}</tbody>
      </table></div> : <Empty title="No criteria match these filters" />}
    </Section>
    <Section title="Eligibility gaps">
      {gaps.length ? <ul className="panel-body stack">{gaps.map(row => <li key={row.criterion_id}>
        <button className="text-link" onClick={() => setSelected(row)}>{row.criterion_name}</button> · {label(row.outcome)} · {label(row.evidence_readiness)}
        {row.missing.length ? <p>{row.missing.join('; ')}</p> : null}
        {companyTabs[row.category] && <Link className="text-link" to={`/company?tab=${row.rule.startsWith('experience.') ? 'overview' : companyTabs[row.category]}`}>
          Open {row.rule.startsWith('experience.') ? 'company overview' : label(companyTabs[row.category])}</Link>}
      </li>)}</ul> : <Empty title="No gaps recorded in this assessment" />}
    </Section>
    {selected && <Explanation row={selected} filename={run.source_filename} onClose={() => setSelected(undefined)} />}
  </div>
}

function Explanation({row, filename, onClose}: {row: Result; filename: string; onClose: () => void}) {
  return <Modal open drawer title={row.criterion_name} description={`${row.criterion_id} · ${label(row.category)} · ${label(row.mandatory_status)}`}
    onOpenChange={open => {if (!open) onClose()}}>
    <div className="stack">
      <div className="actions"><Badge tone={tone(row.outcome)}>{label(row.outcome)}</Badge>
        <Badge tone={tone(row.evidence_readiness)}>{label(row.evidence_readiness)}</Badge></div>
      <p>{row.explanation}</p>
      <dl className="details"><dt>Required value</dt><dd><Threshold row={row} /></dd>
        <dt>Reference date</dt><dd>{row.reference_date ? human(row.reference_date) : 'Unresolved'}</dd>
        <dt>Period</dt><dd>{row.measurement_period || '—'}</dd>
        <dt>Basis</dt><dd>{row.reference_basis || '—'}</dd>
        <dt>Rule and version</dt><dd>{row.rule} · {row.rule_version}</dd></dl>
      <div><h3>Tender requirement</h3><p>{row.original_requirement || 'Open the source page to review the unresolved clause.'}</p>
        {row.normalized_requirement && <p>{row.normalized_requirement}</p>}
        {row.source_pages.map(page => <div key={page}><Citation documentId={row.document_id} page={page} filename={row.amendment_source?.filename || filename} /></div>)}
        {row.amendment_source && <Link className="text-link" to={`/amendments/${row.amendment_source.amendment_id}`}>View source amendment</Link>}
        {row.evidence_quotes.map((quote, index) => <blockquote key={index}>Page {quote.page} · {quote.quote}</blockquote>)}</div>
      <div><h3>Company facts used</h3>
        {row.facts.length ? row.facts.map(fact => {
          const fields = fact.kind === 'identity' ? identityFields : sections[fact.kind].fields
          return <details key={fact.id}><summary>{factName(fact)} · {label(fact.kind)}</summary>
            <dl className="details">{fields.filter(field => fact.data[field.key] != null || field.key === 'registration_number').map(field =>
              <div key={field.key} className="detail-pair"><dt>{field.label}</dt><dd>
                {present(fact.data[field.key === 'registration_number' ? 'masked_registration_number' : field.key], field.type, fact.data.currency)}
              </dd></div>)}</dl></details>
        }) : <p>No company fact establishes this result.</p>}</div>
      {!!row.calculation.length && <div><h3>Calculation and exclusions</h3><ul className="stack">{row.calculation.map((entry, index) => <li key={index}>
        <dl className="details">{Object.entries(entry).map(([key, value]) => <div className="detail-pair" key={key}><dt>{label(key)}</dt>
          <dd>{value === null ? 'Missing' : typeof value === 'boolean' ? value ? 'Yes' : 'No' : String(value)}</dd></div>)}</dl>
      </li>)}</ul></div>}
      <div><h3>Company evidence</h3>
        {row.company_evidence.length ? <ul>{row.company_evidence.map(link => <li key={link.id}>
          <CompanyPdf id={link.document_id} page={link.source_page}>{link.original_filename + (link.source_page ? ` · Page ${link.source_page}` : '')}</CompanyPdf>
          {' '}<Badge tone={tone(link.verification_status)}>{label(link.verification_status)}</Badge>
          {link.expiry_date && <p className="muted">Expires {human(link.expiry_date)}</p>}
        </li>)}</ul> : <p>No linked company evidence.</p>}</div>
      {!!row.missing.length && <div><h3>Missing information</h3><ul>{row.missing.map(item => <li key={item}>{item}</li>)}</ul></div>}
      <div><h3>Recommended action</h3><p>{row.recommended_action}</p></div>
    </div>
  </Modal>
}
