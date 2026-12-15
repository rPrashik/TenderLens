import { render, screen } from '@testing-library/react'
import { expect, it } from 'vitest'
import { ReadinessSummary } from '../src/readiness'

it('withholds a full percentage while requirement coverage is provisional', () => {
  render(<ReadinessSummary run={{
    id: 1, requirement_run_id: 1, document_id: 1, filename: 'original.pdf', created_at: '2026-12-14',
    counts: {ready: 3, missing: 0, expired: 0, incomplete: 0, available_unverified: 0, requires_review: 1, preparation_required: 0},
    percentage: null, provisional: true, applicable: 4, mandatory: 3, mandatory_ready: 3, missing_mandatory: 0,
    reference_date: null, reference_basis: 'Conflicting tender dates.', results: [], outdated: true,
  }} />)
  expect(screen.getByText('Provisional')).toBeVisible()
  expect(screen.getByText('Pending')).toBeVisible()
  expect(screen.getByText(/Inputs changed/)).toBeVisible()
  expect(screen.queryByText('100%')).toBeNull()
  expect(screen.getByText(/3 of 3 applicable mandatory requirements/)).toBeVisible()
})
