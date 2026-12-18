import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

export type Tender = {
  document_readiness?: {percentage: number | null; provisional: boolean; missing_mandatory: number; expired: number; pending_tasks: number} | null
  id: number; tender_id: string; title: string | null; issuing_organization: string | null
  submission_deadline: string | null; remaining: string; deadline_sort: string | null; upcoming: boolean; expired: boolean
  pending_count: number; applied_count: number; open_task_count: number; unread_count: number
  registration_source: string; updated_at: string
}
export type DocumentRecord = {
  id: number; sha256: string; original_filename: string; document_type: string; uploaded_at: string
  linked_tender_id: string | null; tender_id: number | null; analysis_count: number; processing_seconds: number | null
  latest_classification: string | null; latest_analysis_id: number | null; pages: number; size: number
}
export type Upload = { id: number; filename: string; pages: number; size: number; sha256: string; duplicate: boolean }
export type Metadata = {
  document_type: string | null; tender_id: string | null; tender_title: string | null
  issuing_organization: string | null; document_date: string | null; bid_submission_deadline: string | null
  publication_date?: string | null; pre_bid_meeting_date?: string | null; download_deadline?: string | null
  technical_bid_opening?: string | null; financial_bid_opening?: string | null
  bid_validity_period?: string | null; contract_duration?: string | null
}
export type MetadataEvidence = {
  status: 'verified' | 'requires_review' | 'missing' | 'conflicting'
  review_reason: string | null
  candidates: { original_value: string; normalized_value: string | null; source_page: number; evidence_quote: string; method: string }[]
}
export type Change = {
  field_name: string | null; canonical_field: string | null; change_type: string | null
  previous_value: string | null; revised_value: string | null; source_page: number | null; evidence_quote: string | null
  suggested_action?: string | null; scope?: string | null
  source_references?: { page: number; quote: string; method: string; headers: string[] }[]
}
export type Run = {
  id: number; classification: string; analyzed_at: string; verification_status: string; model_name: string
  review_required: boolean; accepted_at: string | null
  result: { metadata: Metadata; verified_changes: Change[]; unverified_changes: {change: Change; issues: string[]}[];
    historical_references: Change[]; diagnostics: Record<string, number>; notices: string[];
    metadata_evidence?: Partial<Record<keyof Metadata, MetadataEvidence>>;
    classification: {source_page: number | null; evidence_quote: string | null} | null }
}
export type Job = {
  id: string; status: 'queued' | 'running' | 'complete' | 'failed'; stage: string; analysis_id: number | null; error: string | null
  elapsed_seconds?: number; completed_batches?: number; total_batches?: number
}
export type Amendment = Change & {
  id: number; document_id: number; registered_tender_id: string | null; tender_title: string | null; original_filename: string
  current_value: string | null; verification_status: string; application_status: string; superseded_by_analysis_id: number | null
  outcome: string; reason: string; issues: string[]; shift_seconds: number | null
}
export type Task = {
  requirement_id?: number | null
  id: number; tender_id: number; tender_code: string; title: string; description: string; status: 'pending' | 'in_progress' | 'completed'
  due_date: string | null; superseded_at: string | null; newer_deadline: number; amendment_id: number | null
  document_id: number | null; original_filename: string | null; source_page: number | null; evidence_quote: string | null
}
export type Alert = {
  amendment_id?: number | null
  id: number; document_id: number; tender_code: string; message: string; title: string; severity: string; is_read: number; created_at: string
  previous_value: string; revised_value: string; source_page: number; original_filename: string; evidence_quote: string
}
export type Decision = Change & {
  id: number; action: string; registered_tender_id: string | null; original_filename: string; document_id: number
  action_timestamp: string; rejection_reason: string | null
}
export type DashboardData = {
  active: number; pending: number; upcoming_count: number; open_tasks: number; unread: number
  ready: number; conflicts: number; shortened: number; overdue: number; tenders: Tender[]; upcoming: Tender[]
  recent: { label: string; detail: string; at: string; path: string }[]
}
export type LocalHealth = { available: boolean; model_ready: boolean; model: string; demo?: boolean }

export async function request<T>(path: string, method = 'GET', body?: unknown): Promise<T> {
  const form = body instanceof FormData
  const response = await fetch('/api' + path, {
    method, headers: body && !form ? { 'Content-Type': 'application/json' } : undefined,
    body: form ? body : body === undefined ? undefined : JSON.stringify(body),
  })
  const payload = await response.json().catch(() => null)
  if (!response.ok) {
    const detail = payload?.detail
    throw new Error(typeof detail === 'string' ? detail :
      Array.isArray(detail) ? detail.map(issue => issue.msg).join(' ') : 'The local service could not complete this request.')
  }
  return payload as T
}

export function useApi<T>(path: string, enabled = true) {
  return useQuery({ queryKey: ['api', path], queryFn: () => request<T>(path), enabled })
}

export function useWrite<T, B>(path: string, method = 'POST') {
  const cache = useQueryClient()
  return useMutation({ mutationFn: (body: B) => request<T>(path, method, body),
    onSuccess: () => { void cache.invalidateQueries({ queryKey: ['api'] }) },
  })
}
