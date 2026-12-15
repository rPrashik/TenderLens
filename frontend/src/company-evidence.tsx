import { useState } from 'react'
import type { FormEvent } from 'react'
import { useApi, useWrite } from './api'
import { CompanyConfirmation, CompanyEditor } from './company-editor'
import { evidenceFields } from './company-fields'
import type { CompanyDocument, CompanyFact, CompanyLink, Revision } from './company-data'
import { factName, present } from './company-data'
import { Badge, Empty, human, label, Modal, Problem, Section, Skeleton, useToast } from './ui'

export function CompanyPdf({id, page, children}: {id: number; page?: number | null; children: string}) {
  return <a className="text-link" target="_blank" rel="noreferrer"
    href={`/api/company/documents/${id}/pdf${page ? '#page=' + page : ''}`}>{children}</a>
}

export function CompanyHistory({query}: {query: string}) {
  const revisions = useApi<Revision[]>(`/company/history?${query}`)
  return <details><summary>Change history</summary>
    {revisions.isPending ? <Skeleton /> : revisions.error ? <Problem error={revisions.error} /> :
      <ul>{revisions.data?.map(row => <li key={row.id}>{label(row.action)} · {human(row.changed_at, true)}</li>)}</ul>}
  </details>
}

export function FactEvidence({id}: {id: number}) {
  const links = useApi<CompanyLink[]>(`/company/evidence-links?fact_id=${id}`)
  return <div className="stack"><h3>Supporting PDFs</h3>
    {links.isPending ? <Skeleton /> : links.error ? <Problem error={links.error} /> : links.data?.length ?
      <ul>{links.data.map(link => <li key={link.id}>
        <CompanyPdf id={link.document_id} page={link.source_page}>
          {link.original_filename + (link.source_page ? ' · page ' + link.source_page : '')}
        </CompanyPdf>{link.document_archived_at && <Badge>Archived</Badge>}{link.note && <p>{link.note}</p>}
      </li>)}</ul> : <p className="muted">Link supporting PDFs from the Documents tab.</p>}
    <CompanyHistory query={`fact_id=${id}`} />
  </div>
}

export function UploadEvidence({close}: {close: () => void}) {
  const upload = useWrite<CompanyDocument, FormData>('/company/documents')
  const toast = useToast()
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    upload.mutate(new FormData(event.currentTarget), {onSuccess: result => {
      toast(result.duplicate ? 'This PDF is already saved in company evidence.' : 'Company PDF uploaded. Review status is unverified.')
      close()
    }})
  }
  return <Modal open title="Upload supporting PDF" description="Upload the original evidence file and choose its category." onOpenChange={open => {if (!open) close()}}>
    <form className="form" onSubmit={submit}>
      <label>PDF file<input type="file" name="file" accept=".pdf,application/pdf" required /></label>
      <label>Document category<input name="category" placeholder="For example, work order" required /></label>
      {upload.error && <Problem error={upload.error} />}
      <button type="submit" className="button primary" disabled={upload.isPending}>Upload PDF</button>
    </form>
  </Modal>
}

function EvidenceDetail({doc, close}: {doc: CompanyDocument; close: () => void}) {
  const facts = useApi<CompanyFact[]>('/company/facts')
  const links = useApi<CompanyLink[]>(`/company/evidence-links?document_id=${doc.id}`)
  const attach = useWrite<CompanyLink, {fact_id: number; source_page: number | null; note: string | null}>(`/company/documents/${doc.id}/links`)
  const [remove, setRemove] = useState<CompanyLink>()
  const detach = useWrite<CompanyLink, undefined>(`/company/documents/${doc.id}/links/${remove?.id}/archive`)
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = event.currentTarget
    const values = new FormData(form)
    attach.mutate({fact_id: Number(values.get('fact')), source_page: Number(values.get('page')) || null,
      note: String(values.get('note')).trim() || null}, {onSuccess: () => form.reset()})
  }
  return <Modal open drawer title={doc.original_filename} description="Company evidence details and related facts." onOpenChange={open => {if (!open) close()}}>
    <div className="stack">
      <CompanyPdf id={doc.id}>Open supporting PDF</CompanyPdf>
      <dl className="details">
        {evidenceFields.map(field => <div className="detail-pair" key={field.key}>
          <dt>{field.label}</dt><dd>{present(doc[field.key as keyof CompanyDocument] as string | null, field.type)}</dd>
        </div>)}
        <div className="detail-pair"><dt>SHA-256</dt><dd className="mono">{doc.sha256}</dd></div>
      </dl>
      <h3>Related company facts</h3>
      {links.isPending ? <Skeleton /> : links.error ? <Problem error={links.error} /> :
        links.data?.length ? <ul>{links.data.map(link => {
          const fact = facts.data?.find(item => item.id === link.fact_id)
          return <li key={link.id}>
            {fact ? factName(fact) : `Record ${link.fact_id}`}{link.fact_archived_at && <Badge>Archived</Badge>}
            {link.source_page && <> · <CompanyPdf id={doc.id} page={link.source_page}>{`Page ${link.source_page}`}</CompanyPdf></>}
            {link.note && <p>{link.note}</p>}
            <button className="button" onClick={() => setRemove(link)}>Remove link</button>
          </li>
        })}</ul> : <p className="muted">No related facts linked.</p>}
      {remove && <div className="review-note"><p>Remove this evidence link? Its history will be retained.</p>
        {detach.error && <Problem error={detach.error} />}
        <button className="button" onClick={() => setRemove(undefined)}>Cancel</button>{' '}
        <button className="button" disabled={detach.isPending} onClick={() => detach.mutate(undefined, {onSuccess: () => setRemove(undefined)})}>Confirm remove link</button>
      </div>}
      {!doc.archived_at && (facts.isPending ? <Skeleton /> : facts.error ? <Problem error={facts.error} /> :
        <form className="form" onSubmit={submit}>
          <label>Related company fact<select name="fact" required defaultValue="">
            <option value="">Select a company fact</option>{facts.data?.map(fact =>
              <option key={fact.id} value={fact.id}>{label(fact.kind)} · {factName(fact)}</option>)}
          </select></label>
          <label>Source page (optional)<input name="page" type="number" min="1" max={doc.page_count} step="1" /></label>
          <label>Link note (optional)<input name="note" maxLength={500} /></label>
          {attach.error && <Problem error={attach.error} />}
          <button className="button primary" type="submit" disabled={attach.isPending}>Attach evidence</button>
        </form>)}
      <CompanyHistory query={`document_id=${doc.id}`} />
    </div>
  </Modal>
}

export function CompanyDocuments() {
  const [showArchived, setShowArchived] = useState(false)
  const [search, setSearch] = useState('')
  const [dialog, setDialog] = useState<{mode: 'upload'} | {mode: 'view' | 'edit' | 'archive'; doc: CompanyDocument}>()
  const documents = useApi<CompanyDocument[]>(`/company/documents?include_archived=${showArchived}`)
  const results = documents.data?.filter(doc => `${doc.original_filename} ${doc.category}`.toLowerCase().includes(search.trim().toLowerCase()))
  const close = () => setDialog(undefined)
  return <Section title="Supporting documents" action={<button className="button primary" onClick={() => setDialog({mode: 'upload'})}>Upload PDF</button>}>
    <div className="toolbar">
      <input aria-label="Search supporting documents" placeholder="Search filename or category" value={search} onChange={event => setSearch(event.target.value)} />
      <label><input type="checkbox" checked={showArchived} onChange={event => setShowArchived(event.target.checked)} /> Include archived</label>
    </div>
    {documents.isPending ? <Skeleton /> : documents.error ? <Problem error={documents.error} /> : results?.length ?
      <div className="table-scroll" role="region" tabIndex={0} aria-label="Supporting documents"><table>
        <thead><tr>{['Filename', 'Category', 'Uploaded', 'Review status', 'Actions'].map(title => <th key={title} scope="col">{title}</th>)}</tr></thead>
        <tbody>{results.map(doc => <tr key={doc.id}>
          <td><button className="text-link" onClick={() => setDialog({mode: 'view', doc})}>{doc.original_filename}</button>
            {doc.archived_at && <Badge>Archived</Badge>}</td><td>{doc.category}</td>
          <td>{human(doc.uploaded_at, true)}</td><td><Badge>{label(doc.verification_status)}</Badge></td>
          <td><div className="actions">{!doc.archived_at && <>
            <button className="button" onClick={() => setDialog({mode: 'edit', doc})}>Edit</button>
            <button className="button" onClick={() => setDialog({mode: 'archive', doc})}>Archive</button>
          </>}</div></td>
        </tr>)}</tbody>
      </table></div> : <Empty title={search ? 'No matching documents' : 'No supporting PDFs'} description="Upload an original PDF to link it to company facts." />}
    {dialog?.mode === 'upload' && <UploadEvidence close={close} />}
    {dialog?.mode === 'view' && <EvidenceDetail doc={dialog.doc} close={close} />}
    {dialog?.mode === 'edit' && <CompanyEditor title="Edit supporting PDF" fields={evidenceFields}
      initial={Object.fromEntries(evidenceFields.map(field => [field.key, String(dialog.doc[field.key as keyof CompanyDocument] ?? '')]))}
      path={`/company/documents/${dialog.doc.id}`} close={close} />}
    {dialog?.mode === 'archive' && <CompanyConfirmation title="Archive supporting PDF" description="The file, links, and change history remain available."
      path={`/company/documents/${dialog.doc.id}/archive`} close={close} />}
  </Section>
}
