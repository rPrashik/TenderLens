import { useEffect, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { ChevronLeft, ChevronRight, FileText, Minus, Plus, ScanLine, UploadCloud } from 'lucide-react'
import { Link, useLocation, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { request, useApi, useWrite } from './api'
import type { Change, DocumentRecord, Job, LocalHealth, Metadata, Run, Tender, Upload } from './api'
import { Badge, Empty, FilterTabs, human, label, Modal, PageHeading, Problem, Section, Skeleton, statusTone, TextLink, useToast } from './ui'
import { RegisterDialog } from './registration'

function UploadZone() {
  const input = useRef<HTMLInputElement>(null)
  const [drag, setDrag] = useState(false)
  const [invalid, setInvalid] = useState('')
  const upload = useWrite<Upload, FormData>('/documents')
  const navigate = useNavigate()
  const toast = useToast()
  function send(file?: File) {
    if (!file || upload.isPending) return
    if (!file.name.toLowerCase().endsWith('.pdf')) { setInvalid('Choose a PDF file.'); return }
    if (file.size > 50 * 1024 * 1024) { setInvalid('Choose a PDF under 50 MB.'); return }
    setInvalid('')
    const body = new FormData()
    body.append('file', file)
    upload.mutate(body, {onSuccess: result => {
      toast(result.duplicate ? 'Opened the existing copy of this PDF.' : 'PDF saved locally.')
      navigate(`/analyze/${result.id}`, {state: {upload: result}})
    }})
  }
  return <div className="panel stack panel-body">
    <div className={`drop-zone ${drag ? 'dragging' : ''}`}
      onDragOver={event => {event.preventDefault(); setDrag(true)}} onDragLeave={() => setDrag(false)}
      onDrop={event => {event.preventDefault(); setDrag(false); send(event.dataTransfer.files[0])}}>
      <span className="feed-icon"><UploadCloud size={24} /></span><h2>Drop a PDF here</h2><p className="muted">Tender notices and corrigenda · Up to 50 MB</p>
      <button className="button primary" type="button" disabled={upload.isPending} onClick={() => input.current?.click()}>
        {upload.isPending ? 'Reading document…' : 'Browse PDF files'}
      </button>
      <input hidden ref={input} type="file" accept="application/pdf,.pdf" aria-label="Choose PDF" onChange={event => {
        send(event.target.files?.[0]); event.target.value = ''
      }} />
    </div>
    {invalid && <Problem error={invalid} />}{upload.error && <Problem error={upload.error} />}
  </div>
}

function PdfPreview({doc, page, goPage}: {doc: DocumentRecord; page: number; goPage: (page: number) => void}) {
  const [zoom, setZoom] = useState(100)
  const [textMode, setTextMode] = useState(false)
  const [failedImage, setFailedImage] = useState(false)
  const text = useApi<{text: string}>(`/documents/${doc.id}/pages/${page}`, textMode || failedImage)
  return <Section title="Source document" className="pdf-panel" action={<a className="text-link" target="_blank" rel="noreferrer" href={`/api/documents/${doc.id}/pdf`}>Open PDF</a>}>
    <div className="toolbar pdf-toolbar">
      <button className="icon-button" aria-label="Previous PDF page" disabled={page <= 1} onClick={() => goPage(page - 1)}><ChevronLeft size={17} /></button>
      <span aria-live="polite">Page {page} of {doc.pages}</span>
      <button className="icon-button" aria-label="Next PDF page" disabled={page >= doc.pages} onClick={() => goPage(page + 1)}><ChevronRight size={17} /></button>
      <button className="icon-button" aria-label="Zoom out" disabled={zoom <= 70 || textMode} onClick={() => setZoom(zoom - 15)}><Minus size={15} /></button>
      <span>{zoom}%</span><button className="icon-button" aria-label="Zoom in" disabled={zoom >= 175 || textMode} onClick={() => setZoom(zoom + 15)}><Plus size={15} /></button>
      <button className="button" disabled={zoom === 100 || textMode} onClick={() => setZoom(100)}>Fit width</button>
      <button className="button" onClick={() => {setTextMode(!textMode); setFailedImage(false)}}>{textMode ? 'Page image' : 'Extracted text'}</button>
    </div>
    <div id="source-preview" className="pdf-viewport" tabIndex={0} role="region" aria-label="PDF page preview">
      {textMode || failedImage ? text.isPending ? <Skeleton /> : text.error ? <Problem error={text.error} /> :
        <pre>{text.data?.text.trim() || 'No selectable text on this page. It may be a scan.'}</pre> :
        <img src={`/api/documents/${doc.id}/pages/${page}/image`} alt={`PDF page ${page}: ${doc.original_filename}`}
             style={{width: `${zoom}%`}} onError={() => setFailedImage(true)} />}
    </div>
  </Section>
}

function SourceButton({page, goPage}: {page?: number | null; goPage: (page: number) => void}) {
  return page ? <button type="button" className="text-link" onClick={() => goPage(page)}><FileText size={14} />View page {page}</button> : null
}

function ExtractedChange({change, issues, goPage}: {change: Change; issues?: string[]; goPage: (page: number) => void}) {
  return <article className="extract-change">
    <div className="spread"><h3>{change.field_name || 'Unmapped change'}</h3>{change.scope && <Badge>{label(change.scope)}</Badge>}</div>
    <div className="mono muted">{change.canonical_field || 'Unmapped field'} · {label(change.change_type)}</div>
    <div className="comparison"><div><small>Previous</small><strong>{human(change.previous_value)}</strong></div><div><small>Revised</small><strong>{human(change.revised_value)}</strong></div></div>
    {issues?.map((issue, index) => <p className="review-note" key={index}>{issue}</p>)}
    {change.evidence_quote && <blockquote>{change.evidence_quote}</blockquote>}
    <SourceButton page={change.source_page} goPage={goPage} />
    {!!change.source_references?.length && <details><summary>All source references</summary>{change.source_references.map((item, index) => <div key={index}>
      <SourceButton page={item.page} goPage={goPage} /><small className="muted"> {label(item.method)} {item.headers.join(' · ')}</small><blockquote>{item.quote}</blockquote>
    </div>)}</details>}
  </article>
}

const metadataFields: [keyof Metadata, string][] = [
  ['tender_id', 'Tender ID'], ['tender_title', 'Tender title'], ['issuing_organization', 'Issuing organization'],
  ['document_date', 'Document date'], ['publication_date', 'Publication date'], ['pre_bid_meeting_date', 'Pre-bid meeting'],
  ['download_deadline', 'Download deadline'], ['bid_submission_deadline', 'Submission deadline'],
  ['technical_bid_opening', 'Technical bid opening'], ['financial_bid_opening', 'Financial bid opening'],
  ['bid_validity_period', 'Bid validity period'], ['contract_duration', 'Contract duration'],
]

function ResultView({doc, run, goPage, tab}: {doc: DocumentRecord; run: Run; goPage: (page: number) => void; tab: string}) {
  const [register, setRegister] = useState(false)
  const [accepting, setAccepting] = useState(false)
  const [link, setLink] = useState('')
  const tenders = useApi<Tender[]>('/tenders')
  const accept = useWrite<{changed: boolean}, undefined>(`/analysis/${doc.id}/runs/${run.id}/accept`)
  const connect = useWrite<{changed: boolean}, {tender_id: number}>(`/documents/${doc.id}/link`)
  const toast = useToast()
  const result = run.result
  const review = run.review_required && !run.accepted_at
  const classification = result.metadata.document_type
  const deadlineEvidence = result.metadata_evidence?.bid_submission_deadline
  const groups: {title: string; values: {change: Change; issues?: string[]}[]}[] = [
    {title: 'Verified submission changes', values: result.verified_changes.filter(row => row.canonical_field === 'submission_deadline').map(change => ({change, issues: undefined}))},
    {title: 'Verified unsupported changes', values: result.verified_changes.filter(row => row.canonical_field !== 'submission_deadline').map(change => ({change, issues: undefined}))},
    {title: 'Manual review', values: result.unverified_changes},
    {title: 'Historical references', values: result.historical_references.map(change => ({change, issues: undefined}))},
  ]
  return <div className="panel-body stack">
    {review && <div className="review-note"><div><strong>Corrected analysis awaiting acceptance</strong><p>Acceptance replaces outdated pending candidates. Application remains a separate decision.</p>
      <button className="button primary" disabled={classification !== 'corrigendum' || !result.verified_changes.length} onClick={() => setAccepting(true)}>Accept corrected analysis</button></div></div>}
    {tab === 'overview' && <>
      <div className="spread"><h2>Document overview</h2><Badge tone={statusTone(classification)}>{label(classification)}</Badge></div>
      <dl className="details">
        {metadataFields.filter(([field], index) => index < 4 || field === 'bid_submission_deadline' || result.metadata_evidence?.[field]).map(([field, title]) => {
          const evidence = result.metadata_evidence?.[field]
          const value = result.metadata[field]
          return <div className="detail-pair" key={field}><dt>{title}</dt><dd>
            <div>{value ? (/^\d{4}-\d\d-/.test(value) ? human(value) : value) : '—'} {evidence &&
              <Badge tone={evidence.status === 'verified' ? 'green' : evidence.status === 'missing' ? 'neutral' : 'amber'}>{label(evidence.status)}</Badge>}</div>
            {evidence?.review_reason && <small>{evidence.review_reason}</small>}
            {!!evidence?.candidates.length && <details><summary>{title} evidence</summary>
              {evidence.candidates.map((candidate, index) => <div key={index}>
                <SourceButton page={candidate.source_page} goPage={goPage} /> <small>{label(candidate.method)} · {candidate.normalized_value ?? candidate.original_value}</small>
                <blockquote>{candidate.evidence_quote}</blockquote>
              </div>)}
            </details>}
          </dd></div>
        })}
        <dt>Linked tender</dt><dd>{doc.linked_tender_id && doc.tender_id ? <TextLink to={`/tenders/${doc.tender_id}`}>{doc.linked_tender_id}</TextLink> : 'Unmatched'}</dd>
      </dl>
      {result.notices.map((notice, index) => <p className="review-note" key={index}>{notice}</p>)}
      {classification === 'tender' && !doc.linked_tender_id && !review && run.id === doc.latest_analysis_id &&
        <div><button className="button primary" onClick={() => setRegister(true)}>Review and register tender</button></div>}
      {classification === 'corrigendum' && !doc.linked_tender_id && !review &&
        <form className="form" onSubmit={event => {event.preventDefault(); if (link) connect.mutate({tender_id: Number(link)}, {onSuccess: () => toast('Corrigendum linked.')})}}>
          <label>Link to a registered tender<select value={link} onChange={event => setLink(event.target.value)}>
            <option value="">Select a tender</option>{tenders.data?.map(row => <option value={row.id} key={row.id}>{row.tender_id}</option>)}</select></label>
          <div><button className="button" disabled={!link || connect.isPending}>Confirm tender link</button></div>{connect.error && <Problem error={connect.error} />}
        </form>}
    </>}
    {tab === 'changes' && (groups.some(group => group.values.length) ? groups.filter(group => group.values.length).map(group => <section className="stack" key={group.title}>
      <h2>{group.title} <Badge>{group.values.length}</Badge></h2>
      {group.values.map(({change, issues}, index) => <ExtractedChange change={change} issues={issues} goPage={goPage} key={index} />)}
    </section>) : <Empty title="No extracted changes" description="This analysis did not produce amendment candidates." />)}
    {tab === 'evidence' && <>
      {result.classification?.evidence_quote && <div><h3>Classification evidence</h3><blockquote>{result.classification.evidence_quote}</blockquote>
        <SourceButton page={result.classification.source_page} goPage={goPage} /></div>}
      {groups.flatMap(group => group.values).filter(item => item.change.evidence_quote).map(({change, issues}, index) =>
        <ExtractedChange change={change} issues={issues} goPage={goPage} key={index} />)}
      {!result.classification?.evidence_quote && !groups.some(group => group.values.some(item => item.change.evidence_quote)) && <Empty title="No evidence citations" />}
    </>}
    {tab === 'technical' && <><h2>Processing diagnostics</h2>
      <details><summary>Model activity and timings</summary>
        <dl className="details">{Object.entries(result.diagnostics).map(([key, value]) => <div className="detail-pair" key={key}>
          <dt>{label(key)}</dt><dd className="mono">{key.endsWith('seconds') ? value.toFixed(3) : value}</dd></div>)}</dl>
      </details>
      <details><summary>Structured JSON</summary><pre className="json">{JSON.stringify(result, null, 2)}</pre></details>
      <a className="text-link" download={`analysis-${run.id}.json`} href={`data:application/json;charset=utf-8,${encodeURIComponent(JSON.stringify(result, null, 2))}`}>Download analysis JSON</a>
    </>}
    {register && <RegisterDialog key={run.id} open={register} onOpenChange={setRegister} metadata={result.metadata} analysisId={run.id}
      deadlineReview={deadlineEvidence?.review_reason || undefined} />}
    {accepting && <Modal open onOpenChange={setAccepting} title="Accept corrected analysis" description="Replace the obsolete pending candidates from this document with the reviewed result.">
      {accept.error && <Problem error={accept.error} />}
      <button className="button primary" disabled={accept.isPending} onClick={() => accept.mutate(undefined, {onSuccess: () => {setAccepting(false); toast('Corrected analysis accepted.')}})}>Confirm acceptance</button>
    </Modal>}
  </div>
}

function AnalysisWorkspace({id, demo = false}: {id: string; demo?: boolean}) {
  const details = useApi<DocumentRecord>(`/documents/${id}`)
  const runs = useApi<Run[]>(`/analysis/${id}/runs`)
  const [params, setParams] = useSearchParams()
  const [jobId, setJobId] = useState<string | null>(() => sessionStorage.getItem(`analysis-job-${id}`))
  const [runId, setRunId] = useState<number | null>(null)
  const [tab, setTab] = useState('overview')
  const cache = useQueryClient()
  const location = useLocation()
  const initialUpload = (location.state as {upload?: Upload} | null)?.upload
  const doc = details.data
  const start = useWrite<Job, {reprocess?: boolean; manual_type?: string}>(`/analysis/${id}/jobs`)
  const job = useQuery({queryKey: ['job', jobId], queryFn: () => request<Job>(`/analysis/jobs/${jobId}`), enabled: !!jobId,
    refetchInterval: query => ['running', 'queued'].includes(query.state.data?.status || '') ? 800 : false})
  const completed = job.data?.status === 'complete' ? job.data.analysis_id : null
  const jobFailure = job.data?.status === 'failed'
  const running = !!jobId && !job.error && (!job.data || job.data.status === 'running' || job.data.status === 'queued')
  const analysis = runs.data?.find(item => item.id === (runId || completed)) ?? runs.data?.[0]
  const page = Math.max(1, Math.min(doc?.pages || 1, Number(params.get('page')) || 1))
  function goPage(next: number) {
    const updated = new URLSearchParams(params)
    updated.set('page', String(next))
    setParams(updated, {replace: true})
    if (matchMedia('(max-width: 820px)').matches) {
      document.getElementById('source-preview')?.scrollIntoView({block: 'nearest'})
    }
  }
  function process(options: {reprocess?: boolean; manual_type?: string}) {
    start.mutate(options, {onSuccess: response => {
      setRunId(null)
      setJobId(response.id)
      sessionStorage.setItem(`analysis-job-${id}`, response.id)
    }})
  }
  useEffect(() => {
    if (completed || jobFailure || job.error) {
      sessionStorage.removeItem(`analysis-job-${id}`)
      if (completed) void cache.invalidateQueries({queryKey: ['api']})
    }
  }, [cache, completed, id, job.error, jobFailure])
  return <><PageHeading title="Analyze Document" subtitle={doc?.original_filename || 'Review a saved PDF and its extracted evidence.'}
    action={demo ? <Link className="button" to="/analyze">Sample analysis</Link> : <Link className="button" to="/analyze"><Plus size={15} />Replace PDF</Link>} />
    {details.isPending ? <Skeleton /> : details.error ? <Problem error={details.error} /> : doc &&
      <div className="stack"><div className="panel panel-body spread"><div className="actions">
        <FileText size={18} /><strong>{doc.original_filename}</strong><Badge>{doc.pages} pages</Badge>
        <Badge>{Math.max(1, Math.round(doc.size / 1024))} KB</Badge>{initialUpload?.duplicate && <Badge tone="blue">Duplicate upload</Badge>}
      </div>{!demo && <div className="actions">
        <button className="button primary" disabled={running || start.isPending} onClick={() => process({})}><ScanLine size={16} />Analyze with AI</button>
        {!!runs.data?.length && <button className="button" disabled={running || start.isPending} onClick={() => process({reprocess: true})}>Reprocess saved PDF</button>}
      </div>}</div>
      {(running || start.isPending) && <div className="panel panel-body analysis-progress">
        <div className="spread" role="status"><strong>{job.data?.stage || 'Starting local analysis…'}</strong>
          {job.data?.elapsed_seconds != null && <span className="mono muted">{Math.floor(job.data.elapsed_seconds)}s elapsed</span>}</div>
        {!!job.data?.total_batches && <div>
          <progress aria-label="Analysis batch progress" value={job.data.completed_batches} max={job.data.total_batches} />
          <small className="muted"> {job.data.completed_batches} of {job.data.total_batches} batches</small>
        </div>}
      </div>}
      {(start.error || job.error || jobFailure) && <Problem error={start.error || job.error || new Error(job.data?.error || 'Local analysis failed.')} />}
      <div className="analysis-grid">
        <PdfPreview key={doc.id} doc={doc} page={page} goPage={goPage} />
        <Section title="Analysis results" action={!!runs.data?.length && <select aria-label="Analysis run" value={analysis?.id || ''} onChange={event => setRunId(Number(event.target.value))}>
          {runs.data.map(run => <option key={run.id} value={run.id}>{human(run.analyzed_at, true)}{run.review_required ? ' · Correction' : ''}</option>)}
        </select>}>
          <div className="toolbar"><FilterTabs options={{overview: 'Overview', changes: 'Changes', evidence: 'Evidence', technical: 'Technical details'}} value={tab} onChange={setTab} /></div>
          {runs.isPending ? <Skeleton /> : runs.error ? <Problem error={runs.error} /> : analysis ?
            <ResultView key={analysis.id} doc={doc} run={analysis} tab={tab} goPage={goPage} /> :
            running || start.isPending ? <Skeleton /> :
            <Empty title={jobFailure || job.error || start.error ? 'Analysis needs attention' : 'Ready for local analysis'}
              description={jobFailure || job.error || start.error ? 'Check the error above, then select Analyze with AI to retry.' : 'Analyze this PDF to classify it and verify its evidence.'} />}
          {analysis?.classification === 'unknown' && <div className="panel-body actions">
            <button className="button" disabled={running || start.isPending} onClick={() => process({manual_type: 'tender', reprocess: analysis.review_required})}>Retry as tender</button>
            <button className="button" disabled={running || start.isPending} onClick={() => process({manual_type: 'corrigendum', reprocess: analysis.review_required})}>Retry as corrigendum</button>
          </div>}
          <details className="panel-body"><summary>Document details</summary><p className="mono break-anywhere">SHA-256 {doc.sha256}</p></details>
        </Section>
      </div></div>}
  </>
}

export function Analyze() {
  const {id} = useParams()
  const health = useApi<LocalHealth>('/health')
  if (health.isPending) return <><PageHeading title="Analyze Document" /><Skeleton /></>
  const demo = health.data?.demo
  return id ? <AnalysisWorkspace key={id} id={id} demo={demo} /> : <>
    <PageHeading title="Analyze Document" subtitle={demo ? 'Explore the fictional tender and its supporting evidence.' : 'Upload a tender or corrigendum to extract and review supporting evidence.'} />
    {demo ? <DemoAnalysis enabled={health.data?.model_ready === true} /> : <UploadZone />}
  </>
}

type SampleResult = {
  model: string; review_required: string[]
  evidence: Record<string, {value: string; quote: string; page: number}>
}

function DemoAnalysis({enabled}: {enabled: boolean}) {
  const analysis = useWrite<SampleResult, Record<string, never>>('/demo/analyze')
  return <Section title="Campus IT Support Services">
    <div className="panel-body stack">
      <div className="actions">
        <Link className="button primary" to="/analyze/1">Open saved analysis</Link>
        {enabled && <button className="button" disabled={analysis.isPending} onClick={() => analysis.mutate({})}>
          {analysis.isPending ? 'Analyzing sample…' : 'Analyze fictional sample with Groq'}
        </button>}
      </div>
      {analysis.isPending && <p role="status">Checking the extracted values against the fictional tender.</p>}
      {analysis.error && <Problem error={analysis.error} />}
      {analysis.data && <div className="stack" aria-live="polite">
        <p className="muted">{analysis.data.model}</p>
        {Object.entries(analysis.data.evidence).map(([field, evidence]) => <div key={field}>
          <strong>{label(field)}</strong><blockquote>{evidence.quote}</blockquote>
          <TextLink to={`/analyze/1?page=${evidence.page}`}>View page {evidence.page}</TextLink>
        </div>)}
        {analysis.data.review_required.length > 0 && <p className="review-note">
          Requires review · {analysis.data.review_required.map(label).join(', ')}
        </p>}
      </div>}
    </div>
  </Section>
}

export function Documents({tenderId}: {tenderId?: number}) {
  const docs = useApi<DocumentRecord[]>(`/documents${tenderId ? `?tender_id=${tenderId}` : ''}`)
  return <>{!tenderId && <PageHeading title="Document History" subtitle="Review saved PDFs, previous analyses and correction previews."
    action={<Link to="/analyze" className="button primary"><Plus size={16} />Upload PDF</Link>} />}
    <div className="panel">{docs.isPending ? <Skeleton /> : docs.error ? <Problem error={docs.error} /> : !docs.data?.length ?
      <Empty title="No saved PDFs" actions={<Link to="/analyze" className="button">Upload a PDF</Link>} /> :
      <div className="table-scroll" tabIndex={0} role="region" aria-label="Saved document history"><table>
        <thead><tr>{['Document','Classification','Uploaded','Analyses','Processing time','Linked tender','Actions'].map(title => <th key={title} scope="col">{title}</th>)}</tr></thead>
        <tbody>{docs.data.map(row => <tr key={row.id}><td><Link to={`/analyze/${row.id}`} className="tender-name">{row.original_filename}</Link></td>
          <td><Badge tone={statusTone(row.latest_classification)}>{label(row.latest_classification || 'not_analyzed')}</Badge></td>
          <td>{human(row.uploaded_at, true)}</td><td>{row.analysis_count}</td><td>{row.processing_seconds == null ? '—' : `${row.processing_seconds.toFixed(1)} s`}</td>
          <td className="mono">{row.linked_tender_id || '—'}</td><td><TextLink to={`/analyze/${row.id}`}>Open and reprocess</TextLink></td>
        </tr>)}</tbody></table></div>}
    </div>
  </>
}
