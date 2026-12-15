import { useState } from 'react'
import { useApi } from './api'
import { CompanyConfirmation, CompanyEditor } from './company-editor'
import { identityFields, sections } from './company-fields'
import type { Field, Kind } from './company-fields'
import { CompanyDocuments, FactEvidence } from './company-evidence'
import { factName, present } from './company-data'
import type { CompanyFact, Overview } from './company-data'
import { companyMoney, turnoverChange } from './company-format'
import { Badge, Empty, FilterTabs, human, label, Modal, PageHeading, Problem, Section, Skeleton, useFilter } from './ui'

const tabs = {
  overview: 'Overview', financials: 'Financials', certifications: 'Certifications', projects: 'Projects',
  workforce: 'Workforce', registrations: 'Registrations', capabilities: 'Capabilities', documents: 'Documents',
}

export function CompanyProfile() {
  const [tab, setTab] = useFilter('overview', 'tab')
  const [dialog, setDialog] = useState<'edit' | 'demo'>()
  const profile = useApi<Overview>('/company/overview')
  const identity = profile.data?.identity
  const current = tab in tabs ? tab : 'overview'
  const close = () => setDialog(undefined)
  return <>
    <PageHeading title="Company Profile" subtitle="Manage the company facts and evidence used by your bid team."
      action={identity ? <button className="button primary" onClick={() => setDialog('edit')}>Edit company information</button> : undefined} />
    {profile.isPending ? <Skeleton /> : profile.error ? <Problem error={profile.error} /> : !identity ?
      <Section title="Company workspace">
        <Empty title="Create your company profile" description="Set up the company identity before adding records or supporting PDFs."
          actions={<><button className="button primary" onClick={() => setDialog('edit')}>Create profile</button>
            <button className="button" onClick={() => setDialog('demo')}>Load fictional demo</button></>} />
      </Section> : <div className="stack">
        {!!identity.demo && <div className="review-note"><strong>Fictional demo · Nexora IT Services</strong><p>Imported demo records are labeled fictional in this workspace.</p></div>}
        <FilterTabs options={tabs} value={current} onChange={setTab} />
        {current === 'overview' && profile.data && <ProfileOverview profile={profile.data} identity={identity} />}
        {current === 'documents' && <CompanyDocuments />}
        {current in sections && <CompanyRecords key={current} kind={current as Kind} />}
        {current === 'registrations' && <CompanyRecords kind="declarations" />}
        {current === 'capabilities' && <CompanyRecords kind="service-centers" />}
      </div>}
    {dialog === 'edit' && <CompanyEditor title={identity ? 'Edit company information' : 'Create company profile'}
      fields={identityFields} initial={identity?.data} path="/company/profile" close={close} />}
    {dialog === 'demo' && <CompanyConfirmation title="Load fictional demo"
      description="Import the fictional Nexora IT Services profile into this empty workspace. The company slot will be occupied after import."
      path="/company/demo" close={close} />}
  </>
}

function FactDetails({record, fields}: {record: CompanyFact; fields: Field[]}) {
  return <dl className="details">{fields.map(field => <div className="detail-pair" key={field.key}>
    <dt>{field.label}</dt>
    <dd>{present(record.data[field.key === 'registration_number' ? 'masked_registration_number' : field.key], field.type, record.data.currency)}</dd>
  </div>)}</dl>
}

function ProfileOverview({profile, identity}: {profile: Overview; identity: CompanyFact}) {
  const turnover = profile.latest_turnover?.data
  const workforce = profile.latest_workforce?.data
  const metrics = [
    ['Company age', profile.incorporation_age == null ? 'Missing' : `${profile.incorporation_age} years`,
      profile.operating_age == null ? 'Business commencement date missing' : `${profile.operating_age} years since business commenced`],
    ['Latest annual turnover', present(turnover?.total_turnover, 'money', turnover?.currency), turnover?.financial_year ?? 'No annual turnover recorded'],
    ['Latest total workforce', present(workforce?.employee_count), workforce ? human(String(workforce.effective_date)) : 'No total workforce snapshot'],
    ['Completed projects', profile.completed_projects, 'Recorded projects'],
    ['Active certifications', profile.active_certifications, 'Credentials with known, current dates'],
  ]
  return <div className="stack">
    <Section title={factName(identity)} action={<Badge>Profile updated {human(profile.profile_updated_at ?? identity.updated_at, true)}</Badge>}>
      <div className="panel-body stack"><FactDetails record={identity} fields={identityFields} /><FactEvidence id={identity.id} /></div>
    </Section>
    <div className="summary-grid">{metrics.map(([title, value, detail]) => <article key={String(title)} className="panel metric">
      <span className="metric-top">{title}</span><strong>{value}</strong><small>{detail}</small>
    </article>)}</div>
    <Section title="Expiring credentials">
      {profile.expiring_credentials.length ? <ul className="panel-body">{profile.expiring_credentials.map(item =>
        <li key={item.id}>{item.name} · {human(item.expiry_date)}</li>)}</ul> :
        <Empty title="No recorded credentials expiring within 90 days" />}
    </Section>
    <Section title="Profile completeness">
      <ul className="panel-body company-checklist">{profile.checklist.map(item => <li key={item.label}>
        <span>{item.label}</span><Badge tone={item.present ? 'green' : 'amber'}>{item.present ? 'On file' : 'Missing'}</Badge>
      </li>)}</ul>
    </Section>
  </div>
}

function FinancialTrend({records}: {records: CompanyFact[]}) {
  const reported = records.filter(row => !row.archived_at && row.data.total_turnover != null)
    .sort((a, b) => String(a.data.period_end).localeCompare(String(b.data.period_end)))
  const comparable = reported.filter(row => reported.filter(other => other.data.currency === row.data.currency).length > 1)
  if (!comparable.length) return null
  return <Section title="Annual turnover trend">
    <div className="table-scroll" role="region" tabIndex={0} aria-label="Annual turnover trend"><table>
      <thead><tr><th scope="col">Financial year</th><th scope="col">Reported turnover</th><th scope="col">Change from previous recorded period</th></tr></thead>
      <tbody>{comparable.map((row, index) => {
        const currency = String(row.data.currency)
        const previous = comparable.slice(0, index).reverse().find(item => item.data.currency === currency)
        const current = String(row.data.total_turnover)
        return <tr key={row.id}><td>{row.data.financial_year}</td><td>{companyMoney(current, currency)}</td>
          <td>{previous ? `${companyMoney(turnoverChange(String(previous.data.total_turnover), current), currency)} vs ${previous.data.financial_year}` : 'First recorded period'}</td></tr>
      })}</tbody>
    </table></div>
  </Section>
}

const specialColumns: Record<string, string> = {
  validity: 'Current validity', masked_registration_number: 'Registration number',
}

function CompanyRecords({kind}: {kind: Kind}) {
  const config = sections[kind]
  const [showArchived, setShowArchived] = useState(false)
  const [search, setSearch] = useState('')
  const [filters, setFilters] = useState<Record<string, string>>({})
  const [dialog, setDialog] = useState<{mode: 'create'} | {mode: 'edit' | 'view' | 'archive'; row: CompanyFact}>()
  const path = `/company/records/${kind}`
  const list = useApi<CompanyFact[]>(`${path}?include_archived=${showArchived}`)
  const projects = useApi<CompanyFact[]>('/company/records/projects?include_archived=false', kind === 'capabilities')
  const rows = list.data ?? []
  const filterKeys = kind === 'projects' ? ['client_type', 'location', 'status', 'service_categories'] :
    kind === 'certifications' ? ['validity', 'verification_status'] : []
  const byField = (row: CompanyFact, key: string) => {
    const value = row.data[key]
    return Array.isArray(value) ? value : value ? [String(value)] : []
  }
  const displayed = rows.filter(row => {
    const term = search.trim().toLowerCase()
    return Object.values(row.data).some(value => String(value ?? '').toLowerCase().includes(term)) &&
      filterKeys.every(key => !filters[key] || byField(row, key).includes(filters[key]))
  })
  const close = () => setDialog(undefined)
  const columnTitle = (key: string) => specialColumns[key] ?? config.fields.find(field => field.key === key)?.label ?? label(key)
  const linkedProject = dialog?.mode === 'view' && projects.data?.find(row => row.id === dialog.row.data.project_id)
  return <div className="stack">
    <Section title={config.title} action={<button className="button primary" onClick={() => setDialog({mode: 'create'})}>Add {config.singular}</button>}>
      <div className="toolbar">
        <input aria-label={`Search ${config.title.toLowerCase()}`} placeholder="Search records" value={search} onChange={event => setSearch(event.target.value)} />
        {filterKeys.map(key => <select key={key} aria-label={columnTitle(key)} value={filters[key] ?? ''}
          onChange={event => setFilters(previous => ({...previous, [key]: event.target.value}))}>
          <option value="">{columnTitle(key)}</option>
          {[...new Set(rows.flatMap(row => byField(row, key)))].sort().map(value => <option key={value} value={value}>
            {key === 'status' || key === 'validity' || key === 'verification_status' ? label(value) : value}
          </option>)}</select>)}
        <label><input type="checkbox" checked={showArchived} onChange={event => setShowArchived(event.target.checked)} /> Include archived</label>
      </div>
      {list.isPending ? <Skeleton /> : list.error ? <Problem error={list.error} /> : displayed.length ?
        <div className="table-scroll" role="region" tabIndex={0} aria-label={config.title}><table>
          <thead><tr>{config.columns.map(key => <th key={key} scope="col">{columnTitle(key)}</th>)}<th scope="col">Actions</th></tr></thead>
          <tbody>{displayed.map(row => <tr key={row.id}>
            {config.columns.map((key, index) => {
              const type = config.fields.find(field => field.key === key)?.type ?? (key === 'validity' ? 'status' : key === 'support_status' ? 'select' : undefined)
              const value = present(row.data[key], type, row.data.currency)
              return <td key={key}>{index === 0 ?
                <><button className="text-link" onClick={() => setDialog({mode: 'view', row})}>{value}</button>
                  {!!row.demo && <Badge>Fictional</Badge>}{row.archived_at && <Badge>Archived</Badge>}</> :
                type === 'status' ? <Badge tone={row.data.validity === 'active' ? 'green' : row.data.validity === 'expired' ? 'red' : 'amber'}>{value}</Badge> : value}</td>
            })}
            <td><div className="actions">{!row.archived_at && <>
              <button className="button" aria-label={`Edit ${factName(row)}`} onClick={() => setDialog({mode: 'edit', row})}>Edit</button>
              <button className="button" aria-label={`Archive ${factName(row)}`} onClick={() => setDialog({mode: 'archive', row})}>Archive</button>
            </>}</div></td>
          </tr>)}</tbody>
        </table></div> : <Empty title={rows.length ? 'No matching records' : 'No records yet'} />}
    </Section>
    {kind === 'financials' && <FinancialTrend records={rows} />}
    {(dialog?.mode === 'create' || dialog?.mode === 'edit') && <CompanyEditor
      title={`${dialog.mode === 'create' ? 'Add' : 'Edit'} ${config.singular}`} fields={config.fields}
      initial={dialog.mode === 'edit' ? dialog.row.data : undefined}
      path={dialog.mode === 'edit' ? `${path}/${dialog.row.id}` : path} close={close}
      projects={kind === 'capabilities' ? (projects.data ?? []).map(row => ({id: row.id, name: factName(row)})) : undefined} />}
    {dialog?.mode === 'view' && <Modal open drawer title={factName(dialog.row)}
      description={dialog.row.demo ? 'Fictional demo record' : config.title} onOpenChange={open => {if (!open) close()}}>
      <div className="stack"><FactDetails record={dialog.row} fields={config.fields} />
        {kind === 'capabilities' && <p>Evidence status: {label(String(dialog.row.data.support_status ?? 'unknown'))}</p>}
        {kind === 'capabilities' && dialog.row.data.project_id && <p>Supporting project: {linkedProject ? factName(linkedProject) : `Project ${dialog.row.data.project_id}`}</p>}
        <FactEvidence id={dialog.row.id} />
      </div>
    </Modal>}
    {dialog?.mode === 'archive' && <CompanyConfirmation title={`Archive ${config.singular}`} description="This record will be removed from current profile metrics. Its history and evidence will be retained."
      path={`${path}/${dialog.row.id}/archive`} close={close} />}
  </div>
}
