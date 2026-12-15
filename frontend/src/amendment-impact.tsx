import { useEffect, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { request, useApi, useWrite } from './api'
import { CompanyPdf } from './company-evidence'
import { Badge, Citation, human, label, Problem, Skeleton } from './ui'

export type Effect = {
  domain: string; requirement_id: string; name: string; mandatory: boolean; impact: string
  previous_outcome: string | null; revised_outcome: string | null; previous_wording: string | null; revised_wording: string | null
  company_value: string | null; company_evidence: {id?: number; document_id?: number; original_filename?: string; name?: string; source_page?: number | null}[]
  reference_date: string | null; action?: string
}
export type Impact = {
  amendment_id: number; domain: string; category?: string; operation?: string; outcome: string; reason: string
  preview_token: string | null; previous_wording?: string | null; revised_wording?: string | null
  effective_date?: string | null; clause?: string | null; revised_clause?: string | null; tender_id?: number | null
  document_id: number; source_page: number; evidence_quote: string; filename: string
  matches: {id: string; clause?: string; wording: string}[]; effects: Effect[]; assessment_notes: string[]
  changes: {domain: string; before: unknown; after: unknown}[]
}
type Reassessment = {
  id: number; amendment_id: number; status: 'pending' | 'complete' | 'failed'; attempts: number; error: string | null
  assessment_id: number | null; readiness_id: number | null
  comparison: {effects: Effect[]; newer_amendments: boolean} | null
}
export type Version = {id: number; domain: string; amendment_id: number; operation: string}

function outcomeTone(outcome: string | null) {
  if (outcome === 'met' || outcome === 'ready') return 'green'
  if (outcome === 'not_met' || outcome === 'expired') return 'red'
  if (outcome === 'not_applicable' || outcome === null) return 'neutral'
  return 'amber'
}

export function ImpactEffects({effects}: {effects: Effect[]}) {
  return <div className="stack">{effects.map(effect => <article className="panel panel-body stack" key={`${effect.domain}-${effect.requirement_id}`}>
    <div className="spread"><strong>{effect.name}</strong>
      <Badge tone={effect.mandatory && effect.impact === 'previously_met_now_not_met' ? 'red' : 'amber'}>{label(effect.impact)}</Badge></div>
    {effect.mandatory && effect.impact === 'previously_met_now_not_met' &&
      <p className="problem" role="status">The company would lose a mandatory qualification.</p>}
    <div className="comparison">
      <div><small>Existing requirement</small><p>{effect.previous_wording || 'No previous requirement'}</p>
        <Badge tone={outcomeTone(effect.previous_outcome)}>{label(effect.previous_outcome)}</Badge></div>
      <div><small>Revised requirement</small><p>{effect.revised_wording || 'Requirement withdrawn'}</p>
        <Badge tone={outcomeTone(effect.revised_outcome)}>{label(effect.revised_outcome)}</Badge></div>
    </div>
    {effect.company_value && <p>Recorded company value · {effect.company_value}</p>}
    {effect.reference_date && <p className="muted">Applicable cutoff · {human(effect.reference_date)}</p>}
    <p>{effect.action}</p>
    {!!effect.company_evidence.length && <ul>{effect.company_evidence.map((ref, index) => {
      const identifier = ref.document_id ?? ref.id
      return identifier ? <li key={index}><CompanyPdf id={identifier} page={ref.source_page}>
        {ref.original_filename ?? ref.name ?? 'Company evidence'}</CompanyPdf></li> : null
    })}</ul>}
  </article>)}</div>
}

export function ImpactPanel({amendmentId, data, pending}: {amendmentId: number; data: Impact; pending: boolean}) {
  const [target, setTarget] = useState('')
  const match = useWrite<{changed: boolean}, {target_id: string}>(`/amendments/${amendmentId}/match`)
  return <div className="stack">
    <div className="spread"><strong>{label(data.category || data.domain)} · {label(data.operation)}</strong>
      <Badge tone={data.outcome === 'ready_to_apply' ? 'green' : 'amber'}>{label(data.outcome)}</Badge></div>
    <p>{data.reason}</p>
    <div className="comparison"><div><small>Existing wording or value</small><p>{data.previous_wording || '—'}</p></div>
      <div><small>Proposed wording or value</small><p>{data.revised_wording || '—'}</p></div></div>
    {data.clause && <p>Clause {data.clause}{data.revised_clause && ` → ${data.revised_clause}`}</p>}
    {data.effective_date && <p>Effective date · {human(data.effective_date)}</p>}
    <Citation documentId={data.document_id} page={data.source_page} filename={data.filename} />
    {data.evidence_quote && <blockquote>{data.evidence_quote}</blockquote>}
    {pending && data.matches.length > 1 && <div className="actions">
      <label className="assessment-control">Target requirement<select value={target} onChange={event => setTarget(event.target.value)} aria-label="Target requirement">
        <option value="">Choose from verified candidates</option>
        {data.matches.map(item => <option value={item.id} key={item.id}>{item.clause || item.id} · {item.wording}</option>)}
      </select></label>
      <button className="button" disabled={!target || match.isPending} onClick={() => match.mutate({target_id: target})}>Confirm requirement match</button>
    </div>}
    {match.error && <Problem error={match.error} />}
    {!!data.effects.length && <ImpactEffects effects={data.effects} />}
    {data.assessment_notes?.map(note => <p className="muted" key={note}>{note}</p>)}
    {data.tender_id && <div className="actions">
      <Link className="text-link" to={`/tenders/${data.tender_id}?tab=assessment`}>Eligibility assessment</Link>
      <Link className="text-link" to={`/tenders/${data.tender_id}?tab=readiness`}>Submission readiness</Link>
      <Link className="text-link" to={`/tenders/${data.tender_id}?tab=checklist`}>Preparation tasks</Link>
    </div>}
  </div>
}

function ReassessmentRow({row}: {row: Reassessment}) {
  const retry = useWrite<{changed: boolean}, undefined>(`/amendments/${row.amendment_id}/reassessment/retry`)
  return <div className="stack">
    <div className="actions"><Link className="text-link" to={`/amendments/${row.amendment_id}`}>Amendment #{row.amendment_id}</Link>
      <Badge tone={row.status === 'complete' ? 'green' : 'amber'}>{label(row.status)}</Badge>
      {row.status === 'failed' && <button className="button" disabled={retry.isPending} onClick={() => retry.mutate(undefined)}>Retry reassessment</button>}</div>
    {row.status === 'pending' && <p role="status">Deterministic reassessment pending</p>}
    {row.error && <p role="status" className="review-note">{row.error}</p>}{retry.error && <Problem error={retry.error} />}
    {!!row.comparison?.effects.length && <details><summary>Changes since the prior assessment</summary><ImpactEffects effects={row.comparison.effects} /></details>}
  </div>
}

export function ReassessmentNotice({tenderId}: {tenderId: number}) {
  const path = `/tenders/${tenderId}/reassessments`
  const cache = useQueryClient()
  const runs = useQuery({queryKey: ['api', path], queryFn: () => request<Reassessment[]>(path),
    refetchInterval: query => query.state.data?.some(item => item.status === 'pending') ? 900 : false})
  const versions = useApi<(Version & {effective: boolean})[]>(`/tenders/${tenderId}/requirement-versions`)
  const newest = runs.data?.[0]
  const status = newest?.status
  const completed = newest?.id
  useEffect(() => {
    if (status !== 'complete' || !completed) return
    void cache.invalidateQueries({predicate: query => typeof query.queryKey[1] === 'string' &&
      (/^\/(?:assessments|document-readiness)\/tenders\//.test(query.queryKey[1]))})
  }, [cache, completed, status])
  if (!newest && !versions.data?.length) return null
  return <section className="panel panel-body stack" aria-label="Effective requirements and reassessment">
    <div className="spread"><strong>Effective requirements</strong>
      {versions.data?.[0] && <Badge>Revision #{versions.data.at(-1)?.id}</Badge>}</div>
    {newest && <ReassessmentRow row={newest} />}
    {!!versions.data?.length && <details><summary>Requirement version history</summary><ul>
      {[...versions.data].reverse().map(row => <li key={row.id}><Link to={`/amendments/${row.amendment_id}`}>Version #{row.id}</Link>
        {' '}· {label(row.domain)} · {label(row.operation)} · {row.effective ? 'Effective' : 'Superseded'}</li>)}
    </ul></details>}
    {!!runs.data?.length && runs.data.length > 1 && <details><summary>Earlier reassessments</summary>
      {runs.data.slice(1).map(row => <ReassessmentRow row={row} key={row.id} />)}</details>}
  </section>
}

export function AmendmentReassessment({amendmentId}: {amendmentId: number}) {
  const path = `/amendments/${amendmentId}/reassessment`
  const query = useQuery({queryKey: ['api', path], queryFn: () => request<Reassessment | null>(path),
    refetchInterval: q => q.state.data?.status === 'pending' ? 900 : false})
  return query.isPending ? <Skeleton /> : query.error ? <Problem error={query.error} /> :
    query.data ? <ReassessmentRow row={query.data} /> : null
}
