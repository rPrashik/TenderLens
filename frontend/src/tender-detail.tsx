import { useParams } from 'react-router-dom'
import { Copy } from 'lucide-react'
import { useApi } from './api'
import type { Tender } from './api'
import { FilterTabs, human, PageHeading, Problem, Section, Skeleton, TextLink, useFilter, useToast } from './ui'
import { Deadline } from './tenders'
import { Amendments, Checklist, History } from './workflows'
import { Documents } from './analysis'
import { Eligibility } from './eligibility'
import { Assessment } from './assessment'
import { DocumentReadiness } from './readiness'

export function TenderDetails() {
  const {id} = useParams()
  const row = useApi<Tender>(`/tenders/${id}`)
  const [tab, setTab] = useFilter('overview', 'tab')
  const toast = useToast()
  if (row.isPending) return <Skeleton />
  if (row.error || !row.data) return <Problem error={row.error} />
  const tender = row.data
  return <><PageHeading title={tender.title || 'Untitled tender'} subtitle={tender.tender_id} action={<TextLink to="/watchlist">Watchlist</TextLink>} />
    <div className="stack"><FilterTabs options={{overview: 'Overview', documents: 'Documents', eligibility: 'Eligibility', assessment: 'Assessment', readiness: 'Submission Readiness', amendments: 'Amendments', checklist: 'Checklist', history: 'History'}} value={tab} onChange={setTab} />
      {tab === 'overview' && <Section title="Tender details"><dl className="details panel-body">
        <dt>Tender ID</dt><dd className="actions mono">{tender.tender_id}
          <button type="button" className="icon-button" title="Copy tender ID" aria-label="Copy tender ID" onClick={async () => {
            try {
              await navigator.clipboard.writeText(tender.tender_id)
              toast('Tender ID copied.')
            } catch {
              toast('Could not access the clipboard. Select the tender ID to copy it.')
            }
          }}><Copy size={14} /></button></dd><dt>Organization</dt><dd>{tender.issuing_organization || '—'}</dd>
        <dt>Submission deadline</dt><dd><Deadline row={tender} /></dd><dt>Registration</dt><dd>{tender.registration_source === 'manual' ? 'Manually entered' : 'Reviewed AI extraction'}</dd>
        <dt>Last updated</dt><dd>{human(tender.updated_at, true)}</dd>
      </dl></Section>}
      {tab === 'documents' && <Documents tenderId={tender.id} />}
      {tab === 'eligibility' && <Eligibility tenderId={tender.id} />}
      {tab === 'assessment' && <Assessment tenderId={tender.id} />}
      {tab === 'readiness' && <DocumentReadiness tenderId={tender.id} />}
      {tab === 'amendments' && <Amendments tenderId={tender.id} />}
      {tab === 'checklist' && <Checklist tenderId={tender.id} />}
      {tab === 'history' && <History tenderId={tender.id} />}
    </div>
  </>
}
