import type { Datum, Kind, Values } from './company-fields'
import { companyMoney } from './company-format'
import { human, label } from './ui'

export type CompanyFact = {
  id: number; kind: Kind | 'identity'; demo: number; data: Values
  updated_at: string; archived_at: string | null
}
export type CompanyDocument = {
  id: number; sha256: string; original_filename: string; category: string; page_count: number
  uploaded_at: string; issue_date: string | null; expiry_date: string | null; issuing_authority: string | null
  verification_status: string; source_reference: string | null; archived_at: string | null; duplicate?: boolean
}
export type CompanyLink = {
  id: number; fact_id: number; document_id: number; original_filename: string
  source_page: number | null; note: string | null; fact_archived_at: string | null; document_archived_at: string | null
}
export type Revision = {id: number; action: string; changed_at: string}
export type Overview = {
  identity: CompanyFact | null; as_of: string; profile_updated_at: string | null
  incorporation_age: number | null; operating_age: number | null
  latest_turnover: CompanyFact | null; latest_workforce: CompanyFact | null
  active_certifications: number; completed_projects: number
  checklist: {label: string; present: boolean}[]
  expiring_credentials: {id: number; name: string; expiry_date: string}[]
}

export function factName(record: CompanyFact) {
  const data = record.data
  return String(data.legal_name ?? data.name ?? data.financial_year ?? data.category ??
    data.registration_type ?? data.declaration_type ?? data.location ?? 'Company record')
}

export function present(value?: Datum, type?: string, currency?: Datum) {
  if (value == null || value === '' || (Array.isArray(value) && !value.length)) return 'Missing'
  if (typeof value === 'string' && type === 'money') return companyMoney(value, String(currency ?? 'INR'))
  if (typeof value === 'string' && type === 'date') return human(value)
  if (type === 'select' || type === 'status') return label(String(value))
  return Array.isArray(value) ? value.join(', ') : String(value)
}
