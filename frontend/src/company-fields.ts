export type Datum = string | number | string[] | null
export type Values = Record<string, Datum>
export type Field = {key: string; label: string; type?: 'date' | 'number' | 'money' | 'notes' | 'tags' | 'url' | 'select'; required?: boolean; options?: string[]; defaultValue?: string; hint?: string}

const field = (key: string, label: string, type?: Field['type'], required = false): Field => ({key, label, type, required})
const select = (key: string, label: string, options: string[], defaultValue: string, required = false): Field =>
  ({key, label, type: 'select', options, defaultValue, required})
const presence = (key: string, label: string) => select(key, label, ['unknown', 'yes', 'no'], 'unknown')
const review = select('verification_status', 'Review status', ['unverified', 'requires_review', 'verified'], 'unverified')
const source = field('source_reference', 'Source reference')
const notes = field('notes', 'Notes', 'notes')
const currency = {...field('currency', 'Currency code', undefined, true), defaultValue: 'INR', hint: 'Use a three-letter code such as INR.'}
const credential = [field('issuing_authority', 'Issuing authority'), field('issue_date', 'Issue date', 'date'), field('expiry_date', 'Expiry date', 'date'), review]

export const identityFields = [
  field('legal_name', 'Legal company name', undefined, true), field('trading_name', 'Trading name'),
  field('registration_type', 'Company registration type'), field('incorporation_date', 'Incorporation date', 'date'),
  field('commencement_date', 'Business commencement date', 'date'), field('registered_address', 'Registered address', 'notes'),
  field('trade_start_date', 'Relevant trade commencement date', 'date'),
  field('headquarters', 'Headquarters'), field('operating_locations', 'Operating locations', 'tags'),
  field('country', 'Country'), field('industry', 'Industry'), field('business_categories', 'Business categories', 'tags'),
  field('description', 'Company description', 'notes'), field('website', 'Website', 'url'), presence('msme_status', 'MSME status'),
  presence('startup_status', 'Startup recognition status'), source,
]
export const evidenceFields = [field('category', 'Document category', undefined, true), ...credential, source]
export const sections = {
  financials: {title: 'Financial records', singular: 'financial record', columns: ['financial_year', 'total_turnover', 'maintenance_turnover', 'audited_status'], fields: [
    {...field('financial_year', 'Financial year', undefined, true), hint: 'For example 2016-17, 2016-2017, or 2017 for a calendar year.'},
    field('period_start', 'Period start', 'date', true), field('period_end', 'Period end', 'date', true),
    field('total_turnover', 'Total turnover', 'money'), field('it_services_turnover', 'IT services turnover', 'money'),
    field('maintenance_turnover', 'Maintenance turnover', 'money'), field('software_development_turnover', 'Software development turnover', 'money'),
    field('net_worth', 'Net worth', 'money'), field('net_profit', 'Net profit or loss', 'money'), currency,
    select('audited_status', 'Audit status', ['unknown', 'audited', 'unaudited'], 'unknown'), source, notes,
  ]},
  certifications: {title: 'Certifications', singular: 'certification', columns: ['name', 'issue_date', 'expiry_date', 'validity', 'verification_status'], fields: [
    {...field('name', 'Certification name', undefined, true), hint: 'For example ISO 9001, ISO 27001, ISO 20000, ISO 14001, CMMI, or SOC 2.'},
    field('standard', 'Standard'), field('version', 'Version'), field('level', 'Level'), field('certificate_number', 'Certificate number'),
    ...credential, field('scope', 'Scope', 'notes'), source,
  ]},
  projects: {title: 'Project portfolio', singular: 'project', columns: ['name', 'client', 'client_type', 'location', 'status', 'completion_date'], fields: [
    field('name', 'Project name', undefined, true), field('client', 'Client organization', undefined, true),
    field('client_type', 'Client type', undefined, true), presence('government_or_psu', 'Government department or PSU'),
    field('industry', 'Industry'), field('location', 'Project location'), field('contract_value', 'Contract value', 'money'), currency,
    field('start_date', 'Start date', 'date', true), field('completion_date', 'Completion date', 'date'),
    select('status', 'Project status', ['ongoing', 'completed', 'cancelled'], 'ongoing'), field('service_categories', 'Service categories', 'tags'),
    field('technologies', 'Technologies', 'tags'), field('scope', 'Scope of work', 'notes'), field('devices_maintained', 'Devices maintained', 'number'),
    field('device_type', 'Device type'), select('device_measurement', 'Device count basis', ['unknown', 'annual', 'project_total'], 'unknown'),
    field('service_start', 'Service period start', 'date'), field('service_end', 'Service period end', 'date'),
    field('company_role', 'Company role'), field('completion_certificate', 'Completion certificate reference'),
    field('work_order', 'Work order reference'), source, notes,
  ]},
  workforce: {title: 'Workforce snapshots', singular: 'workforce snapshot', columns: ['category', 'employee_count', 'effective_date', 'employment_type'], fields: [
    {...field('category', 'Workforce category', undefined, true), hint: 'Use Total employees for a company-wide headcount. Other categories can overlap.'},
    field('employee_count', 'Employee count', 'number', true), field('effective_date', 'Effective date', 'date', true),
    field('employment_type', 'Employment type'), field('qualification_category', 'Qualification category'), field('skills', 'Relevant skills', 'tags'), source, notes,
  ]},
  registrations: {title: 'Legal registrations', singular: 'registration', columns: ['registration_type', 'masked_registration_number', 'issuing_authority', 'expiry_date', 'verification_status'], fields: [
    {...field('registration_type', 'Registration type', undefined, true), hint: 'For example incorporation, GST, PAN, Udyam/MSME, Startup India, EPFO, or ESIC.'},
    field('registration_number', 'Registration number', undefined, true), ...credential, source,
  ]},
  declarations: {title: 'Compliance declarations', singular: 'declaration', columns: ['declaration_type', 'status', 'effective_date', 'verification_status'], fields: [
    {...field('declaration_type', 'Declaration type', undefined, true), hint: 'For example blacklisting, litigation, or insolvency.'},
    field('effective_date', 'Effective date', 'date', true),
    select('status', 'Declared status', ['unknown', 'declared_clear', 'declared_issue'], 'unknown'), review, source, notes,
  ]},
  capabilities: {title: 'Technical capabilities', singular: 'capability', columns: ['name', 'support_status', 'description'], fields: [
    {...field('name', 'Capability name', undefined, true), hint: 'For example Software development, Hardware maintenance, Cloud services, or Cybersecurity.'},
    field('description', 'Description', 'notes'), field('effective_date', 'Effective date', 'date'),
    select('basis', 'Evidence basis', ['self_declared', 'documented', 'project_experience'], 'self_declared'), source,
  ]},
  'service-centers': {title: 'Service locations', singular: 'service location', columns: ['location', 'service_type', 'status', 'effective_from'], fields: [
    field('location', 'Location', undefined, true), field('service_type', 'Service type', undefined, true),
    select('status', 'Operational status', ['unknown', 'planned', 'operational', 'closed'], 'unknown'),
    field('effective_from', 'Effective from', 'date'), field('effective_until', 'Effective until', 'date'),
    field('capabilities', 'Available capabilities', 'tags'), source,
  ]},
}
export type Kind = keyof typeof sections

export function formValues(fields: Field[], values: Record<string, string>, editing = false): Values {
  const result: Values = {}
  for (const input of fields) {
    const value = (values[input.key] || '').trim()
    if (input.key === 'registration_number' && editing && !value) continue
    if (input.required && !value) throw new Error(`Enter ${input.label.toLowerCase()}.`)
    if (input.type === 'tags') result[input.key] = [...new Set(value.split(',').map(part => part.trim()).filter(Boolean))]
    else if (input.type === 'number' && value) {
      if (!/^\d+$/.test(value) || Number(value) > 1_000_000_000) throw new Error(`${input.label} must be a nonnegative whole number.`)
      result[input.key] = Number(value)
    } else result[input.key] = value || null
  }
  if (typeof result.currency === 'string') {
    result.currency = result.currency.toUpperCase()
    if (!/^[A-Z]{3}$/.test(result.currency)) throw new Error('Enter a three-letter currency code.')
  }
  if (result.status === 'completed' && 'completion_date' in result && !result.completion_date)
    throw new Error('Enter a completion date for the completed project.')
  if ('completion_date' in result && result.completion_date && result.status !== 'completed')
    throw new Error('Enter an actual completion date only for a completed project.')
  if (typeof result.period_start === 'string' && typeof result.period_end === 'string' && result.period_start >= result.period_end)
    throw new Error('Financial period end must follow its start.')
  return result
}
