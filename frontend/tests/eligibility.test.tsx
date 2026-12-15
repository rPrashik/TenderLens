import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { expect, it, vi } from 'vitest'
import { Eligibility, EligibilityAction } from '../src/eligibility'

it('shows source-backed criteria and filters review status without running inference', async () => {
  const get = vi.spyOn(globalThis, 'fetch').mockImplementation(async input => {
    const path = String(input)
    const criteria = [{
      criterion_id: 'E-001', criterion_name: 'Minimum turnover', category: 'financial',
      original_requirement: 'The bidder must have at least INR 10 crore.',
      normalized_requirement: 'The bidder must have at least INR 10 crore. [Normalized threshold: 100000000 INR]',
      original_numeric_value: 'INR 10 crore', source_pages: [2], mandatory_status: 'mandatory',
      verification_status: 'verified', evidence_quotes: [{page: 2, source: 'table', quote: 'Minimum turnover | INR 10 crore'}],
      applicability_conditions: [], exemptions: [], operator: 'greater_than_or_equal',
    }]
    const response = path.endsWith('/criteria') ? criteria : path.endsWith('/runs') ?
      [{id: 1, document_id: 11, status: 'partial', created_at: '2026-12-10', original_filename: 'tender.pdf',
        notices: [], diagnostics: {unresolved_clause_ids: ['P02-C03']}}] :
      path.endsWith('/tenders') ? [{id: 1, tender_id: 'T-1', title: 'Tender'}] : []
    return new Response(JSON.stringify(response))
  })
  try {
    render(<QueryClientProvider client={new QueryClient()}><MemoryRouter><Eligibility /></MemoryRouter></QueryClientProvider>)
    expect(await screen.findByText(/A partial run still has source coverage/)).toBeVisible()
    expect(screen.getByText('Unresolved source clauses (1)')).toBeVisible()
    fireEvent.click(await screen.findByRole('button', {name: 'Minimum turnover'}))
    expect(screen.getByRole('dialog', {name: 'Minimum turnover'})).toBeVisible()
    expect(screen.getByRole('link', {name: /Page 2/})).toHaveAttribute('href', '/analyze/11?page=2')
    fireEvent.click(screen.getByRole('button', {name: 'Close dialog'}))
    fireEvent.change(screen.getByLabelText('Verification status'), {target: {value: 'manual_review'}})
    expect(screen.getByText('No criteria match these filters')).toBeVisible()
    expect(get.mock.calls.every(([, options]) => options?.method === 'GET')).toBe(true)
  } finally {
    get.mockRestore()
  }
})

it('renders backend progress and stops polling when cancellation becomes terminal', async () => {
  let polls = 0
  const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async input => {
    const url = String(input)
    let body: unknown = {id: 'cancel-test', status: 'queued'}
    if (url.endsWith('/jobs/cancel-test')) {
      polls++
      body = {id: 'cancel-test', status: 'running', state: 'retrying', stage: 'Retrying a split batch',
        elapsed_seconds: 42, completed_batches: 1, total_batches: 3, current_pages: [9], retry_count: 2}
    }
    if (url.endsWith('/cancel')) body = {id: 'cancel-test', status: 'cancelled', state: 'cancelled', stage: 'Eligibility extraction cancelled'}
    return new Response(JSON.stringify(body))
  })
  try {
    render(<QueryClientProvider client={new QueryClient()}><EligibilityAction documentId={31} onActivity={() => undefined} /></QueryClientProvider>)
    fireEvent.click(screen.getByRole('button', {name: 'Extract eligibility criteria'}))
    expect(await screen.findByText(/Elapsed 00:42/)).toBeVisible()
    expect(screen.getByText(/1 of 3 batches completed/)).toBeVisible()
    fireEvent.click(screen.getByRole('button', {name: 'Cancel extraction'}))
    expect(await screen.findByText('Eligibility extraction cancelled')).toBeVisible()
    expect(screen.queryByRole('button', {name: 'Cancel extraction'})).not.toBeInTheDocument()
    expect(polls).toBe(1)
  } finally {
    sessionStorage.removeItem('eligibility-job-31')
    fetchMock.mockRestore()
  }
})

it('replaces the empty state while polling and refreshes the completed run', async () => {
  let completed = false
  let polls = 0
  const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async input => {
    const url = String(input)
    let body: unknown = []
    if (url === '/api/tenders') body = [{id: 1, tender_id: 'T-1'}]
    if (url.startsWith('/api/documents?')) body = [{id: 11, document_type: 'tender', latest_analysis_id: 7, original_filename: 'tender.pdf'}]
    if (url.endsWith('/documents/11/jobs')) body = {id: 'pending-test', status: 'queued'}
    if (url.endsWith('/jobs/pending-test')) {
      polls += 1
      body = {id: 'pending-test', status: completed ? 'complete' : 'running', stage: completed ? 'Extraction complete' : 'Verifying source', eligibility_run_id: 1}
    }
    if (url.endsWith('/runs') && completed) body = [{id: 1, document_id: 11, status: 'complete',
      original_filename: 'tender.pdf', notices: [], diagnostics: {}, created_at: '2026-12-10'}]
    return new Response(JSON.stringify(body))
  })
  try {
    render(<QueryClientProvider client={new QueryClient()}><MemoryRouter><Eligibility /></MemoryRouter></QueryClientProvider>)
    expect(await screen.findByText('No eligibility runs yet')).toBeVisible()
    fireEvent.click(await screen.findByRole('button', {name: 'Extract eligibility criteria'}))
    expect(await screen.findByText('Verifying source')).toBeVisible()
    expect(screen.queryByText('No eligibility runs yet')).not.toBeInTheDocument()
    completed = true
    await waitFor(() => expect(screen.getByLabelText('Extraction run')).toHaveTextContent('Latest completed'), {timeout: 3500})
    expect(polls).toBeGreaterThan(1)
  } finally {
    sessionStorage.removeItem('eligibility-job-11')
    fetchMock.mockRestore()
  }
})
